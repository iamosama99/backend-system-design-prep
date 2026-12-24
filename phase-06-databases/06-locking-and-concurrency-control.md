# 6.6 Locking and concurrency control

## Quick Reference

| | |
|---|---|
| Atomic conditional update | One statement that checks and changes: `UPDATE ... SET qty = qty - 1 WHERE id = ? AND qty > 0`. The first choice for a single row |
| Pessimistic locking | Lock the rows first (`SELECT ... FOR UPDATE`), decide, write, commit. Others wait. Suits high contention and multi-row decisions |
| Optimistic concurrency | Read with a version, write `WHERE version = ?`, retry if nothing matched. No waiting. Suits low contention, such as user edits |
| Deadlocks | Two transactions each wait for a lock the other holds; the database aborts one. Avoid by locking in a consistent order and keeping transactions short |
| Biggest trap | Read-modify-write in application code with no lock and no condition: correct in testing, loses updates under load |

## What Is This?

Concurrency control is how a database, and the application on top of it, keeps concurrent changes to the same data from corrupting it. The isolation level (6.5) sets the database's default behavior; this page is about the specific tools you reach for when a particular piece of code reads something, decides, and writes: lock it first, check a version when writing, or fold the whole thing into one atomic statement.

Each tool fits a different level of contention, meaning how often two transactions want the same row at the same time. Choosing the wrong one gives either lost updates, long queues of blocked requests, or storms of retries.

## Why Does It Exist?

Most application code follows the pattern "read the current state, compute the new state, write it back". If two requests do that to the same row at the same time, both compute from the same old state, and one result overwrites the other. At the default isolation level, the database doesn't stop this (6.5).

Serializable isolation would, but it's expensive to apply everywhere. So databases provide narrower mechanisms that protect exactly the rows a piece of code depends on, and the application decides where each one is needed.

**Check yourself:** A product page lets two admins edit the same product description. Admin A saves, then Admin B saves a version based on what they loaded before A's change. What happens to A's edit, and is a lock the right fix?

## How It Works

### Atomic conditional updates

The simplest and often best tool: make the read, the check and the write one statement, so the database does them atomically on the row.

```sql
-- Decrement stock only if available; the WHERE clause is the check.
UPDATE inventory SET qty = qty - 1
 WHERE item_id = $1 AND qty > 0
RETURNING qty;
```

If zero rows come back, the item was sold out. There's no window between reading and writing, because the statement takes the row's write lock, re-reads the latest committed value, checks the condition, and writes. Other examples:

- Counters: `SET views = views + 1`.
- Balances: `SET balance = balance - 30 WHERE id = ? AND balance >= 30`.
- State machines: `SET status = 'shipped' WHERE id = ? AND status = 'paid'`, so an order can't be shipped twice or before payment.
- Upserts: `INSERT ... ON CONFLICT (key) DO UPDATE ...`, which creates or updates without a check-then-insert race.
- In other stores: DynamoDB `ConditionExpression`, Redis `INCR` or a Lua script, MongoDB `findOneAndUpdate` with a filter, compare-and-set in etcd.

It covers a single row (or item) and logic simple enough to express as a condition. When the decision needs several rows or real application logic, use a lock or a version check.

### Pessimistic locking

Assume conflict, and lock the rows before reading them for a decision. Other transactions that want to lock or modify the same rows wait until this one commits or rolls back.

```typescript
async function transfer(fromId: string, toId: string, amount: number) {
  await db.transaction(async (tx) => {
    // Lock both rows in one statement; ORDER BY makes every transfer lock them in the
    // same order (the database's ordering of id), so two opposite transfers can't deadlock.
    await tx.query(`SELECT id FROM accounts WHERE id IN ($1, $2) ORDER BY id FOR UPDATE`, [fromId, toId]);

    const { rows } = await tx.query(`SELECT balance FROM accounts WHERE id = $1`, [fromId]);
    if (rows[0].balance < amount) throw new InsufficientFundsError();

    await tx.query(`UPDATE accounts SET balance = balance - $2 WHERE id = $1`, [fromId, amount]);
    await tx.query(`UPDATE accounts SET balance = balance + $2 WHERE id = $1`, [toId, amount]);
  }); // Locks are released at commit.
}
```

Row lock options (Postgres and MySQL 8.0 both support all four; Postgres adds weaker variants, `FOR NO KEY UPDATE` and `FOR KEY SHARE`):

