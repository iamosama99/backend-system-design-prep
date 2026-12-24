# 11.1 TinyURL

## Quick Reference

| | |
|---|---|
| Core problem | Map a long URL to a short, unique key, and redirect anyone who visits the key, fast and always, at about 100 reads per write |
| Scale used here | 100M new links/day (~1,200/s, ~3,500/s peak), 10B redirects/day (~115,000/s, ~350,000/s peak), 180B links and ~90 TB over 5 years |
| Key | 7 base62 characters (62^7 ≈ 3.5 trillion). 6 characters (57 billion) runs out within two years at this rate |
| Key generation | Default: a **counter with range allocation** (each server claims blocks of 10,000 IDs), **scrambled** by a keyed permutation so keys aren't sequential, then base62. Alternatives: hash plus collision handling, or a pre-generated key service |
| Uniqueness guarantee | Every insert is a **conditional put** (`if not exists`) on the key, whatever the scheme. Custom aliases rely on it entirely |
| Redirect path | Per-server in-memory cache for viral keys, then Redis (cache-aside, negative caching), then a key-value store sharded by key. **302** (or 307) with `Cache-Control: private, no-store` when every click must be counted |
| Analytics | The redirect emits a click event to a log and returns; aggregation happens downstream, never in the redirect's request |
| Expiry | Checked on every read; rows removed by the store's TTL or a batched background job; expired keys are not handed out again |
| Biggest traps | Truncating a hash with no collision handling; one counter as a bottleneck and single point of failure; 301 redirects when click analytics are needed (browsers cache them) |

## What's Being Tested

TinyURL is usually the first design problem anyone sees, and that makes it a test of fundamentals rather than of exotic components. The interviewer wants to see:

- **Turning a vague prompt into numbers,** and using them: the numbers decide the key length, whether one database is enough, and how much of the read path a cache must absorb (4.5).
- **A key-generation scheme that is actually correct.** Every scheme has a flaw to deal with: hashes collide, counters are a single point of failure and are guessable, pre-generated pools must be distributed without handing out a key twice (5.8). Naming the flaw and closing it is the core of the interview.
- **Reasoning about a read-heavy hot path:** caching (5.10), hot keys, negative caching, and what the HTTP status code does to caching outside your control.
- **Restraint.** The system is simple, and over-engineering is a common failure. But at this scale, storage does exceed one machine, so the candidate must also know when sharding is justified (6.8) and what the shard key must be.

## Try It First

Attempt this in 45 minutes before reading on: design a URL shortener like TinyURL or Bitly. A user submits a long URL and gets back a short one; anyone visiting the short URL is redirected to the original. Users may choose a custom alias and an expiry date, and the business wants click counts per link. Assume 100 million new links a day.

## Requirements

### Functional

- Create a short link for a long URL, optionally with a custom alias and an expiry time.
- Visiting a short link redirects to the long URL; unknown, disabled or expired links return an error page.
- Owners can list their links, disable a link, and see click counts over time.

### Non-functional

- 100M new links/day; reads outnumber writes about 100:1.
- Redirects: p99 under about 50 ms server-side, and available above 99.99%. A broken redirect breaks every place the link was shared: emails, printed QR codes, documents.
- Keys are unique: one key never points to two different URLs, even briefly.
- Links last 5 years by default unless an expiry is set.
- Keys should not be walkable: someone shouldn't be able to list links by incrementing a key, or read our daily volume from them. (Short keys in a 5%-full space can still be *guessed*; that is handled by rate limits, not key design.)
- Click counts may lag by a minute or so; they don't need to be exact to the click, but shouldn't lose a meaningful share.

### Out of scope

- Detailed analytics dashboards (geography, devices, referrers in depth). The click pipeline is designed; the reports aren't.
- Malware and phishing detection beyond where it plugs in.
- Billing, teams, custom domains in depth.

## Estimation

**Writes.** 100M new links/day ÷ 86,400 s ≈ **1,160 writes/s** on average. With a peak-to-average ratio of 3, about **3,500/s** at peak.

**Reads.** At 100:1, 10 billion redirects/day ≈ **116,000/s** average and about **350,000/s** at peak. Clicks are heavily skewed: most links are clicked a handful of times in their first days; a small number (a link in a viral post, a marketing email to millions) take a large share of all traffic.

**Total links.** 100M × 365 × 5 ≈ **182.5 billion links** over 5 years.

**Key length.**

| Length | Keys (base62) | Lasts at 100M/day |
|---|---|---|
| 6 | 62^6 ≈ 56.8 billion | About 1.5 years |
| 7 | 62^7 ≈ 3.52 trillion | About 96 years; 5% used after 5 years |
| 8 | 62^8 ≈ 218 trillion | Far more than needed |

Seven characters is the right size: enough room for decades and for the gaps that range allocation and skipped IDs create.

**Storage.** A record is a key (7 bytes), a long URL (often 100 bytes, up to the 2,048-byte limit), timestamps, owner and flags: about **500 bytes** including index overhead. 182.5 billion × 500 B ≈ **91 TB**, about **275 TB** with 3 replicas. That's more than one machine should hold, and it settles the sharding question: data is partitioned, by key.

