# 11.2 Pastebin

## Quick Reference

| | |
|---|---|
| Core problem | Store a blob of text, hand back a short unguessable URL, serve it to anyone with the link until it expires |
| Split storage | Metadata (key, size, expiry, visibility, blob pointer) in a database; content in a blob store, compressed |
| Keys | Random 8–10 character base62 keys from a secure random source, not a counter: unlisted pastes are protected only by the URL being unguessable |
| Read path | Raw content served from a CDN with `Cache-Control` capped at the time left before expiry; metadata cached in Redis |
| Expiry | Check `expires_at` on every read; delete in the background from an index or time partitions; blob lifecycle rules by expiry prefix |
| Limits | Hard size limit (for example 10 MB) enforced at the edge, plus per-IP and per-account rate limits on creation |
| Biggest traps | Content stored in the database; a full-table scan to find expired pastes; no size limit |

## What's Being Tested

Pastebin looks like TinyURL with a bigger value, and that's the point: the interviewer wants to see whether you notice that the value changed category. A short URL is a few hundred bytes and fits naturally in a database row; a paste can be anything from one line to megabytes of logs, and once values are large and unevenly sized, where you put the bytes becomes the main design decision. The problem checks three habits:

- **Separating metadata from content.** Small, structured, queryable data goes in a database; large, immutable, opaque bytes go in a blob store (5.14). Candidates who skip this end up with a database that's mostly text it never queries.
- **Designing for skewed reads.** Most pastes are read a handful of times; a few go viral and are read millions of times. A CDN (5.7) handles the second case, but only if cache headers respect expiry, deletion and visibility.
- **Thinking about lifecycle.** Pastes expire. "How do you delete billions of expired rows without hurting the live system?" is a real operational question, and the answer reveals whether a candidate thinks about indexes and background jobs or just writes `DELETE ... WHERE expires_at < now()`.

It also tests a security instinct that TinyURL doesn't: an unlisted paste is private only because nobody can guess its URL, so the key-generation scheme is now a security decision, not only a uniqueness one.

## Try It First

Attempt this in 45 minutes before reading on: design a service like Pastebin or GitHub Gist where users paste text, get back a short URL, and anyone with the URL can view the text until it expires. Pastes can be public or unlisted, and can be set to expire after 10 minutes, a day, a week or never.

## Requirements

### Functional

- Create a paste from text (with an optional title, syntax-highlighting language, expiry and visibility) and get back a unique short URL.
- View a paste by its URL, both as a rendered page and as raw text.
- Pastes expire at their chosen time and are no longer readable after it; "never" is allowed.
- Visibility: **public** (may be listed and indexed), **unlisted** (anyone with the link, never listed) and optionally **private** (owner only, requires an account).
- The creator can delete a paste: logged-in owners by account, anonymous creators with a delete token returned at creation.

### Non-functional

- 5 million new pastes per day; reads outnumber writes about 10:1 on average, with heavy skew toward a few viral pastes.
- Maximum paste size 10 MB; average around 10 KB.
- Read latency: p99 under 200 ms for the page, faster for raw content from the CDN.
- Durability: a paste that was acknowledged must not be lost before it expires (blob store durability, 5.14).
- Availability: reads are more important than writes. A brief inability to create pastes is acceptable; links that stop working are not.
- Unlisted paste URLs must be unguessable and not enumerable.

### Out of scope

- Editing pastes after creation (pastes are immutable; an "edit" creates a new paste). This simplifies caching a lot, so say it explicitly.
- Full-text search over pastes, comments, forks and revision history.
- Detailed abuse handling beyond rate limits, size limits and a takedown path (mentioned under With More Time).

## Estimation

**Traffic.**

- Writes: 5M/day ÷ 86,400 ≈ 58 per second on average; assume a peak of 3× ≈ 175/s.
- Reads: 10 × 5M = 50M/day ≈ 580/s on average, roughly 2,000/s at peak, plus viral spikes concentrated on single keys (a paste linked from a big forum can see thousands of reads per second on its own).

Neither number is large. A few application servers handle this; the design pressure comes from data volume and skew, not request rate.

**Storage.**

| | Per paste | Per day | Per year | 5 years |
|---|---|---|---|---|
| Content (raw) | 10 KB average | 50 GB | ≈18 TB | ≈90 TB |
| Content (compressed, ~4× for text) | ≈2.5 KB | 12.5 GB | ≈4.5 TB | ≈23 TB |
| Metadata | ≈250 bytes | 1.25 GB | ≈450 GB | ≈2.3 TB |

The ratio is the decision: content is about 40 times the size of metadata. If content goes in the database, the database is 97% opaque text that is never queried, indexed or joined, and every backup, replica, failover and migration has to move all of it. If it goes in a blob store, the database stays at a size one primary with replicas can handle for years. Expiry also helps: if half of pastes expire within a week, the live data set is much smaller than the 5-year total.

