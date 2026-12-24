# 7.2 Quorums

## Quick Reference

| | |
|---|---|
| N, R, W | N replicas per key; a write succeeds when W acknowledge; a read waits for R replies and takes the newest version |
| R + W > N | Every read set shares at least one replica with every write set, so a read normally reaches a replica that has the latest acknowledged write |
| Tuning | N = 3: W = 2, R = 2 balanced; W = 1, R = 3 fast writes; W = 3, R = 1 fast reads but one slow node blocks writes |
| Sloppy quorums | When usual replicas are down, write to stand-in nodes with a hint (hinted handoff). Stays writable, but reads may no longer overlap the write |
| Biggest trap | "R + W > N means strongly consistent." Overlap makes fresh reads likely, not linearizable: partial writes, concurrent reads, clock-based conflict resolution and sloppy quorums all break it |

## What Is This?

A quorum is the minimum number of replicas that must take part in an operation for it to count. In a leaderless replicated store (Dynamo, Cassandra, ScyllaDB, Riak; 5.6), each key lives on N replicas, and there is no leader to order writes. Instead:

- A **write** is sent to all N replicas and reported successful once **W** of them acknowledge.
- A **read** is sent to the replicas and returns once **R** of them reply; the coordinator picks the newest version among the replies.

N, R and W are knobs. Choosing them decides how many failures reads and writes can survive, how fast each is, and how likely a read is to see the latest write.

Majority quorums also sit inside consensus protocols (7.4), where a leader needs a majority of acknowledgments to commit. That's the same counting argument used with more machinery, and the extra machinery is what turns "likely fresh" into "linearizable".

## Why Does It Exist?

Single-leader replication (6.7) routes every write through one node. If the leader fails, writes stop until a failover completes, and the failover itself risks lost writes and split brain. Leaderless replication avoids the leader entirely: any replica can take a write, so there is no failover, and the system keeps accepting reads and writes while some replicas are down.

That raises an obvious question: if writes go to "some" replicas and reads come from "some" replicas, how does a read find the latest write? Quorums answer it. If writes always reach W replicas and reads always consult R, and R + W > N, then the two sets of replicas must share at least one member. That shared replica has the write.

Quorums also help latency. Waiting for W of N rather than all N means the slowest replica doesn't set the response time: with N = 3 and W = 2, the write completes when the second-fastest replica answers, which cuts tail latency when one node is in a garbage-collection pause or a slow disk.

**Check yourself:** N = 5, W = 3. What's the smallest R that guarantees a read set overlaps every write set, and how many replicas can be down while both reads and writes still succeed?

## How It Works

### The overlap argument

There are N replicas. A successful write is on at least W of them. A read contacts R of them. If R + W > N, the two groups can't fit side by side within N replicas without sharing at least one, by the pigeonhole principle. That replica has the write, and since each value carries a version (a timestamp or a vector clock), the coordinator can tell which reply is newest.

```mermaid
graph TB
  subgraph Replicas["N = 3 replicas of key K"]
    A[Replica A: v2]
    B[Replica B: v2]
    C[Replica C: v1, missed the write]
  end
  W[Write v2, W = 2] --> A
  W --> B
  R[Read, R = 2] --> B
  R --> C
  B -->|v2 is newest| RES[Read returns v2]
  C -->|v1| RES
```

The write reached A and B. The read asked B and C. B is in both sets, so the read sees v2 even though C is stale.

### Choosing N, R and W

N is usually 3 (or 3 per data center). W and R are chosen per table or per request. Cassandra calls them consistency levels: `ONE`, `TWO`, `QUORUM` (a majority of N: ⌊N/2⌋ + 1), `ALL`, plus `LOCAL_QUORUM` and `EACH_QUORUM` for multiple data centers.

| N = 3 | W | R | R + W > N? | Writes survive | Reads survive | Good for |
|---|---|---|---|---|---|---|
| Balanced | 2 | 2 | Yes | 1 node down | 1 node down | The default for most data |
| Fast writes | 1 | 3 | Yes | 2 nodes down | 0 nodes down | Write-heavy data read rarely |
| Fast reads | 3 | 1 | Yes | 0 nodes down | 2 nodes down | Read-heavy data written rarely, if writes may stall |
| Fastest, weakest | 1 | 1 | No | 2 nodes down | 2 nodes down | Caches, metrics, data where staleness is fine |

