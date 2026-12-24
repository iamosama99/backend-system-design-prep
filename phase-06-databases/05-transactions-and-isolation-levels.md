# 6.5 Transactions and isolation levels

## Quick Reference

| | |
|---|---|
| ACID | Atomic (all or nothing), Consistent (the application's invariants hold), Isolated (concurrent transactions don't interfere, to a chosen degree), Durable (committed means it survives a crash) |
| Anomalies | Dirty read, non-repeatable read, phantom, lost update, write skew; weaker isolation levels allow more of them |
| Defaults | Postgres: Read Committed. MySQL InnoDB: Repeatable Read. Neither prevents write skew; Postgres Read Committed and MySQL Repeatable Read don't prevent lost updates in read-then-write code |
| Serializable | Results as if transactions ran one at a time. Implemented with locking (2PL), serializable snapshot isolation (SSI) or actual serial execution; costs throughput and needs retries |
| Biggest trap | Assuming the default isolation level protects a read-modify-write or a check-then-insert from concurrent transactions |

## What Is This?

A transaction groups several reads and writes into one unit: either all of its writes take effect or none do, and while it runs, other transactions see it to a degree set by the **isolation level**.

The isolation level is a promise about concurrency. The strongest, **serializable**, promises that the result is the same as if the transactions had run one after another, in some order. Weaker levels allow specific, named anomalies in exchange for less blocking and fewer aborted transactions. Most databases default to a weaker level, so most applications are running with anomalies allowed, whether their authors know it or not.

## Why Does It Exist?

Without transactions, an application has to handle every partial failure itself: money debited from one account but the credit to the other never written because the process crashed in between. And it has to handle every interleaving of concurrent requests: two people booking the last seat at the same instant, both checking it's free and both inserting a booking.

Transactions push both problems into the database. Atomicity handles crashes and errors mid-way. Isolation handles concurrency. The application can then be written as if each request ran alone, to the extent the isolation level actually delivers that.

Full isolation is expensive, because it means coordinating every concurrent transaction that touches related data. So databases offer a range of levels and leave the choice to you.

**Check yourself:** Two requests each read a counter (value 10), add one, and write it back. With no isolation, what's the final value, and what should it be?

## How It Works

### What ACID means precisely

- **Atomicity:** if a transaction fails part-way (an error, a constraint violation, a crash, an explicit rollback), all its writes are undone. It's about **abortability**, not about concurrency. A retry after a failed transaction starts from a clean state.
- **Consistency:** the data satisfies the application's invariants (balances never negative, every booking refers to a real room) before and after each transaction. The database helps through constraints (not null, unique, foreign keys, check constraints), but mostly this is the application's job: the database can't know your business rules. This C has nothing to do with the C in CAP, which means linearizability, a property of replicated reads and writes (2.8, 3.5).
- **Isolation:** concurrent transactions don't see each other's in-progress work, to the degree the isolation level specifies. The ideal is serializability.
- **Durability:** once committed, the data survives a crash: the commit is in a flushed write-ahead log (6.4), and in replicated systems, on more than one machine (6.7).

### The anomalies

Each anomaly is a specific way concurrent transactions can produce a result no serial order would.

**Dirty write:** a transaction overwrites another's uncommitted write. Every practical isolation level prevents it.

**Dirty read:** a transaction sees another's uncommitted write, which may be rolled back. Example: a report reads a transfer's debit before its credit is written, and the totals don't add up.

**Non-repeatable read (read skew):** a transaction reads the same row twice and gets different values, because another transaction committed a change in between. Or it reads two related rows at different moments and sees an inconsistent combination: account A before a transfer and account B after it, so money appears to be missing.

**Phantom:** a transaction runs a query for rows matching a condition, another transaction inserts or deletes a matching row and commits, and the same query now returns a different set.

**Lost update:** two transactions both read a value, compute a new one from it, and write it back; the second write overwrites the first, and one update is silently lost.

```mermaid
sequenceDiagram
  participant T1 as Transaction 1
  participant DB as stock row (qty = 5)
  participant T2 as Transaction 2
  T1->>DB: SELECT qty → 5
  T2->>DB: SELECT qty → 5
  T1->>DB: UPDATE qty = 4 (5 − 1)
  T1->>DB: COMMIT
  T2->>DB: UPDATE qty = 4 (5 − 1)
  T2->>DB: COMMIT
  Note over DB: Two items sold, qty = 4. One update lost.
```

