# 11.3 Twitter

## Quick Reference

| | |
|---|---|
| Core problem | Deliver each user a home timeline of recent tweets from everyone they follow, at a read rate far above the write rate |
| Home timeline | Hybrid fan-out: push tweet IDs into followers' capped timelines in Redis for ordinary accounts; pull celebrities' recent tweets at read time and merge |
| Tweet IDs | Snowflake: 64-bit, time-ordered, generated on each server with no coordination, so "sort by ID" means "sort by time" and cursors are just IDs |
| Tweet storage | Tweets sharded by tweet ID (even writes and reads); a separate per-user index of tweet IDs sharded by user ID; hot tweets served from caches |
| Search and trends | A real-time inverted index fed from Kafka, partitioned by time and sharded by tweet ID; trends from windowed counts compared with a baseline |
| Biggest traps | Fan-out on write for celebrities; sharding by user ID without discussing hot shards; building each timeline from scratch on every request |

## What's Being Tested

Twitter is the canonical read-heavy social problem, and interviewers use it to see whether you can reason about **where work happens**. Posting a tweet is cheap; showing 250 million people a personalized, fresh timeline several times a day is not. The core of the interview is the fan-out decision (10.4), and the follow-ups almost always go to the edges of it:

- **Skew.** Follower counts follow a power law. One account with 100 million followers breaks any design that treats it like an average one. The interviewer wants to hear "celebrity" before they have to say it.
- **IDs and sharding.** How tweets are identified, ordered and spread across machines, and what happens when one user or one tweet gets far more traffic than any other (10.3).
- **Precomputation as caching.** A home timeline is a cache: a derived view that can be lost and rebuilt. Candidates who treat it as the source of truth, or who don't precompute at all, both miss the point.

Search and trending are usually brief second-half topics. They check that you know an inverted index and stream processing exist and where they plug in, not that you can design Lucene.

## Try It First

Attempt this in 45 minutes before reading on: design the core of Twitter. Users post short tweets, follow other users, and see a home timeline of tweets from the accounts they follow, newest first. Some accounts have over 100 million followers. If time allows, cover search and trending topics.

## Requirements

### Functional

- Post a tweet: up to 280 characters, optionally with media attached and optionally as a reply or retweet.
- Follow and unfollow users.
- **Home timeline:** tweets from followed accounts, newest first, paginated by scrolling.
- **User timeline:** one user's own tweets, newest first.
- Like and retweet, with counts shown on each tweet.
- Search tweets by keyword and hashtag; show trending topics.

### Non-functional

- 250 million daily active users; 500 million tweets per day.
- Home timeline p99 under 200 ms on the read path; it's the most-used screen.
- A new tweet should appear in followers' timelines within about 5 seconds for ordinary accounts. A minute is acceptable for the largest accounts.
- High availability for reads; timelines can be eventually consistent. Missing a tweet for a few seconds is fine; losing one is not.
- Tweets are durable once acknowledged.

### Out of scope

- The ranking model for a "For you" timeline (11.4 covers ranked feeds); this design returns a chronological timeline that a ranker could later consume.
- Direct messages (11.6), notifications (11.11), ads and analytics.
- Media processing in depth (11.5 covers the image pipeline); tweets here just reference media IDs.

## Estimation

**Writes.**

- Tweets: 500M/day ÷ 86,400 ≈ 5,800/s on average. Peaks around big live events reach several times that: plan for 20,000/s, and know that records of over 100,000 tweets per second have been reported.
- Likes and retweets are an order of magnitude more frequent than tweets: assume 5 billion engagements a day ≈ 58,000/s.

**Reads.**

- 250M DAU × 10 home-timeline loads a day = 2.5 billion loads/day ≈ 29,000/s on average, around 100,000/s at peak.
- Each load returns about 20 tweets, so 2 million tweet hydrations per second at peak, almost all from cache.

**Fan-out.** With an average of 200 followers per tweet (weighted by who actually tweets), pure fan-out on write is 5,800 × 200 ≈ 1.2 million timeline inserts per second on average, several million at peak. That's large but horizontal: it's pipelined writes into a sharded in-memory store, done asynchronously. The skew is the real issue: one tweet from a 100-million-follower account is 100 million inserts, as much work as 500,000 average tweets.

**Storage.**

| | Size | Per day | Per year |
|---|---|---|---|
| Tweet row (text, IDs, metadata, indexes) | ≈1 KB | 500 GB | ≈180 TB |
| Media | separate, in a blob store behind a CDN | tens of TB | petabytes |
| Follow graph | ≈ 250M active × 400 edges × 2 directions × 16 bytes | – | ≈3 TB |
| Home timeline cache | 250M users × 800 entries × ≈100 bytes in a Redis sorted set | – | ≈20 TB RAM, ≈60 TB with 3 replicas |

