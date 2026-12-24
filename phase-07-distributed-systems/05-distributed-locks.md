# 7.5 Distributed Locks

## Quick Reference

| | |
|---|---|
| What it does | Lets one process among many act on a shared resource at a time, across machines |
| Two purposes | Efficiency (avoid duplicate work; an occasional double is harmless) vs correctness (a double would corrupt data or charge twice). The second needs much stronger machinery |
| Leases | Every distributed lock expires, so a crashed holder doesn't block everyone forever. Expiry means a slow holder can lose the lock without knowing |
| Fencing tokens | An increasing number issued with each grant; the protected resource rejects writes carrying a lower number than it has already seen |
| Biggest trap | A lock with an expiry but no fencing token: a paused process wakes up still believing it holds the lock, and writes alongside the new holder |

## What Is This?

A distributed lock is mutual exclusion across processes on different machines: before touching a shared resource, a process acquires the lock from a lock service, does its work, and releases it. Others trying to acquire it in the meantime wait or give up.

On one machine, a mutex is reliable because the operating system knows exactly when a thread holding it dies. Across machines, the lock service can't tell whether a holder is dead, slow or cut off, so every distributed lock is really a **lease**: a lock that expires after a time-to-live unless renewed. That's what keeps a crashed holder from blocking everyone forever, and it's also what makes distributed locks subtle: a holder that's merely slow can lose the lock without noticing.

The common implementations:

- **Redis:** `SET key token NX PX ttl`, released with a check-and-delete script. Fast and simple, with weak guarantees.
- **Redlock:** the same on several independent Redis nodes, requiring a majority.
- **ZooKeeper and etcd:** locks built on consensus (7.4), using ephemeral nodes or leases, with a natural fencing token.
- **Databases:** row locks (`SELECT ... FOR UPDATE`, 6.6), Postgres advisory locks, or a lock table with conditional writes (DynamoDB's lock client works this way).

## Why Does It Exist?

Some work must not run concurrently across a fleet of identical processes:

- Only one instance should run a nightly billing job, a compaction or a cache rebuild.
- Only one worker should process a given user's account migration at a time.
- An external API that isn't idempotent must not be called twice for the same operation.
- A file in shared storage must not be written by two processes at once.

The key question is what happens if two processes do the work at once anyway:

- **Efficiency:** the cost is wasted work. Two instances rebuild the same cache entry or send the same daily report email twice. Annoying, not harmful. A lock that's right almost always is fine.
- **Correctness:** the cost is damage. A customer is charged twice, a file is corrupted, a counter is wrong. Here "almost always" isn't enough, and as the rest of this page shows, the lock alone can't give a guarantee. The resource being protected has to help.

Before reaching for a lock, check whether the problem needs one at all. If the data lives in one database, its own concurrency control (an atomic conditional update, a unique constraint, a row lock; 6.6) is simpler and stronger than any external lock. Most "we need a distributed lock" problems in interviews are really "we need a conditional write".

**Check yourself:** A team uses a Redis lock so only one instance sends the daily digest email. Another team uses the same pattern so only one instance debits a wallet. Which of the two is in trouble, and why?

## How It Works

### A single-node Redis lock

Acquire by setting a key only if it doesn't exist, with an expiry and a random value unique to this holder. Release by deleting the key only if it still holds your value.

```typescript
import Redis from "ioredis";
import { randomUUID } from "node:crypto";

const redis = new Redis();

async function acquire(resource: string, ttlMs: number): Promise<string | null> {
  const token = randomUUID();
  // NX: only if absent. PX: expire after ttlMs, so a crashed holder doesn't block everyone forever.
  const ok = await redis.set(`lock:${resource}`, token, "PX", ttlMs, "NX");
  return ok === "OK" ? token : null;
}

// Delete only if we still own it. Check and delete must be atomic, hence a Lua script.
const RELEASE = `
if redis.call("get", KEYS[1]) == ARGV[1] then
  return redis.call("del", KEYS[1])
end
return 0`;

async function release(resource: string, token: string): Promise<void> {
  await redis.eval(RELEASE, 1, `lock:${resource}`, token);
}
```

Each detail fixes a known bug:

- **The expiry:** without it, a holder that crashes leaves the lock held forever.
- **The random value, checked on release:** without it, a holder whose lock already expired (and was taken by someone else) deletes the new holder's lock when it finishes.
- **The atomic script:** a separate `GET` then `DEL` has the same bug in the gap between them.

How it still fails:

1. **The holder outlives its lease.** Process A acquires a 10-second lock, then pauses: a stop-the-world garbage collection, a VM migration, swapping, or a slow network call. After 10 seconds the lock expires; process B acquires it. A resumes and finishes its work, unaware. Now A and B both acted. Checking "do I still hold the lock?" just before writing doesn't help, because the pause can happen between the check and the write.
2. **Failover loses the lock.** Redis replication is asynchronous (6.7). A acquires the lock on the primary; the primary crashes before replicating it; a replica is promoted without the key; B acquires the same lock.
3. **Clock problems.** Expiry is measured by the Redis server's clock and the holder's sense of elapsed time. If the server's clock jumps forward, or the client measures with a wall clock that jumps (7.3), the lease ends earlier than either side thinks.

For efficiency locks, these are rare enough not to matter. For correctness, the first alone is fatal, and it applies to **every** lease-based lock, not just Redis.

### Fencing tokens

The fix for a holder outliving its lease is to make the protected resource reject stale holders. The lock service issues a **fencing token** with each grant: a number that strictly increases with every grant of that lock. The holder sends the token with every write, and the resource remembers the highest token it has accepted and rejects any write with a lower one.

```mermaid
sequenceDiagram
  participant A as Client A
  participant L as Lock service
  participant B as Client B
  participant S as Storage
  A->>L: acquire
  L-->>A: granted, token 33
  Note over A: long GC pause
  Note over L: lease expires
  B->>L: acquire
  L-->>B: granted, token 34
  B->>S: write (token 34)
  S-->>B: ok, highest token now 34
  Note over A: wakes, still thinks it holds the lock
  A->>S: write (token 33)
  S-->>A: rejected: 33 < 34
```

The check on the storage side is a conditional write:

```typescript
// The resource enforces the order: a write from an older lock holder can never land after a newer one's.
async function saveReport(reportId: string, body: string, fence: number): Promise<void> {
  const res = await db.query(
    `UPDATE reports SET body = $1, fence = $2 WHERE id = $3 AND fence <= $2`,
    [body, fence, reportId],
  );
  if (res.rowCount === 0) throw new Error("stale lock holder: fenced off");
}
```

Two requirements:

- **The token must be strictly increasing and never reused**, even across lock service failures. A random value isn't a fencing token: the resource can't tell which of two random values is newer. A counter in a single Redis node can go backwards after a failover. Consensus-backed stores provide good tokens: the lock znode's **czxid** (the ID of the transaction that created it) or its sequence number in ZooKeeper, and the lock key's **create revision** in etcd.
- **The resource must check it.** A database (conditional update), an object store with conditional writes, or a service you control can. An external payment API or an email provider can't, which is why calls to them need idempotency keys (7.6) instead.

With fencing, the lock becomes an efficiency mechanism (it stops most concurrent attempts) and the resource's check becomes the correctness mechanism. That's the right split.

### Leases, renewal and timing

A lease should be long enough for the work, but a long lease means a crashed holder blocks others for a long time. The usual pattern:

- A short lease (say 10–30 seconds), renewed by the holder every third of the TTL while it works (a heartbeat, as in the task scheduler, 5.17).
- The holder tracks its own deadline with a **monotonic** clock (7.3), starting the countdown **before** sending the acquire request (so network delay counts against it), and stops acting a safety margin before the deadline.
- If a renewal fails, the holder stops work as soon as it can and assumes the lock is lost.

None of this closes the pause gap: a process can be paused between "I still have 5 seconds" and the write. Leases bound how long a dead holder blocks others; only fencing makes a slow holder harmless.

### Redlock and the debate

Redlock is Redis's proposed algorithm for a lock that survives Redis node failures without replication:

1. Use N independent Redis primaries (typically 5), with no replication between them.
2. Record the start time, then try `SET key token NX PX ttl` on each node in turn, with a short timeout per node.
3. The lock is acquired if it was set on a majority (3 of 5) **and** the total time taken is less than the TTL. Its remaining validity is the TTL minus the time taken minus an allowance for clock drift.
4. If not acquired, release it on all nodes.

It removes the single-node failover problem, since losing one or two nodes doesn't lose the lock. Whether it's safe for correctness was publicly debated in 2016:

- **Martin Kleppmann's argument:** Redlock depends on timing assumptions: bounded network delays, bounded process pauses, and clocks on the Redis nodes not jumping. If a node's clock jumps forward and expires the key early, or the client pauses after acquiring, two clients can hold the lock. And Redlock issues no fencing tokens (the random values aren't ordered), so the resource can't protect itself. His conclusion: for efficiency, a single Redis node is simpler and enough; for correctness, use a consensus-based lock service with fencing tokens.
- **Salvatore Sanfilippo's (Redis's author) response:** the timing assumptions are reasonable in practice if operators prevent clock steps (slewing instead of jumping); a pause after acquiring affects every lease-based lock, Redlock included; and if the resource can check fencing tokens, the unique random value can be used for a similar check-and-set.

The useful conclusions for an interview: every lease-based lock can be held by two clients when a holder pauses; correctness needs the resource to reject stale holders; Redlock's guarantees depend on clocks and pauses behaving, and it doesn't produce ordered tokens. Use Redis locks (single node or Redlock) for efficiency, and don't rely on any lock alone for correctness.

### ZooKeeper and etcd locks

Consensus-based stores give stronger locks:

**ZooKeeper:** each contender creates an ephemeral sequential znode, such as `/locks/report-42/lock-0000000017`. The lowest sequence number holds the lock. Every other contender watches the znode immediately before its own and waits; when that one is deleted, it rechecks whether it's now lowest. Ephemeral znodes disappear when the holder's session expires (the client stops heartbeating for the session timeout), which acts as the lease. The znode's creation transaction ID (czxid) is a strictly increasing fencing token. Writes are linearizable, so there's no failover gap like Redis replication.

**etcd:** grant a lease with a TTL and keep it alive; in a transaction, create the lock key attached to the lease only if it doesn't exist (create revision equal to 0); otherwise wait on a watch. etcd's concurrency library implements this as a mutex where contenders queue by create revision. The lock key's create revision is the fencing token; its mod revision changes on every update, so it isn't one. When the lease expires, etcd deletes the key, and the next contender acquires it.

Both still have the pause problem (a holder whose session or lease expired during a GC pause doesn't know until it next talks to the server), so they still need fencing for correctness. What they add over Redis is linearizable state, no loss on failover, and tokens that are actually ordered. The cost: a consensus write (a few milliseconds) per acquire and release, and a cluster to operate. That suits locks that are held for seconds to minutes and acquired a few times per second, not locks taken thousands of times a second per item.

### Alternatives to a lock

Often a lock isn't needed at all:

- **Conditional writes (compare-and-set).** "Book seat 14C only if it's still free": `UPDATE seats SET holder = $user WHERE id = $seat AND holder IS NULL`, or a DynamoDB condition expression, or a version check (6.6). The database decides atomically; no lock service, no lease, no pause problem.
- **Unique constraints.** "Only one active subscription per user" is a unique index, not a lock.
- **Idempotency.** If doing the work twice has the same effect as doing it once (7.6), double execution is harmless and a best-effort lock (or none) is enough.
- **One writer per partition.** Route all operations for a given key to one consumer, for example by using the key as the Kafka partition key (5.12): each partition is consumed by exactly one consumer in a group, so operations on the same key run in order with no locking. Rebalancing can still briefly overlap two consumers, so pair it with idempotent or fenced writes (Kafka's consumer group generation number serves as a fencing token).
- **Database locks for database work.** If the processes already share a Postgres database, `pg_try_advisory_lock(key)` or a row lock gives mutual exclusion without another system. Session-level advisory locks are released if the connection drops, and they break behind a connection pooler in transaction mode (PgBouncer), where the lock and unlock can run on different server connections.

### Choosing

| Situation | Use |
|---|---|
| The data being protected lives in one database | Conditional update, unique constraint or row lock |
| Avoiding duplicate work; a rare double is fine | Single-node Redis lock with a TTL |
| Double execution causes damage, and the resource can check a token | Consensus-backed lock (etcd, ZooKeeper) plus fencing tokens checked by the resource |
| Double execution causes damage, and the resource is external (payment API) | Idempotency keys on the external call, plus a lock for efficiency |
| High volume of operations per key, in order | One writer per partition, with fenced or idempotent writes |

**Check yourself:** A worker holds an etcd lock and writes to S3. It pauses for 40 seconds; its lease was 15 seconds. What happens with and without a conditional write on the S3 object?

## Trade-offs

- **Redis vs consensus-based locks:** Redis is fast (sub-millisecond), simple and probably already deployed, but a failover or a clock jump can grant the lock twice, and it has no ordered tokens. etcd and ZooKeeper are linearizable and provide fencing tokens, at a few milliseconds per operation and the cost of running a cluster.
- **Short vs long leases:** short leases let others take over quickly after a crash, but risk expiring under a slow but healthy holder, causing double work. Long leases are safer for slow work, but a crash blocks the resource for longer. Renewal gets most of both.
- **Lock vs conditional write:** a lock is a separate system with its own failure modes and needs fencing for correctness anyway. A conditional write on the data itself is atomic and has none of those problems, but only works when one store holds the data being protected.
- **Lock vs one writer per partition:** a per-key lock serializes work with coordination on every operation; partitioning gives ordering by construction and scales with partitions, at the cost of rebalancing pauses and needing a stream or router keyed by the right field.

## Numbers to Know

- Redis `SET NX PX`: well under a millisecond within a data center.
- etcd or ZooKeeper lock acquire: one consensus write, about 1–10 ms in a region.
- Typical lease: 10–30 seconds, renewed every third of the TTL.
- Garbage collection pauses: milliseconds normally, but seconds (occasionally much longer) on large heaps or under memory pressure; VM pauses and live migration can add seconds.
- ZooKeeper session timeout: between 2 and 20 times `tickTime`; with the commonly configured `tickTime` of 2 s, that's 4–40 s.
- Redlock: usually 5 independent Redis primaries; the lock needs 3.

## Gotchas

- **A lock with expiry but no fencing token.** A process paused by GC or a slow network wakes up after its lease expired and someone else acquired it, still believing it holds the lock, and writes alongside the new holder. Have the lock service issue increasing tokens and the resource reject writes with lower ones.
- **Relying on a Redis lock for correctness rather than efficiency.** Asynchronous replication can lose the lock in a failover, clock jumps can expire it early, and there's no ordered token. Use it to avoid duplicate work; protect correctness at the resource (fencing, conditional writes, idempotency).
- **Reaching for a lock where a conditional write is enough.** If the data is in one database, `UPDATE ... WHERE holder IS NULL` or a version check decides atomically, with no lock service, lease or pause problem.
- **Releasing a lock without checking you still own it,** deleting the next holder's lock.
- **Measuring the lease with the wall clock,** or starting the countdown after the acquire returned rather than before it was sent.
- **Doing slow, unbounded work (an external call with no timeout) while holding a lock,** so the lease expires mid-work.
- **Using a random lock value as a fencing token.** It identifies the holder, but the resource can't tell which of two random values is newer.

**Check yourself:** Name two ways two clients can end up holding the same single-node Redis lock, and which of them fencing tokens fix.

## Interview Questions

**Q (High): How would you implement a distributed lock with Redis, and what can go wrong?**

Answer: Acquire with `SET lock:key <random token> NX PX 30000`: set only if absent, with an expiry so a crashed holder can't block everyone forever. Release with a Lua script that deletes the key only if its value is still your token, so you don't delete a lock that expired and was taken by someone else. What can go wrong: a holder pauses (GC, VM pause, slow I/O) past the expiry, another client acquires the lock, and both act; with Redis replication, the primary can fail before replicating the lock and the promoted replica grants it again; and a clock jump on the server can expire it early. It's fine for avoiding duplicate work, but correctness needs the resource to reject stale holders.

The trap: presenting `SET NX` with a TTL as a correct mutex.

**Q (High): A client acquires a lock, then has a 30-second GC pause, longer than the lock's TTL. What happens, and how do you make it safe?**

Answer: The lock expires during the pause and another client acquires it and starts writing. The first client resumes still believing it holds the lock, because nothing tells it otherwise until it next talks to the lock service, and its write lands too: two holders, corrupted data. Checking the lock before writing doesn't help, since the pause can happen right after the check. The fix is fencing: the lock service issues a strictly increasing token with each grant (etcd create revision, ZooKeeper czxid), the client sends it with each write, and the resource rejects writes with a token lower than the highest it has seen. The new holder's first write locks the old holder out.

The trap: a lock with an expiry but no fencing token, relying on the holder to notice it lost the lock.

**Q (High): Would you use a Redis lock to make sure a customer's card is only charged once?**

Answer: Not as the guarantee. A Redis lock can be granted twice (a holder pausing past its TTL, a failover losing the key, a clock jump), so it reduces duplicate attempts but can't rule them out, and a double charge is exactly the outcome that can't happen. Correctness has to come from the operation itself: send the payment provider an idempotency key derived from the order (7.6), so a second attempt returns the first result instead of charging again, and record the payment with a unique constraint on the order ID. A lock can still sit in front to avoid wasted concurrent attempts, as an efficiency measure.

The trap: relying on a Redis lock for correctness rather than efficiency.

**Q (High): Two users try to book the last seat at the same moment. Do you need a distributed lock?**

Answer: No. The seat's state lives in one database, so let the database decide atomically: `UPDATE seats SET holder = $user, held_until = now() + interval '10 minutes' WHERE id = $seat AND (holder IS NULL OR held_until < now())`. Exactly one update matches; the other gets zero rows and is told the seat is gone. The same works with a version column, a unique constraint on (event, seat) in a bookings table, or a DynamoDB condition expression. A separate lock service would add latency and failure modes and still need fencing; the conditional write has none of that.

The trap: reaching for a lock where a conditional write is enough.

**Q (Medium): What is Redlock, and what was the debate about it?**

Answer: Redlock acquires the same lock key on a majority of several independent Redis primaries (typically 3 of 5) within a time shorter than the TTL, so losing one or two Redis nodes doesn't lose the lock, unlike a single primary with asynchronous replication. Kleppmann argued it isn't safe for correctness: it assumes bounded network delay, bounded process pauses and clocks that don't jump; violate any and two clients can hold the lock; and it doesn't issue ordered fencing tokens, so the resource can't protect itself. Sanfilippo responded that those assumptions are reasonable with careful operations, and that pauses after acquiring affect every lease-based lock. The practical conclusion: use Redis locks for efficiency, and for correctness use a consensus-based lock plus fencing, or avoid the lock with conditional writes.

The trap: saying Redlock "fixes" the pause problem. No lease-based lock can.

**Q (Medium): How do ZooKeeper or etcd locks differ from Redis locks?**

Answer: They run on consensus, so the lock state is linearizable and survives node failures without the asynchronous-replication gap. In ZooKeeper, each contender creates an ephemeral sequential znode; the lowest holds the lock, each waiter watches its predecessor, and the znode vanishes when the holder's session expires. In etcd, a contender creates a key attached to its lease only if absent, and others watch it. Both provide a strictly increasing number (the znode's czxid or sequence number, the key's create revision) to use as a fencing token. They're slower (a consensus write per operation) and need a cluster to operate, and a paused holder still doesn't know its session expired, so the resource must still check the token.

The trap: assuming a consensus-based lock removes the need for fencing.

**Q (Medium): How can you avoid needing locks at all for per-entity operations?**

Answer: Give each entity a single writer. Partition the work by entity ID, for example as the Kafka partition key, so all operations for one entity go to one partition and are processed in order by one consumer. No two consumers handle the same entity concurrently in normal operation, so there's nothing to lock. During a consumer group rebalance, an old and a new consumer can overlap briefly, so make the writes idempotent or fence them with the group generation or an entity version. Other lock-free options: conditional writes with a version check, and operations designed to be idempotent.

The trap: assuming partition ownership is exclusive at every instant. Rebalances create brief overlaps.

**Q (Low): How do you choose a lock's lease length?**

Answer: Long enough that a healthy holder rarely loses it mid-work, short enough that a crashed holder doesn't block others for long. Usually a short lease (10–30 seconds) renewed every third of its TTL while work continues, with the holder tracking its deadline on a monotonic clock that starts before the acquire request is sent, and stopping a safety margin early. Bound every operation done under the lock with a timeout shorter than the lease. If a renewal fails, stop and assume the lock is lost. And since none of this prevents a pause between checking and writing, fence the writes that matter.

The trap: setting a very long TTL "to be safe", which just makes crashes block the resource for longer without fixing pauses.

## Self-Assessment

- [ ] Say whether a given lock is for efficiency or correctness, and what that implies for its implementation.
- [ ] Implement a single-node Redis lock correctly and list three ways it can grant the lock twice.
- [ ] Explain fencing tokens, what makes a valid token, and what the resource must do.
- [ ] Summarize the Redlock debate and its practical conclusion.
- [ ] Describe a ZooKeeper or etcd lock and where its fencing token comes from.
- [ ] Replace a proposed lock with a conditional write, a unique constraint, idempotency or one writer per partition, where appropriate.

## Links

- **Builds on:** [6.6 Locking and concurrency control](../phase-06-databases/06-locking-and-concurrency-control.md), [7.4 Consensus and leader election](04-consensus-and-leader-election.md)
- **Deeper in:** [5.17 Task scheduler](../phase-05-building-blocks/17-task-scheduler.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md)
- **Used in:** [11.13 Uber](../phase-11-design-problems/13-uber.md)
- **Next:** [7.6 Idempotency and delivery guarantees](06-idempotency-and-delivery-guarantees.md)
