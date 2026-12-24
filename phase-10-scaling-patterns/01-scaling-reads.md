# 10.1 Scaling Reads

## Quick Reference

| | |
|---|---|
| Order of moves | Measure → fix queries and indexes → bigger machine → cache → read replicas → CDN → precomputed read models → shard. Cheapest and least complex first |
| Cache hit-ratio math | Database load = reads × (1 − hit ratio). Going from 90% to 99% hits cuts database reads 10×; a cold cache sends 100% back |
| Read replicas | Multiply read capacity for queries that tolerate lag; do nothing for a slow query (it's slow on every replica) or for writes |
| Read-your-writes | After a user writes, serve their reads from the primary (for a window, or until a replica reaches the write's log position), and delete the cache entry on every write |
| Biggest traps | Adding replicas before fixing a missing index; reading stale data from a replica right after a write; caching with no invalidation plan |

## What Is This?

Most systems read far more than they write: 10:1 is common, 100:1 or more for social feeds, catalogs and content sites. When read traffic grows, the database is usually the first thing to struggle, and "scale reads" is one of the most frequent steps in a design interview.

This page is the playbook: the moves available, the order to try them in, the arithmetic that says how much each helps, and the consistency problems each one introduces. The building blocks themselves are covered elsewhere (caching in 5.10, CDNs in 5.7, indexes in 6.3, replication in 6.7, sharding in 6.8); this page is about combining them.

## Why Does It Exist?

A single database primary can serve a lot: a well-indexed Postgres or MySQL instance on a large machine handles tens of thousands of simple reads per second. But read load grows with users and features, and the symptoms show up in a familiar order: p99 latency rises, CPU or I/O on the database climbs, connection pools fill, and eventually timeouts cascade into the app tier.

There are many fixes, and they differ wildly in cost:

- Adding an index takes minutes and can make a query 1,000× cheaper.
- A cache takes days to add and introduces staleness.
- Read replicas cost machines and introduce replication lag.
- Sharding takes months, and every query and transaction pattern changes.

Candidates often jump straight to the expensive end ("add read replicas and shard the database"). Interviewers want to see the cheap fixes first, a reason for each step, and awareness of what each step costs in consistency.

**Check yourself:** A product page query takes 800 ms on the primary. You add three read replicas. What happens to that page's latency?

## How It Works

### Step 0: measure

Before changing anything, find out which reads cost the most. Usually a handful of query shapes account for most of the load.

- **Per-query statistics:** Postgres `pg_stat_statements`, MySQL's performance schema, or the slow query log, sorted by **total time** (calls × mean time), not just the slowest single query. A 2 ms query called 50,000 times a second costs more than a 2-second report run hourly.
- **Query plans:** `EXPLAIN ANALYZE` shows sequential scans, rows examined vs rows returned, sorts spilling to disk.
- **Application traces** (9.5) show N+1 patterns: one request issuing hundreds of small queries.
- **Read/write ratio and access pattern:** which data is hot, how skewed the traffic is (a few products get most views), and how stale each read can be.

### Step 1: fix queries and indexes

The cheapest and often biggest win.

- **Add the missing index** (6.3). A query filtering `orders` by `customer_id` without an index scans the whole table; with one it reads a few pages. Composite indexes follow the leftmost-prefix rule: equality columns first, then range or sort.
- **Covering indexes** include the columns a query returns, so the database answers from the index without touching the table.
- **Fix N+1 queries:** load related rows in one query (`WHERE id IN (...)` or a join) instead of one query per item.
- **Select only needed columns,** especially when rows hold large text or JSON.
- **Paginate with keyset (cursor) pagination** (8.1): `OFFSET 100000` reads and discards 100,000 rows.
- **Pool connections** so the database isn't spending its time opening connections.
- **Scale up:** more memory so the working set fits in the buffer cache often fixes I/O-bound read load outright, and a bigger instance is a config change, not a redesign.

```sql
-- Before: 1.2 s, sequential scan over 40M rows
SELECT id, total, status FROM orders WHERE customer_id = $1 ORDER BY created_at DESC LIMIT 20;

-- After: ~1 ms. Equality column first, then the sort column; INCLUDE makes it covering.
CREATE INDEX CONCURRENTLY idx_orders_customer_created
  ON orders (customer_id, created_at DESC) INCLUDE (total, status);
```

This step comes before replicas for a simple reason: **a replica runs the same query just as slowly.** Replicas multiply throughput, not per-query speed. A missing index on a hot query means every replica burns the same CPU and I/O scanning, so you'd need many replicas to match what one index provides, and the latency stays bad.

### Step 2: cache

A cache (5.10) stores the result of expensive reads in memory so repeated reads skip the database. It's the biggest lever for read-heavy workloads with skewed access, where a small fraction of keys gets most of the traffic.

**Hit-ratio math.** If R reads per second arrive and the cache hit ratio is h:

- Reads reaching the database = R × (1 − h).
- Average latency ≈ t_cache + (1 − h) × t_db (a miss pays the cache lookup and then the database).

| Hit ratio | Database reads at 100,000 reads/s | Relative to no cache |
|---|---|---|
| 0% | 100,000/s | 1× |
| 80% | 20,000/s | 1/5 |
| 90% | 10,000/s | 1/10 |
| 99% | 1,000/s | 1/100 |
| 99.9% | 100/s | 1/1,000 |

Two consequences matter in interviews:

- **The last few percent are worth the most.** Going from 90% to 99% looks like a 9-point improvement but cuts database load by 10×. Each "nine" of hit ratio is another 10× reduction.
- **The database must survive a cold cache.** If the database is sized for 1,000 reads/s because the cache absorbs 99%, a cache restart or flush sends all 100,000/s to it. Plan for warm-up: refill gradually, use replicated caches so a node loss doesn't empty everything, and protect the database with request coalescing and load shedding (8.7) during warm-up.

```typescript
// Effective capacity check: does the database survive the miss traffic, including a cold start?
function databaseReadsPerSec(readsPerSec: number, hitRatio: number) {
  return readsPerSec * (1 - hitRatio);
}
databaseReadsPerSec(100_000, 0.99); // 1,000/s: the steady state
databaseReadsPerSec(100_000, 0.0);  // 100,000/s: what a cold cache sends unless you throttle the refill
```

What drives the hit ratio:

- **Working set vs cache size:** if the hot data fits in memory, hits are high. Access is usually skewed (a Zipf-like distribution), so caching the top few percent of keys captures most reads.
- **TTL:** longer TTLs mean fewer misses and more staleness.
- **Key design:** caching per-user responses for public data fragments the cache; cache the shared parts (the product) separately from the personal parts (the user's cart).
- **Invalidation churn:** data that changes every second barely benefits.

**Every cache needs an invalidation plan**, decided before the cache goes in. For each cached item, answer: how stale may it be, and what removes or updates it when the source changes?

| Approach | How | When |
|---|---|---|
| TTL only | Entry expires after N seconds | Data where N seconds of staleness is acceptable (product descriptions, trending lists) |
| Delete on write (cache-aside) | Write to the database, then delete the cache key | The default for data users edit; the next read refills it |
| Event-driven invalidation | CDC (8.9) or events delete or update keys when rows change | Many writers or services touch the data; can't rely on every code path remembering |
| Versioned keys | Key includes a version (`product:42:v17`); bumping the version makes old entries unreachable | Complex objects built from many rows; also for CDN URLs |
| Write-through | Write updates the cache and the database together | Data read immediately after writing, where a miss would hurt |

Always keep a TTL as a safety net, even with explicit invalidation, so a missed delete heals itself eventually.

**Cache layers.** Large systems stack caches: a small in-process cache on each app server (seconds of TTL, for the hottest keys, 10.3), a shared cache like Redis behind it (5.10), and a CDN in front for shared responses (Step 4). Misses compound: with hit ratios h₁ and h₂, the database sees R × (1 − h₁) × (1 − h₂). Each layer adds its own staleness, and the in-process layer is the hardest to invalidate, so it only suits data that can be a few seconds old. Hot keys and stampedes (many concurrent misses on one key) are handled with request coalescing and early refresh (5.10, 10.3).

### Step 3: read replicas

A **read replica** (6.7) is a copy of the database that receives the primary's changes asynchronously and serves read-only queries. N replicas give roughly N times the read capacity for queries routed to them.

```mermaid
graph LR
  App[App servers] -->|writes + reads that must be fresh| P[(Primary)]
  App -->|reads that tolerate lag| LB{Replica pool}
  LB --> R1[(Replica 1)]
  LB --> R2[(Replica 2)]
  LB --> R3[(Replica 3)]
  P -.->|async replication, lag ms–s| R1
  P -.-> R2
  P -.-> R3
```

What replicas do and don't do:

- **They scale read throughput** for queries that can tolerate a little staleness: browsing, search pages, reports, analytics.
- **They don't speed up a slow query.** Fix the query first (Step 1).
- **They don't scale writes;** every replica applies every write, so heavy write load also limits how many replicas can keep up.
- **They add replication lag:** usually milliseconds, but seconds or minutes during heavy writes, long transactions, or replica maintenance. Monitor lag and remove replicas from the pool when it exceeds a threshold.
- **They're good isolation:** send heavy reporting and analytics queries to a dedicated replica so they can't hurt user-facing traffic.

### Read-your-writes with replicas and caches

The classic bug: a user updates their profile (write goes to the primary), the page reloads (read goes to a replica that hasn't caught up), and the old name appears. The user thinks the save failed and tries again. This is a **read-your-writes** (or read-after-write) violation (2.8, 6.7).

Ways to fix it, from simplest:

- **Read from the primary for data the user just changed,** or for the user's own data generally ("my profile", "my orders") while other people's data comes from replicas.
- **Time-based pinning:** after a write, record a timestamp in the user's session; for the next few seconds (longer than typical lag), route that user's reads to the primary.
- **Position-based (LSN) pinning:** after a write, record the primary's log position (Postgres LSN, MySQL GTID). Route the user's read to a replica that has replayed at least that position, or to the primary if none has. This is precise and doesn't overuse the primary.
- **Monotonic reads:** pin each user to one replica (by user ID hash), so they never see time go backwards by hitting a lagging replica after a fresher one.

```typescript
// Route reads: primary if this session wrote recently and replicas haven't caught up.
type Session = { lastWriteLsn?: string; lastWriteAt?: number };

async function readPool(session: Session) {
  if (!session.lastWriteLsn) return replicas.pick();
  const replica = replicas.pick();
  const replayed = await replica.replayedLsn(); // cached per replica, refreshed every ~100 ms
  return lsnAtLeast(replayed, session.lastWriteLsn) ? replica : primary;
}

async function updateProfile(session: Session, userId: string, changes: ProfileChanges) {
  await primary.tx(async (tx) => {
    await tx.query("UPDATE users SET name = $2, bio = $3 WHERE id = $1", [userId, changes.name, changes.bio]);
  });
  // Read the LSN only after COMMIT: inside the transaction the commit record isn't in the WAL yet,
  // so a replica that has replayed "up to" an earlier LSN could still be missing this write.
  const { lsn } = await primary.queryOne("SELECT pg_current_wal_lsn()::text AS lsn");
  session.lastWriteLsn = lsn;
  await cache.del(`user:${userId}`); // and invalidate the cache, or the cache serves the old value instead
}
```

**Caches have the same problem,** independently of replicas. If a write updates the database but the cache still holds the old value until its TTL, the user sees their old data. Delete (or update) the cache entry as part of every write path. Two races can put the old value back after the delete:

- **Refill from a lagging replica:** the delete happens, the next read misses, and the refill reads a replica that hasn't applied the write yet, so the old value is cached for the full TTL.
- **A slow reader:** a reader reads the old row *before* the write, the writer updates and deletes the key, and only then does the reader store what it read.

Fixes: refill the user's own data from the primary (or from a replica that has reached the write's LSN), delete the key a second time a moment after the write (a delayed double delete), or store entries with a version and refuse to overwrite a newer one. Short TTLs on entries filled from replicas limit the damage when all else fails.

### Step 4: CDN and edge caching

For content that's the same for many users (images, video, scripts, but also public API responses like product pages, article bodies or public profiles), a CDN (5.7) serves it from edge locations near the user and the origin sees only misses.

- **Static assets** with versioned (fingerprinted) URLs can be cached for a year.
- **Public dynamic responses** can be cached briefly (`Cache-Control: public, s-maxage=30, stale-while-revalidate=60`): even 30 seconds of caching on a page viewed 10,000 times a second turns 10,000 origin requests into about one every 30 seconds per edge location.
- **Personalized responses must not be cached as public;** split pages into a cached shared part and a small personal API call.

### Step 5: precomputed read models

When a read is expensive by nature (joins across many tables, aggregations, ranking, fan-in from many sources), caching it only hides the cost until the cache misses. The alternative is to **do the work at write time** and store data in the shape reads need:

- **Denormalized columns and tables:** store `comment_count` on the post, or the author's name on the comment, instead of counting or joining on each read.
- **Materialized views,** refreshed periodically or incrementally.
- **CQRS read models** (8.8): a separate store built from events or CDC (8.9), shaped for a specific screen or query.
- **Search indexes** (5.15) for text and faceted queries a relational database does poorly.
- **Counters** maintained on write (sharded under heavy writes, 5.18) instead of `COUNT(*)` on read.
- **Precomputed timelines** (fan-out on write, 10.4) so loading a feed is one key lookup.

The cost moves to writes (more work, more storage) and to consistency: read models update asynchronously and lag behind the source, and they must be rebuildable from the source when they drift or when their shape changes.

### Step 6: shard

When the data no longer fits on one machine, or even with all of the above the primary's resources are exhausted, partition the data across machines (6.8). For reads, sharding helps when queries include the shard key, so each goes to one shard; queries without it become scatter-gather across all shards, which gets slower as shards are added. Sharding is mostly a tool for **write** throughput and data size (10.2); for read throughput alone, replicas and caches are almost always cheaper.

### The order, and why

```mermaid
graph LR
  M[Measure] --> Q[Fix queries,<br/>indexes, N+1]
  Q --> V[Bigger machine,<br/>more memory]
  V --> C[Cache with an<br/>invalidation plan]
  C --> R[Read replicas,<br/>read-your-writes]
  R --> E[CDN for<br/>shared responses]
  E --> P[Precomputed<br/>read models]
  P --> S[Shard]
```

Each step adds more complexity and more consistency trade-offs than the one before, so take the earliest one that solves the actual problem. In an interview the order isn't rigid: for a public, read-mostly page with an obvious hot set, put a CDN and cache in the initial design; for a social feed, precomputed timelines are the core design, not a late optimization. What matters is that each choice is justified by the access pattern and that its staleness is handled.

**Check yourself:** A team caches user profiles for 10 minutes and serves reads from replicas. A user changes their display name and reloads. List every place the old name could come from.

## Trade-offs

| Move | Gain | Cost |
|---|---|---|
| Indexes and query fixes | Often 10–1,000× per query; no new components | Each index slows writes and uses memory; needs query analysis |
| Bigger machine | Simple, immediate, no code change | Price grows faster than capacity; a ceiling eventually |
| Cache | Removes most reads for skewed workloads; sub-millisecond latency | Staleness, invalidation logic, stampedes, cold-start risk, another system to run |
| Read replicas | Linear read throughput for lag-tolerant queries; isolation for analytics | Replication lag, read-your-writes handling, more machines; no help for slow queries or writes |
| CDN | Offloads shared content entirely, low latency worldwide | Only for shareable responses; purging and personalization mistakes |
| Precomputed read models | Expensive reads become lookups | Write amplification, storage, async lag, rebuild tooling |
| Sharding | Scales data size and writes; reads by shard key stay fast | Scatter-gather for other queries, cross-shard transactions, resharding projects |

The underlying trade-off is **freshness vs cost**. Every move after Step 1 serves some reads from a copy that can be stale. Decide per read how stale it may be: a product description can be minutes old, a stock count shown on a listing seconds old, the stock check at checkout must be read from the source.

## Numbers to Know

- Typical read:write ratios: 10:1 for many applications, 100:1 or more for social feeds and content sites.
- A single well-indexed Postgres or MySQL primary: roughly 10,000–50,000+ simple indexed reads per second on large hardware.
- Cache lookup (Redis, in-region): about 0.2–1 ms. Indexed database read: about 1–5 ms. Unindexed scan over millions of rows: hundreds of ms to seconds.
- Hit ratio: database load = reads × (1 − h). 90% → 1/10 of reads, 99% → 1/100, 99.9% → 1/1,000.
- Replica lag: usually milliseconds to under a second; seconds to minutes during heavy writes or long transactions.
- Short CDN caching: a 30-second `s-maxage` on a page viewed 10,000 times a second cuts origin traffic for it to about one request per 30 seconds per edge location.

## Gotchas

- **Adding replicas before fixing a missing index.** The slow query is equally slow on every replica, so latency doesn't improve and each replica wastes the same CPU and I/O scanning. Find the costly queries, read their plans, and fix them first.
- **Reading stale data from a replica right after a write.** The user's own change disappears on reload. Route a user's reads to the primary after they write (for a time window or until a replica reaches the write's log position), and read the user's own data from the primary.
- **Caching with no invalidation plan.** Without a decision on staleness and what clears an entry, users see old data indefinitely and teams "fix" it by flushing everything. For each cached item, choose TTL, delete-on-write, event-driven invalidation or versioned keys, and always keep a TTL as a safety net.
- **Sizing the database for the cached load only,** so a cache restart overwhelms it.
- **Caching per-user copies of shared data,** fragmenting the cache and lowering the hit ratio.
- **A cache refill that reads from a lagging replica,** putting the old value back after a delete.
- **Sharding for read throughput** when caches and replicas would do.
- **Optimizing the slowest query instead of the one with the highest total time.**

**Check yourself:** Your cache hit ratio is 95% and the database is at 80% CPU. Product asks for a feature that will double read traffic with the same access pattern. What happens, and what are two cheaper options than adding database capacity?

## Interview Questions

**Q (High): Your database is overloaded by reads. Walk through how you'd scale it.**

Answer: Measure first: find the query shapes with the highest total time and read their plans. Fix those: missing or wrong indexes, N+1 patterns, unneeded columns, offset pagination; and consider a bigger instance with enough memory for the working set. Then add a cache for hot, skewed reads, with an invalidation plan per data type. Add read replicas for lag-tolerant reads, with read-your-writes handling for users who just wrote. Put shared public responses behind a CDN. For inherently expensive reads, precompute read models at write time. Shard only when data size or writes demand it.

The trap: jumping to replicas and sharding before fixing queries and indexes.

**Q (High): A query is slow and the team proposes three read replicas. What do you say?**

Answer: Replicas multiply throughput, not per-query speed: the same query runs just as slowly on each replica, and each one spends the same resources executing it. Look at the plan first. If it's scanning because an index is missing, one index (created concurrently) may make it a thousand times cheaper, which removes the load replicas were meant to spread. Replicas make sense afterwards if the volume of now-cheap reads still exceeds the primary, or to isolate heavy reporting.

The trap: adding replicas before fixing a missing index.

**Q (High): A user edits their profile, reloads, and sees the old version. Why, and how do you fix it?**

Answer: Two likely causes. The read went to a replica that hadn't applied the write yet, or the cache still held the old profile. Fix replicas by routing the user's reads to the primary after a write: for a short window recorded in the session, or until a replica has replayed the write's log position (LSN or GTID); serving a user's own data from the primary is often simplest. Fix the cache by deleting the user's entry on every write, and refill it from the primary rather than a replica, so a lagging replica doesn't reinsert the old value.

The trap: reading stale data from a replica right after a write, and assuming "replication is fast enough".

**Q (High): How do you decide whether a cache will help, and how much?**

Answer: Look at access skew and freshness requirements. If a small set of keys gets most reads and some staleness is acceptable, a cache helps a lot. The math: database load is reads × (1 − hit ratio), so 90% cuts it 10× and 99% cuts it 100×, and average latency is roughly cache time plus the miss fraction times database time. Estimate hit ratio from the working set versus cache memory and from TTLs and update frequency. Then check the cold-cache case: can the database survive, or how will you warm and protect it?

The trap: "Put Redis in front with a TTL" and stop there: caching with no invalidation plan (how stale each item may be, what clears it when the source changes) and no plan for the database when the cache is empty.

**Q (Medium): Profiles are cached for 10 minutes and refilled from read replicas. The write path deletes the key, yet some users still see their old name for up to 10 minutes after an edit. Why?**

Answer: The delete worked, but something refilled the key with the old value. Most likely the next read missed and loaded the profile from a replica that hadn't applied the update yet, so the stale row was cached for the full TTL. A second cause is a reader that fetched the old row before the write and stored it after the delete. Fix both together: refill the user's own data from the primary, or from a replica that has replayed the write's LSN; add a delayed second delete; or store entries with a version (or the row's `updated_at`) and never overwrite a newer one. Keep short TTLs on anything filled from replicas.

The trap: "We delete on every write, so the cache can't be stale", or lowering the TTL, which only shortens the window and does nothing about replica lag.

**Q (Medium): When would you precompute a read model instead of caching?**

Answer: When the read is expensive by nature and requested in many variations, so caching gives low hit ratios and every miss is slow: feeds aggregated from many sources, dashboards over large data, counts, rankings, search. Precomputing does the work on write (or in a stream processor) and stores the result shaped for the read: a denormalized table, a materialized view, a CQRS read model, a search index, a counter, a timeline. Reads become key lookups. The costs are write amplification, extra storage, asynchronous lag, and the need to rebuild from the source.

The trap: caching an expensive query and treating the miss path as rare, when misses are what users hit on every new combination.

**Q (Low): How does sharding affect read scaling?**

Answer: Reads that include the shard key go to one shard and scale with the number of shards. Reads that don't become scatter-gather across every shard: latency is set by the slowest shard, and load grows with shard count, so they get worse as you scale. Secondary indexes are either local (scatter-gather) or global (asynchronously updated). For read throughput alone, caches and replicas are much cheaper; sharding is mainly for data size and write throughput, and the shard key should match the dominant read pattern.

The trap: sharding to scale reads, then discovering the main queries don't include the shard key.

## Self-Assessment

- [ ] List the order of moves for scaling reads and justify each step by cost and complexity.
- [ ] Explain why replicas don't fix slow queries.
- [ ] Compute database load and average latency from a cache hit ratio, including the cold-cache case.
- [ ] Choose an invalidation approach for different kinds of cached data.
- [ ] Implement read-your-writes with replicas and caches.
- [ ] Decide when to precompute a read model instead of caching.

## Links

- **Builds on:** [5.7 CDN](../phase-05-building-blocks/07-cdn.md), [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [6.3 Indexing](../phase-06-databases/03-indexing.md), [6.7 Replication](../phase-06-databases/07-replication.md)
- **Next:** [10.2 Scaling writes](02-scaling-writes.md)
