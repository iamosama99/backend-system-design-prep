# 10.2 Scaling Writes

## Quick Reference

| | |
|---|---|
| Why writes are harder | Every write goes to a leader, is logged and synced to disk, updates every index, takes locks and is copied to every replica. Replicas and caches don't help |
| Do less per write | Batch many writes into one commit, drop unused indexes, aggregate events in memory and write totals, keep fast-changing state (locations, scores) in memory |
| Absorb spikes | Accept writes into a durable queue or log and apply them at a sustainable rate, with backpressure when the backlog grows |
| Spread writes | Write-optimized storage (LSM trees, logs) and sharding by a key that spreads writes evenly, never a monotonically increasing one. A single hot key stays on one shard however many you add: split it, aggregate first, or use one in-memory writer |
| Biggest traps | A single hot write key no sharding can fix; async writes without telling users their change isn't visible yet; a write-behind cache that loses data on a crash |

## What Is This?

The counterpart of 10.1. When write volume grows (more users posting, more events ingested, more devices reporting every few seconds), the database primary runs out of disk I/O, CPU, lock capacity or replication bandwidth. Unlike reads, writes can't be served from a copy: each one has to land durably in the place that owns the data.

This page covers the moves for scaling writes: doing less work per write, absorbing bursts, choosing storage built for writes, and spreading writes across machines, plus the special case that none of those fixes, a single key that everyone writes to.

## Why Does It Exist?

A single write to a typical relational database does a lot of work:

1. Append the change to the **write-ahead log** and **fsync** it to disk before acknowledging (6.4).
2. Update the table's page and **every secondary index** on the table.
3. Take **row locks**, and wait for any other transaction holding them.
4. Send the change to **every replica** (and wait for synchronous ones).

Each of those has a ceiling. Disk syncs are limited to thousands to tens of thousands per second; each index multiplies the I/O; contention on popular rows serializes writers; replicas have to replay every write and fall behind if the leader writes faster than they apply.

Read-scaling tools don't help:

- **Read replicas** each apply every write, so they add load rather than removing it.
- **Caches** can't absorb a write unless you accept the risk of losing it.

So writes need their own playbook. Write-heavy problems are common in interviews: location tracking (11.13), metrics and click ingestion, leaderboards (11.18), chat messages, IoT telemetry, likes and view counters.

**Check yourself:** A table has 9 secondary indexes. Roughly how many separate structures does each insert modify, and what does that suggest you check first when inserts get slow?

## How It Works

### Batching

Most of a write's cost is fixed per operation (a network round trip, a transaction commit, an fsync), not per byte. Grouping many writes into one operation spreads that cost.

- **Multi-row inserts and bulk loads:** `INSERT ... VALUES (...), (...), ...` or `COPY` instead of one statement per row.
- **One transaction for many rows,** so one commit (one log sync) covers them all. Databases also do **group commit** internally, syncing many concurrent transactions' log records together.
- **Client-side batching:** Kafka producers wait briefly (`linger.ms`) to fill a batch; application writers buffer rows and flush every N rows or every T milliseconds, whichever comes first.

Batching trades a little latency (waiting to fill a batch) for a lot of throughput. One row per commit is often limited to a few thousand per second by log syncs; the same hardware can insert hundreds of thousands of rows per second in batches.

```typescript
// Buffer writes and flush by size or time. The caller's promise resolves only after the batch commits,
// so nothing is acknowledged before it's durable.
class BatchWriter<Row> {
  private buffer: { row: Row; done: (err?: Error) => void }[] = [];
  private timer?: NodeJS.Timeout;

  constructor(
    private readonly flushFn: (rows: Row[]) => Promise<void>, // e.g. one multi-row INSERT or COPY
    private readonly maxRows = 500,
    private readonly maxWaitMs = 20,
  ) {}

  write(row: Row): Promise<void> {
    return new Promise((resolve, reject) => {
      this.buffer.push({ row, done: (err) => (err ? reject(err) : resolve()) });
      if (this.buffer.length >= this.maxRows) void this.flush();
      else this.timer ??= setTimeout(() => void this.flush(), this.maxWaitMs);
    });
  }

  private async flush() {
    clearTimeout(this.timer); this.timer = undefined;
    const batch = this.buffer.splice(0);
    if (!batch.length) return;
    try {
      await this.flushFn(batch.map((b) => b.row));
      batch.forEach((b) => b.done());
    } catch (err) {
      batch.forEach((b) => b.done(err as Error)); // callers retry; rows need idempotency keys
    }
  }
}
```