What each knob costs:

- **Higher W:** writes wait for more replicas (slower, and more likely to fail when nodes are down) but are on more machines when acknowledged (more durable).
- **Higher R:** reads wait for more replicas and do more work, but are more likely to see the latest write and to detect stale replicas.
- **W = N or R = N:** a single slow or failed replica blocks that operation. `ALL` is rarely right.
- **N = 5 with W = R = 3:** survives 2 failures for both reads and writes, at the cost of 5 copies.

For tolerating f failed replicas while keeping overlap, majority quorums are the usual choice: N = 2f + 1, W = R = f + 1.

### Writes and reads, step by step

The coordinator is whichever node received the client's request (or a cluster-aware client library):

```typescript
type Versioned = { value: string; ts: number }; // LWW: timestamp decides which is newer

async function quorumWrite(replicas: Replica[], key: string, v: Versioned, w: number) {
  // Send to all N, succeed as soon as W acknowledge. The others keep trying in the background.
  let acks = 0;
  let failures = 0;
  return new Promise<void>((resolve, reject) => {
    for (const r of replicas) {
      r.put(key, v, { timeoutMs: 200 }).then(
        () => { if (++acks === w) resolve(); },
        () => { if (++failures > replicas.length - w) reject(new Error("quorum not reached")); },
      );
    }
  });
}

async function quorumRead(replicas: Replica[], key: string, r: number): Promise<Versioned | null> {
  const replies = await firstN(replicas.map((rep) => rep.get(key).then((v) => ({ rep, v }))), r);
  const newest = replies.reduce<Versioned | null>(
    (best, { v }) => (v && (!best || v.ts > best.ts) ? v : best), null);
  // Read repair, background form: push the newest version to stale replicas without waiting.
  // Blocking read repair would await these puts before returning.
  if (newest) {
    for (const { rep, v } of replies) {
      if (!v || v.ts < newest.ts) void rep.put(key, newest);
    }
  }
  return newest;
}
```

`firstN` resolves with the first R successful replies. Note what the write path does when it fails: replicas that already applied the write keep it. Nothing is rolled back. That matters below.

### Read repair

When a read sees replicas disagree, the coordinator writes the newest version back to the stale ones. That's **read repair**. It's cheap because it piggybacks on reads that were happening anyway, and it quickly heals keys that are read often.

Two forms:

- **Blocking (foreground):** the coordinator repairs the stale replicas among those it read **before** answering. Cassandra does this for quorum reads. It costs latency on reads that find a mismatch, but it makes reads monotonic: once one quorum read returns a value, a later quorum read can't return an older one, because the value is now on a majority.
- **Background:** the coordinator answers immediately and repairs afterwards, or reads extra replicas beyond R to check them. Faster, but weaker.

Read repair only fixes keys that are read. Data that is rarely read can stay inconsistent indefinitely, which is why stores also run **anti-entropy**: a background comparison of replicas using Merkle trees, so only differing ranges are exchanged (7.10).

### Sloppy quorums and hinted handoff

A **strict quorum** only counts acknowledgments from the key's N designated replicas (its preference list on the ring, 7.1). If two of three are down and W = 2, the write fails.

A **sloppy quorum** counts acknowledgments from any healthy nodes. When a designated replica is unreachable, the coordinator writes to the next healthy node on the ring instead, with a **hint** saying which replica the write was meant for. When that replica comes back, the stand-in sends it the write and deletes its copy: **hinted handoff**. Dynamo and Riak worked this way, so writes stay available as long as any W nodes in the cluster are reachable.

```mermaid
sequenceDiagram
  participant CO as Coordinator
  participant A as Replica A
  participant B as Replica B (unreachable)
  participant C as Replica C (unreachable)
  participant D as Node D (stand-in)
  CO->>A: write K = v2
  CO->>D: write K = v2, hint: for B
  A-->>CO: ack
  D-->>CO: ack
  Note over CO: W = 2 counted, write succeeds
  Note over B,C: B and C return. A read that asks only B and C gets v1 twice
  D->>B: hinted handoff K = v2 (when B returns)
```

