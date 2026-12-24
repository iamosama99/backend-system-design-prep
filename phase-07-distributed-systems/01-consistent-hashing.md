# 7.1 Consistent Hashing

## Quick Reference

| | |
|---|---|
| The problem | `hash(key) % N` reassigns almost every key when N changes: 10 → 11 nodes moves about 91% of keys |
| The ring | Hash nodes and keys onto the same circle; a key belongs to the first node clockwise. Adding a node takes keys only from the arcs it lands in |
| Virtual nodes | Each physical node takes many positions (16–256), so load is even and a joining or leaving node trades keys with many nodes, not one neighbor |
| Alternatives | Rendezvous (highest score wins, O(N) lookup), jump hash (no memory, buckets numbered 0..n−1), fixed slots plus a map (Redis Cluster), bounded loads for request routing |
| Biggest trap | Thinking it fixes hot keys. It balances keys, not traffic: one hot key still lands on one node |

## What Is This?

Consistent hashing is a way to assign keys to nodes so that when nodes are added or removed, only a small fraction of keys change owner, and the keys that do move go only to or from the node that changed.

The usual picture is a ring. Hash values run from 0 to 2³² − 1 and wrap around. Each node is hashed to one or more positions on the ring. Each key is hashed to a position too, and it belongs to the first node found by walking clockwise from that position. A node owns the arc between its predecessor and itself.

It shows up wherever a changing set of machines must split a key space without a central lookup table on every request: Dynamo-style key-value stores (5.6), Cassandra's token ring, memcached client libraries, distributed caches (5.10), load balancers that want the same user or URL to keep hitting the same backend (Envoy's ring hash and Maglev policies, nginx `hash $key consistent`), and web crawlers that split URLs between workers by host (11.8).

## Why Does It Exist?

The simple way to spread keys over N nodes is `node = hash(key) % N`. It's even and fast, and it works until N changes.

When N goes from 10 to 11, a key stays put only if `hash % 10` equals `hash % 11`, which is true for about 1 key in 11. So about 91% of keys move. Going from N to N + 1 moves about N/(N + 1) of them, and removing a failed node is just as bad.

What that means depends on what the keys are:

- **A cache:** nearly every key now maps to a node that doesn't have it. The hit rate collapses to near zero, and the full read load falls on the database at once, which is exactly the stampede a cache exists to prevent.
- **A database:** nearly all the data must be copied between nodes before the new layout can serve reads. A routine capacity increase becomes a full migration.
- **Sticky routing:** every user's session, WebSocket or local state is suddenly on the wrong server.

Consistent hashing changes the goal: when a node is added, only the keys that should now belong to it move, and they move only from the nodes it takes over from. Everything else stays put. Adding the 11th node moves about 1/11 of the keys, all onto the new node.

**Check yourself:** A cache tier has 20 nodes using `hash % N`. One node dies and the client library removes it. Roughly what fraction of cache lookups now miss, and where does that load go?

## How It Works

### The ring

Pick a hash function with a large, evenly spread output, for example the first 32 bits of MD5, or MurmurHash3 or xxHash. Hash each node's name to a position on the ring, called its **token**. To find a key's owner, hash the key and walk clockwise to the first token.

```mermaid
graph LR
  subgraph Ring["Hash ring, 0 to 2^32 - 1, clockwise"]
    direction LR
    T1["A @ 10"] --> K1(("key k1 @ 25")) --> T2["B @ 40"] --> K2(("key k2 @ 55")) --> T3["C @ 70"] --> K3(("key k3 @ 90")) --> T1
  end
```

Here k1 belongs to B (first token after 25), k2 to C, and k3 wraps past the top of the ring to A.

In code, the ring is a sorted array of tokens, and a lookup is a binary search for the first token at or after the key's hash, wrapping to index 0 if there is none. That's O(log T) for T tokens, typically well under a microsecond.

### Adding and removing a node, and where the keys go

**Adding** node D with a token at 60 (between B at 40 and C at 70): D now owns the arc 40–60. Every key in that arc previously belonged to C. So the keys that move:

- all go **to** the new node, D;
- all come **from** one node, C, the new token's clockwise successor;
- are only the keys hashing between D's predecessor and D.

No other key changes owner. Nodes A and B are not touched at all.

