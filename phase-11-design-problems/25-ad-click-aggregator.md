# 11.25 Ad Click Aggregator

## Quick Reference

| | |
|---|---|
| Core problem | Count billions of ad clicks a day, per ad per minute, quickly enough for live dashboards and budget pacing and exactly enough to bill advertisers, despite duplicates, bots, late events and failures |
| Ingest | A click tracker validates the signed click URL, appends the click to **Kafka** (`acks=all`), and redirects the user. No database write on the click path |
| Real-time path | A stream processor (Flink) validates, **deduplicates by impression or click ID** in keyed state, flags invalid traffic, and aggregates per ad per **1-minute event-time window**, emitting absolute counts that are **upserted** into an OLAP store |
| Exactness | Checkpointed state and offsets plus idempotent upserts give effectively-once counts in the stream. A daily **batch job** over the raw log recomputes exact, fully deduplicated and fraud-filtered counts, replaces the streaming numbers for billing, and **reconciles** the two |
| Hot ads | Pre-aggregate before the shuffle by `ad_id`, or salt the key and merge, so one viral campaign doesn't overload one worker |
| Queries | A columnar OLAP store (Pinot, Druid, ClickHouse) holding per-minute rows with hourly and daily rollups, filtered by advertiser |
| Biggest traps | Writing each click to a relational database; counting duplicate clicks; no reconciliation to correct the streaming counts |

## What's Being Tested

This is the canonical streaming-aggregation interview with money attached. The interviewer wants to see:

- **The write path sized correctly:** half a million clicks a second at peak is a log-append workload (5.12), not a relational insert workload, and the queries are analytical (6.10).
- **Stream processing fundamentals** (8.10): keyed state, event-time windows, watermarks, late data, checkpoints, and how "exactly-once" is really achieved.
- **Deduplication** (7.6): what the duplicate key is, where duplicates come from, and how long to remember IDs.
- **Lambda thinking:** a fast path that's good enough for dashboards and a slow path that's exact for billing, plus a process for comparing them.
- **Hot keys** (10.3): one advertiser's Super Bowl ad shouldn't topple a partition.
- **Query design:** what the advertiser's dashboard actually asks, and which storage answers it in under a second.

## Try It First

Attempt this in 45 minutes before reading on: design the click-counting system for an ad network serving 10 billion clicks a day, peaking at 500,000 per second. Advertisers watch clicks and spend per ad in near real time, filter by country and device, and are billed per click. Duplicate and fraudulent clicks must not be billed, and the numbers used for invoices must be exact.

## Requirements

### Functional

- Record every ad click and redirect the user to the advertiser's landing page.
- Aggregate clicks (and cost) per ad per minute, with breakdowns by country, device and placement.
- Advertisers query clicks and spend for any time range, from the last few minutes to the last two years.
- Feed near-real-time spend to the ad server for budget pacing.
- Exclude duplicate and invalid (bot, fraud) clicks from billing, and report them separately.
- Produce exact daily billing figures per advertiser, campaign and ad.

### Non-functional

- 10 billion clicks/day; 500,000/s at peak.
- Redirect latency under 50 ms at p99; a failure in counting must never break the redirect.
- Dashboards fresh within about a minute.
- Billing figures exact and auditable; streaming figures may differ slightly until reconciled.
- No click lost once Kafka has acknowledged it (or it's in the tracker's fsynced spool). A tracker crash may lose the last few milliseconds of clicks still in its send buffer; that loss is bounded and accepted, because the alternative is making redirects wait.

### Out of scope

- The ad auction and ad serving.
- Impression counting (same design, 100× the volume).
- Conversion tracking and attribution.

## Estimation

**Clicks.**

- 10B/day ≈ 115,000/s on average; **500,000/s** at peak.
- Each click event is about 300 bytes (click ID, impression ID, ad, campaign, advertiser, price, device and IP hashes, user agent, country, placement, timestamps, signature): **3 TB/day** raw, about 500 GB compressed in columnar files.
- Kafka at peak: 500,000 × 300 bytes = 150 MB/s inbound, ×3 replication. With about 10 MB/s per partition as a comfortable rate, that's around **50–100 partitions**, with headroom for replays.

**Aggregates.**

