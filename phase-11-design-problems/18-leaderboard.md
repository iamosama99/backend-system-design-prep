# 11.18 Leaderboard

## Quick Reference

| | |
|---|---|
| Core problem | Keep hundreds of millions of players ranked by score as scores change constantly, and answer "top 100", "my rank" and "players around me" in milliseconds |
| Core structure | A Redis sorted set per board: `ZADD` to update, `ZREVRANGE` for top N, `ZREVRANK` for a player's rank, all O(log N). 200M players is roughly 20 GB, which fits on one node |
| Scaling past one node | Shard by **score range** (rank = players in higher shards + rank within the shard), or by user with scatter-gather counts; for most players, show an approximate rank or percentile from a score histogram |
| Periods | A separate board per period (`daily:2026-12-22`, `weekly:2026-W52`, `alltime`), all updated per score event; final standings snapshotted to the database when a period closes; old keys expire |
| Source of truth | Scores live durably in a database or event log; Redis is a rebuildable view. Updates set absolute scores (`ZADD`), not increments, from an event stream keyed by player, so replays are idempotent and each player's scores apply in order |
| Biggest traps | `ORDER BY score` on the primary database for every request; sharding by user ID and then needing a global rank; no plan to rebuild if Redis is lost |

## What's Being Tested

A leaderboard is a small problem with one hard query in it, and the interviewer uses it to test whether you know your data structures and their limits:

- **Choosing the right structure.** A sorted set (a skip list plus a hash map) does ranked inserts and rank lookups in O(log N). Relational databases can return the top 100 with an index, but "what's my rank?" turns into counting millions of rows. The expected move is Redis sorted sets (5.10), with an explanation of why.
- **Knowing when one node stops being enough, and what scaling breaks.** Hash-sharding by user (6.8) is the reflex for scaling a key-value store, but it destroys the one thing a leaderboard needs: a global order. The interviewer wants the trade-offs between score-range sharding, scatter-gather counting and approximate ranks.
- **Durability of derived data.** A sorted set in memory is a cache of scores. What happens when it's gone? Candidates who say "Redis persistence" without a rebuild path from the source of truth haven't thought it through (10.2).
- **Time windows.** Daily and weekly boards, resets, archiving and ties are small details that separate a working design from a sketch.

## Try It First

Attempt this in 45 minutes before reading on: design the leaderboard for a mobile game with 200 million players and 50 million daily players. After every match, a player's score changes. Players see the global top 100, their own rank, the players just above and below them, and daily and weekly boards that reset.

## Requirements

### Functional

- Update a player's score after each match.
- Show the top N players (N up to 100) for a board.
- Show any player's rank and score.
- Show the players ranked just above and below a given player.
- Daily, weekly and all-time boards; daily and weekly reset on schedule, with final standings kept for rewards.
- A friends leaderboard: a player's friends ranked.

### Non-functional

- 200 million players on the all-time board; 50 million daily active.
- 500 million score updates a day (about 10 matches per daily player).
- Reads: top N and "my rank" in under 50 ms at p99.
- Rank must be exact for the top players (prizes depend on it); approximate ranks are acceptable deep in the board.
- Updates visible on the board within a second or two.
- Scores must not be lost; the leaderboard must be recoverable.

### Out of scope

- Matchmaking and game logic.
- Anti-cheat in depth (mentioned: scores come from game servers, not clients).
- Social graph storage (friend lists are fetched from a friends service).

## Estimation

**Writes.** 500M updates/day ≈ 5,800/s on average; evening peaks around 30,000/s. Each update touches three boards (daily, weekly, all-time): about 90,000 sorted-set writes per second at peak.

**Reads.**

- After each match, the player sees their new rank: about 500M rank queries/day, ≈ 30,000/s at peak.
- Top-100 views: very frequent but identical for everyone, so cacheable.
- "Around me" and friends views: a few per session.

**Memory for one board.** A Redis sorted set entry costs the member string, the score and the overhead of a hash table entry and a skip-list node: roughly 80–100 bytes for a short member ID. 200M players × about 100 bytes ≈ **20 GB** for the all-time board. A daily board only holds players active that day (50M × 100 bytes ≈ 5 GB); a weekly board about 100M (≈ 10 GB). Total ≈ 35 GB, which fits on one large Redis node, or one node per board.

