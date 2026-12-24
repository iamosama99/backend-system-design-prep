# 5.6 Key-value store

## Quick Reference

| | |
|---|---|
| Interface | `get(key)`, `put(key, value)`, `delete(key)`; values are opaque bytes |
| Reference design | Amazon's Dynamo, and the databases modeled on it (Cassandra, Riak, Voldemort, ScyllaDB) |
| Partitioning and replication | Consistent hashing with virtual nodes; each key on N nodes: its owner on the ring plus the next N − 1 distinct nodes |
| Consistency and availability | Tunable per request with N, R and W; sloppy quorums and hinted handoff during failures; read repair and Merkle-tree anti-entropy to converge afterwards |
| Biggest trap | "R + W > N, so it's strongly consistent": it makes read and write sets overlap, which is not the same as linearizable |

## What Is This?

A key-value store is the simplest kind of database: it maps a key to a value and supports looking up, writing and deleting by key. It doesn't understand the value, so there are no queries on its contents, no joins and usually no transactions across keys. In exchange, it can be spread across hundreds of machines, serve millions of requests per second with single-digit millisecond latency, and keep working when some of those machines fail.

"Design a key-value store" is a classic interview question because a good answer touches most of distributed data storage: partitioning, replication, consistency trade-offs, failure detection, conflict handling and the storage engine on each node. This page uses the Dynamo design, which is the standard reference answer.

## Why Does It Exist?

Many workloads are lookups by a known key at very high volume: shopping carts by user, sessions by token, user preferences, feature flags, product details by ID, the state behind a URL shortener. A relational database can do this, but a single primary caps the write volume, and features the workload doesn't need (joins, multi-row transactions, a query planner) cost latency and limit how the data can be spread. A key-value store gives up those features to scale horizontally, with no single machine that every write goes through, and to stay writable even while machines or links fail. Amazon built Dynamo because "add to cart" had to work even during failures; a cart that occasionally shows a removed item was acceptable, rejecting a customer's addition wasn't.

**Check yourself:** Why does giving up queries on the value make partitioning so much easier?

## How It Works

```mermaid
graph TB
  C[Client] --> CO[Coordinator node for key K]
  CO --> A[Replica A: owner of K]
  CO --> B[Replica B: next on ring]
  CO --> D[Replica C: next on ring]
  subgraph Each node
    IN[Incoming write] --> WAL[Commit log on disk]
    IN --> MT[Memtable in memory]
    MT -->|flush| SS[SSTables on disk]
  end
```

### Partitioning with consistent hashing

Keys are spread across nodes by hashing. Plain `hash(key) mod N` moves almost every key when a node is added or removed. Consistent hashing (7.1) places nodes and keys on the same ring of hash values; each key belongs to the first node found going clockwise from the key's position. Adding or removing a node moves only the keys in the affected arc, roughly 1/N of them.

With only one position per node, arcs are uneven and a departing node dumps all its load on one neighbor. So each physical node takes many positions on the ring, called **virtual nodes** (commonly 16 to 256 each). Load evens out, a failed node's keys spread across many survivors, and a bigger machine can take more virtual nodes.

### Replication

Each key is stored on N nodes (commonly N = 3): its owner on the ring and the next N − 1 *distinct physical* nodes clockwise, skipping virtual nodes that belong to a machine already chosen. The list of nodes responsible for a key is its **preference list**. Placement is made rack- or zone-aware, so the N copies don't share a failure domain.

There is no single leader. Any replica can accept a write for its keys, which is what keeps the store writable during failures, and what makes conflicting writes possible.

### Tunable consistency: N, R and W

Any node can receive a request and act as the **coordinator** for it. For a write, the coordinator sends it to all N replicas and reports success once W of them acknowledge. For a read, it asks the replicas and returns once R of them respond, picking the newest version among those replies.

- **R + W > N** (for example N = 3, R = 2, W = 2): every read set overlaps every write set in at least one node, so a read normally sees the latest acknowledged write.
- **W = 1:** fastest, most available writes; a write acknowledged by one node is lost if that node fails before replicating.
- **R = 1:** fastest reads; may return stale data.
- **W = N:** every replica must acknowledge; one slow or failed node blocks writes.

