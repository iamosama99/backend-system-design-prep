# 5.12 Pub-sub and Kafka

## Quick Reference

| | |
|---|---|
| Model | A topic is split into partitions; each partition is an ordered, append-only log, retained by time or size whether or not it's been read; consumers track their position (offset) |
| Consumer groups | Each group gets every message; within a group, each partition is read by exactly one consumer |
| Ordering | Guaranteed within a partition only; the partition key decides which messages share an order |
| Durability | Each partition replicated (typically 3); `acks=all` plus `min.insync.replicas=2` for no loss of acknowledged writes |
| Exactly-once | Idempotent producers and transactions give exactly-once for read-process-write within Kafka, not for external side effects |

## What Is This?

Publish-subscribe is a messaging pattern where producers publish messages to a named topic without knowing who will read them, and every interested subscriber receives its own copy. Apache Kafka is the most widely used system built for it at scale, and it implements pub-sub in a particular way: as a distributed, replicated log. Messages (records) are appended to the end of the log and kept for a configured period, whether or not anyone has read them. Consumers read the log at their own pace and remember how far they've got.

That design makes Kafka different from a traditional queue (5.11): reading a message doesn't remove it, many independent consumers can read the same data, and any consumer can go back and reread history.

## Why Does It Exist?

Many systems produce streams of events that several other systems need: an "order placed" event matters to billing, shipping, email, fraud detection, analytics and the search index. With point-to-point calls, the order service has to know and call each of them, and wait on each. With a queue per consumer, the producer has to write to each queue, and once a message is consumed, it's gone: a new consumer added next month can't see last month's events, and a consumer with a bug can't reprocess what it got wrong.

A log solves both. The producer writes each event once. Each consumer reads independently, at its own speed, and a new consumer can start from the beginning of retained history. A bug in a consumer is fixed by deploying the fix and rewinding its position. And because a log is written sequentially and read sequentially, it can handle very high throughput on ordinary disks. This is why Kafka sits at the center of event-driven architectures (8.8), stream processing (8.10), change data capture (8.9) and log and metrics pipelines (5.16).

**Check yourself:** A new fraud-detection service needs to see the last 7 days of orders before it starts processing new ones. How would you give it that with a queue that deletes messages on consumption, and how with a log?

## How It Works

```mermaid
graph LR
  P1[Producer] -->|key=user-7| T0
  P2[Producer] -->|key=user-3| T1
  subgraph orders["Topic: orders"]
    T0[Partition 0: offsets 0..1042]
    T1[Partition 1: offsets 0..988]
    T2[Partition 2: offsets 0..1101]
  end
  T0 --> A1[Group billing: consumer A]
  T1 --> A1
  T2 --> A2[Group billing: consumer B]
  T0 --> B1[Group analytics: consumer X]
  T1 --> B1
  T2 --> B1
```

### Topics, partitions and offsets

- A **topic** is a named stream of records, such as `orders` or `page-views`.
- Each topic is split into **partitions**. A partition is an ordered, append-only sequence of records stored on disk; it's the unit of parallelism, ordering and replication.
- Each record in a partition has an **offset**: its position, a sequence number starting from 0. Offsets only increase.
- A record has an optional key, a value, a timestamp and headers.

Partitions are spread across the brokers (servers) in the cluster, so a topic's throughput can exceed what one machine handles.

### Choosing the partition key

The producer decides which partition a record goes to. With a key, the default partitioner hashes it: all records with the same key go to the same partition, so they're stored and read in the order they were produced. Without a key, records are spread across partitions for balance, with no ordering between them.

Choose the key to be the thing whose events must stay in order: the order ID for order lifecycle events, the account ID for account changes, the user ID for a user's activity. Two properties matter:

- **Ordering scope:** only events with the same key are ordered relative to each other.
- **Balance:** keys must spread load. If one key carries a large share of traffic, such as one huge tenant or a celebrity, its partition becomes a hot spot: one broker and one consumer handle it while the rest sit idle, and that consumer's lag grows. Options for a hot key: a more specific key (tenant plus entity ID), a salt suffix that splits the key across N partitions (losing ordering across the pieces), or a separate topic for the outlier.

Changing the number of partitions later changes which partition each key maps to, which breaks ordering for keys in flight. Choose the partition count with room to grow.

### Ordering

Kafka guarantees order within a partition, and only there. Two records with different keys on different partitions may be read in either order, by different consumers, at different times. There is no global order across a topic unless it has a single partition, which limits it to one consumer per group. Design so that only events sharing a key need ordering; if two kinds of events must be ordered relative to each other, they need the same key (and the same topic).

### Consumer groups

