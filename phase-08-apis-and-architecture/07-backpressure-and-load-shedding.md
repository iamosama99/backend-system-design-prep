# 8.7 Backpressure and Load Shedding

## Quick Reference

| | |
|---|---|
| The problem | When work arrives faster than it can be served, queues grow without limit, latency climbs until everything times out, and the system serves nobody |
| Bounded queues | Every queue has a maximum size (or maximum wait); when it's full, new work is rejected immediately instead of waiting to fail |
| Backpressure | Telling the sender to slow down: 429 or 503 with `Retry-After`, a blocked or rejected enqueue, a consumer that pulls only what it can handle |
| Shedding and degradation | Deliberately drop some work so the rest succeeds, lowest priority first and as early as possible; make each request cheaper with stale data, simpler responses or features turned off |
| Biggest traps | Unbounded queues ("we'll catch up"); autoscaling as the only plan for spikes; shedding load at random instead of by priority |

## What Is This?

Every system has a maximum rate at which it can do work. **Backpressure** and **load shedding** are what a system does when more work arrives than that.

- **Backpressure** pushes the problem back to the sender: "I'm full, slow down." The sender then waits, retries later, or passes the signal further back.
- **Load shedding** drops work on purpose: when the system can't serve everything, it rejects some requests quickly so it can serve the rest properly.
- **Graceful degradation** makes each request cheaper, so more of them fit: stale data instead of fresh, fewer results, optional features turned off.

All three replace an uncontrolled failure, where everyone gets a timeout, with a controlled one, where some get a fast "try later" and the rest get served.

## Why Does It Exist?

Because overload doesn't degrade gracefully on its own. It collapses.

Suppose a service can process 1,000 requests per second, and 1,200 arrive. The extra 200 per second wait in a queue. After 10 seconds, there are 2,000 waiting; after a minute, 12,000. A new request now waits 12 seconds before it starts, so it times out on the client's side (say after 2 seconds). But the server doesn't know that: it eventually takes the request off the queue and processes it anyway, spending capacity on a response nobody will read. Clients that timed out retry, adding more requests to the queue.

The result is **congestion collapse**: the server stays 100% busy, but its **goodput**, the work that actually reaches a waiting client in time, falls towards zero.

```mermaid
graph LR
  A[Arrivals > capacity] --> B[Queue grows]
  B --> C[Wait time exceeds client timeouts]
  C --> D[Server works on abandoned requests]
  C --> E[Clients retry]
  E --> A
  D --> F[Goodput near zero at 100% CPU]
```

Spikes are normal: a push notification sent to millions of users, a sale going live, a celebrity post, a retry storm after a blip, a large customer's batch job, a dependency that slows down and holds requests longer. Capacity planning (4.4) and autoscaling help with steady growth, but the first minutes of a spike are always handled by whatever the system does when it's full.

**Check yourself:** With an unbounded queue, a service at 120% load serves every request eventually. Why is that worse than rejecting 20% of requests immediately?

## How It Works

### Little's law and queue sizing

For a stable system, **requests in the system = arrival rate × time each spends in it** (L = λW). It gives two useful rules:

- A queue is only a buffer for **short bursts**. If arrivals exceed capacity for long, no queue size helps: the queue just grows until something breaks.
- The queue's maximum length should come from a latency target. If the service processes 1,000 requests per second and requests can afford to wait at most 200 ms in the queue, the queue should hold at most about 200. Anything that would wait longer is better rejected now than served late.

### Bounded queues

Every queue in the path gets a limit: request queues in web servers, thread pool work queues, in-memory buffers between stages, connection pool wait queues, message queues (5.11).

When the queue is full, the system must do something with new work, and the choice is a design decision:

| On full | Effect | Use for |
|---|---|---|
| Reject the new item | Fast failure; sender can retry later or elsewhere | Online requests (return 503 or 429) |
| Block the sender | Pushes backpressure up to the producer | In-process pipelines, producers you control |
| Drop the oldest item | Keeps the freshest data | Metrics, position updates, where newer data supersedes older |
| Spill to durable storage | Absorbs a longer burst | Ingestion pipelines with a downstream catch-up plan |

Two refinements make queues behave much better under overload:

- **Drop by age, not only by length.** Each request carries its deadline (8.6). When a worker takes a request from the queue and its deadline has passed or is too close, discard it without doing the work. Facebook described using a CoDel-style controller for this: if requests have been waiting longer than a short target for a sustained period, the queue's timeout shrinks so stale work is dropped.
- **Serve newest first under overload (adaptive LIFO).** In a normal FIFO queue, overloaded servers serve the oldest requests, the ones most likely to have already timed out. Switching to LIFO when the queue is long serves requests that still have time left, while the oldest are dropped. Facebook used this in combination with CoDel.

```typescript
type Job = {
  deadline: number;
  priority: 0 | 1 | 2; // 0 = most important
  run: () => Promise<void>;
  reject: (reason: "evicted" | "expired") => void; // answers the waiting caller (503 + Retry-After)
};

class BoundedQueue {
  private items: Job[] = [];
  constructor(private readonly maxSize: number) {}

  offer(job: Job): boolean {
    if (this.items.length < this.maxSize) {
      this.items.push(job);
      return true;
    }
    // Full: make room only by evicting something less important than the new job.
    const worst = this.items.reduce((w, j, i) => (j.priority > this.items[w].priority ? i : w), 0);
    if (this.items[worst].priority > job.priority) {
      const [evicted] = this.items.splice(worst, 1, job);
      evicted.reject("evicted"); // its caller gets a fast 503 instead of waiting until it times out
      return true;
    }
    return false; // caller returns 503 with Retry-After
  }

  take(): Job | undefined {
    const now = Date.now();
    // Drop anything whose caller has given up (or nearly), without doing its work.
    const live: Job[] = [];
    for (const j of this.items) {
      if (j.deadline - now > 10) live.push(j);
      else j.reject("expired"); // frees the handler holding the connection
    }
    this.items = live;
    return this.items.shift();
  }
}
```

### Signalling backpressure

How "slow down" is expressed depends on the interface:

- **HTTP:** `429 Too Many Requests` when a particular client is over its quota or rate limit (5.13); `503 Service Unavailable` when the service as a whole is overloaded. Both carry `Retry-After` (seconds or a date), so well-behaved clients wait instead of retrying immediately. Keep the rejection cheap: no database calls, no expensive logging, ideally decided before parsing the body.
- **gRPC:** `RESOURCE_EXHAUSTED` for quota and `UNAVAILABLE` for overload; clients back off.
- **Queues and logs:** a bounded queue rejects or blocks the producer. In a pull-based log like Kafka (5.12), consumers fetch at their own pace, so backpressure is natural: the consumer never takes more than it can handle, and the excess waits in the log as **consumer lag**. The log's retention is then the limit: if lag grows past it, data is lost. Monitor lag and alert well before that.
- **Streams in code:** most streaming libraries have backpressure built in. In Node.js, `write()` returns `false` when the destination's buffer is full, and the producer should wait for the `drain` event before writing more:

```typescript
import { Writable } from "node:stream";
import { once } from "node:events";

async function exportRows(rows: AsyncIterable<Row>, out: Writable) {
  for await (const row of rows) {
    if (!out.write(JSON.stringify(row) + "\n")) {
      await once(out, "drain"); // wait for the slow consumer instead of buffering everything in memory
    }
  }
  out.end();
}
```

- **TCP** itself does this with flow control: a slow receiver's window shrinks and the sender stops sending. It's why a server that stops reading from a socket eventually stalls the client.

Backpressure only works if senders respect it. Clients must honour `Retry-After`, back off exponentially with jitter (8.6), and limit retries; otherwise a 503 just triggers an immediate retry, and rejection itself becomes a load.

Even a cheap rejection costs the server something, and at ten times capacity the rejections alone can saturate it. **Client-side adaptive throttling**, described in Google's SRE book, moves the rejection to the client. Each client tracks, over the last couple of minutes, how many requests it sent and how many the backend accepted, and rejects new requests locally, without sending them, with probability max(0, (requests − K × accepts) / (requests + 1)), where K is typically 2. While the backend accepts everything, nothing is throttled; as it starts rejecting, clients stop sending most of the traffic that would have been rejected anyway.

### Load shedding by priority

When a service has to drop work, what it drops matters more than how much. Shedding at random drops checkout requests as readily as prefetches.

Give every request a **priority** (or criticality) and shed from the bottom up:

| Priority | Examples | Shed |
|---|---|---|
| Critical | Checkout, payments, login, a user's direct action | Last; only when nothing else is left |
| Normal | Browsing, search, viewing a page | When load passes a high threshold |
| Sheddable | Recommendations, analytics events, prefetches, thumbnails | First |
| Background | Batch jobs, reindexing, retries, cache warming | As soon as load rises |

Google's SRE book describes criticality values carried on every RPC (`CRITICAL_PLUS`, `CRITICAL`, `SHEDDABLE_PLUS`, `SHEDDABLE`) and propagated to downstream calls, so a backend knows whether it's serving a user waiting on checkout or a batch job.

Further rules:

- **Shed early and cheaply.** Reject at the edge (load balancer, gateway) or at the very start of request handling, before authentication lookups, body parsing or database calls. A rejection that costs half as much as serving the request barely helps.
- **Shed on the right signal.** CPU alone is a poor trigger: a service blocked on a slow dependency can be overloaded at 30% CPU. Better signals are concurrency (requests in flight), queue length or queue wait time, and latency against target.
- **Protect in-progress work.** Prefer rejecting new sessions or new work over aborting a user's half-finished checkout.
- **Per-tenant fairness.** Shed the heaviest tenants first, so one customer's traffic spike doesn't push out everyone else (bulkheads, 8.6; quotas, 5.13).

```typescript
// Middleware: shed by priority as in-flight concurrency rises. Decided before any expensive work.
const LIMITS = { critical: 400, normal: 300, sheddable: 150, background: 50 } as const;
let inFlight = 0;

function loadShedder(req: Request, res: Response, next: () => void) {
  const priority = classify(req); // from the route, or a header propagated by upstream services
  if (inFlight >= LIMITS[priority]) {
    res.set("Retry-After", priority === "background" ? "60" : "2");
    return res.status(503).json({ error: "overloaded", retryable: true });
  }
  inFlight++;
  res.on("close", () => inFlight--);
  next();
}
```

### Admission control

Load shedding reacts when the service is already overloaded. **Admission control** decides, at the door, how much work to let in at all:

- **Rate limits and quotas** per client, API key or tenant (5.13): token buckets at the gateway.
- **Concurrency limits** per service instance: at most N requests in flight; the rest wait briefly or are rejected. A fixed N is hard to choose and goes stale as code and hardware change.
- **Adaptive concurrency limits** adjust N continuously, much like TCP congestion control: increase the limit while latency stays near its baseline, and cut it when latency rises, which signals queuing. Netflix's concurrency-limits library and Envoy's adaptive concurrency filter work this way.
- **Queue-based admission** for known spikes, such as a virtual waiting room for a ticket sale or flash sale (11.15, 11.17): users are admitted at the rate the backend can handle, and the rest see their place in line instead of errors.

### Why autoscaling isn't enough

Autoscaling adds capacity, but slowly compared to a spike:

1. **Detection:** metrics are averaged over a window (often 1–5 minutes) before the scaling rule fires.
2. **Provisioning:** a new VM takes one to several minutes to boot; a container starts in seconds only if a node with room already exists, otherwise a node must be added first.
3. **Warm-up:** the new instance must load code, fill caches, open connection pools and (for JIT runtimes) warm up before it's fully efficient. It may also overload its dependencies, such as the database, which can't autoscale.

So a spike that arrives in 10 seconds meets new capacity after several minutes. Something must handle those minutes, and that's backpressure, shedding and degradation. Autoscaling also has hard limits: account quotas, a database that doesn't scale horizontally, a downstream partner's rate limit. Practical measures:

- **Headroom:** run at 50–70% of capacity normally, so a spike has room.
- **Scheduled scaling** for known events (a sale, a broadcast, a marketing push).
- **Shedding and degradation** to bridge the gap until new capacity arrives.
- **Scale on leading signals** (request rate, queue length) rather than lagging ones (CPU averaged over 5 minutes).

### Degrading to reduce cost per request

When the service can't add capacity fast enough, it can make each request cheaper:

- **Serve stale data:** serve cached responses past their freshness (`stale-while-revalidate`, `stale-if-error` in HTTP caching, or a cache-first mode in the application). Slightly old prices or counts beat errors.
- **Turn features off:** feature flags or a "brownout" mode that disables expensive extras (recommendations, related items, live counters, personalization) under load, automatically or by an operator.
- **Reduce quality:** fewer search results, lower-resolution images, coarser aggregates, skipping a re-ranking step.
- **Defer work:** accept writes into a queue and process them later ("your review will appear shortly"), so the spike is absorbed by the queue and processed at a sustainable rate.

