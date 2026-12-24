# 5.10 Distributed cache

## Quick Reference

| | |
|---|---|
| What it is | An in-memory key-value store shared by many app servers, holding copies of data that's expensive to fetch or compute |
| Default pattern | Cache-aside: read the cache, on a miss read the database and fill the cache; on a write, update the database then delete the cache entry |
| Eviction | LRU or LFU when memory is full, plus a TTL on every entry as a safety net |
| Common choices | Redis (data structures, replication, persistence) or Memcached (simple, multi-threaded, pure cache) |
| Risks and biggest trap | Stale data, stampedes, hot keys and cold starts; the biggest trap is treating the cache as the source of truth |

## What Is This?

A distributed cache is a cluster of memory-based servers that app servers consult before going to the database or recomputing something. It holds copies: user profiles, product pages, session data, rendered fragments, the results of expensive queries. A lookup takes well under a millisecond, compared with several milliseconds or more for a database query, and each hit is load the database doesn't have to serve.

It's "distributed" because it's shared by every app server (unlike a per-process cache) and spread across several nodes, so it can hold more than one machine's memory and survive the loss of a node.

## Why Does It Exist?

Most workloads are read-heavy and skewed: a small share of the data receives most of the reads (4.4). The database serves those same rows again and again, paying for disk reads, query parsing and locking each time. Scaling the database for that repeated load is expensive. A cache serves the hot set from memory at a fraction of the cost per request, so the database only sees misses and writes.

A cache also hides slow or expensive work entirely: an aggregate that takes 2 seconds to compute, a response from a rate-limited third-party API, a page assembled from ten service calls. Computed once and cached, it costs a memory lookup until it expires.

**Check yourself:** A database serves 50,000 reads per second at peak. A cache with a 95% hit rate is put in front of it. How many reads per second reach the database, and what happens to that number if the hit rate drops to 80%?

## How It Works

### Where to cache

Caches appear at every layer, and a request may pass through several:

| Layer | Example | Shared by | Notes |
|---|---|---|---|
| Client | Browser cache, mobile app cache | One user | Controlled by HTTP headers; can't be invalidated remotely |
| CDN / edge | Static assets, public pages (5.7) | Users near an edge | Only for content that's the same for everyone |
| Reverse proxy | Nginx or Varnish response cache | One cluster | Whole HTTP responses |
| In-process | An LRU map inside the app server | One process | Fastest (no network), but each instance has its own copy and invalidation must reach all of them |
| Distributed cache | Redis, Memcached | All app servers | The subject of this page |
| Database | Buffer pool, query cache | The database | Automatic; not a substitute for the others |

The closer to the user, the faster and cheaper per hit, but the harder to invalidate and the less suitable for personalized or rapidly changing data.

### Caching patterns

```mermaid
graph TB
  subgraph Cache-aside
    A1[App] -->|1 get| C1[(Cache)]
    A1 -->|2 on miss, query| D1[(Database)]
    A1 -->|3 set| C1
  end
  subgraph Read-through
    A2[App] -->|get| C2[(Cache)]
    C2 -->|on miss, loads| D2[(Database)]
  end
  subgraph Write-behind
    A3[App] -->|write| C3[(Cache)]
    C3 -.->|later, batched| D3[(Database)]
  end
```

- **Cache-aside (lazy loading):** the application checks the cache; on a miss it reads the database and writes the result into the cache. On a write it updates the database and deletes the cache entry. The cache only holds data that's been requested, and if the cache is down, the application can still read the database. This is the most common pattern.
- **Read-through:** the cache itself loads from the database on a miss (through a loader the application registers). Same behavior as cache-aside, with the loading logic inside the cache library or service.
- **Write-through:** every write goes to the cache and the database synchronously, so the cache always has current data for written keys. Writes are slower (two writes), and the cache fills with data that may never be read.
- **Write-behind (write-back):** writes go to the cache and return immediately; the cache writes to the database later, often batched. Very fast writes and fewer database writes, but data acknowledged to the user is lost if the cache fails before flushing, and the database is behind. Suitable for data you can afford to lose or rebuild (view counters, metrics), not for orders or payments.
- **Refresh-ahead:** the cache refreshes popular entries before they expire, so hot keys never miss.

