# 6.3 Indexing

## Quick Reference

| | |
|---|---|
| What an index is | A separate sorted structure (usually a B-tree) that maps column values to rows, so a query finds rows without scanning the table |
| Composite index rule | Usable from the leftmost column onwards: equality columns first, then the range or sort column |
| Cost | Every index is updated on every insert, delete and change to its columns, and takes disk and memory |
| Sharded databases | A local index makes queries without the shard key ask every shard; a global index makes writes update another shard, usually asynchronously |
| Biggest trap | Adding indexes by guesswork, instead of from the queries and their query plans |

## What Is This?

An index is a copy of some columns of a table, kept sorted and organized so the database can jump to the rows it needs. Without one, finding the orders of customer 42 means reading every row of the orders table. With an index on `customer_id`, it means walking down a small tree to the entries for 42 and reading only those rows.

Indexes are the main tool for making reads fast in any database. They're also the most common place where designs go wrong in both directions: missing indexes that turn queries into full scans, and too many indexes that make every write slow.

## Why Does It Exist?

Tables are stored in whatever order rows were inserted (or, in some databases, by primary key). Any query that filters or sorts by another column has nothing to go on except reading the whole table. At a thousand rows that's instant. At a billion rows it's minutes of disk reads per query, and a few such queries can saturate the database.

An index trades write work and storage for read speed: it does the sorting once, at write time, so every later read can use it. Because reads usually outnumber writes many times over, that trade is usually worth it for the columns queries actually filter and sort on.

**Check yourself:** A table has 500 million rows. How many rows does `SELECT * FROM orders WHERE id = 123` read with and without an index on `id`?

## How It Works

### The B-tree

Almost every relational database (and MongoDB) uses a B-tree, strictly a B+tree, as its default index.

