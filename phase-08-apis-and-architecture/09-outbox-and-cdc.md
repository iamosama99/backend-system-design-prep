# 8.9 Outbox and Change Data Capture

## Quick Reference

| | |
|---|---|
| Dual-write problem | Writing to the database and publishing to a broker as two separate steps: a crash or failure between them leaves the two permanently disagreeing |
| Transactional outbox | Write the event to an `outbox` table in the same database transaction as the change; a separate relay publishes it afterwards. Both happen or neither does |
| Change data capture (CDC) | Read committed changes from the database's own log (Postgres WAL, MySQL binlog) and publish them as events, usually with Debezium into Kafka |
| Guarantees and uses | At-least-once, and ordered per entity when events are keyed by entity ID and each entity's events are published in commit order. Consumers must deduplicate. Used to keep search indexes, caches, warehouses and other services' copies in sync |
| Biggest traps | Writing to the database and publishing to Kafka as two steps and hoping both succeed; publishing before the transaction commits; consumers that can't handle redelivery |

## What Is This?

Many services need to do two things when data changes: **update their own database**, and **tell the rest of the system** by publishing an event (8.8), updating a search index, or invalidating a cache. These are writes to two different systems, and there's no transaction that spans a Postgres database and a Kafka topic.

The **transactional outbox** and **change data capture** are the two standard ways to make "update the database and tell others" reliable without a distributed transaction:

- **Outbox:** the application writes its business change and an event row into an `outbox` table in **one local transaction**. A separate process, the relay, reads the outbox and publishes the events.
- **CDC:** a connector reads the database's replication log, the ordered record of every committed change, and turns each change into an event. The application writes only to its database.

In both, the database commit is the single moment that decides whether the change happened, and everything downstream follows from it.

## Why Does It Exist?

The obvious code is wrong:

```typescript
// The dual write: two systems, no shared transaction.
async function placeOrder(order: Order) {
  await db.query(`INSERT INTO orders ...`, [...]);              // 1. commit to the database
  await kafka.send({ topic: "orders", messages: [toEvent(order)] }); // 2. publish
}
```

Every way this goes wrong leaves the database and the rest of the system permanently out of step:

| What happens | Result |
|---|---|
| Step 1 commits, then the process crashes before step 2 | Order exists; no event. Inventory is never reserved, no email is sent, search never shows it |
| Step 1 commits, Kafka is unavailable for step 2 | Same, unless the code retries, and retrying in-process is lost if the process dies |
| Reversed order: publish first, then the transaction fails or rolls back | A **phantom event**: consumers act on an order that doesn't exist |
| Publish inside the transaction, before `COMMIT` | Same phantom if the commit then fails; also consumers may read the database before the commit is visible |
| Two concurrent updates to the same order commit as A then B, but publish as B then A | Consumers apply them out of order and end in the wrong state, forever |

Retrying the publish doesn't fix it, because the retry itself lives in a process that can crash. Two-phase commit across the database and the broker (7.7) is technically possible in some setups but slow, fragile and rarely supported. The insight of the outbox and CDC is to avoid writing to two systems at all: write to one (the database), and derive the second from it.

**Check yourself:** A service updates a user's email in Postgres and then deletes the user's entry from Redis. Describe an interleaving of two concurrent updates and a crash that leaves Redis serving an old email indefinitely.

## How It Works

### The transactional outbox

```mermaid
sequenceDiagram
  participant App as Order service
  participant DB as Postgres
  participant R as Outbox relay
  participant K as Kafka
  App->>DB: BEGIN
  App->>DB: INSERT INTO orders ...
  App->>DB: INSERT INTO outbox (event)
  App->>DB: COMMIT (both rows, or neither)
  R->>DB: read unpublished outbox rows in order
  R->>K: publish, key = order ID
  K-->>R: ack
  R->>DB: mark rows published
```

The outbox table:

```sql
CREATE TABLE outbox (
  id            BIGSERIAL PRIMARY KEY,
  aggregate_type TEXT       NOT NULL,          -- 'order'; Debezium's outbox router picks the topic from it
  aggregate_id  TEXT        NOT NULL,          -- e.g. the order ID; becomes the Kafka key
  event_type    TEXT        NOT NULL,          -- 'OrderPlaced'
  event_id      UUID        NOT NULL UNIQUE,   -- consumers deduplicate on this
  payload       JSONB       NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  published_at  TIMESTAMPTZ                    -- NULL until the relay has published it
);
CREATE INDEX outbox_unpublished ON outbox (id) WHERE published_at IS NULL;
```

