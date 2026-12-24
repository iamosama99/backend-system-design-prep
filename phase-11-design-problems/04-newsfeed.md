# 11.4 Newsfeed

## Quick Reference

| | |
|---|---|
| Core problem | Show each user a ranked feed of posts from friends, pages and groups, ordered by predicted interest, not time |
| Ranking pipeline | Candidates (from a fan-out inbox plus pulled sources) → features → a cheap first-stage ranker → a heavy second-stage model → filters, diversity and business rules |
| Feed cache | Two layers: a per-user **candidate inbox** filled by fan-out on write, and a per-session **ranked snapshot** that pages are served from |
| Pagination | An opaque cursor that points into the frozen ranked snapshot; new content is shown through refresh, not by re-ranking mid-scroll |
| Latency budget | ≈300 ms server-side for the first page: retrieval 50, features 60, first stage 30, second stage 90, filtering and hydration 50, slack 20 |
| Biggest traps | Offset pagination on a live feed; re-ranking on every page fetch (duplicates and skips); treating ranking as `ORDER BY` |

## What's Being Tested

Twitter (11.3) asks how to deliver a chronological timeline. Newsfeed asks the harder follow-up: **what if the order isn't time?** A Facebook- or LinkedIn-style feed ranks content by how likely each user is to engage with it, and ranking changes the system in ways candidates often miss:

- **Ranking is a pipeline, not a sort.** Scores depend on the viewer, the post, the author and the relationship between them, using features that change by the minute and a model that's too expensive to run on everything. The interviewer wants to hear about retrieving a bounded candidate set, ranking it in stages with a latency budget, and applying rules that a score can't express (diversity, integrity, already seen).
- **Pagination over a ranked list is subtle.** A chronological feed has a natural cursor (the last post's time or ID). A ranked feed doesn't: scores change between requests, so "give me page 2" has to refer to something stable.
- **Caching changes shape.** You can't cache "the feed" the way you cache a page; you cache the candidates and the ranked result of one session.

It's also a test of scope. The interviewer doesn't expect you to design the machine learning models. They expect you to design the system around them: where features come from, how fast it must be, what happens when the ranker is down, and how the data loops back into training.

## Try It First

Attempt this in 45 minutes before reading on: design the news feed for a social network with a billion daily users. The feed shows posts from friends, followed pages and groups, ranked by relevance rather than strictly by time. Users scroll through it page by page and pull to refresh.

## Requirements

### Functional

- Return a personalized, ranked feed of posts from friends, followed pages and joined groups.
- Infinite scroll: fetch the next page as the user scrolls, with no duplicates and no skipped posts.
- Pull to refresh: show new, relevant content at the top.
- Don't show posts the user has already seen in recent sessions (unless there's something new about them, like a friend's comment).
- Record impressions and engagements (views, likes, comments, shares, hides) for ranking and training.

### Non-functional

- 1 billion daily active users, opening the feed about 5 times a day and fetching about 3 pages per session.
- First page p99 under 500 ms end to end, with roughly 300 ms of that for the server; subsequent pages under 150 ms.
- High availability: if ranking is degraded, the feed must still load, even if it's less relevant.
- Freshness: new posts from close friends should be eligible within a minute.
- Eventual consistency is fine everywhere in the feed. Counts and ordering can lag by seconds.

### Out of scope

- The internals of the machine learning models (architectures, training algorithms). The system that serves, feeds and logs them is in scope.
- Ads selection and auctions (mentioned as a slot-insertion step only).
- Post creation, media processing and notifications.

## Estimation

**Feed requests.**

- Sessions: 1B DAU × 5 = 5 billion ranking sessions a day ≈ 58,000/s on average, about 150,000/s at peak.
- Page fetches: 5B × 3 pages = 15 billion/day ≈ 175,000/s average, about 450,000/s at peak. Only the first page of a session runs the full ranking pipeline; later pages are served from the session snapshot.

**Ranking compute.** The number that forces a multi-stage design:

- If each session scored 2,000 candidates with a heavy model, that's 150,000 × 2,000 = 300 million heavy inferences per second at peak. That's not affordable.
- Instead, a light first-stage model scores 2,000 candidates (cheap, about a microsecond each on CPU), and the heavy model scores only the top 500: 150,000 × 500 = 75 million heavy inferences per second, batched on GPUs or optimized CPU fleets. That's still large, so the second-stage size becomes the main cost lever. It gets the biggest share of the latency budget and hardware. Under load, shrinking it from 500 to 300 removes 30 million inferences per second before any request fails (Evaluation). And continuation snapshots reuse the second-stage scores already computed in the session rather than re-scoring.

**Fan-out into inboxes.** The number that decides what is pushed and what is pulled:

- Assume about 1 billion new posts a day from users, pages and groups ≈ 11,600/s, about 30,000/s at peak.
- If each reaches an average of about 200 active recipients, push is about 200 billion inbox writes a day ≈ 2.3 million/s, about 6 million/s at peak. That's affordable as batched, asynchronous appends into a sharded store.
- A page with 50 million followers would add 50 million writes for one post. So pages and groups above a follower threshold are pulled at retrieval instead (10.4), the same hybrid as 11.3.

**Storage.**

| Data | Size | Notes |
|---|---|---|
| Candidate inbox | 1B users × 1,000 entries × ≈32 bytes ≈ 32 TB | in-memory or flash-backed key-value store, active users only |
| Session snapshots | 150,000 sessions/s × 30 min TTL × 500 entries × 16 bytes ≈ 2 TB | short-lived, in-memory |
| Seen-posts state | 1B users × ≈2 KB (Bloom filter or recent-ID list) ≈ 2 TB | |
| Online features | user, post and user-author pair features ≈ tens of TB | key-value feature store |
| Impression logs | 15B pages × 10 posts × ≈200 bytes ≈ 30 TB/day | to the data warehouse for training |

The inbox and feature store dominate memory. The logs dominate disk.

## Storage Schema

**Posts** (sharded by `post_id`; owned by the posting service, read here through a cache):

| Column | Notes |
|---|---|
| `post_id` | Snowflake-style, time-ordered |
| `author_id`, `author_type` | user, page or group |
| `audience` | public, friends, group ID, custom list |
| `content_type` | text, photo, video, link, shared post |
| `created_at`, `deleted`, `integrity_label` | |

**Candidate inbox** (key-value, sharded by `viewer_id`): a capped list of the most recent ~1,000 candidate entries per user, filled by fan-out:

| Field | Size | Notes |
|---|---|---|
| `post_id` | 8 bytes | |
| `author_id` | 8 bytes | |
| `source` | 1 byte | friend, page, group, reshare |
| `inserted_at` | 4 bytes | |
| `edge_flags` | a few bytes | for example "close friend", "commented by a friend" |

**Session snapshot** (in-memory, TTL ~30 minutes), keyed by `feed_session_id`:

| Field | Notes |
|---|---|
| `viewer_id` | to check the cursor belongs to the caller |
| `ranked` | ordered list of `(post_id, score, reason)`, about 500 entries |
| `served_upto` | how far pages have been served |
| `created_at`, `model_version` | for logging and debugging |

**Seen state** (key-value, by `viewer_id`): post IDs the user has been shown recently, as a time-bucketed set or a Bloom filter (7.8), written from impression events.

**Online feature store** (key-value, low-latency reads): keys by entity, values are feature vectors updated by stream jobs:

- `user:{id}` → content-type preferences, activity level, language, recent engagement rates.
- `post:{id}` → age, engagement counts in the last 5 minutes and hour, comment velocity, integrity scores.
- `pair:{viewer}:{author}` → affinity: how often the viewer interacts with this author, recency of last interaction, whether they're tagged as close friends.

**Impression and engagement log**: append-only events into Kafka, then the warehouse, joined with the features logged at serving time to build training data.

## High-Level Design

```mermaid
graph LR
  C[Client] --> GW[API gateway]
  GW --> FS[Feed service]
  FS --> SS[(Session snapshots<br/>in-memory)]
  FS --> RET[Candidate retrieval]
  RET --> IN[(Candidate inbox<br/>by viewer_id)]
  RET --> PULL[Pulled sources:<br/>big pages, groups,<br/>recommendations]
  FS --> FEAT[(Online feature store)]
  FS --> R1[First-stage ranker]
  FS --> R2[Second-stage ranker<br/>GPU/optimized fleet]
  FS --> FIL[Filters and<br/>diversity rules]
  FS --> HYD[Hydration:<br/>post and user caches]
  POST[Post service] --> K[[Kafka: post events]]
  K --> FO[Fan-out workers] --> IN
  C -->|impressions, engagements| EV[[Kafka: feed events]]
  EV --> SEEN[(Seen state)]
  EV --> STR[Stream feature jobs] --> FEAT
  EV --> WH[(Warehouse)] --> TRAIN[Training pipeline] --> R2
```

**First page of a session:**

1. The client calls `GET /feed` with no cursor. The feed service creates a `feed_session_id`.
2. Candidate retrieval reads the user's inbox (pushed candidates) and pulls from sources that weren't fanned out: very large pages, busy groups, and recommended out-of-network posts.
3. Already-seen and ineligible posts are removed.
4. Features are fetched for the user, every candidate post and every viewer-author pair in a few batched multi-gets.
5. The first-stage ranker scores all candidates and keeps the top ~500; the second-stage model scores those.
6. Filters and re-ranking rules produce the final order: diversity, integrity demotions, freshness boosts and ad slots.
7. The ranked list is stored as the session snapshot. The first page is hydrated and returned with a cursor.

**Later pages** read the next slice from the snapshot and hydrate it, with no retrieval and no ranking.

**The loop:** clients report impressions and engagements; stream jobs update features and the seen state within seconds; the warehouse builds training data, and new models are deployed (behind experiments) on a schedule.

## API Design

```
GET /v1/feed?limit=10
  200: {
    "items": [
      { "post_id": "...", "author": {...}, "content": {...},
        "social_context": "Priya and 3 others commented",
        "counts": { "likes": 120, "comments": 14 }, "ranking_token": "rt_..." }
    ],
    "cursor": "eyJzIjoiZnNfOGsx...",     // opaque: session ID + position + viewer check
    "has_more": true
  }

GET /v1/feed?cursor=<cursor>&limit=10       // next page from the same snapshot

GET /v1/feed?refresh=true                   // new session; excludes what was shown
  -> same shape; a new cursor

POST /v1/feed/events                         // batched from the client every few seconds
  body: { "events": [
    { "type": "impression", "post_id": "...", "ranking_token": "rt_...",
      "visible_ms": 1800, "position": 3, "ts": "..." },
    { "type": "like", "post_id": "...", "ts": "..." },
    { "type": "hide", "post_id": "...", "ts": "..." } ] }
  202 Accepted
```

- The **cursor is opaque** and signed. It encodes the session ID, the position in the snapshot and the viewer, so a cursor can't be used to read someone else's snapshot or to jump to arbitrary positions. Clients can't construct one.
- A **`ranking_token`** on each item ties client events back to the exact ranking decision (session, model version, score). Training needs that link to learn from what was actually shown.
- **Impressions are a real event**, sent when a post is actually visible for a minimum time, not when it's merely included in a response. A page of ten items where the user saw three must record three impressions, or the seen state and training data are both wrong.

## Detailed Design

### The ranking pipeline

Ranking a feed is a funnel. Each stage handles fewer items with a more expensive method:

```mermaid
graph LR
  A[Retrieval<br/>~2,000 candidates<br/>50 ms] --> B[Eligibility filter<br/>seen, blocked, deleted<br/>~1,500]
  B --> C[Feature fetch<br/>batched multi-get<br/>60 ms]
  C --> D[First stage<br/>light model, all candidates<br/>top 500, 30 ms]
  D --> E[Second stage<br/>heavy model, 500 items<br/>90 ms]
  E --> F[Final pass<br/>diversity, integrity,<br/>ads, 20 ms]
  F --> G[Snapshot + page 1<br/>hydrate, 30 ms]
```

**1. Candidate retrieval.** Collect posts that could reasonably be shown:

- **Pushed candidates** from the user's inbox: posts by friends and smaller pages and groups, fanned out on write when created (10.4). This covers most of the volume with one read.
- **Pulled candidates** from sources too large to fan out: pages with tens of millions of followers and very active groups. Their recent posts are read at request time from hot caches, as with celebrities in 11.3.
- **Out-of-network recommendations** from separate retrieval systems (embedding-based nearest neighbors over posts, 5.19), if the product shows them.
- **Resurfaced posts:** older posts with new activity, like a friend's comment on a post the user saw yesterday.

Retrieval is time-boxed. Each source has a deadline, and a slow source is dropped rather than delaying the whole feed.

The stage times in the diagram are **deadlines, not p99 latencies**. Percentiles don't add: the sum of the stages' p99s says nothing about the p99 of the whole request. Each stage gets a hard timeout inside the 300 ms, and when a stage hits it, that stage's fallback (below) fires rather than letting the request run long.

**2. Eligibility filters.** Remove what must never be shown: deleted posts, posts from blocked or muted authors, posts the user can't see (audience checks), posts already seen recently and posts failing integrity checks. These are hard rules, applied before spending any ranking compute.

**3. Feature fetching.** The models need features about the viewer, each post, each author, and each viewer-author pair, read from the online feature store in batched multi-gets: one for the user, one for all candidate posts, one for all pairs. Features fall into three groups by freshness:

| Kind | Examples | Updated by |
|---|---|---|
| Static or slow | account age, language, page category | batch jobs, daily |
| Aggregates | viewer's like rate on videos this month, affinity to this author | batch plus incremental stream updates |
| Real-time | post's likes in the last 5 minutes, comment velocity | stream jobs, seconds |

The important rule: **features are precomputed, never computed at request time from primary databases.** Counting a post's likes in the last hour by querying the likes table during ranking, for 2,000 candidates per request, would put the transactional database on the hot path of every feed load.

**4. First-stage ranking.** A small model (logistic regression, a small tree ensemble or a two-tower dot product) scores every candidate cheaply and keeps the top ~500. Its job is recall: don't drop anything the heavy model would have ranked highly.

**5. Second-stage ranking.** A large neural model predicts several outcomes for each remaining post, for example P(like), P(comment), P(share), P(long view), P(hide) and P(report). These are combined into one value with weights that express what the product wants:

```
score = w_like · P(like) + w_comment · P(comment) + w_share · P(share)
      + w_view · P(long view) − w_hide · P(hide) − w_report · P(report)
```

The weights are a product decision tuned with experiments, which is one reason ranking can't be a column you `ORDER BY`. The heavy model runs on a separate inference fleet, with candidates sent in batches so accelerators stay busy (5.20).

**6. The final pass.** Rules applied to the ordered list that a per-item score can't express, because they depend on what's around each item:

- **Diversity:** no more than two posts in a row from the same author, and a mix of content types.
- **Freshness:** a boost for very recent posts from close friends.
- **Integrity:** demote borderline content; remove anything flagged since retrieval.
- **Ad and module slots:** reserve positions for ads or "people you may know", filled by their own systems.

```typescript
export function diversify(ranked: Scored[], maxRunPerAuthor = 2): Scored[] {
  const out: Scored[] = [];
  const pending = [...ranked];
  while (pending.length > 0) {
    // Take the best item that doesn't extend a run of the same author past the limit.
    const run = trailingRun(out); // { authorId, length } of the last items in out
    let idx = pending.findIndex((p) => !(p.authorId === run.authorId && run.length >= maxRunPerAuthor));
    if (idx === -1) idx = 0; // nothing else left: accept the repeat
    out.push(...pending.splice(idx, 1));
  }
  return out;
}
```

### Why ranking isn't ORDER BY

A first instinct is `SELECT ... ORDER BY score DESC LIMIT 10`. That doesn't work, for several reasons that together define the design:

- **The score is per viewer.** The same post has a different score for every user who might see it, so there's no `score` column to index. A billion users times thousands of candidate posts each is trillions of scores, almost all of which would never be read.
- **Scores depend on features that change by the minute.** A post's engagement velocity, the viewer's recent activity and the time since posting all move constantly. A stored score is stale almost immediately.
- **The model is too expensive to run on everything.** That's why there's a funnel. The first-stage model exists only so the heavy one runs on 500 items instead of 2,000.
- **The final order isn't a pure sort.** Diversity, ad slots and integrity rules depend on neighbouring items, not on each item's score alone.

So the score is computed at request time, for a bounded candidate set, and the result is cached for the length of a session. That's the whole architecture in one sentence.

### The feed cache

There are two caches with different jobs, and mixing them up is a common source of confusion.

**The candidate inbox** (long-lived, per user) is the output of fan-out on write. When a friend posts, a fan-out worker appends a small entry to each friend's inbox. It answers "what could this user see?" cheaply, and it's the same structure as Twitter's home timeline (11.3) except that it's an input to ranking, not the final order. The same rules apply:

- Cap it (about 1,000 entries), store IDs and small flags only, and hydrate content later.
- Fan out only to active users; rebuild the inbox with a pull when an inactive user returns.
- Don't fan out posts from very large pages and groups; pull them at retrieval time.
- Treat it as derived data. If it's lost, rebuild it from the social graph and authors' recent posts.

**The ranked session snapshot** (short-lived, per session) is the output of the ranking pipeline: about 500 post IDs in their final order, stored for about 30 minutes under a `feed_session_id`. It answers "what is this user's feed right now?" and it's what pages are served from.

Why a snapshot is necessary: the ranking pipeline is far too expensive to run for every page, and its output isn't stable. Running it again a minute later produces a different order. Freezing it for the session makes pagination cheap and correct.

Sizing the snapshot: rank enough for a typical session (500 items covers far more scrolling than most sessions reach) and generate a continuation snapshot if the user reaches the end (see below).

### Paginating a feed that changes underneath the user

Consider the alternatives:

**Offset pagination over a live query** (`?offset=10&limit=10`, re-running ranking): between page 1 and page 2, new posts arrive, engagement features change and scores move. A post that was 8th might now be 12th, so it appears on both pages (a duplicate). A post that was 12th might now be 8th, so it's never shown (a skip). Even without ranking, a chronological feed with offsets shows duplicates every time a new post is inserted at the top (8.1).

**Re-ranking on every page fetch with a "seen" filter:** less wrong, since duplicates can be filtered, but skips remain (anything that moved above the current position is never shown), the order jumps around, and every page pays the full ranking cost.

**Cursor into a frozen snapshot** (the design): page 1 ranks once and stores the order. The cursor says "session `fs_8k1`, position 10". Page 2 is entries 10–19 of the same list. No duplicates, no skips, and each page costs one in-memory read plus hydration.

Note that the cursor here *is* a position, an offset, but into an immutable list. Offsets are only a problem when the list underneath them changes. Freezing the list is what makes them safe.

```typescript
interface FeedCursor { sessionId: string; pos: number; viewerId: string }

export async function getFeed(viewerId: string, cursorToken?: string, limit = 10): Promise<FeedPage> {
  let session: Snapshot | null = null;
  let pos = 0;

  if (cursorToken) {
    const c = verifyAndDecode<FeedCursor>(cursorToken);          // HMAC-signed, so it can't be forged
    if (c.viewerId !== viewerId) throw new HttpError(403, "cursor belongs to another user");
    session = await snapshots.get(c.sessionId);
    pos = c.pos;
  }
  if (!session) {
    // No cursor, or the snapshot expired after a long pause: start a fresh session,
    // excluding anything already shown so the user doesn't see repeats.
    session = await rankNewSession(viewerId);
    pos = 0;
  }
  if (pos >= session.ranked.length) {
    session = await rankContinuation(viewerId, session); // next batch, excluding all of this session
    pos = 0;
  }

  const slice = session.ranked.slice(pos, pos + limit);
  const items = await hydrate(slice, viewerId); // drop anything deleted since ranking
  const next = pos + slice.length;
  return {
    items,
    cursor: sign<FeedCursor>({ sessionId: session.id, pos: next, viewerId }),
    hasMore: true, // feeds are effectively endless; continuation ranking extends them
  };
}
```

**Edge cases:**

- **The snapshot expires mid-scroll** (the user left the app open for an hour). Start a new session that excludes everything already served in the old one, using the seen state. The user continues scrolling without repeats, but the order beyond that point is newly ranked.
- **The user reaches the end of the snapshot.** Run a continuation ranking that excludes the whole current session. It's cheaper because the remaining candidates are older and fewer.
- **New posts arrive while scrolling.** Don't insert them into the snapshot. Show a "New posts" button, and on tap (or on pull-to-refresh) start a new session. New content goes to the top of a new snapshot rather than appearing somewhere in the middle of the current one.
- **A post is deleted after ranking.** Hydration drops it. The page comes back one item short, which is acceptable, or the service tops it up from the next entries.

### Not showing posts the user has already seen

"Seen" means **actually displayed** (an impression from the client), not "included in a response". The seen state is written from impression events:

- A per-user set of post IDs seen in the last few days, in time buckets so old ones expire. Or a per-user Bloom filter (7.8), which is compact: a false positive means a post is wrongly hidden, which is acceptable; a false negative can't happen.
- Retrieval removes seen posts before ranking, so no ranking compute is spent on them.
- Exceptions are deliberate: a seen post can come back with new social context ("Ali commented on this"), marked by the inbox entry's flags.

### Freshness, features and the training loop (if asked)

The feed is only as good as its features, and features are only useful if they're the same in training and serving:

- **Stream jobs** (8.10) consume engagement events and update real-time features within seconds: a post's likes in the last 5 minutes, the viewer's recent session activity.
- **Batch jobs** compute slow features daily: long-term affinities, content-type preferences.
- **Log features at serving time.** When the ranker scores a post, log the exact feature values it used along with the `ranking_token`. Training joins those logs with later engagements. Recomputing features later from the warehouse gives subtly different values (different time windows, late events), a problem called **training-serving skew**, which silently degrades model quality.
- **Model rollout** goes through experiments: a new model serves a small percentage of users, compared on engagement and quality metrics before ramping up.

### Degrading gracefully

The ranking stack has many components, each of which can be slow or down. The feed must still load:

| Failure | Fallback |
|---|---|
| Second-stage model slow or down | Use first-stage scores for the order |
| Feature store slow | Rank with the features that arrived before the deadline; defaults for the rest |
| Pulled sources time out | Rank only pushed candidates |
| Whole ranking path down | Return the inbox in reverse-chronological order, filtered by seen state |
| Inbox missing | Rebuild by pulling recent posts from top friends and pages |

Each stage has a deadline inside the overall budget, and the feed service tracks which fallbacks fired so dashboards show how often users get a degraded feed.

## Evaluation

- **Ranking compute** is the main cost and bottleneck. Mitigated by the funnel (heavy model on 500, not 2,000), batching inference, caching the snapshot so later pages cost nothing, and precomputing features.
- **Peak load** (holidays, major news): sessions spike. Shed load by shrinking the candidate set and the second-stage size before failing requests (8.7), and fall back to the first-stage ranker if the inference fleet saturates.
- **Feature store hot keys:** a viral post's features are read by millions of rankings per minute. Replicate hot keys and cache them in-process on ranking servers for a few seconds (10.3).
- **Snapshot store loss:** sessions restart. Users may see some repeats until the seen state catches up, so impressions should be written to the seen state within seconds.
- **Fan-out lag** delays new posts' eligibility. Monitor queue lag; close-friend posts can be given priority.
- **Feedback loops:** a ranker trained only on what it showed learns only from its own choices. Some exploration traffic (occasionally ranking items it would normally skip) keeps training data informative.

## Distinctive Component

**The ranked session snapshot with its cursor.** Ranking produces an expensive, unstable order. Freezing it per session turns that order into something that can be paginated correctly (no duplicates, no skips) and cheaply (later pages cost a memory read). New content is introduced at session boundaries rather than mid-scroll. The candidate inbox, the multi-stage ranker and the feature store are all common to recommendation systems. The snapshot is what makes a ranked feed behave like a feed.

## With More Time

- **Ads:** reserved slots filled by an ads auction with its own latency budget, merged in the final pass.
- **Out-of-network recommendations:** embedding-based retrieval (5.19) and a separate exploration budget.
- **Real-time updates** to visible posts (new comment counts) over a persistent connection (10.6).
- **Cross-region serving:** inboxes and feature stores replicated to the user's home region (9.7).
- **Integrity and well-being controls:** user-facing controls ("show more/less like this"), demotions for clickbait, time-spent limits.
- **Offline evaluation** of new models on logged data before online experiments.

## Trade-offs

- **Multi-stage ranking vs one model:** the funnel makes the heavy model affordable by running it on a quarter of the candidates. The cost is that the first stage can drop something the heavy model would have loved; the first stage is tuned for recall to limit that.
- **Session snapshot vs re-ranking per page:** chose the snapshot for correct, cheap pagination. The cost is that a session doesn't react to new content until the user refreshes, which the "New posts" button makes explicit.
- **Push candidates vs pull:** push for friends and small pages (one inbox read), pull for very large pages and groups (no huge fan-outs). The cost is two retrieval paths to keep within the deadline.
- **Precomputed features vs computing at request time:** precomputed features keep databases off the hot path and make latency predictable. The cost is staleness of seconds to a day, depending on the feature, and a feature pipeline to run.
- **Bloom filter for seen state vs an exact set:** a Bloom filter is much smaller, at the cost of occasionally hiding an unseen post.
- **Graceful fallbacks vs strict quality:** a chronological feed when ranking is down is less engaging but far better than an error.

## Gotchas

- **Offset pagination on a feed.** New posts and changing scores shift positions between requests, so offsets produce duplicates and skips. Paginate with an opaque cursor into a frozen snapshot.
- **Re-ranking on every page fetch.** The order changes between pages, so posts are duplicated or skipped and every page pays full ranking cost. Rank once per session and page through the snapshot.
- **Treating ranking as a simple `ORDER BY`.** Scores are per viewer, depend on fast-moving features and an expensive model, and the final order applies rules across neighbours. Design a retrieval → ranking → filtering pipeline.
- **Running the heavy model on every candidate.** Use a cheap first stage to cut the set.
- **Computing features from primary databases during ranking.** Precompute them into a feature store.
- **Counting "included in a response" as seen.** Only client impressions count.
- **No fallback when ranking fails.** Serve a chronological feed rather than an error.
- **Recomputing features for training instead of logging them at serving time**, causing training-serving skew.

## Interview Questions

**Q (High): Why can't you rank the feed with ORDER BY on a score column?**

Answer: Because there's no single score. A post's score depends on who's viewing it, so you'd need one score per viewer per post, trillions of values that are mostly never read. Scores also depend on features that change by the minute (engagement velocity, recency, the viewer's recent activity), so stored scores go stale immediately. The model is too expensive to run on everything. And the final order applies rules across neighbouring items, like diversity and ad slots, that a per-row sort can't express. So the design retrieves a bounded candidate set per request, ranks it in stages with fresh features, applies rules and caches the result for the session.

The trap: "Store a relevance score on each post, index it, and `ORDER BY score DESC`, recomputed nightly." There's no single score per post: it differs per viewer and goes stale within minutes.

**Q (High): How do you paginate a ranked feed?**

Answer: Rank once at the start of a session, store the ordered list of post IDs as a session snapshot with a TTL, and return an opaque, signed cursor containing the session ID and a position. Each next page reads the next slice of the snapshot and hydrates it. The list doesn't change during the session, so there are no duplicates or skips, and later pages are cheap. New content arrives through refresh, which starts a new session excluding what was already shown.

The trap: "`?offset=10&limit=10`, like any list endpoint." The ranked list moves between requests, so posts show up twice or never.

**Q (High): Page 2 re-runs the ranking pipeline with fresh features. What goes wrong?**

Answer: The order changes between requests. A post that was 8th on page 1's ranking can be 12th now and appear again on page 2, and a post that was 12th can move to 8th and never be shown. Filtering already-returned IDs fixes duplicates but not skips, and the user sees an order that jumps. It's also expensive: every page pays for retrieval, feature fetches and two model stages instead of one memory read. Freeze the order per session instead.

The trap: "Re-rank each page so the user always gets the freshest order." Positions shift between pages, so posts are duplicated or skipped, and every page pays the full ranking cost.

**Q (High): Walk through the ranking pipeline and its latency budget.**

Answer: Retrieval gathers about 2,000 candidates from the user's inbox, from large pages and groups pulled at request time, and from recommendation sources, each with a deadline (≈50 ms). Hard filters remove seen, blocked, deleted and ineligible posts. Batched multi-gets fetch user, post and viewer-author features from the online feature store (≈60 ms). A light first-stage model scores everything and keeps the top 500 (≈30 ms). A heavy model predicts several engagement probabilities, combined with product weights into a value score (≈90 ms). A final pass applies diversity, integrity and ad slots (≈20 ms). The result is stored as a snapshot and page 1 is hydrated (≈30 ms). That's about 300 ms with a little slack.

The trap: Running the heavy model over every candidate, or leaving out the latency budget and the per-stage timeouts.

**Q (Medium): Where do candidates come from, and would you fan out every post?**

Answer: Mostly from a per-user candidate inbox filled by fan-out on write: posts from friends and smaller pages are pushed as small entries when created. Posts from pages with tens of millions of followers and very busy groups aren't fanned out. They're pulled from hot caches at retrieval time, the same hybrid as Twitter's celebrities. Out-of-network recommendations come from separate retrieval systems. Inboxes exist only for active users and are rebuilt by a pull when someone returns.

The trap: Fanning out everything, including posts from huge pages, or pulling everything at request time and blowing the retrieval budget.

**Q (Medium): The second-stage ranking service is down. What does the user see?**

Answer: A feed that's somewhat less relevant but still loads. The feed service has a deadline for each stage and fallbacks: use first-stage scores if the heavy model times out, use default values for missing features, rank only pushed candidates if pulled sources are slow, and fall back to a reverse-chronological inbox if the whole ranking path is down. The response is logged as degraded so dashboards show how often this happens.

The trap: Making the feed depend synchronously on every ranking component, so one slow model makes the whole feed fail.

**Q (Medium): How do you avoid showing posts the user already saw?**

Answer: Track impressions, posts actually displayed for a minimum time and reported by the client, not posts included in responses. Write them to a per-user seen state (a time-bucketed set or a Bloom filter) through a stream job within seconds. Retrieval drops seen posts before ranking, and a new session after refresh or snapshot expiry excludes the previous session's items. Posts can deliberately come back with new social context, such as a friend's comment.

The trap: Marking everything in a response as seen, which hides posts the user never scrolled to.

**Q (Medium): How do ranking features stay fresh without hitting the databases?**

Answer: Precompute them into an online feature store. Stream jobs update fast features (a post's engagement in the last few minutes) from event streams within seconds; batch jobs compute slow ones (long-term affinities) daily. Ranking reads them with batched multi-gets. Hot keys, like a viral post's features, are replicated and cached in-process briefly. Log the exact features used at serving time so training uses the same values.

The trap: Querying the likes and comments tables during ranking for every candidate, or recomputing features for training and creating training-serving skew.

**Q (Low): A brand-new user follows nobody. What's in their feed?**

Answer: The inbox is empty, so retrieval relies on other sources: popular posts in their region and language, posts from accounts suggested during onboarding, and content similar to anything they've engaged with so far. Features are mostly defaults, so the ranker leans on post-level signals like overall engagement. As they follow accounts and interact, the inbox fills and personal features take over. The design treats "few candidates" as normal input, not an error.

The trap: Returning an empty feed, or assuming every user has a full social graph.

**Q (Low): How do you stop one author from filling the top of someone's feed?**

Answer: In the final pass after scoring: walk the ranked list and enforce rules like "no more than two consecutive posts from the same author" and a mix of content types, picking the next-best item that satisfies the constraints. This can't be part of the per-item score because it depends on the neighbouring items. Similar rules space out ads and modules.

The trap: Trying to encode diversity by penalizing an author's score globally, which hides them everywhere instead of just spreading them out.

## Mid vs Senior vs Staff

- **Mid-level:** a fan-out inbox, a ranking service that scores candidates, a cache, and cursor pagination. Knows ranking uses a model and features, though the pipeline is vague.
- **Senior:** a clear funnel with stage sizes and a latency budget; precomputed features in a feature store; the session snapshot and why re-ranking per page breaks pagination; seen state from real impressions; deadlines and fallbacks for every stage.
- **Staff:** treats the feed as a system with feedback loops: logging features at serving time to avoid training-serving skew, exploration traffic to keep training data informative, experiment infrastructure for model rollouts, and value-model weights as a product decision with integrity guardrails. Reasons about the cost of ranking compute and the levers to reduce it under load.

## Self-Assessment

- [ ] Draw the ranking funnel with candidate counts and a latency budget for each stage.
- [ ] Explain four reasons a ranked feed can't be an `ORDER BY`.
- [ ] Design cursor pagination over a session snapshot and handle snapshot expiry, the end of the snapshot and new posts.
- [ ] Explain why offset pagination and re-ranking per page both cause duplicates and skips.
- [ ] Describe the two caches in a feed (candidate inbox, ranked snapshot) and what each is for.
- [ ] List the fallbacks that keep the feed loading when each ranking component fails.

## Links

- **Reuses:** [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [8.1 REST API design](../phase-08-apis-and-architecture/01-rest-api-design.md), [10.4 Fan-out on write vs read](../phase-10-scaling-patterns/04-fan-out-on-write-vs-read.md)
- **Next:** [11.5 Instagram](05-instagram.md)
