# 11.23 Quora

## Quick Reference

| | |
|---|---|
| Core problem | A read-heavy Q&A site: hundreds of millions of questions and answers, pages rendered tens of thousands of times a second with answers ranked by votes, a personalised feed of followed topics, and search |
| Data model | Questions, answers, votes, topics and follows. **Answers are sharded with their question** (shard key `question_id`), so a question page is one shard. Votes are a table of record with one row per (user, answer) |
| Vote counts | **Denormalized counters** on each answer, updated by the delta when a vote is cast or changed; read from cache. Sharded counters or batched increments for hot counters like views |
| Answer ranking | A precomputed score per answer: vote confidence (Wilson lower bound), author expertise in the topic, freshness and exploration for new answers. Recomputed asynchronously after votes |
| Feed | Hybrid fan-out: topics with millions of followers are **pulled** from per-topic candidate lists at read time; people with small followings are pushed; candidates ranked per user and cached |
| Search | An **inverted index** (Elasticsearch) fed from the database by CDC, ranking by text relevance and popularity. The same index and embeddings power related questions and duplicate detection |
| Biggest traps | Counting votes on every read; search with SQL `LIKE` queries |

## What's Being Tested

Quora is a straightforward product with a few well-known traps, which makes it a test of fundamentals:

- **Data modeling from access patterns** (6.1). The interviewer wants the queries listed before the tables, and a shard key chosen so the most common page (a question with its answers) doesn't scatter across shards.
- **Read-path denormalization:** vote counts, answer counts and follower counts are read millions of times for every write. Computing them on read (`COUNT(*)`) is the classic mistake; maintaining them on write, correctly when votes change, is the expected answer (5.18).
- **Ranking that isn't just a sort by net votes.** A new answer with 2 upvotes and 0 downvotes shouldn't beat one with 900 and 50, and new answers need a chance to be seen.
- **Feed fan-out** (10.4) when the things you follow are topics with tens of millions of followers.
- **Search done properly** (5.15): an inverted index with relevance ranking, kept in sync from the database, not `LIKE '%term%'`.

## Try It First

Attempt this in 45 minutes before reading on: design a Q&A site with 100 million daily users, 500 million questions and 1 billion answers. Users ask and answer questions, upvote and downvote answers, follow topics and people, read a personalised feed, and search. A question page shows answers ranked by quality with their vote counts.

## Requirements

### Functional

- Ask a question, tagged with topics; answer questions; comment on answers.
- Upvote and downvote answers (one vote per user per answer, changeable).
- Question pages show answers ranked by quality, with vote counts.
- Follow topics, people and questions; a home feed of relevant answers.
- Search questions and answers; show related questions; suggest duplicates when asking.
- Notify followers of a question when it gets a new answer.

### Non-functional

- 100 million daily users; 2 billion page views a day.
- Read-heavy: about 40 page views for every write (vote, answer, question), and each page reads ten or more answers' counts, so counter reads outnumber counter writes by several hundred to one.
- Question pages under 200 ms at p99.
- A user's own vote and answer appear immediately to them; others may see counts a few seconds late.
- Search results within a few seconds of content being posted.

### Out of scope

- Ads and monetisation.
- Spaces, messaging and paid subscriptions.
- Spam and quality classification in depth (mentioned where it affects the design).

## Estimation

**Reads.**

- 2 billion page views/day ≈ 23,000/s on average, about **70,000/s** at peak.
- About 70% are question pages, each showing 5–10 answers with counts and authors: about **50,000 question pages/s** at peak.
- A large share comes from logged-out visitors arriving from search engines, whose pages are identical for everyone.

**Writes.**

- New questions: 200,000/day (about 2/s). New answers: 1 million/day (about 12/s).
- Votes: 50 million/day ≈ 600/s on average, a few thousand per second at peak.
- Ratio: about 23,000 page views a second against about 600 writes a second on average, roughly **40:1**. Each question page reads about 10 answers' counts, so counter reads (around 230,000/s, 500,000/s at peak) outnumber vote writes by about 400:1. That gap is what justifies maintaining counts on write.
- Answer views (for "1.2M views" and ranking signals): 2B page views × about 5 answers seen ≈ **10 billion view increments/day**, about 115,000/s. Views, not votes, are the hot counter.

