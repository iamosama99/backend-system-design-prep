# 7.3 Time and Ordering

## Quick Reference

| | |
|---|---|
| Wall clocks | Time of day, synced by NTP. Drift, skew between machines (milliseconds to seconds) and jumps (NTP steps, leap seconds, manual changes). Fine for display, unsafe for ordering events across machines |
| Monotonic clocks | Only ever move forward, meaningless across machines. Use them for durations and timeouts |
| Logical clocks | Lamport timestamps give an order consistent with causality; vector clocks also detect concurrent events; hybrid logical clocks combine both with physical time in 64 bits |
| TrueTime | Spanner's clock API returns an interval [earliest, latest]; waiting out the uncertainty before committing gives timestamps that match real-time order |
| Biggest trap | Ordering events from different machines by their wall-clock timestamps, including last-write-wins, which silently drops writes when clocks are skewed |

## What Is This?

Distributed systems constantly need to know what happened first: which of two writes to keep, whether a message was sent before or after a deletion, which order to replay events in, whether a lease has expired. On one machine, the answer comes from a single clock or the order operations ran in. Across machines, there is no shared clock, and each machine's clock is slightly wrong in its own way.

This topic covers the kinds of clocks available and what each can be trusted for:

- **Physical clocks:** the wall clock (time of day) and the monotonic clock (elapsed time).
- **Logical clocks:** counters that track the order of events without relying on time at all: Lamport timestamps and vector clocks.
- **Hybrids and bounded clocks:** hybrid logical clocks, which stay close to physical time but respect causality, and Spanner's TrueTime, which makes clock uncertainty explicit.

## Why Does It Exist?

Because wall clocks on different machines disagree, and they move in ways that break ordering:

- **Drift.** A server's quartz oscillator runs slightly fast or slow, commonly by tens of parts per million. At 20 ppm, that's about 1.7 seconds a day if nothing corrects it. Drift changes with temperature and load.
- **Skew.** NTP corrects drift by syncing with time servers, but only to within its measurement error: commonly around a millisecond inside a data center, tens of milliseconds over the internet, and much worse when the network is congested or the NTP server is misconfigured. Two machines can disagree by more than the time between two events.
- **Jumps.** If a clock is too far off, NTP **steps** it (by default, ntpd steps when the offset exceeds 128 ms), and time jumps forward or **backward**. Operators set clocks by hand. Virtual machines are paused and resumed. Leap seconds add a repeated second, which has crashed systems: in 2012 a Linux kernel bug triggered by a leap second livelocked servers at several large sites, and on 1 January 2017 a leap second made a time difference in Cloudflare's DNS software negative, which crashed it. Google and AWS now smear leap seconds over a day instead of inserting them all at once.

The consequence: a timestamp from machine A and a timestamp from machine B can't reliably tell you which event happened first. When they're used to order writes, as in last-write-wins conflict resolution, a write that happened later in real time can be discarded because it came from a machine whose clock was behind (2.9 covers clock faults as a failure mode).

Logical clocks exist because most of the time, systems don't need to know *when* things happened, only *what came before what*. That can be tracked exactly with counters, without trusting any clock.

**Check yourself:** Server A's clock is 300 ms fast. A user deletes a comment through server A, and 100 ms later (in real time) another user edits that comment through server B, whose clock is correct. Using timestamps to order them, which operation appears to happen first?

## How It Works

### Wall clocks versus monotonic clocks

Operating systems provide two kinds of clock:

- **Wall clock** (`Date.now()` in JavaScript, `CLOCK_REALTIME`, `System.currentTimeMillis()`): the current date and time. Comparable between machines (roughly), so it's what you show users and record in logs. But it can jump backwards or forwards at any moment.
- **Monotonic clock** (`performance.now()` or `process.hrtime.bigint()` in Node.js, `CLOCK_MONOTONIC`, `System.nanoTime()`): time since some arbitrary point, such as boot. It never goes backwards, and NTP may adjust its rate slightly but doesn't step it. Its absolute value means nothing, and it can't be compared across machines.

Use the monotonic clock for durations, timeouts, rate limiting windows on one machine, and lease countdowns. Use the wall clock only for timestamps people read and for coarse expiry where a few seconds of error is harmless.