### Fewer indexes

Every secondary index is another structure to update on every insert, and on every update to an indexed column. A table with eight indexes does roughly nine writes per insert.

- **Drop unused indexes.** Postgres's `pg_stat_user_indexes` shows indexes with zero or near-zero scans; they cost every write and help no read.
- **Merge overlapping indexes:** an index on `(customer_id, created_at)` also serves queries on `customer_id` alone, so a separate `(customer_id)` index is redundant.
- **Avoid indexing columns that change constantly** (a `last_seen_at` updated on every request). In Postgres, an update that touches no indexed column can be a cheaper "HOT" update that doesn't touch indexes at all.
- **Move query needs elsewhere:** if analytics need many indexes, serve them from a replica, warehouse (6.10) or search index fed asynchronously, not the write-heavy primary.

The trade-off is direct: every index removed is a query that gets slower, so remove the ones whose reads don't justify their write cost.

### Aggregating before writing

Many write-heavy workloads write events whose individual values nobody reads: every page view, every click, every like, every GPS ping. What's read is a total, a latest value, or a per-minute summary. Then the system can **combine events in memory and write the result**:

- **Counters:** instead of `UPDATE posts SET views = views + 1` per view, count views in memory per post for a second or a minute and write one `+ n` per post. 100,000 views per second on 1,000 posts becomes 1,000 writes per flush interval.
- **Time-window aggregates:** a stream processor (8.10) counts clicks per ad per minute and writes one row per ad per minute (11.25).
- **Latest value only:** a driver's location (11.13) changes every few seconds, but only the latest matters for matching. Keep it in an in-memory store (Redis, with a geo index, 6.9), overwritten in place, and write to the durable database only on meaningful events (trip start and end) or as a sampled history to cheap storage.
- **Scores:** a game leaderboard (11.18) updates a Redis sorted set (`ZINCRBY`) per score event, with the durable record of scores written in batches or as an event log.

```typescript
// Aggregate increments in memory; flush one UPDATE per key every second.
const pending = new Map<string, number>();

export function recordView(postId: string) {
  pending.set(postId, (pending.get(postId) ?? 0) + 1);
}

setInterval(async () => {
  if (!pending.size) return;
  const snapshot = [...pending]; pending.clear();
  try {
    await db.query(
      `UPDATE posts AS p SET views = p.views + v.n
         FROM UNNEST($1::text[], $2::int[]) AS v(id, n) WHERE p.id = v.id`,
      [snapshot.map(([id]) => id), snapshot.map(([, n]) => n)],
    );
  } catch (err) {
    // The database is slow or down: put the counts back so the next flush retries them.
    // (Cap the map in production so a long outage can't grow it without bound.)
    for (const [id, n] of snapshot) pending.set(id, (pending.get(id) ?? 0) + n);
    log.warn("view flush failed; will retry", err);
  }
}, 1_000);
// A process crash still loses the counts held in memory (about a second, more during a database
// outage): fine for view counts, not for payments.
```

The cost is a small window of data that exists only in memory. That's acceptable for views and approximate counts, and unacceptable for orders or money. For data that must not be lost, aggregate from a durable log (Kafka) rather than from process memory: if the aggregator crashes, it re-reads the log from its last checkpoint.

### Queueing writes

A durable queue or log (5.11, 5.12) between the request and the database decouples **accepting** a write from **applying** it:

```mermaid
graph LR
  C[Clients] --> API[API servers]
  API -->|append, acks=all| K[(Durable log / queue)]
  API -->|202 Accepted, pending| C
  K --> W[Writers: batch,<br/>aggregate, apply at<br/>a sustainable rate]
  W --> DB[(Database)]
  W -.->|lag metrics| MON[Alert on backlog]
```

- **Spikes are absorbed:** the API accepts writes at the log's rate (very high), and the database is fed at the rate it can sustain. The backlog grows during a spike and drains afterwards.
- **Batching comes naturally:** writers consume many messages at once and apply them in batches.
- **Failures are isolated:** if the database is slow or down, writes accumulate in the log instead of failing.

Two things come with it:

- **The write is now asynchronous.** The user's change isn't visible until the writer applies it. The product must say so: return `202 Accepted` with a status, show the item as "pending" or "processing", use optimistic UI that shows the user's own change immediately while marking it unconfirmed, and notify them if it fails. Silently accepting a write that then doesn't appear for 30 seconds (or fails later) looks like data loss to the user.
- **At-least-once delivery:** writers may apply a message twice after a crash or retry, so writes must be idempotent (7.6), with a unique ID per write and an upsert or a deduplication check.