- Data is stored in fixed-size **pages** (8 KB in Postgres, 16 KB in MySQL's InnoDB).
- **Leaf pages** hold the index entries in sorted order: each entry is a key value plus a pointer to the row (or, in a clustered index, the row itself). Leaves are linked to their neighbors, so the database can walk along them in order.
- **Internal pages** hold separator keys and pointers to child pages. Each internal page has hundreds of children (the **fan-out**), so the tree is very shallow.

With a fan-out of around 500, three levels cover 125 million entries and four levels cover over 60 billion. The root and internal pages are small and heavily used, so they stay in memory; a lookup costs about one disk read for the leaf, plus one for the row.

```mermaid
graph TD
  R["Root: [ 400 | 800 ]"] --> I1["Internal: [ 100 | 200 | 300 ]"]
  R --> I2["Internal: [ 500 | 600 | 700 ]"]
  R --> I3["Internal: [ 900 | ... ]"]
  I1 --> L1["Leaf: 1..99"]
  I1 --> L2["Leaf: 100..199"]
  I2 --> L5["Leaf: 500..599"]
  L1 -. next leaf .-> L2
  L2 -. more leaves .-> L5
```

**Lookups:** walk from the root, choosing the child whose range contains the key, down to the leaf. O(log n) pages, and in practice three or four.

**Range scans:** find the first matching leaf entry, then walk the linked leaves in order until the range ends. `WHERE created_at BETWEEN '2026-12-01' AND '2026-12-07'` and `ORDER BY created_at LIMIT 20` both become a single descent followed by a sequential read, with no sorting step.

**Inserts:** find the leaf and add the entry. If the leaf is full, it **splits** into two half-full pages, and the parent gets a new separator (which can split the parent in turn). Sequential keys always insert at the right edge, so splits are cheap and pages end up full. Random keys (UUIDv4) insert all over the tree, causing more splits, half-empty pages and a working set that covers the whole index (6.1).

### Clustered and secondary indexes

- In **InnoDB (MySQL)**, the table itself is a B-tree ordered by primary key (a **clustered index**). Secondary indexes store the primary key value, so a lookup through a secondary index is two tree descents: secondary index → primary key → row.
- In **Postgres**, the table is an unordered heap, and every index, primary or not, points to a row's physical location.

Either way, a lookup through a secondary index that then needs columns not in the index has to fetch the row separately, often one random read per matching row. That's why the planner may skip an index when many rows match.

### Composite indexes and column order

A composite index on `(a, b, c)` is sorted by `a`, then by `b` within equal `a`, then by `c` within equal `a` and `b`, like a phone book sorted by last name then first name. That ordering decides which queries it helps:

| Query | Uses index (a, b, c)? |
|---|---|
| `WHERE a = 1` | Yes |
| `WHERE a = 1 AND b = 2` | Yes |
| `WHERE a = 1 AND b = 2 ORDER BY c` | Yes, and no sort needed |
| `WHERE a = 1 AND c = 3` | Partly: seeks on `a`, then filters every `a = 1` entry for `c` |
| `WHERE b = 2` | No efficient seek; the entries for `b = 2` are scattered |
| `WHERE a > 1 AND b = 2` | Seeks the range on `a`, but `b` can't narrow the seek after a range |

The rule (the **leftmost prefix rule**): an index is usable for a seek on any leading prefix of its columns; once a column is used for a range, the columns after it only filter. So the order to choose is:

1. Columns compared with **equality** first.
2. Then the column used for a **range or sort**.
3. Then, optionally, extra columns the query reads, to make it covering.

For "a customer's orders with status X, newest first": `(customer_id, status, created_at)`. Putting `created_at` first would make the index useless for this query. Some databases can "skip scan" an index whose leading column has few distinct values, but don't design around it.

### Covering indexes

If an index contains every column a query needs, the database answers from the index alone and never reads the table. This is an **index-only scan**, and it removes the per-row random read. Add the extra columns at the end of the key, or as non-key payload (`INCLUDE (total)` in Postgres and SQL Server).

```sql
CREATE INDEX orders_customer_status_created
  ON orders (customer_id, status, created_at DESC)
  INCLUDE (total);

-- Served entirely from the index:
SELECT created_at, total FROM orders
 WHERE customer_id = 42 AND status = 'shipped'
 ORDER BY created_at DESC LIMIT 20;
```

In Postgres, an index-only scan still checks the visibility map to see whether a page has rows that may be invisible to this transaction (6.6), so it works best on tables that are vacuumed regularly.

### Selectivity

**Selectivity** is the fraction of rows a condition matches. `email = ?` matches one row in millions (highly selective); `is_active = true` may match 90% (barely selective).

An index helps when it narrows the search a lot. When a condition matches a large share of the table, say more than 5–20% depending on the database and the storage, reading through the index costs a random row fetch per match, which is slower than scanning the table sequentially. The query planner estimates selectivity from column statistics (histograms, distinct counts) and picks a full scan when that's cheaper. Stale statistics are a common cause of bad plans.

For skewed columns, a **partial index** covers only the rare, interesting rows: `CREATE INDEX ON orders (created_at) WHERE status = 'pending'` is small, cheap to maintain, and fast for the job that processes pending orders.

### What indexes cost

- **Writes:** an insert updates every index on the table; an update changes every index whose columns changed; a delete removes entries from all of them. A table with ten indexes does about eleven tree updates per insert. In Postgres, changing an indexed column also disables the HOT optimization that lets updates skip index maintenance.
- **Memory:** indexes compete with data for the buffer cache. When the hot parts of the indexes no longer fit in memory, every index use becomes a disk read.
- **Storage:** indexes often add up to as much as the table itself.
- **Locking and migrations:** building an index on a large table takes time, and a normal build blocks writes. Use the online option (`CREATE INDEX CONCURRENTLY` in Postgres; online DDL in MySQL), 6.11.

So index from the queries: one well-ordered composite index often serves several queries, and an index no query uses is pure cost. Databases track index usage (`pg_stat_user_indexes` in Postgres), so unused ones can be found and dropped.

### Other index types

| Type | Good for | Example |
|---|---|---|
| Hash | Equality only; no ranges or sorting | Postgres hash index; hash-partitioned key-value stores |
| GIN (inverted) | "Contains" queries on multi-valued columns | Full-text search, JSONB keys, arrays |
| GiST / R-tree / SP-GiST | Spatial and range overlap | Geospatial queries (6.9), time ranges |
| BRIN | Very large tables physically ordered by a column | Append-only time-series tables, tiny index |
| Unique | Enforcing uniqueness as well as speeding lookups | `UNIQUE (email)` |
| Inverted index (search engine) | Relevance-ranked text search | Elasticsearch (5.15) |

### Secondary indexes in sharded databases

When a table is split across shards by a shard key (6.8), queries by the shard key go to one shard. Queries by any other indexed column depend on how the secondary index is partitioned.

**Local (document-partitioned) index:** each shard indexes only its own rows. Writes are cheap, because the index is updated on the same shard in the same transaction. But a query by the indexed column, without the shard key, can't know which shards hold matches, so it's sent to all of them and the results merged (**scatter-gather**). Latency is set by the slowest shard, and every shard does work for every such query, so adding shards doesn't add capacity for these queries. Used by MongoDB, Cassandra's built-in secondary indexes, Elasticsearch, and DynamoDB's local secondary indexes (which must share the table's partition key).

