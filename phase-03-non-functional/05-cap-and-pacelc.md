# 3.5 CAP and PACELC

## Quick Reference

| | |
|---|---|
| C | Consistency — linearizability (2.8): every client sees the same, real-time-ordered result |
| A | Availability — every request to a reachable node gets a response |
| P | Partition tolerance — the system keeps operating despite network messages being lost/delayed between nodes |
| CAP's real claim | When a partition happens, you must choose C or A — you can't have both during the partition |
| PACELC | Extends CAP: even with no partition (E), you still trade latency (L) against consistency (C) |

## What Is This?

CAP is a theorem about what's achievable in a distributed data system during a network partition: you can't have perfect consistency and perfect availability at the same time once nodes can't talk to each other — you have to pick which one breaks. PACELC extends the thinking to the normal case, when there's no partition at all: even then, lower latency and stronger consistency pull against each other.

## Why Does It Exist?

"Pick two of three" is the popular but misleading summary of CAP, and it's worth having this topic precisely because that summary leads to wrong conclusions (like thinking a single-node, non-partitioned system needs to "pick" anything, or that partition tolerance is optional). The real, narrower claim CAP makes is specific and useful: *when a partition occurs*, a distributed system must choose between staying consistent (refusing some requests to avoid giving conflicting answers) or staying available (answering anyway, risking inconsistency). PACELC exists because CAP alone says nothing about the much more common situation — no partition — where there's still a real, continuous trade-off between latency and consistency.

**Check yourself:** Is partition tolerance something a distributed system can choose to have or not have, the way it can choose consistency or availability?

## How It Works

### What C, A and P actually mean

- **Consistency (C)**, in CAP's specific sense: linearizability (2.8) — every client, reading or writing any node, sees a single, real-time-consistent view of the data.
- **Availability (A)**: every request to a node that's still reachable gets a (non-error) response — not necessarily a *correct* or *consistent* one, just a response.
- **Partition tolerance (P)**: the system continues operating even though some messages between nodes are lost or arbitrarily delayed.

CAP's "A" is much stricter than the availability measured in nines (3.2). CAP-A requires *every* non-failing node to answer, including nodes cut off on the minority side. A leader-based database with fast automatic failover can reach 99.99% in the 3.2 sense while being neither CAP-available (the minority side refuses writes) nor, if clients read from asynchronous replicas, CAP-consistent. "Highly available" and "AP" are different claims.

### Why partition tolerance isn't optional

Networks partition. This isn't a design choice a system gets to opt out of — given enough nodes and enough time, some network link will fail, some switch will misbehave, some region will become unreachable from another. A system that "chooses CA" (consistent and available, no partition tolerance) is really a system that hasn't yet experienced a partition, or that stops working entirely when one happens — which isn't a real third option, it's just an unhandled case. This is why practitioners describe the honest choice as CP vs AP, not CA vs CP vs AP: P is a fact about operating over a network, not a feature to select.

### CP vs AP, with examples

During an actual partition, a system has to decide, for the side(s) of the partition that can't reach the rest:

- **CP** (consistent, not available during the partition): refuse requests on a node that can't confirm it has the latest state, rather than risk answering incorrectly. Examples: ZooKeeper, etcd and HBase, or any database requiring a majority quorum to serve a read/write, reject requests on a minority partition rather than let it answer with possibly-stale data.
- **AP** (available, not consistent during the partition): keep answering requests on every reachable node, even though nodes on different sides of the partition might diverge. Example: Cassandra at its default consistency levels — both sides of a partition keep serving reads and writes, and conflicting writes are reconciled once the partition heals by last-write-wins on per-column timestamps. (Riak and the original Dynamo paper tracked versions with vector clocks instead, keeping conflicting versions for the application to merge.) DynamoDB global tables behave this way across regions: every region accepts writes, and conflicts are resolved by last-writer-wins.

```mermaid
graph TB
  subgraph "Partition occurs"
    N1[Node group A] -.-x N2[Node group B]
  end
  N1 --> C1{"CP choice: refuse requests on minority side"}
  N1 --> C2{"AP choice: keep answering, reconcile later"}
```

### PACELC: the trade-off when there's no partition

CAP only speaks to behavior *during* a partition (P). PACELC observes that even in the normal case — **E**lse, no partition — there's still a trade-off: **L**atency vs **C**onsistency. A system can respond fast by reading from a nearby replica that might be slightly stale (lower latency, weaker consistency), or it can wait to confirm agreement across replicas before responding (stronger consistency, higher latency). This trade-off exists continuously, not just during rare partition events, which is why PACELC is the more complete, practically useful framing: CAP describes a rare emergency; PACELC describes a trade-off every single request makes.

### Where real databases sit

