# 5.18 Sharded counters

## Quick Reference

| | |
|---|---|
| Problem | One counter (likes, views, stock left) updated by thousands of writers per second; every update contends on one row or key |
| Fix | Split the counter into N shards (each write updates a random shard; the total is the sum), batch increments in memory, or both; show approximate counts where exact isn't needed |
| Reading | Sum on read for low read volume; cache the sum or roll it up periodically for high read volume |
| Choosing N | Peak writes per second ÷ what one shard handles comfortably, with headroom; grow N for hot counters only |
| Biggest trap | One row updated by millions of writers |

## What Is This?

A sharded counter is a single logical number, such as a post's like count, a video's view count, or the units sold in a flash sale, stored as several independent sub-counters. Writers increment one sub-counter chosen at random, so they don't contend with each other; readers add the sub-counters up, or read a total that's computed periodically.

It's a small pattern, but it shows up wherever something becomes popular: viral posts, live events, flash sales, trending pages. Interviewers use it to check whether you notice that one hot row can't scale no matter how big the database is.

## Why Does It Exist?

Incrementing a counter is a read-modify-write on one location. In a relational database, `UPDATE posts SET likes = likes + 1 WHERE id = 42` takes a row lock; concurrent updates to the same row queue behind each other, so throughput is limited to roughly one update per lock hold time, regardless of how many cores the database has. A single row typically handles hundreds to a few thousand updates per second before latency climbs and lock waits pile up. In a distributed key-value store, all updates to one key land on one partition and its replicas (a hot key, 10.3). Firestore historically documented about one sustained write per second per document. And under optimistic concurrency, contention on one item turns into retry storms.

A celebrity's post receiving 50,000 likes per second, or a live stream's view counter, exceeds that by orders of magnitude. Adding database nodes doesn't help, because the problem is one key, not total load. Splitting the key is the only way to spread its writes.

**Check yourself:** Your database cluster has 64 nodes and is 5% utilized overall, but like-count updates for one viral post are timing out. Why doesn't the spare capacity help?

## How It Works

### Splitting a counter into shards

```mermaid
graph LR
  W1[Writer] -->|+1| S3
  W2[Writer] -->|+1| S0
  W3[Writer] -->|+1| S7
  subgraph post42["Counter: likes for post 42"]
    S0[shard 0: 1,204]
    S1[shard 1: 1,187]
    S3[shard 3: 1,231]
    S7[shard 7: 1,199]
    SN[... shard 15]
  end
  S0 --> SUM[Reader: sum of shards = total]
  S1 --> SUM
  S3 --> SUM
  S7 --> SUM
  SN --> SUM
```

