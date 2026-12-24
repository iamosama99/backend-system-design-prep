# 4.1 Numbers to memorize

## Quick Reference

| | |
|---|---|
| Memory, SSD | Memory reference ~100 ns; local SSD random read ~100 μs |
| Network round trips | Same zone ~0.5 ms; between zones in a region ~1–2 ms; across regions ~50–150 ms |
| Powers of two | 2^10 ≈ thousand (KB), 2^20 ≈ million (MB), 2^30 ≈ billion (GB), 2^40 ≈ trillion (TB) |
| Time | 86,400 seconds in a day (≈ 10^5 if you say so) |
| One server | App server ~1,000s req/s; Redis ~100K ops/s; Postgres ~1,000s–10,000s queries/s; Kafka partition ~10s of MB/s |

## What Is This?

A short list of latency, size, and capacity figures worth knowing by heart — not to quote precisely, but to reason from quickly during an estimation exercise. The specific numbers matter far less than having *some* order-of-magnitude anchor for each, so an estimate doesn't stall on "I don't know how fast a network call is."

## Why Does It Exist?

Estimation questions (4.2–4.5) are only as good as the inputs they start from. Without rough anchors for latency and capacity, every estimate either needs a made-up number (unreliable) or stalls entirely. Memorizing a small set of order-of-magnitude figures — not exact values — is what lets an interview estimate move at a reasonable pace instead of getting stuck relitigating basic facts about hardware.

**Check yourself:** Before reading on, guess: is a cross-region network round trip closer to 1ms, 10ms, or 100ms?

## How It Works

### Latency numbers

| Operation | Rough latency |
|---|---|
| L1 cache reference | ~1 ns |
| Branch mispredict | ~5 ns |
| L2 cache reference | ~5–10 ns |
| Main memory (RAM) reference | ~100 ns |
| Compress 1 KB with a fast compressor | ~a few μs |
| Send 1 KB over a 10 Gbps network | ~1 μs |
| SSD random read (local NVMe) | ~100 μs or less |
| Read 1 MB sequentially from a local NVMe SSD | ~0.2–0.5 ms |
| Network round trip within the same datacenter/zone | ~0.5 ms |
| Read from network-attached cloud block storage (EBS-style volumes) | ~0.5 ms to a few ms |
| Read 1 MB over a 10 Gbps network | ~1 ms |
| Network round trip between zones in one region | ~1–2 ms |
| Network round trip across regions (e.g. US to Europe) | ~50–150 ms |
| HDD seek | ~10 ms (legacy — rarely the bottleneck in a modern system, but a useful contrast point) |

The relative *gaps* matter more than exact values: memory is roughly 1000x faster than an SSD random read, which is roughly 1000x faster than a cross-region round trip. That ordering — memory ≫ local SSD > same-zone network > cross-zone network ≫ cross-region network — rarely changes, even as absolute hardware numbers improve over time.

```mermaid
graph LR
  A["Memory: ~100 ns"] --> B["SSD: ~100 μs (~1000x slower)"]
  B --> C["Same-zone network: ~0.5 ms (~5x slower)"]
  C --> D["Cross-region network: ~50-150 ms (~100-300x slower)"]
```

### Powers of two

| Power | Approx. value | Common unit |
|---|---|---|
| 2^10 | ~1,000 | KB |
| 2^20 | ~1,000,000 | MB |
| 2^30 | ~1,000,000,000 | GB |
| 2^40 | ~1,000,000,000,000 | TB |
| 2^50 | ~1,000,000,000,000,000 | PB |

Approximating 2^10 as 1000 (actually 1024) is accurate enough for estimation purposes — the ~2.4% error almost never changes a design decision, and insisting on exact powers of two slows down the estimate for no benefit.

### Seconds in a day

86,400 seconds/day — worth knowing cold, since converting "X per day" to "X per second" is one of the most common estimation steps (4.2). Rounding it to 10^5 is a fine shortcut if you say you're doing it: dividing by 100,000 understates the per-second rate by about 14%, which is small next to a 2–5x peak factor. The real errors are confusing it with seconds in an hour (3,600), and stacking several roundings that all push the answer the same way without noticing.

### What one server handles

Rough, order-of-magnitude figures for a single, reasonably-provisioned instance:

| Component | Rough capacity |
|---|---|
| Web/app server (simple requests) | ~1,000s of requests/sec |
| Redis instance | ~100,000+ ops/sec (in-memory, very fast) |
| Postgres instance | ~1,000s–10,000s of queries/sec, heavily workload-dependent |
| A single Kafka partition | ~10s of MB/sec sustained throughput |

The box they run on matters too. A general-purpose cloud server today has roughly 8–64 vCPUs, 32–512 GB of RAM and a 10–25 Gbps network interface (more on the largest instances). Those figures decide how many cache nodes a hot set needs and whether one machine's network can carry a bandwidth estimate (4.3, 4.4).

These vary hugely by workload, hardware, and query complexity — the point isn't precision, it's having a plausible starting point to reason from rather than guessing blindly or assuming infinite capacity per instance.

### Typical object sizes

| Object | Rough size |
|---|---|
| A tweet/short text post | ~a few hundred bytes to ~1 KB (with metadata) |
| A compressed JPEG thumbnail | ~10s of KB |
| A full-resolution photo | ~a few MB |
| A minute of compressed video | ~a few MB to tens of MB, depending on resolution/bitrate |

**Check yourself:** Why is approximating 2^10 as 1000 acceptable for interview estimation, even though it's not exact?

## Trade-offs

Memorizing exact figures to several significant digits is a poor use of effort — hardware changes, and the exact number is never the point. Memorizing the *relative ordering* and *rough magnitude* of each figure is what actually generalizes: knowing memory is roughly 1000x faster than a local SSD read, which in turn beats any network round trip lets you reason about a new, unfamiliar scenario, where a specific memorized number might not directly apply.

