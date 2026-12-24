# 7.6 Idempotency and Delivery Guarantees

## Quick Reference

| | |
|---|---|
| At-most-once | Send once, never retry. Nothing duplicated, but messages can be lost. Fine for metrics samples and best-effort notifications |
| At-least-once | Retry until acknowledged. Nothing lost, but duplicates happen. The default for queues, webhooks and any retried API call |
| "Exactly-once" | Not achievable as delivery. Achieved as effect: at-least-once delivery plus idempotent processing, often called effectively-once |
| Idempotency key | A client-chosen ID per intended operation; the server stores it with the result in the same transaction as the work, and replays the stored response on retries |
| Biggest trap | Promising exactly-once delivery, or recording the idempotency key after doing the work, so a crash in between causes a duplicate |

## What Is This?

An operation is **idempotent** if doing it several times has the same effect as doing it once. Setting a user's email to `a@b.com` is idempotent; adding $10 to a balance is not.

**Delivery guarantees** describe what a messaging system or RPC layer promises when messages or calls can be lost or repeated:

- **At-most-once:** each message is delivered zero or one times.
- **At-least-once:** each message is delivered one or more times.
- **Exactly-once:** each message is delivered exactly one time. Over an unreliable network this is impossible as a delivery property, and what systems actually offer is **effectively-once**: duplicates may arrive, but their effect is applied once.

The two ideas meet because the only practical way to get "exactly once" behavior is at-least-once delivery, which never loses anything, combined with idempotent handling, which makes duplicates harmless.

## Why Does It Exist?

Because a sender can't tell a lost request from a lost reply.

A client calls `POST /payments` and gets no answer within its timeout. There are three possibilities: the request never arrived; it arrived and the server crashed before finishing; or the server finished and charged the card, and the reply was lost on the way back. From the client's side, all three look identical (2.5, 2.9).

```mermaid
sequenceDiagram
  participant C as Client
  participant S as Payment service
  C->>S: POST /payments (charge $50)
  Note over S: charges the card
  S--xC: 201 Created (lost: timeout, dropped connection)
  Note over C: no reply. Failed or not?
  C->>S: POST /payments (retry)
  Note over S: charges the card again
  S-->>C: 201 Created
```

The client has two choices, and both are bad without help:

- **Don't retry** (at-most-once): in the first two cases, the payment never happens.
- **Retry** (at-least-once): in the third case, the customer is charged twice.

The same applies everywhere a component retries: a queue redelivers a message whose acknowledgment was lost (5.11), a webhook sender retries after a timeout, a load balancer retries a request on another server, a user double-clicks "Pay". Duplicates are not an edge case; in any system with retries they are routine.

Idempotency makes retrying safe. If the server recognizes the second request as a repeat of the first and returns the first result without charging again, the client can retry freely, and "retry until it works" gives exactly one charge.

**Check yourself:** A consumer reads a message, processes it, then acknowledges it. Where can a crash happen to cause a duplicate, and where to cause a loss? What if it acknowledges first and processes second?

## How It Works

### The three guarantees, mechanically

Where the acknowledgment happens relative to the work decides the guarantee:

| Guarantee | Consumer does | Crash between the two steps | Used for |
|---|---|---|---|
| At-most-once | Acknowledge (or commit offset), then process | Message acknowledged but never processed: lost | Metrics samples, logs where gaps are fine, real-time position updates that are superseded seconds later |
| At-least-once | Process, then acknowledge | Message processed but not acknowledged: redelivered and processed again | Almost everything: orders, emails, payments, events |
| Effectively-once | Process and record "done" atomically, then acknowledge | Redelivered, recognized as done, skipped | Anything where a duplicate effect does harm |

Why exactly-once **delivery** is impossible: for the receiver to process a message once and the sender to know it, the sender needs confirmation. That confirmation can be lost, so the sender must either retry (risking a duplicate) or not (risking a loss). Adding more acknowledgments only moves the problem; this is the two generals problem. What can be made exactly-once is the **effect**, by making the receiver remember what it has already done.

When a system advertises exactly-once, find out the boundary. Kafka's exactly-once semantics, for example, covers a consume-transform-produce loop within Kafka: the producer's idempotence stops retried sends from duplicating records, and transactions commit output records together with the consumed offsets. A consumer that writes to a database or calls an external API is outside that boundary and still needs its own idempotency (5.12).

### Naturally idempotent operations

Some operations are idempotent by their nature, and it's worth designing for them first:

| Idempotent | Not idempotent | Idempotent rewrite |
|---|---|---|
| `SET status = 'shipped' WHERE id = 7` | `INSERT INTO orders ...` (new row each time) | Insert with a client-chosen order ID and a unique constraint; on conflict, return the existing order |
| `PUT /users/7/email` with a full value | `balance = balance + 10` | `INSERT INTO ledger (entry_id, amount)` with a unique `entry_id`; the balance is the sum |
| `DELETE /carts/7/items/3` | Append "item added" to a list | Store items in a set keyed by item ID |
| Upsert by natural key | Send an email | Record "email for reminder 42 sent" in the same transaction as queuing it, and check before sending |
| State transition with a guard: `UPDATE orders SET status = 'paid' WHERE id = 7 AND status = 'pending'` | "Advance to the next step" | Name the target state explicitly |

The general technique: turn relative operations ("add 10", "create a new one", "next step") into absolute ones keyed by an identifier for the intent ("ledger entry X of 10", "order with ID Y", "set to state Z if in state W"). HTTP builds this into its methods: GET, PUT and DELETE are defined as idempotent, and POST isn't (2.3, 8.1).

### Idempotency keys

When an operation can't be made naturally idempotent, typically "create something" or "call an external system", the client attaches an **idempotency key**: a unique ID (a UUID) for this intended operation, generated **once** per user intent and reused on every retry of that intent. HTTP APIs usually send it as an `Idempotency-Key` header, as Stripe and others do, and an IETF draft standardizes the header.

The server's job:

1. Look up the key (scoped to the client or account, so one customer's key can't collide with, or reveal, another's).
2. **New key:** do the work, and store the key together with the response, **in the same transaction as the work**.
3. **Known key, completed:** don't do the work again; return the stored response, the same status code and body as the first time.
4. **Known key, still in progress** (a concurrent duplicate, such as a double-click): return 409 Conflict and let the client retry shortly, or wait for the first to finish.
5. **Known key, different request body:** the client reused a key for a different operation, which is a bug; return 422 rather than guessing.

```mermaid
flowchart TD
  R[Request with Idempotency-Key] --> L{Key seen for this client?}
  L -->|No| W[Do the work and store key + response in one transaction]
  W --> RESP[Return response]
  L -->|Yes, done| H{Same request body?}
  H -->|Yes| REPLAY[Return the stored response]
  H -->|No| E422[422: key reused for a different request]
  L -->|Yes, in progress| E409[409: retry shortly]
```

When the work is a local database change, the whole thing is one transaction:

```typescript
// Effect, idempotency record and stored response commit together, or not at all.
async function createOrder(req: Request, res: Response) {
  const key = req.header("Idempotency-Key");
  if (!key) return res.status(400).json({ error: "Idempotency-Key header required" });
  const clientId = req.user.id;
  const requestHash = sha256(canonicalJson(req.body)); // stable key order, so an identical retry hashes the same

  const result = await db.transaction(async (tx) => {
    const ins = await tx.query(
      `INSERT INTO idempotency_keys (client_id, key, request_hash) VALUES ($1, $2, $3)
       ON CONFLICT (client_id, key) DO NOTHING`,
      [clientId, key, requestHash],
    );
    if (ins.rowCount === 0) {
      // An earlier attempt committed (a concurrent one is waited for by the insert). Replay it.
      const { rows: [prev] } = await tx.query(
        `SELECT request_hash, response_status, response_body FROM idempotency_keys
         WHERE client_id = $1 AND key = $2`,
        [clientId, key],
      );
      if (prev.request_hash !== requestHash) {
        return { status: 422, body: { error: "Idempotency-Key reused with a different request" } };
      }
      return { status: prev.response_status, body: prev.response_body };
    }

    const order = await insertOrder(tx, clientId, req.body); // the actual work
    const response = { status: 201, body: { orderId: order.id, total: order.total } };
    await tx.query(
      `UPDATE idempotency_keys SET response_status = $3, response_body = $4
       WHERE client_id = $1 AND key = $2`,
      [clientId, key, response.status, response.body],
    );
    return response;
  });

  res.status(result.status).json(result.body);
}
```

In Postgres, a second transaction inserting the same key waits for the first to commit or roll back, then either sees the committed row (and replays its response) or proceeds (if the first rolled back). The key can't be recorded without the work, or the work without the key.

### Why the order of steps matters

The two tempting orderings are both wrong:

- **Work first, then record the key** (in a separate step): a crash after the work and before recording leaves no trace of the key. The retry finds nothing and does the work again: the duplicate the key existed to prevent.
- **Record the key first** (committed separately), **then work:** a crash after recording but before the work leaves the key marked, so the retry is told "already done" and the work never happens: a loss.

Only "both in one atomic step" is correct when the work is in the same database. When it isn't (charging a card through a payment provider, sending an email), there's no shared transaction, so break the operation into recoverable steps:

1. **Transaction 1:** insert the key with status `started` and a lease expiry (say 60 seconds), and create a local `payment` row in state `pending`.
2. **External call:** call the provider, passing an idempotency key derived from our key or the payment ID. The provider deduplicates on its side.
3. **Transaction 2:** record the provider's result on the payment row, store the response, mark the key `done`.

If the process crashes after step 2 and before step 3, the key stays `started`. A retry within the lease gets 409; once the lease has expired, the retry (or a background recovery job that looks for expired `started` keys) takes the key over with a conditional update on the lease, so two retries can't both resume it, repeats step 2 with the **same** provider key, gets the original result back instead of a second charge, and completes step 3. Every step is either atomic or safe to repeat. This depends on the downstream service supporting idempotency keys; when it doesn't, record intent before the call and reconcile against the provider's records afterwards.

### Storing the response, not just the key

The retry has to receive what the first attempt would have returned. If the server stores only the key and answers retries with "409 duplicate request" or an empty 200, the client can't tell whether its order exists or what its ID is. A retry is exactly the situation where the client missed the first response, so it needs it most. Store the status code and body (or enough to rebuild them, such as the created resource's ID) with the key.