**Keys.** 5M/day × 365 × 5 ≈ 9 billion pastes over five years. Base62 with 8 characters gives 62^8 ≈ 2.2 × 10^14 keys, so even after 9 billion pastes a random key has about a 1-in-24,000 chance of hitting an existing one. That's rare enough for a "retry on collision" loop and sparse enough that guessing a valid key is hopeless. Ten characters (≈8 × 10^17) makes guessing even harder if unlisted pastes may hold sensitive data.

**Bandwidth.** 580 reads/s × 10 KB ≈ 6 MB/s ≈ 50 Mbps on average, a few hundred Mbps at peak. A single viral 1 MB paste read 5,000 times a second is 5 GB/s on its own. The origin can't serve that, but a CDN can, which is why the CDN is in the design.

## Storage Schema

**Metadata: a relational database** (Postgres or MySQL), or a key-value store such as DynamoDB. Reads are point lookups by key, so either works. A relational database makes the expiry index and owner queries straightforward, and 2.3 TB over five years (less with expiry) fits on one primary with read replicas. Shard by `paste_key` only if write volume or size demands it later.

```sql
CREATE TABLE pastes (
  paste_key      VARCHAR(10) PRIMARY KEY,      -- random base62, e.g. 'k3Xr9QaZ'
  blob_key       TEXT NOT NULL,                -- e.g. 'exp-7d/2026/12/22/k3Xr9QaZ'
  size_bytes     INT NOT NULL,                 -- uncompressed size
  content_sha256 BYTEA NOT NULL,               -- integrity check, optional dedup
  compression    VARCHAR(8) NOT NULL,          -- 'zstd' | 'gzip' | 'none'
  title          VARCHAR(200),
  language       VARCHAR(32),                  -- for syntax highlighting
  visibility     VARCHAR(8) NOT NULL,          -- 'public' | 'unlisted' | 'private'
  owner_id       BIGINT,                       -- null for anonymous
  delete_token_hash BYTEA,                     -- for anonymous deletion
  created_at     TIMESTAMPTZ NOT NULL,
  expires_at     TIMESTAMPTZ,                  -- null = never
  deleted_at     TIMESTAMPTZ,                  -- soft delete; takedowns too
  reclaim_claimed_at TIMESTAMPTZ               -- set by the cleanup worker that claimed the row
);

CREATE INDEX pastes_expiry ON pastes (expires_at) WHERE expires_at IS NOT NULL;
CREATE INDEX pastes_owner  ON pastes (owner_id, created_at DESC) WHERE owner_id IS NOT NULL;
```

Notes on the schema:

- `paste_key` is the only lookup the hot path needs. The partial index on `expires_at` exists for the cleanup job; without it, finding expired rows is a full-table scan.
- `blob_key` is stored rather than derived, so the layout of the blob store can change later (new prefixes, a new bucket, moving cold pastes to a cheaper tier) without a data migration in the database.
- `delete_token_hash` stores a hash, never the token. It works like a password: shown once at creation and checked by hashing.
- **Content:** one object per paste in a blob store bucket, compressed with zstd or gzip. Text typically compresses 3–5×, which cuts the 90 TB five-year total to roughly 20–25 TB and reduces CDN-to-origin transfer.

**Metadata cache:** Redis, keyed by `paste_key`, holding the row (a few hundred bytes) with a TTL no longer than the time left until `expires_at`. Viral pastes then cost the database nothing.

## High-Level Design

```mermaid
graph LR
  C[Client] -->|create| LB[Load balancer<br/>size limit, rate limit]
  LB --> API[Paste API]
  API -->|Step 1: key| KG[Random key generator]
  API -->|Step 2: put compressed content| BS[(Blob store)]
  API -->|Step 3: insert metadata| DB[(Metadata DB)]
  C -->|view page| CDN[CDN]
  CDN -. miss .-> API
  API -->|metadata| R[(Redis cache)]
  R -. miss .-> DB
  CDN -->|raw content miss| RO[Raw origin<br/>checks expiry and visibility]
  RO --> R
  RO --> BS
  J[Expiry and cleanup job] --> DB
  J --> BS
```

- **Create** goes through the load balancer, which rejects oversized bodies and rate-limits by IP before anything reaches the API. The API generates a key, writes the content to the blob store, then inserts the metadata row, in that order.
- **View** goes through the CDN. The page (`/{key}`) is a small HTML shell plus metadata from the API, cached briefly at the CDN. The raw content (`/raw/{key}`) is served by the CDN from a thin raw origin that checks metadata (expiry, deletion, visibility) before streaming the blob.
- **Cleanup** runs in the background: it finds expired rows using the expiry index, deletes or tombstones them in batches, and deletes their blobs. Blob lifecycle rules act as a safety net.

## API Design

