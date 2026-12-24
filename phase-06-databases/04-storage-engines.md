# 6.4 Storage engines

## Quick Reference

| | |
|---|---|
| B-tree | Updates pages in place; one sorted structure; predictable, fast reads. Postgres, MySQL InnoDB, SQL Server, MongoDB's WiredTiger |
| LSM tree | Buffers writes in memory, flushes sorted immutable files, merges them in the background (compaction). Cheap writes, costlier reads. Cassandra, RocksDB, ScyllaDB, HBase, Bigtable |
| Write-ahead log | Every change is appended and flushed to a log before it's acknowledged, so a crash can be replayed. Durability comes from the log, not the data files |
| Row vs column | Row stores keep a row's fields together (fetch one record fast); column stores keep each column together (scan and aggregate few columns over many rows fast) |
| Biggest trap | "LSM trees are faster": for writes, usually; reads and compaction cost more, and compaction can cause latency spikes |

## What Is This?

The storage engine is the part of a database that decides how data is laid out on disk and how it's read and written there. The query layer above it (SQL, CQL, a key-value API) turns requests into calls like "insert this key", "find this key", "scan from this key to that one"; the engine decides what that costs.

Two designs dominate transactional databases: the **B-tree**, which keeps one sorted structure and updates it in place, and the **log-structured merge tree (LSM tree)**, which never updates in place and instead writes new sorted files and merges them later. A third axis, **row vs column** layout, separates transactional databases from analytical ones.

You rarely choose a storage engine directly, but you choose databases, and the engine explains why Cassandra takes writes so cheaply, why its reads are less predictable, and why a column store can aggregate a billion rows in a second but struggles with single-row updates.

## Why Does It Exist?

Disks, including SSDs, are much faster at sequential I/O than at small random writes, and every write that must survive a crash has to reach durable storage. A database has to balance three costs that pull against each other:

- **Write amplification:** bytes written to disk per byte the application wrote.
- **Read amplification:** disk reads needed per query.
- **Space amplification:** disk space used per byte of live data.

No design minimizes all three. B-trees favor reads and space; LSM trees favor writes; column stores favor scans. The choice of engine is a choice of which cost to pay.

**Check yourself:** A workload writes 200,000 small events per second and reads each one rarely. Which of the three amplifications matters most, and which engine family does that point to?

## How It Works

### The write-ahead log

Both families start the same way. Before a change is applied to the main data structures, it's appended to a **write-ahead log (WAL)**, also called a redo log or commit log, and the log is flushed to disk with `fsync`. Only then is the write acknowledged.

Why: the main structures are updated in memory and written to disk later, in large batches. If the machine crashes before that, the log has every acknowledged change, and recovery replays it. Appending to a log is a sequential write, which is fast, and many concurrent transactions can share one flush (**group commit**), so the cost of `fsync` is spread across them.

The durability guarantee depends entirely on when the log is flushed relative to the acknowledgment:

| Setting | Behavior | Risk |
|---|---|---|
| Postgres `synchronous_commit = on` (default) | Flush WAL before acknowledging the commit | None on crash |
| Postgres `synchronous_commit = off` | Acknowledge, flush shortly after | Last few hundred ms of commits lost on crash (no corruption) |
| MySQL `innodb_flush_log_at_trx_commit = 1` (default) | Flush redo log on every commit | None on crash |
| MySQL `innodb_flush_log_at_trx_commit = 2` | Write to OS on commit, flush once a second | Up to ~1 s of commits lost if the OS or machine crashes |
| Cassandra `commitlog_sync: periodic` (default, 10 s) | Acknowledge, flush the commit log every 10 s | Up to 10 s on that node; relies on other replicas having the write |
| Redis AOF `appendfsync everysec` (common) | Flush the append-only file once a second | Up to ~1 s lost |

Relaxed settings are legitimate when replication provides the durability (the write is on other machines) or when losing the last second is acceptable. They're a bug when nobody knows they're set.

The WAL also has a second life: it's an ordered record of every change, which is what replicas apply (6.7) and what change data capture reads (8.9).

### B-trees

A B-tree (6.3) stores data in fixed-size pages, sorted by key. To change a row, the engine:

1. Appends the change to the WAL and flushes it.
2. Finds the page containing the key (usually already in the buffer cache) and modifies it in memory, marking it dirty.
3. Later, a background **checkpoint** writes dirty pages back to their place in the data files.

Reads walk the tree to one leaf: three or four page reads, mostly cached, so latency is low and predictable.

The costs: changing a 100-byte row eventually means writing a whole 8–16 KB page (and, in Postgres, the full page image into the WAL the first time it changes after a checkpoint, to guard against torn pages). Random inserts cause page splits and leave pages partly empty, using space. And updates in place need concurrency control on the page (latches) and, for MVCC, either undo logs (InnoDB) or new row versions that are cleaned up later (Postgres's VACUUM, 6.6).

### LSM trees

An LSM tree turns every write into a sequential write, and pays for it later.

**Write path:**

1. Append the write to the commit log.
2. Insert it into the **memtable**, an in-memory sorted structure (a skip list or balanced tree), typically tens to hundreds of MB.
3. When the memtable is full, freeze it and write it out as an **SSTable** (sorted string table): an immutable file of key-value pairs in key order, with a small index of key → offset and a Bloom filter. Then discard the corresponding commit log segment.

Updates and deletes are just new writes. An update writes the new value; a delete writes a **tombstone** marker. Old values remain in older SSTables until compaction removes them.

**Read path:**

1. Check the memtable.
2. Check SSTables from newest to oldest; the first one containing the key has the current value (or a tombstone).
3. For each SSTable, first ask its **Bloom filter**, a compact probabilistic structure that answers "definitely not here" or "maybe here" (7.8). With about 10 bits per key, false positives are around 1%, so most SSTables that don't hold the key are skipped without a disk read.

Range scans must merge results from the memtable and every SSTable whose key range overlaps. A whole-key Bloom filter can't help with that; RocksDB's prefix Bloom filters can, for scans bounded to one key prefix (all keys of one user, say).

```mermaid
graph TD
  W[Write] --> CL[(Commit log: append + fsync)]
  W --> MT[Memtable: sorted, in memory]
  MT -->|full: flush| L0[Level 0 SSTables]
  L0 -->|compaction| L1[Level 1 SSTables]
  L1 -->|compaction| L2[Level 2 SSTables: ~10x larger]
  R[Read] --> MT
  R -->|Bloom filter says maybe| L0
  R -->|Bloom filter says maybe| L1
  R -->|Bloom filter says maybe| L2
```

**Compaction** merges SSTables in the background: it reads several sorted files, merge-sorts them, keeps only the newest version of each key, drops tombstones whose data is gone (after a grace period, so deletes have reached every replica), and writes new files. Without it, reads would check ever more files and disk usage would grow forever. Common strategies:

| Strategy | How | Good for | Cost |
|---|---|---|---|
| Size-tiered | Merge several SSTables of similar size into one bigger one | Write-heavy workloads | High space amplification (can temporarily need 2× disk); a key may be in many files, so reads check more |
| Leveled | Organize files into levels, each about 10× larger, with non-overlapping key ranges per level; push data down level by level | Read-heavy or update-heavy workloads | High write amplification (data is rewritten at every level, 10–30×) |
| Time-window | Group SSTables by time window; never merge across windows; drop whole windows when their TTL expires | Time-series data with TTLs | Poor if data arrives out of order or is updated |

**Compaction stalls.** Compaction competes with foreground traffic for disk bandwidth and CPU. If writes arrive faster than compaction can merge, files pile up: reads check more SSTables, latency rises, and engines protect themselves by slowing or stopping writes (RocksDB "write stalls" when level 0 has too many files). The result is periodic latency spikes, often at p99, that don't match any change in traffic. Mitigations: provision disk I/O headroom for compaction, rate-limit it, pick the strategy that matches the workload, and monitor pending compaction bytes and SSTables per read.

**Tombstones.** A table where rows are deleted often (a queue modeled in Cassandra) fills with tombstones that every read has to skip until compaction removes them; Cassandra warns and eventually fails queries that scan too many.

### A toy LSM tree in TypeScript

```typescript
const TOMBSTONE = Symbol("tombstone");
type Value = string | typeof TOMBSTONE;

interface SSTable { entries: Map<string, Value>; mightContain(key: string): boolean } // sorted on disk in reality

class ToyLsm {
  private memtable = new Map<string, Value>();
  private sstables: SSTable[] = []; // newest first

  async put(key: string, value: Value) {
    await this.commitLog.appendAndFsync(key, value); // durability first
    this.memtable.set(key, value);
    if (this.memtable.size >= 100_000) this.flush();
  }

  delete(key: string) { return this.put(key, TOMBSTONE); }

  get(key: string): string | undefined {
    const fromMem = this.memtable.get(key);
    if (fromMem !== undefined) return fromMem === TOMBSTONE ? undefined : fromMem;
    for (const table of this.sstables) {
      if (!table.mightContain(key)) continue;   // Bloom filter: skip without disk I/O
      const v = table.entries.get(key);
      if (v !== undefined) return v === TOMBSTONE ? undefined : v; // newest wins
    }
    return undefined;
  }

  private flush() {
    this.sstables.unshift(writeSortedImmutableFile(this.memtable));
    this.memtable = new Map();
    // A background compactor later merges sstables, keeping the newest value per key.
  }

  private commitLog = { appendAndFsync: async (_k: string, _v: Value) => {} };
}
declare function writeSortedImmutableFile(m: Map<string, Value>): SSTable;
```

### B-tree vs LSM

| | B-tree | LSM tree |
|---|---|---|
| Write cost | Random page writes; a small change rewrites a whole page | Sequential appends and flushes; cheap per write, but compaction rewrites data many times |
| Write amplification | Depends on batching: a whole page written per checkpoint, plus WAL and full-page images. Small random updates over a large table can cost tens of × or more | Low for size-tiered, 10–30× for leveled |
| Read cost | One tree descent, predictable | Memtable + possibly several SSTables; Bloom filters help point reads, not range scans |
| Space | Partly empty pages after splits | Old versions and tombstones until compaction; size-tiered may need 2× headroom |
| Latency profile | Steady | Good on average, with spikes when compaction falls behind |
| Compression | Per page, modest | Immutable sorted files compress well |
| Best fit | Read-heavy and mixed OLTP; heavy transactional workloads | Write-heavy, append-mostly data: events, messages, time-series, metrics |

### Which databases use which

| Engine | Databases |
|---|---|
| B-tree | Postgres, MySQL (InnoDB), SQL Server, Oracle, SQLite, MongoDB (WiredTiger, by default), LMDB |
| LSM tree | Cassandra, ScyllaDB, HBase, Bigtable, LevelDB, RocksDB, and databases built on RocksDB or its relatives: CockroachDB (Pebble), TiDB (TiKV), YugabyteDB, MyRocks (MySQL on RocksDB) |
| Column-oriented | ClickHouse, Snowflake, BigQuery, Redshift, DuckDB, Apache Druid; Parquet and ORC as file formats |

### Row vs column storage

A **row store** keeps all the columns of a row together on the same page. Reading or writing one whole record is one page access, which is what transactional workloads do: load an order, update an account.

A **column store** keeps each column in its own file or segment, with values in the same row order. A query like `SELECT avg(total) FROM orders WHERE created_at > ...` reads only the `total` and `created_at` columns, maybe 2 of 40, and skips the other 95% of the data. Values in a column are similar, so they compress very well (dictionary encoding for repeated strings, run-length encoding for sorted or repeated values, delta encoding for timestamps), often 5–10× or more. And the engine processes columns in tight vectorized loops over arrays of values.

The cost is writes: inserting one row touches every column file, and updating one row in place is expensive. Column stores therefore batch writes, typically buffering recent rows in a row-oriented area and merging them into columnar segments in the background, much like an LSM tree. They're built for analytics, not for serving a user's request to update their profile (6.10).

```mermaid
graph LR
  subgraph ROW["Row store: pages hold whole rows"]
    P1["id=1, cust=7, total=30, status=paid, ..."]
    P2["id=2, cust=9, total=12, status=new, ..."]
  end
  subgraph COL["Column store: files hold one column"]
    C1["id: 1, 2, 3, ..."]
    C2["total: 30, 12, 55, ..."]
    C3["status: paid, new, paid, ... (dictionary encoded)"]
  end
```

**Check yourself:** Why does a column store compress a `country` column so much better than a row store compresses the same data?

## Trade-offs

- **B-tree when** reads dominate or latency must be steady, the workload is transactional with updates in place, and the data is a working set that fits mostly in memory. Most OLTP systems belong here, which is why Postgres and MySQL are the defaults.
- **LSM when** writes dominate and are mostly appends or blind overwrites (no read before write), the data is large relative to memory, and reads are mostly by key or recent range. Accept higher and spikier read latency, and budget disk bandwidth for compaction.
- **Leveled vs size-tiered compaction** is a choice between write amplification and read and space amplification within the LSM family.
- **Column store when** queries scan and aggregate many rows over few columns; never as the store behind a user-facing write path.
- **Relaxing the log flush** buys write throughput and lower commit latency at the cost of losing the last moments of acknowledged writes in a crash. Acceptable only if replication covers it or the data is disposable, and only if it's a conscious decision.

## Numbers to Know

- Page sizes: 8 KB (Postgres), 16 KB (InnoDB).
- Memtable: typically 64 MB to a few hundred MB; SSTables in leveled compaction often 64–256 MB each; each level about 10× the one above.
- Write amplification: leveled LSM 10–30×; size-tiered lower; B-tree anywhere from a few × (many changes per page between checkpoints) to well above LSM (one small change per page on a table much larger than memory).
- Bloom filter: about 10 bits per key for a 1% false positive rate.
- `fsync` latency: tens of microseconds on enterprise NVMe with power-loss protection; milliseconds on many cloud and consumer disks. Group commit amortizes it across transactions.
- Column store compression: commonly 5–10× over raw row data, more for low-cardinality columns.

## Gotchas

- **"LSM trees are always faster."** They're faster for writes. Point reads may check several SSTables, range scans merge many files, and compaction uses disk bandwidth and rewrites data many times. For read-heavy workloads with steady latency requirements, a B-tree is often better.
- **Compaction stalls and latency spikes.** When compaction falls behind a write burst, reads slow down and the engine throttles or stalls writes. These spikes show up at p99 with no matching traffic change. Leave I/O headroom, monitor compaction backlog, and pick a strategy that fits the workload.
- **Acknowledging writes before the log is flushed.** With relaxed flush settings (`synchronous_commit = off`, `innodb_flush_log_at_trx_commit = 2`, Cassandra's periodic commit log, Redis `everysec`), a crash loses writes the client was told succeeded. Know the setting, and if it's relaxed, make sure replication to other machines is what you're relying on.
- **Delete-heavy patterns on LSM stores**, such as a queue in Cassandra, which fill with tombstones that slow every read.
- **Read-before-write on LSM stores** (check a value, then update it): the read is the expensive part, which removes the write advantage.
- **Running OLTP on a column store**, or analytics on a row store; each is an order of magnitude off for the other workload (6.10).

**Check yourself:** A team models a work queue in Cassandra: insert a row per job, delete it when done. After a week, reads of the queue partition slow to seconds. Why, and what would you use instead?

## Interview Questions

**Q (High): Explain how an LSM tree handles writes and reads, and why it's good for write-heavy workloads.**

Answer: A write is appended to a commit log and inserted into an in-memory sorted memtable, then acknowledged. When the memtable fills, it's written as an immutable sorted file (SSTable). So every disk write is sequential, with no random page updates. A read checks the memtable, then SSTables from newest to oldest, using each SSTable's Bloom filter to skip files that certainly don't contain the key. Background compaction merges SSTables, keeping the newest version of each key and dropping deleted data. That's why it suits high write volumes of mostly appended data: writes are cheap, and the read and merge costs are paid later in the background.

The trap: "LSM trees are always faster". Reads may touch several files and compaction rewrites data repeatedly, so read-heavy or latency-sensitive workloads can do worse than on a B-tree.

**Q (High): What is a write-ahead log, and what happens if the database acknowledges a write before flushing it?**

Answer: An append-only file where every change is recorded and flushed to disk before the main data structures are updated or the write is acknowledged. After a crash, the database replays the log to recover every acknowledged change. If the database acknowledges before the flush (to save the `fsync` latency), a crash in that window loses writes the client believes are committed. Some settings do this deliberately: Postgres with `synchronous_commit = off`, MySQL with `innodb_flush_log_at_trx_commit = 2`, Cassandra's default periodic commit log. That's acceptable when the write is also on other replicas or when losing the last second is fine, but it should be a known decision.

The trap: acknowledging writes before the log is flushed and then claiming the system is durable. Durability depends on the flush (or replication) happening before the acknowledgment.

**Q (Medium): Your Cassandra cluster shows p99 latency spikes every few hours that don't correlate with traffic. What's a likely cause?**

Answer: Compaction. When it runs, or falls behind after a burst of writes, it competes with reads for disk and CPU, and while it's behind, reads have to check more SSTables. Check pending compactions, SSTables read per query, disk utilization and tombstone warnings. Fixes: more disk I/O headroom, throttling compaction throughput, a compaction strategy that fits the data (leveled for read-heavy, time-window for TTL'd time-series), and removing delete-heavy patterns that create tombstones.

The trap: ignoring compaction stalls and latency spikes, and scaling the cluster for traffic when the problem is background I/O.

**Q (Medium): Compare B-trees and LSM trees in terms of read, write and space amplification.**

Answer: B-trees have low read amplification (one root-to-leaf path, mostly cached), write amplification that depends on how many changes hit a page before it's written back (a single 100-byte change to an 8 KB page is about 80×, plus the WAL), and some space waste from partly empty pages. LSM trees have low write cost per operation but write amplification from compaction (10–30× with leveled compaction, less with size-tiered), higher read amplification (a key may be in several files; Bloom filters help point reads but not ranges), and space amplification from obsolete versions and tombstones waiting for compaction. Choosing between them is choosing which cost to pay.

The trap: saying B-trees have low write amplification because they update in place. Writing whole pages for small random changes can cost more than LSM compaction.

**Q (Medium): Why are column stores much faster for analytics, and why don't we use them for everything?**

Answer: Analytical queries read a few columns across many rows. A column store reads only those columns, compresses each one well because its values are similar, and processes them in vectorized loops, so scanning and aggregating billions of values takes seconds. They're poor at transactional work: inserting or updating one row touches every column's storage, so writes are batched and point updates are expensive. A user-facing application that reads and writes individual records needs a row store.

The trap: assuming a fast analytics database can also serve the application's write path.

**Q (Low): What's a Bloom filter doing inside an LSM tree?**

Answer: Each SSTable has a Bloom filter over its keys. Before reading an SSTable for a point lookup, the engine asks the filter, which answers "definitely not here" or "possibly here". With about 10 bits per key, false positives are around 1%, so nearly every SSTable that doesn't contain the key is skipped without disk I/O. That keeps point-read amplification low despite many files. It doesn't help range scans, which must check every SSTable whose key range overlaps.

The trap: claiming Bloom filters make LSM range scans cheap. A whole-key filter only answers exact-key lookups; at most, a prefix filter helps scans within one prefix.

## Self-Assessment

- [ ] Describe the write path and read path of an LSM tree, including memtable, SSTables, compaction and Bloom filters.
- [ ] Describe how a B-tree engine applies a change and recovers from a crash using the WAL.
- [ ] Explain read, write and space amplification, and how B-trees, size-tiered and leveled LSM compare on each.
- [ ] Explain how WAL flush settings affect durability, and name the relaxed settings in a few databases.
- [ ] Explain why column stores suit analytics and not transactional workloads.
- [ ] Name which engine a given database uses.

## Links

- **Builds on:** [6.3 Indexing](03-indexing.md)
- **Deeper in:** [6.10 OLTP vs OLAP](10-oltp-vs-olap.md), [7.8 Probabilistic data structures](../phase-07-distributed-systems/08-probabilistic-data-structures.md), [10.2 Scaling writes](../phase-10-scaling-patterns/02-scaling-writes.md), [6.7 Replication](07-replication.md)
- **Next:** [6.5 Transactions and isolation levels](05-transactions-and-isolation-levels.md)