What to store and what not to:

- Store the final outcome of requests that actually executed, including business failures such as "card declined". Retrying a declined charge with the same key shouldn't silently charge on a second attempt; a new attempt should use a new key.
- Don't store anything for requests rejected before any work was done (invalid input, rate limited, a concurrent request still in progress), so the client can fix the problem and retry with the same key.

### Idempotent consumers

A message consumer under at-least-once delivery gets the same treatment, with the message ID (or a business key inside the message) as the idempotency key. The dedup record is written in the same database transaction as the message's effect, and the message is acknowledged only after that commits (5.11 shows the code). Alternatives that avoid a separate dedup table:

- **Store the consumed position with the effect.** A consumer that writes to a database stores the Kafka offset for each partition in the same transaction as the results; on restart, it resumes from the stored offset rather than Kafka's committed one. Duplicates are impossible because the position and effect can't disagree.
- **Version checks.** Each event carries the entity's version or sequence number; the consumer applies it only if it's newer than what it has (`WHERE version < $incoming`). Duplicates and older events are ignored, which also handles some reordering.
- **Naturally idempotent effects:** upserts by key, setting absolute values.

### Deduplication windows

Keys can't be kept forever: at 1,000 writes per second, a day of idempotency records is 86 million rows. So every dedup mechanism has a **window**, and a duplicate arriving after it will be processed again:

- Stripe keeps idempotency keys for at least 24 hours.
- Amazon SQS FIFO queues drop messages with a repeated deduplication ID only within a 5-minute interval.
- Kafka's idempotent producer (on by default since Kafka 3.0) deduplicates retried sends by producer ID and sequence number, but only within one producer session; a restarted producer gets a new ID unless it's configured as transactional.

The window must be longer than the longest time anything might retry: client retry policies, queue redrive from a dead-letter queue (which can be days later), and manual replays. For effects that must never repeat, back the window with a permanent business-level constraint: a unique index on `order_id` in the payments table never expires. Partitioning the dedup table by day makes expiry a cheap drop of old partitions rather than a large delete.

**Check yourself:** A mobile app generates a new idempotency key each time it retries a failed payment request. What protection does that give, and where should the key be generated instead?

## Trade-offs

- **At-most-once vs at-least-once:** at-most-once is simple and never duplicates, but loses messages whenever anything fails; acceptable only when a lost message doesn't matter. At-least-once never loses but requires every consumer to tolerate duplicates.
- **Natural idempotency vs keys:** designing operations to be idempotent (absolute values, client-chosen IDs, guarded state transitions) costs nothing at runtime and has no window. Idempotency keys work for any operation, but need storage, a retention policy and careful transaction boundaries.
- **Dedup window length:** longer windows catch more late duplicates and cost more storage and index size; shorter ones are cheap but let late retries through. Pair a modest window with permanent unique constraints on business keys.
- **Dedup table vs storing offsets with the effect:** a dedup table works with any queue and any message order; storing offsets avoids the extra table but requires the effect and offsets in one store and per-partition processing.
- **Effectively-once inside a platform (Kafka transactions, Flink checkpoints) vs in your own code:** platform features handle the internal pipeline efficiently but stop at the platform's boundary; side effects outside it still need application idempotency.

