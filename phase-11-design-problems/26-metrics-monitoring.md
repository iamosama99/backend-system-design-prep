# 11.26 Metrics Monitoring and Alerting

## Quick Reference

| | |
|---|---|
| Core problem | Collect millions of numeric measurements per second from every host and service, store them cheaply for months or years, answer dashboard queries in under a second, and fire alerts reliably, especially while everything else is failing |
| Data model | A **series** is a metric name plus a set of labels (`http_requests_total{service="checkout", status="500"}`); a **sample** is (timestamp, float64). Cost grows with the number of series, not the number of metrics |
| Collection | **Pull** (scrape `/metrics`, as Prometheus does) gives central control and free "is it up?" checks; **push** suits short-lived jobs and restricted networks. A per-host agent that scrapes locally and pushes batches combines the two |
| Storage | A time-series database: recent data in memory with a write-ahead log, then immutable **compressed blocks** (delta-of-delta timestamps, XOR floats: about 1.4 bytes per sample) in object storage, with an inverted index from labels to series. **Downsampled** rollups and **retention by whole blocks** |
| Queries and alerts | Label matchers → series → decode chunks → functions per step. A query frontend splits, caches and limits; recording rules precompute expensive aggregations. Alert rules run periodically with `for` durations, then are grouped, deduplicated and routed |
| Cardinality | Never label by unbounded values (user ID, request ID, raw URL). Enforce per-tenant and per-metric series limits at ingestion; send high-cardinality detail to logs and traces |
| Biggest traps | One relational row per data point; unbounded label cardinality; an alerting system that goes down with the system it watches |

## What's Being Tested

Monitoring is infrastructure that everyone uses and few have designed. The interviewer wants to see:

- **Workload awareness:** millions of tiny appends per second, almost never updated, queried by time range and label, mostly recent. That shape calls for a specialised time-series store (6.2), not a general-purpose database.
- **Compression and data layout:** why a sample can cost about 1.4 bytes instead of 100, and how blocks, downsampling and retention keep years of history affordable.
- **Collection trade-offs** (5.9): push vs pull, service discovery, and what each says about a target that has stopped responding.
- **Cardinality** as the defining operational risk: one careless label can multiply series a thousandfold.
- **Alerting design:** rules, `for` durations, grouping, deduplication, SLO burn rates (3.7) and, above all, alerting that keeps working when the infrastructure it monitors is down.
- **Stream-processing ideas** (8.10): ingestion as a stream, out-of-order samples, precomputed aggregations.

## Try It First

Attempt this in 45 minutes before reading on: design a metrics and alerting platform for a company with 100,000 hosts and 5,000 services. Engineers build dashboards over the last hour to the last year, and define alerts that page on-call engineers. Each host and service exposes about a thousand series, collected every 15 seconds. The platform must keep alerting during major outages.

## Requirements

### Functional

- Collect metrics (counters, gauges, histograms) from hosts, containers, services and short-lived jobs.
- Store them with labels, queryable by metric name, label matchers and time range.
- A query language with rates, aggregations (sum, max, percentiles from histograms) and arithmetic.
- Dashboards that refresh every 30 seconds.
- Alert rules with thresholds, durations and SLO burn rates; notifications to pagers, chat and email, with grouping, silences and routing by team.

### Non-functional

- 100 million active series; 6–7 million samples/s ingested.
- Data visible to queries within about 30 seconds of collection.
- Dashboard queries over recent data in under a second; over a year, in a few seconds.
- Retention: full resolution for 15 days, 5-minute resolution for 1 year, 1-hour resolution for 5 years.
- Alerting available even when large parts of the monitored infrastructure (or a whole region) are down.
- Multi-tenant: teams are isolated from each other's mistakes (one team's cardinality explosion mustn't hurt others).

### Out of scope