The timeline cache is the expensive part. Each entry's payload is only about 24 bytes (tweet ID, author ID, flags), but a Redis sorted set with more than a hundred or so members switches from its compact encoding to a skiplist plus a hash table, which costs roughly 80–100 bytes per entry. Counting only the payload would understate memory by about four times. This is why timelines are capped at a few hundred entries, store only IDs and exist only for active users. It's also why a large deployment may store them as compactly encoded capped lists, or in a purpose-built store, to get back toward the payload size.

**Bandwidth.** 100,000 loads/s × 20 tweets × ≈1 KB of JSON ≈ 2 GB/s of API responses at peak, before media. Media dominates bandwidth by far and is served from a CDN.

## Storage Schema

Several stores, each matched to one access pattern:

**Tweets** — a sharded key-value or wide-column store (Manhattan at Twitter; Cassandra, DynamoDB or sharded MySQL elsewhere), sharded by `tweet_id`:

| Column | Type | Notes |
|---|---|---|
| `tweet_id` | int64, primary key | Snowflake ID: time-ordered |
| `author_id` | int64 | |
| `text` | string (≤280 chars, ≤1,120 bytes UTF-8) | |
| `media_ids` | list of int64 | point to the media service |
| `reply_to_tweet_id`, `quote_of_tweet_id`, `retweet_of_tweet_id` | int64, nullable | |
| `created_at` | timestamp | redundant with the ID, kept for convenience |
| `deleted` | bool | soft delete; hydration filters it |

**User timeline index** — sharded by `author_id`, clustered by `tweet_id` descending (a wide-column partition per author):

| Partition key | Clustering key | Value |
|---|---|---|
| `author_id` | `tweet_id` DESC | flags (reply? retweet?) |

This answers "a user's tweets, newest first" from one partition, without scatter-gather over the tweet shards.

**Follow graph** — two tables, so both directions are single-partition reads:

| Table | Partition key | Clustering key |
|---|---|---|
| `followers` | `user_id` | `follower_id` |
| `following` | `user_id` | `followee_id` |

Both are written on every follow and unfollow (an idempotent pair of writes, retried until both succeed). A user's follower and following counts are cached counters.

**Engagements** — `likes(tweet_id, user_id)` with a unique key (a user likes a tweet once) plus a reverse table `user_likes(user_id, tweet_id)` for "tweets I liked". Counts are kept separately as sharded counters (5.18).

**Home timelines** — Redis (or a purpose-built cache), sharded by `user_id`: a sorted set or list of up to 800 entries of `(tweet_id, author_id, retweet_of?)`. Derived data, rebuildable at any time.

**Caches** — a tweet cache (`tweet_id` → hydrated tweet), a user cache (profiles) and a per-celebrity recent-tweets list, all in Memcached or Redis with replicas for hot keys.

## High-Level Design

```mermaid
graph LR
  C[Clients] --> GW[API gateway]
  GW --> TW[Tweet service]
  GW --> TL[Timeline service]
  GW --> SG[Social graph service]
  GW --> SR[Search service]
  TW --> ID[Snowflake ID generator<br/>in-process]
  TW --> TS[(Tweet store<br/>sharded by tweet_id)]
  TW --> UT[(User timeline index<br/>sharded by author_id)]
  TW --> K[[Kafka: tweet events]]
  K --> FO[Fan-out workers]
  FO --> SG
  FO --> HT[(Home timelines<br/>Redis, by user_id)]
  K --> IX[Search indexers] --> SI[(Real-time index)]
  K --> TR[Trend counters] --> TT[(Trends)]
  TL --> HT
  TL --> CEL[(Celebrity recent tweets<br/>cache)]
  TL --> TC[(Tweet cache)]
  TC -. miss .-> TS
  SR --> SI
```

**Write path (post a tweet):**