**Removing** node C: its arc (40–70, or 60–70 after D joined) is absorbed by its clockwise successor. Again, only C's keys move, and they all go to one place.

That's what "only 1/N of keys move" means in full: about 1/(N + 1) of the keys move when a node joins, **all from the nodes whose arcs it splits, onto the new node**; when a node leaves, its keys go **to the nodes that follow its tokens**. Saying the fraction without the where misses the point: hash-mod-N moves data between every pair of nodes, while consistent hashing moves it only between the changed node and its neighbors on the ring.

### The problem with one token per node: virtual nodes

With one random position per node, the arcs are very uneven. Random points on a circle leave some gaps several times the average and some tiny ones: with 100 nodes, the largest arc is typically around 5 times the average share. One node gets several times its fair share of keys and traffic.

There's a second problem. When a node leaves, its whole arc goes to **one** neighbor, which suddenly holds twice its data and gets twice its traffic, possibly tipping it over and cascading the failure clockwise. When a node joins, it takes keys from only one node, so that one node does all the streaming while the rest of the cluster sits idle.

The fix is **virtual nodes (vnodes)**: each physical node is hashed to many positions, by hashing `"nodeA#0"`, `"nodeA#1"`, ..., `"nodeA#255"`. The ring now has many short arcs, interleaved between physical nodes.

```mermaid
graph LR
  subgraph Ring["Ring with 3 virtual nodes per physical node"]
    direction LR
    A1["A#0"] --> B1["B#2"] --> C1["C#0"] --> A2["A#1"] --> C2["C#2"] --> B2["B#0"] --> A3["A#2"] --> C3["C#1"] --> B3["B#1"] --> A1
  end
```

What vnodes buy:

- **Even load.** A node's share is the sum of many small arcs, so the variation averages out. Roughly, the spread of load between nodes shrinks like 1/√V for V vnodes per node: around 10% with 100 vnodes, around 6% with 256.
- **Spread-out rebalancing.** A new node takes a small slice from many existing nodes, so the data streams in parallel from all of them. A failed node's keys scatter across all survivors instead of landing on one neighbor.
- **Weighting.** A machine with twice the memory or disk gets twice as many vnodes and so about twice the keys.

The cost: a bigger token table (N × V entries, still small: 1,000 nodes × 256 = 256,000 tokens) and, in a replicated store, more distinct neighbor relationships, which makes some repair and streaming work more fragmented. Cassandra lowered its default from 256 tokens per node to 16 in version 4.0, paired with an allocator that picks token positions deliberately rather than at random, so it gets even load with fewer tokens.

