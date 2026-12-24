# 6.11 Zero-downtime migrations

## Quick Reference

| | |
|---|---|
| Expand and contract | Add the new shape alongside the old, move code and data over in separate deploys, remove the old shape last. Every step works with both the old and new code |
| Schema changes on big tables | Use online methods: `CREATE INDEX CONCURRENTLY`, `NOT VALID` constraints, instant or in-place DDL, gh-ost or pt-online-schema-change, and a lock timeout on every DDL |
| Backfills | Small batches by primary key, throttled on replication lag, resumable, idempotent; never one giant `UPDATE` |
| Moving databases | Snapshot plus CDC to sync, shadow reads to compare, gradual cutover, reverse replication so you can go back |
| Biggest trap | Shipping a schema change and the code that depends on it in one step |

## What Is This?

A migration changes how data is stored while the system keeps serving traffic: adding a column, renaming one, splitting a table, adding an index, changing a type, or moving data to a different database entirely. "Zero-downtime" means users never see an error or a maintenance page while it happens.

The difficulty comes from two facts. First, schema changes on large tables can lock them or rewrite them, which blocks reads and writes for as long as that takes. Second, during any deployment, old and new versions of the code run at the same time, so for a while the database has to work with both.

## Why Does It Exist?

Small systems can stop for a few minutes, run a migration and start again. Systems with global users and availability targets (3.2) can't: a 99.95% monthly target allows about 22 minutes of downtime a month, and a single `ALTER TABLE` that rewrites a 500 GB table can take hours. Meanwhile, deployments are rolling or blue-green (9.6), so there's no instant when every server switches to new code at once.

The techniques here turn one risky, blocking change into a sequence of small, safe, reversible steps.

**Check yourself:** A rolling deploy takes 15 minutes. The new code reads a column that the same release's migration renames. What do the servers still running the old code do during those 15 minutes?

## How It Works

### Why schema changes lock

In Postgres, most `ALTER TABLE` forms need an `ACCESS EXCLUSIVE` lock, which conflicts with everything, including plain `SELECT`s. Two things make that dangerous:

- **Rewrites.** Some changes rewrite every row while holding the lock: changing a column's type (in most cases), or adding a column with a volatile default. On a large table that's minutes to hours of blocked traffic.
- **The lock queue.** Even an instant, metadata-only change (adding a nullable column, or one with a constant default in Postgres 11+) must first acquire the lock. If a long-running query holds a weaker lock on the table, the `ALTER` waits for it, and **every query that arrives after the `ALTER` queues behind it**. A two-second metadata change can cause a multi-minute outage because one analytics query was running.

MySQL's InnoDB offers `ALGORITHM=INSTANT` and `ALGORITHM=INPLACE, LOCK=NONE` for many changes, but not all, and still needs a brief metadata lock at the start and end.

Safe practices:

| Change | Unsafe way | Safe way (Postgres) |
|---|---|---|
| Add an index | `CREATE INDEX` (blocks writes for the whole build) | `CREATE INDEX CONCURRENTLY` (slower, doesn't block; can't run inside a transaction block, which many migration tools open by default; check it finished valid) |
| Add `NOT NULL` | `ALTER COLUMN SET NOT NULL` (scans the table under lock) | Add `CHECK (col IS NOT NULL) NOT VALID`, then `VALIDATE CONSTRAINT` (weaker lock), then `SET NOT NULL` uses it (Postgres 12+), then drop the now-redundant check |
| Add a foreign key | `ADD FOREIGN KEY` (validates under a blocking lock) | `ADD ... NOT VALID`, then `VALIDATE CONSTRAINT` |
| Change a column type | `ALTER COLUMN TYPE` (rewrites the table) | Expand and contract: new column, dual write, backfill, switch, drop |
| Rename a column | `RENAME COLUMN` (instant, but breaks running code) | Expand and contract |
| Any DDL | No timeout | `SET lock_timeout = '2s'`, and retry if it can't get the lock |

