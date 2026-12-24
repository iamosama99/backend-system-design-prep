# 7.8 Probabilistic Data Structures

## Quick Reference

| | |
|---|---|
| Bloom filter | "Have I seen this?" in about 10 bits per item at 1% error. False positives possible, false negatives never. No deletes in the standard form |
| Count-Min Sketch | "How often has this appeared?" in fixed memory. Only overestimates; error is a fraction of the total count, so it's accurate for frequent items, poor for rare ones |
| HyperLogLog | "How many distinct items?" to within about 1% using 12 KB, for any cardinality. Sketches merge, so per-shard or per-hour counts combine |
| When to use | The exact answer would need memory proportional to the data, and a small, bounded error is acceptable or can be checked |
| Biggest trap | A Bloom filter where a false positive is unacceptable and nothing double-checks its "maybe" |

## What Is This?

Probabilistic data structures, often called **sketches**, answer questions about huge sets or streams using a small, fixed amount of memory, in exchange for a small, controlled error. The three that come up most in system design:

- **Bloom filter:** set membership. "Is this URL in the set of URLs already crawled?" Answers "definitely not" or "probably yes".
- **Count-Min Sketch:** frequency. "Roughly how many times has this hashtag appeared in the last hour?"
- **HyperLogLog:** cardinality. "Roughly how many distinct users visited this page today?"

Each one hashes items into a compact array and accepts that different items occasionally collide. The error is bounded by the size of the structure, so you choose memory and accuracy up front, and the memory doesn't grow with the number of items (HyperLogLog, Count-Min) or grows by only a few bits per item (Bloom).

## Why Does It Exist?

Exact answers to these questions need memory proportional to the data:

- Remembering every URL a crawler has seen, at billions of URLs averaging around 100 bytes, takes hundreds of gigabytes just for the strings, before index overhead.
- Counting distinct visitors exactly means keeping every visitor ID: a set of 1 billion 64-bit IDs is at least 8 GB, and that's for **one** counter. Per page per day, it's impossible.
- Counting the frequency of every hashtag, search term or IP address in a high-volume stream means a counter for every distinct value ever seen, most of which appear once.

Often a small error doesn't matter. A dashboard showing 1,204,331 unique visitors instead of 1,210,000 is just as useful. A crawler that skips one in a hundred new URLs by mistake loses little. A trending list built from approximate counts picks the same top items. And when a small error **does** matter, a sketch can still act as a cheap filter in front of an exact check, removing most of the expensive work.

**Check yourself:** A storage engine keeps data in dozens of sorted files on disk. A read for a key that doesn't exist must check every file. How could a small structure per file make most of those checks unnecessary, and what kind of error can that structure tolerate?

## How It Works

### Bloom filters

A Bloom filter is an array of m bits, all initially 0, and k hash functions that each map an item to a position in the array.

- **Add:** hash the item with each of the k functions and set those k bits to 1.
- **Query:** hash the item the same way. If **any** of the k bits is 0, the item was definitely never added. If all are 1, it was **probably** added, because those bits might have been set by other items.

```mermaid
graph LR
  A["add('cat'): hashes → 2, 5, 9"] -->|set bits 2, 5, 9| B["bits 0-15: 0 0 1 0 0 1 0 0 0 1 0 0 0 0 0 0"]
  B --> Q1["query('cat'): bits 2, 5, 9"]
  B --> Q2["query('dog'): bits 5, 9, 12"]
  Q1 -->|all set| M[probably present]
  Q2 -->|bit 12 is 0| N[definitely not present]
```

So a Bloom filter has **false positives** (it says "maybe" for an item never added) but **no false negatives** (it never says "no" for an item that was added). That asymmetry decides where it can be used: the "no" answer is certain and lets you skip work; the "maybe" answer has to be acceptable as is, or be checked against the real data.