The client or the table chooses per request. Cassandra calls these consistency levels (ONE, QUORUM, ALL, LOCAL_QUORUM).

R + W > N does **not** make the store linearizable (2.8). With sloppy quorums (below) the sets may not overlap at all; with last-write-wins and skewed clocks a newer write can lose to an older one; a write that failed after reaching fewer than W nodes may still be visible to some reads and not others; and two concurrent reads during a write can see different values. Quorums give a high probability of fresh reads, not a guarantee. 7.2 covers this in depth.

### Sloppy quorums and hinted handoff

When a replica in the preference list is down or unreachable, a strict quorum would fail the request if fewer than W healthy replicas remain. A **sloppy quorum** instead writes to the next healthy node on the ring, beyond the usual N. That node stores the write with a **hint** naming the intended replica, and when the intended replica comes back, it hands the data over and deletes its copy. This is **hinted handoff**.

```mermaid
sequenceDiagram
  participant CO as Coordinator
  participant A as Replica A
  participant B as Replica B (down)
  participant C as Replica C
  participant D as Node D (stand-in)
  Note over CO: failure detector marks B down
  CO->>A: write K=v2
  CO->>C: write K=v2
  CO->>D: write K=v2, hint: for B
  A-->>CO: ack
  C-->>CO: ack
  Note over CO: W=2 reached, success
  Note over B: B recovers
  D->>B: hinted handoff K=v2
```

This keeps writes available during failures, at a cost: a read quorum taken from the usual replicas may not include the stand-in node holding the latest write, so R + W > N no longer guarantees overlap. Hints also pile up during long outages and are lost if the stand-in fails, so anti-entropy is still needed.

Not every Dynamo-style store does this. Riak uses sloppy quorums. Cassandra keeps its quorums strict: the coordinator stores hints for a down replica itself, and those hints don't count toward the consistency level (except at level ANY), so a QUORUM write still needs two real replicas to acknowledge it.

### Versioning and conflicts with vector clocks

Without a single leader, two clients can update the same key at the same time on different replicas, especially during a partition. The store needs to tell apart "this write replaced that one" from "these two writes happened concurrently".

- **Last-write-wins (LWW):** each write carries a timestamp and the highest wins. Simple, and what Cassandra does (per column, not per row), but concurrent writes are silently dropped, and clock skew (7.3) can make an older write win.
- **Vector clocks:** each version carries a list of (node, counter) pairs. If one version's clock is greater than or equal to another's in every entry, it supersedes it. If neither dominates, the writes were concurrent and both versions, called **siblings**, are kept and returned to the client on read. The client (or a merge function) reconciles them and writes back the result. Dynamo's cart merged siblings by taking the union of items, which is why a deleted item could reappear. A clock gains an entry for each node that coordinates a write to the key, so Dynamo truncated the oldest entries past about ten, and Riak later moved to dotted version vectors to avoid false siblings.
- **CRDTs:** data types whose concurrent updates always merge deterministically, such as counters, sets and maps (7.10).

For each kind of data, decide which applies: LWW is fine for a cache entry or a profile field where the latest value is all that matters; a cart, a counter or a document needs a merge.

### Read repair and anti-entropy with Merkle trees

Replicas drift apart: a write reached two of three replicas, a hint was lost, a node was down for a day. Two mechanisms bring them back:

- **Read repair:** when a read sees replicas with different versions, the coordinator sends the newest version to the stale ones. Cheap, but only repairs keys that are read.
- **Anti-entropy:** a background process compares replicas' data and fixes differences, including keys nobody reads. Comparing every key is too expensive, so each node builds a **Merkle tree** per key range: leaves are hashes of individual keys (or small groups), and each parent is the hash of its children. Two replicas compare root hashes; if they match, the range is identical. If not, they descend only into the subtrees whose hashes differ, finding the differing keys while exchanging only a small amount of data.

### Membership and failure detection with gossip

