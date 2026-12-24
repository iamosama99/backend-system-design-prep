# 5.11 Message queue

## Quick Reference

| | |
|---|---|
| What it does | Holds messages from producers until consumers process them, so the two don't have to be up, fast or scaled together |
| Why use one | Decoupling, absorbing spikes, moving slow work off the request path, retrying failures |
| Delivery in practice | At-least-once: consumers must be idempotent. "Exactly-once" is really at-least-once plus deduplication |
| Failure handling | Acknowledgements, visibility timeouts, retries with backoff and jitter, a dead-letter queue for poison messages |
| Common choices | SQS (managed, simple), RabbitMQ (routing, low latency), Kafka (log, replay, high throughput, 5.12) |

## What Is This?

A message queue is a buffer between parts of a system. A producer puts a message on the queue ("resize image 123", "send welcome email to user 42", "order 9001 was placed") and moves on. One or more consumers take messages off the queue, do the work and acknowledge them. The queue stores messages durably until they're acknowledged, so a message survives a consumer crash or a producer that has already moved on.

The essential change is that the producer no longer waits for the work to be done, or even for a consumer to exist.

## Why Does It Exist?

Synchronous calls tie services together: the caller waits for the callee's latency, fails when the callee fails, and sends load at whatever rate it receives it. Some work doesn't need to happen while the user waits: sending email, generating thumbnails, updating search indexes, calling a slow partner API, fanning out notifications. And some load arrives in bursts far higher than the average.

A queue addresses all of these:

- **Decoupling:** the producer doesn't know or care which consumer handles the message, how many there are, or whether they're up right now. Either side can be deployed, scaled or replaced independently.
- **Absorbing spikes:** a burst of 50,000 messages per second can be accepted into the queue and processed at the 5,000 per second the consumers handle, instead of overwhelming them. The queue grows and drains.
- **Faster responses:** the request handler records the work and returns; the slow part happens in the background.
- **Reliable retries:** a message whose processing fails stays on the queue and is retried, rather than being lost with the request.

**Check yourself:** A checkout request currently charges the card, writes the order, sends a confirmation email and updates the recommendation model, all synchronously. Which of those could move onto a queue, and which must stay in the request?

## How It Works

```mermaid
graph LR
  P1[Producer] --> Q[[Queue]]
  P2[Producer] --> Q
  Q --> C1[Consumer]
  Q --> C2[Consumer]
  Q --> C3[Consumer]
  C2 -. repeated failures .-> DLQ[[Dead-letter queue]]
```

### Point-to-point vs pub-sub

- **Point-to-point (work queue):** each message is delivered to exactly one of the competing consumers. Adding consumers increases throughput. Used for tasks: "process this upload".
- **Publish-subscribe:** each message is delivered to every subscriber, each of which may itself be a group of competing consumers. Used for events: "order placed" goes to billing, shipping, email and analytics, each processing it independently. New subscribers can be added without changing the producer.

```mermaid
graph LR
  P[Order service] --> T{{Topic: order-placed}}
  T --> Q1[[Billing queue]] --> B[Billing workers]
  T --> Q2[[Email queue]] --> E[Email workers]
  T --> Q3[[Analytics queue]] --> A[Analytics workers]
```

SNS fanning out to SQS queues, RabbitMQ fanout exchanges, and Kafka consumer groups (5.12) are all ways of combining the two.

### Delivery guarantees

| Guarantee | Meaning | How it happens | Risk |
|---|---|---|---|
| At-most-once | Each message is processed zero or one time | Acknowledge before processing (or never retry) | Messages lost on a crash |
| At-least-once | Each message is processed one or more times | Acknowledge after processing; redeliver if no ack arrives | Duplicates |
| Exactly-once | Each message's effect happens exactly once | Not achievable as pure delivery across a network; achieved as at-least-once delivery plus idempotent or deduplicated processing | Claims that hide the duplicates |

