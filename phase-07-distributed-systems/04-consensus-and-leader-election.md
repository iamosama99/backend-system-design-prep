# 7.4 Consensus and Leader Election

## Quick Reference

| | |
|---|---|
| What consensus does | Gets a group of nodes to agree on one value, or one ordered log of values, and keep that decision even when some nodes crash or messages are lost |
| Raft | One leader per term, elected by a majority vote; the leader appends commands to its log and an entry is committed once a majority has stored it |
| 2f + 1 | A majority of 2f + 1 nodes survives f failures. 3 nodes tolerate 1, 5 tolerate 2. 4 nodes still tolerate only 1 |
| Where it's used | Metadata, not bulk data: who leads each shard, cluster membership, configuration, locks. ZooKeeper, etcd and Consul offer it as a service |
| Biggest trap | Electing a leader by heartbeats alone with no fencing, so after a partition two nodes both act as leader |

## What Is This?

Consensus is the problem of getting several nodes to agree on a single decision, such that:

- every node that decides, decides the same value (**agreement**);
- the value was actually proposed by someone (**validity**);
- once decided, the decision never changes (**durability** of the decision);
- as long as a majority of nodes are up and the network stays stable long enough to elect a leader, a decision is eventually reached (**termination**; see the FLP question below for why that condition is needed).

Systems rarely need to agree on one value. They need to agree on a **sequence** of values: a replicated log of commands. If every node applies the same commands in the same order to the same starting state, every node ends up in the same state. That's **state machine replication**, and it's what Raft, Multi-Paxos and ZooKeeper's ZAB protocol provide.

Leader election is the most common use: agreeing on which node is in charge, for how long, and making sure no two nodes believe they're in charge at the same time in a way that matters.

## Why Does It Exist?

Many decisions in a distributed system must be made exactly once and agreed on by everyone:

- Which replica is the leader for this shard? (6.7: two leaders means split brain and divergent data.)
- Which nodes are members of the cluster, and which shard ranges does each own?
- Who holds this lock? (7.5)
- Has this configuration change been applied, and in what order relative to others?
- Which of two conflicting requests for the last unit of a resource won?

Doing it naively fails in the ways 2.9 describes. A node can't tell a crashed peer from a slow one or a partitioned one. If nodes elect a leader by noticing that the old leader stopped responding, a partition can make both sides elect their own. If they replicate a decision to "all" nodes, one dead node blocks progress; if to "any" node, two halves of a partition can decide differently.

Consensus protocols solve this with **majorities**. Any two majorities of the same group share at least one node, so two conflicting decisions can't both gather a majority, and anything decided by a majority is known to at least one member of any future majority. A partitioned minority can't decide anything, which is the price: during a partition, the minority side is unavailable for writes (the CP choice in 3.5).

**Check yourself:** A 5-node cluster is split by a partition into groups of 3 and 2. Which side can elect a leader and commit writes, and what happens to clients talking to the other side?

## How It Works

### Majorities and 2f + 1

To survive f crashed nodes while still forming a majority, a cluster needs 2f + 1 nodes:

| Nodes | Majority | Failures tolerated |
|---|---|---|
| 1 | 1 | 0 |
| 2 | 2 | 0 |
| 3 | 2 | 1 |
| 4 | 3 | 1 |
| 5 | 3 | 2 |
| 6 | 4 | 2 |
| 7 | 4 | 3 |

An even number adds a node without adding tolerance: 4 nodes need 3 for a majority and still survive only 1 failure, while every write now waits for one more node, and a partition that splits them 2–2 leaves **neither** side with a majority, so the whole cluster stops. The same applies to placement: spread across only two data centers, the cluster can't survive losing the one holding the majority. Use three sites (even if the third holds a single tie-breaking node) for the cluster to survive the loss of any one site.

Clusters are usually 3 or 5 nodes. More nodes mean more replication work for every write and slower elections; 7 is about the practical maximum for a consensus group, and systems that need more replicas for reads add non-voting members (learners or observers).

### Raft

Raft (Ongaro and Ousterhout, 2014) was designed to be easier to understand and implement than Paxos. It's used by etcd, Consul, CockroachDB, TiKV, YugabyteDB, Kafka's KRaft controller and many others.

