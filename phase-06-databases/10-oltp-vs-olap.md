# 6.10 OLTP vs OLAP

## Quick Reference

| | |
|---|---|
| OLTP | Many small, short transactions by key, on current state, in milliseconds. Row stores: Postgres, MySQL, DynamoDB |
| OLAP | Few large queries that scan and aggregate millions to billions of rows over history, in seconds. Column stores: Snowflake, BigQuery, Redshift, ClickHouse |
| Getting data across | Change data capture or batch exports from the OLTP database into a warehouse or lake; transform there (ELT) |
| Modeling | Star schema: a fact table of events with measures, joined to dimension tables (customer, product, date) |
| Biggest trap | Running analytics queries on the production primary |

## What Is This?

Databases serve two very different kinds of work.

**Online transaction processing (OLTP)** is what an application does while serving users: load this user's cart, insert this order, decrement this stock count, show these 20 messages. Each operation touches a few rows found by key or index, must finish in milliseconds, and there are thousands of them per second.

**Online analytical processing (OLAP)** is what analysts, dashboards and reports do: revenue by region by month for the last two years, conversion rate per marketing channel, the 95th percentile delivery time per city. Each query reads a few columns from a huge number of rows and aggregates them, and there are few such queries, each allowed to take seconds.

The two workloads want opposite storage layouts (6.4) and interfere badly when they share a machine, so they're usually served by separate systems, with data flowing from the transactional one to the analytical one.

## Why Does It Exist?

A transactional database is optimized to find a few rows fast. Asking it to scan a billion-row orders table for a quarterly report has two costs:

- **It's slow.** A row store reads every column of every row to get the two columns the query needs, so the scan reads ten or fifty times more data than necessary, without the compression a column store gets.
- **It hurts production.** The scan consumes disk bandwidth and CPU, evicts the hot working set from the buffer cache, and in MVCC databases holds a snapshot open for the whole query, blocking cleanup (6.6). User-facing latency rises for everyone while the report runs.

Analytical systems exist to answer those questions fast, on a copy of the data, where they can't hurt the application.

**Check yourself:** A product manager's dashboard runs a `GROUP BY` over the whole orders table on the primary database every 5 minutes. What symptoms would you expect in the user-facing app?

## How It Works

### The two workloads side by side

| | OLTP | OLAP |
|---|---|---|
| Users | The application, on behalf of end users | Analysts, BI dashboards, data scientists, reports |
| Query shape | Point reads and writes by key; small ranges | Scans and aggregates over many rows; joins to dimensions |
| Rows touched per query | 1 to hundreds | Millions to billions |
| Columns touched | Most of the row | A few of many |
| Latency target | Milliseconds | Seconds to minutes |
| Concurrency | Thousands of queries per second | Tens of queries at once |
| Data | Current state, normalized | History, often denormalized |
| Writes | Constant small inserts and updates | Bulk loads, appends |
| Storage layout | Row-oriented, B-tree indexes | Column-oriented, compressed, partitioned and sorted |

### Column stores and what makes them fast

Column stores keep each column's values together (6.4). On top of that layout, analytical engines stack several techniques:

- **Read only the needed columns.** A query using 3 of 60 columns reads about 5% of the data.
- **Compression.** Values in one column are similar: dictionary encoding for repeated strings (country, status), run-length encoding for sorted or repeated values, delta encoding for timestamps. 5–10× is common, and many operations run directly on compressed data.
- **Data skipping.** Data is stored in blocks with metadata such as the minimum and maximum of each column per block (zone maps). A filter `WHERE event_date = '2026-12-01'` skips every block whose range excludes that date. Sorting or clustering the table by commonly filtered columns makes skipping very effective.
- **Vectorized execution.** Operators process batches of thousands of values at a time in tight loops that use CPU caches and SIMD instructions.
- **Massively parallel processing (MPP).** The table is split across many nodes, each scans its part, and partial aggregates are combined. Cloud warehouses also separate storage (in object storage) from compute, so compute can scale up for a heavy query and down afterward.

The price is that single-row inserts, updates and deletes are expensive, so data arrives in batches or micro-batches, and these systems never serve as the application's transactional store.

### Warehouses, lakes and lakehouses

**Data warehouse:** a managed analytical database. Data is loaded into tables with a defined schema (schema-on-write), queried with SQL, with storage format and optimization handled by the product. Snowflake, BigQuery, Redshift, and ClickHouse in many setups.

**Data lake:** raw and processed data stored as files in object storage (5.14), commonly Parquet (a columnar file format), JSON or Avro. Very cheap and holds anything (logs, events, images, database exports), and many engines can read it (Spark, Trino, Athena). Structure is applied when reading (schema-on-read). Without care it becomes a "data swamp": files nobody understands, with no transactions, so a half-written batch is visible to readers.