- Logs and distributed tracing (linked via exemplars, but separate systems; 9.5).
- Anomaly detection with machine learning.
- Business analytics (that's a warehouse; 6.10).

## Estimation

**Series and samples.**

- 100,000 hosts × about 1,000 series each (system metrics plus the services and containers on the host) ≈ **100 million active series**.
- One sample every 15 seconds per series: 100M / 15 ≈ **6.7 million samples/s**.

**Storage if stored naively.**

- A relational row per sample (series ID or labels, timestamp, value, index entries) costs around 100 bytes: 6.7M/s × 100 B ≈ 670 MB/s ≈ **58 TB/day**, about 580 billion rows a day, each indexed.
- Raw 16 bytes per sample (8-byte timestamp, 8-byte float): 107 MB/s ≈ **9.2 TB/day**.
- **Compressed** with delta-of-delta timestamps and XOR-encoded values: about 1.4 bytes per sample on typical data: about 9.4 MB/s ≈ **800 GB/day**. 15 days of full resolution ≈ **12 TB**.

**Downsampled tiers.** 5-minute rollups are 20× fewer points than 15-second samples, but each stores several aggregates (min, max, sum, count): roughly 5× smaller per day, about 160 GB/day for a year ≈ 60 TB. 1-hour rollups for 5 years are another 12× smaller. Data that has aged out of the head lives in object storage, where tens of TB are cheap.

**Index.** 100M series × about 200 bytes of labels ≈ 20 GB, plus postings lists, held in memory across the ingesters for recent data.

**Queries.**

- Dashboards: say 5,000 dashboards open at peak, 20 panels each, refreshing every 30 seconds: about **3,300 panel queries a second**, many identical (the same team dashboard on ten screens).
- Alerts: 500,000 rules evaluated every 30–60 seconds: about **10,000 rule evaluations a second**, each touching tens to thousands of series.

## Storage Schema

**Series identity:** `series_id = hash(metric_name + sorted labels)`. Labels are part of identity: changing any label value creates a different series.

**Head (in memory on ingesters, last ~2 hours):**

| Structure | Contents |
|---|---|
| Series map | `series_id → { labels, open chunk, last timestamp }` |
| Inverted index | `label_name=value → sorted postings list of series_ids` (e.g. `service=checkout → [17, 940, 1022, ...]`) |
| Open chunks | per series, compressed samples being appended (about 120 samples per chunk) |
| Write-ahead log | every appended sample, on local disk, replayed after a crash |

**Blocks (immutable, in object storage):**

| File | Contents |
|---|---|
| `meta.json` | tenant, time range (e.g. 2 hours, later compacted to 24 hours), resolution (raw, 5m, 1h), source blocks |
| `index` | symbol table, series with labels and chunk references, postings lists |
| `chunks/` | compressed chunks laid out per series, in time order |

Blocks are partitioned by **time**. Retention deletes whole blocks; nothing is ever updated in place.

**Configuration** (in version control, loaded by the evaluators and alert manager): recording rules, alert rules, routing trees, receivers, inhibition rules.

**Alert state:** current alert instances and their states in the evaluator's memory, also written as a series (`ALERTS{alertname, ...}`) so they survive restarts and can be graphed; silences in the alert manager's replicated store.

**Limits:** per-tenant and per-metric limits (max active series, max samples/s, max series per query) in a configuration store.

## High-Level Design

```mermaid
graph LR
  subgraph Hosts
    APP[Services expose /metrics] --> AG[Host agent<br/>scrapes locally]
    JOB[Short-lived jobs] -->|push| AG
  end
  AG -->|batched push| GW[Ingest gateways<br/>auth, rate limits]
  GW --> K[[Kafka: samples<br/>by series hash]]
  K --> ING[Ingesters<br/>head + WAL, series limits,<br/>3 replicas]
  ING -->|2-hour blocks| OBJ[(Object storage)]
  OBJ --> CMP[Compactor + downsampler<br/>+ retention]
  CMP --> OBJ
  QF[Query frontend<br/>split, cache, limits] --> Q[Queriers]
  Q --> ING
  Q --> SG[Store gateways] --> OBJ
  DASH[Dashboards] --> QF
  RULE[Rule evaluators<br/>recording rules, ticket alerts] --> QF
  AG -->|critical series, direct| LE[Per-cluster local evaluator<br/>paging rules, own small TSDB]
  subgraph ALERTDOMAIN["Alerting failure domain: separate cluster and region"]
    AM[Alert manager cluster<br/>dedupe, group, route]
    META[Meta-monitoring]
  end
  LE -->|paging alerts| AM
  RULE -->|ticket alerts| AM
  AM --> PAGE[External pager, SMS, phone]
  META -.watches.-> ING
  META -.watches.-> LE
  AM -.heartbeat.-> DMS[External dead man's switch]
```

- **Collection:** an agent on each host scrapes the processes on that host (pull, locally), accepts pushes from short-lived jobs, and pushes compressed batches to ingest gateways.
- **Ingestion:** gateways authenticate tenants and enforce sample-rate limits, then write to Kafka partitioned by series hash. Ingesters consume their partitions, enforce active-series limits against their own series maps, append to in-memory heads with a WAL, and every two hours cut immutable blocks to object storage.
- **Background:** the compactor merges small blocks into larger ones, produces downsampled blocks and deletes expired ones.
- **Queries:** the query frontend splits, caches and limits; queriers read recent data from ingesters and older data from blocks via store gateways.
- **Rules, two paths:** paging alerts are evaluated by a **local evaluator in each cluster**, fed directly by the host agents with the few critical series it needs, so they depend on neither Kafka, the ingesters nor the query stack. Recording rules and ticket-level alerts run on the central rule evaluators through the query frontend, where a slow store only delays them.
- **The alert manager cluster** runs in its own failure domain (another cluster and region), receives both paths' alerts, deduplicates, groups, silences and routes them to an external pager.
- **Meta-monitoring** (in the alerting domain) and an **external heartbeat** watch the monitoring system itself, from outside its failure domain.

## API Design

```
// Exposition (what a service serves when scraped)
GET /metrics
  # TYPE http_requests_total counter
  http_requests_total{service="checkout",route="/pay",status="200"} 1840211
  # TYPE http_request_duration_seconds histogram
  http_request_duration_seconds_bucket{service="checkout",route="/pay",le="0.1"} 1702330
  http_request_duration_seconds_bucket{service="checkout",route="/pay",le="+Inf"} 1840211

// Agent -> ingest gateway (batched, compressed)
POST /api/v1/push        headers: X-Tenant: payments
  body: protobuf { series: [ { labels: [...], samples: [ { ts, value }, ... ] } ] }
  200 | 429 { "error": "per_metric_series_limit", "metric": "http_requests_total" }

// Queries
GET /api/v1/query_range?query=sum by (status) (rate(http_requests_total{service="checkout"}[5m]))
                        &start=...&end=...&step=30s
GET /api/v1/series?match[]=http_requests_total{service="checkout"}
GET /api/v1/cardinality/top?tenant=payments&limit=20

// Rules (from version control)
- alert: CheckoutHighErrorBudgetBurn
  expr: (sum(rate(http_requests_total{service="checkout",status=~"5.."}[1h])) / sum(rate(http_requests_total{service="checkout"}[1h]))) > 14.4 * 0.001
        and (sum(rate(http_requests_total{service="checkout",status=~"5.."}[5m])) / sum(rate(http_requests_total{service="checkout"}[5m]))) > 14.4 * 0.001
  for: 2m
  labels: { severity: page, team: payments }
```

- Counters only go up (and reset on restart); queries use `rate()` over a window, which handles resets. Storing totals rather than per-interval deltas means a missed scrape loses resolution, not data.
- Histograms are sets of bucket counters, so they can be **summed across hosts** before computing a percentile.
- A `429` with the offending metric tells the team exactly which metric broke its limit.

## Detailed Design

### Why not a relational table of data points

The obvious schema: `samples(series_id, ts, value)` with an index on `(series_id, ts)`.

- **Write volume:** 6.7 million indexed inserts a second, around the clock, is far beyond a relational primary. Sharding helps, but each shard still maintains B-tree indexes over hundreds of billions of rows that grow forever.
- **Storage:** about 100 bytes per sample, row headers and index entries included, is 58 TB a day. Specialised encoding gets 1.4 bytes.
- **Retention:** deleting old data with `DELETE WHERE ts < ...` deletes billions of rows a day, generating as much write work as the inserts, plus vacuuming. A time-partitioned store drops a whole block in one operation.
- **Queries:** "sum of rates over 2,000 series for 6 hours" reads hundreds of thousands of rows through an index, in row format, when what's needed is a few columns of consecutive values per series.
- **Labels:** finding series by label combination needs its own index structure anyway.

The workload is append-only, time-ordered, rarely updated and queried by time range over many series. A time-series database lays data out for exactly that.

### Collecting metrics: push vs pull

**Pull (scraping).** Each service exposes current values at `/metrics`; the monitoring system discovers targets (from Kubernetes, the service registry or cloud APIs) and scrapes each every 15 seconds.

- **Liveness for free:** if a scrape fails, the system knows the target is down (`up == 0`). With push, silence is ambiguous: is the service down or just quiet?
- **Central control of load:** the scraper decides the interval and can back off; a misbehaving service can't flood the system.
- **Easy debugging:** anyone can open `/metrics` in a browser and see what the service reports.
- **Weaknesses:** short-lived jobs (a 10-second batch job) may finish before they're scraped; targets behind NAT or firewalls can't be reached; a central scraper fleet must reach every target.

**Push.** Services or agents send samples to a collector (StatsD, OpenTelemetry's OTLP).

- Works for short-lived jobs, serverless functions, edge devices and restricted networks.
- Clients can pre-aggregate before sending.
- **Weaknesses:** the collector can't tell "down" from "nothing to report" without heartbeats; a buggy client can flood the collector, so rate limits are needed at the receiving end.

**The hybrid used here.** An agent on each host **pulls** from local processes (cheap, local, liveness detected per process) and accepts **pushes** from short-lived jobs on the host. The agent then **pushes** compressed batches to the central ingest tier. That gives per-target liveness, no central scraper reaching across the network to 100,000 hosts, a natural place for relabelling and limits, and buffering on the host if the central tier is briefly unreachable. Agent liveness itself is monitored: if an agent stops sending, an alert says so.

### Time-series storage

**Ingestion and sharding.** Each series is owned by ingesters chosen by `hash(series_id)`. With 100M series, three replicas and, say, 100 ingesters, each holds about 3 million series in its head (100M × 3 / 100), around 5 GB of open chunks plus the index. Samples flow through Kafka partitioned by series hash (or are written directly to three ingester replicas with a quorum), so each series' samples arrive in order at its owners. Three replicas mean an ingester can fail without losing recent data or availability.

**Out-of-order samples.** Chunks are append-only and the encoding assumes increasing timestamps, so an ingester accepts a sample only if it's newer than the series' last one. Ordering per series is preserved by the series-hash partitioning, so out-of-order samples mostly come from a host agent replaying its buffer after an outage, or from clock problems on a host. They're rejected and counted per tenant. Some TSDBs (recent Prometheus versions among them) can instead accept samples within a bounded out-of-order window, at the cost of extra memory and merging work at query and compaction time.

**The head.** The last ~2 hours of each series live in memory as compressed chunks, plus a WAL on local disk so a restarted ingester replays rather than loses them. Recent data is most of what dashboards and alerts read, so it's served from memory.

**Compression.** Consecutive samples in a series are very regular: timestamps arrive at nearly fixed intervals, and values change slowly or not at all. Gorilla-style encoding (from Facebook's in-memory TSDB) exploits both:

- **Timestamps: delta-of-delta.** Store the first timestamp, then the first delta, then for each sample the change in delta. With a steady 15-second interval, the delta of delta is 0, stored in **1 bit**. Jitter of a few milliseconds fits in a few bits.
- **Values: XOR with the previous value.** Identical consecutive values XOR to 0, stored in **1 bit**. Slowly changing floats share their sign, exponent and leading mantissa bits, so the XOR has many leading and trailing zeros, and only the meaningful middle bits are stored.

```typescript
// Simplified chunk encoder: delta-of-delta timestamps and XOR values, written to a bit stream.
export class ChunkEncoder {
  private readonly bits = new BitWriter();
  private n = 0;
  private prevTs = 0; private prevDelta = 0;
  private prevValueBits = 0n; private prevLeading = -1; private prevTrailing = 0;

  append(ts: number, value: number): void {
    const vBits = float64ToBits(value);
    if (this.n === 0) {
      this.bits.write(BigInt(ts), 64); this.bits.write(vBits, 64);
    } else {
      const delta = ts - this.prevTs;
      const dod = this.n === 1 ? delta : delta - this.prevDelta;
      if (dod === 0) this.bits.write(0n, 1);                                   // the common case: 1 bit
      else if (dod >= -63 && dod <= 64) { this.bits.write(0b10n, 2); this.bits.writeSigned(dod, 7); }
      else if (dod >= -255 && dod <= 256) { this.bits.write(0b110n, 3); this.bits.writeSigned(dod, 9); }
      else { this.bits.write(0b1111n, 4); this.bits.writeSigned(dod, 32); }
      this.prevDelta = delta;

      const xor = vBits ^ this.prevValueBits;
      if (xor === 0n) this.bits.write(0n, 1);                                   // unchanged value: 1 bit
      else {
        const leading = Math.min(clz64(xor), 31);       // 5-bit field: cap at 31 (a few extra bits stored)
        const trailing = ctz64(xor);
        if (this.prevLeading >= 0 && leading >= this.prevLeading && trailing >= this.prevTrailing) {
          this.bits.write(0b10n, 2);                                            // reuse previous window
          this.bits.write(xor >> BigInt(this.prevTrailing), 64 - this.prevLeading - this.prevTrailing);
        } else {
          const significant = 64 - leading - trailing;                          // 1..64
          this.bits.write(0b11n, 2);
          this.bits.write(BigInt(leading), 5);
          this.bits.write(BigInt(significant === 64 ? 0 : significant), 6);     // 6-bit field: 64 is written as 0
          this.bits.write(xor >> BigInt(trailing), significant);
          this.prevLeading = leading; this.prevTrailing = trailing;
        }
      }
    }
    this.prevTs = ts; this.prevValueBits = vBits; this.n++;
  }
}
```

On real monitoring data, this averages about 1.4 bytes per sample, roughly a tenth of the raw 16. Decoding is sequential within a chunk, which suits time-range scans.

**Blocks and the index.** Every two hours, each ingester writes its head's completed data as an immutable block to object storage: chunks laid out per series, plus an index with the **inverted index** from each `label=value` to the sorted list of series IDs that have it. A query for `{service="checkout", status="500"}` intersects two postings lists to find matching series, then reads only their chunks for the requested time range.

**Compaction.** Small 2-hour blocks are merged into 24-hour (and larger) blocks, deduplicating the three replicas' copies and making the index more efficient for long queries.

**Downsampling.** For long ranges, raw 15-second data is wasteful: a year-long panel 1,000 pixels wide needs about one point every 9 hours. The compactor produces 5-minute and 1-hour blocks. Each downsampled point keeps **min, max, sum and count** (and, for counters, values that preserve resets), not just an average:

- `avg` = sum / count, still correct when further aggregated.
- `max` and `min` survive, so a 2-second spike to 100% CPU is still visible as a max a year later, where averaging would have hidden it.
- Percentiles can't be recomputed from averages; histograms (buckets are counters) downsample correctly, so percentiles stay available.

The query layer picks the resolution from the query's range and step automatically.

**Retention.** Blocks are time-partitioned, so deleting data older than 15 days at raw resolution means deleting the blocks whose time range ended more than 15 days ago: a metadata operation, not billions of row deletes.

### Queries and alert evaluation

**Executing a query.** For `sum by (status) (rate(http_requests_total{service="checkout"}[5m]))` over 6 hours at 30-second steps:

1. Resolve label matchers through the inverted index to series IDs (ingesters for the last 2 hours, store gateways for older blocks).
2. Fetch and decode the chunks for those series in the range (plus 5 minutes before the start for the window).
3. Compute `rate` per series at each step: the per-second increase over the trailing 5 minutes, handling counter resets.
4. Sum across series grouped by `status`.

**The query frontend** protects the queriers:

- **Splitting:** a 7-day query becomes seven 1-day queries run in parallel.
- **Result caching:** results for step-aligned past time ranges are cached. A dashboard refreshed every 30 seconds only computes the newest slice; the rest comes from cache. Ten people viewing the same dashboard share results.
- **Limits:** max series per query, max samples per query, query timeouts and per-tenant concurrency limits, so one heavy query can't starve everyone.
- **Resolution selection:** long ranges read downsampled blocks.

**Recording rules** precompute expensive expressions on a schedule and store the result as a new series. A team dashboard showing error rate per service across 3,000 pods doesn't need to sum 3,000 series every refresh: a recording rule computes `service:http_errors:rate5m` every 30 seconds, and the dashboard and alerts read one series per service. This is materialised aggregation as a stream (8.10).

**Alert evaluation.**

- Rule evaluators run each alert rule's query every 30–60 seconds. Each result series is an alert **instance** (for example, one per service).
- **`for` duration:** an instance must be true continuously for, say, 5 minutes before it moves from `pending` to `firing`. That avoids paging on a single noisy evaluation.
- **Resolved:** when the condition stops being true, the instance resolves, and a "resolved" notification is sent.
- **SLO burn-rate alerts** (3.7): instead of "error rate > 1%", alert when the error budget is being consumed too fast, checking a long and a short window together (1 hour and 5 minutes at 14.4× the allowed rate for paging; 6 hours and 30 minutes at 6× for tickets). This pages on real, sustained budget loss and resets quickly when the problem ends.
- **Absent data:** "no data" is not "fine". If a service stops reporting, an error-rate alert computed from its metrics silently goes quiet. Rules like `absent(up{service="checkout"})` or `up == 0` turn missing data into an alert.

**The alert manager** turns alert instances into useful notifications:

- **Deduplication:** two evaluator replicas (for availability) send the same alerts; the alert manager cluster deduplicates them, coordinating between its own replicas so only one sends each notification.
- **Grouping:** 400 pods failing the same check become one notification ("checkout: 400 instances, HighErrorRate"), not 400 pages.
- **Inhibition:** if the whole datacentre is unreachable, suppress the thousands of alerts it causes downstream.
- **Silences** for planned maintenance; **routing** by labels (`team`, `severity`) to the right pager rotation or chat channel; **repeat intervals** so unresolved alerts re-notify at a sensible pace.

### Controlling cardinality

**Why it matters.** Every distinct label combination is a separate series, with its own index entries, an open chunk in memory (around 1–2 KB in the head) and its own data in every query that matches it. The number of series for a metric is the product of the number of values of each label:

- `http_requests_total` with `service` (500 values) × `route` (20) × `status` (10) = 100,000 series: fine.
- Add `user_id` (10 million users): up to **1 trillion** possible series. In practice, millions of new series appear within hours, ingesters run out of memory, the index bloats and every query on that metric slows to a crawl.

Unbounded labels are the usual culprits: user IDs, request IDs, session IDs, full URLs with IDs in them, email addresses, error messages, timestamps, and container or pod names that change with every deploy (**churn**: series that exist for an hour and then are replaced by new ones).

**Controls, from prevention to enforcement:**

- **Guidelines and review:** labels must have a small, bounded set of values. Use route templates (`/users/:id`), not raw paths.
- **Relabelling at the agent:** drop or rewrite known-bad labels before they leave the host.
- **Limits at ingestion:** per tenant, per metric, the maximum number of active series. New series beyond the limit are rejected (existing ones continue), with a clear error naming the metric. One team's mistake hits only that team's new series. The check runs **in the ingester that owns the series**, against the series map it already holds in memory: no remote lookup per sample, and the count and the insert happen in one place. Each ingester enforces its share of the limit (the tenant limit × replication factor ÷ number of ingesters), which is accurate because series are spread evenly by hash. The gateways only enforce cheap per-tenant sample-rate limits.
- **Visibility:** a cardinality explorer showing the top metrics and labels by series count and growth, and alerts on sudden growth.
- **The right tool for high-cardinality detail:** per-user or per-request information belongs in logs and traces. **Exemplars** attach a trace ID to a histogram bucket sample, linking a latency spike to an example request without making request IDs a label.

```typescript
// Ingester: enforce per-tenant, per-metric active-series limits for the series this ingester owns.
// Everything is in local memory and single-threaded per tenant shard, so count-then-add can't race.
export function admit(head: TenantHead, series: IncomingSeries[], shards: { ingesters: number; replication: number }): AdmitResult {
  const local = (n: number) => Math.ceil((n * shards.replication) / shards.ingesters);   // this ingester's share
  const perMetric = local(head.limits.perMetric);       // e.g. 200,000 for the whole tenant
  const total = local(head.limits.total);               // e.g. 5,000,000 for the whole tenant
  const accepted: IncomingSeries[] = [];
  const rejected = new Set<string>();

  for (const s of series) {
    if (head.series.has(s.id)) { accepted.push(s); continue; }              // existing series always OK
    if ((head.seriesPerMetric.get(s.metric) ?? 0) >= perMetric || head.series.size >= total) {
      rejected.add(s.metric);
      metrics.inc("ingest_series_rejected_total", { tenant: head.tenant, metric: s.metric });
      continue;
    }
    head.createSeries(s);                                // updates series map and per-metric count together
    accepted.push(s);
  }
  return { accepted, rejectedMetrics: [...rejected] };   // reported back so the 429 names the metric
}
```

### An alerting system that survives outages

Monitoring is needed most when things are failing. If it shares those things, it fails with them.

Ways monitoring commonly shares fate with what it watches:

- It runs in the **same Kubernetes cluster, region or cloud account** as the services.
- Alerts depend on the **same Kafka, DNS, network, identity provider or storage** as production.
- The alert path goes through the **whole query stack**, so a slow object store delays every alert.
- Notifications go through the company's own **email or chat**, which is also down.

**Design for independence:**

- **A separate failure domain for alerting:** rule evaluators and the alert manager run on dedicated infrastructure (another cluster, ideally another region or provider), with minimal dependencies: no shared Kafka, static configuration, local credentials.
- **Short alert path:** paging rules run on per-cluster local evaluators (a small Prometheus in each cluster, fed directly by the host agents) that send straight to the alert manager, as in the diagram. Only recording rules and ticket-level alerts go through Kafka, the ingesters and the query frontend. A failure anywhere in that central stack then delays dashboards and tickets, not pages.
- **Meta-monitoring:** a separate, small monitoring stack in another region watches the main one: ingestion lag, rule evaluation failures, alert manager health, notification delivery rates.
- **Dead man's switch:** an always-firing "Watchdog" alert is sent every minute to an external service (a third-party paging provider's heartbeat feature). If the heartbeats stop, the external service pages on-call: "your alerting is down". This catches failures nobody thought of, because it checks the whole path end to end.
- **External probes:** synthetic checks from outside the company's network (another provider) hit public endpoints, so "the whole site is down" is detected even if all internal monitoring is down.
- **External paging provider,** with phone and SMS, not only chat in the company's own workspace.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Ingest volume | 6.7M samples a second | Agents batch and compress; series-hash sharding; Kafka buffer; in-memory heads with WAL |
| Storage cost | Tens of TB a day naively | Gorilla compression (~1.4 B/sample), downsampling, block retention in object storage |
| Cardinality explosion | Ingester memory exhaustion, slow queries | Label guidelines, relabelling, per-tenant/per-metric series limits, cardinality explorer |
| Heavy queries | Queriers overloaded | Query frontend splitting, result caching, limits, recording rules |
| Ingester failure | Loss of recent data | Three replicas, WAL replay |
| Long-range queries | Slow dashboards | Downsampled blocks with min/max/sum/count; automatic resolution selection |
| Alert noise | Pager fatigue | `for` durations, burn-rate alerts, grouping, inhibition |
| Monitoring down with production | Silent outages | Separate failure domain, short alert path, meta-monitoring, dead man's switch, external probes |

## Distinctive Component

**A time-series store shaped by the workload, and an alert path outside the blast radius.** Samples are appended to compressed per-series chunks in memory, using about 1.4 bytes each thanks to delta-of-delta timestamps and XOR-encoded values. They're cut into immutable, time-partitioned blocks with an inverted label index, downsampled with min, max, sum and count, and retired a whole block at a time. Series limits at ingestion keep one bad label from taking the platform down. Alerts are evaluated close to recent data, in a separate failure domain, and a heartbeat to an external service proves every minute that the whole alerting path still works.

## With More Time

- **Native (exponential) histograms** for accurate percentiles with fewer series.
- **Exemplars and trace linking** from metric spikes to example traces.
- **Anomaly detection** and forecasting for capacity alerts.
- **Global query federation** across regions with per-region storage.
- **Cost attribution** per team by series count and query load.
- **Long-term analytics** export to a warehouse.

## Trade-offs

- **Pull vs push:** liveness detection and central control vs support for short-lived jobs and restricted networks; a host agent gets most of both.
- **Scrape interval:** 15 seconds gives detail and faster alerts; 60 seconds cuts cost by 4× and slows detection.
- **Retention and resolution:** full resolution longer helps investigations; downsampling saves cost and loses detail (keeping max and min limits the loss).
- **Strict series limits:** protect the platform but can drop a team's new metrics during an incident; limits need visibility and fast, self-service increases.
- **Recording rules:** cheap, fast dashboards and alerts at the cost of more stored series and rule maintenance.
- **Independent alerting infrastructure:** extra cost and operational work, in exchange for alerts during the outages that matter most.

## Gotchas

- **One relational row per data point.** It's about 100 bytes a sample, 58 TB a day, billions of indexed inserts, and retention by mass deletes. Use a time-series store with compressed chunks, time-partitioned blocks and an inverted label index.
- **Unbounded label cardinality.** A user ID or request ID label creates millions of series, exhausting ingester memory and slowing every query. Keep label values bounded, relabel at the agent, enforce per-metric series limits, and put high-cardinality detail in logs and traces.
- **An alerting system that goes down with the system it watches.** Shared clusters, regions, Kafka, DNS or chat take alerting down during the outage. Run alerting in a separate failure domain with a short path to recent data, meta-monitoring, a dead man's switch and external probes.
- **Averaging percentiles** across hosts or when downsampling. Sum histogram buckets instead.
- **Downsampling to averages only,** hiding spikes.
- **Treating missing data as healthy.**
- **Alerting on every evaluation** without `for` durations, grouping or burn rates, causing pager fatigue.

## Interview Questions

**Q (High): Why not store each sample as a row in a relational database?**

Answer: At 6.7 million samples a second, that's billions of indexed inserts a day, around 100 bytes per sample (58 TB a day), retention by deleting billions of rows, and range queries that pull rows through indexes. Metrics are append-only and time-ordered, so a time-series store compresses each series' consecutive samples into chunks at about 1.4 bytes each, keeps recent data in memory with a WAL, writes immutable time-partitioned blocks with an inverted label index, and drops whole blocks for retention.

The trap: One relational row per data point.

**Q (High): A developer adds a `user_id` label to a request counter. What happens, and how do you prevent it?**

Answer: Each user becomes a new series per existing label combination: millions of series within hours. Each needs index entries and an in-memory chunk, so ingesters run out of memory, and every query on the metric has to touch millions of series. Prevent it in layers: label guidelines and review, relabelling at the agent to drop known-bad labels, per-tenant and per-metric active-series limits at ingestion that reject new series with a clear error, and a cardinality explorer with growth alerts. Per-user detail goes to logs or traces, linked by exemplars.

The trap: Unbounded label cardinality, with no limits to contain it.

**Q (High): Your whole primary region goes down. How do on-call engineers find out?**

Answer: Not from monitoring that ran in that region. Alert evaluation and the alert manager run in a separate failure domain with minimal shared dependencies, and per-cluster collectors forward critical alerts directly. A meta-monitoring stack in another region watches the main one. An always-firing heartbeat alert goes to an external paging provider every minute; when it stops, the provider pages. External synthetic probes from another provider see the public endpoints fail. Notifications go through an external pager, not only internal chat.

The trap: An alerting system that goes down with the system it watches.

**Q (High): Push or pull for collecting metrics?**

Answer: Pull gives liveness for free (a failed scrape means the target is down), central control of load, and easy debugging; it struggles with short-lived jobs and unreachable targets. Push handles those but can't tell silence from death without heartbeats, and needs rate limits at the receiver. I'd run an agent per host that pulls from local processes and accepts pushes from short-lived jobs, then pushes compressed batches centrally, combining per-target liveness with no central scraper reaching every host. The agents' own liveness is monitored.

The trap: Choosing push without a way to detect that a service stopped reporting.

**Q (High): How do you store a sample in about 1.4 bytes?**

Answer: By exploiting regularity within a series. Timestamps use delta-of-delta encoding: with a steady 15-second interval, the change in delta is 0, written as 1 bit. Values are XORed with the previous value: an unchanged value is 1 bit, and a slowly changing float shares leading and trailing bits with its predecessor, so only the middle bits are stored. Samples are grouped per series into chunks of about 120, decoded sequentially, which suits time-range scans.

The trap: Assuming general-purpose compression of rows achieves the same; the gains come from per-series, time-ordered layout.

**Q (Medium): A dashboard shows a year of CPU usage. How is that fast, and what can go wrong?**

Answer: The compactor produces 5-minute and 1-hour downsampled blocks, and the query layer picks the coarsest resolution that fits the step, so a year is a few thousand points per series. The risk is losing information: each downsampled point keeps min, max, sum and count, so averages stay correct and spikes stay visible as maxima. Percentiles come from histogram buckets, which downsample as counters.

The trap: Downsampling to averages only, so a year later the outage spike is invisible, or averaging percentiles.

**Q (Medium): How do you avoid paging people for noise?**

Answer: Require conditions to hold for a duration (`for: 5m`) before firing; alert on symptoms users feel, ideally SLO burn rates with a long and a short window, rather than every cause; group related alerts (400 pods become one notification); inhibit downstream alerts when an upstream failure explains them; route by team and severity, with tickets for slow burns and pages for fast ones; and review noisy alerts regularly.

The trap: Static thresholds evaluated once, paging per instance, with no grouping or burn rates.

**Q (Medium): A service crashes and stops reporting metrics. Its error-rate alert goes quiet. Why, and how do you fix it?**

Answer: The alert's query returns no data for that service, and no data means no alert instance, so it looks healthy. Treat missing data as a signal: alert on `up == 0` for scraped targets, use `absent()` for critical series, and monitor agent heartbeats. Pull-based collection helps here, because a failed scrape is itself recorded.

The trap: Treating missing data as healthy.

**Q (Medium): How do you scale ingestion to 6.7 million samples a second?**

Answer: Agents batch and compress samples. Gateways authenticate and apply limits, then write to Kafka partitioned by series hash, or directly to three ingester replicas chosen by hashing the series ID. Each ingester owns about a million series in its in-memory head with a WAL and cuts 2-hour blocks to object storage. Adding ingesters reshards series by the hash ring. Three replicas tolerate an ingester failure; the compactor deduplicates replicas' blocks.

The trap: Sharding by metric name, so one huge metric lands on one ingester.

**Q (Medium): How do you compute the p99 latency across 500 hosts?**

Answer: Each host exports a latency histogram: bucket counters. Sum the per-second rate of each bucket across hosts, then compute the 99th percentile from the combined buckets. Averaging each host's p99 is mathematically meaningless: a host with few requests counts as much as one with many, and percentiles don't average. Accuracy depends on bucket boundaries, which exponential histograms make finer at low cost.

The trap: Averaging per-host percentiles.

**Q (Low): How is old data deleted?**

Answer: Blocks are partitioned by time, so retention deletes whole blocks whose time range is older than the policy for their resolution: raw after 15 days, 5-minute after a year, 1-hour after 5 years. It's a metadata operation on object storage, with no row-level deletes and no extra write load.

The trap: `DELETE WHERE ts < ...` over billions of rows, competing with ingestion.

## Mid vs Senior vs Staff

- **Mid-level:** a time-series database instead of SQL; scraping or pushing metrics; dashboards and threshold alerts; knows cardinality is a concern.
- **Senior:** estimates series and samples and sizes compressed storage; explains Gorilla compression, the head and WAL, blocks, the inverted index, downsampling with min/max/sum/count and block retention; designs the query frontend and recording rules; sets series limits at ingestion; designs alerts with durations, grouping, burn rates and absent-data checks.
- **Staff:** puts alerting in a separate failure domain with meta-monitoring and a dead man's switch; treats cardinality as a multi-tenant isolation problem with self-service visibility; balances cost, resolution and retention; connects metrics with logs and traces through exemplars.

## Self-Assessment

- [ ] Estimate series, samples per second and storage with and without compression.
- [ ] Explain delta-of-delta and XOR encoding.
- [ ] Compare push and pull, and design the host-agent hybrid.
- [ ] Design blocks, the inverted index, downsampling and retention.
- [ ] Explain why cardinality explodes and enforce limits at ingestion.
- [ ] Design alerting that keeps working during a regional outage.

## Links

- **Reuses:** [3.7 SLIs, SLOs and SLAs](../phase-03-non-functional/07-slis-slos-slas.md), [5.9 Distributed monitoring](../phase-05-building-blocks/09-distributed-monitoring.md), [6.2 NoSQL families](../phase-06-databases/02-nosql-families.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md)
- **Next:** [11.27 Online auction](27-online-auction.md)