**Throughput on one node.** Redis runs commands on a single thread; `ZADD` and `ZREVRANK` on a 200M-member set take microseconds (O(log N) ≈ 28 levels of skip list). One node handles on the order of 100,000+ such operations per second. 90,000 writes plus 30,000 rank reads per second at peak is close to one node's limit. Splitting the boards across nodes (one per board) and serving reads from replicas gives headroom.

**Conclusion from the numbers:** a single sorted set per board, on its own node with replicas, works for this game. Sharding a single board is needed only for larger scale (billions of entries, or many more updates), and it has real costs, so it shouldn't be the first move.

## Storage Schema

**Durable scores** (relational or key-value; the source of truth):

| Table | Columns | Notes |
|---|---|---|
| `match_results` | `match_id` (PK), `game_server_id`, `played_at`, `results` (player → points) | written by game servers; idempotent by `match_id` |
| `player_scores` | `(board_period, player_id)` PK, `score`, `reached_at`, `version` | e.g. `alltime`, `weekly:2026-W52`, `daily:2026-12-22` |
| `board_snapshots` | `(board_period, rank)` PK, `player_id`, `score` | final standings at period close; prizes read from here |

**Event log**: a Kafka topic of `ScoreUpdated` events (player, boards, new absolute scores, the `version` from `player_scores`), **keyed by `player_id`** so all of one player's events are in one partition, in order. Retained long enough to rebuild the current periods.

**Redis sorted sets** (derived):

| Key | Members | Score |
|---|---|---|
| `lb:alltime` | player IDs | encoded score (with tie-breaker) |
| `lb:weekly:2026-W52` | players active that week | |
| `lb:daily:2026-12-22` | players active that day | |

Period keys get a TTL a few days after the period closes, once they're snapshotted.

**Cached responses**: top 100 per board, refreshed every second or two.

## High-Level Design

```mermaid
graph LR
  GS[Game servers] -->|signed match results| SS[Score service]
  SS --> DB[(Durable scores<br/>match_results, player_scores)]
  SS -->|outbox| K[[Kafka: ScoreUpdated]]
  K --> LU[Leaderboard updater]
  LU --> R1[(Redis: lb:alltime)]
  LU --> R2[(Redis: lb:weekly:*)]
  LU --> R3[(Redis: lb:daily:*)]
  C[Game clients] --> API[Leaderboard API]
  API --> TC[(Top-N cache)]
  API --> R1
  API --> R2
  API --> R3
  API --> FR[Friends service]
  CLOSE[Period close job] --> R2
  CLOSE --> R3
  CLOSE --> SNAP[(Board snapshots)]
  REB[Rebuild job] --> DB
  REB --> R1
```

- **Write path:** game servers report match results to the score service, which validates them, updates durable scores idempotently and publishes events. A leaderboard updater applies each event to the relevant sorted sets.
- **Read path:** the leaderboard API answers top-N from a short-lived cache, and rank, around-me and friends queries directly from Redis (replicas for reads).
- **Period close:** a scheduled job snapshots final standings into the database and lets old keys expire.
- **Rebuild:** a batch job can reconstruct any sorted set from durable scores.

## API Design

```
// From game servers only (mutually authenticated, signed payloads)
POST /v1/matches/{match_id}/results
  body: { "played_at": "...", "results": [ { "player_id": "p_1", "points": 120 }, ... ] }
  200 (idempotent by match_id)

// From clients
GET /v1/leaderboards/{board}/top?limit=100          board = alltime | weekly | daily | weekly:2026-W51
  200: { "board": "weekly:2026-W52", "entries": [ { "rank": 1, "player_id": "...", "name": "...", "score": 98120 } ],
         "as_of": "..." }

GET /v1/leaderboards/{board}/players/{player_id}
  200: { "rank": 1840221, "score": 5120, "percentile": 99.1, "exact": true }

GET /v1/leaderboards/{board}/players/{player_id}/around?n=5
  200: { "entries": [ ...5 above..., { "rank": 1840221, "player_id": "p_1", ... }, ...5 below... ] }

GET /v1/leaderboards/{board}/friends?player_id=...
  200: { "entries": [ { "rank_among_friends": 1, "player_id": "...", "score": ..., "global_rank": ... } ] }
```