**Lakehouse:** open table formats (Apache Iceberg, Delta Lake, Apache Hudi) add a metadata layer on top of lake files, giving atomic commits, schema evolution, time travel and efficient updates and deletes. That brings warehouse-like guarantees to lake storage, and lets several engines query the same tables.

**Real-time OLAP stores** (Apache Pinot, Apache Druid, ClickHouse) ingest streams with seconds of delay and answer aggregate queries in tens of milliseconds at high concurrency. They power user-facing analytics: an advertiser's live click dashboard, a creator's view counts, the "who viewed your profile" chart.

### Moving data: ETL vs ELT

Data has to get from the OLTP databases (and event streams) into the analytical store.

**ETL (extract, transform, load):** extract from sources, transform (clean, join, aggregate) in a separate processing system, then load the result into the warehouse. This was the norm when warehouse compute was expensive and limited.

**ELT (extract, load, transform):** load raw data into the warehouse or lake first, then transform it there with SQL (often managed with a tool such as dbt). Modern warehouses have cheap, elastic compute, so transformations run where the data is, and the raw data is kept: when a transformation has a bug or the business changes a definition, it can be rerun over history.

**How data is extracted:**

- **Batch exports:** nightly dumps or incremental queries (`WHERE updated_at > last_run`). Simple, but data is up to a day old, incremental queries miss hard deletes, and the extraction query itself puts load on the source (run it against a replica).
- **Change data capture:** stream every committed change from the database's log (6.7, 8.9) into Kafka, then into the lake or warehouse in micro-batches. Minutes or seconds of delay, deletes included, and almost no load on the primary.

```mermaid
graph LR
  APP[Application] --> OLTP[(OLTP database<br/>row store)]
  OLTP -->|CDC from the log| K[Kafka]
  EV[App events, clickstream] --> K
  K -->|micro-batches| LAKE[(Lake / lakehouse<br/>Parquet + Iceberg)]
  LAKE --> WH[(Warehouse)]
  WH -->|SQL transforms: ELT| MART[Star schema tables]
  MART --> BI[Dashboards, reports]
  K -->|stream| RT[(Real-time OLAP<br/>Pinot / Druid / ClickHouse)]
  RT --> UF[User-facing analytics]
```

A small loader that batches CDC events into the warehouse:

```typescript
// Consume order-change events and append them to the warehouse in micro-batches.
// The warehouse table is append-only; a MERGE job (or a view) resolves the latest version per order.
const batch: OrderChange[] = [];
let flushing: Promise<void> = Promise.resolve();

consumer.on("message", (msg: OrderChange) => {
  batch.push(msg);
  if (batch.length >= 5_000) scheduleFlush();
});
setInterval(scheduleFlush, 30_000); // or every 30 s, whichever comes first

// Flushes run one at a time, in order, so a later batch's offsets are never committed
// while an earlier batch is still loading. A failed load stops the process; on restart
// the consumer resumes from the last committed offsets and replays the lost batch.
function scheduleFlush() {
  flushing = flushing.then(flush).catch((err) => {
    log.error({ err }, "warehouse load failed");
    process.exit(1);
  });
}

async function flush() {
  if (batch.length === 0) return;
  const rows = batch.splice(0, batch.length);
  await warehouse.insertParquet("raw.order_changes", rows);   // one large write, not 5,000 small ones

  // Offsets are per partition: commit the next offset to read in each partition,
  // and only after the load succeeded.
  const next = new Map<number, number>();
  for (const r of rows) next.set(r.partition, Math.max(next.get(r.partition) ?? 0, r.offset + 1));
  await consumer.commitOffsets([...next].map(([partition, offset]) => ({ partition, offset })));
}
```

Loading in large batches matters: column stores handle a single 5,000-row write well and 5,000 single-row writes badly. Committing offsets only after the load, one batch at a time, means a crash replays uncommitted batches rather than skipping them, so the load step must tolerate duplicates (deduplicate by change ID in the MERGE).

### Star schemas

Analytical data is usually modeled as a **star schema**: one central **fact table** recording events or transactions, surrounded by **dimension tables** describing the who, what, where and when.

```mermaid
erDiagram
  FACT_ORDER_LINES {
    bigint order_id
    int date_key
    int customer_key
    int product_key
    int store_key
    int quantity
    decimal revenue
    decimal discount
  }
  DIM_DATE {
    int date_key
    string day
    string month
    string quarter
    bool is_holiday
  }
  DIM_CUSTOMER {
    int customer_key
    string segment
    string country
    date valid_from
    date valid_to
  }
  DIM_PRODUCT {
    int product_key
    string name
    string category
    string brand
  }
  DIM_STORE {
    int store_key
    string city
    string region
  }
  FACT_ORDER_LINES }o--|| DIM_DATE : on
  FACT_ORDER_LINES }o--|| DIM_CUSTOMER : by
  FACT_ORDER_LINES }o--|| DIM_PRODUCT : of
  FACT_ORDER_LINES }o--|| DIM_STORE : at
```

