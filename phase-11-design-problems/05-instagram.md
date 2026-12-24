# 11.5 Instagram

## Quick Reference

| | |
|---|---|
| Core problem | A photo-sharing feed where media, not text, drives storage, bandwidth and latency |
| Upload pipeline | Client gets a presigned URL, uploads straight to the blob store, a storage event queues processing: validate, strip metadata, resize into variants, scan. The post becomes visible only when the media is ready |
| Variants | A fixed set of widths (e.g. 150, 320, 640, 1080 px) pre-generated in AVIF and WebP; a JPEG fallback for old clients is resized on demand; plus a tiny blur placeholder |
| Delivery | Immutable, content-addressed URLs on a CDN with year-long cache lifetimes; the API picks the variant for the device's width; private accounts use signed URLs |
| Feed | The hybrid fan-out from 11.3 and the ranking pipeline from 11.4, with media URLs chosen at hydration and the next images prefetched |
| Biggest traps | Serving original-size images; processing images inside the upload request; copying the Twitter design without discussing media |

## What's Being Tested

Instagram's feed is structurally the same as Twitter's: users follow users, posts fan out, timelines are precomputed and ranked. If the answer is "Twitter, but with photos", the interviewer will push on the part that's different, which is everything to do with the photos themselves:

- **The upload path.** Photos are megabytes, not bytes. Do they go through the app servers? What happens to them between "the user tapped Share" and "the photo is in followers' feeds"? Is resizing done while the user waits?
- **The delivery path.** A feed scroll loads dozens of images. Serving the original 3 MB file to a phone that displays it 400 pixels wide wastes bandwidth, battery and time. Variants, formats, CDNs and cache headers are the substance here.
- **Cost.** Media storage and egress are by far the largest costs of a photo product. A good answer sizes them and names the levers.

The feed itself should be covered by reusing the designs from 11.3 and 11.4 in a few minutes, so time is left for media. Spending 30 minutes on fan-out and 5 on photos is the most common way to do poorly on this problem.

## Try It First

Attempt this in 45 minutes before reading on: design Instagram's core. Users upload photos with captions, follow other users, and scroll a feed of photos from people they follow. Most users are on phones with varied screen sizes and network quality. Focus on the parts that differ from a text-based feed.

## Requirements

### Functional

- Upload a photo (or up to 10 in a carousel) with a caption, and publish it as a post.
- Follow and unfollow users; accounts can be public or private.
- A home feed of posts from followed accounts, ranked, with infinite scroll.
- View a profile grid of a user's posts.
- Like and comment on posts, with counts.

### Non-functional

- 500 million daily active users; 100 million new photos per day.
- Feed images should appear fast on mobile networks: first image visible within about 1 second of opening the app on a typical 4G connection.
- Upload: publishing should feel instant to the poster; followers should see the post within a minute.
- Photos are durable: never lose an acknowledged upload.
- Privacy: photos from private accounts must not be viewable by non-followers, even with the URL.
- High availability for viewing; eventual consistency for feeds and counts.

### Out of scope

- Video, Reels and Stories (video is covered by 11.9; Stories are mentioned under With More Time).
- Direct messages, search and explore ranking in depth.
- Filters and editing (done on the device before upload).

## Estimation

**Uploads.**

- 100M photos/day ÷ 86,400 ≈ 1,160/s on average, about 3,500/s at peak.
- Phone photos are 3–12 MB as captured. The app resizes to at most 1,080 px wide (or a bit larger for high-resolution displays) and recompresses before upload, which brings the average to about 1.5 MB. Client-side resizing alone cuts upload bandwidth and storage by more than half.

**Storage per day.**

| What | Per photo | Per day | Per year |
|---|---|---|---|
| Uploaded master (≈1,080 px, high quality) | ≈1.5 MB | 150 TB | ≈55 PB |
| Variants: 4 widths × 2 formats | ≈400 KB total | 40 TB | ≈15 PB |
| Blur placeholder (in metadata) | ≈30 bytes | – | – |
| Post and media metadata | ≈1 KB | 100 GB | ≈36 TB |

Before replication, media is about 70 PB a year. That's why storage tiering matters: the master is needed only for reprocessing (new formats, new sizes, moderation reviews), so after a few weeks it moves to an infrequent-access or archive tier at a fraction of the price. The variants are what's actually served. They stay in standard storage while they're popular and can tier down later too.

**Reads and bandwidth.** The number that decides the delivery design:

- 500M DAU × ≈100 image views a day (feed, profiles, thumbnails) = 50 billion image loads/day ≈ 580,000/s average, around 1.5 million/s at peak.
- With the right variant (average ≈100 KB for a feed-sized WebP), that's 580,000 × 100 KB ≈ 58 GB/s ≈ 460 Gbps on average.
- Serving the 1.5 MB master instead would be about 7 Tbps on average: 15 times the bandwidth, 15 times the egress bill, and images that take seconds each on a mobile connection.

No origin serves 460 Gbps, so delivery is a CDN problem. The origin's job is to serve the CDN's misses: with a 95% hit ratio, about 30,000 requests per second reach the origin on average and about 75,000 at peak, which is manageable with an origin shield in front.

**Metadata traffic.** Feed loads: 500M × 7 sessions × 2 pages ≈ 7 billion/day ≈ 80,000/s; each page hydrates about 10 posts. That's similar in shape to Twitter (11.3) and handled the same way.

## Storage Schema

**Media** (sharded by `media_id`):

| Column | Notes |
|---|---|
| `media_id` | Snowflake-style, time-ordered |
| `owner_id` | |
| `status` | `initiated` → `uploaded` → `processing` → `ready`, or `failed` / `rejected` / `expired` |
| `master_key` | blob key of the uploaded master, in the uploads bucket |
| `width`, `height`, `mime_type`, `bytes`, `sha256` | from validation |
| `variants` | JSON: `[{ "w": 640, "fmt": "webp", "key": "m/7c/3f9a...-640.webp", "bytes": 61234 }, ...]` |
| `placeholder` | blurhash or a tiny base64 preview (≈30 bytes) |
| `moderation` | `pending` / `clear` / `blocked`, with labels |
| `created_at`, `processed_at` | |

**Posts** (sharded by `post_id`), with a per-author index sharded by `author_id` for profile grids, as in 11.3:

| Column | Notes |
|---|---|
| `post_id`, `author_id` | |
| `media_ids` | ordered list (carousels) |
| `caption`, `location_id` | |
| `status` | `pending_media` → `published`, or `failed` / `deleted` |
| `visibility` | from the author's account at publish time |
| `created_at`, `published_at` | |

**Follow graph**, **likes**, **comments** and **counters**: as in 11.3, with follow requests added for private accounts (`pending` → `accepted`).

**Blob store layout:**