These must be prepared before the incident: flags wired in, fallbacks tested, and a clear list of what can be turned off in what order.

**Check yourself:** A service autoscales on 5-minute average CPU, and new instances take 3 minutes to become ready. Traffic triples in 30 seconds. What happens in the following 8 minutes if the service has no load shedding?

## Trade-offs

- **Reject vs queue:** queueing smooths short bursts with no user-visible error; rejecting keeps latency predictable and avoids serving abandoned requests. Queue only up to what fits the latency budget, and reject beyond it.
- **Block vs reject the producer:** blocking keeps every item and propagates backpressure, but can stall the producer's other work and spread a slowdown upstream; rejecting keeps the producer responsive but requires it to handle and retry failures.
- **FIFO vs LIFO under overload:** FIFO is fair when the system is healthy; LIFO serves requests that can still succeed when it's not. Adaptive LIFO switches only under pressure.
- **Static vs adaptive concurrency limits:** static limits are simple but wrong whenever the code, hardware or dependencies change; adaptive limits track the real capacity, but can oscillate and are harder to reason about.
- **Headroom vs cost:** spare capacity handles spikes without shedding, but costs money every hour it isn't used. Shedding and degradation let you run with less headroom.
- **Degradation vs correctness:** stale data and disabled features keep the service up but can show users outdated or incomplete information. Decide in advance which data may be stale (product descriptions) and which may not (account balances, stock for checkout).

## Numbers to Know

- Little's law: L = λW. 1,000 req/s with a 200 ms queuing budget means a queue of at most about 200.
- Overload growth: at 20% over capacity, a 1,000 req/s service accumulates 200 queued requests per second, 12,000 per minute.
- Autoscaling reaction: detection 1–5 minutes, VM boot 1–5 minutes, plus warm-up. Containers on existing nodes: seconds.
- Target utilization for spike headroom: about 50–70% of capacity.
- `Retry-After`: seconds (`Retry-After: 30`) or an HTTP date.
- Rejection cost should be a small fraction of serving cost; a rejection that costs as much as serving doesn't reduce load.

## Gotchas

- **Unbounded queues ("we'll catch up").** Under sustained overload, the queue grows until memory runs out or every request waits past its timeout, and the server spends its capacity on abandoned work. Bound every queue by a latency budget, and drop requests whose deadlines have passed.
- **Autoscaling as the only plan for spikes.** Detection, provisioning and warm-up take minutes; spikes take seconds, and databases and partner APIs don't autoscale. Keep headroom, scale ahead of known events, and shed and degrade to bridge the gap.
- **Shedding load at random instead of by priority.** Random rejection drops checkouts as readily as prefetches. Classify requests, propagate the priority downstream, and shed background and optional work first.
- **Expensive rejections,** such as authenticating and parsing a request before deciding to reject it.
- **Shedding on CPU alone,** missing overload caused by slow dependencies.
- **Clients that ignore `Retry-After`** and retry immediately, turning rejections into more load.
- **Consumer lag with no alert,** until it passes the log's retention and data is lost.

**Check yourself:** A flash sale opens at noon. Which of these would you have in place beforehand: scheduled scaling, a waiting room, priority shedding, feature flags for optional widgets? What does each cover that the others don't?

## Interview Questions

**Q (High): What happens when requests arrive faster than a service can handle them, and what should it do?**

Answer: Requests queue. With an unbounded queue, wait time grows without limit; soon every request waits longer than its client's timeout, the server spends its capacity on requests whose clients have gone, clients retry and add more load, and useful throughput falls towards zero even at 100% CPU. The service should bound its queues by a latency budget, reject excess quickly with 503 or 429 and `Retry-After`, drop queued requests whose deadline has passed, shed low-priority work first, degrade expensive features, and let autoscaling add capacity behind that protection.

The trap: unbounded queues, on the theory that the service will catch up.

**Q (High): Your plan for traffic spikes is autoscaling. What's missing?**