**Cache.** Suppose about 1 billion distinct links are clicked on a given day, and the top 20% of those take about 80% of clicks. Caching 200M entries at about 500 bytes each is **100 GB**: a handful of Redis nodes. At a 90% hit rate, the database sees about 35,000 reads/s at peak instead of 350,000.

**Bandwidth.** A redirect response is about 500 bytes of headers, so 350,000/s × 500 B ≈ **175 MB/s** egress at peak. Bandwidth isn't a constraint.

**Click events.** 10 billion a day at about 200 bytes ≈ 2 TB/day of raw events, aggregated into per-link, per-minute counts.

**Hash collisions, if keys were truncated hashes.** With n keys in a space of N, the expected number of colliding pairs is about n²/2N. After the first day (n = 100M): 10^16 / 7×10^12 ≈ **1,400 collisions on day one**. After 5 years: about **4.7 billion**, and each new key has about a 5% chance of hitting an existing one. Collisions aren't an edge case to mention; they are a daily certainty.

## Storage Schema

**`links`**: the main table, in a key-value store (DynamoDB, Cassandra, or sharded Postgres), partitioned by `short_key`:

| Column | Type | Notes |
|---|---|---|
| `short_key` | string, partition key | `k7Qm2Xa` or a custom alias |
| `long_url` | string | Validated, normalized, at most 2,048 characters |
| `owner_id` | id, nullable | Anonymous creation allowed with stricter limits |
| `created_at` | timestamp | |
| `expires_at` | timestamp, nullable | Null means the default 5-year lifetime applies |
| `kind` | enum | `generated` or `alias` |
| `status` | enum | `active`, `disabled` (by owner or abuse team) |

**`links_by_owner`**: `(owner_id, created_at DESC, short_key)` for "my links", partitioned by `owner_id`. It lives on different shards from the link itself, so it's written after the main insert (from the same request, with a retrying repair job reading the main table's change stream). A short delay in "my links" is acceptable; a delay in redirects isn't.

**`id_counter`**: one row, `(name, next_value)`, in a small strongly consistent replicated store (Postgres with synchronous replication, or etcd). It is read about once per 10,000 links.

**`idempotency`**: `(owner_or_client_id, idempotency_key) → short_key`, with a 24-hour TTL, so a retried create returns the same link (7.6).

**Click data:** raw events in a log (Kafka), and aggregates `click_counts(short_key, minute, count)` in an analytics store. Never a counter column on `links`.

## High-Level Design

```mermaid
graph LR
  U[Browser or app] -->|GET /k7Qm2Xa| EDGE[Load balancer or CDN edge]
  EDGE --> RS[Redirect service<br/>in-memory hot-key cache]
  RS --> RC[(Redis cluster<br/>cache-aside, negative entries)]
  RC -. miss .-> KV[(Links store<br/>sharded by short_key, replicated)]
  RS -->|click event, async| LOG[[Kafka click log]]
  LOG --> AGG[Stream aggregator] --> AN[(Click counts)]
  C[Client] -->|POST /v1/links| API[Link API]
  API --> ALLOC[Range allocator<br/>blocks of 10,000 IDs]
  ALLOC -. once per block .-> CTR[(id_counter<br/>replicated)]
  API -->|conditional put| KV
  API --> OWN[(links_by_owner)]
  API -->|delete or disable| INV[[Invalidation pub/sub]]
  INV --> RS
```

- **Redirect service:** stateless servers in every region. A lookup goes from the in-process cache, to Redis, to the links store. Each redirect emits a click event without waiting for it, then answers with a 302.
- **Link API:** validates URLs and aliases, gets a key, and writes with a conditional put. It also serves owners' link lists and stats.
- **Range allocator:** a library inside each API server. It claims a block of IDs from `id_counter` and hands them out locally.
- **Links store:** partitioned by `short_key` (hash partitioning), with 3 replicas and read replicas in each region.
- **Click pipeline:** events go to Kafka, are counted per minute in a stream job, and land in an analytics store.

## API Design

```
POST /v1/links
  Idempotency-Key: 4b1c...
  { "long_url": "https://example.com/spring-sale?utm_source=mail",
    "alias": "spring-sale" (optional), "expires_at": "2027-06-01T00:00:00Z" (optional) }
  -> 201 { "short_url": "https://tny.example/k7Qm2Xa", "key": "k7Qm2Xa", "expires_at": null }
  -> 409 { "error": "alias_taken" }
  -> 422 { "error": "invalid_url" | "blocked_destination" | "reserved_alias" }
  -> 429 rate limited

GET /{key}
  -> 302 Location: https://example.com/spring-sale?utm_source=mail
     Cache-Control: private, no-store
  -> 404 unknown key, 410 expired or disabled (served as a small HTML page)

GET    /v1/links?cursor=...                      owner's links, newest first
GET    /v1/links/{key}                           metadata
DELETE /v1/links/{key}                           disable (owner)
GET    /v1/links/{key}/clicks?from=...&to=...&granularity=hour
```

- The redirect lives at the root of a dedicated short domain; the API lives elsewhere, so reserved paths like `/v1` and `/admin` never collide with keys.
- `Idempotency-Key` makes a retried create return the same link instead of minting a second one.
- Disabling, not deleting: a disabled key stays reserved so it is never reissued to point somewhere else.

## Detailed Design

### Generating short keys