### Write-optimized storage

Storage engines differ in how expensive writes are (6.4):

- **B-trees** (Postgres, MySQL) update pages in place: random I/O per write, but fast, predictable reads.
- **LSM trees** (Cassandra, ScyllaDB, RocksDB, HBase, Bigtable) buffer writes in memory and flush sorted files sequentially, merging them later (compaction). Writes are cheap sequential appends, which suits write-heavy workloads: time series, event logs, messages, telemetry. The cost is paid by reads (which may check several files) and by background compaction, which uses I/O and can cause latency spikes.
- **Append-only logs** (Kafka) are the cheapest write path of all: sequential appends, no indexes beyond offsets, no in-place updates.
- **Time-series databases** specialize further for timestamped, append-mostly data with compression and downsampling.

Choosing write-optimized storage for the right data is often better than scaling a B-tree database: chat messages in Cassandra keyed by conversation, telemetry in a time-series store, raw events in Kafka and object storage, while user accounts stay in Postgres.

### Sharding by the write key

When one machine's write capacity is exhausted even after the above, partition the data so each shard takes a fraction of the writes (6.8). For writes, what matters is that the **shard key spreads write traffic evenly**:

- **Hash a high-cardinality key** (user ID, device ID, conversation ID): writes spread across shards, and each entity's writes stay together.
- **Never range-shard on a monotonically increasing key** (a timestamp, an auto-increment ID): every new write has the highest key, so all writes land on the last shard while the others sit idle. If time ordering is needed, use a compound key, such as `(hash(device_id) % 64, timestamp)`, or a time bucket plus a hash.
- **Keep related writes on one shard** so a business action doesn't need a cross-shard transaction (7.7).
- **Watch per-key skew:** hashing balances keys, not traffic. A few very active entities still concentrate writes.

```mermaid
graph LR
  subgraph Bad[Range by timestamp]
    W1[All new writes] --> S3[Shard 3: newest range<br/>100% of writes]
    S1[Shard 1: old] ~~~ S2[Shard 2: old]
  end
  subgraph Good[Hash of device ID]
    W2[New writes] --> H1[Shard 1: ~33%]
    W2 --> H2[Shard 2: ~33%]
    W2 --> H3[Shard 3: ~33%]
  end
```

### The single hot write key

Sharding distributes **keys**. A single key lives on a single shard, so if one key receives most of the writes, adding shards does nothing: the one shard holding it saturates while the rest are idle. Examples: a global counter, the like count of a viral post, the stock count of the one product in a flash sale, a celebrity's follower count, a single "current state" row many processes update.

Options, depending on what the key represents (10.3 goes deeper):

- **Split the key** into N sub-keys (`likes:post42:0` … `likes:post42:15`), each write updating a random one; reads sum them (sharded counters, 5.18). Works for commutative updates like counts.
- **Aggregate before writing:** buffer increments per key and write one combined update per interval.
- **A single writer in memory:** route all updates for that key to one process (by partitioning a queue on the key) that holds the value in memory and persists periodically or via a log. Stock exchanges match orders per symbol this way (11.28).
- **Change the model:** append events (`like` rows or log entries) instead of updating one row, and compute the total asynchronously.
- **Pre-split inventory:** for a flash sale's stock, divide units across several counters or shards (11.17), each serving a share of buyers.

None of these is free: split keys need a plan to read them back (summing N keys, or a periodic rollup), and in-memory or aggregated paths trade some durability or freshness.

### Write-behind caches

A **write-behind** (write-back) cache accepts writes into the cache and flushes them to the database later, in batches. It gives very fast writes and natural batching. It also means that, until the flush, the only copy of the write is in the cache. If the cache node crashes, restarts, evicts the key under memory pressure, or fails over to a replica that hadn't received it, those writes are gone, after the user was told they succeeded.

If you need its benefits, make the first write durable:

- **Write to a durable log first** (Kafka with `acks=all`), acknowledge, then apply to the cache and database from the log. The log is the source of truth until the database catches up, and a crashed writer replays from its offset.
- **Use a cache with real persistence** when you accept its limits: Redis with append-only file and `fsync` every second can lose about a second of writes on a crash, and asynchronous replication can lose more on failover.
- **Or use write-through:** write to the database and the cache together, accepting the database's write cost.

