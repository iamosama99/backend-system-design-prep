# 8.6 Resilience Patterns

## Quick Reference

| | |
|---|---|
| Timeouts and deadlines | Every remote call has a timeout shorter than its caller's; the remaining time budget is passed down so no service works on a request its caller has given up on |
| Retries | Only for transient errors and idempotent operations; exponential backoff with jitter; a small attempt limit; at one layer only; capped by a retry budget |
| Circuit breakers and bulkheads | A breaker stops calling a failing dependency for a while and fails fast, letting a few trial calls detect recovery. A bulkhead gives each dependency its own pool or concurrency limit, so one slow dependency can't use up every thread |
| Fallbacks and hedging | On failure, serve cached, default or reduced results, or turn the feature off. For idempotent reads, send a second copy if the first is slower than the p95 and take whichever returns first |
| Biggest traps | Retries at every layer (3 layers × 3 attempts = 27 calls); retries without jitter, arriving in synchronized waves; no timeout, or one longer than the caller's |

## What Is This?

Resilience patterns are the techniques a service uses to keep working, or to fail in a controlled, limited way, when the things it depends on are slow, failing or overloaded.

In a system of many services (8.4), every request depends on several others, and at any moment some instance somewhere is slow, restarting or broken. The question isn't whether dependencies fail but what happens to your service when they do. Without these patterns, the answer is usually that your service fails too, and then its callers fail, and so on: a **cascading failure**.

The patterns work together:

- **Timeouts** stop you waiting forever.
- **Retries** recover from brief, transient failures.
- **Circuit breakers** stop you hammering something that's down.
- **Bulkheads** stop one bad dependency from consuming all your resources.
- **Fallbacks** give the user something useful when a dependency can't.
- **Hedged requests** cut tail latency caused by an occasional slow server.

## Why Does It Exist?

Because a remote call is not a function call (2.5). It can fail, it can succeed while the caller sees a failure, and, most dangerously, it can be slow.

**Slow is worse than down.** A dependency that's down fails fast: connection refused in a millisecond. A dependency that's slow makes each caller wait, holding a thread, a connection from the pool and memory while it waits. Requests keep arriving at the same rate, so waiting requests pile up (Little's law: in-flight requests = arrival rate × time each one takes). If calls normally take 50 ms and now take 10 seconds, the number of in-flight requests grows 200-fold. The service runs out of threads or connections and stops serving everything, including requests that never touch the slow dependency. Its callers then experience it as slow, and the failure spreads up the call graph.

**Naive recovery makes it worse.** The obvious reaction to a failed call is to retry. If the dependency failed because it's overloaded, retries add load. If every layer retries, the load multiplies. If every client retries on the same schedule, the retries arrive in synchronized waves. Many large outages have this shape: a small trigger, then the system's own retries keep it down long after the trigger is gone (a metastable failure).

**Check yourself:** A service handles 1,000 requests per second, each calling a dependency that normally answers in 20 ms. The dependency's latency jumps to 5 seconds. How many requests are in flight in your service, and what happens if its thread pool has 200 threads?

## How It Works

### Timeouts

Every remote call gets a timeout: network calls, database queries, cache lookups, calls to third-party APIs. Library defaults are often infinite or minutes long.

- **Connect timeout:** how long to wait to establish a connection. Short (a few hundred milliseconds inside a data center), because a healthy server accepts quickly.
- **Request timeout:** how long to wait for the response. Set it from the dependency's measured latency, a little above its p99 or p99.9 (3.4), so that it cuts off only genuinely stuck calls. A timeout at the median would fail half the calls; one at 30 seconds gives no protection.
- **Cancel, don't just stop waiting.** A timeout that only rejects a promise leaves the socket open and the server working. Abort the underlying request (an `AbortSignal` in Node's `fetch`, a cancelled context in gRPC) so the resources are actually released.
- **Fit within the caller's budget.** If your caller gives you 1 second, waiting 2 seconds on a dependency is pointless: the caller has already given up, and the work you do afterwards is wasted.

### Deadline propagation

