# 11.32 Data Infrastructure

## Quick Reference

| | |
|---|---|
| Core problem | Get data out of hundreds of production databases, event streams and SaaS tools into one place where analysts, finance, data scientists and real-time dashboards can trust it, without slowing production and without upstream changes silently breaking everything downstream |
| Ingestion | **CDC** from database logs into Kafka (8.9), product events through a collector with a **schema registry**, SaaS APIs through incremental connectors. Never analytical queries on production primaries |
| Storage | A **lakehouse:** object storage with an open table format (Iceberg or Delta) for ACID commits, schema evolution and time travel, queried by warehouse engines. PII encrypted per subject at ingestion. Layers: **raw** (as received, immutable), **clean** (deduplicated, typed, conformed), **marts** (star schemas and metrics) |
| Pipelines | **Batch** (SQL models, idempotent partition overwrites, backfills) for authoritative numbers; **streaming** (Flink) for fresh metrics into a real-time OLAP store. Shared metric definitions, and **daily reconciliation** of streaming against batch |
| Quality and schema | **Data contracts** and compatibility checks in producers' CI; schema drift detected at ingestion and quarantined, never silently passed through; **write-audit-publish** with blocking checks on freshness, volume, nulls, uniqueness and business rules |
| Orchestration | Data-aware DAGs (run when the input partition is complete, not "at 3 a.m."), retries, lateness alerts, partition backfills, lineage for impact analysis, an owner for every dataset |
| Biggest traps | Schema changes that silently break downstream jobs; real-time and batch numbers that never get reconciled; analytics run against production databases |

## What's Being Tested

Data infrastructure questions test whether you can design for trust, not just throughput:

- **Separation of OLTP and OLAP** (6.10): production databases serve users; analytics happens elsewhere, fed by CDC (8.9).
- **Pipeline fundamentals** (8.10): batch vs streaming, event time, idempotency, backfills.
- **Schema evolution** (2.6): what happens when the producing team changes a column, and how the platform notices.
- **Data quality as a system:** checks that block bad data instead of discovering it in a board meeting.
- **Consistency across paths:** the same metric computed in streaming and batch, and the process that keeps them aligned.
- **Operational design:** orchestration, lineage, ownership, governance (PII, deletion), cost.

## Try It First

Attempt this in 45 minutes before reading on: design the data platform for a company with 300 microservices, each with its own Postgres or MySQL database, plus a product event stream of 5 billion events a day and a few SaaS tools (payments, CRM). Analysts need SQL over all of it, finance needs exact monthly revenue, product needs dashboards that update within a minute, and data scientists need training data. Production performance must not suffer.

## Requirements

### Functional

- Ingest changes from all service databases, product events and SaaS systems.
- Store raw history and cleaned, joined, modelled datasets queryable with SQL.
- Batch pipelines for daily and hourly models; streaming pipelines for real-time metrics.
- Dashboards (BI), ad hoc SQL, notebooks, ML training datasets and feature pipelines.
- Data quality checks, schema change handling, lineage and a catalog with owners.
- Access control with PII protection; deletion of personal data on request.

### Non-functional

- 300 source databases (about 50 TB in total), up to 50,000 row changes/s across them.
- 5 billion product events/day (200,000/s at peak).
- Batch models ready by 07:00 local time for the previous day; real-time metrics within 1 minute.
- Zero measurable load on production primaries from analytics.
- Finance numbers exact and reproducible; any number traceable to its sources.

### Out of scope

- The BI tool's design and ML model training infrastructure.
- Operational databases' own backups.
- Data products sold externally.

## Estimation

**Database changes.**

- 50,000 row changes/s at peak, about 500 bytes each as change events: 25 MB/s at peak. A full day at the peak rate would be 2.2 TB; at an average of about 20,000 changes/s it's about **1 TB/day** of CDC events before compression.
- Initial snapshots of 50 TB of tables, read once (from replicas, throttled) when a source is onboarded.

**Product events.**

- 5B/day × about 1 KB ≈ **5 TB/day** raw JSON; about 1 TB/day in compressed columnar Parquet.
- Two years of raw events ≈ **700 TB** compressed, plus derived layers: roughly **1–2 PB** in the lake. On object storage that's affordable; on a warehouse's managed storage or local disks, much less so.

**Pipelines and queries.**

- About 5,000 batch models (SQL transformations) running daily or hourly; 50 streaming jobs.
- 2,000 users running about 100,000 queries a day, plus dashboards refreshing on schedules.

