# 8.8 Event-Driven Architecture

## Quick Reference

| | |
|---|---|
| Event vs command | An event states a fact that already happened (`OrderPlaced`), for anyone to react to. A command asks one specific receiver to do something (`ChargeCard`), and can be refused |
| Choreography vs orchestration | Services react to each other's events with no coordinator, or one orchestrator sends commands and tracks the process. Choreography for short flows; orchestration for long or branching ones |
| Event sourcing | Store the sequence of events as the source of truth; current state is computed by replaying them. Full history and audit, at a large cost in complexity |
| CQRS and read models | Separate models for writes (commands) and reads (queries). Read models are built from events, shaped per query, and eventually consistent, so the product must handle a user not yet seeing their own change |
| Biggest traps | Event sourcing for simple CRUD; no plan for changing event schemas; users seeing stale read models with no handling in the product |

## What Is This?

In an event-driven architecture, services communicate mainly by publishing **events**, records that something happened, rather than by calling each other directly. The order service publishes `OrderPlaced`; the inventory, email, analytics and loyalty services each subscribe and react on their own. The order service doesn't know or care who is listening.

This page covers four ideas that sit under that heading:

1. **Events and commands,** and the different ways events are used.
2. **Choreography and orchestration,** two ways to coordinate a process that spans services.
3. **Event sourcing,** where events aren't just messages between services but the stored source of truth.
4. **CQRS** (command query responsibility segregation), where writes and reads use separate models, and the read models are kept up to date from events.

They're often mentioned together, but they're independent: you can publish events without event sourcing, and use CQRS without either.

## Why Does It Exist?

**Coupling.** With direct calls, the order service has to know about and call inventory, email, analytics and loyalty, wait for each, and handle each one's failures. Adding a fraud check means changing the order service. If email is down, placing an order fails, or needs special handling. With events, the order service records the fact once; new consumers subscribe without anyone changing the producer, and a consumer being down only delays its own reaction.

**Temporal decoupling.** Consumers don't need to be running when the event is published. A log like Kafka (5.12) keeps events for days, so consumers catch up after an outage or a deploy, and a new consumer can process history.

**History.** A normal database stores current state and forgets how it got there. Event sourcing keeps every change, which some domains need anyway: banking ledgers, audit trails, "what did this order look like when the customer complained?"

**Read and write needs differ.** Writes need validation, invariants and normalized data. Reads need denormalized, query-shaped data, often in a different store (a search index, a cache, a columnar store). CQRS stops one model from compromising for both.

**Check yourself:** The order service calls five other services synchronously after an order is placed. Which failures does replacing those calls with one `OrderPlaced` event remove, and which new problems does it introduce?

## How It Works

### Events, commands and queries

| | Command | Event | Query |
|---|---|---|---|
| Meaning | "Please do X" | "X happened" | "Tell me Y" |
| Naming | Imperative: `ReserveStock`, `ChargeCard` | Past tense: `StockReserved`, `PaymentFailed` | `GetOrder` |
| Receivers | Exactly one handler | Zero or more subscribers | One |
| Can be rejected? | Yes: validation, business rules | No: it already happened. Consumers can react, not refuse | n/a |
| Sender knows receiver? | Yes | No | Yes |

Getting this distinction right matters for design. A `SendWelcomeEmail` "event" is really a command dressed as an event: it names its one receiver and assumes what it will do. Publish `UserRegistered` instead, and let the email service decide.

Events come in two styles:

- **Event notification:** a thin event, `{"type": "OrderPlaced", "orderId": "ord_8f2k"}`. Consumers that need details call back to the producer's API. Small events and always-current data, but the producer gets a burst of calls after every event, and consumers depend on it being up.
- **Event-carried state transfer:** the event carries the data consumers need (`items`, `total`, `customerId`, `shippingAddress`). Consumers keep their own local copies and never call back. More decoupled and resilient, at the cost of larger events, data duplicated across services, and a schema that many consumers depend on.

Delivery is at-least-once in practice, so every consumer must be idempotent (7.6), and publishing must be atomic with the producer's database change, which is what the outbox pattern provides (8.9).

### Choreography vs orchestration

When one business process spans several services, such as placing an order (reserve stock, charge payment, arrange shipping), someone has to coordinate it. 7.7 covers this in depth as part of sagas; the short version:

```mermaid
graph TB
  subgraph Choreography
    O1[Orders] -- OrderPlaced --> I1[Inventory]
    I1 -- StockReserved --> P1[Payments]
    P1 -- PaymentCaptured --> S1[Shipping]
    P1 -- PaymentFailed --> I1
  end
  subgraph Orchestration
    OR[Order process orchestrator] -- ReserveStock --> I2[Inventory]
    OR -- ChargeCard --> P2[Payments]
    OR -- CreateShipment --> S2[Shipping]
    I2 -. reply .-> OR
    P2 -. reply .-> OR
  end
```

- **Choreography:** each service reacts to events and emits its own. No central component, loose coupling, easy to add a listener. But the process exists only implicitly, spread across services; nobody can easily answer "what state is order 123 in?", changing the flow means changing several services, and services can end up depending on each other's events in cycles.
- **Orchestration:** one component owns the process as an explicit state machine, sends commands, handles replies, timeouts and compensations, and persists its progress. The flow is in one place and easy to monitor and change; the orchestrator must be durable and available, and it's easy to let it accumulate business logic that belongs in the services. Workflow engines (Temporal, AWS Step Functions) provide the durable state.

A common mix: orchestrate the core process within its owning domain, and publish events for everything outside it to react to (emails, analytics, loyalty points).

### Event sourcing

In a normal design, the database holds current state: the `accounts` row has `balance = 70`. In event sourcing, the database holds the events, and the state is derived:

```
account acc_1:
  1  AccountOpened   {owner: "ana"}
  2  MoneyDeposited  {amount: 100}
  3  MoneyWithdrawn  {amount: 50}
  4  MoneyDeposited  {amount: 20}
→ balance = 70
```

Mechanics:

- **An event store** keeps an append-only stream of events per **aggregate** (an entity with its own consistency boundary, such as one account or one order), each with a version number.
- **Commands load, decide and append.** To handle `Withdraw(30)`, load the account's events, fold them into the current state, check the business rule (enough balance), and append `MoneyWithdrawn` with an **expected version**. If another command appended in between, the version check fails and the command retries. This is optimistic concurrency (6.6) at the aggregate level.
- **State is never updated in place.** Mistakes are corrected with new events (`DepositReversed`), as in an accountant's ledger.

```typescript
type AccountEvent =
  | { type: "AccountOpened"; owner: string }
  | { type: "MoneyDeposited"; amount: number }
  | { type: "MoneyWithdrawn"; amount: number };

type Account = { owner: string; balance: number };

// Current state is a fold over the events.
function apply(state: Account, e: AccountEvent): Account {
  switch (e.type) {
    case "AccountOpened": return { owner: e.owner, balance: 0 };
    case "MoneyDeposited": return { ...state, balance: state.balance + e.amount };
    case "MoneyWithdrawn": return { ...state, balance: state.balance - e.amount };
  }
}

async function withdraw(accountId: string, amount: number) {
  // Start from the latest snapshot, if any, and replay only the events after it.
  const snap = await snapshots.latest(accountId); // { state, version } or null
  const events = await eventStore.read(accountId, { afterVersion: snap?.version ?? 0 });
  const state = events.reduce((s, e) => apply(s, e.data), snap?.state ?? ({} as Account));
  const version = events.at(-1)?.version ?? snap?.version ?? 0;

  if (version === 0) throw new AccountNotFound(accountId);
  if (state.balance < amount) throw new InsufficientFunds(accountId);

  // Throws if anyone appended after `version`; the caller reloads and retries rather than overwrite.
  await eventStore.append(accountId, [{ type: "MoneyWithdrawn", amount }], { expectedVersion: version });

  if ((version + 1) % 100 === 0) {
    await snapshots.save(accountId, { state: apply(state, { type: "MoneyWithdrawn", amount }), version: version + 1 });
  }
}
```

**Snapshots.** An aggregate with 50,000 events is slow to load. Periodically store the folded state with the version it reflects; loading starts from the snapshot and replays only later events. Snapshots are a cache: they can be deleted and rebuilt from the events.

**Rebuilding state and new views.** Because every event is kept, you can:

- rebuild any read model from scratch by replaying all events into it, for example after fixing a bug in how it was computed;
- build an entirely new view later ("average time from order to shipment, for the last three years") that nobody thought of when the events were written;
- answer temporal questions: what was the state at any past moment.

Projectors that build views across many aggregates don't read stream by stream. They read the store's global order, a position that increases across every stream, and save the last position they've applied as a checkpoint. A rebuild is then "start from position 0".

**What it costs:**