The key must be short (7 characters), unique, generated at a few thousand per second, and not guessable in sequence. There are three classic schemes; each has one flaw that must be closed.

**1. Hash the long URL and truncate.** Compute SHA-256 of the long URL, base62-encode it, and keep the first 7 characters.

- It looks attractive: stateless, no coordination, and the same URL could map to the same key.
- But truncation throws away almost all of the hash, so different URLs collide. As the estimation shows, that's about 1,400 collisions on the first day and a 5% chance per new link after 5 years. A collision handled by plain overwrite silently sends one link's visitors to someone else's URL, which is both a correctness bug and a security incident.
- The fix: insert with a **conditional put** (`INSERT ... ON CONFLICT DO NOTHING`, or DynamoDB `attribute_not_exists(short_key)`), and on conflict, append a salt (a counter or the owner ID) and hash again, with a bounded number of attempts. A read-then-insert check isn't enough: two concurrent writers can both see "free" and both write.
- The "same URL, same key" deduplication is usually unwanted anyway: two customers shortening the same URL want separate links, separate expiry and separate click counts. Salting the input with the owner removes that cross-user sharing.

**2. A counter, base62-encoded.** Take a unique integer and encode it in base62.

- It's unique by construction: no collisions, no retries.
- The naive version is one auto-increment column or one sequence that every create calls. That's **one counter as a bottleneck and single point of failure**: if its database is down or failing over, every create in every region fails, and every create pays a round trip to it, across regions for remote writers.
- **Range allocation** removes both problems (5.8): each API server claims a block of 10,000 IDs with one atomic update, then hands them out from memory. The counter is touched about once per 10,000 links, which at 3,500 creates/s is less than once a second across the fleet. A server that crashes loses the unused rest of its block; that's a gap in the ID space, which costs nothing with 3.5 trillion keys. The counter itself lives in a small replicated, strongly consistent store, and servers claim their next block when 80% of the current one is used, so a brief counter outage doesn't stop creates.
- Raw counter keys are **sequential**: `k7Qm2Xa`, then `k7Qm2Xb`. Anyone can walk every link in creation order (private documents, internal dashboards someone shortened) and read your daily volume from two keys a day apart. The fix is to pass the ID through a **keyed permutation** before encoding: a bijective, secret-keyed scramble over the 7-character space, so consecutive IDs produce unrelated keys while uniqueness is preserved, because a permutation never maps two inputs to one output.
- **What the permutation doesn't fix: density.** After 5 years, 182.5 billion of 3.5 trillion keys are taken, about 5%. A scraper sending *random* 7-character keys hits a real link about once in 20 tries, whatever the generator. The real defence against sampling is on the redirect path: per-client rate limits that tighten on 404s (5.13), negative caching so probes cost nothing, and bot detection. A product that promises private links needs longer keys for them (10+ characters, as in 11.2), not a cleverer 7-character scheme.

**3. A pre-generated key service (KGS).** A background job generates random 7-character keys ahead of time and stores them as unused.

- Each API server claims a batch of unused keys (an atomic update that marks them as taken by that server) and serves them from memory, much like range allocation.
- Keys are random, so they can't be walked in order, and the write path never collides. (They are just as guessable at 5% density.)
- The cost is running another service and a table of trillions of potential keys (in practice, generating batches lazily and checking them against the links table). Two KGS instances must never claim the same batch, which again comes down to an atomic claim in a consistent store.

**What to lead with:** the counter with range allocation and a keyed permutation. It's unique by construction, needs no retries, has no single point of failure and can't be walked in order. Whatever the scheme, the insert is still a conditional put: it's cheap, and it's what makes custom aliases safe.

```typescript
// Keyed permutation over [0, 62^7): a 4-round Feistel network on 42 bits, plus cycle-walking.
// Bijective for any round function, so distinct IDs always give distinct keys.
const HALF = 2 ** 21;                 // two 21-bit halves = 42 bits ≈ 4.4 trillion
const SPACE = 62 ** 7;                // 3,521,614,606,208 seven-character keys
const ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ";

function roundFn(r: number, k: number): number {
  return ((r * 2654435761 + k) % HALF) ^ (r >>> 3);   // stays below 2^53, so arithmetic is exact
}

function feistel(x: number, keys: number[]): number {
  let l = Math.floor(x / HALF), r = x % HALF;
  for (const k of keys) [l, r] = [r, l ^ roundFn(r, k)];
  return l * HALF + r;
}

export function scramble(id: number, keys: number[]): number {
  if (id < 0 || id >= SPACE) throw new RangeError("id outside key space");
  let x = feistel(id, keys);
  while (x >= SPACE) x = feistel(x, keys);              // cycle-walk: stay inside [0, 62^7)
  return x;
}

export function toBase62(n: number, width = 7): string {
  let s = "";
  do { s = ALPHABET[n % 62] + s; n = Math.floor(n / 62); } while (n > 0);
  return s.padStart(width, "0");
}
```

