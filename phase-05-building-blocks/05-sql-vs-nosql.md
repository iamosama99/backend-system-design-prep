# 5.5 Databases: SQL vs NoSQL

## Quick Reference

| | |
|---|---|
| Relational (SQL) | Tables with a fixed schema, joins, ACID transactions across rows and tables; Postgres, MySQL |
| NoSQL families | Key-value, document, wide-column, graph; each gives up some relational features for a specific access pattern or scaling model |
| How to choose | List the queries and their volumes, the consistency each needs and the data size; then pick the store that serves them simply |
| Default | A relational database, unless a specific access pattern, scale or data shape argues otherwise |
| Biggest trap | "NoSQL because it scales", said before knowing the access patterns |

## What Is This?

The choice of where a system's data lives. Relational databases store data in tables of rows and columns, with a schema the database enforces, and let you query it in arbitrary ways with SQL, including joins across tables and transactions that change many rows at once. "NoSQL" is a loose label for databases that drop some of that model, usually the joins, the fixed schema, or transactions across many items, in exchange for a simpler data model, a specific kind of query being very fast, or easier horizontal scaling.

The interview question is rarely "which is better?" It's "which fits this data and these queries, and what are you giving up?"

## Why Does It Exist?

Relational databases were built for one machine. They are very good at flexible queries and strong guarantees, but historically they scaled up (a bigger machine) rather than out. In the late 2000s, companies like Amazon and Google had workloads that didn't fit on one machine and didn't need joins: a shopping cart looked up by user ID, a web page looked up by URL. They built systems (Dynamo, Bigtable) that partitioned data across many machines from the start and gave up joins and multi-row transactions to do it. The databases that followed, open-source ones like Cassandra, HBase and MongoDB and managed services like DynamoDB, made these trade-offs available to everyone.

Since then the gap has narrowed: Postgres and MySQL scale much further with replicas, partitioning and sharding tools, and support JSON documents; many NoSQL databases have added transactions and secondary indexes; and distributed SQL databases (Spanner, CockroachDB) offer SQL with horizontal scaling. So the choice is about fit, not about one side being modern.

**Check yourself:** A product needs to show a user's orders with the product names and current prices. In a database without joins, how would you serve that query?

## How It Works

### What a relational database guarantees

- **A schema enforced by the database:** columns have types, required fields are required, and constraints (primary keys, unique, foreign keys, check constraints) reject bad data at write time, whatever the application code does.
- **ACID transactions:** a group of changes across any rows and tables either all happens or none does (atomicity); constraints hold after every transaction (consistency in the ACID sense, not the CAP sense, 2.8); concurrent transactions are isolated from each other to a configurable level (6.5); and committed data survives a crash (durability).
- **Flexible queries:** SQL can filter, join, group and aggregate in ways the schema designer didn't plan for, and the query planner picks how, using indexes (6.3).

These guarantees make relational databases the safe default when the data has relationships, invariants matter (balances, inventory, bookings), or the queries aren't fully known yet.

### The NoSQL families at a glance