Store N rows (or keys) per counter: `(counter_id, shard_id) → count`. Each increment picks a shard at random (or by hashing the writer's ID) and updates only that row. With N shards, contention per row drops by about N, and in a partitioned store, the shard keys spread across partitions.

```typescript
const SHARDS = 16;

async function increment(counterId: string, by = 1): Promise<void> {
  const shard = Math.floor(Math.random() * SHARDS);
  await db.query(
    `INSERT INTO counter_shards (counter_id, shard, count) VALUES ($1, $2, $3)
     ON CONFLICT (counter_id, shard) DO UPDATE SET count = counter_shards.count + EXCLUDED.count`,
    [counterId, shard, by],
  );
}

async function read(counterId: string): Promise<number> {
  const { rows } = await db.query(
    `SELECT COALESCE(SUM(count), 0) AS total FROM counter_shards WHERE counter_id = $1`,
    [counterId],
  );
  return Number(rows[0].total);
}
```

In Redis, the same idea is N keys (`likes:42:0` ... `likes:42:15`) with `INCRBY`; in a Redis Cluster, the shard keys should hash to different slots so they land on different nodes (no shared hash tag).

### Summing on read vs periodic rollups

Splitting writes moves the cost to reads: every read now touches N rows instead of one. Which approach to take depends on read volume:

- **Sum on read:** fine when reads are rare relative to writes, or N is small. Reading 16 rows from one partition with an index is cheap; reading 16 keys across a cluster is a multi-key fetch.
- **Cached total:** cache the summed value with a short TTL (1–5 seconds). Reads hit the cache; at most one recomputation per TTL. This is the usual choice for display counts.
- **Periodic rollup:** a background job sums shards every few seconds and writes the total to a single field (for example `posts.like_count`) that readers use. Reads cost one lookup; the displayed value lags by the rollup interval.
- **Rollup plus folding:** the rollup can also move shard values into a base total and reset the shards, keeping shard rows small, but it must do so atomically per shard (subtract exactly what it read), or concurrent increments are lost.

For a post with 50,000 likes per second and 500,000 views per second of its count, summing 64 shards on each view is 32 million row reads per second; a 1-second cached total is one sum per second.

### Choosing the shard count

N ≈ peak writes per second for this counter ÷ comfortable writes per second per shard, with headroom. If one row handles about 500 contended updates per second comfortably and a counter peaks at 20,000 per second, N ≈ 40; round up to 64. Considerations:

- **Don't shard every counter the same.** Most counters are cold: a post with three likes doesn't need 64 rows. Start every counter with one shard and **grow N dynamically** for counters that get hot (detected by update rate or contention), keeping N per counter in metadata. Reads use the current N.
- **Reads cost grows with N**, so the right N balances write contention against read cost.
- **Storage:** N rows per counter × millions of counters adds up; another reason to shard only hot ones.

### Batching writes

Often cheaper than more shards: aggregate increments in memory and write them in bulk.

- Each app server keeps a local map `counterId → pending delta` and flushes every second: one `UPDATE ... + 347` instead of 347 updates. Across 200 servers, a viral post sees at most 200 writes per second instead of 50,000.
- Or send increment events to a stream (Kafka, 5.12) and have a consumer aggregate per counter per window before writing.

The cost: pending increments in a server's memory are lost if it crashes before flushing (unless they're first written to a durable log), and counts lag by the flush interval. For likes and views, both are usually acceptable. For stock levels or anything that must never be lost or exceeded, they aren't.

Increments are also not idempotent: a flush or `+1` that times out and is retried may have been applied already, and a stream consumer that crashes after writing a batch but before committing its offsets will apply it again on restart. Display counts can tolerate a rare double count. Where they can't, give each flush or batch an ID and record it in the same transaction as the update (skip IDs already applied), or store the consumer's offsets in the same transaction as the counts. Built-in counters such as Cassandra counter columns and DynamoDB's atomic `ADD` have the same problem on retry.

### Approximate counts

Many counts don't need to be exact or instant: "1.2M views", "10K+ likes". Accepting that opens cheaper options:

- **Display rounding and lag:** show a cached, rounded total updated every few seconds or minutes.
- **Sampling:** count 1 in 100 events and multiply by 100, for very high-volume, low-stakes counts.
- **Probabilistic structures:** HyperLogLog (7.8) counts *distinct* items (unique viewers) to within about 1% in 12 KB per counter, where an exact set of viewer IDs would take megabytes.

Be explicit about which counts must be exact. A like count can be approximate; a ledger balance, an inventory count used to prevent overselling, or a billing meter can't, and those need a different design (a single authoritative row with conditional decrements, or sharded inventory with per-shard limits, 10.5).

### Limits and decrements: sharded inventory

Counters that enforce a limit ("only 1,000 units") are harder to shard, because no single shard knows the total. A common approach is to split the limit itself: 1,000 units become 16 shards of about 62 units each; a purchase decrements a random shard with a conditional update (`WHERE remaining > 0`), and tries another shard if that one is empty. The total never goes below zero, and as stock runs low, more attempts fail and must try other shards, so the last few units are slower to sell. Periodic rebalancing moves remaining units between shards.

### CRDT counters