The write side is one transaction:

```typescript
async function placeOrder(cmd: PlaceOrder) {
  return db.transaction(async (tx) => {
    const order = await insertOrder(tx, cmd);
    await tx.query(
      `INSERT INTO outbox (aggregate_type, aggregate_id, event_type, event_id, payload) VALUES ('order', $1, $2, $3, $4)`,
      [order.id, "OrderPlaced", randomUUID(), { orderId: order.id, items: order.items, total: order.total }],
    );
    return order; // the event exists if and only if the order does
  });
}
```

The relay can be built in two ways.

**1. A polling publisher.** A process reads unpublished rows in order, publishes them, and marks them published:

```typescript
// kafkajs leaves idempotence off by default (it's the Java client that turned it on in Kafka 3.0).
// One request in flight keeps retries from reordering batches.
const producer = kafka.producer({ idempotent: true, maxInFlightRequests: 1 });

async function relayOnce(batchSize = 500) {
  await db.transaction(async (tx) => {
    // Lock the batch so a second relay instance (standing by for failover) can't publish the same rows.
    const { rows } = await tx.query(
      `SELECT id, aggregate_id, event_type, event_id, payload FROM outbox
       WHERE published_at IS NULL ORDER BY id LIMIT $1 FOR UPDATE`,
      [batchSize],
    );
    if (rows.length === 0) return;

    // Idempotent producer, keyed by aggregate: per-order ordering holds within the partition.
    await producer.send({
      topic: "orders",
      messages: rows.map((r) => ({
        key: r.aggregate_id,
        value: JSON.stringify({ eventId: r.event_id, type: r.event_type, ...r.payload }),
      })),
    });

    // A crash after send and before this commit republishes the batch: duplicates, never loss.
    await tx.query(`UPDATE outbox SET published_at = now() WHERE id = ANY($1)`, [rows.map((r) => r.id)]);
  });
}
```

Run it in a loop (every few hundred milliseconds, or woken by Postgres `LISTEN/NOTIFY`), and delete published rows after a retention period, ideally by dropping time-based partitions rather than running big deletes. This version holds the row locks and an open transaction across the Kafka call, which is simple but means a slow broker keeps a transaction open (and holds back vacuum); at higher volume, claim rows with a short transaction and a lease column instead.

**2. CDC on the outbox table.** Instead of polling, point a CDC connector at the outbox table. Debezium has an outbox event router for exactly this: it reads inserts into the outbox from the log, routes each to a topic by aggregate type (by default `outbox.event.<aggregatetype>`; column names are mapped in its configuration), uses the aggregate ID as the key, and the application can delete outbox rows immediately after inserting them (the log still has the insert). This gives commit-order publishing with no polling load.

### Pitfalls in polling relays

**IDs aren't commit order.** A sequence assigns `id` at insert time, but transactions commit in a different order. Transaction A takes id 100, transaction B takes id 101; B commits first. A relay that tracks "highest id published" and queries `WHERE id > 101` next time will never see 100 when A commits a moment later. That row is skipped forever. Track **which rows are unpublished** (the `published_at IS NULL` column above), not a high-water mark, or use CDC, which reads in commit order.

**Per-entity order relies on the entity's row lock.** A polling relay publishes in id order, not commit order. For one order the two agree only because concurrent transactions on that order serialize on its row: the second waits for the first to commit before it inserts its outbox row and takes a later id. That holds if every transaction locks the aggregate's row (updates it, or `SELECT ... FOR UPDATE`) before inserting into the outbox. An event written without touching the entity's row has no such guarantee.

**Parallel relays break ordering.** Several relay workers with `FOR UPDATE SKIP LOCKED` scale throughput, but two events for the same order can then be published by different workers in either order. Either run one active relay (with a standby taking over via leader election, 7.4), or partition the work by a hash of `aggregate_id` so each entity's events always go through the same worker.