| Clause | Meaning |
|---|---|
| `FOR UPDATE` | Exclusive: no one else can lock, update or delete the row until commit |
| `FOR SHARE` | Shared: others can read and share-lock, but not modify |
| `NOWAIT` | Fail immediately instead of waiting if the row is locked |
| `SKIP LOCKED` | Skip rows that are locked and take the next ones: the basis of database-backed job queues |

`SKIP LOCKED` lets many workers pull jobs from one table without blocking each other:

```sql
UPDATE jobs SET status = 'running', worker = $1, started_at = now()
 WHERE id = (
   SELECT id FROM jobs WHERE status = 'queued'
    ORDER BY created_at
    LIMIT 1
    FOR UPDATE SKIP LOCKED)
RETURNING *;
```

Pessimistic locking is correct and simple to reason about, and under high contention it's efficient: transactions queue instead of doing work that gets thrown away. The costs are waiting (latency rises with the queue on a hot row), deadlocks, and the danger of holding locks too long.

**Other lock types:** databases also take table-level locks for schema changes (6.11), and offer **advisory locks** (`pg_advisory_xact_lock(key)`), application-defined locks on an arbitrary number, useful for "only one process runs this job for this tenant at a time" within one database. Locks across machines or services, without a shared database, are distributed locks (7.5).

### Optimistic concurrency control

Assume conflict is rare. Don't lock; instead, detect conflict at write time and retry.

Add a `version` column (or use an `updated_at` timestamp, or a hash of the row). Read the row and its version, do the work, then write only if the version hasn't changed:

```typescript
// A user's edit: the version is the one the client loaded. On a mismatch, report it; never retry.
async function renameProduct(id: string, newName: string, expectedVersion: number) {
  const result = await db.query(
    `UPDATE products SET name = $2, version = version + 1
      WHERE id = $1 AND version = $3`,
    [id, newName, expectedVersion],
  );
  if (result.rowCount === 0) throw new ConcurrentModificationError(id); // someone saved first
}

// A computed change: the new value is derived from the row, so re-read and retry is correct.
async function addTag(id: string, tag: string, maxAttempts = 3) {
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    const { rows: [p] } = await db.query(`SELECT tags, version FROM products WHERE id = $1`, [id]);
    if (!p) throw new NotFoundError(id);
    const tags = [...new Set([...p.tags, tag])];          // recomputed from the latest row
    const result = await db.query(
      `UPDATE products SET tags = $2, version = version + 1
        WHERE id = $1 AND version = $3`,
      [id, tags, p.version],
    );
    if (result.rowCount === 1) return;                     // nobody changed it in between
  }
  throw new ConcurrentModificationError(id);
}
```

A retry is only correct when it recomputes the new value from the re-read row. Re-sending the same value after a conflict, as an automatic retry of the rename would, simply overwrites the other writer: the lost update the version column was added to stop.

The same idea runs across HTTP: the API returns the version as an `ETag`, the client sends it back in `If-Match`, and the server returns `409 Conflict` or `412 Precondition Failed` if the record changed since the client loaded it (8.1). For human edits that's usually better than retrying automatically: show the user the newer version and let them merge.

No locks are held while the user or the application is thinking, nothing blocks, and nothing deadlocks. The cost appears under contention: when many transactions update the same row at once, only one succeeds per round, and the rest retry. With N concurrent writers, each round wastes N − 1 attempts, and the retries add load exactly when the row is busiest: a **retry storm**. Optimistic concurrency suits low-contention data, such as a user's own profile, or a document usually edited by one person.

### MVCC and how it interacts with locks

Most databases use multi-version concurrency control (6.5): writers create new row versions, and readers see a snapshot without taking locks. So plain `SELECT`s never block, and are never blocked by, writers. But two writers to the same row still conflict: the second waits for the first's row lock, and then, at Read Committed, applies its change to the newly committed version; at Repeatable Read or Serializable in Postgres, it's aborted with a serialization failure.

This is why `SELECT` followed by `UPDATE` in application code is unsafe: the `SELECT` took no lock, so nothing stopped another transaction from changing the row before the `UPDATE`. Locking reads (`FOR UPDATE`) or a condition in the `UPDATE` close that gap.

MVCC has its own operational cost: old row versions pile up until cleanup (VACUUM in Postgres, undo purge in InnoDB) removes them, and cleanup can't remove any version an open transaction might still see. A single transaction left open for hours causes table and index bloat across the whole database.

### Locking rows that don't exist yet