Why exactly-once delivery can't simply be promised: a consumer processes a message and then crashes, or its acknowledgement is lost, before the queue records it. The queue cannot tell this apart from a consumer that crashed before processing (2.9), so it must either redeliver (risking a duplicate) or not (risking a loss). Systems that advertise exactly-once (SQS FIFO deduplication, Kafka transactions) provide it within a bounded scope, such as a deduplication window or a read-process-write cycle inside Kafka, not for arbitrary side effects like charging a card or sending an email. 7.6 covers this in depth.

So in practice: **at-least-once delivery plus idempotent consumers**.

### Acknowledgements and visibility timeouts

A consumer receives a message, processes it, then acknowledges (deletes) it. If it crashes in between, the message must come back. Queues do this in one of two ways:

- **Visibility timeout (SQS):** a received message becomes invisible to other consumers for a set time (for example 30 seconds). If the consumer deletes it within that time, it's gone; if not, it becomes visible again and another consumer receives it. A consumer working on a long task can extend the timeout as it goes.
- **Unacknowledged on the channel (RabbitMQ):** a message stays assigned to a consumer until it acks or nacks; if the consumer's connection drops, the message is requeued.

The timeout must be longer than normal processing time, or a slow but healthy consumer's message is handed to a second consumer while the first is still working on it, and the work happens twice, concurrently. It shouldn't be much longer than needed, either, or a crashed consumer's messages wait a long time before being retried.

```mermaid
sequenceDiagram
  participant Q as Queue
  participant C1 as Consumer 1
  participant C2 as Consumer 2
  Q->>C1: message M (invisible for 30 s)
  Note over C1: crashes while processing
  Note over Q: 30 s pass, no delete
  Q->>C2: message M again (receive count 2)
  C2->>C2: process (idempotent)
  C2->>Q: delete M
```

### Idempotent consumers

Because duplicates are normal, processing a message twice must have the same effect as processing it once:

- **Naturally idempotent operations:** "set status to shipped", "upsert this row", "delete file X" can be repeated safely.
- **Deduplication by message ID:** record each processed message's ID (or a business key such as the order ID) in the same database transaction as the work; skip messages already recorded.
- **Conditional writes:** apply a change only if the current version matches the one the message was based on.

```typescript
// Idempotent consumer: the dedup record and the effect commit together.
async function handleOrderPlaced(msg: { messageId: string; orderId: string; userId: string }) {
  await db.transaction(async (tx) => {
    const inserted = await tx.query(
      `INSERT INTO processed_messages (message_id, processed_at) VALUES ($1, now())
       ON CONFLICT (message_id) DO NOTHING RETURNING message_id`,
      [msg.messageId],
    );
    if (inserted.rowCount === 0) return; // already handled: a redelivery

    await tx.query(
      `INSERT INTO loyalty_points (user_id, order_id, points) VALUES ($1, $2, 10)`,
      [msg.userId, msg.orderId],
    );
  });
  // ack only after the transaction commits
}
```

The dedup record has to be written atomically with the effect. If it's recorded after the work, a crash in between causes a duplicate; if before, a crash loses the work. For side effects outside the database (calling a payment API, sending an email), pass an idempotency key to the external service, or record intent and outcome in your database so a retry can check what already happened.

### Publishing reliably: the dual write

The producer has the mirror-image problem. A service that commits an order to its database and then publishes "order placed" makes two separate writes. If it crashes between them, or the publish fails after the commit, the order exists and no consumer ever hears about it. Publishing first is worse: consumers act on an order that may then fail to commit. Retrying in a `try/catch` doesn't help when the process itself dies. The fix is a **transactional outbox**: write the event to an `outbox` table in the same transaction as the order, and have a relay publish outbox rows to the queue afterwards, retrying until it succeeds. Change data capture from the database log is the alternative (8.9). Both give at-least-once publishing, which is one more reason consumers must deduplicate.

### Retries with backoff, and dead-letter queues

A failed message is retried. Retrying immediately and indefinitely is harmful: if the failure is a downstream outage, every consumer hammers the struggling dependency in lockstep; if the message itself is bad, it fails forever.