**Why not query production.** One analyst's `SELECT ... FROM orders JOIN order_items ... GROUP BY month` over 500 million rows can scan for minutes, fill the database's buffer cache with cold pages (evicting the hot working set that user requests depend on), compete for CPU and I/O, and on a replica, increase replication lag. And it can't join to the users table, which lives in another service's database.

## Storage Schema

**Lake layout** (object storage, Iceberg tables, registered in a catalog):

| Layer | Example tables | Contents | Rules |
|---|---|---|---|
| Raw (bronze) | `raw.orders_cdc`, `raw.events_web`, `raw.stripe_charges` | As received: CDC change events (op, before, after, source LSN), events with original payloads; PII fields already encrypted with the subject's key | Append-only, immutable, partitioned by ingest date; kept for replay |
| Clean (silver) | `clean.orders`, `clean.users`, `clean.events` | Deduplicated, typed, UTC timestamps, conformed IDs, current-state tables merged from CDC, PII still encrypted, joined by a pseudonymous subject token | Rebuilt from raw if logic changes |
| Marts (gold) | `marts.fact_orders`, `marts.dim_customer`, `marts.daily_revenue`, `marts.active_users` | Star schemas per domain, slowly changing dimensions (type 2 for history), metric tables | Published only after quality checks pass |

**Real-time OLAP store** (Pinot, Druid or ClickHouse): minute-level metrics from streaming jobs, with short retention.

**Metadata and control:**

| Store | Contents |
|---|---|
| Schema registry | Versioned event and CDC schemas with compatibility modes (backward, forward, full) |
| Data contracts | Per contracted table or event: owner, schema, semantics, freshness SLA, allowed changes |
| Catalog | Tables, columns, owners, descriptions, tags (PII, finance), retention |
| Lineage graph | Column- and table-level edges from sources through jobs to dashboards |
| Orchestrator DB | DAGs, runs, partitions, retries, SLAs |
| Quality results | `(dataset, partition, check)` → value, threshold, status, run ID |
| Subject key vault | One encryption key per data subject, plus the subject ↔ pseudonymous token mapping; deleting a subject's entry crypto-shreds their PII everywhere |

## High-Level Design

```mermaid
graph LR
  subgraph Sources
    DBS[(300 service DBs)]
    APPS[Apps and web SDKs]
    SAAS[SaaS APIs]
  end
  DBS -->|WAL / binlog| CDC[CDC connectors]
  CDC --> K[[Kafka<br/>topic per table]]
  APPS --> COL[Event collector<br/>validate vs schema registry]
  COL --> K
  SAAS --> CON[Incremental connectors]
  K --> RAW[(Raw layer<br/>Iceberg on object storage)]
  CON --> RAW
  RAW --> CLEAN[Batch: clean + merge CDC]
  CLEAN --> SILVER[(Clean layer)]
  SILVER --> MODELS[Batch SQL models<br/>write-audit-publish]
  MODELS --> GOLD[(Marts)]
  K --> FL[Streaming: Flink]
  FL --> RT[(Real-time OLAP)]
  FL --> RAW
  GOLD --> REC[Reconciliation]
  RT --> REC
  GOLD --> WH[Warehouse engines<br/>isolated compute]
  WH --> BI[BI, SQL, notebooks]
  RT --> DASH[Real-time dashboards]
  ORCH[Orchestrator<br/>data-aware DAGs] -.-> CLEAN
  ORCH -.-> MODELS
  REG[Schema registry + contracts] -.-> COL
  REG -.-> CDC
```

- **Ingestion** reads database logs (not tables), validates events against registered schemas, and pulls SaaS data incrementally. Everything lands in the raw layer, unchanged.
- **Batch** pipelines build the clean layer from raw (merging CDC changes into current-state tables) and the marts from the clean layer, publishing only after checks pass.
- **Streaming** jobs compute fresh metrics from Kafka into a real-time OLAP store.
- **Reconciliation** compares streaming and batch results for closed periods.
- **Consumers** query through warehouse engines with separate compute for BI, pipelines and ad hoc work.

## API Design

The platform's interfaces are contracts and configuration more than HTTP endpoints:

```yaml
# Data contract, owned by the orders team, checked in their CI and at ingestion
dataset: orders.orders            # source table published through CDC
owner: team-orders
schema:
  order_id:     { type: string, required: true, unique: true }
  customer_id:  { type: string, required: true }
  total_minor:  { type: int64, required: true, min: 0 }
  currency:     { type: string, required: true, pattern: "^[A-Z]{3}$" }
  status:       { type: enum, values: [pending, paid, shipped, cancelled, refunded] }
  created_at:   { type: timestamp, timezone: UTC }
compatibility: full               # old consumers read new data (forward) and new consumers read old data (backward):
                                  # adding optional columns with defaults is OK; renames, drops of required columns and type changes are breaking
freshness_sla: 15m
breaking_change_process: "new version alongside old for 30 days; consumers migrated via lineage"
```

```
// Event ingestion
POST /v1/events   { "schema": "web.page_view/3", "events": [ { ... } ] }
  200 | 400 { "error": "schema_violation", "field": "duration_ms" }   (invalid events go to a dead-letter topic)

// Orchestrator
POST /v1/backfills { "dataset": "marts.fact_orders", "partitions": "2025-12-01..2026-11-30", "reason": "..." }
GET  /v1/datasets/marts.daily_revenue/partitions/2026-12-21   -> { status, checks, upstream, published_at }
GET  /v1/lineage?column=marts.daily_revenue.revenue_minor&direction=upstream
```

## Detailed Design

### Ingesting from databases and event streams

**Databases: CDC, not dumps or queries.** Change data capture (8.9) reads each database's replication log (Postgres WAL via logical decoding, MySQL binlog), using a tool like Debezium:

1. On onboarding, take a consistent **initial snapshot** of each table, read from a replica with throttling, and note the log position it corresponds to.
2. From that position, stream every insert, update and delete as an event to Kafka, one topic per table, keyed by primary key so changes to a row stay in order (5.12).
3. A sink writes the change events to the raw layer, append-only.
4. A batch job (every 15 minutes, or hourly) **merges** the changes into current-state tables in the clean layer (`MERGE INTO clean.orders USING latest changes per key`), applying deletes.

Compared with nightly `SELECT *` dumps, CDC:

- puts almost no load on the primary (it reads the log the database writes anyway);
- captures **deletes** and intermediate states that a snapshot would miss;
- gives fresh data (minutes, not a day);
- keeps the full change history in the raw layer, so "what did this order look like last Tuesday?" is answerable.

Costs: one more pipeline to run per database, replication slots to monitor (a stalled consumer makes the Postgres WAL grow until the disk fills), and schema changes in the source arriving as changes in the CDC stream, which is exactly why contracts matter.

**Domain events** that services publish deliberately (`OrderPlaced`) come through the outbox (8.9). They're often better inputs than raw tables because they carry business meaning and are designed as interfaces, whereas table schemas are implementation details.

**Product events** from apps and websites go to a collector that authenticates the source, validates each event against its registered schema (2.6), enriches it (server receive time, geo from IP) and writes to Kafka. Invalid events go to a dead-letter topic with the reason, monitored, rather than being dropped silently or polluting tables.

**SaaS sources** (payments provider, CRM) are pulled through their APIs incrementally, by `updated_at` cursors or change endpoints, respecting rate limits, into the raw layer.

### Lake and warehouse layers

**Why a lakehouse.** Object storage holds petabytes cheaply and durably, and every engine can read open formats (Parquet). An **open table format** (Iceberg, Delta Lake, Hudi) adds what plain files lack:

- **ACID commits:** a job's output appears atomically as a new table snapshot; readers never see half-written data.
- **Schema evolution:** add, rename or widen columns without rewriting files, tracked by column ID rather than name.
- **Time travel:** query a table as of a previous snapshot, for reproducing a report or debugging.
- **Row-level updates and deletes:** needed for merging CDC and for personal-data deletion.

Warehouse engines (Snowflake, BigQuery, or Trino and Spark over Iceberg) provide SQL, with **separate compute pools** for BI dashboards, pipelines and ad hoc queries, so one heavy query doesn't slow the CEO's dashboard (6.10).

**Why layers.**

