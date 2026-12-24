# 4.5 Worked examples

## Quick Reference

| Example | What the numbers drove |
|---|---|
| URL shortener | Key length; partitioning from day one; a cache for ~350K redirects/s at peak |
| Twitter timeline | Why fan-out-on-write beats fan-out-on-read for most users; the celebrity exception |
| YouTube storage | Petabytes a day of uploads; ~100 Tbps of egress makes a CDN a necessity, not a luxury |
| Chat service | Why message storage and online-presence have very different scaling needs |

## What Is This?

Four full, start-to-finish estimates, each applying 4.1–4.4's tools to a concrete problem, with the emphasis on what each number actually *decided* — not the number for its own sake. An estimate that doesn't change any design decision wasn't worth doing; these four are chosen because each one's numbers directly justify a specific, otherwise-arguable design choice.

## Why Does It Exist?

Reading the individual estimation topics (latency numbers, traffic, storage, server count) in isolation doesn't build the muscle of actually running one end-to-end under time pressure, deciding what to round, and connecting the final number back to a design choice. These worked examples are the rehearsal for that — each shows the full chain from a vague prompt ("design a URL shortener") to a specific number that settles a specific, otherwise-debatable question.

**Check yourself:** Before reading on, what's the one number you'd want first if asked to design a URL shortener — and what design question would it answer?

## How It Works

Each example runs the same chain: state assumptions, turn them into per-second rates and stored bytes, compare those with what one machine handles (4.1), and read off the decision.

```mermaid
graph LR
  A["Assumptions: users, actions, sizes"] --> B["Rates: ÷ 86,400, × peak factor"]
  A --> C["Storage: size × count × retention × replicas"]
  B --> D["Compare with one machine (4.1)"]
  C --> D
  D --> E["Decision: partition, cache, CDN, split stores"]
```

### URL shortener

**Question the numbers need to answer**: how big does the short-code key space need to be, and does a single database suffice?

- Assume 100 million new URLs shortened per day, retained for 5 years, and about 100 redirects per new URL.
- Writes: 100,000,000 ÷ 86,400 ≈ 1,160/s average, ~3,500/s at a 3x peak. Reads: 100x that, ~115,000/s average and ~350,000/s at peak.
- Total URLs over 5 years: 100,000,000 × 365 × 5 ≈ 182.5 billion.
- A base62 code (a-z, A-Z, 0-9) of length 7 gives 62^7 ≈ 3.5 trillion possible codes — comfortably more than 182.5 billion needed, with huge headroom for collisions/retries (5.8 covers ID generation strategies in depth). Length 6 gives about 57 billion, which runs out in under two years at 36.5 billion a year.
- Storage: each record is small (short code + long URL + metadata, say ~500 bytes) → 182.5 billion × 500 bytes ≈ ~91 TB raw, ×3 replication ≈ ~275 TB. That's more than one database server should hold, so the data is partitioned by short code (6.8). Every query is a lookup by key, so it partitions cleanly.
- Cache: 350,000 redirects a second is far beyond what one database serves (4.1). With a cache (5.10) on the redirect path and a 90% hit rate, the database sees about 35,000 reads a second at peak, spread across the partitions.

**What the numbers drove**: a 7-character base62 code (6 runs out, 8 is wasted), partitioning by key from the start because 275 TB won't fit on one server, and a cache on the redirect path because that's where 99% of the requests are. 11.1 builds the full design on these numbers.

### Twitter-style timeline

**Question the numbers need to answer**: should a user's timeline be assembled at write time (fan-out-on-write) or read time (fan-out-on-read)?

