# 11.1 TinyURL

## Quick Reference

| | |
|---|---|
| Core problem | Map a long URL to a short, unique key and redirect fast |
| Key generation | Base62 counter (simple, no collisions) vs hash + collision check vs pre-generated key service |
| Read:write ratio | Heavy read (≈100:1) — optimize the redirect path |
| Redirect type | 302, unless click analytics need every click to hit the server (browsers cache 301s) |
| Storage | Key-value: short key → long URL, creation time, expiry, owner |

## What's Being Tested

TinyURL is usually the first design problem anyone gets, and it's used to check the basics before anything else: can you turn a vague prompt into numbers, pick a simple and correct key-generation scheme without overthinking it, and reason about a read-heavy system's hot path. It rewards simplicity — a candidate who reaches for sharding, Kafka, or a distributed consensus protocol here is usually over-engineering, not showing depth.

## Try It First

Attempt this in 45 minutes before reading on: design a service like TinyURL or Bitly that takes a long URL and returns a short one; visiting the short URL redirects to the original.

## Requirements

### Functional

- Given a long URL, return a short URL.
- Given a short URL, redirect to the original long URL.
- Optionally: let the user pick a custom alias, and let links expire.

### Non-functional

- 100M new short URLs created per month; reads outnumber writes roughly 100:1.
- Redirect latency should feel instant: p99 under ~100 ms.
- Short URLs must be unique — two long URLs must never collide on the same key.
- High availability for redirects: a broken redirect is a broken link everywhere it was shared.

### Out of scope

- Detailed click analytics dashboards (noted as a possible extension, not designed in depth).
- Spam/abuse filtering of destination URLs beyond a mention that it exists.

## Estimation

100M writes/month ≈ 40 writes/second average. At 100:1 read:write, that's ≈4,000 reads/second average; size for several times that at peak.

Storage: assume each record (short key, long URL, metadata) is ~500 bytes. 100M/month × 500 bytes ≈ 50 GB/month, ≈3 TB over 5 years — small enough that storage isn't the constraining factor; the redirect path's latency is.

A 7-character base62 key gives 62^7 ≈ 3.5 trillion possible codes — far more than needed for years of writes at this rate, which is why 7 characters is the common choice.

## Storage Schema

A single key-value table is enough:

| Column | Type | Notes |
|---|---|---|
| `short_key` | string, primary key | e.g. `aZ3dKq1` |
| `long_url` | text | the original URL |
| `created_at` | timestamp | |
| `expires_at` | timestamp, nullable | null = never expires |
| `owner_id` | id, nullable | for custom aliases / analytics |

A relational database (Postgres) or a key-value store (DynamoDB) both work; the access pattern is a point lookup by `short_key`, which neither needs joins nor range scans to serve, so this is a case where "pick a database from the access pattern" (5.5) says either is fine — the deciding factor is usually what the rest of the org already runs.

## High-Level Design

```mermaid
graph LR
  Client -->|1. POST long URL| LB[Load balancer]
  LB --> App[App server]
  App -->|2. generate key| KeyGen[Key generation]
  App -->|3. write| DB[(Key-value store)]
  Client -->|4. GET short URL| LB
  LB --> App
  App -->|5. cache lookup| Cache[(Cache)]
  Cache -. miss .-> DB
  App -->|6. 302 redirect| Client
```

Writes go through key generation and a single write to the store. Reads — the hot path — check a cache first (5.10) and fall back to the store on a miss, since a small fraction of URLs account for most of the traffic.

## API Design

```
POST /urls
  body: { "long_url": "https://...", "custom_alias": "optional", "expires_at": "optional" }
  returns: { "short_url": "https://tiny.ly/aZ3dKq1" }

GET /{short_key}
  returns: 302 redirect to the long URL, or 404 if not found/expired
```

`POST /urls` should accept an idempotency key (8.1) so a retried request from a flaky client doesn't mint a second short URL for the same long URL and same intent.

## Detailed Design

### Generating short keys

Three real options, in order of how they're usually presented:

1. **Hash the long URL** (MD5/SHA-256) and take the first 7 characters, base62-encoded. Simple, but two different long URLs can share a prefix, so a collision check against the store is required on every write, and a colliding write has to retry with more characters or a salt. This is the version that looks elegant but needs real collision-handling to be correct — leaving that out is the most common mistake on this problem.
2. **A counter, base62-encoded.** A monotonically increasing integer (from the database or an ID generator, see 5.8) encoded in base62 is guaranteed unique by construction — no collision check needed. The risk is the counter itself becoming a bottleneck and a single point of failure if it's one unreplicated sequence; range allocation (handing each app server a block of IDs to consume locally) removes that.
3. **A pre-generated key service.** A background process generates random unique keys ahead of time and stores them in a pool marked unused; a write just claims one and marks it used. This moves the uniqueness work off the write's critical path entirely, at the cost of running and refilling that pool.

For an interview answer, option 2 (counter + base62) is the simplest fully correct choice and the one to lead with; mentioning options 1 and 3 as alternatives, with their trade-offs, is what shows range without overcomplicating the main path.

### The redirect path at 100 reads per write

Since reads dominate so heavily, the redirect path is where latency and availability work matters most: a cache in front of the store (cache-aside, 5.10) absorbs the vast majority of reads, a CDN can sit in front of that for the most popular links, and the store itself only needs to be fast enough for cache misses and the much smaller write volume.

### Custom aliases and expiry

A custom alias is just a user-chosen `short_key` instead of a generated one — it needs a uniqueness check against the store (a unique constraint handles the race, 6.6) at write time, since two users could submit the same alias concurrently. Expiry is a `expires_at` column checked on read (treat an expired key as not found) plus a background job that reclaims expired keys, rather than scanning the whole table at read time.

## Evaluation

- **Bottleneck:** without caching, every redirect is a database read; at 100:1 read:write, the database would be serving almost entirely redirects. The cache removes this.
- **Failure mode — cache down:** redirects still work, just slower, straight from the store; this should degrade, not break.
- **Failure mode — store down:** writes fail outright; reads can still be served from a warm cache for already-cached keys, but any cache miss fails. Replication on the store (6.7) is the mitigation.
- **Failure mode — key generator down:** if it's a single counter with no range allocation, this stops all writes; range allocation to app servers avoids a single point of failure here.

## Distinctive Component

The part unique to this problem, compared to a generic CRUD service, is the key-generation scheme: it's the one piece that has no off-the-shelf answer and forces a real choice between simplicity (a counter), elegance with a cost (a hash plus collision handling), and moving the work off the hot path (a pre-generated pool).

## With More Time

- Click analytics: a separate asynchronous pipeline (5.11, 8.10) that logs each redirect without slowing it down, aggregated later rather than counted synchronously on every click.
- Rate limiting URL creation per user to prevent abuse (5.13, 9.4).
- Custom domains per customer, and QR code generation for a short URL.

## Trade-offs

- **Counter vs hash vs pre-generated pool:** chose the counter for the main answer because it needs no collision handling; the cost is needing range allocation to avoid a single bottleneck, which is a smaller problem to solve than collisions.
- **302 vs 301 redirect:** chose 302 (temporary) over 301 (permanent) because browsers and some clients cache a 301 indefinitely, which breaks analytics and makes a link's destination unchangeable from the server side; the cost is one extra round trip per click that a cached 301 would have saved.
- **Cache-aside vs write-through:** chose cache-aside because writes are rare and reads are the hot path — paying the cache-population cost on first read of a given key is cheap relative to how much it saves on the next 100 reads of that same key.

## Gotchas

- Truncating a hash to a fixed length and shipping without a collision check — it will collide eventually, silently sending someone to the wrong URL.
- A single, unreplicated counter as both a bottleneck and a single point of failure for every write.
- Defaulting to 301 redirects when the product needs per-click analytics, since a cached 301 means most clients never ask the server again.

## Interview Questions

**Q (High): Walk through what happens, end to end, when the hash-based key generator produces a key that's already in use.**

Answer: The write path has to check the store for that key before committing; on a collision, it needs a defined retry strategy — commonly appending extra bits to the hash input (a salt or a counter) and re-hashing, then checking again. This has to be bounded (a retry limit) and the whole check-then-write has to be atomic enough that two concurrent writes can't both pass the check and then both write (a unique constraint on `short_key` catches that race even if the application-level check doesn't).

The trap: Describing the hash scheme and stopping there, with no plan for what happens on a collision.

**Q (High): Why is one single auto-increment counter, with no further design, a risk at this traffic level?**

Answer: It's a single point of failure — if that counter's data store is down, every write fails — and a single bottleneck, since every write has to go through it to get the next value, serializing all writes behind one resource. Range allocation (handing each app server instance a block of, say, 10,000 consecutive IDs to hand out locally before asking for the next block) keeps the "unique by construction" guarantee while removing the single chokepoint.