```
POST /v1/pastes
  headers: Idempotency-Key: <uuid>            (optional, for retries)
  body: {
    "content": "...",                           // up to 1 MB inline
    "title": "nginx config", "language": "nginx",
    "visibility": "unlisted",                   // public | unlisted | private
    "expires_in": "7d"                          // 10m | 1h | 1d | 7d | 30d | never
  }
  201: {
    "key": "k3Xr9QaZ",
    "url": "https://paste.example/k3Xr9QaZ",
    "raw_url": "https://usercontent.paste.example/raw/k3Xr9QaZ",
    "expires_at": "2026-12-29T10:15:00Z",
    "delete_token": "dt_..."                    // only for anonymous pastes, shown once
  }
  413: content too large;  429: rate limited

POST /v1/pastes/uploads                         // for content over 1 MB, up to 10 MB
  201: { "upload_id": "...", "upload_url": "<presigned PUT URL, expires in 10 min>",
         "max_bytes": 10485760 }
  -> client PUTs the bytes to upload_url, then:
POST /v1/pastes  body: { "upload_id": "...", "title": ..., "expires_in": ... }

GET /v1/pastes/{key}          -> metadata JSON (title, language, size, created_at, expires_at)
GET /{key}                    -> HTML page; content loaded from raw_url
GET /raw/{key}                -> text/plain; charset=utf-8, served via CDN
DELETE /v1/pastes/{key}       -> owner auth, or header X-Delete-Token
  204, or 404 if unknown, expired or already deleted
```

Design choices in the API:

- **Expiry as a fixed menu** (`10m`, `1h`, `1d`, `7d`, `30d`, `never`) rather than an arbitrary timestamp. It matches how users think, and it lets the blob store layout and lifecycle rules be one prefix per option.
- **Two upload paths.** Small pastes (the overwhelming majority) go inline in the JSON body, because one request is simpler for the client and the API can compress before storing. Large pastes go straight to the blob store with a presigned URL (5.14, 10.7) so app servers don't stream megabytes. The presigned URL carries a content-length limit, so the 10 MB cap holds even though the bytes bypass the API.
- **Expired, deleted and unknown keys all return 404.** Distinguishing "expired" from "never existed" tells an attacker which keys were once valid. A friendlier "this paste has expired" page is fine for pastes the viewer owns.

## Detailed Design

### Metadata in a database, content in a blob store

The split follows from what each kind of data is used for:

| | Metadata | Content |
|---|---|---|
| Size | ~250 bytes, uniform | 10 bytes to 10 MB, very uneven |
| Queried by | key, owner, expiry time | key only, always whole |
| Changes | soft delete, takedown | never (immutable) |
| Best home | database (indexes, constraints, small rows) | blob store (cheap per GB, huge, durable, CDN-friendly) |

Putting content in the database works at small scale and fails slowly as it grows:

- **Buffer pool pollution.** The database's page cache fills with paste bodies that are read once, pushing out the index pages and hot rows that the lookup path needs. Postgres moves large values out of line (TOAST), which helps, but the bytes still live in the same storage, backups and replication stream.
- **Replication and backups scale with content.** Every replica stores 90 TB; adding a replica or restoring a backup means copying all of it. With content in the blob store, a new replica copies about 2 TB.
- **Cost.** Replicated SSD-backed database storage costs several times more per GB than object storage, which also offers cheaper tiers for old data.
- **Serving.** A blob store integrates with a CDN as an origin directly; a database doesn't. Every byte read from a database has to pass through an app server first.

A reasonable refinement is to **inline tiny pastes** (say under 2 KB compressed) in a `content` column. Many pastes are a few lines, and inlining saves a blob store round trip on a cache miss. The cost is two read paths. Mention it as an optimization, not the main design.

**Write ordering.** The create path has two writes to two systems with no transaction across them. Order them so a failure leaves harmless garbage, not a broken link:

1. Write the blob.
2. Insert the metadata row.

If step 2 fails, there's an orphan blob that nothing points to. It's wasted storage but invisible to users, and a garbage collector (or a lifecycle rule) removes it. The opposite order can leave a metadata row pointing at a blob that doesn't exist: a URL that's been returned to the user and 404s or errors on read.

