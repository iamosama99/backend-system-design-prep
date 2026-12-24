# 3.3 Reliability and durability

## Quick Reference

| | |
|---|---|
| Reliability | The system keeps working correctly over time — measured by MTBF/MTTR |
| Fault vs failure | A fault is one component malfunctioning; a failure is the system visibly behaving incorrectly |
| Durability | Once data is acknowledged as written, it survives — crashes, power loss, disk failure |
| Availability (contrast) | Can you reach the system *right now* — a different question from whether its data survives |

## What Is This?

Reliability is about a system continuing to behave correctly over time, under real conditions (hardware faults, bugs, operator error). Durability is specifically about data: once a write has been acknowledged, does it actually survive whatever happens next — a crash, a power loss, a disk dying. Both are frequently confused with availability, which is about whether the system can be reached right now, a related but distinct property.

## Why Does It Exist?

A system can be available but not durable (it responds instantly but loses your data on a crash) or durable but not available (your data is safe on disk, but the service is down and you can't get to it). Separating these matters because the engineering to fix each is different: durability is about how and when data is persisted (fsync, replication, backups); availability is about redundancy and failover (3.2). An interviewer asking about one while you answer about the other is a common, avoidable miss.

**Check yourself:** A database write returns success to the client, then the machine loses power one second later before the data reached disk. Is that a durability problem or an availability problem?

## How It Works

### Reliability: faults vs failures, MTBF and MTTR

A **fault** is a component deviating from its expected behavior — a disk sector going bad, a bug triggering on an edge case, a dependency timing out. A **failure** is the fault actually causing the system (or user-visible part of it) to behave incorrectly. A system can tolerate faults without failing — that's the entire purpose of redundancy and error handling: a disk fault inside a replicated, erasure-coded storage system doesn't become a user-visible failure, because the system absorbs it.

Reliability over time is commonly described with two measures:
- **MTBF** (mean time between failures): average time a system runs correctly before failing.
- **MTTR** (mean time to repair/recover): average time to restore correct operation after a failure.

These two together roughly determine availability: availability ≈ MTBF ÷ (MTBF + MTTR). A service that fails once every 30 days (720 hours) and takes 1 hour to recover is at 720 ÷ 721 ≈ 99.86%; cut recovery to 6 minutes and it reaches about 99.99%. A system failing often (low MTBF) but recovering instantly (low MTTR) can still have decent availability; a system that rarely fails (high MTBF) but takes hours to recover each time (high MTTR) can have poor availability despite being "reliable" in the sense of rarely failing. This is part of why reliability and availability, while related, aren't the same number.

### Durability: replication, fsync, backups, erasure coding

Durability is specifically about surviving loss *after* a write has been accepted:

- **fsync**: forces data from an OS buffer actually onto physical disk, rather than sitting in memory where a power loss would erase it. A database acknowledging a write before fsync completes is acknowledging something that isn't durable yet — a real and common trap. Databases make fsync affordable with **group commit**: they gather the log records of many concurrent transactions and fsync them together, so one disk flush makes many commits durable. Many databases expose the choice as a setting: Postgres `synchronous_commit = off` and Redis `appendfsync everysec` both acknowledge before the flush and accept losing roughly the last second of writes on a crash. fsync is only as honest as the hardware below it: a disk or RAID controller with a volatile write cache can report the data as written while it still sits in cache, which is why enterprise drives with power-loss protection matter.
- **Replication**: keeping copies of data on multiple machines (and ideally multiple racks/zones/regions — 3.6), so one machine's disk failure doesn't lose the data, since other copies survive. This only works if the copies fail independently (the assumption behind 3.2's parallel math): three replicas on one rack, or on disks from one bad batch, can be lost together. Whether replication protects an *acknowledged* write depends on when the ack is sent. With **asynchronous** replication the primary acknowledges before any replica has the write; if the primary dies and a replica is promoted, the writes it hadn't received yet are lost even though clients were told they succeeded. Synchronous (or quorum) replication closes that gap at the cost of a network round trip on every write.
- **Backups**: a separate, often offline or point-in-time copy, distinct from live replication — critical because replication alone copies *everything*, including mistakes (3.6 covers this trap in more depth).
- **Erasure coding**: a more storage-efficient alternative to full replication — data is split into fragments with added redundant/parity fragments, such that the original can be reconstructed even if some fragments are lost, without needing a full extra copy of everything. A Reed–Solomon (10, 4) scheme, for example, splits an object into 10 data fragments and adds 4 parity fragments: it stores 1.4x the original size and survives losing any 4 fragments, while 3x replication stores 3x and survives losing 2 copies. The cost shows up on repair and on degraded reads: rebuilding one lost fragment means reading 10 others. Used by large-scale blob/object storage systems to get strong durability at lower storage overhead than 3x replication.

```mermaid
graph TB
  W[Write accepted] --> M{Durable yet?}
  M -->|Only in OS buffer| N[Not durable: power loss loses it]
  M -->|fsync'd on one machine| D[Survives a crash or power loss, not losing that disk]
  M -->|fsync'd on several machines| Y[Survives losing a whole machine]
```

### How reliability and durability differ from availability

- **Availability** asks: can a client reach the system and get a response right now?
- **Reliability** asks: does the system keep behaving correctly over time, across faults?
- **Durability** asks: once data is accepted, does it survive whatever comes after?

A system can score differently on all three simultaneously: a database that's down for maintenance (unavailable right now) might still have perfectly durable data (nothing is lost) and be perfectly reliable (it behaves correctly whenever it is up). Conversely, a database that's always reachable (available) might acknowledge writes before fsyncing them (not durable) — fast and "up," but capable of silently losing recent writes on a crash.

**Check yourself:** Can a system be 100% available over some period while still losing data during that same period? Give a concrete way that could happen.

## Trade-offs

Durability costs latency: fsyncing before acknowledging a write is slower than acknowledging immediately and syncing later, but the latter risks losing the write on a crash. Replication for durability costs storage and write latency (waiting for copies); erasure coding reduces the storage cost at the expense of more complex, slightly slower reconstruction on loss, and typically higher CPU cost to encode/decode. Reliability (tolerating faults without failing) costs engineering complexity — redundancy, retries, circuit breakers — that a simpler, less fault-tolerant system wouldn't need, but which a system handling real production load generally cannot skip.

## Numbers to Know

- fsync latency: a real, measurable cost, from well under a millisecond on enterprise SSDs with power-loss protection to several milliseconds on spinning disks — never assume it's free, since it's the actual moment a write becomes durable. Group commit spreads that cost over many writes.
- Typical durability targets for blob storage are extremely high (often quoted as "eleven nines," i.e. 99.999999999%) via erasure coding and geographic replication — distinct from, and usually much higher than, the system's availability number. The figure is a designed annual probability of losing an object to hardware failure: store 10 million objects and expect to lose about one every 10,000 years. It says nothing about an object you delete or overwrite yourself, which is why backups and versioning still matter.

## Gotchas

- Treating availability and durability as the same thing — a system can be up with no data loss, down with no data loss, or (worst) up while silently losing recently-written data.
- Acknowledging a write before it's actually durable (before fsync, before replication confirms) — this creates a window where the client believes data is safe but a crash would lose it.
- "We replicate, so we don't need backups" — replication propagates *every* write, including a bad delete, corruption, or a bug that overwrites good data with bad data, to every replica. Backups (especially point-in-time ones) are the only defense against a mistake that replication faithfully copies everywhere.

**Check yourself:** A team relies solely on 3x replication and has no backups. An application bug issues a mass incorrect UPDATE across the whole table. What happens to all three replicas?

## Interview Questions

**Q (High): How are reliability, availability, and durability different, and why does an interviewer care if you conflate them?**

Answer: Availability is whether the system can be reached and respond right now. Reliability is whether it keeps behaving correctly over time despite faults (measured via MTBF/MTTR). Durability is whether data, once accepted, survives whatever happens afterward (crashes, disk failure). They're independent axes — a system can be available with non-durable data (fast, but loses recent writes on crash), durable with poor availability (data is safe but currently unreachable), or reliable in normal operation but with a durability gap that only shows up during a crash. Conflating them produces wrong answers: "we're highly available" says nothing about whether a crash loses data, and vice versa.

The trap: answering a durability question ("what happens to data on a crash?") with an availability answer ("we have redundant servers so we're always up") — redundant servers being reachable doesn't by itself guarantee the data on them is durable.

**Q (High): Why is "we replicate the data, so we don't need backups" a dangerous assumption?**

Answer: Replication keeps multiple live copies of the *current* state in sync — which means it faithfully propagates mistakes too: a bad delete, a buggy mass update, or corruption written by the application gets copied to every replica just as reliably as a correct write would be. Replication protects against a single machine's hardware failure; it does nothing against logical/application-level data loss. Backups, especially point-in-time ones, are what let you recover to a state *before* the mistake happened, which replication alone cannot do.

The trap: treating "replicated" and "backed up" as synonyms — they protect against different classes of data loss, and a system with only one of them is still exposed to the other.

**Q (Medium): What does it mean for a write to be "durable," precisely, and when should a database acknowledge it?**

Answer: A write is durable once it's guaranteed to survive a crash, power loss, or single-disk failure — typically meaning it's been fsynced to disk (not just sitting in an OS or application buffer) and, in a replicated system, often confirmed on enough replicas to survive losing any one of them. With asynchronous replication, a write acknowledged by the primary alone is lost if the primary dies before shipping it and a replica is promoted, so "replicated" is not the same as "durable at ack time". A database should acknowledge a write to the client only after that durability guarantee is actually met; acknowledging earlier (e.g. right after accepting the write into memory) is faster but means a crash immediately after acknowledgment can silently lose data the client believes was saved.

The trap: assuming "the database returned success" automatically means "the data survived a crash the next instant" — that's only true if the acknowledgment was deferred until the durability guarantee was actually satisfied.

**Q (Medium): What are MTBF and MTTR, and which one is usually cheaper to improve?**

Answer: MTBF (mean time between failures) is how long a system typically runs before failing; MTTR (mean time to recovery) is how long it takes to get back after one. Availability is roughly MTBF ÷ (MTBF + MTTR). In practice MTTR is usually the cheaper lever: you can't stop disks, networks and deploys from failing, but you can detect failures in seconds instead of minutes, fail over automatically, roll back a bad deploy in one step and have a runbook ready. Halving MTTR improves availability as much as doubling MTBF, and it's usually far easier to achieve.

The trap: spending all the effort on preventing failures (more expensive hardware, change freezes) and none on recovering faster, when fast detection and recovery are usually the bigger win.

**Q (Medium): What's the difference between a fault and a failure?**

Answer: A fault is one component deviating from its specification: a disk returning errors, a node crashing, a network link dropping packets. A failure is the system as a whole not providing the service users expect. Fault tolerance is the work of stopping faults from turning into failures: a replicated database tolerates a disk fault without users noticing. The distinction matters because you design for faults to happen constantly (at scale, some disk is always failing) and judge the design by whether failures occur.

The trap: aiming to eliminate faults. At scale they're guaranteed; the goal is for the system to absorb them, and to test that it does, for example by injecting faults deliberately.

**Q (Low): What's the practical difference between erasure coding and full replication for durability, and why would a system pick one over the other?**

Answer: Full replication keeps complete, independent copies of the data (e.g. 3x replication means 3 full copies) — simple and fast to read from any copy, but storage cost scales linearly with the number of copies. Erasure coding splits data into fragments plus additional parity fragments, such that the original can be reconstructed from a subset of them — achieving comparable or better durability with significantly less storage overhead than full replication, at the cost of more CPU to encode and reconstruct, and typically higher latency to read when reconstruction is needed. Large-scale blob storage systems often prefer erasure coding specifically because storage cost at that scale dominates, and reconstruction is a rare-enough event that its cost is acceptable.

The trap: assuming erasure coding is strictly better — it trades CPU and reconstruction complexity for storage savings, which only pays off when storage cost is the dominant concern.

## Self-Assessment

- [ ] I can state the difference between availability, reliability, and durability without reusing one to define another.
- [ ] I can explain exactly when a write becomes durable and why acknowledging earlier is risky.
- [ ] I can explain why replication alone doesn't substitute for backups.
- [ ] I can explain how asynchronous replication plus failover loses acknowledged writes.
- [ ] I can compare the storage overhead and loss tolerance of 3x replication and a (10, 4) erasure code.

## Links

- **Builds on:** [3.2 Availability](02-availability.md)
- **Deeper in:** [3.6 Fault tolerance and disaster recovery](06-fault-tolerance-and-disaster-recovery.md)
- **Next:** [3.4 Latency and throughput](04-latency-and-throughput.md)
