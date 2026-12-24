# 3.4 Latency and throughput

## Quick Reference

| | |
|---|---|
| Latency vs throughput | Time for one request to complete, vs requests completed per second |
| p50 / p99 / p999 | Median; 1% of requests are slower than p99; 0.1% are slower than p999 |
| Tail amplification | A request fanning out to N servers is as slow as the slowest; P(at least one hits its p99) = 1 − 0.99^N |
| Utilization (M/M/1) | Response time ≈ service time ÷ (1 − utilization): 5x at 80%, 10x at 90% |
| Hedged request | Send a duplicate after the p95 latency has passed; take whichever answers first (~5% extra load) |

## What Is This?

Latency is how long one request takes. Throughput is how many requests a system completes per second. They're related but not interchangeable — a system can have low average latency and still feel slow to real users, and a system can have high throughput while individual requests queue for a while to get it. Percentiles, not averages, are the tool for seeing what's actually true.

## Why Does It Exist?

A single "average latency" number hides exactly the information that matters: how bad is the *worst* common case, not just the typical one. At scale, "typical" stops being the experience most requests actually have in aggregate — if 1% of requests are slow, and a user's page load depends on 50 backend calls, that user is very likely to hit at least one of the slow 1%. This topic exists to give the vocabulary (percentiles, tail amplification, utilization) for reasoning about that precisely instead of hand-waving "it's usually fast."

**Check yourself:** If the average response time is 50ms, can you tell from that alone what fraction of users wait longer than 500ms?

## How It Works

### Percentiles: p50, p99, p999

A percentile is the value below which a given fraction of observations fall. p50 (median) is the point where half of requests are faster, half slower. p99 is the point where 99% of requests are faster — the remaining 1% are at least that slow, or slower. p999 (99.9th percentile) narrows further to the slowest 0.1%.

Averages are dominated by the bulk of fast requests and can look great even while a meaningful fraction of requests are badly slow — percentiles expose exactly that tail, which an average mathematically cannot.

```mermaid
graph LR
  A["Latency distribution: mostly fast, long tail of slow"] --> B["Average: pulled toward the fast bulk, looks fine"]
  A --> C["p99 / p999: exposes the slow tail directly"]
```

### Why averages hide problems

Imagine 1000 requests: 980 take 10ms, 20 take 2000ms. The average is (980×10 + 20×2000) / 1000 ≈ 50ms — looks fine. But p99 is 2000ms: 2% of users waited two full seconds, which the average completely conceals. Any system reporting only average latency is, by construction, hiding its worst user-facing behavior.

### Tail latency amplification under fan-out

If a single user-facing request fans out to many backend calls (e.g. a page assembling data from 50 microservices, or a search query hitting 100 shards) and must wait for *all* of them, the overall request is only as fast as its single slowest fan-out call. If each individual call has a 1% chance of being slow (hitting its own p99), the chance that *at least one* of 50 parallel calls is slow is much higher than 1% — roughly 1 − (0.99)^50 ≈ 39%. Fanning out amplifies tail latency into the common case, not the rare case. (Like 3.2's parallel formula, this assumes the calls are slow independently. When slowness has a shared cause, such as an overloaded shared dependency, slow calls come in clusters: fewer page loads are hit, but those that are see many slow calls at once, and retrying or hedging onto the same overloaded dependency doesn't help.)

Run it backwards to set backend targets: for the page's p99 to stay at X with 50-way fan-out, each backend must be at or under X for 0.99^(1/50) ≈ 99.98% of calls. In other words, the backend's p99.98 has to meet the page's p99 target. That's why large fan-out systems care about p999 and beyond on their leaf services.

Percentiles also can't be averaged. The mean of ten servers' p99s is not the fleet's p99: one bad server with a 2-second p99 hardly moves the mean. Aggregate by merging the latency histograms (or raw samples) and computing the percentile from the merged distribution.

```mermaid
graph TB
  R[User request] --> S1[Shard 1: p99 fast]
  R --> S2[Shard 2: p99 fast]
  R --> S3["Shard 3: hits its own p99, slow"]
  S1 --> J{Wait for all}
  S2 --> J
  S3 --> J
  J --> O["Overall request: slow, dragged down by shard 3"]
```

### Latency budgets

A latency budget allocates how much time each stage of a request path is allowed to take, summing to the overall target. If a page must respond in 200ms and it calls three services in sequence, each gets a slice of that 200ms (with margin for network overhead) — making it explicit, during design, which stage has to be fast and by how much, rather than discovering it in production after the overall target is missed.

A worked budget for a 200 ms p99 page:

| Stage | Budget | Notes |
|---|---|---|
| Edge, TLS and gateway | 20 ms | Connection already warm; mostly routing and auth checks |
| Profile and settings (in parallel) | 40 ms | The step waits for the slower of the two, so each needs a p99 well under 40 ms |
| Feed service | 60 ms | Reads a precomputed feed from cache |
| Ranking call from feed | 40 ms | Sequential after the feed fetch |
| Rendering and serialization | 20 ms | |
| Slack | 20 ms | Absorbs the parallel step being slower than either call's own p99 |