A common guard for "insert only if absent" (a username, a booking for a slot) is `SELECT ... FOR UPDATE` on the key, then `INSERT` if nothing came back. It doesn't do what it looks like:

- **Postgres** locks only rows the query returns. No row matched, so nothing is locked, and two transactions both see "absent" and both insert.
- **InnoDB at Repeatable Read** takes **next-key locks** (an index record plus the gap before it) for locking reads, `UPDATE` and `DELETE`, and a **gap lock** on an empty range it searched, so no one else can insert into that range. That blocks the phantom, but gap locks don't conflict with each other: two transactions both lock the same empty gap, both try to `INSERT`, each waits for the other's gap lock, and the database aborts one as a deadlock. At Read Committed, InnoDB drops gap locks for searches, and the phantom is back.

The reliable fix in both is to let a constraint decide: a unique index with `INSERT ... ON CONFLICT DO NOTHING` (Postgres) or `INSERT IGNORE` / `ON DUPLICATE KEY UPDATE` (MySQL), or just insert and handle the duplicate-key error. Where the rule isn't a uniqueness rule, lock a parent row that does exist (the room, the event) or use an exclusion constraint or Serializable (6.5).

### Deadlocks

A deadlock happens when transactions wait for each other in a cycle:

```mermaid
sequenceDiagram
  participant T1 as Transfer A→B
  participant A as Row A
  participant B as Row B
  participant T2 as Transfer B→A
  T1->>A: lock
  T2->>B: lock
  T1->>B: lock (waits for T2)
  T2->>A: lock (waits for T1)
  Note over T1,T2: Cycle: the database detects it and aborts one transaction
```

Databases detect cycles (Postgres checks after `deadlock_timeout`, 1 second by default; InnoDB checks immediately) and abort one transaction with a deadlock error, which the application should retry. Prevention is better than detection:

- **Lock in a consistent order:** sort the rows by ID and lock them in that order, as in the transfer example. With a global order, no cycle can form.
- **Lock everything up front** with one `SELECT ... FOR UPDATE` over all the rows needed, instead of acquiring locks one by one as the logic proceeds.
- **Keep transactions short**, so the windows for cycles are small.
- **Set a lock timeout** (`lock_timeout` in Postgres, `innodb_lock_wait_timeout` in MySQL) so a stuck wait fails fast instead of piling up connections.

### Holding locks across a network call

A transaction that locks rows and then calls a payment provider, sends an email or waits for another service keeps those rows locked for the call's full duration, including timeouts and retries: hundreds of milliseconds to tens of seconds. Every other request for those rows queues behind it, connections from the pool are held, and if the call hangs, everything behind it hangs.

The fix is to split the work so no lock is held during the call:

1. **Reserve** in a short transaction: mark the seat or stock `held` with an expiry time and a reservation ID. Commit.
2. **Call** the external service, with no transaction open, passing an idempotency key (7.6).
3. **Confirm** in a second short transaction: `UPDATE ... SET status = 'sold' WHERE id = ? AND status = 'held' AND hold_id = ?`.
4. A background job releases holds whose expiry has passed.

This is the pattern behind ticketing and checkout flows (11.15).

### Choosing by contention

```mermaid
graph TD
  S[Read, decide, write on shared data] --> C{Can the check be one statement on one row?}
  C -->|yes| AU[Atomic conditional update]
  C -->|no| K{How often do writers collide on the same rows?}
  K -->|rarely: user-owned or rarely shared| OPT[Optimistic: version column, retry or 409]
  K -->|often: shared, hot rows| PES[Pessimistic: SELECT FOR UPDATE, consistent lock order]
  K -->|constantly: one extremely hot row| HOT[Change the design: queue per key, shard the counter, batch, reserve in memory]
```

| Contention | Best fit | Why |
|---|---|---|
| Any, single row, simple condition | Atomic conditional update | No window, no retries, one round trip |
| Low | Optimistic | No locks held, no blocking; retries rare |
| Moderate to high | Pessimistic | Work queues instead of being thrown away and retried |
| Extreme, one row | Redesign | Any lock on one row serializes everything; split the row (sharded counters, 5.18), serialize through a queue per key, or batch updates (10.5) |

**Check yourself:** A flash sale puts 50,000 requests per second onto one product's stock row. Which of the three tools works, and what do you change when even that row becomes the bottleneck?

## Trade-offs

