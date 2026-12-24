# 8.10 Batch and Stream Processing

## Quick Reference

| | |
|---|---|
| Batch | Process a bounded dataset (yesterday's logs, a table snapshot) in one job: MapReduce, Spark. Hours of latency; simple to rerun and correct |
| Stream | Process an unbounded flow of events continuously as they arrive: Flink, Kafka Streams, Spark Structured Streaming. Seconds of latency; must handle disorder, state and failures while running |
| Event time, windows and watermarks | Aggregate by when the event happened, not when it's processed, into tumbling, sliding or session windows. A watermark ("events up to time T have probably all arrived") decides when a window's result is emitted |
| Exactly-once | Effectively-once (7.6): processors checkpoint state and input offsets together, so each event affects state once; end to end needs transactional or idempotent sinks |
| Biggest traps | Windowing by processing time when events arrive late; ignoring late data; claiming end-to-end exactly-once without idempotent sinks |

## What Is This?

Two ways to compute results over large amounts of data:

- **Batch processing** takes a **bounded** input, a fixed set of files or a table snapshot, processes all of it, writes an output, and finishes. "Compute yesterday's revenue per country" runs at 2 a.m. over yesterday's data.
- **Stream processing** takes an **unbounded** input, events that keep arriving forever, usually from a log such as Kafka (5.12), and updates its results continuously. "Revenue per country over the last minute, updated every few seconds" never finishes.

The same question can often be answered either way. The difference is latency (hours vs seconds) and what the system must deal with: a batch job sees all its data at once, in whatever order it likes; a stream processor sees events one at a time, out of order, possibly late, and has to decide when it has seen enough to produce an answer.

## Why Does It Exist?

Operational databases (6.10) are built for many small reads and writes, not for scanning billions of records. Questions like "clicks per ad per minute", "top trending hashtags", "fraud score per card over the last hour" or "daily active users" need different machinery:

- **Batch** exists because scanning and aggregating terabytes needs many machines working in parallel, tolerant of individual machines failing mid-job. MapReduce made that routine; Spark made it fast.
- **Stream** exists because many answers lose their value with time: fraud must be caught before the transaction settles, a trending topic matters while it's trending, an alert must fire within a minute, an ad budget must stop spending when it's exhausted. Waiting for tomorrow's batch is too late.

Streaming is harder than batch, because the data never stops and arrives in the wrong order, so a large part of this topic is about how stream processors make correct results possible anyway.

**Check yourself:** An ad platform bills advertisers per click and shows them a live dashboard. Which of those two uses tolerates approximate, quickly updated numbers, and which needs exact, final ones?

## How It Works

### Batch: MapReduce and Spark

**MapReduce** splits a job into two functions run across a cluster:

1. **Map:** each worker reads a chunk of the input (from a distributed file system or object store) and emits key-value pairs: for each page view, `(country, 1)`.
2. **Shuffle:** the framework groups all pairs by key across the cluster and sorts them, sending every value for one key to the same reducer.
3. **Reduce:** each reducer combines the values for its keys: `(country, sum)`.

```mermaid
graph LR
  I1[Input chunk 1] --> M1[Map]
  I2[Input chunk 2] --> M2[Map]
  I3[Input chunk 3] --> M3[Map]
  M1 --> SH{Shuffle and sort by key}
  M2 --> SH
  M3 --> SH
  SH --> R1[Reduce: keys A-M]
  SH --> R2[Reduce: keys N-Z]
  R1 --> O[(Output files)]
  R2 --> O
```

Failures are handled by rerunning tasks: inputs are immutable and map and reduce are deterministic, so a failed task is simply run again elsewhere. Slow tasks (stragglers) are run speculatively on a second machine, and whichever finishes first wins. MapReduce writes intermediate results to disk between every step, which makes multi-step jobs slow.

**Spark** generalizes this to a graph (DAG) of transformations over partitioned datasets, keeps intermediate data in memory where possible, and recovers lost partitions by recomputing them from their lineage. It's much faster for multi-stage and iterative jobs, and it's programmed with DataFrames or SQL rather than raw map and reduce. Most batch processing today is Spark, SQL engines over data lakes (Trino, BigQuery, Snowflake), or warehouse transformations.

What makes batch attractive is **rerunnability**: the input is fixed, so a job with a bug can be fixed and rerun to produce the correct output, and history can be backfilled.

### Stream processors

| | Flink | Kafka Streams | Spark Structured Streaming |
|---|---|---|---|
| Model | Event-at-a-time on a cluster | A library inside your application | Micro-batches (small batches every few hundred ms to seconds) |
| State | Local (memory or RocksDB), checkpointed to object storage | Local RocksDB, backed up to Kafka changelog topics | Checkpointed to storage per micro-batch |
| Event time and watermarks | Full support | Supported, with grace periods | Supported |
| Sources and sinks | Many | Kafka in and out | Many |
| Good for | Complex, large, stateful jobs; low latency | Kafka-centric services without a separate cluster | Teams already on Spark; unifying batch and stream code |

A stream job is a graph of operators: read from Kafka, parse, filter, key by some field, aggregate in windows, write to a sink (a database, another topic, a cache). Keyed operators are partitioned: all events for one key go to the same parallel instance, which holds that key's state.

### Event time vs processing time

- **Event time:** when the event actually happened, recorded by the device or service that produced it.
- **Processing time:** when the stream processor handles it.

They differ, sometimes by a lot:

- A phone records clicks while offline in a tunnel and uploads them 20 minutes later.
- A consumer falls behind and processes a backlog an hour late.
- A job is restarted from a checkpoint and replays the last 10 minutes.
- Events from different Kafka partitions progress at different speeds.

If you count "clicks per minute" by **processing time**, the 20-minute-old clicks are counted in the wrong minute; a backlog makes one minute show a huge spike and earlier minutes show a dip; and replaying the same data gives a different answer each time. Counting by **event time** puts each event in the minute it happened, regardless of when it arrives, so results are correct and reproducible. Processing time is only appropriate when you really mean "what the system handled", such as throughput monitoring.

### Windows

An unbounded stream has no "total", so aggregations are computed over windows, per key:

| Window | Definition | Example |
|---|---|---|
| Tumbling | Fixed size, no overlap: 12:00–12:01, 12:01–12:02 | Clicks per ad per minute |
| Sliding (hopping) | Fixed size, moving by a smaller step: 5-minute windows every minute | Moving average of latency |
| Session | Per key, closed after a gap of inactivity | A user's browsing session ending after 30 minutes idle |
| Global (with triggers) | One window per key, results emitted on a custom trigger | Running total emitted every 1,000 events |

Each event belongs to one tumbling window, several sliding windows, or the session window its key is currently in.

### Watermarks and late events

With event time comes a problem: when is the 12:00–12:01 window complete? Events from 12:00:59 might still be on a phone in a tunnel. The processor can't wait forever, or it never emits a result.

A **watermark** is the processor's running estimate of how far event time has progressed: a watermark of 12:01:00 says "I don't expect more events with timestamps before 12:01:00". When the watermark passes a window's end, the window fires and emits its result.

The usual way to generate watermarks is **bounded out-of-orderness**: watermark = the highest event time seen so far minus an allowed delay (say 30 seconds). The allowed delay is a trade-off:

- **Short:** results come out quickly, but more events arrive after their window has fired.
- **Long:** fewer late events, but every result is delayed by that much.

Events that arrive after the watermark has passed their window are **late**. What to do with them is a design decision, not something to ignore:

1. **Drop them** (the default in many frameworks) and count them in a metric, so you know how much you're dropping. Acceptable for approximate dashboards.
2. **Allowed lateness:** keep the window's state a while longer, and when a late event arrives, emit an **updated** result for that window. The sink must accept updates (upsert by window and key), not just appends.
3. **Side output:** route late events to a separate stream for a correction job or for reconciliation by the batch layer.

```typescript
type Click = { adId: string; eventTime: number }; // epoch ms
const WINDOW_MS = 60_000;
const MAX_OUT_OF_ORDER_MS = 30_000;  // watermark lag
const ALLOWED_LATENESS_MS = 300_000; // keep window state 5 more minutes for corrections

class ClickCounter {
  private counts = new Map<string, number>(); // key: `${adId}|${windowStart}`
  private maxEventTime = 0;

  constructor(
    private readonly emit: (adId: string, windowStart: number, count: number, isUpdate: boolean) => void,
    private readonly sideOutput: (c: Click) => void,
  ) {}

  private watermark() { return this.maxEventTime - MAX_OUT_OF_ORDER_MS; }

  onEvent(c: Click) {
    const windowStart = Math.floor(c.eventTime / WINDOW_MS) * WINDOW_MS; // event time, not Date.now()
    const windowEnd = windowStart + WINDOW_MS;
    const wm = this.watermark();

    if (windowEnd + ALLOWED_LATENESS_MS <= wm) return this.sideOutput(c); // too late: state is gone

    const key = `${c.adId}|${windowStart}`;
    const count = (this.counts.get(key) ?? 0) + 1;
    this.counts.set(key, count);
    if (windowEnd <= wm) this.emit(c.adId, windowStart, count, true); // late but allowed: corrected result

    this.maxEventTime = Math.max(this.maxEventTime, c.eventTime);
    this.advance(wm);
  }

  // Fire windows the watermark just passed; clean up state past allowed lateness.
  private advance(previousWm: number) {
    const wm = this.watermark();
    for (const [key, count] of this.counts) {
      const [adId, start] = key.split("|");
      const end = Number(start) + WINDOW_MS;
      if (end <= wm && end > previousWm) this.emit(adId, Number(start), count, false); // first result
      if (end + ALLOWED_LATENESS_MS <= wm) this.counts.delete(key);
    }
  }
}
```

Two more watermark details:

- **Idle partitions hold the watermark back.** The watermark of an operator reading many partitions is the minimum across them. A partition that receives no events keeps the minimum stuck, so no window fires. Frameworks let you mark sources idle after a timeout.
- **Watermarks are heuristics.** They can be wrong in both directions; the late-data policy is what makes the result correct anyway.

### State and checkpoints

A windowed count, a join between two streams, a deduplication set, a fraud model's per-card features: all of these are **state**, held by the processor across events, often far larger than memory (Flink and Kafka Streams keep it in local RocksDB).

If a machine dies, that state must not be lost or corrupted. Flink's approach:

1. Periodically (every few seconds to minutes), the job injects **checkpoint barriers** into its sources. Each barrier flows through the graph with the events.
2. When an operator has received the barrier on all its inputs, it snapshots its state asynchronously to durable storage (S3, HDFS).
3. The checkpoint records each source's position (Kafka offsets) at the barrier.
4. On failure, the job restarts from the last complete checkpoint: every operator restores its state, and every source rewinds to the recorded offsets.

The state and the input position are captured together, so after recovery the state reflects exactly the events before the offsets, and the events after them are processed again. Internally, each event affects the state **exactly once**: events after the checkpoint are processed again, but their effect isn't repeated, which is what 7.6 calls effectively-once. Kafka Streams achieves the same with its changelog topics and Kafka transactions, committing state updates, output records and consumer offsets atomically (5.12).

**Savepoints** are manually triggered checkpoints used to upgrade or rescale a job without losing state.

### Joins

Joins are the other common kind of state:

- **Stream-table join:** enrich each event with the current value from a slowly changing dataset, such as clicks with campaign details. The table is itself built from a changelog (a compacted Kafka topic, or CDC from the database, 8.9) and held as local state: partitioned by the join key (a KTable in Kafka Streams), or copied to every instance when it's small (a GlobalKTable, or Flink broadcast state). A plain lookup uses the table's value when the event is processed, so a replay after the table has changed gives a different answer. Flink's temporal joins can look up the version that was valid at the event's timestamp instead.
- **Stream-stream join:** match events from two streams within a time bound, such as an ad impression and its click within 30 minutes. Both sides are buffered in state, keyed by the join key, and the watermark decides when buffered events can be discarded. The time bound is what keeps the state finite.
- **Co-partitioning:** both inputs must be partitioned by the join key with the same partition count, or one must be repartitioned first, which costs a shuffle.

### Exactly-once, and where it ends

The processor's exactly-once covers its own state. Output is different: after a restart, the processor reprocesses events since the last checkpoint and **produces their output again**. If the sink just appends, it gets duplicates. End-to-end exactly-once needs the sink's cooperation, in one of two ways:

- **Transactional sinks (two-phase commit):** the job writes output within a transaction that is pre-committed at each checkpoint and committed only when the checkpoint completes. If the job fails, the open transaction is aborted and the rewritten output replaces it. Flink's Kafka sink does this with Kafka transactions, and consumers must read with `isolation.level=read_committed`. The cost: output becomes visible only at checkpoint intervals.
- **Idempotent sinks:** each output has a deterministic key (`adId + windowStart`), and the sink upserts, so writing the same result twice leaves one row. Works with most databases and key-value stores, and with corrected results from late events.

Side effects that can't be undone or upserted (sending an email, calling a payment API) are outside any processor's guarantee; they need idempotency keys and deduplication at the receiver (7.6).

### Lambda vs Kappa

**Lambda architecture** runs two pipelines over the same data:

- A **batch layer** recomputes accurate results from the complete, immutable dataset (say, nightly).
- A **speed layer** processes the stream for low-latency, approximate results covering the time since the last batch.
- A **serving layer** merges them: batch results for older periods, speed results for recent ones.

It was popular when stream processors couldn't guarantee correct results. Its cost: the same logic implemented twice, in two frameworks, which inevitably disagree, and two systems to run.

**Kappa architecture** uses only a stream pipeline. The log (Kafka with long retention, or tiered storage to object storage) is the source of truth. To fix a bug or change the logic, start a new version of the job reading from the beginning of the log, let it catch up, then switch readers to its output and retire the old one.

```mermaid
graph TB
  subgraph Lambda
    SRC1[Events] --> B[Batch layer: Spark nightly]
    SRC1 --> S[Speed layer: stream job]
    B --> SV[Serving: merge batch + recent]
    S --> SV
  end
  subgraph Kappa
    SRC2[Events in a long-retention log] --> J1[Stream job v1] --> O1[(Output v1)]
    SRC2 -.replay from start.-> J2[Stream job v2] --> O2[(Output v2)]
  end
```

With event-time processing, watermarks, checkpoints and idempotent sinks, a modern stream processor can produce results as correct as batch, which is what made Kappa practical. Many systems still keep a batch path for heavy historical recomputation and reconciliation, where reading years of data from a log is slow; engines like Flink and Spark increasingly run the same code in batch and stream mode, which keeps one codebase either way.

**Check yourself:** A stream job counting clicks per ad per minute is restarted from a checkpoint taken 2 minutes before the crash, and it writes each window's count by appending a row to Postgres. What does the table look like afterwards, and what would you change?

## Trade-offs

- **Batch vs stream:** batch is simpler, cheaper per record, deterministic and easy to rerun, but its results are hours old. Streaming gives seconds of latency, but it must handle disorder, late data, long-lived state and continuous operation. Use streaming when the result loses value with delay; batch otherwise.
- **Event time vs processing time:** event time gives correct, reproducible results but requires watermarks and a late-data policy, and delays results by the allowed lateness. Processing time is simple and immediate, but wrong for any business metric when events arrive late or are replayed.
- **Watermark delay:** longer waits give more complete first results and fewer corrections; shorter ones give faster results with more late events to handle.
- **Transactional vs idempotent sinks:** transactions make output atomic with checkpoints but delay visibility to the checkpoint interval and need sink support; idempotent upserts are immediate and widely supported but require deterministic keys.
- **Lambda vs Kappa:** Lambda gives a batch safety net for correctness at the cost of two codebases that diverge. Kappa has one codebase, but reprocessing means replaying a long log, which needs long retention and time.
- **Micro-batch vs event-at-a-time:** micro-batching (Spark) is simpler and efficient, with latency of hundreds of milliseconds or more; event-at-a-time (Flink) gives lower latency with more complex internals.

## Numbers to Know

- Batch latency: minutes to hours per run; typically daily or hourly schedules.
- Stream latency: milliseconds to a few seconds end to end, plus any watermark delay.
- Typical allowed out-of-orderness: seconds to minutes for server events; hours or more for mobile and IoT events that can be offline.
- Checkpoint interval: commonly 10 seconds to a few minutes; on failure, roughly that much work is reprocessed, and transactional sinks expose output at that cadence.
- Kafka default retention: 7 days; Kappa-style reprocessing needs retention (or tiered storage) as long as the history you want to recompute.
- Replay speed: a job that can process 10× its live rate catches up on a day of backlog in about 2.7 hours (24 h ÷ 9, because live events keep arriving while it catches up).

## Gotchas

- **Windowing by processing time when events arrive late.** Offline devices, consumer backlogs and replays put events in the wrong window, and the same data gives different results each run. Window by event time with watermarks.
- **Ignoring late data.** Events behind the watermark are silently dropped by default, so counts are quietly low. Choose a policy (drop with a metric, allowed lateness with updated results, or a side output for correction) and measure how much is late.
- **Claiming end-to-end exactly-once without idempotent sinks.** Checkpointing makes the processor's state exactly-once, but after a restart it emits output again. Use transactional sinks with `read_committed` readers, or idempotent upserts keyed by window and key; external side effects need their own deduplication.
- **Idle partitions stalling the watermark,** so windows never fire.
- **Unbounded state:** keys or windows that are never cleaned up (no TTL, no allowed-lateness cutoff) until the job runs out of disk or memory.
- **Lambda with two implementations** that give different numbers, and nobody can say which is right.
- **Assuming Kafka retention covers reprocessing** when it's 7 days and you need to recompute a year.

**Check yourself:** A watermark is set to "maximum event time seen minus 10 seconds", but 5% of events come from mobile apps that sync up to an hour later. What happens to them, and how would you change the design?

## Interview Questions

**Q (High): When would you use stream processing instead of batch?**

Answer: When the result loses value with delay: fraud detection before a payment settles, alerting, live dashboards, trending topics, ad budget enforcement, real-time features for recommendations. Batch is better when hours of latency are acceptable: daily reports, billing at period end, training data, large historical recomputations. It's simpler, cheaper per record, deterministic and easy to rerun. Many systems use both: streaming for fast, provisional numbers and batch (or a replay) for final, reconciled ones, such as ad billing.

The trap: choosing streaming by default, taking on state, watermarks and late data for results nobody needs within seconds.

**Q (High): Why does event time matter, and how do watermarks work?**

Answer: Events arrive late and out of order (offline phones, consumer backlogs, replays after failures). Aggregating by processing time puts them in the wrong window and makes results differ between runs; aggregating by event time puts each event where it happened. But then the processor must decide when a window is complete. A watermark is its estimate of event-time progress, usually the maximum event time seen minus an allowed delay; when it passes a window's end, the window emits its result. A longer delay means more complete but slower results. Events arriving after the watermark are late and need an explicit policy.

The trap: windowing by processing time when events arrive late.

**Q (High): Can a stream processing pipeline be exactly-once?**

Answer: Inside the processor, effectively-once (7.6): Flink checkpoints operator state together with the source offsets, and on failure restores both and replays from those offsets, so each event affects the state exactly once; Kafka Streams does the same with Kafka transactions. End to end, only if the sink cooperates: either transactional output committed with each checkpoint (Kafka transactions, consumers reading `read_committed`), or idempotent writes keyed deterministically (upsert by window and key), so the output replayed after a restart overwrites rather than duplicates. Irreversible side effects like emails or external API calls need idempotency keys at the receiver.

The trap: "Flink is exactly-once, so the pipeline is": claiming end-to-end exactly-once without idempotent or transactional sinks.

**Q (Medium): How do you handle events that arrive after their window has closed?**

Answer: First, measure them: count late events per source, because the right policy depends on how many there are. Then choose: drop them with a metric (fine for approximate dashboards); keep window state for an allowed-lateness period and emit corrected results, which requires a sink that upserts by window and key; or send them to a side output that a correction job or the batch layer reconciles. For sources with long delays, such as mobile devices, consider a longer watermark delay for that source, or a two-tier approach: fast provisional results and a later final result.

The trap: ignoring late data, so counts are silently too low.

**Q (Medium): Count clicks per ad per minute at 1 million events per second. Design the stream job.**

Answer: Clicks go into Kafka partitioned by ad ID. A Flink job reads them with event-time timestamps and a bounded out-of-orderness watermark (say 30 seconds), deduplicates by click ID within a short window (the client or edge assigns IDs; retries produce duplicates), keys by ad ID and counts in one-minute tumbling windows, with pre-aggregation before the shuffle to cut network traffic. Hot ads are split across sub-keys and merged (10.3). State lives in RocksDB, checkpointed every 30 seconds. Results are upserted into an OLAP store or key-value store by `(adId, windowStart)`, so replays and late corrections overwrite. Allowed lateness of a few minutes emits corrections; later events go to a side output reconciled by a daily batch for billing.

The trap: counting by processing time, or appending results to the sink so restarts double-count.

**Q (Medium): What are the Lambda and Kappa architectures?**

Answer: Lambda runs a batch layer that periodically recomputes accurate results from all historical data, and a speed layer that streams approximate results for the recent period; a serving layer merges them. It gives correctness through batch, but the logic is implemented twice and the two drift apart. Kappa uses only streaming: the log is the source of truth, and reprocessing means running a new version of the stream job from the start of the log, then switching over. Modern processors with event time, checkpoints and idempotent sinks make Kappa practical; it needs long log retention or tiered storage.

The trap: picking Lambda without accounting for maintaining two codebases that must agree.

**Q (Medium): How does a stream processor recover from a machine failure without losing or double-counting state?**

Answer: Through checkpoints. Flink periodically injects barriers into the sources; as each barrier passes through an operator, the operator snapshots its state to durable storage, and the checkpoint records the source offsets at the barrier. Because state and offsets are captured at the same logical point, restoring the last complete checkpoint and rewinding the sources to its offsets means every event after it is processed once more, and none before it twice. State is kept locally (in RocksDB) between checkpoints. Savepoints use the same mechanism for upgrades and rescaling.

The trap: assuming a processor that commits Kafka offsets and writes state separately is safe across failures.

**Q (Low): How does MapReduce handle failures and slow machines?**

Answer: Inputs are immutable and tasks are deterministic, so a failed map or reduce task is simply rerun on another machine, reading the same input; map outputs on a failed machine are recomputed if needed. Stragglers, tasks much slower than their peers because of a bad disk or a busy machine, are run speculatively as a second copy, and the first to finish is used. Reruns and duplicate copies are safe because each task writes to a temporary location that is committed (renamed into place) only when the task succeeds, so a retried task never leaves duplicate output. The cost is that intermediate results are written to disk between stages, which is why Spark, which keeps data in memory and recomputes lost partitions from lineage, is much faster for multi-stage jobs.

The trap: "just rerun the job" without saying what makes that safe: a job that appends to its output, or calls external systems, writes everything twice when it's rerun.

**Q (Low): A windowed job's output has stopped, but events are still arriving. What might be wrong?**

Answer: The watermark isn't advancing, so no window is considered complete. Usual causes: an idle source partition (the operator's watermark is the minimum across inputs, and one partition with no events holds it back); a producer sending events with timestamps far in the past or wrong clocks; or a timestamp extractor reading the wrong field. Fix with source idleness detection, validation of event timestamps, and a metric on watermark lag per operator.