Every node needs to know which nodes exist, which ranges they own and which are up. A central coordinator would be a single point of failure, so Dynamo-style stores use **gossip**: every second or so, each node exchanges its view of the cluster with a few random peers, and changes spread through the cluster in a number of rounds proportional to the log of the cluster size. Failure detection is local: a node that stops responding to a peer is treated as down by that peer for routing, while permanent removal from the ring is an explicit administrative action, so a brief network blip doesn't trigger a costly rebalance. Many systems use a phi accrual detector, which judges suspicion from the history of heartbeat timings rather than a fixed timeout (7.9).

### The storage engine on each node: an LSM tree

Each node stores its keys in a log-structured merge tree (6.4), which suits write-heavy workloads:

1. A write is appended to a **commit log** on disk (sequential, so fast) for durability, then inserted into an in-memory sorted table, the **memtable**.
2. When the memtable fills, it's written to disk as an immutable sorted file, an **SSTable**.
3. A read checks the memtable, then SSTables from newest to oldest. A **Bloom filter** per SSTable (7.8) skips files that definitely don't contain the key, and an index inside each file finds the key's block.
4. **Compaction** merges SSTables in the background, keeping the newest version of each key and removing deleted ones, so reads don't have to check too many files.

Deletes are writes of a **tombstone** marker, not immediate removals: the tombstone must reach every replica and outlive any stale copy, or anti-entropy would bring the deleted value back. Tombstones are removed only after a grace period (10 days by default in Cassandra), so repair must run more often than that.

**Check yourself:** N = 3, W = 2, R = 2. One replica is down and a sloppy quorum writes to a stand-in. A read then goes to the two usual healthy replicas. Is it guaranteed to see the write?

## Design Walkthrough (RESHADED)

### Requirements

- **Functional:** `put(key, value)`, `get(key)`, `delete(key)`. Keys up to a few hundred bytes, values up to about 1 MB. No queries on values, no multi-key transactions.
- **Non-functional:** highly available for writes, even during node failures and network partitions; p99 latency under 10 ms within a region; scales horizontally by adding nodes; durable once acknowledged; tunable consistency per request.
- **Out of scope:** secondary indexes, range queries across keys, multi-region active-active (mention as an extension).

### Estimation

Assume 1 billion keys averaging 10 KB, 100,000 reads and 20,000 writes per second at peak. Data: 1B × 10 KB = 10 TB; with N = 3, 30 TB. At about 2 TB of usable disk per node (keeping room for compaction, which can temporarily need extra space), that's around 15–20 nodes for storage. Throughput: at QUORUM, each read touches two replicas and each write three, so the cluster does about 100,000 × 2 + 20,000 × 3 = 260,000 replica operations per second (360,000 if reads go to all three replicas to cut tail latency). Across 20 nodes that's 13,000–18,000 operations per node, or roughly 130–180 MB/s of 10 KB values, mostly read from SSD because 2 TB per node far exceeds memory. A node with NVMe SSDs and a 10 Gbps network handles that, so storage still sets the node count, but not by a wide margin. Plan for losing a node or a zone (4.4).

### Storage schema

Logically one table: `key → (value, version metadata)`, where the metadata is a vector clock or timestamp, plus a tombstone flag. Physically, each node stores its key ranges in an LSM tree with a commit log, memtable and SSTables.

### High-level design

Clients send requests to any node (through a load balancer, or directly using a cluster-aware client that knows the ring and goes straight to a replica). That node acts as coordinator: it hashes the key, finds the preference list on the ring and sends the request to the N replicas. Every node runs the same software: ring membership via gossip, a coordinator role, a replica role with an LSM storage engine, hinted handoff and anti-entropy in the background.

```mermaid
graph LR
  CL[Cluster-aware client] --> N1[Node 1]
  N1 --> N2[Node 2]
  N1 --> N3[Node 3]
  N1 --> N4[Node 4]
  N2 <-. gossip .-> N3
  N3 <-. gossip .-> N4
  N4 <-. gossip .-> N1
```

### API design

