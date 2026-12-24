# 4.3 Storage and bandwidth

## Quick Reference

| | |
|---|---|
| Base formula | Size per item × count of items × retention period |
| Replication overhead | Multiply by replication factor (commonly 3x) |
| Index overhead | Add 10–30%+ of raw size in total, more with several or wide indexes |
| Hot vs cold | Hot data on expensive fast storage; cold data on cheap slow storage |
| Ingress vs egress | Data coming in vs data going out — usually priced and capacity-planned separately |

## What Is This?

Estimating how much storage and network bandwidth a system needs, by multiplying a per-item size by a count and a time window, then correcting for the overheads real systems always carry: replication, indexes, and growth over time. The same mechanical multiplication also drives estimating network bandwidth from request rate and payload size.

## Why Does It Exist?

Storage and bandwidth cost real money and have real physical limits — this estimate is what decides whether a design needs a single database or a sharded cluster, whether all data fits on fast storage or needs tiering, and whether network bandwidth (not just compute or query capacity) could become the bottleneck. Skipping the overhead corrections (replication, indexes) is the most common way this kind of estimate ends up quietly wrong by 3-5x.

**Check yourself:** If a raw dataset is 10 TB and the system replicates data 3x, is the actual storage needed 10 TB or 30 TB?

## How It Works

### The base formula

```
Total storage = size per item × items per day × retention in days
```

Example: a chat app with 50 million daily users each sending 40 messages a day, so 2 billion messages a day, each averaging 100 bytes (text + metadata), retained for 5 years (the same inputs as the chat example in 4.5): 100 bytes × 2,000,000,000/day = 200 GB/day; × 365 days × 5 years ≈ 365 TB of raw message data over 5 years.

### Replication and index overhead

Raw data size is never the actual storage requirement:

- **Replication**: data is typically stored on multiple nodes for durability and availability (3.3) — a replication factor of 3 (common default) means actual storage need is 3x the raw data size.
- **Indexes**: databases add indexes to support fast lookups, and each index itself consumes storage proportional to the indexed field(s) across every row — a reasonable rule of thumb is to add 10-30%+ of raw data size in total, more for several indexes or indexes on large fields. Small rows suffer most, because each index entry costs about the same however small the row is.

Continuing the example: 365 TB raw × 3 (replication) ≈ 1.1 PB, then +20% for indexes ≈ ~1.3 PB actual storage needed — more than 3.5x the raw number. That gap is the difference between "a few large database servers" and "a sharded cluster of dozens", which is the decision the estimate exists to make.

```mermaid
graph LR
  R["Raw data: 365 TB"] --> Rep["× 3 replication: ~1.1 PB"]
  Rep --> Idx["+ ~20% indexes: ~1.3 PB"]
```

### Five-year growth

Retention and growth need to be projected forward, not just computed for today's volume — a system estimated only for current data size will need re-architecting far sooner than planned if growth isn't accounted for. A common approach: estimate current daily/monthly volume, apply an assumed growth rate (from current trends or business projections), and sum (or integrate) that growth over the planning horizon (often 3-5 years) rather than just multiplying today's rate by the horizon length, which understates total storage if growth is non-trivial.

### Hot vs cold data

Not all stored data is accessed at the same rate. **Hot data** (recent, frequently accessed — recent messages, recent orders) justifies fast, more expensive storage (SSD-backed databases, in-memory caches). **Cold data** (old, rarely accessed — year-old chat history, archived logs) can move to far cheaper storage tiers (object storage with infrequent-access pricing, or archival tiers) at the cost of higher retrieval latency, which is usually fine since it's rarely retrieved. Cheaper tiers have their own charges: a fee per GB retrieved, a minimum storage period (often 30–180 days) billed even if you delete early, and on deep archive tiers, retrievals that take hours. Data that is read back often belongs on a warmer tier. This split can dramatically cut the *cost* of a given total storage estimate, even though it doesn't change the raw byte count (3.8 covers the cost-tiering decision in more depth).

### Ingress vs egress for bandwidth