**Write skew:** two transactions read the same data, each makes a decision based on it, and each writes to **different** rows. Neither overwrites the other, so no row-level check catches it, but together they break an invariant that held for each alone.

- On-call doctors: the rule is at least one doctor on call. Alice and Bob are both on call; each checks "are at least two on call?", sees yes, and takes themselves off. Both commit. Nobody is on call.
- Meeting rooms: two transactions each check that 2–3 pm is free in room 4, each inserts a booking. Both commit; the room is double-booked. Here the conflict is over rows that didn't exist when they checked, which is a phantom causing write skew.

Write skew is the anomaly that matters most in interview designs, because "check availability, then reserve" is the core of booking, ticketing and inventory problems.

### The isolation levels

The SQL standard defines four levels by which anomalies they forbid. Real databases implement them differently, so the table shows what actually happens in Postgres and MySQL (InnoDB) as well.

| Level | Dirty read | Non-repeatable read | Phantom | Lost update | Write skew |
|---|---|---|---|---|---|
| Read Uncommitted | Possible (Postgres treats it as Read Committed) | Possible | Possible | Possible | Possible |
| Read Committed | Prevented | Possible | Possible | Possible | Possible |
| Repeatable Read, Postgres (snapshot isolation) | Prevented | Prevented | Prevented for reads | Prevented: a concurrent update to the same row aborts with a serialization error | Possible |
| Repeatable Read, MySQL InnoDB | Prevented | Prevented for plain reads | Prevented for plain reads; locking reads use gap locks | Possible: `UPDATE` acts on the latest committed row, not the snapshot | Possible |
| Serializable | Prevented | Prevented | Prevented | Prevented | Prevented |

**Defaults:** Postgres, Oracle and SQL Server default to Read Committed; MySQL InnoDB defaults to Repeatable Read. Oracle's "serializable" is actually snapshot isolation and allows write skew.

The practical message: at the default level in either database, a read-modify-write done in application code can lose updates, and a check-then-write can suffer write skew.

### How databases implement isolation

**Multi-version concurrency control (MVCC).** Each write creates a new version of the row, tagged with the ID of the transaction that wrote it; old versions are kept until no transaction can need them. A reader gets a **snapshot**: it sees only versions committed before its snapshot was taken. Readers never block writers and writers never block readers.