A per-hop timeout doesn't know how much time the overall request has left. Deadline propagation fixes that: the entry point sets an absolute deadline for the whole request, and every downstream call carries the **remaining** time.

```mermaid
sequenceDiagram
  participant C as Client
  participant A as API (deadline: 800 ms)
  participant B as Orders
  participant D as Inventory
  C->>A: request
  Note over A: 50 ms of local work
  A->>B: call, deadline remaining 750 ms
  Note over B: 600 ms in a slow query
  B->>D: call, remaining 150 ms
  Note over D: needs ~200 ms: fail fast instead of starting
  D-->>B: DEADLINE_EXCEEDED
  B-->>A: DEADLINE_EXCEEDED
  A-->>C: 504, or a degraded response
```

- gRPC does this natively: the client's deadline travels as the `grpc-timeout` header, and the server's context exposes it for its own outgoing calls. For HTTP, pass a header such as `X-Request-Deadline` and read it in middleware.
- Each service checks the remaining budget before starting expensive work and skips it if there isn't enough time.
- Each outgoing call's timeout is `min(its own timeout, remaining budget minus a small margin for the response)`.

Without propagation, a service deep in the chain can spend seconds working on a request its original caller abandoned long ago, consuming capacity that live requests need.

### Retries

A retry is the right response to a **transient** failure: a dropped connection, a single instance restarting, a brief overload. It's the wrong response to a permanent one.