- **Spanner**: PC/EC — prioritizes consistency during a partition (CP) and pays a latency cost even without one (EC), using synchronized clocks (TrueTime) and consensus to offer external consistency globally: strict serializability, so every read sees every transaction that committed before it started, which includes linearizability.
- **Cassandra**: PA/EL (by common default configuration) — prioritizes availability during a partition (AP) and favors low latency normally (EL), with tunable consistency levels per query that can trade back toward consistency if needed.
- **DynamoDB**: within one region, each partition's replicas are kept in sync by a leader using Multi-Paxos, so writes go through the leader and both sides of a partition never accept conflicting writes. The EL side is the default read: eventually consistent reads can be served by any replica, fast but possibly stale, while opt-in strongly consistent reads go to the leader at higher latency and cost. Global tables add the PA side across regions (any region accepts writes, last-writer-wins). The same product sits in different places depending on the feature — modern databases are usually *tunable*, not fixed at one point in the CAP/PACELC space.
- **MongoDB**: configurable write/read concerns let it lean either way. A primary that loses its majority steps down, so writes with `w: "majority"` are CP; for linearizable reads you also need `readConcern: "linearizable"`, because a deposed primary that hasn't yet noticed its demotion can briefly serve stale data. Reading from secondaries with weaker concerns moves it toward availability and low latency — again, not a single fixed label.

This tunability is exactly why labelling a real database with a single fixed CP or AP tag, without qualification, tends to be wrong — most production databases let you choose per-operation where to sit on these trade-offs.

**Check yourself:** Why is "CA" (consistent and available, but not partition tolerant) not a real option for a genuinely distributed system?

## Trade-offs

The CP choice means some requests fail (or are delayed significantly) during a partition, in exchange for never returning a wrong answer. The AP choice means requests always get an answer, in exchange for that answer sometimes being stale or requiring later reconciliation (and potential conflict resolution logic). PACELC's L-vs-C trade-off is paid on every request, not just during partitions — favoring latency means tolerating staleness as routine, not exceptional, behavior.

## Numbers to Know

What choosing consistency costs is mostly round trips to a quorum:

| Where the replicas are | Extra latency per strongly consistent write (or read) |
|---|---|
| Same zone | ~0.5–1 ms |
| Across zones in one region | ~1–3 ms |
| Across regions on one continent | ~10–40 ms |
| Across continents | ~70–200 ms |

A three-region quorum write pays the round trip to the nearer of the other two regions, not the farther one, which is why placing replicas matters as much as the consistency setting. Failing over during a partition typically takes seconds to tens of seconds (detection plus electing a new leader), and that window is when a CP system refuses writes.

## Gotchas

- "Pick two of three" — the actual theorem only forces a choice between C and A *during a partition*; it says nothing about normal operation, where PACELC's separate latency/consistency trade-off applies instead.
- Calling a distributed system "CA" — partition tolerance isn't optional for a system spanning more than one node over a real network; describing a system as CA means it hasn't been tested under partition, not that it has solved partition tolerance.
- Labelling a tunable database as simply "CP" or "AP" — most real systems (Cassandra, DynamoDB, MongoDB) let consistency/availability trade-offs be set per query or per deployment, so a single fixed label is usually an oversimplification worth qualifying.

**Check yourself:** If someone says "our database is CP," what follow-up question checks whether that's actually a meaningful, verified claim rather than an assumed label?

## Interview Questions

**Q (High): What does CAP actually say, and why is "you can only have two of the three" a misleading summary?**

Answer: CAP says that *during a network partition*, a distributed system must choose between consistency (refuse to risk an inconsistent answer) and availability (keep answering, risking inconsistency) — it cannot have both at that moment. Partition tolerance isn't a third thing you trade away to get the other two; for a genuinely distributed system operating over a real network, partitions will happen, so partition tolerance is a given, not a choice. The honest framing is CP vs AP, decided for the moment a partition occurs — not a three-way pick where dropping P is a legitimate option.

The trap: reciting "pick two of three" and naming one pair for the whole system, as if the C-versus-A choice applied to every request. It only applies while a partition lasts; the rest of the time the trade-off is latency against consistency.

**Q (High): What does PACELC add that CAP doesn't cover?**

Answer: CAP only describes behavior during a partition — a rare event. PACELC adds that even when there's no partition (the "Else" case), there's still a continuous trade-off between latency (L) and consistency (C): answering fast by reading a possibly-stale nearby replica, versus waiting to confirm consistency across replicas before responding. This is the trade-off a system makes on effectively every request during normal operation, which makes PACELC more practically relevant day-to-day than CAP's partition-specific framing.

The trap: discussing a system's consistency/availability properties using only CAP language, and missing that its everyday (non-partition) latency/consistency trade-off is a separate, constantly-relevant decision.

**Q (High): A candidate describes their sharded, replicated database as "CA". What questions expose the problem?**