1. The tweet service assigns a Snowflake ID, writes the tweet to the tweet store and appends the ID to the author's user-timeline partition. Those two writes make the tweet durable and visible on the author's profile.
2. It publishes a `TweetCreated` event to Kafka (via the outbox pattern, 8.9, so the event can't be lost if the service crashes between the write and the publish) and returns to the client.
3. Fan-out workers consume the event. For an ordinary author, they page through the follower list and push the tweet ID into each active follower's home timeline. For a celebrity, they do nothing; the tweet is read at timeline time instead.
4. Search indexers and trend counters consume the same event independently.

**Read path (home timeline):**

1. The timeline service reads the user's precomputed timeline from Redis.
2. It fetches recent tweets from each celebrity the user follows (a short list, from a hot cache).
3. It merges both lists by tweet ID (equivalent to time), takes a page, and hydrates tweets, authors and counts from caches in a multi-get, dropping deleted tweets and blocked or unfollowed authors.

## API Design

```
POST /v1/tweets
  headers: Idempotency-Key: <uuid>
  body: { "text": "...", "media_ids": [..], "reply_to": "1850...", "quote_of": null }
  201: { "tweet_id": "1850392847561234432", "created_at": "..." }

GET /v1/timelines/home?limit=20&max_id=<tweet_id>
  200: { "tweets": [ { "id": "...", "author": {...}, "text": "...", "media": [...],
                        "counts": { "likes": 1204, "retweets": 87, "replies": 33 },
                        "viewer": { "liked": false, "retweeted": false } } ],
         "next_max_id": "1850392847561230000" }

GET /v1/users/{user_id}/tweets?limit=20&max_id=<tweet_id>
POST   /v1/users/{user_id}/followers          (follow; caller is the follower)
DELETE /v1/users/{user_id}/followers/me       (unfollow)
PUT    /v1/tweets/{tweet_id}/likes/me          (idempotent like)
DELETE /v1/tweets/{tweet_id}/likes/me
POST   /v1/tweets/{tweet_id}/retweets
GET /v1/search?q=...&max_id=...
GET /v1/trends?location=<id>
```

- **Pagination uses `max_id`, not offsets** (8.1). Because Snowflake IDs are time-ordered, "the next page" is "tweets with an ID below the last one I saw", which stays correct while new tweets arrive at the top. An offset would shift every time a tweet is inserted, showing duplicates and skipping tweets. A `since_id` parameter fetches "new tweets above the newest I have" for pull-to-refresh.
- **Likes are `PUT`/`DELETE` on a sub-resource**, so they're naturally idempotent: liking twice is the same state as liking once.
- **IDs are strings in JSON.** 64-bit integers exceed JavaScript's safe integer range (2^53), so clients would silently corrupt them as numbers.

## Detailed Design

### Tweet IDs: Snowflake

Tweets need IDs that are unique across thousands of servers, generated without a central bottleneck at 20,000+ per second, compact (64-bit) for indexes and timeline entries, and **sortable by time**, so timelines can be merged and paginated by ID alone. Snowflake (5.8) does all four:

```
| 1 bit unused | 41 bits: ms since custom epoch | 10 bits: machine ID | 12 bits: sequence |
```

- 41 bits of milliseconds lasts about 69 years from a chosen epoch.
- 10 bits of machine ID allows 1,024 generators; each is assigned a unique ID at startup (from ZooKeeper or etcd, or from configuration).
- 12 bits of sequence allows 4,096 IDs per millisecond per generator: over 4 million per second per machine.

```typescript
const EPOCH = 1288834974657n; // a fixed custom epoch, in ms
const MACHINE_BITS = 10n, SEQ_BITS = 12n;
const MAX_SEQ = (1n << SEQ_BITS) - 1n;

export class Snowflake {
  private lastMs = -1n;
  private seq = 0n;
  constructor(private readonly machineId: bigint) {
    if (machineId < 0n || machineId >= 1n << MACHINE_BITS) throw new Error("bad machine id");
  }

  next(): bigint {
    let now = BigInt(Date.now());
    if (now < this.lastMs) {
      // Clock moved backwards (NTP step). Wait it out if small; refuse if large,
      // because issuing IDs now could duplicate ones already handed out.
      if (this.lastMs - now > 5n) throw new Error("clock moved backwards; refusing to issue IDs");
      now = this.waitUntil(this.lastMs);
    }
    if (now === this.lastMs) {
      this.seq = (this.seq + 1n) & MAX_SEQ;
      if (this.seq === 0n) now = this.waitUntil(this.lastMs + 1n); // 4,096 used this ms
    } else {
      this.seq = 0n;
    }
    this.lastMs = now;
    return ((now - EPOCH) << (MACHINE_BITS + SEQ_BITS)) | (this.machineId << SEQ_BITS) | this.seq;
  }

  private waitUntil(ms: bigint): bigint {
    let now = BigInt(Date.now());
    while (now < ms) now = BigInt(Date.now());
    return now;
  }
}
```

Properties to state in an interview:

- **Roughly, not strictly, time-ordered.** IDs from different machines within the same millisecond, or from machines with slightly skewed clocks, can be out of order by a few milliseconds. For a timeline that's irrelevant; for anything needing a strict global order, it isn't enough (7.3).
- **Clock going backwards is the dangerous failure.** If NTP steps a clock back, the generator could reissue IDs. The usual handling is to wait if the step is small and refuse to issue IDs (failing the request, so the server is taken out of rotation) if it's large.
- **The alternatives fail on one property each:** auto-increment is a central bottleneck and leaks volume; UUIDv4 is 128-bit and random (no ordering, poor index locality); UUIDv7 is ordered but 128-bit, doubling the size of every timeline entry.

### Storing tweets: sharding choices

At 180 TB a year and tens of thousands of writes per second, the tweet store must be sharded (6.8). The shard key decides which queries are cheap and where hot spots appear. The three candidates:

| Shard key | Writes | "Get tweet by ID" | "User's tweets" | Hot spots |
|---|---|---|---|---|
| `author_id` | Spread by author | Needs author ID, or a lookup | One shard: cheap | A celebrity's shard gets their tweets' reads; prolific accounts make shards uneven in size |
| `tweet_id` (hashed) | Even | One shard: cheap | Scatter-gather across all shards | None structural; a viral tweet is still one key |
| Time (range on ID) | All current writes hit the newest shard | One shard | Scatter over recent shards | The current shard takes all writes: a guaranteed hot spot |

Sharding by time is out: every new tweet goes to one shard. Sharding by `author_id` looks attractive because the user timeline becomes a single-shard query, but it ties a celebrity's read traffic and an account's whole history to one shard. When a celebrity tweets, millions of followers' timeline hydrations hit that shard within seconds.

The common design uses **both keys, for different data:**

- **Tweets, sharded by a hash of `tweet_id`.** Writes and point reads spread evenly, and the bulk of the data is balanced. Hydration, the dominant read (2 million tweet lookups per second), is a multi-get by tweet ID, served almost entirely from the tweet cache.
- **The user timeline index, sharded by `author_id`.** Small entries (tweet IDs), so even a prolific account's partition is modest, and "user's tweets" is one partition read followed by a multi-get by ID.

**Hot shards still happen, and they're handled above the store, not by re-sharding:**

- **Celebrity tweets are read-hot, not write-hot.** A celebrity tweets a few times a day; the problem is that millions of people read each tweet within minutes. The tweet cache absorbs it, with hot keys replicated across several cache nodes and an in-process cache on timeline servers for the hottest few thousand tweets (10.3).
- **A celebrity's recent-tweets list**, read by every follower's timeline merge, is kept in its own small cache entry, replicated widely, and refreshed when they tweet.
- **Engagement counters on a viral tweet are write-hot.** Thousands of likes per second on one tweet can't be one row updated in place. They use sharded counters: N sub-counters per tweet, a random one incremented per like, summed on read and cached (5.18).

### The home timeline: hybrid fan-out

This is the core of the problem. The analysis from 10.4, applied to these numbers:

- **Pull (fan-out on read):** each timeline load fetches recent tweets from every followee and merges them. With 100,000 loads per second at peak and an average of 400 followees (heavy users follow thousands), that's 40 million followee lookups per second on the latency-critical path, and each load waits for the slowest of hundreds of parallel fetches.
- **Push (fan-out on write):** each tweet is inserted into every follower's precomputed timeline. Reads become one Redis lookup plus hydration. Writes are about 1.2 million inserts per second on average, asynchronous, batched and horizontally sharded. That works until a 100-million-follower account tweets: 100 million inserts, taking minutes, delaying everyone else's tweets in the same queues.

**The hybrid:** push for accounts below a follower threshold (somewhere around 100,000 to 1 million, tuned by measurement), pull for accounts above it, merged at read time. Since each user follows only a handful of celebrities, the read-time merge adds a few cached lookups, not hundreds.

```mermaid
sequenceDiagram
  participant A as Author (ordinary)
  participant T as Tweet service
  participant K as Kafka
  participant F as Fan-out worker
  participant G as Social graph
  participant R as Redis timelines
  A->>T: POST /tweets
  T->>T: Snowflake ID, write tweet + user timeline
  T->>K: TweetCreated (via outbox)
  T-->>A: 201 (returns before fan-out)
  K->>F: TweetCreated
  F->>G: followers(author), page of 5,000
  G-->>F: follower IDs
  F->>F: drop inactive followers
  F->>R: pipelined ZADD + trim per follower
  Note over F,R: repeat per page, seconds for ordinary accounts
```

The fan-out worker:

```typescript
const CELEBRITY_THRESHOLD = 500_000;
const TIMELINE_CAP = 800;
const ACTIVE_WINDOW_MS = 30 * 86_400_000;

export async function onTweetCreated(ev: TweetCreated): Promise<void> {
  const author = await users.get(ev.authorId);
  if (author.followerCount >= CELEBRITY_THRESHOLD) {
    await celebrityRecent.push(ev.authorId, ev.tweetId); // pulled at read time
    return;
  }
  const entry = encodeEntry(ev.tweetId, ev.authorId, ev.retweetOf); // ~24 bytes
  for await (const page of socialGraph.followers(ev.authorId, { pageSize: 5_000 })) {
    const active = await activity.filterActive(page, ACTIVE_WINDOW_MS);
    const pipe = redis.pipeline();
    for (const followerId of active) {
      // Only extend timelines that exist; a missing one is rebuilt on the user's next visit.
      // Score = the tweet's millisecond timestamp: a Redis score is a double and can't hold a 64-bit ID exactly.
      pipe.zaddIfKeyExists(`tl:${followerId}`, Number(ev.tweetId >> 22n), entry);
      pipe.zremrangebyrank(`tl:${followerId}`, 0, -(TIMELINE_CAP + 1));
    }
    await pipe.exec(); // idempotent: re-adding the same member is a no-op
  }
}
```

Details that matter:

- **Fan-out is asynchronous and idempotent.** The author's request returns as soon as the tweet is stored. Workers can crash and retry a page, and a sorted-set add of the same entry is a no-op, so Kafka's at-least-once delivery doesn't create duplicates (7.6).
- **Separate queues by fan-out size.** Partition fan-out work so a 400,000-follower account's job doesn't sit in front of a thousand 50-follower jobs. Large jobs are split into many page-sized tasks processed in parallel.
- **Skip inactive followers.** A large share of accounts haven't logged in for a month. Fanning out only to timelines that already exist in Redis (or to users active recently) can cut fan-out work and memory by half or more. Returning users get their timeline rebuilt.
- **The author's own timeline is a target too.** The fan-out writes the entry to the author's home timeline as well, and the client shows the new tweet locally straight away, so the author never sees their tweet missing (read-your-writes for the author).
- **Store IDs, not tweets.** Entries carry about 24 bytes of payload; content is hydrated from the tweet cache, so edits, deletions and count changes need no fan-out.

The read path:

```typescript
export async function homeTimeline(userId: bigint, limit = 20, maxId?: bigint): Promise<Page> {
  // Scores are millisecond timestamps (tweetId >> 22), so the cursor must be converted the same way.
  // The score bound is inclusive: tweets from the same millisecond as maxId come back, and the exact
  // ID filter drops the ones already shown, so pages never repeat or skip.
  const maxScore = maxId === undefined ? "+inf" : Number(maxId >> 22n);
  let pushed = await redis.zrevrangeByScore(`tl:${userId}`, maxScore, limit * 2);
  if (pushed === null) pushed = await rebuildTimeline(userId); // key missing: cold or evicted
  pushed = pushed.filter((e) => maxId === undefined || e.tweetId < maxId);

  const celebs = await socialGraph.celebritiesFollowedBy(userId); // cached, usually < 50
  const celebTweets = (await Promise.all(
    celebs.map((c) => celebrityRecent.get(c, { below: maxId, limit })), // hot, replicated cache
  )).flat();

  const merged = mergeDescendingById(pushed, celebTweets).slice(0, limit * 2);
  const hydrated = await hydrate(merged, userId); // multi-get tweets, users, counts, viewer state
  const visible = hydrated.filter((t) =>
    !t.deleted && !blocks.has(userId, t.authorId) && (t.isCelebrity || follows.has(userId, t.authorId)),
  ).slice(0, limit);
  return { tweets: visible, nextMaxId: visible.at(-1)?.id };
}
```

- Fetch about twice the page size, because hydration filters out deleted tweets, blocked authors and authors the user has since unfollowed.
- `rebuildTimeline` is the pull path: fetch the user's followees, read each one's recent tweets from the user-timeline index (in parallel, mostly cached), merge, store the result in Redis and return it. It runs for returning users and after cache loss, which makes the timeline cache safe to lose.

**Retweets** fan out like tweets, with the entry recording both the retweet and the original. Hydration deduplicates: if two followees retweet the same tweet, show it once with "A and B retweeted".

**New follows and unfollows.** On a follow, backfill a few recent tweets from the new followee into the follower's timeline (or let the next read's merge handle it). On an unfollow, don't remove entries from the timeline; filter them at hydration. Fanning out removals costs as much as the original fan-out.