**Sizing.** After n items are added to m bits with k hashes, the false-positive rate is about p ≈ (1 − e^(−kn/m))^k: the chance that all k bits an absent item checks are already set. It rises steeply as n grows past what m was sized for. Choosing m and k to minimize it for a target p gives:

- bits needed: m = −n · ln(p) / (ln 2)², about **9.6 bits per item at 1%**, 14.4 at 0.1%;
- best number of hash functions: k = (m/n) · ln 2, about **7 at 1%**, 10 at 0.1%;
- each 10× reduction in false positives costs about 4.8 more bits per item.

For 1 billion items at 1%: about 9.6 billion bits, or 1.2 GB, compared with hundreds of GB for the items themselves.

```typescript
import { createHash } from "node:crypto";

class BloomFilter {
  readonly m: number; // bits
  readonly k: number; // hash functions
  private bits: Uint8Array;

  constructor(expectedItems: number, falsePositiveRate: number) {
    this.m = Math.ceil((-expectedItems * Math.log(falsePositiveRate)) / Math.LN2 ** 2);
    this.k = Math.max(1, Math.round((this.m / expectedItems) * Math.LN2));
    this.bits = new Uint8Array(Math.ceil(this.m / 8));
  }

  // k positions from two 64-bit hashes: h1 + i·h2 (Kirsch–Mitzenmacher). BigInt keeps this exact when m
  // is billions of bits, beyond 32-bit integer math. Use a fast non-crypto hash in production.
  private positions(item: string): number[] {
    const d = createHash("sha256").update(item).digest();
    const h1 = d.readBigUInt64BE(0);
    const h2 = d.readBigUInt64BE(8) | 1n;
    const m = BigInt(this.m);
    return Array.from({ length: this.k }, (_, i) => Number((h1 + BigInt(i) * h2) % m));
  }

  // Plain division, not >> and &, which are 32-bit and would wrap for positions past 2^31.
  add(item: string): void {
    for (const p of this.positions(item)) this.bits[Math.floor(p / 8)] |= 1 << (p % 8);
  }

  mightContain(item: string): boolean {
    return this.positions(item).every((p) => (this.bits[Math.floor(p / 8)] & (1 << (p % 8))) !== 0);
  }
}
```

**Things to know about Bloom filters:**

- **Size them for the final item count.** The false-positive rate is only as designed up to n items; beyond that, more bits are 1 and the rate climbs steeply. A filter sized for 10 million items holding 50 million gives far worse than 1%. Scalable Bloom filters add new, larger filters as the old ones fill.
- **No deletes.** Clearing an item's bits would also clear bits shared with other items, creating false negatives, which a Bloom filter promises never to have. Options when deletes are needed:
  - **Counting Bloom filter:** a small counter (typically 4 bits) per position instead of a bit; add increments, delete decrements. About 4× the memory.
  - **Cuckoo filter:** stores short fingerprints in a cuckoo hash table; supports deletes and uses less space than a Bloom filter at false-positive rates below about 3%.
  - **Rebuild periodically** from the source of truth.
  - **Rotate time-windowed filters:** for "seen in the last 24 hours", keep one filter per hour and query them all; drop the oldest each hour.
- **Two filters with the same size and hash functions can be combined** with a bitwise OR to get the union.

**Where Bloom filters appear:**

- **LSM storage engines (6.4):** Cassandra, RocksDB, HBase and Bigtable keep a Bloom filter per SSTable, so a read skips files that definitely don't hold the key. A miss is checked against the file, so false positives cost only a wasted read. RocksDB's common setting is 10 bits per key, about 1%.
- **Web crawlers (11.8):** "have we already queued this URL?" A false positive means skipping a URL that wasn't crawled, which is acceptable at a small rate.
- **CDNs and caches:** caching an object only on its second request, tracked with a Bloom filter, keeps "one-hit wonders" (objects requested once and never again, a large share of all objects) from evicting useful content.
- **Avoiding pointless lookups:** checking a large blocklist or a database for keys that mostly don't exist (a password-breach list, a "has this user seen this post" check for recommendations), or filtering rows before a distributed join.