**Global (term-partitioned) index:** the index is itself partitioned by the indexed value, independently of the table. A query by that value goes to one index partition. But a write to the table must also update an index entry that may live on another shard, which means either a distributed transaction (slow) or an asynchronous update (the index lags behind the table). DynamoDB's global secondary indexes are updated asynchronously and are eventually consistent; Spanner and CockroachDB keep their global indexes transactionally consistent at the cost of a cross-range commit.

```mermaid
graph LR
  subgraph LOCAL["Local index: query by email hits every shard"]
    Q1[Query email=x] --> S1[Shard 1<br/>rows + index of its rows]
    Q1 --> S2[Shard 2<br/>rows + index of its rows]
    Q1 --> S3[Shard 3<br/>rows + index of its rows]
  end
  subgraph GLOBAL["Global index: query hits one index partition"]
    Q2[Query email=x] --> IP[Index partition for emails a-m]
    IP --> T2[Shard holding the row]
    W[Write to row] -.async or 2PC.-> IP
  end
```

Other ways to avoid scatter-gather: choose the shard key so the important queries include it; maintain your own lookup table (`users_by_email` keyed by email, pointing to the user ID), updated from the change stream; or send the query to a search index built for it.

### Reading a query plan

`EXPLAIN` shows the plan the database chose; `EXPLAIN ANALYZE` also runs the query and shows actual row counts and timings. What to look for:

- **Scan type:** `Seq Scan` (whole table), `Index Scan` (index, then table), `Index Only Scan` (index alone), `Bitmap Index Scan` (collect matching locations from one or more indexes, then read the table pages in order).
- **Estimated vs actual rows:** a large mismatch means stale statistics or correlated columns, and is the usual root cause of a bad plan.
- **Sort and join nodes:** a `Sort` on a large input means no index provides the order; a `Nested Loop` over many rows without an index on the inner side is quadratic.
- **Filters after the scan:** `Rows Removed by Filter` in the thousands means the index isn't selective enough for this query, or the column order is wrong.

Before, with only an index on `customer_id`:

```
Limit  (actual time=41.2..41.2 rows=20)
  ->  Sort  (actual time=41.2..41.2 rows=20)
        Sort Key: created_at DESC
        ->  Index Scan using orders_customer_idx on orders  (actual time=0.03..38.9 rows=27400)
              Index Cond: (customer_id = 42)
```

After, with `(customer_id, created_at DESC)`:

```
Limit  (actual time=0.03..0.06 rows=20)
  ->  Index Scan using orders_customer_created_idx on orders  (actual time=0.03..0.05 rows=20)
        Index Cond: (customer_id = 42)
```

The first reads 27,400 rows and sorts them to return 20; the second reads 20 rows already in order.

### Keyset pagination: an index-shaped query

`OFFSET 100000 LIMIT 20` reads and discards 100,000 rows. Paging by the last seen key instead uses the index to seek straight to the next page:

```typescript
async function ordersPage(customerId: string, after?: { createdAt: Date; id: string }) {
  // Index: (customer_id, created_at DESC, id DESC)
  // Two plain query shapes, so the cursor condition is always a seek on the index,
  // not hidden inside an OR the planner may not turn into an index condition.
  const { rows } = after
    ? await db.query(
        `SELECT id, created_at, total FROM orders
          WHERE customer_id = $1 AND (created_at, id) < ($2, $3)
          ORDER BY created_at DESC, id DESC
          LIMIT 20`,
        [customerId, after.createdAt, after.id])
    : await db.query(
        `SELECT id, created_at, total FROM orders
          WHERE customer_id = $1
          ORDER BY created_at DESC, id DESC
          LIMIT 20`,
        [customerId]);
  const last = rows.at(-1);
  return { rows, next: last ? { createdAt: last.created_at, id: last.id } : undefined };
}
```

The `id` breaks ties between orders created at the same instant, so no row is skipped or repeated.

