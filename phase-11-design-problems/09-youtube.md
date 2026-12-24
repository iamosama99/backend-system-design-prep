# 11.9 YouTube

## Quick Reference

| | |
|---|---|
| Core problem | Accept huge video uploads, turn each into many streamable versions, and serve exabytes a day to every kind of device and network |
| Upload | Resumable, chunked upload straight to a blob store (8–16 MB chunks, resume from the last acknowledged byte); the API only creates the session and the metadata |
| Transcoding | An asynchronous job DAG: probe → split into segments → transcode every (segment, rendition) pair in parallel → assemble and package into HLS/DASH → thumbnails, captions, checks → publish. Low resolutions publish first |
| Streaming | Adaptive bitrate: a manifest lists renditions; the player fetches 2–6 second segments and switches quality based on throughput and buffer. Everything is served from CDN and ISP-embedded caches, never the origin |
| View counts | Playback events → Kafka → a stream job that validates, deduplicates and aggregates per video per minute → one batched increment per video per minute, with the displayed count cached and slightly behind |
| Biggest traps | Transcoding inside the upload request; streaming from the origin instead of the CDN; view counts as one row updated by everyone |

## What's Being Tested

YouTube puts two hard problems in one design: **a heavy write-side processing pipeline** and **an enormous read-side delivery problem**. The interviewer wants to see that you treat them as separate systems with different shapes:

- **Upload and processing** are about reliability and throughput: multi-gigabyte files over unreliable connections, then hours of CPU per video, done asynchronously, in parallel, with retries and checkpoints (10.7, 10.8). A candidate who transcodes inside the upload request hasn't understood the sizes involved.
- **Delivery** is about bandwidth. At a billion hours watched a day, the numbers are so large that the only viable answer is caching at the edge of the network, with formats designed to be cached (immutable segments) and players designed to adapt to each viewer's network.
- **Counting** is a small but classic sub-problem: the most-watched videos get tens of thousands of views per second, and the number shown must be validated against fraud.

Metadata, search, comments and recommendations exist too, but they're standard and should get little time.

## Try It First

Attempt this in 45 minutes before reading on: design YouTube's core. Creators upload videos up to several hours long; the platform processes them into formats that play smoothly on phones, laptops and TVs over any connection, and viewers around the world watch them. Show a view count on each video.

## Requirements

### Functional

- Upload a video (up to 12 hours or 256 GB) with title, description and visibility (public, unlisted, private).
- Process uploads into multiple resolutions and formats, with thumbnails.
- Watch a video with smooth playback that adapts to the viewer's network, and seek anywhere.
- Show video metadata and a view count.

### Non-functional

- About 500 hours of video uploaded per minute.
- About 1 billion hours watched per day, globally.
- Playback starts in under 2 seconds and rarely stalls (rebuffering under about 1% of watch time).
- Uploads survive network interruptions without restarting.
- A typical video is watchable within minutes of upload finishing; full quality within an hour, even for long videos.
- Durability: never lose an uploaded original or a published video.
- View counts are eventually consistent, can lag by minutes, and must exclude fraudulent views.

### Out of scope

- Recommendations and search ranking (standard systems, 11.4 and 5.15).
- Live streaming (mentioned under With More Time).
- Comments, monetization, ads and copyright management in depth.

## Estimation

These numbers are why the design looks the way it does.

**Upload volume.**

- 500 hours/minute × 60 × 24 = 720,000 hours of video a day.
- A 1080p upload is roughly 5–10 Mbps, about 2–4.5 GB per hour. Call it 3 GB per hour: 720,000 × 3 GB ≈ **2 PB of originals a day**.

**Processed output.** For a 1080p source, the H.264 ladder (240p to 1080p) adds up to about 9 Mbps across all renditions, about 4 GB per hour. Every video gets it: 720,000 × 4 GB ≈ **3 PB a day**. A VP9 ladder adds about 5 Mbps (≈2 GB per hour). If it goes only to the share of videos that get meaningful views, say a third, that's about 0.5 PB more. AV1 goes to fewer still. So renditions are roughly **3.5 PB a day** before replication, against about 6.5 PB if every video got two full ladders. That gap is what choosing codecs by popularity (below) buys. Over a year, originals plus renditions are several exabytes.