## Gotchas

- Giving exact figures where an order of magnitude is enough — "exactly 83 microseconds" signals false precision an interviewer won't trust, and wastes time versus "tens of microseconds, so roughly this much slower than memory."
- Using numbers from the spinning-disk era (seek times, sequential-vs-random disk penalties) as if they still describe the common case — most production systems run on SSDs or in-memory stores now, where the old disk-seek penalty mostly doesn't apply.
- Forgetting cross-region round trips specifically — it's the single largest latency jump in the whole table (100-300x a same-zone call), and omitting it from an estimate that spans regions produces a wildly optimistic result.

**Check yourself:** If an estimate assumes every network call is same-zone, but the actual design replicates data cross-region, what single number in the estimate needs revisiting?

## Interview Questions

**Q (High): Why memorize rough latency numbers instead of exact ones?**

Answer: The exact value is rarely what matters in an estimation exercise — what matters is the relative ordering and rough magnitude (memory versus SSD versus same-zone network versus cross-region network), which is stable even as specific hardware numbers change over time. An order-of-magnitude estimate ("tens of microseconds" vs "hundreds of milliseconds") is usually enough to drive a design decision; false precision ("exactly 83.2 μs") signals the number was memorized rather than understood, and doesn't change the decision anyway.

The trap: spending interview time trying to recall or justify a precise figure, when the relevant comparison only needed an order-of-magnitude anchor.

**Q (High): Why is the latency gap between a same-zone and a cross-region network call the single most important number in this list to get right?**

Answer: It's the largest jump in the entire latency table — roughly 100-300x — far larger than the memory-to-SSD or SSD-to-network gaps. Any estimate or design that spans regions (multi-region replication, a global user base) is dominated by this gap; getting it wrong by even one order of magnitude (treating cross-region like same-zone) can make a design look viable in an estimate when it would actually violate a latency budget (3.4) in practice, or vice versa.

The trap: defaulting to same-zone latency assumptions throughout an estimate without flagging the moments a design actually requires crossing regions.

**Q (High): Roughly how much can one web server, one Redis instance, one Postgres instance and one Kafka partition handle?**

Answer: Order of magnitude only: a web or app server doing simple requests handles thousands of requests per second; a Redis instance handles around 100,000 operations per second because everything is in memory; a Postgres instance handles thousands to tens of thousands of queries per second, depending heavily on query shape and indexes; a Kafka partition sustains tens of MB per second. The point of knowing these is to turn a peak RPS figure into a server or shard count (4.4) and to spot which tier hits its ceiling first. If peak writes are 50,000 per second, one Postgres primary is already in question, while one Redis node isn't.

The trap: quoting one of these as a fixed fact. They swing by 10x with workload, so say the assumption ("simple key lookups, so roughly ...") and treat the number as a starting point.

**Q (Medium): How many seconds are in a day, and is it fine to round that number?**

Answer: 86,400. Converting a daily figure (daily active users, daily requests) into a per-second rate divides by it, so it shows up in almost every estimate. Rounding to 100,000 is a reasonable shortcut if you say so: it understates the per-second rate by about 14%, which is small next to the 2–5x peak factor applied afterwards. What does hurt is confusing it with seconds in an hour (3,600, a 24x error), or forgetting the division entirely.

The trap: stacking several roundings that all push the same way (rounding 86,400 up, request size down, users per day down) without noticing, so a handful of "harmless" 15% errors add up to a 2x understatement.

**Q (Medium): An interviewer asks how long a random read from disk takes, and you answer "about 10 ms". What's wrong with that?**

Answer: 10 ms is a spinning-disk seek. Most production databases now run on SSDs: a local NVMe random read is around 100 μs or less, about 100x faster. In the cloud, network-attached block volumes add their own round trip, so expect roughly half a millisecond to a few milliseconds there, still well under the HDD figure. The old rule "avoid random disk reads at all costs, sequential is 100x better" is much weaker on SSDs; random reads are still slower than sequential, but no longer by orders of magnitude. Using the HDD figure makes a database-backed design look far slower than it is, and can push you to cache things that didn't need caching.

The trap: reciting latency tables from the spinning-disk era as if they describe today's common case. Mention HDD numbers only for cold archival storage, where they still apply.

**Q (Low): A write must be copied synchronously to a second replica before it's acknowledged. Roughly what does that add if the replica is in another zone, and if it's in another region?**

Answer: Another zone in the same region adds about one round trip of 1–2 ms, which most write paths can absorb; this is why synchronous replication across zones is a common default. Another region adds a full cross-region round trip, 50–150 ms, to every write, which usually breaks a latency target of a few hundred milliseconds and caps how many sequential writes one request can make. That gap is why multi-region designs replicate asynchronously and accept some data loss on a region failure, or pay the round trip only for writes that need it.

The trap: "It's just one more replica," treating a cross-region synchronous copy as costing the same as a cross-zone one.

## Self-Assessment

- [ ] I can recite, from memory, the rough relative ordering of memory/SSD/same-zone/cross-zone/cross-region latencies.
- [ ] I can convert powers of two to KB/MB/GB/TB approximately without a calculator.
- [ ] I can state seconds-in-a-day and use it to convert a daily figure to per-second.
- [ ] I can give a plausible order-of-magnitude capacity figure for a web server, Redis, Postgres, and a Kafka partition.

## Links

- **Builds on:** [3.4 Latency and throughput](../phase-03-non-functional/04-latency-and-throughput.md)
- **Next:** [4.2 Traffic and peak load](02-traffic-and-peak-load.md)
