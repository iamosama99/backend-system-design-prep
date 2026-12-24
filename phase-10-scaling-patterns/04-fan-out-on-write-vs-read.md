# 10.4 Fan-out on Write vs Read

## Quick Reference

| | |
|---|---|
| Fan-out on write (push) | When someone posts, insert the post ID into every follower's precomputed timeline. Reads are one lookup; writes cost one insert per follower |
| Fan-out on read (pull) | Store each post once; when someone opens their feed, fetch recent posts from everyone they follow and merge. Writes are cheap; reads cost one query per followee |
| Hybrid and cost math | Push for ordinary accounts, pull for accounts with huge followings, merged at read time: the standard answer for Twitter-style feeds. Push ≈ posts × followers writes; pull ≈ feed loads × followees reads |
| Storing timelines | A capped list of post IDs per user in an in-memory store (hundreds of entries), hydrated from a post cache on read; only for active users |
| Biggest traps | Pure fan-out on write for accounts with millions of followers; pure fan-out on read for heavy readers; precomputing timelines for users who never log in |

## What Is This?

Many products show each user a personalized stream assembled from many sources: a social timeline of posts from followed accounts, a news feed, an activity feed of what teammates did, a notification inbox. The core question is **when to do the assembly work**:

- **On write (push):** when content is created, deliver it to every recipient's stream immediately. Each user's feed is precomputed and ready.
- **On read (pull):** store content once at its source, and assemble each user's feed when they ask for it.

The same question shows up beyond feeds: sending notifications to followers, delivering messages to group members (10.6), and updating materialized views (10.1). It's one of the most common trade-offs in design interviews, usually asked through Twitter (11.3), a news feed (11.4) or Instagram (11.5).

## Why Does It Exist?

A naive feed query, "posts by anyone I follow, newest first", is simple in SQL:

```sql
SELECT p.* FROM posts p
JOIN follows f ON f.followee_id = p.author_id
WHERE f.follower_id = $1
ORDER BY p.created_at DESC LIMIT 50;
```

At small scale it's fine. At scale it isn't: a user following 1,000 accounts makes the database find and merge recent posts across 1,000 authors, which are spread over many shards once the posts table is sharded by author. Run that for every feed load, hundreds of thousands of times per second, and the database can't keep up. Caching the result doesn't help much: every user's feed is different, and it changes every time anyone they follow posts.

So the work has to move. Either pay it at write time (once per post, multiplied by followers), or make it cheap at read time (bounded, cached, parallel per followee). Which is cheaper depends on how many followers posters have, how many accounts readers follow, and how often each side acts. Social graphs are extremely skewed on both sides, so the answer is usually "both, for different accounts".

**Check yourself:** In a product where the average user posts once a week but opens the app twenty times a day, which side, write or read, does more operations? What does that suggest?

## How It Works

### Fan-out on write (push)

```mermaid
graph LR
  A[Author posts] --> PS[(Posts store:<br/>post saved once)]
  A --> Q[Fan-out queue]
  Q --> W[Fan-out workers]
  W -->|look up followers| G[(Follow graph)]
  W -->|insert post ID| T1[Timeline: follower 1]
  W --> T2[Timeline: follower 2]
  W --> T3[Timeline: follower N]
  R[Reader opens feed] -->|one lookup| T2
  T2 -->|post IDs| H[Hydrate from post cache] --> R
```

1. The post is stored once in the posts store.
2. A fan-out job is queued (5.11), so the author's request returns immediately.
3. Workers read the author's follower list in pages and insert the post ID at the head of each follower's timeline (in batches, with pipelined writes).
4. A reader's feed is one read of their timeline: a list of post IDs, then a multi-get of the posts from a cache to fill in content (hydration).

Properties:

- **Reads are fast and predictable:** one list read plus a cached multi-get, regardless of how many accounts the reader follows.
- **Writes are amplified:** one post becomes F timeline inserts, where F is the author's follower count.
- **Delivery isn't instant:** the last follower sees a post only after the fan-out reaches them, seconds for normal accounts, much longer for large ones.
- **Storage:** every post ID is stored once per follower (bounded by capping timelines).
- **Changes must fan out too:** a deleted post, an unfollow or a blocked account should remove entries. In practice, it's cheaper to filter at hydration time (skip deleted posts, posts from unfollowed or blocked authors) than to fan out deletions.

### Fan-out on read (pull)