The same type of estimate applies to network bandwidth, using request rate (4.2) and payload size instead of item count and item size:

```
Bandwidth ≈ requests/sec × average payload size
```

**Ingress** (data coming into the system — uploads, writes) and **egress** (data leaving — downloads, responses, cross-region replication) are usually estimated and often priced separately, and can have very different volumes: a video platform's egress (serving video to many viewers) vastly exceeds its ingress (creators uploading), while a backup/storage service might see the reverse. Conflating the two into a single "bandwidth" number misses that asymmetry and the different cost/capacity implications of each direction. Major clouds generally don't charge for ingress but do charge for egress to the internet, typically a few cents to about ten cents per GB depending on volume.

Worked example: an image service serves 5,000 images a second at peak, averaging 100 KB each.

```
Egress = 5,000 /s × 100 KB = 500 MB/s = 500 × 8 = 4,000 Mb/s = 4 Gbps
Per month (average ≈ peak ÷ 3) ≈ 167 MB/s × 2.6 million s ≈ 430 TB
```

4 Gbps at peak fits a single 10 Gbps network interface on paper but leaves little room, and 430 TB a month at a few cents per GB is tens of thousands of dollars. Both point to a CDN: it takes most of the bytes off the origin and is cheaper per GB at volume. Uploads for the same service might be 50 a second × 2 MB = 100 MB/s = 0.8 Gbps, so ingress is a fifth of egress here; for video, where each upload is watched many times, egress outweighs ingress by hundreds of times (4.5).

**Check yourself:** For a video streaming service, would you expect ingress or egress to dominate, and by roughly how much?

## Trade-offs

Over-provisioning storage (sizing conservatively above the estimate) costs money sitting idle; under-provisioning risks a disruptive migration or outage when the system runs out of room. The hot/cold tiering decision trades a small amount of added complexity (managing data movement between tiers, and higher latency for cold-data access) against a potentially large cost reduction, which is usually worth it once cold data becomes a meaningful fraction of total volume.

## Numbers to Know

- Replication factor: commonly 3x for durability-critical data.
- Index overhead: rough rule of thumb, 10-30%+ of raw size in total, depending on index count and size.
- Egress to the internet: a few cents to about ten cents per GB on major clouds; ingress usually free.
- Seconds in a day (86,400) and powers-of-two conversions (4.1) underpin every multiplication here.

## Gotchas

- Forgetting replication and indexes — using raw data size alone as "the storage requirement" understates actual need, often by 3x or more once both are accounted for.
- Mixing bits and bytes — network bandwidth is often quoted in bits per second (Mbps, Gbps) while storage is quoted in bytes; converting between the two (÷8 or ×8) incorrectly throws off the estimate by a factor of 8.
- Keeping everything on hot storage — defaulting all data, including old/rarely-accessed data, to the fastest storage tier inflates cost without any real performance benefit for data nobody is actually reading.

**Check yourself:** A network bandwidth estimate comes out to "500 Mbps" but the next calculation treats it as "500 MB/s." What's the error, and how large is it?

## Interview Questions

**Q (High): Why would a naive storage estimate based only on raw data size be significantly wrong?**

Answer: Raw data size ignores replication (data is typically stored on multiple nodes for durability — commonly 3x) and index overhead (each meaningful index adds roughly 10-30%+ on top of the base data size). A raw estimate of, say, 20 TB could actually require 70+ TB once both are applied — more than 3x the naive number. Skipping these corrections produces a storage estimate that looks complete but would significantly under-provision real infrastructure.

The trap: presenting raw data size as "the storage requirement" without separately calling out replication and index overhead as distinct multipliers on top of it.

**Q (High): How would you estimate network bandwidth for a service, and why should ingress and egress be considered separately?**