**Storage.**

- Questions: 500M × about 300 bytes ≈ 150 GB.
- Answers: 1B × about 2 KB ≈ 2 TB (plus images in a blob store).
- Votes: around 10 billion rows × about 30 bytes ≈ 300 GB.
- Follows: a few billion rows.
- All of this fits comfortably in a sharded relational database; the challenge is read throughput, not size.

**Counting on read.** A question page with 10 answers, computing each count with `COUNT(*)` over the votes table, at 50,000 pages/s is 500,000 count queries/s, some over answers with 100,000 votes. That's why counts are stored.

## Storage Schema

Start from the access patterns (6.1):

| Access pattern | Volume | Served by |
|---|---|---|
| Question page: question, ranked answers, counts, authors, my votes | Very high | `questions` + `answers` by `question_id` (one shard), `answer_stats`, user cache, `votes` by user |
| Home feed | High | Feed service from topic candidate lists and follows |
| Topic page: top recent questions | Medium | Per-topic candidate lists |
| Profile: a user's answers | Medium | `answers_by_author` index table |
| Vote, answer, ask, follow | Low | Writes to the tables below |
| Search, related questions | Medium | Search index, precomputed related lists |

**Tables** (sharded MySQL or Postgres, or a distributed SQL store):

| Table | Key | Columns | Shard key |
|---|---|---|---|
| `questions` | `question_id` | `title`, `details`, `author_id`, `created_at`, `canonical_id` (for merged duplicates), `status` | `question_id` |
| `answers` | `(question_id, answer_id)` | `author_id`, `body_ref`, `created_at`, `edited_at`, `status` (visible, collapsed, deleted) | `question_id` |
| `answer_stats` | `(question_id, answer_id)` | `upvotes`, `downvotes`, `comment_count`, `rank_score`, `score_updated_at` | `question_id` |
| `answers_by_author` | `(author_id, created_at, answer_id)` | `question_id` | `author_id` |
| `answer_home` | `answer_id` | `question_id` (current; changes only on merges) | `answer_id` |
| `votes` | `(user_id, answer_id)` | `value` (+1, −1, 0), `updated_at` | `user_id` |
| `question_topics` | `(question_id, topic_id)` | | `question_id` |
| `follows` | `(follower_id, target_type, target_id)` | `created_at` | `follower_id` |
| `topics` | `topic_id` | `name`, `follower_count` | `topic_id` |
| `user_topic_expertise` | `(user_id, topic_id)` | `score` (from upvotes on their answers in that topic) | `user_id` |

Notes:

- **Answers live with their question.** The question page reads one shard with an index on `(question_id, rank_score)`, rather than gathering answers from every shard.
- **`answers_by_author`** is a second copy for the profile page, maintained from change events (8.9), because the profile query has a different key.
- **Votes are sharded by user,** because the query that needs individual vote rows is "which of these 10 answers have I voted on?", which is one shard per viewer. Totals per answer come from `answer_stats`, never from counting votes.
- Answer bodies can be large and are stored in a document store or blob store, referenced by `body_ref`, and cached heavily.

**Other stores:** Redis for caches, feed candidate lists and view counters; Elasticsearch for search; a vector index for related questions; Kafka for change events.

## High-Level Design

```mermaid
graph LR
  U[Users] --> CDN[CDN<br/>logged-out pages]
  CDN --> WEB[Web and API servers]
  U --> WEB
  WEB --> C[(Cache: questions, answers,<br/>stats, users)]
  WEB --> DB[(Sharded SQL<br/>questions, answers, votes, follows)]
  WEB --> FEED[Feed service]
  WEB --> SRCH[Search service]
  DB -->|CDC| K[[Kafka: changes]]
  K --> RANK[Ranking worker<br/>rank_score]
  K --> IDX[Indexer] --> ES[(Search index)]
  K --> TC[Topic candidates builder] --> TCL[(Topic candidate lists)]
  K --> NOTIF[Notifications]
  VC[View counters<br/>batched] --> DB
  FEED --> TCL
  FEED --> DB
  SRCH --> ES
  REL[Batch: related questions<br/>embeddings] --> RQ[(Related lists)]
  WEB --> RQ
```