```typescript
// Wrong: if NTP steps the clock backwards mid-request, latency comes out negative or huge.
const start = Date.now();
await handle(req);
metrics.record("latency_ms", Date.now() - start);

// Right: monotonic clock, unaffected by clock adjustments.
const t0 = process.hrtime.bigint();
await handle(req);
metrics.record("latency_ms", Number(process.hrtime.bigint() - t0) / 1e6);
```

The Cloudflare outage was this bug: a duration computed from wall-clock readings came out negative during the leap second and was passed to a function that required a positive number. Go added monotonic readings to its time values later that year for this reason.

### Happened-before

Lamport (1978) defined the relationship that logical clocks track. Event a **happened before** event b (written a → b) if:

- a and b are on the same process and a came first; or
- a is sending a message and b is receiving that message; or
- there's a chain of such steps from a to b.

If neither a → b nor b → a, the events are **concurrent**: neither could have influenced the other. Concurrency here isn't about real time; two events a minute apart are concurrent if no message connected them.

This is the order that matters for correctness. If a user reads a post and then replies, the reply depends on the post and must be ordered after it. If two users edit the same field without seeing each other's edit, those edits are concurrent, and something has to resolve them.

### Lamport timestamps

Each process keeps a counter:

1. Before each local event, increment the counter.
2. When sending a message, increment and attach the counter.
3. When receiving a message with counter m, set the counter to max(local, m) + 1.

```typescript
class LamportClock {
  private t = 0;
  tick(): number { return ++this.t; }                            // local event or send
  receive(remote: number): number { this.t = Math.max(this.t, remote) + 1; return this.t; }
}
```

```mermaid
sequenceDiagram
  participant A as Process A
  participant B as Process B
  participant C as Process C
  Note over A: a1 (L=1)
  A->>B: msg (L=2)
  Note over B: receive: max(0,2)+1 = 3
  Note over C: c1 (L=1)
  B->>C: msg (L=4)
  Note over C: receive: max(1,4)+1 = 5
```

The guarantee: if a → b, then L(a) < L(b). So sorting by Lamport timestamp never puts an effect before its cause. Breaking ties by process ID gives a **total order** every node agrees on, which is enough for things like a replicated log or a fair order of lock requests.

The limit: the converse doesn't hold. L(a) < L(b) doesn't mean a happened before b; they may be concurrent. Lamport timestamps can't detect concurrency, so they can't tell "this write replaced that one" from "these two writes conflict".

### Vector clocks

A vector clock keeps one counter per process. Process i increments its own entry on each event, attaches the whole vector to messages, and on receipt takes the element-wise maximum, then increments its own entry.

Comparing two vectors V and W:

- V ≤ W in every entry, and they differ: V happened before W.
- W ≤ V in every entry: W happened before V.
- Some entries bigger in V and some bigger in W: the events are **concurrent**.

```typescript
type VClock = Record<string, number>;

function compare(a: VClock, b: VClock): "before" | "after" | "equal" | "concurrent" {
  let aBigger = false;
  let bBigger = false;
  for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
    const x = a[k] ?? 0;
    const y = b[k] ?? 0;
    if (x > y) aBigger = true;
    if (y > x) bBigger = true;
  }
  if (aBigger && bBigger) return "concurrent";
  if (aBigger) return "after";
  if (bBigger) return "before";
  return "equal";
}

function merge(a: VClock, b: VClock): VClock {
  const out: VClock = { ...a };
  for (const [k, v] of Object.entries(b)) out[k] = Math.max(out[k] ?? 0, v);
  return out;
}
```

This is what Dynamo-style stores use (in the form of **version vectors**, one entry per replica rather than per client) to decide whether a new write supersedes the stored one or must be kept alongside it as a sibling (5.6, 7.10).

The cost is size: one entry per participant. With replicas as participants it stays small (3–5 entries); with clients as participants it can grow without bound, so systems prune old entries or use refinements such as dotted version vectors.

### Hybrid logical clocks

Logical clocks have no connection to real time, so you can't ask "show me the database as of 10:00". Physical clocks have the connection but break causality. **Hybrid logical clocks (HLC)** (Kulkarni and others, 2014) combine them.

Each HLC timestamp is a pair (l, c): l is the largest physical time this node has seen, from its own clock or from messages; c is a counter that orders events sharing the same l.

