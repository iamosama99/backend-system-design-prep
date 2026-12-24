# 7.7 Distributed Transactions

## Quick Reference

| | |
|---|---|
| The problem | One business action changes data owned by several databases or services, and must not end half done |
| Two-phase commit (2PC) | A coordinator asks every participant to prepare, then tells all to commit or all to abort. Atomic, but participants block holding locks if the coordinator fails mid-protocol |
| Saga | A sequence of local transactions; if a step fails, earlier steps are undone by compensating actions. No locks across services, but no isolation: in-between states are visible |
| Try-confirm-cancel (TCC) | Each service reserves (try), then the reservation is confirmed or cancelled. Reservations expire on their own, so nothing blocks forever |
| Biggest trap | 2PC across services owned by different teams: a slow or failed participant holds locks in everyone's database, and every service's availability now depends on all the others |

## What Is This?

A distributed transaction is a single logical operation that changes data in more than one place: several databases, several shards, or several services, each with its own storage. The goal is the same as a local transaction's atomicity (6.5): either every change happens or none does.

Placing an order might need to:

1. reserve stock in the inventory service,
2. charge the card through the payment service,
3. create the order in the order service,
4. schedule a delivery in the shipping service.

Each service has its own database. If the charge succeeds and the order creation fails, the customer has paid for nothing; if inventory is reserved and the charge fails, stock is stuck. Something has to make the whole thing end in a consistent state.

There are three main approaches: **two-phase commit**, which gives real atomicity by having everyone agree before anyone commits; **sagas**, which commit each step locally and undo with compensations if a later step fails; and **try-confirm-cancel**, a reservation-based middle ground.

## Why Does It Exist?

Within one database, a transaction makes several changes atomic for free. That stops working as soon as data is split:

- **Sharding (6.8):** a transfer between two accounts on different shards touches two databases.
- **Microservices (8.4):** each service owns its database, and no service may write to another's tables, so a business action that spans services spans databases.
- **External systems:** a payment provider, an email service or a partner API can't join your database transaction at all.

And the network makes it hard (2.9): any message can be lost or delayed, any participant can crash between steps, and a participant can't tell whether a silent peer has crashed or is slow. Without a protocol, failures leave some changes applied and others not.

The first question to ask is whether a distributed transaction is needed at all:

- **Can the boundary move?** If the data that must change together lives in one service and one database, a local transaction does it. Many "distributed transaction" problems are service boundaries drawn in the wrong place.
- **Is it really "update my database and tell others"?** That's the most common case, and it's solved by the transactional outbox (8.9): write the change and an outgoing event in one local transaction, and publish the event afterwards. No distributed protocol needed.
- **Can the other side be eventually consistent?** Many cross-service effects (send a confirmation email, update analytics, award loyalty points) only need to happen reliably, not atomically. At-least-once events with idempotent consumers (7.6) are enough.

What's left, where several services must all succeed or all be undone, is where 2PC, sagas and TCC come in.

**Check yourself:** An order service saves an order and then publishes an `OrderPlaced` event to Kafka. Sometimes the save succeeds and the publish fails. Is this a distributed transaction problem, and what's the standard fix?

## How It Works

### Two-phase commit