Reserve true write-behind (cache only, flush later) for data where losing the last few seconds is acceptable, and say so explicitly.

### Backpressure

Whatever absorbs writes (a queue, a log, a batch buffer) must be bounded, and the system must push back when the backlog grows faster than it drains (8.7):

- Bound in-memory buffers; when full, reject or block rather than grow until the process runs out of memory.
- Monitor **consumer lag** (messages and age) on write queues, and alert well before the log's retention would delete unapplied writes.
- Return `429` or `503` with `Retry-After` when the system can't accept more, and shed lower-priority writes (analytics events) before critical ones (orders).

**Check yourself:** A fleet of 500,000 delivery drivers sends a location every 4 seconds. Estimate the write rate and describe where those writes should go.

## Trade-offs

| Move | Gain | Cost |
|---|---|---|
| Batching | 10–100× throughput per machine | Added latency per write (the batch window); partial-batch failures to handle |
| Fewer indexes | Cheaper inserts and updates | Slower reads for the queries that used them |
| Aggregating before writing | Orders of magnitude fewer writes | In-memory data can be lost on a crash; individual events not stored (unless logged elsewhere) |
| Queueing writes | Absorbs spikes; protects the database; natural batching | Writes become asynchronous; product must show pending state; idempotency required |
| Write-optimized storage | Cheap sequential writes at high volume | Costlier reads, compaction overhead, fewer query features than SQL |
| Sharding by write key | Write capacity grows with shards | Cross-shard queries and transactions, resharding, hot keys remain |
| Write-behind cache | Very fast writes, batching | Data loss on cache failure unless backed by a durable log |

The recurring trade-off is **durability and immediacy vs throughput**. The fastest write paths (in-memory aggregation, write-behind, async queues) either delay visibility or risk losing recent data. Decide per data type: losing a second of view counts is fine; losing an order is not.

## Numbers to Know

- One row per transaction: often limited to a few thousand to tens of thousands of commits per second by log syncs (group commit helps). Batched inserts or `COPY`: hundreds of thousands of rows per second on the same hardware.
- Each secondary index adds roughly one more structure update per insert.
- Kafka: hundreds of MB/s per broker with batching; a single partition handles tens of MB/s.
- LSM stores (Cassandra, ScyllaDB): tens of thousands to over 100,000 writes per second per node.
- Redis: around 100,000+ simple operations per second per instance (more with pipelining), single-threaded per shard, which is the ceiling for one hot key.
- Location tracking: 500,000 drivers every 4 seconds = 125,000 writes per second; keep the latest positions in memory and write history in batches.
- Redis AOF with `fsync everysec`: up to about 1 second of acknowledged writes can be lost on a crash.

## Gotchas

- **A single hot write key no sharding can fix.** One counter, one product's stock or one celebrity's row lives on one shard, so adding shards leaves that shard saturated. Split the key into sub-keys with a plan to read them back, aggregate increments before writing, route the key to a single in-memory writer, or change the model to append events.
- **Async writes without telling users their change isn't visible yet.** Queued writes appear seconds later or fail after a "success" response, which users experience as lost data. Return `202` with a status, show pending state or optimistic UI marked unconfirmed, and notify on failure.
- **A write-behind cache that loses data on a crash.** Writes acknowledged from the cache disappear when the node crashes, evicts or fails over before flushing. Make the first write durable (a replicated log), use write-through, or limit write-behind to data you can afford to lose.
- **Range sharding on a timestamp or increasing ID,** sending every write to one shard.
- **Indexes nobody uses** charged on every insert.
- **Unbounded write buffers,** and no alert on consumer lag before retention deletes unapplied writes.
- **Non-idempotent writers** consuming at-least-once queues, double-applying increments.
- **Persisting every GPS ping or view event to the primary database** when only the latest value or a total is read.

**Check yourself:** A team plans a Redis write-behind cache for shopping cart updates, flushing to Postgres every 5 seconds. What could a user lose, and how would you change the design?

## Interview Questions

**Q (High): Your database can't keep up with writes. What are your options?**

Answer: First do less work per write: batch rows into multi-row inserts and fewer commits, drop unused indexes, and aggregate events that are only read as totals or latest values (counts, locations, scores) in memory or a stream processor before writing. Absorb spikes with a durable queue or log and apply writes at a sustainable rate, with backpressure. Move write-heavy data to write-optimized storage (LSM stores, logs, time-series databases). Then shard by a key that spreads writes evenly. Replicas and caches don't help writes.