| Family | Data model | Good at | Bad at | Examples |
|---|---|---|---|---|
| Key-value | A key maps to an opaque value | Very fast get and put by key; caching, sessions, carts | Any query not by key | Redis, DynamoDB (in its simplest use), Memcached |
| Document | A key maps to a JSON-like document with nested fields; indexes on fields | Records read and written as a whole; varying fields | Joins across documents; transactions across many documents (supported but costly) | MongoDB, Couchbase, Firestore |
| Wide-column | Rows in partitions, sorted by a clustering key within the partition | Huge write volumes; reading ranges within a partition (a user's events by time) | Ad-hoc queries; anything not by partition key | Cassandra, ScyllaDB, HBase, Bigtable |
| Graph | Nodes and edges with properties | Multi-hop traversals (friends of friends of friends, fraud rings) | Bulk aggregation; very large scale-out | Neo4j, Amazon Neptune |

Search engines (5.15), time-series databases and vector databases (5.19) are further specialized stores often grouped with NoSQL. 6.2 covers all the families in depth.

### Choosing from access patterns

The decision starts from the queries, not the data. For each important operation, write down:

1. **The query shape:** get by ID, a range by time, a filter on several fields, a join, a full-text search, a graph traversal, an aggregate over millions of rows.
2. **Its volume:** reads and writes per second at peak (4.2), and the read/write ratio.
3. **Its consistency need:** must it see the latest write (a balance), or is a few seconds of staleness fine (a feed)? Must several changes happen together?
4. **The data size and growth:** does it fit on one machine for the next few years (4.3)?

Then match:

| If the workload is... | Lean towards |
|---|---|
| Related entities, invariants across rows, varied or evolving queries | Relational |
| Very high read/write volume, always by a known key, simple values | Key-value |
| Self-contained records with nested, varying structure, read whole | Document (or Postgres with JSONB) |
| Massive write volume, time-ordered data per entity, queries known in advance | Wide-column |
| Deep relationship traversals as the main query | Graph |
| Text search, relevance ranking | Search index alongside the main database |

```mermaid
graph TD
  Q[List queries, volumes, consistency needs, data size] --> J{Joins or multi-row transactions central?}
  J -->|yes| R[Relational]
  J -->|no| K{Every query by a known key?}
  K -->|yes, simple values| KV[Key-value]
  K -->|yes, time-ordered per key, huge writes| WC[Wide-column]
  K -->|no, records read whole with varying fields| D[Document]
  K -->|no, multi-hop traversals| G[Graph]
  Q --> T{Text search or relevance?}
  T -->|yes| S[Add a search index]
```

The diagram is a starting point. The real test is to take each listed query and say exactly how the chosen database serves it: which key or index, how many items touched.

### How each scales

**Relational databases** scale in steps: a bigger machine (vertical scaling goes a long way: tens of cores, hundreds of GB of RAM), read replicas for read volume (6.7), partitioning large tables within one database, and finally sharding across several databases by a key (6.8), either in the application or with tools like Vitess or Citus. Writes to one shard still go through one primary. Distributed SQL databases (Spanner, CockroachDB, YugabyteDB) partition and replicate automatically while keeping SQL and transactions, at the cost of higher write latency from consensus.

**Most NoSQL databases** are built to partition from the start: data is split by a partition key across many nodes, nodes can be added and data rebalances, and each item is replicated to several nodes. This makes scaling out routine, but only for queries that include the partition key. A query that doesn't has to ask every node. Secondary indexes show the same limit: a local index lives on each partition, so a query by the indexed field still asks every partition, while a global index is partitioned by the indexed field itself and is usually updated asynchronously, so it can lag the main data (DynamoDB's global secondary indexes are eventually consistent).

### A first look at replication and partitioning

Two mechanisms underlie almost every database's scaling story:

- **Replication** keeps copies of the same data on several machines, for availability (a copy survives a failure) and read throughput (reads spread across copies). The questions are who accepts writes (one leader, several leaders, or any replica) and whether copies are updated before or after the write is acknowledged (synchronous or asynchronous), which decides how stale a read can be. 6.7 covers this.
- **Partitioning** (sharding) splits the data so each machine holds part of it, for write throughput and data size. The questions are how to choose the key (so load spreads evenly and common queries hit one partition) and what happens to queries and transactions that span partitions. 6.8 covers this.

Replication is about copies; partitioning is about splitting. Large systems use both: each partition is replicated.

```mermaid
graph TB
  subgraph P1["Partition 1: users A-M"]
    P1L[(Leader)] --> P1F1[(Follower)]
    P1L --> P1F2[(Follower)]
  end
  subgraph P2["Partition 2: users N-Z"]
    P2L[(Leader)] --> P2F1[(Follower)]
    P2L --> P2F2[(Follower)]
  end
```

### Using more than one database

Most large systems use several stores, each for what it's good at: a relational database as the source of truth for orders and accounts, Redis for caching and sessions, a search index for product search, a wide-column store for high-volume event history, object storage for files. This is sometimes called polyglot persistence.

The cost is keeping them consistent. Writing to the database and the search index separately means they will drift when one write fails. The usual pattern is one source of truth, with other stores fed from its change stream (outbox or change data capture, 8.9), and accepting that the derived stores are slightly behind.

**Check yourself:** You keep orders in Postgres and want them searchable in Elasticsearch. Why is "write to both from the application" a problem, and what would you do instead?

## Trade-offs