- **Complexity.** Every read needs a projection; developers must think in events; debugging means reading event streams.
- **Events are forever.** Every event type ever written must stay readable by current code, so schema evolution is a permanent concern (below).
- **No ad hoc queries on the write side.** "All accounts with balance over 1,000" can't be asked of the event store; it needs a read model.
- **Deleting data is hard.** An immutable log conflicts with erasure requirements such as GDPR. A common approach is **crypto-shredding**: encrypt personal data in events with a per-person key, and delete the key to make it unreadable.
- **Replays take time** as history grows, and every projection must be idempotent and deterministic.

Kafka is a good transport for events, but usually not a good event store for aggregates: it can't efficiently read "all events for account `acc_1`" and has no per-aggregate expected-version check. Event stores are typically a relational table (`stream_id`, `version`, unique together) or a purpose-built database such as EventStoreDB, with events then published to Kafka for other services.

### CQRS

**Command query responsibility segregation** splits the write side from the read side:

```mermaid
graph LR
  U[Client] -->|commands| W[Write model: validation, invariants]
  W --> ES[(Event store or write DB)]
  ES -->|events| PR[Projectors]
  PR --> R1[(Order history table)]
  PR --> R2[(Search index)]
  PR --> R3[(Dashboard counters)]
  U -->|queries| R1
  U -->|queries| R2
  U -->|queries| R3
```

- The **write model** enforces business rules on normalized data (or on event-sourced aggregates).
- **Projectors** consume the stream of changes and update **read models**, each shaped for a particular query and stored wherever suits it: a denormalized table, a search index (5.15), a cache, a columnar store.
- Read models scale independently of writes, and can be dropped and rebuilt from the event history.

Projectors must be **idempotent and ordered per entity**: store the last applied event position or version with the read model, in the same transaction as the update, and ignore anything at or below it.

```typescript
type OrderEvent =
  | { type: "OrderPlaced"; orderId: string; version: number; total: number }
  | { type: "OrderShipped"; orderId: string; version: number }
  | { type: "OrderCancelled"; orderId: string; version: number };

async function project(e: OrderEvent) {
  if (e.type === "OrderPlaced") {
    // A replay of the first event finds the row already there and does nothing.
    await db.query(
      `INSERT INTO order_summaries (order_id, status, total, version) VALUES ($1, 'placed', $2, $3)
       ON CONFLICT (order_id) DO NOTHING`,
      [e.orderId, e.total, e.version],
    );
    return;
  }
  // Later events change only the fields they carry. An event at or below the stored version
  // is a duplicate or a replay, and the WHERE clause skips it.
  const status = e.type === "OrderShipped" ? "shipped" : "cancelled";
  await db.query(
    `UPDATE order_summaries SET status = $2, version = $3
     WHERE order_id = $1 AND version < $3`,
    [e.orderId, status, e.version],
  );
}
```

The version check catches duplicates, not gaps: if version 3 arrives before version 2, version 2 is then skipped for good. That's why events for one entity must share a partition key so they arrive in order, or the projector must hold back an event until the one before it has been applied.

CQRS doesn't require event sourcing: a regular database with change data capture (8.9) can feed the read models just as well. And many systems don't need CQRS at all: if one database with a few indexes serves the reads, separate models only add moving parts.

### Eventually consistent read models

A read model updated asynchronously lags behind the write by milliseconds normally, and by much longer when a projector is slow, failing or being rebuilt. So a user can place an order, land on "My orders", and not see it. Without handling, that looks like a bug, and users retry, creating duplicates.

Ways to handle it, cheapest first:

- **Return the result from the command.** The command response includes the new state; the UI shows it directly instead of re-querying the read model.
- **Optimistic UI.** The client adds the new item locally and reconciles when the read model catches up.
- **Read-your-writes by version.** The command returns the version it produced; the client passes it to the query; the query waits briefly until the read model has reached that version, or reads that entity from the write side instead (the same idea as read-after-write with replicas, 6.7).
- **Tell the user.** "Your order is being processed" is honest and often enough.
- **Monitor lag** as a metric and alert on it, so "a few hundred milliseconds" doesn't silently become an hour.

Decide per screen which of these applies; the one option that doesn't work is assuming the lag isn't there.

### Evolving event schemas

Services change, and events must change with them, but events are consumed by teams you don't coordinate with, and (with event sourcing or long retention) events written years ago are still read today.