Answer: Time. Autoscaling waits for metrics to cross a threshold over a window, then provisions instances (minutes for VMs, longer if nodes must be added), which then need warm-up; spikes arrive in seconds. Some parts don't autoscale at all, like the primary database or a partner's API. Meanwhile, without protection, the existing instances collapse under the overload and may fail health checks, reducing capacity further. Add headroom, scheduled scaling for known events, scaling on leading signals, and load shedding and degradation to carry the minutes until capacity arrives.

The trap: autoscaling as the only plan for spikes.

**Q (High): How do you decide which requests to drop when you're overloaded?**

Answer: By priority. Classify requests: critical (checkout, payments, login), normal (browsing, search), sheddable (recommendations, prefetch, analytics), background (batch jobs, reindexing). Propagate the priority with downstream calls so backends know what they're serving. Shed from the lowest class up, with lower thresholds for less important classes, decided at the edge or at the start of handling so rejection is cheap. Within a class, shed the heaviest tenants first for fairness. Prefer rejecting new work over aborting work already in progress.

The trap: shedding load at random instead of by priority, so critical requests are dropped as often as optional ones.

**Q (Medium): How does a service signal backpressure to its callers?**

Answer: Over HTTP, 429 when a specific client exceeds its quota and 503 when the service is overloaded, both with `Retry-After`; over gRPC, `RESOURCE_EXHAUSTED` or `UNAVAILABLE`. In pipelines, a bounded queue blocks or rejects the producer, and stream APIs expose it directly (Node's `write()` returning false until `drain`). In pull-based systems like Kafka, consumers fetch only what they can handle and the backlog shows up as lag. For any of these to work, clients must honour the signal: back off with jitter, respect `Retry-After`, and cap retries. At heavy overload, clients can also throttle themselves, dropping requests locally in proportion to how many the backend has been rejecting.

The trap: signalling with a 500 or a timeout, which clients treat as a reason to retry immediately.

**Q (Medium): How big should a request queue be?**

Answer: Derived from latency, not memory. By Little's law, queue length is arrival rate times wait time, so a service processing 1,000 requests per second that can let requests wait at most 200 ms should queue about 200. Beyond that, a new request would wait longer than is useful, so reject it now. Also drop queued requests whose deadlines have passed, and consider serving newest first under overload. A queue absorbs short bursts; it can't fix sustained overload, however large it is.

The trap: making the queue large "to be safe", which only converts overload into latency and timeouts.

**Q (Medium): What is admission control, and how does an adaptive concurrency limit work?**

Answer: Admission control limits how much work enters a service in the first place: per-client rate limits and quotas at the gateway, and per-instance limits on requests in flight. A fixed concurrency limit is hard to set and goes stale. An adaptive limit adjusts continuously like TCP congestion control: it raises the limit while latency stays near the no-load baseline and lowers it when latency rises, because rising latency means requests are queuing. Requests beyond the limit are rejected or briefly queued. Netflix's concurrency-limits library and Envoy's adaptive concurrency filter are examples.

The trap: setting a static limit once from a load test and never revisiting it.

**Q (Low): A Kafka consumer can't keep up with its topic. Is that backpressure working or failing?**

Answer: Both, depending on how long it lasts. The pull model means the consumer is never overwhelmed: it takes what it can process, and the excess waits in the log, so the producer and broker are unaffected. But the backlog (consumer lag) means results are increasingly delayed, and if lag exceeds the topic's retention, unconsumed messages are deleted and lost. Monitor lag in time as well as messages, alert well before retention, and respond by adding consumers (up to the partition count), speeding up processing, or shedding low-value events.

The trap: treating a growing lag as harmless because nothing is erroring.

## Self-Assessment

- [ ] Explain congestion collapse and why unbounded queues lead to it.
- [ ] Size a queue from throughput and a latency budget using Little's law.
- [ ] Signal backpressure over HTTP, gRPC, queues and streams, and say what clients must do.
- [ ] Design priority-based load shedding that rejects cheaply at the edge.
- [ ] Explain why autoscaling lags spikes and what bridges the gap.
- [ ] List degradation options and decide which data may be served stale.

## Links

- **Builds on:** [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md), [8.6 Resilience patterns](06-resilience-patterns.md)
- **Used in:** [11.15 Ticketmaster](../phase-11-design-problems/15-ticketmaster.md), [11.17 Flash sale](../phase-11-design-problems/17-flash-sale.md)
- **Next:** [8.8 Event-driven architecture](08-event-driven-architecture.md)