- **Writes** (ask, answer, vote, follow) go to the sharded database. Each change is published through CDC to Kafka.
- **Consumers** of the change stream: the ranking worker recomputes answer scores, the indexer updates search, the topic builder maintains per-topic feed candidates, and notifications go to followers.
- **Reads** go through caches. Logged-out pages are cached whole at the CDN for a short time; logged-in pages are assembled from cached objects plus the viewer's own vote states.

## API Design

```
POST /v1/questions        { "title": "...", "details": "...", "topics": ["t_12", "t_88"] }
  201: { "question_id": "q_1", "possible_duplicates": [ { "question_id": "q_77", "title": "..." } ] }

POST /v1/questions/{qid}/answers      { "body": "..." }   -> 201 { "answer_id": "a_9" }

PUT  /v1/answers/{aid}/vote           { "value": 1 }       // 1, -1 or 0 (remove); idempotent
  200: { "value": 1, "upvotes": 1841, "downvotes": 22 }

GET  /v1/questions/{qid}?answers_cursor=...&limit=10
  200: { "question": {...}, "answer_count": 214,
         "answers": [ { "answer_id", "author": {...}, "snippet", "upvotes", "my_vote": 1, "views" } ],
         "next_cursor": "..." }

GET  /v1/feed?cursor=...
GET  /v1/search?q=how+does+raft+work&type=question
GET  /v1/questions/{qid}/related
POST /v1/follows          { "target_type": "topic", "target_id": "t_12" }
```

- **Voting is a `PUT` of the desired state,** not "add one". Repeating the request has no extra effect, and switching from up to down is one request.
- Question responses include `my_vote` for the viewer, from the viewer's vote shard, so the UI shows the correct button state.

## Detailed Design

### The question and answer model

The model is simple; the decisions that matter are about keys and copies:

- **A question page is the most common read,** so everything it needs from the database is on one shard: the question row, its answers and their stats, all keyed by `question_id`. A secondary index on `(question_id, rank_score DESC)` returns the top answers in order.
- **The viewer's votes** come from a second, single-shard query: `SELECT answer_id, value FROM votes WHERE user_id = ? AND answer_id IN (...)`.
- **Authors** (names, photos, credentials) come from a user cache, a multi-get by ID.
- **Answer bodies** are cached by `answer_id`. Edits update the body and invalidate the cache entry.

**Duplicates and merging.** Many questions are asked repeatedly ("How do I learn Python?" in 50 forms). When questions are merged, the duplicate gets `canonical_id` pointing to the canonical question, its answers and their stats are moved there (rewritten under the canonical `question_id`, since answers are sharded by question), `answer_home` is updated, and its URL redirects. `answer_id`s don't change, so votes sharded by user stay valid. Search and related-question suggestions at ask time prevent many duplicates before they're created.

**Status, not deletion.** Answers are collapsed (low quality, spam) or deleted by setting `status`, so moderation is reversible and counts can be adjusted consistently.

### Vote counts without counting

The tempting implementation counts on read:

```sql
SELECT COUNT(*) FILTER (WHERE value = 1), COUNT(*) FILTER (WHERE value = -1)
FROM votes WHERE answer_id = $1;
```

On every render of every answer on every page, that's hundreds of thousands of count queries a second, each scanning all of an answer's votes (and, with votes sharded by user, scanning every shard). Counts change far less often than they're read: 600 votes a second against 500,000 count reads.

**Store the counts and maintain them on write.** A vote is a state change for one (user, answer) pair: from none, up or down, to none, up or down. The counters change by the difference between the old and new state, inside the same transaction as the vote row, so they can't drift. Because votes are sharded by user and stats by question, a single transaction can't span both. The robust approach is to make the vote row the record and update the counters from the change event, idempotently:

```typescript
// 1) Record the vote on the user's shard and capture the transition.
export async function castVote(userId: string, answerId: string, value: -1 | 0 | 1) {
  return votesDb(userId).tx(async tx => {
    // Make sure the row exists first: FOR UPDATE can't lock a row that isn't there, so two
    // concurrent first votes would both read "no vote" and both emit version 1.
    await tx.exec(
      `INSERT INTO votes (user_id, answer_id, value, version) VALUES ($1, $2, 0, 0)
       ON CONFLICT (user_id, answer_id) DO NOTHING`, [userId, answerId]);
    const prev = await tx.one(
      `SELECT value, version FROM votes WHERE user_id = $1 AND answer_id = $2 FOR UPDATE`,
      [userId, answerId]);                                                     // now always locks a real row
    if (prev.value === value) return { changed: false };                       // idempotent repeat

    const version = prev.version + 1;
    await tx.exec(
      `UPDATE votes SET value = $3, version = $4, updated_at = now() WHERE user_id = $1 AND answer_id = $2`,
      [userId, answerId, value, version]);
    // Outbox row in the same transaction (8.9): the counter update will happen exactly once per transition.
    await tx.exec(`INSERT INTO outbox (event_id, type, payload) VALUES ($1, 'VoteChanged', $2)`,
      [`${userId}:${answerId}:${version}`, { answerId, from: prev.value, to: value }]);
    return { changed: true };
  });
}

// 2) Apply the delta to the answer's stats on its question's shard, once per event.
export async function onVoteChanged(ev: { eventId: string; answerId: string; from: number; to: number }) {
  const up = (ev.to === 1 ? 1 : 0) - (ev.from === 1 ? 1 : 0);
  const down = (ev.to === -1 ? 1 : 0) - (ev.from === -1 ? 1 : 0);
  const questionId = await answerHome(ev.answerId);       // current question, cached; changes on merges
  await questionsDb(questionId).tx(async tx => {
    const fresh = await tx.exec(
      `INSERT INTO applied_events (event_id, applied_at) VALUES ($1, now()) ON CONFLICT DO NOTHING`, [ev.eventId]);
    if (fresh.rowCount === 0) return;                                          // already applied
    await tx.exec(
      `UPDATE answer_stats SET upvotes = upvotes + $1, downvotes = downvotes + $2
       WHERE question_id = $3 AND answer_id = $4`, [up, down, questionId, ev.answerId]);
  });
  await cache.del(`stats:${ev.answerId}`);
  await rankQueue.enqueueDebounced(ev.answerId, { delayMs: 30_000 });          // rescore soon, not per vote
}
```

- The **voter** sees their own change immediately: the API returns the new state, and the client adjusts the displayed count by the delta. Everyone else sees it within seconds, once the event is applied.
- **Deduplication** by event ID makes the counter update idempotent when Kafka redelivers (7.6). `applied_events` only needs to outlive Kafka's redelivery window, so rows older than the topic's retention (say 7 days) are dropped by time partition.
- **The event doesn't carry the question ID.** Answers move when questions are merged, so a vote cast before a merge and applied after it would update the old question's shard. The consumer looks up the answer's current question in `answer_home` (cached, invalidated on merge). Deltas that race with the move itself are caught by reconciliation for merged answers.
- **Reconciliation:** a periodic job recomputes counts from the votes table for a sample of answers (and for any answer on request) and corrects drift. With idempotent deltas, drift should be rare, but a check makes it visible.

**Hot counters.** Votes on a single answer rarely exceed a few per second, which one row handles. **Views** are different: 115,000 increments a second, concentrated on popular answers. Writing each view to the database would be pointless. Views are counted in memory on each web server, flushed every few seconds as one increment per answer, or in Redis with periodic roll-ups into the database (5.18). The displayed number ("1.2M views") doesn't need to be exact to the second.

### Ranking answers

Sorting by net votes (upvotes minus downvotes) has three problems:

- It favours **old answers**, which have had years to collect votes, over better new ones.
- It ignores **confidence:** 2 up and 0 down (100% positive, tiny sample) vs 900 up and 50 down.
- It ignores **who wrote it:** an answer by a practising doctor on a medical question should start with more trust than an anonymous one.