```typescript
import { createHash } from "node:crypto";

// Every client must use the same function, so routing agrees across processes and languages.
function hash32(s: string): number {
  return createHash("md5").update(s).digest().readUInt32BE(0);
}

class HashRing {
  private tokens: { pos: number; node: string }[] = [];

  constructor(nodes: string[], private vnodesPerNode = 128) {
    for (const n of nodes) this.add(n);
  }

  add(node: string, weight = 1) {
    for (let i = 0; i < this.vnodesPerNode * weight; i++) {
      this.tokens.push({ pos: hash32(`${node}#${i}`), node });
    }
    this.tokens.sort((a, b) => a.pos - b.pos);
  }

  remove(node: string) {
    this.tokens = this.tokens.filter((t) => t.node !== node);
  }

  // Index of the first token at or after the key's position, wrapping to 0.
  private firstIndex(key: string): number {
    const h = hash32(key);
    let lo = 0;
    let hi = this.tokens.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (this.tokens[mid].pos < h) lo = mid + 1;
      else hi = mid;
    }
    return lo === this.tokens.length ? 0 : lo;
  }

  // Owner first, then the next distinct physical nodes clockwise: the key's preference list.
  nodesFor(key: string, replicas = 3): string[] {
    const out: string[] = [];
    const start = this.firstIndex(key);
    for (let i = 0; out.length < replicas && i < this.tokens.length; i++) {
      const { node } = this.tokens[(start + i) % this.tokens.length];
      if (!out.includes(node)) out.push(node);
    }
    return out;
  }
}
```

### Replicas on the ring

A replicated store keeps each key on RF nodes (commonly 3). RF is the replication factor that 7.2 and 5.6 call N; on this page N is already the number of nodes, so the replica count stays RF. The usual placement: the key's owner, plus the next RF − 1 **distinct physical** nodes clockwise. That list is the key's **preference list** (5.6). Two details matter:

- **Skip virtual nodes of machines already chosen,** or two "replicas" can be the same physical machine, and one failure loses both copies. The `nodesFor` loop above does this.
- **Make placement failure-domain aware.** Walk the ring but skip nodes in a rack or availability zone already used, so the three copies sit in three zones. Cassandra's `NetworkTopologyStrategy` does this per data center.

Replication changes what "where the keys go" means. When a node joins, it doesn't only become the primary for keys in its arcs; it also becomes the second or third replica for keys in the RF − 1 arcs before each of its tokens. So a new node ends up holding about RF/(N + 1) of the total data, and the nodes that each drop a replica of some range are the ones it streams from. Plan bandwidth and time for that, not just for 1/(N + 1).

### Caches versus stores

The same ring behaves differently depending on what sits behind it:

- **Cache (5.10):** nothing is copied. When a node joins, keys in its arcs simply miss on the new node and are refilled from the database. With vnodes, the extra misses are about 1/(N + 1) of lookups, spread evenly, which a database can absorb. When a node fails, its keys miss on their new owners in the same way.
- **Database or key-value store:** the new node must receive its ranges (snapshot plus catch-up of ongoing writes) before it serves them, and the old owners delete their copies only afterwards. Until then, routing has to know which ranges are still in transit.

### Membership must agree

Consistent hashing is only consistent if everyone computes the same ring. Every client and router must use the same hash function, the same node names, the same vnode naming scheme and the same membership list. If one client still has a removed node in its list, it sends that node's keys somewhere different from everyone else: for a cache, stale or duplicated entries; for a store, reads that miss writes. Membership is usually spread by gossip in peer-to-peer stores (7.9), or by a configuration service such as ZooKeeper or etcd (7.4), and clients refresh their copy of the ring when it changes.

Use a hash with a defined output that every language implements identically (MurmurHash3, xxHash, MD5's first bytes). Language-default string hashes are a trap: Java's `String.hashCode` is poorly spread for similar strings, and Python randomizes `hash()` per process, so two processes would build different rings.

### Bounded loads

Consistent hashing balances the **number of keys** per node, assuming keys are equally busy. When it's used to route **requests** (each user's requests to the same cache or backend, for locality), uneven popularity can still overload one node.

**Consistent hashing with bounded loads** (Mirrokni, Thorup and Zadimoghaddam, Google, 2016) adds a cap: no node may take more than (1 + ε) times the average load, say 1.25×. A request goes to its usual node on the ring; if that node is at its cap, it goes to the next node clockwise that isn't. Most requests still go to their home node, so locality stays high, and no node can be pushed far above average. Vimeo added it to HAProxy as `hash-balance-factor` for its video cache tier.

The cost: every router needs a current view of each node's load, and placement now depends on that load, not just the key, so it suits request routing to caches and stateless-ish backends, not deciding where data is stored.

### Rendezvous hashing

**Rendezvous hashing** (highest random weight, Thaler and Ravishankar, 1996) has no ring. For each key, compute a score for every node, `hash(node, key)`, and pick the node with the highest score. For RF replicas, take the top RF.

```typescript
function rendezvous(key: string, nodes: string[], replicas = 1): string[] {
  return nodes
    .map((n) => ({ n, score: hash32(`${n}:${key}`) }))
    .sort((a, b) => b.score - a.score)
    .slice(0, replicas)
    .map((x) => x.n);
}
```

When a node is removed, only the keys for which it scored highest move, each to its second-highest node, which is effectively random, so the load spreads evenly without any virtual nodes. When a node is added, it takes exactly the keys for which it now scores highest. Replica lists are natural (the top RF scores), and weights are easy to add.

The cost is O(N) hash computations per lookup. For tens or a few hundred nodes, that's negligible, and rendezvous is simpler than a ring. For thousands of nodes at high request rates, it's used with a hierarchy (pick a group, then a node within it) or replaced by a ring.

### Jump consistent hash

**Jump hash** (Lamping and Veach, Google, 2014) maps a key to a bucket number in `[0, n)` with no table at all, in a few lines and O(log n) time, and with nearly perfectly even distribution:

```typescript
// Jump consistent hash: key (a 64-bit hash) → bucket in [0, buckets). No memory, near-perfect balance.
function jumpHash(key: bigint, buckets: number): number {
  const mask = (1n << 64n) - 1n;
  let b = -1;
  let j = 0;
  while (j < buckets) {
    b = j;
    key = (key * 2862933555777941757n + 1n) & mask;
    j = Math.floor((b + 1) * (2 ** 31 / Number((key >> 33n) + 1n)));
  }
  return b;
}
```

Going from n to n + 1 buckets moves exactly the keys that should go to bucket n, about 1/(n + 1) of them. The restriction: buckets are numbered, and you can only add or remove at the end. It can't remove bucket 3 out of 10 when that machine dies. So jump hash fits **shards** (logical partitions that are each replicated and never disappear), mapped to machines by another layer, not individual servers that fail.

### Fixed slots and a map

A common alternative avoids the ring entirely: hash keys into a fixed, large number of slots and keep an explicit map from slot to node (6.8's logical shards). Redis Cluster uses 16,384 hash slots (`CRC16(key) % 16384`); Couchbase uses 1,024 vBuckets. Moving data means reassigning whole slots in the map. It needs a component that owns the map and tells clients about changes, but it gives exact control over what moves where and makes balancing a deliberate decision rather than a property of random hashes. Maglev hashing, used in Google's load balancers and Envoy, is a related idea: a large lookup table (65,537 entries, for example) filled from each backend's preference order, giving O(1) lookups, even load and few changes when backends change.

### Comparing the options

| | Ring + vnodes | Rendezvous | Jump hash | Fixed slots + map |
|---|---|---|---|---|
| Lookup | O(log(N·V)) binary search | O(N) scores | O(log n), no memory | O(1) table lookup |
| Balance | Good with enough vnodes | Good, no tuning | Near-perfect | Whatever the map says |
| Remove an arbitrary node | Yes | Yes | No, only the last bucket | Yes, reassign its slots |
| Replicas | Next distinct nodes clockwise | Top RF scores | Needs another layer | Per slot in the map |
| Needs a coordinator | No, if membership is gossiped | No | No | Yes, owns the map |
| Seen in | Dynamo, Cassandra, Riak, memcached clients, Envoy | Some CDNs and caches, load balancers | Sharded stores mapping to fixed shard counts | Redis Cluster, Couchbase, Vitess-style shard maps |

**Check yourself:** A 6-node cluster with 128 vnodes each adds a 7th node. Which nodes send it data, roughly how much does each send, and how does that change if there were only 1 token per node?

## Trade-offs

- **Ring vs `hash % N`:** the ring adds a token table, a binary search and the need for all clients to agree on membership. In exchange, adding or removing a node moves about 1/(N + 1) of keys instead of nearly all of them. If N never changes (a fixed set of logical shards), `hash % shards` is fine: put the indirection in a shard-to-node map instead.
- **More vnodes vs fewer:** more vnodes give smoother balance and more parallel rebalancing, at the cost of a larger ring, more metadata and more fragmented ranges to repair and stream. Deliberate token allocation gets similar balance with fewer.
- **Ring vs fixed slots with a map:** the ring needs no coordinator and suits peer-to-peer systems and client-side sharding. Slots with a map need a component to own the map, but give exact control over placement and moves, which is why many databases prefer them.
- **Rendezvous vs ring:** rendezvous is simpler and balanced without vnodes, but costs O(N) per lookup. For dozens of nodes it's often the better choice.
- **Bounded loads:** caps the busiest node near the average for request routing, at the price of some requests leaving their home node and losing cache locality.
- **None of them fixes a hot key.** A single key's traffic always lands on the node or nodes that own it. That needs a separate fix (10.3).

## Numbers to Know

- `hash % N` going from N to N + 1 nodes moves about N/(N + 1) of keys: 10 → 11 moves about 91%.
- Consistent hashing moves about 1/(N + 1) of keys on a join (with replication, the new node ends up holding about RF/(N + 1) of the data).
- With one token per node, the busiest node can easily carry several times the average share; with 100–256 vnodes, the spread is around 6–10%.
- Typical vnode counts: 16–256 per node. Cassandra's default is 16 since 4.0 (256 before).
- Redis Cluster: 16,384 hash slots. Couchbase: 1,024 vBuckets. Maglev table size: a prime such as 65,537.
- Ring lookup: a binary search over N × V tokens, under a microsecond for hundreds of thousands of tokens.

## Gotchas

- **No virtual nodes, so load and rebalancing are uneven.** With one token per node, arcs vary by several times, one node carries far more than its share, a leaving node dumps its whole load on one neighbor, and a joining node streams from only one other node. Use many vnodes per node (or deliberate token allocation), and weight them by capacity.
- **Assuming consistent hashing fixes hot keys.** It spreads keys, not requests per key. One key with 30% of traffic lands on one node and its replicas, whatever the ring looks like. Fix hot keys separately: cache them closer to clients, replicate them to more nodes for reads, or split them into sub-keys (10.3, 5.18).
- **Saying "only 1/N of keys move" without saying where.** The point is that the moved keys all go to the new node, from the nodes whose arcs it takes over (or, on removal, from the departed node to its successors), and every other key stays put. With replication, the new node also takes over replica ranges, about RF/(N + 1) of the data.
- **Clients that disagree on the ring.** Different membership lists, hash functions or vnode names send the same key to different nodes. Spread membership reliably (gossip or a config service) and use a hash with a defined output in every language.
- **Two replicas on one machine**, because the replica walk didn't skip virtual nodes of machines already chosen, or on one rack, because it wasn't zone-aware.
- **Planning a node addition as if only 1/(N + 1) of the data streams,** forgetting replicas, then saturating the network during the move.
- **Using jump hash for servers that can fail in any order:** it only supports adding or removing the last bucket.

**Check yourself:** An interviewer asks how your cache handles one product page that suddenly gets half of all traffic. Why isn't "we use consistent hashing" an answer?

## Interview Questions

**Q (High): Why not just use `hash(key) % N` to pick a node?**

Answer: Because changing N remaps almost every key. A key stays on the same node only if `hash % N` equals `hash % (N + 1)`, which holds for about 1 key in N + 1, so going from 10 to 11 nodes moves about 91% of keys. For a cache, the hit rate collapses and the full load hits the database at once; for a store, nearly all the data has to be copied. Consistent hashing moves only about 1/(N + 1) of keys, all onto the new node. If the number of buckets never changes, `hash % N` is fine, which is why fixed logical shards plus a shard-to-node map is a valid alternative.

The trap: saying modulo hashing is "uneven". It's evenly spread; the problem is what happens when N changes.

**Q (High): Explain how consistent hashing works and what happens when you add a node.**

Answer: Nodes and keys are hashed onto the same ring of values. Each key belongs to the first node clockwise from its position, so each node owns the arc between its predecessor and itself. A lookup is a binary search over the sorted tokens. When a node joins, it lands inside existing arcs and takes over the part of each arc before its token. Only those keys move: all of them to the new node, from the nodes that owned those arcs. About 1/(N + 1) of keys move, and nothing else changes owner. With virtual nodes, the new node takes small slices from many nodes, so the transfer is spread out. With replication factor RF, it also becomes a replica for neighboring ranges, so it ends up holding about RF/(N + 1) of the data.

The trap: saying "only 1/N of keys move" without saying where they move from and to. The value is that moves are local to the changed node, not just that they're few.

**Q (High): Why do you need virtual nodes?**

Answer: With one random position per node, arc sizes vary widely, so some nodes own several times the average key range and get several times the load. Rebalancing is also lopsided: a failed node's entire range goes to its one successor, which can overload it and cascade, and a new node streams everything from one neighbor. Virtual nodes give each physical node many positions (commonly 16–256), so its share is the sum of many small arcs, load evens out, joins and failures spread across all nodes, and heterogeneous machines can be weighted by vnode count. The cost is a larger ring and more fragmented ranges for repair and streaming, which is why some systems use fewer tokens with deliberate placement.

The trap: describing consistent hashing with one token per node and calling it balanced.

**Q (High): One key gets 40% of all traffic. Does consistent hashing help?**

Answer: No. Consistent hashing decides which node owns each key; a single key always maps to the same node (and its replicas), so all 40% of the traffic lands there. Neither vnodes nor bounded loads change that for stored data. The fixes are separate: cache the hot key in each application server or a near cache, replicate it to many nodes and spread reads across them, split it into sub-keys (`key#0` to `key#9`) for writes and combine on read (as with sharded counters, 5.18), or coalesce identical concurrent requests. Detect hot keys first, for example with a Count-Min Sketch over request keys (7.8, 10.3).