### Count-Min Sketch

A Count-Min Sketch estimates how many times each item has appeared in a stream. It's a table of d rows by w columns of counters, with one hash function per row.

- **Add an item:** in each row, hash the item to a column and increment that counter.
- **Estimate an item's count:** in each row, read its counter, and take the **minimum** across rows.

```mermaid
graph TB
  I["add('#worldcup')"] --> R1["row 1: col 3 += 1"]
  I --> R2["row 2: col 7 += 1"]
  I --> R3["row 3: col 1 += 1"]
  Q["estimate('#worldcup')"] --> M["min(row1[3], row2[7], row3[1])"]
```

Each counter holds the item's true count plus the counts of whatever other items hashed to the same cell. Collisions only add, so every row **overestimates** (never underestimates), and the minimum is the row with the least collision noise.

The guarantee: with w = ⌈e/ε⌉ columns and d = ⌈ln(1/δ)⌉ rows, the estimate exceeds the true count by at most ε·N with probability 1 − δ, where N is the **total** of all counts. For ε = 0.001 and δ = 0.01: 2,719 columns × 5 rows of 4-byte counters, about 54 KB, regardless of how many distinct items there are.

The catch is in "ε·N". With a billion events, the error bound is up to a million. For an item that appeared 50 million times, that's 2%; for an item that appeared 200 times, the estimate is noise. Count-Min is good at **heavy hitters** (frequent items) and useless for rare ones.

```typescript
class CountMinSketch {
  private table: Uint32Array;

  constructor(private width: number, private depth: number) {
    this.table = new Uint32Array(width * depth);
  }

  private cell(item: string, row: number): number {
    const h = createHash("sha256").update(`${row}:${item}`).digest().readUInt32BE(0);
    return row * this.width + (h % this.width);
  }

  add(item: string, count = 1): void {
    for (let r = 0; r < this.depth; r++) this.table[this.cell(item, r)] += count;
  }

  estimate(item: string): number {
    let min = Infinity;
    for (let r = 0; r < this.depth; r++) min = Math.min(min, this.table[this.cell(item, r)]);
    return min;
  }
}
```

**Top-k with a sketch.** A Count-Min Sketch can't list its items; it only answers queries about items you name. For top-k (trending hashtags, most-requested keys), pair it with a small min-heap of the current top k: for each event, add it to the sketch, estimate its count, and if the estimate beats the smallest in the heap, insert or update it there. For a sliding window ("trending in the last hour"), keep one sketch per minute and sum or rotate them; sketches of the same dimensions merge by adding counters cell by cell. Algorithms such as Space-Saving solve top-k directly with a fixed set of counters and are common alternatives (11.19).

**Where Count-Min appears:** trending and top-k lists, detecting hot keys in a cache or database so they can be replicated or split (10.3), spotting abusive IPs or heavy users in network traffic, and frequency features in recommendation and ad systems.

### HyperLogLog

HyperLogLog estimates the number of **distinct** items in a set, using a fixed amount of memory however large the set.

The intuition: hash each item to a uniformly random bit string. About half of hashes start with `1`, a quarter with `01`, an eighth with `001`. If the longest run of leading zeros you've seen is 20, you've probably seen around 2²⁰ distinct items. Duplicates don't matter, because the same item always gives the same hash. One such estimate is very noisy, so HyperLogLog splits the stream into many buckets and averages:

1. Hash each item to 64 bits.
2. Use the first p bits to pick one of m = 2^p **registers** (for p = 14, 16,384 registers).
3. In the remaining bits, find the position of the first 1 bit; store it in the register if it's larger than what's there.
4. To estimate, combine the registers with a harmonic mean, multiply by a constant, and apply corrections for very small and very large counts.

The standard error is 1.04/√m. With 16,384 registers of 6 bits each, that's **12 KB** for about **0.81%** error, whether the set has a thousand items or a trillion. Redis's implementation uses exactly that, and stores small sets in a sparse encoding that takes far less.