```mermaid
graph LR
  A[Author posts] --> PS[(Author's recent posts,<br/>stored once)]
  R[Reader opens feed] --> F[Feed service]
  F -->|followees| G[(Follow graph)]
  F -->|recent posts per followee,<br/>in parallel| PS
  F -->|merge by time or rank,<br/>take top 50| R
```

1. The post is stored once, typically in a per-author recent-posts list (cached).
2. When a reader opens the feed, the service fetches their followee list, gets recent posts for each followee (in parallel, from cache), merges them (a k-way merge by time, or by score for ranked feeds), and returns the top page.

Properties:

- **Writes are cheap:** one insert per post, however many followers.
- **Reads are expensive:** K lookups per feed load, where K is the number of followees, plus the merge. A user following 5,000 accounts makes every load slow and costly.
- **Always fresh:** a post is visible the moment it's stored.
- **No wasted work for inactive users:** nothing is computed for someone who never opens the app.

### The cost math

Let:

- P = posts per second, F = average followers per post (weighted by who actually posts)
- L = feed loads per second, K = average followees per reader

| | Write cost | Read cost |
|---|---|---|
| Push | P × F timeline inserts per second | L × 1 timeline read (+ hydration) |
| Pull | P × 1 insert | L × K followee lookups (+ merge) |

A worked example, at roughly social-network scale:

- 200 million daily active users, each opening the feed 10 times a day: L ≈ 2 billion / 86,400 ≈ 23,000 loads per second on average, around 50,000 at peak.
- 100 million posts a day: P ≈ 1,160 per second, around 2,500 at peak.
- Average followers per post F = 300; average followees per reader K = 300.

| | Push | Pull |
|---|---|---|
| Write operations at peak | 2,500 × 300 = 750,000 timeline inserts/s | 2,500 inserts/s |
| Read operations at peak | 50,000 timeline reads/s | 50,000 × 300 = 15,000,000 followee lookups/s |

Push costs fewer total operations here, and more importantly it moves cost to the asynchronous write path, where it can be queued and batched, away from the latency-critical read path. That's why push is the usual default for read-heavy social feeds.

But averages hide the skew. Follower counts follow a power law: most accounts have tens or hundreds of followers, and a few have tens of millions. **One celebrity post with 50 million followers costs as much push work as 170,000 ordinary posts.** On the read side, most users follow a few hundred accounts, but some follow tens of thousands. Each extreme breaks one model:

- **Pure push** breaks on celebrities: each of their posts is a fan-out of tens of millions of inserts, taking many minutes, flooding the timeline store, and backing up the fan-out queue so ordinary users' posts are delayed too (10.3).
- **Pure pull** breaks on heavy readers and on scale generally: a user following 5,000 accounts triggers 5,000 lookups per load, and the per-load cost multiplied by tens of thousands of loads per second dominates the system.

### The hybrid

The standard design combines both, choosing per author:

- **Ordinary authors** (below a follower threshold, say 100,000 or 1 million): fan out on write into followers' timelines.
- **Large authors (celebrities):** don't fan out. Their posts stay in their own recent-posts list, which is small, extremely hot and cached everywhere.
- **At read time:** fetch the reader's precomputed timeline, fetch recent posts from the (few) celebrities they follow, merge, and return.

```typescript
const CELEBRITY_THRESHOLD = 1_000_000;
const TIMELINE_TTL_SEC = 30 * 86_400; // a timeline lives 30 days past its user's last read

// Append only to timelines that already exist. Fan-out never creates a partial timeline, and an
// inactive user's timeline expires and stops receiving writes: "active" has one definition.
const ADD_IF_EXISTS = `
  if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
  redis.call('ZADD', KEYS[1], ARGV[1], ARGV[2])
  redis.call('ZREMRANGEBYRANK', KEYS[1], 0, -801) -- keep only the newest 800 entries
  return 1