**The producer itself can reorder.** If the Kafka producer retries a failed batch while a later batch succeeds, records can land out of order. Enable the idempotent producer, which preserves order within a partition across retries. It's the default in the Java client since Kafka 3.0, but opt-in in kafkajs and librdkafka-based clients, as in the code above.

### Change data capture from the log

Every database keeps a log of committed changes for replication and crash recovery (6.4, 6.7). CDC reads it the way a replica would:

- **Postgres:** a logical replication slot with logical decoding (the built-in `pgoutput` plugin). The slot remembers how far the connector has read.
- **MySQL:** the binlog in row-based format.
- **MongoDB:** change streams over the oplog. **DynamoDB:** DynamoDB Streams.

**Debezium** is the common open-source connector: it runs on Kafka Connect, takes an initial **snapshot** of existing rows, then streams every insert, update and delete as an event with the row's `before` and `after` values, the operation, and source metadata such as the log position and transaction ID:

```json
{
  "op": "u",
  "before": { "id": 42, "email": "old@example.com", "version": 6 },
  "after":  { "id": 42, "email": "new@example.com", "version": 7 },
  "source": { "table": "users", "lsn": 2398471, "txId": 88123 },
  "ts_ms": 1765880000123
}
```

Events are keyed by primary key, so all changes to one row go to one partition, in commit order. Deletes produce a delete event followed by a **tombstone** (a null value), so a compacted topic (5.12) eventually drops the key.

```mermaid
graph LR
  APP[Application] -->|writes only here| DB[(Postgres)]
  DB -->|WAL via replication slot| DZ[Debezium on Kafka Connect]
  DZ --> K[[Kafka topics per table]]
  K --> ES[Search indexer]
  K --> CI[Cache invalidator]
  K --> WH[Warehouse loader]
  K --> SVC[Other services' read models]
```

Operational points that bite:

- **A stalled connector fills the primary's disk.** A replication slot makes Postgres keep all WAL the connector hasn't confirmed. If the connector is down for a day, a day of WAL accumulates on the primary. Monitor slot lag, alert early, and cap it (`max_slot_wal_keep_size` in Postgres 13+, which invalidates the slot instead of filling the disk, after which the connector needs a fresh snapshot).
- **Failover.** On older Postgres versions, logical replication slots aren't carried over to a promoted replica, so a failover means re-snapshotting or carefully recreating the slot; newer versions (Postgres 17) can synchronize slots to standbys.
- **Schema changes flow through.** Adding or renaming a column changes the events. Raw table CDC makes your **internal schema a public contract** for every consumer.
- **Snapshots of large tables take time** and load the database; plan them, and use incremental snapshotting where available.

### Outbox vs raw CDC

| | Outbox (polled or via CDC) | Raw table CDC |
|---|---|---|
| Application changes | Writes an event row in each transaction | None |
| Event shape | Designed domain events (`OrderPlaced` with what consumers need) | Row images (`before`/`after` of the `orders` table) |
| Contract | Stable, versioned independently of tables | Coupled to the internal schema |
| Captures changes made outside the app (migrations, manual fixes, other writers) | No | Yes |
| Best for | Events between services | Replicating data to search, caches, warehouses, and migrations |

They combine well: CDC on the outbox table gives designed events with log-order delivery; raw CDC on tables feeds internal data pipelines that want row-level copies.

### Ordering and duplicates

Both approaches give the same guarantees, and consumers must be written for them:

- **At-least-once delivery.** A relay or connector that crashes after publishing but before recording its progress republishes on restart. Every consumer must be idempotent: deduplicate by `event_id` in a dedup table (sometimes called an inbox) in the same transaction as the effect, or apply changes only if their version is newer than what's stored (7.6).
- **Ordered per key, not globally.** Events for one order arrive in commit order if they share a partition key. Events for different orders, or from different tables, have no defined order between them. A consumer that joins data from two topics must handle seeing the child before the parent.
- **Version checks fix late or replayed events.** Include the row's version (or the log position) in each event, and have consumers write with `WHERE version < $incoming`, so an older event never overwrites newer state, even after a replay.

### What they're used for

