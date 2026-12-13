# 4.4 Memory and server count

## Quick Reference

| | |
|---|---|
| Cache sizing | Size for the hot set (the frequently-accessed fraction), not the whole dataset |
| 80/20 rule | A common rough split: ~20% of data accounts for ~80% of access |
| Server count | Peak RPS ÷ per-server capacity, then add headroom |
| Headroom | Extra capacity so losing a server or a zone doesn't cause an outage |
| Other limits | Connections, memory, disk I/O can cap a server before CPU does |

## What Is This?

Taking the traffic estimate (4.2) and storage estimate (4.3) and turning them into two concrete numbers: how big a cache needs to be, and how many servers are needed to serve peak load. Both rely on the same core move — don't size for everything, size for what's actually hot or actually needed at peak, then add a deliberate margin.

## Why Does It Exist?

A cache sized for the entire dataset is usually hugely wasteful, because most data isn't accessed often enough to justify the (expensive, limited) memory a cache runs on. A server count computed from average load, with no headroom, leaves no margin for losing a server or a zone — exactly the moment capacity is needed most. This topic exists to make both of those sizing decisions deliberate and numeric, rather than guessed.

**Check yourself:** If 100 GB of data exists but only 15 GB of it is accessed in a typical day, how much memory does a cache actually need to be effective?

## How It Works

### Cache sizing from the hot set

The **hot set** is the subset of data actually being accessed frequently enough to benefit from caching — caching data nobody re-reads wastes memory with no hit-rate benefit. The **80/20 rule** (a rough heuristic, not an exact law) suggests roughly 20% of data typically accounts for roughly 80% of access in many real workloads (recent posts, trending items, active user sessions) — so sizing a cache around that ~20% slice, rather than the full dataset, captures most of the benefit at a fraction of the memory cost.

```
Cache size ≈ hot-set fraction × total data size
```

Example: 500 GB total dataset, estimated hot-set fraction of 20% → cache sized around 100 GB, not 500 GB — a 5x reduction in required (expensive, memory-tier) capacity for most of the cache-hit benefit.

```mermaid
graph LR
  D["Total data: 500 GB"] --> H["Hot set (~20%): 100 GB → cache this"]
  D --> C["Cold (~80%): 400 GB → leave on cheaper storage, cache misses OK"]
```

### Servers from peak load and per-server capacity

```
Server count ≈ peak RPS ÷ requests/sec per server
```

Using 4.2's peak RPS estimate and 4.1's rough per-server capacity figures: at 20,000 peak RPS and an assumed 2,000 RPS per app server instance, that's 10 servers at the bare minimum to handle peak load with zero spare capacity.

### Headroom