- About 7 million clicks a minute. If, say, 1 million distinct ads get clicks in a given minute, per-ad-per-minute rows are about **1 million rows/minute**, 1.4 billion rows/day.
- Adding every dimension (country × device × placement) to the per-minute rows would bring row counts close to the click count itself, so aggregation would save little. So: **per-minute rows by ad only; dimensional breakdowns per hour.**
- Retention: per-minute rows for 7 days, hourly for 90 days, daily for years. That keeps the minute table at about 10 billion rows and the long-term table small.

**Relational alternative.** 500,000 indexed inserts a second is beyond a single primary, and sharding it still leaves dashboards running `GROUP BY` over billions of rows on the transactional store. The analytical queries alone would bury it.

**Dedup state.** Duplicates are tracked by impression ID for one hour in the stream, and the state must be sized for the busiest hour, not the average. At a peak of 500,000/s sustained for an hour: 500,000 × 3,600 ≈ 1.8 billion keys at about 50 bytes each ≈ **90 GB**, more with RocksDB overhead, so plan on 100–150 GB spread across the stream processor's workers (the daily average would be about 20 GB). Still manageable on local SSDs. A full-day exact dedup is left to the batch path.

## Storage Schema

**Kafka topics:**

| Topic | Key | Contents |
|---|---|---|
| `clicks.raw` | `impression_id` | every click as received, validated for signature only; retained 7 days |
| `clicks.agg` | `ad_id + minute` | per-ad per-minute aggregates (absolute values), for loading into the OLAP store |
| `spend.updates` | `campaign_id` | per-campaign spend per minute, for budget pacing |

**Object storage (data lake):** `clicks/date=2026-12-22/hour=14/*.parquet`, from `clicks.raw` by a sink connector, partitioned by event time. The input to the batch path and the permanent record.

**OLAP store** (Pinot, Druid or ClickHouse; columnar, 6.10):

