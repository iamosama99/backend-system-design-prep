# 11.19 Top K Trending

## Quick Reference

| | |
|---|---|
| Core problem | Find the K most frequent (or fastest-rising) items among billions of distinct ones, over sliding windows (last 5 minutes, hour, day), from a stream of a million events per second, and serve the answer in milliseconds |
| Counting | A **Count-Min Sketch** per window for approximate counts in fixed memory (tens of MB), plus a **min-heap** of the current top K candidates. Exact counts for every item would take hundreds of GB per window |
| Combining partitions | Route each item to one owner (shuffle by item ID, after local pre-aggregation to tame hot items), so per-owner top-K lists are disjoint and merge correctly. Or merge **sketches** cell by cell and re-estimate a union of candidates. Never add up per-partition top-K lists |
| Windows | Tumbling 1-minute buckets by **event time** with a watermark; sliding windows built by adding minute sketches (sketches are linear) and re-ranking a candidate set; late events past the allowed lateness go to the batch path |
| Batch path | Raw events land in object storage; a daily Spark job computes exact, deduplicated, bot-filtered counts, replaces the day's approximate answer and checks the stream's accuracy |
| Serving | Results are **precomputed** every few seconds into a key-value store per (window, region, category); queries read one key |
| Biggest traps | An exact hash map over billions of items; merging per-partition top-K lists when each partition saw only part of an item's count; recomputing from scratch on every query |

## What's Being Tested

Top K is a streaming-aggregation problem disguised as a sorting problem. The interviewer wants to see:

- **Whether you notice the cardinality.** Counting is easy; counting a billion distinct keys per window, for several windows and regions, at a million events per second, is not. The expected move is to trade exactness for memory with a sketch (7.8) and explain the error bound.
- **Whether you can combine partial results correctly.** Events are spread over many partitions and machines (5.12). The obvious "each machine computes its top 10, then merge" gives wrong answers, and the interviewer will probe exactly that.
- **Streaming fundamentals** (8.10): event time vs processing time, windows, watermarks, late data, and how a sliding window is built out of smaller pieces.
- **Hot keys** (10.3): the item everyone is watching is, by definition, the hottest key in the system. Routing by item ID without pre-aggregation overloads one partition with the very item you're trying to count.
- **Lambda-style thinking:** a fast approximate path plus a slow exact path, and reconciling them.
- **Read/write separation:** the query is "show me the top 100", asked millions of times; the answer should be computed once, not per request.

## Try It First

Attempt this in 45 minutes before reading on: design a service that shows the top 100 most-viewed videos and hashtags in the last 5 minutes, last hour and last day, globally and per country. The platform produces 20 billion view and post events a day, peaking at 1 million per second, across about a billion distinct items. The "last hour" list should be at most a minute stale.

## Requirements

### Functional

- Ingest view events (video watched) and post events (hashtag used).
- Return the top K items (K up to 100, possibly 1,000 for internal use) for windows: last 5 minutes, last hour, last day.
- Boards per country and per category, plus global.
- A "trending" board ranking items by unusual growth, not just volume.
- Historical lookups: what was trending at a given time yesterday.

### Non-functional

- 20 billion events/day; 1 million events/s at peak.
- About 1 billion distinct items per day, with a very long tail.
- Freshness: 5-minute and hourly boards within about a minute of real time.
- Reads: tens of thousands of requests per second for the boards, under 50 ms.
- Accuracy: real-time boards may be approximate near the cut-off; daily boards used for reporting or payouts must be exact.
- Resilient to duplicates, late events and bot traffic.

### Out of scope

- Personalised recommendations (trending is the same for everyone in a region and category).
- The video and hashtag services themselves.
- Ad-click billing (11.25 covers exact counting for money).

## Estimation

**Events.**

- 20B/day ≈ 230,000/s on average; peaks of 1 million/s.
- Each event is about 100 bytes (item ID, user ID, country, timestamps, event ID). That's 2 TB a day raw, roughly 300 GB compressed in columnar files.

**Exact counting, in memory.**

- A hash map entry for an item costs the key (20–40 bytes), the count and hash-table overhead: about 100 bytes.
- 1 billion distinct items in a day ≈ **100 GB** for one daily global map.
- Multiply by windows (5 minutes, hour, day) and by country and category boards, and it reaches terabytes of RAM.
- Every event is a random access into that structure. It's possible with a large cluster, but nearly all the memory goes to the long tail: items viewed a handful of times that will never be near the top 100.

**Count-Min Sketch.**

- A sketch with width `w` and depth `d` overestimates any item's count by at most `εN` (N = total events in the window, ε = e/w), with probability at least 1 − δ (δ = e^−d).
- For the global hourly board: N ≈ 230,000 × 3,600 ≈ 830 million on average, about 2 billion at peak hours.
- With w = 2^21 (about 2 million columns) and d = 5: ε ≈ 1.3 × 10^−6, so the error is about 2,600 views at peak, with 99.3% confidence per query. Memory: 2^21 × 5 × 4 bytes = **40 MB**.
- The 100th most-viewed video in an hour has hundreds of thousands of views, so an error of 2,600 matters only for items within a few thousand views of the cut-off. Those are reordered near position 100, not wrongly put in the top 10.