Sequential calls add up, and adding their p99s is pessimistic: it's rare for every stage to hit its own p99 on the same request, so the real p99 of the chain is usually below the sum. Parallel calls are the opposite. The step waits for the slower of the two, and the chance that either one exceeds its p99 is about 2%, so the step's p99 is worse than the larger of the two p99s. Budget parallel steps with extra margin, or budget them at a higher percentile. The table makes the design choices visible: if ranking can't hit 40 ms at p99, either it moves off the request path (rank ahead of time) or the page shows an unranked feed when ranking runs late.

### Queueing and latency near full utilization

As a system's utilization (fraction of capacity in use) approaches 100%, queueing theory says expected wait time doesn't rise linearly — it climbs steeply, approaching infinity as utilization approaches 1. The simplest model, M/M/1 (random arrivals, one server, random service times), gives average response time R = S ÷ (1 − ρ), where S is the service time with no queue and ρ is utilization:

| Utilization ρ | Response time as a multiple of S |
|---|---|
| 50% | 2x |
| 70% | 3.3x |
| 80% | 5x |
| 90% | 10x |
| 99% | 100x |

A pool of many servers sharing one queue (M/M/c) holds latency flatter for longer, then hits the same wall, which is why large pools can run hotter than a single server. Intuitively: at 50% utilization there's usually a free server ready for a new request; at 99% utilization, nearly every new request arrives to find everything busy and must wait for something else to finish first, and that wait compounds as more requests pile in behind it.

```mermaid
graph LR
  U1["Utilization 50%"] --> W1["Response time: 2x service time"]
  U2["Utilization 90%"] --> W2["Response time: 10x service time"]
  U3["Utilization 99%"] --> W3["Response time: 100x, unstable"]
```

This is why running infrastructure "efficiently" at near-100% utilization is a direct trade against latency stability — headroom isn't waste, it's what keeps latency from exploding under normal variance in arrival rate.

### Hedged requests

A technique for cutting tail latency specifically: send the same request to a second replica once the first has been outstanding longer than the p95 latency for that kind of request, take whichever response arrives first, and cancel the other. Because only about 5% of requests ever reach the p95 mark, hedging adds only about 5% extra load, yet it cuts the tail sharply, since a hedge only fires when the first attempt is already in the slow tail. Hedging at p50 would duplicate half of all requests. Two conditions: the request must be safe to run twice (reads, or idempotent writes, 7.6), and the loser should be cancelled so it stops using the backend.

**Check yourself:** Why does a request fanning out to 50 backend calls have a much higher chance of hitting a "slow" outcome than any single one of those calls does alone?

## Trade-offs

Chasing a better p999 costs real resources — more headroom (lower utilization), redundant hedged requests, or over-provisioning for the rare slow case. Most systems target a specific percentile appropriate to the use case (often p99, sometimes p999 for latency-sensitive paths) rather than trying to make every request uniformly fast, since squeezing the tail further has sharply diminishing returns. Hedged requests specifically trade additional load for reduced tail latency — worthwhile when tail latency matters more than raw resource efficiency, wasteful otherwise.

## Numbers to Know

- See 4.1 for base latency figures (memory, disk, network).
- Queueing behavior: M/M/1 response time = S ÷ (1 − ρ), so 2x at 50%, 5x at 80%, 10x at 90%. Pools of many servers keep latency flatter until higher utilization, which is why 60–80% is a common target, but every model hits the wall near 100%.
- Fan-out math: chance at least one of N independent calls misses its own 99th percentile ≈ 1 − 0.99^N — worth deriving live for a given N rather than memorizing. 50 calls: 39%; 100 calls: 63%.
- Hedging at p95 adds about 5% load.

## Gotchas

- Quoting averages as if they represent user experience — they systematically hide the tail, which is often where the complaints come from.
- Ignoring tail amplification when one request fans out to many servers — the overall request's effective latency distribution is worse than any individual backend's, and gets worse as fan-out width increases.
- Running servers near full utilization and expecting stable latency — queueing effects mean latency degrades non-linearly as utilization approaches capacity, well before the system is technically "overloaded."

**Check yourself:** A service's average latency is 40ms and hasn't changed, but user complaints about slowness have gone up. What metric would you check first, and why?

## Interview Questions

**Q (High): Why do percentiles matter more than averages when reasoning about latency at scale?**

Answer: An average is pulled toward the bulk of fast requests and can look fine even when a real fraction of requests are badly slow — by construction, it hides the tail. Percentiles (p99, p999) directly expose that tail: p99 says exactly how bad the slowest 1% of requests are. At scale, with enough requests and especially with fan-out (a page calling many backend services), a meaningful fraction of *users* will experience something in that tail, making it the more operationally relevant number even though it describes a smaller fraction of requests.

The trap: reporting or optimizing only average latency, which can stay flat or even improve while p99/p999 — and real user-perceived pain — gets worse.

**Q (High): A page assembles data from 50 backend calls in parallel and waits for all of them. Each call has a p99 of 100ms. Why might the overall page load miss its own 99th-percentile target even though every individual call meets its own?**