| Table | Grain | Columns | Retention |
|---|---|---|---|
| `ad_clicks_minute` | ad × minute | `ad_id`, `campaign_id`, `advertiser_id`, `minute`, `clicks`, `invalid_clicks`, `cost_micros`, `source` (stream, batch), `version` | 7 days |
| `ad_clicks_hour_dims` | ad × hour × country × device × placement | same measures | 90 days |
| `ad_clicks_day` | ad × day | same measures, `is_final` | years |
| `billing_daily` | advertiser × campaign × ad × day | `billable_clicks`, `cost_micros`, `invalid_clicks`, `computed_at`, `batch_run_id` | years (also in the billing system's own database) |

Dimension tables (`ads`, `campaigns`, `advertisers`) are copied from the ad platform's OLTP database, forming a star schema with the fact tables.

**Reconciliation results:** `recon_daily(advertiser_id, date, stream_clicks, batch_clicks, diff_pct, status)`.

## High-Level Design

```mermaid
graph LR
  U[User clicks ad] --> CT[Click tracker<br/>verify signature]
  CT -->|302 redirect| LP[Advertiser landing page]
  CT --> K1[[Kafka: clicks.raw<br/>key impression_id]]
  K1 --> F[Flink job<br/>validate, dedupe, flag invalid,<br/>1-min windows per ad]
  F --> K2[[Kafka: clicks.agg]]
  F --> K3[[Kafka: spend.updates]]
  K3 --> ADS[Ad server<br/>budget pacing]
  K2 --> OLAP[(OLAP store<br/>minute, hour, day tables)]
  K1 --> SINK[Sink connector] --> LAKE[(Data lake<br/>raw clicks by event hour)]
  LAKE --> SPARK[Daily batch: exact dedup,<br/>fraud models, billing counts]
  SPARK --> OLAP
  SPARK --> BILL[(Billing)]
  SPARK --> REC[Reconciliation report]
  OLAP --> REC
  ADV[Advertiser dashboard] --> QS[Query service<br/>tenant filter, cache] --> OLAP
```

- **Click tracker:** verifies the signed click URL, appends the click to Kafka and redirects. Stateless and horizontally scaled.
- **Stream job:** consumes raw clicks, deduplicates, marks invalid clicks, aggregates per ad per minute by event time, and writes absolute aggregates to Kafka, from which the OLAP store ingests. It also emits spend per campaign for pacing.
- **Batch job:** each day (and optionally each hour), recomputes exact counts from the raw log in the lake, writes final figures for billing and the dashboards, and compares them with the stream's.
- **Query service:** serves advertiser dashboards from the OLAP store, restricted to the advertiser's own data.

## API Design

```
// Click URL embedded in the ad (generated by the ad server at impression time)
GET https://click.example.com/c?imp=imp_9f2...&ad=ad_77&p=310000&ts=1766412000&sig=hmac...
  302 Location: https://advertiser.example/landing?utm_...
  (always redirects, even if the click is invalid; invalid clicks are recorded and not billed)

// Advertiser queries
GET /v1/advertisers/{adv_id}/clicks?campaign_id=c_12&from=2026-12-22T08:00Z&to=2026-12-22T14:00Z&granularity=minute
  200: { "series": [ { "minute": "...", "clicks": 1840, "invalid_clicks": 32, "cost_micros": 570400000 } ],
         "final_through": "2026-12-21", "as_of": "2026-12-22T14:00:40Z" }

GET /v1/advertisers/{adv_id}/clicks/breakdown?from=...&to=...&by=country,device&granularity=hour

// Billing (internal)
GET /internal/billing/daily?date=2026-12-21&advertiser_id=...
```

- The click URL carries a **signature** over the impression ID, ad ID, price and timestamp, made by the ad server. A forged or tampered click fails validation and is recorded as invalid, never billed.
- `p` is the price for this click, decided at auction time, so cost aggregates are a sum, not a lookup.
- Query responses say which part of the range is **final** (from the batch path) and which is provisional (from the stream).

## Detailed Design

### Why not write each click to a database

The simplest design: the click tracker inserts a row into a `clicks` table, and dashboards run `SELECT ad_id, date_trunc('minute', ts), count(*) ... GROUP BY ...`.

- **Writes:** 500,000 inserts a second with indexes is far past one relational primary. Sharding helps the writes, but every dashboard query then fans out to every shard.
- **Reads:** dashboards scan and group billions of rows. On a row store, on the same machines taking the writes, queries slow the inserts and inserts slow the queries (6.10).
- **The redirect:** a database write in the click path ties the user's redirect latency to database health. A slow database means users stare at a blank page and abandon the click, which also loses the advertiser's visitor.
- **Duplicates and fraud** still need handling on top.

The click is really an **event to append**, and the dashboard needs **pre-aggregated data in a store built for scans**. Kafka takes the append; a stream processor does the aggregation; an OLAP store answers queries.

### Ingesting clicks

**The click tracker** is the only synchronous part:

```typescript
export async function handleClick(req: Request): Promise<Response> {
  const q = parseClickParams(req.url);                       // imp, ad, p (price), ts, sig
  const valid = verifyHmac(q, CLICK_SIGNING_KEYS) && Date.now() - q.ts * 1000 < 24 * 3600_000;

  const event: ClickEvent = {
    clickId: newClickId(),                                    // for tracing; dedup uses impressionId
    impressionId: q.imp, adId: q.ad, priceMicros: q.p,
    eventTime: Date.now(),                                    // server receive time = event time for clicks
    ipHash: hashIp(req.ip), uaHash: hash(req.headers["user-agent"]), country: geo(req.ip),
    signatureValid: valid,
  };

  // Send asynchronously; never block the redirect on Kafka. Until Kafka acks, the click lives only
  // in this process's send buffer: a crash here loses it (a bounded, accepted window).
  producer.send("clicks.raw", { key: q.imp, value: event }).catch(err => spool.append(event, err));

  return redirect(302, valid ? landingUrlFor(q.adId) : FALLBACK_URL);
}
```

- **Producer settings:** `acks=all` with `min.insync.replicas=2`, so an acknowledged click survives a broker loss; the idempotent producer, so the producer's own retries don't duplicate messages in Kafka.
- **Never block the redirect.** The send happens asynchronously with a short timeout. If Kafka is unreachable, the event goes to a **local disk spool**, which a background process replays to Kafka when it recovers. The user is redirected either way.
- **Be precise about the loss window.** A click is durable once Kafka acknowledges it, or once it's in the spool and the spool's batched fsync has run. Until then it exists only in the producer's in-memory buffer (a few milliseconds with a small `linger.ms`), and a tracker crash loses it. The spool doesn't cover that window, because only failed sends go to it. If even that loss is unacceptable, write every click to a local append-only log first and ship the log to Kafka, at the cost of a disk write per click on the tracker. For billing it rarely matters: a lost click is never billed, so the error is in the advertiser's favour.
- **Partition key:** `impression_id`. It spreads evenly (no hot partitions even for a huge campaign) and keeps all clicks for an impression in one partition, which is what deduplication needs.
- **The redirect target** comes from a cache of ad landing URLs, refreshed from the ad platform, not from a database per click.

### Deduplicating clicks

**Where duplicates come from:**

- Users double-clicking, or clicking again after pressing back.
- Browsers and apps retrying the click request.
- The click tracker's producer retrying (handled by Kafka's idempotent producer within a session, but not across tracker restarts that resend from the spool).
- The stream processor reprocessing after a failure (handled by checkpoints, below).
- Bots replaying click URLs.