In multi-leader or multi-region systems, each replica can accept increments independently. A **G-Counter** (grow-only counter CRDT) stores one count per replica; each replica increments only its own entry; merging takes the per-replica maximum; the value is the sum. A **PN-Counter** keeps two G-Counters, one for increments and one for decrements, to support both. Replicas can merge in any order, any number of times, and always converge to the same total, without coordination (7.10). This is a sharded counter where the shard is the replica, with a merge rule that makes it safe to replicate. Redis Enterprise's active-active databases and Riak use CRDT counters.

**Check yourself:** A post's like count is read by 300,000 viewers per second and incremented 10,000 times per second. Design the read path and the write path.

## Trade-offs

- **More shards vs read cost:** more shards spread writes further but make every uncached read touch more rows; caching or rollups decouple the two.
- **Exact vs approximate:** exact, real-time counts need every increment to reach durable storage before the read; approximate, slightly delayed counts can be batched, sampled and cached, at a small fraction of the cost.
- **In-memory batching vs durability:** batching cuts writes dramatically but loses unflushed increments on a crash, unless increments go to a durable log first.
- **Static vs dynamic shard counts:** a fixed N per counter is simple but wastes rows on cold counters or under-shards hot ones; dynamic N fits load but adds metadata and logic.

## Numbers to Know