```typescript
// Range allocation: one atomic counter update per 10,000 IDs, prefetched before the block runs out.
export class RangeAllocator {
  private next = 0;
  private end = 0;
  private spare?: number;                   // start of a block claimed ahead of time
  private refill?: Promise<void>;

  constructor(private counter: CounterStore, private blockSize = 10_000) {}

  async nextId(): Promise<number> {
    for (;;) {
      if (this.next >= this.end && this.spare !== undefined) {
        this.next = this.spare; this.end = this.spare + this.blockSize; this.spare = undefined;
      }
      if (this.spare === undefined && this.end - this.next < this.blockSize * 0.2) this.prefetch();
      if (this.next < this.end) return this.next++;
      await this.refill;                    // block used up before the prefetch returned: wait for it
    }
  }

  private prefetch(): void {
    this.refill ??= this.counter
      .claimBlock(this.blockSize)           // UPDATE id_counter SET next_value = next_value + $1 RETURNING next_value - $1
      .then(start => { this.spare = start; })
      .finally(() => { this.refill = undefined; });
  }
}
```

The shared counter is hit once per block, the next block is claimed while 20% of the current one remains, and a request waits for the counter only if a whole block is used up before that claim returns.

### Creating a link

```typescript
export async function createLink(req: CreateLinkRequest, caller: Caller): Promise<Link> {
  const prior = await idempotency.get(caller.id, req.idempotencyKey);
  if (prior) return prior;                                       // a retried request gets the same link

  const longUrl = normalizeAndValidate(req.longUrl);             // http(s) only, ≤ 2,048 chars, not our own domain
  await abuse.checkDestination(longUrl);                         // blocklists; full scanning continues async
  const base = { longUrl, ownerId: caller.id, createdAt: Date.now(), expiresAt: req.expiresAt ?? null, status: "active" };

  let link: Link | undefined;
  if (req.alias) {
    validateAlias(req.alias);                                    // 3–30 chars of [A-Za-z0-9_-], not reserved, not offensive
    link = { ...base, key: req.alias, kind: "alias" };
    if (!(await links.putIfAbsent(link))) throw new Conflict("alias_taken");
  } else {
    for (let attempt = 0; attempt < 5 && !link; attempt++) {
      const candidate = { ...base, key: toBase62(scramble(await allocator.nextId(), ROUND_KEYS)), kind: "generated" as const };
      if (await links.putIfAbsent(candidate)) link = candidate;   // a conflict means an alias took this key: skip the ID
    }
    if (!link) throw new Unavailable("key_generation_failed");
  }

  await idempotency.put(caller.id, req.idempotencyKey, link);
  await ownerIndex.add(link).catch(() => repairQueue.enqueue(link.key));   // the owner list may lag; redirects don't
  return link;
}
```

- **Validation matters more than it looks:** shortening one of your own short links builds redirect loops and chains; `javascript:` and `data:` URLs turn the shortener into an attack tool. Only `http` and `https` are allowed, the host is checked, and the URL is normalized (lowercase host, default ports removed) but not otherwise rewritten.
- **The conditional put is the uniqueness guarantee.** The allocator makes conflicts almost impossible for generated keys, but an alias can occupy a 7-character key the counter later reaches. The put fails, the ID is skipped, and the next one is used.
- **The idempotency record is written after the link.** If the server crashes between the two, a retry mints a second link: an orphan nobody shares, which is cheap. Where that matters, reserve the idempotency key first with its own conditional put, then fill in the result.

### The redirect path at 100 reads per write

Redirects are 99% of the traffic and the whole user-visible product. The goal is that almost no redirect touches the database, and that no single component can take redirects down.

**Lookup order:**

1. **In-process cache** on each redirect server: a small LRU of a few hundred thousand entries with a short TTL (10–30 seconds). This is what handles viral links.
2. **Redis cluster** (cache-aside, 5.10): entries keyed by `short_key`, TTL of a day or the time left until the link expires, whichever is shorter.
3. **Links store** read replica in the same region, by partition key: a single-digit-millisecond point read.

```typescript
const TOMBSTONE = { missing: true } as const;

export async function redirect(key: string, req: IncomingRequest): Promise<HttpResponse> {
  if (!/^[A-Za-z0-9_-]{3,30}$/.test(key)) return notFoundPage();     // junk never reaches a cache or the store

  let entry = hotCache.get(key);
  if (!entry) {
    entry = await redis.get(key);
    if (!entry) {
      entry = await singleFlight(key, async () => {                   // one store read per key per server on a miss
        const row = await links.get(key);
        const value = row ?? TOMBSTONE;
        await redis.set(key, value, row ? ttlSeconds(row) : 60);      // negative entries expire quickly
        return value;
      });
    }
    hotCache.set(key, entry);
  }

  if ("missing" in entry) return notFoundPage();
  if (entry.status !== "active" || (entry.expiresAt !== null && entry.expiresAt <= Date.now())) return gonePage();

  clicks.emit({ key, at: Date.now(), referrer: req.headers.referer, ua: req.headers["user-agent"], country: req.geo });
  return { status: 302, headers: { Location: entry.longUrl, "Cache-Control": "private, no-store" } };
}
```