**The dedup key.** The ad server assigns every impression a unique `impression_id` and signs it into the click URL. The billing rule is "at most one billable click per impression", so `impression_id` is the natural key: a second click on the same impression is a duplicate, whatever caused it. A random `click_id` generated by the tracker would be useless for dedup, because every retry gets a new one.

**In the stream (7.6):** the first operator after validation is keyed by `impression_id` and keeps a small keyed state, "seen", with a TTL:

```typescript
// Flink-style keyed operator, written as TypeScript for illustration.
// Keyed by impressionId; state is local to the key and checkpointed with Kafka offsets.
export class DedupByImpression implements KeyedProcessFunction<string, ClickEvent, ClickEvent> {
  private seen!: ValueState<number>;                       // first-seen event time, TTL 1 hour

  open(ctx: RuntimeContext) {
    this.seen = ctx.valueState("seen", { ttlMs: 3_600_000 });
  }

  processElement(click: ClickEvent, out: Collector<ClickEvent>) {
    if (!click.signatureValid) return out.collect({ ...click, status: "invalid_signature" });
    if (this.seen.value() !== undefined) return out.collect({ ...click, status: "duplicate" });
    this.seen.update(click.eventTime);
    out.collect({ ...click, status: "ok" });
  }
}
```

- Duplicates aren't silently dropped; they're **marked**, so they're counted as `invalid_clicks`, which advertisers see and auditors can verify.
- **Window length:** most duplicates arrive within seconds. One hour of state (up to about 100 GB across the cluster in the busiest hour) catches nearly all of them. A click on the same impression three hours later is rare, and the batch path, which deduplicates across the whole day (and a margin into the previous day), catches it.
- **Why not a Bloom filter?** It would use less memory, but a false positive marks a legitimate click as a duplicate, which under-bills. Exact keyed state is affordable here, so there's no reason to accept that error. A Bloom filter could sit in front as a fast "definitely new" check, with exact state consulted on "maybe".

**Invalid traffic.** After dedup, rule-based checks run with keyed state too: too many clicks from one IP or device on one advertiser in a minute, known data-centre IP ranges, user agents of known bots, clicks arriving implausibly soon after the impression. Matching clicks are marked `invalid`, not billed, and counted separately. Heavier fraud models run in the batch path, with more history.

### Aggregating per ad per minute

After dedup and validation, clicks are re-keyed by `ad_id` and aggregated in **tumbling 1-minute windows by event time** (8.10):

- **Event time** is when the click happened. For clicks, the tracker's receive time is a good event time, because the click and its recording are the same request. Clicks spooled during a Kafka outage keep their original time, so replaying a spooled backlog adds them to the minutes they happened in, not to "now".
- **Watermark:** event time minus about 10 seconds of allowed disorder. When the watermark passes the end of a minute, the minute's result is emitted.
- **Allowed lateness:** clicks up to, say, 10 minutes late (a spool replay, a slow partition) still update their window, and an updated result is emitted for that minute. Anything later goes to a side output for the batch path, which will count it anyway.
- **Measures:** `clicks` (status ok), `invalid_clicks` (duplicates, bad signatures, fraud flags), `cost_micros` (sum of prices of ok clicks).

```typescript
// Per (adId, minute) aggregate. The window emits the FULL count for the minute each time,
// so the sink can overwrite (upsert), which is safe to repeat.
export function aggregate(acc: MinuteAgg, c: ClassifiedClick): MinuteAgg {
  if (c.status === "ok") { acc.clicks += 1; acc.costMicros += c.priceMicros; }
  else acc.invalidClicks += 1;
  return acc;
}

export function emit(adId: string, windowStart: number, acc: MinuteAgg, emitVersion: number): AggRow {
  return { key: `${adId}|${windowStart}`, adId, minute: windowStart, ...acc, version: emitVersion, source: "stream" };
}
```

**Emitting absolute values, not increments,** is what makes the output safe:

- If the job emits "ad 77, 14:05, clicks = 1,840" and later (after a late click) "clicks = 1,841", the sink just overwrites the row for `(ad 77, 14:05)`. Processing either message twice changes nothing.
- If it emitted "+1,840" and then "+1", a replayed message would double-count.

**Exactly-once, honestly.**

- Flink checkpoints its state (dedup sets, window accumulators) together with the Kafka offsets it has consumed. After a crash, it restores the last checkpoint and re-reads from those offsets, so every click affects the state exactly once.
- Output to `clicks.agg` uses Kafka transactions committed with the checkpoint (two-phase commit sink), or, more simply, the output is idempotent because rows are absolute and keyed: duplicates from a replay overwrite identical values.
- The OLAP store ingests `clicks.agg` with **upsert by key**, keeping the row with the highest `version`.

End to end, that's effectively-once counts: at-least-once delivery everywhere, with idempotent state and sinks (7.6).

**Rollups.** The minute table feeds hourly and daily tables. The dimensional breakdowns (country × device × placement) are computed in a separate hourly window in the same job, since an hour's worth of clicks per ad spreads across far fewer dimension combinations relative to its count.

### Hot ads

Re-keying by `ad_id` sends every click for one ad to one worker, so a Super Bowl ad becomes a hot key (10.3). The fix is the same as for viral items in Top K trending: **pre-aggregate per ad for a second before the keyed shuffle**, and salt the key of ads known to be hot. The full walkthrough is in [11.19 Top K trending](19-top-k-trending.md#hot-items-and-pre-aggregation). Two points are specific to this pipeline:

- Pre-aggregation happens **after** dedup and validation, so the partial sums carry only `ok` clicks, `invalid_clicks` and cost, never raw clicks that could still turn out to be duplicates.
- Dedup itself is never hot, because it's keyed by impression ID, which is unique per ad view.

### Budget pacing

Advertisers set daily budgets. If the ad server only learns about spend hours later, a popular campaign overspends its budget, and the platform can't bill the excess. So the stream job also emits **spend per campaign per minute** to `spend.updates`. The ad server keeps a running total per campaign and slows or stops serving as the budget is approached. Here the stream's approximate, minute-fresh numbers are exactly right: being a little off is far better than being an hour late. Small overspends are written off or capped in billing.

### The batch path and reconciliation

The streaming numbers are good, but they aren't the numbers to put on an invoice:

- Dedup in the stream only remembers one hour.
- Clicks later than the allowed lateness were side-lined.
- Fraud detection in the stream is rule-based; better models need the full day's data.
- Bugs and operational mistakes (a misconfigured job, a lost checkpoint, a replay with the wrong settings) can distort the stream silently.

**The batch job** runs after each day closes, plus a margin for late data (say at 03:00 UTC for the previous day):

1. Read the day's raw clicks from the lake (partitioned by event hour), plus the last hour of the previous day for dedup across midnight.
2. Validate signatures; **deduplicate exactly** by `impression_id` across the whole range.
3. Apply the full invalid-traffic models (device fingerprints, click patterns across advertisers, IP reputation, conversion-less click farms).
4. Aggregate to per-ad per-hour and per-day counts and cost, with the same dimensions as the stream.
5. Write `billing_daily` and overwrite the day's hourly and daily rows in the OLAP tables with `source = batch`, `is_final = true`. Batch rows carry a version above any stream version (for example the batch run's timestamp in the high bits), so the upsert-by-highest-version rule always keeps them, and a late stream re-emission can never overwrite a final number.

**Reconciliation** compares the two paths per advertiser, campaign and day:

```typescript
export function reconcile(stream: DailyCount[], batch: DailyCount[], tolerancePct = 0.5): ReconResult[] {
  const key = (c: DailyCount) => `${c.advertiserId}|${c.date}`;
  const s = new Map(stream.map(c => [key(c), c]));
  const b = new Map(batch.map(c => [key(c), c]));
  // Union of keys: an advertiser present on only one side (say, all of its clicks were
  // judged fraudulent in batch) is exactly the case that most needs a look.
  return [...new Set([...s.keys(), ...b.keys()])].map(k => {
    const streamClicks = s.get(k)?.clicks ?? 0;
    const batchClicks = b.get(k)?.clicks ?? 0;
    const [advertiserId, date] = k.split("|");
    const diffPct = batchClicks === 0 ? (streamClicks === 0 ? 0 : 100) : (100 * (streamClicks - batchClicks)) / batchClicks;
    return {
      advertiserId, date, streamClicks, batchClicks, diffPct,
      status: Math.abs(diffPct) <= tolerancePct ? "ok" : "investigate",
    };
  });
}
```