- Assume 200 million daily active users, average 200 followers each, average 2 posts/user/day.
- Posts/day: 200,000,000 × 2 = 400,000,000.
- Timeline reads: assume each user loads their timeline 10 times a day → 2 billion loads/day ≈ 23,000/s average, ~70,000/s at peak.
- Fan-out-on-write: each post is pushed into every follower's timeline cache at write time. Total fan-out writes/day ≈ 400,000,000 posts × 200 followers ≈ 80 billion timeline insertions/day ≈ 930,000/s average, ~2.8 million/s at peak. Each is a cheap append to a cached list; at about 100,000 operations a second per cache node, that's roughly 30 nodes of insert capacity at peak, before replicas. Each timeline load is then one read of a pre-built list.
- Fan-out-on-read: each load fetches recent posts from ~200 followed accounts and merges them, so 70,000 loads/s × 200 ≈ 14 million lookups/s at peak, about 5x the fan-out-on-write cost, and all of it on the user's latency path.
- Timeline cache size: 200 million users × 800 post IDs × 8 bytes ≈ 1.3 TB — a cache cluster of a few dozen nodes (4.4).
- The celebrity exception: a user with 50 million followers posting means that single post triggers 50 million fan-out writes at once. Even with 1 million inserts a second set aside for it, delivery takes about 50 seconds, and other users' posts queue behind it. The common fix is a hybrid: fan-out-on-write for ordinary users, fan-out-on-read (merge the celebrity's posts into a follower's timeline only when that follower actually loads their timeline) for accounts above a follower-count threshold, a tunable cutoff such as 100,000 followers.

**What the numbers drove**: fan-out-on-write is the right default — about 2.8 million cheap inserts a second against 14 million lookups a second for fan-out-on-read, with reads kept to one cache lookup — but the numbers also reveal exactly why a pure fan-out-on-write design breaks for celebrity accounts, justifying the hybrid approach rather than treating it as premature optimization.

### YouTube storage

**Question the numbers need to answer**: how much storage is actually needed, once multiple resolutions and replication are accounted for, and does that change the CDN decision?

