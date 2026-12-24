# 3.2 Availability

## Quick Reference

| | |
|---|---|
| The nines | 99.9% ≈ 8.76 h/year (43.2 min per 30-day month); 99.99% ≈ 52.6 min/year (4.32 min/month); 99.999% ≈ 5.26 min/year (26 s/month) |
| Series | Availabilities multiply, so a chain is always less available than its weakest link |
| Parallel | 1 − (product of each component's unavailability), but only if failures are independent |
| Active-active vs active-passive | All instances serve traffic now, vs a standby that takes over only on failure (failover time counts as downtime) |

## What Is This?

Availability is the fraction of time a system is able to serve requests correctly. It's usually quoted as a percentage of "the nines," but the number alone is meaningless without knowing what counts as downtime, over what window, and whether failover (if any) was ever actually tested.

## Why Does It Exist?

Users and businesses need to know how much downtime to expect and plan around — an SLA (3.7) promising 99.9% means something concrete (about 8.76 hours of allowed downtime a year) that can be measured and, if missed, penalized. Availability as a formal topic exists because intuitions about redundancy are often wrong: adding a dependency can *lower* overall availability even though the dependency itself is highly available, which is a trap worth being able to compute your way out of, not just sense.

**Check yourself:** If a request has to succeed through five different services, each 99.9% available, is the overall request path also 99.9% available?

## How It Works

### The nines as downtime per year

| Nines | Availability | Downtime/year | Downtime per 30-day month |
|---|---|---|---|
| Two | 99% | ~3.65 days | ~7.2 hours |
| Three | 99.9% | ~8.76 hours | ~43.2 minutes |
| Four | 99.99% | ~52.6 minutes | ~4.32 minutes |
| Five | 99.999% | ~5.26 minutes | ~26 seconds |

These pages use a 30-day month (43,200 minutes) for monthly figures, so 99.9% is 43.2 minutes per month everywhere, including error budgets in 3.7.

Each additional nine is roughly an order-of-magnitude reduction in allowed downtime — getting from three nines to four nines is a much bigger engineering lift than the percentages alone suggest.

### Availability in series and in parallel

**In series** (a chain, every component needed): availabilities multiply. If a request must pass through component A (99.9%) and component B (99.9%), the combined availability is 0.999 × 0.999 ≈ 99.8% — *worse* than either component alone, because either one failing fails the whole chain.

```mermaid
graph LR
  A[Component A: 99.9%] --> B[Component B: 99.9%]
  B --> C["Combined: ~99.8%"]
```

**In parallel** (redundant, only one needs to work): unavailability multiplies instead. Two components each 99% available (1% unavailable), running redundantly, have combined unavailability of 0.01 × 0.01 = 0.0001 — combined availability of 99.99%, *better* than either alone, because both need to fail simultaneously for the whole thing to fail.

```mermaid
graph LR
  R[Request] --> A[Replica A: 99%]
  R --> B[Replica B: 99%]
  A --> C["Combined: ~99.99%"]
  B --> C
```

This is the whole mathematical case for redundancy: parallel paths raise availability; serial dependencies lower it. A system's overall availability is the product of all its serial stages, each of which may internally be a parallel (redundant) group.

**The parallel formula assumes independent failures.** Multiplying unavailabilities is only valid if one replica being down tells you nothing about the other. In practice failures are often correlated: both replicas sit in the same zone, run the same buggy release, read the same bad config push, or fail over to each other and overload. Two 99% replicas that share a zone are, at best, as available as that zone. The formula also assumes that switching to the surviving replica works and takes no time. Treat the parallel result as a ceiling, and spend the engineering effort on making failures independent: separate zones, staggered deploys, separate failure domains. The same assumption sits under durability through replication (3.3), fan-out latency math (3.4) and redundancy by scope (3.6).

### Redundancy, active-active vs active-passive

**Redundancy** means having more than one instance capable of serving a given role, so one failing doesn't fail the role.

- **Active-active**: all redundant instances serve real traffic simultaneously. A failure just means the load balancer stops sending traffic to the failed instance — no standby to promote, and the remaining instances already have warm caches/connections. Two costs remain. Requests sent to the dead instance fail until health checks eject it, typically a few seconds. And the survivors must absorb its share of the load: with N instances you need N+1 worth of capacity (or N+2 across zones), or the survivors overload and fail one after another.
- **Active-passive**: one instance (or set) serves traffic; the other stands by, ready to take over if the active one fails. Simpler to reason about (no concurrent-write conflicts to resolve), but failover isn't instantaneous — detecting the failure and promoting the standby takes real time, during which the system is down.

### Failover time

The gap between a failure happening and traffic successfully flowing to a working replacement. This includes detecting the failure (health checks aren't instant — they poll at some interval and typically require multiple failed checks to avoid false positives), and then the mechanics of promoting a standby or rerouting traffic (DNS changes, if involved, are slowed further by TTLs — 5.2). A design that claims "automatic failover" but takes two minutes to actually complete it has, for those two minutes, zero availability for that component — which has to be budgeted into the overall availability number.

### Removing single points of failure

A single point of failure (SPOF) is any component whose failure takes down the whole system, with no redundant alternative. Finding SPOFs means tracing every component a request depends on and asking "if this one thing died right now, does anything still work?" Common overlooked SPOFs: a single load balancer instance, a single DNS provider, a single region, or a dependency assumed to "never fail" because it hasn't yet.

### Measuring availability

Availability is normally measured as successful requests (or successful uptime checks) divided by total attempted, over some window — which means it depends entirely on what's counted as "attempted" and "successful." A system that silently drops requests before they're even logged can report misleadingly high availability, because the dropped requests never got counted as failed attempts in the first place.

**Check yourself:** Two redundant database replicas are each 99.9% available. What's the combined availability of using either one (whichever responds)?

## Trade-offs

Active-active gives better availability (no failover gap) and better resource utilization (all instances do real work) but is harder to build correctly, since concurrent writes to multiple active instances need a consistency strategy (2.8). Active-passive is simpler to reason about but pays a real failover-time cost that has to be measured, not assumed to be zero. More redundancy raises availability but costs more to run and adds coordination overhead (3.1) — availability, like consistency, is a dial to be set per component based on what failing actually costs, not maximized everywhere by default.

## Numbers to Know

- 99.9% ≈ 8.76 hours/year downtime; 99.99% ≈ 52.6 minutes/year; 99.999% ≈ 5.26 minutes/year — worth deriving live: 525,600 minutes/year × (1 − availability).
- Per 30-day month: 43,200 minutes × (1 − availability), so 43.2 minutes at 99.9% and 4.32 minutes at 99.99%.
- Series: multiply availabilities. Parallel: 1 − (product of unavailabilities), for independent failures only.

## Gotchas

- Adding a dependency without noticing that availabilities multiply in series — every new hard dependency in the request path *lowers* the ceiling on overall availability, even if that dependency itself is highly available.
- Promising five nines without counting failover time — if failover genuinely takes two minutes, one failover a year uses about 40% of a five-nines budget (5.26 minutes/year), and three use all of it.
- Using the parallel formula for replicas that share a failure domain — two replicas in one zone, or running one release, fail together, so their combined availability is far below 1 − (product of unavailabilities).
- Assuming failover works when it's never been tested — an untested failover path is a hypothesis, not a capability; it commonly fails in ways that are only discovered during a real incident.

**Check yourself:** A service adds a call to a third-party fraud-check API (99.9% available) on every request, with no fallback. What happens to the service's own maximum possible availability?

## Interview Questions

**Q (High): Why can adding a highly-available dependency make your overall system less available?**

Answer: If the dependency is in the request's critical path (the request can't succeed without it) and there's no fallback, availabilities multiply in series. A system at 99.95% adding a required 99.9%-available dependency with no fallback drops to roughly 99.85% combined — every additional hard, serial dependency lowers the ceiling, regardless of how reliable that dependency is in isolation. This is true even for very reliable dependencies; it's a mathematical consequence of being serial, not a reflection of the dependency being badly built.

The trap: evaluating a new dependency only by its own advertised availability, without asking whether it's on the critical path and whether a fallback exists if it fails.

**Q (High): What's the difference between active-active and active-passive redundancy, and what does each cost in availability terms?**

Answer: Active-active runs all redundant instances serving real traffic simultaneously — a failure just removes one from rotation, with no gap, because the others are already warm and already handling load. Active-passive keeps a standby idle until a failure is detected and it's promoted — which takes real time (health-check detection plus promotion/rerouting mechanics), during which the system has effectively zero availability for that component. Active-active gives better availability at the cost of needing a consistency strategy for concurrent writes to multiple active instances; active-passive is simpler but its "failover time" has to be measured and counted against the overall availability budget, not assumed to be instant.

The trap: claiming a design has automatic failover without quantifying how long that failover actually takes, then promising an availability number the measured failover time can't support.

**Q (High): Your design has an active-passive database with automatic failover. It has never actually failed over in production. How confident should you be in your availability number?**

Answer: Not very. An untested failover depends on many things that quietly break: the standby may have fallen far behind, so failing over loses data or takes much longer to catch up; health checks may not trigger, or may trigger on a blip and cause needless failovers; clients may cache the old primary's address or hold connections to it; credentials, configuration or capacity on the standby may have drifted; and the people on call may not know the procedure. Treat failover as unproven until you've exercised it: run it regularly in staging and, once it's trusted, in production during working hours, measure how long it actually takes, and feed that time into the availability calculation.

The trap: assuming failover works because it's configured. A failover path that has never been run is a hypothesis, and it usually fails for the first time during a real incident.

**Q (Medium): How do you compute the combined availability of two redundant (parallel) components, each 99% available?**

Answer: Combined unavailability is the product of each component's unavailability (since both must fail simultaneously for the combined system to fail): 0.01 × 0.01 = 0.0001, i.e. combined availability of 99.99%. This is better than either component alone, which is the mathematical justification for redundancy — in contrast to series, where combining components makes availability worse, not better. The figure holds only if the two fail independently and failover between them works; if they share a zone, a release or a config source, the real number is much closer to 99%.

The trap: averaging the two availabilities (getting 99%) instead of correctly combining unavailabilities multiplicatively — averaging badly understates how much redundancy actually helps.

**Q (Medium): How much downtime per year and per month do 99.9%, 99.99% and 99.999% allow?**

Answer: Multiply the period by the unavailability. A year has about 525,600 minutes: 99.9% allows about 526 minutes (8.8 hours), 99.99% about 53 minutes, 99.999% about 5 minutes. A 30-day month has 43,200 minutes: 99.9% allows about 43.2 minutes, 99.99% about 4.32 minutes, 99.999% about 26 seconds. The useful comparison is with how long your recovery steps take: if one database failover takes 2 minutes and a bad deploy takes 10 minutes to roll back, 99.99% per month allows about two failovers, and not even one rollback.

The trap: quoting the nines without converting them to minutes. The conversion is what shows whether the target is compatible with how fast you can detect and recover from a failure.

**Q (Medium): How would you find the single points of failure in a design?**

Answer: Walk the request path and every supporting path, and for each component ask: if this instance, zone or region is gone, does the request still succeed? Check the obvious tiers (load balancer, app servers, database primary, cache), then the less obvious ones: DNS provider, certificate renewal, the identity provider, a configuration service, a single NAT gateway, the deploy pipeline, a shared secret store, and the one engineer who knows how to fail over. For each, either add redundancy in a separate failure domain, make the dependency optional with a fallback, or accept the risk explicitly and write down its availability cost.

The trap: only checking the boxes in the diagram. Many outages come from shared dependencies that aren't drawn at all, like DNS, certificates or a control plane.

**Q (Low): Why might a system report misleadingly high measured availability despite real user-facing problems?**

Answer: If availability is measured as successful requests over attempted requests, and some failures happen before a request is even logged (e.g. a connection refused at a network layer that never reaches the logging code, or a client giving up before the server records anything), those failures never enter the "attempted" denominator at all — inflating the reported percentage. Accurate measurement requires capturing failures as close to the user's actual experience as possible, including client-side failures, not just server-side logs of requests that made it that far.

The trap: trusting a server-side-only availability metric as the full picture, when failures upstream of the server (DNS, network, load balancer rejecting a connection) never show up in it.

## Self-Assessment

- [ ] I can compute downtime-per-year for a given nines figure without memorizing the table.
- [ ] I can correctly combine availabilities in series and in parallel.
- [ ] I can explain why active-passive failover time has to be measured, not assumed.
- [ ] I can name at least two commonly-overlooked single points of failure in a typical architecture.

## Links

- **Builds on:** [2.9 Failure models](../phase-02-fundamentals/09-failure-models.md)
- **Next:** [3.3 Reliability and durability](03-reliability-and-durability.md)