**Transcoding compute.** Encoding is very CPU-intensive: a single 1080p rendition might run at around real time on a few CPU cores with a quality-focused encoder; AV1 is many times slower. With 720,000 hours a day × 5 H.264 renditions, plus VP9 and AV1 ladders for the popular share, that's millions of rendition-hours to encode daily, needing hundreds of thousands of cores, or dedicated encoding hardware (GPUs or custom video chips). Compute is the main cost of the write side, which is why codec choices are made per video by popularity (below).

**Playback bandwidth.**

- 1 billion hours/day × 3,600 s × an average of about 2.5 Mbps ≈ 9 × 10^18 bits/day ≈ **1.1 exabytes a day**.
- That's about 100 Tbps on average, and two or three times that at the evening peak.

No data center serves that. It's served from CDN edges and, for the largest platforms, cache servers placed inside ISPs' networks, so most traffic never crosses the internet backbone. The origin serves only cache misses.

**Views.** About 5 billion views a day ≈ 58,000/s on average. A viral video can take tens of thousands of views per second on its own.

**Metadata.** Video records are about 5 KB each including descriptions; billions of videos is tens of TB. Small relative to everything else.

## Storage Schema

**Videos** (sharded by `video_id`; a relational database or a sharded store like Vitess, cached heavily):

| Column | Notes |
|---|---|
| `video_id` | an 11-character random ID, unguessable for unlisted videos |
| `channel_id` | |
| `title`, `description`, `tags`, `language` | |
| `visibility` | public, unlisted, private |
| `status` | `uploading` → `uploaded` → `processing` → `ready` (watchable) → `complete` (all renditions), or `failed` / `blocked` |
| `duration_s`, `source_width`, `source_height`, `source_fps` | from probing |
| `original_key` | blob key of the uploaded original |
| `renditions` | JSON: each `{ codec, height, bitrate, state }` |
| `manifest_url` | CDN URL of the master manifest |
| `thumbnails` | chosen and candidate thumbnail keys |
| `published_at`, `created_at` | |

**Channel videos index** (sharded by `channel_id`): `(channel_id, published_at DESC, video_id)` for channel pages.

**Upload sessions**: `(session_id, video_id, uploader_id, total_bytes, received_bytes, chunk_manifest, expires_at)`.

**Processing jobs**: one row per job and per task, with state, attempts, lease holder and output keys (10.8), or held by a workflow engine.

**Blob store layout:**

- `originals/{video_id}`: the uploaded source, kept for reprocessing; moved to a colder tier after processing.
- `segments/{video_id}/{codec}_{height}p/{n}.m4s`: immutable media segments, 2–6 seconds each, in fragmented MP4 (CMAF), shared by HLS and DASH.
- `manifests/{video_id}/master.m3u8` and `.mpd`: the manifests.

**View counts**: a counter per video, written once a minute by the stream job, plus per-minute aggregates in an analytics store for creator dashboards. Batching is what removes the contention that sharded counters (5.18) would otherwise solve.

## High-Level Design

```mermaid
graph LR
  subgraph WS["Write side"]
    CR[Creator] -->|Step 1: create upload| API[Upload API]
    API --> MDB[(Video metadata)]
    CR -->|Step 2: resumable chunks| BS[(Blob store:<br/>originals)]
    BS -->|Step 3: upload complete| WF[Workflow engine]
    WF --> Q[[Task queues<br/>by type and priority]]
    Q --> TW[Transcode workers<br/>CPU / GPU / video chips]
    TW --> SEG[(Blob store:<br/>segments + manifests)]
    WF --> MDB
  end
  subgraph RS["Read side"]
    V[Viewer] -->|watch page| WEB[Watch API] --> MC[(Metadata cache)]
    V -->|manifest + segments| EDGE[ISP / CDN edge caches]
    EDGE --> MID[Regional caches]
    MID --> SEG
    V -->|playback events| COL[Event collectors]
    COL --> K[[Kafka]]
    K --> VS[View counting<br/>stream job]
    VS --> VC[(View counters)]
  end
```

- **Write side:** the creator uploads directly to the blob store in chunks; completion triggers a workflow that fans out transcoding tasks to a worker fleet and writes segments and manifests back to the blob store. The video becomes watchable when the first renditions are ready.
- **Read side:** the watch page gets metadata from caches; the player fetches the manifest and segments from the nearest cache, which falls back to regional caches and only rarely to the blob store; playback events flow to a stream job that counts views.

## API Design