**Online schema change tools** for MySQL, gh-ost (from GitHub) and pt-online-schema-change (Percona), handle changes the database can't do online: they create an empty copy of the table with the new schema, copy rows across in small chunks, apply ongoing changes to the copy (pt-osc via triggers, gh-ost by reading the binlog, 6.7), and finally swap the tables with an atomic rename. They throttle on replication lag and load, and can be paused. Postgres has fewer equivalents (pg_repack for rewrites, pgroll for expand and contract), so the manual patterns above are the norm.

### Expand and contract

Also called parallel change. Every change that isn't purely additive is split into steps, each deployed and verified separately, and each compatible with the code running before and after it.

Renaming `users.name` to `users.full_name`:

```mermaid
graph LR
  E["Step 1 expand: add full_name column"] --> W["Step 2 deploy: write both columns"]
  W --> B["Step 3: backfill full_name for old rows"]
  B --> R["Step 4 deploy: read full_name"]
  R --> S["Step 5 deploy: stop writing name"]
  S --> C["Step 6 contract: drop name"]
```

1. **Expand:** add `full_name` as a nullable column. Additive, instant, and invisible to the running code.
2. **Dual write:** deploy code that writes both `name` and `full_name` on every insert and update, still reading `name`. Old servers (writing only `name`) and new servers coexist safely.
3. **Backfill:** once every server runs the step-2 code, copy `name` into `full_name` for every row where they differ, in batches.
4. **Switch reads:** deploy code that reads `full_name`. Verify (compare values, watch errors).
5. **Stop writing the old column:** deploy code that writes only `full_name`.
6. **Contract:** after a safe interval, and once nothing reads `name` (check query logs, other services, reports, ETL jobs), drop it.

Until step 6, every step can be rolled back by redeploying the previous code, because both columns still exist and hold correct data. Step 6 is the point of no return, so it waits.

The same pattern covers changing a type (add a column of the new type), splitting a table (create the new table, dual write, backfill, switch reads), and changing an API or event schema (2.6).

### Batched backfills

A backfill fills or transforms existing rows. One statement (`UPDATE users SET full_name = name`) on 200 million rows is a single huge transaction: it holds row locks on everything it touches, generates a burst of WAL that replicas fall behind on, creates 200 million dead row versions (6.6), and if it fails at 90%, rolls back everything.

Instead, walk the table in primary-key order in small batches, each its own short transaction:

```typescript
async function backfillFullName(batchSize = 5_000) {
  let lastId = await checkpoints.get("backfill_full_name") ?? 0;   // resumable after a crash or pause

  while (true) {
    // Find the next key range: an index range scan on the primary key.
    const { rows: ids } = await db.query(
      `SELECT id FROM users WHERE id > $1 ORDER BY id LIMIT $2`, [lastId, batchSize]);
    if (ids.length === 0) break;                                 // walked past the last row
    const upper = ids.at(-1)!.id;

    // One short transaction per batch.
    await db.query(
      `UPDATE users SET full_name = name
        WHERE id > $1 AND id <= $2
          AND full_name IS DISTINCT FROM name`,                 // idempotent: safe to rerun
      [lastId, upper],
    );
    lastId = upper;
    await checkpoints.set("backfill_full_name", lastId);

    // Back off when replicas fall behind or the primary is busy.
    while ((await maxReplicaLagSeconds()) > 2) await sleep(1_000);
    await sleep(50);
  }
}
```

The properties that matter: **small batches** (short transactions, short locks), **keyed by primary key** (each batch is an index range scan, not a scan from the start), **idempotent** (rerunning a batch does no harm), **resumable** (a checkpoint survives restarts), and **throttled** (on replication lag and primary load, with a way to pause). Start it only after the step-2 deploy has finished everywhere, so every new write already sets both columns. The predicate is `IS DISTINCT FROM name`, not `full_name IS NULL`: during the rolling deploy, a new server may set `full_name` and an old server then change only `name`, leaving a stale, non-null `full_name` that an `IS NULL` check would skip.