- **Facts** are narrow, numeric and huge: billions of rows of quantities, amounts and durations, plus keys to dimensions. Choosing the **grain** (one row per order? per order line? per page view?) is the main design decision.
- **Dimensions** are wide, descriptive and comparatively small: thousands to millions of rows of attributes used to filter and group.
- A typical query joins the fact table to a few dimensions, filters on dimension attributes, and aggregates the measures: revenue by product category by quarter for customers in Germany.
- A **snowflake schema** normalizes dimensions further (product → category table); it saves a little space at the cost of more joins.
- **Slowly changing dimensions:** when a customer moves country, should last year's sales count under the old country or the new? Type 1 overwrites the attribute (history follows the current value); type 2 adds a new dimension row with validity dates, so each fact joins to the version that was true when it happened.

Column stores also work well with one very wide, fully denormalized table (every dimension attribute copied onto each fact row), since compression makes the repetition cheap and no joins are needed.

### Keeping analytics off the production database

Options, from least to most separation:

1. **A dedicated read replica for analytics.** Cheap to set up, same schema. But it's still a row store, so large scans are still slow, and long queries on a Postgres replica either get cancelled when they conflict with replication or, with `hot_standby_feedback` on, hold back cleanup on the primary.
2. **CDC into a warehouse or lakehouse.** The standard answer: no load on the primary beyond reading its log, a columnar engine for the queries, and history kept.
3. **HTAP databases** (hybrid transactional/analytical processing) keep a columnar copy of the data inside the same system, updated from the row store: TiDB with TiFlash, SingleStore, and columnar engines added to Postgres-compatible services. Useful when analytics must be on very fresh data, with less pipeline to run, at the cost of a more specialized database.

**Check yourself:** Choose the grain of a fact table for an analytics question like "average number of items per order by product category". What goes wrong if you choose one row per order?

## Trade-offs

| Choice | Gains | Costs |
|---|---|---|
| Analytics on the primary | Fresh data, nothing to build | Slow scans and harm to user-facing latency |
| Analytics replica | Isolated from the primary, same schema | Still a row store; replication conflicts on long queries |
| Warehouse via CDC | Fast scans, history, no load on primary | A pipeline to run; data minutes behind |
| Batch ETL | Simple, well understood | Hours or a day of delay; missed deletes; load on the source during extraction |
| Lake / lakehouse | Cheapest storage, any data, many engines | More pieces to run; governance needed to avoid a swamp |
| Real-time OLAP store | Second-level freshness and millisecond queries for users | Another system; best with pre-defined dimensions and pre-aggregation |

## Numbers to Know

- A typical OLTP query touches 1–100 rows in 1–10 ms; a typical OLAP query scans 10^7–10^10 rows in 1–60 s.
- Columnar compression: commonly 5–10×, more for low-cardinality columns.
- Reading 3 of 60 columns reads about 5% of the data before compression and skipping.
- Batch ETL freshness: hours to a day; CDC pipelines: seconds to minutes; real-time OLAP: seconds.
- Fact tables: billions of rows; dimension tables: thousands to millions.

## Gotchas

- **Analytics queries on the production primary.** Large scans steal I/O and CPU, evict the cache and hold MVCC snapshots, so user-facing latency suffers whenever a report runs. Send analytics to a replica at minimum, and to a warehouse fed by CDC for anything substantial.
- **A row store for aggregations over billions of rows.** It reads every column of every row and compresses poorly, so queries take minutes or hours that a column store answers in seconds. Use a columnar warehouse or engine for analytical scans.
- **A warehouse as the application's database.** Column stores handle single-row writes and high-concurrency point lookups poorly, and warehouses can take seconds per query.
- **Single-row inserts into a column store**, which create many tiny files or parts; batch them.
- **Incremental extraction by `updated_at`**, which misses hard deletes and rows updated without touching the timestamp; CDC doesn't.
- **An unclear fact-table grain,** which makes measures double-count when joined.

**Check yourself:** List what changes, for the primary database and for the analysts, when you move a nightly export to a CDC pipeline.

## Interview Questions

**Q (Medium): The business wants a dashboard of revenue by region and product category over the last two years. Your orders live in Postgres. How do you build it?**