The trap: blaming throughput and scaling the job, when the problem is event time.

## Self-Assessment

- [ ] Explain MapReduce's map, shuffle and reduce, and why Spark is faster.
- [ ] Explain event time vs processing time with an example of each going wrong.
- [ ] Choose tumbling, sliding or session windows for a given metric.
- [ ] Explain watermarks, the latency-completeness trade-off, and three policies for late events.
- [ ] Explain how checkpoints make state effectively-once, and what sinks need for end-to-end exactly-once.
- [ ] Compare the Lambda and Kappa architectures.

## Links

- **Builds on:** [5.12 Pub-sub and Kafka](../phase-05-building-blocks/12-pub-sub-and-kafka.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md)
- **Used in:** [11.7 Typeahead suggestion](../phase-11-design-problems/07-typeahead.md), [11.19 Top K trending](../phase-11-design-problems/19-top-k-trending.md), [11.22 Google Maps](../phase-11-design-problems/22-google-maps.md), [11.25 Ad click aggregator](../phase-11-design-problems/25-ad-click-aggregator.md), [11.26 Metrics monitoring and alerting](../phase-11-design-problems/26-metrics-monitoring.md), [11.32 Data infrastructure](../phase-11-design-problems/32-data-infrastructure.md)
- **Next:** [9.1 Authentication](../phase-09-security-and-operations/01-authentication.md)