```typescript
// Cache-aside read with a TTL and a negative-cache entry for missing rows.
async function getProduct(id: string): Promise<Product | null> {
  const key = `product:v3:${id}`;
  const cached = await redis.get(key);
  if (cached !== null) return cached === "NONE" ? null : JSON.parse(cached);

  const row = await db.products.findById(id);
  const ttl = 300 + Math.floor(Math.random() * 60); // jitter, so entries don't all expire together
  await redis.set(key, row ? JSON.stringify(row) : "NONE", { EX: row ? ttl : 30 });
  return row;
}

// Write path: database first, then delete, never update the cached copy.
// If the delete fails, the entry stays stale until its TTL: retry it, or rely on change-stream invalidation.
async function updateProductPrice(id: string, price: number): Promise<void> {
  await db.products.update(id, { price });
  await redis.del(`product:v3:${id}`);
}
```

### Why delete on write, not update

When data changes, the safe move in cache-aside is to delete the cache entry and let the next read reload it. Updating the cached value instead (writing the new value into the cache after the database) has a race:

1. Request A updates the price to 10 in the database.
2. Request B updates the price to 12 in the database.
3. B writes 12 to the cache.
4. A, delayed by a GC pause, writes 10 to the cache.

The database says 12, the cache says 10, and it stays that way until the TTL expires. Deleting avoids this ordering problem, because a delete is the same no matter which request does it last.

Delete isn't perfect either: a reader that missed, read the old value from the database, and then wrote it into the cache *after* the writer's delete can still leave a stale entry. That window is small, and the TTL bounds it. Note that making the reader's write conditional on the key being absent (`SET NX`) doesn't help: after the delete the key *is* absent, so the stale write succeeds. Mitigations that do work, when it matters:

- **Leases** (the approach Facebook described for memcache): a miss hands the reader a lease token, a delete of that key invalidates outstanding tokens, and the cache rejects a fill whose token is no longer valid. The stale reader's write is refused.
- **Versioned compare-and-set:** store the row's version with the cached value, and on writes replace the entry with a short-lived marker holding the new version instead of deleting it. A fill, done by a small script on the cache, succeeds only if its version is at least the stored one, so the old value can't overwrite the marker, while a reader that loaded the new row can.
- **Delayed second delete** ("double delete"): delete again a second or so after the write, which catches most late fills.
- **Change-stream invalidation** (8.9): every committed change deletes its keys in commit order, from one place.

### Consistency with the database

A cache is a copy, so it can be stale. Decide, per kind of data, how stale is acceptable, and choose the mechanism to match:

- **TTL only:** entries expire after N seconds. Simple and self-healing; the data is up to N seconds stale. Fine for product catalogs, profiles of other users, recommendations.
- **Delete on write plus TTL:** usually fresh, with the TTL as a backstop for missed deletes. The default.
- **Change-data-capture invalidation:** a consumer of the database's log deletes keys for every committed change, which catches writes from every service and script, not just the ones that remember to delete.
- **Don't cache it:** for data where any staleness is a bug, such as a balance used to authorize a payment, read the database. The cache can still serve the displayed balance.

Read-your-writes (2.8) needs care: after a user edits their profile, their next read should show the edit. Deleting on write gives this for the common case; reading from the database for a short window after the user's own write closes the rest.

### Eviction

When memory is full, the cache must drop something:

- **LRU (least recently used):** evict what hasn't been read for longest. A good default for recency-driven workloads. Redis approximates LRU by sampling a few keys rather than keeping a precise list.
- **LFU (least frequently used):** evict what's read least often, with decay so old popularity fades. Better when some keys are consistently popular and a one-off scan shouldn't push them out.
- **TTL:** every entry expires after a fixed time regardless of memory. Not an eviction policy for memory pressure, but it bounds staleness and clears data nobody reads.

