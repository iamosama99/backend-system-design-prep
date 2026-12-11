# 4.1 Numbers to memorize

## Quick Reference

| Operation | Latency |
|---|---|
| L1 cache reference | ~1 ns |
| Main memory reference | ~100 ns |
| SSD random read | ~100 μs |
| Network round trip, same zone | ~0.5 ms |
| Network round trip, cross-region | ~50–150 ms |
| HDD seek (legacy, rarely relevant now) | ~10 ms |

| Powers of two | Value |
|---|---|
| 2^10 | ~1 thousand (KB) |
| 2^20 | ~1 million (MB) |
| 2^30 | ~1 billion (GB) |
| 2^40 | ~1 trillion (TB) |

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
| Send 1 KB over a 1 Gbps network | ~a few μs |
| SSD random read | ~100 μs |
| Read 1 MB sequentially from SSD | ~1 ms |
| Network round trip within the same datacenter/zone | ~0.5 ms |
| Read 1 MB sequentially from network | ~a few ms |
| Network round trip across regions (e.g. US to Europe) | ~50–150 ms |
| HDD seek | ~10 ms (legacy — rarely the bottleneck in a modern system, but a useful contrast point) |

The relative *gaps* matter more than exact values: memory is roughly 100x faster than SSD, which is roughly 100x faster than a cross-region round trip. That ordering — memory ≫ SSD ≫ same-zone network ≫ cross-region network — rarely changes, even as absolute hardware numbers improve over time.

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

86,400 seconds/day — worth knowing cold, since converting "X per day" to "X per second" is one of the most common estimation steps (4.2), and getting this wrong (common error: using 100,000 as a round approximation, or confusing it with seconds in an hour) throws off every number derived from it.

### What one server handles

Rough, order-of-magnitude figures for a single, reasonably-provisioned instance:

| Component | Rough capacity |
|---|---|
| Web/app server (simple requests) | ~1,000s of requests/sec |
| Redis instance | ~100,000+ ops/sec (in-memory, very fast) |
| Postgres instance | ~1,000s–10,000s of queries/sec, heavily workload-dependent |
| A single Kafka partition | ~10s of MB/sec sustained throughput |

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

Memorizing exact figures to several significant digits is a poor use of effort — hardware changes, and the exact number is never the point. Memorizing the *relative ordering* and *rough magnitude* of each figure is what actually generalizes: knowing memory is roughly 1000x faster than network within a zone lets you reason about a new, unfamiliar scenario, where a specific memorized number might not directly apply.

## Numbers to Know

This entire page is the numbers — see the tables above. The one meta-number worth internalizing: an order of magnitude of error here almost never changes a design decision downstream; three orders of magnitude usually would.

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

**Q (Medium): How many seconds are in a day, and why does getting this number wrong matter for estimation?**

Answer: 86,400 seconds in a day. It matters because converting a daily figure (daily active users, daily requests) into a per-second rate — the number actually needed to size servers or connections — divides by this constant; an error here (e.g. using 100,000, or confusing it with seconds-in-an-hour) propagates proportionally into every downstream number in the estimate, even if every other step was done correctly.

The trap: rounding 86,400 to 100,000 "to make the math easier" without noticing that's a ~16% error that compounds with other roundings in the same estimate.

**Q (Low): Why is approximating 2^10 as 1000 acceptable for back-of-the-envelope estimation?**

Answer: 2^10 is actually 1024, about a 2.4% difference from 1000 — far smaller than the rounding already inherent in most estimation inputs (traffic guesses, object size assumptions), so it almost never changes which order of magnitude an answer lands in, or which design decision the estimate is meant to support. Using 1000 keeps the mental math simple and fast, which is the actual goal of an estimation exercise under time pressure.

The trap: correcting every 1000 to 1024 mid-estimate, which adds effort without meaningfully changing the result, at the cost of the estimate's pace.

## Self-Assessment

- [ ] I can recite, from memory, the rough relative ordering of memory/SSD/same-zone/cross-region latencies.
- [ ] I can convert powers of two to KB/MB/GB/TB approximately without a calculator.
- [ ] I can state seconds-in-a-day and use it to convert a daily figure to per-second.
- [ ] I can give a plausible order-of-magnitude capacity figure for a web server, Redis, Postgres, and a Kafka partition.

## Links

- **Builds on:** 3.4
- **Next:** 4.2
