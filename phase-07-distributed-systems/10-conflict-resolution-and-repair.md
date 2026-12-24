# 7.10 Conflict Resolution and Repair

## Quick Reference

| | |
|---|---|
| Conflict | Two writes to the same data on different replicas, neither aware of the other. Happens in multi-leader and leaderless replication, and with offline clients |
| Siblings and merges | Detect concurrency with version vectors, keep all concurrent versions, and merge them in application code or ask the user |
| CRDTs | Data types whose concurrent updates always merge to the same result: counters, sets, maps, text. They converge, but not always to what users meant |
| Repair | Read repair fixes keys that are read; Merkle-tree anti-entropy finds and fixes differences everywhere else. Without it, replicas drift apart for good |
| Biggest trap | Last-write-wins (keep the highest timestamp) on data where losing a write matters, such as a cart, a counter or a document: it converges, but silently drops one of two concurrent writes, and skewed clocks choose which |

## What Is This?

When more than one replica accepts writes, two clients can update the same record at roughly the same time on different replicas. Each replica accepts its write, and only later, when replication delivers each write to the other, do they discover the disagreement. That's a **write conflict**. Replicas must then agree on a final value, and the system has to decide what that value is.

A conflict is defined by causality, not time (7.3): two writes conflict when they are **concurrent**, meaning neither happened before the other. A write made after reading the previous version supersedes it; two writes made without seeing each other conflict, even if they were minutes apart.

This page covers the two halves of keeping replicas correct:

- **Conflict resolution:** deciding the final value when writes are concurrent (last-write-wins, siblings with application merges, CRDTs).
- **Repair:** making sure every replica actually ends up with that value, even for writes that never reached it (read repair, hinted handoff, Merkle-tree anti-entropy).

## Why Does It Exist?

Because the systems that stay writable during failures accept writes in more than one place:

- **Multi-leader replication** (6.7): each region accepts writes locally for latency and to survive inter-region outages. Two regions can update the same record in the same second.
- **Leaderless replication** (7.2, 5.6): any replica accepts a write. Concurrent writes can reach replicas in different orders, and during a partition, both sides accept writes.
- **Offline-capable clients:** a phone's notes app or calendar is effectively a leader; edits made offline on two devices meet when both sync. Collaborative editors (11.21) and file sync (11.10) have the same shape.

Single-leader systems avoid conflicts by ordering every write through one node, at the cost of availability and latency. Once that's given up, conflicts aren't rare edge cases: at scale, two writes to a popular record within the replication lag happen constantly.

And replicas drift even without conflicts. A write reaches two of three replicas and the third is down past the hint window; a node is restored from an old backup; a disk silently corrupts a block. Read repair only fixes what's read. Without a background process that compares replicas, the differences stay, and a later read from the wrong replica returns old or deleted data.

**Check yourself:** A user edits a document on their laptop on a plane, while a colleague edits the same document online. When the laptop reconnects, is this a conflict, even though the two edits were two hours apart?

## How It Works

### First choice: avoid conflicts

The cheapest conflict is one that can't happen. Route all writes for a given record to one place:

- **A home region per record:** a user's data is written only in their home region, and other regions forward writes there (9.7). Reads can be local; writes for that user are ordered by one leader.
- **One writer per key:** partition the work so each key has exactly one writer (7.5).
- **Immutable, uniquely keyed data:** if every event is a new record with a unique ID (an append-only log of clicks, a ledger entry), there's nothing to conflict on; replicas only need to receive every record.

Conflicts remain where the same mutable record must be writable in several places at once. That's where the strategies below come in.

### Last-write-wins

Each write carries a timestamp; when replicas see different versions, the one with the highest timestamp wins, and the others are discarded. Ties are broken deterministically, for example by node ID. Cassandra applies LWW to each column separately, so concurrent updates to different columns of a row both survive, while concurrent updates to the same column keep one. DynamoDB global tables apply it to whole items.