- **Negative caching:** a mistyped or scraped key would otherwise go to the database every time. Bots that probe random keys can generate a large share of misses. Caching "not found" for a minute (and rate-limiting clients that produce many 404s) keeps them off the store. A Bloom filter of existing keys (7.8) is an alternative for rejecting unknown keys without a store read, but at about 10 bits per key it is roughly 225 GB for 180 billion keys, and it must be kept in step with new links, so it's rarely worth it here.
- **Request coalescing:** when a popular link isn't cached (just created and shared, or evicted), hundreds of concurrent requests miss at once. `singleFlight` lets one request per server read the store while the rest wait for its result, avoiding a stampede.
- **Hot keys:** a link in a viral post can take tens of thousands of requests per second, all hashed to a single Redis shard. Adding Redis nodes doesn't help, because the load is one key. The in-process cache absorbs it: each redirect server answers from memory and asks Redis about once per TTL. Replicating hot keys across Redis replicas works too (10.3).
- **Invalidation:** when a link is disabled (by its owner or by the abuse team), the API updates the store, deletes the Redis entry, and publishes an invalidation that every redirect server applies to its in-process cache. The short local TTL bounds the damage if a message is missed. For a phishing takedown, seconds matter.
- **Cache warmth and failure:** if Redis is lost, the store must absorb the full miss traffic until it warms, roughly 10× the normal read load. The store's read replicas are provisioned for that, and the in-process caches cushion the first minutes. "The cache degrades gracefully" is only true if this has been sized and tested.
- **Multiple regions:** redirect servers, Redis and store replicas run in each region, so a redirect never crosses an ocean. New links replicate within a second or two, and a link is often clicked the moment it's shared, so a local miss is checked against the home region before the service answers 404 and caches the miss. Misses are rare, so the cross-region read costs little.

### 301 or 302, and who caches what

The status code decides who is allowed to cache the redirect, and therefore whether the service ever sees the click again.

| Status | Meaning | Caching | Effect here |
|---|---|---|---|
| 301 Moved Permanently | Permanent | Browsers cache it by default, often for a long time, without asking the server again | Repeat clicks from that browser never reach you: no analytics, and changing or disabling the link has no effect for those users |
| 308 Permanent Redirect | Permanent, keeps the method | Same as 301 | Same problem |
| 302 Found | Temporary | Not cached unless headers allow it | Every click reaches the redirect service |
| 307 Temporary Redirect | Temporary, keeps the method | Same as 302 | Same as 302, and stricter about methods |

- With click analytics and the ability to disable links, the answer is **302 (or 307) with `Cache-Control: private, no-store`**. The cost is that every click is a request to you, which is what the redirect path above is built for.
- A 301 is a valid choice for a product that promises a permanent, unchangeable link and doesn't count clicks; it saves load and a little latency for repeat visitors. It's a product decision, not a default.
- A CDN can still sit in front: an edge cache (or edge compute running the redirect logic) can serve redirects with a short shared TTL, as long as it **logs every request it serves** into the click pipeline and supports purges for disabled links. The edge's logs then provide the analytics. What breaks analytics is caching in the browser, which you can't see or purge.

### Click analytics without slowing redirects

Counting a click by incrementing a column in the same request as the redirect puts a database write on the hottest path: 350,000 writes/s at peak, concentrated on viral links' rows, adding latency and coupling redirect availability to write availability.

Instead:

- The redirect service appends a click event to a local buffer and returns; a background sender batches events to **Kafka**, partitioned by `short_key`. If Kafka is slow, the buffer fills and the oldest events are dropped and counted as dropped. A lost click costs a little accuracy; a failed redirect costs a broken link.
- A **stream aggregator** (8.10) counts clicks per key per minute, with deduplication of rapid repeat clicks from the same client if the product wants "unique" clicks, and writes the counts to an analytics store. The same pattern, at larger scale and with billing-grade accuracy, is 11.25 Ad click aggregator.
- Owner dashboards read the aggregates. A count that lags by a minute is fine.
- Bots and link-preview crawlers (chat apps fetch a link to show a preview) inflate counts. Known user agents are flagged in the events and filtered in the aggregates, not at redirect time.

### Custom aliases

A custom alias is a user-chosen key, so it has none of the generator's guarantees:

- **The race:** two users submit `spring-sale` at the same moment. If the code checks "does it exist?" and then inserts, both see "free" and the second write overwrites the first, so the first user's link silently points to the second user's URL. The conditional put (or a unique constraint, 6.6) makes the store decide: exactly one write succeeds, the other gets `409 alias_taken`.
- **Sharing the namespace with generated keys:** aliases and generated keys live in the same table. An alias can occupy a 7-character string the generator will produce later; the generator's conditional put fails and it skips that ID. An alternative is to keep aliases out of the generated keys' shape (for example, requiring aliases to be at least 8 characters or contain a hyphen), which avoids even the rare skip.
- **Reserved and unsafe names:** `api`, `admin`, `login`, `help` and similar are reserved; offensive words are blocked; aliases imitating well-known brands may be held for review, since a convincing alias is a phishing tool.
- **Rate limits:** alias creation is cheap to abuse (squatting on names), so it's limited per account (5.13).

### Expiry and reclamation

- **Correctness on read:** every redirect checks `expires_at`; an expired link returns `410` immediately, whether or not the row has been removed yet. Cache TTLs are capped at the time remaining, so a cache never outlives the link.
- **Removal in the background:** if the store supports per-item TTL (DynamoDB TTL, Cassandra TTL), it deletes expired rows itself. Otherwise, a job walks an index on `expires_at` in small batches, or drops whole time-based partitions. Never a full-table scan, and never during request handling.
- **Keys are not reused.** An old link in a printed brochure or a years-old email still points to `k7Qm2Xa`. If that key is reissued, those readers are sent to someone else's page, which can be anything, including a phishing site. With 3.5 trillion keys and 5% used after 5 years, there's no need to recycle. The row can be shrunk to a tombstone (key, status) to keep the key reserved.
- **Default lifetime:** links without an explicit expiry last 5 years, then are disabled the same way; the estimate is built on this.