Answer: Not on the production primary. Stream changes from Postgres into a warehouse or lakehouse with change data capture (or, for a first version, a nightly export from a replica). Model the data as a star schema: a fact table of order lines (revenue, quantity, discount) with keys to date, product, customer and region dimensions. Run the dashboard's aggregations in the warehouse, where a columnar engine reads only the needed columns, skips irrelevant partitions and aggregates in parallel. Freshness is minutes with CDC, which is fine for a business dashboard.

The trap: analytics queries on the production primary, which slow the user-facing app every time the dashboard refreshes.

**Q (Medium): Why is a column store so much faster than a row store for analytical queries?**

Answer: An analytical query typically reads a few columns over a huge number of rows. A column store reads only those columns, compresses them heavily because values in one column are similar, skips whole blocks using per-block min/max metadata, processes values in vectorized batches, and spreads the scan across many nodes. A row store reads every column of every row from pages that compress poorly. Together that's often a 10–100× difference in data read and time.

The trap: a row store for aggregations over billions of rows, then trying to fix it with more indexes, which don't help full-table aggregations.

**Q (Medium): What's the difference between ETL and ELT, and why has ELT become common?**

Answer: ETL transforms data in a separate processing step before loading it into the warehouse; ELT loads raw data first and transforms it inside the warehouse with SQL. ELT became common because cloud warehouses have cheap, elastic compute, so transforming where the data lives is simpler and faster, and keeping the raw data means transformations can be fixed and rerun over history when a definition changes or a bug is found.

The trap: assuming ELT removes the need for modeling. The transformations into clean fact and dimension tables still have to be designed and tested.

**Q (Low): What's a star schema, and what is the grain of a fact table?**

Answer: A central fact table of events or transactions holding numeric measures and keys, surrounded by dimension tables of descriptive attributes used for filtering and grouping (date, customer, product, store). The grain is what one fact row represents: one order, one order line, one page view. It must be chosen deliberately and kept consistent, because joins and sums only make sense at the right grain; mixing order-level and line-level amounts in one table double-counts.

The trap: designing the analytics tables as a copy of the normalized OLTP schema, which forces many joins for every report.

**Q (Low): Your company has a warehouse and wants to add a data lake. What's the difference, and where does a lakehouse fit?**

Answer: A warehouse is a managed SQL database for analytics: data loaded into defined tables, storage and optimization handled for you, good concurrency and governance, but you pay for its storage and only its engine reads the data. A lake is files (Parquet, JSON, Avro) in object storage: far cheaper, holds anything including raw events and logs, and many engines (Spark, Trino, Athena) can read it, but plain files have no transactions, so a half-written batch is visible, updates and deletes mean rewriting files, and schemas drift. A lakehouse adds an open table format (Iceberg, Delta Lake, Hudi) over the lake files, giving atomic commits, schema evolution, deletes and time travel, so the lake can serve warehouse-style SQL while staying open to several engines. A common setup lands raw data in the lake or lakehouse and serves curated star-schema tables from the warehouse or directly from the table format.

The trap: "a lake is just a cheaper warehouse, so dump Parquet files in a bucket and point analysts at them". Without a table format, catalog and ownership, it becomes a swamp of files no one trusts, with no atomic commits.

**Q (Low): When would you use a real-time OLAP store such as Pinot, Druid or ClickHouse instead of a warehouse?**

Answer: When the analytics are user-facing or operational and need both freshness in seconds and query latency in milliseconds at high concurrency: an advertiser's live campaign dashboard, per-creator view counts, operational monitoring by region. These stores ingest directly from streams such as Kafka and pre-aggregate or index for known query shapes. A warehouse is better for ad-hoc exploration, complex joins and history, with minutes of delay and seconds per query.

The trap: putting a customer-facing dashboard with thousands of concurrent viewers directly on a cloud warehouse, which is slow and expensive at that concurrency.

## Self-Assessment

- [ ] Contrast OLTP and OLAP by query shape, rows touched, latency, concurrency and storage layout.
- [ ] Explain the techniques that make columnar engines fast for scans.
- [ ] Distinguish warehouses, lakes, lakehouses and real-time OLAP stores, with a use for each.
- [ ] Explain ETL vs ELT, and batch extraction vs CDC.
- [ ] Design a star schema with a clear grain for a given business question.
- [ ] Describe three ways to keep analytics off the production primary, and their costs.

## Links

- **Builds on:** [6.4 Storage engines](04-storage-engines.md)
- **Deeper in:** [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md), [5.14 Blob store](../phase-05-building-blocks/14-blob-store.md)
- **Used in:** [11.25 Ad click aggregator](../phase-11-design-problems/25-ad-click-aggregator.md), [11.32 Data infrastructure](../phase-11-design-problems/32-data-infrastructure.md)
- **Next:** [6.11 Zero-downtime migrations](11-zero-downtime-migrations.md)