`;

// Write path: called by fan-out workers from a queue.
export async function fanOut(post: { id: string; authorId: string; createdAt: number }) {
  const author = await users.get(post.authorId);
  if (author.followerCount >= CELEBRITY_THRESHOLD) return; // pulled at read time instead

  for await (const page of followGraph.followersOf(post.authorId, { pageSize: 5_000 })) {
    const pipeline = redis.pipeline(); // on Redis Cluster, use a client that splits pipelines by node
    for (const f of page) pipeline.eval(ADD_IF_EXISTS, 1, `timeline:${f.id}`, post.createdAt, post.id);
    await pipeline.exec();
  }
}

// Read path: precomputed timeline + celebrity posts, merged.
export async function homeTimeline(userId: string, limit = 50): Promise<Post[]> {
  const key = `timeline:${userId}`;
  if (!(await redis.exists(key))) await rebuildTimeline(userId); // returning user or lost timeline: full pull, sets the TTL
  else await redis.expire(key, TIMELINE_TTL_SEC);                 // reading keeps the timeline (and its fan-out) alive

  const [pushedIds, celebIds] = await Promise.all([
    redis.zrevrange(`timeline:${userId}`, 0, limit * 2, "WITHSCORES"),
    followGraph.celebritiesFollowedBy(userId), // usually a short list
  ]);
  const celebPosts = (await Promise.all(celebIds.map((id) => recentPosts.get(id, limit)))).flat(); // hot, cached
  // Dedupe by post ID: an author who just crossed the threshold has older posts pushed and newer ones pulled.
  const merged = mergeByTime(parseScored(pushedIds), celebPosts.map((p) => ({ id: p.id, score: p.createdAt })));
  return hydrate(merged.slice(0, limit)); // multi-get from post cache; drop deleted or blocked
}
```