- **Billing uses the batch result,** always. Invoices aren't produced until the day is final.
- **Expected differences** are small and explainable: late clicks, long-delay duplicates, fraud model differences. They're tracked by cause.
- **Unexpected differences** (a whole advertiser 5% off, or the stream higher than the batch) trigger investigation. They're often the first sign of a bug in either pipeline.
- **Dashboards** show provisional stream numbers for today and final batch numbers for past days, labelled, so advertisers aren't surprised when yesterday's count moves slightly when it's finalised.
- **Corrections after billing** (a fraud ring discovered next week) are issued as adjustments (credits) in the billing system, not by silently changing past invoices.

A Kappa alternative (one streaming job, replayed over the raw log to correct) can work if the stream job is made exact (full-day dedup state, the same fraud models). Many ad platforms keep the separate batch path because billing has to be exact, auditable and independent of the system it checks.

### Querying the aggregates

Advertiser dashboards ask a handful of query shapes:

- Clicks and spend per minute for a campaign over the last few hours.
- Daily totals per ad over the last 30 days.
- Breakdown by country and device for last week.
- Top ads by clicks in a campaign.

**An OLAP store** (6.10) fits: columnar storage, data partitioned by time and sorted or indexed by `advertiser_id` and `ad_id`, so a query reads only one advertiser's slice of the relevant time partitions. Pinot and Druid are built for exactly this (many concurrent, low-latency, filtered aggregations over fresh data); ClickHouse also works well.

- **Pick the table by range and granularity:** minutes for the last 7 days, hourly dimension rows for 90 days, daily rows beyond. The query service chooses the coarsest table that satisfies the request.
- **Tenant isolation:** the query service adds `advertiser_id = ?` from the caller's credentials to every query (9.2). An advertiser must never see another's numbers.
- **Caching:** dashboard panels for closed time ranges never change once final, so they're cached; the current minute is fresh.
- **Freshness:** responses carry `as_of` and `final_through` so the UI can show "updated 40 seconds ago" and mark provisional data.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Click volume | 500,000 writes a second | Kafka append, stateless trackers, no database on the click path |
| Kafka unavailable | Lost clicks or slow redirects | Async send with a disk spool; redirect always |
| Duplicates | Over-billing | Keyed dedup by impression ID in the stream; exact full-day dedup in batch |
| Fraud | Billing for bots | Rule-based flags in the stream; models in batch; invalid clicks reported, not billed |
| Late clicks | Wrong minutes | Event-time windows, watermark, allowed lateness, batch for the rest |
| Processor failure | Double or missing counts | Checkpointed state and offsets; absolute, upserted outputs |
| Hot ads | Overloaded worker | Local pre-aggregation, salted keys |
| Stream drift or bugs | Wrong dashboards and invoices | Batch recomputation is authoritative; daily reconciliation with tolerances |
| Analytical queries | Slow dashboards | Columnar OLAP store with rollups, time partitions and tenant filters |

## Distinctive Component

**Two paths that check each other.** The streaming path makes clicks visible within a minute: Kafka absorbs the volume, keyed state deduplicates by impression, event-time windows aggregate per ad per minute, and absolute, keyed outputs make replays harmless. The batch path, reading the same raw log, is the system of record: exact deduplication across the whole day, full fraud models and the numbers on the invoice. Daily reconciliation between them turns silent errors in either into visible, explainable differences, which is what makes it safe to show fast numbers to advertisers and bill with slow ones.

## With More Time

- **Impression counting** at 100× the volume, with sampling for some metrics.
- **Conversion attribution** joining clicks to purchases across days.
- **Unique users** per campaign with HyperLogLog sketches that merge across rollups (7.8).
- **Real-time anomaly detection** on click rates per advertiser for fraud spikes.
- **Multi-region ingestion** with regional Kafka clusters mirrored to a central processing region.
- **Advertiser exports** and APIs with quotas.

## Trade-offs