**A practical score**, stored as `rank_score` and recomputed asynchronously:

- **Vote confidence:** the lower bound of the Wilson score interval for the proportion of upvotes. It's high only when the proportion is high and there are enough votes to be confident. 2 up and 0 down gives about 0.34; 900 up and 50 down gives about 0.93.
- **Engagement per view:** upvotes relative to views, which rewards answers that readers who see them like, not just answers that are seen most.
- **Author expertise:** the author's credibility in the question's topics (`user_topic_expertise`, derived from upvotes on their past answers in those topics).
- **Freshness and exploration:** a new answer gets a temporary boost so it's shown to some readers and collects votes; otherwise it could never climb past established answers.
- **Penalties:** collapsed or reported answers, very short answers, low-quality classifier scores.

```typescript
// Lower bound of the Wilson score interval (z = 1.96 for 95% confidence).
export function wilsonLowerBound(up: number, down: number, z = 1.96): number {
  const n = up + down;
  if (n === 0) return 0;
  const p = up / n;
  const z2 = z * z;
  return (p + z2 / (2 * n) - z * Math.sqrt((p * (1 - p) + z2 / (4 * n)) / n)) / (1 + z2 / n);
}

export function rankScore(a: AnswerSignals, now: number): number {
  const quality = wilsonLowerBound(a.upvotes, a.downvotes);
  const perView = a.views > 100 ? Math.min(1, (a.upvotes / a.views) * 20) : 0;
  const expertise = Math.min(1, a.authorTopicScore / 100);
  const ageDays = (now - a.createdAt) / 86_400_000;
  const exploration = a.upvotes + a.downvotes < 10 ? 0.3 * Math.exp(-ageDays / 3) : 0;
  return 0.5 * quality + 0.2 * perView + 0.2 * expertise + exploration - a.penalty;
}
```

The weights are tuned with experiments in production; at large scale the formula becomes a learned model on the same signals. The architecture is what matters: the score is computed **off the read path**, debounced (a popular answer receiving 50 votes in a minute is rescored once, not 50 times), written to `answer_stats.rank_score`, and read through the `(question_id, rank_score)` index.

### The home feed

A user follows topics (often dozens), people and questions. The feed shows good, recent answers from those sources, personalised.

**Why not push everything (10.4):** a topic such as "Technology" has tens of millions of followers. Pushing each new answer in it into every follower's feed would be tens of millions of writes per answer, mostly for users who won't log in this week. Topics are the extreme celebrity case.

**Hybrid design:**

- **Topic candidate lists (pull):** for each topic, a stream job keeps a ranked list of recent, high-scoring answers (the top few hundred from the last few days) in Redis, updated as answers are posted and scored. Topics are a few million in number, and only active ones need lists.
- **People (push for small followings):** when someone a user follows answers a question, push the answer ID into the follower's small inbox list, as in a Twitter-style feed, for authors with modest followings. Prolific writers with millions of followers are pulled like topics.
- **Building the feed on read:** take the user's followed topics and people, read candidate lists and inbox, merge a few thousand candidates, remove what the user has already seen (a recent-seen set), and rank with a per-user model (topic affinity, author affinity, answer score, freshness, diversity so one topic doesn't dominate).
- **Caching:** the ranked feed for a session is cached as a list of IDs, so scrolling paginates through it by cursor without re-ranking, and is rebuilt after a short time or on a new session. Feeds are only built for users who show up.

```mermaid
graph LR
  A[New answer scored] --> TL[Topic candidate lists<br/>per topic, top recent]
  A --> IN[Follower inboxes<br/>authors with small followings]
  R[User opens feed] --> M[Merge candidates:<br/>followed topics + inbox + popular authors]
  TL --> M
  IN --> M
  M --> F[Filter seen, rank per user]
  F --> CF[(Cached feed IDs<br/>paginate by cursor)]
```

### Search and related questions

**Why not `LIKE`.** `SELECT ... WHERE title LIKE '%raft consensus%'` has three problems:

- A B-tree index can't serve a pattern with a leading wildcard, so every query **scans every row**: 500 million questions, on the transactional database, for every search.
- It matches **substrings, not words:** "raft" matches "craft" and "draft"; "consensus algorithm" doesn't match "algorithms for consensus".
- It has **no ranking:** results come back in arbitrary order, with no notion of relevance or quality.

**An inverted index (5.15):** Elasticsearch or OpenSearch indexes questions (title boosted, details, topics) and answers (text, linked to their question):

- **Analysis:** text is tokenised, lowercased, stemmed and normalised identically at index and query time, so "algorithms" matches "algorithm".
- **Ranking:** BM25 relevance, combined with quality signals (answer count, follower count, top answer score), so a well-answered question outranks an unanswered one with the same words.
- **Sharded by document,** with replicas for query throughput.
- **Fed by CDC:** question and answer changes flow from the database to Kafka to an indexer. The database stays the source of truth: if the index is lost or the mapping changes, it's rebuilt from the database. Writing to the index directly from the API alongside the database risks the two drifting apart.
- **Typeahead** when asking: a prefix index on question titles suggests existing questions as the user types (11.7).

**Related questions and duplicates.**

- **Offline:** a batch job computes an embedding for each question (title and top answer), finds its nearest neighbours in a vector index (5.19), and combines that with co-engagement signals (people who read A also read B). The result is a list of related question IDs per question, stored and refreshed daily.
- **At ask time:** the new question's embedding and a text search over titles return likely duplicates, shown before posting ("Your question may already have an answer"). Very close matches can be merged by moderators or automatically.

### Caching and logged-out traffic

- **Logged-out page views** (a large share, from search engines) are the same for everyone, so the rendered page is cached at the CDN for a minute or two. Counts may be slightly stale, which is acceptable.
- **Logged-in pages** are assembled from cached objects: the question, answer bodies, `answer_stats` (short TTL, invalidated on change), authors. Only the viewer's vote states and personalised parts are fetched per request.
- **Hot questions** (linked from a news site) can make one question's cache keys very hot. Local in-process caches with a short TTL and request coalescing protect the cache cluster (10.3).

### Notifications (if asked)

When a question gets a new answer, its followers (and the asker) are notified. The answer event goes to a notification service (11.11), which fans out to followers in batches through a queue, respecting user preferences and digesting ("5 new answers to questions you follow"). A question with a million followers is fanned out asynchronously, off the answer-posting path.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Counting on read | Hundreds of thousands of count queries a second | Denormalized counters updated by delta from vote events |
| Counter drift | Wrong displayed counts | Outbox events, idempotent application by event ID, periodic reconciliation |
| Hot view counters | 115,000 increments a second | In-memory or Redis batching, periodic flushes |
| Search load and quality | Table scans, bad results | Inverted index fed by CDC, BM25 plus quality ranking |
| Topic fan-out | Millions of writes per answer | Pull topic candidate lists; push only for small followings |
| Scattered question pages | Many shards per page | Answers and stats sharded by `question_id` |
| Logged-out traffic spikes | Origin overload | CDN page caching, object caches, request coalescing |
| Old answers dominating | Stale rankings | Wilson confidence, per-view engagement, exploration for new answers |

## Distinctive Component

**Denormalized, event-driven answer stats.** Votes are recorded once per (user, answer) on the voter's shard, and each change carries its transition (from up to down, say) through an outbox to the question's shard, where the delta is applied exactly once and a rescore is scheduled. The question page then reads ready-made counts and scores through one index on one shard, at a few thousand writes a second against hundreds of thousands of reads. The same change stream feeds search, topic candidate lists and notifications, so every read-optimised view stays derived from one source of truth.

## With More Time

- **A learned answer-ranking model** trained on reading time, votes and expert feedback.
- **Spam and quality classifiers** at posting time, with collapsed answers.
- **Multilingual sites** with translated questions linked across languages.
- **Credibility and expertise** shown on answers, verified for professionals.
- **Answer drafts and edits** with history.
- **Anti-brigading:** detecting coordinated voting.

## Trade-offs