```typescript
const MAX_INLINE_BYTES = 1 * 1024 * 1024;
const EXPIRY_PREFIX: Record<ExpiresIn, { prefix: string; ms: number | null }> = {
  "10m": { prefix: "exp-10m", ms: 10 * 60_000 },
  "1h": { prefix: "exp-1h", ms: 60 * 60_000 },
  "1d": { prefix: "exp-1d", ms: 86_400_000 },
  "7d": { prefix: "exp-7d", ms: 7 * 86_400_000 },
  "30d": { prefix: "exp-30d", ms: 30 * 86_400_000 },
  never: { prefix: "keep", ms: null },
};

export async function createPaste(req: CreatePasteRequest, caller: Caller): Promise<CreatePasteResponse> {
  const bytes = Buffer.from(req.content, "utf8");
  if (bytes.length === 0) throw new HttpError(400, "empty paste");
  if (bytes.length > MAX_INLINE_BYTES) throw new HttpError(413, "use the upload endpoint");

  const compressed = await zstdCompress(bytes);
  const sha256 = createHash("sha256").update(bytes).digest();
  const { prefix, ms } = EXPIRY_PREFIX[req.expiresIn];
  const now = new Date();
  const expiresAt = ms === null ? null : new Date(now.getTime() + ms);

  for (let attempt = 0; attempt < 3; attempt++) {
    const key = randomBase62(8); // crypto.randomBytes underneath, not Math.random
    const blobKey = `${prefix}/${now.toISOString().slice(0, 10)}/${key}`;

    // 1. Bytes first: a failure after this leaves only an orphan blob.
    await blobStore.put(blobKey, compressed, {
      contentType: "text/plain; charset=utf-8",
      contentEncoding: "zstd", // the raw origin negotiates this with each client (below)
    });

    // 2. Metadata second; the primary key constraint catches the rare collision.
    const deleteToken = caller.userId ? null : randomToken(32);
    try {
      await db.insert("pastes", {
        paste_key: key, blob_key: blobKey, size_bytes: bytes.length,
        content_sha256: sha256, compression: "zstd",
        title: req.title, language: req.language, visibility: req.visibility,
        owner_id: caller.userId ?? null,
        delete_token_hash: deleteToken ? sha256Of(deleteToken) : null,
        created_at: now, expires_at: expiresAt,
      });
      return { key, url: `${SITE}/${key}`, rawUrl: `${RAW_SITE}/raw/${key}`, expiresAt, deleteToken };
    } catch (err) {
      await blobStore.delete(blobKey).catch(() => {}); // best effort; GC catches the rest
      if (!isUniqueViolation(err)) throw err;
      // collision on a random key: loop and try a fresh one
    }
  }
  throw new HttpError(503, "could not allocate a key");
}
```

### Choosing the key: random, not sequential

TinyURL (11.1) uses a counter scrambled by a keyed permutation in a 7-character space. That stops anyone walking links in order, but after 5 years that space is about 5% full, so one random guess in 20 finds a real link, and rate limits are the only defence. That's acceptable for links that are meant to be shared. Pastebin's difference is **key density and secrecy: unlisted pastes are private only because their URL is unguessable**, so the key space must be nearly empty and the keys secret, not just out of order. People paste config files, stack traces with internal hostnames, and sometimes credentials. With sequential keys, anyone can walk the key space and read every unlisted paste: the classic enumeration attack. With scrambled keys in a dense space, they can sample it almost as easily.