### Why not build each timeline from scratch

The naive design runs "tweets from people I follow, newest first" on every request: a join between the follow graph and tweets, ordered by time. At small scale it's one indexed query. At this scale:

- The data is sharded, so the "join" becomes hundreds of parallel lookups, one per followee, across many shards, then a merge.
- Every load pays it, 100,000 times a second, and the latency is set by the slowest of those lookups.
- Caching the result barely helps. Every user's timeline is different, and it changes whenever anyone they follow tweets, so the hit rate is low and invalidation is constant.

Precomputing moves the cost to the write path, where it's asynchronous, batched and paid once per tweet rather than once per view. Pull remains in the design, but only for the bounded cases it's good at: a handful of celebrities per user and rebuilding timelines for returning users.

### Search

Search over tweets is a real-time inverted index (5.15): term → list of tweet IDs. What makes Twitter's version distinctive is freshness. A tweet must be searchable within seconds, and most queries want recent results.

- **Ingestion:** indexers consume `TweetCreated` from Kafka, tokenize the text (words, hashtags, mentions, normalized URLs, language detection) and add postings to an in-memory segment.
- **Partitioned by time, then sharded:** the newest index segment lives in memory and takes all writes; older segments are immutable, optimized and on disk or SSD. A query for "latest" results searches the newest segments first and stops once it has enough. An archive index of all history is a separate, batch-built cluster.
- **Sharded by tweet ID** within each time partition (document partitioning). Every query fans out to all shards of the relevant partitions and merges top results (scatter-gather). Sharding by term would put "the" or a trending hashtag on one shard, making it a hot spot.
- **Ranking:** recency plus engagement and author signals; the top results by a cheap score per shard, then a re-rank of the merged set.
- **Deletes:** a deleted tweet is filtered at query time against a deleted-IDs set, then dropped when segments are rebuilt.