```mermaid
sequenceDiagram
  participant U1 as User 1 (Region A, clock +150 ms)
  participant A as Region A
  participant B as Region B
  participant U2 as User 2 (Region B, accurate clock)
  U1->>A: cart = [book] @ t=1150
  U2->>B: cart = [book, lamp] @ t=1100 (actually 50 ms later)
  A->>B: replicate [book] @1150
  B->>A: replicate [book, lamp] @1100
  Note over A,B: Both keep [book] @1150. The lamp is gone, no error anywhere
```

Why it's popular: every replica converges to the same value with no coordination and no application code. Why it's dangerous:

- **One of two concurrent writes is always lost, silently.** Both clients were told their write succeeded.
- **Clock skew picks the loser** (7.3). A write that came later in real time can carry an earlier timestamp and be discarded.
- **Read-modify-write is unsafe.** Two concurrent "increment the counter" or "add an item to the cart" writes become "set to X" writes, and one increment or item vanishes.

Where LWW is fine:

- Data written once under a unique key (events, uploads keyed by UUID): there's never a second write to lose.
- Caches and derived data that can be recomputed.
- Values where only the latest matters and concurrent updates are rare and harmless: a user's last known location, a "last seen" time, a status that's overwritten every few seconds.

### Siblings, version vectors and application merges

Instead of picking a winner, the store can **detect** concurrency and keep every concurrent version. Each value carries a **version vector** (7.3): one counter per replica. When a write arrives with a version vector that dominates the stored one, it replaces it. When neither dominates, the writes were concurrent, and the store keeps both as **siblings**.

```mermaid
sequenceDiagram
  participant C1 as Client 1
  participant S as Store
  participant C2 as Client 2
  C1->>S: read cart
  S-->>C1: [book], version {A:1}
  C2->>S: read cart
  S-->>C2: [book], version {A:1}
  C1->>S: write [book, lamp], context {A:1}
  Note over S: stored as {A:2}
  C2->>S: write [book, pen], context {A:1}
  Note over S: {A:1} doesn't cover {A:2}: concurrent. Keep both siblings
  C1->>S: read cart
  S-->>C1: siblings [book, lamp] and [book, pen], context {A:3}
  C1->>S: write merged [book, lamp, pen], context {A:3}
  Note over S: supersedes both siblings
```

The client reads, receives all siblings plus a causal context, merges them, and writes back the result with that context, which replaces the siblings. Both writes here went through replica A, and a plain per-replica version vector would stamp the second one {A:3}, which dominates {A:2} and wrongly discards the first. Stores that keep siblings correctly use **dotted version vectors** (7.3), which tag each sibling with the write that created it, so the store can tell the second write never saw the first. Dynamo's shopping cart worked this way (5.6), and Riak exposes it as `allow_mult`.

How to merge depends on the data, and it's application logic:

- **Union** for a cart or a set of tags: keeps every addition, but a removed item comes back if the removal was concurrent with an addition elsewhere, because the union can't tell "removed" from "never added". Tracking removals explicitly (tombstones, or an OR-Set, below) fixes that.
- **Field-by-field with a common ancestor (three-way merge):** compare each version with the last version both sides saw. If one side changed the title and the other the price, take both changes. Only fields changed differently on both sides are real conflicts. This is how version control merges, and how many sync systems work.
- **Ask the user:** when the merge can't be automatic, keep both and surface it. Dropbox creates a "conflicted copy" of a file edited in two places (11.10); calendar apps ask which version to keep.

The costs: every read may return several versions, every client must implement merges, and clients that write without passing back the causal context (blind writes) create a new sibling every time, so siblings can pile up.

### CRDTs

**Conflict-free replicated data types** (Shapiro and others, 2011) build the merge into the data type, designed so that concurrent updates always merge to the same result, in any order, with no coordination. Two styles:

- **State-based (convergent):** replicas exchange their whole state (or deltas of it), and a merge function combines states. The merge must be commutative, associative and idempotent, so it doesn't matter in which order states arrive, how they're grouped, or whether they're delivered twice. Works over unreliable, duplicating gossip.
- **Operation-based (commutative):** replicas broadcast operations, designed so concurrent operations commute. Smaller messages, but the delivery layer must deliver every operation exactly once (or deduplicate) and in causal order.