One node is the **coordinator** (often the application's transaction manager, or one of the databases). The others are **participants**.

**Phase 1, prepare:**

1. The coordinator sends `prepare` to every participant.
2. Each participant does all the work of the transaction, checks constraints, takes and keeps its locks, and writes a durable **prepare record** to its log. It then votes **yes** (it promises it can commit, whatever happens, even after a crash) or **no**.

**Phase 2, commit or abort:**

3. If every participant voted yes, the coordinator writes **commit** to its own durable log. That write is the moment the transaction is decided. If anyone voted no or didn't answer, it decides **abort**.
4. The coordinator sends the decision to every participant and retries until each acknowledges. Participants apply it and release their locks.

```mermaid
sequenceDiagram
  participant C as Coordinator
  participant A as Participant A (orders DB)
  participant B as Participant B (inventory DB)
  C->>A: prepare
  C->>B: prepare
  Note over A: do work, lock rows, fsync prepare record
  Note over B: do work, lock rows, fsync prepare record
  A-->>C: yes
  B-->>C: yes
  Note over C: fsync decision: COMMIT
  C--xA: commit (coordinator crashes before sending)
  Note over A,B: Both voted yes. Neither may commit or abort alone. Locks held until the coordinator recovers.
```

The key property is the promise in step 2: once a participant votes yes, it has given up the right to decide on its own. It must wait for the coordinator. That's what makes 2PC atomic, and it's also its central weakness.

**The blocking problem.** If the coordinator crashes after participants voted yes but before they learn the decision, they are **in doubt**. They can't commit (maybe another participant voted no and the decision was abort) and they can't abort (maybe the coordinator already decided commit and some participants have committed). So they wait, holding their locks, until the coordinator comes back and reads its log. Meanwhile every other transaction that touches those rows waits too. A participant that becomes unreachable during prepare likewise stalls the whole transaction until a timeout aborts it.

Other costs:

- **Latency:** two round trips to every participant and several forced disk writes (each participant's prepare and commit, the coordinator's decision), with locks held for all of it.
- **Availability:** the transaction needs every participant to be up. Five participants each available 99.9% of the time give a transaction that can complete only about 99.5% of the time.
- **Support:** every participant must implement the prepare step (the XA standard). Many systems don't (most message brokers, NoSQL stores, any HTTP API). Postgres supports it with `PREPARE TRANSACTION`, but it's disabled by default (`max_prepared_transactions = 0`), and a forgotten prepared transaction holds locks and blocks vacuum indefinitely.
- **Coupling:** every participant's locks, latency and outages affect every other participant.

**Three-phase commit** adds a phase to avoid blocking when nodes only crash, but it assumes bounded network delays and can produce inconsistent outcomes under a partition, so it isn't used in practice.

2PC is not consensus. It needs a yes from **every** participant, because each holds a different part of the data, while consensus needs only a majority, because every node holds the same log. That's why the two are combined in practice rather than one replacing the other.

**Where 2PC works well:** inside a single distributed database. Spanner, CockroachDB and YugabyteDB use 2PC across their shards, but each participant and the coordinator are themselves replicated by consensus (7.4). A "crashed coordinator" becomes a leader failover within its replica group, which takes seconds, and the decision record survives in the replicated log, so participants are never stuck indefinitely. Kafka's transactions also use a 2PC-style protocol with a replicated transaction coordinator. The engineering team that owns the database owns both sides of the protocol.

### Sagas

A **saga** (Garcia-Molina and Salem, 1987) splits the action into a sequence of **local transactions**, each committed immediately in its own service. For each step that might need undoing, there's a **compensating transaction** that semantically reverses it. If a step fails, the saga runs the compensations for the steps already completed, in reverse order.

```mermaid
flowchart LR
  T1[Step 1: create order as PENDING] --> T2[Step 2: reserve inventory]
  T2 --> T3[Step 3: authorize payment]
  T3 --> T4[Step 4: confirm order, the pivot]
  T4 --> T5[Step 5: capture payment, schedule shipping]
  T3 -.->|payment declined| C2[Release inventory]
  C2 -.-> C1[Mark order CANCELLED]
```

Compensation is not rollback. The original local transaction committed, and other transactions may have seen and used its result. A compensation is a new forward action with the opposite business meaning: a refund for a charge, a release for a reservation, a cancellation notice for a confirmation. Some actions can't be compensated at all (an email sent, a package shipped), which shapes how steps are ordered.

**Ordering steps.** A useful classification:

- **Compensatable steps** can be undone: create an order in `PENDING`, reserve stock, authorize (not capture) a card payment.
- **The pivot step** is the point of no return: once it succeeds, the saga will complete. Confirming the order is a typical pivot.
- **Retriable steps** come after the pivot and must eventually succeed, so they're retried until they do: capturing the payment, scheduling shipping, sending the confirmation email.

Put steps that are likely to fail (payment authorization, stock checks) early, while everything is still compensatable, and irreversible effects after the pivot.

**Choreography versus orchestration.**

- **Choreography:** no central controller. Each service listens for events and reacts: the order service emits `OrderCreated`; inventory reserves stock and emits `StockReserved`; payment authorizes and emits `PaymentAuthorized` or `PaymentFailed`; inventory listens for `PaymentFailed` and releases stock. Simple for two or three steps and loosely coupled. But the flow exists only implicitly across services, so it's hard to see, change or answer "what state is order 123 in?", and services start depending on each other's events in cycles.
- **Orchestration:** an **orchestrator** (often in the service that owns the business action, or a workflow engine) holds the saga's state machine. It sends commands to each service, waits for replies, decides the next step, and runs compensations on failure. The flow is in one place, as are timeouts, retries and monitoring. The orchestrator must persist its state durably so a restart resumes where it left off. Workflow engines such as Temporal, AWS Step Functions, Camunda and Netflix Conductor provide this.

Choreography suits short sagas with few participants; orchestration suits anything longer or anything with branching, timeouts or human steps.

```typescript
type Step = {
  name: string;
  run: (ctx: OrderCtx) => Promise<void>;         // idempotent: keyed by orderId + step name
  compensate?: (ctx: OrderCtx) => Promise<void>; // idempotent, a no-op if the step never took effect, must eventually succeed
};

const PIVOT = 3; // index of confirmOrder: after it succeeds, the saga only moves forward
const placeOrder: Step[] = [
  { name: "createOrder", run: (c) => orders.createPending(c.orderId, c.items), compensate: (c) => orders.markCancelled(c.orderId) },
  { name: "reserveInventory", run: (c) => inventory.reserve(c.orderId, c.items), compensate: (c) => inventory.release(c.orderId) },
  { name: "authorizePayment", run: (c) => payments.authorize(c.orderId, c.total), compensate: (c) => payments.voidAuth(c.orderId) },
  { name: "confirmOrder", run: (c) => orders.markConfirmed(c.orderId) },
  { name: "capturePayment", run: (c) => payments.capture(c.orderId) },
  { name: "scheduleShipping", run: (c) => shipping.schedule(c.orderId) },
];

async function runSaga(sagaId: string, steps: Step[], ctx: OrderCtx) {
  const state = await sagaStore.load(sagaId); // durable, so a restarted orchestrator resumes here
  for (let i = state.completedSteps; i < steps.length; i++) {
    try {
      await withRetries(() => steps[i].run(ctx), { attempts: 5 });
      await sagaStore.markCompleted(sagaId, i + 1);
    } catch (err) {
      if (i > PIVOT) {
        await sagaStore.markStuck(sagaId, steps[i].name); // past the pivot: keep retrying later, alert
        return;
      }
      await sagaStore.markCompensating(sagaId);
      // Start at the failed step itself: a timeout is an unknown outcome, so it may have taken effect.
      for (let j = i; j >= 0; j--) {
        const undo = steps[j].compensate;
        // Compensations are retried with backoff until they succeed; after N attempts, page someone.
        if (undo) await retryUntilSuccess(() => undo(ctx), { alertAfter: 10 });
      }
      await sagaStore.markFailed(sagaId);
      return;
    }
  }
}
```

A production orchestrator also resumes an interrupted compensation after a restart, and records each step's outcome rather than just a counter; workflow engines handle that bookkeeping.

### Making sagas reliable

Each step is a message to a service and a reply back, delivered at least once (7.6). So:

- **Every step and every compensation must be idempotent,** keyed by the saga ID and step name. A retried "reserve stock for order 123" must not reserve twice; a retried "refund order 123" must not refund twice.
- **Each service updates its state and emits its event atomically,** using the outbox pattern (8.9), so a step can't commit without the saga hearing about it.
- **Compensations must be retried until they succeed.** A compensation that fails once and is forgotten leaves the system inconsistent permanently: stock reserved for a cancelled order, money taken for nothing. Retry with backoff, alert when retries pile up, and send what can't be resolved automatically to a queue for manual handling.
- **Design compensations that can't fail for business reasons.** Releasing a reservation should always be allowed. A refund can fail (the card was closed), so the fallback (store credit, a manual payout) must be decided in advance.
- **Handle timeouts as unknown outcomes.** If the payment step times out, the payment may or may not have happened. Query its status, or retry with the same idempotency key, before deciding to compensate.

### The missing isolation

A saga is atomic in the end (everything completes or everything is compensated) but not isolated: each local transaction commits immediately, so other transactions and users see the intermediate states. Stock appears reserved for an order that will be cancelled; a customer sees a charge that will be refunded; a second saga reads a balance that the first will compensate.

Ways to handle it, from the literature on sagas and from practice:

- **Semantic locks:** mark records as in progress (`status = PENDING`) and have other operations respect that: don't ship a pending order, don't count pending reservations as sold, or don't let a second saga touch a record in progress.
- **Show the state honestly in the product:** "Processing your order" rather than "Order confirmed" until the pivot completes; send the confirmation email only after it. Users tolerate "pending"; they don't tolerate "confirmed" followed by "cancelled".
- **Order steps to minimize visible damage:** authorize a card (a hold, invisible to most users and released automatically) rather than charging and refunding; reserve before charging.
- **Commutative updates:** design changes so their order doesn't matter (debits and credits to a ledger), so interleaving sagas don't conflict.
- **Reread before acting:** a step checks that the data it depends on hasn't changed (a version check) and fails, triggering compensation, if it has.

### Try-confirm-cancel

**TCC** applies the reservation idea to every participant:

1. **Try:** each service checks that the action is possible and **reserves** the resources, with an expiry: hold the seat, put a hold on the funds, reserve the stock. Nothing is final.
2. **Confirm:** if every try succeeded, the coordinator confirms each reservation, making it permanent. Confirm must succeed if try did, and is retried until it does.
3. **Cancel:** if any try failed, the coordinator cancels the others, releasing their reservations.

It's two-phase commit at the business level, with one crucial difference: reservations **expire**. If the coordinator disappears, holds time out and resources come back on their own, so nothing blocks indefinitely and no database locks are held across services. Card payments already work this way: authorization is the try, capture is the confirm, voiding the authorization is the cancel.

Two edge cases every participant must handle, since messages can be reordered or lost:

- **A cancel arriving for a try that never arrived** (the try was lost or delayed): record the cancel and return success.
- **A try arriving after its cancel**: reject it, or it would create a reservation that nothing will ever confirm or cancel (beyond its expiry).

Compared with a saga, TCC gives better isolation (reserved resources are visibly held, not sold) and fewer user-visible reversals, but every participant must implement three operations and reservation semantics.

### Choosing

| Situation | Approach |
|---|---|
| Data can live in one database | A local transaction; move the boundary |
| Update the database and notify others | Transactional outbox and idempotent consumers (8.9, 7.6) |
| Multiple shards of one distributed database | The database's own transactions (2PC over consensus groups) |
| Several services, one team, short-lived, all support XA | 2PC is possible, but think hard about blocking and coupling |
| Several services owned by different teams, or external APIs | Saga, usually orchestrated |
| Scarce resources that should be held, not sold and refunded | TCC or a saga whose early steps are reservations |
| Long-running, multi-step business processes (hours or days) | Orchestrated saga on a workflow engine (10.8) |

**Check yourself:** In a hotel booking saga, the room is reserved, the card is charged, and then the loyalty service fails to record the booking. Should the saga compensate the charge and the room? What would you change about the step order?

## Trade-offs

- **2PC:** real atomicity and isolation (locks are held until commit), with no compensation logic to write. Costs: blocking if the coordinator fails, locks held across network round trips, availability limited by the least available participant, and every participant must support prepare. Good inside a database that replicates its coordinator; poor across independent services.
- **Sagas:** no cross-service locks, each service stays independent, and they work with any system that has a local transaction and an API. Costs: no isolation, so in-between states are visible; compensation logic for every step; compensations must be idempotent and retried; and some actions can't be undone.
- **Choreography vs orchestration:** choreography has no central component and suits short flows, but the flow is implicit and hard to change or monitor. Orchestration makes the flow explicit and testable, at the cost of a component that must be durable and highly available.
- **TCC:** better isolation through reservations, and no indefinite blocking because reservations expire. Costs: every participant implements try, confirm and cancel, plus the reordering edge cases, and reserved resources are unavailable to others while held.

## Numbers to Know

- 2PC: two round trips to every participant, plus at least one forced disk write per participant per phase and one for the coordinator's decision; locks held throughout.
- Availability of a transaction across k participants is roughly the product of their availabilities: five at 99.9% gives about 99.5%.
- Postgres: `max_prepared_transactions` defaults to 0, so 2PC is off until enabled.
- Typical reservation holds: seats and stock for checkout, about 10–15 minutes; card authorizations stay valid for days, depending on the card network.
- AWS Step Functions standard workflows can run for up to a year; workflow engines like Temporal support sagas that last days or months.

## Gotchas

- **Two-phase commit across services owned by different teams.** Every participant holds locks while waiting for the slowest one, a coordinator failure blocks all of them, and each service's availability now depends on every other. Most services can't prepare anyway. Use a saga or TCC, or move the boundary so the data lives together.
- **Compensations that can themselves fail and aren't retried.** A refund call that fails once and is dropped leaves the customer charged for a cancelled order. Make compensations idempotent, retry them with backoff until they succeed, alert on stuck sagas, and route unresolvable cases to manual handling.
- **Ignoring the in-between states users can see.** Saga steps commit immediately, so users and other transactions see reserved stock, pending charges and orders that will be cancelled. Use pending states, semantic locks, and product wording that matches reality; send confirmations only after the pivot.
- **Treating a timed-out step as failed** and compensating something that actually succeeded, or never compensating something that did.
- **Publishing events outside the local transaction,** so a step commits without the saga ever hearing about it. Use an outbox.
- **Irreversible steps early in the saga** (sending an email, shipping), before steps that commonly fail.

**Check yourself:** A saga's refund step has been failing for six hours because the payment provider rejects refunds to closed cards. What should the system have done, and what should have been designed in advance?

## Interview Questions

**Q (High): Why not use two-phase commit across the order, payment and inventory services?**

Answer: 2PC makes every participant hold its locks from prepare until the coordinator's decision arrives. If the coordinator fails in between, they're stuck in doubt, holding locks, until it recovers, which blocks other transactions in each service's database. Every service's latency and availability becomes coupled to every other's: one slow service slows everyone, and the transaction succeeds only if all are up. Most services and external APIs can't take part anyway: a payment provider or a message broker doesn't expose a prepare step. And with services owned by different teams, nobody owns the whole protocol. Use a saga with compensations, TCC for resources that should be reserved, or redraw boundaries so data that must change atomically lives in one database.

The trap: two-phase commit across services owned by different teams.

**Q (High): Explain two-phase commit and its blocking problem.**

Answer: In phase one, the coordinator asks each participant to prepare: do the work, keep the locks, write a durable prepare record, and vote yes or no. A yes vote is a promise to commit if told to, even after a crash, so the participant can no longer decide on its own. In phase two, the coordinator durably records commit if all voted yes, or abort otherwise, and tells every participant, retrying until each acknowledges. Blocking: if the coordinator crashes after the votes but before participants learn the decision, they can neither commit (another may have voted no) nor abort (the coordinator may have committed and told someone), so they hold their locks until the coordinator recovers. Databases like Spanner avoid indefinite blocking by replicating the coordinator with consensus.

The trap: saying a participant can time out and abort after voting yes. That breaks atomicity.

**Q (High): Design a saga for placing an order. What happens when payment fails after inventory was reserved?**

Answer: Orchestrated by the order service: create the order as `PENDING`; reserve stock in inventory; authorize the payment (a hold, not a capture); on success, confirm the order (the pivot); then capture the payment and schedule shipping, retried until they succeed. If authorization fails, the orchestrator runs compensations in reverse: release the reservation, mark the order `CANCELLED`, notify the user. Each step and compensation is idempotent, keyed by order ID and step; each service updates its data and emits its reply through an outbox; the orchestrator persists its state so it resumes after a crash. Reversible, likely-to-fail steps come first; irreversible ones come after the pivot.

The trap: charging the card before reserving stock, so a stock failure means a refund the customer sees.

**Q (High): The refund that compensates a failed order keeps failing. What should happen?**

Answer: The compensation must not be dropped. Retry it with exponential backoff, since many failures are transient; it must be idempotent, keyed by the order, so retries never refund twice. Track the saga as stuck and alert when compensations have been failing beyond a threshold. For failures that can't succeed on retry (the card was closed), fall back to a business process decided in advance, such as store credit or a manual payout, through a queue that operations staff work through. Design compensations to be as unlikely to fail as possible (releasing a reservation always succeeds), and prefer reversible actions such as authorizations over captures before the pivot.

The trap: compensations that can themselves fail and aren't retried, leaving the system permanently inconsistent.

**Q (High): During a saga, what do users and other transactions see?**

Answer: Every intermediate state, because each step commits immediately. Stock looks reserved for an order that may be cancelled, a pending charge appears on the customer's card, and another saga may read a balance that's about to be compensated. Handle it explicitly: keep records in pending states and make other operations respect them (semantic locks); show "processing" in the product and send the confirmation only after the pivot; use holds and authorizations instead of charges and refunds; order steps so the visible damage of a rollback is smallest; and have steps recheck versions before acting on data another saga might change.

The trap: ignoring the in-between states users can see, and sending "Order confirmed" before the saga has passed its pivot.

**Q (Medium): Choreography or orchestration?**

Answer: In choreography, services react to each other's events with no central controller: loosely coupled and fine for two or three steps, but the flow is spread across services, hard to see and change, hard to query ("what state is this order in?"), and prone to cyclic event dependencies. In orchestration, one component holds the state machine, sends commands, handles replies, timeouts and compensations, and persists progress; the flow is explicit, testable and monitorable, at the cost of a component that must be durable and available. Workflow engines such as Temporal or Step Functions provide the durable state. I'd orchestrate anything longer than a few steps or with branching and timeouts.

The trap: choosing choreography for a long flow, then finding no single place knows the saga's state.

**Q (Medium): How does try-confirm-cancel differ from a saga?**

Answer: In TCC, every participant first reserves resources (try) with an expiry; only if all tries succeed are the reservations confirmed, otherwise they're cancelled. Nothing is final until confirm, so other users see held resources rather than sold-then-refunded ones, which gives better isolation than a saga. Unlike 2PC, there are no database locks across services, and reservations expire if the coordinator vanishes, so nothing blocks indefinitely. The cost: every participant must implement try, confirm and cancel, handle a cancel that arrives before its try, and reject a try that arrives after its cancel. Card authorization and capture is a familiar TCC.

The trap: describing TCC without expiring reservations, which reintroduces 2PC's blocking.

**Q (Low): Spanner and CockroachDB use two-phase commit. Why doesn't it block for them?**

Answer: Their participants and coordinator aren't single machines: each is a consensus group (Paxos in Spanner, Raft in CockroachDB) replicated across several nodes. The prepare records and the commit decision are written to replicated logs, so if the coordinator's leader crashes, another replica becomes leader within seconds with the decision intact, and in-doubt participants learn the outcome. The classic blocking case, a single coordinator dying with the decision only in its head or local disk, can't happen. It still costs extra round trips and holds locks during the protocol, which is why these databases optimize it (CockroachDB's parallel commits) and encourage keeping related data in one range.