### Sharding the links store

At about 90 TB (275 TB replicated) and 350,000 reads/s at peak before caching, the store is partitioned. That's justified by the numbers, unlike in smaller versions of this problem where a single database with replicas is enough.

- **Shard key: `short_key`.** Every redirect, the dominant query, has the key and nothing else, so it's a single-shard point read. Hash partitioning spreads keys evenly; scrambled keys are already uniformly spread.
- **Not by `owner_id`:** that would make redirects need a lookup to find the owner first, and big customers would create hot shards.
- **Not by `created_at`:** all new writes and most reads (new links are clicked most) would hit the newest shard.
- **"My links" is the cross-shard query.** It's served by the separate `links_by_owner` table, partitioned by owner, rather than scatter-gathering every shard.
- **Unique constraints across shards:** a global unique constraint isn't available in a sharded store, but it's not needed: uniqueness of `short_key` is enforced by the conditional put on the shard that owns that key, which is the only place the key can live.
- **Managed key-value stores** (DynamoDB, Cassandra, Bigtable) do this partitioning natively, which is why they fit this problem well; sharded Postgres works too with the same shard key (6.8).

## Evaluation

| Concern | How the design handles it | Remaining risk |
|---|---|---|
| Key collisions | Counter with range allocation is unique by construction; every insert is a conditional put | A bug in the permutation, caught by tests that check it's a bijection on samples |
| Counter outage | Blocks of 10,000 prefetched at 80% use; replicated counter store | A long counter outage stops creates after every server's blocks run out (minutes), not redirects |
| Walking and guessing keys | Keyed permutation stops walking in order; rate limits on 404s, negative caching and bot detection limit random guessing, which hits about 1 in 20 at 5% density | Rate limits slow scrapers but can't make a dense 7-character space private; the permutation key must stay secret and never change (changing it can collide with existing keys) |
| Redirect latency | In-process, Redis and regional replicas; one point read on a miss | A cold cache after a Redis loss raises latency until warm |
| Viral link | In-process hot-key cache, request coalescing | Brief extra load when a hot link is first shared |
| Analytics | Async events to Kafka, stream aggregation | Small, counted losses when buffers overflow |
| Disabled or phishing links | Store update, cache delete, pub/sub invalidation, short local TTL | A few seconds of exposure |
| Expiry | Checked on read; TTL or batched deletes; keys never reissued | Storage for tombstones, which is small |
| Storage growth | Sharded by key, TTL removes expired rows | Grows by ~18 TB/year raw |

## Distinctive Component

**The key generator, plus the guarantee behind it.** Every other piece of a URL shortener is a standard read-heavy service. The key generator is the part with no off-the-shelf answer: hashes collide daily at this scale, a single counter is a single point of failure and leaks your volume, and pre-generated pools need their own coordination. The design here hands each server blocks of 10,000 IDs from a replicated counter, scrambles each ID with a secret 42-bit Feistel permutation so keys look random but stay unique, encodes them in 7 base62 characters, and still writes with a conditional put, because custom aliases share the namespace and because the store, not the application, should be the final authority on uniqueness.

## With More Time

- **Abuse:** asynchronous scanning of destinations against malware and phishing lists, interstitial warning pages, re-scanning popular links, takedown tooling (9.4).
- **Custom domains** per customer (`go.brand.com/x`), with certificates issued automatically and the domain as part of the key.
- **Editable destinations** with history, for marketing links printed on packaging.
- **QR codes** generated per link, and link-in-bio pages.
- **Richer analytics:** geography, devices and referrers, in an OLAP store (6.10).
- **Edge-only redirects** for the hottest links, with edge logs feeding the click pipeline.

## Trade-offs

- **Counter, hash or pre-generated keys:** the counter with range allocation is unique by construction and simple, but needs a permutation to hide its order; hashes need no coordination but collide constantly and need retries; a key service gives random keys with no retries at the cost of another component.
- **302 vs 301:** 302 keeps every click visible and links controllable, at the cost of serving every click; 301 saves load for repeat visitors but gives up analytics and the ability to disable or change a link.
- **Key length:** 7 characters lasts decades; shorter keys look nicer but run out or force reuse; longer keys are safer against guessing but less convenient to type.
- **Negative caching:** shields the store from scanning bots, but a key created just after a cached miss returns 404 for up to the negative TTL. Short negative TTLs (and skipping negative caching for very recent keys) limit that.
- **Local hot-key cache TTL:** longer TTLs absorb more load but delay disabling a link; pub/sub invalidation narrows the gap.
- **Owner index consistency:** writing it after the main insert keeps creates fast and independent of a second shard, at the cost of a short window where a new link is missing from "my links".

## Gotchas