```typescript
interface KeyValueStore {
  get(key: string, opts?: { consistency?: "ONE" | "QUORUM" | "ALL" }): Promise<{ values: Versioned[] }>;
  put(key: string, value: Uint8Array, opts?: { context?: VersionContext; consistency?: "ONE" | "QUORUM" | "ALL" }): Promise<void>;
  delete(key: string, opts?: { context?: VersionContext }): Promise<void>;
}

interface Versioned {
  value: Uint8Array;
  context: VersionContext; // opaque vector clock, passed back on the next put
}
```

`get` may return several siblings when concurrent writes conflicted; the client merges them and passes their combined context back with its next `put`, which tells the store that the new value supersedes all of them.

### Detailed design

The mechanisms above, in the order an interviewer usually probes: consistent hashing with virtual nodes for partitioning; preference lists for replication; quorum reads and writes with chosen N, R and W; sloppy quorums and hinted handoff for temporary failures; vector clocks and siblings (or LWW, stated as a deliberate choice) for conflicts; read repair and Merkle-tree anti-entropy for convergence; gossip for membership; LSM trees per node.

### Evaluation

- **A node fails:** reads and writes continue through the other replicas and stand-ins; hints and anti-entropy restore the node's data when it returns. If it's gone for good, an operator removes it and its ranges are re-replicated from the survivors.
- **A partition splits the cluster:** with sloppy quorums or consistency ONE, both sides keep accepting writes (availability over consistency, 3.5), and conflicting writes become siblings that are merged later. With strict QUORUM, the side that can reach fewer than W of a key's replicas rejects writes for that key.
- **Hot key:** one key's traffic lands on its N replicas no matter how many nodes exist. Mitigate with a client-side cache, reading from any replica, or splitting the key (10.3).
- **Adding capacity:** a new node takes virtual nodes from many existing ones, streaming data from each, so the transfer is spread out.
- **Latency outliers:** the coordinator can send reads to all N replicas and return after the first R replies, so one slow node doesn't set the latency.

### Distinctive component

The combination that keeps writes available under failure: sloppy quorums with hinted handoff to accept writes when replicas are down, vector clocks to detect the conflicts this allows, and read repair plus Merkle-tree anti-entropy to converge afterwards. Being able to explain why each piece is needed, and what breaks without it, is the core of the question.

## Trade-offs