The trap: concluding that 2PC is fine across microservices because Spanner uses it. Spanner owns and replicates both sides of the protocol.

## Self-Assessment

- [ ] Say when a distributed transaction can be avoided by moving a boundary, using an outbox, or accepting eventual consistency.
- [ ] Walk through 2PC, including the prepare promise and why a coordinator failure blocks participants.
- [ ] Design an orchestrated saga with compensatable, pivot and retriable steps, in a sensible order.
- [ ] Explain how to make steps and compensations reliable: idempotency, outbox, retries, manual fallback.
- [ ] Explain the isolation a saga lacks and the countermeasures for it.
- [ ] Compare 2PC, sagas and TCC, and pick one for a given scenario.

## Links

- **Builds on:** [6.5 Transactions and isolation levels](../phase-06-databases/05-transactions-and-isolation-levels.md), [7.6 Idempotency and delivery guarantees](06-idempotency-and-delivery-guarantees.md)
- **Deeper in:** [10.8 Long-running and multi-step jobs](../phase-10-scaling-patterns/08-long-running-jobs.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [8.4 Monolith vs microservices](../phase-08-apis-and-architecture/04-monolith-vs-microservices.md)
- **Used in:** [11.14 Food delivery](../phase-11-design-problems/14-food-delivery.md), [11.24 Payment system](../phase-11-design-problems/24-payment-system.md)
- **Next:** [7.8 Probabilistic data structures](08-probabilistic-data-structures.md)
