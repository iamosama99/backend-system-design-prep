# 6.2 NoSQL families

## Quick Reference

| | |
|---|---|
| Key-value / document | Fetch and update one item by key, fast; anything across items is weak |
| Wide-column | Huge write volume and range reads inside a partition; every query needs the partition key |
| Graph / time-series / search | Specialists: deep traversals, time-range aggregates, relevance-ranked text search. Usually alongside a main database, not instead of one |
| NewSQL | SQL and ACID transactions, partitioned and replicated automatically (Spanner, CockroachDB); pays consensus latency on every write |
| Biggest trap | Picking a family by reputation ("graph for social", "Cassandra for scale") instead of checking each query against what it does well and badly |

## What Is This?

"NoSQL" groups databases that differ from each other as much as they differ from relational ones. Each family picks a data model and a storage layout that make a particular kind of query cheap, and gives up others. Knowing the families means knowing, for each one, which questions it answers in a single fast operation and which it can't answer at all without scanning everything.

5.5 introduced the four classic families. This page goes one level deeper on each, adds the specialized stores that sit next to a main database (time-series, search), and covers NewSQL, which tries to keep the relational model while scaling out like NoSQL.

## Why Does It Exist?

A general-purpose relational database is a good default, but some workloads strain it:

- Millions of simple lookups by key per second, where SQL parsing and transactions are overhead.
- Write volumes beyond what one primary can take, for data always read by the same key.
- Queries that follow relationships many hops deep, which become many self-joins.
- Aggregations over billions of timestamped points.
- Ranking documents by how well they match free text.

Each family exists because one of these workloads is common enough to justify a database built for it. The price of specialization is that the database is bad at the things it wasn't built for, which is why large systems usually combine a few.

**Check yourself:** Name one query a key-value store answers in one operation, and one it can't answer without reading every item.

## How It Works

### Key-value stores

**Model:** a key maps to a value the database doesn't look inside (or, in Redis, to a typed structure such as a list, hash, set or sorted set).

**Storage and scaling:** hash-partitioned across nodes by key (consistent hashing, 7.1), each key replicated to a few nodes (5.6). In-memory stores (Redis, Memcached) answer in well under a millisecond; networked disk-backed ones (DynamoDB, Riak) in a few milliseconds. An embedded engine such as RocksDB runs inside the application process, with no network hop.

**Good at:** get, put and delete by exact key at very high volume; atomic operations on one key (increment, compare-and-set); TTLs. Caches, sessions, rate-limit counters, shopping carts, feature flags.

**Bad at:** anything not by exact key. "All sessions for user 42" needs either a second key you maintain yourself or a scan. No joins, no range queries over keys in hash-partitioned stores, no multi-key transactions in most.

**Examples:** Redis, Memcached, DynamoDB used with a partition key only, etcd (small, strongly consistent configuration data).

### Document stores

**Model:** a key maps to a JSON-like document with nested fields and arrays. Unlike key-value stores, the database understands the structure, so it can index and filter on fields inside documents.

**Storage and scaling:** documents stored whole (MongoDB uses a B-tree engine, WiredTiger); sharded by a chosen shard key; replicated with a single leader per shard (a replica set).

**Good at:** reading and writing a whole aggregate (an order with its line items, a product with its variants) in one operation; records whose fields vary between items; secondary indexes on nested fields; atomic updates within one document.