The trap: proposing read replicas, which add replay work for every write.

**Q (High): One key gets most of the writes. Does sharding help?**

Answer: No. Sharding distributes keys, and one key lives on one shard, so that shard stays saturated however many shards are added. Fix the key itself: split it into N sub-keys written at random and summed on read (or rolled up periodically); buffer and aggregate increments before writing; send all updates for that key through one partition to a single in-memory writer that persists from a log; or store events instead of updating one row. For inventory, pre-split stock across several counters. Each option needs a plan for reading the value back.

The trap: a single hot write key that no sharding can fix, treated as a sharding problem.

**Q (High): You put a queue in front of the database for writes. What changes for the user and for correctness?**

Answer: Writes become asynchronous: the change isn't visible until a consumer applies it, and it can still fail after the API accepted it. The API should return `202 Accepted` with an ID and a status endpoint or notification; the UI should show the item as pending, or show the user's own change optimistically while marking it unconfirmed, and tell them if it fails. On the backend, delivery is at-least-once, so writers must be idempotent (unique write IDs, upserts), and lag must be monitored and bounded with backpressure.

The trap: async writes without telling users their change isn't visible yet, so the product appears to lose data.

**Q (Medium): Is a write-behind cache a good way to scale writes?**

Answer: Only for data you can afford to lose. It acknowledges writes once they're in the cache and flushes later, so a crash, eviction or failover before the flush loses acknowledged writes. Redis persistence narrows the window (about a second with AOF `fsync everysec`) but replication is still asynchronous. For data that matters, make the first write durable: append to a replicated log, acknowledge, then update the cache and database from the log; or use write-through. Write-behind fits view counters, presence or analytics where a few seconds of loss is acceptable.

The trap: a write-behind cache that loses data on a crash, used for orders or user content.

**Q (Medium): How would you handle 100,000 location updates per second from drivers?**

Answer: Recognize that only the latest location per driver matters for matching. Send updates to a gateway tier that writes the latest position to an in-memory geo index (Redis geospatial sets or an in-memory grid, sharded by region), overwriting in place. Don't write each ping to the primary database. Publish updates to a log for consumers that need them (ETA, live tracking, 10.6), and archive history in batches to cheap storage. Write durable records only on state changes, like trip start and end. Shard by geographic cell or driver ID.

The trap: writing every location update to the primary relational database.

**Q (Medium): How do you pick a shard key for a write-heavy table?**

Answer: It must spread write traffic, not just data: high cardinality, evenly active, and present in the main queries so reads go to one shard. Hash an entity ID (user, device, conversation) so writes spread and each entity's data stays together. Avoid range-sharding on timestamps or increasing IDs, which sends every new write to the newest shard; if time order is needed, prefix with a hash bucket. Check skew: a few very active entities can still create hot shards, which need key splitting or dedicated handling.

The trap: sharding time-series data by timestamp range, so all current writes hit one shard.

**Q (Low): When would you choose an LSM-based store over Postgres for write throughput?**

Answer: For high-volume, append-mostly data accessed by key or key range: messages by conversation, telemetry by device and time, event logs, activity feeds. LSM trees turn writes into sequential appends, sustaining much higher write rates per node, and the stores built on them (Cassandra, ScyllaDB) partition by key across nodes, so adding nodes adds write capacity. The costs are slower and less predictable reads (several files per lookup until compaction), compaction I/O and latency spikes, limited secondary indexes, and weaker transactions and joins. Keep relational data with complex queries and transactions in Postgres, and move only the write-heavy datasets.

The trap: "LSM is faster", without mentioning read amplification and compaction.

## Self-Assessment

- [ ] Explain why replicas and caches don't scale writes, and what each write costs a database.
- [ ] Use batching, index pruning and aggregation to cut write volume, and say what each risks.
- [ ] Design a queued write path with idempotent consumers, backpressure and a user-visible pending state.
- [ ] Choose a shard key that spreads writes, and explain why time-range keys don't.
- [ ] Handle a single hot write key with key splitting, aggregation or a single writer.
- [ ] Explain the data-loss risk of write-behind caching and the durable alternatives.

## Links

- **Builds on:** [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md), [6.4 Storage engines](../phase-06-databases/04-storage-engines.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md)
- **Used in:** [11.13 Uber](../phase-11-design-problems/13-uber.md), [11.18 Leaderboard](../phase-11-design-problems/18-leaderboard.md)
- **Next:** [10.3 Hot keys and the celebrity problem](03-hot-keys.md)
