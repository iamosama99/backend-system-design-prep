# 6.7 Replication

## Quick Reference

| | |
|---|---|
| Single-leader | All writes go to one leader, which streams its log to followers. The default for Postgres, MySQL, MongoDB. Simple, no write conflicts |
| Sync vs async | Synchronous: the write is on a follower before it's acknowledged (no loss on failover, slower). Asynchronous: acknowledged first (fast, but a failover can lose acknowledged writes) |
| Replication lag | Followers are behind the leader by milliseconds to minutes. Reads from them can miss the user's own writes or go back in time |
| Multi-leader / leaderless | Writes accepted in several places; available and local, but concurrent writes conflict and need a resolution plan |
| Biggest trap | Reading from a replica right after a write, so the user doesn't see the change they just made |

## What Is This?

Replication keeps a copy of the same data on several machines. Each copy is a **replica**. Replication answers three questions differently in different databases:

1. **Who accepts writes?** One leader, several leaders, or any replica.
2. **When is a write acknowledged?** After the leader alone has it (asynchronous), or after some followers have it too (synchronous).
3. **What happens when a leader fails?** Who takes over, and what happens to writes the old leader had that the new one doesn't?

The answers decide how stale reads can be, whether acknowledged writes can be lost, and what the system does when machines or networks fail.

## Why Does It Exist?

- **Availability:** if one machine fails, another has the data and can serve it (3.2).
- **Durability:** a write that exists on several machines survives the loss of a disk or a whole server (3.3).
- **Read throughput:** reads can be spread across replicas (10.1).
- **Latency:** a replica near the user, in another region, can serve reads with a short round trip (9.7).

Replication doesn't help write throughput or data size: every replica applies every write and holds all the data. That's what partitioning is for (6.8).

**Check yourself:** You add four read replicas to a database whose primary is at 90% CPU from writes. What happens to the primary's load?

## How It Works

### Single-leader replication

One replica is the **leader** (primary). Clients send all writes to it. The leader writes each change to its log and streams the log to the **followers** (replicas, standbys, secondaries), which apply the changes in the same order. Clients can read from the leader or from followers.

```mermaid
graph LR
  C[Clients] -->|writes| L[(Leader)]
  C -->|reads| L
  C -->|reads, may be stale| F1[(Follower 1)]
  C -->|reads, may be stale| F2[(Follower 2)]
  L -->|log stream| F1
  L -->|log stream| F2
  L -->|log stream| CDC[CDC consumer → Kafka]
```

What gets streamed:

- **Physical (WAL shipping):** the leader's low-level write-ahead log (6.4), byte-level page changes. Exact and efficient, but followers must run the same database version, and the log isn't useful to other systems. Postgres streaming replication works this way.
- **Logical (row-based):** a log of row changes: "insert this row", "update row 42, set these columns". Works across versions and can be consumed by other systems. MySQL's binlog in row format and Postgres logical replication.
- **Statement-based:** the SQL statements themselves. Compact, but non-deterministic functions (`now()`, `random()`, auto-increment with concurrency) can produce different results on followers, so it's mostly abandoned.

### Synchronous, asynchronous, semi-synchronous

```mermaid
sequenceDiagram
  participant C as Client
  participant L as Leader
  participant F as Follower
  Note over C,F: Asynchronous
  C->>L: write
  L-->>C: OK
  L->>F: replicate (later)
  Note over C,F: Synchronous
  C->>L: write
  L->>F: replicate
  F-->>L: ack
  L-->>C: OK
```

- **Asynchronous:** the leader acknowledges once the write is in its own log. Lowest latency, and the leader keeps working if followers are slow or down. But if the leader dies, writes not yet sent to followers are lost, even though clients were told they succeeded. This is the default in MySQL and Postgres.
- **Synchronous:** the leader waits for a follower to confirm before acknowledging. A failover to that follower loses nothing. But every write pays a round trip to the follower, and if the synchronous follower is down or slow, writes stall. In practice, one follower is synchronous and the rest asynchronous, or the leader waits for any one of several (Postgres `synchronous_standby_names = 'ANY 1 (a, b, c)'`), so one slow follower doesn't block writes. "Confirm" has levels: Postgres's default synchronous mode (`synchronous_commit = on`) waits until the standby has flushed the WAL to disk, not until it has replayed it, so a read on that standby right after the commit can still miss the write. Only `remote_apply` waits for replay, which is what read-your-writes on a synchronous replica needs.
- **Semi-synchronous** (MySQL): the leader waits until at least one follower has **received** the change (not necessarily applied it). Narrower loss window than async. But if no follower acknowledges within a timeout (10 seconds by default), the leader silently falls back to asynchronous, so the guarantee disappears exactly when things are going wrong. The wait point matters too: in the default `AFTER_SYNC` mode the commit becomes visible only after a follower has it; in the older `AFTER_COMMIT` mode other clients can read a commit that a failover then loses.

