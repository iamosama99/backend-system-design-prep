# 11.20 Live Comments

## Quick Reference

| | |
|---|---|
| Core problem | Deliver comments on live video streams to every viewer within a second or two, when one stream can have 5 million viewers posting 50,000 comments a second, and most of 2 million streams have a handful |
| Connections | Viewers hold an SSE or WebSocket connection to a **gateway** tier, load-balanced by connection count, not by stream. Comments are posted over plain HTTP |
| Fan-out | An accepted comment is committed once, to Kafka (`acks=all`); storage and the per-stream dispatcher both consume from there. A **gateway subscribes only to the streams its viewers are watching** and gets one copy per comment, then writes it to its local sockets |
| Huge streams | Humans read about 10 comments a second. A per-stream dispatcher **samples** a display stream (priority to creator, moderators, paid and friends' comments), **batches** it every few hundred ms, and aggregates reactions into counts |
| Ordering and catch-up | The dispatcher stamps each frame with a per-stream sequence number; clients drop repeated frames by `seq` and repeated comments by `comment_id`. On reconnect, the client gets the recent tail (last 50), not everything it missed |
| Abuse | Per-user and per-stream rate limits (token bucket, slow mode), synchronous filters before publish, delete events after publish, shadow bans |
| Biggest traps | Viewers polling the database for new comments; sending every comment to every viewer of a million-viewer stream; putting every viewer of a popular stream on one server |

## What's Being Tested

Live comments look like group chat, but the numbers are different. The interviewer wants to see:

- **Push instead of pull** (8.3): 100 million viewers asking the database every two seconds is 50 million queries a second. The expected design holds open connections and pushes.
- **Fan-out routing at scale** (10.6): a comment should reach only the gateways that have viewers of that stream, once per gateway, not once per viewer through a central broker and not to every gateway.
- **Product judgement under load:** a stream with 50,000 comments a second is unreadable. The strong answer recognises that delivering all of them is both impossible and useless, and designs sampling and batching deliberately.
- **Hot streams** (10.3): the stream everyone is watching must not concentrate its viewers on one server or its reads on one cache key, and you should know what its single Kafka partition and single dispatcher can take.
- **Abuse and moderation:** rate limits (5.13), filtering before display and retracting comments after display.
- **Ordering and reconnects** with sensible semantics: for live comments, the recent tail matters, not completeness.

## Try It First

Attempt this in 45 minutes before reading on: design live comments for a video platform with 2 million concurrent live streams and 100 million concurrent viewers. The largest streams (a World Cup final) have 5 million viewers. Comments must appear for other viewers within 2 seconds. Include reactions (hearts), moderation, and what a viewer sees after a brief disconnection.

## Requirements

### Functional

- Viewers post text comments on a live stream.
- All viewers of the stream see new comments in near real time.
- New viewers see the most recent comments when they join.
- Reactions (hearts, emoji) shown as an animated count.
- Creators and moderators can delete comments, ban users and enable slow mode; flagged comments are hidden.
- Comments are kept so they can be shown alongside the replay (VOD).

### Non-functional

- 100 million concurrent viewers, 2 million concurrent streams; the largest stream 5 million viewers.
- Comment latency, post to display: under 2 seconds at p99.
- Peak posting: hundreds of thousands of comments per second overall; up to 50,000/s on one stream.
- Availability over completeness: a viewer may miss some comments on a huge stream; the stream's comments must never stop entirely.
- Durable storage of every accepted comment.

### Out of scope

- Video ingest, transcoding and delivery (11.9 covers video).
- Direct messages between viewers.
- Full-text search over comments.

## Estimation

**Connections.**

- 100M concurrent viewers, each with one connection.
- At 50,000–100,000 connections per gateway (mostly idle sockets with periodic pushes), that's **1,000–2,000 gateway servers**.

**Posting rate.**

- Suppose 5% of viewers post once a minute: 100M × 0.05 / 60 ≈ 83,000 comments/s. Big live events push this to **300,000/s**.
- The largest stream: 5M viewers. If 1% post in a given second around a goal, that's **50,000 comments/s** on one stream.

**Naive fan-out on the largest stream.** 50,000 comments/s × 5,000,000 viewers = **250 billion** deliveries per second. No system can do that, and no viewer can read it: a scrolling comment pane shows maybe 5–15 comments a second before they blur.

**Fan-out with sampling and batching.**

- Display budget: about 15 comments a second per stream, delivered in batches every 500 ms (two frames a second, about 7 comments each).
- Largest stream: 5M viewers × 2 frames/s = 10M frames/s, spread across the gateways holding those viewers.
- Overall: 100M viewers × at most 2 frames/s ≈ 200M frames/s across about 1,500 gateways ≈ 130,000 frames/s per gateway. Most streams are quiet, so the real number is far lower.

**Storage.**

- About 200 bytes per comment (IDs, text, metadata). At an average of 100,000/s: 20 MB/s, about **1.7 TB a day**, ×3 for replication.
- Comments are kept for the life of the VOD, a natural fit for a wide-column store partitioned by stream and time.

**Distribution of streams.** About 99% of streams have fewer than 1,000 viewers and a few comments a minute; they get every comment with no sampling. The design has to handle both ends: the 2 million small streams efficiently, and the handful of huge ones without collapse.

## Storage Schema

**Comments** (Cassandra or another wide-column store, 6.2):

| Column | Notes |
|---|---|
| `stream_id`, `bucket` (5-minute window) | partition key; bounds partition size on long streams |
| `comment_id` | clustering key, Snowflake ID (time-ordered) |
| `user_id`, `text`, `offset_ms` | `offset_ms` = position in the video, for replay |
| `status` | `visible`, `hidden_by_filter`, `deleted`, `shadow` |
| `flags` | `creator`, `moderator`, `paid`, `verified` |

**Stream settings and bans** (relational): `streams` (`stream_id`, `owner_id`, `slow_mode_seconds`, `followers_only`, `comments_enabled`), `stream_bans` (`stream_id`, `user_id`, `until`), `stream_moderators`.

**Redis:**

| Key | Contents |
|---|---|
| `rl:user:{user_id}` | token bucket for posting |
| `rl:stream:{stream_id}:{user_id}` | slow-mode timestamp |
| `recent:{stream_id}` | the last 100 frames (capped list), for a gateway's first viewer of a stream; gateways already subscribed keep the same buffer in memory |
| `subs:{stream_id}` | set of gateway IDs with viewers of this stream (or kept in the dispatcher's memory) |
| `viewers:{stream_id}` | approximate viewer count (sharded counter or HyperLogLog) |

**Kafka** (5.12): `comments.accepted` keyed by `stream_id` (every accepted comment; **the commit point**: a comment is accepted when this append is acknowledged), `comments.moderation` (deletes and hides), `reactions` keyed by `stream_id`.

## High-Level Design

```mermaid
graph LR
  V[Viewers] -->|SSE or WebSocket| LB[Load balancer<br/>least connections]
  LB --> G1[Gateway 1]
  LB --> G2[Gateway 2]
  LB --> G3[Gateway N]
  V -->|POST comment| API[Comment service]
  API --> RL[(Redis: rate limits)]
  API --> MOD[Fast filters<br/>blocklist, spam model]
  API -->|commit point, acks=all| K[[Kafka: comments.accepted<br/>key stream_id]]
  K --> SW[Store writer] --> DB[(Comments store)]
  K --> D[Stream dispatchers<br/>sample, batch, sequence]
  D --> REC[(Redis: recent per stream)]
  D -->|only to subscribed gateways| G1
  D --> G2
  D --> G3
  G1 -.subscribe stream 42.-> D
  MODS[Moderators] --> API
```

- **Posting** is an HTTP request to the comment service, which checks bans and rate limits, runs fast filters, and appends the comment to Kafka. The `201` is returned only after Kafka acknowledges the append (`acks=all`): that is the single commit point. A store writer copies the topic into the comments store, so there's no second write that can fail independently.
- **Dispatchers** consume Kafka. Each owns a set of streams (by Kafka partition), decides what to display for each stream, stamps sequence numbers, batches, and sends each batch once to every gateway subscribed to that stream.
- **Gateways** hold the viewer connections. When the first local viewer joins a stream, the gateway subscribes to it; when the last leaves, it unsubscribes. A gateway writes each batch to its local sockets for that stream.
- **Recent buffers** let new and reconnecting viewers see the last comments immediately: from the gateway's own memory if it already carries the stream, otherwise from Redis.

## API Design

```
POST /v1/streams/{stream_id}/comments
  headers: Authorization, Idempotency-Key
  body: { "text": "What a goal!", "client_ts": "...", "video_offset_ms": 4512300 }
  201: { "comment_id": "c_7f3", "status": "visible" }
  429: { "error": "slow_mode", "retry_after_s": 8 }
  403: { "error": "banned" }

GET  /v1/streams/{stream_id}/live?last_seq=18240       (SSE; or a WebSocket "join" message)
  event: comments   data: { "seq": 18241, "items": [ { "id": "c_7f1", "user": {...}, "text": "..." }, ... ] }
  event: reactions  data: { "seq": 18242, "counts": { "heart": 1840, "wow": 220 } }
  event: delete     data: { "seq": 18243, "comment_ids": ["c_6a0"] }
  event: viewers    data: { "count": 4870000 }

DELETE /v1/streams/{stream_id}/comments/{comment_id}     (creator or moderator)
POST   /v1/streams/{stream_id}/bans { "user_id": "...", "duration_s": 600 }
PATCH  /v1/streams/{stream_id}/settings { "slow_mode_seconds": 30 }

GET /v1/videos/{video_id}/comments?from_ms=4500000&to_ms=4560000     (replay)
```

- Receiving is one-way, so **SSE** fits (8.3): it reconnects automatically with `Last-Event-ID`, which carries `last_seq`. A WebSocket works equally well if the app already has one open for other features. Posting over HTTP keeps the write path on ordinary stateless services, with ordinary auth and rate limiting.
- The `Idempotency-Key` stops a retried post from appearing twice.

## Detailed Design

### Why not poll the database

The obvious first version: every viewer's client asks `SELECT * FROM comments WHERE stream_id = ? AND id > ? ORDER BY id LIMIT 50` every two seconds.

- **Load:** 100M viewers / 2 s = **50 million queries a second**, nearly all returning nothing new for quiet streams, and all hitting the same partition for the biggest stream. No database survives that, and caching doesn't really help: the cache key is the latest comment, which changes constantly.
- **Latency:** a comment waits, on average, half a polling interval before anyone sees it, plus query time. Shortening the interval multiplies the load.
- **Waste:** 99% of streams have new comments a few times a minute, so most polls return nothing.

Long polling reduces the empty responses but still costs one request per viewer per update. A push design keeps one connection per viewer and sends data only when there is some.

### Gateways and subscriptions

**Gateways** are dedicated connection servers (10.6). They authenticate the viewer on connect (a signed token from the API), send heartbeats, and hold, for each connection, the stream it's watching. They keep no other state, so a lost gateway costs reconnects, not data.

**Placement.** The load balancer spreads connections by **current connection count**, not by stream. The 5 million viewers of the final end up across most of the 1,500 gateways, about 3,000–4,000 on each. No gateway is "the World Cup server".

The tempting alternative is to route viewers of the same stream to the same gateway (consistent hashing on `stream_id`), so a comment needs to reach only one server. It works for small streams and fails completely for big ones: 5 million connections and 10 million frames a second on one machine. Rebalancing doesn't help, because the load is one stream.

**Subscriptions.** Each gateway keeps a reference count of local viewers per stream:

```typescript
// Gateway: subscribe to a stream when the first local viewer joins, unsubscribe when the last leaves.
const local = new Map<string, Set<Conn>>();          // stream_id -> local connections

export async function join(conn: Conn, streamId: string, lastSeq?: number): Promise<void> {
  let conns = local.get(streamId);
  if (!conns) {
    conns = new Set();
    local.set(streamId, conns);
    await dispatchers.subscribe(streamId, GATEWAY_ID);   // registers this gateway for the stream
  }
  conns.add(conn);
  conn.send("comments", await catchUp(streamId, lastSeq));  // recent tail, see below
}

export async function leave(conn: Conn, streamId: string): Promise<void> {
  const conns = local.get(streamId);
  if (!conns) return;
  conns.delete(conn);
  if (conns.size === 0) {
    local.delete(streamId);
    await dispatchers.unsubscribe(streamId, GATEWAY_ID);
  }
}

// Called once per batch, per stream, per gateway: one network message in, N socket writes out.
export function onBatch(streamId: string, frame: Buffer): void {
  recentLocal.push(streamId, frame, 100);                            // local tail for reconnects
  for (const conn of local.get(streamId) ?? []) conn.write(frame);   // pre-serialised once
}
```

- **One copy per gateway:** the dispatcher sends each batch once to each subscribed gateway. For the biggest stream, that's 1,500 network messages per batch, not 5 million. The gateway serializes the frame once and writes the same bytes to every local socket.
- **Only subscribed gateways:** a comment on a stream with 12 viewers reaches at most 12 gateways. Broadcasting every comment to every gateway would send 300,000 comments a second to each of 1,500 gateways, almost all of it thrown away.
- **Subscription state** lives in the dispatcher that owns the stream (in memory, rebuilt from gateway resubscriptions if the dispatcher restarts), or in a Redis set `subs:{stream_id}`. Gateways resubscribe periodically (a lease), so a crashed gateway's subscriptions expire on their own.

**Relays for very wide fan-out.** If a single stream had subscribers on 10,000 gateways, sending 10,000 messages per batch from one dispatcher would become its bottleneck. A relay layer (dispatcher → 100 relays → 100 gateways each) makes the fan-out a tree. At 1,500 gateways and two batches a second, it isn't needed yet.

**Off-the-shelf alternative.** Redis pub/sub (a channel per stream, gateways `SUBSCRIBE` for their streams) implements the same pattern for moderate scale. It works well up to a few hundred thousand messages a second per Redis node, with streams sharded across nodes. The dispatcher design adds sampling, sequencing and batching, which pub/sub alone doesn't.

### Sampling and rate limiting on huge streams

The comment service accepts and **stores** every valid comment. What's **displayed** is a separate decision, made per stream by its dispatcher. On a quiet stream, everything is displayed. On a huge one, the dispatcher picks a readable subset.

**The display budget.** Each stream has a target rate, around 10–20 comments a second. The dispatcher collects incoming comments for a 500 ms tick, then picks:

1. **Always:** creator and moderator comments, pinned comments, paid highlights ("super chats") and moderation announcements.
2. **Then by priority:** verified or long-standing accounts, comments with a good quality score (not all caps, not repeated, passed the spam model), and the first comment from a user in this stream.
3. **Then a random sample** of the rest, to fill the budget. Random sampling keeps the display representative of the crowd's mood.

```typescript
// Dispatcher tick for one stream (every 500 ms).
export function selectForDisplay(pending: Comment[], budgetPerTick: number): Comment[] {
  if (pending.length <= budgetPerTick) return pending;                  // quiet stream: show everything

  const must = pending.filter(c => c.flags.creator || c.flags.moderator || c.flags.paid);
  const rest = pending.filter(c => !must.includes(c));
  const room = Math.max(0, budgetPerTick - must.length);

  const preferred = rest.filter(c => c.quality >= 0.8);
  const picked = sample(preferred, Math.min(room, Math.ceil(room * 0.6)));
  const remaining = rest.filter(c => !picked.includes(c));
  return [...must, ...picked, ...sample(remaining, room - picked.length)];
}

export function tick(stream: StreamState): void {
  const shown = selectForDisplay(stream.drain(), stream.budgetPerTick);
  if (shown.length === 0 && stream.reactions.isEmpty()) return;
  const frame = serialise({
    seq: ++stream.seq,
    items: shown,
    reactions: stream.reactions.flush(),     // aggregated counts, not one message per tap
  });
  redis.lpush(`recent:${stream.id}`, frame); redis.ltrim(`recent:${stream.id}`, 0, 99);  // last 100 frames
  for (const gw of stream.subscribers) gateways.send(gw, stream.id, frame);
}
```

**Personal exceptions, handled at the edge:**

- **The author always sees their own comment.** The client shows it immediately (optimistic echo) after the POST succeeds, whether or not it was sampled into the display stream. Otherwise users on big streams think commenting is broken and post again.
- **Friends' comments:** optionally, the gateway can deliver comments from a viewer's friends even if they weren't sampled. That needs the gateway to see unsampled comments for the stream, too expensive on the biggest streams, so it's usually limited to mid-sized ones.

**Rate limiting (5.13)** protects the write path and the experience:

- **Per user:** a token bucket, for example 1 comment per 2 seconds with a burst of 3, checked in Redis with an atomic script.
- **Per stream (slow mode):** the creator sets "one comment per user every 30 seconds". Checked as `SET rl:stream:{id}:{user} 1 NX EX 30`: if the key exists, reject with `429` and `Retry-After`.
- **Followers-only or subscribers-only mode** for raids and spam waves.
- **Global ingest cap per stream:** above a very high rate, the comment service can shed load by pre-sampling: low-priority comments are still accepted and stored, but through a storage-only topic the dispatcher never reads, since display is sampled anyway.

**Reactions** are the extreme case: a million viewers tapping hearts. Individual taps are never fanned out. The comment service (or gateways directly) count taps per stream in local counters, flush them to the dispatcher every second, and the dispatcher sends aggregated counts in each frame. Clients animate the hearts in proportion to the count, and nobody can tell that 1,840 floating hearts came from one number.

### Ordering and catch-up

**Ordering.** All comments for a stream go to one Kafka partition (keyed by `stream_id`) and are handled by the stream's single dispatcher, so the display order is the dispatcher's order. Each frame carries a per-stream **sequence number** (10.6). Clients render frames in sequence order and ignore repeated frames (`seq <= lastSeen`). They also keep a set of recently rendered `comment_id`s and skip a comment they've already shown, because after a dispatcher failover the same comment can come back in a frame with a new `seq` (see Failure handling).

**One partition for the biggest stream.** Keying by `stream_id` puts the World Cup stream on one partition and one dispatcher: 50,000 comments a second × 200 bytes is about 10 MB/s, inside what one partition sustains (tens of MB/s, 4.1), and one dispatcher can sample 25,000 comments per 500 ms tick in memory. That headroom isn't huge. If a stream grows past it, the comment service sends low-priority comments to a storage-only topic that the dispatcher doesn't read, or splits the stream over sub-keys whose dispatchers each sample a share of the budget.

Strict ordering by time of posting isn't meaningful anyway: two comments posted 50 ms apart from different continents arrive in network order. Within one stream, "dispatcher order" is consistent for everyone, which is what matters.

**Joining.** A new viewer gets the last 30–50 displayed comments so the pane isn't empty, then live frames. If the gateway already carries the stream, it serves them from its in-memory buffer; only a gateway's first viewer of a stream reads `recent:{stream_id}` in Redis. That keeps the biggest stream's buffer from becoming one hot key (10.3) when thousands of its viewers reconnect at once.

**Reconnecting.** The client sends `last_seq` (SSE's `Last-Event-ID` does this automatically):

- If the gap is small (fewer than 100 frames), replay the missing frames from the recent buffer (the gateway's, or Redis).
- If it's larger, send just the latest 50 comments and a `reset` marker. Replaying three minutes of a busy stream's comments after a reconnect would bury the live conversation under stale messages. For live comments, the recent tail matters, not completeness.

This is different from chat (11.6), where every message must be delivered. The comment history is complete in storage, for the replay, but the live view deliberately isn't.

**Deletes** are sequenced too. A `delete` event with the comment IDs goes through the same dispatcher and frames, so a client that already rendered a comment removes it, and a client catching up from the recent buffer gets the deletion as well (or the buffer is rewritten without the comment).

**Reconnect storms.** When a gateway is deployed or crashes, its 70,000 viewers reconnect at once (10.6). Clients reconnect with jittered exponential backoff; gateways are drained gradually during deploys (stop accepting, tell clients to reconnect over a minute); and catch-up comes from gateway memory or one Redis read per gateway and stream, so a storm doesn't reach the database.

### Moderation

Moderation happens in layers, from cheapest and fastest to slowest:

**Before publishing (synchronous, within about 50 ms):**

- Ban and mute checks (cached per stream).
- Blocklists and regular expressions for slurs, links and the creator's own blocked words.
- A lightweight spam and toxicity model, with a strict time budget. If it times out, the comment is published and checked asynchronously, so a slow model doesn't stall the stream.
- **Outcomes:** publish, reject, hold for moderator review (shown only to the author until approved), or **shadow** (visible only to the author, so spammers don't learn they've been filtered).

**After publishing (asynchronous):**

- A heavier model and user reports run on `comments.accepted`. A hide or delete decision goes on `comments.moderation`, through the stream's dispatcher as a `delete` event in the next frame. Clients remove the comment; the recent buffer is updated; the stored comment's `status` changes.
- **Creator and moderator tools:** delete, time out, ban, slow mode, followers-only mode, and a held-for-review queue.
- **Bans** take effect for new posts immediately (the comment service checks them) and can retroactively hide a user's recent comments in the stream.

A deleted comment has already been seen by some viewers. Fast removal limits that, and on huge streams sampling helps: a filtered comment was never likely to be displayed widely.

### Storage and replay (if asked)

Every accepted comment is durable in Kafka before anyone sees it (store, then push; 10.6), and the store writer copies it into the comments store, idempotently by `comment_id`. A dispatcher crash doesn't lose accepted comments, and the replay is complete.

- **Partitioning:** `(stream_id, 5-minute bucket)`, so a long, busy stream doesn't build one enormous partition, and a replay of minutes 40–41 reads one or two partitions.
- **Writes** at 300,000/s peak spread across all streams; the single busiest stream's 50,000/s spreads across buckets over time, and the store's nodes absorb it, since wide-column stores are built for heavy append workloads.
- **Replay:** the video player requests comments by video offset range (`offset_ms`), a minute at a time. It can show all of them, or replay the sampled display stream (store which comments were displayed) so the replay matches what live viewers saw.

### Failure handling

- **Gateway crash:** its viewers reconnect to other gateways (with backoff), resubscribe and catch up from the recent buffer. Subscriptions held by the dead gateway expire with its lease.
- **Dispatcher crash:** Kafka reassigns its partitions; the new owner resumes from the last committed offset, rebuilds subscriptions as gateways resubscribe, and continues sequence numbers from the recent buffer's last frame. Comments between the committed offset and the crash are processed again and appear in frames with **new** sequence numbers, so `seq` alone can't catch them. Clients skip them by `comment_id`.
- **Comment store slow:** nothing on the live path waits for it. Kafka already holds the comment; the store writer falls behind and catches up. Only replay lags.
- **Moderation model slow:** fail open for the synchronous step (publish, check asynchronously), with the blocklist still applied.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Polling | 50M queries a second, slow updates | Persistent SSE or WebSocket connections; push |
| Huge streams | 250 billion deliveries a second | Sampled display budget, 500 ms batches, aggregated reactions |
| Wasteful fan-out | Every comment to every gateway | Gateways subscribe per stream; one copy per gateway |
| Hot stream on one server | Millions of connections on one machine | Place connections by load, not stream; subscriptions spread the stream |
| Disconnects | Missed or duplicated comments | Per-stream sequence numbers; recent-tail catch-up from gateway memory; client dedup by `seq` and `comment_id` |
| Spam and abuse | Unreadable or harmful streams | Token bucket and slow mode, filters before publish, async moderation, delete events |
| Reconnect storms | Load spikes after deploys | Jittered backoff, gradual drains, catch-up from Redis |
| Dispatcher failure | Stream goes silent | Kafka partition reassignment, resume from offsets, resubscription |

## Distinctive Component

**The per-stream dispatcher that decides what's displayed.** Comments are stored in full but displayed through a budget: a single owner per stream collects each 500 ms of comments, keeps those that must be seen, samples the rest to a readable rate, folds reactions into counts, stamps a sequence number and sends one frame to each gateway that has viewers of the stream. Gateways, placed by load rather than by stream, turn that one frame into thousands of socket writes. This decouples the posting rate (up to 50,000 a second) from the delivery rate (two frames a second per viewer), which is what makes a 5-million-viewer stream possible.

## With More Time

- **Personalised display:** friends' and followed creators' comments delivered to each viewer even on huge streams, via a per-gateway filter.
- **Translation** of comments into the viewer's language at the edge.
- **Polls and Q&A modes** built on the same frames.
- **Regional dispatch:** gateways in each region subscribe through a regional relay, so cross-region traffic is one copy per region.
- **Comment highlights:** ranking memorable comments for the replay.
- **Smarter quality scoring** trained on what creators delete and what viewers report.

## Trade-offs

- **Sampling vs completeness:** a readable, deliverable stream at the cost of most viewers never seeing most comments on huge streams. Everything is still stored.
- **Placement by load vs by stream:** even gateway load and no hot servers, at the cost of each stream's frames going to many gateways.
- **Batching interval:** 500 ms batches cut frames and per-message overhead; shorter intervals feel snappier and cost more.
- **SSE vs WebSocket:** SSE is simpler for one-way delivery with built-in reconnects; WebSocket allows posting over the same connection and binary frames.
- **Synchronous vs asynchronous moderation:** synchronous checks stop harm before display but add latency, so they're kept fast and fail open; heavy checks run afterwards and retract.
- **Recent tail vs full catch-up:** fast, relevant reconnects at the cost of some missed comments, which the live format accepts.

## Gotchas

- **Viewers polling the database for new comments.** 100 million viewers polling every two seconds is 50 million queries a second, mostly empty, and still slow. Hold connections on a gateway tier and push.
- **Sending every comment to every viewer of a million-viewer stream.** It's hundreds of billions of deliveries a second and unreadable anyway. Sample to a display budget, batch, and aggregate reactions.
- **Putting every viewer of a popular stream on one server.** Routing connections by stream concentrates the biggest stream on one machine. Place connections by load and let gateways subscribe to the streams their viewers watch.
- **Broadcasting every comment to every gateway** instead of only the subscribed ones.
- **Hiding a sampled-out comment from its own author,** so users think posting failed.
- **Replaying minutes of missed comments on reconnect** instead of the recent tail.
- **Fanning out individual reactions** instead of aggregated counts.
- **A synchronous moderation model with no timeout,** stalling the stream when it slows.

## Interview Questions

**Q (High): Why not have each viewer's client poll for new comments?**

Answer: 100 million viewers polling every two seconds is 50 million queries a second, nearly all returning nothing new for quiet streams, and all hitting the same partition for the biggest stream. Latency is half the poll interval on average, and shortening the interval multiplies the load. Instead, viewers hold one SSE or WebSocket connection to a gateway, and comments are pushed only when they exist, so cost scales with comments displayed, not with viewers times seconds.

The trap: Viewers polling the database for new comments.

**Q (High): A stream has 5 million viewers and 50,000 comments a second. What does each viewer see?**

Answer: About 10–20 comments a second, not 50,000. All 50,000 are stored, but the stream's dispatcher samples a display stream every 500 ms: creator, moderator and paid comments always, then high-quality comments, then a random sample to fill the budget. Each batch goes out as one frame, so a viewer gets two frames a second. Reactions are aggregated into counts. The author always sees their own comment through a client-side echo. Delivering everything would be 250 billion messages a second, and nobody could read it.

The trap: Sending every comment to every viewer of a million-viewer stream.

**Q (High): How does a comment get from the comment service to viewers on 1,500 gateways?**

Answer: The comment service appends it to Kafka, keyed by stream, and returns `201` once the append is acknowledged; a store writer copies it to the database. The dispatcher that owns the stream's partition adds it to the next frame and sends that frame once to each gateway subscribed to the stream. Gateways subscribe when their first local viewer joins a stream and unsubscribe when the last leaves, with a lease so crashed gateways drop out. Each gateway writes the pre-serialised frame to its local sockets. A comment on a stream with 12 viewers reaches at most 12 gateways.

The trap: Broadcasting every comment to every gateway, or sending one message per viewer through a central broker.

**Q (High): Should all viewers of a stream connect to the same server, so comments only go to one place?**

Answer: No. It works for small streams but puts the biggest stream's 5 million connections and 10 million frames a second on one machine, and rebalancing can't help, because the load is a single stream. Place connections by load (least connections). The big stream's viewers end up spread over all gateways, a few thousand each, and subscriptions make sure every gateway with viewers gets one copy of each frame.

The trap: Putting every viewer of a popular stream on one server.

**Q (High): A viewer's connection drops for 20 seconds. What happens when it reconnects?**

Answer: The client reconnects with jittered backoff and sends its last sequence number (SSE does this with `Last-Event-ID`). The gateway subscribes to the stream if needed and checks its recent buffer (its own memory, or Redis if it didn't carry the stream yet): if the gap is small, it replays the missing frames. If it's large, it sends the latest 50 comments with a reset marker. Clients drop frames they've already seen by `seq`, and repeated comments by `comment_id`. For live comments, the recent tail matters more than completeness, and the full history remains in storage for the replay.

The trap: No catch-up at all, or replaying minutes of stale comments that bury the live conversation.

**Q (Medium): How do you rate-limit comments?**

Answer: Per user, with a token bucket in Redis (say one comment every 2 seconds, burst of 3), checked atomically. Per stream, creators can turn on slow mode, which is a `SET key NX EX 30` per user per stream, returning `429` with `Retry-After` if the key exists. Followers-only mode stops raids. Rate limits protect the write path and stop one user from flooding a stream, while sampling handles crowds that are legitimately large.

The trap: No per-user limits, so a script can fill a stream, or check-then-set races in the limiter.

**Q (Medium): A toxic comment was displayed and is then removed by a moderator. How do viewers stop seeing it?**

Answer: The delete goes on a moderation topic to the stream's dispatcher, which puts a `delete` event with the comment ID in the next frame. Clients remove the comment from the pane; the recent buffer is rewritten without it, so joiners never see it; the stored comment's status changes to hidden for replay. Fast synchronous filters (bans, blocklists, a model with a strict timeout) stop most bad comments before display, and shadow-banning shows spammers their own comments only.

The trap: Moderation that only blocks new comments, leaving displayed ones in clients and catch-up buffers.

**Q (Medium): A user posts on a huge stream and never sees their comment. What went wrong, and how do you fix it?**

Answer: Their comment was stored but not sampled into the display stream. The client should echo the user's own comment as soon as the POST returns `201`, whatever the sampling decision, marked as theirs. Otherwise users assume posting failed and retry, adding load. The idempotency key ensures a retried POST doesn't store a duplicate.

The trap: Applying display sampling to the author's own comment.

**Q (Medium): A million viewers tap the heart button. How do you deliver reactions?**

Answer: Never one message per tap. Taps are counted per stream in local counters (at the comment service or gateways), flushed to the dispatcher every second, and sent as aggregated counts in each frame: `{ heart: 1840, wow: 220 }`. Clients animate in proportion. It's the same pattern as sharded counters: many cheap local increments, one periodic merge.

The trap: Fanning out every individual reaction to every viewer.

**Q (Medium): You deploy a new gateway version. What happens to 70,000 viewers on each gateway?**

Answer: Drain gateways gradually: stop sending new connections to one, then ask its clients to reconnect over a minute or so, with jitter. Clients back off exponentially with jitter on any disconnect. Reconnects land on other gateways, resubscribe and catch up from those gateways' in-memory buffers (or one Redis read per gateway and stream), so neither a single Redis key nor the comment store sees the spike.

The trap: Restarting all gateways at once, so millions of clients reconnect in the same second.

**Q (Low): How do comments work on the replay after the stream ends?**

Answer: Every comment was stored with its offset into the video, partitioned by stream and 5-minute bucket. The player fetches comments a minute at a time by offset range and shows them in sync with playback. To make the replay match what live viewers saw, store which comments were displayed and replay that subset; otherwise show all, or the most-liked.

The trap: Storing only wall-clock timestamps, which don't line up with the video when it's trimmed or seeked.

## Mid vs Senior vs Staff

- **Mid-level:** WebSockets or SSE instead of polling; a pub/sub channel per stream; comments stored in a database; basic rate limiting.
- **Senior:** a gateway tier placed by load with per-stream subscriptions and one copy per gateway; store-then-push through Kafka with a per-stream dispatcher; sampling, batching and aggregated reactions for huge streams; sequence numbers with recent-tail catch-up; layered moderation with delete events.
- **Staff:** frames the display budget as a product decision and designs priorities, the author's echo and personal exceptions; plans reconnect storms, deploy drains and dispatcher failover; separates the completeness of storage from the deliberate incompleteness of the live view; sizes relays and regional fan-out for growth.

## Self-Assessment

- [ ] Explain why polling fails at this scale, with numbers.
- [ ] Design gateway placement and per-stream subscriptions with one copy per gateway.
- [ ] Size naive fan-out on the largest stream and design sampling and batching to fix it.
- [ ] Implement per-user rate limits and slow mode.
- [ ] Define ordering, join and reconnect behaviour with sequence numbers and a recent buffer.
- [ ] Layer moderation before and after display, including deletes that reach clients.

## Links

- **Reuses:** [5.12 Pub-sub and Kafka](../phase-05-building-blocks/12-pub-sub-and-kafka.md), [5.13 Rate limiter](../phase-05-building-blocks/13-rate-limiter.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md), [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md)
- **Next:** [11.21 Google Docs](21-google-docs.md)