## Numbers to Know

- Stripe idempotency keys: kept for at least 24 hours.
- Amazon SQS FIFO deduplication interval: 5 minutes.
- Kafka idempotent producer: enabled by default since Kafka 3.0; dedup per producer ID and partition via sequence numbers.
- Dedup storage: requests per second × window. 1,000/s for 24 hours = 86.4 million records; at a few hundred bytes each with stored responses, tens of GB.
- Typical client retry policies: 3–5 attempts with exponential backoff over seconds to a minute; queue redelivery can continue for days via dead-letter redrive.

## Gotchas

- **Promising exactly-once delivery.** A sender can't distinguish a lost request from a lost reply, so delivery is at-most-once or at-least-once. Say "at-least-once delivery with idempotent processing", and name the boundary of any platform's exactly-once feature.
- **Recording the idempotency key after doing the work, so a crash in between causes a duplicate.** Write the key and the effect in one transaction; when the work is external, record a `started` state first and make every step repeatable with the same downstream key.
- **Storing the key but not the original response.** A retry then gets an error or an empty reply instead of what the first attempt returned, and the client can't tell whether the operation happened or find the created resource. Store the status and body with the key.
- **Generating a new key per retry,** which makes every retry look like a new operation. Generate it once per user intent.
- **Keys not scoped to the client,** letting one customer's key collide with, or replay, another customer's response.
- **A dedup window shorter than the retry horizon,** such as a dead-letter redrive days later.
- **Treating "increment" or "append" as safe to retry.**

**Check yourself:** Your service stores idempotency keys in Redis with a 24-hour TTL, separately from the Postgres write that creates the order. Name two failure sequences that produce a duplicate or a lost order.

## Interview Questions

**Q (High): Can your system guarantee exactly-once delivery of messages?**

Answer: Not as delivery. A sender can't distinguish a message that was lost from one that was processed but whose acknowledgment was lost, so it must either retry and risk duplicates (at-least-once) or not retry and risk loss (at-most-once). What we can guarantee is that each message's effect is applied once: deliver at least once and make processing idempotent, by recording a dedup key or the consumed offset in the same transaction as the effect, or by making the effect naturally idempotent. Platform features like Kafka's exactly-once semantics do this for a pipeline inside Kafka, but a consumer that writes to a database or calls an external API still needs its own idempotency.

The trap: promising exactly-once delivery.

**Q (High): Design idempotency for a `POST /payments` endpoint.**

Answer: The client generates an idempotency key once per payment attempt (when the user confirms), sends it in a header, and reuses it on every retry. The server scopes keys per account and stores, with each key, a hash of the request and the response. On a request: if the key is new, insert it as `started`, with a short lease, together with a pending payment row in one transaction; call the payment provider passing a key derived from ours, so the provider deduplicates too; then in a second transaction record the result, store the response and mark the key `done`. A retry with a `done` key gets the stored response; a `started` key whose lease hasn't expired gets 409, and an expired one is taken over (by a conditional update, so only one retry wins) and resumed; a key with a different request hash gets 422. A recovery job completes expired `started` keys by repeating the provider call with the same key. Keys are kept at least 24 hours, and a unique constraint on the payment's business ID backs it permanently.

The trap: having the server generate the key when each request arrives (or the client generate a new one per retry). Every retry then looks like a new payment, and the dedup table never matches.

**Q (High): In what order should the server record the idempotency key and do the work?**

Answer: Atomically together, in one database transaction: insert the key, perform the effect, store the response, commit. If the work happens first and the key is recorded afterwards, a crash between them leaves no record, so the retry repeats the work. If the key is committed first and the work follows separately, a crash between them makes the retry return "already done" for work that never happened. When the work is an external call that can't join the transaction, record a `started` state first, call the external system with its own idempotency key so repeating the call is safe, and record completion afterwards; a retry or recovery job resumes from `started`.

The trap: recording the idempotency key after doing the work, so a crash in between causes a duplicate.

**Q (High): A client retries a request and gets "409: duplicate request". It doesn't know whether its order was created. What's wrong with the design?**