The trap: Treating "use a counter" as the whole answer instead of a starting point that needs a scaling plan.

**Q (High): Your product adds click analytics — every redirect needs a count. How does that change the design, and what shouldn't change?**

Answer: Counting on every redirect, synchronously, in the same request that serves the 302, would add database load and latency directly to the hot path. Instead, log an event asynchronously (fire into a queue or just log, 5.11) and aggregate counts in a separate batch or streaming job (10.3 for the sharded-counter problem this creates at scale). What shouldn't change is the redirect response itself — it should return before the analytics write has to complete.

The trap: Incrementing a counter column on the URL's row inside the same transaction as the redirect lookup, coupling the hot read path to a write.

**Q (Medium): Why pick 302 over 301 for the redirect, given that 301 is the "permanent" status code and this is a permanent link?**

Answer: Browsers and intermediate caches are allowed to cache a 301 indefinitely and skip contacting the server on future visits to the same short URL. That breaks two things this product likely wants: per-click analytics (the server never sees the later clicks) and the ability to change or deactivate the destination later. 302 keeps every click hitting the server.

The trap: Picking 301 because "permanent" sounds right for a link that is semantically permanent, without connecting it to the caching behavior that follows from that status code.

**Q (Medium): How would you support custom aliases without introducing a race condition where two users claim the same alias at once?**

Answer: A unique constraint on the `short_key` column at the database level, not just an application-level "check if it exists, then insert" — the check-then-insert pattern alone has a race window between the check and the write; the database constraint is what actually prevents two concurrent inserts from both succeeding (6.6).

The trap: Relying only on a `SELECT` to check availability before `INSERT`ing, with no constraint backing it.

**Q (Medium): The cache in front of the store goes down. What's the user-visible impact, and is that acceptable?**

Answer: Every redirect becomes a direct read from the store instead of a cache hit — slower, and the store now has to absorb the full read load it was previously shielded from, but redirects still work. Whether that's acceptable depends on the store's capacity to take that load without falling over itself; if not, a thundering-herd of cache-miss traffic onto a cold store is the real risk, which argues for the store being sized to survive a cold cache, not just a warm one.

The trap: Saying "it degrades gracefully" without checking whether the store can actually absorb 100% of read traffic if it has to.

**Q (Low): How would you find and reclaim expired short URLs without hurting the hot read path?**

Answer: Check `expires_at` at read time and treat an expired key as not found (cheap, no extra query), and run a separate background job on a schedule to delete expired rows and free the alias for reuse — not a query that scans the whole table synchronously as part of serving a redirect.

The trap: Running an expiry scan inline with request handling, turning an occasional cleanup task into added latency on every read.

**Q (Low): Would you shard this database at the scale given in this problem (100M new URLs/month)?**

Answer: No — 100M/month is a write rate (≈40/s average) and a storage volume (tens of GB/month) that a single well-indexed relational database or key-value store handles comfortably with replicas for availability and read scaling; sharding is a tool for when a single node's write throughput or data size is the actual bottleneck (6.8), and nothing in this problem's numbers puts you there.

The trap: Reaching for sharding by reflex because the problem "sounds big," without the numbers that would justify it.

## Mid vs Senior vs Staff

A mid-level answer gets a correct single-node design: key generation that's actually collision-free, a cache in front of the store, and a 302 redirect, with the read-heavy access pattern clearly driving those choices. A senior answer adds what happens when each piece fails — a cold cache, a down store, a counter that needs range allocation — and sizes the system from the numbers instead of guessing. A staff-level answer also discusses evolution and cost: how the design changes if traffic grows 100x, when a key-value store would start to make more sense than a relational one, and where analytics or abuse-prevention would plug in without a rewrite.

## Self-Assessment

- [ ] Name three ways to generate a short key and the collision/bottleneck trade-off each one carries.
- [ ] Explain why 302 beats 301 here, specifically because of caching behavior.
- [ ] Walk through the redirect path from a cold cache to a warm one.
- [ ] Justify, with the numbers from Estimation, why this problem doesn't need sharding.
- [ ] Describe one failure mode for each component in the high-level design and its user-visible impact.

## Links

- **Reuses:** [4.5 Worked examples](../phase-04-estimation/05-worked-examples.md), [5.8 Unique ID generator](../phase-05-building-blocks/08-unique-id-generator.md), [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md)
- **Next:** [11.2 Pastebin](02-pastebin.md)