```typescript
// Daily unique visitors per page with Redis HyperLogLog: 12 KB per key at most, ~0.81% error.
await redis.pfadd(`uv:${pageId}:${day}`, visitorId);
const today = await redis.pfcount(`uv:${pageId}:${day}`);

// Merging: unique visitors over the week, without double-counting people who came on several days.
await redis.pfmerge(`uv:${pageId}:week`, ...days.map((d) => `uv:${pageId}:${d}`));
const week = await redis.pfcount(`uv:${pageId}:week`);
```

**Merging** is HyperLogLog's other big advantage: the union of two sketches is the register-wise maximum, and it's exactly as accurate as a sketch built from the combined stream. So you can count per shard and merge, count per hour and merge into days, or keep per-country sketches and merge into a global count. Exact distinct counts can't be added like that: a visitor who came on Monday and Tuesday would be counted twice.

What it can't do well: **intersections** ("users who visited both A and B") can be computed by inclusion-exclusion (|A| + |B| − |A ∪ B|), but the error is relative to the size of the sets, not the intersection, so small overlaps of large sets come out as noise. It also can't list the items or say whether a particular item is in the set.

**Where HyperLogLog appears:** Redis (`PFADD`, `PFCOUNT`, `PFMERGE`), approximate distinct counts in analytics databases (BigQuery's `APPROX_COUNT_DISTINCT`, Trino and Presto's `approx_distinct`, Druid, ClickHouse's `uniq`, Elasticsearch's cardinality aggregation), and unique view counts on social and content sites.

### Other sketches worth naming

- **Quantile sketches (t-digest, KLL, DDSketch):** estimate percentiles such as p99 latency in small, mergeable structures. Averaging per-server p99s is wrong; merging their sketches isn't.
- **MinHash:** estimates how similar two sets are (Jaccard similarity), used for near-duplicate detection in crawlers and search.
- **Reservoir sampling:** keeps a uniform random sample of fixed size from a stream of unknown length.

### When approximate answers are fine

| Fine | Not fine, or needs an exact check behind it |
|---|---|
| Analytics dashboards, unique visitor and view counts | Billing, quotas that are charged for, financial totals |
| Trending lists, top-k, hot-key detection | Inventory, seat counts, anything enforcing a hard limit |
| Skipping work that would find nothing (LSM reads, cache admission) | Deduplicating payments or orders by Bloom filter alone |
| Crawl deduplication, recommendation filtering | Security decisions where a false positive blocks a legitimate user with no appeal |

The pattern on the right: use the sketch as a pre-filter, and send its uncertain answers to an exact check. A Bloom filter's "definitely not" can skip the database; its "maybe" goes to the database.

**Check yourself:** A team proposes a Bloom filter of processed message IDs, with no other record, to skip duplicate payment events. What happens to 1% of legitimate events, and how would you change the design?

## Trade-offs

- **Bloom filter vs a hash set:** about 10 bits per item at 1% instead of the full keys plus overhead, often 50–100× smaller. Costs: false positives, no listing of items, no deletes in the standard form, and a size fixed for an expected count.
- **Lower false-positive rate vs memory:** each 10× fewer false positives costs about 4.8 more bits per item and more hash computations per operation.
- **Bloom vs cuckoo filter:** cuckoo filters support deletes and are smaller below about 3% false positives, but insertion can fail when the table is nearly full, and they're less widely available.
- **Count-Min vs exact counters:** fixed memory regardless of how many distinct items there are, at the cost of overestimates bounded by a fraction of the total stream, so rare items' counts are unreliable. Exact counters per item are better when the number of distinct items is manageable.
- **HyperLogLog vs exact distinct counts:** 12 KB and mergeable versus memory proportional to the number of distinct items and no merging. Exact counts are needed when the number is billed or audited.

## Numbers to Know