- **Truncating a hash with no collision handling.** At 100M links/day, a 7-character truncated hash collides about 1,400 times on the first day. Without a conditional put and a retry with salt, colliding links silently overwrite each other and send visitors to the wrong page.
- **One counter as a bottleneck and single point of failure.** A single sequence that every create calls stops all link creation whenever it's down and adds a round trip to every create. Allocate ranges of IDs to servers, prefetch the next block, and replicate the counter store.
- **301 redirects when click analytics are needed (browsers cache them).** Browsers keep a 301 and stop asking the server, so repeat clicks are never counted and disabling a link doesn't reach them. Use 302 or 307 with `Cache-Control: private, no-store`.
- **Sequential keys from a raw counter,** which let anyone walk links in order and estimate your volume.
- **Believing scrambled keys are private.** At 5% density, 1 random guess in 20 is a real link; rate-limit 404s, and give private links longer keys.
- **Check-then-insert for custom aliases,** which lets two users claim the same alias.
- **Incrementing a click counter in the redirect request,** putting a hot-row write on the hottest path.
- **Reusing expired keys,** so old links in the wild lead to someone else's destination.
- **No negative caching,** so bots probing random keys hammer the database.
- **Sharding by owner or creation time** instead of by key.

## Interview Questions

**Q (High): You hash the long URL and keep the first 7 characters. What goes wrong, and how do you fix it?**

Answer: Truncation keeps about 42 bits of the hash, so different URLs collide: about n²/2N collisions, around 1,400 on the first day at 100M links/day and billions over 5 years, by which time each new link has about a 5% chance of hitting an existing key. If the insert overwrites, visitors to one link silently land on another's page. The fix is a conditional put (`ON CONFLICT DO NOTHING` or `attribute_not_exists`) so the store rejects a taken key, then a retry with a salt appended to the input, bounded to a few attempts. Salting with the owner also stops two customers from sharing one link. A counter with range allocation avoids collisions altogether.

The trap: "SHA-256 is collision-resistant, so the first 7 characters are unique enough." Truncation throws that property away; a read-before-write check doesn't save it either, because two concurrent writers can both pass it.

**Q (High): Why not use a single auto-increment counter for keys?**

Answer: Every create must call it, so it's one counter as a bottleneck and single point of failure: when its database is down or failing over, link creation stops everywhere, and remote regions pay a cross-region round trip on every create. Range allocation fixes this: each API server claims a block of 10,000 IDs with one atomic update and serves them from memory, prefetching the next block at 80% use. The counter sees less than one request a second, lives in a replicated consistent store, and a crashed server only leaves a harmless gap. The raw IDs are also sequential, so they're scrambled with a keyed permutation before base62 encoding.

The trap: "An auto-increment column can't collide, so that's the key generator", with every create calling one database that, when it's down, stops link creation everywhere.

**Q (High): Should the redirect be a 301 or a 302?**

Answer: The status code decides who may cache the redirect. Browsers cache a 301 (and 308) and stop contacting the server, so repeat clicks are never counted and disabling or changing the link has no effect for those users. With click analytics and abuse takedowns as requirements, use 302 or 307 with `Cache-Control: private, no-store`, so every click reaches the service. A 301 fits only a product that never counts clicks and never changes a link. A CDN that logs every request it serves can still cache redirects briefly, because its logs feed the analytics and it can be purged.

The trap: "301, because the short link is permanent and it saves load." Browsers then cache the redirect, so repeat clicks never reach the service: the analytics undercount and a disabled link keeps working.

**Q (High): How long should the key be? Show the numbers.**

Answer: 100M links a day for 5 years is about 182 billion links. Base62 with 6 characters gives 56.8 billion keys, exhausted in about a year and a half. 7 characters gives 3.52 trillion, which is about 5% used after 5 years and lasts decades, with room for gaps from range allocation and skipped IDs. So 7 characters. Storage is about 500 bytes per link, around 91 TB raw, which also says the store must be sharded.

The trap: Picking a length by feel, or sizing for one year of links instead of the full retention period.

**Q (High): How do you serve 350,000 redirects a second at peak with low latency?**

Answer: Make almost every redirect a memory lookup. Redirect servers in each region check a small in-process cache, then a Redis cluster holding the hot set (about 200M entries, 100 GB), then a regional read replica of the store by partition key. Cache-aside with TTLs capped at the link's expiry, negative entries for unknown keys, and request coalescing on misses. At a 90% Redis hit rate the store sees about 35,000 reads/s. Click events are emitted asynchronously, so the redirect never waits on a write.

The trap: Sending every redirect to the database, or assuming the cache absorbs everything without sizing the store for a cold cache.

**Q (Medium): Two users request the custom alias `spring-sale` at the same time. What happens?**

Answer: Both requests do a conditional put of `spring-sale`. The store's shard that owns that key accepts exactly one; the other gets a conflict and the API returns `409 alias_taken`. The alias shares the namespace with generated keys, so if an alias occupies a string the generator later produces, the generator's conditional put fails and it skips that ID. Reserved words and offensive or brand-imitating aliases are rejected before the write.

The trap: Checking whether the alias exists with a read, then inserting, which lets both requests succeed and one overwrite the other.

**Q (Medium): Your keys come from a counter. What's wrong with encoding the counter directly?**