Set a TTL on every entry even with LRU. Without it, an entry whose invalidation was missed stays wrong until memory pressure happens to evict it, which may be never.

### Redis vs Memcached

| | Redis | Memcached |
|---|---|---|
| Data model | Strings plus lists, hashes, sets, sorted sets, streams, HyperLogLog, geo | Strings (opaque bytes) only |
| Threads | Mainly single-threaded command execution (I/O threads optional) | Multi-threaded |
| Persistence | Optional snapshots and append-only log | None |
| Replication and failover | Built in (replicas, Sentinel, Redis Cluster) | None; clients shard, and a lost node's data is just gone |
| Extras | Atomic scripts (Lua), pub/sub, transactions | Per-item TTL, compare-and-set, increment; very simple, predictable memory use |
| Pick it for | Caches that need data structures, counters, rate limits, leaderboards, queues, or replication | A large, simple, pure cache where multi-threaded throughput per node matters |

Redis is the usual default because one system covers caching plus the other uses (rate limiting 5.13, counters 5.18, leaderboards). Memcached remains a good choice for a huge, simple look-aside cache.

### Partitioning and replication

A single cache node's memory and throughput are limited, so the keyspace is split across nodes:

- **Client-side consistent hashing** (7.1): each client hashes the key onto a ring of cache nodes, the classic Memcached approach. Adding or removing a node moves only about 1/N of the keys.
- **Hash slots:** Redis Cluster divides keys into 16,384 slots and assigns slots to primary nodes; clients learn the slot map and go straight to the right node.
- **Proxy:** a proxy (twemproxy, Envoy, a managed service's endpoint) routes requests, so clients stay simple.

Each primary can have replicas that take over if it fails. Replication in Redis is asynchronous, so a failover can lose the most recent writes, which is acceptable for a cache. Replicas can also serve reads to spread load, at the cost of slightly stale reads.

```mermaid
graph LR
  APP[App servers] --> RING{Hash key to slot}
  RING --> P1[(Primary 1: slots 0-5460)]
  RING --> P2[(Primary 2: slots 5461-10922)]
  RING --> P3[(Primary 3: slots 10923-16383)]
  P1 --> R1[(Replica)]
  P2 --> R2[(Replica)]
  P3 --> R3[(Replica)]
```

### Hot keys

Partitioning spreads *keys* evenly, not *traffic*. One extremely popular key, such as a celebrity's profile or the home page's top story, lands on one node, and that node's CPU or network becomes the bottleneck while the others idle. Fixes (10.3):

- **Local in-process cache** for the hottest keys, with a short TTL (1–5 seconds), so most reads never leave the app server.
- **Replicate the hot key:** store copies under `key#1` ... `key#N` on different nodes and read a random one; writes update or delete all copies.
- **Read from replicas** for hot keys.
- **Detect them:** sample key access on the client or use the cache's hot-key reporting, since you can't fix what you can't see.

### Stampedes

When a popular entry expires or is deleted, every request that arrives before it's refilled misses at once, and all of them query the database for the same thing. For a key read 10,000 times per second with a 50 ms database query, that's hundreds of identical queries in flight, which can overload the database, slow every query, and lengthen the window further. This is a cache stampede (also called dogpile or thundering herd).

```mermaid
sequenceDiagram
  participant R1 as Request 1
  participant R2 as Requests 2..N
  participant C as Cache
  participant L as Lock key
  participant D as Database
  R1->>C: get product:42 (miss)
  R2->>C: get product:42 (miss)
  R1->>L: SET lock:product:42 NX EX 5 (acquired)
  R2->>L: SET lock:product:42 NX (fails)
  R1->>D: query product 42
  R2->>R2: wait briefly or serve stale copy
  D-->>R1: row
  R1->>C: set product:42
  R2->>C: get product:42 (hit)
```

Fixes:

- **Single flight (per-key lock):** only one request rebuilds the value; others wait briefly and re-read the cache, or get a stale copy. Within one process, coalesce concurrent loads of the same key; across processes, use a short-lived lock key (`SET NX` with an expiry) whose value is a random token, and release it only if it still holds your token (compare and delete in one script), so a slow holder whose lock expired can't delete the next holder's lock.
- **Serve stale while revalidating:** store the value with a soft expiry earlier than the hard one. After the soft expiry, one request refreshes it in the background while everyone else keeps getting the slightly stale value.
- **Refresh ahead / probabilistic early expiration:** refresh hot keys before they expire, for example with each read having a small chance of refreshing early that grows as expiry approaches, so one request refreshes before the crowd arrives.
- **Jittered TTLs:** add randomness to TTLs so entries written at the same time (after a deploy or a warm-up) don't all expire together.

Raising the TTL doesn't fix a stampede; it only makes it happen less often, and the next expiry is just as bad.

### Cold starts

A cache that restarts empty, a new cache cluster, a flush, or a change to the key format (`product:v3:` to `product:v4:`) all mean a hit rate near zero. If the database was sized for 5% of the read load, it now gets 100%, and falls over, which keeps the cache from filling. Plan for it:

- **Warm the cache** before taking traffic: replay recent keys or preload the hot set from the database or a snapshot.
- **Shift traffic gradually** to a new cache cluster, or change the key format for a small share of requests at a time.
- **Replicate and persist:** Redis replicas take over on failure with their data; persistence (snapshots, append-only file) lets a restarted node come back warm.
- **Protect the database:** limit concurrent cache-fill queries, shed or degrade non-essential reads, and use single flight so misses for the same key collapse.
- **Know the number:** the database's capacity at a 0% hit rate is the real limit, and whether it can survive that should be a deliberate decision.

### Other details that come up

- **Negative caching:** cache "not found" (with a short TTL) so requests for missing items, including deliberate probes, don't all go to the database.
- **Serialization cost:** large JSON blobs cost CPU to encode and decode; cache what you need, in a compact format.
- **Large values:** multi-MB values block a single-threaded Redis while being sent; split or compress them.
- **Versioned keys:** including a schema version in the key (`product:v3:`) lets you deploy a new format without reading old entries, at the cost of a cold start for that key set.

**Check yourself:** A product's price is updated in the database and the code then writes the new price into the cache. Under what timing can the cache end up holding the older price indefinitely?

## Design Walkthrough (RESHADED)

### Requirements

- **Functional:** `get`, `set` with TTL, `delete`; keys up to 250 bytes, values up to 1 MB; optional atomic counters.
- **Non-functional:** p99 under 1–2 ms within a zone; 1 million operations per second; enough memory for the hot set (sized below); tolerate node failures without a full cold start; scale by adding nodes.
- **Out of scope:** durability (the database is the source of truth), cross-region consistency, multi-key transactions.

### Estimation

Suppose the hot set is 20% of a 5 TB dataset: 1 TB. With per-key overhead (keys, metadata, allocator fragmentation) of about 30%, that's about 1.3 TB of memory. At about 64 GB usable per node, around 20 primaries, plus one replica each: 40 nodes. Throughput: 1 million ops per second across 20 primaries is 50,000 per node, comfortably within a Redis node's capacity of around 100,000+ simple operations per second, leaving headroom for hot keys and failover. Here memory decides the node count.

### Storage schema

Keys namespaced by entity and version: `user:v2:{id}`, `product:v3:{id}`, `feed:{userId}:page:{n}`. Values are compact serialized objects. Every key has a TTL. Counters and sets use native Redis types.

### High-level design

App servers use cache-aside through a shared client library that handles serialization, TTL jitter, single flight and metrics. The cluster is partitioned by hash slot across primaries, each with a replica in a different zone, and automatic failover. A change-data-capture consumer deletes keys when rows change, in addition to deletes from the write path.

```mermaid
graph LR
  APP[App servers + cache library] --> CC[(Cache cluster: 20 primaries + replicas)]
  APP --> DB[(Database)]
  DB --> CDC[Change stream consumer] -->|delete keys| CC
```

### API design

```typescript
interface Cache {
  get<T>(key: string): Promise<T | undefined>;
  set<T>(key: string, value: T, ttlSeconds: number): Promise<void>;
  delete(key: string): Promise<void>;
  getOrLoad<T>(key: string, ttlSeconds: number, loader: () => Promise<T>): Promise<T>; // single flight built in
}
```

`getOrLoad` is the one most code should use: it hides cache-aside, stampede protection and jitter behind one call.

### Detailed design

Cache-aside with delete-on-write and CDC invalidation; LRU eviction (or LFU for a stable hot set) with a jittered TTL on every key; consistent hashing or hash slots for partitioning; per-key single flight and stale-while-revalidate for hot entries; an in-process cache for the few hottest keys; warm-up and gradual traffic shift for new clusters.

### Evaluation

- **A node fails:** its replica is promoted once the cluster agrees the primary is down, typically within seconds to tens of seconds; a few recent writes may be lost, which is acceptable for a cache. Without a replica, that node's share of keys misses until refilled, so the database must absorb 1/N extra load.
- **Whole cache unavailable:** the client library fails fast (short timeouts, circuit breaker) and reads go to the database with concurrency limits and shedding; the database must survive this, or the product degrades gracefully.
- **Hot key:** detected by sampling, served from in-process caches or copies.
- **Stampede on a popular expiring key:** handled by single flight and stale-while-revalidate.
- **Stale data:** bounded by TTL; kept small by delete-on-write and CDC.

### Distinctive component

Keeping the database safe when the cache misses: stampede protection for single hot keys, and the cold-start plan for when the whole cache is empty. Many designs get the happy path right and fail here.

## Trade-offs

- **Hit rate vs freshness:** longer TTLs raise the hit rate but serve staler data. Delete-on-write lets you use longer TTLs safely for data written through known paths.
- **Cache-aside vs read-through/write-through:** cache-aside is explicit and keeps working if the cache is down; read- and write-through hide caching inside a library or service and keep the cache fresher for written keys, at the cost of coupling writes to the cache's availability.
- **Write-behind vs write-through:** write-behind gives fast writes and batching but risks losing acknowledged writes; write-through is safe but slower.
- **In-process vs distributed:** in-process caches are fastest and immune to network issues but duplicate memory across instances and are hard to invalidate everywhere; a distributed cache is shared and consistent across instances but costs a network round trip.
- **Bigger cache vs smaller:** past the hot set, extra memory buys little hit rate (4.4), but a cache that's too small thrashes.

## Numbers to Know

- Redis or Memcached lookup: roughly 0.2–1 ms within a zone, including the network.
- One Redis node: around 100,000+ simple operations per second (more with pipelining).
- Database load at hit rate h: reads × (1 − h). Going from 95% to 90% doubles database reads.
- Redis Cluster: 16,384 hash slots.
- Memory overhead per key in Redis: tens of bytes plus allocator fragmentation; budget about 20–40% over raw data size.

## Gotchas

- "Raise the TTL" to stop a stampede: a longer TTL makes expiries less frequent but each one is just as damaging. Use single flight, stale-while-revalidate or early refresh for hot keys.
- Updating the cache on writes instead of deleting the entry: two concurrent writers can leave the older value in the cache after the newer one, and it stays wrong until the TTL. Delete on write and let the next read reload.
- Treating the cache as the source of truth: memory caches evict under pressure, lose data on failover and restart, and may not persist at all. Anything that matters must be in the database first; the cache must be rebuildable from it.
- No plan for a cold cache after a restart: the database sized for misses suddenly receives every read. Warm up, shift traffic gradually, replicate, and protect the database with concurrency limits.
- No TTL on entries: a missed invalidation then leaves data stale forever.
- Hot keys: even partitioning doesn't help a key that gets 100,000 reads per second.

**Check yourself:** Your cache cluster is restarted for an upgrade during peak hours. Walk through what the database sees in the first minute, and what you'd have done differently.

## Interview Questions

**Q (High): A very popular cache key expires. What happens, and how do you prevent it?**

Answer: Every request for that key misses at the same moment and goes to the database for the same row or computation: a cache stampede. With thousands of requests per second, hundreds of identical queries run at once, the database slows down, the refill takes longer, and the window of misses grows. Prevent it by letting only one request rebuild the value (a per-key lock with `SET NX` and a short expiry, or in-process request coalescing), while others wait briefly or get the old value; by storing a soft expiry so the value is refreshed in the background before it actually expires (stale-while-revalidate); or by refreshing hot keys ahead of expiry, probabilistically or on a schedule. Add jitter to TTLs so many keys don't expire at once.

The trap: "raise the TTL" to stop a stampede. That only delays it; the next expiry is the same event.

**Q (High): When the data changes, should you update the cache or delete the entry?**

Answer: Delete it. With updates, two writers racing can apply their database writes in one order and their cache writes in the other: the database ends with the newer value and the cache with the older one, and the cache stays wrong until the TTL expires. A delete gives the same result whatever the order, and the next read loads the current value from the database. A smaller race remains (a reader that loaded the old value before the delete writes it back after), which the TTL bounds, and which leases or versioned fills close, and a delayed second delete or change-data-capture-driven invalidation shrinks.

The trap: updating the cache on writes instead of deleting the entry, because it seems to save a database read. It trades one miss for a window of indefinitely stale data.

**Q (High): The cache cluster restarts and comes back empty during peak traffic. What happens, and how should the design handle it?**

Answer: The hit rate drops to near zero, so the database receives the full read load instead of the 5–10% it normally sees, a 10–20x jump. It slows down or falls over, cache fills slow down too, and the outage lasts much longer than the restart. A design should avoid full cold starts (replicas that take over with their data, persistence so restarted nodes come back warm, rolling restarts one node at a time), warm caches before sending traffic (preload the hot set), and protect the database when it does happen: limit concurrent fill queries, collapse duplicate misses with single flight, and shed or degrade non-critical reads. Know whether the database can survive a 0% hit rate, and if it can't, treat that as a requirement on the cache's availability.

The trap: no plan for a cold cache after a restart. The design works only while the cache is warm, and the cache won't be warm after the incident that empties it.

**Q (High): Can you keep user sessions or shopping carts only in Redis?**

Answer: Only if losing them is acceptable, and you've said so. A cache evicts entries under memory pressure, may lose recent writes on failover (Redis replication is asynchronous), and loses everything on a restart without persistence. For sessions, losing them means users log in again, which may be acceptable, especially with Redis replication and persistence enabled and eviction turned off for that keyspace. For carts or anything with business value, write to a durable database as the source of truth and cache it in Redis, or run Redis with persistence and no eviction as a real datastore, with the operational care that requires.

The trap: treating the cache as the source of truth. A cache is allowed to forget; if the data can't be rebuilt from somewhere else, it isn't a cache.

**Q (Medium): What's the difference between cache-aside, read-through, write-through and write-behind?**

Answer: Cache-aside: the application reads the cache, loads from the database on a miss and fills the cache; writes go to the database and delete the entry. Read-through: the same, but the cache (or its library) does the loading. Write-through: writes update the cache and the database together, synchronously, so written keys are always current in the cache. Write-behind: writes go to the cache and return; the cache flushes to the database later, in batches. Cache-aside is the default because it's explicit and survives cache outages. Write-through suits data that's read right after it's written. Write-behind suits high write rates of data you can afford to lose, like counters.

The trap: choosing write-behind for important data. It acknowledges writes that exist only in memory, so a cache node failure loses them.

**Q (Medium): One cache node is at 100% CPU while the others are at 20%. What's going on and what do you do?**

Answer: Almost certainly a hot key, or a few, that hash to that node: a celebrity profile, a viral item, a global config value read on every request. Partitioning spreads keys, not traffic, so one key's load can't be split by adding nodes. Confirm by sampling key access. Then: cache the hottest keys in each app server's memory with a short TTL, so most reads never reach the cache cluster; or keep several copies under suffixed keys on different nodes and read a random copy; or let replicas serve reads for that key. Also check for large values or expensive commands (like reading a huge set) that a single key might involve.

The trap: adding more cache nodes. The hot key still maps to one node, so the hot node stays hot.

**Q (Medium): Redis or Memcached?**

Answer: Redis by default: besides strings it offers hashes, sorted sets, counters, streams and atomic scripts, so the same system serves caching, rate limiting, leaderboards and counters; it has replication and automatic failover, and optional persistence. Memcached is simpler: opaque values, multi-threaded, no persistence or replication, with client-side sharding. It's a good fit for a very large, pure look-aside cache where multi-threaded throughput per node matters and losing a node's data is fine. The deciding questions are whether you need data structures or atomic operations, and whether losing a node's contents is acceptable.

The trap: picking by reputation without saying what the workload needs from the cache.

**Q (Medium): How do you keep the cache consistent with the database when several services write to the same tables?**

Answer: Delete-on-write in application code only works if every writer remembers to do it, including other services, migrations and admin scripts. More robust: drive invalidation from the database's change stream. A change-data-capture consumer (8.9) reads the committed changes from the write-ahead log or binlog and deletes the corresponding cache keys, so every write path, including ones written later, invalidates the cache, in commit order. Keep TTLs as a backstop, and design keys so it's easy to compute which keys a row change affects.

The trap: relying on every code path to remember to invalidate. The first script or service that forgets leaves stale entries until their TTL expires.

**Q (Low): Requests for product IDs that don't exist are hitting the database hard. Why, and what do you do?**

Answer: Cache-aside only stores what it finds, so a missing row is never cached and every request for it goes to the database. This happens with deleted items, bad links and deliberate probing with random IDs. Cache the absence: store a "not found" marker with a short TTL (30–60 seconds), so repeated requests are answered from the cache. For attacks with endless random IDs, add a Bloom filter (7.8) of existing IDs in front, which rules out most nonexistent IDs without any lookup, and rate-limit the clients doing it.

The trap: only caching positive results. The requests that miss on purpose are the ones that hurt the database most.

**Q (Low): Why add jitter to TTLs?**

Answer: Entries written at the same time with the same TTL expire at the same time. After a deploy, a warm-up or a traffic spike, thousands of keys may have been filled within a few seconds, so they all expire together and the database gets a burst of misses: a synchronized stampede across many keys. Adding a random spread (say 300 seconds plus 0–60) staggers expiries so misses arrive evenly.

The trap: assuming expiries are naturally spread out. They inherit the timing of whatever filled the cache, which is often bursty.

## Self-Assessment

- [ ] Explain where caches sit in a request path and what each layer is good for.
- [ ] Compare cache-aside, read-through, write-through and write-behind, and choose one for a given kind of data.
- [ ] Explain why delete-on-write beats update-on-write, and what race remains.
- [ ] Describe three ways to prevent a stampede, and why raising the TTL isn't one.
- [ ] Plan for a cold cache: warming, gradual traffic shift, and protecting the database.
- [ ] Size a cache cluster from the hot set and throughput, handle a hot key, and walk through the design in RESHADED order.

## Links

- **Builds on:** [5.3 Load balancer](03-load-balancer.md)
- **Deeper in:** [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md), [10.1 Scaling reads](../phase-10-scaling-patterns/01-scaling-reads.md), [10.3 Hot keys and the celebrity problem](../phase-10-scaling-patterns/03-hot-keys.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [7.8 Probabilistic data structures](../phase-07-distributed-systems/08-probabilistic-data-structures.md)
- **Used in:** [11.1 TinyURL](../phase-11-design-problems/01-tinyurl.md), [11.3 Twitter](../phase-11-design-problems/03-twitter.md), [11.4 Newsfeed](../phase-11-design-problems/04-newsfeed.md), [11.7 Typeahead suggestion](../phase-11-design-problems/07-typeahead.md), [11.12 Yelp (proximity service)](../phase-11-design-problems/12-yelp.md), [11.15 Ticketmaster](../phase-11-design-problems/15-ticketmaster.md), [11.18 Leaderboard](../phase-11-design-problems/18-leaderboard.md)
- **Next:** [5.11 Message queue](11-message-queue.md)