- Bloom filter: about 9.6 bits per item and 7 hashes for 1% false positives; 14.4 bits and 10 hashes for 0.1%. 1 billion items at 1% ≈ 1.2 GB.
- Counting Bloom filter: about 4× the memory of a standard one (4-bit counters).
- Count-Min Sketch: width e/ε, depth ln(1/δ). ε = 0.1%, δ = 1% → about 2,700 × 5 counters, about 54 KB. Error up to ε × total count.
- HyperLogLog: standard error 1.04/√m; Redis uses 16,384 registers in 12 KB for 0.81%.
- Exact distinct set of 1 billion 64-bit IDs: at least 8 GB per counter, before hash-table overhead.

## Gotchas

- **A Bloom filter where false positives are unacceptable and there's no fallback check.** Some fraction of items never added will be reported as present: a legitimate payment dropped as a "duplicate", an available username rejected, a safe URL blocked. Use the filter only to skip work on "definitely not", and confirm every "maybe" against the source of truth, or use an exact structure.
- **Needing deletes from a standard Bloom filter.** Clearing bits creates false negatives for other items. Use a counting Bloom filter or a cuckoo filter, rotate time-windowed filters, or rebuild from the source of truth.
- **Exact distinct counts over billions of events.** A set of every ID per counter needs gigabytes each and can't be merged across shards or time periods without double counting. Use HyperLogLog (12 KB, ~1% error, mergeable) unless the number is billed or audited.
- **Overfilling a Bloom filter** beyond its designed item count, so the false-positive rate climbs far above target.
- **Trusting Count-Min estimates for rare items,** where the collision error is larger than the true count.
- **Estimating intersections of HyperLogLogs** for small overlaps of large sets.

**Check yourself:** You need "number of distinct users who did X in each of the last 30 days, and over the whole 30 days". Why is HyperLogLog a better fit than 30 exact sets, and what's the one question it answers poorly?

## Interview Questions

**Q (High): How does a Bloom filter work, and what kinds of errors can it make?**

Answer: It's a bit array plus k hash functions. Adding an item sets the k bits its hashes point to; querying checks those k bits. If any is 0, the item was definitely never added; if all are 1, it probably was, because other items may have set those bits. So it can give false positives but never false negatives. The false-positive rate depends on bits per item and the number of hashes: about 9.6 bits per item and 7 hashes give 1%. It can't list its items or delete them in its standard form, and its error rate rises if you add more items than it was sized for.

The trap: saying it can have false negatives, or that it stores the items.

**Q (High): How would you count unique visitors per page per day, over billions of events a day?**

Answer: With a HyperLogLog per page per day, for example Redis `PFADD uv:{page}:{day} {visitorId}` and `PFCOUNT`. Each sketch uses at most 12 KB (much less for small pages, thanks to sparse encoding) and is accurate to about 0.8%. Exact counting would need a set of every visitor ID per page per day, gigabytes for popular pages, and couldn't be combined: weekly uniques aren't the sum of daily uniques. HyperLogLogs merge losslessly (`PFMERGE`), so weekly, monthly or cross-shard counts come from merging dailies. If a number is billed, compute it exactly in a batch job instead.

The trap: exact distinct counts over billions of events, or summing daily uniques into weekly ones.

**Q (Medium): Size a Bloom filter for 1 billion URLs with a 1% false-positive rate.**

Answer: Bits per item = −ln(0.01) / (ln 2)² ≈ 9.6, so about 9.6 billion bits, which is 1.2 GB, with k = 9.6 × ln 2 ≈ 7 hash functions. For 0.1%, about 14.4 bits per item (1.8 GB) and 10 hashes. Compare with storing the URLs themselves, around 100 bytes each, so 100 GB plus index overhead. Size it for the final count, not today's: if the crawl will reach 5 billion URLs, either size for that, partition the filter by host hash across crawler nodes, or use a scalable Bloom filter that adds layers as it fills.

The trap: sizing for the current item count and letting the false-positive rate climb as the set grows.