The trap: assuming consistent hashing fixes hot keys. It balances the key space, not per-key load.

**Q (Medium): How are replicas placed on a consistent-hash ring?**

Answer: Each key is stored on its owner and the next RF − 1 distinct physical nodes clockwise; together they form the key's preference list. The walk must skip virtual nodes that belong to a physical machine already in the list, or two replicas may be on one machine, and it should skip nodes in a rack or zone already used, so the replicas survive the loss of a zone. Reads and writes go to the preference list (with quorums, 7.2). When membership changes, preference lists for nearby ranges change, so data streams to the new replicas before old ones drop their copies.

The trap: taking the next RF tokens without checking they're on different machines and zones.

**Q (Medium): What is consistent hashing with bounded loads, and when would you use it?**

Answer: Plain consistent hashing balances key ranges, but when it routes requests, uneven popularity can push one node far above average. Bounded loads sets a cap of (1 + ε) times the average load per node; a request goes to its home node unless that node is at the cap, in which case it goes clockwise to the next node with room. Most requests still hit their home node, so cache locality stays high, and the maximum load is guaranteed. It suits routing requests or connections to caching backends (Vimeo used it in HAProxy for video caches), not deciding where data is stored, because placement then depends on current load rather than only on the key.

The trap: using it to place stored data. Then a read could look on a different node from the one the write went to.