```
POST /v1/uploads
  body: { "title": "...", "description": "...", "visibility": "public",
          "size_bytes": 21474836480, "content_type": "video/mp4", "sha256": "..." }
  201: { "video_id": "dQ8x2LkP0aZ", "upload_url": "https://upload.example/s/7f3e...", "chunk_size": 16777216 }

PUT <upload_url>
  headers: Content-Range: bytes 0-16777215/21474836480
  308 Resume Incomplete   headers: Range: bytes=0-16777215
  ... (each chunk)
  200 { "video_id": "dQ8x2LkP0aZ", "status": "uploaded" }   // after the final chunk

PUT <upload_url>   headers: Content-Range: bytes */21474836480   // "where was I?" after a drop
  308   headers: Range: bytes=0-6710886399                          // resume from the next byte

GET /v1/videos/{video_id}
  200: { "video_id": "...", "title": "...", "status": "ready", "duration_s": 742,
         "manifest_url": "https://cdn.example/manifests/dQ8x2LkP0aZ/master.m3u8",
         "views": 1283311, "thumbnails": {...} }

GET /v1/videos/{video_id}/processing      // creator: per-rendition progress

POST /v1/playback/events                   // batched from the player
  body: { "events": [ { "event_id": "uuid", "video_id": "...", "session_id": "...",
                         "type": "heartbeat", "position_s": 30, "watched_s": 30, "ts": "..." } ] }
  204
```

The upload protocol follows the resumable pattern (10.7): the session URL identifies the upload, each chunk declares its byte range, and after a disconnect the client asks how much the server has and continues from there. A 20 GB upload over a flaky hotel connection loses at most one chunk of progress per drop.

## Detailed Design

### Uploading

- **Direct to storage.** The upload API authenticates, validates the declared size against the creator's limits, creates the `videos` row (`uploading`) and an upload session, and returns a session URL served by an upload front end that writes straight to the blob store (or presigned multipart URLs, 5.14). App servers never buffer video bytes.
- **Chunked and resumable.** Chunks of 8–16 MB are written as multipart parts; the session records which parts are durable. A dropped connection resumes with a range query. That session protocol is sequential. On fast connections, the client can instead upload parts in parallel through presigned multipart URLs (10.7), and resume by asking which parts the store already has.
- **Integrity.** Each chunk carries a checksum, verified on receipt; the whole-file hash is checked at completion.
- **Completion** is decided by the server, when every byte up to `total_bytes` is durable. The upload service assembles the multipart object, marks the video `uploaded` and emits an event that starts processing. Incomplete sessions expire after a few days and their parts are cleaned up by lifecycle rules.

### The transcoding pipeline

**Why not transcode in the upload request?** A 2-hour 1080p video takes many CPU-hours to encode into a full ladder. No HTTP request can be held open that long, and if it could, a single timeout or deploy would throw away all of the work. Even short videos take minutes. Transcoding must be an asynchronous job with its own state, workers, retries and checkpoints (10.8). The upload request ends when the bytes are durable.

**The job is a DAG of tasks**, run by a workflow engine (or a job table with a scheduler):

```mermaid
graph LR
  P[Probe and validate<br/>codec, duration,<br/>resolution, corruption] --> S[Split into<br/>GOP-aligned chunks<br/>e.g. 10 s each]
  S --> T1[Transcode chunk 1<br/>x every rendition]
  S --> T2[Transcode chunk 2<br/>x every rendition]
  S --> TN[Transcode chunk N<br/>x every rendition]
  P --> AU[Audio: normalize,<br/>encode AAC/Opus]
  P --> TH[Thumbnails]
  P --> CC[Speech-to-text<br/>captions]
  P --> CK[Content checks:<br/>copyright match,<br/>policy classifiers]
  T1 --> M[Assemble per rendition<br/>and package segments<br/>HLS + DASH manifests]
  T2 --> M
  TN --> M
  AU --> M
  M --> PUB[Publish rendition:<br/>update manifest + status]
  CK --> PUB
```

1. **Probe and validate:** read the container and streams (codec, resolution, frame rate, duration, audio tracks), reject corrupt or unsupported files, and decide the ladder: never encode above the source resolution.
2. **Split** the video into chunks of about 10 seconds, cut at keyframes (the start of a group of pictures, GOP), so each chunk can be encoded independently.
3. **Transcode in parallel:** one task per (chunk, rendition), for example 720 chunks × 6 renditions = 4,320 tasks for a 2-hour video. With enough workers, a 2-hour video finishes in minutes instead of a day, because the work is spread across thousands of cores.
4. **Audio, thumbnails, captions and content checks** run in parallel with video encoding.
5. **Assemble and package:** concatenate encoded chunks per rendition and cut them into 2–6 second segments in fragmented MP4 (CMAF), so the same segment files serve both HLS (Apple devices) and DASH (most others). Write the manifests.
6. **Publish:** add the rendition to the master manifest and update the video's status.