Common types:

| CRDT | How it works | Use |
|---|---|---|
| G-Counter | One counter per replica; increment your own; value is the sum; merge takes the maximum per replica | Likes, views (5.18) |
| PN-Counter | Two G-Counters, one for increments, one for decrements | Counters that go up and down |
| G-Set | Add only; merge is union | Seen IDs, tags never removed |
| OR-Set (observed-remove) | Each add gets a unique tag; remove deletes the tags it has seen; an add concurrent with a remove survives ("add wins") | Carts, memberships, tag sets |
| LWW-Register | Value plus timestamp; highest wins | Fields where latest is fine |
| MV-Register | Keeps all concurrent values, like siblings | Fields where conflicts must be shown |
| Sequence CRDTs (RGA, YATA, and others) | Each character or element gets a unique, ordered ID relative to its neighbors, so concurrent inserts interleave deterministically | Collaborative text (11.21) |
| Maps | A map of CRDTs, merged key by key | JSON-like documents (Automerge, Yjs) |

```typescript
// G-Counter: each replica increments only its own entry; merge is per-entry max, so it's
// commutative, associative and idempotent. Replicas converge however states are exchanged.
class GCounter {
  constructor(private readonly id: string, private counts: Record<string, number> = {}) {}
  increment(n = 1) { this.counts[this.id] = (this.counts[this.id] ?? 0) + n; }
  value() { return Object.values(this.counts).reduce((a, b) => a + b, 0); }
  merge(other: GCounter) {
    for (const [rep, c] of Object.entries(other.counts)) {
      this.counts[rep] = Math.max(this.counts[rep] ?? 0, c);
    }
  }
}

// OR-Set: an element is present if it has at least one add-tag not covered by a remove.
class ORSet<T> {
  private adds = new Map<T, Set<string>>();    // element → tags of adds
  private removed = new Map<T, Set<string>>(); // element → tags seen when removing
  add(x: T) {
    const tags = this.adds.get(x) ?? new Set<string>();
    tags.add(crypto.randomUUID());
    this.adds.set(x, tags);
  }
  remove(x: T) {
    const seen = new Set([...(this.removed.get(x) ?? []), ...(this.adds.get(x) ?? [])]);
    this.removed.set(x, seen); // only removes adds this replica has observed
  }
  has(x: T) {
    const dead = this.removed.get(x) ?? new Set<string>();
    return [...(this.adds.get(x) ?? [])].some((t) => !dead.has(t));
  }
  merge(o: ORSet<T>) {
    for (const [x, tags] of o.adds) this.adds.set(x, new Set([...(this.adds.get(x) ?? []), ...tags]));
    for (const [x, tags] of o.removed) this.removed.set(x, new Set([...(this.removed.get(x) ?? []), ...tags]));
  }
}
```

The G-Counter shows why naive replicated counters fail: if each replica stored one number and merged by taking the max, concurrent increments on two replicas would lose one; storing per-replica counts keeps both. Riak's data types and Redis Enterprise's active-active databases use CRDTs on the server; Yjs and Automerge use them in collaborative apps.

**What CRDTs don't do.** They guarantee replicas **converge**; they don't guarantee the result is what users intended:

- **Add-wins sets:** one user removes an item from a shared cart while another, concurrently, changes its quantity (an add). The item stays. That's deterministic, and possibly surprising.
- **Invariants:** a PN-Counter for stock lets two regions each sell the last unit; it converges to −1. Uniqueness ("one account per email"), non-negative balances and "no double booking" can't be enforced by merging after the fact; they need coordination (a single owner, consensus, or reservations) before the write is accepted.
- **Text:** two people retyping the same word concurrently get both versions interleaved or adjacent. The editor converges; the sentence doesn't make sense.
- **Metadata growth:** OR-Sets and sequence CRDTs keep tags and tombstones for removed elements, and garbage-collecting them safely requires knowing every replica has seen the removal, which takes coordination.