| Retry | Don't retry |
|---|---|
| The request provably never reached the application: connection refused or failed to connect, or an HTTP/2 stream the server refused unprocessed (`REFUSED_STREAM`, or above a `GOAWAY`'s last stream ID). Safe for any request | 400, 401, 403, 404, 422: the same request will fail again |
| 503 Service Unavailable, 429 Too Many Requests (after `Retry-After`) | Non-idempotent operations without an idempotency key (7.6) |
| 502, 504, timeouts, and connection resets after the request was sent, only if the operation is idempotent: the server may have done the work | When the deadline has (almost) expired |
| gRPC `UNAVAILABLE`, `RESOURCE_EXHAUSTED` (with backoff) | When the circuit breaker is open |

A timeout on a non-idempotent call is the dangerous case: the work may have happened. Retry it only with an idempotency key.

**Exponential backoff with jitter.** Wait longer after each failure, so a struggling service gets room to recover: 100 ms, 200 ms, 400 ms, 800 ms, up to a cap. And randomize the wait: if a thousand clients fail at the same moment and all wait exactly 100 ms, they all retry at the same moment too, recreating the spike that caused the failure. **Full jitter** picks a random wait between zero and the exponential value, which spreads retries evenly over time; AWS's analysis of backoff strategies found it completes the work with far less total load than backoff without jitter.

```typescript
type RetryOptions = {
  maxAttempts: number; // total attempts including the first, e.g. 3
  baseMs: number;      // e.g. 100
  capMs: number;       // e.g. 2_000
  deadline: number;    // absolute epoch ms, propagated from the caller
};

async function callWithRetry<T>(
  fn: (signal: AbortSignal) => Promise<T>,
  isRetryable: (err: unknown) => boolean,
  budget: RetryBudget,
  opts: RetryOptions,
): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    const remaining = opts.deadline - Date.now();
    if (remaining <= 0) throw new DeadlineExceeded();
    try {
      if (attempt === 1) budget.recordRequest(); // count logical requests, not attempts
      // Each attempt is bounded by the remaining deadline, and the abort cancels the request itself.
      return await fn(AbortSignal.timeout(remaining));
    } catch (err) {
      if (attempt >= opts.maxAttempts || !isRetryable(err) || !budget.canRetry()) throw err;
      // Full jitter: random wait in [0, min(cap, base * 2^(attempt-1))], so 0-100, 0-200, 0-400 ms...
      const ceiling = Math.min(opts.capMs, opts.baseMs * 2 ** (attempt - 1));
      const delay = Math.random() * ceiling;
      if (Date.now() + delay >= opts.deadline) throw err; // no time left to retry
      budget.recordRetry();
      await sleep(delay);
    }
  }
}
```

**Retry at one layer.** In a call chain A → B → C → D where every layer retries 3 times, a failure at D causes 3 attempts from C for each of 3 attempts from B for each of 3 attempts from A: 3 × 3 × 3 = **27 calls** to D for one user request, and each layer's timeouts stack up. Retry at one layer per call path, usually the one closest to the failure or the outermost one, and have the others fail fast. Pass a "don't retry" signal upstream when a service has already retried (some systems return a specific status meaning "overloaded, don't retry").

**Retry budgets.** Attempt limits cap retries per request; a budget caps them across all requests. The client allows retries only up to a fraction of its normal traffic, such as 10–20%. During a brief blip that fraction covers all the retries needed. During a real outage, when every call fails, the budget runs out and the client stops adding load, so the dependency sees at most 1.1–1.2× its normal traffic instead of 3×.

```typescript
// Allow retries up to `ratio` of recent requests (a simple windowed counter).
class RetryBudget {
  private requests = 0;
  private retries = 0;
  constructor(private readonly ratio = 0.1, windowMs = 10_000) {
    setInterval(() => { this.requests = 0; this.retries = 0; }, windowMs).unref();
  }
  recordRequest() { this.requests++; }
  recordRetry() { this.retries++; }
  canRetry() { return this.retries < Math.max(10, this.requests * this.ratio); } // small floor for low traffic
}
```

### Circuit breakers

When a dependency is down, every call to it waits for a timeout and then fails. A circuit breaker notices the pattern and stops calling for a while, failing immediately instead. That protects the caller (no threads stuck waiting) and the dependency (no load while it recovers).

```mermaid
stateDiagram-v2
  [*] --> Closed
  Closed --> Open: failure rate over threshold<br/>(with enough calls in the window)
  Open --> HalfOpen: after cool-down period
  HalfOpen --> Closed: trial calls succeed
  HalfOpen --> Open: a trial call fails
```

- **Closed:** calls pass through; outcomes are recorded over a sliding window.
- **Open:** calls fail immediately (or go straight to the fallback) without touching the dependency.
- **Half-open:** after a cool-down, a few trial calls go through. If they succeed, close; if not, open again.

```typescript
type State = "closed" | "open" | "half-open";

class CircuitBreaker {
  private state: State = "closed";
  private outcomes: boolean[] = []; // recent results, true = failure
  private openedAt = 0;
  private trialsInFlight = 0;
  private generation = 0; // bumped on every trip and reset, so stale results are ignored

  constructor(
    private readonly isFailure: (err: unknown) => boolean, // timeouts, 5xx, connection errors; not 4xx
    private readonly failureRate = 0.5,   // open at 50% failures...
    private readonly minCalls = 20,       // ...but only with at least 20 calls in the window
    private readonly windowSize = 100,
    private readonly coolDownMs = 10_000,
    private readonly maxTrials = 3,
  ) {}

  async call<T>(fn: () => Promise<T>, fallback: () => Promise<T>): Promise<T> {
    if (this.state === "open") {
      if (Date.now() - this.openedAt < this.coolDownMs) return fallback();
      this.state = "half-open";
    }
    // Decided when the call starts: a call begun while closed that ends during half-open isn't a trial.
    const isTrial = this.state === "half-open";
    if (isTrial) {
      if (this.trialsInFlight >= this.maxTrials) return fallback();
      this.trialsInFlight++;
    }
    const generation = this.generation;
    try {
      const result = await fn();
      this.record(false, isTrial, generation);
      return result;
    } catch (err) {
      if (!this.isFailure(err)) {
        this.record(false, isTrial, generation); // the dependency answered: a 4xx is the caller's problem
        throw err;                               // and the caller should see it, not a fallback
      }
      this.record(true, isTrial, generation);
      return fallback();
    } finally {
      if (isTrial && generation === this.generation) this.trialsInFlight--;
    }
  }

  private record(failed: boolean, isTrial: boolean, generation: number) {
    if (generation !== this.generation) return; // started before the last trip or reset: stale
    if (isTrial) {
      if (failed) this.trip();
      else this.reset(); // here one successful trial closes it; some libraries require several
      return;
    }
    this.outcomes.push(failed);
    if (this.outcomes.length > this.windowSize) this.outcomes.shift();
    const failures = this.outcomes.filter(Boolean).length;
    if (this.outcomes.length >= this.minCalls && failures / this.outcomes.length >= this.failureRate) this.trip();
  }

  private trip() { this.state = "open"; this.openedAt = Date.now(); this.trialsInFlight = 0; this.generation++; }
  private reset() { this.state = "closed"; this.outcomes = []; this.trialsInFlight = 0; this.generation++; }
}
```

Details that matter:

- **Count the right failures.** Timeouts, 5xx and connection errors indicate the dependency is unhealthy; 4xx errors usually mean the caller sent a bad request, so they shouldn't trip the breaker or be replaced by a fallback (the `isFailure` predicate above).
- **Ignore stale results.** A slow call that started before the breaker tripped can fail after it, and must not re-trip it or count as a trial; the generation counter handles that.
- **Require a minimum number of calls,** or two failures out of three calls at 3 a.m. open the circuit.
- **Scope breakers sensibly:** per dependency, and per instance or per endpoint if one bad instance or one slow endpoint shouldn't block the rest.
- **Load balancers and meshes do a per-instance version** called outlier detection: eject an instance that returns errors, keep using the healthy ones (8.5).

### Bulkheads

Named after a ship's watertight compartments: a leak floods one, not the whole hull. In a service, the shared resources are threads, connection pools, memory and event-loop capacity. If every dependency's calls share one pool of 200 workers, a single slow dependency can occupy all 200, and calls to healthy dependencies queue behind them.

A bulkhead gives each dependency (or each class of work) its own limited share:

```typescript
// A concurrency limit per dependency: at most `limit` calls in flight, the rest rejected at once.
class Bulkhead {
  private inFlight = 0;
  constructor(private readonly limit: number) {}

  async run<T>(fn: () => Promise<T>): Promise<T> {
    if (this.inFlight >= this.limit) throw new BulkheadFull(); // fail fast instead of queueing
    this.inFlight++;
    try { return await fn(); } finally { this.inFlight--; }
  }
}

const recommendations = new Bulkhead(20); // can never hold more than 20 slots
const payments = new Bulkhead(100);
```

Forms of bulkheads:

- **Per dependency:** separate connection pools and concurrency limits for each downstream service (the API gateway does this per upstream, 5.4).
- **Per kind of work:** separate worker pools for interactive requests and batch jobs, so a large export can't starve checkout.
- **Per tenant:** limits or separate capacity per customer, so one heavy customer can't degrade everyone (5.13).
- **Per deployment:** separate instance groups ("cells" or shards) so a bad deploy or poison request reaches only a fraction of users.

### Fallbacks and graceful degradation

When a call fails, decide what the user should get instead. Options, in roughly decreasing quality:

| Fallback | Example |
|---|---|
| Stale data from a cache | Show the product price cached 5 minutes ago |
| A simpler computation | Popular items instead of personalized recommendations |
| A default value | Standard shipping estimate when the estimator is down |
| Omit the feature | Load the page without the "frequently bought together" section |
| Accept now, process later | Queue the review submission and confirm "it'll appear shortly" |
| Fail clearly | An error message that says what didn't work, without breaking the rest of the page |

Rules:

- **Classify dependencies as critical or optional per request.** Checkout can't complete without payments; it can complete without recommendations. Optional calls get short timeouts, a breaker and a fallback; required calls fail the request.
- **The fallback must be cheaper and more reliable than the primary.** A fallback that queries the main database when the cache is down can overload the database, turning a cache outage into a database outage. A fallback that calls another remote service can fail the same way.
- **Test fallbacks.** Code that only runs during outages is often broken when it's finally needed. Fault injection and game days exercise it (3.6).
- **Decide fail open vs fail closed per dependency.** If the rate limiter's store is down, letting requests through (fail open) keeps the product working; if the authorization service is down, letting requests through is a security hole, so fail closed.

### Hedged requests

At scale, tail latency comes from occasional slow servers: a garbage collection pause, a noisy neighbour, a cold cache. If a request fans out to 100 servers, it's slow whenever any one of them is (3.4).

A **hedged request** sends the request to one replica, and if no answer arrives within a short delay (around the p95 latency), sends the same request to a second replica and uses whichever answers first, cancelling the other. Most requests finish before the delay, so the extra load is small, but the slowest few percent get a second chance. Dean and Barroso's "The Tail at Scale" reports a Google benchmark where hedging after 10 ms reduced the p99.9 latency of a 1,000-key read across 100 servers from 1,800 ms to 74 ms, while sending only 2% more requests.

Rules: only for **idempotent reads**; only after a delay (sending two copies of everything doubles load); cancel the loser; and disable hedging when the service is overloaded, because then the slowness is everywhere and hedges just add load.

### How cascading failures happen and how the patterns stop them

```mermaid
graph TD
  T[Trigger: database slows down] --> S1[Orders service threads wait on DB]
  S1 --> S2[Orders pool exhausted: all requests slow]
  S2 --> S3[API retries orders 3x: load triples]
  S3 --> S4[API threads wait on orders]
  S4 --> S5[Clients retry, no jitter: synchronized waves]
  S5 --> OUT[Whole site down, stays down after the DB recovers]
```

Each pattern breaks a link:

- **Timeouts and deadlines** bound how long threads wait.
- **Bulkheads** keep orders' slowness from consuming capacity for other routes.
- **Circuit breakers** stop calls to orders while it's failing, so its load drops and it can recover.
- **Retry limits, one retry layer, budgets and jitter** stop retries from multiplying load and arriving in waves.
- **Fallbacks** keep most of the product working while orders recovers.
- **Load shedding** (8.7) has the overloaded service reject excess work quickly instead of accepting everything and serving nothing.

**Check yourself:** A service has a 10-second timeout to a dependency whose caller gives the service 2 seconds. During a dependency slowdown, what happens to the work the service is doing after 2 seconds?

## Trade-offs

- **Short vs long timeouts:** short timeouts free resources quickly and keep failures contained, but cut off calls that would have succeeded, which then get retried, adding load. Long timeouts tolerate slow successes but let slowness pile up. Set them from measured percentiles and the caller's budget.
- **More retries vs fewer:** retries hide transient failures from users, but every retry is extra load, and under real overload they make things worse. Few attempts, one layer, a budget.
- **Circuit breaker sensitivity:** a breaker that trips easily protects resources but may cut off a dependency that was only briefly unhealthy; a reluctant one lets damage accumulate. Tune with minimum call counts and a failure-rate threshold, and prefer per-instance ejection where possible.
- **Fallback quality vs complexity:** every fallback is a second code path to build, test and keep correct, and stale or default data can mislead users (a stale stock count lets someone order an item that's sold out). Use fallbacks where wrong-but-available beats unavailable.
- **Hedging:** lower tail latency for a few percent more load, but only for idempotent reads, and harmful under overload.
- **Library vs mesh:** resilience logic can live in client libraries or in a service mesh (8.5). The mesh is uniform across languages; the library knows which operations are idempotent and what the fallback is. Either way, make sure retries don't happen in both.

## Numbers to Know

- Retry multiplication: attempts^layers. 3 attempts at 3 layers = 27 calls at the bottom.
- Typical retry policy: 2–3 total attempts, base backoff 50–100 ms, cap 1–2 seconds (longer for background work), full jitter.
- Retry budget: retries at most 10–20% of requests over a window.
- Circuit breaker defaults (typical): open at ≥50% failures with a minimum of 10–20 calls in the window; cool-down 5–30 seconds; a few trial calls in half-open.
- Hedging: send the hedge after about the p95 latency; costs a few percent extra requests. "The Tail at Scale": p99.9 from 1,800 ms to 74 ms for 2% more requests.
- Little's law: in-flight = rate × latency. 1,000 req/s × 5 s = 5,000 concurrent requests.

## Gotchas

- **Retries at every layer.** Three layers each making 3 attempts send 27 calls to the failing service for one user request, at the moment it's least able to cope. Retry at one layer, fail fast elsewhere, and cap retries with a budget.
- **Retries without jitter.** Clients that fail together and back off by the same fixed delays retry together, in synchronized waves that keep knocking the service over. Randomize every backoff (full jitter).
- **No timeout, or one longer than the caller's.** Without a timeout, a slow dependency holds threads and connections until the service runs out; a timeout longer than the caller's means doing work nobody is waiting for. Every call gets a timeout derived from the dependency's latency and bounded by the propagated deadline.
- **Retrying non-idempotent operations** after a timeout, duplicating payments or orders. Use idempotency keys (7.6).
- **Retrying 4xx errors,** which fail the same way every time.
- **A fallback that depends on the thing that failed,** or that's more expensive than the primary path (a cache fallback that hits the database).
- **Untested fallbacks,** first run during a real outage.
- **One shared pool for all dependencies,** so the slowest one takes all the capacity.

**Check yourself:** Your API retries calls to the orders service 3 times, and the orders service retries its database calls 3 times. The database starts failing. How many database calls does one API request cause, and what would you change?

## Interview Questions

**Q (High): How do you set timeouts across a chain of services?**

Answer: Every remote call has a connect timeout and a request timeout. The request timeout is set a little above the dependency's measured p99 or p99.9, so it cuts off only stuck calls. And it must fit within the caller's budget: the entry point sets a deadline for the whole request and passes the remaining time down with each call (gRPC deadlines, or a header for HTTP). Each service bounds its outgoing timeouts by the remaining budget, and skips work it can't finish in time. That way no service keeps working on a request whose caller has already given up.

The trap: "use the library default" or a generous 30 seconds everywhere: no timeout, or one longer than the caller's, so slow calls pile up and work continues after nobody is waiting.

**Q (High): How should a client retry failed calls?**

Answer: Only for transient failures (connection errors, 503, 429 after `Retry-After`, timeouts on idempotent calls), and only for idempotent operations or those carrying an idempotency key. Use a small number of attempts (2–3), exponential backoff with full jitter, and never past the propagated deadline. Retry at one layer of the call chain only, and cap retries across all requests with a budget, say 10% of traffic, so a real outage doesn't triple the load on a failing service.

The trap: "retry three times, one second apart": retries without jitter, so clients that failed together retry together in synchronized waves.

**Q (High): Three layers of services each retry 3 times. What's the problem?**

Answer: Retries multiply: each attempt at the top layer causes 3 at the next, each of which causes 3 more, so one user request can cause 27 calls to the bottom service, and timeouts stack, so the user waits far longer than any single timeout. This happens exactly when the bottom service is failing, often from overload, so the retries make it worse and can keep it down after the original cause has gone. The fix is to retry at a single layer, have the others fail fast (and signal "don't retry" upstream), and add retry budgets.

The trap: "each layer retrying makes each layer more robust": retries at every layer, where three layers of three attempts is 27 calls.

**Q (High): Explain the circuit breaker pattern.**

Answer: A wrapper around calls to a dependency with three states. Closed: calls pass through and failures (timeouts, 5xx, connection errors, not 4xx) are counted over a sliding window. When the failure rate crosses a threshold with enough calls to be meaningful, it opens: calls fail immediately or go to a fallback, without touching the dependency, which frees the caller's threads and gives the dependency room to recover. After a cool-down it goes half-open and lets a few trial calls through; success closes it, failure opens it again. It's per dependency, sometimes per instance or endpoint.

The trap: tripping on client errors (4xx), or with no minimum call count, so a few failures at low traffic cut off a healthy dependency.

**Q (High): What is a cascading failure, and how do you prevent one?**

Answer: A failure that spreads from one component to the services that depend on it, and from them onwards. Typically a dependency slows down; callers' threads and connections fill up waiting; the callers become slow for everything; their callers do the same; retries multiply load; synchronized retries hit in waves; and the system stays down even after the trigger is fixed. Prevention: timeouts with deadline propagation, bulkheads per dependency, circuit breakers, retries at one layer with jitter and budgets, fallbacks for optional dependencies, and load shedding so overloaded services reject excess quickly rather than collapsing.

The trap: treating slow dependencies as less dangerous than dead ones, when slow ones are what exhaust resources.

**Q (Medium): The recommendations service is slow. How do you stop it from taking down the product page?**

Answer: Treat it as optional. Call it in parallel with the required calls, with a short timeout (say 150 ms, within the page's deadline), through a bulkhead that caps concurrent calls to it so it can't take all the workers, and behind a circuit breaker that stops calling it while it's failing. On timeout, open circuit or a full bulkhead, fall back to cached or generic popular items, or omit the section. The page renders without it.

The trap: a fallback that calls something equally expensive, or one shared pool where slow recommendation calls block everything.

**Q (Medium): What is a bulkhead, and where would you use one?**

Answer: Isolating resources so a problem in one area can't consume capacity needed elsewhere, like watertight compartments in a ship. In practice: separate connection pools and concurrency limits per downstream dependency; separate worker pools for interactive and batch work; per-tenant limits so one customer can't use everything; and separate deployment cells so a bad release or poison request affects a fraction of users. When a bulkhead is full, reject immediately instead of queueing.

The trap: one shared thread or connection pool for every dependency, so the slowest one uses it all.

**Q (Medium): What is a retry budget, and why isn't a max-attempts limit enough?**

Answer: A max-attempts limit caps retries per request: with 3 attempts, a full outage still triples the traffic sent to the failing service. A retry budget caps retries across all requests, as a fraction of normal traffic, for example 10%. During brief blips there's plenty of budget for the few retries needed. During an outage, when every call fails, the budget runs out quickly and the client stops retrying, so the dependency sees at most about 1.1 times its normal load and can recover.

The trap: assuming a per-request attempt limit protects the dependency during a full outage.

**Q (Medium): When should you use hedged requests?**

Answer: When tail latency comes from occasional slow replicas (GC pauses, noisy neighbours), for idempotent reads that can be served by more than one replica. Send the request to one replica, and if it hasn't answered after roughly the p95 latency, send it to a second and use the first answer, cancelling the other. It costs a few percent of extra requests and can cut p99.9 dramatically; Google reported 1,800 ms to 74 ms for 2% more requests. Don't hedge writes, and turn hedging off under overload, when it only adds load.

The trap: sending every request twice from the start, which doubles load.

**Q (Low): How do you choose between failing open and failing closed when a dependency is down?**

Answer: By what's worse: being unavailable, or doing something you shouldn't. A rate limiter or a recommendation service failing open (allow the request, skip the feature) keeps the product working with little risk. An authorization check, fraud check or payment verification failing open could let attackers through or ship goods unpaid, so those fail closed, perhaps with a degraded path such as queueing the order for review. Decide per dependency in advance, document it, and monitor how often the fallback is used.

The trap: making no decision, so the behavior during an outage is whatever the error-handling code happens to do.

## Self-Assessment

- [ ] Set timeouts from latency percentiles and propagate deadlines through a call chain.
- [ ] Write a retry policy with exponential backoff, full jitter, a deadline and a budget, and explain why it runs at one layer (the 27-call arithmetic).
- [ ] Implement a circuit breaker with closed, open and half-open states.
- [ ] Apply bulkheads per dependency, per workload and per tenant.
- [ ] Design fallbacks for optional dependencies and decide fail open vs fail closed.
- [ ] Explain how a cascading failure unfolds and which pattern breaks each step.

## Links

- **Builds on:** [2.9 Failure models](../phase-02-fundamentals/09-failure-models.md), [3.4 Latency and throughput](../phase-03-non-functional/04-latency-and-throughput.md)
- **Deeper in:** [8.7 Backpressure and load shedding](07-backpressure-and-load-shedding.md)
- **Used in:** [11.11 Notification system](../phase-11-design-problems/11-notification-system.md)
- **Next:** [8.7 Backpressure and load shedding](07-backpressure-and-load-shedding.md)