**Progressive availability.** Viewers shouldn't wait for 4K AV1 to finish before watching at all. Renditions are scheduled in order of usefulness: a low and a medium rendition (360p and 720p H.264) first, so the video becomes `ready` and watchable within minutes; higher resolutions and more efficient codecs follow and are added to the manifest as they complete, which takes the video to `complete`.

**Reliability of the pipeline:**

- **Idempotent tasks:** a task's output keys are determined by its inputs (`work/{video}/{codec}_{height}/chunk_{n}`), so a retried task overwrites identical output.
- **Leases and heartbeats:** a worker holds a lease on its task and heartbeats; if it dies, the lease expires and another worker retries that one task, not the whole video.
- **Bounded retries and a dead-letter state:** a chunk that crashes the encoder three times fails the video with a useful error rather than looping forever.
- **Priority queues:** separate queues by task type (CPU encode, GPU encode, captions) and priority (a channel with millions of subscribers, whose viewers are waiting, ahead of a backlog of re-encodes).
- **Autoscaling** on queue depth; spare capacity from batch work (re-encoding old videos into a new codec) is preempted when uploads spike.

```typescript
type Rendition = { codec: "h264" | "vp9" | "av1"; height: number; kbps: number; priority: number };

export function planLadder(src: Probe, expectedPopularity: "low" | "normal" | "high"): Rendition[] {
  // Illustrative bitrates. Every video gets the H.264 ladder; efficient codecs only where views repay them.
  const h264: Rendition[] = [
    { codec: "h264", height: 360, kbps: 700, priority: 0 },     // watchable first
    { codec: "h264", height: 720, kbps: 2_500, priority: 0 },
    { codec: "h264", height: 240, kbps: 300, priority: 1 },
    { codec: "h264", height: 480, kbps: 1_200, priority: 1 },
    { codec: "h264", height: 1080, kbps: 4_500, priority: 1 },
  ];
  const vp9: Rendition[] = [480, 720, 1080, 2160].map((height, i) =>
    ({ codec: "vp9" as const, height, kbps: [750, 1_500, 2_500, 12_000][i], priority: 2 }));
  const av1: Rendition[] = [480, 720, 1080, 2160].map((height, i) =>
    ({ codec: "av1" as const, height, kbps: [500, 1_100, 1_800, 8_000][i], priority: 3 })); // a full ladder, so ABR can switch

  let ladder = h264;
  if (expectedPopularity !== "low") ladder = ladder.concat(vp9);  // "meaningful views"
  if (expectedPopularity === "high") ladder = ladder.concat(av1);
  return ladder.filter((r) => r.height <= src.height);           // never upscale
}

export async function startProcessing(videoId: string): Promise<void> {
  const src = await probe(videoId);                              // validate before spending compute
  const chunks = await splitAtKeyframes(videoId, { targetSeconds: 10 });
  const ladder = planLadder(src, await popularityForecast(videoId));

  await workflow.create(videoId, {
    tasks: [
      ...ladder.flatMap((r) => chunks.map((c) => ({
        type: r.codec === "h264" ? "encode-cpu" : "encode-hw", videoId, chunk: c.index, rendition: r,
        priority: r.priority, outputKey: `work/${videoId}/${r.codec}_${r.height}/chunk_${c.index}.mp4`,
      }))),
      { type: "audio", videoId }, { type: "thumbnails", videoId },
      { type: "captions", videoId }, { type: "content-checks", videoId },
    ],
    // When every chunk of a rendition is done: package it and add it to the manifest.
    onGroupComplete: (rendition) => ({ type: "package-and-publish", videoId, rendition }),
  });
}
```

### Adaptive bitrate streaming through a CDN

**How adaptive bitrate (ABR) works.** The video isn't one file but many small segments per rendition, described by manifests:

```
#EXTM3U                                   (master.m3u8)
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,CODECS="avc1.4d401e,mp4a.40.2"
h264_360/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2800000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"
h264_720/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=4700000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2"
h264_1080/index.m3u8
```