Answer: Ask what happens when the network between two replicas drops packets for 30 seconds. Either some requests wait or fail until it heals (they chose consistency: CP), or both sides keep answering and may diverge (they chose availability: AP). There's no third option, because the partition isn't something the system gets to opt out of; switches fail, links get congested and GC pauses look like partitions. "CA" only describes a system that doesn't need a network between its parts, which in practice means a single node. A single-node Postgres is "CA" only in the sense that it has no partition to tolerate; the moment it has a replica, you have to decide what the replica does when it can't reach the primary.

The trap: calling a distributed system CA. It means the design hasn't decided what happens during a partition, so the behavior will be decided by accident during the first one.

**Q (High): Where do Spanner, Cassandra, DynamoDB and MongoDB sit under PACELC?**

Answer: Spanner is PC/EC: it favors consistency during partitions (a minority side can't commit) and pays for it with latency normally, since every write needs a Paxos majority and commit wait on TrueTime. Cassandra is PA/EL by default: it stays available during partitions and favors latency normally, but you can choose QUORUM or ALL per query to move toward consistency. DynamoDB writes go through a per-partition leader (Multi-Paxos), so a single-region table is not "both sides keep writing"; it is EL through its default eventually consistent reads, with strongly consistent reads and transactions opt-in at more latency and capacity, and global tables are PA/EL across regions with last-writer-wins. MongoDB with majority writes and linearizable reads is PC/EC (a primary that loses its majority steps down); with weaker concerns or reads from secondaries it moves toward availability and latency.

The trap: memorizing one letter pair per product. Most of these are tunable per query or per operation, so the honest answer names the default and the setting that changes it.

**Q (Medium): A team runs Cassandra with QUORUM reads and writes (R + W > N) and says that makes it linearizable, so effectively CP. Is it?**

Answer: No. Overlapping quorums guarantee that a read reaches at least one replica holding the latest *successful* write, but two things still break linearizability. Conflicts are resolved by last-write-wins on client or coordinator timestamps, so with clock skew a later write can lose to an earlier one. A write that fails (it reached one replica but not a quorum) is reported as failed, yet that replica keeps it, and a later read or repair can surface it, so a value the client was told didn't commit appears anyway. Quorums give "read your latest acknowledged write, usually". For real linearizability on a key, Cassandra offers lightweight transactions (`IF` conditions, run through Paxos), which cost several extra round trips. Use them only for the operations that need them, such as claiming a unique username.

The trap: answering "R + W > N, so it's strongly consistent". Quorum overlap is necessary for linearizability but not sufficient: last-write-wins and partially applied failed writes still break it.

**Q (Medium): During a partition, what exactly becomes unavailable in a CP system?**

Answer: Usually only the minority side, and often only writes. In a leader-based system with a majority quorum, the side that holds the majority elects or keeps a leader and continues normally. Nodes on the minority side can't reach a quorum, so they reject writes and linearizable reads; they may still serve stale reads if the application allows it. Clients that can reach the majority see a short blip during leader election and then carry on. So "CP" doesn't mean the system goes down in a partition: it means the clients stuck on the wrong side get errors instead of possibly wrong answers.

The trap: describing CP as "the database goes down during a partition". Most of the system usually keeps working, and the real design question is what to show the users who are stranded on the minority side.

**Q (Low): Give an example of a CP choice and an AP choice during a partition, with a real consequence of each.**

Answer: A CP choice: a quorum-based system refuses writes (or reads) on a minority partition until it can reach a majority again — the consequence is that some clients get errors or timeouts during the partition, but no client ever sees conflicting or stale data presented as current. An AP choice: a system like Cassandra keeps serving reads and writes on both sides of a partition — the consequence is that two clients on different sides can read different (possibly conflicting) values until the partition heals and the system reconciles them, by last-write-wins in Cassandra's case, which silently discards one of the conflicting writes.

The trap: describing only the mechanism (quorum, or multi-side writes) without naming the concrete user-facing consequence — an interviewer is checking whether you understand what each choice actually costs a real client during the partition.

## Self-Assessment

- [ ] I can state precisely what CAP does and doesn't claim, without resorting to "pick two of three."
- [ ] I can explain why partition tolerance isn't a real option to decline for a distributed system.
- [ ] I can explain what PACELC adds beyond CAP and why it's relevant on every request, not just during partitions.
- [ ] I can avoid giving a real database a single unqualified CP/AP label without checking its tunable settings.
- [ ] I can explain why quorum reads and writes (R + W > N) are not enough for linearizability.

## Links

- **Builds on:** [2.8 Consistency models](../phase-02-fundamentals/08-consistency-models.md), [2.9 Failure models](../phase-02-fundamentals/09-failure-models.md)
- **Next:** [3.6 Fault tolerance and disaster recovery](06-fault-tolerance-and-disaster-recovery.md)