Answer: Consecutive links get consecutive keys, so anyone can walk all links by incrementing a key, and competitors can measure your daily volume from two keys a day apart. Pass each ID through a secret-keyed bijective permutation over the 7-character space (a Feistel network with cycle-walking) before encoding: keys look random, and uniqueness is preserved because a permutation never maps two IDs to one key. But the permutation only removes the order. After 5 years about 5% of the 7-character space is used, so random guesses hit a real link about 1 in 20 times. Against that, the defence is rate-limiting clients that produce many 404s, negative caching and bot detection, plus longer keys for links that must stay private.

The trap: "The keys are scrambled, so nobody can find links they weren't given." In a 5%-full key space random guessing works, so rate limits on the redirect path are the real defence.

**Q (Medium): One link goes viral and gets 50,000 requests a second. What breaks?**

Answer: Every request for that key hashes to one Redis shard, so that shard saturates while the rest of the cluster is idle; adding Redis nodes doesn't spread a single key. An in-process cache on each redirect server with a short TTL absorbs it: each server asks Redis about once per TTL. If the link was just created or evicted, request coalescing ensures one store read per server rather than thousands. Disabling the link still works quickly through a pub/sub invalidation.

The trap: Assuming a distributed cache spreads load evenly when the load is one key.

**Q (Medium): The business wants click counts per link. How do you add them?**

Answer: The redirect emits a click event to a local buffer and returns immediately; the buffer is sent in batches to Kafka, partitioned by key. A stream job counts clicks per key per minute, filters bots and link-preview crawlers, and writes aggregates to an analytics store that dashboards read. If the pipeline is slow, events are dropped and counted as dropped rather than slowing redirects. Redirects stay 302 with `no-store` so repeat clicks are seen.

The trap: Incrementing a counter column on the link's row in the redirect request, which puts hot-row writes on the hottest path.

**Q (Medium): How do you handle expiry, and can expired keys be reused?**

Answer: Every redirect checks `expires_at` and returns 410 if it has passed, and cache TTLs are capped at the time remaining, so correctness doesn't depend on cleanup. Rows are removed by the store's TTL feature or a background job over an index on `expires_at` in small batches. Keys aren't reissued: old links in emails and print still point to them, and a reissued key would send those readers to someone else's page. With 3.5 trillion keys and 5% used after 5 years, there's no reason to recycle.

The trap: Reusing expired keys, or scanning the whole table for expired rows during request handling.

**Q (Low): You have to shard the links store. What's the shard key, and what gets harder?**

Answer: `short_key`, hash-partitioned: every redirect has exactly the key, so it's a single-shard point read, and scrambled keys spread evenly. Sharding by owner would need a lookup before each redirect and make large customers hot; by creation time, the newest shard would take most writes and reads. What gets harder is "list my links", which is served by a separate table partitioned by owner, written after the main insert, and global unique constraints, which aren't needed because the conditional put on the owning shard enforces uniqueness of the key.

The trap: Sharding by owner or by date, or sharding at a scale where one database with replicas would do, without numbers to justify it.

**Q (Low): How do you stop the shortener being used to disguise phishing links?**

Answer: Validate on creation (only http and https, no links to the shortener itself) and check destinations against blocklists synchronously, with deeper scanning asynchronously and again for links that become popular. Rate-limit creation per account and IP. Disabling a link updates the store, deletes the cache entry and broadcasts an invalidation, and the redirect shows a warning page. Keeping redirects as 302 means a takedown takes effect for everyone, including people who clicked before.

The trap: Treating the shortener as a neutral pipe, or using 301s that browsers keep following after the link is disabled.

## Mid vs Senior vs Staff

- **Mid-level:** a key-value table, base62 keys from a counter or a hash with a collision check, a cache in front of the store, and a 302 redirect, with the read-heavy ratio driving those choices. The estimate gives the key length.
- **Senior:** closes every scheme's flaw: conditional puts against collisions and alias races, range allocation against the single counter, a keyed permutation against walking keys in order, and 404 rate limits against guessing in a dense key space. Designs the redirect path in detail (hot keys, negative caching, coalescing, invalidation, cold-cache sizing), explains 301 vs 302 through caching, moves analytics off the request path, and shards by key from the numbers.
- **Staff:** treats the shortener as long-lived infrastructure: links outlive campaigns and companies, so keys are never reused and redirects must survive every component failing; abuse is a primary risk, with takedowns measured in seconds; multi-region reads, edge serving and the click pipeline are designed together with their costs, and the design says what would change at 100× the traffic.

## Self-Assessment

- [ ] Derive the key length, storage and cache size from 100M links/day.
- [ ] Explain the collision rate of truncated hashes and how a conditional put with retries closes it.
- [ ] Describe range allocation and why it removes the counter as a bottleneck and single point of failure.
- [ ] Explain why raw counter keys can be walked, how a keyed permutation keeps them unique, and why guessing still needs rate limits.
- [ ] Walk the redirect path through the in-process cache, Redis and the store, including viral links and unknown keys.
- [ ] Explain 301 vs 302 in terms of who caches the redirect, and add click counting without slowing redirects.
- [ ] Choose the shard key and explain how "my links" is served.

## Links

- **Reuses:** [4.5 Worked examples](../phase-04-estimation/05-worked-examples.md), [5.8 Unique ID generator](../phase-05-building-blocks/08-unique-id-generator.md), [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md)
- **Next:** [11.2 Pastebin](02-pastebin.md)