**Roles and terms.** Each node is a follower, a candidate or the leader. Time is divided into **terms**, numbered 1, 2, 3...; each term has at most one leader. Every message carries the sender's term. A node that sees a higher term than its own updates its term and becomes a follower. A message with a lower term is rejected. Terms are how stale leaders are detected.

```mermaid
stateDiagram-v2
  [*] --> Follower
  Follower --> Candidate: election timeout, no heartbeat from a leader
  Candidate --> Candidate: split vote, timeout, new term
  Candidate --> Leader: votes from a majority
  Candidate --> Follower: sees a leader or a higher term
  Leader --> Follower: sees a higher term
```

**Elections.**

1. The leader sends heartbeats (empty AppendEntries messages) every so often, for example every 100 ms.
2. A follower that hears nothing for its **election timeout** (randomized, for example 150–300 ms in the paper, 1 s by default in etcd) increments its term, becomes a candidate, votes for itself and asks the others for votes.
3. Each node votes for at most one candidate per term, first come first served, and only for a candidate whose log is at least as up to date as its own (compared by the last entry's term, then index).
4. A candidate with votes from a majority becomes leader and starts sending heartbeats. If the vote splits, the randomized timeouts make one candidate likely to try again before the others.

The log check in step 3 guarantees that a new leader already has every committed entry, because a committed entry is on a majority, and the candidate needed a vote from a majority, so at least one voter had the entry and would refuse a candidate missing it.

```typescript
// RequestVote handler: the safety rules of Raft elections.
class RaftNode {
  currentTerm = 0;                // persisted
  votedFor: string | null = null; // persisted
  log: { term: number; command: unknown }[] = []; // persisted
  role: "follower" | "candidate" | "leader" = "follower";

  onRequestVote(req: { term: number; candidateId: string; lastLogIndex: number; lastLogTerm: number }) {
    if (req.term < this.currentTerm) return { term: this.currentTerm, granted: false };
    if (req.term > this.currentTerm) {
      this.currentTerm = req.term; // a newer term: step down and forget any vote from the old term
      this.votedFor = null;
      this.role = "follower";
      this.persist(); // the new term must be durable before replying, even if the vote is refused
    }
    const myLastTerm = this.log.at(-1)?.term ?? 0;
    const upToDate =
      req.lastLogTerm > myLastTerm ||
      (req.lastLogTerm === myLastTerm && req.lastLogIndex >= this.log.length);
    if ((this.votedFor === null || this.votedFor === req.candidateId) && upToDate) {
      this.votedFor = req.candidateId;
      this.persist(); // the vote must be on disk before replying, or a restart could vote twice
      this.resetElectionTimer();
      return { term: this.currentTerm, granted: true };
    }
    return { term: this.currentTerm, granted: false };
  }

  private persist() { /* fsync currentTerm, votedFor and log */ }
  private resetElectionTimer() { /* restart the randomized timeout */ }
}
```

**Log replication.**

```mermaid
sequenceDiagram
  participant C as Client
  participant L as Leader (term 5)
  participant F1 as Follower 1
  participant F2 as Follower 2
  C->>L: command: set x = 3
  Note over L: append to log at index 8, fsync
  L->>F1: AppendEntries(term 5, prev 7, entry 8)
  L->>F2: AppendEntries(term 5, prev 7, entry 8)
  F1-->>L: ok (fsynced)
  Note over L: 2 of 3 have entry 8: committed
  L->>L: apply to state machine
  L-->>C: ok
  F2-->>L: ok (late, doesn't matter)
  Note over F1,F2: next heartbeat carries commit index 8, followers apply
```

1. The leader appends the client's command to its log and sends it to the followers.
2. Each AppendEntries message includes the index and term of the entry just before the new ones. A follower accepts only if its log matches at that point; otherwise it rejects, and the leader backs up and resends earlier entries until the logs agree. This repairs followers that missed entries or hold leftover entries from an old leader.
3. Once a majority (counting the leader) has stored the entry durably, it's **committed**. The leader applies it to its state machine and answers the client. Followers learn the commit index on the next message and apply too.

A leader only counts replicas towards committing entries from its own term; older entries are committed indirectly when a newer entry after them commits. This closes a subtle hole where an entry on a majority could still be overwritten by a later leader.

**Reads.** A leader can't just answer reads from its state, because it might have been deposed without knowing it, and a new leader may already have committed newer writes. For linearizable reads, the leader either confirms it's still leader with a round of heartbeats to a majority before answering (etcd's ReadIndex), or relies on a **leader lease**: followers promise not to elect a new leader for some time after a heartbeat, so the leader can answer locally until the lease runs out. Leases depend on bounded clock drift (7.3). Reads from followers are faster but may be stale unless they check with the leader first.

**Disruptive servers: PreVote and CheckQuorum.** A follower cut off from the leader keeps timing out and incrementing its term. When it reconnects, its higher term forces the healthy leader to step down, and the cluster holds an election it didn't need; a node on a flaky link can do this repeatedly. With **PreVote**, a node that times out first asks whether the others would vote for it, without incrementing its term, and they refuse if they've heard from a leader recently, so it starts a real election only if a majority agree. With **CheckQuorum**, a leader that hasn't heard from a majority within an election timeout steps down on its own, so an isolated leader stops serving lease-based reads, and followers that have heard from a leader recently ignore vote requests, even at a higher term. etcd and most production Raft libraries implement both.

**Membership changes and snapshots.** Adding or removing nodes is itself done through the log, one server at a time (or with joint consensus), so the old and new configurations can never form separate majorities. Logs grow forever, so nodes periodically **snapshot** their state and discard the log up to that point; a far-behind follower is sent the snapshot.

### Paxos, briefly

Paxos (Lamport) came first and proves the same core idea. Single-decree Paxos agrees on one value in two phases:

1. **Prepare:** a proposer picks a proposal number n higher than any it has seen and asks a majority of acceptors to promise not to accept proposals numbered below n. Each acceptor that promises reports any value it has already accepted.
2. **Accept:** if a majority promised, the proposer sends accept(n, v), where v is the value with the highest proposal number among those reported, or its own value if none were. The value is chosen once a majority accepts it.

Multi-Paxos runs this for each log slot, with a stable leader skipping phase 1 for most entries, which in practice looks much like Raft. The differences that matter in interviews: Paxos as published specifies agreement on one value and leaves the log, leader election and membership to the implementer, so real systems (Chubby, Spanner's Paxos groups) each filled in those parts differently; Raft specifies the whole system, with the restriction that the leader must have the most up-to-date log. Both need a majority, both tolerate f failures with 2f + 1 nodes, and both are safe with any message delays, making progress only when the network is stable enough to elect a leader.

### Coordination services: ZooKeeper and etcd

Few teams implement consensus. They use a coordination service that runs it and exposes a small, strongly consistent store:

**ZooKeeper** (ZAB protocol, similar to Multi-Paxos):

- Data is a tree of small nodes, **znodes**, each holding a few kilobytes at most.
- **Ephemeral** znodes exist only while the client session that created them is alive; if the client stops heartbeating for the session timeout, they're deleted. That's how liveness is tied to data.
- **Sequential** znodes get a unique increasing suffix on creation.
- **Watches** notify a client when a znode changes.
- Writes go through the leader and are linearizable. Reads are served locally by whichever server the client is connected to and can be slightly stale; a client calls `sync` first when it needs the latest value.

Leader election recipe: each candidate creates an ephemeral sequential znode under `/election`. The one with the lowest sequence number is leader. Each other candidate watches only the znode just before its own, so when the leader dies, only the next in line is notified, not every candidate at once (avoiding a herd of reactions).

**etcd** (Raft): a flat key-value store with a global revision number that increases on every change, **leases** (a TTL that keys can be attached to, kept alive by the client), **watches** on keys or prefixes, and **transactions** (if these comparisons hold, do these writes; else do those). Kubernetes stores all cluster state in etcd. Leader election: create a key with your ID attached to your lease, only if it doesn't exist; whoever succeeds is leader; others watch the key. When the leader's lease expires, the key is deleted and the next candidate wins. (etcd's own election helper is a variant: every candidate creates a key under a shared prefix, and the one with the lowest create revision leads.) The leader key's **create revision** is a natural fencing token (7.5).

Consul (Raft) offers similar primitives alongside service discovery. Kafka replaced its dependency on ZooKeeper with KRaft, its own Raft-based metadata quorum, removing ZooKeeper entirely in Kafka 4.0.

### Split brain and fencing

Consensus guarantees at most one leader **per term**. It doesn't stop a deposed leader from believing it's still leader for a while. A leader paused by a long garbage collection, or cut off by a partition, keeps running its code with its old view. It can't commit anything to the consensus log (it can't reach a majority, and followers reject its old term). But if it acts on the outside world (writes to a database, a storage system, a payment API) based on "I'm the leader", those actions can conflict with the new leader's.

Defenses:

- **Fencing tokens:** every action by the leader carries its term (or the create revision of its etcd leader key), and the resource rejects any action with a token lower than the highest it has seen. The new leader's first write raises the bar, and the old leader is locked out (7.5).
- **Leases with a safety margin:** a leader stops acting when its lease is about to expire by its own monotonic clock, before anyone else could be granted leadership. Safe only if clock drift is bounded and pauses are shorter than the margin.
- **Forcible fencing (STONITH, "shoot the other node in the head"):** cut the old leader's power or storage access before promoting a new one, as database failover systems do.

**Heartbeat-only election** is what goes wrong without consensus: nodes ping each other, and if the leader misses a few heartbeats, the next node in some order takes over. During a partition, both sides see the other as dead and both have a leader. With no majority requirement and no fencing, both act, and two schedulers run the same jobs, or two primaries accept writes.

### What consensus costs, and where to use it

Every committed write needs:

- a durable disk write (fsync) on the leader and on a majority of followers, so disk latency matters: etcd needs fast SSDs, and slow fsyncs cause missed heartbeats and spurious elections;
- at least one network round trip from leader to a majority;
- all writes passing through one leader, which caps throughput for that group.

Within a data center, that's a few milliseconds per write and typically thousands to tens of thousands of small writes per second per group. Across regions, every write pays the inter-region round trip. And during an election (a second or so after a leader failure with typical timeouts), the group can't accept writes.

So consensus goes on the **control plane**, not the data path:

- **Use it for:** leader election for each shard, cluster membership, shard maps and configuration, locks and leases, schema metadata. Small data, low write rates, where correctness is everything.
- **Don't put bulk data through one consensus group.** Kafka partitions replicate data through their in-sync replicas, while the KRaft quorum only stores metadata such as which broker leads each partition. Databases such as CockroachDB and Spanner do run consensus for data, but split data into thousands of small ranges, each its own Raft or Paxos group, so no single group is a bottleneck.

**Check yourself:** A team wants every user's "last seen" time, updated on every request, stored in etcd "for consistency". What will happen, and what should go in etcd instead?

## Trade-offs

- **Consensus vs simpler replication:** consensus gives a single, durable order of decisions and automatic, safe leader election, at the cost of majority writes, a leader bottleneck, and unavailability for the minority side during partitions. Asynchronous primary-backup is faster but can lose acknowledged writes and split brain on failover (6.7).
- **3 vs 5 nodes:** 5 nodes survive 2 failures (or one failure during maintenance on another), at the cost of slower writes and more machines. 3 is common for small clusters; 5 for critical control planes.
- **Timeouts:** short election timeouts recover from leader failures faster but cause unnecessary elections during load spikes, GC pauses and slow disks. Long timeouts are stable but leave the group without a leader for longer.
- **Leader reads vs follower reads:** reads confirmed through the leader are linearizable but cost a round trip or depend on leases; follower reads scale and are cheaper but may be stale.
- **Run your own vs use a service:** implementing consensus is notoriously error-prone; use etcd, ZooKeeper, Consul or a database with consensus built in, and keep your own code to using its primitives correctly.

## Numbers to Know

- Cluster size: 3 or 5 voting members; about 7 at most. 2f + 1 nodes tolerate f failures.
- etcd defaults: heartbeat every 100 ms, election timeout 1 s. Raft paper example: election timeouts randomized between 150 and 300 ms.
- etcd sizing: default storage quota 2 GB, suggested maximum 8 GB; requests up to about 1.5 MB. It's for metadata, not data.
- Consensus write latency within a data center: about 1–10 ms, dominated by fsync and one round trip. Across regions: 50–150 ms or more per write.
- Failover in a consensus group: roughly the election timeout plus one election round, typically about a second or a few seconds.
- Byzantine fault tolerance (nodes that lie) needs 3f + 1 nodes; Raft and Paxos only handle crashes and lost messages.

## Gotchas

- **Leader election on a heartbeat alone, with no fencing, so two leaders act at once.** A partition makes each side think the other is dead. Without a majority vote, both elect a leader; even with one, a paused old leader can wake and act. Elect through consensus, and fence every action with the term or the leader key's create revision.
- **An even number of nodes.** 4 nodes tolerate the same 1 failure as 3, add a slower majority, and a 2–2 split stops the cluster. Use 3 or 5, across three failure domains.
- **Consensus on the hot data path when it's only needed for metadata.** Pushing every user write through one consensus group caps throughput at one leader's disk and network, and adds a majority round trip to every request. Keep consensus for leadership, membership, configuration and locks; replicate bulk data per shard, with consensus only choosing each shard's leader.
- **Two data centers with a 2+1 split**: losing the data center with 2 nodes stops the cluster. Use a third site.
- **Slow disks under etcd or ZooKeeper,** causing fsync delays, missed heartbeats and repeated elections.
- **Reading from a ZooKeeper follower and treating it as the latest state**, without `sync`.

**Check yourself:** Your scheduler service runs on 3 nodes and elects a leader with etcd. The leader pauses for 20 seconds in a GC, its lease expires, and another node takes over. What must the old leader's job-dispatching code do when it wakes up?

## Interview Questions

**Q (High): Why do consensus clusters have 3 or 5 nodes, not 4?**

Answer: Decisions need a majority, so a cluster of 2f + 1 nodes tolerates f failures: 3 tolerate 1, 5 tolerate 2. A 4-node cluster needs 3 for a majority, so it still tolerates only 1 failure, while every write waits for one more acknowledgment and there's one more machine to fail. Worse, a partition can split it 2–2, leaving no majority anywhere, so the whole cluster stops accepting writes. The same reasoning applies to placement: spread nodes across three failure domains, because with two, losing the one holding the majority stops the cluster.

The trap: choosing an even number of nodes for "extra redundancy".

**Q (High): Several instances of a scheduler service must ensure only one dispatches jobs. A colleague proposes: each instance pings the leader, and if it misses three heartbeats, the instance with the lowest ID takes over. What's wrong?**

Answer: A node can't tell a dead leader from a partitioned or paused one. During a partition, instances on each side decide the leader is gone and elect their own, so two leaders dispatch the same jobs. Even with a correct election, the old leader may be paused in GC and resume still believing it leads. Fix both: elect through a consensus service (an etcd lease, a ZooKeeper ephemeral node, or a Kubernetes Lease) so at most one instance holds leadership per term, and fence every dispatch with the leadership token (term or etcd create revision), so the job store rejects claims from an older leader. Also make jobs idempotent (7.6), since some double execution is always possible around failover.

The trap: leader election on a heartbeat alone, with no fencing, so two leaders act at once.

**Q (Medium): Walk through how Raft elects a leader and commits a write.**

Answer: Nodes start as followers. A follower that hears no heartbeat for a randomized election timeout increments its term, becomes a candidate, votes for itself and requests votes. Each node grants one vote per term, only to a candidate whose log is at least as up to date as its own. With a majority of votes, the candidate becomes leader for that term and sends heartbeats. To write, the leader appends the command to its log and sends it to followers; each follower checks that its log matches the leader's at the preceding entry, repairing mismatches, and stores the entry durably. Once a majority has it, the entry is committed, applied to the state machine and acknowledged; followers apply it when they learn the new commit index. The up-to-date-log voting rule guarantees any new leader already holds every committed entry.

The trap: saying an entry is committed when the leader writes it, or when all followers have it. It's committed at a majority.

**Q (Medium): Where would you use consensus in a large system, and where would you avoid it?**

Answer: Use it for decisions that must be agreed exactly once and are small and infrequent: electing each shard's leader, cluster membership, the shard map, configuration, distributed locks and leases. Typically through etcd, ZooKeeper or a built-in Raft group. Avoid routing high-volume data through a single consensus group: each write costs a majority fsync and a round trip, and one leader handles all of them, so it caps throughput and adds latency. For data, replicate per shard, using consensus only to choose each shard's leader, or use a database that runs many small consensus groups, one per range, so load spreads.

The trap: consensus on the hot data path when it's only needed for metadata.

**Q (Medium): After a partition heals, can an old leader still cause damage?**

Answer: Inside the consensus protocol, no: its old term is rejected by everyone who has seen the new one, and it couldn't commit anything during the partition because it lacked a majority. Outside the protocol, yes: if it took actions on other systems because it believed it was leader, such as writing to a database, sending emails, or dispatching jobs, those happened in parallel with the new leader's actions, possibly in the window before it learned of the new term. Prevent that by passing the term or etcd create revision as a fencing token with every external action and having resources reject lower tokens, and by having a leader stop acting before its lease could expire.

The trap: assuming consensus alone prevents two nodes from acting as leader; it prevents two leaders from committing in the same term.

**Q (Low): How do Paxos and Raft differ?**

Answer: Both reach agreement through majorities, tolerate f crash failures with 2f + 1 nodes, are always safe and make progress only when a leader can be stably elected. Basic Paxos specifies agreement on one value in two phases (prepare and promise, then accept); Multi-Paxos repeats it per log slot with a stable leader, but leader election, log management and membership changes are left open, so implementations diverge. Raft specifies the whole system: terms, elections with an up-to-date-log rule, log replication with consistency checks, membership changes and snapshots, which makes it easier to implement correctly. Most new systems use Raft; Google's Chubby and Spanner use Paxos variants.

The trap: claiming one is fundamentally more fault-tolerant than the other.

**Q (Low): Is consensus always able to make progress?**

Answer: No. The FLP result (Fischer, Lynch and Paterson, 1985) shows that in a fully asynchronous system, where message delays are unbounded, no deterministic protocol can guarantee consensus terminates if even one node may crash. Practical protocols are always safe (they never decide two different values) but rely on timeouts for liveness: when the network is stable enough for a leader to be elected and heard, they make progress. Under constant partitions, repeated split votes or a leader that keeps getting deposed, the group can stall. They also assume nodes don't lie; tolerating arbitrary or malicious behavior (Byzantine faults) needs 3f + 1 nodes and different protocols.

The trap: claiming consensus is always available. Without a reachable majority, it deliberately stops.

**Q (Low): In a healthy 5-node Raft cluster, one follower sits on a flaky network link, and the cluster keeps losing its leader for a second at a time. Why, and how do you stop it?**

Answer: Each time the flaky follower misses heartbeats, it times out, increments its term and asks for votes. It can't win, because its log is behind or the others can still hear the leader, but when its messages get through, the higher term makes the leader step down, and the cluster runs an election it didn't need. PreVote fixes this: a node first asks whether others would vote for it, without changing its term, and peers that have heard from a leader recently refuse, so the flaky node never inflates its term. CheckQuorum is its companion: followers that have heard from the leader recently ignore vote requests, and the leader steps down only when it can't reach a majority, not because one follower is noisy. Also fix the link, and check for slow fsyncs that make heartbeats late.

The trap: "raise the election timeout on every node." That slows real failover for the whole cluster and doesn't stop the isolated node from inflating its term; it only makes it do so less often.

## Self-Assessment

- [ ] Explain what consensus guarantees and why majorities make it work.
- [ ] Explain why clusters use 2f + 1 nodes and why 4 nodes are worse than 3 or 5.
- [ ] Walk through a Raft election and a committed write, including the voting rule that protects committed entries.
- [ ] Use ZooKeeper or etcd primitives to elect a leader, and say what serves as the fencing token.
- [ ] Explain how a deposed leader can still cause damage and how fencing prevents it.
- [ ] Say where consensus belongs in a design and why it doesn't belong on a high-volume data path.

## Links

- **Builds on:** [6.7 Replication](../phase-06-databases/07-replication.md), [7.3 Time and ordering](03-time-and-ordering.md)
- **Deeper in:** [7.5 Distributed locks](05-distributed-locks.md)
- **Used in:** [11.28 Stock exchange](../phase-11-design-problems/28-stock-exchange.md), [11.31 Deployment system](../phase-11-design-problems/31-deployment-system.md)
- **Next:** [7.5 Distributed locks](05-distributed-locks.md)