- **Counters on write vs counting on read:** cheap reads at the cost of keeping the counters correct (outbox, idempotent deltas, reconciliation).
- **Votes sharded by user vs by answer:** cheap "my votes" lookups and spread write load, at the cost of not being able to count from the votes table cheaply, which counters make unnecessary.
- **Answers sharded with questions:** one-shard question pages at the cost of a second copy (`answers_by_author`) for profiles, and of moving answers when questions merge.
- **Pull vs push for the feed:** pull for topics avoids enormous fan-out at the cost of read-time merging; push for small followings keeps reads cheap.
- **Wilson-style ranking vs net votes:** fair to new and small-sample answers, harder to explain, and needs tuning.
- **CDC-fed search vs direct writes:** a short indexing delay in exchange for an index that can always be rebuilt and never drifts silently.

## Gotchas

- **Counting votes on every read.** A `COUNT(*)` per answer per page view is hundreds of thousands of queries a second for numbers that change a few hundred times a second. Store counters and update them by delta when votes change.
- **Search with SQL `LIKE` queries.** A leading wildcard scans every row, matches substrings instead of words and can't rank. Use an inverted index fed from the database by CDC.
- **Incrementing on every vote request** instead of applying the transition, so repeated or changed votes double-count.
- **Sorting answers by net votes,** so old answers stay on top forever and new ones never get seen.
- **Pushing answers into the feeds of every follower of a topic** with millions of followers.
- **Sharding answers by answer ID,** so every question page is a scatter-gather.
- **Writing to the search index and the database separately** from the API.

## Interview Questions

**Q (High): How do you show the vote count for each answer on a question page?**

Answer: Read stored counters, not counts. `answer_stats` holds upvotes and downvotes per answer on the question's shard, cached. When a user votes, the vote row records their state, and the transition (none to up, up to down) produces a delta applied to the counters once, via an outbox event deduplicated by event ID. A question page then reads ten small rows or cache entries. Counting `votes` on every render would be about 500,000 count queries a second at peak, some over tens of thousands of rows.

The trap: Counting votes on every read.

**Q (High): How does search work? Why not `WHERE title LIKE '%term%'`?**

Answer: A leading-wildcard `LIKE` can't use an index, so it scans all 500 million questions per query on the transactional database, matches substrings ("raft" matches "craft"), ignores word forms and can't rank. Instead, questions and answers are indexed in Elasticsearch: tokenised, stemmed, ranked by BM25 combined with quality signals such as answer count and top-answer score. The index is fed by CDC from the database, which stays the source of truth, so the index can be rebuilt at any time.

The trap: Search with SQL `LIKE` queries.

**Q (High): What shard key would you use for answers, and why?**

Answer: `question_id`. The question page is the dominant read: it needs the question and its top answers in rank order, and with answers and their stats on the question's shard, that's one query using an index on `(question_id, rank_score)`. Sharding by `answer_id` would scatter every page across shards. The profile page, which needs answers by author, gets its own copy (`answers_by_author`, sharded by author) maintained from change events.

The trap: Choosing the shard key from the entity's own ID rather than from the main access pattern.

**Q (High): How do you rank answers on a question?**

Answer: Not by net votes, which favour old answers and ignore sample size. A stored `rank_score` combines the Wilson lower bound of the upvote proportion (confident only with enough votes), upvotes per view, the author's expertise in the question's topics, a decaying boost for new answers so they get exposure, and penalties for low-quality signals. It's recomputed asynchronously, debounced after votes, and read through an index, so ranking never happens at request time.

The trap: Sorting by net votes, so a new, better answer can never overtake one with years of votes.

**Q (High): How do you build the home feed when a topic has 50 million followers?**

Answer: Hybrid fan-out. Pushing each answer to 50 million feeds is impossible, so topics are pulled: a stream job maintains a ranked candidate list of recent good answers per topic. People with small followings push answer IDs into their followers' inboxes. When a user opens the feed, the service merges candidates from followed topics, inbox and prolific authors, removes what they've seen, ranks with a per-user model, and caches the ranked IDs for cursor pagination.

The trap: Pure fan-out on write for topics, or ranking every answer in every followed topic at read time.

**Q (Medium): A user upvotes, then changes to a downvote, and the request is retried. What happens to the counts?**