A relational `LIKE '%keyword%'` query can't use a normal index, so it scans the table. That's the version to explicitly reject.

### Trending

Trends are topics (hashtags, phrases, named entities) whose volume is **unusually high right now compared with normal** for a location, not simply the most frequent. Raw counts would show "the", "good morning" and the same few huge hashtags every day.

1. **Extract** candidate terms from each tweet in a stream processor (8.10) consuming the tweet topic: hashtags, n-grams and entities, tagged with the author's location.
2. **Count in windows:** per term per location, in sliding windows (for example, 5-minute buckets over the last hour). With billions of distinct n-grams, an exact hash map is too big; a Count-Min Sketch with a top-K heap per location keeps memory bounded (7.8, 11.19).
3. **Score velocity:** compare the current window's rate against the term's baseline (the same hour on previous days, or a longer moving average). A term going from 50 to 50,000 mentions an hour trends; one steady at 500,000 doesn't.
4. **Filter:** remove spam and coordinated manipulation (many new accounts posting the same phrase, counting unique authors rather than tweets) and apply policy filters.
5. **Serve:** the top terms per location are written to a small store every minute or so and cached; reading trends is a cache lookup.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Celebrity tweets | 100M-insert fan-outs, queue backlog | Hybrid: no fan-out above the threshold; their tweets are pulled and merged |
| Big live event (World Cup goal) | Tweet rate jumps 10–20× for minutes | Kafka buffers fan-out; workers autoscale; timeline delivery lags seconds to a minute but the write path holds |
| Viral tweet | Millions of hydration reads per minute on one key | Tweet cache with replicated hot keys, in-process caching of the hottest tweets, request coalescing |
| Viral tweet's like counter | Thousands of writes per second on one counter | Sharded counters, summed and cached on read |
| Redis timeline node lost | Those users' timelines are gone | Replicas; if lost entirely, rebuild on next read from the user timeline index (pull) |
| Fan-out lag | Tweets appear late in timelines | Monitor consumer lag per partition; prioritize small fan-outs; the author's own timeline shows the tweet immediately |
| Tweet store shard slow | Hydration misses slow down | Caches absorb most reads; timeouts and partial results (skip a missing tweet rather than fail the page) |
| Search index lag | New tweets aren't searchable for a while | Monitor ingestion lag; search is allowed to lag slightly |