- `uploads/` bucket: masters, written by clients through presigned URLs. Lifecycle rule: move to an infrequent-access tier after 30 days; delete incomplete multipart uploads after a day.
- `media/` bucket: variants, written only by processing workers, read only by the CDN (through an origin access identity, so it can't be read directly). Keys are content-addressed or include a hash, so a URL never changes meaning.

**Feed stores:** the candidate inbox and session snapshots from 11.4, or the precomputed timeline from 11.3 for a chronological feed.

## High-Level Design

```mermaid
graph LR
  C[Mobile client] -->|Step 1: create upload| API[Media API]
  API -->|presigned URL| C
  C -->|Step 2: PUT bytes| UP[(Uploads bucket)]
  UP -->|Step 3: object created event| Q[[Processing queue]]
  Q --> W[Image workers<br/>validate, strip EXIF,<br/>resize, encode, scan]
  W --> MB[(Media bucket:<br/>variants)]
  W --> MDB[(Media metadata)]
  W -->|media.ready| K[[Kafka]]
  C -->|Step 4: create post| PS[Post service]
  PS --> PDB[(Posts)]
  K --> PS
  PS -->|post.published| FO[Fan-out workers] --> IN[(Feed inboxes)]
  C -->|feed| FD[Feed service] --> IN
  FD --> HYD[Hydration: posts,<br/>users, media URLs]
  C -->|Step 5: GET image| CDN[CDN edge] --> SH[Origin shield] --> MB
```

The two halves are deliberately separate:

- **Media plane:** bytes move between clients, the blob store and the CDN. App servers never touch image bytes on upload or on view.
- **Metadata plane:** posts, the follow graph, feeds and counts, exactly as in 11.3 and 11.4. Hydration attaches the right media URLs to each post.

## API Design

```
POST /v1/media/uploads
  body: { "mime_type": "image/jpeg", "bytes": 1534221, "sha256": "9f2c...", "width": 1080, "height": 1350 }
  201: { "media_id": "1851...", "upload_url": "<presigned PUT, 15 min, exact length and type>",
         "headers": { "Content-Type": "image/jpeg", "x-amz-checksum-sha256": "..." } }

PUT <upload_url>                      // client -> blob store directly; app servers not involved

GET /v1/media/{media_id}              // status for the uploader: uploaded | processing | ready | failed

POST /v1/posts
  headers: Idempotency-Key: <uuid>
  body: { "media_ids": ["1851..."], "caption": "Sunday hike", "location_id": "..." }
  201: { "post_id": "...", "status": "pending_media" | "published" }

GET /v1/feed?cursor=...&limit=10&viewport_w=390&dpr=3
  200: { "items": [ { "post_id": "...", "author": {...}, "caption": "...",
           "media": [ { "media_id": "...", "w": 1080, "h": 1350, "placeholder": "LEHV6nWB2y...",
                        "url": "https://cdn.example/m/7c/3f9a...-1080.webp",
                        "srcset": { "640": "...-640.webp", "1080": "...-1080.webp" } } ],
           "counts": {...}, "viewer": {...} } ],
         "cursor": "..." }

GET /v1/users/{id}/posts?cursor=...   // profile grid: thumbnails only
PUT /v1/posts/{id}/likes/me
POST /v1/posts/{id}/comments
```

- The client sends the hash and size when creating the upload. The presigned URL is bound to that exact length, content type and checksum, so the blob store rejects anything else.
- The feed request includes the **viewport width and pixel density**, so hydration can choose the variant. The `srcset` lets the client switch, for example to a larger variant when the user taps to zoom.
- The **placeholder** is inline in the JSON so the client can paint a blurred preview instantly, before the image request even starts.

## Detailed Design

### The photo upload pipeline

The pipeline has one rule: the user's request never waits for image processing, and app servers never carry image bytes.

```mermaid
sequenceDiagram
  participant C as Client
  participant A as Media API
  participant B as Blob store (uploads)
  participant Q as Queue
  participant W as Image worker
  participant P as Post service
  C->>A: POST /media/uploads (size, type, sha256)
  A->>A: auth, quota, create media row (initiated)
  A-->>C: media_id + presigned PUT URL
  Note over C: starts uploading while the user writes the caption
  C->>B: PUT bytes (direct)
  B->>Q: ObjectCreated(media_id)
  C->>P: POST /posts (media_ids, caption)
  P-->>C: 201 post_id, status pending_media
  Q->>W: process(media_id)
  W->>B: read master
  W->>W: validate, strip EXIF, orient, resize, encode, placeholder
  W->>W: moderation scan
  W->>W: write variants, mark media ready
  W->>P: media.ready event
  P->>P: all media ready? publish, start fan-out
```

**1. Create the upload.** The media API authenticates the user, checks quotas and declared size (rejecting, say, anything over 30 MB), creates a `media` row in `initiated` state and returns a presigned PUT URL that expires in 15 minutes (5.14, 10.7). A photo is small enough for a single PUT; a slow network gets automatic retries of that one request. Carousels create one upload per photo, in parallel.

**2. Upload early.** The app starts the upload as soon as the user picks the photo, while they're choosing a filter and typing a caption. By the time they tap Share, the bytes are usually already in the blob store. Publishing feels instant because the slow part happened in the background. If the user abandons the post, a lifecycle rule deletes the orphaned upload.

**3. The storage event triggers processing.** The blob store emits an "object created" event to a queue. The worker, not the client, marks the media `uploaded`. Trusting the client to say "I've finished uploading" is unreliable: a client can crash after uploading or lie about it.

**4. Processing**, in an image worker pool that autoscales on queue depth:

1. **Validate:** decode the image with a hardened library (a sandboxed process, since image decoders are a classic attack surface). Check that it's really an image of the declared type, that its dimensions are within limits (to reject "decompression bombs", small files that decode into enormous bitmaps), and that the hash matches.
2. **Normalize:** apply the EXIF orientation to the pixels, convert to a standard color profile (sRGB) and **strip metadata**, especially GPS coordinates, which would otherwise reveal where the photo was taken, often someone's home.
3. **Resize into variants:** each target width with a high-quality downscaling filter, never upscaling beyond the master.
4. **Encode** each variant in AVIF and WebP, with quality tuned per format. JPEG for the few clients that support neither comes from the on-demand resizer (below), so it isn't stored for every photo.
5. **Placeholder:** compute a blurhash or tiny preview for the metadata.
6. **Scan:** perceptual-hash matching against known illegal content databases and classifiers for policy violations. A blocked result sets the media to `rejected` and stops publishing.
7. **Write** variants to the media bucket under content-hashed keys, then update the media row to `ready` with the variant list (one conditional update, `WHERE status = 'processing'`), then emit `media.ready`.

**5. Publish.** The post was created in `pending_media` state. When the post service sees every media item of a post become `ready`, it flips the post to `published` and emits `post.published`, which starts fan-out. If any item is rejected or fails permanently, the post moves to `failed` and the user is notified.

Because uploads start early, the media often becomes `ready` *before* the user taps Share, so `media.ready` can arrive when no post references the media yet. Both orders must work. On `POST /posts`, the post service reads the media rows, and if all are already `ready` it publishes at once (the `201` then says `published`). On `media.ready`, it looks up posts by media ID (a small `media_id → post_id` index written when the post is created) and publishes any whose media are now all ready. Publishing is a conditional update from `pending_media` to `published`, so when both paths fire, only one wins.

Processing is **idempotent by `media_id`**. The queue delivers at least once, so a second worker may process the same media. Variant keys are deterministic for the same input, so a re-run overwrites identical objects, and the conditional status update means only one run moves the media to `ready`.

```typescript
const WIDTHS = [150, 320, 640, 1080] as const;
const FORMATS = ["avif", "webp"] as const; // JPEG fallback is resized on demand, not stored

export async function processMedia(mediaId: string): Promise<void> {
  const media = await mediaDb.get(mediaId);
  if (media.status === "ready" || media.status === "rejected") return; // duplicate delivery

  // The storage event proves the bytes arrived, so a row still in `initiated` may move on too.
  await mediaDb.transition(mediaId, ["initiated", "uploaded", "processing"], "processing");
  const master = await uploads.get(media.masterKey);

  const img = await sandboxedDecode(master, { maxPixels: 50_000_000 }); // rejects decompression bombs
  if (sha256(master) !== media.sha256) return fail(mediaId, "checksum mismatch");

  const normalized = img.autoOrient().toSRGB().stripMetadata(); // GPS and camera data removed
  const contentTag = sha256(normalized.pixels()).slice(0, 16);   // same input -> same keys

  const variants = [];
  for (const w of WIDTHS.filter((w) => w <= normalized.width)) {
    const resized = normalized.resize({ width: w, filter: "lanczos3" });
    for (const fmt of FORMATS) {
      const bytes = await resized.encode(fmt, qualityFor(fmt, w));
      const key = `m/${mediaId.slice(-2)}/${mediaId}-${contentTag}-${w}.${fmt}`;
      await mediaBucket.put(key, bytes, {
        contentType: `image/${fmt}`,
        cacheControl: "public, max-age=31536000, immutable",
      });
      variants.push({ w, fmt, key, bytes: bytes.length });
    }
  }

  const verdict = await moderation.scan(normalized);
  if (verdict.blocked) return reject(mediaId, verdict.labels);

  const updated = await mediaDb.conditionalUpdate(mediaId, { status: "processing" }, {
    status: "ready", variants, placeholder: blurhash(normalized), processedAt: new Date(),
  });
  if (updated) await events.publish("media.ready", { mediaId, ownerId: media.ownerId });
}
```

**Why not process in the upload request?** Resizing one photo into 4 widths × 2 formats, encoding AVIF (which is slow) and running classifiers takes from several hundred milliseconds to a few seconds of CPU per photo, more for carousels. Doing it synchronously:

- makes the user wait, on a mobile connection, for CPU work they don't care about;
- ties up app server threads or event loops on CPU-bound work (2.7), so request capacity collapses at peak;
- turns a burst of uploads directly into a burst of CPU on the request tier, with no queue to absorb it;
- loses work when a request times out or the client disconnects, so retries redo everything;
- couples processing changes (a new format, a new classifier) to the API's deploys.

With a queue, processing scales separately, absorbs bursts, retries failures, and can be re-run for every existing photo when a new variant or format is added.

### Image variants and choosing one

A feed image on a phone is displayed at the screen's width in device pixels: about 390 points × 3 pixel density ≈ 1,170 pixels on a high-end phone, but only 360 × 2 = 720 on a cheaper one, and the profile grid shows thumbnails a third of that. Fixed variants cover these cases:

| Variant | Used for | Typical WebP size |
|---|---|---|
| 150 px | small thumbnails, notifications | ≈8 KB |
| 320 px | profile grid | ≈25 KB |
| 640 px | feed on lower-density screens, previews | ≈60 KB |
| 1080 px | feed on high-density screens, full view | ≈150 KB |

Hydration picks the smallest variant at least as wide as `viewport_w × dpr` and returns its URL plus a `srcset` for the others. **Format** is chosen by client capability: AVIF where supported (smallest), WebP otherwise, and for the rest a JPEG from the on-demand resizer, cached at the CDN like any variant. A native app knows what it supports and asks for it. For web clients, the CDN can choose using the `Accept` header, with the response varying on a normalized form of it so the cache key doesn't explode.

**Pre-generated variants vs resizing on demand at the edge.** An alternative is an image service that resizes on request (`/img/{id}?w=640&fmt=webp`) and caches the result at the CDN:

| | Pre-generated fixed variants | On-demand resizing |
|---|---|---|
| Work at upload | All variants, even ones never requested | None beyond validation |
| First view | Instant from storage | A resize on the first miss per edge or shield |
| Flexibility | New sizes need a backfill job | Any size, immediately |
| Risk | Storage for unused variants | Arbitrary sizes can blow up cache key space and CPU, so the allowed sizes must be restricted |

At Instagram's scale, the feed variants are requested for almost every photo, so pre-generating them is cheaper and more predictable. On-demand resizing is a good fit for rarely used sizes and for adding a format without a backfill. Many systems use both: pre-generate the hot sizes and resize the rest on demand from a restricted list.

### Image storage and CDN delivery

**Immutable URLs.** A variant's URL includes the media ID and a content hash. The bytes behind a URL never change, so it can be cached forever: `Cache-Control: public, max-age=31536000, immutable`. If a photo is reprocessed (a better encoder, a new crop), it gets new keys and the metadata points to the new URLs. Nothing needs purging, and clients holding old URLs still get a valid image.

**The CDN does the serving.** At 1.5 million image requests per second at peak, the design target is that almost no image request reaches the origin:

- **Edges** near users serve the popular images. A new post from a big account is requested millions of times within minutes and is served from edge caches after the first few misses (request collapsing turns concurrent misses into one origin fetch, 5.7).
- **An origin shield** (a regional mid-tier cache) sits between the edges and the bucket, so a miss at 200 edges becomes one request to the origin, not 200.
- **The long tail** of old photos has low hit ratios: a photo from three years ago, opened once by someone browsing a profile, misses every cache. Those misses go to storage, which is why the origin path must still be fast and why old variants shouldn't be tiered into archive storage with slow retrieval.

**Prefetching.** The client's feed experience depends more on loading the next images early than on any server-side speed-up. The feed response contains URLs for the next page; the client starts fetching the next few images while the user looks at the current one, shows the blur placeholder until each loads, and limits prefetching on metered or slow connections.

**Private accounts.** Unguessable keys aren't enough: URLs leak (screenshots of developer tools, copied links, a follower sharing a URL). Media for private accounts is served through **signed CDN URLs**: hydration checks that the viewer is allowed to see the post, then issues URLs with a short expiry (a few hours) and a signature the CDN verifies. The cached object is still shared at the edge, since the signature is checked and stripped from the cache key. Someone who isn't a follower can't produce a valid signature, and a leaked URL stops working when it expires. Public accounts can use plain URLs.

**Switching an account to private** is the edge case. Its media was served from plain, immutable URLs cached for a year, so those URLs would keep working in caches and in anyone's hands. Making the account private therefore re-keys its media: a background job copies the variants under a signed-only path prefix with new keys, updates the media rows and purges the old public URLs from the CDN. Until the job finishes, hydration already issues only signed URLs, so no new viewer gets a plain one.

**Deletion.** Deleting a post marks it deleted (feeds and hydration drop it immediately) and queues deletion of the blobs. Public URLs may stay in edge caches until evicted or purged, so for deletions that matter (a user removing something they regret, legal takedowns), issue a CDN purge for those keys. For private media, short-lived signed URLs bound the exposure even without a purge.

### Reusing the feed design

The feed is the hybrid fan-out from 11.3 feeding the ranking pipeline from 11.4. Say so explicitly and spend the time on what changes because of media:

- **Fan-out starts at publish, not at post creation.** A post in `pending_media` doesn't enter anyone's inbox; `post.published` triggers fan-out. Otherwise followers would see a post with a broken image.
- **The poster sees their post immediately** from local state (the app already has the image), even before processing finishes. That's read-your-writes for the author, done on the client.
- **Hydration adds media:** for each post, the media rows (cached) give variants, dimensions and placeholders, and hydration picks URLs for the requesting device. Dimensions let the client lay out the feed before images load, so the page doesn't jump.
- **Ranking features** include media signals: image quality scores and content labels from processing.
- **Celebrities:** a post from an account with 300 million followers is pulled at read time, not fanned out. Its images are the hottest objects on the CDN, served from every edge.
- **Profile grids** read the per-author post index and return 320 px thumbnails.

### Storage cost (if asked)

Media is about 70 PB a year, before replication, and it never stops growing. The levers, in order of impact:

1. **Resize on the device** before upload. Uploading a 12 MB camera original to store a 1,080 px photo wastes bandwidth and storage on both sides.
2. **Modern formats:** AVIF and WebP are typically 25–50% smaller than JPEG at similar quality, saving storage and, more importantly, egress.
3. **Tier the masters:** masters are read only for reprocessing, so after 30 days they move to an infrequent-access tier, and possibly to archive after a year.
4. **Generate only needed variants:** skip widths larger than the master, and resize rarely used sizes on demand.
5. **Erasure coding over replication** for cold data, which the blob store handles (5.14).
6. **Deduplicate exact re-uploads** by content hash (reposts of the same file), if measurement shows enough duplicates.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Upload burst (New Year's Eve) | Processing queue grows | Queue absorbs it; workers autoscale on queue depth; posts publish a little later, uploads still succeed |
| Processing worker crash mid-photo | Partial variants written | Idempotent processing; the message is redelivered and the run completes |
| Malicious image file | Decoder exploit or decompression bomb | Sandboxed decoding, pixel limits, validation before anything else |
| Celebrity post | Millions of image loads in minutes | CDN edges and shield; request collapsing; immutable URLs mean no revalidation |
| CDN outage in a region | Images fail to load | Multi-CDN with DNS or client-side failover; origin capacity for a share of traffic |
| Blob store latency | Cold long-tail images load slowly | Origin shield; keep served variants in a standard tier |
| Moderation backlog | Posts stuck in `pending_media` | Separate, prioritized moderation capacity; risk-based publishing (trusted accounts first) |

The read path's critical dependencies are the feed service, caches and the CDN. Processing can fall behind without affecting anyone's ability to scroll.

## Distinctive Component

**The media pipeline**, end to end: client-side resizing; a presigned direct upload that starts before the user taps Share; storage events into a queue; sandboxed, idempotent processing into content-addressed variants in modern formats with metadata stripped; a post state machine that publishes only when every image is ready; and immutable, device-appropriate URLs served from a CDN with signed URLs for private accounts. The feed is borrowed from 11.3 and 11.4. This pipeline is what Instagram adds.

## With More Time

- **Stories:** 24-hour posts, shown in a separate tray. Stored with a TTL, fan-out to close followers' tray inboxes, viewer lists recorded.
- **Video and Reels:** chunked upload, transcoding into bitrate ladders, adaptive streaming (11.9).
- **Explore:** recommendations from outside the follow graph, using image embeddings (5.19).
- **Upload resumability** for slow networks: multipart uploads for large carousels (10.7).
- **Multi-region:** media served globally from the CDN; metadata replicated, with users homed in a region (9.7).
- **Accessibility:** automatic alt text generated during processing.

## Trade-offs

- **Asynchronous processing vs processing in the request:** chose asynchronous so uploads stay fast and processing scales and retries on its own. The cost is a post state machine and a delay of seconds before followers see the post, hidden from the poster by showing their local copy.
- **Pre-generated variants vs on-demand resizing:** pre-generate the sizes almost every photo needs; resize rare sizes on demand from a restricted list. The cost is storing variants that a few photos never use.
- **Immutable content-hashed URLs vs stable URLs with purges:** immutable URLs make caching trivial and safe. The cost is updating metadata to point to new URLs when reprocessing.
- **Signed URLs for private media vs plain unguessable URLs:** signed URLs make privacy hold even when URLs leak. The cost is a signing step at hydration and a CDN that verifies signatures.
- **Keeping masters vs only variants:** keeping masters allows reprocessing into future formats and sizes. The cost is storage, controlled by tiering masters to cold storage.

## Gotchas

- **Serving original-size images.** A 1.5 MB master on a 390-point-wide phone screen wastes 10–15× the bandwidth, makes feeds slow on mobile networks and multiplies egress costs. Serve the variant that matches the device's width and density, in a modern format.
- **Processing images inside the upload request.** Resizing, encoding and scanning take CPU-seconds; doing them synchronously makes users wait, ties up request threads and can't absorb bursts. Upload to storage, queue the work and publish when ready.
- **Copying the Twitter design without discussing media.** The feed can reuse 11.3 and 11.4 in a few minutes; the interview is about the upload pipeline, variants, CDN delivery and storage cost.
- **Streaming uploads through app servers** instead of presigned direct uploads.
- **Fanning out a post before its images are processed,** so followers see broken images.
- **Leaving EXIF GPS data in published photos.**
- **Relying on unguessable URLs for private accounts,** when URLs leak.
- **Mutable image URLs,** which need purges on every change and can't be cached forever.

## Interview Questions

**Q (High): Why not just serve the uploaded photo to everyone?**

Answer: Because it's far bigger than any screen needs. Even after client-side resizing, the master is about 1.5 MB; a feed image on a phone needs about 640–1,080 pixels in WebP or AVIF, around 60–150 KB. Serving masters would multiply bandwidth by 10–15×, from roughly 460 Gbps to 7 Tbps on average, make every scroll slow on mobile, drain battery and multiply CDN costs. Generate a fixed set of variants in modern formats and pick one at hydration from the device's viewport width and pixel density, with a JPEG fallback for old clients.

The trap: "Store the upload and let the phone scale it to fit the screen." Every scroll then downloads 10–15× the bytes it displays.

**Q (High): Why not resize the photo while handling the upload request?**

Answer: Resizing into several widths and formats, encoding AVIF and running moderation takes CPU-seconds per photo. In the request, the user waits on a mobile connection; request threads are tied up with CPU-bound work, so capacity collapses during peaks; there's no queue to absorb bursts; and a timeout or disconnect loses the work. Instead, the client uploads straight to the blob store, a storage event enqueues processing, workers scale on queue depth and retry idempotently, and the post is published when its media is ready.

The trap: "The upload handler resizes the photo and returns when the variants are saved, since it's only a resize." That's CPU-seconds per photo on the request tier, with no queue to absorb a burst.

**Q (High): Walk through what happens from tapping Share to followers seeing the photo.**

Answer: When the user picks the photo, the app resizes it, asks the media API for an upload (getting a media ID and a presigned PUT URL bound to the size and checksum) and starts uploading straight to the blob store while the user writes a caption. On Share, the app creates the post referencing the media ID; the post starts as `pending_media`. The storage event queues processing: validate in a sandbox, apply orientation, strip EXIF, resize into variants, encode, compute a placeholder, scan, write variants and mark the media `ready`. The post service sees all media ready, publishes the post and fan-out workers push it into followers' inboxes. The poster sees it immediately from local state; followers see it within seconds to a minute.

The trap: Sending the image bytes through the app servers, or fanning out the post before the images exist.

**Q (High): Instagram's feed is basically Twitter's. What do you actually need to design differently?**

Answer: The feed mechanics carry over: hybrid fan-out, ranked candidates and session snapshots. What's different is media. Uploads must bypass app servers and be processed asynchronously. A post's lifecycle needs a state machine so it isn't visible before its images are ready. Delivery needs variants per device, modern formats, immutable URLs on a CDN, prefetching and placeholders. Privacy needs signed URLs. Storage cost is dominated by media and needs tiering. I'd spend five minutes on the feed by reference and the rest on these.

The trap: "It's Twitter with a photo URL on each post", followed by thirty minutes on fan-out and nothing on uploads, variants or CDN delivery.

**Q (Medium): The user taps Share before processing finishes. What state is the post in, and what do followers see?**

Answer: The post exists in `pending_media`. It isn't in anyone's inbox, so followers see nothing yet. The poster's app shows it immediately from the local image. When every media item reaches `ready`, the post service flips the post to `published` (a conditional update, so it happens exactly once) and emits the event that starts fan-out. If processing fails or moderation rejects an image, the post moves to `failed` and the poster is notified. Explicit states prevent "uploaded" from being confused with "ready to show".

The trap: Fanning out at post creation, so followers see placeholders that never load.

**Q (Medium): Would you pre-generate variants or resize on demand at the CDN?**

Answer: Pre-generate the sizes nearly every photo needs, because feed and grid sizes are requested for almost every photo and pre-generation makes the first view as fast as later ones. On-demand resizing suits rare sizes and lets new formats roll out without a backfill, but it must use a restricted list of sizes, or arbitrary parameters blow up the CDN's cache key space and let anyone trigger expensive resizes. A common answer is both: pre-generate the hot four and resize the rest on demand.

The trap: Allowing arbitrary `?w=` parameters on an on-demand resizer, which is both a cache disaster and a cheap way to attack it.

**Q (Medium): How do you keep a private account's photos private when they're served from a CDN?**

Answer: Authorization happens at hydration: the feed or profile API checks that the viewer follows the account, then returns signed CDN URLs with a short expiry. The CDN verifies the signature and expiry before serving and excludes the signature from the cache key, so the object is still cached once per edge. A non-follower can't produce a valid URL, and a leaked one stops working when it expires. When a public account becomes private, its old plain URLs are immutable and cached for a year, so the media is re-keyed under a signed-only prefix and the old URLs are purged. When a follower is removed, they can't get new signed URLs, and the ones they hold expire within hours.

The trap: "The URLs are random, so only followers will ever see them." URLs leak through sharing and logs and never expire, and that includes public URLs issued before the account went private.

**Q (Medium): A user with 300 million followers posts a photo. What happens to the system?**

Answer: Fan-out is skipped: their posts are pulled into followers' feeds at read time, as with celebrities in 11.3. The post's metadata becomes a hot key in the post and media caches, replicated across nodes and cached in-process on feed servers. The images are requested millions of times within minutes; the CDN serves them from edges after the first miss at each, with request collapsing and an origin shield keeping origin traffic to a few requests. Immutable URLs mean no revalidation traffic. Like and comment counters are sharded counters.

The trap: Worrying about fan-out and forgetting the image egress spike, which the CDN, not the origin, has to absorb.

**Q (Medium): Media storage grows by tens of petabytes a year. How do you control the cost?**

Answer: Resize on the device so uploads aren't camera originals; store variants in AVIF and WebP, which are much smaller than JPEG; move masters to an infrequent-access tier after a month and to archive later, since they're read only for reprocessing; skip variants larger than the master and resize rare sizes on demand; let the blob store use erasure coding for cold data; and deduplicate identical uploads by hash if measurements justify it. Track storage and egress per photo as a metric.

The trap: Treating storage as unlimited, or tiering the served variants into archive storage so old photos become slow to load.

**Q (Low): Why strip EXIF metadata during processing?**

Answer: Phone photos embed metadata, including GPS coordinates, camera model and timestamps. Publishing it would reveal where photos were taken, often the user's home. Processing applies the EXIF orientation to the pixels (so the image still displays the right way up), converts the color profile, and removes the metadata from every variant served. The master is stored privately and never served.

The trap: Forgetting orientation when stripping EXIF, so photos appear sideways, or serving the master with GPS data intact.

**Q (Low): The client retries creating a post after a timeout. How do you avoid a duplicate post?**

Answer: The client sends an `Idempotency-Key` with `POST /posts`. The post service stores the key with the result, and a retry with the same key returns the original post instead of creating another (7.6). Media uploads are naturally idempotent too: the media ID comes from the server, and re-uploading the same bytes to the same presigned key overwrites identical content.

The trap: Relying on the client not to retry, or deduplicating by caption and time.

## Mid vs Senior vs Staff

- **Mid-level:** presigned uploads to a blob store, asynchronous resizing, a CDN for images, and the feed by reference to Twitter. The parts are right but the details are thin (which variants, when a post becomes visible).
- **Senior:** sizes bandwidth to justify variants and the CDN; designs the post and media state machines; makes processing idempotent and sandboxed; chooses variants from device width and density with modern formats; uses immutable URLs and signed URLs for private accounts; starts uploads early so publishing feels instant.
- **Staff:** treats media cost as a first-class constraint and quantifies the levers (client resizing, formats, tiering, dedup); weighs pre-generated against on-demand variants as an operational choice; plans for reprocessing the whole library when a new format arrives; considers moderation latency and safety as part of the publish path; designs multi-CDN failover and the long-tail origin path.

## Self-Assessment

- [ ] Compute image bandwidth with variants vs originals and explain the difference in user experience and cost.
- [ ] Draw the upload pipeline from presigned URL to fan-out, with the media and post state machines.
- [ ] List the processing steps and why each exists (validation, orientation, EXIF stripping, variants, placeholder, scanning).
- [ ] Explain immutable URLs, the CDN's role, origin shields and prefetching.
- [ ] Design private media delivery with signed URLs.
- [ ] Explain what Instagram reuses from Twitter and the newsfeed design and what it adds.

## Links

- **Reuses:** [5.7 CDN](../phase-05-building-blocks/07-cdn.md), [5.14 Blob store](../phase-05-building-blocks/14-blob-store.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md), [10.4 Fan-out on write vs read](../phase-10-scaling-patterns/04-fan-out-on-write-vs-read.md), [10.7 Large file uploads](../phase-10-scaling-patterns/07-large-file-uploads.md)
- **Next:** [11.6 WhatsApp](06-whatsapp.md)