- **Stream plus batch vs stream only:** two pipelines to maintain, in return for an independent, exact system of record and a check on the fast path.
- **Dedup window length:** a longer window catches more duplicates in real time at the cost of more state; the batch path covers the rest.
- **Minute granularity vs dimensions:** fine time grain with few dimensions, coarser time grain with many, to keep row counts below click counts.
- **Watermark delay and lateness:** longer waits give more complete minutes but later dashboards and more re-emissions.
- **Marking vs dropping invalid clicks:** marking costs storage and some complexity but makes billing auditable and fraud visible.
- **OLAP engine choice:** Pinot and Druid for high-concurrency real-time dashboards; ClickHouse for flexibility; a warehouse for long-term ad hoc analysis.

## Gotchas

- **Writing each click to a relational database.** 500,000 indexed inserts a second, dashboards scanning billions of rows on the same machines, and redirects waiting on the database. Append to Kafka, aggregate in a stream processor, query an OLAP store.
- **Counting duplicate clicks.** Double clicks, retries and replays inflate bills. Deduplicate by impression ID in keyed state in the stream and exactly over the whole day in batch, and report duplicates separately.
- **No reconciliation to correct the streaming counts.** The stream is approximate in edge cases and can drift with bugs. Recompute exact counts in batch, bill from them, and compare the two paths daily.
- **Emitting increments instead of absolute values,** so a replay double-counts.
- **Keying raw clicks by ad ID,** making the biggest campaign a hot partition.
- **Blocking the redirect on Kafka or a database.**
- **Windowing by processing time,** so spooled clicks land in the wrong minute.
- **Bloom-filter dedup without an exact check,** under-billing on false positives.

## Interview Questions

**Q (High): Why not insert every click into a relational database and aggregate with SQL?**

Answer: At 500,000 clicks a second, that's half a million indexed inserts a second, beyond one primary. Sharding spreads the writes but turns every dashboard query into a scatter-gather `GROUP BY` over billions of rows on the same transactional machines. It also puts a database write in the user's redirect. Instead, the tracker appends to Kafka and redirects; a stream processor aggregates per ad per minute; and a columnar OLAP store serves the dashboards.

The trap: Writing each click to a relational database.

**Q (High): How do you avoid counting duplicate clicks?**

Answer: Define the duplicate: at most one billable click per impression, so the key is the signed `impression_id` from the click URL, not a click ID generated per request. Raw clicks are partitioned by impression ID, and the first stream operator keeps keyed state of seen impressions with a one-hour TTL, marking repeats as duplicates (counted as invalid, not billed). The daily batch job deduplicates exactly across the whole day and across midnight, catching the rest, and billing uses its result.

The trap: Counting duplicate clicks, or deduplicating on an ID that changes with each retry.

**Q (High): The streaming counts and the next day's batch counts differ. Which do you bill, and what do you do about the difference?**

Answer: Bill from the batch result: it has full-day dedup, late clicks and the complete fraud models, and it's computed independently from the raw log. Reconcile per advertiser and day: small differences with known causes (late clicks, long-delay duplicates, fraud model differences) are expected and tracked; anything beyond a tolerance, or a stream count above the batch count, is investigated as a likely bug. Dashboards mark past days as final once the batch replaces them.

The trap: No reconciliation to correct the streaming counts, billing directly from the stream.

**Q (High): How do you get exactly-once counts from Kafka into the OLAP store?**

Answer: Effectively-once, from at-least-once delivery plus idempotence. Flink checkpoints operator state (dedup sets, window accumulators) together with consumed offsets, so after a failure each click is reflected in the state once. Outputs are absolute values per `(ad_id, minute)`, not increments, written with a transactional sink or simply upserted by key and version in the OLAP store. A replayed output overwrites the same row with the same or a newer value, never adding to it.

The trap: Claiming end-to-end exactly-once from Kafka alone, or emitting increments that double-count on replay.

**Q (High): A click arrives five minutes late, or a backlog of clicks arrives after a Kafka outage. What happens?**

Answer: Windows are by event time, and the click carries the time the tracker received it, so the click is counted in the minute it happened. The watermark closes minutes about 10 seconds behind the latest event, and allowed lateness keeps windows updatable for 10 minutes, re-emitting a corrected absolute count that overwrites the row. Clicks later than that go to a side output and are counted by the batch path. Windowing by processing time would dump the whole backlog into the current minute.

The trap: Windowing by processing time, or dropping late clicks entirely.

**Q (Medium): One ad gets 100,000 clicks a second during the Super Bowl. What breaks, and how do you fix it?**