### Moving to a new database

Bigger migrations move data to a different system: MySQL to Postgres, a monolith's database to a service's own database, an unsharded database to a sharded one, self-hosted to a managed service. The same principles apply at a larger scale: keep the old system as the source of truth until the new one is proven, move traffic gradually, and keep a way back.

**1. Keep the new store in sync.** Two approaches:

- **Change data capture (preferred):** take a consistent snapshot of the old database, load it into the new one, then stream every subsequent change from the old database's log (8.9) and apply it. The old database stays the single source of truth; changes arrive in commit order; the application isn't changed. The new store lags by seconds.
- **Dual writes from the application:** write every change to both stores. Simpler to start, but the two writes aren't atomic: if one succeeds and the other fails, or two concurrent requests' writes arrive at the stores in different orders, the stores drift silently. Dual writes need a reconciliation job that compares and repairs, and they're a poor choice when correctness matters.

**2. Shadow reads.** Send reads to both stores, return the old store's result to the user, and compare the two in the background, logging and counting mismatches. This finds data bugs, type and collation differences, and query translation errors with no user impact, and measures the new store's latency under real load. Some mismatches are only CDC lag on a just-written row, so re-check a mismatch after a short delay before counting it.

```typescript
async function getOrder(id: string) {
  const primary = await oldStore.getOrder(id);
  if (flags.shadowReadOrders) {
    void newStore.getOrder(id)                          // don't block the user on the shadow read
      .then((shadow) => {
        if (!deepEqual(normalize(primary), normalize(shadow))) {
          metrics.increment("orders.shadow_mismatch");
          log.warn({ id, primary, shadow }, "shadow read mismatch");
        }
      })
      .catch((err) => metrics.increment("orders.shadow_error"));
  }
  return primary;
}
```

**3. Cut over gradually.** Once mismatches are near zero (and each remaining one is understood), move reads to the new store behind a flag, by percentage or by tenant, watching errors and latency. Moving writes is the delicate step: the source of truth changes. The usual approach is a short write pause for the affected data (seconds), waiting for CDC to fully catch up, flipping the write path, and resuming. With per-tenant routing, each tenant's pause is tiny and the rest of the system is unaffected.

**4. Reverse replication.** Immediately after writes move, start replicating from the new store back to the old one. Now the old store stays current, and rolling back is another flag flip, not a data recovery exercise. Without it, any write made after cutover exists only in the new store, and rollback means losing it or reconciling by hand.

**5. Decommission** after a soak period long enough to see month-end jobs, peak traffic and the rarely used features, and after confirming nothing still reads the old store.

```mermaid
graph TD
  A[Old DB is source of truth] --> B[Snapshot + CDC into new DB]
  B --> C[Shadow reads: compare, fix mismatches]
  C --> D[Move reads gradually behind a flag]
  D --> E[Brief write pause, CDC catches up, flip writes]
  E --> F[Reverse replication new → old: rollback stays possible]
  F --> G[Soak, then decommission old DB]
  E -.rollback: flip flag back.-> A
```

### Rollback plans

Every migration plan should answer, before it starts: at each step, how do we go back, and what would make us?

- **Make every step reversible** until the final contract or decommission; keep those last and separate.
- **Put switches behind flags**, so moving reads, moving writes or turning on dual writes is a config change, not a deploy.
- **Define the triggers in advance:** error rate, latency, shadow mismatch rate, replication lag thresholds that mean "stop and roll back", so nobody debates it at 2 a.m.
- **Keep data flowing both ways** after a cutover (reverse replication), so rollback doesn't lose writes.
- **Have backups and point-in-time recovery tested** for the case where a migration corrupts data, and rehearse the migration on a production-sized copy first, to learn how long each step takes and what it locks.

**Check yourself:** You're splitting `addresses` out of the `users` table into its own table. Write the expand and contract steps, and say which one can't be undone.