| Approach | Gains | Costs |
|---|---|---|
| Atomic conditional update | Simplest correct option; fastest; no retries | Only for single-row logic expressible as a condition |
| Pessimistic locking | Correct for multi-row decisions; efficient under contention | Waiting, deadlocks, lock-holding risks; throughput limited by lock hold time |
| Optimistic concurrency | No blocking, no deadlocks; works across HTTP requests and user think-time | Wasted work and retry storms under contention; conflicts surfaced to users |
| Serializable isolation (6.5) | No per-case reasoning | Aborts and retries for everything; overhead |
| Redesign for hot rows | Removes the single-row ceiling | More complex: sharding, queues, eventual totals |

Throughput on one contended row is bounded by how long each transaction holds it. At 5 ms per transaction, one row supports about 200 updates per second regardless of how big the database is. That number is what decides whether to redesign.

## Numbers to Know

- Single hot row: roughly 1 / (lock hold time) updates per second; 1 ms holds → about 1,000/s, 10 ms → about 100/s.
- Postgres `deadlock_timeout`: 1 s by default; InnoDB detects deadlocks immediately.
- `innodb_lock_wait_timeout`: 50 s by default, much longer than most request timeouts; set a lower value for OLTP.
- Optimistic retries: with N writers colliding on one row, only 1 succeeds per round, so expected attempts grow roughly with N.

## Gotchas

- **Read-modify-write in application code with no lock or condition.** `SELECT balance`, compute in code, `UPDATE balance = ?` loses updates under concurrency at the default isolation level. Fold it into an atomic update, lock the row with `FOR UPDATE`, or add a version check.
- **Optimistic locking under heavy contention, which turns into retry storms.** With many writers on the same row, most attempts fail and retry, adding load when the row is busiest. Switch to pessimistic locking or an atomic update for hot rows, or redesign the hot spot.
- **Holding a lock across a network call.** Every request for the locked rows queues behind a slow external service, and a hang becomes an outage. Reserve in one short transaction, call with no transaction open, confirm in another.
- **Locking rows in inconsistent orders** across code paths, which causes deadlocks under load. Sort and lock up front.
- **`SELECT ... FOR UPDATE` outside a transaction** (in autocommit mode), where the lock is released as soon as the statement ends and protects nothing.
- **Long-open transactions** that hold locks or block MVCC cleanup, often from an ORM session left open across a request.
- **`SELECT ... FOR UPDATE` to guard an insert.** In Postgres it locks nothing when no row matches; in InnoDB its gap locks make concurrent "insert if absent" requests deadlock. Use a unique constraint and `ON CONFLICT` or `ON DUPLICATE KEY`.
- **Assuming a database row lock works across services or databases.** It only protects rows in that database (7.5).

**Check yourself:** Find a "load entity, change a field, save" path in code you know. Which tool, if any, protects it from a concurrent save?

## Interview Questions

**Q (High): Two requests decrement the same inventory count at the same time. How do you make sure stock never goes negative?**

Answer: Make the check and the write one atomic statement: `UPDATE inventory SET qty = qty - 1 WHERE item_id = ? AND qty > 0`, and treat zero rows updated as sold out. The database locks the row, re-checks the condition against the latest committed value, and applies the change, so two requests can't both pass the check on the same unit. If the decision needs more logic, lock the row first with `SELECT ... FOR UPDATE` inside a transaction. Either way, also keep a `CHECK (qty >= 0)` constraint as a backstop.

The trap: read-modify-write in application code with no lock or condition, which passes every test and oversells under load.

**Q (High): When do you use optimistic concurrency and when pessimistic locking?**

Answer: By contention. Optimistic (version column, conditional write, retry or report conflict) suits data that's rarely written concurrently, such as a user's own settings or a document mostly edited by one person, and it's the natural fit across HTTP requests and user think-time, using ETags. Pessimistic locking suits shared rows that are often contended, such as seats in a popular event or a shared account balance: transactions wait their turn instead of failing and redoing work. For single-row changes expressible as a condition, an atomic conditional update beats both.

The trap: optimistic locking under heavy contention, which turns into retry storms: with N concurrent writers, N − 1 fail every round and come back.

**Q (High): A checkout flow locks the cart and inventory rows, calls the payment provider, then commits. What's wrong, and how would you fix it?**

Answer: The locks are held for the whole payment call, which can take seconds or hang until a timeout. Every other checkout touching those items waits, database connections are tied up, and a slow provider turns into a site-wide outage. Fix: reserve the stock in a short transaction (`status = 'held'`, a hold ID, an expiry), commit, call the payment provider with no transaction open and with an idempotency key, then confirm in another short conditional update (`WHERE status = 'held' AND hold_id = ?`). A sweeper releases expired holds.