- Score updates come only from **game servers**, never from clients. A client-reported score is an invitation to cheat.
- The rank response says whether the rank is **exact**, so the client can show "#1,840,221" or "top 1%".

## Detailed Design

### Why not ORDER BY on the primary database

With scores in a table and an index on `score`:

- **Top 100** is `SELECT ... ORDER BY score DESC LIMIT 100`. With an index, that's cheap: read the first 100 index entries. It's also cacheable. This part is fine.
- **A player's rank** is `SELECT COUNT(*) FROM player_scores WHERE score > $myScore`. A B-tree index doesn't store how many entries lie before a position (most databases have no order-statistic index), so the database must walk every index entry above the player's score. For a player in the middle of 200 million, that's 100 million entries per query. At 30,000 rank queries per second, it's hopeless.
- **Writes churn the index:** each score update deletes and reinserts an index entry, at tens of thousands per second, on the same primary that serves transactional data.

So the relational table stays as the durable record, and the ranking structure lives somewhere built for rank queries.

### Sorted sets in Redis

A Redis sorted set keeps members ordered by score in a **skip list** (which also tracks span lengths, so rank can be computed while walking it) alongside a **hash map** from member to score. That gives:

| Operation | Command | Cost |
|---|---|---|
| Set a player's score | `ZADD lb:alltime 5120 p_1` | O(log N) |
| Top 100 | `ZREVRANGE lb:alltime 0 99 WITHSCORES` | O(log N + 100) |
| A player's rank | `ZREVRANK lb:alltime p_1` | O(log N) |
| Players around rank r | `ZREVRANGE lb:alltime r-5 r+5 WITHSCORES` | O(log N + 11) |
| Scores of a list of players | `ZMSCORE lb:alltime p_1 p_2 ...` | O(k) |
| Count in a score range | `ZCOUNT lb:alltime 5000 +inf` | O(log N) |

With N = 200 million, log₂ N ≈ 28, so every operation is a few dozen steps. (Since Redis 6.2, `ZREVRANGE` is deprecated in favor of `ZRANGE ... REV`; both work.)

```typescript
export async function applyScoreEvent(ev: ScoreUpdated): Promise<void> {
  const pipe = redis.pipeline();
  for (const { board, score, reachedAt } of ev.boards) {
    // Absolute scores, not increments: replaying the same event sets the same value.
    pipe.zadd(`lb:${board}`, encode(board, score, reachedAt), ev.playerId);
  }
  await pipe.exec();
}

export async function playerRank(board: string, playerId: string) {
  const [rank, raw] = await Promise.all([
    redis.zrevrank(`lb:${board}`, playerId),
    redis.zscore(`lb:${board}`, playerId),
  ]);
  if (rank === null) return null;                           // not on this board (e.g. didn't play today)
  return { rank: rank + 1, score: decode(board, Number(raw)).score }; // ZREVRANK is 0-based
}

export async function around(board: string, playerId: string, n = 5) {
  const rank = await redis.zrevrank(`lb:${board}`, playerId);
  if (rank === null) return [];
  const start = Math.max(0, rank - n);
  const rows = await redis.zrevrange(`lb:${board}`, start, rank + n, "WITHSCORES");
  return toEntries(rows, start + 1);
}
```

**Idempotent updates.** The tempting update is `ZINCRBY lb:alltime 120 p_1` after each match. But the updater consumes events at least once: if it processes an event, crashes before committing its offset, and processes it again, the player gets 240 points. Instead, the score service computes the new **absolute** score in the database (where the match ID makes the update idempotent) and the event carries it, so the updater does `ZADD` with the absolute value. Replaying an event sets the same score again (7.6). For "best score" boards, `ZADD ... GT` only raises a score, which is also safe to replay.

**Absolute values need ordering.** An absolute `ZADD` is idempotent, but it isn't commutative: if an older event for a player is applied after a newer one, it sets the older score. So events go through the score service's outbox keyed by `player_id`, which puts each player's events in one Kafka partition, in order, and the updater processes a partition in order. A redelivery replays a suffix of that sequence, which ends at the latest value. Without that guarantee (several producers, or a stream with no per-key order), carry the `version` and apply with a script that skips anything older than the version last applied.