**Candidate heaps.** One heap is small: K′ = 1,000 candidates for a board of K = 100, at about 50 bytes each, is 50 KB. The multiplier is the board count. With 4,000 country × category boards and 60 minute buckets, a full heap per board per minute would be 4,000 × 60 × 1,000 = 240 million entries, about **12 GB per worker**, and re-ranking every board's 60-minute candidate union each minute would mean hundreds of millions of sketch lookups a minute. So per-minute heaps are kept only for the few hundred boards with real traffic (global, large countries, top categories). The long tail of small boards gets exact maps, which are cheap because their distinct items are few (see "Many boards" below).

**Pre-aggregation.** If ingest workers sum counts per item for one second before forwarding, the stream of (item, count) pairs is much smaller than the event stream: popular items collapse from thousands of events a second to one message per worker. Expect a 5–20× reduction, so about 100,000 messages/s into the counting stage at peak.

**Reads.** Tens of thousands of requests per second for a few thousand distinct boards (windows × countries × categories). Each board is one key of a few KB, cached for seconds at the API and CDN.

## Storage Schema

**Kafka topics** (5.12):

| Topic | Key | Contents | Notes |
|---|---|---|---|
| `events.raw` | user ID | full event: `event_id`, `item_id`, `item_type`, `user_id`, `country`, `event_time` | high volume; retained 3–7 days for replay |
| `counts.preagg` | `item_id` | `(item_id, country, category, minute, count)` | after per-second pre-aggregation; partitioned by item so each item has one owner |

**Object storage (data lake):** `events/date=2026-12-22/hour=14/*.parquet`, written from `events.raw` by a sink connector. Partitioned by **event time**, the input to the batch path.

**Serving store** (Redis or a key-value store):

| Key | Value |
|---|---|
| `topk:{window}:{region}:{category}` | `{ "as_of": ..., "exact": false, "items": [ { "id", "count", "score" } ] }` |
| `topk:hist:{window}:{region}:{category}:{minute}` | snapshots for historical lookups, kept for 30 days (or in a table) |

**Warehouse tables (batch output):**

| Table | Columns |
|---|---|
| `daily_item_counts` | `date`, `item_id`, `country`, `category`, `views`, `distinct_users` |
| `daily_topk` | `date`, `country`, `category`, `rank`, `item_id`, `views` (exact) |
| `item_baselines` | `item_id`, `hour_of_week`, `avg_views` (for trending scores) |

**Stream processor state** (checkpointed by the processor, not a database): per-minute sketches, running window sketches and candidate heaps, per owner.

## High-Level Design

```mermaid
graph LR
  P[Video and post services] --> K1[[Kafka: events.raw]]
  K1 --> PA[Pre-aggregators<br/>dedupe, filter, sum per second]
  PA --> K2[[Kafka: counts.preagg<br/>keyed by item_id]]
  K2 --> CW[Counting workers<br/>per-minute sketch + heap<br/>sliding windows]
  CW --> MG[Merger<br/>global and regional top K]
  MG --> SV[(Serving store<br/>topk:* keys)]
  API[Trending API] --> SV
  C[Clients] --> CDN[CDN] --> API
  K1 --> SINK[Sink connector] --> LAKE[(Object storage<br/>events by event time)]
  LAKE --> SPARK[Daily batch job<br/>exact counts]
  SPARK --> WH[(Warehouse:<br/>daily_topk, baselines)]
  SPARK --> SV
  WH --> MG
```

- **Pre-aggregators** read raw events (spread evenly, so no hot partitions). They drop duplicates and obvious bot traffic, then sum counts per (item, country, category, minute) over one second. Their output is keyed by item ID.
- **Counting workers** each own a disjoint set of items (the Kafka partitions of `counts.preagg`). Each keeps per-minute sketches and heaps, combines them into 5-minute, hourly and daily windows, and emits its local top candidates.
- **The merger** combines the workers' local lists (correct because the workers' items don't overlap), computes trending scores against baselines, and writes each board to the serving store every few seconds.
- **The batch path** reads the lake, computes exact daily counts and baselines, replaces the approximate daily boards and measures the stream's error.
- **Reads** are a key lookup, cached by the CDN.

## API Design