- **Read Committed** takes a new snapshot for each statement, so each statement sees everything committed before it started.
- **Snapshot isolation** (Postgres's Repeatable Read) takes one snapshot for the whole transaction, so every read in it sees the same consistent state. To prevent lost updates, if two transactions update the same row, the second updater waits for the first's row lock; if the first commits, the second's `UPDATE` fails with a serialization error (first-updater-wins).
- The cost: old versions accumulate. Postgres cleans them up with VACUUM; InnoDB keeps them in undo logs. A long-running transaction holds back cleanup for the whole database, causing bloat (6.6).

**Two-phase locking (2PL).** The classic way to get serializability: a transaction takes a shared lock on everything it reads and an exclusive lock on everything it writes, and holds them all until it commits. Writers wait for readers and readers wait for writers. To stop phantoms, it also locks ranges of the index (predicate or next-key locks), so no one can insert a row matching a condition another transaction has read. It's correct but blocks heavily and causes deadlocks (6.6). MySQL's Serializable level and SQL Server's (without snapshot options) work this way.

**Serializable snapshot isolation (SSI).** Postgres's Serializable level. Transactions run on snapshots as in snapshot isolation, with no extra blocking, but the database tracks which transactions read data that others then wrote. When it detects a pattern of dependencies that could only arise from a non-serializable interleaving, it aborts one of the transactions with a serialization failure (SQLSTATE `40001`). It's optimistic: it costs little when transactions don't conflict, and the application must retry the aborted ones. It tracks reads with predicate locks on the index ranges a query used, falling back to whole pages or tables when no index fits, so it can abort transactions that didn't truly conflict; indexes on the columns the transactions filter by keep those false aborts down.

**Actual serial execution.** Run transactions one at a time on a single thread, which is trivially serializable. It works when transactions are short, all data is in memory, and the throughput of one core is enough, or the data is partitioned so each partition has its own thread. Redis (each command or Lua script runs alone) and VoltDB do this.

### Retrying serializable transactions

Under Serializable (and Postgres's Repeatable Read), the database may abort a transaction it can't fit into a serial order. That's not an error in your code; the whole transaction must be retried:

```typescript
async function withSerializableRetry<T>(work: (tx: Tx) => Promise<T>, maxAttempts = 5): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    try {
      return await db.transaction({ isolationLevel: "serializable" }, work);
    } catch (err: any) {
      const retryable = err.code === "40001" || err.code === "40P01"; // serialization failure, deadlock
      if (!retryable || attempt >= maxAttempts) throw err;
      await sleep(Math.random() * 20 * 2 ** attempt); // jittered backoff
    }
  }
}

// Book a room only if the slot is free: the read and the insert must be serializable,
// otherwise two concurrent bookings both see "free" (write skew via a phantom).
await withSerializableRetry(async (tx) => {
  const { rows } = await tx.query(
    `SELECT 1 FROM bookings WHERE room_id = $1 AND during && tstzrange($2, $3)`,
    [roomId, start, end],
  );
  if (rows.length > 0) throw new SlotTakenError();
  await tx.query(
    `INSERT INTO bookings (room_id, during, user_id) VALUES ($1, tstzrange($2, $3), $4)`,
    [roomId, start, end, userId],
  );
});
```

The whole transaction, including its reads, runs again, because the decision depended on what it read. Anything outside the database done inside the function (sending an email, charging a card) must not happen before commit, or it happens once per attempt.

### Alternatives to raising the isolation level

Serializable isn't the only fix, and often not the cheapest. For specific anomalies:

| Problem | Targeted fix at Read Committed |
|---|---|
| Lost update on a counter or balance | Atomic update: `UPDATE accounts SET balance = balance - 30 WHERE id = 1 AND balance >= 30` |
| Lost update on a whole record edited by users | Optimistic concurrency with a version column (6.6) |
| Write skew on existing rows | Lock the rows read: `SELECT ... FOR UPDATE` (6.6) |
| Write skew via phantom (double booking) | A constraint: unique index on `(seat_id, event_id)`, or a Postgres exclusion constraint on overlapping time ranges |
| No row exists to lock | Materialize the conflict: pre-create a row per slot or seat and lock or conditionally update it |

```sql
-- btree_gist lets a GiST index handle plain equality (room_id WITH =).
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- The database itself rejects overlapping bookings for the same room, at any isolation level.
ALTER TABLE bookings ADD CONSTRAINT no_overlap
  EXCLUDE USING gist (room_id WITH =, during WITH &&);
```

### Choosing a level

1. Keep the default (usually Read Committed) for most transactions.
2. Find each place where a transaction reads something, decides, and then writes: a read-modify-write or a check-then-act.
3. For each, use the narrowest fix that's correct: an atomic update, a constraint, a row lock, a version check.
4. Where the invariant spans many rows and none of those fits, run that transaction at Serializable with a retry loop.
5. Keep transactions short at every level: no network calls or user think-time inside them.

Transactions within one database are the easy case. Across shards, services or different databases, there's no single transaction manager, and you need distributed transactions or sagas (7.7).

**Check yourself:** A seat-booking service runs at Read Committed: it checks `SELECT count(*) FROM bookings WHERE seat_id = ?` is zero, then inserts. Which anomaly can double-book the seat, and what's the simplest fix?

## Trade-offs

| Level | Gains | Costs |
|---|---|---|
| Read Committed | Little blocking, almost no aborts, each statement sees fresh data | Read skew within a transaction; lost updates and write skew unless handled per case |
| Snapshot isolation / Repeatable Read | A consistent view for the whole transaction; lost updates detected in Postgres | Write skew still possible; long snapshots hold back cleanup; aborts that need retries (Postgres) |
| Serializable (SSI) | Every anomaly prevented, no reasoning case by case | Aborts under contention, so retries; some extra overhead to track dependencies |
| Serializable (2PL) | Every anomaly prevented, no aborts from conflicts | Heavy blocking, readers wait for writers, deadlocks, lower throughput |

A common, sound approach: default level everywhere, targeted fixes where a race is possible, and Serializable for the few complex invariants. Serializable everywhere is simpler to reason about but puts every transaction on the retry path, and under contention the abort rate rises quickly.

## Numbers to Know

- Defaults: Postgres, Oracle, SQL Server → Read Committed; MySQL InnoDB → Repeatable Read.
- Error codes to retry: `40001` (serialization failure), `40P01` (deadlock detected, Postgres).
- Keep OLTP transactions to milliseconds; a transaction open for minutes holds locks or snapshots that block cleanup and other writers.
- Postgres row versions: every update writes a new tuple, so a table updated heavily can be several times its live size until VACUUM catches up.

## Gotchas

- **Assuming the default level prevents lost updates or write skew.** Postgres Read Committed allows both; MySQL Repeatable Read allows both too, because its `UPDATE` sees the latest committed row rather than the snapshot. Any "read, decide in code, write" path needs an atomic update, a lock, a version check, a constraint or Serializable.
- **Serializable everywhere regardless of cost.** Under contention, SSI aborts and 2PL blocks; throughput drops and every transaction needs retry handling, including side effects that mustn't repeat. Use it where invariants need it.
- **Confusing ACID's C with CAP's C.** ACID consistency is about application invariants holding after a transaction. CAP consistency is linearizability of replicated reads and writes. A database can be ACID on its primary and still serve stale reads from a replica.
- **Side effects inside a retried transaction**: an email sent or a payment charged before the commit happens again on every retry.
- **Long transactions**: holding a transaction open across a user's think-time or a slow API call blocks others and bloats MVCC storage.
- **Expecting transactions to span services or databases**: a local transaction covers one database only (7.7).

**Check yourself:** Explain the on-call doctors example to someone, and say why snapshot isolation doesn't prevent it.

## Interview Questions

**Q (High): What does ACID mean, precisely?**

Answer: Atomicity: a transaction's writes all take effect or, if it fails at any point, none do, so it can be safely retried. Consistency: the application's invariants hold after each transaction; the database helps with constraints, but defining and preserving the invariants is mostly the application's job. Isolation: concurrent transactions don't see each other's partial work, to a degree set by the isolation level, ideally as if they ran one at a time. Durability: once committed, the data survives a crash, because the commit record was flushed to the log and, in replicated systems, copied to other machines.

The trap: confusing ACID's C with CAP's C. ACID consistency means invariants hold; CAP consistency means linearizable reads and writes across replicas.

**Q (High): Checkout code reads the stock, checks it's above zero, and writes stock − 1, inside a transaction at the default level, and it oversells. A colleague says "raise the isolation level to Repeatable Read". Does that fix it in Postgres? In MySQL?**

Answer: First, why it oversells: at Read Committed (Postgres's default), both transactions read 1, both pass the check, and both write 0, a lost update. In Postgres, Repeatable Read does fix it, with a cost: it's snapshot isolation, so when the second transaction updates the row the first changed, it fails with a serialization error (`40001`), and the code must retry the whole transaction. In MySQL, the default already is Repeatable Read and it doesn't fix it: plain reads use the snapshot, but `UPDATE` acts on the latest committed row, so the second write silently overwrites the first. Either way, the cheaper fixes don't depend on the level: an atomic conditional update, or `SELECT ... FOR UPDATE` before deciding (6.6).

The trap: assuming the default level prevents lost updates, or that "Repeatable Read" means the same thing in every database. Being inside a transaction doesn't stop two transactions reading the same old value.

**Q (High): What is write skew, and how do you prevent it?**

Answer: Two transactions read overlapping data, each makes a decision from it, and each writes to different rows, so together they break an invariant each preserved alone. Examples: two doctors each going off call after seeing that two are on call, leaving none; two bookings each checking a room is free for the same slot and each inserting a booking. Snapshot isolation doesn't catch it, because the transactions don't write the same rows. Prevent it with Serializable isolation (SSI aborts one), by locking the rows the decision depends on (`SELECT ... FOR UPDATE`), by a constraint that encodes the invariant (a unique index, or an exclusion constraint on overlapping ranges), or, when the conflict is over rows that don't exist yet, by creating a row per slot to lock.

The trap: assuming the default level prevents write skew. Neither Read Committed nor Repeatable Read does, in Postgres or MySQL.

**Q (High): Why not just run everything at Serializable?**

Answer: It's correct, but it costs throughput and complexity. With SSI (Postgres), transactions that conflict are aborted and must be retried, and the abort rate climbs with contention, so hot rows turn into retry storms. With two-phase locking (MySQL Serializable), readers and writers block each other and deadlocks increase. Every transaction must be safely retryable, including any side effects. Most transactions don't have a race that needs it, so a better approach is targeted fixes (atomic updates, row locks, constraints) and Serializable only for the transactions with complex multi-row invariants.

The trap: serializable everywhere regardless of cost, without a retry loop, and with side effects inside the transaction that repeat on every retry.

**Q (Medium): A reconciliation job sums all account balances in several queries inside one transaction, while transfers keep running. The total is occasionally off by the amount of a transfer, though no money is ever lost. Why?**

Answer: Read skew. At Read Committed (Postgres's default) each statement takes a fresh snapshot, so the job can read account A before a transfer commits and account B after it, and the money appears to vanish or double. No row is wrong; the job saw two different moments. Fix: run the job in one snapshot: Repeatable Read in Postgres (MySQL's default Repeatable Read already gives plain reads one snapshot), ideally on a replica so the long snapshot doesn't hold back cleanup on the primary. Backups and exports need the same: one snapshot for everything they read.

The trap: "it's all inside one transaction, so it sees one consistent state". At Read Committed, a transaction gives atomic writes, not a stable view for its reads.

**Q (Medium): How does MVCC work, and what does it cost?**

Answer: Each write creates a new row version tagged with the writing transaction's ID, and old versions are kept. Each transaction (or statement, at Read Committed) gets a snapshot and sees only versions committed before it, so readers don't block writers and vice versa. The costs: storage for old versions and the work to clean them up (VACUUM in Postgres, undo log purge in InnoDB), and a long-running transaction keeps every version it might need alive, which can bloat tables and slow the whole database.

The trap: thinking MVCC prevents all anomalies. It gives consistent snapshots, but by itself still allows write skew.

**Q (Medium): How would you prevent double-booking a hotel room for overlapping dates?**

Answer: The check ("no booking overlaps these dates") and the insert must not interleave with another booking's. Options: an exclusion constraint in Postgres (`EXCLUDE USING gist (room_id WITH =, during WITH &&)`, which needs the `btree_gist` extension for the equality part), so the database rejects the second overlapping insert at any isolation level; or model inventory as one row per room per night and do a conditional update on each night's row (`... SET booked = true WHERE booked = false`), which turns the phantom into a row conflict; or run the check-and-insert at Serializable with retries. The constraint or per-night rows are usually the simplest and fastest.

The trap: a check-then-insert at Read Committed, which double-books under concurrency because there's no existing row for the two transactions to conflict on.

**Q (Low): What is a dirty read, and does any common database allow it?**

Answer: Reading another transaction's uncommitted write, which may later be rolled back, so the reader acts on data that never existed. Only Read Uncommitted allows it. Postgres doesn't implement it at all (requesting it gives Read Committed); MySQL and SQL Server do allow it at that level, and it's occasionally used for approximate monitoring queries. Application logic should never rely on it.

The trap: listing dirty reads as the main concurrency risk. At the levels people actually use, lost updates and write skew are the real dangers.

## Self-Assessment

- [ ] Define each ACID property precisely, and explain why ACID's C differs from CAP's C.
- [ ] Describe dirty read, non-repeatable read, phantom, lost update and write skew, each with an example.
- [ ] State which anomalies each isolation level allows, including Postgres's and MySQL's actual behavior and defaults.
- [ ] Explain how MVCC, two-phase locking and SSI implement isolation, and what each costs.
- [ ] Choose a targeted fix (atomic update, lock, version check, constraint, Serializable) for a given race.
- [ ] Write a retry loop for serialization failures and keep side effects out of it.

## Links

- **Builds on:** [2.8 Consistency models](../phase-02-fundamentals/08-consistency-models.md)
- **Deeper in:** [6.6 Locking and concurrency control](06-locking-and-concurrency-control.md), [7.7 Distributed transactions](../phase-07-distributed-systems/07-distributed-transactions.md), [3.5 CAP and PACELC](../phase-03-non-functional/05-cap-and-pacelc.md)
- **Used in:** [11.10 Dropbox](../phase-11-design-problems/10-dropbox.md), [11.16 Hotel booking](../phase-11-design-problems/16-hotel-booking.md), [11.24 Payment system](../phase-11-design-problems/24-payment-system.md)
- **Next:** [6.6 Locking and concurrency control](06-locking-and-concurrency-control.md)
