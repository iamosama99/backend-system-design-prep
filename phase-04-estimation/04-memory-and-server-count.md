# 4.4 Memory and server count

## Quick Reference

| | |
|---|---|
| Cache sizing | Size for the hot set (the most-read part of what's read in a day), not the whole dataset |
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

The **hot set** is the subset of data actually being accessed frequently enough to benefit from caching — caching data nobody re-reads wastes memory with no hit-rate benefit. Measure it over a time window, usually a day: most stored data isn't read at all on a given day, and of the data that is, a small share takes most of the reads. The **80/20 rule** (a rough heuristic, not an exact law) says roughly 20% of the data read accounts for roughly 80% of reads in many real workloads (recent posts, trending items, active user sessions) — so size the cache around that ~20% slice of the daily read set, not the full dataset.

```
Cache size ≈ hot-set fraction × (distinct items read per day × item size)
```

Example: 1 billion distinct items read per day at about 500 bytes each is 500 GB read daily, out of a stored dataset that may be tens of terabytes. A 20% hot set is about 100 GB — a small fraction of the data, for most of the cache-hit benefit. This is the same method 11.1 uses for TinyURL's redirect cache.

```mermaid
graph LR
  T["Stored: tens of TB"] --> D["Read in a day: 500 GB"]
  D --> H["Hot set, ~20%: 100 GB, cache this"]
  D --> C["Rest, ~80%: 400 GB, served by the database on a miss"]
```

### From cache size to cache nodes

A cache size only becomes a design once it's a node count. Three corrections get you there:

1. **Overhead.** Each key carries metadata and the allocator fragments memory, which matters most for small values. Budget about 25% on top: 100 GB becomes about 125 GB.
2. **Usable memory per node.** Don't plan to fill a node's RAM; leave room for fragmentation, replication buffers and snapshots. With 64 GB nodes, plan on about 48 GB each, so 125 ÷ 48 ≈ 3 shards.
3. **Replicas.** One replica per shard means a node failure doesn't empty a third of the cache onto the database: 3 shards × 2 = 6 nodes.

Then check throughput: at roughly 100,000 operations a second per node (4.1), 3 shards carry about 300,000 reads a second, so the peak cache read rate, not memory, sometimes sets the shard count.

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

Continuing the example: 10 bare-minimum servers with 30% headroom → 13 servers. That covers losing a server or two, and keeps each server at about 77% utilization at peak, below the point in 3.4 where queueing makes latency climb steeply. It does not cover losing a zone: spread across three zones, 13 servers is about 4 per zone, and losing one leaves 8 or 9 for a load that needs 10. To survive a zone, size so the remaining zones carry the peak:

```
Zone-tolerant count ≈ bare-minimum count ÷ ((zones − 1) ÷ zones)
```

With three zones: 10 ÷ (2/3) = 15 servers, 5 per zone.

### Rough cost

Multiplying server count by a rough per-server cost (compute instance pricing) gives a sanity-check figure for whether a design is in a reasonable cost range — not a precise bill, but enough to flag a wildly expensive design (e.g. one requiring thousands of servers when a smarter caching strategy could cut that by 10x) before committing to it.

### Limits other than CPU

Server capacity isn't only bounded by CPU. A server can run out of:

- **Connections**: a fixed limit on concurrent open connections (OS file descriptor limits, application connection pool size — 2.7) that can be exhausted well before CPU is the constraint. Little's law (3.4) gives the count: requests in flight = throughput × latency, so 20,000 RPS at 100 ms is about 2,000 requests in flight across the fleet. The database is usually the tighter limit. Postgres runs one process per connection and ships with `max_connections = 100`; 50 app servers with a pool of 20 each want 1,000 connections, which needs a connection pooler in front of the database or much smaller pools.
- **Memory**: especially for stateful or caching workloads, memory can be the binding constraint rather than compute.
- **Disk I/O**: for any workload reading/writing disk heavily, I/O throughput (even on fast SSDs) can cap effective capacity before CPU saturates.

A capacity estimate based only on CPU-bound assumptions can be wrong if the actual workload is bound by one of these other resources instead — the right move is identifying which resource is actually the binding constraint for the specific workload, not assuming it's always CPU.

**Check yourself:** Why does provisioning exactly the bare-minimum number of servers for peak load leave no margin for a single server failing?

## Trade-offs

More headroom costs more (idle capacity most of the time) but protects against both ordinary failures (losing a server/zone) and latency degradation near full utilization. Caching only the hot set saves memory cost versus caching everything, at the cost of cache misses for the (rarely-accessed) cold portion — usually an excellent trade, since those misses are infrequent by definition.

## Numbers to Know

- Hot-set heuristic: often ~20% of data for ~80% of access (workload-dependent, not a law).
- Headroom: commonly N+1 or N+2, or a 20-30%+ capacity buffer above bare-minimum peak need.
- Surviving one of three zones: run 1.5x the bare minimum (two zones must carry the peak).
- Postgres default `max_connections`: 100.
- Per-server capacity figures from 4.1 as the divisor in the server-count formula.

## Gotchas

- Caching the whole dataset — this wastes expensive cache memory on data that's rarely accessed and wouldn't meaningfully improve hit rate, when a much smaller hot-set-sized cache would capture most of the benefit.
- No headroom for losing a server or a zone — bare-minimum provisioning means any single failure immediately overloads the remaining capacity, right when it's needed most.
- Forgetting limits other than CPU — connections, memory, or disk I/O can each independently cap effective server capacity below what a CPU-only estimate would suggest.

**Check yourself:** A capacity estimate assumes CPU is the binding constraint, but the actual workload is a database doing heavy random disk reads. What's wrong with trusting that estimate?

## Interview Questions

**Q (High): How would you size a cache for a dataset of 1 TB, and why wouldn't you just cache all of it?**

Answer: Start from what's read on a typical day, not what's stored, then take the hot fraction of that — often 20% of the data read accounting for 80% of reads, though measured access data beats the heuristic when it exists. If 300 GB of the 1 TB is read on a typical day, the hot set is about 60 GB, or about 75 GB with overhead, rather than the full 1 TB, since caching the cold 80% would consume expensive memory-tier capacity for data that's rarely re-read and wouldn't meaningfully improve the cache hit rate relative to its cost.

The trap: sizing the cache to the full dataset "to maximize hit rate," which ignores that most of that capacity would go to data accessed rarely enough that a cache miss there is cheap and infrequent anyway.

**Q (High): Your hot set is 100 GB and the cache must serve 350,000 reads a second at peak. How many cache nodes?**

Answer: Check both memory and throughput, and take the larger answer. Memory: 100 GB plus about 25% for per-key overhead and fragmentation is 125 GB; at about 48 GB usable on a 64 GB node, that's 3 shards. Throughput: at roughly 100,000 operations a second per node, 350,000 reads need 4 shards. So 4 shards, each with a replica so a node failure doesn't drop a quarter of the keys onto the database: 8 nodes.

The trap: Dividing 100 GB by the node's RAM ("two 64 GB nodes"), with no allowance for overhead, no replicas, and no check of the read rate.

**Q (High): You need 30 app servers to handle peak load, spread across three availability zones. How many do you actually run?**

Answer: Enough that losing a zone still leaves 30. With three zones, each running a third of the fleet, losing one zone removes a third of capacity, so you need 30 ÷ (2/3) = 45 servers, 15 per zone. Add a little more on top for deploys (a rolling deploy takes some servers out at a time) and for the lag before autoscaling reacts, so perhaps 48–50. The same arithmetic applies to databases and caches: a cache cluster sized exactly for the hot set loses a third of its keys when a zone fails, and the database then takes the misses.

The trap: no headroom for losing a server or a zone. A fleet sized exactly for peak turns any single failure during peak into overload of everything that's left.

**Q (Medium): A load test shows app servers at 40% CPU, but requests start timing out at 15,000 requests a second. What do you check, and what don't you do?**

Answer: Find the resource that ran out, because it isn't CPU. Check database connections first: 50 servers with a pool of 20 each want 1,000, against Postgres's default of 100, so requests queue for a connection and time out while CPU sits idle. Then check the others: file descriptors and open sockets on each server, memory (garbage collection pauses or swapping), and disk I/O on the database (random reads saturating the volume's IOPS). Fix the binding limit — a connection pooler, smaller pools, or more IOPS — then re-run the test.

The trap: "CPU is only at 40%, so add more app servers," which adds more connection pools and makes the database's connection limit worse.

**Q (Medium): How would you put a rough monthly cost on a design during an interview?**

Answer: Price the few biggest items and ignore the rest. Compute: number of servers × an hourly rate (a general-purpose 8-vCPU instance is roughly $0.30–0.40 an hour, so about $250 a month). Memory-heavy caches: cost per GB of RAM. Storage: TB per month by tier (3.8). Egress: TB per month served to the internet, often the surprise. For example, 50 app servers ≈ $12,500, a 500 GB cache cluster with replicas ≈ $8,000, 100 TB of object storage ≈ $2,300, and 300 TB of egress through a CDN ≈ $15,000–25,000 per month. That's enough to say where the money goes and which choice (a CDN, a cheaper storage tier, fewer replicas) would save the most.

The trap: quoting precise cloud prices from memory. Use round numbers, say they're rough, and spend the time on which line item dominates.

**Q (Low): Where does the 80/20 rule for cache hot sets come from, and how reliable is it as a planning number?**

Answer: It's an empirical heuristic observed across many real-world access patterns (recent content, popular items, and active sessions tend to concentrate a large share of total access in a small share of total data) rather than a guaranteed law — the actual ratio varies by workload, and some systems see an even more skewed distribution (a smaller hot set accounting for an even larger share of access) or a flatter one. It's a reasonable starting assumption for an estimate when no real access-pattern data is available, but should be replaced with actual measured access data once a system is live.

The trap: treating 80/20 as a precise, universal constant rather than a reasonable default to start from, and never revisiting it once real usage data exists.

## Self-Assessment

- [ ] I can size a cache from an estimated hot-set fraction rather than the full dataset size.
- [ ] I can compute a bare-minimum server count from peak RPS and per-server capacity, then apply headroom.
- [ ] I can name at least two resources other than CPU that can cap server capacity, with a number for one of them.
- [ ] I can turn a cache size into a node count, allowing for overhead, usable memory, replicas and read throughput.
- [ ] I can size a fleet to survive losing one zone, not just one server.

## Links

- **Builds on:** [4.2 Traffic and peak load](02-traffic-and-peak-load.md), [4.3 Storage and bandwidth](03-storage-and-bandwidth.md)
- **Next:** [4.5 Worked examples](05-worked-examples.md)