The HLS master for Apple devices lists H.264 renditions (and HEVC, if it's produced) with AAC audio, the codecs Apple's HLS authoring specification describes. VP9 and AV1 renditions go in the DASH manifest (`.mpd`), which browsers and Android play through their own players. The CMAF segments are shared; only the manifests differ.

Each rendition's playlist lists its segments (`seg_0001.m4s`, `seg_0002.m4s`, ...), each 2–6 seconds. The player:

1. Fetches the master manifest and picks a starting rendition, usually a conservative one, so the first segment arrives fast and playback starts in under 2 seconds.
2. Downloads segments ahead of the playhead into a buffer (say 30 seconds).
3. Before each segment, picks the rendition from **measured throughput** (how fast recent segments downloaded) and **buffer level** (a full buffer allows trying a higher quality; a draining buffer means step down before it stalls).
4. Switches renditions at segment boundaries. All renditions are cut at the same keyframe-aligned times, so switching is seamless.
5. Seeks by computing which segment contains the target time and fetching it directly.

The player is the control loop, not the server. That keeps the server side completely stateless: segments are plain files served by HTTP caches.

**Why the CDN is not optional.** At about 100 Tbps on average, serving from origin data centers is physically and economically impossible: no origin has that much egress, and backbone transit at that volume would cost a fortune and add latency for distant viewers. Delivery is layered:

| Layer | Where | Role |
|---|---|---|
| ISP-embedded caches | inside access networks, near viewers | serve most traffic for popular content without crossing the internet |
| CDN edges | metro points of presence | serve the next tier of popularity |
| Regional mid-tier caches (origin shield) | a few per continent | absorb edge misses, coalesce requests |
| Origin | blob store | serves only misses from the mid-tier: the long tail |

What makes video so cacheable:

- **Segments are immutable.** A segment URL's content never changes, so it's cached with a year-long lifetime (`Cache-Control: public, max-age=31536000, immutable`) and never revalidated.
- **Popularity is extremely skewed.** A small fraction of videos accounts for most watch time, and those segments are in every edge cache. Popular new uploads can be **pushed** to edges proactively, during off-peak hours, based on predicted demand (a channel with millions of subscribers publishing a new video).
- **The long tail** (videos with a handful of views a day) misses at the edge and is served from regional caches or the origin. That's fine, because its total bandwidth is a minority, but the origin path must still start playback quickly, so the first segments of every video can be kept in the regional tier.
- **Request coalescing** at each tier means a burst of viewers starting the same new video sends one request upstream per tier, not thousands.

**Manifests** are small and cached too. A manifest changes when renditions are added during processing, so it gets a short lifetime (seconds to minutes) or a versioned URL, while segments are cached forever.

**Private and unlisted videos** use unguessable IDs, and private ones use signed URLs or tokens checked at the edge, as with private photos in 11.5.

### Storage and codec cost (if asked)

Storing and encoding every video in every format is wasteful when most videos are rarely watched:

- **Encode by expected popularity.** Every video gets the H.264 ladder (compatible everywhere, fast to encode). VP9 is added for videos with meaningful views. AV1 (the smallest files, most expensive to encode) is added only for videos that are, or are predicted to be, popular, because the encoding cost is paid once but the bandwidth saving applies to every view. A video watched a billion times justifies any amount of encoding; one watched ten times doesn't.
- **Re-encode on popularity.** A video that suddenly takes off gets more efficient renditions in a background job.
- **Tier the originals.** After processing, originals move to a cold tier; they're read only to re-encode (new codecs, better encoders).
- **Tier the long tail's renditions** to cheaper storage classes, keeping the first segments of each in a fast tier for startup.
- **Drop rarely used renditions** for old, unwatched videos if needed, regenerating on demand from the original.

### Metadata and view counts

**Metadata** (title, description, channel, durations, renditions) is a standard sharded, cached store. The watch page is read billions of times a day, so video metadata sits in a distributed cache with a high hit rate; the database only serves misses and updates.

**View counts** look trivial and aren't:

- **Volume and contention.** 58,000 views a second on average, tens of thousands a second on a single viral video. An `UPDATE videos SET views = views + 1 WHERE video_id = ?` per view makes every viewer of that video contend for one row lock on one shard. Throughput collapses exactly when the video is most popular.
- **Validity.** Not every playback is a view. Bots, refresh loops and paid view farms would inflate counts, and counts drive money (ad revenue, creator payouts), so views must be validated before counting.

The pipeline:

1. **The player sends playback events** (start, a heartbeat every 30 seconds with watched time, end), batched, each with a unique `event_id`.
2. **Collectors** accept them cheaply (append to Kafka, return 204). They don't touch counters.
3. **A stream job** (8.10) consumes them, keyed by `video_id`:
   - **deduplicates** by `event_id` (retried batches),
   - **validates**: a view counts only after a minimum watch time (say 30 seconds), limits views per viewer per video per time window, and drops traffic flagged by bot and fraud signals,
   - **aggregates** per video per minute.
4. **Counters are updated in batches:** once a minute, add the minute's validated count to the video's counter, a single increment per video per minute instead of one per view. The stream job is partitioned by `video_id`, so each counter has exactly one writer applying one increment a minute. There's nothing left to contend over, so the counter doesn't need sharding. Sharded counters (5.18) are the fix when raw views are written directly; batching makes them unnecessary here.
5. **The displayed count** is read from a cache, refreshed every minute or so. It lags by a minute or two, which nobody notices. A slower, more thorough fraud review can later subtract invalid views, which is why counts are sometimes visibly corrected.

```typescript
// Stream job: validated views per video per minute, then one batched increment per video.
export async function onWindowClose(window: { start: number; end: number }, views: Map<string, number>) {
  const ops = [...views].map(([videoId, n]) =>
    counters.increment(`views:${videoId}`, n, {
      idempotencyKey: `${videoId}:${window.start}`,   // replays of this window don't double count
    }),
  );
  await Promise.all(ops);
}
```

Exactly-once matters here: if the stream job restarts and replays a window, the increment must not be applied twice. Making the batched increment idempotent per (video, window), or checkpointing state and output together, prevents double counting (7.6, 8.10).

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Upload drops mid-transfer | Creator loses progress | Resumable chunks; resume from the last acknowledged byte |
| Upload spike (a major event) | Processing backlog | Queues absorb it; autoscaling; low renditions first; batch re-encodes preempted |
| Worker crash mid-task | Lost work | Per-task leases; only the failed chunk is retried |
| Poison video (crashes encoders) | Endless retries | Bounded attempts, dead-letter state, video marked failed with a reason |
| Viral video | Massive segment demand | Every cache tier holds it; request coalescing; proactive push for predicted hits |
| Long tail cache misses | Slow starts for rarely watched videos | Regional tier keeps first segments; fast origin path |
| CDN or ISP cache outage | Region loses capacity | Multi-CDN, failover to other tiers, players retry other hosts from the manifest |
| Hot view counter | Lock contention | Aggregate per minute in the stream job, one writer per video: one increment a minute, however viral |
| View fraud | Inflated counts and payouts | Validation in the stream job, plus slower offline fraud review that can correct counts |

The read side depends on caches and the player; the write side on queues and workers. A total processing outage delays new videos but doesn't affect anyone watching existing ones.

## Distinctive Component

**The segment-based pipeline from upload to playback.** Videos are split at keyframes so transcoding parallelizes across thousands of workers; outputs are packaged into small, immutable, keyframe-aligned segments with manifests; the player picks a rendition per segment from its own measurements; and because segments never change, every tier of cache from the ISP to the regional shield can hold them forever. The same unit, a few seconds of video, is what makes processing parallel, streaming adaptive and delivery cacheable.

## With More Time

- **Live streaming:** ingest over RTMP or SRT, transcode in real time into a short-segment ladder, publish rolling manifests; low-latency modes with smaller parts. The CDN design carries over with short-lived manifests.
- **Copyright detection** with audio and video fingerprints matched against a reference database during processing.
- **Recommendations** and the home feed (11.4).
- **Search** over titles, descriptions and captions (5.15).
- **Creator analytics:** per-minute aggregates of views, watch time and audience in an analytics store (11.25).
- **Offline downloads** with DRM.
- **Per-title encoding:** choosing bitrates per video based on its complexity (a cartoon needs fewer bits than a sports match).

## Trade-offs

- **Asynchronous, segment-parallel transcoding vs one encode per video:** parallelism turns hours into minutes and isolates failures to a chunk. The cost is the complexity of splitting, assembling and keeping chunk boundaries invisible.
- **Progressive publishing vs waiting for all renditions:** videos are watchable within minutes. The cost is that early viewers may get lower quality for a short time.
- **Codecs by popularity vs everything for everyone:** saves most of the encoding compute and storage. The cost is popularity prediction and re-encoding when predictions are wrong.
- **Client-driven ABR vs server-driven:** stateless servers and caches, and decisions based on each viewer's real network. The cost is relying on player logic across many device types.
- **Batched, validated view counts vs real-time exact counts:** no contention and fraud-resistant. The cost is counts that lag by minutes and are occasionally corrected.
- **Push to edges for predicted hits vs pure pull:** avoids miss storms at launch. The cost is bandwidth spent on wrong predictions.

## Gotchas

- **Transcoding inside the upload request.** Encoding takes CPU-hours; no request can last that long, and a failure would lose all the work. Upload to storage, then run an asynchronous, chunk-parallel job DAG with retries and checkpoints.
- **Streaming from the origin instead of the CDN.** Playback is about 100 Tbps on average; only edge and ISP caches can serve it. Make segments immutable and cacheable, and let the origin serve only the long tail through a regional shield.
- **View counts as one row updated by everyone.** A viral video's viewers contend on one lock, and unvalidated counts invite fraud. Send events through a stream job that validates, deduplicates and aggregates, then applies one batched increment per video per minute.
- **Non-resumable uploads,** so a dropped connection restarts a 20 GB upload.
- **Waiting for every rendition before publishing.**
- **Encoding every video in every codec,** spending compute on videos nobody watches.
- **Upscaling** sources into renditions above their own resolution.
- **Mutable segment URLs,** forcing revalidation and purges.

## Interview Questions

**Q (High): Why not transcode the video while handling the upload request?**

Answer: Because encoding is hours of CPU for long videos: a 2-hour upload encoded into a full ladder is thousands of tasks. No HTTP request should stay open that long, the creator's connection would have to stay up throughout, and any timeout or deploy would discard all the work. Instead, the upload ends when the bytes are durable in the blob store; an event starts an asynchronous job that probes, splits at keyframes and transcodes every chunk and rendition in parallel on a worker fleet, with leases, retries and checkpoints. Low renditions publish first.

The trap: "The upload endpoint runs ffmpeg and returns when the renditions are ready." That's an HTTP request open for hours, and one timeout or deploy throws away all the work.

**Q (High): How does video get from storage to a viewer's screen?**

Answer: The player fetches a master manifest listing renditions, then rendition playlists listing 2–6 second segments. It downloads segments ahead of the playhead and picks a rendition per segment based on measured throughput and buffer level, switching at keyframe-aligned boundaries. Segments are immutable, so they're cached with year-long lifetimes in ISP-embedded caches, CDN edges and regional shields. Popular videos are served almost entirely from the nearest cache, and the origin sees only long-tail misses.

The trap: "The video servers stream the file from storage." At about 100 Tbps no origin can, and a single-bitrate file stalls on slow networks.

**Q (High): How do you count views on a video getting 50,000 views a second?**

Answer: Not with a row update per view. Players send playback events with unique IDs; collectors append them to Kafka. A stream job keyed by video deduplicates by event ID, validates views (minimum watch time, per-viewer limits, bot signals), and aggregates per video per minute. Once a minute it applies one idempotent increment per video. With a single writer per video, even a viral one, nothing contends, so no counter sharding is needed. The displayed count comes from a cache and lags by a minute or two. A slower fraud review can correct it later.

The trap: "`UPDATE videos SET views = views + 1` on each play." Every viewer of a viral video serializes on one row lock, and every bot is counted.

**Q (High): A creator uploads a 20 GB file over an unreliable connection. How do you make that work?**

Answer: A resumable, chunked upload straight to the blob store. The API creates a session and returns its URL; the client sends 8–16 MB chunks with `Content-Range`, each checksummed and stored durably as a multipart part. After a drop, the client asks the session how many bytes it has and continues from there, losing at most one chunk. On fast links, presigned multipart parts can go in parallel instead. The server declares completion when every byte is durable and verified, and incomplete sessions expire and are cleaned up.

The trap: A single-request upload through the app servers, where any drop restarts 20 GB from zero.

**Q (High): How do you get a 2-hour video processed in minutes rather than hours?**

Answer: Parallelize by time. After probing, split the source into chunks of about 10 seconds at keyframes, so each can be encoded independently. Create one task per chunk per rendition, which gives thousands of tasks spread over the fleet, then assemble each rendition from its chunks and package it into segments and manifests. Schedule the low and medium renditions first, so the video is watchable quickly, and add higher resolutions and more efficient codecs as they finish.

The trap: One encoding task per video per rendition, so a long video takes as long as its slowest single-threaded encode.

**Q (Medium): How does the player decide which quality to play?**

Answer: It runs a control loop per segment. It starts conservatively so the first segment arrives fast. Then for each next segment it looks at recent download throughput and how full the buffer is: if throughput comfortably exceeds a higher rendition's bitrate and the buffer is healthy, it steps up; if the buffer drains, it steps down before it empties. Switches happen at segment boundaries, which are aligned across renditions. The server does nothing special, since every segment is just a cached file.

The trap: Having the server choose quality per viewer, which makes delivery stateful and uncacheable.

**Q (Medium): What happens with cache misses for the long tail of rarely watched videos?**

Answer: Their segments usually aren't in edge or ISP caches, so requests go up to regional caches and then to the origin. That's acceptable because the long tail is a minority of total bandwidth, but startup must stay fast, so the regional tier keeps the first segments of videos and the origin path is fast. Request coalescing at each tier merges concurrent misses. Popular new videos are pushed to edges ahead of demand to avoid miss storms at launch.

The trap: Assuming the CDN has everything, or tiering long-tail videos into archive storage so they take minutes to start.

**Q (Medium): Encoding everything in AV1 would save bandwidth. Why not do it?**

Answer: AV1 encoding is many times slower than H.264, and the cost is paid per video while the bandwidth saving is earned per view. For a video watched a few times, the extra compute costs more than the bandwidth it saves; for one watched millions of times, it's clearly worth it. So encode every video in H.264, add VP9 for videos with meaningful audiences, and add AV1 for videos that are or are predicted to be popular, re-encoding in the background when a video takes off.

The trap: Encoding every video in every codec, or choosing one codec for everything without connecting compute cost to views.

**Q (Medium): When is a video watchable, and what does the creator see while it processes?**

Answer: The video moves through explicit states: uploading, uploaded, processing, ready (at least one rendition published, so it can be watched) and complete (all renditions done), or failed or blocked. The first renditions are scheduled first, so it's usually ready within minutes, with HD and efficient codecs following. The creator sees per-rendition progress from the job state. If content checks block it, it never becomes publicly visible.

The trap: No state machine, so "uploaded" is confused with "ready", or making viewers wait for the full ladder.

**Q (Low): How would you detect copyrighted content in uploads?**

Answer: As a task in the processing DAG, in parallel with encoding: compute audio and video fingerprints from the upload and match them against a reference database supplied by rights holders. Matches apply the rights holder's policy (block, monetize, track) before or after publishing. It's an asynchronous step that can gate the public status, not something done during upload.

The trap: Hashing the whole file, which any re-encode or crop defeats.

**Q (Low): A worker crashes halfway through encoding a chunk. What happens?**

Answer: The worker held a lease on that task and stopped heartbeating, so the lease expires and the task becomes available again. Another worker picks it up and encodes that one chunk from scratch, overwriting any partial output at the same deterministic key. The rest of the video's tasks are unaffected. After a few failed attempts, the task and video are marked failed with the error, rather than retrying forever.

The trap: Restarting the whole video's processing after one task fails.

## Mid vs Senior vs Staff

- **Mid-level:** upload to a blob store, asynchronous transcoding into several resolutions, a CDN for playback, metadata in a database and a view counter. Correct in outline.
- **Senior:** resumable chunked uploads; a job DAG with segment-level parallelism, leases and idempotent tasks; progressive publishing; adaptive bitrate explained from manifests to the player's control loop; immutable segments and cache tiers; validated, batched view counting with idempotent increments.
- **Staff:** quantifies the economics (exabytes of egress, petabytes of storage, millions of encode-hours) and the levers (ISP caches, proactive push, codecs by popularity, tiered storage, per-title encoding); designs for failure and backlog at fleet scale (priority queues, preemptible batch work); treats view counts as a financial number with fraud review and correction.

## Self-Assessment

- [ ] Estimate upload storage, encode compute and playback bandwidth, and say which design decision each number forces.
- [ ] Draw the transcoding DAG and explain how splitting at keyframes enables parallelism.
- [ ] Explain adaptive bitrate streaming from manifest to segment switching.
- [ ] Describe the cache tiers for video and why immutable segments make them work.
- [ ] Design view counting with validation, deduplication, aggregation and idempotent batched increments.
- [ ] Justify choosing codecs per video by popularity.

## Links

- **Reuses:** [5.7 CDN](../phase-05-building-blocks/07-cdn.md), [5.14 Blob store](../phase-05-building-blocks/14-blob-store.md), [5.18 Sharded counters](../phase-05-building-blocks/18-sharded-counters.md), [10.7 Large file uploads](../phase-10-scaling-patterns/07-large-file-uploads.md), [10.8 Long-running and multi-step jobs](../phase-10-scaling-patterns/08-long-running-jobs.md)
- **Next:** [11.10 Dropbox](10-dropbox.md)