The catch: the write is on A and D, and the read quorum is drawn from A, B and C. A read that reaches B and C (once reachable again but before the hint arrives) gets two stale replies and returns the old value, even though R + W > N. Sloppy quorums trade the overlap guarantee for write availability. Hints also have limits: they're stored only for a window (Cassandra stops collecting hints for a node after it has been down 3 hours by default), and they're lost if the stand-in fails, so anti-entropy is still needed.

Cassandra uses hints differently: hinted writes don't count towards the consistency level (except the special level `ANY`). Its quorums are strict, and hints only speed up recovery. Check which behavior a system has before relying on overlap.

### Why quorums alone don't give linearizability

Linearizability (2.8) means the system behaves like a single copy: once any read returns a value, every later read returns that value or a newer one. R + W > N gets close, but these all break it:

1. **Concurrent reads during a write.** A write has reached one of three replicas so far. Reader 1's quorum includes that replica and returns the new value. Reader 2, starting after Reader 1 finished, picks two replicas that don't have it yet and returns the old value. The value went forward, then backward. Blocking read repair before answering fixes this particular case.
2. **Failed writes leave partial state.** A write reaches one replica, misses W, and the client is told it failed. But it isn't rolled back, so later reads may or may not return it depending on which replicas they hit, and read repair may spread a write the client believes didn't happen.
3. **Concurrent writes and last-write-wins.** Two clients write the same key at once. Replicas may receive them in different orders, and with LWW the one with the higher timestamp wins. If clocks are skewed (7.3), a write that happened later in real time can lose to an earlier one, silently.
4. **Sloppy quorums.** As above, the read and write sets may not overlap at all.
5. **Replica replacement.** A failed replica is rebuilt from a replica that missed some writes, so the count of replicas holding a value drops below W without anyone noticing.
6. **No compare-and-set.** Even with blocking read repair, quorum reads and writes act like registers that only support read and overwrite. "Set to X only if currently Y" needs all replicas to agree on an order of operations, which requires consensus (7.4). Cassandra's lightweight transactions (`IF NOT EXISTS`, `IF balance = ...`) run a Paxos round for exactly this reason, at several times the cost of a normal write.

So: quorums give a high probability of reading recent data and good availability. For uniqueness checks, counters that must not go wrong, or anything where one client must see another client's acknowledged write, use a consensus-based store or the system's linearizable mode (conditional writes or lightweight transactions).

### Multiple data centers

With replicas in several regions, a quorum across all of them pays an inter-region round trip on every operation. Common choices:

- **`LOCAL_QUORUM`:** a majority of the replicas in the local data center. Fast, and keeps working if another region is cut off. But a read in Europe doesn't overlap a write acknowledged only in the US, so cross-region reads can be stale until replication catches up.
- **`EACH_QUORUM`** (for writes): a majority in every data center. Cross-region overlap, but every write waits on the slowest region and fails if any region is unreachable.
- **Global `QUORUM`:** a majority of all replicas across regions. Overlap everywhere, at inter-region latency.

Most systems use `LOCAL_QUORUM` and design around cross-region staleness, for example by giving each user a home region (9.7).

### Quorums in consensus

Raft and Paxos (7.4) also use majorities: a leader commits an entry once a majority of nodes have stored it, and a candidate becomes leader only with votes from a majority. Any two majorities overlap, and voters refuse a candidate whose log is less up to date than their own, so a new leader is guaranteed to have every committed entry. The difference from Dynamo-style quorums is that consensus also fixes a single order of writes (through the leader and the log) and fences old leaders by term number. That's what makes it linearizable, and it's why it costs more.

**Check yourself:** N = 3, W = 2, R = 2. A write reaches replica A, then times out on B and C, and the client gets an error. What can later reads return, and does the client's retry make it better or worse?

## Trade-offs

- **Higher R and W vs lower:** higher values raise the chance of fresh reads and the durability of acknowledged writes, and cost latency and availability; lower values are faster and survive more failures but read stale data more often and risk losing writes acknowledged by a single replica.
- **Strict vs sloppy quorums:** strict quorums keep the overlap property but reject writes when designated replicas are down; sloppy quorums keep accepting writes and give up overlap until hints are delivered.
- **Blocking vs background read repair:** blocking repair makes quorum reads monotonic at the cost of extra latency on mismatches; background repair is faster but allows a value to appear and then vanish.
- **Leaderless quorums vs a leader with consensus:** quorums avoid failover and stay available through node failures, but give eventual consistency with tunable freshness and need conflict resolution. Consensus gives linearizability and a single order, but every write goes through one leader and needs a majority, and a partitioned minority can't serve writes (3.5).
- **Local vs global quorums across regions:** local quorums give low latency and independence between regions at the cost of cross-region staleness; global or each-region quorums give overlap at inter-region latency and lose availability when a region is cut off.