The key availability property is that **the read path depends only on caches and the timeline store**. If the fan-out pipeline stops entirely, timelines stop updating, but every timeline still loads.

## Distinctive Component

**The hybrid home timeline**: precomputed, capped, ID-only timelines in a sharded in-memory store, filled asynchronously by fan-out workers for ordinary authors; celebrities excluded from fan-out and merged in at read time; inactive users skipped and rebuilt on return; content hydrated from caches at read time so deletions, edits and counts never need another fan-out. Every other part of Twitter (tweet storage, search, trends) is a standard component. This is the one that's shaped by the follower power law.

## With More Time

- **A ranked "For you" timeline:** use the hybrid timeline plus out-of-network candidates as input to a ranking pipeline (11.4).
- **Media:** uploads through presigned URLs, transcoding and image variants, served from a CDN (11.5, 11.9).
- **Notifications** for mentions, replies and likes (11.11).
- **Multi-region:** timelines and caches per region, tweets replicated across regions, and users homed in the region nearest them (9.7).
- **Edit tweet:** versions with the original preserved; hydration shows the latest version.
- **Abuse and spam:** rate limits on posting and following, spam classifiers before fan-out (9.4).
- **Analytics:** impression counts and engagement metrics through an aggregation pipeline (11.25).

## Trade-offs

- **Hybrid fan-out vs pure push or pure pull:** chose the hybrid because pure push breaks on celebrities and pure pull makes every read expensive. The cost is two code paths, a merge, and a threshold to tune. Revisit the threshold if fan-out lag or read latency drifts.
- **Shard tweets by tweet ID, index user timelines by author ID:** spreads the bulk of the data and writes evenly while keeping "user's tweets" one partition read. The cost is two writes per tweet and a second store to keep in sync.
- **Snowflake vs UUID:** 64-bit, time-ordered and coordination-free. The cost is depending on clocks and assigning machine IDs, and ordering is only approximate across machines.
- **Eventual consistency for timelines:** a tweet may take seconds to appear in followers' timelines, in exchange for an asynchronous, resilient write path. The author sees their own tweet immediately (read-your-writes for the author only, 2.8).
- **Filter at read vs fan out removals:** deletions, unfollows and blocks are applied during hydration, which is cheap and immediate. The cost is pages that sometimes come back slightly short, handled by over-fetching.
- **Capped timelines:** 800 entries cover almost all scrolling. Deeper scrolls fall back to a slower pull path.

## Gotchas

- **Fan-out on write for celebrities.** One tweet from a 100-million-follower account is 100 million timeline inserts, taking minutes and backing up the queues for everyone else. Exclude accounts above a threshold from fan-out and merge their tweets at read time.
- **Sharding tweets by user ID without discussing celebrity hot shards.** A celebrity's tweets and the reads they attract all land on one shard. Shard tweets by tweet ID, keep a separate per-author index, and handle hot reads with replicated caches.
- **Building each timeline from scratch on every request.** That's hundreds of cross-shard lookups per load, 100,000 times a second, with poor cacheability. Precompute timelines and keep pull only for celebrities and rebuilds.
- **Offset pagination on the timeline,** which duplicates and skips tweets as new ones arrive. Paginate with `max_id`.
- **Treating the Redis timeline as the source of truth,** with no rebuild path.
- **Storing full tweets in timelines,** turning every edit, deletion and like count into another fan-out.
- **Fan-out inside the post request,** making the author wait for their followers.
- **64-bit IDs sent as JSON numbers,** which JavaScript clients round.