Answer: The server stored the key but not the original response. A retry usually means the client never received the first response, so it needs exactly that response: the order ID, the status, the amount. The server should store the response status and body with the key and replay them on retries, so the retry is indistinguishable from a successful first attempt. 409 is right only while the first request is still in progress, as a signal to retry shortly.

The trap: storing the key but not the original response.

**Q (Medium): How would you make "add 100 points to the user's balance" safe to retry?**

Answer: Make it absolute and keyed rather than relative. Model points as a ledger: each award is a row with a unique ID derived from what caused it (`award:order-123`), and the balance is the sum (or a cached total updated in the same transaction). Inserting the same award twice violates the unique constraint and is ignored, so retries and redelivered events are harmless, with no time window. Checking first (`... WHERE NOT EXISTS (SELECT 1 FROM awards WHERE source = 'order-123')`) isn't enough on its own: under the default READ COMMITTED isolation, two concurrent deliveries can both pass the check and both award, so the unique constraint on the source is what makes it safe. Plain `balance = balance + 100` with a retry policy will eventually double-award.

The trap: retrying a relative update and hoping duplicates are rare.

**Q (Medium): How do you build an idempotent consumer for an at-least-once queue?**

Answer: Pick a dedup key: the message ID, or better a business key in the payload, since a producer that retries may send the same event with a new message ID. In one database transaction, insert the key into a processed-messages table with `ON CONFLICT DO NOTHING`; if it already existed, skip; otherwise apply the effect. Commit, then acknowledge. Alternatives: store the consumed offset in the same transaction as the effect and resume from it, or use version numbers and apply only newer versions. For effects outside the database, pass the key to the downstream service.

The trap: acknowledging before the effect commits (turning it into at-most-once), or checking for the key in one transaction and applying the effect in another.

**Q (Medium): How long should you keep idempotency keys?**

Answer: Longer than anything might retry the operation: client retry policies (seconds to minutes), queue redelivery and dead-letter redrive (possibly days), and manual replays. Commonly 24 hours to 7 days, sized by write rate times window (1,000 writes/s for 24 hours is 86 million records). Expire them cheaply, for example by partitioning the table by day and dropping old partitions. For effects that must never repeat, such as a charge for an order, add a permanent unique constraint on a business key, which has no window at all.

The trap: a dedup window shorter than the retry horizon, so a late redelivery is processed twice.

**Q (Low): Kafka advertises exactly-once semantics. What exactly does it cover?**

Answer: Two things. The idempotent producer attaches a producer ID and per-partition sequence numbers, so the broker discards records duplicated by producer retries within a producer session. Transactions let a consume-transform-produce application write its output records and commit its consumed offsets atomically, and consumers reading with `read_committed` see only committed output. Together, a pipeline that reads from Kafka and writes to Kafka processes each record's effect once, even across failures. It doesn't cover side effects outside Kafka: a consumer that updates a database or sends an email can still do so twice after a crash, and needs idempotency keys or offsets stored with its effect.

The trap: assuming Kafka's exactly-once makes any consumer's side effects exactly-once.

## Self-Assessment

- [ ] Explain at-most-once, at-least-once and effectively-once, and where the acknowledgment sits for each.
- [ ] Explain why exactly-once delivery is impossible and what is achievable instead.
- [ ] Rewrite non-idempotent operations (insert, increment, append) as naturally idempotent ones.
- [ ] Implement an idempotency-key endpoint that stores the key, effect and response atomically, and handles concurrent and mismatched retries.
- [ ] Handle idempotency when the work is an external call, step by step.
- [ ] Choose a dedup window and back it with permanent business-level constraints.

## Links

- **Builds on:** [2.5 RPC and abstractions](../phase-02-fundamentals/05-rpc-and-abstractions.md), [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md)
- **Deeper in:** [7.7 Distributed transactions](07-distributed-transactions.md), [8.1 REST API design](../phase-08-apis-and-architecture/01-rest-api-design.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md)
- **Used in:** [11.11 Notification system](../phase-11-design-problems/11-notification-system.md), [11.16 Hotel booking](../phase-11-design-problems/16-hotel-booking.md), [11.24 Payment system](../phase-11-design-problems/24-payment-system.md), [11.25 Ad click aggregator](../phase-11-design-problems/25-ad-click-aggregator.md)
- **Next:** [7.7 Distributed transactions](07-distributed-transactions.md)