## Trade-offs

- **Expand and contract vs a single migration:** several deploys and days of elapsed time instead of one change, in exchange for no downtime and a rollback at every step. For small tables in low-traffic systems, a single quick migration in a maintenance window may be a fine choice.
- **CDC vs dual writes:** CDC keeps one source of truth and correct ordering, but adds infrastructure and lag. Dual writes are quick to build but drift on partial failures and need reconciliation.
- **Online schema change tools vs native online DDL:** tools work for any change and throttle carefully, but copy the whole table (double the disk space temporarily, hours of runtime); native instant or in-place DDL is far faster when the change supports it.
- **Fast backfill vs gentle backfill:** large batches finish sooner but cause replication lag and lock contention; small throttled batches take longer and stay invisible to users.
- **Short write pause vs fully online cutover:** a few seconds of paused writes for a subset of data is simple and safe; truly pause-free write cutovers need conflict-free dual-write logic that's much harder to get right.

## Numbers to Know

- A 99.95% monthly availability target allows about 22 minutes of downtime per month; one table rewrite can exceed it.
- Copy-based online schema change: needs roughly the table's size in free disk, and runs at tens of thousands of rows per second when throttled, so hours for hundreds of millions of rows.
- Backfill batches: commonly 1,000–10,000 rows per transaction, throttled to keep replica lag under a few seconds.
- DDL `lock_timeout`: a few seconds, with retries, so a blocked `ALTER` gives up instead of queuing every query behind it.

## Gotchas

- **A migration that locks a large table.** Table rewrites, non-concurrent index builds and validating constraints under a blocking lock stop traffic for minutes or hours, and even instant DDL can queue every query behind a long-running one. Use concurrent and `NOT VALID` variants, online schema change tools, and a `lock_timeout` on every DDL statement.
- **Shipping a schema change and the code that depends on it in one step.** During a rolling deploy, old code runs against the new schema (or new code against the old one) and fails. Make every schema change compatible with the code before and after it, and deploy schema and code changes as separate steps: expand, migrate code, then contract.
- **A cutover with no way back.** Once writes move to the new store, writes made there don't exist in the old one, so rolling back loses them. Set up reverse replication before or at cutover, keep the switch behind a flag, and define rollback triggers in advance.
- **One giant `UPDATE` as a backfill**, which locks rows, lags replicas, bloats the table and rolls back entirely on failure.
- **Dual writes without reconciliation**, which drift silently on partial failures.
- **Dropping a column that something else still reads**: another service, a report, an ETL job (6.10). Check before contracting.
- **`CREATE INDEX CONCURRENTLY` that failed**, leaving an invalid index that is maintained on writes but never used; check and rebuild.

**Check yourself:** For the last schema change you shipped, could the previous version of the code run against the new schema? Could the new code run against the old one?

## Interview Questions

**Q (Medium): How would you rename a heavily used column without downtime?**

Answer: Expand and contract. Add the new column; deploy code that writes both columns but still reads the old one; backfill the new column for existing rows in small, throttled batches; deploy code that reads the new column, and verify; deploy code that stops writing the old column; finally, once nothing reads the old column, drop it. Each step is a separate deploy, compatible with the code before and after it, and every step except the final drop can be rolled back by redeploying the previous version.

The trap: shipping a schema change and the code that depends on it in one step. During the rolling deploy, servers still running old code break the moment the old column name disappears.

**Q (Medium): You need to add an index and a `NOT NULL` constraint to a 400 million-row Postgres table. How do you avoid blocking traffic?**

Answer: Build the index with `CREATE INDEX CONCURRENTLY`, which doesn't block writes (and check afterward that it's valid). For `NOT NULL`, add a `CHECK (col IS NOT NULL) NOT VALID` constraint, which is instant, then `VALIDATE CONSTRAINT`, which scans the table under a lock that allows reads and writes, then `SET NOT NULL`, which uses the validated constraint instead of rescanning. Run every DDL statement with a short `lock_timeout` and retry, so it never sits in the lock queue blocking other queries behind a long-running one.