Answer: Because the overall request only completes once *all* 50 calls complete, its effective "miss" probability is the probability that *any one* of the 50 misses its p99 — roughly 1 − (0.99)^50 ≈ 39%, far higher than any single call's 1% miss rate. This is tail latency amplification under fan-out: the more calls a request depends on, the more likely at least one of them lands in its own slow tail, and that tail becomes the overall request's common case, not its rare one.

The trap: assuming a request's latency distribution is simply "the same as" its slowest typical dependency, instead of computing how fan-out compounds the chance of hitting at least one slow dependency.

**Q (High): Product wants the home page to load with a p99 under 300 ms. It calls an auth service, a profile service and a feed service, and the feed calls a ranking service. How do you check whether that's achievable?**

Answer: Build a latency budget along the critical path. Start with the fixed costs: network and TLS to the edge, the gateway, serialization. Then the calls: auth and profile can run in parallel with each other, so only the slower one counts; feed and ranking are sequential, so their times add. Assign each a p99 budget that sums to less than 300 ms with some slack, compare each against its measured p99, and look for the service that blows its share. Treat the two shapes differently. Summing the sequential stages' p99s is conservative, since every stage rarely hits its p99 on the same request. The parallel step is the risky one: waiting for the slower of auth and profile means the step exceeds the larger p99 about 2% of the time, so give it extra margin. Then confirm with a load test that measures the page's own p99. If the budget doesn't close, move work off the critical path (precompute the ranked feed), cache, or call in parallel.

The trap: summing averages. A budget built from mean latencies can look comfortable while the p99 of the combined path is far above target.

**Q (Medium): Why does latency rise sharply as a system approaches full utilization, rather than rising gradually in proportion to load?**

Answer: Queueing effects: at low utilization, an arriving request usually finds a free resource immediately. As utilization climbs, an increasing fraction of arriving requests find everything busy and must wait in a queue — and because arrivals are variable (not perfectly even), that queue compounds, since a burst of arrivals can't be absorbed when there's no spare capacity to catch up with. Near 100% utilization, expected wait time grows steeply, approaching unbounded as utilization approaches 1, which is a non-linear relationship, not a gradual one.

The trap: provisioning a system to run at very high average utilization "for efficiency" without accounting for the fact that latency, not just throughput, degrades sharply as that happens — especially under any variance in arrival rate.

**Q (Medium): How are latency, throughput and concurrency related?**

Answer: Little's Law: the average number of requests in the system equals throughput × average time in the system. A service handling 1,000 requests per second with 50 ms average latency has about 50 requests in flight at any moment. This tells you how many workers, threads or connections you need (2.7), and it explains why latency and throughput are linked under load: if the service can only hold 50 requests in flight and latency rises to 100 ms because a dependency slowed down, its maximum throughput halves to 500 per second, and the excess queues.

The trap: treating latency and throughput as independent knobs. With a fixed concurrency limit, a latency regression is also a throughput regression.

**Q (Low): What problem does a hedged request solve, and what does it cost?**

Answer: It targets tail latency. If the first attempt hasn't answered by the p95 latency for that request type, a duplicate goes to another replica, the first response to arrive is used, and the other is cancelled. Only about 5% of requests reach that point, so the extra load is about 5%, while the slowest requests get a second, usually fast, chance. Requests must be safe to repeat: reads, or writes made idempotent with a request key (7.6). Without cancellation, the losing copies keep consuming backend capacity.

The trap: answering "send every request to two replicas and take the faster one". That does cut the tail, but it doubles backend load, and the higher utilization raises everyone's latency (see the queueing table), so it can end up slower than hedging at p95.

**Q (Low): When is p999 worth tracking, rather than just p99?**

Answer: When a single user action touches many requests, or when the slowest requests belong to the most valuable users. A page making 100 backend calls will hit a p99 call on most loads, so the backend's p999 is closer to what the page experiences. The heaviest users (largest accounts, biggest carts, most followers) often produce the slowest requests, so a bad p999 can mean your best customers have the worst experience. It's also where garbage-collection pauses, lock contention and retries show up first. The cost is that p999 needs many samples to be meaningful: at 100 requests per second, a minute of data has only six p999 samples, so it's noisy at low traffic.

The trap: dismissing p999 as "only 0.1% of requests". With fan-out, or with heavy users concentrated in the tail, that 0.1% is a much larger share of users or revenue.

## Self-Assessment

- [ ] I can explain, with a concrete example, why an average can look fine while p99 is bad.
- [ ] I can compute (roughly) how fan-out width increases the chance of hitting at least one slow dependency.
- [ ] I can explain why latency degrades non-linearly as utilization approaches 100%.
- [ ] I can explain what a hedged request trades away to reduce tail latency.

## Links

- **Builds on:** [2.7 Threads, event loops and connection pools](../phase-02-fundamentals/07-threads-event-loops-connection-pools.md)
- **Deeper in:** [4.1 Numbers to memorize](../phase-04-estimation/01-numbers-to-memorize.md)
- **Next:** [3.5 CAP and PACELC](05-cap-and-pacelc.md)