**Ties.** Players with the same score need a consistent order, usually "whoever reached it first ranks higher". Redis orders equal scores by member name, which is arbitrary. Encode a tie-breaker into the score: Redis scores are 64-bit doubles that hold integers exactly up to 2^53, so the score goes in the high bits and "seconds since this board's period began" in the low bits. Each board needs enough time bits to cover its whole period, and what's left bounds the score:

```typescript
// Time bits per board kind: enough seconds to cover the period, with room for late events.
const TIME_BITS = { daily: 17, weekly: 20, alltime: 31 } as const;  // ~36 hours, ~12 days, ~68 years
const GAME_EPOCH_SEC = 1_767_225_600;                                 // 2026-01-01: the all-time board's start

// `board` is e.g. "daily:2026-12-22"; kindOf and periodStartSec parse it.
export function encode(board: string, score: number, reachedAtSec: number): number {
  const bits = TIME_BITS[kindOf(board)];
  const range = 2 ** bits;
  const start = kindOf(board) === "alltime" ? GAME_EPOCH_SEC : periodStartSec(board);
  const elapsed = reachedAtSec - start;
  if (elapsed < 0 || elapsed >= range) throw new Error(`reachedAt outside ${board}`);
  if (!Number.isInteger(score) || score < 0 || score >= 2 ** (53 - bits)) throw new Error("score too large to pack");
  return score * range + (range - 1 - elapsed);                       // equal scores: earlier time ranks higher
}

export const decode = (board: string, v: number) => ({ score: Math.floor(v / 2 ** TIME_BITS[kindOf(board)]) });
```

The tie-breaker is relative to the board's own period, not the Unix epoch: measured from 1970, every timestamp would be outside the range and the tie-breaker would carry no information. The limits are explicit: the all-time board can hold scores up to 2^22 (about 4.2 million), weekly up to 2^33, daily up to 2^36. If the game's scores can exceed that, store the tie-breaker separately and order the few tied players in application code.

**Caching top N.** The top 100 is the same for everyone and changes slowly in absolute terms, so the API caches it for a second or two (and a CDN can cache it publicly). That removes the most common read from Redis entirely.

**Friends leaderboard.** A player has at most a few hundred friends. Fetch the friend list from the friends service, `ZMSCORE` their scores in one call, and sort in the API. There's no need for a sorted set per player's friends.

### A player's rank among millions

On a single sorted set, `ZREVRANK` gives the exact rank in O(log N), even for player #100,000,000. That's the main reason to use a sorted set.

Whether exact ranks are *needed* is a product question worth raising:

- **Top players** need exact ranks: prizes, titles and bragging rights depend on them.
- **Players deep in the board** get little from "#112,401,882" versus "#112,401,890", and their rank changes with every match anyone plays. Many games show "top 47%" or a tier instead.

That distinction becomes important when the board is too big for one node, because exact global rank is the expensive part to scale.

### Scaling past one node

When one node can't hold a board or serve its traffic (billions of players, or far more updates per second), there are three approaches, each with a cost.

**1. Shard by user ID (hash), and pay for global rank with scatter-gather.**

- Each shard holds a sorted set of its players. Writes spread evenly.
- **Top N:** ask each shard for its top N and merge. Correct, because the global top N must be within the union of each shard's top N. Cheap with a handful of shards, and cacheable.
- **A player's rank:** the global rank is 1 plus the number of players with a higher score on *every* shard: `ZCOUNT (score, +inf)` on each shard, summed. That's a fan-out of S calls for every rank query. With 10 shards and 30,000 rank queries per second, it's 300,000 calls per second, and every query is as slow as the slowest shard.
- **Around me:** needs the neighbors from all shards merged around the player's score: more fan-out.

This is the trap when it's chosen without discussing rank: hashing by user ID is the reflex for scaling a key-value store, and it works for everything a leaderboard does except the leaderboard part.

**2. Shard by score range.**

- Each shard owns a contiguous score range: shard 0 the highest scores, shard 1 the next range, and so on. Ranges are chosen from the score distribution (quantiles), so shards hold similar numbers of players.
- **A player's rank** = (players on all higher shards) + (rank within their own shard). Each shard's size is a cheap `ZCARD`, cached and refreshed every second or so, so rank is **one** call to the player's shard plus a sum of cached counts.
- **Top N** comes from shard 0 alone.
- **Updates** that cross a range boundary move the player: remove from one shard, add to the next. A player-to-shard map (or computing the shard from the score) routes requests.
- The costs: rebalancing ranges as the score distribution shifts, and an uneven write load (scores in the active middle change most). The top shard is the most read, which caching absorbs.