- A single contended row in a relational database: roughly hundreds to a few thousand updates per second.
- A single Redis key: tens of thousands to around 100,000 increments per second on one node, still one node's limit.
- Firestore's documented guidance for a single document: about 1 sustained write per second, the original motivation for its sharded counter pattern.
- HyperLogLog: about 0.8% standard error in 12 KB per counter (Redis's implementation).
- Batching 1 second of increments on 200 servers caps a counter's writes at about 200 per second, regardless of event volume.

## Gotchas

- One row updated by millions of writers: a single row or key serializes every increment through one lock or one partition, so throughput is capped no matter how big the cluster. Shard the counter, batch increments, or both.
- Exact real-time counts where approximate is fine: insisting that every like is visible instantly forces a durable write per event and an uncached read per view. Most display counters can lag a few seconds and be rounded.
- Reading every shard on every request at high read volume: sharding writes into 64 rows turns each read into 64 reads. Cache the sum briefly or keep a periodically rolled-up total for readers.
- Sharding every counter by default, multiplying storage and read cost for the vast majority that are never hot.
- Resetting shards during a rollup without accounting for increments that arrived after the read, which silently loses counts.
- Retrying increments (or replaying a stream of them) without deduplication, which double-counts; counts that matter need a batch ID or offsets committed with the update.

**Check yourself:** Your rollup job reads all shards, writes the sum to the total, then sets every shard to zero. What can go wrong between the read and the reset?

## Interview Questions

**Q (High): A celebrity's post gets 50,000 likes per second and the like counter update starts timing out. What's happening, and how do you fix it?**

Answer: Every like updates the same row (or key), so all 50,000 updates per second contend for one row lock or one partition, and a single row handles perhaps a few thousand contended updates per second at best. Adding nodes doesn't help, because the bottleneck is one key. Fix the write path by splitting the counter into shards (say 64 rows, each increment picking one at random) and, often more effective, by batching: each app server accumulates likes in memory and flushes a single `+N` per counter every second, capping writes at one per server per second. Record each individual like (who liked what) separately, since that write is spread across users and is needed to prevent double-likes. Serve reads from a cached or rolled-up total.

The trap: one row updated by millions of writers, and then trying to fix it with a bigger database, which doesn't change the one-row limit.

**Q (High): How would you serve a view count that's read far more often than it's incremented?**

Answer: Don't sum shards on every read. Keep the write side sharded or batched, and give readers a single precomputed value: either a cached sum with a TTL of a few seconds (recomputed by one request per TTL, with stampede protection), or a total field updated by a rollup job every few seconds. Readers then do one lookup, and the displayed count lags slightly, which users don't notice. Round large numbers for display ("1.2M"), which also hides the lag.

The trap: reading every shard on every request at high read volume, which moves the hot spot from writes to reads.

**Q (High): Do like and view counts need to be exact and real-time?**

Answer: Almost never. Users can't tell whether a count is a few seconds old, and large counts are displayed rounded anyway. Accepting a few seconds of lag and small inaccuracies allows batching increments in memory, caching totals, and for distinct counts (unique viewers), HyperLogLog instead of storing every viewer ID. What must be exact is different: whether *this* user already liked the post (to prevent double-likes and show the filled heart), counts used for billing or payouts (computed offline from durable event logs), and inventory that must not be oversold. Separate those from the display counter.

The trap: exact real-time counts where approximate is fine. It multiplies the cost of the most frequent operations in the system for precision nobody sees.

**Q (Medium): How do you choose the number of shards for a counter?**

Answer: From the counter's peak write rate divided by what one shard handles comfortably under contention, with headroom: 20,000 writes per second at about 500 per shard suggests 40, rounded to 64. Then weigh read cost, since an uncached read touches every shard. Don't apply the same N to every counter: most counters are cold, so start at one shard and grow N for counters that become hot, storing N per counter. Combine with batching, which often reduces the needed N dramatically.

The trap: sharding every counter 64 ways by default. Storage and read cost multiply across millions of counters that never needed it.

**Q (Medium): A flash sale has 1,000 units. How do you sell them at high concurrency without overselling?**

Answer: A single row with a conditional decrement (`UPDATE stock SET remaining = remaining - 1 WHERE id = ? AND remaining > 0`) is correct but serializes all buyers on one row. To spread it, shard the stock itself: 16 rows of about 62 units each; a buyer decrements a random shard conditionally and tries other shards if it's empty. No shard can go below zero, so the total can't be oversold. As stock runs out, more attempts fail, so try a few shards then return sold out. Put a queue or admission control in front so the database sees a manageable rate (11.17), and use Redis with atomic decrements for speed if the authoritative record is reconciled afterwards.

The trap: using an unconditional sharded counter for a limit. Summing shards to check the limit and then decrementing is a race that oversells.

**Q (Low): How do counters work in a multi-region, multi-leader setup?**

Answer: Each region accepts increments locally, so the counter must merge without conflicts. A G-Counter CRDT stores one count per region; each region increments only its own entry; replication merges by taking the maximum per entry; the total is the sum. Merging is commutative and idempotent, so replicas converge regardless of order or duplicate deliveries. For decrements, a PN-Counter keeps separate increment and decrement G-Counters. It gives an eventually consistent total with no cross-region coordination on writes, which suits likes and views, but not limits like stock, since no region knows the global total at the moment of a decrement.

The trap: replicating a plain integer with last-write-wins across regions. Concurrent increments in different regions overwrite each other and counts are lost.

## Self-Assessment

- [ ] Explain why one hot counter can't scale with cluster size.
- [ ] Implement a sharded counter and explain how reads and writes change.
- [ ] Choose between summing on read, caching the total and periodic rollups based on read volume.
- [ ] Choose a shard count, and explain when batching beats more shards.
- [ ] Decide which counts can be approximate and which must be exact, and design each.
- [ ] Explain G-Counter and PN-Counter CRDTs.

## Links

- **Builds on:** [5.10 Distributed cache](10-distributed-cache.md)
- **Deeper in:** [7.10 Conflict resolution and repair](../phase-07-distributed-systems/10-conflict-resolution-and-repair.md), [10.3 Hot keys and the celebrity problem](../phase-10-scaling-patterns/03-hot-keys.md), [7.8 Probabilistic data structures](../phase-07-distributed-systems/08-probabilistic-data-structures.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md)
- **Used in:** [11.9 YouTube](../phase-11-design-problems/09-youtube.md), [11.12 Yelp (proximity service)](../phase-11-design-problems/12-yelp.md), [11.17 Flash sale](../phase-11-design-problems/17-flash-sale.md), [11.23 Quora](../phase-11-design-problems/23-quora.md)
- **Next:** [5.19 Vector search and RAG](19-vector-search-and-rag.md)