- **Additive changes only, by default:** add optional fields with defaults; never remove a field consumers might use, never change a field's type or meaning. Consumers ignore unknown fields (the tolerant reader, 8.1).
- **Schema registry with compatibility checks.** Define events in Avro, Protobuf or JSON Schema (2.6) and register them; the registry rejects a producer's new schema if it breaks the configured compatibility (for example, Confluent Schema Registry's backward, forward or full modes). Breaking changes are caught in CI, not in production.
- **New event type for a new meaning.** If the semantics change, publish `OrderPlacedV2` (or a new event name) alongside the old one during a transition, and migrate consumers.
- **Upcasting** (for event-sourced stores): when reading an old event, convert it to the current shape in code (`v1` with `amount` in dollars → `v2` with `amountCents`). The stored events are never rewritten; the conversion runs on read.
- **Copy and transform** as a last resort: write a new stream with converted events and switch over, like a schema migration (6.11).
- **Separate internal from public events.** Events used inside a service can change freely; events published to other teams are a contract with the same rules as a public API.

**Check yourself:** You need to change `OrderPlaced.total` from a decimal number of dollars to an integer number of cents. Five teams consume the event, and the store holds three years of events. Lay out the steps.

## Trade-offs

- **Events vs direct calls:** events decouple producers from consumers in code, availability and time, and make adding consumers free. Direct calls are easier to follow and give an immediate answer and an immediate error. Use calls when the caller needs the answer to continue; use events to tell others what happened.
- **Thin vs fat events:** notifications keep events small and data current, but make consumers call back and depend on the producer. Carrying state makes consumers independent, but duplicates data and widens the contract.
- **Choreography vs orchestration:** choreography is loose and simple for short flows but hides the process; orchestration makes the process explicit and controllable at the cost of a central, durable component.
- **Event sourcing vs state storage:** event sourcing gives full history, audit, temporal queries and rebuildable views; it costs complexity, permanent schema obligations, projections for every read, and hard deletion. Worth it where history is the domain (ledgers, trading, audit-heavy workflows); not for typical CRUD.
- **CQRS vs one model:** separate read models scale and optimize each query, but add projectors, lag, and more stores to operate. Most services do fine with one database and good indexes until a read pattern clearly doesn't fit.

## Numbers to Know

- Read-model lag: typically tens to hundreds of milliseconds through Kafka in steady state; minutes to hours during a rebuild or a projector outage.
- Snapshot frequency: every 100–1,000 events per aggregate is a common starting point; most aggregates never need one.
- Kafka retention: commonly 7 days by default; set longer, or use compacted topics, when consumers must be able to replay further back (5.12).
- Event replay speed: a projector processing tens of thousands of events per second replays 100 million events in roughly an hour or more; plan rebuild time.

## Gotchas

- **Event sourcing for simple CRUD.** A user profile or a product catalog gains nothing from an event log except complexity: projections for every read, permanent event schemas and hard deletion. Store state, publish events (with an outbox) if others need to know, and keep an audit table if history matters.
- **No plan for changing event schemas.** Events outlive the code that wrote them and are read by teams you don't control. Use a schema registry with compatibility checks, additive changes, new event types for new meanings, and upcasting for stored events.
- **Users seeing stale read models with no handling in the product.** The user's own change is missing right after they make it, so they retry or report a bug. Return the new state from the command, use optimistic UI, wait for a version, or tell the user it's processing.
- **Commands disguised as events** (`SendEmail` published as an event), coupling the producer to one consumer's job.
- **Non-idempotent projectors,** which double-count on redelivery or replay.
- **Publishing events outside the database transaction,** so state and events disagree after a crash (8.9).
- **Using Kafka as the event store** for aggregates, without per-aggregate reads or expected-version checks.

**Check yourself:** A projector bug has been miscounting order totals in the dashboard read model for a month. How do you fix the data in an event-sourced system, and how in a system that only stores current state?

## Interview Questions

**Q (High): When would you use event sourcing, and when not?**

Answer: When the history is part of the domain: financial ledgers, trading, inventory movements, regulated workflows that need a complete audit trail, or when you need to answer questions about past states and build new views from old history. It costs complexity (projections for every read, thinking in events), permanent schema obligations, harder deletion of personal data, and replay time. For ordinary CRUD data like profiles, settings or catalogs, store current state, publish events through an outbox if others need them, and add an audit table if history matters.

The trap: event sourcing for simple CRUD.


**Q (High): A user places an order, is redirected to their order list, and the order isn't there. What's happening, and how do you fix it?**

Answer: The order list is a read model updated asynchronously from events, and it hasn't caught up with the write yet. Fixes, in the product and the API: return the created order in the command's response and show it directly; add it optimistically on the client; have the command return a version and make the list query wait briefly until the read model reaches it, or read that order from the write side; or show "processing". Also monitor projector lag, because the usual milliseconds can become minutes when a projector fails.