```typescript
class HybridClock {
  private l = 0; // physical component, ms
  private c = 0; // logical counter

  now(): [number, number] {                    // local event or send
    const pt = Date.now();
    if (pt > this.l) { this.l = pt; this.c = 0; } else { this.c++; }
    return [this.l, this.c];
  }

  receive([ml, mc]: [number, number]): [number, number] {
    const pt = Date.now();
    const l = Math.max(this.l, ml, pt);
    if (l === this.l && l === ml) this.c = Math.max(this.c, mc) + 1;
    else if (l === this.l) this.c++;
    else if (l === ml) this.c = mc + 1;
    else this.c = 0;
    this.l = l;
    return [this.l, this.c];
  }
}
```

Properties: if a → b then HLC(a) < HLC(b), like Lamport; l never drifts from physical time by more than the clock skew; and the pair fits in a 64-bit timestamp (for example, 48 bits of milliseconds and a 16-bit counter). CockroachDB, YugabyteDB and MongoDB (for causally consistent sessions) use hybrid clocks.

HLC doesn't make concurrent events from skewed machines come out in real-time order. CockroachDB handles that with a configured **maximum clock offset** (500 ms by default): a transaction reading a value whose timestamp is slightly in its future, within that uncertainty window, can't tell whether the write happened before it, so it restarts at a later timestamp. A node whose clock drifts too far from the others shuts itself down rather than risk violating consistency. The guarantee depends on NTP keeping clocks within that bound.

### TrueTime and commit wait

Google's Spanner takes the other approach: make the clock's uncertainty explicit and small. Each data center has GPS receivers and atomic clocks; servers sync with them frequently. The API `TT.now()` returns an interval [earliest, latest] guaranteed to contain the true time. The width, 2ε, was a few milliseconds in the original paper, and Google has since narrowed it.

To commit a transaction, Spanner:

1. Picks a commit timestamp s = `TT.now().latest`.
2. Waits until `TT.now().earliest > s`: the **commit wait**, about 2ε.
3. Only then makes the commit visible and acknowledges it.

```mermaid
sequenceDiagram
  participant T1 as Transaction 1
  participant TT as TrueTime
  participant T2 as Transaction 2 (starts after T1 commits)
  T1->>TT: now() = [100, 107]
  Note over T1: commit timestamp s = 107
  Note over T1: commit wait until earliest > 107
  T1->>TT: now() = [108, 115]
  Note over T1: visible, acknowledged
  T2->>TT: now() = [109, 116]
  Note over T2: its timestamp > 107: ordered after T1
```

After the wait, the true time is definitely past s, so any transaction that starts after T1 commits gets a larger timestamp. Timestamps therefore match real-time order across the whole database (**external consistency**, Spanner's name for strict serializability), and a read at any timestamp is a consistent snapshot. The price is the commit wait on every read-write transaction (partly hidden, because Spanner waits while the commit is still being replicated through Paxos), which is why the uncertainty must be kept small with dedicated time hardware. Cloud providers now offer similar bounded-error time (AWS's ClockBound library on top of its time sync service), and some databases use it.

### Choosing what to use

| Need | Use |
|---|---|
| How long something took, timeouts, local rate limits | Monotonic clock |
| Timestamps for humans, logs, coarse expiry | Wall clock (with NTP monitoring) |
| A total order of events everyone agrees on | A single sequencer (one leader assigns sequence numbers), a consensus log (7.4), or Lamport timestamps with tie-breaks |
| Detecting concurrent updates to keep both | Version vectors |
| Causal order plus "as of time T" queries | Hybrid logical clocks |
| Real-time order across a global database | Bounded clock uncertainty with commit wait (TrueTime-style), or a single timestamp oracle |