- **Search sync:** the indexer consumes changes and updates documents with external versioning, so the index follows the database (5.15).
- **Cache invalidation:** a consumer deletes or refreshes cache keys when rows change, instead of the application doing it after each write and sometimes failing to (5.10).
- **Analytics:** stream changes into a warehouse or lake for near-real-time reporting, instead of nightly bulk exports (6.10).
- **Service data sharing:** other services keep local read models of the data they need (8.4, 8.8).
- **Sagas:** each step updates its data and emits its event atomically (7.7).
- **Migrations:** keep a new database in sync with the old one during a zero-downtime move (6.11).
- **Audit trails:** a log of every change with before and after values.

**Check yourself:** Your polling relay publishes rows with `WHERE id > :last_published_id`. Under load, a few events per day never reach Kafka. Explain how, and fix it.

## Trade-offs

- **Outbox vs CDC on tables:** the outbox publishes intentional, stable domain events but requires the application to write them; raw CDC needs no application changes and catches every change from any writer, but exposes table structure to consumers.
- **Polling relay vs CDC relay:** polling is simple, works on any database and needs no special permissions, but adds query load, adds latency equal to the polling interval, and needs care with commit order. CDC is low-latency and reads in commit order, but needs replication slots or binlog access, Kafka Connect to operate, and monitoring of slot lag.
- **Outbox vs two-phase commit:** 2PC would make the database write and the publish atomic, but brokers rarely support it and it blocks on coordinator failure. The outbox gives eventual, guaranteed delivery with only a local transaction.
- **Deleting outbox rows immediately vs keeping them:** with CDC, rows can be deleted right after insert; keeping them for a while makes debugging and manual replay easier at the cost of storage and cleanup.
- **Thin vs full payloads:** full payloads let consumers avoid calling back, but grow the outbox and the contract (8.8).

## Numbers to Know

- Polling relay latency: roughly the polling interval, typically 100 ms to 1 second; CDC usually adds tens to hundreds of milliseconds end to end.
- Kafka idempotent producer: on by default in the Java client since Kafka 3.0 (opt-in in kafkajs and librdkafka); preserves per-partition order across retries.
- WAL retained by a stalled replication slot: the database's whole write volume since the slot's last confirmed position. A primary writing 50 MB/s accumulates about 4 TB a day.
- Outbox growth: one row per event; at 1,000 events/s, 86 million rows a day if never cleaned up.

## Gotchas

- **Writing to the database and publishing to Kafka as two steps and hoping both succeed.** A crash or broker failure between the steps loses the event, or (in the other order) publishes a phantom one; concurrent writers can publish out of order. Write the event to an outbox in the same transaction, or derive events from the database log with CDC.
- **Publishing before the transaction commits.** If the commit then fails, consumers act on a change that never happened, and even on success they may read the database before the change is visible. Publish only from committed data: the outbox relay or the log.
- **Consumers that can't handle redelivery.** Relays and connectors deliver at least once, so every consumer sees duplicates after crashes and restarts. Deduplicate by event ID in the same transaction as the effect, or apply only newer versions.
- **A polling relay using `id > last_id`,** which skips rows from transactions that commit out of id order.
- **Multiple relay workers without per-key partitioning,** which reorders events for the same entity.
- **An unmonitored replication slot** that fills the primary's disk while the connector is down.
- **Raw CDC events treated as a public API,** so a column rename breaks other teams.

**Check yourself:** The Debezium connector was down for six hours. What happened on the database meanwhile, what happens when it restarts, and what do consumers see?

## Interview Questions

**Q (High): A service writes an order to Postgres and then publishes `OrderPlaced` to Kafka. What can go wrong, and how do you fix it?**

Answer: These are two writes to two systems with no shared transaction. If the process crashes or Kafka is down after the commit, the order exists but the event is lost forever. If it publishes first and the transaction then fails, consumers act on a phantom order. Two concurrent updates can commit in one order and publish in the other. Fix it with a transactional outbox: insert the event into an `outbox` table in the same transaction as the order, and have a relay (polling, or CDC on the outbox table) publish it afterwards, keyed by order ID, marking it published only after Kafka acknowledges. Delivery becomes at-least-once and ordered per order, so consumers deduplicate by event ID.

The trap: writing to the database and publishing to Kafka as two steps and hoping both succeed, or adding retries in the same process.