## Interview Questions

**Q (High): How does a tweet get into my home timeline?**

Answer: The tweet service assigns a Snowflake ID, writes the tweet and the author's user-timeline entry, publishes an event through an outbox to Kafka and returns. If the author is below the celebrity threshold, fan-out workers page through their followers, skip inactive ones, and push a small entry (tweet ID, author ID) into each follower's capped sorted set in Redis with pipelined, idempotent writes. If the author is a celebrity, there's no fan-out: when I load my timeline, the timeline service reads my precomputed list, fetches recent tweets from the few celebrities I follow from a hot cache, merges by ID and hydrates the page.

The trap: "On every tweet, workers push it into all followers' timelines." That works until a 100-million-follower account tweets and its fan-out backs up the queue for everyone.

**Q (High): How would you shard the tweets table?**

Answer: By a hash of tweet ID, which spreads writes and the bulk of the data evenly and makes hydration a multi-get by ID. "A user's tweets" is served by a separate index sharded by author ID that stores only tweet IDs, so it's one partition read. Sharding tweets by author ID puts a celebrity's tweets, and the burst of reads when they tweet, on one shard, and makes shard sizes uneven. Sharding by time sends every new write to the same shard. Read-hot tweets are handled above the store with replicated cache keys and in-process caches, and write-hot counters with sharded counters.

The trap: "Shard by user ID so a profile is one shard." That puts a celebrity's tweets, and the flood of reads when they post, on one hot shard.

**Q (High): Why precompute timelines at all? Why not query when the user opens the app?**

Answer: Because the query is expensive and repeated. With tweets sharded, a timeline query is a lookup per followee across many shards, hundreds for an average user and thousands for heavy ones, plus a merge, at 100,000 loads a second at peak. The result is unique per user and changes whenever anyone they follow tweets, so caching it gets a poor hit rate. Precomputing pays the cost once per tweet, asynchronously, and makes each read one Redis lookup plus a cached hydration. Pull is still used where it's cheap: celebrity tweets and rebuilding timelines for returning users.

The trap: "Query the followees' tweets on each load and put a cache in front." Each timeline is unique and changes constantly, so the cache misses, and every load pays hundreds of cross-shard lookups.

**Q (High): Why Snowflake IDs rather than auto-increment or UUIDs?**

Answer: Each Snowflake generator runs inside a tweet service process with a unique machine ID, so there's no central bottleneck. IDs are 64-bit, which keeps timeline entries and indexes small, and their high bits are a timestamp, so sorting by ID sorts by time. That makes merging timelines and `max_id` cursors trivial. Auto-increment needs one central counter that bottlenecks writes and leaks volume. UUIDv4 is random and 128-bit, so it can't be sorted and indexes poorly. UUIDv7 sorts but doubles the entry size. The cost of Snowflake is a dependency on clocks: if a clock moves backwards, the generator must wait or refuse rather than risk duplicates.

The trap: Choosing UUIDv4 and then needing a separate timestamp to sort every timeline, or ignoring clock skew in Snowflake.

**Q (Medium): A celebrity with 80 million followers tweets. Walk through both the write and the read side.**