The bare-minimum server count above assumes every server is up and running at exactly peak load with nothing in reserve — which means losing even one server (a crash, a deploy, a zone outage) immediately causes overload for everyone else. **Headroom** is deliberately provisioning more than the bare minimum, commonly expressed as N+1 (one extra server/zone beyond what's strictly needed) or N+2 for more critical systems, or as a percentage buffer (e.g. provision for 130% of computed peak need).

```
Actual server count ≈ bare-minimum count × (1 + headroom fraction)
```

Continuing the example: 10 bare-minimum servers with 30% headroom → 13 servers — the extra 3 are what keeps the system from degrading the moment anything goes wrong, and are also what keeps latency stable under 3.4's queueing-near-full-utilization effect, since running at exactly 100% of bare-minimum capacity means running at the point where latency climbs steeply.

### Rough cost

Multiplying server count by a rough per-server cost (compute instance pricing) gives a sanity-check figure for whether a design is in a reasonable cost range — not a precise bill, but enough to flag a wildly expensive design (e.g. one requiring thousands of servers when a smarter caching strategy could cut that by 10x) before committing to it.

### Limits other than CPU

Server capacity isn't only bounded by CPU. A server can run out of:

- **Connections**: a fixed limit on concurrent open connections (OS file descriptor limits, application connection pool size — 2.7) that can be exhausted well before CPU is the constraint.
- **Memory**: especially for stateful or caching workloads, memory can be the binding constraint rather than compute.
- **Disk I/O**: for any workload reading/writing disk heavily, I/O throughput (even on fast SSDs) can cap effective capacity before CPU saturates.

A capacity estimate based only on CPU-bound assumptions can be wrong if the actual workload is bound by one of these other resources instead — the right move is identifying which resource is actually the binding constraint for the specific workload, not assuming it's always CPU.

**Check yourself:** Why does provisioning exactly the bare-minimum number of servers for peak load leave no margin for a single server failing?

## Trade-offs

More headroom costs more (idle capacity most of the time) but protects against both ordinary failures (losing a server/zone) and latency degradation near full utilization. Caching only the hot set saves memory cost versus caching everything, at the cost of cache misses for the (rarely-accessed) cold portion — usually an excellent trade, since those misses are infrequent by definition.

## Numbers to Know

- Hot-set heuristic: often ~20% of data for ~80% of access (workload-dependent, not a law).
- Headroom: commonly N+1 or N+2, or a 20-30%+ capacity buffer above bare-minimum peak need.
- Per-server capacity figures from 4.1 as the divisor in the server-count formula.

## Gotchas

- Caching the whole dataset — this wastes expensive cache memory on data that's rarely accessed and wouldn't meaningfully improve hit rate, when a much smaller hot-set-sized cache would capture most of the benefit.
- No headroom for losing a server or a zone — bare-minimum provisioning means any single failure immediately overloads the remaining capacity, right when it's needed most.
- Forgetting limits other than CPU — connections, memory, or disk I/O can each independently cap effective server capacity below what a CPU-only estimate would suggest.

**Check yourself:** A capacity estimate assumes CPU is the binding constraint, but the actual workload is a database doing heavy random disk reads. What's wrong with trusting that estimate?

## Interview Questions

**Q (High): How would you size a cache for a dataset of 1 TB, and why wouldn't you just cache all of it?**

Answer: Estimate the hot set — the fraction of data actually accessed frequently — often using a heuristic like 20% of data accounting for 80% of access, though the real split should ideally come from actual access pattern data if available. Size the cache around that hot-set fraction (e.g. ~200 GB for a 1 TB dataset at a 20% hot-set estimate) rather than the full 1 TB, since caching the cold 80% would consume expensive memory-tier capacity for data that's rarely re-read and wouldn't meaningfully improve the cache hit rate relative to its cost.

The trap: sizing the cache to the full dataset "to maximize hit rate," which ignores that most of that capacity would go to data accessed rarely enough that a cache miss there is cheap and infrequent anyway.

**Q (High): Why should a server count estimate include headroom rather than just the bare-minimum number needed for peak load?**

Answer: A bare-minimum count assumes every provisioned server is healthy and running at exactly peak load with zero spare capacity — meaning the loss of even a single server (a crash, a routine deploy, a zone-level outage) immediately pushes the remaining servers past their capacity, causing exactly the kind of overload and latency degradation (3.4's near-full-utilization effect) the estimate was meant to avoid. Headroom — commonly N+1/N+2 or a percentage buffer — ensures normal, expected failures don't themselves cause an outage.

The trap: treating the computed bare-minimum server count as the actual target to provision, rather than as a floor that headroom still needs to be added on top of.

**Q (High): You need 30 app servers to handle peak load, spread across three availability zones. How many do you actually run?**

Answer: Enough that losing a zone still leaves 30. With three zones, each running a third of the fleet, losing one zone removes a third of capacity, so you need 30 ÷ (2/3) = 45 servers, 15 per zone. Add a little more on top for deploys (a rolling deploy takes some servers out at a time) and for the lag before autoscaling reacts, so perhaps 48–50. The same arithmetic applies to databases and caches: a cache cluster sized exactly for the hot set loses a third of its keys when a zone fails, and the database then takes the misses.

The trap: no headroom for losing a server or a zone. A fleet sized exactly for peak turns any single failure during peak into overload of everything that's left.

**Q (Medium): Why might CPU not be the right resource to base a server-count estimate on?**

Answer: A server's effective capacity can be capped by other resources before CPU saturates — concurrent connection limits (OS or application-level pool size), available memory (especially for caching or stateful workloads), or disk I/O throughput (for I/O-heavy workloads like a database doing heavy random reads). Estimating server count purely from CPU-bound assumptions can significantly overstate real capacity if the actual workload is bound by one of these other resources instead, leading to under-provisioning even though the CPU-based math looked sound.

The trap: defaulting to CPU as the binding constraint without checking which resource the specific workload actually saturates first.

**Q (Medium): How would you put a rough monthly cost on a design during an interview?**

Answer: Price the few biggest items and ignore the rest. Compute: number of servers × an hourly rate (a general-purpose 8-vCPU instance is roughly $0.30–0.40 an hour, so about $250 a month). Memory-heavy caches: cost per GB of RAM. Storage: TB per month by tier (3.8). Egress: TB per month served to the internet, often the surprise. For example, 50 app servers ≈ $12,500, a 500 GB cache cluster with replicas ≈ $8,000, 100 TB of object storage ≈ $2,300, and 300 TB of egress through a CDN ≈ $15,000–25,000 per month. That's enough to say where the money goes and which choice (a CDN, a cheaper storage tier, fewer replicas) would save the most.

The trap: quoting precise cloud prices from memory. Use round numbers, say they're rough, and spend the time on which line item dominates.

**Q (Low): Where does the 80/20 rule for cache hot sets come from, and how reliable is it as a planning number?**

Answer: It's an empirical heuristic observed across many real-world access patterns (recent content, popular items, and active sessions tend to concentrate a large share of total access in a small share of total data) rather than a guaranteed law — the actual ratio varies by workload, and some systems see an even more skewed distribution (a smaller hot set accounting for an even larger share of access) or a flatter one. It's a reasonable starting assumption for an estimate when no real access-pattern data is available, but should be replaced with actual measured access data once a system is live.

The trap: treating 80/20 as a precise, universal constant rather than a reasonable default to start from, and never revisiting it once real usage data exists.

## Self-Assessment

- [ ] I can size a cache from an estimated hot-set fraction rather than the full dataset size.
- [ ] I can compute a bare-minimum server count from peak RPS and per-server capacity, then apply headroom.
- [ ] I can name at least two resources other than CPU that can cap server capacity.

## Links

- **Builds on:** [4.2 Traffic and peak load](02-traffic-and-peak-load.md), [4.3 Storage and bandwidth](03-storage-and-bandwidth.md)
- **Next:** [4.5 Worked examples](05-worked-examples.md)