Consensus-replicated databases (Spanner, CockroachDB, etcd; 7.4) acknowledge a write once a majority of replicas have it, which is effectively synchronous replication to a quorum, with leader election built in.

### Replication lag and the anomalies it causes

With asynchronous replication, followers are always a little behind: usually milliseconds, but seconds or minutes under load, during a large transaction or a schema change, or while a follower recovers. Reading from a follower then shows a past state of the data. Three user-visible anomalies, matching the session guarantees in 2.8:

**Reading your own writes fails.** A user updates their profile (the write goes to the leader), the page reloads and reads from a follower that hasn't applied it yet, and the old profile appears. The user thinks the save failed and does it again.

```mermaid
sequenceDiagram
  participant U as User
  participant L as Leader
  participant F as Follower (200 ms behind)
  U->>L: UPDATE name = 'Sam'
  L-->>U: OK
  U->>F: GET profile
  F-->>U: name = 'Samantha' (old)
  L->>F: replicate name = 'Sam'
```

**Monotonic reads fail.** Two successive reads go to different followers with different lag, so the user sees a new comment, refreshes, and it's gone.

**Consistent prefix fails.** In a partitioned system, a reply is replicated before the message it replies to, and a reader sees the answer before the question.

Fixes, roughly from simplest to most precise:

- **Read from the leader** for things the user may have just changed (their own profile, their own recent posts), or for a short window (say 10 seconds) after any write by that user.
- **Track the write position:** after a write, remember the leader's log position (Postgres LSN, MySQL GTID) in the user's session; route reads only to followers that have replayed at least that far, or wait briefly for one to catch up, or fall back to the leader.
- **Sticky followers:** route each user's reads to the same follower (hash by user ID), which gives monotonic reads, though not read-your-writes.
- **Update the client optimistically:** show the user's change from local state while the backend catches up.

```typescript
// Read-your-writes via log positions (Postgres). After a write, store the commit LSN in the session.
async function afterWrite(session: Session) {
  const { rows } = await leader.query(`SELECT pg_current_wal_lsn() AS lsn`);
  session.minLsn = rows[0].lsn;
}

async function pickReadPool(session: Session): Promise<Pool> {
  if (!session.minLsn) return randomReplica();
  for (const replica of shuffledReplicas()) {
    const { rows } = await replica.query(
      `SELECT pg_last_wal_replay_lsn() >= $1::pg_lsn AS caught_up`, [session.minLsn]);
    if (rows[0].caught_up) return replica;
  }
  return leader; // no replica has the user's write yet
}
```

In production the replay positions are polled in the background rather than queried per request, but the logic is the same.

### Failover

When the leader fails, a follower must be promoted:

1. **Detect** the failure, usually by missed heartbeats for some timeout.
2. **Choose** a new leader, ideally the most up-to-date follower; in a consensus-based setup, by election (7.4).
3. **Reconfigure:** clients and the other followers switch to the new leader (via DNS, a proxy, a service registry, or a virtual IP), and the old leader, if it comes back, must become a follower.

Failover can be manual (an operator promotes a replica) or automatic (Patroni for Postgres, Orchestrator for MySQL, MongoDB replica set elections, or built into managed services such as Amazon RDS and Aurora).

What goes wrong:

- **Lost acknowledged writes.** With asynchronous replication, the new leader lacks the old leader's last writes. When the old leader returns, its extra writes conflict with what the new leader has since accepted, and they're usually discarded. Clients were told those writes succeeded. Worse, other systems may already have acted on them: in a well-known incident, a promoted MySQL follower reissued auto-increment IDs the old leader had already used, and those IDs were also keys in a Redis cache, so some users were shown other users' data.
- **Split brain.** If the old leader isn't actually dead (it was only cut off from the detector by a network partition), two nodes both believe they're leader and both accept writes, which diverge. Prevention: **fencing**, meaning the old leader is forcibly stopped or cut off from storage before the new one takes over; leader leases that expire; and epoch numbers or fencing tokens on every write so storage rejects writes from an old leader (7.5). Consensus-based election guarantees at most one leader per term.
- **Timeout choice.** Too short, and a GC pause or load spike triggers an unnecessary failover, which itself causes load and risk. Too long, and writes are unavailable for longer during a real failure. Typical automatic failover takes tens of seconds.

### Read replicas

Adding followers to serve reads is the usual first step in scaling a read-heavy database (5.1, 10.1). Points to plan for:

- Every read served by a replica may be stale; decide per query whether that's acceptable, and route the rest to the leader.
- Each replica applies every write, so replicas don't reduce write load, and the leader does a little extra work per replica to stream the log.
- A replica that falls far behind should be removed from the read pool automatically, based on its measured lag.
- A dedicated replica for analytics or reporting keeps heavy queries off the leader, though long queries on a Postgres replica can conflict with replication and be cancelled, or hold it back (6.10).

### Multi-leader replication

Several nodes accept writes, usually one leader per data center or region, and each replicates its writes asynchronously to the others.

Why: writes are accepted locally in each region (low latency), and each region keeps accepting writes if the link between regions breaks. The same model covers clients that work offline (a calendar or notes app on a phone is a "leader" that syncs later) and collaborative editing.

The cost: two leaders can accept conflicting writes to the same record at the same time, and neither knows until replication delivers the other's. There must be a plan for conflicts:

- **Avoid them:** route all writes for a given record to one home region (a user's data is written only in their home region), which gives most of the latency benefit with no conflicts, as long as routing is stable.
- **Last write wins (LWW):** keep the write with the latest timestamp and discard the other. Simple, but silently loses data, and clock skew decides which one (7.3).
- **Merge:** use data types that merge automatically (counters, sets; CRDTs), or keep both versions and merge in application code or ask the user (7.10).

Constraints are also hard: two regions can each accept a username or the last seat, because each checked uniqueness only locally.

### Leaderless replication

Any replica accepts reads and writes (Dynamo-style: Cassandra, ScyllaDB, Riak; 5.6). The client, or a coordinator node, sends each write to all N replicas of the key and treats it as successful when W acknowledge; reads ask R replicas and take the newest value. With R + W > N, the read and write sets overlap (7.2). Replicas that missed writes are fixed by read repair and background anti-entropy. There's no failover, since there's no leader, so it stays available through node failures, but concurrent writes still conflict and need resolution (LWW by default in Cassandra), and it doesn't give linearizability without more machinery.

### Change data capture from the log

The replication log is an ordered record of every committed change, which makes it useful beyond replicas. **Change data capture (CDC)** tools such as Debezium act like a follower: they read the logical log (Postgres logical decoding, MySQL binlog) and publish each change as an event, typically to Kafka. Downstream systems (search indexes, caches, warehouses, other services) consume those events and stay in sync with the database without the application writing to them separately (8.9).

One operational catch: Postgres keeps WAL for a logical replication slot until its consumer confirms it. If the CDC consumer stops, WAL accumulates on the leader until its disk fills. Monitor slot lag and alert on it, and cap retention with `max_slot_wal_keep_size` (Postgres 13+), which invalidates the slot instead of filling the disk; the consumer must then resnapshot.

### Comparing the approaches

| | Single-leader | Multi-leader | Leaderless |
|---|---|---|---|
| Writes accepted | One node | One per region (or device) | Any replica |
| Write conflicts | None | Yes, need resolution | Yes, need resolution |
| Failover | Needed; risk of loss and split brain | Per region | Not needed |
| Read staleness | Followers lag | Regions lag | Depends on R and W |
| Typical use | Most OLTP databases | Multi-region writes, offline clients | High-availability key-value and wide-column stores |
| Examples | Postgres, MySQL, MongoDB, SQL Server | MySQL/Postgres with BDR-style tools, CouchDB, DynamoDB global tables | Cassandra, ScyllaDB, Riak |

**Check yourself:** Your primary fails, and an asynchronous replica that was 2 seconds behind is promoted. Name two things that can go wrong, and one setting that would have avoided the first.

## Trade-offs

- **Synchronous vs asynchronous:** synchronous replication buys zero data loss on failover with higher write latency and the risk of stalls when a synchronous follower is slow. Asynchronous buys low latency and leader independence, with a loss window equal to the lag at the moment of failure. A common compromise is one synchronous (or quorum-synchronous) follower nearby and asynchronous followers elsewhere.
- **Reading from followers:** more read capacity and lower latency, paid for with stale reads that the product must tolerate or the routing must handle.
- **Automatic vs manual failover:** automatic gives shorter outages but risks unnecessary failovers and split brain if fencing is weak; manual is safer and slower.
- **Single-leader vs multi-leader:** a single leader is simple and conflict-free, but all writes travel to one region. Multi-leader gives local writes and regional independence, at the price of conflict resolution and weaker constraints. Prefer single-leader per record (a home region) before true multi-leader.
- **Leaderless:** no failover and high write availability, but conflicts and weaker consistency are the norm, and the application must handle them.

## Numbers to Know

- Asynchronous lag in a healthy same-region setup: usually under 100 ms; under heavy load or large transactions, seconds to minutes.
- Synchronous replication cost: one round trip to the follower per commit, about 0.5–1 ms within a zone, a few ms across zones, 50–150 ms across regions.
- Automatic failover: typically 10–60 seconds from failure to accepting writes on the new leader (Aurora advertises around 30 seconds or less).
- MySQL semi-sync timeout: 10 seconds by default, then it falls back to asynchronous.
- Read replicas per primary: commonly up to about 5–15 (Aurora allows 15).

## Gotchas

- **Reading from a replica right after a write, so users don't see their own change.** Route reads of a user's own recent changes to the leader, or to a replica known to have replayed past the user's last write position.
- **Async replication plus failover losing acknowledged writes.** Writes the old leader acknowledged but hadn't shipped are gone after promotion, and IDs or side effects based on them can collide. Use synchronous or quorum replication to at least one follower for data that can't be lost, and know your loss window.
- **Multi-leader with no conflict plan.** Two regions will eventually edit the same record concurrently. Decide up front: avoid conflicts with a home region per record, merge with CRDTs or application logic, or accept LWW and its silent data loss.
- **Semi-synchronous silently degrading to asynchronous** after a timeout, removing the guarantee during exactly the incidents it was meant for.
- **Split brain** after a partition, with no fencing to stop the old leader writing.
- **Read replicas for a write bottleneck**: each replica applies every write, so they don't help.
- **An abandoned logical replication slot** filling the leader's disk with retained WAL.

**Check yourself:** For a design you know, which reads can be served by replicas, and which must go to the leader? How do you route each?

## Interview Questions

**Q (High): A user edits their profile and the page shows the old version after reload. Why, and how do you fix it?**

Answer: The write went to the leader, but the reload read from an asynchronous replica that hadn't applied it yet: replication lag breaking read-your-writes. Fixes: read the user's own data from the leader (always, or for some seconds after they write); or record the leader's log position (Postgres LSN, MySQL GTID) after the write and route the user's reads to a replica that has replayed at least that far, falling back to the leader; or have the client show the saved data from its own state. Reads of other people's data can keep using replicas.

The trap: reading from a replica right after a write. Adding "it's eventually consistent" doesn't help a user who thinks their save failed.

**Q (High): What's the difference between synchronous and asynchronous replication, and what happens on failover with each?**

Answer: Asynchronous: the leader acknowledges once the write is in its own log and ships it to followers afterwards. Low latency, and followers being slow doesn't affect writes, but on failover the promoted follower may lack the last writes, which are lost even though clients were told they succeeded. Synchronous: the leader waits for a follower to confirm before acknowledging, so promoting that follower loses nothing, but every write pays the extra round trip, and a slow or failed synchronous follower stalls writes unless there are others to fall back to. Synchronous doesn't mean the follower's reads are fresh: in Postgres's default sync mode the follower has the WAL on disk but may not have replayed it yet. A common setup is quorum-synchronous to one of several nearby followers, asynchronous to the rest.

The trap: async replication plus failover losing acknowledged writes, and designing as if acknowledged means durable.

**Q (High): Explain split brain and how to prevent it.**

Answer: After a network partition, the failover system decides the leader is dead and promotes a follower, but the old leader is still running and still accepting writes from clients that can reach it. Now two leaders accept writes that diverge, and merging them later is painful or impossible. Prevention: elect the leader with a consensus system so there's at most one per term (7.4); fence the old leader (stop it, revoke its storage access, or have storage reject writes with an old epoch or fencing token); use leader leases that expire, so a leader that can't renew its lease stops accepting writes.

The trap: treating "detected as unreachable" as "dead". A partitioned leader is alive, and only fencing stops it.

**Q (Medium): When would you use multi-leader replication, and what's the catch?**

Answer: When writes must be accepted locally in several regions, for latency or to keep writing if regions are cut off from each other, or for clients that work offline and sync later. The catch is conflicts: two leaders can accept concurrent writes to the same record, and uniqueness or inventory constraints can be violated because each leader checked locally. You need a plan: give each record a home region that takes its writes; use mergeable data types or application merge logic; or accept last-write-wins and its silent loss of one write.

The trap: multi-leader with no conflict plan, assuming conflicts are too rare to matter. At scale, rare happens daily.

**Q (Medium): How do read replicas help, and what are their limits?**

Answer: They add read capacity and can put reads closer to users, and they double as warm standbys for failover. Limits: they lag, so some reads see stale data and need routing rules; they don't reduce write load at all, since each applies every write; each one adds a little load on the leader to ship the log; and very long queries on a replica can conflict with replication. When writes are the bottleneck, replicas don't help; partitioning (6.8) or reducing writes does.

The trap: proposing read replicas for a write bottleneck.

**Q (Medium): How does change data capture use replication?**

Answer: A CDC tool such as Debezium connects to the database as if it were a replica and reads the logical replication log (MySQL binlog, Postgres logical decoding), turning each committed insert, update and delete into an event published to a stream such as Kafka. Search indexes, caches, warehouses and other services consume those events. Because the log only contains committed changes in commit order, downstream systems get exactly what the database committed without the application dual-writing. Operationally, the slot or binlog position must be monitored: a stalled consumer makes the database retain log files and can fill its disk.

The trap: having the application write to the database and the downstream system separately, which drifts when one write fails.

**Q (Low): What does semi-synchronous replication in MySQL guarantee?**

Answer: The leader waits until at least one follower has received the transaction's binlog events (written to its relay log, not necessarily applied) before acknowledging the commit. So a failover to that follower doesn't lose the transaction. But if no follower acknowledges within the timeout, 10 seconds by default, the leader falls back to asynchronous replication and keeps going, so under exactly the network problems where it matters, the guarantee can quietly disappear.

The trap: treating semi-sync as equivalent to synchronous replication.

## Self-Assessment

- [ ] Describe single-leader, multi-leader and leaderless replication, with an example database for each.
- [ ] Explain synchronous, asynchronous and semi-synchronous replication and the data each can lose on failover.
- [ ] Name the anomalies replication lag causes and implement a read-your-writes fix.
- [ ] Walk through failover, including lost writes and split brain, and how fencing prevents the latter.
- [ ] Explain the conflict-handling options for multi-leader replication.
- [ ] Explain how CDC reads the replication log, and the operational risk of a stalled consumer.

## Links

- **Builds on:** [2.8 Consistency models](../phase-02-fundamentals/08-consistency-models.md), [3.5 CAP and PACELC](../phase-03-non-functional/05-cap-and-pacelc.md)
- **Deeper in:** [6.8 Sharding and partitioning](08-sharding-and-partitioning.md), [6.11 Zero-downtime migrations](11-zero-downtime-migrations.md), [7.2 Quorums](../phase-07-distributed-systems/02-quorums.md), [7.4 Consensus and leader election](../phase-07-distributed-systems/04-consensus-and-leader-election.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [9.7 Multi-region architecture](../phase-09-security-and-operations/07-multi-region-architecture.md), [10.1 Scaling reads](../phase-10-scaling-patterns/01-scaling-reads.md), [7.10 Conflict resolution and repair](../phase-07-distributed-systems/10-conflict-resolution-and-repair.md)
- **Next:** [6.8 Sharding and partitioning](08-sharding-and-partitioning.md)