The trap: holding a lock across a network call. Lock time should be measured in milliseconds of database work, never in external latency.

**Q (Medium): What causes deadlocks, and how do you prevent them?**

Answer: Two or more transactions each hold a lock another needs, in a cycle: one transfer locks A then waits for B, another locks B then waits for A. The database detects the cycle and aborts one transaction, which must be retried. Prevent them by acquiring locks in a consistent global order (sort rows by ID before locking), locking everything needed up front in one statement, keeping transactions short, and setting lock timeouts so waits don't pile up.

The trap: treating deadlock errors as rare bugs to log and ignore, instead of retrying them and fixing the lock order.

**Q (Medium): How does MVCC change what needs locking?**

Answer: With MVCC, reads see a snapshot and take no locks, so readers and writers don't block each other. Writers to the same row still conflict through row locks. The consequence is that a plain `SELECT` gives no protection: the row can change right after you read it. Any decision based on a read that you then write back needs a locking read (`FOR UPDATE`), a condition in the write, or a stricter isolation level.

The trap: assuming that because a value was read inside a transaction, it can't change before the transaction writes.

**Q (Medium): Sign-up checks that a username is free with `SELECT ... FOR UPDATE`, then inserts it. Under load you see duplicates in Postgres and deadlocks in MySQL. Why?**

Answer: The row being protected doesn't exist yet. In Postgres, `FOR UPDATE` locks only returned rows, so both transactions lock nothing, both see the name free and both insert (unless a unique index stops the second). In MySQL at Repeatable Read, the locking read takes a gap lock on the empty index range; both transactions get it, since gap locks are compatible, then each `INSERT` waits for the other's gap lock, and InnoDB aborts one as a deadlock. The fix is a unique index on the username, with `INSERT ... ON CONFLICT DO NOTHING` (or `INSERT IGNORE` in MySQL) and a check of whether a row was inserted, or simply catching the duplicate-key error.

The trap: "lock it first with `SELECT ... FOR UPDATE`". There's no row to lock, so the lock either protects nothing or turns the race into deadlocks.

**Q (Medium): How would you build a job queue on Postgres that many workers poll at once?**

Answer: A `jobs` table with a status and an index on `(status, created_at)`. Each worker claims one job with `UPDATE jobs SET status = 'running', worker = ? WHERE id = (SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *`. `SKIP LOCKED` makes each worker skip rows another worker has locked, so they don't block each other or claim the same job. Add a heartbeat or lease expiry so a job claimed by a crashed worker returns to the queue. It works well up to thousands of jobs per second; beyond that, or for fan-out, use a real message queue (5.11).

The trap: plain `FOR UPDATE` without `SKIP LOCKED`, where every worker blocks on the same first row.

**Q (Low): A single counter row gets 20,000 increments per second and requests are timing out. What do you do?**

Answer: Every increment takes the same row lock, so throughput is capped at about one over the lock hold time, a few hundred to a thousand per second. No locking technique fixes that, since the row itself is the bottleneck. Spread the writes: shard the counter into N rows and sum them on read (5.18), or buffer increments in memory or Redis and flush batched totals to the database periodically, accepting that the stored count lags slightly.

The trap: switching to optimistic locking, which makes it worse: almost every attempt conflicts and retries.

## Self-Assessment

- [ ] Write an atomic conditional update for a stock decrement and a state transition.
- [ ] Use `SELECT ... FOR UPDATE` correctly, including consistent lock ordering, `NOWAIT` and `SKIP LOCKED`.
- [ ] Implement optimistic concurrency with a version column, and map it to ETags and `If-Match` in an API.
- [ ] Explain how deadlocks form and four ways to prevent them.
- [ ] Choose between atomic updates, optimistic and pessimistic locking based on contention, and recognize when a hot row needs a redesign.
- [ ] Restructure a flow that holds a lock across a network call.

## Links

- **Builds on:** [6.5 Transactions and isolation levels](05-transactions-and-isolation-levels.md)
- **Deeper in:** [7.5 Distributed locks](../phase-07-distributed-systems/05-distributed-locks.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md), [5.18 Sharded counters](../phase-05-building-blocks/18-sharded-counters.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md)
- **Used in:** [11.15 Ticketmaster](../phase-11-design-problems/15-ticketmaster.md), [11.27 Online auction](../phase-11-design-problems/27-online-auction.md)
- **Next:** [6.7 Replication](07-replication.md)