- **Raw** is the insurance policy: exactly what arrived, never modified. If cleaning logic had a bug, fix it and rebuild from raw. It's also the audit trail.
- **Clean** is where data becomes usable: duplicates removed, types enforced, timestamps in UTC, IDs conformed across sources (the same customer in orders, CRM and payments), CDC merged into current-state tables. PII stays encrypted, and rows are linked by a pseudonymous subject token. Most teams build on clean tables, not raw ones.
- **Marts** are shaped for questions: star schemas with fact tables (orders, payments, sessions) and dimension tables (customer, product, date), with **slowly changing dimensions** (type 2: a new row with validity dates whenever a customer's attributes change) so history reports use the attributes in effect at the time. Metric tables (daily revenue, weekly active users) are computed here with one definition each.

Each layer is rebuildable from the one below, and each table has an owner.

### Batch and streaming pipelines

**Batch** (8.10) produces the authoritative numbers:

- Transformations are SQL models (dbt-style), each reading upstream tables and writing one table, with dependencies forming a DAG.
- **Idempotent by partition:** a model for date D **overwrites** partition D completely. Rerunning it, after a failure or a fix, produces the same result without duplicates. Appending would double-count on every rerun.
- **Incremental:** daily models process only new partitions; full rebuilds are reserved for logic changes.
- **Backfills** after fixing a bug rerun the affected models for the affected partitions, in dependency order, through the orchestrator.
- Events are assigned to partitions by **event time**, with a lateness window: a day's partition is built after its data has had time to arrive (say 2 hours after midnight), and late data beyond that triggers a re-run of the affected partition.

**Streaming** serves what can't wait for batch: live product dashboards, operational metrics (orders per minute during a launch), fraud signals, real-time features:

- Flink jobs read Kafka, window by event time with watermarks, and write aggregates to a real-time OLAP store with upserts keyed by (metric, dimensions, minute), so replays don't double-count.
- The same streams also land in the raw layer, so batch processes the same events.

### Reconciling real-time and batch numbers

When a metric is computed twice, by a streaming job for freshness and by batch for correctness, the two will disagree. If nobody checks, people find out in a meeting when the live dashboard says 10,230 orders yesterday and the finance report says 10,180, and trust in both is lost.

**Why they differ:**

- **Different definitions:** the streaming job counts `OrderPlaced` events; the batch model counts orders with `status != 'cancelled'` from CDC. Same name, different metric.
- **Late and duplicate events:** the stream's watermark dropped late events; the batch's dedup is exact over the full day.
- **Bugs** in either.

**Keeping them aligned:**

- **One definition per metric,** in a semantic layer or shared code, used by both paths where possible. Where the two can't share code, the definitions are documented side by side and tested against each other.
- **Batch is authoritative for closed periods.** Once yesterday's batch is published, dashboards show it for yesterday and mark today's streaming numbers as provisional.
- **A reconciliation job** compares streaming aggregates with batch results for each closed period and metric, and alerts when the difference exceeds a tolerance:

```typescript
export async function reconcile(metric: MetricDef, day: string): Promise<ReconResult> {
  const batch = await warehouse.scalar(`SELECT value FROM marts.metric_daily WHERE metric = $1 AND day = $2`, [metric.name, day]);
  // Additive metrics (orders, revenue) can be summed over minutes. Distinct counts (daily active users) can't:
  // a user active in 300 minutes would be counted 300 times. The streaming job keeps a mergeable HyperLogLog
  // sketch per minute instead, and the day's value is the merged sketch's estimate.
  const stream = metric.kind === "additive"
    ? await realtime.scalar(`SELECT sum(value) FROM rt_metric_minute WHERE metric = $1 AND day = $2`, [metric.name, day])
    : await realtime.scalar(`SELECT hll_cardinality(hll_union_agg(sketch)) FROM rt_metric_minute WHERE metric = $1 AND day = $2`, [metric.name, day]);
  const diffPct = batch === 0 ? (stream === 0 ? 0 : 100) : (100 * (stream - batch)) / batch;
  const tolerance = toleranceFor(metric);                         // e.g. 0.5% for orders, 2% for page views; wider for HLL (~1% error)
  const status = Math.abs(diffPct) <= tolerance ? "ok" : "drift";
  await quality.record({ dataset: `recon.${metric.name}`, partition: day, check: "stream_vs_batch", value: diffPct, status });
  if (status === "drift") await alertOwner(metric.name, { day, batch, stream, diffPct });
  return { metric: metric.name, day, batch, stream, diffPct, status };
}
```

- **Non-additive metrics** (distinct users, medians) can't be rebuilt by summing minute values; the streaming side stores mergeable sketches (HyperLogLog for distinct counts, t-digest for percentiles), and the tolerance allows for their estimation error.
- **Drift is investigated** like any data incident: is it late data (expected), a definition mismatch (fix the definition), or a bug?
- The Kappa alternative, one streaming codebase used for both live processing and backfills, removes definition drift but requires the streaming job to be exact and replayable. Either way, someone has to check.

### Data quality and schema changes

**The silent-breakage problem.** The orders team renames `total` to `total_amount` in their database. CDC dutifully emits the new column. The clean model selects `total`, which is now always null, and keeps running successfully. Revenue in every dashboard drops to zero, or worse, to a plausible-looking wrong number when only some rows are affected. Nothing failed, so nothing alerted. A job that succeeds with wrong output is worse than one that fails.

**Prevention at the source:**

- **Data contracts:** tables and events that others depend on are declared as contracts (schema, semantics, owner, freshness), stored with the producing service's code.
- **Compatibility checks in the producer's CI** (2.6): a pull request that renames, drops or changes the type of a contracted column fails, with a message naming the downstream consumers (from lineage). Breaking changes go through a process: add the new column alongside the old one, migrate consumers, then remove the old one (expand and contract, as with any interface).
- **Schema registry** compatibility modes for events. Producers change first and consumers catch up later, so the mode that protects consumers is **forward** (old readers can read new data), and **full** (forward and backward) for shared contracts, so replays of old data through new jobs work too. Adding optional fields with defaults passes; renames, type changes and removing required fields are rejected at registration.

**Detection at ingestion:**

- Schema changes in CDC streams are compared against the contract. An unexpected change **quarantines** the table's pipeline and alerts the owners, rather than flowing silently into clean tables.
- Unknown fields are kept in raw, so nothing is lost while the change is handled.

**Quality checks on every published dataset:**

| Check | Example | Blocking? |
|---|---|---|
| Freshness | `clean.orders` updated in the last 30 minutes | Yes for marts |
| Volume | yesterday's orders within ±30% of the same weekday's average | Yes |
| Schema | expected columns and types present | Yes |
| Nulls and uniqueness | `order_id` unique and not null | Yes |
| Referential | every `fact_orders.customer_key` exists in `dim_customer` | Usually |
| Business rules | revenue ≥ 0; refunds ≤ charges | Yes for finance |
| Distribution | share of orders per country within historical range | Warning |

**Write-audit-publish.** Models write their output to a **staging snapshot or branch** (Iceberg supports branches and uncommitted snapshots), run blocking checks against it, and only then **publish** atomically by moving the main table to the new snapshot. If checks fail, consumers keep seeing yesterday's good data, and the owner is paged. Bad data never reaches dashboards.

```typescript
export async function runModel(model: Model, partition: string): Promise<void> {
  const branch = `audit_${model.name}_${partition}_${Date.now()}`;
  await lake.createBranch(model.table, branch);
  await warehouse.execute(model.sql, { target: `${model.table}@${branch}`, partition, mode: "overwrite_partition" });

  const results = await Promise.all(model.checks.map(c => c.run(`${model.table}@${branch}`, partition)));
  await quality.recordAll(model.table, partition, results);

  const blocking = results.filter(r => r.status === "fail" && r.blocking);
  if (blocking.length > 0) {
    await lake.dropBranch(model.table, branch);                    // nothing published
    throw new QualityGateFailed(model.name, partition, blocking);   // orchestrator alerts the owner, stops downstream
  }
  await lake.fastForward(model.table, "main", branch);            // atomic publish
}
```

A fast-forward only works if `main` hasn't moved since the branch was created. When a backfill audits many partitions of the same table in parallel, the first publish moves `main` and the others can't fast-forward. Either publish partitions one at a time per table (audits still run in parallel), or have each publish **re-apply its partition overwrite** as a new commit on the current `main` and retry on conflict. Iceberg's optimistic commits validate that no other commit touched the same partition.

### Orchestration

The orchestrator (Airflow, Dagster or similar) runs thousands of jobs with dependencies:

- **Data-aware scheduling:** a model runs when its **input partitions are complete and published** (the clean `orders` partition for 2026-12-21 passed its checks), not at a fixed time hoping upstream finished. If upstream is late, downstream waits instead of running on partial data.
- **Retries** with backoff for transient failures; idempotent tasks make retries safe.
- **SLAs:** "daily revenue by 07:00" is monitored; if a dependency is running late, the owner is alerted before the deadline, with the critical path shown.
- **Backfills** are first-class: choose datasets and a partition range, and the orchestrator reruns them and everything downstream in order, with concurrency limits so backfills don't starve daily runs.
- **Lineage** (table and column level) records what reads what. It powers impact analysis ("who uses `orders.total`?"), alert routing, and the "where did this number come from?" question.
- **Ownership:** every dataset and job has an owning team; failures and quality alerts go to them.

### Keeping analytics off production

The rule: **no analytical workload runs on production primaries.** Not dashboards, not ad hoc queries, not "just this one report".

- Production databases are sized and tuned for their users' transactions. A large scan evicts the hot data from the buffer cache, consumes I/O and CPU, and can hold locks or long-running snapshots that block vacuuming and bloat tables.
- **Read replicas** look like a compromise but aren't a long-term answer: heavy queries cause replication lag (which affects any reads served from the replica), replicas still can't join data across services, and schema-level coupling to every service's internals remains.
- **CDC into the lake** gives analysts the same data, minutes old, joined across all services, on compute they can't break production with.
- Ingestion itself is designed to be gentle: logs, not table scans; initial snapshots from replicas, throttled; SaaS connectors within API limits.

### Governance, privacy and cost

- **Access control:** roles per domain and sensitivity; column masking for PII; row-level policies where needed (regional teams see their region). Enforced in the query engines and catalog, not by convention.
- **PII encrypted at ingestion:** the CDC sink and the event collector encrypt fields that contracts tag as PII (names, emails, addresses) with a **per-subject key** from the key vault, before anything lands in raw, and attach a pseudonymous subject token for joins. Most analysis needs only the tokens; a few authorised jobs can decrypt.
- **Deletion requests** (GDPR "right to erasure"): deleting the subject's key and token mapping makes their PII unreadable in every layer, every old snapshot and every backup at once: that's **crypto-shredding**, and it's what lets raw stay immutable. The remaining rows hold only ciphertext and a token that no longer maps to anyone. Where policy requires the rows themselves to go (behavioural data can still re-identify someone), clean and mart tables use row-level deletes. Raw is rewritten for erased subjects in a periodic batch, the one sanctioned exception to its immutability, followed by snapshot expiry so the old files are actually removed.
- **Retention policies** per table, applied by snapshot expiry and partition deletion.
- **Cost:** partitioning and clustering so queries read less; **compaction** jobs that merge the many small files written by streaming sinks into large ones (small files make every query slower); storage tiers for old partitions; per-team query budgets and visibility.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Analytics on production | Slower user requests, outages | CDC into the lake; isolated warehouse compute; no queries on primaries |
| Silent schema breakage | Wrong numbers with no errors | Contracts and compatibility checks in producer CI; drift quarantined at ingestion; blocking checks |
| Bad data published | Wrong decisions | Write-audit-publish with freshness, volume, uniqueness and business-rule checks |
| Streaming vs batch drift | Two answers, lost trust | Shared metric definitions; batch authoritative for closed periods; daily reconciliation with tolerances |
| Late upstream data | Partial outputs | Data-aware scheduling; lateness windows; reprocessing partitions |
| Reruns and backfills | Duplicates | Idempotent partition overwrites; orchestrated backfills |
| CDC consumer stalls | Source disk fills with WAL | Replication slot monitoring and alerts |
| PII exposure and deletion | Privacy breaches, fines | Per-subject encryption at ingestion, masking, crypto-shredding, row-level deletes, snapshot expiry |
| Small files and scans | Slow, costly queries | Compaction, partitioning, clustering, compute isolation |

## Distinctive Component

**A layered lakehouse protected by contracts and gates.** Data enters through logs and validated streams, never through production queries, and is kept unmodified in a raw layer that can always be replayed. Every downstream table is rebuilt idempotently, partition by partition, and published only after blocking checks pass on a staging snapshot, so consumers see either correct new data or yesterday's correct data. Producers' CI catches breaking schema changes before they ship; ingestion quarantines the ones that slip through; and a daily reconciliation compares the fast streaming numbers with the authoritative batch ones. The result is a platform where every number has an owner, a definition and a lineage back to its sources.

## With More Time

- **Feature store** for ML with point-in-time correct training data and online serving.
- **Reverse ETL** pushing modelled data back into operational tools.
- **Data mesh:** domain teams owning and publishing their own data products on shared infrastructure.
- **Anomaly detection** on quality metrics instead of fixed thresholds.
- **Cost attribution** per team and per dashboard.
- **Multi-region** data residency for regulated data.

## Trade-offs

- **CDC vs batch dumps:** fresher data, deletes and history with low source load, at the cost of more moving parts and slot management.
- **Lakehouse vs warehouse-only:** cheap open storage and engine choice vs a single managed system with simpler operations.
- **Layers:** more storage and pipelines in exchange for replayability, reuse and clear contracts between stages.
- **Blocking quality checks:** stale but correct data when checks fail, vs fresh but possibly wrong data; finance and executive metrics block, exploratory ones warn.
- **Lambda vs Kappa:** two code paths and reconciliation vs one path that must be exact and replayable.
- **Strict contracts:** slower changes for producing teams, in exchange for not breaking everyone downstream.

## Gotchas

- **Schema changes that silently break downstream jobs.** A renamed column becomes nulls in every table built on it, with no failed job. Use data contracts with compatibility checks in producers' CI, quarantine unexpected schema changes at ingestion, and block publishing on quality checks.
- **Real-time and batch numbers that never get reconciled.** Two pipelines with different definitions, late data and bugs drift apart until someone notices in a meeting. Share metric definitions, make batch authoritative for closed periods, and reconcile daily with alerts.
- **Analytics run against production databases.** Large scans evict hot data, consume I/O, cause lag and can't join across services. Use CDC into a lake with isolated warehouse compute.
- **Appending in batch jobs,** so reruns duplicate data.
- **Time-based scheduling without data checks,** running on incomplete inputs.
- **No raw layer,** so a cleaning bug can't be fixed by replay.
- **Unmonitored CDC replication slots,** filling the source's disk.
- **Deleting personal data from the current table** but not from raw history and old snapshots.

## Interview Questions

**Q (High): Analysts want to query the orders database directly. Why not?**

Answer: The primary is sized for user transactions. A large analytical scan evicts its hot working set from the buffer cache, competes for CPU and I/O, can hold long-running snapshots that block cleanup, and slows checkout for real users. Replicas lag under heavy queries and still can't join orders to users in another service's database. Instead, CDC streams changes from the database log into the lake, where analysts query minutes-old data joined across services on isolated warehouse compute.

The trap: Analytics run against production databases.

**Q (High): The orders team renames a column. How do you stop it silently breaking downstream?**

Answer: Prevent, detect, and block. Contracted tables have schemas checked in the producer's CI: a rename or drop fails the build and names the downstream consumers from lineage, and the change goes through expand-and-contract (add the new column, migrate consumers, then drop the old one). If an unexpected change still arrives in the CDC stream, ingestion quarantines that table's pipeline and alerts owners. Downstream models publish through write-audit-publish with schema, null-rate and volume checks, so a column of nulls never reaches dashboards.

The trap: Schema changes that silently break downstream jobs.

**Q (High): The live dashboard says 10,230 orders yesterday; the finance report says 10,180. What's wrong with the platform?**

Answer: Two pipelines compute the same metric, and nobody reconciles them. They likely differ in definition (placed vs not cancelled), late and duplicate handling, or a bug. Fix it structurally: one definition per metric in a semantic layer used by both paths, batch authoritative for closed periods (dashboards switch to batch numbers once published and label live numbers provisional), and a daily reconciliation job that compares them per metric with a tolerance and alerts the owner on drift.

The trap: Real-time and batch numbers that never get reconciled.

**Q (High): CDC or nightly dumps for getting database data into the lake?**

Answer: CDC by default. It reads the database's replication log, so it adds almost no load to the primary; it captures deletes and every intermediate state, which snapshots miss; and data arrives in minutes. Changes land append-only in the raw layer and are merged into current-state tables on a schedule. The costs are pipeline operations, monitoring replication slots (a stalled consumer makes WAL grow), and schema changes arriving in the stream. Dumps are acceptable for small, slowly changing tables, from replicas.

The trap: Nightly `SELECT *` on the primary, which loads production and misses deletes.

**Q (High): Why have raw, clean and mart layers instead of transforming directly into final tables?**

Answer: Raw keeps exactly what arrived, immutable, so a bug in transformation logic is fixed by rebuilding from raw, and it's the audit trail. Clean is where deduplication, typing, UTC timestamps, conformed IDs, CDC merges and identity conformance happen once, for everyone; PII is already encrypted when it reaches raw. Marts are shaped for questions: star schemas, slowly changing dimensions and metrics with single definitions. Each layer is rebuildable from the one below, and each has owners and checks.

The trap: Transforming on ingestion with no raw copy, so any bug permanently corrupts history.

**Q (Medium): The daily revenue model runs at 03:00 but sometimes uses incomplete data. How do you fix the orchestration?**

Answer: Schedule on data, not time. The model declares its inputs (the clean orders and payments partitions for the day) and runs only when those partitions are published and have passed their checks. Late upstream means downstream waits, and the SLA monitor alerts the owner if 07:00 is at risk, showing the critical path. Late-arriving events beyond the lateness window trigger reprocessing of the affected partition.

The trap: Time-based schedules that run on whatever happens to be there.

**Q (Medium): How do you stop bad data from reaching dashboards?**

Answer: Write-audit-publish. Each model writes its output to a staging snapshot or branch, runs blocking checks there (freshness, volume against history, schema, nulls and uniqueness, referential integrity, business rules like non-negative revenue), and publishes atomically only if they pass. If they fail, consumers keep seeing the previous good data and the owner is paged; downstream models don't run. Non-critical checks warn without blocking.

The trap: Running checks after publishing, so dashboards show bad data until someone notices.

**Q (Medium): You fix a bug in an attribution model and need to recompute the last year. How?**

Answer: Because each model overwrites whole partitions, recomputing is a backfill: the orchestrator reruns the model for each daily partition in the range, then everything downstream in dependency order, with concurrency limits so daily runs aren't starved. Reruns are idempotent, outputs go through the same checks, and time travel lets you compare before and after. Downstream owners are notified through lineage.

The trap: Append-only models, where a rerun doubles the data.

**Q (Medium): A user asks for their personal data to be deleted. How do you do that in a petabyte lake?**

Answer: Personal fields are encrypted with a per-subject key at ingestion, before they reach raw, and rows are joined by a pseudonymous token. Deleting the user's key and token mapping crypto-shreds their PII everywhere at once, including old snapshots and backups, without rewriting a petabyte. Where the remaining behavioural rows must go too, row-level deletes (supported by Iceberg and Delta) remove them from clean and mart tables, a periodic batch rewrites raw for erased subjects, and old snapshots are expired so the files are actually removed. The deletion is logged for compliance.

The trap: Deleting from the current tables only, while raw history and old snapshots still contain the data.

**Q (Medium): Streaming jobs write to the lake every minute, and queries are getting slower. Why?**

Answer: Each commit creates small files; after weeks, partitions contain hundreds of thousands of tiny files, and every query pays per-file overhead for listing, opening and reading metadata. Run compaction jobs that rewrite small files into large ones (hundreds of MB) per partition, cluster or sort data on common filter columns, and expire old snapshots so metadata stays small.

The trap: Ignoring file layout, assuming object storage makes file count irrelevant.

**Q (Low): Five dashboards define "active user" differently. How do you fix it?**

Answer: Define each core metric once, in a semantic layer or shared metric definitions with an owner, and have dashboards and the streaming path use that definition rather than writing their own SQL. Certify the canonical metrics in the catalog, and point lineage from each dashboard to the definition it uses.

The trap: Letting every team write its own version of core metrics.

## Mid vs Senior vs Staff

- **Mid-level:** ETL from databases into a warehouse; scheduled SQL jobs; dashboards on the warehouse; knows not to query production.
- **Senior:** CDC with initial snapshots and merges; a lakehouse with raw, clean and mart layers on an open table format; idempotent partitioned batch with backfills; streaming for fresh metrics; schema registry and contracts; write-audit-publish quality gates; data-aware orchestration with lineage; daily reconciliation of streaming and batch.
- **Staff:** treats data as products with owners, contracts and SLAs; builds organisational processes for breaking changes; designs governance (per-subject encryption, crypto-shredding, access policies) and cost controls; makes trust measurable through quality and reconciliation metrics.

## Self-Assessment

- [ ] Explain why analytics must not run on production, and how CDC replaces it.
- [ ] Design the raw, clean and mart layers and what each guarantees.
- [ ] Build idempotent batch models with partition overwrites and backfills.
- [ ] Prevent and detect schema changes that would break downstream jobs.
- [ ] Implement write-audit-publish with blocking quality checks.
- [ ] Reconcile streaming and batch metrics and keep their definitions aligned.

## Links

- **Reuses:** [2.6 Data formats and schema evolution](../phase-02-fundamentals/06-data-formats-and-schema-evolution.md), [6.10 OLTP vs OLAP](../phase-06-databases/10-oltp-vs-olap.md), [8.9 Outbox and CDC](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md)
- **Next:** [11.33 ChatGPT](33-chatgpt.md)