**Q (Medium): A team wants to use a Bloom filter of processed event IDs to drop duplicate payment events. What do you think?**

Answer: As the only check, no. At 1% false positives, about 1 in 100 new, legitimate payment events would be reported as already seen and dropped: real payments lost. A Bloom filter is safe only where its "maybe" is acceptable or verified. Here it can serve as a pre-filter: "definitely not seen" goes straight to processing, and "maybe seen" is checked against an exact store, such as a unique constraint on the event ID in the payments table, which is the real guarantee (7.6). Since duplicates are rare, almost every event takes the fast path.

The trap: a Bloom filter where false positives are unacceptable and there's no fallback check.

**Q (Medium): You need to remove items from your Bloom filter. What are your options?**

Answer: You can't from a standard Bloom filter: clearing an item's bits also clears bits shared with other items, creating false negatives. Options: a counting Bloom filter, with small counters instead of bits, so deletes decrement (about 4× the memory, and counters can overflow); a cuckoo filter, which stores fingerprints and supports deletes with good space efficiency at low error rates; if items expire by time, a set of rotating filters (one per hour, drop the oldest); or periodically rebuilding the filter from the source of truth.

The trap: needing deletes from a standard Bloom filter and clearing bits anyway.

**Q (Medium): How would you find the top 100 trending hashtags in a stream of millions of posts per minute?**

Answer: Partition the stream (Kafka) across workers. On each, keep a Count-Min Sketch for the current time window plus a min-heap of the top 100: for each hashtag, update the sketch, estimate its count, and if it beats the heap's minimum, insert or update it. Each window's sketch is a fixed size (tens of KB), and their results combine in one of two ways. If the stream is partitioned by hashtag, each worker's top 100 is final for its hashtags, and a merger takes the top 100 of their union. If it's partitioned randomly, the sketches merge by adding counters, and the merger re-estimates the union of all candidate lists against the merged sketch. For "the last hour", keep one sketch per minute and combine the latest 60. Count-Min only overestimates, and only by a fraction of the total count, so heavy hitters are ranked accurately; rare hashtags aren't, but they don't matter for a top 100 (11.19).

The trap: keeping an exact counter for every hashtag ever seen, most of which appear once.

**Q (Low): Can you combine HyperLogLogs, and can you compute intersections with them?**

Answer: Unions, yes, exactly: the union sketch is the register-wise maximum of the inputs, with the same accuracy as a sketch built over the combined data. That's how per-shard, per-hour or per-region counts become global or longer-period counts. Intersections only approximately, through |A| + |B| − |A ∪ B|. The error of each term is about 1% of the set sizes, so if A and B each have 10 million members and overlap by 50,000, the error (around 100,000 or more) swamps the answer. For intersections, use MinHash-based sketches or compute exactly in a batch job.

The trap: estimating small intersections of large sets with HyperLogLog.

## Self-Assessment

- [ ] Explain how a Bloom filter works, why it has false positives but no false negatives, and size one for a given n and p.
- [ ] Describe the options when a Bloom filter needs deletes.
- [ ] Explain Count-Min Sketch's update and query, why it only overestimates, and why it's poor for rare items.
- [ ] Explain HyperLogLog's idea, its memory and error, and why mergeability matters.
- [ ] Name where each structure appears in real systems.
- [ ] Decide whether an approximate answer is acceptable for a given use, and design an exact fallback when it isn't.

## Links

- **Builds on:** [6.4 Storage engines](../phase-06-databases/04-storage-engines.md)
- **Deeper in:** [10.3 Hot keys and the celebrity problem](../phase-10-scaling-patterns/03-hot-keys.md)
- **Used in:** [11.8 Web crawler](../phase-11-design-problems/08-web-crawler.md), [11.19 Top K trending](../phase-11-design-problems/19-top-k-trending.md)
- **Next:** [7.9 Gossip and failure detection](09-gossip-and-failure-detection.md)