Answer: The vote endpoint sets the desired state (`PUT value = -1`), so a retry with the same state changes nothing. The vote row's transition from +1 to −1 produces one event with a version-based ID, carrying upvotes −1 and downvotes +1. The consumer applies it once, recording the event ID in the same transaction as the counter update. A periodic reconciliation recounts samples from the votes table to catch any drift.

The trap: Incrementing counters on every vote request, so retries and vote changes double-count.

**Q (Medium): How do you find related questions and stop duplicates being asked?**

Answer: Offline, compute an embedding per question, find nearest neighbours in a vector index, combine with co-reading signals, and store a list of related IDs per question, refreshed daily. When someone asks a question, run a title search and an embedding lookup before posting and show likely duplicates. Confirmed duplicates are merged: the duplicate points to a canonical question, its answers move, and its URL redirects.

The trap: Computing similarity across all questions at request time.

**Q (Medium): Half your traffic is logged-out visitors from search engines. How does that change the design?**

Answer: Their pages are identical for everyone, so the full rendered page is cached at the CDN for a minute or two, which absorbs most of that traffic, at the cost of slightly stale counts. Logged-in pages are assembled from cached objects plus the viewer's vote states. Hot questions get local in-process caching and request coalescing so one viral link doesn't overload a cache node.

The trap: Rendering every page from the database per request, treating logged-out readers like logged-in ones.

**Q (Medium): How do you count answer views?**

Answer: Views are the hot counter: about 115,000 increments a second, concentrated on popular answers. Count them in memory on each web server (or in Redis) and flush aggregated increments every few seconds, one update per answer per flush, with periodic roll-ups into `answer_stats`. Exactness to the second doesn't matter for "1.2M views".

The trap: One database write per view, on one row for a popular answer.

**Q (Medium): A new answer was posted a minute ago, but search doesn't find it yet. Is that a problem?**

Answer: No, it's expected: search is a derived index fed by CDC, a few seconds behind the database. The author sees their answer on the question page immediately, because that reads the database and cache. What matters is that the index is derived from the database, so it can be rebuilt and never silently disagrees forever. Indexer lag is monitored and alerted on.

The trap: Writing to the search index directly from the API alongside the database, which drifts when one write fails.

**Q (Low): How are followers of a question notified of a new answer?**

Answer: The answer's change event goes to the notification service, which reads the question's followers in batches and enqueues notifications asynchronously, applying user preferences and digests ("5 new answers to questions you follow"). Posting the answer never waits for this, even for a question with a million followers.

The trap: Notifying followers synchronously inside the answer-posting request.

## Mid vs Senior vs Staff

- **Mid-level:** tables for questions, answers and votes; caches for pages; a search engine instead of `LIKE`; stored vote counts.
- **Senior:** lists access patterns first and picks `question_id` as the shard key; maintains counters by delta through an outbox with idempotent application and reconciliation; ranks with confidence and exploration; builds a hybrid feed with topic candidate lists; feeds search from CDC; batches view counters.
- **Staff:** treats every read-optimised structure (counters, scores, feeds, search, related lists) as derived from one source of truth with a rebuild path; designs for logged-out traffic and hot questions; frames ranking as a product system with experiments and quality signals.

## Self-Assessment

- [ ] List the main access patterns and derive the shard keys from them.
- [ ] Maintain vote counters by delta, idempotently, and explain why counting on read fails.
- [ ] Compute a Wilson lower bound and explain why it beats net votes.
- [ ] Design a hybrid feed for followed topics with huge followings.
- [ ] Explain why `LIKE` fails and design CDC-fed search.
- [ ] Handle view counting, caching and logged-out traffic.

## Links

- **Reuses:** [5.15 Distributed search](../phase-05-building-blocks/15-distributed-search.md), [5.18 Sharded counters](../phase-05-building-blocks/18-sharded-counters.md), [6.1 Data modeling](../phase-06-databases/01-data-modeling.md), [10.4 Fan-out on write vs read](../phase-10-scaling-patterns/04-fan-out-on-write-vs-read.md)
- **Next:** [11.24 Payment system](24-payment-system.md)