So keys come from a cryptographically secure random source (5.8 covers why `Math.random` and UUIDv4-from-a-weak-source aren't enough):

- 8 base62 characters ≈ 47.6 bits; 10 characters ≈ 59.5 bits. With 9 billion live keys, an attacker guessing 8-character keys at 1,000 requests per second would find a valid key about every 24 seconds, though not a specific one. That's why per-IP rate limits on reads of unknown keys (a burst of 404s from one client is a strong scraping signal) matter as much as key length. Use 10 characters if unlisted pastes are a selling point.
- Uniqueness comes from the primary key constraint plus a retry, as in the code above. At these densities, a retry is needed about once per 24,000 writes.
- An alternative is a **pre-generated pool of random keys** (the key service from 11.1), which moves the uniqueness work off the write path. At 58 writes per second it isn't worth the extra component.
- **Snowflake-style IDs** (5.8) are unique and sortable but leak creation time and are partly predictable, so they're wrong as public keys. They can still be internal row IDs.

### Serving popular pastes from a CDN

Reads are skewed: most pastes are opened a few times and never again; a few get linked from a busy forum or a chat with thousands of members and are read thousands of times per second. Two properties make Pastebin unusually CDN-friendly:

- **Content is immutable.** A paste never changes, so a cached copy is never stale, only possibly expired or deleted.
- **The same bytes go to everyone.** There's no personalization in the raw content, so one cached object serves all viewers.

The CDN sits in front of two kinds of response:

1. **Raw content** (`/raw/{key}`). The CDN's origin is a thin "raw" service that looks up metadata (from Redis), checks expiry, deletion and visibility, and then streams the blob or redirects the CDN to the blob store. Using the blob store directly as the CDN origin is simpler but skips the expiry and visibility checks, so it only works if blob deletion is prompt and private pastes live elsewhere.
2. **The page** (`/{key}`). An HTML shell with title, language and expiry, which loads the content from the raw URL. It can be cached for a short time or made fully static with the metadata fetched by the client.

**Cache headers have to respect expiry.** If a paste expires in 2 hours and the CDN caches it for 24, it stays readable for 22 hours after it should have disappeared. The origin sets the lifetime from the metadata:

```typescript
export function cacheHeaders(p: PasteMeta, now = Date.now()): Record<string, string> {
  if (p.visibility === "private") return { "Cache-Control": "private, no-store" };

  const secondsLeft = p.expiresAt === null
    ? 86_400                                         // "never": cache up to a day, like the rest
    : Math.floor((p.expiresAt.getTime() - now) / 1000);
  if (secondsLeft <= 0) throw new HttpError(404, "not found");

  const ttl = Math.min(secondsLeft, 86_400);         // never past expiry, never over a day
  return {
    "Cache-Control": `public, max-age=${Math.min(ttl, 300)}, s-maxage=${ttl}`,
    "Surrogate-Key": `paste-${p.key}`,               // tag for targeted purges
    "X-Content-Type-Options": "nosniff",
  };
}
```

- `s-maxage` is the CDN's lifetime, set to the time left before expiry (capped at a day). `max-age` for browsers is kept short, because a browser cache can't be purged.
- **Deletion and takedowns** need a purge. Because the object is tagged with a surrogate key (or its URL is known), the delete path issues a targeted purge for exactly that paste (5.7). Purging is the exception here; expiry is handled by TTLs alone.
- **Unlisted pastes** can be cached at the CDN like public ones: anyone with the URL can read them anyway. They must carry `X-Robots-Tag: noindex` and never appear in public listings or sitemaps.
- **Compression is negotiated, not assumed.** Blobs are stored zstd-compressed, but plenty of clients that fetch raw URLs (command-line tools, older browsers) don't send `Accept-Encoding: zstd`. The raw origin passes the zstd bytes through only when the request accepts them, and otherwise decompresses (or re-encodes as gzip). It sets `Vary: Accept-Encoding` so the CDN keeps the variants apart. Serving zstd bytes to everyone would hand some clients unreadable output.
- **Private pastes** are never cached at shared caches. They're served from the origin after an authorization check, or through short-lived signed URLs.
- **Viral spikes on a brand-new paste:** the first few hundred concurrent requests all miss. CDN request collapsing (one origin fetch per object per edge, others wait) and an origin shield (5.7) keep that to a handful of origin requests.

**Serve user content from a separate domain.** Raw pastes are attacker-controlled bytes. Serving them from `paste.example` risks a browser treating some as HTML or script (content sniffing) and running it with access to the main site's cookies. Serve them from a separate, cookieless domain (`usercontent.paste.example`) as `text/plain; charset=utf-8` with `nosniff`, and render syntax highlighting on the main site by inserting the text as text, never as HTML.

### Expiring old pastes

Expiry has two separate jobs:

1. **Correctness: an expired paste must not be readable.** That's enforced on every read: the metadata lookup checks `expires_at`, and an expired paste returns 404 even if its row and blob still exist. Combined with CDN lifetimes capped at expiry, this makes expiry exact to the second without the cleanup job being fast.
2. **Reclamation: free the storage.** That's a background job, and it can lag by hours without anyone noticing, because reads are already protected.

Separating the two is the key insight. Candidates who try to make cleanup "fast enough" that expired pastes are never readable are solving the wrong problem.

**Finding expired rows without scanning the table.** The naive job runs `SELECT * FROM pastes WHERE expires_at < now()` with no index (a full scan of billions of rows every run) or `DELETE FROM pastes WHERE expires_at < now()` in one statement (one enormous transaction that locks, bloats the write-ahead log and lags replicas). Better options:

- **An index on `expires_at` and small batches.** The partial index turns "what's expired?" into a range scan over only the due rows. Delete a few thousand at a time in short transactions, pausing between batches to keep replication lag low.

  ```typescript
  export async function reclaimExpired(batchSize = 2_000): Promise<number> {
    let total = 0;
    for (;;) {
      // Claim a batch in one committed statement. Row locks from SKIP LOCKED last only for this
      // statement, so the claim itself (reclaim_claimed_at) is what keeps other workers off these
      // rows while the blobs are deleted. A crashed worker's claim lapses after 15 minutes.
      const rows = await db.query<{ paste_key: string; blob_key: string }>(
        `UPDATE pastes SET reclaim_claimed_at = now()
          WHERE paste_key IN (
            SELECT paste_key FROM pastes
             WHERE expires_at < now() - interval '1 hour'          -- grace period past expiry
               AND (reclaim_claimed_at IS NULL
                    OR reclaim_claimed_at < now() - interval '15 minutes')
             ORDER BY expires_at
             LIMIT $1 FOR UPDATE SKIP LOCKED)
          RETURNING paste_key, blob_key`, [batchSize]);
      if (rows.length === 0) return total;

      await blobStore.deleteMany(rows.map((r) => r.blob_key)); // bytes first
      await db.query(`DELETE FROM pastes WHERE paste_key = ANY($1)`, [rows.map((r) => r.paste_key)]);
      total += rows.length;
      await sleep(50); // pace the job; watch replica lag
    }
  }
  ```

  A plain `SELECT ... FOR UPDATE SKIP LOCKED` outside a transaction would not do this: the locks are released when the statement ends, before the blobs are deleted, so a second worker could pick the same rows. Committing a claim marker avoids holding a transaction open across blob store calls.

  Deleting the blob before the row means a crash between the two leaves a row pointing at a missing blob. That's harmless here, because the row is already expired and reads already return 404, and the next run deletes it.

- **Time-partitioned tables.** Partition `pastes` by expiry day (or by creation month for "never"). Reclaiming a whole day of expired pastes becomes `DROP PARTITION`: instant, no row-by-row deletes, no bloat. The cost is that the primary key lookup must hit the right partition. Either encode the partition in the key, or keep a small global index. This is the approach for very large tables.
- **A store with native TTL.** DynamoDB TTL and Cassandra TTL delete expired items in the background. Reads must still check `expires_at`, because native TTL deletion can lag by hours or days.

**Expiring blobs.** Blob stores have lifecycle rules: "delete objects under prefix `exp-7d/` older than 8 days" (5.14). Because the blob key starts with the expiry option, one rule per option deletes every blob shortly after its paste expires, without the cleanup job doing anything. Lifecycle rules are evaluated on object age, and object age matches paste age because the blob is written at creation, so the prefix-per-expiry layout lines up exactly. The cleanup job's explicit blob deletes then matter only for deletions and takedowns, and the lifecycle rules double as the orphan collector for every prefix except `keep/`. Orphans there need a periodic sweep that lists old objects with no matching row. Lifecycle rules work in whole days, so `exp-10m` and `exp-1h` blobs linger for about a day. Reads are already 404 by then, so only storage is lost.

**Deletion by the owner** is a soft delete (`deleted_at`), a cache invalidation in Redis, a CDN purge by surrogate key and a blob delete, done in that order of urgency. The row can be removed later by the cleanup job.

### Size limits

Without a size limit, one client can upload a 5 GB file, fill disks, run up storage and egress costs, and make pastes useful as free anonymous file hosting for malware. The limit is enforced in layers:

- **At the edge:** the load balancer or API gateway rejects request bodies over the inline limit with 413 before reading them fully (`client_max_body_size` in Nginx, or the gateway's body-size setting).
- **In the API:** it checks again after decoding, because the limit in characters and bytes can differ, and compressed request bodies can expand.
- **On presigned uploads:** the presigned URL or POST policy fixes a content-length range, so the blob store itself rejects anything over 10 MB.
- **Per account and IP:** creation rate limits (5.13), and optionally a daily byte quota, so one client can't create a million 10 MB pastes either.

## Evaluation

| Concern | What happens | Mitigation |
|---|---|---|
| Viral paste | Thousands of reads per second on one key | CDN serves it; request collapsing and origin shield keep origin fetches to a few; metadata cached in Redis |
| Metadata DB primary down | Creates fail; reads of cached pastes still work | Replicas serve reads; failover promotes a replica (6.7); the Redis cache and CDN absorb most read traffic during the switch |
| Blob store slow or unavailable | Creates fail; uncached reads fail | Blob stores are highly available by design; retries with backoff on writes; the CDN keeps serving cached content |
| Redis down | Every metadata lookup goes to the database | Size the database and replicas to absorb uncached reads; the CDN still absorbs most traffic |
| Cleanup job falls behind | Storage grows; no user-visible effect | Reads check expiry; alert on the age of the oldest unexpired-but-due row |
| Scraper enumerating keys | Many 404s from one client | Long random keys, rate limits on 404s per IP, CAPTCHA or blocks for repeated misses |
| Abuse (malware, leaked credentials) | Illegal or harmful content served from your domain | Separate user-content domain, scanning on upload, a takedown path that purges the CDN |

The single biggest risk is operational, not throughput: unbounded growth if expiry, size limits and orphan collection aren't designed. At the stated traffic, a few stateless API servers, one database primary with replicas, a Redis instance and a blob bucket behind a CDN are the whole system.

## Distinctive Component

**The content lifecycle**: the path a paste's bytes take from creation through caching to deletion, with expiry enforced at three layers that don't depend on each other being prompt:

1. **On read**, the metadata check makes expiry exact: a paste is 404 the second it expires.
2. **At the CDN**, cache lifetimes are capped at the time left before expiry, so edges drop the content on their own.
3. **In storage**, a batched cleanup over the expiry index (or dropped time partitions) reclaims rows, and blob lifecycle rules keyed by an expiry prefix reclaim bytes, while also sweeping orphans from failed writes.

TinyURL has expiry too, but its values are tiny and cheap to keep around. Here the bytes are 97% of the data and the cost, so the lifecycle is what the design is really about.

## With More Time

- **Abuse handling:** scan new pastes for leaked credentials (API key patterns) and malware, notify or auto-expire; a report-and-takedown workflow; CAPTCHAs for anonymous creation at high rates (9.4).
- **Analytics:** view counts logged asynchronously from CDN logs, not counted on the read path.
- **"Burn after reading":** a one-view paste, deleted atomically on first read (see the question below).
- **Deduplication** by content hash, if measurements show many identical pastes.
- **Storage tiers:** move "never expire" pastes that haven't been read in a year to an infrequent-access tier (5.14).
- **Multi-region reads:** the CDN already covers global reads; replicate metadata to a second region for disaster recovery (9.7).
- **Search over public pastes** with a separate index (5.15).

## Trade-offs

- **Blob store vs content in the database:** chose the blob store because content is 97% of the data, is never queried and is immutable; the cost is two writes per create with no transaction across them, handled by write ordering and garbage collection. Revisit (inline tiny pastes) if most pastes are under a few KB and blob latency on misses matters.
- **Random keys vs a counter:** chose random keys from a secure source because unlisted pastes rely on unguessable URLs; the cost is occasional collision retries and slightly longer URLs than a counter would give.
- **Expiry on read plus lazy cleanup vs prompt deletion:** chose to enforce expiry on read and reclaim in the background, because it makes correctness independent of the cleanup job's speed; the cost is storage held a few hours past expiry.
- **Index and batched deletes vs time partitions:** chose the expiry index and batches as the default because it's simple and works on any relational database; partitions by expiry day are better at very large scale but complicate key lookups.
- **CDN with short TTLs capped at expiry vs no CDN:** the CDN absorbs viral spikes cheaply; the cost is a purge path for deletions and takedowns.
- **No editing:** keeps content immutable, which makes caching trivially correct; the cost is that "edit" means a new URL.

## Gotchas

- **Storing large pastes in the database.** Content is about 40× the size of metadata, never queried, and immutable. In the database it bloats the buffer pool, every replica, every backup and every migration. Put content in a blob store and keep a pointer in the row.
- **Scanning the whole table to find expired pastes,** or deleting them all in one giant `DELETE`. Index `expires_at` (or partition by expiry day), delete in small batches, and enforce expiry on read so the cleanup job's speed doesn't matter for correctness.
- **No size limit.** One client can fill storage, run up egress and turn the service into free file hosting. Enforce a limit at the edge, again in the API, and in presigned upload policies, plus rate limits on creation.
- **Sequential keys for unlisted pastes,** which make every paste enumerable.
- **CDN cache lifetimes longer than the time left before expiry,** so expired pastes stay readable from edges.
- **Writing metadata before content,** so a failed blob write leaves a working URL pointing at nothing.
- **Serving raw pastes as HTML on the main domain,** inviting stored XSS against logged-in users.

## Interview Questions

**Q (High): Why not just store the paste content in a TEXT column next to the metadata?**

Answer: Because content dominates the data. At 10 KB average against about 250 bytes of metadata, it's roughly 97% of storage, about 90 TB raw over five years, and it's never queried, indexed or updated. In the database it crowds hot index pages out of the buffer pool, makes every replica and backup 40 times bigger, slows failover and migrations, and costs several times more per GB than object storage. It also can't be served by a CDN directly. Put the bytes in a blob store, compressed, and keep `blob_key`, size and hash in the row. Inlining very small pastes is a reasonable optimization once the main design is in place.

The trap: Storing large pastes in the database because "Postgres handles big text fields", without connecting the choice to replication, backups and cache efficiency.

**Q (High): How do you make pastes expire, and how do you clean them up?**

Answer: Two separate mechanisms. Correctness: every read checks `expires_at` in the metadata and returns 404 if it's passed, and CDN lifetimes are capped at the time remaining, so expiry is exact regardless of cleanup. Reclamation: a background job uses an index on `expires_at` to find due rows (a range scan over only those rows), deletes their blobs and rows in small batches with short transactions, and paces itself to keep replica lag down. At larger scale, partition the table by expiry day and drop whole partitions. Blob lifecycle rules on per-expiry prefixes (`exp-7d/` deleted after 8 days) reclaim bytes independently and also clean up orphans.

The trap: "A nightly `DELETE FROM pastes WHERE expires_at < now()` handles it." That is an unindexed scan and one giant transaction, and expired pastes stay readable until it runs.

**Q (High): What happens if someone uploads a 4 GB file as a paste?**

Answer: It should never reach the application. The load balancer or gateway rejects bodies over the inline limit with 413 before buffering them; the API rechecks after decoding; and presigned upload URLs carry a content-length range, so the blob store rejects anything over 10 MB itself. Creation is also rate-limited per IP and account, with an optional daily byte quota, so many maximum-size pastes can't be used for the same abuse. Without limits, one client can fill storage, run up egress costs and use the service as anonymous file hosting.

The trap: "Users won't paste anything huge." Or a check in the handler after the framework has already buffered the 4 GB body into memory.

**Q (High): How would you generate keys, and how is this different from TinyURL?**

Answer: Random keys from a cryptographically secure source, 8–10 base62 characters, with the primary key constraint catching collisions and a retry. The difference is density and secrecy. TinyURL's scrambled counter fills about 5% of a 7-character space, so a random guess finds a link 1 time in 20. That's tolerable for public links, but not for unlisted pastes whose only protection is the URL. With 9 billion pastes and 62^8 possible keys, about 1 key in 24,000 is taken. Collisions are rare enough to retry, and guessing is impractical, especially with rate limits on repeated 404s.

The trap: "Reuse TinyURL's key generator: the keys already look random." Scrambling hides order, not density, so a mostly-full key space exposes unlisted pastes to plain guessing.

**Q (Medium): A paste gets linked from a huge forum and receives 10,000 reads per second. Walk through what happens.**

Answer: Requests go to the CDN. The first requests at each edge miss; request collapsing sends one fetch per edge to an origin shield, which makes a single request to the raw-content origin. The origin checks metadata in Redis (expiry, deletion, visibility) and streams the compressed blob, setting `s-maxage` to the time left before expiry. From then on, every edge serves the paste from cache, and the origin sees a few requests per minute. The database sees nothing. If the paste is deleted or taken down, a purge by surrogate key removes it from all edges.

The trap: Letting the CDN cache past the paste's expiry time, so it stays readable long after it should have disappeared, or adding Redis caching of content to the origin as if the origin had to serve the spike.

**Q (Medium): The blob write succeeds but the metadata insert fails. What state is the system in, and what if it were the other way round?**

Answer: With blob first, the failure leaves an orphan blob: nothing references it and no user ever saw its URL, so the only cost is storage, which a lifecycle rule or garbage collector reclaims. With metadata first, the row exists and its URL might be returned or retried, but the blob is missing, so a link that looks valid errors on read. So write the blob first, the row second, and make the row the commit point. A best-effort delete of the blob on insert failure keeps orphans rare.

The trap: Writing metadata first, or claiming a two-phase commit across the database and blob store is needed when ordering plus garbage collection is enough.

**Q (Medium): How would you add "burn after reading": a paste that disappears after its first view?**

Answer: The first read must atomically claim the paste, so two simultaneous readers can't both see it. Use a conditional update (`UPDATE pastes SET deleted_at = now() WHERE paste_key = $1 AND deleted_at IS NULL RETURNING blob_key`). Only the request that gets a row back serves the content, then deletes the blob. These pastes must be marked `no-store` and bypass the CDN and Redis entirely, because any cache would serve a second copy. Link-preview bots in chat apps fetch URLs automatically and would "burn" the paste, so show a confirmation page and burn only on an explicit click (a POST).

The trap: Implementing it as read-then-delete, which lets two concurrent readers both get the content, or leaving CDN caching on for these pastes.

**Q (Medium): Should identical pastes share one stored blob?**

Answer: Content-addressed storage (blob key = SHA-256 of the content) would store identical pastes once. But deletion and expiry get harder: a blob can only be deleted when no paste references it, which needs reference counting or a mark-and-sweep, and the prefix-per-expiry lifecycle rules no longer work because one blob can belong to pastes with different expiries. Keep one blob per paste by default, store the hash anyway, and turn on deduplication only if measurements show many duplicates. Compression is the bigger, simpler saving.

The trap: Deduplicating by hash and then deleting the shared blob when the first of several pastes that use it expires.

**Q (Low): Why serve raw pastes from a different domain?**

Answer: Paste content is untrusted input. Served from the main domain, a paste containing HTML or script could be rendered by a browser (through content sniffing or a wrong content type) and run with access to the main site's cookies and session: a stored XSS attack. A separate, cookieless domain serving `text/plain; charset=utf-8` with `X-Content-Type-Options: nosniff` limits the blast radius. The main site renders syntax highlighting by inserting the text as text, not HTML.

The trap: Serving raw content as `text/html`, or from the same origin as authenticated pages.

**Q (Low): At 5 million pastes a day, do you need to shard the metadata database?**

Answer: Not at first. That's about 58 writes per second and about 450 GB of metadata a year, less with expiry removing old rows. One primary with read replicas handles it, especially with Redis and the CDN absorbing most reads. Sharding by `paste_key` (hash-based, since keys are random) is easy to add later because every query is a point lookup by key. The owner index would then need a separate table or scatter-gather. Partitioning by expiry day for cleanup is worth doing earlier than sharding.

The trap: Sharding by reflex without the numbers, or sharding by `created_at`, which sends all current writes to one shard.

## Mid vs Senior vs Staff

- **Mid-level:** separates metadata from content, puts content in a blob store, adds a CDN for reads, enforces a size limit and expires pastes with a background job. The design works and the numbers back up the choices.
- **Senior:** recognizes that unlisted pastes make keys a security decision and chooses random keys; separates expiry correctness (checked on read, CDN TTLs capped at expiry) from reclamation (batched deletes over an index, lifecycle rules); orders writes so failures leave only orphans; handles deletion with targeted purges; serves user content from a separate domain.
- **Staff:** talks about the system's economics and operations over years: what grows (blob storage, CDN egress), which levers control cost (compression, storage tiers, expiry defaults, deduplication only when measured), and abuse as a product risk (scanning, takedowns, rate limits on enumeration). Explains how the design would change with editing, accounts with private pastes, or a 100× traffic increase, and what to measure before each change.

## Self-Assessment

- [ ] Explain with numbers why paste content belongs in a blob store and metadata in a database.
- [ ] Justify random keys over a counter for a service with unlisted content, and estimate the collision rate.
- [ ] Set CDN cache headers that respect expiry, deletion and visibility, and explain each header.
- [ ] Design expiry as two mechanisms: exact on read, lazy reclamation in the background without table scans.
- [ ] Order the blob and metadata writes so failures leave only harmless orphans.
- [ ] List every layer where a size limit is enforced and why each is needed.

## Links

- **Reuses:** [5.7 CDN](../phase-05-building-blocks/07-cdn.md), [5.8 Unique ID generator](../phase-05-building-blocks/08-unique-id-generator.md), [5.14 Blob store](../phase-05-building-blocks/14-blob-store.md)
- **Next:** [11.3 Twitter](03-twitter.md)