Answer: Write: the tweet is stored and added to their user timeline and to their recent-tweets cache entry, and the fan-out worker skips them because they're over the threshold. The write costs the same as any other tweet. Read: over the next minutes, millions of followers load their timelines. Each one fetches that celebrity's recent tweets from the cache (a hot key, so it's replicated on several cache nodes and cached in-process on timeline servers), merges it with their own timeline and hydrates. The tweet's like and retweet counters take thousands of writes a second, so they're sharded counters. The rest of the system notices nothing unusual.

The trap: Handling the fan-out side and forgetting that the read side creates a hot key in the tweet cache and a hot counter.

**Q (Medium): How do you paginate the home timeline while new tweets keep arriving?**

Answer: With a cursor based on tweet ID: the client sends `max_id` (the oldest ID it has) and the server returns entries below it. Because Snowflake IDs are time-ordered, the cursor marks a fixed position in the timeline regardless of what's inserted above. New tweets are fetched separately with `since_id` for pull-to-refresh. Offset pagination breaks: with `offset=20`, five new tweets at the top shift everything down, so the next page repeats five tweets, and deletions cause skips.

The trap: Offset pagination on a timeline that's constantly being inserted into.

**Q (Medium): A user deletes a tweet that was already fanned out to 300,000 timelines. What happens?**

Answer: Mark the tweet deleted in the tweet store and invalidate it in the tweet cache. Don't remove it from 300,000 timelines: hydration checks the tweet's deleted flag and drops it, so it disappears from every timeline on the next read. The timeline entries become dead weight that gets trimmed away as new entries push them past the cap. The search index filters it at query time, and media is deleted asynchronously. The same filtering handles unfollows and blocks.

The trap: Running a reverse fan-out for every deletion, which costs as much as the original post and is still slower than filtering at read.

**Q (Medium): How would you show like counts on a tweet that's getting 10,000 likes a second?**

Answer: Record each like idempotently in the likes table (a unique key on tweet and user), and keep the count separately. One counter row updated by everyone becomes a hot row: all writes serialize on one lock on one shard. Use sharded counters: N sub-counters per tweet, increment a random one, and sum them on read, with the sum cached for a second or two. Alternatively, aggregate likes in a stream processor and update the count in batches. The count is allowed to be slightly behind; the like itself must not be lost.

The trap: One counter row per tweet, incremented in place by every like.

**Q (Medium): How would you design tweet search?**

Answer: A real-time inverted index fed from Kafka: indexers tokenize each tweet (words, hashtags, mentions) and add it to an in-memory segment within seconds. The index is partitioned by time, so recent queries hit small, fresh segments first, and sharded by tweet ID within each partition, so every query is a scatter-gather that merges top results by a recency and engagement score. Older segments are immutable and compacted, and full history lives in a separate archive index. Deleted tweets are filtered at query time.

The trap: Proposing SQL `LIKE '%term%'` queries, or sharding by term so a trending hashtag lands on one shard.

**Q (Medium): How do you decide what's trending?**

Answer: Count candidate terms (hashtags, phrases, entities) per location in sliding windows in a stream processor, using a Count-Min Sketch and a top-K heap to bound memory. Then score velocity, current rate against the term's usual baseline, not raw volume. Count unique authors rather than tweets to resist spam, filter coordinated manipulation, and publish the top results per location every minute or so to a cache.

The trap: Ranking by raw counts, which shows the same common words and evergreen hashtags all day.

**Q (Low): The Redis cluster holding home timelines loses a shard with no replica. What do users see?**

Answer: Users on that shard have no precomputed timeline. On their next load, the timeline service sees the missing key and rebuilds it with a pull: their followees' recent tweets from the user-timeline index, merged and written back. Those users get a slower first load. If many users rebuild at once, the pull path's load spikes, so rate-limit rebuilds and serve a degraded timeline (recent celebrity and top followee tweets) under pressure. Nothing is lost, because timelines are derived data.

The trap: Treating the timeline cache as the source of truth, with no rebuild path, or assuming rebuilds are free when millions happen at once.

**Q (Low): What happens to Snowflake IDs if a server's clock jumps back two seconds?**

Answer: The generator could produce IDs it has already issued (same timestamp, same machine ID, sequence restarting). A correct generator remembers the last timestamp it used. If the clock moves backwards slightly, it waits until the clock catches up. If the jump is large, it refuses to generate IDs and fails health checks, so it's removed from service until the clock is fixed. Using NTP slewing (gradual adjustment) rather than stepping reduces the risk.

The trap: Assuming clocks only move forward, or "fixing" it by generating from the current, earlier time anyway.

## Mid vs Senior vs Staff

- **Mid-level:** the tweet store, the follow graph and a precomputed home timeline with fan-out on write, with a cache for hydration and a sensible API with cursor pagination. Recognizes celebrities as a problem once prompted.
- **Senior:** leads with the hybrid and backs it with cost math; names the threshold as a tuning knob; skips inactive users; uses Snowflake IDs and explains why ordering matters for merging and cursors; separates the tweet store (by tweet ID) from the user-timeline index (by author ID) and explains hot reads vs hot writes; treats timelines as rebuildable caches; filters deletions at read time.
- **Staff:** reasons about operating it: separating fan-out queues by job size, how big events change the load shape and what degrades first (timeline freshness, not availability), the memory cost of the timeline cache and levers to reduce it (cap, active-user filter, compact entries), the rebuild storm after cache loss, and how the architecture extends to ranking, multi-region and abuse controls without changing the core write path.

## Self-Assessment

- [ ] Compute push and pull fan-out costs from the numbers and explain why the hybrid wins.
- [ ] Draw the write path and the read path of the hybrid timeline, including inactive users and rebuilds.
- [ ] Explain the layout of a Snowflake ID and how it enables merging and `max_id` pagination.
- [ ] Compare sharding tweets by author ID, tweet ID and time, and say where hot spots appear in each.
- [ ] Handle a celebrity tweet end to end: fan-out skipped, hot cache keys, sharded counters.
- [ ] Sketch tweet search as a time-partitioned, document-sharded inverted index, and trends as velocity over a baseline.

## Links

- **Reuses:** [5.8 Unique ID generator](../phase-05-building-blocks/08-unique-id-generator.md), [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md), [10.3 Hot keys and the celebrity problem](../phase-10-scaling-patterns/03-hot-keys.md), [10.4 Fan-out on write vs read](../phase-10-scaling-patterns/04-fan-out-on-write-vs-read.md)
- **Next:** [11.4 Newsfeed](04-newsfeed.md)