So CRDTs are a tool for data where the merge rule matches the product's meaning (counters, sets with a clear add/remove policy, collaborative text where the user sees and fixes the result), not a way to avoid thinking about conflicts.

### Repair: making replicas actually converge

Resolution decides the right value; repair gets it onto every replica. Three mechanisms, each covering a different gap:

- **Read repair** (7.2): when a read finds replicas disagreeing, the coordinator writes the resolved value back to the stale ones. Fixes keys that are read, as they're read.
- **Hinted handoff** (7.2): writes meant for a down replica are kept by another node and delivered when it returns. Covers short outages, up to the hint window (3 hours by default in Cassandra).
- **Anti-entropy:** a background process compares entire replicas and fixes every difference, including keys never read and writes whose hints expired.

Comparing replicas key by key would mean sending all the data across the network. **Merkle trees** make it cheap. Each replica builds a tree over a key range: each leaf is a hash of the data in a small sub-range, and each internal node is a hash of its children. Two replicas compare root hashes. If they match, the whole range is identical, with one comparison. If not, they compare the children and descend only into subtrees whose hashes differ, until they reach the differing leaves, then exchange only the data in those sub-ranges.

```mermaid
graph TB
  subgraph R1["Replica 1"]
    A1["root: 7f3a"] --> B1["keys 0-49: 91c2"]
    A1 --> C1["keys 50-99: 4d10"]
    C1 --> D1["50-74: e7a0"]
    C1 --> E1["75-99: 0b55"]
  end
  subgraph R2["Replica 2"]
    A2["root: 2c88"] --> B2["keys 0-49: 91c2"]
    A2 --> C2["keys 50-99: a3f9"]
    C2 --> D2["50-74: e7a0"]
    C2 --> E2["75-99: 6d21"]
  end
```

Here the roots differ, the left halves match (skip all of keys 0–49), and within the right half only 75–99 differs, so only that sub-range is streamed and reconciled.

The cost: building the trees requires reading all the data in the range, which is heavy disk I/O, so repair is scheduled per range and throttled. Leaf size is also a trade-off: one differing key streams its whole leaf's sub-range, and deeper trees narrow that at the cost of memory and more comparison rounds. Cassandra caps the tree depth, so on large ranges each leaf covers many partitions and repair over-streams; repairing smaller subranges reduces it. Cassandra runs it as `nodetool repair` (full or incremental), usually driven by a scheduler such as Reaper; Dynamo-style systems run it continuously in the background.

**Tombstones and repair deadlines.** Deletes in these systems are writes of a tombstone marker (5.6, 6.4). Tombstones are purged after a grace period (`gc_grace_seconds`, 10 days by default in Cassandra) so they don't accumulate. If a replica missed the delete and repair doesn't run within that period, the other replicas purge their tombstones, and the next repair sees live data on the stale replica and no tombstone anywhere, so it copies the deleted data **back** to all replicas. Deleted data resurrects. Hence the operational rule: run a full repair of every range more often than the tombstone grace period.

**Check yourself:** A team runs Cassandra with no scheduled repairs because "read repair handles it". Name two kinds of data that will stay inconsistent, and one way deleted data comes back.

## Trade-offs

- **Avoiding conflicts vs resolving them:** routing each record's writes to one home region or one writer removes conflicts entirely, at the cost of cross-region latency for writes from elsewhere and dependence on that home being reachable. Resolving conflicts keeps every region writable, at the cost of merge logic and surprising results.
- **LWW vs siblings:** LWW needs no application code and always converges, but silently drops concurrent writes and depends on clocks. Siblings never lose a write, but push merge logic onto every client, return multiple versions on reads, and can pile up.
- **CRDTs vs application merges:** CRDTs merge automatically, correctly by construction and without coordination, but only for data types whose built-in merge rule matches what the product needs, and with metadata overhead. Application merges can encode any rule but must be written and tested for each type.
- **Coordination for invariants:** anything that must never be violated (uniqueness, non-negative stock, no double booking) needs coordination before accepting the write, which costs availability during partitions (3.5). Merging after the fact can't restore an invariant.
- **Repair frequency:** frequent anti-entropy keeps replicas close and stays within tombstone deadlines, at the cost of heavy background I/O. Infrequent repair saves I/O and risks drift and resurrected deletes.