```mermaid
graph TB
  Q[Rank query: player p, score 5,120] --> M[Find shard by score range]
  M --> S3[Shard 3: scores 4,000-6,000<br/>ZREVRANK within shard = 18,221]
  C[(Cached shard sizes:<br/>shard 0: 41,000<br/>shard 1: 610,000<br/>shard 2: 1,190,000)] --> SUM[Rank = 41,000 + 610,000 + 1,190,000 + 18,221 + 1]
  S3 --> SUM
```

**3. Exact at the top, approximate below.**

- Keep an exact sorted set of the top K players (say the top 100,000), small enough for one node. Updates to anyone whose score would enter the top K are applied there.
- For everyone else, maintain a **histogram** of scores: counts per score bucket (for example, 10,000 buckets), updated as scores change, cheap to keep in memory and merge across shards. A player's approximate rank is the count of players in all higher buckets plus an interpolated position within their bucket. Display it as a rank rounded to a few significant figures, or a percentile.
- Writes for the long tail can be sharded freely, by user ID, because nothing needs a global order there except the histogram, which merges by adding.

In practice, games often combine (3) with sharded storage: exact top-K plus histogram percentiles for everyone else. Approach (2) gives exact ranks everywhere at the cost of rebalancing. Choose based on whether exact deep ranks are actually a requirement.

### Daily and weekly boards