**Q (Medium): Compare the ring, rendezvous hashing and jump hashing.**

Answer: The ring with vnodes supports arbitrary nodes joining and leaving, has O(log) lookups and natural replica lists, but needs vnodes for balance and a token table everyone agrees on. Rendezvous hashing scores every node for each key and picks the highest; it's simple, balanced without vnodes, and handles arbitrary removals and replica lists (top RF scores), but costs O(N) per lookup, which is fine for tens to hundreds of nodes. Jump hash maps a key to a bucket number with no memory and near-perfect balance, but buckets can only be added or removed at the end, so it suits a growing number of replicated shards, not servers that can fail in any order.

The trap: picking jump hash for a cache tier where any server can die.

**Q (Low): Redis Cluster doesn't use a ring. How does it avoid the `hash % N` problem?**

Answer: It hashes every key into one of a fixed 16,384 slots (`CRC16(key) % 16384`), and a cluster-wide map assigns slots to nodes. The slot count never changes, so no key's slot ever changes; adding a node means migrating some slots to it and updating the map, and clients that hit the wrong node are redirected and refresh their map. It's the fixed-logical-shards approach from 6.8: more explicit control over what moves than a ring, at the cost of keeping and distributing a map.

The trap: thinking every distributed cache or store must use a ring. A large fixed number of slots plus a map solves the same problem.

## Self-Assessment

- [ ] Explain why `hash % N` moves about N/(N + 1) of keys when a node is added.
- [ ] Draw the ring, place nodes and keys, and show exactly which keys move, from where to where, when a node joins or leaves.
- [ ] Explain what virtual nodes fix and what they cost.
- [ ] Place replicas on the ring so they land on distinct machines and zones, and say how much data a new node ends up holding.
- [ ] Explain why consistent hashing doesn't fix hot keys, and name the fixes that do.
- [ ] Choose between a ring, rendezvous hashing, jump hashing, bounded loads and fixed slots for a given system.

## Links

- **Builds on:** [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md)
- **Deeper in:** [5.6 Key-value store](../phase-05-building-blocks/06-key-value-store.md), [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [10.3 Hot keys and the celebrity problem](../phase-10-scaling-patterns/03-hot-keys.md), [7.9 Gossip and failure detection](09-gossip-and-failure-detection.md)
- **Used in:** [11.8 Web crawler](../phase-11-design-problems/08-web-crawler.md)
- **Next:** [7.2 Quorums](02-quorums.md)