## Numbers to Know

- Cassandra: tombstones purged after `gc_grace_seconds`, 10 days by default; full repair must cover every range within that window. Hints kept for 3 hours by default.
- Merkle tree comparison: one root hash comparison confirms a whole range is identical; differing ranges cost about log(number of leaves) rounds of comparisons before streaming only the differing leaves.
- Version vectors: one entry per replica (3–5 typically); per-client entries grow without bound unless pruned.
- G-Counter state: one integer per replica that has ever incremented.

## Gotchas

- **Last-write-wins for data where losing a write matters.** Concurrent cart additions, counter increments or document edits silently disappear, and clock skew decides which. Use LWW only for write-once data, caches and latest-value-only fields; otherwise avoid conflicts with a home region, or keep siblings and merge, or use a fitting CRDT.
- **Assuming CRDTs merge the way users meant.** They guarantee convergence, not intent: add-wins sets bring back removed items, counters cross limits two regions enforced separately, concurrent text edits interleave. Check that the CRDT's merge rule matches the product, and enforce invariants with coordination before the write.
- **No anti-entropy, so replicas drift forever.** Read repair only fixes keys that are read, and hints expire. Schedule Merkle-tree repair across all data, more often than the tombstone grace period, or deleted data comes back.
- **Merging carts by union without tracking removals,** so deleted items reappear.
- **Clients writing without the causal context,** creating a new sibling on every write.
- **Expecting a merge to restore an invariant** (stock, uniqueness) that two replicas each checked locally.

**Check yourself:** For each of these, pick LWW, siblings with an application merge, or a CRDT: a user's profile photo URL, a post's like count, a shared shopping list, a seat reservation.

## Interview Questions

**Q (Medium): Your multi-region store uses last-write-wins for every table. Which data would you move off it, and to what?**

Answer: Sort the data by what a silently lost concurrent write costs. Keep LWW for records written once under a unique key (events, uploads), caches and derived data, and latest-value-only fields such as last known location or a profile photo URL. Move carts, tag sets and memberships to an OR-Set or to siblings with an application merge, because LWW drops one device's additions. Move counters to a G-Counter or PN-Counter, because concurrent read-modify-write increments under LWW lose all but one. For multi-field documents and forms, at least resolve per field, and preferably merge against the common ancestor or give each record a home region. Anything with an invariant (balances, stock, bookings) needs a single owner or consensus, since no after-the-fact merge restores an invariant.

The trap: "LWW is fine because concurrent writes to the same record are rare." At scale they happen constantly, the loss is silent, and clock skew decides which write disappears.

**Q (Medium): Design conflict handling for a shopping cart stored in a leaderless, multi-region store.**

Answer: Concurrent adds and removes from different devices or regions are normal, so LWW on the whole cart would drop items. Either keep siblings with version vectors and merge on read, or model the cart as a CRDT. A plain union merge loses removals: an item removed on one device reappears if another device's version still has it. An OR-Set fixes that: each add gets a unique tag and a remove deletes only the tags it has seen, so a removal sticks unless someone concurrently re-added the item (add wins, which is usually the right bias for carts). Quantities can be a counter per item. At checkout, the order service validates stock and prices with coordination, since the cart itself can't enforce them.

The trap: merging by union without tracking removals, so deleted items come back.

**Q (Medium): Would CRDTs let you sell inventory from several regions without coordination?**

Answer: They'd let the regions converge on a count, but not keep it correct. A PN-Counter for stock lets each region decrement locally and merges the decrements, so if one unit is left and two regions each sell it concurrently, the merged count is −1: an oversell. CRDTs guarantee convergence, not invariants; "stock never goes negative" requires coordination before accepting the sale. Options: give each region an allocation of stock it can sell independently (escrow), rebalancing allocations periodically; route sales of each item to a single owner; or reserve through a consistent store (TCC, 7.7). CRDTs fit data whose merge matches the meaning, such as like counts or collaborative text.