## Numbers to Know

- Majority quorum: ⌊N/2⌋ + 1. N = 3 → 2; N = 5 → 3. Tolerates ⌊(N − 1)/2⌋ failures: 1 for N = 3, 2 for N = 5.
- A quorum operation waits for the W-th or R-th fastest replica: with N = 3 and a quorum of 2, the single slowest replica doesn't affect latency.
- Within a region, a quorum write typically costs a few milliseconds; across regions, a global quorum adds 50–150 ms per operation.
- Cassandra keeps hints for a down node for up to 3 hours by default (`max_hint_window`); beyond that, only repair fixes it.
- A Cassandra lightweight transaction (Paxos-based compare-and-set) takes four round trips instead of one, so expect several times the latency of a normal quorum write.

## Gotchas

- **"R + W > N means strongly consistent."** It means every read set overlaps every write set, which makes reading the latest write likely. It doesn't make the store linearizable: concurrent reads can see a value then lose it, failed writes leave partial state that may or may not be read, last-write-wins with skewed clocks drops writes, and there's no compare-and-set. Use consensus or a linearizable mode where correctness depends on it.
- **W = 1 for data that must not be lost.** The write is acknowledged when one replica has it, possibly only in memory or an OS buffer. If that replica dies before replicating, the acknowledged write is gone. For money, orders and anything the user was told succeeded, use W ≥ 2 (`QUORUM` or `LOCAL_QUORUM`).
- **Forgetting that sloppy quorums may not overlap.** With stand-in nodes counting toward W, a write can be acknowledged by nodes outside the key's usual replicas, and a read from the usual replicas can miss it entirely until hinted handoff completes. Know whether your store's quorums are strict or sloppy.
- **No anti-entropy:** read repair only fixes keys that are read, and hints expire. Run regular repair, or rarely read data drifts forever.
- **W = N or R = N** in a cluster that's supposed to stay available: one slow node blocks every operation.
- **Treating a failed write as "didn't happen":** it may be on some replicas and visible to some reads. Retries should be idempotent (7.6).

**Check yourself:** A teammate proposes `ONE` for writes and `ONE` for reads on an orders table "because it's fastest". What two problems should you raise?

## Interview Questions

**Q (High): Explain N, R and W, and why R + W > N matters.**

Answer: N is the number of replicas holding each key. A write is sent to all N and succeeds once W acknowledge; a read asks the replicas and returns once R reply, taking the newest version among them. If R + W > N, any set of R replicas and any set of W replicas must share at least one, so every read reaches at least one replica that has the latest acknowledged write. With N = 3, W = 2 and R = 2, both reads and writes survive one node failure and reads normally see the latest write. The values are tunable per request: lower W for fast writes, lower R for fast reads, trading freshness and durability.

The trap: saying the overlap means every read returns the latest value. It only guarantees a read reaches one replica that has an acknowledged write; the coordinator still needs a version on each value to pick it, and writes that reached fewer than W replicas aren't covered at all.

**Q (High): Does R + W > N make the system strongly consistent?**

Answer: No, it makes stale reads unlikely, not impossible, and it doesn't make the system linearizable. A write in progress can be on one replica, so one reader sees the new value and a later reader sees the old one. A write that fails after reaching fewer than W replicas isn't rolled back and may surface later. Concurrent writes resolved by last-write-wins can drop the one that came later in real time if clocks are skewed. Sloppy quorums can make the read and write sets disjoint. And quorum reads and writes can't do compare-and-set. Blocking read repair fixes the first case; for real linearizability you need consensus, which is why Cassandra's conditional updates run Paxos.

The trap: saying "R + W > N means strongly consistent".

**Q (High): You're storing payment records in Cassandra. A teammate sets writes to consistency level ONE for speed. What's the risk?**