**Check yourself:** A query filters on `status = 'shipped' AND created_at > now() - interval '1 day'`, and the only index is `(created_at, status)`. Is the column order right? What would you change?

## Trade-offs

| Decision | Gains | Costs |
|---|---|---|
| Add an index | Fast lookups, ranges and sorted reads on its columns | Slower writes, more memory and disk, longer migrations |
| Composite instead of several single-column indexes | One index serves filter and sort together, can be covering | Only helps queries that use its leading columns |
| Covering index | No table reads for the covered queries | Wider index, more write and memory cost |
| Partial index | Small and cheap for a skewed column | Only usable by queries whose condition matches the index's |
| Local secondary index (sharded) | Cheap, consistent writes | Queries without the shard key go to every shard |
| Global secondary index (sharded) | Single-partition queries by the indexed value | Cross-shard writes: slow if synchronous, stale if asynchronous |

A heavily written table (an event log at 50,000 inserts per second) should carry the minimum indexes. A read-heavy table queried in many ways can afford more. And for analytical scans over most of a table, indexes don't help at all; a column store does (6.10).

## Numbers to Know

- B-tree depth: 3–4 levels for hundreds of millions to tens of billions of rows, with fan-out in the hundreds.
- Page size: 8 KB in Postgres, 16 KB in InnoDB.
- A point lookup with the internal pages cached: about one disk read for the index leaf and one for the row, around 0.1 ms each on SSD.
- The planner usually prefers a full scan once a condition matches more than roughly 5–20% of rows.
- Each additional index adds roughly one more tree update per insert; write throughput often falls noticeably by the fifth to tenth index.

## Gotchas

- **Indexing every column.** Every index slows every write, takes memory, and usually goes unused, because single-column indexes rarely match real queries that filter on several columns and sort. Derive indexes from the actual queries, prefer a few composite indexes, and drop indexes the usage statistics show are unused.
- **The wrong column order in a composite index.** `(created_at, customer_id)` doesn't serve "a customer's latest orders"; `(customer_id, created_at)` does. Equality columns first, then the range or sort column.
- **A secondary index in a sharded database that turns every query into scatter-gather.** A local index on a non-shard-key column means every query by that column hits every shard; capacity for that query doesn't grow with more shards. Put the shard key in the important queries, or use a global index or lookup table and accept its write cost or lag.
- **Functions on indexed columns.** `WHERE lower(email) = ?` can't use an index on `email`; it needs an expression index on `lower(email)`. The same goes for implicit type casts.
- **Low-selectivity indexes.** An index on a boolean or status column alone is rarely used; a partial or composite index usually is.
- **Building an index on a large table without the online option**, which blocks writes for the whole build.
- **OFFSET pagination on deep pages**, which reads and throws away every earlier row.

**Check yourself:** Your users table is sharded by `user_id`. Login looks users up by email. What happens to login latency and capacity as you go from 4 shards to 64, and how would you fix it?

## Interview Questions

**Q (High): A query to show a customer's 20 most recent orders is slow. How do you investigate and fix it?**

Answer: Run `EXPLAIN ANALYZE` on it. If it shows a sequential scan, or an index scan on `customer_id` followed by a sort of thousands of rows, the fix is a composite index `(customer_id, created_at DESC)`: the database seeks to the customer and reads the first 20 entries already in order, with no sort. If the query only needs a few columns, add them with `INCLUDE` to make it an index-only scan. Then confirm the new plan and check that estimated and actual row counts agree.

The trap: guessing without reading the plan, or adding a single-column index on `created_at`, which doesn't narrow by customer.

**Q (High): How do you choose the column order in a composite index?**

Answer: From the query: columns compared with equality go first, then the one column used for a range or sort, then any columns added only so the index covers the query. The index is sorted by the first column, then the second within it, and so on, so it can seek on any leading prefix, and stops narrowing after the first range. For `WHERE tenant_id = ? AND status = ? AND created_at > ? ORDER BY created_at`, use `(tenant_id, status, created_at)`. Where several queries share a leading column, one index can often serve them all.

The trap: the wrong column order, such as putting the range column first. `(created_at, tenant_id)` makes the database scan every tenant's rows in the date range and filter.

**Q (High): Why not just index every column?**