The trap: assuming CRDTs merge the way users meant, including preserving business invariants.

**Q (Low): Full anti-entropy repair on your Cassandra cluster takes days and saturates disks and the network. How does Merkle-tree repair work, and where does that cost come from?**

Answer: For each token range, every replica builds a Merkle tree: leaves hash small sub-ranges of the data, and each parent hashes its children. Replicas compare roots, descend only into subtrees whose hashes differ, and stream only the differing leaves. Exchanging hashes is cheap, but building the trees reads every row in the range, so the disk cost is proportional to the data, not to the differences. Leaf granularity adds network cost: tree depth is capped, so on a large range each leaf covers many partitions, and a single differing row streams the whole leaf (over-streaming). To reduce both, repair smaller subranges in more sessions, use incremental repair so already-repaired data isn't validated again, and throttle and schedule it with a tool such as Reaper, while still covering every range within `gc_grace_seconds`.

The trap: "repair is cheap because replicas only compare hashes." Computing the hashes reads all the data, and coarse leaves stream far more than what actually differs.

**Q (Low): In a Cassandra cluster, rows deleted weeks ago have reappeared. What happened?**

Answer: A delete writes a tombstone, which is purged after `gc_grace_seconds` (10 days by default). One replica missed the delete: it was down longer than the hint window, or the hint was lost. Repair didn't run within the grace period, so the other replicas purged their tombstones while the stale replica still had the live row. The next repair or read repair found live data on one replica and nothing to contradict it on the others, and copied it back everywhere. The fix is operational: run full repairs of every range more often than the grace period, and bring back nodes that were down longer than the grace period only after wiping and rebuilding them.

The trap: "read repair and hinted handoff handle it, so scheduled repair is optional." Without anti-entropy inside the grace period, replicas drift for good, and purged tombstones let deleted rows come back.

**Q (Low): What's the difference between state-based and operation-based CRDTs?**

Answer: State-based CRDTs exchange their state (or deltas of it), and replicas combine states with a merge function that's commutative, associative and idempotent, so messages can arrive in any order, be duplicated or be lost and resent, and replicas still converge: well suited to gossip. The cost is sending more data, which delta-state variants reduce. Operation-based CRDTs broadcast each operation, designed so concurrent operations commute; messages are small, but the delivery layer must deliver every operation to every replica exactly once and in causal order, which needs a reliable broadcast or deduplication. A G-Counter is naturally state-based; collaborative editors often ship operations.

The trap: saying op-based CRDTs work over any unreliable channel. Duplicated or missing operations break them.

## Self-Assessment

- [ ] Define a write conflict in terms of concurrency, and list the ways to avoid conflicts before resolving them.
- [ ] Explain how last-write-wins loses data and when it's acceptable.
- [ ] Walk through siblings with version vectors and a client-side merge, including why union merges resurrect removed items.
- [ ] Explain G-Counter and OR-Set, and why CRDTs converge but can't enforce invariants.
- [ ] Explain read repair, hinted handoff and Merkle-tree anti-entropy, and which gap each covers.
- [ ] Explain how missed repairs and tombstone purging resurrect deleted data.

## Links

- **Builds on:** [7.2 Quorums](02-quorums.md), [7.3 Time and ordering](03-time-and-ordering.md)
- **Deeper in:** [5.6 Key-value store](../phase-05-building-blocks/06-key-value-store.md), [5.18 Sharded counters](../phase-05-building-blocks/18-sharded-counters.md)
- **Used in:** [11.10 Dropbox](../phase-11-design-problems/10-dropbox.md), [11.21 Google Docs](../phase-11-design-problems/21-google-docs.md)
- **Next:** [8.1 REST API design](../phase-08-apis-and-architecture/01-rest-api-design.md)