- **Exponential backoff with jitter:** wait 1 s, 2 s, 4 s, 8 s... with randomness added, so retries spread out and a recovering dependency isn't hit by synchronized waves (8.6). Use delayed redelivery (visibility timeout changes, delay queues or retry topics) rather than sleeping in the consumer, which ties up a worker.
- **Maximum attempts, then a dead-letter queue (DLQ):** after N failed attempts, move the message to a separate queue. It stops consuming capacity and blocking others, and it's kept for inspection. Alert on DLQ depth, fix the cause, then redrive the messages back to the main queue.
- **Distinguish transient from permanent failures:** a timeout from a dependency deserves retries; a message that fails validation or refers to a deleted entity won't succeed on retry and can go straight to the DLQ.

A **poison message** is one that always fails, perhaps because it's malformed or triggers a bug. Without a retry limit and DLQ, it is redelivered forever. In a queue with ordering (FIFO, or a Kafka partition), it blocks every message behind it, and the whole queue stalls.

### Ordering

Plain distributed queues (standard SQS) deliver in roughly the order sent, with no guarantee, because messages are spread across servers and retries reorder them. When order matters:

- **FIFO per group:** SQS FIFO queues and Kafka partitions preserve order within a message group or partition key, such as all messages for one order ID. Different groups proceed in parallel. Ordering across all messages would force one consumer at a time.
- **Retries break order:** if message 1 fails and is retried later while message 2 succeeds, they're processed out of order. Strictly ordered queues handle this by blocking the group until message 1 succeeds or is dead-lettered, which is exactly why a poison message in an ordered queue is so damaging.
- **Design consumers to tolerate reordering where possible:** include a version or sequence number and ignore messages older than the stored state.

### Backlog and backpressure

The queue's depth and the age of its oldest message are the key health signals. A growing backlog means consumers are slower than producers. That's fine during a spike if it drains afterwards; if it grows steadily, add consumers (autoscale on queue depth or message age, not CPU) or reduce the work. Queues have limits too: retention periods (SQS keeps messages up to 14 days), storage, and the fact that a queue that's hours behind means hours of delay for users. Bound it and decide what happens when it's full (8.7).

### When a queue is the wrong tool

A queue is for work whose result the caller doesn't need right away. If the user is waiting for the answer, as with "is this card valid?" or "what's in my cart?", putting a queue in the middle adds latency, makes the caller poll or wait on a reply channel, and turns simple errors into timeouts. Use a synchronous call there, with timeouts and retries (8.6), and use the queue for the follow-up work.

### SQS vs RabbitMQ vs Kafka

| | Amazon SQS | RabbitMQ | Kafka |
|---|---|---|---|
| Model | Managed queue; messages deleted when processed | Broker with exchanges and routing to queues; messages deleted when acked | Distributed, partitioned, append-only log; messages retained for a period regardless of consumption (5.12) |
| Ordering | None (standard) or per message group (FIFO) | Per queue, with caveats on redelivery | Per partition |
| Replay | No | Not for classic or quorum queues; yes with RabbitMQ Streams | Yes: consumers can rewind to any retained offset |
| Throughput | Very high (standard); FIFO limited per group | Tens of thousands of msgs/s per node | Millions of msgs/s per cluster |
| Routing | Simple; fan-out via SNS | Rich: topic, header, direct and fanout exchanges | By topic and partition key; filtering in consumers |
| Operations | None (managed) | Run a cluster or use a managed service | Heavier to run; managed options available |
| Pick it for | Task queues on AWS with minimal operations | Complex routing, per-message acks, low latency, request/reply | Event streams, many independent consumers, replay, high volume |

**Check yourself:** Your visibility timeout is 30 seconds, but some image-processing jobs take 2 minutes. What happens to those jobs, and what are two fixes?

## Design Walkthrough (RESHADED)

The design question is usually "design a distributed message queue" (like SQS), or a queue appears inside a larger design.

### Requirements