- **Leaderless vs single leader per partition:** leaderless replication (Dynamo, Cassandra) keeps writes available during failures and avoids failover pauses, but allows conflicting writes that must be reconciled. A single leader per partition (DynamoDB's current design, etcd, most relational databases) gives simpler consistency and no conflicts, at the cost of a brief unavailability for that partition during failover.
- **Choosing R and W:** larger values give fresher reads and safer writes; smaller ones give lower latency and higher availability. QUORUM/QUORUM is the common balance; W = 1 for data you can afford to lose; R = 1 for read-heavy data that tolerates staleness.
- **Vector clocks vs LWW:** vector clocks never silently lose a concurrent write but push merge logic onto clients and add metadata to every value. LWW is simple and cheap but drops concurrent writes and depends on clocks.
- **LSM vs B-tree storage:** LSM trees give fast, sequential writes but reads may touch several files, and compaction costs background I/O and can cause latency spikes (6.4).

## Numbers to Know

- Typical replication factor: N = 3, often one replica per availability zone.
- Virtual nodes per physical node: commonly 16–256 (Cassandra's default has moved from 256 to 16 in newer versions, paired with a smarter token allocator).
- Gossip: about once per second per node, to a few peers; changes reach a cluster of hundreds of nodes in seconds.
- Latency: key lookups in single-digit milliseconds at p99 within a region on SSDs.
- Cassandra's default tombstone grace period: 10 days; repair must complete on every node within it.

## Gotchas

- "R + W > N means strongly consistent": it makes read and write sets overlap in the normal case, but sloppy quorums, partial write failures, concurrent reads and last-write-wins with skewed clocks all allow stale or inconsistent reads. Call it "usually reads the latest write", not linearizable.
- No plan for conflicting concurrent writes: in a leaderless store, two clients can write the same key at once on different replicas. Say whether you use last-write-wins (and which data can tolerate a lost write) or vector clocks with merges, and what the merge does.
- Ignoring what happens to writes while a replica is down: without hinted handoff, writes either fail (strict quorum) or the down replica misses them until anti-entropy runs. Name hinted handoff for short outages and Merkle-tree repair for everything it misses.
- Deletes that come back: removing data without a tombstone, or not running repair within the tombstone grace period, lets a stale replica re-spread the deleted value.
- Hot keys: consistent hashing spreads keys evenly, not traffic; one very popular key still lands on N nodes.

**Check yourself:** For a shopping cart, a user session and a page-view counter stored in this design, would you use last-write-wins or a merge? Why?

## Interview Questions

**Q (High): With N = 3, R = 2, W = 2, is the store strongly consistent?**

Answer: No. R + W > N means a read's replica set overlaps the last successful write's set in at least one node, so in the normal case a read sees the latest acknowledged write. But that isn't linearizability. With sloppy quorums, the write may have gone to stand-in nodes outside the read set. A write that reached only one replica before failing isn't rolled back, so some reads see it and others don't. Two reads running concurrently with a write can return new then old. And with last-write-wins on timestamps, clock skew can let an older write win. Linearizable reads need more: strict quorums, plus read repair completing before the read returns, or a leader or consensus protocol per key.

The trap: "R + W > N means strongly consistent". It's an overlap guarantee under normal operation, not a consistency model.

**Q (High): Two clients update the same key at the same moment through different coordinators. What happens, and how should the store handle it?**

Answer: Both writes reach some replicas, possibly in different orders, and neither knows about the other. With last-write-wins, each replica keeps the write with the higher timestamp and the other is silently discarded; that's acceptable for data where only the latest value matters, as long as you accept losing one of two concurrent updates. With vector clocks, the replicas see that neither version descends from the other and keep both as siblings; a later read returns both, and the client merges them (union of cart items, maximum of two counters, or asking the user) and writes back a version that supersedes both. CRDT types make the merge automatic for counters and sets.

The trap: no plan for conflicting concurrent writes. In a leaderless store they're a normal event, not an edge case, so the design must say what happens.

**Q (High): One of a key's three replicas is down for an hour. What happens to writes for that key, and how does the replica catch up?**

Answer: Writes keep succeeding: with W = 2, the two healthy replicas suffice, and with a sloppy quorum the coordinator also writes to a stand-in node with a hint naming the down replica. When the replica returns, stand-ins hand the hinted writes over. Anything hints missed (a stand-in failed, hints expired after a configured window, or the outage was longer than the hint window) is found by anti-entropy: replicas compare Merkle trees of their key ranges and exchange only the keys that differ. Reads during the outage still work with R = 2 from the two healthy replicas, and read repair fixes stale copies it notices.

The trap: ignoring what happens to writes while a replica is down. Without hinted handoff and anti-entropy, the returning replica silently serves stale data.

**Q (Medium): Why do Dynamo-style stores use consistent hashing with virtual nodes rather than hash mod N?**

Answer: With hash mod N, changing N changes almost every key's position, so adding one node would move nearly all the data. Consistent hashing places nodes and keys on a ring, so adding or removing a node only moves keys in the arcs next to it, roughly 1/N of the data. Virtual nodes fix the remaining problems: with one point per node, arcs are uneven, and a failed node's whole load moves to a single neighbor. With many points per node, load is even, recovery and rebalancing traffic comes from many nodes in parallel, and bigger machines can take more points.

The trap: assuming consistent hashing fixes hot keys. It balances the number of keys per node, not the traffic to any one key.

**Q (Medium): How do replicas find out which keys differ without comparing every key?**

Answer: With Merkle trees. Each replica builds, per key range, a tree of hashes: each leaf is the hash of a key or a small bucket of keys, and each parent is the hash of its children. Two replicas compare root hashes; equal roots mean the whole range matches. If they differ, they compare children and descend only into subtrees whose hashes differ, so the amount of data exchanged grows with the number of differences, not the number of keys. The cost is rebuilding trees when data changes, which is why repair runs as a periodic background job.

The trap: relying on read repair alone. It fixes only keys that are read, so rarely read keys stay inconsistent indefinitely, including deletes that haven't reached every replica.

**Q (Medium): How does each node store data, and why an LSM tree?**

Answer: Writes are appended to a commit log for durability and inserted into an in-memory sorted memtable; when the memtable fills, it's flushed to disk as an immutable sorted SSTable. Reads check the memtable and then SSTables newest first, using a Bloom filter per file to skip those that can't contain the key. Background compaction merges SSTables and discards overwritten and deleted values. It suits a key-value store because writes are sequential appends, which disks handle at very high rates, and nothing is updated in place. The costs are reads that may touch several files and compaction work that competes with requests for I/O.

The trap: saying "LSM is faster" without qualifying it. It's faster for writes; reads and space use pay for it.

**Q (Medium): How do nodes know who's in the cluster and who's alive, without a central coordinator?**

Answer: Gossip. Every second or so, each node picks a few random peers and exchanges its view of membership: nodes, their token ranges, their heartbeat counters and status. Updates spread epidemically and reach every node in about log(cluster size) rounds. Each node detects failures locally from missed heartbeats, often with a phi accrual detector that adapts to normal timing variation, and routes around nodes it suspects. Permanently removing a node from the ring is an operator decision, so a transient failure doesn't trigger a large data movement.

The trap: declaring a node dead and rebalancing after a few missed heartbeats. A brief network blip then moves terabytes of data, and the node is back before the move finishes.

**Q (Low): A user deletes a key, and a week later it reappears. How?**

Answer: A replica missed the delete, for example it was down and hints had expired, and still held the old value. Deletes in these stores are tombstones that must reach every replica. If the tombstone was garbage-collected (after the grace period) before repair copied it to the stale replica, the next anti-entropy run sees a value on one replica and nothing on the others, and copies the value back. The fix is to run full repair more often than the tombstone grace period, and to keep the grace period longer than any expected replica outage.

The trap: treating deletes as removals in an eventually consistent store. A delete is a write that must replicate and outlive every stale copy.

**Q (Low): How would you make this store work across several regions?**

Answer: Place replicas in each region (for example three per region) and use local quorums, so requests only wait on replicas in their own region (LOCAL_QUORUM in Cassandra) while replication to other regions happens asynchronously. Users get local latency and the store survives a region failure. The cost is that two regions can accept conflicting writes for the same key concurrently, so conflict handling (LWW with its data loss, vector clocks or CRDTs) matters more, and a read in one region may not see a write just made in another. For data that needs cross-region consistency, use global quorums for those requests and accept the cross-region round trip.

The trap: using global quorums for every request. Every read and write then pays 100 ms or more across regions, which defeats the point of a low-latency store.

## Self-Assessment

- [ ] Explain consistent hashing with virtual nodes and how a key's preference list is chosen.
- [ ] Explain N, R and W, choose values for a given workload, and say precisely what R + W > N does and doesn't guarantee.
- [ ] Describe sloppy quorums and hinted handoff, and what they cost.
- [ ] Explain how vector clocks detect concurrent writes, and choose between last-write-wins and merging for a given kind of data.
- [ ] Describe read repair, Merkle-tree anti-entropy and why tombstones need a grace period.
- [ ] Walk through the full design in RESHADED order within 30 minutes.

## Links

- **Builds on:** [5.5 Databases: SQL vs NoSQL](05-sql-vs-nosql.md)
- **Deeper in:** [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md), [7.2 Quorums](../phase-07-distributed-systems/02-quorums.md), [7.9 Gossip and failure detection](../phase-07-distributed-systems/09-gossip-and-failure-detection.md), [7.10 Conflict resolution and repair](../phase-07-distributed-systems/10-conflict-resolution-and-repair.md), [6.4 Storage engines](../phase-06-databases/04-storage-engines.md), [7.3 Time and ordering](../phase-07-distributed-systems/03-time-and-ordering.md)
- **Next:** [5.7 CDN](07-cdn.md)