**Q (High): How does the outbox relay guarantee nothing is lost, and what does that imply for consumers?**

Answer: The event row commits with the business change, so it exists exactly when the change does. The relay reads unpublished rows, publishes them, and only then marks them published. If it crashes anywhere before marking, the rows are still unpublished and get published again on restart. So nothing is lost, but duplicates are normal. Consumers must be idempotent: record the event ID in a dedup table in the same transaction as their effect and skip repeats, or apply changes only when the event's version is newer than what they've stored.

The trap: consumers that can't handle redelivery, double-applying effects after a relay restart.

**Q (High): How would you keep a search index in sync with the primary database?**

Answer: Make the database the only thing the application writes, and feed the index from its change stream: CDC with Debezium reading the WAL or binlog into Kafka, or an outbox. An indexer consumes changes in order per entity (keyed by ID), builds the search document, and writes it with the row's version as an external version, so late or duplicate events can't overwrite newer data. It retries until success, so every committed change eventually reaches the index. Add periodic reconciliation and a full rebuild path, and accept a small lag in the product.

The trap: having the application write to the database and then the index, which leaves them permanently out of sync after any failure between the two writes.

**Q (Medium): Why is it a mistake to publish the event inside the transaction, just before `COMMIT`?**

Answer: Publishing isn't part of the transaction. If the commit then fails (a constraint violation, a serialization failure, a lost connection, a crash), the event is already out: consumers act on a change that never happened, and there's no way to recall it. Even when the commit succeeds, a fast consumer may query the database before the commit is visible and see no order. Events must be published only after, and derived from, the committed state: an outbox row or the database log.

The trap: publishing before the transaction commits.

**Q (Medium): What is change data capture, and what operational risks does it bring?**

Answer: Reading committed changes from the database's replication log (Postgres logical decoding through a replication slot, MySQL's row-based binlog) and publishing each insert, update and delete with before and after values, usually with Debezium on Kafka Connect, after an initial snapshot. It captures every change from every writer in commit order, with no application changes. Risks: a stalled connector makes the primary retain WAL until the disk fills, so monitor slot lag and cap it; slots may not survive failover on older Postgres versions; large snapshots load the database; and schema changes flow straight to consumers, making internal tables a public contract unless you use an outbox.

The trap: running CDC without monitoring replication slot lag.

**Q (Medium): Outbox or raw CDC on business tables?**

Answer: For events between services, the outbox: the application publishes designed domain events with a stable, versioned contract that doesn't change when tables are refactored. For replicating data into search, caches, a warehouse or a migration target, raw CDC: it needs no application changes and catches every change, including those made by migrations and other writers. A common combination is CDC on the outbox table, which gives designed events with log-order delivery and no polling.

The trap: exposing raw table changes as other teams' event contract, so a column rename breaks them.

**Q (Low): Your polling relay occasionally skips events. Why?**

Answer: It likely tracks a high-water mark: `WHERE id > last_published_id`. IDs from a sequence are assigned when rows are inserted, but transactions commit in a different order, so a transaction holding id 100 can commit after one holding id 101. The relay has already moved past 101 and never looks at 100 again. Track unpublished rows explicitly (a `published_at` column or delete-on-publish) instead of a high-water mark, or switch to CDC, which reads in commit order.

The trap: assuming increasing IDs mean increasing commit order.

## Self-Assessment

- [ ] List the failure sequences of a dual write, including phantom events and reordering.
- [ ] Implement a transactional outbox and a polling relay, and explain its delivery guarantees.
- [ ] Explain why a high-water-mark relay skips rows, and how parallel relays reorder events.
- [ ] Explain how CDC reads the database log, and the operational risks of replication slots.
- [ ] Choose between outbox and raw CDC for a given use.
- [ ] Write consumers that handle duplicates and out-of-order events with event IDs and versions.

## Links

- **Builds on:** [6.7 Replication](../phase-06-databases/07-replication.md), [8.8 Event-driven architecture](08-event-driven-architecture.md)
- **Used in:** [11.24 Payment system](../phase-11-design-problems/24-payment-system.md), [11.32 Data infrastructure](../phase-11-design-problems/32-data-infrastructure.md)
- **Next:** [8.10 Batch and stream processing](10-batch-and-stream-processing.md)