A **consumer group** is a set of consumers that share the work of reading a topic. Kafka assigns each partition to exactly one consumer in the group, so each record is processed by one member of each group, while every group receives every record. That gives both models at once: within a group, a work queue; across groups, pub-sub.

- With 6 partitions and 3 consumers, each consumer reads 2 partitions.
- With 6 partitions and 6 consumers, one each: the maximum parallelism.
- With 6 partitions and 8 consumers, 2 consumers have nothing assigned and sit idle.

So the partition count caps a group's parallelism. To process faster than one consumer per partition allows, add partitions (with the key-remapping caveat above) or process records concurrently inside a consumer while preserving per-key order. Share groups (KIP-932, production-ready in Kafka 4.2) are the exception: members of a share group receive and acknowledge individual records, so they can outnumber partitions, but they give up per-partition ordering, which makes them a queue rather than an ordered log.

### Offsets and commits

Each consumer group tracks, per partition, the offset of the next record to read, and **commits** it to Kafka (stored in an internal topic). After a crash or a rebalance, the new owner of the partition resumes from the last committed offset.

When you commit decides the delivery guarantee:

- **Commit after processing:** if the consumer crashes after processing but before committing, records are processed again: at-least-once. The default choice, with idempotent processing.
- **Commit before processing:** a crash after committing but before processing skips records: at-most-once.