For many systems the simplest answer is a **single sequencer**: one node (a database primary, a Kafka partition leader, an exchange's matching engine) stamps every event with an increasing sequence number. Order is exact and nobody's clock matters. The cost is that throughput for that ordered stream is limited by one node, so ordering is usually needed per key or per partition rather than globally.

**Check yourself:** Two replicas each hold a version of a key, with version vectors {A: 3, B: 1} and {A: 2, B: 2}. Which version wins, and what should the store do?

## Trade-offs

- **Physical timestamps:** free, meaningful to humans, and supported everywhere, but they can't order events across machines reliably and they jump. Acceptable where an error of the clock skew is harmless (log display, cache expiry, "posted 5 minutes ago").
- **Lamport timestamps:** one integer, cheap, and consistent with causality, but can't detect concurrency and have no relation to real time.
- **Vector clocks:** detect concurrency exactly, at the cost of one entry per participant and the need to prune, and they still say nothing about real time.
- **Hybrid logical clocks:** causality plus closeness to physical time in 64 bits, but correctness against real-time order still depends on a bound on clock skew, enforced by configuration and self-checks.
- **TrueTime-style commit wait:** real-time ordering across a global database, at the cost of special time infrastructure and a wait of a few milliseconds on every commit.
- **A single sequencer:** exact and simple, but a throughput and availability bottleneck for each ordered stream; partition the stream to scale it.

## Numbers to Know

- Quartz drift: tens of parts per million. 20 ppm ≈ 1.7 s a day uncorrected.
- NTP accuracy: about a millisecond or better within a data center, tens of ms over the internet, worse under congestion.
- ntpd steps the clock rather than slewing it when the offset exceeds 128 ms; slewing changes the rate by at most 500 ppm (0.5 ms per second).
- PTP with hardware timestamping: sub-microsecond to microseconds of accuracy.
- Spanner's TrueTime uncertainty (original paper): ε of about 1–7 ms; commit wait about 2ε.
- CockroachDB's default maximum clock offset: 500 ms.
- Leap seconds have been inserted 27 times since 1972, the last at the end of 2016; they're due to be abolished by 2035.

## Gotchas

- **Ordering events from different machines by timestamp.** Skew of a few milliseconds is normal, and seconds is possible; two events closer together than the skew can come out in the wrong order, including an effect before its cause. Use a sequencer, a log with sequence numbers, or logical clocks when order matters.
- **Last-write-wins with skewed clocks silently dropping writes.** If replica clocks disagree, a write that came later in real time can carry an earlier timestamp and lose. Nothing errors; the write just disappears. Use LWW only for data where losing a concurrent write is acceptable, and use version vectors or merges otherwise (7.10).
- **Measuring durations with the wall clock.** An NTP step or leap second makes the result negative or huge, breaking timeouts, retries and metrics. Use the monotonic clock.
- **Assuming NTP is working.** A misconfigured or unreachable time server lets a machine drift for days. Monitor clock offset and alert on it, especially where a system's correctness depends on a skew bound.
- **Leases and expiries checked on different machines' wall clocks.** If the lock server grants a 10-second lease by its clock, and the client checks it by its own, skew eats into the lease (7.5).
- **Vector clocks with one entry per client,** growing without bound.

**Check yourself:** Which clock should a lock client use to decide that its 10-second lease has 2 seconds left, and why should it give up the lock earlier than that?

## Interview Questions

**Q (High): You have logs from 20 services, each with timestamps. Can you sort them by timestamp to see the order things happened?**

Answer: Only approximately. Each machine's clock is skewed by up to milliseconds normally, more when NTP is struggling, and clocks can step backwards, so events closer together than the skew may appear in the wrong order, even a response before its request. For debugging, that's usually tolerable if you know it. For causal order, propagate context: a trace ID with parent span IDs (9.5) records which call caused which, regardless of clocks. For systems that must process events in order, have one component assign sequence numbers (a log partition, a database sequence) or use logical clocks, rather than sorting by wall-clock time.

The trap: ordering events from different machines by timestamp, as if clocks were synchronized exactly.

**Q (High): A user renames a project, then 100 ms later renames it again. The two requests hit different servers, and the second server's clock is 300 ms behind the first. The store stamps writes with the server's time and keeps the highest timestamp. What does the user end up with?**

Answer: The first name. The second write happened later in real time but carries a timestamp about 200 ms earlier, so last-write-wins keeps the first write and silently discards the second. Both requests returned success, and nothing logs an error. These writes aren't even concurrent: the user saw the first response before sending the second, so there is a causal order, and the timestamps just don't reflect it. Fixes: let one node order writes per record (a leader or a home region, so one clock or a sequence number decides); have the client send back the version it last saw and make the write conditional on it; or stamp with a hybrid logical clock that the client carries between requests, so the second write's timestamp must exceed the first. Monitoring clock offset only narrows the window.

The trap: "NTP keeps the clocks within a few milliseconds, so the latest timestamp is the latest write." Skew of hundreds of milliseconds happens, and when it does, last-write-wins drops writes with no error.

**Q (Medium): What's wrong with measuring request latency as `Date.now() - start`?**

Answer: `Date.now()` reads the wall clock, which NTP can step backwards or forwards, and which leap seconds and manual changes can move. A step during a request gives a negative or hugely inflated duration, which corrupts metrics and can break timeouts and retry logic: a negative duration passed to code expecting a positive one crashed Cloudflare's DNS service on 1 January 2017, during the leap second added at the end of 2016. Use the monotonic clock (`performance.now()`, `process.hrtime.bigint()`), which only moves forward and isn't stepped.

The trap: measuring durations with the wall clock.

**Q (Medium): Compare Lamport timestamps and vector clocks. What can each tell you?**

Answer: Lamport timestamps are a single counter per process, bumped on each event and set to max(local, received) + 1 on receiving a message. If a happened before b, a's timestamp is smaller, so sorting by them respects causality, and adding a process ID as tie-break gives a total order. But a smaller timestamp doesn't imply happened-before: they can't detect concurrency. Vector clocks keep one counter per process and compare element-wise: if one vector is less than or equal in every entry, it happened before; if each is bigger somewhere, the events are concurrent. That's what a store needs to decide whether to overwrite a version or keep both as siblings. The cost is one entry per participant.

The trap: claiming Lamport timestamps can tell you two events were concurrent.

**Q (Medium): How does Spanner's TrueTime give globally consistent transaction order?**

Answer: TrueTime returns an interval guaranteed to contain the true time, kept narrow (a few milliseconds) by GPS and atomic clocks in every data center. A read-write transaction takes its commit timestamp from the top of the interval, then waits until the bottom of the interval has passed that timestamp before making the commit visible. After that wait, the true time is definitely later than the commit timestamp, so any transaction that starts afterwards gets a bigger timestamp. Commit timestamps therefore match real-time order across the whole database, and a snapshot read at any timestamp is consistent. The cost is the commit wait, about twice the uncertainty, on every read-write transaction.

The trap: saying Spanner "has perfectly synchronized clocks". It has bounded uncertainty and waits it out.

**Q (Low): What is a hybrid logical clock, and why do databases like CockroachDB use one?**

Answer: An HLC timestamp is a physical time plus a logical counter. Each node takes the maximum of its own clock and any timestamp it receives, and uses the counter to order events with the same physical part. So HLC timestamps respect causality like Lamport timestamps, stay within the clock skew of real time, and fit in 64 bits, which supports "as of time T" snapshot reads. Without TrueTime hardware, CockroachDB also assumes a maximum clock offset (500 ms by default): a read that finds a value timestamped within that window of its own time restarts at a later timestamp, because it can't tell which came first, and a node whose clock drifts beyond the bound shuts itself down.

The trap: assuming HLC removes the dependence on clock synchronization. Real-time guarantees still rely on the skew bound holding.

**Q (Low): A stock exchange must process orders in the exact order they arrive. Would you use timestamps from the gateway servers?**

Answer: No. Gateways' clocks are skewed relative to each other, so two orders arriving microseconds apart at different gateways could be ordered wrongly, which is unfair and possibly illegal. Exchanges route all orders for an instrument through a single sequencer that assigns a strictly increasing sequence number as each order is received; the matching engine processes them in sequence order (11.28). The sequencer is a single point of failure, so it's replicated with a consensus or primary-backup scheme that preserves the sequence. Throughput limits are handled by partitioning instruments across sequencers, since order only matters within an instrument.

The trap: relying on synchronized timestamps where exact order matters, instead of one sequencer per ordered stream.

## Self-Assessment

- [ ] Explain drift, skew and clock jumps, and why wall-clock timestamps from different machines can't be used to order events.
- [ ] Say which clock to use for durations, display timestamps and ordering, and why.
- [ ] Implement Lamport timestamps and explain what they guarantee and what they don't.
- [ ] Compare two vector clocks and say whether the events are ordered or concurrent.
- [ ] Explain how hybrid logical clocks and TrueTime's commit wait each relate timestamps to real time.
- [ ] Choose between a single sequencer, logical clocks and bounded physical clocks for a given ordering problem.

## Links

- **Builds on:** [2.9 Failure models](../phase-02-fundamentals/09-failure-models.md)
- **Deeper in:** [7.4 Consensus and leader election](04-consensus-and-leader-election.md), [7.10 Conflict resolution and repair](10-conflict-resolution-and-repair.md), [7.5 Distributed locks](05-distributed-locks.md)
- **Used in:** [11.28 Stock exchange](../phase-11-design-problems/28-stock-exchange.md)
- **Next:** [7.4 Consensus and leader election](04-consensus-and-leader-election.md)