Each period is its own board: `lb:daily:2026-12-22`, `lb:weekly:2026-W52`, `lb:alltime`. Every score event updates all the boards that apply (the event lists them, with each board's absolute score, computed in the database per period).

- **Reset by switching keys, not deleting.** At midnight UTC, new events go to `lb:daily:2026-12-23`, which starts empty and fills as players play. Nothing has to be cleared, and nothing is racing a deletion.
- **Which time zone?** A global game usually resets at a fixed UTC time; regional boards can reset at local midnight with their own keys. The period ID is computed from the match's `played_at`, not the time the event is processed, so a match finishing at 23:59:58 counts for the right day even if the event is processed at 00:00:03 (8.10).
- **Closing a period:** after a grace window for late events (a few minutes), a scheduled job (5.17) reads the final top K (or the whole board in pages) and writes it to `board_snapshots` in the database. Rewards and history read from the snapshot, never from Redis.
- **Expiry:** old period keys get a TTL a few days after closing, so memory doesn't grow with every day that passes.
- **Memory:** daily boards hold only that day's players, so they're much smaller than the all-time board.

### Rebuilding after data loss

Redis can lose data: a failover can drop the last moments of writes, a misconfiguration can lose a node, a bad deploy can corrupt a key. Persistence (AOF or RDB snapshots) and replicas reduce the risk but don't remove it. The design must be able to answer: **if this sorted set disappeared, how do we get it back?**

The answer rests on keeping Redis as a **derived view**:

- **The source of truth is durable:** `player_scores` in the database, with one row per player per board period, updated idempotently from match results. The Kafka log of `ScoreUpdated` events is a second copy, ordered and replayable.
- **Rebuild job:** read `player_scores` for the board (a sequential scan, or partitioned by player range in parallel) and `ZADD` in large pipelined batches into a fresh key, then swap it in with `RENAME`. `RENAME` onto an existing key deletes the old value implicitly; freeing a 20 GB sorted set synchronously would block the node for seconds, so leaderboard nodes run with lazy freeing enabled (`lazyfree-lazy-server-del yes`), which frees it in the background. Pipelined `ZADD`s load hundreds of thousands to millions of entries per second, so a 200M-entry board rebuilds in minutes.
- **Catching up:** record the Kafka offset (or a timestamp) before starting the scan; after the bulk load, replay events from that point into the temporary key, swap it in, then replay the short gap since the catch-up. Because updates are absolute `ZADD`s applied in per-player order, replaying events that the scan already included is harmless: each player ends at their latest score.
- **While rebuilding:** serve the cached top 100 (slightly stale), return "rank temporarily unavailable" for rank queries, or serve from a replica if one survived. Writes keep flowing to the durable store and Kafka, so nothing is lost.
- **Periodic verification:** a job compares a sample of Redis scores with the database and alerts on drift.

```typescript
export async function rebuildBoard(board: string): Promise<void> {
  const tmp = `lb:${board}:rebuild:${Date.now()}`;
  const fromOffset = await kafkaOffsets.current("score-updated");        // replay from here afterwards

  for await (const page of db.scan("player_scores", { where: { board_period: board }, pageSize: 50_000 })) {
    const pipe = redis.pipeline();
    for (const row of page) pipe.zadd(tmp, encode(board, row.score, row.reachedAt), row.playerId);
    await pipe.exec();
  }
  // Catch up into the temporary key first, so the swapped-in board is already current.
  const caughtUpTo = await replayEvents("score-updated", fromOffset, { boards: [board], into: tmp });
  await redis.rename(tmp, `lb:${board}`);                               // atomic swap (lazy free on: see below)
  await replayEvents("score-updated", caughtUpTo, { boards: [board] });  // the seconds between catch-up and swap
}
```

The trap is the opposite: scores that live **only** in Redis (the game increments scores there directly) with "we have persistence enabled" as the only plan. When a failover loses a minute of `ZINCRBY`s, there's nothing to reconcile against, and players' scores are simply wrong.

### Trusting scores (if asked)

Leaderboards attract cheating. Scores must come from **game servers** that ran the match, over authenticated channels, with each result identified by a `match_id` so it's applied once. The score service validates plausibility (maximum points per match, matches per hour) and can hold suspicious results for review. Clients only read. Banned players are removed from boards with `ZREM`, and their snapshot entries are excluded from rewards.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Write peaks | 90,000 sorted-set writes per second | One node per board, pipelined writes from the updater, Kafka buffering bursts |
| Redis node lost | Board missing | Replicas with failover; rebuild from durable scores plus event replay |
| Failover drops recent writes | Some scores stale | Replay Kafka from before the failover; absolute `ZADD`s make it safe |
| Duplicate events | Double-counted points | Absolute scores computed idempotently in the database by `match_id` |
| Board outgrows one node | Memory or CPU limit | Score-range sharding, or exact top-K plus a histogram for approximate ranks |
| Hot top-100 reads | Many identical queries | Cache for 1–2 seconds at the API and CDN |
| Late events at period close | Wrong final standings | Assign the period by match time; grace window before snapshotting |
| Cheating | Fake scores at the top | Server-reported results only, validation, review and removal |

## Distinctive Component

**The sorted set as a rebuildable rank index.** A skip list with span counts gives O(log N) inserts, top-N and exact rank queries over hundreds of millions of players, which a relational index can't do for rank. It's kept as a derived view: scores are computed and stored durably and idempotently, the sorted set is updated with absolute values from an event log, periods are separate keys snapshotted at close, and the whole structure can be rebuilt from the source of truth in minutes. When it outgrows one node, the choice is between exact ranks with score-range sharding and approximate ranks with histograms, and that choice is driven by what players actually need to see.

## With More Time

- **Regional and per-mode boards,** each its own key, possibly on its own node.
- **Leagues and tiers** (bronze to diamond) with promotion and relegation at period close.
- **Real-time updates** to players watching the top 100, pushed over a connection (10.6).
- **Anti-cheat analytics** on score distributions and outliers.
- **Seasonal resets** with archived seasons queryable from the database.
- **Multi-region:** a global board with writes forwarded to one region, or regional boards merged at the top.

## Trade-offs

- **Redis sorted sets vs a relational index:** O(log N) rank queries vs counting rows. The cost is a second copy of the scores that must be rebuilt when lost.
- **One node per board vs sharding:** simplest and exact, up to about tens of GB and around 100,000 operations per second per node. Past that, sharding has costs.
- **Score-range sharding vs hash sharding:** exact rank with one shard call plus cached counts, vs even writes with scatter-gather counts. Score ranges need rebalancing.
- **Exact deep ranks vs percentiles:** percentiles allow free sharding and histogram merging. The cost is less precise numbers for most players, which they rarely need.
- **Absolute `ZADD` vs `ZINCRBY`:** idempotent replays and rebuilds. The cost is computing totals in the durable store first.
- **Period keys vs resetting one key:** no deletion races and easy archiving, at the cost of memory for several live periods.

## Gotchas

- **`ORDER BY score` on the primary database for every request.** Top 100 is cheap with an index, but a player's rank needs `COUNT(*)` over every higher score, millions of index entries per query, on the transactional database. Rank in a sorted set; keep the database as the durable record.
- **Sharding by user ID and then needing a global rank.** Each shard knows only its own players, so every rank query must count across all shards. Shard by score range, keep exact ranks only for the top, or show percentiles from a histogram.
- **No plan to rebuild if Redis is lost.** Persistence and replicas reduce the risk, not remove it. Keep scores durably, update Redis from an event log with absolute values, and have a tested rebuild-and-replay job.
- **`ZINCRBY` on at-least-once events,** double-counting points on replay.
- **Absolute scores with no per-player ordering,** so a late, older event overwrites a newer score.
- **Arbitrary tie order,** because equal scores sort by member name.
- **Accepting scores from clients.**
- **Assigning periods by processing time,** putting late events in the wrong day.

## Interview Questions

**Q (High): Why not keep scores in Postgres and query them with ORDER BY?**

Answer: The top 100 is fine: an index on score returns it cheaply, and it's cacheable. The problem is a player's rank: `COUNT(*) WHERE score > mine` has to walk every index entry above that score, up to 200 million, because B-tree indexes don't track positions. At 30,000 rank queries a second, that's impossible, and tens of thousands of score updates a second churn the index on the transactional primary. Keep Postgres as the durable record and serve ranks from a Redis sorted set, where `ZREVRANK` is O(log N).

The trap: "An index on `score` makes it fast": it does for top 100, but `ORDER BY score` on the primary for every request hides that rank, not top-N, is the expensive query.

**Q (High): How do you find a player's exact rank among 200 million?**

Answer: With a sorted set: `ZREVRANK lb:alltime player_id` walks the skip list, which tracks how many members each link spans, and returns the rank in O(log N), about 28 steps for 200 million. The whole board is roughly 20 GB, so it fits on one node with replicas for reads. If the board outgrows one node, exact rank needs score-range sharding (rank = sizes of higher shards + rank within the player's shard), or the product shows exact ranks only near the top and percentiles below.

The trap: Computing rank by scanning or counting rows on every request.

**Q (High): You shard the leaderboard by user ID. How do you compute a player's global rank?**

Answer: You have to ask every shard how many players score higher (`ZCOUNT` above the player's score) and add them up: a scatter-gather on every rank query, as slow as the slowest shard and multiplying load by the shard count. Top N still works by merging each shard's top N. If exact global rank matters at that scale, shard by score range instead, so rank is one call to the player's shard plus cached counts of the higher shards. Alternatively, keep an exact sorted set of the top K and show everyone else a percentile from a merged score histogram.

The trap: "Shard by user ID, like any other key-value data": then every global rank is a scatter-gather across all shards, discovered only after the sharding is in place.

**Q (High): The Redis node holding the leaderboard dies and its replica is gone too. What now?**

Answer: Rebuild from the source of truth. Scores live durably in the database (one row per player per board period, updated idempotently by match ID), and every change is also in the Kafka event log. A rebuild job notes the current Kafka offset, scans the scores table and loads a fresh sorted set with pipelined `ZADD`s (minutes for 200 million entries), swaps it in with `RENAME`, then replays events from the noted offset. Because updates are absolute scores, replaying overlaps is harmless. Meanwhile, serve the cached top 100 and mark ranks temporarily unavailable.

The trap: "We have AOF persistence and a replica": no plan to rebuild if Redis is lost, typically because scores were only ever stored there with `ZINCRBY`.

**Q (High): How do daily and weekly boards work, and how do they reset?**

Answer: Each period is its own sorted set (`lb:daily:2026-12-22`, `lb:weekly:2026-W52`), and every score event updates every board it belongs to, with the period chosen from the match's time, not the processing time. Resetting is switching keys: at midnight UTC, new events go to the new day's key, which starts empty. After a grace window for late events, a job snapshots the final standings into the database for rewards and history, and old keys get a TTL.

The trap: Resetting by deleting or zeroing one shared key at midnight, which races with in-flight updates and loses the final standings.

**Q (Medium): Two players have the same score. Who ranks higher?**

Answer: Usually whoever reached it first. Redis breaks score ties by member name, which is arbitrary, so encode a tie-breaker into the score: `score × 2^b + (2^b − 1 − seconds since the board's period began)`, with `b` large enough to cover the period (17 bits for a day, 20 for a week, 31 from a game epoch for all-time), so equal scores rank by time. The combined value must stay within the 53 bits a double holds exactly, which caps the score: about 4.2 million on the all-time board. If it doesn't, keep the tie-breaker separately and order the few tied players in application code.

The trap: "Add the timestamp as a fraction of the score": with Unix-epoch seconds or too few bits, the tie-breaker overflows or clamps and ties fall back to alphabetical order of player IDs, which then decides prize positions.

**Q (Medium): The updater processes a score event twice. Does the player get double points?**

Answer: Not if updates are idempotent. The score service computes the player's new absolute score in the database, keyed by match ID so a match is applied once, and the event carries that absolute score. The updater does `ZADD` with it, so processing the event twice sets the same value twice. Events are keyed by player, so a redelivery can't land an older score after a newer one. With `ZINCRBY points`, a redelivery would add the points again.

The trap: Using `ZINCRBY` on an at-least-once event stream.

**Q (Medium): When would you shard by score range, and what are the downsides?**

Answer: When one board no longer fits on a node or its traffic exceeds one node, and exact ranks are still needed. Each shard holds a contiguous score range, sized from the score distribution so shards are similar. Rank is the cached sizes of all higher shards plus the rank within the player's shard: one call. Top N comes from the top shard. Downsides: players move between shards when they cross a boundary, ranges must be rebalanced as scores drift, and the middle shards take most writes.

The trap: Assuming hash sharding gives exact rank cheaply, or choosing range boundaries without looking at the score distribution.

**Q (Medium): Should the client report its score after a match?**

Answer: No. Anything the client sends can be forged. Results come from the game server that ran the match, over an authenticated channel, identified by `match_id` so they're applied once. The score service checks plausibility (points per match, matches per hour), holds outliers for review, and banned players are removed from boards and excluded from snapshot rewards.

The trap: Accepting score updates from clients, which puts cheaters at the top within hours.

**Q (Low): How would you build a friends leaderboard?**

Answer: Fetch the player's friend list (a few hundred IDs at most) from the friends service, get their scores in one `ZMSCORE` call on the relevant board, and sort in the API, optionally adding each friend's global rank. There's no need to maintain a sorted set per player. Cache the result briefly per player.

The trap: Maintaining a separate sorted set for every player's friends, multiplying writes by the number of friends.

**Q (Low): How much memory does a 200-million-player board need?**

Answer: Each sorted-set member costs the member ID, a double score and the overhead of a hash-table entry and a skip-list node, roughly 80–100 bytes with short IDs. 200 million × 100 bytes ≈ 20 GB. A daily board holds only that day's players, about 5 GB for 50 million, and weekly about 10 GB. That fits on one large node per board with replicas, which is why sharding isn't the first move.

The trap: Assuming 200 million entries can't fit in memory, and sharding prematurely.

## Mid vs Senior vs Staff

- **Mid-level:** Redis sorted sets with the right commands for top N, rank and around-me; separate keys per period; a cache for the top 100.
- **Senior:** explains why the database can't do rank efficiently; sizes memory and throughput to justify one node per board; uses absolute, idempotent updates from an event log; handles ties and late events; designs period close with snapshots; has a rebuild-and-replay plan; knows how hash sharding breaks global rank and how score-range sharding fixes it.
- **Staff:** asks whether exact deep ranks are a real requirement and designs exact-top plus approximate-percentile boards when scale demands; treats Redis strictly as a derived view with verification against the source of truth; considers cheating, rewards correctness and regional boards as part of the system.

## Self-Assessment

- [ ] Explain why rank, not top-N, is the expensive query for a relational database.
- [ ] Use sorted set commands for top N, rank, around-me and friends.
- [ ] Estimate a board's memory and decide whether it needs sharding.
- [ ] Compare hash, score-range and histogram-based approaches to scaling rank.
- [ ] Design daily and weekly boards with key switching, grace windows and snapshots.
- [ ] Rebuild a lost board from durable scores and replay events safely.

## Links

- **Reuses:** [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md), [10.2 Scaling writes](../phase-10-scaling-patterns/02-scaling-writes.md)
- **Used in:** [11.29 LeetCode](29-leetcode.md)
- **Next:** [11.19 Top K trending](19-top-k-trending.md)