Answer: A write at `ONE` is acknowledged as soon as one replica has it. If that replica fails before the write reaches the others (it was only in its commit log buffer or memtable, or the node is lost), the write is gone, even though the user was told the payment was recorded. Reads at any level may also miss it in the meantime. For data that must not be lost, write at `QUORUM` or `LOCAL_QUORUM` so at least two replicas have it before acknowledging, and make sure the commit log sync settings match the durability you claim (6.4). The extra latency is a millisecond or two within a region.

The trap: W = 1 for data that must not be lost, treating "acknowledged" as "durable".

**Q (Medium): What are sloppy quorums and hinted handoff, and do quorum reads still see the latest write?**

Answer: When some of a key's designated replicas are unreachable, a sloppy quorum lets the coordinator write to other healthy nodes, beyond the preference list, and count them towards W. Each stand-in stores the write with a hint naming the intended replica, and hands it over when that replica returns. This keeps writes available during failures. But the write may now be on nodes a normal read never asks, so a quorum read from the designated replicas can miss it entirely until handoff completes: R + W > N no longer guarantees overlap. Hints are also kept only for a limited window and lost if the stand-in dies, so anti-entropy repair is still needed. Some systems, such as Cassandra, keep quorums strict and use hints only to speed recovery.

The trap: forgetting that sloppy quorums may not overlap.

**Q (Medium): How would you tune N, R and W for a read-heavy workload, and for a write-heavy one?**

Answer: Start from N = 3. For read-heavy data written rarely, W = 3 and R = 1 makes reads cheap and fresh, but any one unavailable replica blocks writes, so W = 2, R = 2 is often still the safer choice, with caching in front for read volume. For write-heavy data such as event logs or metrics where reads are rare, W = 1 and R = 3 makes writes cheap; but W = 1 risks losing acknowledged writes, which is fine for metrics and not for orders. If staleness is acceptable and loss tolerable, W = R = 1. For anything users care about, W = R = 2 survives one failure on both paths, and LOCAL_QUORUM extends that across regions.

The trap: optimizing latency without saying which failures each setting can no longer survive.

**Q (Medium): What's the difference between read repair and anti-entropy?**

Answer: Read repair happens during reads: when replicas return different versions, the coordinator writes the newest to the stale ones, either before answering (blocking, which keeps quorum reads monotonic) or afterwards. It's cheap but only repairs keys that are read. Anti-entropy is a background process that compares replicas whether or not keys are read, usually by building Merkle trees over key ranges and exchanging only the ranges whose hashes differ (7.10). It catches rarely read data, lost hints and replicas restored from backup. A store needs both: read repair for hot keys, anti-entropy for everything else, run often enough that deleted data's tombstones reach every replica before they're purged.

The trap: relying on read repair alone, so data nobody reads never converges.

**Q (Low): How do quorums work across multiple data centers?**

Answer: Each data center holds some of the N replicas (for example 3 per region). `LOCAL_QUORUM` requires a majority of the local region's replicas: low latency, and each region keeps working if the others are cut off, but a read in one region may not see a write just acknowledged in another. `EACH_QUORUM` requires a majority in every region for writes, giving cross-region overlap but waiting on the slowest region and failing when any region is unreachable. A global `QUORUM` needs a majority of all replicas, paying inter-region latency on every request. Most designs use local quorums and avoid cross-region conflicts by giving each user or record a home region.

The trap: assuming a local quorum read sees writes made in another region.

## Self-Assessment

- [ ] Explain N, R and W and prove the overlap property for R + W > N.
- [ ] Pick R and W for a given workload and say how many failures each path survives.
- [ ] Explain sloppy quorums and hinted handoff and why they break overlap.
- [ ] List at least four ways a quorum system with R + W > N can still return stale or inconsistent results.
- [ ] Explain read repair, its blocking and background forms, and why anti-entropy is still needed.
- [ ] Explain why consensus is needed for compare-and-set and linearizability, even though it also uses majorities.

## Links

- **Builds on:** [6.7 Replication](../phase-06-databases/07-replication.md)
- **Deeper in:** [5.6 Key-value store](../phase-05-building-blocks/06-key-value-store.md), [7.10 Conflict resolution and repair](10-conflict-resolution-and-repair.md), [7.4 Consensus and leader election](04-consensus-and-leader-election.md)
- **Next:** [7.3 Time and ordering](03-time-and-ordering.md)