**Bad at:** joins (MongoDB's `$lookup` exists but is slower than a relational join and limited across shards); many-to-many relationships; transactions across many documents (supported, but slower and with limits on size and duration); queries that don't include the shard key in a sharded cluster, which go to every shard.

**The schema still exists.** A document database doesn't enforce a schema by default, but every piece of code that reads documents expects particular fields with particular types. When the shape changes, old documents keep the old shape, so every reader must handle every version ever written, or you migrate the data anyway. The schema moved from the database into application code, where it's spread across services and unchecked. MongoDB's JSON Schema validation and a versioned schema in code put some of the checking back.

**Examples:** MongoDB, Couchbase, Firestore, Amazon DocumentDB; Postgres with JSONB columns covers many document use cases inside a relational database.

### Wide-column stores

**Model:** tables with a compound primary key: a **partition key** that decides which nodes hold the row, and **clustering columns** that sort rows inside the partition (6.1). Rows in a partition are stored together and in order.

**Storage and scaling:** LSM trees (6.4), so writes are sequential appends and very cheap. Leaderless replication with tunable consistency per query (Cassandra, ScyllaDB) or a single leader per range (Bigtable, HBase). Adding nodes scales reads and writes nearly linearly.

**Good at:** very high write throughput; reading one partition, or a sorted range inside it ("this user's last 100 events", "this sensor's readings for Tuesday"); data with TTLs; multi-datacenter replication.

**Bad at:** any query without the partition key, which has to scan every node; ad-hoc filtering on non-key columns; joins and aggregations (none built in); secondary indexes (they exist, but in Cassandra a secondary index query fans out to every node, 6.3); updates and deletes in bulk, since deletes write tombstones that slow reads until compaction removes them.

So wide-column stores suit workloads where the queries are known in advance and won't change much. For exploratory or ad-hoc queries, export the data to an analytical store (6.10).

**Examples:** Cassandra, ScyllaDB, HBase, Google Bigtable.

### Graph databases

**Model:** nodes (entities) and edges (relationships), both with properties. Each node stores direct pointers to its neighbors ("index-free adjacency"), so following an edge costs the same regardless of how big the graph is.

**Good at:** traversals of variable or large depth: shortest paths, "people within four hops", fraud rings connected through shared devices and cards, recommendation by walking a co-purchase graph, permission inheritance through nested groups. Query languages (Cypher, Gremlin) express these patterns naturally.

**Bad at:** bulk aggregation across the whole dataset; very large scale-out, because a graph is hard to partition without many traversals crossing machines; high write throughput.

**When SQL is enough:** one or two hops are one or two joins on indexed columns, which a relational database does well. "Friends of a user" is `SELECT ... FROM friendships WHERE user_id = ?`; "friends of friends" is one self-join, and with a sensible limit it's fast. Postgres also handles moderately deep traversals with recursive common table expressions (`WITH RECURSIVE`). A graph database earns its place when the depth is large or unknown, or when traversal is the main thing the system does, not because the data has relationships (all data does).

**Examples:** Neo4j, Amazon Neptune, JanusGraph; large social networks typically use custom graph services on top of sharded stores (Meta's TAO) rather than a graph database.

### Time-series databases

**Model:** series identified by a name and tags (`cpu_usage{host="web-3", region="eu"}`), each a sequence of timestamp-value points.

**Storage:** data is partitioned by time, and within a block, timestamps and values are compressed with delta and delta-of-delta encoding, which can bring a point down to one or two bytes. Old blocks are downsampled and dropped as whole units.

**Good at:** high-rate appends; range queries over recent data; aggregations by time window (average per minute, 99th percentile per hour); retention policies and rollups.

**Bad at:** updates to old points; joins with business data; very high cardinality, meaning millions of distinct tag combinations (a `user_id` tag on a metric), which multiplies the number of series and the index size.

**Examples:** Prometheus (metrics, pull-based, single-node with federation), TimescaleDB (a Postgres extension), InfluxDB, VictoriaMetrics; ClickHouse is often used for time-series and events too.

### Search engines

**Model:** documents with fields, indexed into an inverted index: for each term, the list of documents containing it (5.15).

**Good at:** full-text search with relevance ranking, fuzzy matching, faceted filters (brand, price range), autocomplete, and log search.

**Bad at:** being the source of truth (writes become searchable after a refresh interval, about a second by default, and there are no multi-document transactions); frequent updates to the same document (each update reindexes the whole document); deep pagination.

**Usage:** fed from the main database through a change stream (8.9), and rebuilt from it if lost.

**Examples:** Elasticsearch, OpenSearch, Solr; vector stores and vector indexes for similarity search are covered in 5.19.

### NewSQL (distributed SQL)

**Model:** relational tables, SQL, secondary indexes and ACID transactions across machines. The isolation level varies: CockroachDB defaults to serializable and Spanner to external consistency, while TiDB and YugabyteDB default to snapshot isolation, which still allows write skew (6.5).

**How it scales:** the key space is split into ranges (CockroachDB) or splits (Spanner), each a few hundred MB, and each range is replicated to three or five nodes with a consensus protocol (Raft or Paxos, 7.4). Ranges move and split automatically as data grows. A transaction touching several ranges uses a distributed commit (7.7). To order transactions across machines without a single clock, Spanner uses TrueTime, GPS- and atomic-clock-backed time with a known error bound, and waits out that uncertainty before committing; CockroachDB uses hybrid logical clocks (7.3) and retries transactions when clock uncertainty could cause an anomaly.

**Good at:** relational workloads with strong consistency that have outgrown one primary, or must survive the loss of a zone or region without losing committed writes: financial ledgers, inventory, global user accounts.

**Bad at:** low write latency (every write waits for a quorum, and across regions that's tens to hundreds of milliseconds); workloads with heavy contention on a few rows; cost and operational simplicity compared with one Postgres instance.

**Examples:** Google Spanner, CockroachDB, YugabyteDB, TiDB.

```mermaid
graph TD
  Q{What is the main query?} -->|get/put by exact key| KV[Key-value]
  Q -->|whole aggregate by ID, varying fields| DOC[Document]
  Q -->|range within a known partition, huge writes| WC[Wide-column]
  Q -->|many-hop traversal| G[Graph]
  Q -->|aggregate over time windows| TS[Time-series]
  Q -->|relevance-ranked text| S[Search engine]
  Q -->|joins + transactions beyond one primary| NS[NewSQL]
  Q -->|joins + transactions, fits one primary| PG[Relational: still the default]
```

### Everything at a glance

| Family | Queries well | Queries badly | Consistency (typical) |
|---|---|---|---|
| Key-value | Exact key get/put, atomic per-key ops | Anything else | Per-key; tunable or strong depending on product |
| Document | Whole document by ID, filters on indexed fields | Joins, multi-document transactions, queries without the shard key | Strong on the shard leader, stale on secondaries |
| Wide-column | Partition reads, sorted range within a partition | Non-key filters, ad-hoc queries, joins, aggregations | Tunable per query; eventual by default |
| Graph | Deep, variable-length traversals | Bulk aggregation, horizontal scale | Usually strong on one leader |
| Time-series | Recent time-range aggregates | Updates, joins, high-cardinality tags | Usually eventual for ingestion |
| Search | Relevance-ranked text, facets | Source-of-truth duties, frequent updates | Near-real-time (about 1 s refresh) |
| NewSQL | SQL, joins, ACID across machines and regions | Low-latency writes, hot rows | Strong; serializable in Spanner and CockroachDB, snapshot isolation by default in TiDB and YugabyteDB |

**Check yourself:** An analyst wants "total revenue by product category for last quarter" from data stored in Cassandra, partitioned by customer ID. What happens if they run it there, and where should that query run instead?

## Trade-offs

- **Specialization vs flexibility.** Each family is excellent at its main query and poor at others. If the access patterns may change a lot, the flexibility of a relational database is worth more than a specialist's peak performance.
- **One store vs several.** Using the right specialist for each workload (Postgres for orders, Redis for sessions, Elasticsearch for search) gives the best performance, but each extra store is another system to run, another failure mode, and another copy to keep in sync. Add a store when a named query can't be served well by the ones you have.
- **Postgres extensions vs separate products.** JSONB, TimescaleDB, PostGIS and pgvector cover document, time-series, geospatial and vector workloads up to a moderate scale inside one database, with transactions across all of them. A separate product wins on scale and specialist features.
- **NewSQL vs sharded relational.** Distributed SQL does the sharding, rebalancing and cross-shard transactions for you, but every write pays consensus latency and the system is harder to reason about. Sharding Postgres yourself (or with Citus or Vitess) keeps single-shard writes fast but leaves cross-shard queries and transactions to you.

## Numbers to Know

- Redis: about 100,000+ simple operations per second per core, sub-millisecond latency.
- DynamoDB and Cassandra: single-digit millisecond reads and writes by key at millions of operations per second across a cluster.
- Elasticsearch: newly written documents searchable after the refresh interval, 1 second by default.
- Time-series compression (Gorilla-style delta-of-delta and XOR encoding): about 1–2 bytes per point, versus 16 bytes raw.
- Spanner and CockroachDB writes: a few milliseconds within one region; 50–200 ms or more when the quorum spans regions.

## Gotchas

- **A graph database for a two-hop query SQL handles fine.** "Friends of friends" is one self-join on an indexed table. A graph database is justified when traversals are deep or of unknown depth and are the core of the product, not just because the data has relationships.
- **Cassandra for ad-hoc queries.** Every Cassandra query must name the partition key. Filtering on other columns needs `ALLOW FILTERING` (a scan of every node) or a secondary index that also fans out. Ad-hoc and analytical questions belong in a warehouse fed from Cassandra (6.10).
- **"Document databases have no schema."** The database doesn't check one, but the code does. Every reader must handle every document shape ever written, so the schema still exists and still needs migrations; it's just unenforced.
- **A search engine as the source of truth.** Indexes lag behind, have no multi-document transactions, and are often rebuilt. Keep the truth in a database and feed the index from it.
- **High-cardinality tags in a time-series database.** Tagging metrics by user ID or request ID creates millions of series and exhausts memory.
- **NewSQL for a workload that fits one primary.** You pay quorum latency on every write for scale you don't use.

**Check yourself:** Your team proposes Neo4j for a feature that shows "mutual friends" on a profile page. What would you ask before agreeing?

## Interview Questions

**Q (High): An interviewer asks why you chose Cassandra for message history. What makes it a good fit, and what would make it a bad one?**

Answer: Message history is write-heavy, append-only, time-ordered, and almost always read as "the latest messages of this conversation", which is exactly a partition read sorted by a clustering key. Cassandra's LSM storage makes the writes cheap, it scales by adding nodes, and it replicates across data centers. It would be a bad fit if the product also needed ad-hoc queries (search messages by keyword, filter by sender across conversations), transactions across messages, or strong consistency everywhere; those need a search index, a different store, or careful consistency-level choices.

The trap: Cassandra for ad-hoc queries. Any query without the partition key scans the cluster, so new questions need new tables or a separate analytical store.

**Q (High): When would you use a graph database instead of a relational one?**

Answer: When the main queries are traversals of large or variable depth: shortest path between two people, all accounts connected to a known fraudster within five hops through shared cards, devices and addresses, or permissions inherited through deeply nested groups. A graph database follows each edge in constant time, while SQL needs a join per hop or a recursive query that gets expensive. For one or two hops, such as friends or friends of friends with a limit, indexed joins in a relational database are fast and simpler to run.

The trap: a graph database for a two-hop query SQL handles fine. "The data has relationships" isn't a reason; nearly all data does.

**Q (Medium): "Document databases have no schema, so we can skip schema design." How do you respond?**

Answer: The database doesn't enforce a schema, but the application depends on one: every reader expects certain fields of certain types. When the shape changes, old documents remain in the old shape, so code must handle every historical version or the data must be migrated. The design work still has to happen; what's lost is the database checking it. The useful approach is to keep a versioned schema in code, validate on write (MongoDB supports JSON Schema validation), and plan migrations like you would for SQL.

The trap: accepting "no schema" at face value. The schema moves into code, where it's unenforced and spread across every service that reads the data.

**Q (Medium): Where does each of a time-series database, a search engine and a key-value cache fit in a typical architecture?**

Answer: All three usually sit next to a primary database rather than replacing it. The time-series database stores metrics and events for dashboards and alerts, with retention and rollups. The search engine holds a denormalized, searchable copy of records from the primary database, fed through a change stream and rebuildable from it. The key-value cache holds hot items in memory in front of the primary database to cut read latency and load. None is the source of truth for business data.

The trap: using any of them as the source of truth. Each can lose recent writes, lags behind, or lacks the transactions the business data needs.

**Q (Medium): What is NewSQL, and what do you pay for it?**

Answer: Databases such as Spanner, CockroachDB and YugabyteDB keep SQL, secondary indexes and ACID transactions (serializable in Spanner and CockroachDB; snapshot isolation by default in YugabyteDB and TiDB), but split data into ranges that are each replicated with consensus and moved automatically between nodes. You get horizontal scale and survival of node, zone or region loss without losing committed writes. You pay with write latency (each write waits for a quorum, which across regions means tens to hundreds of milliseconds), retries on conflicts, the cost of more nodes, and performance that depends on keeping transactions within one range or region.

The trap: treating it as "Postgres that scales for free". The consensus round trip is paid on every write, and cross-region transactions are slow.

**Q (Low): Your metrics database runs out of memory after a team adds a `user_id` label to a request-latency metric. Why?**

Answer: Time-series databases index each unique combination of metric name and label values as a separate series, held in memory for recent data. A `user_id` label turns one series per endpoint into one per user per endpoint, potentially millions, which explodes the index and the memory it needs. Per-user detail belongs in logs or traces (or an analytical store), while metrics keep low-cardinality labels such as endpoint, status code and region.

The trap: treating a time-series database like a general event store. Label cardinality, not data volume, is usually what breaks it.

## Self-Assessment

- [ ] For each family (key-value, document, wide-column, graph, time-series, search), name a query it serves well, a query it serves badly, and an example product.
- [ ] Explain why a two-hop relationship query doesn't need a graph database.
- [ ] Explain why "schemaless" databases still have a schema, and where it lives.
- [ ] Describe how NewSQL databases partition and replicate data, and the latency they pay for it.
- [ ] Justify each store in a multi-store architecture by the query it serves.

## Links

- **Builds on:** [5.5 Databases: SQL vs NoSQL](../phase-05-building-blocks/05-sql-vs-nosql.md)
- **Deeper in:** [5.6 Key-value store](../phase-05-building-blocks/06-key-value-store.md), [5.15 Distributed search](../phase-05-building-blocks/15-distributed-search.md), [5.19 Vector search and RAG](../phase-05-building-blocks/19-vector-search-and-rag.md), [6.4 Storage engines](04-storage-engines.md), [6.10 OLTP vs OLAP](10-oltp-vs-olap.md), [7.4 Consensus and leader election](../phase-07-distributed-systems/04-consensus-and-leader-election.md)
- **Used in:** [11.26 Metrics monitoring and alerting](../phase-11-design-problems/26-metrics-monitoring.md)
- **Next:** [6.3 Indexing](03-indexing.md)