Auto-commit (the Java client's default) commits, on each `poll()`, the offsets returned by the previous poll. If you finish processing each batch before polling again, that's at-least-once; if you hand records to other threads and poll again before they finish, it commits records that were never processed, and a crash loses them. For anything important, commit explicitly after processing.

### Replication and acks

Each partition has a **leader** replica, which handles all writes and, by default, all reads (consumers can be configured to fetch from a nearby follower), and **followers** on other brokers, which copy it. Followers that are caught up form the **in-sync replica set (ISR)**. If the leader fails, a follower from the ISR becomes leader.

The producer's `acks` setting decides when a write counts as successful:

| `acks` | Producer waits for | Risk |
|---|---|---|
| `0` | Nothing | Lost on any failure; fastest |
| `1` | The leader to write it | Lost if the leader fails before followers copy it |
| `all` | All in-sync replicas | Safe if at least `min.insync.replicas` replicas are in sync |

The usual durable configuration is replication factor 3, `acks=all` and `min.insync.replicas=2`: a write is acknowledged only once two replicas have it, and if only one replica is in sync, writes are rejected rather than accepted with no redundancy. Also keep `unclean.leader.election.enable=false`, so an out-of-date replica is never made leader (which would silently discard acknowledged records).

Which broker leads each partition, and which replicas are in sync, is cluster metadata kept by a small quorum of **controllers**. Since Kafka 4.0 (2025) that quorum is built into Kafka itself (**KRaft**, a Raft-based metadata log); older clusters used a separate ZooKeeper ensemble, which 4.0 removed. When a broker dies, the active controller picks new leaders from the ISR for its partitions and pushes the change to the other brokers.

```mermaid
sequenceDiagram
  participant P as Producer (acks=all)
  participant L as Leader (broker 1)
  participant F1 as Follower (broker 2)
  participant F2 as Follower (broker 3)
  P->>L: produce record
  L->>L: append to log
  F1->>L: fetch
  F2->>L: fetch
  L-->>P: ack once all ISR replicas have it (at least 2)
```

### Retention and replay

Records stay in a partition until the retention limit, by time (`retention.ms`, often 7 days) or size, regardless of whether they've been consumed. Consumption doesn't delete anything. That enables:

- **Replay:** reset a group's offsets to an earlier point (a timestamp, or the beginning) and reprocess, after fixing a bug or to rebuild a derived store such as a search index or cache.
- **New consumers with history:** a new group can start from the earliest retained offset.
- **Decoupled speeds:** a slow consumer, like a nightly batch job, reads the same data as a real-time one.

Long retention costs disk; tiered storage (in newer Kafka versions and managed services) moves older segments to object storage to keep months or years cheaply.

### Compacted topics

Instead of deleting by age, a **compacted** topic keeps at least the latest record for each key and removes older records with the same key in the background. A record with a null value (a **tombstone**) deletes the key after a grace period. The result is a changelog that can rebuild a table's current state: read the compacted topic from the beginning and you get the latest value of every key, without the full history. Used for configuration, the current state of entities (latest profile per user), CDC-derived tables, and Kafka's own consumer-offset storage.

### Consumer lag

**Lag** is, per partition, the difference between the latest offset and the group's committed offset: how many records the group is behind. It's the key health metric for a consumer group. Lag that rises during a spike and then falls is normal; lag that grows steadily means consumers can't keep up (slow processing, a failing dependency, too few consumers or partitions, a hot partition), and lag that approaches retention means records will be deleted before they're read. Alert on lag measured in time (how old is the oldest unread record?) rather than raw record counts, since record rates vary.

### Rebalancing

When a consumer joins or leaves a group, or stops sending heartbeats, the group **rebalances**: partitions are reassigned among the remaining members. During the classic ("eager") rebalance protocol, every consumer stops and gives up all its partitions until the new assignment is made, so the whole group pauses. Problems that follow:

- **Rebalance storms:** a consumer that takes longer than `max.poll.interval.ms` between polls (because processing a batch is slow) is considered dead, triggering a rebalance; it then rejoins, triggering another.
- **Duplicates:** records processed but not yet committed by the old owner are processed again by the new owner.

Mitigations: the newer consumer group protocol (KIP-848, generally available in Kafka 4.0), in which the broker-side coordinator computes assignments and moves partitions incrementally without a group-wide pause; on older clients, cooperative (incremental) rebalancing, which moves only the partitions that need to move; static group membership, so a consumer restarting with the same ID gets its partitions back without a rebalance; smaller batches or longer poll intervals for slow processing; committing offsets before partitions are revoked.

### What Kafka's exactly-once does and doesn't cover

Kafka offers exactly-once semantics (EOS) through two features:

- **Idempotent producer:** each producer has an ID and numbers its records per partition, so the broker discards duplicates caused by producer retries. On by default in recent versions.
- **Transactions:** a producer can write records to several partitions and commit consumer offsets atomically. A consumer with `isolation.level=read_committed` sees only committed transactions. Each transactional producer has a stable `transactional.id`; when a restarted instance registers with the same ID, the broker fences the old "zombie" instance, so a paused or partitioned old producer can't commit a duplicate transaction.

Together they make a **read-process-write** loop exactly-once *within Kafka*: consume from topic A, produce results to topic B and commit the A offsets in one transaction. If the processor crashes, the transaction aborts and the whole step is redone, with no duplicates visible in B. Kafka Streams and Flink use this.

What it doesn't cover: any side effect outside Kafka, on either side. On the producing side, a service that commits to its database and then produces to Kafka has a dual write: a crash between the two loses the event, and Kafka transactions can't include the database commit. Use a transactional outbox or CDC (8.9). On the consuming side: if the consumer writes to Postgres, calls a payment API or sends an email, a crash after the side effect but before the transaction commits redoes the side effect. For those, you still need idempotent sinks: upserts keyed by a record ID, dedup tables updated in the same database transaction as the effect, or idempotency keys sent to external APIs (7.6).

**Check yourself:** A topic has 12 partitions. Your consumer group has 4 consumers and is falling behind, so you scale to 20. What happens to throughput?

## Trade-offs

- **Log vs queue:** a log offers replay, many independent consumers and very high throughput, but per-message features are weaker: no per-message acknowledgement or delay, and retrying one bad record either blocks its partition or needs a separate retry topic and DLQ that you build. A queue (SQS, RabbitMQ) is simpler for task distribution with per-message retries.
- **More partitions vs fewer:** more partitions give more parallelism and spread load, but cost more open files, more replication traffic, longer leader elections and more end-to-end latency, and adding them later remaps keys.
- **Durability vs latency:** `acks=all` with `min.insync.replicas=2` waits for replication (a few milliseconds within a region) but loses nothing acknowledged; `acks=1` is faster and loses records when a leader dies.
- **Retention vs cost:** longer retention allows deeper replay and later consumers, at the cost of disk; tiered storage changes this trade-off substantially.
- **Kafka vs managed alternatives:** Kafka gives the most control and ecosystem; managed Kafka (MSK, Confluent Cloud) or similar logs (Kinesis, Pub/Sub, Pulsar, Redpanda) reduce operations work with different limits and pricing.

## Numbers to Know

- One partition: roughly 10s of MB/s sustained write throughput (4.1), and one consumer per group.
- A cluster: millions of records per second; LinkedIn and others run trillions of messages per day.
- Typical durable settings: replication factor 3, `acks=all`, `min.insync.replicas=2`.
- Default retention: 7 days (`retention.ms`), commonly configured from hours to months.
- End-to-end latency: commonly single-digit to tens of milliseconds with `acks=all`.
- Partitions per cluster: tens to hundreds of thousands are possible on modern versions, but each costs memory and recovery time.

## Gotchas

- Expecting ordering across partitions: Kafka orders records only within a partition. Events that must be processed in order need the same key; there's no topic-wide order unless the topic has one partition.
- More consumers in a group than partitions: each partition goes to one consumer per group, so the extras sit idle and add nothing. Size the partition count for the parallelism you'll need.
- A hot partition key: if one key, such as a large tenant or a celebrity, carries a big share of traffic, its partition and the single consumer reading it fall behind while others idle. Choose a key with many, evenly loaded values, or split the hot key explicitly.
- "Kafka gives exactly-once end to end": its exactly-once covers producing to Kafka and read-process-write loops inside Kafka. Writes to databases and calls to external services still need idempotency.
- Committing to the database and then producing to Kafka as two separate steps, so a crash between them loses the event. Use a transactional outbox or CDC (8.9).
- Auto-commit with asynchronous processing, which can commit offsets for records that were never processed.
- Adding partitions to a keyed topic, which moves keys to new partitions and breaks ordering during the transition.

**Check yourself:** Your analytics consumer writes each event to Postgres and commits offsets every 5 seconds. It crashes. What will happen to the rows in Postgres when it restarts, and how do you make that safe?

## Interview Questions

**Q (High): Orders must be processed in the order they were placed. You use a Kafka topic with 32 partitions. Does that work?**

Answer: Only for ordering per key. Kafka orders records within a partition, so if all events for one order (or one customer, if that's what must be ordered) use that ID as the key, they go to one partition and are processed in sequence. Events for different orders on different partitions have no defined order relative to each other. If the requirement is really "events for the same order in order", this works and scales to 32 consumers. If it's truly global order across all orders, you'd need one partition, and therefore one consumer, which is rarely necessary; challenge the requirement first.

The trap: expecting ordering across partitions. A multi-partition topic has no total order, only per-partition order.

**Q (High): Your consumer group is lagging. The topic has 10 partitions and the group has 10 consumers. A teammate scales the group to 30. What happens?**

Answer: Nothing useful. Each partition is assigned to at most one consumer in a group, so 20 of the 30 consumers get no partitions and sit idle; throughput stays at what 10 consumers can do, and the scale-up triggers rebalances that briefly pause the group. To get more parallelism: increase the partition count (planning for the key remapping it causes), make each consumer faster (batch writes, process records concurrently within the consumer while keeping per-key order), or fix what's actually slow, often a downstream database.

The trap: more consumers in a group than partitions. Partition count, not consumer count, is the ceiling on a group's parallelism.

**Q (High): You use Kafka transactions. Is the consumer that writes to Postgres and sends emails now exactly-once?**

Answer: No. Kafka's exactly-once covers the producer not duplicating records on retry, and a consume-transform-produce loop where output records and consumed offsets are committed atomically within Kafka. Writes to Postgres and emails happen outside that transaction. If the consumer writes to Postgres and then crashes before committing offsets, the records are reprocessed and the write happens again. For Postgres, make the write idempotent (upsert by event ID, or record processed event IDs in the same database transaction, possibly storing the offset there too). For emails, record that the email was sent, keyed by event ID, and check before sending, or pass an idempotency key to the email provider.

The trap: "Kafka gives exactly-once end to end". It gives it inside Kafka; the edges still need idempotent sinks.

**Q (High): One partition's lag keeps growing while the others are fine. What's likely, and what do you do?**

Answer: A hot partition: a key with far more traffic than others (a big tenant, a celebrity, a default or null-ish key like "unknown") maps to that partition, so one broker and one consumer carry a disproportionate load. Less often, the consumer owning it is slow (a bad host, a stuck record being retried). Check per-key rates on that partition. Fixes: choose a more specific key that spreads load while preserving the ordering you actually need, split the hot key with a suffix across several partitions (giving up ordering across the pieces), route the outlier to its own topic with its own consumers, or speed up processing for it with concurrency inside the consumer.

The trap: a hot partition key. Hashing spreads keys evenly, not traffic, so one heavy key defeats the partitioning.

**Q (Medium): What settings make Kafka writes durable, and what does each protect against?**

Answer: Replication factor 3, so each partition exists on three brokers. Producer `acks=all`, so a write is acknowledged only after all in-sync replicas have it, not just the leader. `min.insync.replicas=2`, so if fewer than two replicas are in sync, writes are rejected rather than acknowledged with a single copy. `unclean.leader.election.enable=false`, so a lagging replica can't become leader and discard acknowledged records. The idempotent producer (default on), so retries don't create duplicates. Together: any one broker can fail without losing an acknowledged record, at the cost of a few milliseconds of replication latency per write.

The trap: assuming replication factor 3 alone means no data loss. With `acks=1`, a leader that fails right after acknowledging loses the record despite the replicas.

**Q (Medium): What happens during a consumer group rebalance, and why can it hurt?**

Answer: When a member joins, leaves or is judged dead (missed heartbeats, or too long between polls), the group coordinator reassigns partitions. With the classic eager protocol, every consumer gives up all its partitions until the new assignment is in place, so the whole group stops processing briefly, and records processed but not committed by the old owner are processed again by the new one. It hurts when it happens repeatedly: a consumer whose batch takes longer than `max.poll.interval.ms` is kicked out, rejoins, and causes another rebalance, in a loop. Mitigate with cooperative incremental rebalancing, static membership for restarts, smaller batches or a longer poll interval, and committing offsets when partitions are revoked.

The trap: treating rebalances as harmless background events. They pause processing and cause duplicate processing, so frequent rebalances look like lag and duplicates.

**Q (Medium): When would you use a compacted topic?**

Answer: When consumers need the current state per key rather than the full history: the latest profile per user, current configuration values, the current price per product, a CDC stream representing a table. Compaction keeps at least the latest record for each key and removes older ones, and a null-value tombstone deletes a key. A new consumer can read the compacted topic from the start and rebuild the full current table, without replaying years of updates. It's not suitable when consumers need every intermediate event, such as an audit trail or event sourcing (8.8).

The trap: using a compacted topic as an event log. Compaction removes intermediate events, so anything that needs the full sequence of changes loses data.

**Q (Medium): A bug in your search-indexing consumer corrupted documents for the last two days. How does Kafka help you recover?**

Answer: Because records are retained independently of consumption, you can replay. Deploy the fixed consumer, then reset the consumer group's offsets to a timestamp before the bug started (for example with `kafka-consumer-groups --reset-offsets --to-datetime`) and let it reprocess. As long as the indexing is idempotent (writing a document by ID overwrites it), reprocessing records that were already handled correctly is harmless. If the bug predates the retention window, rebuild from the source of truth instead, which is why retention should cover your typical time to detect a bug.

The trap: assuming messages are gone once consumed. That's queue thinking; with a log, replay is a standard recovery tool, as long as retention covers the period.

**Q (Low): How many partitions should a new topic have?**

Answer: Enough for the peak throughput and consumer parallelism you expect over the topic's lifetime, with headroom, because adding partitions later remaps keys and breaks ordering during the change. Estimate: if peak is 100 MB/s and a partition sustains about 10 MB/s, at least 10 for throughput; if each consumer can process 2,000 records per second and peak is 50,000, at least 25 for consumer parallelism; take the larger and add room, for example 48. Don't go to thousands without reason: each partition costs broker memory, file handles, replication work and recovery time.

The trap: starting with one or two partitions "to keep it simple" for a topic that will grow. Expanding later breaks key ordering while consumers catch up.

**Q (Low): A broker hosting 2,000 partition leaders dies. What happens, and which component decides?**

Answer: The controller quorum notices the broker's session has expired and, for each partition it led, picks a new leader from that partition's in-sync replicas, then publishes the new leadership to the other brokers through the metadata log. Producers and consumers get "not leader" errors, refresh metadata and reconnect to the new leaders, usually within seconds. Acknowledged writes survive if `acks=all` and unclean leader election is off, because every ISR member already has them. In Kafka 4.0 and later, the controllers are Kafka nodes running KRaft; older clusters stored this metadata in ZooKeeper, whose slower failover with very many partitions was one reason for the change. A partition with no in-sync replica left stays offline, rather than losing data, until one returns.

The trap: "ZooKeeper elects the new leader". Since 4.0 there is no ZooKeeper, and even before, ZooKeeper only stored state while the Kafka controller made the choice.

## Self-Assessment

- [ ] Explain topics, partitions, offsets and how a log differs from a queue.
- [ ] Choose a partition key from the ordering requirement and the load distribution, and handle a hot key.
- [ ] Explain consumer groups and why the partition count caps parallelism.
- [ ] Configure durable writes and explain what each setting protects against.
- [ ] Use retention, replay and compacted topics to recover from bugs and rebuild state.
- [ ] State exactly what Kafka's exactly-once covers and what still needs idempotency.

## Links

- **Builds on:** [5.11 Message queue](11-message-queue.md)
- **Deeper in:** [8.8 Event-driven architecture](../phase-08-apis-and-architecture/08-event-driven-architecture.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md)
- **Used in:** [11.19 Top K trending](../phase-11-design-problems/19-top-k-trending.md), [11.20 Live comments](../phase-11-design-problems/20-live-comments.md), [11.25 Ad click aggregator](../phase-11-design-problems/25-ad-click-aggregator.md)
- **Next:** [5.13 Rate limiter](13-rate-limiter.md)