- **Functional:** create queues; `send` a message (up to 1 MiB); `receive` a batch, which hides the messages for a visibility timeout; `delete` (ack) a message; extend visibility; dead-letter after N receives; optional delay on send.
- **Non-functional:** durable once `send` returns (no acknowledged message is lost); at-least-once delivery; highly available; scales to hundreds of thousands of messages per second across many queues; best-effort ordering, with an optional FIFO mode per message group.
- **Out of scope:** replay of consumed messages (that's a log, 5.12), cross-region replication.

### Estimation

Say 500,000 messages per second at peak, 2 KB average: 1 GB/s of incoming data, written to three replicas, so 3 GB/s of disk writes across the cluster. Each message also changes state twice more (on receive and on delete), so plan for several state writes per message, not one append. With most messages consumed within minutes, the stored backlog is small in normal operation, but plan for a consumer outage: four hours of backlog at peak is 500,000 × 14,400 × 2 KB ≈ 14 TB, times three replicas ≈ 43 TB. At roughly 500 MB/s of sustained writes and about 8 TB of usable disk per node, both the write rate and the outage backlog call for at least 6–8 nodes before headroom; size for whichever is larger.

### Storage schema

Per queue partition, on each storage node: an append-only segment file of messages (`message_id, body, attributes, enqueue_time, delay_until`), plus an in-memory or embedded index of each message's state (`visible_at, receive_count, receipt_handle`). Deleted messages are marked and compacted away. Queue metadata (name, settings, partition map) lives in a small, strongly consistent metadata store.

### High-level design

A stateless front-end tier receives API calls and routes them by queue and partition. Each queue is split into partitions; each partition is stored on a replica set of three storage nodes in different zones, with one leader that orders writes and replicates them before acknowledging. A metadata service maps queues to partitions and partitions to nodes. Receivers are served from partitions in turn, so a queue's throughput scales with its partition count.

```mermaid
graph LR
  PR[Producers] --> FE[Front-end API servers]
  CO[Consumers] --> FE
  FE --> MD[(Metadata service)]
  FE --> L1[Partition 1 leader]
  FE --> L2[Partition 2 leader]
  L1 --> F1a[Follower] 
  L1 --> F1b[Follower]
  L2 --> F2a[Follower]
  L2 --> F2b[Follower]
```

### API design

```
POST   /queues/{q}/messages                 { body, delaySeconds?, groupId?, dedupId? } -> { messageId }
POST   /queues/{q}/messages:receive         { max: 10, visibilityTimeout: 30, waitSeconds: 20 } -> [{ messageId, body, receiptHandle, receiveCount }]
DELETE /queues/{q}/messages/{receiptHandle}
POST   /queues/{q}/messages/{receiptHandle}:extend  { visibilityTimeout }
```

`waitSeconds` enables long polling, so idle consumers don't spin making empty requests.

### Detailed design

- **Send:** the leader appends to its log, replicates to followers, and acknowledges after a majority has it (durability before ack, 3.3).
- **Receive:** pick visible messages, set `visible_at = now + timeout`, increment `receive_count`, return them with a receipt handle tied to this delivery, so a late delete from a previous delivery can't remove the message from its current holder.
- **Timeouts:** messages whose `visible_at` passes become receivable again; that's the at-least-once mechanism.
- **Dead-lettering:** when `receive_count` exceeds the limit, move the message to the queue's configured DLQ.
- **FIFO mode:** route each group ID to one partition, and don't hand out a group's next message while an earlier one is in flight.

### Evaluation

- **A storage node fails:** a follower becomes leader for its partitions; acknowledged messages are on a majority so none are lost; a few in-flight receives may be redelivered (duplicates, which consumers tolerate).
- **Consumers stop for hours:** backlog grows within retention; alert on oldest message age; the queue absorbs it if storage was sized for it.
- **A hot queue:** add partitions; a FIFO queue's single hot group can't be split, so its throughput is one consumer's.
- **Poison messages:** stopped by the receive-count limit and DLQ.

### Distinctive component

The visibility timeout and receipt handle machinery, which is how the queue gives at-least-once delivery without knowing whether a consumer crashed or is just slow, and the consequence that consumers must be idempotent.

## Trade-offs

- **Async vs sync:** a queue gives decoupling, spike absorption and retries, at the cost of eventual completion, harder debugging (where's my message?), and a new component to operate. Use it where the caller doesn't need the result.
- **At-least-once vs at-most-once:** at-least-once never loses work but requires idempotent consumers; at-most-once is simpler but loses messages on crashes, acceptable only for data like metrics samples.
- **Ordering vs throughput:** strict ordering limits parallelism to one consumer per ordering group and lets one failing message block the group; unordered queues scale freely.
- **Queue vs log:** a queue deletes messages once processed and suits task distribution; a log keeps them for replay and many independent consumers, at the cost of consumers tracking their own position (5.12).

## Numbers to Know

- SQS: messages up to 1 MiB (larger payloads go in S3 with a pointer in the message, the claim-check pattern); retention 1 minute to 14 days (default 4 days); visibility timeout up to 12 hours (default 30 s); long-poll wait up to 20 s.
- SQS FIFO: 300 messages per second per API action without batching, 3,000 with batching, and much higher with high-throughput mode, with order kept per message group.
- RabbitMQ: tens of thousands of messages per second per node, sub-millisecond to millisecond latency.
- Kafka: millions of messages per second per cluster (5.12).
- A typical retry schedule: exponential from about 1 second, capped at minutes, with 3–10 attempts before the DLQ.

## Gotchas

- Promising exactly-once delivery: across a network, a lost acknowledgement forces a choice between a duplicate and a loss. Say at-least-once delivery with idempotent processing; scope any "exactly-once" feature precisely.
- Consumers that aren't idempotent under at-least-once delivery: duplicates are normal (timeouts, crashes, redeliveries, rebalances), so a consumer that charges a card or increments a counter on every delivery will do it twice. Deduplicate by message or business ID in the same transaction as the effect.
- A poison message blocking the queue with no dead-letter queue: a message that always fails is retried forever, wasting consumers, and in ordered queues it blocks everything behind it. Cap attempts, dead-letter, alert, and redrive after fixing.
- A queue where the caller needs an answer right away: putting a synchronous question behind a queue adds latency and a polling or reply mechanism for no benefit. Call synchronously; queue the follow-up work.
- Committing to the database and then publishing as two separate steps, so a crash between them loses the event. Use a transactional outbox or CDC (8.9).
- Visibility timeouts shorter than processing time, so slow jobs run twice in parallel.
- Retrying without backoff and jitter, so a struggling dependency gets synchronized waves of retries.

**Check yourself:** Your consumer charges a customer's card and then acks the message. The ack is lost because of a network blip. What happens next, and how do you make it safe?

## Interview Questions

**Q (High): The order service commits each order to Postgres and then publishes "order placed" to the queue. Occasionally the warehouse never ships an order. What's wrong?**

Answer: It's a dual write: two separate steps with no atomicity between them. If the service crashes, is redeployed or loses its connection to the queue after the commit but before the publish succeeds, the order exists and the event doesn't. Reversing the order is worse, since consumers may act on an order whose transaction then rolls back. Fix: a transactional outbox. Insert the event into an `outbox` table in the same transaction as the order; a relay reads unpublished outbox rows in commit order, publishes them, and marks them sent, retrying until the queue accepts. Alternatively, capture changes from the database's log with CDC (8.9). Both publish at least once, so the warehouse consumer must deduplicate by order ID.

The trap: "wrap the publish in a retry loop". Retries cover a failed call, not a process that dies between the commit and the publish.

**Q (High): A consumer adds loyalty points when it receives an "order placed" message. Customers sometimes get double points. Why, and how do you fix it?**

Answer: The queue delivers at least once, so the same message sometimes arrives twice: after a consumer crashed before acking, a visibility timeout expired while it was still working, or an ack was lost. The consumer adds points on every delivery. Fix it by making the handler idempotent: in one database transaction, insert the message ID (or order ID) into a processed-messages table with a unique constraint and add the points; if the insert conflicts, it's a redelivery, so skip it. Then ack. Expire old dedup records after a window longer than any possible redelivery.

The trap: consumers that aren't idempotent under at-least-once delivery. Duplicates aren't a rare bug to chase; they're part of the delivery contract.

**Q (High): One malformed message keeps failing and your queue's processing has stalled. What went wrong in the design?**

Answer: There's no retry limit or dead-letter queue, so the poison message is redelivered forever. In an ordered queue (a FIFO group or a Kafka partition), nothing behind it can proceed until it succeeds, so the whole group stalls; in an unordered queue it still wastes consumer capacity on every retry. Fix: cap attempts (by receive count), move messages over the cap to a DLQ, send permanent failures (validation errors) straight there without retries, alert on DLQ depth, and provide a way to redrive messages after the bug is fixed.

The trap: a poison message blocking the queue with no dead-letter queue. Every queue design needs an answer for messages that will never succeed.

**Q (High): Would you put a queue between the checkout page and the payment authorization service?**

Answer: Not for the authorization itself: the user is waiting to learn whether their card was accepted, so the checkout needs that answer within the request. A queue would add latency and force the page to poll or wait on a reply channel, and errors become ambiguous timeouts. Call the payment service synchronously, with a timeout, an idempotency key and a clear failure path. Then put the follow-up work on a queue: confirmation email, fulfillment, analytics, loyalty points. If authorization is slow or the provider is flaky, a queue-based design can be justified only if the product changes to "order received, we'll confirm shortly".

The trap: using a queue where the caller needs an answer right away. Queues are for work the caller doesn't wait on.

**Q (Medium): SQS FIFO queues advertise exactly-once processing. Does that mean a FIFO consumer that charges cards will charge each order exactly once?**

Answer: No. FIFO deduplication drops a second *send* with the same deduplication ID within a 5-minute window, which stops producer retries from enqueueing duplicates. It doesn't control what happens after delivery: if the consumer charges the card and then crashes, or its visibility timeout expires, or its delete call is lost, the message is delivered again and the charge runs again. No queue can tell "processed but not acknowledged" apart from "never processed", so delivery to the consumer is still at least once. Make the effect idempotent: pass the order ID as the payment provider's idempotency key, and record the charge in the same transaction as the dedup record.

The trap: "FIFO gives exactly-once, so the consumer doesn't need to be idempotent". The feature deduplicates enqueues within a window, not side effects.

**Q (Medium): How do visibility timeouts work, and how do you choose one?**

Answer: When a consumer receives a message, the queue hides it from other consumers for the timeout. If the consumer deletes it in time, it's done; if not (the consumer crashed or is too slow), the message becomes visible again and is redelivered. Choose a timeout comfortably above normal processing time, such as the p99 plus a margin, so healthy-but-slow consumers don't have their messages handed to a second consumer mid-work. For jobs of unpredictable length, use a moderate timeout and have the consumer extend it periodically while it works, like a heartbeat. Too long a timeout delays retries after a real crash.

The trap: a timeout shorter than processing time. The same job then runs on two consumers at once, which is worse than a duplicate after the fact because both are writing concurrently.

**Q (Medium): A downstream API your consumers call goes down for ten minutes. What should the retry behavior look like?**

Answer: Don't retry immediately and indefinitely. Use exponential backoff with jitter on redelivery (for example 1 s, 2 s, 4 s, up to a cap of a few minutes), implemented by delaying the message's visibility rather than sleeping in the worker. Add a circuit breaker in the consumer so that once the dependency is clearly down, consumers pause pulling messages instead of burning attempts. Set the max-attempts limit high enough, or the retry schedule long enough, that a ten-minute outage doesn't dead-letter every message. When the dependency recovers, the backlog drains at a controlled rate, with consumer concurrency limits protecting it from a sudden flood.

The trap: retries without backoff and jitter. Every consumer retrying in lockstep turns a recovering dependency's first minute into another overload.

**Q (Medium): An account's "deposit" message fails once and is retried a minute later, after the "withdraw" sent behind it has already been processed. The withdrawal was rejected for insufficient funds. How do you prevent this?**

Answer: Two things went wrong: the queue doesn't keep one account's messages in order, and the retry moved a message behind later ones. Keep per-key order: use a FIFO queue with the account ID as the message group ID (or a Kafka partition keyed by account ID), so messages for one account are handed out one at a time and the next isn't delivered until the current one is deleted or dead-lettered; different accounts still proceed in parallel. Retry in place, by letting the visibility timeout expire on the same group, rather than re-sending the message to the back of the queue. Then make the consumer tolerant anyway: carry a per-account sequence number and hold or reject a message whose predecessor hasn't been applied. The cost is that a stuck message stalls its whole group, so the retry limit and DLQ matter even more.

The trap: "retry by re-enqueueing the failed message", or a separate retry queue for an ordered stream. Both put the message behind ones that depend on it.

**Q (Medium): SQS, RabbitMQ or Kafka for a new system?**

Answer: Depends on the job. SQS for task queues on AWS when you want no operations work and don't need replay or complex routing. RabbitMQ for rich routing (topic and header exchanges), per-message acknowledgements, low latency, priorities, or request/reply patterns. Kafka when messages are events that several independent consumers need, when you want to replay history (rebuild a search index, reprocess after a bug), or at very high throughput; consumers track their own offsets and messages are retained regardless of consumption. Kafka is also the heaviest to operate unless managed.

The trap: picking Kafka for a simple task queue. Kafka's per-partition model makes per-message retries, delays and dead-lettering more work than in a queue designed for tasks. Share groups (production-ready in Kafka 4.2) add per-record acknowledgement, but delays and dead-letter handling are still more work than in SQS or RabbitMQ.

**Q (Low): The queue's backlog has been growing for six hours. How do you diagnose and fix it?**

Answer: Compare rates: is the producer sending more than usual, or are consumers processing less? Check consumer error and retry rates (a dependency failing makes each message take several attempts), processing latency per message (a slow database or downstream), consumer count and concurrency (a deploy may have reduced them), and the DLQ. Then act on the cause: fix the failing dependency, scale consumers (autoscaling on queue depth or oldest-message age, not CPU), or temporarily shed or defer low-priority messages. Watch the oldest message's age against retention, since messages that outlive retention are dropped silently.

The trap: scaling consumers without checking the downstream. If consumers are slow because the database is saturated, more consumers make the database slower.

## Self-Assessment

- [ ] Explain why a queue helps with decoupling, spikes and latency, and when it's the wrong tool.
- [ ] Explain why exactly-once delivery isn't possible and how idempotent consumers give exactly-once effects.
- [ ] Describe acknowledgements, visibility timeouts and how to choose a timeout.
- [ ] Design retries with backoff, jitter, a retry limit and a dead-letter queue.
- [ ] Explain per-key ordering and why retries and poison messages interact with it.
- [ ] Compare SQS, RabbitMQ and Kafka, and choose one for a scenario.

## Links

- **Deeper in:** [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md), [8.7 Backpressure and load shedding](../phase-08-apis-and-architecture/07-backpressure-and-load-shedding.md), [8.6 Resilience patterns](../phase-08-apis-and-architecture/06-resilience-patterns.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md)
- **Used in:** [11.6 WhatsApp](../phase-11-design-problems/06-whatsapp.md), [11.8 Web crawler](../phase-11-design-problems/08-web-crawler.md), [11.11 Notification system](../phase-11-design-problems/11-notification-system.md), [11.17 Flash sale](../phase-11-design-problems/17-flash-sale.md), [11.29 LeetCode](../phase-11-design-problems/29-leetcode.md)
- **Next:** [5.12 Pub-sub and Kafka](12-pub-sub-and-kafka.md)