```
GET /v1/trending?window=1h&region=DE&category=music&type=video&limit=100
  200: {
    "window": "1h", "region": "DE", "category": "music",
    "as_of": "2026-12-22T14:31:00Z",
    "exact": false,
    "items": [ { "rank": 1, "id": "v_9f2", "count": 1840211, "score": 7.4 }, ... ]
  }
  Cache-Control: public, max-age=10

GET /v1/trending/history?window=1h&region=global&at=2026-12-21T20:00:00Z
  200: { ...snapshot nearest that time... }

GET /v1/trending/daily?date=2026-12-21&region=global
  200: { ..., "exact": true }        // from the batch path once available
```

- Reads never trigger computation. If a board isn't in the serving store (a new region-category combination), return an empty list or the parent board, not a live query.
- `exact` tells consumers (dashboards, payout reports) whether they can rely on the numbers.
- Event ingestion isn't a public API: events arrive on Kafka from internal services.

## Detailed Design

### Why an exact hash map doesn't work

The simplest design keeps a `Map<itemId, count>` per window and sorts it when asked. It fails on three counts:

- **Memory.** A billion distinct items per day at about 100 bytes each is 100 GB for one window of one board. With windows, countries and categories, it's terabytes, and almost all of it is the long tail: items with a few views each that will never be near the top.
- **Sliding windows.** A "last hour" map has to forget events as they age out. With one map per minute, there are 60 maps of up to tens of millions of entries each, plus a merge.
- **Answering.** Finding the top K in a billion-entry map means scanning it all, or maintaining an ordered structure on every update.

The way out comes from what the question actually asks: we don't need every item's count, only the counts of the items that are large. A heavy-hitters algorithm keeps memory proportional to the precision we need, not to the number of distinct items.

### Count-Min Sketch plus a heap