| | Relational | NoSQL (typical) |
|---|---|---|
| Schema | Enforced by the database; changes need migrations (6.11) | Flexible in the database; enforced in application code instead |
| Queries | Any query, including joins and aggregates | Fast for planned access patterns; other queries slow or impossible |
| Transactions | Multi-row, multi-table ACID | Often single-item or limited; multi-item transactions where offered cost more |
| Scaling writes | Vertical first, then sharding (often manual) | Partitioned by design; adding nodes is routine |
| Consistency | Strong on the primary; replicas lag | Often tunable per query, eventual by default in many |
| Operations | Mature tooling, well understood | Varies; managed services (DynamoDB) remove most of it |

Choosing relational costs some scaling work later, if the product ever gets that big. Choosing NoSQL costs query flexibility now: the data must be modeled around the queries (6.1), and every new query pattern may need a new table, index or copy of the data.

## Numbers to Know

- A single Postgres or MySQL primary on large hardware: thousands to tens of thousands of writes per second, more reads, several TB of data comfortably.
- Read replicas: typically up to around 5–15 per primary before replication itself becomes a burden.
- DynamoDB and Cassandra: scale to millions of operations per second across a cluster, with single-digit millisecond latency for key lookups.
- Rough limits per item: DynamoDB items up to 400 KB; MongoDB documents up to 16 MB.

## Gotchas

- "NoSQL because it scales": Postgres with replicas, partitioning and eventually sharding serves very large products, and many NoSQL databases scale only for the queries they were modeled for. Scale is a reason only once the estimate shows a write volume or data size one primary can't handle.
- Picking a database before knowing the access patterns: the right choice depends on the queries, their volume and their consistency needs. Saying "MongoDB" before listing the queries is choosing by name.
- Choosing NoSQL, then needing joins or multi-row transactions: a key-value or wide-column store with no joins forces the application to do them, usually with many round trips or duplicated data that drifts. If the data is relational and the invariants span rows (move money between accounts, reserve a seat and create a booking), start relational.
- "Schemaless": the schema still exists; it moved from the database into every piece of code that reads the data, where it's harder to change and isn't enforced.
- Writing to two stores from the application and assuming both succeed.

**Check yourself:** For a design you know, list the three most frequent queries. Does your database choice serve each one with a single key lookup or index scan?

## Interview Questions

**Q (High): How do you decide between a SQL and a NoSQL database for a new system?**

Answer: From the access patterns. List the main queries with their peak volumes, the consistency each needs (must it see the latest write? must several changes be atomic?), and the data size over a few years. If the data is relational, invariants span rows or tables, or the queries are varied and still evolving, choose a relational database; it will scale further than most products need with a bigger machine, replicas and later sharding. Choose a NoSQL store when a specific pattern dominates and fits it well: very high-volume lookups by key, huge time-ordered write streams per entity, self-contained documents with varying fields. Then check each listed query against the choice.

The trap: picking a database before knowing the access patterns. Naming a database before listing the queries is a guess, and interviewers will ask how it serves each query.

**Q (High): A candidate says "we'll use Cassandra because it scales better than Postgres". How do you respond?**

Answer: Ask what needs to scale and by how much. If peak writes are a few thousand per second and the data is a few hundred GB, one Postgres primary handles it, with replicas for reads. Cassandra does scale writes linearly by adding nodes, but only for queries that include the partition key; it has no joins, ad-hoc queries are impractical, and consistency is tunable but eventual by default. It's a strong choice for very high write volume of time-ordered data accessed by a known key (event logs, message history, sensor data). Choosing it for scale that doesn't exist costs query flexibility for nothing.

The trap: "NoSQL because it scales". Postgres goes a long way with replicas and sharding, and NoSQL scales only for the queries it was modeled around.

**Q (High): You chose a document database for an e-commerce site. Now the business needs "transfer store credit between two users" and "reserve stock and create the order atomically". What are your options?**

Answer: These are multi-item transactions with invariants (credit can't be created or lost; stock can't go below zero). Options: use the document database's multi-document transactions if it has them (MongoDB and DynamoDB do), accepting extra latency and limits on size and contention; redesign so each invariant lives in one document and can be changed atomically on its own (a conditional update on the stock document); use a saga with compensating steps (7.7), accepting visible intermediate states; or move these entities to a relational database, which handles them natively. If such operations are central to the product, the last option is usually the right one, and is the signal that relational should have been the starting point.