Answer: After the shuffle by `ad_id`, all its clicks go to one worker, which falls behind and delays every other ad it owns. Raw clicks are partitioned by impression ID, so ingestion and dedup stay even. For aggregation, pre-aggregate locally before the shuffle (each upstream worker sends one partial sum per ad per second), or salt the hot ad's key into N sub-keys and merge the partials in a small second stage.

The trap: Keying the raw topic or the aggregation by ad ID with no pre-aggregation.

**Q (Medium): How do advertisers query their dashboards quickly?**

Answer: From an OLAP store (Pinot, Druid or ClickHouse) with per-minute rows for 7 days, hourly dimension rows for 90 days and daily rows for years, partitioned by time and organised by advertiser and ad. The query service picks the coarsest table that answers the request, always adds the caller's `advertiser_id` filter, caches finalized ranges, and labels provisional data with `as_of` and `final_through`.

The trap: Querying raw clicks for dashboards, or forgetting tenant isolation.

**Q (Medium): How do you handle click fraud?**

Answer: In layers. Signed click URLs stop forged or tampered clicks. In the stream, rules flag high click rates per IP or device per advertiser, known bot user agents and data-centre IPs, and implausibly fast clicks. The batch job applies heavier models with the full day's patterns. Flagged clicks are marked invalid, not dropped, so they're excluded from billing but visible in reports, and fraud discovered after invoicing becomes a credit adjustment.

The trap: Silently dropping suspicious clicks, which makes billing unauditable and fraud invisible.

**Q (Medium): Kafka is unavailable for two minutes. What happens to clicks and redirects?**

Answer: Redirects keep working: the tracker sends to Kafka asynchronously with a short timeout and never waits on it. Failed sends go to a local disk spool, batched and fsynced, which a background process replays when Kafka recovers. The clicks keep their original event times, so they land in the right minutes (within allowed lateness, or via the batch path). Producer idempotence and impression-ID dedup handle any duplicates from the replay.

The trap: Blocking the user's redirect on Kafka, or dropping clicks when the broker is down.

**Q (Medium): How does the ad server know to stop showing ads when a campaign's budget runs out?**

Answer: The stream job emits spend per campaign per minute to a topic that the ad server consumes, keeping a running daily total per campaign and throttling delivery as it approaches the budget. Minute-fresh, slightly approximate numbers are right for this: a small overspend is capped in billing, whereas waiting for the batch would let popular campaigns overspend by hours.

The trap: Pacing budgets from the daily batch, so campaigns overspend massively.

**Q (Low): How long do you keep the data, and at what granularity?**

Answer: Raw clicks in the lake for as long as billing disputes and audits require (often 1–2 years), compressed in columnar files. Per-minute aggregates for 7 days, hourly dimension aggregates for 90 days, daily aggregates and billing figures for years. Rollups are computed as data ages, so long-range queries read small tables.

The trap: Keeping per-minute, fully dimensioned rows forever, so the aggregate tables grow as fast as the raw data.

## Mid vs Senior vs Staff

- **Mid-level:** Kafka for ingestion, a stream processor that counts per ad per minute, an analytics store for dashboards; recognises duplicates as a problem.
- **Senior:** keeps the redirect independent of the pipeline; picks impression ID as the dedup key and sizes the dedup state; uses event-time windows with watermarks and lateness; emits absolute values with checkpoints for effectively-once; handles hot ads; designs the batch path and bills from it; designs the OLAP tables and rollups.
- **Staff:** treats reconciliation as an ongoing control with tolerances and causes; separates provisional from final numbers in the product; designs fraud handling for auditability and later credits; weighs Lambda against Kappa on cost and trust; connects pacing, billing and dashboards to the different freshness and accuracy each needs.

## Self-Assessment

- [ ] Explain why a relational database per click fails, with numbers.
- [ ] Design the click tracker so redirects never depend on the pipeline.
- [ ] Choose the dedup key and size the dedup state.
- [ ] Build per-minute event-time aggregation with watermarks, lateness and absolute upserts.
- [ ] Handle hot ads with pre-aggregation or salting.
- [ ] Design the batch path, billing from it, and daily reconciliation.

## Links

- **Reuses:** [5.12 Pub-sub and Kafka](../phase-05-building-blocks/12-pub-sub-and-kafka.md), [6.10 OLTP vs OLAP](../phase-06-databases/10-oltp-vs-olap.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md), [10.3 Hot keys](../phase-10-scaling-patterns/03-hot-keys.md)
- **Next:** [11.26 Metrics monitoring and alerting](26-metrics-monitoring.md)