The trap: a migration that locks a large table, or forgetting that even an instant `ALTER` can queue all traffic behind it while it waits for the lock.

**Q (Medium): How would you migrate a live service from one database to another?**

Answer: Keep the old database as the source of truth while building confidence in the new one. Load a consistent snapshot into the new database and keep it in sync with change data capture from the old database's log. Turn on shadow reads: read from both, serve the old result, compare, and fix every class of mismatch. Then move reads gradually behind a flag. To move writes, pause writes briefly for a subset of data, let CDC catch up, flip the write path, and immediately replicate changes back from the new database to the old one, so rollback is a flag flip that loses nothing. Decommission only after a soak period.

The trap: a cutover with no way back. Without reverse replication, writes made after the switch exist only in the new database, so rolling back loses them.

**Q (Low): Why is CDC usually better than dual writes for keeping a new store in sync during a migration?**

Answer: With dual writes, the application writes to two systems that don't share a transaction: if one write succeeds and the other fails, or concurrent writes reach the two stores in different orders, they drift, often unnoticed. CDC reads committed changes from one source of truth's log, in commit order, and applies them to the new store, retrying until it succeeds, so the new store converges to exactly what the old one committed. Its costs are the infrastructure and a lag of seconds.

The trap: dual writes without a reconciliation job, assuming both writes always succeed.

**Q (Low): A MySQL table needs a change that InnoDB can't do online. How do gh-ost and pt-online-schema-change differ, and what are the risks of each?**

Answer: Both build a copy of the table with the new schema, copy rows across in chunks, keep the copy current with ongoing writes, and swap the tables with a rename at the end. pt-online-schema-change keeps the copy current with triggers on the original table, so every application write also writes the copy inside the same transaction: extra load and locking on the hot path, and pausing the copy doesn't stop the triggers. gh-ost has no triggers: it reads the row-based binlog like a replica and applies changes to the copy asynchronously, so it can truly pause and throttle on lag or load, but it needs row-based binlogs and doesn't support tables with foreign keys. Both need free disk roughly the table's size, run for hours on big tables, and end with a brief lock for the cut-over, so run them with throttling and schedule the cut-over for low traffic.

The trap: "they're the same tool, pick either". Triggers put the cost on every production write, which matters most on exactly the busy tables you're altering, and foreign keys rule gh-ost out.

**Q (Low): How do you backfill a column on a table with hundreds of millions of rows?**

Answer: In small batches by primary key range (thousands of rows each, one short transaction per batch), making each batch idempotent (only update rows whose new value differs from what it should be) and saving a checkpoint so the job can resume after a crash or pause. Throttle on replication lag and primary load, and make it pausable. New writes should already be populating the column (dual write) before the backfill starts, so the backfill only has to handle rows written before that.

The trap: one giant `UPDATE`, which holds locks for its whole duration, floods replicas with WAL, bloats the table, and rolls back everything if it fails near the end.

## Self-Assessment

- [ ] Explain why schema changes lock, including the lock-queue effect, and list the safe alternative for common changes.
- [ ] Write the expand and contract steps for renaming a column, changing a type and splitting a table.
- [ ] Write a batched, throttled, resumable, idempotent backfill.
- [ ] Plan a database-to-database migration with CDC, shadow reads, gradual cutover and reverse replication.
- [ ] State, for each step of a migration, how to roll it back and what would trigger the rollback.

## Links

- **Builds on:** [6.3 Indexing](03-indexing.md), [6.7 Replication](07-replication.md)
- **Deeper in:** [9.6 Deployment strategies](../phase-09-security-and-operations/06-deployment-strategies.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [2.6 Data formats and schema evolution](../phase-02-fundamentals/06-data-formats-and-schema-evolution.md)
- **Next:** [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md)