Answer: Each index is a separate structure updated on every insert and delete and on every update to its columns, so ten indexes means about eleven writes per row insert, plus more locking and more WAL. Indexes take memory away from data in the buffer cache, so the working set stops fitting in RAM. And single-column indexes are often unused anyway, because real queries filter on several columns and sort, which one composite index serves better. The right set is derived from the queries, checked with query plans, and pruned using index usage statistics.

The trap: indexing every column "to be safe". It slows the write path and still misses the composite indexes the queries actually need.

**Q (High): Your database is sharded by user ID. How do you serve a lookup by email?**

Answer: A local secondary index on email exists on every shard, but a query by email can't know which shard has the user, so it would go to all of them: latency set by the slowest shard, and every shard doing work for every login, so more shards don't add login capacity. Better options: a global index or lookup table keyed by email (`email → user_id`), partitioned by email, so login is one lookup then one shard read. Keep it consistent either with a transaction across both (slow, needs distributed transactions) or by updating it from the change stream and handling the short window when a new email isn't yet in it, for example by checking uniqueness in the lookup table first at sign-up.

The trap: a secondary index in a sharded database that turns every query into scatter-gather, which gets worse, not better, as shards are added.

**Q (Medium): What's a covering index, and when is it worth it?**

Answer: An index that contains every column a query reads, so the database answers from the index alone (an index-only scan) and never fetches the rows. It removes a random read per matching row, which matters for hot queries that return many rows or run very often. It's worth it for a small number of high-volume queries reading a few narrow columns. It's not worth it for wide columns or queries that read many columns, because it makes the index large and every write more expensive.

The trap: making every index covering by adding many columns, which bloats indexes and pushes the working set out of memory.

**Q (Medium): The planner ignores your index and does a full table scan. Why might that be correct, and when isn't it?**

Answer: It's correct when the condition matches a large share of the table: fetching each matching row through the index is a random read, and past roughly 5–20% of rows a sequential scan is cheaper. It's wrong when the planner's estimate is off: stale statistics after a large data change, correlated columns it assumes are independent, or a function or type cast on the column that prevents index use. Check estimated versus actual rows in `EXPLAIN ANALYZE`, refresh statistics, and fix the query or add an expression or partial index.

The trap: forcing the index with a hint before understanding why the planner chose otherwise.

**Q (Medium): What's the difference between local and global secondary indexes in DynamoDB?**

Answer: A local secondary index shares the table's partition key and only provides another sort key within each partition; it's stored with the partition, updated in the same write, and can be read with strong consistency, but it only helps queries that already know the partition key. A global secondary index has its own partition and sort keys, so it serves queries by completely different attributes, but it's updated asynchronously, so reads are eventually consistent, and it has its own throughput; if it's under-provisioned, writes to the base table are throttled.

The trap: reading a GSI right after a write and expecting to see the write.

**Q (Low): Why can random UUID primary keys make inserts slow in a B-tree database?**

Answer: Random keys land on random leaf pages, so inserts touch pages all over the index, causing frequent page splits, half-full pages and a working set equal to the whole index. Once the index is larger than memory, many inserts need a disk read. Sequential or time-ordered keys (auto-increment, UUIDv7, Snowflake IDs) always insert at the right edge, keeping one hot page in memory and leaving pages full.

The trap: blaming UUIDs in general; time-ordered UUIDs (v7) avoid the problem while keeping coordination-free generation.

## Self-Assessment

- [ ] Draw a B-tree and explain a point lookup, a range scan and a page split.
- [ ] Choose a composite index and its column order for a given query, and say which other queries it can serve.
- [ ] Explain covering indexes, selectivity and partial indexes, and when the planner will skip an index.
- [ ] List what every additional index costs on writes, memory and migrations.
- [ ] Explain local vs global secondary indexes in a sharded database, and how to avoid scatter-gather.
- [ ] Read an `EXPLAIN ANALYZE` output and point to the cause of a slow query.

## Links

- **Builds on:** [6.1 Data modeling](01-data-modeling.md)
- **Deeper in:** [6.4 Storage engines](04-storage-engines.md), [6.9 Geospatial indexing](09-geospatial-indexing.md), [6.11 Zero-downtime migrations](11-zero-downtime-migrations.md), [10.1 Scaling reads](../phase-10-scaling-patterns/01-scaling-reads.md), [6.8 Sharding and partitioning](08-sharding-and-partitioning.md), [5.15 Distributed search](../phase-05-building-blocks/15-distributed-search.md)
- **Next:** [6.4 Storage engines](04-storage-engines.md)