The trap: choosing NoSQL, then needing joins or multi-row transactions, and reimplementing them in application code without atomicity.

**Q (Medium): What does a relational database actually guarantee that most NoSQL stores don't?**

Answer: Three things together: a schema and constraints the database enforces (types, uniqueness, foreign keys), so bad data is rejected regardless of which code wrote it; ACID transactions across any number of rows and tables, so related changes happen together or not at all; and flexible queries, including joins and aggregates the schema designer didn't anticipate, planned by the database using indexes. Many NoSQL stores offer pieces of this (single-item atomicity, secondary indexes, optional transactions), but usually with limits, or only for patterns modeled in advance.

The trap: saying relational databases "are consistent" and leaving it there. Name which guarantee matters for this design, and note that read replicas of a relational database can still return stale data.

**Q (Medium): What's the difference between replication and partitioning, and why do most systems use both?**

Answer: Replication keeps full copies of the same data on several machines: it gives availability (a copy survives a failure) and read throughput, but every copy must take every write, so it doesn't help write volume or data size. Partitioning splits the data so each machine holds a part: it spreads writes and storage, but on its own, losing a machine loses its part. Large systems partition for write throughput and size, and replicate each partition for availability and read capacity.

The trap: proposing read replicas to fix a write bottleneck. Each replica applies every write, so replicas add read capacity only.

**Q (Medium): Your system uses Postgres for orders, Redis for sessions and Elasticsearch for search. How do you keep them consistent?**

Answer: Make one store the source of truth for each piece of data, and derive the others from it. Postgres owns orders; Elasticsearch is fed from Postgres's change stream, either through a transactional outbox table or change data capture from the write-ahead log (8.9), so an order that commits is indexed shortly after and one that rolls back never is. Accept, and design the product for, the search index being a few seconds behind. Redis sessions have no other copy, so they're either treated as disposable (users log in again if lost) or replicated within Redis.

The trap: writing to the database and the search index separately from the application. When one write succeeds and the other fails, they drift, and nothing brings them back together.

**Q (Medium): "Document databases have no schema." Is that true?**

Answer: The database doesn't enforce one by default, but the schema still exists: every piece of code that reads a document expects certain fields with certain types. When the shape changes, old documents still have the old shape, so readers must handle every version that has ever been written, or the data must be migrated anyway. The advantages are real, since documents with varying fields are easy to store and adding a field needs no migration, but the cost is that validation moves into application code, where it's spread out and unenforced. Many teams add schema validation in the database (MongoDB supports it) to get some of that back.

The trap: choosing a document database to avoid schema design. The design work remains; it just isn't checked.

**Q (Low): When would you choose a distributed SQL database like Spanner or CockroachDB?**

Answer: When you need relational features and strong consistency (SQL, joins, multi-row ACID transactions) at a scale or geographic spread that a single primary can't serve: global financial ledgers, inventory across regions, multi-region apps that need consistent writes. They partition and replicate automatically and use consensus for every write. The costs are higher write latency (a quorum round trip, which across regions means tens of milliseconds or more), more complex operations or a managed-service bill, and performance that depends on data and key design to avoid cross-region transactions.

The trap: choosing it for a workload that fits on one Postgres primary. You pay consensus latency on every write for a scaling capacity you don't use.

## Self-Assessment

- [ ] State what a relational database guarantees, and which of those guarantees a given design depends on.
- [ ] Describe the four main NoSQL families, what each is good and bad at, and give an example of each.
- [ ] Choose a database for a design by listing its queries, volumes, consistency needs and data size, then check each query against the choice.
- [ ] Explain how relational and NoSQL databases each scale, and what replication and partitioning each contribute.
- [ ] Explain how to keep several stores consistent with one source of truth.

## Links

- **Builds on:** [2.8 Consistency models](../phase-02-fundamentals/08-consistency-models.md), [3.5 CAP and PACELC](../phase-03-non-functional/05-cap-and-pacelc.md)
- **Deeper in:** [6.1 Data modeling](../phase-06-databases/01-data-modeling.md), [6.2 NoSQL families](../phase-06-databases/02-nosql-families.md), [6.7 Replication](../phase-06-databases/07-replication.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md), [6.5 Transactions and isolation levels](../phase-06-databases/05-transactions-and-isolation-levels.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md)
- **Next:** [5.6 Key-value store](06-key-value-store.md)