- Assume 500 hours of video uploaded per minute (YouTube's own figure from 2019; probably higher now) and an average original-quality bitrate of ~5 Mbps.
- Storage for original uploads per day: 500 hours/min × 60 min/hour × 24 hours/day = 720,000 hours/day of video; at 5 Mbps ≈ 0.625 MB/sec → 0.625 × 3600 ≈ 2.25 GB/hour of video → 720,000 × 2.25 GB ≈ ~1.62 PB/day just for original-quality uploads.
- Multiple resolutions: serving viewers at different qualities (240p through 4K) means transcoding into several versions, each stored — commonly 5-6 resolution variants, which can roughly double to triple total stored bytes per video beyond the original (lower resolutions are smaller, but they add up, and the original plus several derived versions together exceed any single version alone).
- Replication and redundancy multiply this further (3x or via erasure coding, 3.3) — so the raw daily figure above easily multiplies several-fold again before it's the actual provisioned storage number.
- Egress: assume 1 billion hours watched a day (YouTube's 2017 figure) at an average delivered bitrate of ~2.5 Mbps, since many views are on phones at lower resolutions. 2.5 Mbps ≈ 1.1 GB/hour → ~1.1 EB/day ≈ 13 TB/s ≈ 100 Tbps. That's about 700x the upload volume.

**What the numbers drove**: petabytes a day of new bytes means distributed object storage with old, rarely watched videos moved to cheaper tiers. The egress figure is what makes a CDN (5.7) a necessity rather than a performance nicety: 100 Tbps would saturate about 4,000 servers' 25 Gbps network interfaces, and even at one cent per GB, 1.1 EB a day is about $11 million a day. Views are heavily skewed toward popular videos, so edge caches close to viewers serve most of those bytes.

### Chat service

**Question the numbers need to answer**: do message storage and "who's online right now" need the same kind of system, or different ones?

- Assume 50 million daily active users, each sending an average of 40 messages/day, average message size ~100 bytes.
- Messages/day: 50,000,000 × 40 = 2,000,000,000 ≈ 23,000 writes/s average, ~70,000/s at a 3x peak. That's beyond one Postgres primary's thousands to tens of thousands of writes a second (4.1), so messages go to a store partitioned by conversation ID.
- Storage/day: 2,000,000,000 × 100 bytes = 200 GB/day raw, about 365 TB over 5 years and ~1.3 PB with replication and indexes (4.3) — a write-heavy workload of small records, well suited to a database optimized for high write throughput (a wide-column or log-structured store), not unlike 5.6's key-value/LSM discussion.
- Presence (who's online right now): a much smaller total dataset (one small record per currently-connected user, not per message — maybe tens of millions of live connections at peak, each needing only a boolean/timestamp-sized piece of state), but with an extremely high *update* rate (every connect, disconnect, and periodic heartbeat updates presence) and a requirement for very low-latency reads, since "is my friend online" needs to feel instant. At 20 million connected users heartbeating every 30 seconds, that's about 670,000 updates a second on about 2 GB of state (20 million × ~100 bytes): tiny in memory, about 7 cache nodes' worth of writes at 100,000 operations a second each.

**What the numbers drove**: message storage and presence have almost opposite profiles — message storage is large, append-heavy, and durability-critical (losing messages is unacceptable), while presence is small, extremely update-heavy, and tolerant of being wrong for a few seconds (session/connection state, not a system of record). The numbers justify architecting them as two separate subsystems (e.g. a durable message store plus an in-memory, possibly eventually-consistent presence service) rather than forcing one data store to serve both well.

**Check yourself:** In the Twitter timeline example, what specific number (not just "lots of followers") is what actually breaks a pure fan-out-on-write design?

## Trade-offs

Every one of these examples could be estimated with different assumed inputs (different DAU, different retention, different average payload sizes) and get a different absolute number — that's expected and fine. What should stay stable across reasonable input assumptions is which *design decision* the estimate points toward (shard or not yet, fan-out-on-write or hybrid, CDN-necessary or optional, unified or split data stores). An estimate whose conclusion flips wildly with small input changes is a sign the underlying design decision wasn't actually robust, and deserves a second look rather than just re-running the numbers.

## Gotchas

- Estimates that don't change any decision — if the final number doesn't make an otherwise-open design question concrete (shard or not? cache or not? one store or two?), the estimate wasn't worth the time spent on it in an interview.
- Spending more than about five minutes — a back-of-the-envelope estimate is meant to be fast and rough; grinding on precision past the point of diminishing returns burns interview time that's needed for the actual design discussion the estimate was meant to inform.
- Refusing to round — insisting on exact multiplication/division instead of convenient round numbers (e.g. treating 86,400 as ~100,000, or 1024 as 1000) slows down the arithmetic for a precision gain that essentially never changes the resulting design decision.

**Check yourself:** If two different reasonable sets of input assumptions for the same estimate lead to wildly different design conclusions, what does that suggest about the design itself?

## Interview Questions

**Q (High): Walk through estimating whether a URL shortener's short codes need to be 6, 7, or 8 characters, and what that choice depends on.**

Answer: Estimate total URLs needed over the system's planned retention window (e.g. 100 million/day × 365 × 5 years ≈ 182.5 billion), then compare against the key space each code length provides: base62 at length 6 gives ~56.8 billion (used up in under two years at 36.5 billion a year), length 7 gives ~3.5 trillion (comfortably larger, with large headroom), length 8 gives ~218 trillion (needlessly large for this scale). 7 characters is the right choice here — long enough to comfortably exceed total demand with headroom for retries on collision, short enough not to waste space needlessly.

The trap: picking a code length by intuition ("8 feels safe") instead of deriving it from an actual total-URL estimate and the key space each length actually provides.

**Q (High): Why does a pure fan-out-on-write design break down for a celebrity account, and what number exposes this?**

Answer: Fan-out-on-write pushes each post into every follower's timeline at write time — for an average user with a few hundred followers, that's a small, manageable number of writes per post. A celebrity account with tens of millions of followers turns a single post into tens of millions of fan-out writes concentrated in one burst — a spike orders of magnitude larger than the system's typical per-post fan-out cost, which can overwhelm the fan-out pipeline even if it handles ordinary posts fine. The number that exposes this is follower count ÷ fan-out throughput, which gives delivery time: 50 million followers at about 1 million inserts a second is about 50 seconds for one post, with every other post queued behind it. Systems set a cutoff, such as 100,000 followers, and above it switch the account to fan-out-on-read, merging its posts when a follower loads their timeline.

The trap: dismissing the celebrity case as a rare edge case not worth designing for, when it's actually a predictable, numerically-identifiable threshold that a real system will hit regularly given enough users.

**Q (High): The interviewer says "let's do some estimation". How long do you spend, and what do you compute?**

Answer: Two to five minutes, and only the numbers that decide something in this design. Before calculating, say which decisions are open: does the data fit on one machine, does the write rate need sharding, how big is the cache, is bandwidth a cost problem? Then compute just those: usually peak read and write QPS, total storage over a few years, and one of cache size or bandwidth. Round aggressively, say each result out loud with the decision it supports ("30K writes per second at peak, so one Postgres primary is not enough; we'll partition"), and move on. If the interviewer wants more detail, they'll ask.

The trap: spending more than about five minutes. Estimation that runs to ten minutes takes time from the deep dives, where the stronger signal comes from.

**Q (Medium): For a video platform, why does storing multiple resolutions of every video matter more to the total storage estimate than it might first appear?**

Answer: Serving viewers well requires multiple resolution/quality variants of each video (commonly 5-6, from low-bandwidth mobile quality up to high resolution), each stored as its own file — so total stored bytes per video is the sum across all variants, not just the original upload. Combined with replication/redundancy multiplying that total again, the effective storage requirement per video can be several times the raw original-upload size alone, which matters enormously at the scale of millions of uploads.

The trap: estimating video storage using only the original upload's size, missing that the transcoded variants needed to actually serve viewers well add substantially more total storage than the original by itself.

**Q (Medium): Why might a chat application's message storage and presence (online status) systems reasonably use two completely different kinds of data stores?**

Answer: Message storage is large-volume, append-heavy, and durability-critical — losing a message is a real correctness failure, which calls for a persistent, replicated store optimized for high write throughput of small records. Presence is comparatively tiny in total data size but has an extremely high update rate (every connect/disconnect/heartbeat) and only needs to be roughly, momentarily correct — being wrong about someone's online status for a couple of seconds is a non-issue, unlike losing a message. These very different durability and consistency requirements, revealed by estimating each workload's actual shape, justify architecting them as separate subsystems rather than forcing one store to serve both adequately.

The trap: assuming "it's all part of the same chat feature" implies it should live in the same data store, when the two workloads' numbers reveal fundamentally different requirements.

**Q (Medium): Why round 86,400 to 100,000 and 2.5 to 3? Isn't that sloppy?**

Answer: Estimation is for orders of magnitude. The inputs, like users, actions per user and object sizes, are guesses accurate to within 2x at best, so carrying four significant figures through the arithmetic adds precision the inputs don't have, and costs time and arithmetic errors. Round to one significant figure or a convenient power of ten, say you're rounding, and keep the roundings from all going in the same direction. A result of "about 10,000 writes per second" drives the same decision as 11,574.

The trap: refusing to round, doing long division at the whiteboard. It's slow, error-prone, and signals that you don't know which precision matters.

**Q (Low): Why is "the estimate didn't change any decision" treated as a sign the estimate wasn't worth doing?**

Answer: The entire purpose of a back-of-the-envelope estimate in a design interview is to settle an otherwise-debatable question with a concrete number — whether to shard, whether a cache is needed, whether a single data store suffices. If the final number doesn't actually move any of those decisions (the answer would have been the same either way), the time spent deriving it added rigor-theater without informing the design, and that time would have been better spent directly on the design discussion itself.

The trap: running an estimate as a box-checking ritual ("I should do some math here") rather than identifying, up front, which specific design question the estimate is meant to resolve.

## Self-Assessment

- [ ] I can run a full estimate (traffic → storage/bandwidth → server count) for a new problem within about five minutes.
- [ ] I can state, for each of these four examples, the one design decision the estimate's final number actually settles.
- [ ] I can recognize when an estimate in progress isn't pointed at any real decision, and redirect it.
- [ ] I can round aggressively during an estimate without apologizing for the imprecision.

## Links

- **Builds on:** [4.4 Memory and server count](04-memory-and-server-count.md)
- **Used in:** [11.1 TinyURL](../phase-11-design-problems/01-tinyurl.md)
- **Next:** [5.1 From one server to millions](../phase-05-building-blocks/01-from-one-server-to-millions.md)