Answer: Bandwidth is roughly request rate (from 4.2's traffic estimate) times average payload size, computed separately for data coming in (ingress — uploads, writes) and data going out (egress — downloads, responses, replication traffic), because the two can differ by a large factor depending on the product. A video platform's egress (serving video to viewers) vastly exceeds its ingress (creator uploads); a backup service might see the reverse. Treating bandwidth as one combined number misses which direction actually dominates capacity planning and cost, since cloud providers typically price and cap the two directions differently as well.

The trap: computing a single combined "bandwidth" figure and missing that one direction (often egress) is the actual bottleneck or cost driver, not the average of the two.

**Q (High): Estimate five-year storage for a photo-sharing app with 10 million daily uploads.**

Answer: State the assumptions, then multiply. Average stored photo about 2 MB after compression, plus a few smaller sizes (thumbnails, medium) adding roughly 25%, so about 2.5 MB per upload. Per day: 10M × 2.5 MB = 25 TB. Per year: 25 TB × 365 ≈ 9 PB. Five years: about 45 PB of unique data, more if uploads grow. Object storage durability (replication or erasure coding) is usually built into the price, so don't triple it a second time, but metadata in the database (around 1 KB per photo, so 18 billion rows and about 18 TB before indexes and replicas) is sized separately. The decision it drives: photo bytes go to object storage with a lifecycle rule moving old photos to a cheaper tier, and metadata goes in a sharded database.

The trap: forgetting replication and indexes on the parts where you pay for them (the metadata database), or double-counting them on object storage, where durability is already in the price.

**Q (Medium): Why does splitting data into hot and cold tiers reduce cost without reducing the total amount of data stored?**

Answer: The split doesn't change the raw byte count — it changes *where* those bytes live. Hot (frequently accessed) data justifies fast, expensive storage because its access rate makes that cost worthwhile; cold (rarely accessed) data gets moved to far cheaper storage tiers that trade higher retrieval latency for much lower cost per byte — a good trade as long as the data really is rarely read, because cold tiers charge per GB retrieved, bill a minimum storage period, and on archive tiers take hours to return data. Data that gets read back regularly costs more on a cold tier than on a warm one. The total data size is unchanged; only the cost per byte of storing it is reduced.

The trap: treating a hot/cold tiering strategy as a way to reduce total data volume, when it's actually a cost-optimization on where identical data physically lives.

**Q (Medium): Why isn't five-year storage just five times the first year?**

Answer: Because usage grows. If uploads grow 50% a year, year five's daily volume is about 5x year one's, and the five-year total is roughly 13x year one, not 5x. Even with flat traffic, retention matters: data that is kept forever accumulates, so the storage held at the end of year five is the sum of all five years, while data with a 90-day retention plateaus at 90 days' worth. State a growth assumption, apply it, and note which data is kept forever and which expires; those two numbers usually decide whether you need tiering and sharding from day one or later.

The trap: projecting linearly from today's volume. For a growing product, that understates the five-year figure by a factor of two or more.

**Q (Low): Why is confusing bits and bytes a particularly costly mistake in a bandwidth estimate?**

Answer: Network bandwidth is conventionally quoted in bits per second (Mbps, Gbps) while storage and payload sizes are conventionally quoted in bytes — an 8x difference. Treating "500 Mbps" as "500 MB/s" (or vice versa) introduces an 8x error directly into the estimate, which is large enough to flip a capacity-planning conclusion (e.g. whether a single network link is sufficient) even when every other part of the calculation was done correctly.

The trap: carrying a bits/bytes unit mismatch silently through a multi-step calculation, where it's much harder to spot than at the moment the number was first introduced.

## Self-Assessment

- [ ] I can apply replication and index overhead multipliers to a raw storage estimate and explain why each is needed.
- [ ] I can estimate network bandwidth from request rate and payload size, keeping ingress and egress separate.
- [ ] I can explain why hot/cold tiering reduces cost without changing total data volume.
- [ ] I can convert correctly between bits and bytes in a bandwidth calculation.

## Links

- **Builds on:** [4.1 Numbers to memorize](01-numbers-to-memorize.md)
- **Deeper in:** [3.8 Maintainability and cost](../phase-03-non-functional/08-maintainability-and-cost.md)
- **Next:** [4.4 Memory and server count](04-memory-and-server-count.md)