The threshold is a tuning knob: lowering it moves more cost to reads; raising it moves more to writes. Some systems also make the choice per follower relationship (fan out a celebrity's posts only to their most engaged followers, pull for the rest).

### Storing timelines

Precomputed timelines live in an in-memory store (Redis or a purpose-built cache), and the design keeps them small:

- **Store IDs, not posts.** A timeline entry is a post ID (8 bytes) plus perhaps the author ID and a timestamp or score, not the post body. Content is hydrated from a post cache, so edits and deletions apply everywhere without touching timelines.
- **Cap the length.** Keep the newest few hundred entries per user (Twitter described keeping about 800). Almost nobody scrolls further; older items are served by falling back to pull or a slower archive query.
- **Use an ordered structure:** a sorted set by timestamp or a list with trim on insert.
- **Estimate memory:** 100 million active users × 800 entries × ~20 bytes ≈ 1.6 TB of raw entries, so a sharded cache cluster (sharded by user ID). Real usage is several times that: a Redis sorted set with more than 128 entries switches from its compact encoding to a skiplist plus hash table, which adds on the order of 100 bytes per entry, one reason large feeds use compact list encodings or purpose-built stores. Replicas double it again. The cap and the active-user filter are what keep this affordable.
- **Treat it as a cache, not the source of truth.** If a timeline is lost (node failure, eviction), rebuild it from the follow graph and authors' recent posts, the same way as for a returning user.

### Skipping inactive users

On most platforms, a large share of accounts are inactive: they signed up and left, or visit monthly. Fanning out to them wastes writes and memory on timelines nobody reads.

- **Fan out only to active users,** and define "active" once. The simplest rule: a timeline exists only while its user is active (every read refreshes a 30-day TTL), and fan-out writes only into timelines that exist, as in the code above. Filtering on a separate `lastActiveAt` instead lets the two drift apart: a timeline that outlives the activity window stops receiving posts but is never rebuilt, so a returning user sees a feed with a month-long hole.
- **Let inactive timelines expire** with that TTL (eviction under memory pressure is just an early expiry).
- **Rebuild on return:** when a user opens the app and has no timeline, build it in full with a pull (recent posts from their followees, merged) and store it; from then on they receive fan-out again. The first load is slower, which is acceptable for a returning user.

This alone often cuts fan-out work and timeline memory by half or more.

### Fan-out for notifications

Notifications ("X posted", "Y liked your photo", "new message in #team") are fan-out on write by nature: they must reach recipients who aren't currently reading anything. The same ideas apply, plus some of their own:

- **Queue and batch:** a post by an account with 2 million followers becomes a bulk job processed in pages, not a synchronous loop. Put large fan-outs on a **separate queue** from small ones, so a celebrity's notification job doesn't delay a direct message notification.
- **Respect provider limits:** push providers (APNs, FCM), email and SMS services have rate limits; spread large sends over minutes, with retries and backoff.
- **Filter before sending:** preferences and mutes, quiet hours and time zones, deduplication (don't notify twice for one event), and relevance (not every follower needs every post notification).
- **Aggregate:** "Alice and 14 others liked your post" instead of 15 notifications; collapse within a time window.
- **Prioritize:** security alerts and direct messages ahead of social and marketing notifications.
- **Store an inbox:** a capped, per-user notification list (fan-out on write, like a timeline) for the in-app notification view, with unread counts maintained alongside.

**Check yourself:** A product's average user follows 150 accounts, but 1% of users follow over 10,000, and they open the app constantly. In a pure-pull design, roughly what share of read work comes from that 1%? What would you do for them?

## Trade-offs

| | Fan-out on write (push) | Fan-out on read (pull) | Hybrid |
|---|---|---|---|
| Read latency | Low, predictable | Grows with followees | Low; a few extra lookups for celebrities |
| Write cost | Posts × followers | One per post | Bounded: big accounts skip fan-out |
| Freshness | Delay grows with follower count | Immediate | Immediate for celebrities, seconds for others |
| Storage | Timeline per active user | Only posts | Timelines for active users |
| Fails on | Celebrities | Heavy readers, overall read volume | Complexity: two paths and a merge |
| Inactive users | Wasted work unless skipped | Free | Skip them and rebuild on return |

Other trade-offs:

- **Chronological vs ranked feeds:** a ranked feed (11.4) still needs candidates; fan-out (or pull) produces the candidate set, and a ranking step scores it at read time. Re-ranking on every page fetch can reorder items already shown, so ranked feeds snapshot the ranked list per session for pagination.
- **Fan-out deletions vs filtering at read:** removing a deleted post from millions of timelines is expensive; filtering on hydration is cheap and immediate, at the cost of slightly short pages.
- **Threshold choice:** a lower celebrity threshold cuts fan-out cost and delivery lag but adds read-time merging for more users.
- **Precompute depth:** a longer timeline cap serves deeper scrolling from memory but costs memory for every active user.

## Numbers to Know

- Push cost: posts per second × average followers. 2,500 posts/s × 300 followers = 750,000 inserts/s.
- Pull cost: feed loads per second × average followees. 50,000 loads/s × 300 = 15 million lookups/s.
- A 50-million-follower post at 100,000 inserts/s takes over 8 minutes to fan out, and blocks the queue for others if not separated.
- Timeline cap: hundreds of entries (Twitter described about 800). Entry size: about 8–20 bytes (IDs and a score).
- Timeline memory: 100 million active users × 800 × 20 bytes ≈ 1.6 TB of raw entries; several times more as Redis sorted sets, plus replicas.
- Celebrity threshold: commonly somewhere around 100,000 to 1 million followers, tuned to the traffic.
- Active-user filter: fanning out only to users active in the last ~30 days often removes half or more of the work.

## Gotchas

- **Pure fan-out on write for accounts with millions of followers.** Each of their posts is tens of millions of inserts, taking minutes to deliver and backing up the queue for everyone else. Skip fan-out for accounts over a threshold and merge their posts at read time.
- **Pure fan-out on read for heavy readers.** Users following thousands of accounts make every feed load thousands of lookups, and read volume multiplies it across the system. Precompute timelines for ordinary authors so reads are one lookup plus a small celebrity merge.
- **Precomputing timelines for users who never log in.** Inactive accounts can be most of the user base; fanning out to them wastes writes and memory. Fan out only to recently active users, expire idle timelines, and rebuild with a pull when someone returns.
- **Storing full posts in timelines,** so edits and deletions need another fan-out.
- **Uncapped timelines,** growing without limit for every user.
- **Treating the timeline cache as the source of truth,** with no rebuild path after node loss.
- **One fan-out queue for everything,** so a celebrity's job delays every other post and notification.
- **Synchronous fan-out inside the post request.**

**Check yourself:** A celebrity unfollows nobody but deletes a post 30 seconds after publishing it. In the hybrid design, what has to happen for followers to stop seeing it? What about an ordinary user who deletes a post that was already fanned out?

## Interview Questions

**Q (High): For a Twitter-style home timeline, would you use fan-out on write or on read?**

Answer: A hybrid. Feeds are read far more than they're written and reads are latency-critical, so for most accounts, push: on each post, queue a fan-out that inserts the post ID into each active follower's capped timeline in an in-memory store, and serve reads as one lookup plus hydration from a post cache. For accounts with huge followings, skip fan-out, keep their recent posts in a hot cached list, and merge them into each follower's timeline at read time. Skip inactive followers and rebuild their timelines when they return.

The trap: pure fan-out on write for accounts with millions of followers.

**Q (High): Show the cost math for push vs pull.**

Answer: Push costs posts per second × average followers in timeline writes, and one read per feed load. Pull costs one write per post, and feed loads × average followees in reads. With 2,500 posts/s and 50,000 feed loads/s at peak, and 300 followers and followees on average, push is 750,000 asynchronous writes per second while pull is 15 million synchronous lookups per second. Push wins for read-heavy feeds and puts the cost on the asynchronous path. The skew changes things at the extremes: one celebrity post is tens of millions of writes, which is why the hybrid exists.

The trap: comparing averages only, ignoring that follower counts follow a power law.

**Q (High): Why not just compute the feed on read with a cached query?**

Answer: Every user's feed is different, so a cached result is per user and changes whenever anyone they follow posts: hit ratios are low and invalidation is constant. The uncached query touches every followee's recent posts, which grows with followees and spans shards. Heavy readers following thousands of accounts make each load thousands of lookups, multiplied across tens of thousands of loads per second. Pull still has a role: for celebrity posts merged into timelines, and to rebuild timelines for returning users.

The trap: pure fan-out on read for heavy readers, assuming caching makes it cheap.

**Q (Medium): How do you store precomputed timelines, and how much memory do they take?**

Answer: As a capped, ordered list of post IDs per user (a Redis sorted set or list), trimmed to a few hundred entries on insert, sharded by user ID. Store only IDs (and perhaps author and score) and hydrate content from a post cache, so edits and deletions apply without touching timelines. Memory is roughly active users × cap × entry size: 100 million × 800 × 20 bytes is about 1.6 TB of raw entries, several times that once data-structure overhead and replicas are added. It's a cache: if lost, rebuild from the follow graph and authors' recent posts.

The trap: storing full post content in every timeline, multiplying storage and making edits a new fan-out.

**Q (Medium): Most of your accounts are inactive. How does that change the design?**

Answer: Don't fan out to them. Fan out only to users whose timeline exists, give each timeline a TTL (say 30 days) refreshed on every read, and let idle ones expire, so "has a timeline" and "receives fan-out" can never disagree. (A separate activity filter works too, but its window must match the timeline's lifetime, or a returning user keeps a stale timeline with a gap that's never rebuilt.) When an inactive user returns, build their timeline on the first load with a pull from their followees' recent posts, store it, and resume fan-out from then on. This can cut fan-out writes and timeline memory by half or more, at the cost of a slower first load for returning users.

The trap: precomputing timelines for users who never log in.

**Q (Medium): How would you send a notification to all 5 million followers of an account when it goes live?**

Answer: As an asynchronous bulk job on its own queue, separate from small, urgent notifications. Page through the follower list in batches; filter by preferences, mutes, quiet hours and recent activity; deduplicate; and send through push providers respecting their rate limits, spreading the send over minutes with retries and backoff. Write entries into recipients' in-app notification inboxes in batches. Prioritize, so this job can't delay direct messages or security alerts, and consider whether every follower needs it at all (most engaged followers first).

The trap: a synchronous loop over 5 million followers in the request, or one shared queue where the big job blocks everyone else's notifications.

**Q (Low): How do deletions, unfollows and blocks work with fan-out on write?**

Answer: Fanning removals out to every timeline is expensive and slow, so most systems filter at read time: when hydrating a timeline, drop posts that are deleted, from authors the reader no longer follows, or from blocked or muted accounts. Timelines may then return slightly fewer items, so fetch a bit more than a page. For new follows, either backfill a few recent posts from the new followee into the timeline or rely on the next read's merge. Removals can also be applied lazily in the background.

The trap: running a full reverse fan-out for every deletion, which costs as much as the original post.

## Self-Assessment

- [ ] Explain push, pull and the hybrid, and draw the write and read paths of each.
- [ ] Compute push and pull costs from post rate, feed load rate, followers and followees.
- [ ] Explain why skew in follower and followee counts breaks each pure approach.
- [ ] Design timeline storage with capped ID lists, hydration and a memory estimate.
- [ ] Skip inactive users and rebuild their timelines on return.
- [ ] Design fan-out for notifications with batching, provider limits and priorities.

## Links

- **Builds on:** [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md)
- **Used in:** [11.3 Twitter](../phase-11-design-problems/03-twitter.md), [11.4 Newsfeed](../phase-11-design-problems/04-newsfeed.md), [11.5 Instagram](../phase-11-design-problems/05-instagram.md), [11.23 Quora](../phase-11-design-problems/23-quora.md)
- **Next:** [10.5 Handling contention](05-handling-contention.md)