The trap: users seeing stale read models with no handling in the product, then retrying and creating duplicates.


**Q (Medium): What's the difference between an event and a command?**

Answer: A command is a request to a specific receiver to do something, named in the imperative (`ChargeCard`); it has one handler and can be rejected. An event is a statement of something that already happened, named in the past tense (`PaymentCaptured`); it's published for anyone interested, the publisher doesn't know who consumes it, and consumers can react but not refuse it. Events decouple the producer from what follows; commands make the dependency explicit. An "event" that names its single receiver's job, like `SendWelcomeEmail`, is really a command, and couples the producer to that consumer.

The trap: publishing commands as events, so the producer still depends on what each consumer does.


**Q (Medium): Choreography or orchestration for an order process with payment, inventory and shipping?**

Answer: For a process with several steps, compensations and timeouts, orchestration: one component owns the state machine, sends commands, handles replies and failures, and persists progress, so "what state is this order in?" has one answer and the flow is easy to change and monitor. A workflow engine provides the durable state. Choreography suits short flows of two or three steps, and the side effects outside the core process: the orchestrator publishes `OrderCompleted`, and email, analytics and loyalty react on their own.

The trap: choreographing a long flow, then finding no single place knows the process state and changes touch every service.


**Q (Medium): How do you change the schema of an event that several teams consume?**

Answer: Prefer additive changes: add optional fields with defaults, keep existing fields and their meanings, and make sure consumers ignore unknown fields. Enforce this with a schema registry that rejects incompatible schemas in CI. When the meaning changes, publish a new event type or version alongside the old one, migrate consumers, then retire the old one. For event-sourced stores, never rewrite stored events; upcast old versions to the current shape when reading. Treat published events as a public contract, separate from internal ones.

The trap: no plan for changing event schemas, so a field rename breaks consumers and old stored events become unreadable.


**Q (Medium): What is CQRS, and does it require event sourcing?**

Answer: Separating the model that handles writes (commands with validation and invariants on normalized data) from the models that serve reads (denormalized views shaped for specific queries, possibly in different stores such as a search index). Read models are updated from a stream of changes by idempotent projectors and can be rebuilt. It doesn't require event sourcing: a normal database with change data capture or an outbox can feed the read models. It's worth it when read patterns differ sharply from the write model or need different storage; otherwise one database is simpler.

The trap: assuming CQRS and event sourcing always come together, or adopting CQRS where one database with indexes would do.


**Q (Low): A projector skips any event whose version is at or below the one stored. Events for an order sometimes arrive out of order. What goes wrong?**

Answer: The version check handles duplicates and replays, not gaps. If version 3 (`OrderShipped`) is applied before version 2 (`ItemAdded`), the stored version becomes 3 and version 2 is skipped forever, so the read model silently misses a change. Fixes: publish with the aggregate ID as the partition key so one entity's events stay in order; or apply an event only if its version is exactly stored + 1, holding back or re-fetching when there's a gap; or use events that carry the full state, where keeping the newest really is correct.

The trap: "the version check takes care of ordering", when it only removes duplicates and turns reordering into lost updates.

**Q (Low): How do you delete a user's personal data from an immutable event store?**

Answer: Options: avoid putting personal data in events (store a reference, keep the data in a deletable table); crypto-shredding, where personal fields in events are encrypted with a per-user key and deleting the key makes them unreadable everywhere, including backups and replicas; or, as a last resort, rewriting the affected streams with the data removed. Read models built from those events must also drop the data, which a replay after shredding does.

The trap: assuming "events are immutable" exempts the system from erasure requirements.

## Self-Assessment

- [ ] Distinguish events, commands and queries, and thin from state-carrying events.
- [ ] Choose between choreography and orchestration for a given process.
- [ ] Explain event sourcing: append with expected version, folding, snapshots and replays.
- [ ] Say when event sourcing is worth it and when it isn't.
- [ ] Design CQRS read models with idempotent projectors.
- [ ] Handle read-model lag in the product, and evolve event schemas safely.

## Links

- **Builds on:** [5.12 Pub-sub and Kafka](../phase-05-building-blocks/12-pub-sub-and-kafka.md)
- **Deeper in:** [8.9 Outbox and change data capture](09-outbox-and-cdc.md)
- **Used in:** [11.21 Google Docs](../phase-11-design-problems/21-google-docs.md), [11.28 Stock exchange](../phase-11-design-problems/28-stock-exchange.md)
- **Next:** [8.9 Outbox and change data capture](09-outbox-and-cdc.md)