**The sketch** (7.8) is a `d × w` array of counters with `d` independent hash functions. To add an item, increment one counter in each row (the column chosen by that row's hash). To estimate, take the minimum of the item's `d` counters. Collisions only add counts, so the estimate is never below the true count. The minimum picks the row with the least collision noise, so the estimate is at most `εN` too high with probability `1 − δ`.

Three properties matter for this design:

- **Fixed memory**, independent of the number of distinct items.
- **Linear:** two sketches with the same dimensions and hash seeds add cell by cell into the sketch of the combined stream, and (with plain increments) one can be subtracted from another. This makes windows and merging possible.
- **Error relative to the total**, so it's accurate for heavy hitters and useless for rare items. That suits top K, where only heavy hitters matter.

**The heap** tracks which items are currently the top K. The sketch can estimate any item's count, but it can't list items, because it doesn't store keys. So, on each update, estimate the item's count from the sketch; if that's larger than the smallest count in the heap (or the item is already in the heap), put it in the heap.

```typescript
export class CountMinSketch {
  private readonly table: Uint32Array;
  constructor(readonly width: number, readonly depth: number, private readonly seeds: number[]) {
    this.table = new Uint32Array(width * depth);
  }

  private cell(row: number, item: string): number {
    return row * this.width + (murmur3(item, this.seeds[row]) % this.width);
  }

  add(item: string, n = 1): number {
    let estimate = Number.MAX_SAFE_INTEGER;
    for (let r = 0; r < this.depth; r++) {
      const i = this.cell(r, item);
      this.table[i] += n;
      estimate = Math.min(estimate, this.table[i]);
    }
    return estimate;                       // estimate after this update
  }

  estimate(item: string): number {
    let estimate = Number.MAX_SAFE_INTEGER;
    for (let r = 0; r < this.depth; r++) estimate = Math.min(estimate, this.table[this.cell(r, item)]);
    return estimate;
  }

  // Valid only for sketches built with the same width, depth and seeds.
  addSketch(other: CountMinSketch, sign: 1 | -1 = 1): void {
    for (let i = 0; i < this.table.length; i++) this.table[i] += sign * other.table[i];
  }
}

export class TopK {
  private heap: { item: string; count: number }[] = [];     // min-heap by count
  private index = new Map<string, number>();                 // item -> position in heap
  constructor(private readonly k: number) {}

  offer(item: string, count: number): void {
    const at = this.index.get(item);
    if (at !== undefined) {                                  // already a candidate: count grew
      this.heap[at].count = count;
      this.siftDown(at);                                     // larger value moves away from the root
    } else if (this.heap.length < this.k) {
      this.heap.push({ item, count });
      this.index.set(item, this.heap.length - 1);
      this.siftUp(this.heap.length - 1);
    } else if (count > this.heap[0].count) {                 // beats the current minimum
      this.index.delete(this.heap[0].item);
      this.heap[0] = { item, count };
      this.index.set(item, 0);
      this.siftDown(0);
    }
  }

  items() { return [...this.heap].sort((a, b) => b.count - a.count); }
  // siftUp / siftDown keep `index` in step with swaps (omitted)
}

// Counting worker: one sketch and one candidate heap per (minute, board).
export function onCount(b: MinuteBucket, itemId: string, n: number): void {
  const estimate = b.sketch.add(itemId, n);
  b.candidates.offer(itemId, estimate);
}
```

**Sizing for accuracy.** The sizing rule is `w = ⌈e/ε⌉`, `d = ⌈ln(1/δ)⌉`. What matters is the error compared with the count at the cut-off (the Kth item's count):

- If the 100th item in an hour has around 200,000 views and the error is about 2,600, the list is right except possibly for items within 1% of the cut-off.
- Workers each see only their share of the items (1/50th, with 50 workers), so N per worker is smaller, and so is each worker's error at the same width.
- Keep the heap larger than K (say K′ = 1,000 candidates for a board of K = 100). That gives the window logic below room to re-rank, and keeps sketch noise from pushing out items near the cut-off.

**Alternatives worth naming.** Space-Saving and Misra-Gries keep a fixed number of counters with keys. They find heavy hitters deterministically and give per-item error bounds, and they're a good fit when one node sees the whole stream. Count-Min wins here because it's linear: minute sketches add up to hour sketches, and they subtract out as minutes expire.

### Combining counts across partitions

The events arrive spread over many Kafka partitions and processed by many workers. Each worker sees only part of the stream. There are two correct ways to combine, and one common wrong one.

**Wrong: sum the per-partition top-K lists.** Each of 50 workers computes its local top 100 and a merger adds up the lists. An item that ranks 101st on every worker appears in no list at all, yet its global total could be 50 times its per-worker count, easily the global #1. Items that appear in some lists but not others are undercounted, because the merger only sees the counts from the lists they made. The output looks plausible and is wrong in ways nobody notices.

**Right, option 1: give each item exactly one owner.** Partition by item ID, so all counts for an item reach the same worker. Each worker's local top-K is then exact for its own items (up to sketch error). The workers' item sets are disjoint, so the global top K is the top K of the union of their lists. This is correct: any item in the global top K is in its owner's local top K.

This is the design above: `counts.preagg` is keyed by `item_id`.

**Right, option 2: merge sketches and re-estimate candidates.** Keep events partitioned any way (say by user). Each worker keeps a sketch of everything it saw, plus a local candidate list of its top K′ (K′ much larger than K). The merger:

1. adds the sketches cell by cell (same width, depth and seeds everywhere), giving a sketch of the whole stream;
2. takes the union of all candidate lists;
3. estimates each candidate's **global** count from the merged sketch and picks the top K.

The candidate step is still a heuristic: an item that's below K′ everywhere but large in total can be missed. With random partitioning, a globally popular item is popular on every partition in proportion, so with K′ = 10 × K this is rare, and the batch path catches what slips through. Shipping 40 MB sketches from every worker every few seconds also costs bandwidth, which is why option 1 is the default.

```mermaid
graph TB
  subgraph Wrong
    W1[Worker 1 top 3:<br/>A 90, B 80, C 70] --> S[Sum lists:<br/>A 180, B 80, C 70, D 85]
    W2[Worker 2 top 3:<br/>A 90, D 85, E 75] --> S
    X[Item F: 69 on each worker<br/>= 138 total, in no list] -.missing.-> S
  end
  subgraph Right
    O1[Owner of A-M:<br/>exact counts for A..M] --> M[Top K of union<br/>disjoint, complete]
    O2[Owner of N-Z:<br/>exact counts for N..Z] --> M
  end
```

### Hot items and pre-aggregation

Option 1 routes every count for an item to one partition. The item everyone is watching right now, the item the board exists to find, produces a huge share of the events. Keyed raw events would put 100,000 events a second for one video on one partition and one worker: the hot-key problem (10.3).

The fix is **pre-aggregation before the shuffle**:

- Raw events go to `events.raw` keyed by user, which spreads evenly. Keying by user (not round-robin) matters: a retried event and all of one user's views land on the same pre-aggregator, so its local dedup and per-user caps actually see them.
- Each pre-aggregator keeps a small in-memory map of `(item, country, category, minute) → count` for about one second, then emits one message per entry to `counts.preagg`, keyed by item.
- A viral video with 100,000 views a second across 100 pre-aggregators becomes 100 messages a second to its owner, each carrying a count of about 1,000.

The pre-aggregator's map is bounded by the distinct items it sees in one second, a few tens of thousands, so it doesn't reintroduce the memory problem. If one item is still too hot for its owner, it can be split into sub-keys (`item#0..7`), with the merger adding the sub-keys back together, but pre-aggregation usually makes that unnecessary.

```typescript
// Pre-aggregator: flush summed counts once a second, keyed by item.
const pending = new Map<string, number>();       // "item|country|category|minute" -> count

export function onRawEvent(ev: RawEvent): void {
  if (seenRecently(ev.eventId) || isBot(ev.userId)) return;    // dedupe and filter first
  const minute = Math.floor(ev.eventTime / 60_000);            // event time, not arrival time
  const key = `${ev.itemId}|${ev.country}|${ev.category}|${minute}`;
  pending.set(key, (pending.get(key) ?? 0) + 1);
}

setInterval(async () => {
  // Snapshot the counts and the input positions together, synchronously, before any await.
  // Events consumed during the send go into the new `pending` map and are NOT covered by `offsets`.
  const batch = [...pending.entries()];
  const offsets = consumer.currentPositions();    // positions just after the last event in `batch`
  pending.clear();
  await producer.send("counts.preagg", batch.map(([k, n]) => ({ key: k.split("|")[0], value: { k, n } })));
  await consumer.commit(offsets);                 // commit exactly what this batch contains
}, 1_000);
```

The offsets committed are the ones captured with the snapshot, not the consumer's position after the `await`. By then the consumer has read more events into the next batch, and committing that later position would lose them on a crash. Committing the snapshot's offsets only after sending makes the pipeline at-least-once: a crash between send and commit can count a second's worth of events twice. For approximate trending boards that's acceptable. For exactly-once state, run this stage in a stream processor (Flink, Kafka Streams) that checkpoints state and offsets together, with transactional output (8.10).

### Time windows and late events

**Event time.** Every event carries the time it happened. Windows are assigned by event time, not by when the worker processes the event (8.10). Otherwise a backlog after a consumer restart would pile 10 minutes of views into the current minute and create a fake spike.

**Minute buckets.** Each counting worker keeps tumbling 1-minute buckets, each with a sketch and a candidate heap per board. A **watermark** (the latest event time seen minus an allowed delay, say 30 seconds) says when a minute is complete enough to finalize.

**Sliding windows from buckets.** "Last hour" is the sum of the last 60 minute buckets. Rather than adding 60 sketches every time, keep a running hour sketch:

```typescript
// When minute m is finalized by the watermark:
hourSketch.addSketch(minuteSketch(m), +1);
hourSketch.addSketch(minuteSketch(m - 60), -1);        // the minute leaving the window
dropMinute(m - 60);

// Re-rank the hour's candidates.
const candidates = unionCandidates(lastMinutes(60));   // each minute's top K' items
const top = new TopK(K);
for (const item of candidates) top.offer(item, hourSketch.estimate(item));
emit("1h", top.items());
```

- Subtraction is valid because the sketch is linear and built with plain increments. (Conservative-update variants of Count-Min improve accuracy but can't be subtracted.)
- The heap can't be maintained incrementally for a sliding window, because counts go down as minutes expire, and a heap doesn't support decreases from outside well. So the hour's ranking is recomputed from a candidate set each time a minute closes: the union of each minute's top K′. For one board that's tens of thousands of estimates, each a few hash lookups, about a millisecond; across the few hundred heap-tracked boards a worker owns, it's a fraction of a second per minute.
- An item that never reaches any single minute's top K′ but is steady all hour can be missed. K′ much larger than K makes this unlikely. The candidate set can also include the previous hour's top K′, and the batch path catches the rest.
- The **5-minute** window works the same way over 5 buckets. The **day** window is built from hourly sketches (24 of them) to keep memory bounded: about 60 minute sketches plus 24 hour sketches per worker.

**Late events.**

- **Within the watermark delay:** counted normally.
- **After the watermark but within an allowed lateness** (say 5 minutes): the minute's sketch is updated and windows containing that minute are re-emitted. The running sketches get the late counts too, since adding is the same operation whenever it happens.
- **Later than that** (a phone that was offline for a day): dropped from the real-time path, still in the raw topic, and so still counted by the batch path. Real-time trending only cares about now; the daily numbers stay exact.

**Emit rate.** Workers emit window results when a minute closes, and optionally a provisional result for the current minute every 10 seconds, so the 5-minute board reacts quickly to a sudden spike.

### The merger and serving

Each counting worker sends its local top K′ per (window, board) to a merger, which is small because the inputs are short lists. The merger:

1. takes the union of the workers' lists (disjoint items, so no double counting) and picks the top K per board;
2. computes trending scores (below) for the trending boards;
3. writes each board to the serving store as one value, with `as_of` and `exact: false`;
4. writes a snapshot per minute for history.

The trending API then does a single key read, cached for 10 seconds at the CDN. A board is computed once per emit interval for the whole world, rather than once per request. Recomputing from raw counts on every query (scanning a table of counts with `GROUP BY ... ORDER BY count DESC LIMIT 100`) would rerun a huge aggregation tens of thousands of times a second for an answer that changes every few seconds.

**Many boards.** With 200 countries × 20 categories × 3 windows, there are about 12,000 boards. Sketches don't need to be per board: one sketch per window can count composite keys like `DE|music|v_9f2`, because the sketch's error depends on the total count, not on how keys are named. Only the candidate heaps are per board. They're small one at a time, but 4,000 boards × 60 minutes of them is not (see Estimation), so heaps are kept only for high-traffic boards. Small boards (a country with little traffic) would also inherit the absolute error of the shared sketch. Give low-traffic boards exact maps instead: their distinct items are few.

### Trending, not just popular

"Most viewed in the last hour" is dominated by the same evergreen items every day: a music video that always has a million views an hour isn't news. Trending boards rank by **growth over expected**:

- **Baseline:** for each item, its typical views at this hour of the week, from the batch path (`item_baselines`), for example the average over the last four weeks.
- **Score:** a z-score-like measure such as `(current − baseline) / sqrt(baseline + c)`, where `c` is a smoothing constant so a new item with a baseline of 0 and 50 views doesn't outrank everything. Require a minimum absolute count as well.
- **Only for candidates:** the merger looks up baselines only for items already among the high-count candidates (thousands, not billions), from a key-value cache of the batch output.
- **Velocity:** comparing the last 5 minutes to the preceding hour catches sudden spikes, such as breaking news.

A small decay or diversity rule (limit items per channel, drop items flagged by moderation) keeps one source from filling the board.

### Bots and duplicates

Trending boards are a target. If a script can put a hashtag on the global trending list, someone will do it.

- **Deduplicate events** by `event_id` (a retried client upload counts once), using a short-lived cache of recently seen IDs in the pre-aggregator (or a Bloom filter for the recent window, accepting a tiny false-drop rate).
- **Count people, not events:** one user watching the same video 500 times should count once per window. Per-user dedup for every item is expensive; a practical approach is to cap each (user, item) per window in the pre-aggregator, and to compute **distinct users** for candidate items with HyperLogLog (7.8) and rank by that.
- **Filter known bots** and rate-limited clients before counting, and let moderation remove items from boards in the merger.
- **Batch verification:** the daily job, with complete data, applies heavier bot detection, and its results feed back into baselines and block lists.

### The batch path for exact results

The streaming path is fast and approximate: sketch error, candidate heuristics, dropped very-late events and at-least-once double counts after crashes. Some consumers need exact numbers: daily reports, creator analytics, editorial decisions or payouts. So there's a second path (the Lambda pattern):

- A sink connector writes `events.raw` to object storage, partitioned by **event time** (date and hour).
- A daily Spark job (after the day closes plus a lateness margin, say 2 hours):
  - deduplicates by `event_id` and applies the full bot filter;
  - groups by (item, country, category) and counts views and distinct users;
  - writes `daily_item_counts` and exact `daily_topk` to the warehouse, and recomputes `item_baselines`.
- The job then replaces the approximate daily boards in the serving store with the exact ones (`exact: true`).
- **Reconciliation:** compare the stream's final daily top K with the batch result, measuring the overlap of the top-100 sets and the count error for shared items, and alert if the overlap drops below, say, 95%. This catches bugs in the streaming path (a broken dedup, a lost partition) that would otherwise go unnoticed for months.

Hourly batch jobs can do the same for hourly boards if they matter. The Kappa alternative is to run only the streaming job and replay the Kafka log through a corrected version when needed. That works if the stream job can be exact (no sketches) and the log is retained long enough. Here the approximate stream plus exact batch is simpler.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Billions of distinct items | Exact maps need hundreds of GB per window | Count-Min Sketch per window (tens of MB) plus candidate heaps |
| Partial counts per partition | Wrong top K when lists are summed | One owner per item (keyed shuffle), or merge sketches and re-estimate a candidate union |
| Viral item | One partition and worker overloaded | Pre-aggregate per second before the keyed shuffle; split sub-keys if still too hot |
| Sketch error near the cut-off | Items near rank K misordered | Size width from the Kth count; keep 10K candidates; batch corrects daily boards |
| Late or replayed events | Spikes in the wrong window | Event-time windows, watermark, allowed lateness, batch for very late data |
| Worker crash | Duplicate counts on replay | Checkpointed state with offsets; at-least-once acceptable for approximate boards; batch exact |
| Bots and spam | Fake trends | Dedupe, per-user caps, distinct-user counts, filtering, moderation |
| Read load | Many identical requests | Precomputed boards in a key-value store, CDN caching |

## Distinctive Component

**Heavy hitters from mergeable sketches.** A Count-Min Sketch counts a billion distinct items in fixed memory, with error proportional to the total, which is small for exactly the items a top K cares about. Its linearity is what makes the system work: per-minute sketches add up into windows and subtract out as minutes expire, and sketches from different workers add into one. Keys are routed so each item has one owner after local pre-aggregation, so per-owner candidate lists merge correctly. The answer is computed once per interval and served as a key lookup. An exact batch path behind it fixes the numbers that need to be exact, and checks the fast path every day.

## With More Time

- **Personalised trending:** blend global trends with the user's interests at read time.
- **Topic clustering:** group hashtags and videos about the same event, so one story doesn't take 20 slots.
- **Geographic hierarchy:** city, region and country boards rolled up from the same counts.
- **Exactly-once streaming** with transactional sinks, if the real-time numbers start being used for money.
- **Adaptive sketch sizing** per board based on observed traffic.
- **Explaining trends:** sample representative posts for each trending item.

## Trade-offs

- **Sketch vs exact counting:** megabytes instead of hundreds of gigabytes, at the cost of overestimates near the cut-off, which matter little for display and are fixed by the batch path where they matter.
- **Keyed shuffle vs sketch merging:** correct disjoint merges and less data shipped, at the cost of a second topic and hot-key handling. Sketch merging avoids the shuffle but ships large sketches and relies on candidate heuristics.
- **Window granularity:** minute buckets give smooth sliding windows at the cost of memory for 60 sketches. Coarser buckets save memory and make windows jumpier.
- **Watermark delay:** a longer delay counts more late events in real time but makes boards staler.
- **Lambda vs Kappa:** two code paths to maintain vs one path that must be exact and replayable.
- **Popular vs trending:** raw counts are simple and stable; growth scores surface news but need baselines and anti-gaming rules.

## Gotchas

- **An exact hash map over billions of items.** It costs about 100 GB per window per board, almost all of it the long tail. Use a Count-Min Sketch for counts and a heap for the candidates; keep exact counting for the batch path.
- **Merging per-partition top-K lists when each partition saw only part of an item's count.** An item just below the cut-off everywhere vanishes, and items in some lists are undercounted. Give each item one owner, or merge sketches and re-estimate a candidate union.
- **Recomputing from scratch on every query.** Tens of thousands of requests a second would each rerun a huge aggregation for an answer that changes every few seconds. Precompute boards on a schedule and serve a key lookup.
- **Keying raw events by item** without pre-aggregation, so the trending item becomes a hot partition.
- **Windowing by processing time,** so a consumer backlog creates a fake spike.
- **Counting events instead of people,** letting one bot create a trend.
- **Subtracting from conservative-update sketches,** which isn't valid.
- **Merging sketches with different widths or hash seeds.**

## Interview Questions

**Q (High): Why not keep a hash map from item to count and sort it?**

Answer: Cardinality. A billion distinct items a day at about 100 bytes per entry is around 100 GB for one window of one board. With 5-minute, hourly and daily windows, countries and categories, that becomes terabytes, nearly all spent on long-tail items with a few views. Top K only needs accurate counts for heavy hitters. A Count-Min Sketch of 40 MB gives counts within a few thousand of the truth at peak, and a heap of candidates tracks which items are in the top. Exact counting is kept for the daily batch path, over files on disk.

The trap: An exact hash map over billions of items, sized without estimating the number of distinct keys.

**Q (High): Fifty workers each compute a top 100 for their partitions. How do you combine them?**

Answer: Not by adding up the lists. An item ranked 101st on every worker is in no list, though its total may make it #1; items in some lists but not others are undercounted. Either route all counts for an item to one worker (key by item ID), so the workers' item sets are disjoint and the global top K is the top K of the union of their lists. Or have each worker keep a sketch and a larger candidate list (top K′), add the sketches cell by cell, and re-estimate every candidate's global count from the merged sketch.

The trap: Merging per-partition top-K lists when each partition saw only part of an item's count.

**Q (High): A user opens the trending page. What happens?**

Answer: The API reads one precomputed key, `topk:1h:DE:music`, from the serving store, usually from a CDN cache with a 10-second TTL. Boards are computed by the merger every few seconds from the counting workers' results and written as complete values. No query touches the counts. Recomputing on read would mean a huge aggregation for every request, tens of thousands of times a second, for an answer that only changes every few seconds.

The trap: Recomputing from scratch on every query, for example `GROUP BY item ORDER BY count DESC` on a counts table.

**Q (High): How does a Count-Min Sketch find the top K, and how big should it be?**

Answer: The sketch is d rows of w counters. Adding an item increments one counter per row (chosen by that row's hash), and the estimate is the minimum of those counters. It never undercounts, and it overcounts by at most εN (ε = e/w) with probability 1 − e^−d. It can't list items, so on each update the worker estimates the item's count and offers it to a min-heap of candidates. Size it from the count at the cut-off: with 2 billion events in an hour, w = 2^21 and d = 5 give an error of about 2,600 for 40 MB, small next to a Kth count in the hundreds of thousands.

The trap: Using a sketch to list items (it stores no keys), or sizing it without relating the error to the counts that matter.

**Q (High): How do you compute "last hour", updated every minute?**

Answer: Keep tumbling 1-minute buckets by event time, each with its own sketch and candidate heap. A running hour sketch adds each finalized minute and subtracts the minute that leaves the window; sketches with plain increments are linear, so that's valid. Heaps can't drop expired counts, so when a minute closes, re-rank the union of the last 60 minutes' candidates (top K′ each) using the hour sketch. That's tens of thousands of estimates, about a millisecond. Day windows are built from hourly sketches to bound memory.

The trap: Recounting the whole hour every minute, or trying to keep a heap correct as counts expire.

**Q (Medium): A video goes viral. What happens to your pipeline?**

Answer: If raw events were keyed by item, every view of that video would hit one Kafka partition and one worker: 100,000 events a second on the item you're trying to count. Instead, raw events are spread by user, and pre-aggregators sum counts per item per second before the keyed shuffle. 100,000 views a second across 100 pre-aggregators become 100 messages a second to the owner. If that's still too much, split the item into sub-keys and add them in the merger.

The trap: Keying raw events by item ID without pre-aggregation, creating a hot partition for exactly the items that matter.

**Q (Medium): Events arrive late. How do you handle them?**

Answer: Window by event time, so a backlog after a restart lands in the minutes it belongs to instead of creating a fake spike. A watermark (latest event time minus about 30 seconds) closes each minute. Events up to a few minutes late update their minute's sketch, which is linear, so it's just an add, and affected windows are re-emitted. Anything later is dropped from the real-time path, since trending is about now, but it's still in the raw log and counted by the batch path.

The trap: Windowing by processing time, or ignoring late data entirely, so daily numbers are wrong too.

**Q (Medium): Why have a batch path if the stream already produces counts?**

Answer: The stream is approximate: sketch overestimates, candidate heuristics, dropped very-late events, possible double counts after a crash. Daily reports, creator analytics and anything tied to money need exact numbers. A daily Spark job over the raw events in object storage dedupes by event ID, applies full bot filtering, counts exactly, replaces the approximate daily board, computes baselines for trending scores, and compares its top K with the stream's. A drop in overlap is a bug alarm for the stream.

The trap: Treating the stream's numbers as exact, or never reconciling real-time and batch results.

**Q (Medium): The most-viewed list is the same every day. How do you surface what's actually trending?**

Answer: Rank by growth over expected instead of raw volume. The batch path computes each item's baseline views for this hour of the week. The merger looks up baselines only for high-count candidates and scores them as `(current − baseline) / sqrt(baseline + c)`, with a smoothing constant and a minimum count so tiny new items don't dominate. Comparing the last 5 minutes with the previous hour catches sudden spikes.

The trap: Calling the highest raw count "trending", which ranks evergreen items above news.

**Q (Medium): A bot farm wants a hashtag on the global trending list. How do you resist?**

Answer: Dedupe events by ID, cap how much one user can contribute to one item per window, and rank by distinct users (HyperLogLog per candidate) rather than events. Filter known bots and rate-limited clients before counting, and let moderation remove items in the merger. The daily batch job applies heavier detection and feeds block lists back.

The trap: Counting raw events, so one account repeating a post can create a trend.

**Q (Low): You need boards for 200 countries and 20 categories. Do you need 4,000 sketches per window?**

Answer: No. One sketch per window can count composite keys like `DE|music|v_9f2`. The error depends on the total count, not on how keys are named, so memory stays fixed. Each board only needs its own small candidate heap. The catch is that small boards inherit the global sketch's absolute error, which can swamp their counts, so low-traffic boards get exact per-board maps, which is cheap because they have few distinct items.

The trap: Multiplying sketches by every dimension, or forgetting that a shared sketch's error is relative to the global total.

## Mid vs Senior vs Staff

- **Mid-level:** a stream of events into counters, a scheduled job that picks the top K, results cached for reads; recognises that a hash map of everything is large.
- **Senior:** sizes the cardinality and uses a Count-Min Sketch plus heap with an error bound tied to the Kth count; explains why summing per-partition lists is wrong and routes by item with pre-aggregation; builds sliding windows from event-time minute buckets with watermarks; precomputes boards for reads; adds a batch path for exact daily results.
- **Staff:** separates popular from trending with baselines and anti-gaming; reconciles stream and batch as an ongoing accuracy check; chooses between keyed shuffle and sketch merging on cost; decides which consumers may use approximate numbers and makes exactness visible in the API.

## Self-Assessment

- [ ] Estimate the memory for exact counting and for a sketch, and relate sketch error to the Kth count.
- [ ] Implement Count-Min Sketch plus a min-heap for heavy hitters.
- [ ] Explain why summing per-partition top-K lists is wrong, and give two correct ways to combine partitions.
- [ ] Handle a viral item with pre-aggregation before a keyed shuffle.
- [ ] Build sliding windows from event-time buckets, with watermarks and late events.
- [ ] Design the batch path and reconcile it with the stream.

## Links

- **Reuses:** [5.12 Pub-sub and Kafka](../phase-05-building-blocks/12-pub-sub-and-kafka.md), [7.8 Probabilistic data structures](../phase-07-distributed-systems/08-probabilistic-data-structures.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md), [10.3 Hot keys](../phase-10-scaling-patterns/03-hot-keys.md)
- **Next:** [11.20 Live comments](20-live-comments.md)
