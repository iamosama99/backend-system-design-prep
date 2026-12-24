# 11.14 Food Delivery

## Quick Reference

| | |
|---|---|
| Core problem | Coordinate three parties (customer, restaurant, courier) through an order that takes 30–60 minutes, where any of them can decline, go silent or fail, and money must end up in the right place |
| Order state machine | One durable order with two parallel tracks, restaurant (sent → accepted → preparing → ready) and delivery (unassigned → assigned → at restaurant → picked up → delivered), plus explicit timeouts and cancellation paths |
| Placing an order | The request only creates the order and authorizes payment (with idempotency keys), then returns. Everything slow or human (restaurant acceptance, courier assignment) runs asynchronously in an orchestrated saga |
| Payment saga | Authorize at checkout → capture on delivery (or at pickup) → payouts later; compensations: void the authorization, partial refunds, restaurant still paid if food was made |
| Courier assignment | Pick couriers near the restaurant, timed to arrive when food is ready, possibly batching orders on one route; reserve atomically with an expiring offer; on decline, the next courier, then raise pay, then escalate |
| Live tracking | Courier locations into an in-memory store (as in 11.13), published to the order's channel and pushed to the customer over SSE or WebSocket |
| Biggest traps | One synchronous chain across every service to place an order; no path for a restaurant or courier that declines; polling courier locations from the database |

## What's Being Tested

Food delivery reuses pieces of other problems (restaurant search from 11.12, courier dispatch and tracking from 11.13), so the interviewer focuses on what's different: **a long-running, multi-party workflow with money attached**.

- **Workflow design.** An order isn't a request; it's a process that lasts half an hour and waits on humans (a restaurant tablet, a courier's phone). The interviewer wants to see a state machine and an orchestrator, not a request handler that calls five services in a row (10.8).
- **Failure paths, not just the happy path.** Restaurants reject orders, go offline, run out of an item; couriers decline, get lost, have accidents; payments fail. Every one of these needs a defined transition, a timeout and a compensation. Candidates who only draw the happy path don't pass this one.
- **Distributed transactions done right.** Order, payment, restaurant and courier data live in different services. The interviewer expects a saga with compensations (7.7), and an understanding of why two-phase commit across them would be a bad idea.
- **Timing as a design variable.** Sending a courier too early wastes their time at the restaurant; too late leaves food going cold. Dispatch timing and batching are where this problem's interesting optimization lives.

## Try It First

Attempt this in 45 minutes before reading on: design a food delivery platform like DoorDash or Uber Eats. Customers browse nearby restaurants and order; restaurants accept and prepare orders on a tablet; couriers pick up and deliver; customers track the courier live. Handle restaurants and couriers that decline, and charge the customer correctly.

## Requirements

### Functional

- Customers browse restaurants near them, view menus and place orders, paying by card.
- Restaurants receive orders on a tablet or POS integration, accept or reject them, set a preparation time and mark them ready.
- The platform assigns a courier, who accepts or declines, picks up and delivers.
- Customers see the order's status and the courier's live location and ETA.
- Cancellations by any party, with the right refunds and payouts.
- Restaurants and couriers are paid out later for completed orders.

### Non-functional

- 10 million orders a day, with a strong dinner peak (about 5× the average rate).
- 500,000 couriers online at peak; 1 million restaurants.
- Placing an order returns in under 2 seconds.
- An order must never be lost, charged twice or charged without the customer being refunded if it can't be fulfilled.
- Restaurant notification within seconds; courier assignment within a few minutes of acceptance (timed to food readiness).
- Tracking updates every few seconds while the courier is en route.

### Out of scope

- Restaurant discovery ranking and search internals (11.12 covers proximity search).
- The routing and ETA engine (11.22), fraud detection, promotions and ratings.
- Grocery-style substitutions in depth (mentioned in the questions).

## Estimation

**Orders.** 10M/day ≈ 115/s on average; about 600/s at the dinner peak. Each order goes through about 10–15 state transitions and generates tens of events: roughly 10,000 events per second at peak.

**Courier locations.** 500,000 couriers × one update every 5 seconds = **100,000 updates per second**. Same shape as Uber's driver stream (11.13): ephemeral, high rate, belongs in memory and a log, not a database.

**Browsing.** 50M daily users × about 20 menu and listing views ≈ 1 billion reads a day ≈ 12,000/s on average and 60,000/s at peak, against menus that change a few times a day. A caching problem (5.10).

**Tracking reads.** At peak, about 1 million orders are in progress (600/s × about 30 minutes ≈ 1M). That's an upper bound for live tracking: only orders with an assigned courier have a position to show, and not every customer keeps the app open. If all of them did, pushing courier updates every 5 seconds would be about 200,000 messages per second over persistent connections. Polling the database for each would be about the same number of database queries per second, for data that isn't in the database at all.

**Storage.** Orders and events: 10M × about 10 KB (items, state history, events) ≈ 100 GB/day. Menus: 1M restaurants × about 50 KB ≈ 50 GB. Small; correctness and latency matter more than volume.

**Restaurant response time** is the biggest latency in the whole flow: a human taps Accept on a tablet, typically within one to a few minutes. Any design that waits for it inside an HTTP request has already failed.

## Storage Schema

**Orders** (relational, sharded by `order_id`; secondary indexes by customer, restaurant and courier for their views):

| Column | Notes |
|---|---|
| `order_id`, `customer_id`, `restaurant_id`, `courier_id` | `courier_id` null until assigned |
| `items` | snapshot of item IDs, names, options and prices **at order time** |
| `subtotal`, `fees`, `tip`, `total`, `currency` | |
| `delivery_address`, `dropoff_location` | |
| `state` | overall: `payment_pending`, `placed`, `awaiting_customer`, `confirmed`, `in_delivery`, `delivered`, `cancelled`, `failed` |
| `restaurant_status` | `sent`, `accepted`, `rejected`, `preparing`, `ready`, `timed_out` |
| `delivery_status` | `unassigned`, `assigned`, `at_restaurant`, `picked_up`, `at_dropoff`, `delivered`, `failed` |
| `estimated_ready_at`, `estimated_delivery_at` | |
| `payment_id`, `payment_status` | `authorized`, `captured`, `voided`, `refunded_partial`, ... |
| `version` | for conditional updates |
| `idempotency_key` | unique per customer |

**Order events** (append-only, by `order_id`): every transition with actor, time and reason. Support, auditing and analytics use it, and it's the source for events published through the outbox (8.9).

**Saga state** (in the workflow engine or a table): current step, completed steps, pending compensations, timers.

**Restaurants and menus** (catalog service; cached and indexed for geo search): restaurant hours, location, delivery radius, average prep time, "busy" status; menus with item availability.

**Courier live state** (in memory, sharded by city or zone): position, cell, status (`offline`, `available`, `offered`, `on_delivery`), current batch of orders, offer ID and expiry.

**Payments** (payment service, 11.24): authorizations, captures, refunds, all keyed by idempotency keys derived from the order.

**Payouts ledger**: amounts owed to restaurants and couriers per order, settled in batches.

## High-Level Design

```mermaid
graph LR
  C[Customer app] --> API[API gateway]
  API --> CAT[Catalog / search<br/>restaurants, menus]
  CAT --> MC[(Menu cache)]
  API --> ORD[Order service]
  ORD --> ODB[(Orders DB<br/>+ events + outbox)]
  ORD --> PAY[Payment service]
  ODB -->|outbox| BUS[[Event bus]]
  BUS --> ORC[Order orchestrator<br/>saga + timers]
  ORC --> RST[Restaurant service]
  RST <-->|WebSocket / POS webhooks| TAB[Restaurant tablet / POS]
  ORC --> DSP[Dispatch service]
  DSP --> LOC[(Courier live index<br/>in memory)]
  CR[Courier app] <-->|location, offers| GW[Gateways]
  GW --> LOC
  LOC -->|on delivery: publish| PS[Pub-sub per order]
  PS --> GW
  GW -->|SSE / WebSocket:<br/>status + location| C
  ORC --> PAY
  BUS --> NOTIF[Notifications]
  BUS --> PO[Payouts]
```

- **The order service** owns the order record. Its synchronous job is small: create the order and authorize payment.
- **The orchestrator** drives the rest of the order through its states: notify the restaurant, wait for acceptance with a timer, schedule courier dispatch, react to every event, run compensations on failure.
- **The restaurant service** delivers orders to tablets and POS systems and receives their responses.
- **Dispatch** finds, reserves and offers couriers, as in 11.13, with batching and timing to food readiness.
- **Courier locations** flow into an in-memory index and out to customers through pub-sub and push connections.

## API Design

```
// Customer
GET  /v1/restaurants?lat=..&lng=..&cuisine=thai&cursor=...     (geo search, cached)
GET  /v1/restaurants/{id}/menu                                    (cached; versioned)
POST /v1/orders
  headers: Idempotency-Key: 6c1f...
  body: { "restaurant_id": "r_55", "menu_version": "m_55_v812",
          "items": [ { "item_id": "i_9", "qty": 2, "options": ["no peanuts"] } ],
          "delivery_address": {...}, "tip": 4.00, "payment_method_id": "pm_..." }
  201: { "order_id": "o_81723", "state": "placed", "total": 38.40,
         "estimated_delivery_at": "2026-12-22T19:42:00Z" }
  402: payment declined;  409: menu changed (re-price);  422: restaurant closed or out of range
GET  /v1/orders/{id}
GET  /v1/orders/{id}/stream            (SSE: status changes, courier location, ETA)
POST /v1/orders/{id}/cancel

// Restaurant (tablet app over WebSocket, or POS integration via webhooks)
← { "t": "new_order", "order_id": "o_81723", "items": [...], "accept_by": "...19:08:00Z" }
POST /v1/restaurant/orders/{id}/accept   { "prep_minutes": 18 }
POST /v1/restaurant/orders/{id}/reject   { "reason": "too_busy" | "item_unavailable", "items": [...] }
POST /v1/restaurant/orders/{id}/ready

// Courier
← { "t": "offer", "offer_id": "of_7", "orders": ["o_81723"], "pay": 7.50, "expires_at": "..." }
POST /v1/offers/{id}/accept | /decline
POST /v1/deliveries/{order_id}/arrived_restaurant | /picked_up | /delivered   (idempotent; photo proof)
```

- The order request includes the **menu version** the customer saw, so the server can detect a price change between browsing and checkout rather than charging a different amount silently.
- Order tracking uses **SSE**: updates flow only from server to customer, and SSE reconnects automatically (8.3).
- Restaurants get an **`accept_by`** deadline; after it, the order times out.

## Detailed Design

### Placing an order without a synchronous chain

The tempting design: `POST /orders` validates the cart with the menu service, charges the card, sends the order to the restaurant and waits for acceptance, then asks dispatch for a courier, then returns.

What goes wrong:

- **Latency:** restaurant acceptance takes minutes because a person has to tap a button. No HTTP request can wait for that, and the customer's app would show a spinner for minutes.
- **Availability multiplies:** five services in a chain, each 99.9% available, gives about 99.5% for placing orders, and any slow service makes the whole request slow (8.6).
- **Partial failure:** if the courier request fails after the card was charged and the restaurant notified, what state is the order in? The handler has to undo everything, from inside a request that may itself time out.
- **Retries make it worse:** a customer retrying a timed-out request might create a second order and a second charge.

**The design:** keep the synchronous part small and bounded, and run the rest as an asynchronous workflow.

1. `POST /orders`, with an idempotency key:
   - validate the cart against the cached menu (prices, availability, menu version);
   - create the order in `placed` state, with an outbox event, in one local transaction;
   - **authorize** (not capture) the payment with a key derived from the order ID, so the customer finds out immediately if the card is declined. Authorization is fast and bounded by a timeout. If it times out, the order is held in `payment_pending` and resolved asynchronously rather than failing the request.
   - return `201` with the order ID and an estimated delivery time.
2. **Everything else is driven by the orchestrator** from the `OrderPlaced` event: send to the restaurant, wait with a timer, schedule dispatch, track, capture payment on delivery.

The customer sees "Order placed, waiting for the restaurant to confirm" within a second or two, and every later step arrives as a pushed status update.

### The order state machine

The order has an overall state and two parallel tracks that progress independently, because the restaurant prepares food while the courier travels:

```mermaid
stateDiagram-v2
  [*] --> placed: authorized at checkout
  [*] --> payment_pending: authorization timed out
  payment_pending --> placed: authorized
  payment_pending --> cancelled: declined
  placed --> awaiting_customer: an item is unavailable
  awaiting_customer --> placed: customer removes or substitutes
  awaiting_customer --> cancelled: customer cancels
  placed --> confirmed: restaurant accepts
  placed --> cancelled: restaurant rejects / times out / customer cancels
  confirmed --> in_delivery: courier picks up
  confirmed --> cancelled: no courier (after escalation) / restaurant cancels
  in_delivery --> delivered: courier delivers
  in_delivery --> failed: undeliverable (customer unreachable, accident)
  delivered --> [*]
  cancelled --> [*]
  failed --> [*]
```

Restaurant track: `sent → accepted → preparing → ready`, or `rejected` / `timed_out`.
Delivery track: `unassigned → assigned → at_restaurant → picked_up → at_dropoff → delivered`, or back to `unassigned` if a courier drops the order before pickup.

Rules (the same as Uber's trip in 11.13, with more parties):

- **Every transition is a conditional update** on the expected current status and version, so retries are idempotent and late events are ignored. A restaurant's "accept" arriving after the order timed out does nothing; the restaurant is told the order was cancelled.
- **Every transition appends an event** and publishes it through the outbox. Notifications, payouts, analytics and the customer's live stream all consume events.
- **Every waiting state has a timer:** the restaurant must accept within, say, 5 minutes; a courier must accept an offer within 30 seconds; food marked ready but not picked up for 20 minutes escalates to support.
- **Cancellation depends on progress:** free before the restaurant accepts; after it starts preparing, the customer may be charged for the food; after pickup, cancellation becomes a support case.

### Paying through a saga

The order touches the order service, the payment service, the restaurant service and dispatch, each with its own database. A distributed transaction across them (two-phase commit) would hold locks in every service for the whole order, sometimes 45 minutes, and make each service's availability depend on all the others. It's impractical (7.7).

Instead, a **saga**: a sequence of local steps, each with a compensating action if a later step fails:

| Step | Action | Compensation |
|---|---|---|
| 1 | Create order (`placed`) | Mark `cancelled` |
| 2 | Authorize payment for the total | Void the authorization |
| 3 | Send to restaurant; wait for acceptance | Tell the restaurant the order is cancelled |
| 4 | Assign a courier | Release the courier (back to available, with a cancellation fee if they'd travelled) |
| 5 | On pickup or delivery: **capture** the payment | Refund (full or partial) |
| 6 | Record payouts owed to restaurant and courier | Adjust payouts |

The authorize-then-capture pattern is the payment version of try-confirm-cancel: authorization reserves the money without moving it, capture confirms, void cancels. An authorization that's never captured expires on its own after some days, so a bug can't leave a customer permanently charged.

**The orchestrator** (a workflow engine like Temporal, or a saga table with a scheduler) holds the saga's progress durably, so a crash resumes from the last completed step:

```typescript
export async function orderSaga(ctx: Workflow, orderId: string): Promise<void> {
  const order = await ctx.activity(orders.get, orderId);

  // Step 2 normally finished inside the request; if authorization timed out there, finish it first.
  if (order.state === "payment_pending") {
    const auth = await ctx.waitForSignal(["payment.authorized", "payment.declined"], { timeout: "2m" });
    if (auth.kind !== "payment.authorized") return cancelOrder(ctx, orderId, "payment_not_authorized");
  }

  // Step 3: restaurant acceptance, with a deadline. A customer cancel is also a possible answer.
  await ctx.activity(restaurants.sendOrder, orderId);
  const answer = await ctx.waitForSignal(
    ["restaurant.accepted", "restaurant.rejected", "customer.cancelled"], { timeout: "5m" });
  if (answer.kind !== "restaurant.accepted") {
    return cancelOrder(ctx, orderId, answer.kind === "timeout" ? "restaurant_timeout" : answer.reason);
  }
  await ctx.activity(orders.transition, orderId, { restaurant: ["sent", "accepted"], readyAt: answer.readyAt });

  // Step 4: dispatch so the courier arrives about when the food is ready, or at once if it's ready early.
  const dispatchAt = answer.readyAt - estimateCourierLeadTime(order);
  await ctx.waitForSignal(["restaurant.ready"], { until: dispatchAt });   // wakes on the signal or at dispatchAt

  for (;;) {                                                           // re-dispatch if a courier drops the order
    const assigned = await assignWithEscalation(ctx, orderId);        // decline -> next courier -> higher pay -> ops
    if (!assigned) return cancelAfterPrep(ctx, orderId);               // full refund; restaurant still paid
    const ev = await ctx.waitForSignal(["delivery.picked_up", "delivery.dropped"], { timeout: "60m" });
    if (ev.kind === "delivery.picked_up") break;
    if (ev.kind === "timeout") return escalateToSupport(ctx, orderId, "no_pickup"); // never capture without pickup
    // delivery.dropped: the delivery track is back to unassigned; loop and dispatch again with priority
  }

  // Step 5: capture only after pickup, with its own idempotency key.
  await ctx.activity(payments.capture, order.paymentId, { idempotencyKey: `cap:${orderId}` });

  // Step 6: payouts once the outcome is known.
  const done = await ctx.waitForSignal(["delivery.delivered", "delivery.failed"], { timeout: "3h" });
  if (done.kind === "timeout") return escalateToSupport(ctx, orderId, "delivery_unconfirmed");
  await ctx.activity(payouts.record, orderId, done.kind);           // restaurant + courier owed
}

async function cancelOrder(ctx: Workflow, orderId: string, reason: string) {
  await ctx.activity(orders.transition, orderId, { state: ["placed", "cancelled"], reason });
  await ctx.activity(payments.void, orderId, { idempotencyKey: `void:${orderId}` });  // compensation
  await ctx.activity(notify.customer, orderId, "cancelled", reason);
}
```

Every wait checks *which* signal arrived, including `timeout`: money moves only on the event that justifies it, so a pickup that never happens never leads to a capture. A customer cancellation can arrive during any wait, not just the first; a real workflow registers it as a signal handler that applies the current stage's cancellation rules (shown only at the restaurant wait above, to keep the code short).

Every activity is **idempotent** (keyed by the order ID and step), because the workflow engine retries activities that time out (7.6). Compensations are idempotent too: voiding an already-voided authorization is a no-op.

A saga has **no isolation**: other parts of the system can see intermediate states (an order that's `placed` but will be cancelled in a minute). That's acceptable here as long as those states are honest and visible, which they are, because they're the order's real status.

### When a restaurant or courier declines

The happy path is a small part of the design. Each "no" needs a defined route:

**Restaurant rejects** (too busy, closing, item unavailable):

- Whole order rejected → void the authorization, cancel, notify the customer with the reason and suggest similar restaurants.
- **One item unavailable** → don't reject the whole order. The restaurant marks the item; the order moves to `awaiting_customer`; the customer is asked to remove it or choose a substitute within a few minutes; the authorization is adjusted (a new, smaller authorization or a partial capture later). If the customer doesn't respond, a default policy applies (remove the item and refund the difference).

**Restaurant doesn't respond** (tablet offline, busy staff):

- The restaurant service retries delivery to the tablet and tries a phone call (an automated voice call is a common fallback).
- At the `accept_by` deadline, the order times out: void, cancel, notify.
- Restaurants that time out repeatedly are paused automatically, so new customers can't order from them.

**Courier declines an offer, or doesn't respond:**

- The offer expires (30 seconds) and the courier is released (the atomic reservation from 11.13: `available → offered` with an offer ID, accepted only with the current ID).
- Dispatch offers the order to the next best courier, excluding those who already declined it.
- **Escalation:** after several declines (a far-away restaurant, a big order, bad weather), raise the delivery pay for this order, widen the search radius, then alert operations.
- If no courier is found within a limit, the order is cancelled. The food may already be made, so the restaurant is still paid, and the customer is refunded in full. That's the business absorbing the cost of its own failure.

**Courier drops an assigned order before pickup** (flat tyre): the delivery track goes back to `unassigned`, dispatch runs again with priority, and the customer sees an updated ETA.

**Courier can't deliver** (customer unreachable): follow a contact-and-wait procedure, then mark `failed` with photo proof. Payment policy decides whether the customer is charged.

### Assigning couriers

Dispatch reuses Uber's machinery (11.13): courier positions in an in-memory cell index, candidates from nearby cells, ranking by road ETA, and an atomic reservation with an expiring offer. Food delivery adds two decisions:

**Timing.** A courier should arrive at the restaurant about when the food is ready, not when the order is placed. Arriving 15 minutes early wastes courier time that could serve another order; arriving late leaves food cold. The restaurant's accepted prep time (adjusted by a model of how accurate that restaurant's estimates are) gives `estimated_ready_at`. Dispatch starts looking at `ready_at − (expected courier travel time + a buffer)`.

**Batching.** One courier can carry two orders if it doesn't hurt either much: two orders from the same restaurant, or a second pickup on the way to the first drop-off. The dispatcher evaluates whether adding an order to a courier's current route delays the existing order by more than a limit (say 5 minutes), and offers the combined route as one offer. Batching raises courier earnings per hour and lowers cost per delivery, at the cost of slightly longer delivery for some orders.

Scoring a candidate (courier, route) pair combines the courier's ETA to the restaurant versus the ready time (idle waiting is wasted, lateness is worse), the ETA to the customer, the added delay to any batched orders, and courier fairness (spreading offers). Like Uber, this can run greedily per order or as a batch optimization every few seconds across all pending orders in a zone.

### Live tracking

Courier locations arrive every 5 seconds, 100,000 a second at peak. Same rule as 11.13: **not in the database**. They go to an in-memory location service (current position, by zone) and to a log for history.

For tracking, the location service publishes each update from a courier on an active delivery to a channel per order (or per courier with the order IDs attached). The customer's connection gateway subscribes to the channel for the order the customer is viewing and pushes updates over SSE. Status changes (accepted, ready, picked up) come from the order event stream to the same connection. ETA updates are recomputed from the courier's position every 30 seconds or so and pushed.

**Why not poll the database?** About 1 million customers tracking at once, each polling every few seconds, is hundreds of thousands of queries per second, against data that's only in the database if every location update is written there, which is exactly what must not happen. Push from the in-memory stream costs one message per update per watcher, and the data never touches a disk on its way to the customer.

When the customer's app reconnects (switching networks, coming back from background), it fetches the order's current state and latest courier position, then resubscribes (10.6).

### Menus, prices and caching (if asked)

Menus are read tens of thousands of times a second and change a few times a day. Cache them by restaurant with a **version** (5.10). When a restaurant edits the menu, a new version is written and the cache entry replaced. The customer's cart remembers the menu version it was built from. At checkout, the order service re-prices the cart against the current version; if anything changed (a price, an item now unavailable), it returns 409 and the app shows the change. The order stores a **snapshot** of item names and prices, so later menu edits never change what a past order cost.

Item availability changes more often (sold out at 8 p.m.), so it's kept separately with a short TTL and pushed to the cache when the restaurant marks an item out of stock.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Dinner peak (5×) | Orders and dispatch load spike | Asynchronous workflow absorbs bursts; dispatch per zone scales out; batching increases courier capacity |
| Payment provider slow | Order placement slows | Timeout on authorization; hold as `payment_pending` and resolve asynchronously; never double-authorize (idempotency key) |
| Orchestrator crash | Orders mid-saga | Durable workflow state; resumes from the last completed step; activities idempotent |
| Restaurant tablet offline | Orders time out | Retry, phone fallback, `accept_by` timeout with void and cancel; auto-pause restaurants that keep timing out |
| No couriers in a zone | Orders wait | Escalation (pay, radius, ops), honest ETAs, limit new orders in that zone (8.7) |
| Location service shard fails | Tracking pauses | Replicas; couriers' next updates repopulate state in seconds; order state unaffected |
| Duplicate order request | Double order and charge | Idempotency key on `POST /orders`; payment keys derived from the order ID |
| Event bus lag | Status updates late | Monitor lag; the order record is authoritative and readable directly |

## Distinctive Component

**The order orchestrator: a durable saga with timers over a two-track state machine.** It turns "place an order" into a set of small, idempotent steps across services: authorize, notify the restaurant and wait with a deadline, dispatch a courier timed to the food, capture, record payouts. Each step has a compensation and every wait has a timeout with a defined outcome. Uber's dispatch and tracking are reused almost unchanged. What food delivery adds is coordinating three independent parties, any of whom can say no, around money.

## With More Time

- **Grocery and retail:** substitutions with customer approval, picking workflows, weight-priced items.
- **Scheduled orders:** placed for a later time, sent to the restaurant ahead of the slot.
- **Prep-time prediction** per restaurant, item and time of day, feeding dispatch timing.
- **Global dispatch optimization** per zone every few seconds, with batching.
- **Fraud and abuse:** refund abuse, fake deliveries, account takeovers.
- **Multi-region resilience:** zones homed in regions, with the order store replicated (9.7).
- **Payouts:** a ledger of amounts owed, settled daily or instantly, reconciled with the payment provider (11.24).

## Trade-offs

- **Asynchronous orchestration vs a synchronous chain:** fast, resilient order placement and well-defined failure handling. The cost is a workflow engine to operate and status delivered by push.
- **Saga vs two-phase commit:** no cross-service locks, each service independently available. The cost is no isolation (intermediate states are visible) and compensations to design and test.
- **Authorize at checkout, capture at pickup vs charge immediately:** the customer isn't charged for orders that never happen, and refunds are rarer. The cost is handling authorization expiry and amount changes.
- **Dispatch timed to food readiness vs immediately:** less courier idle time, hotter food. The cost is reliance on prep-time estimates, which can be wrong.
- **Batching vs one order per courier:** cheaper deliveries and higher courier earnings. The cost is slightly longer delivery for batched orders.
- **Push tracking vs polling:** far less load and fresher positions. The cost is persistent connections and a pub-sub path.

## Gotchas

- **One synchronous chain across every service to place an order.** Restaurant acceptance takes minutes, availability multiplies down, and partial failures leave orders half done. Create the order and authorize payment synchronously, then run the rest as an orchestrated saga.
- **No path for a restaurant or courier that declines.** Rejections, timeouts, unavailable items and declined offers are routine. Give each a transition, a timeout and a compensation: void, refund, re-dispatch, escalate.
- **Polling courier locations from the database.** Locations don't belong in the database, and a million trackers polling would crush it anyway. Keep positions in memory and push them to the customer through pub-sub over SSE.
- **Two-phase commit across services** for an order that takes 45 minutes.
- **Charging (capturing) at checkout** and then refunding most failures.
- **Dispatching couriers at order time,** so they wait at the restaurant.
- **Re-reading current menu prices for a past order** instead of storing a snapshot.
- **Non-idempotent saga steps,** so a retried capture charges twice.
- **Ignoring a wait's outcome,** so a timeout or cancellation still flows into the capture step.

## Interview Questions

**Q (High): Why not have `POST /orders` call the payment, restaurant and dispatch services in sequence and return when everything's done?**

Answer: Because the chain includes a human: restaurant acceptance takes minutes, so the request can't wait for it. A chain of five services also multiplies their unavailability, makes the request as slow as the slowest, and leaves partial states (card charged, restaurant notified, no courier) to undo from inside a request that might time out, while retries could create duplicates. Instead, the request validates the cart, creates the order and authorizes payment with idempotency keys, then returns. An orchestrator runs the rest as a saga driven by events and timers, and the customer gets status updates by push.

The trap: "The order service calls payment, then the restaurant, then dispatch, and returns when all succeed": one synchronous chain across every service, waiting minutes on a human inside an HTTP request.

**Q (High): The restaurant rejects the order, or doesn't respond. What happens?**

Answer: The orchestrator is waiting for acceptance with a deadline. On rejection, it cancels the order (a conditional transition), voids the payment authorization, and notifies the customer with the reason and alternatives. If only one item is unavailable, it asks the customer to remove or substitute it instead of cancelling everything. On no response, the restaurant service retries the tablet and falls back to an automated phone call; at the deadline, the order times out with the same void and cancel. Restaurants that keep timing out are paused automatically. A late acceptance after the timeout is rejected by the conditional update.

The trap: "The restaurant accepts, then we dispatch": no path for a restaurant that declines or goes silent, leaving orders stuck in "waiting" with the customer's money held.

**Q (High): The first courier declines. Then the next three do too. Then what?**

Answer: Each offer is an atomic reservation of the courier with a 30-second expiry. A decline or timeout releases the courier, and dispatch offers the order to the next best candidate, excluding those who declined. After several declines, it escalates: raise the pay for this delivery, widen the search radius, and alert operations. If no one accepts within a limit, the order is cancelled with a full refund, and the restaurant is still paid for food it already prepared. A courier who drops an order after accepting sends the delivery track back to unassigned for priority re-dispatch.

The trap: Assuming the first courier always accepts, with no retry, escalation or terminal outcome.

**Q (High): How does the customer see the courier's location?**

Answer: Couriers send positions every 5 seconds to an in-memory location service, not the database. For couriers on an active delivery, each update is published to a channel for the order; the customer's gateway subscribes to it and pushes updates over SSE, along with status changes from the order's event stream and refreshed ETAs. On reconnect, the app fetches the current state and resubscribes. The positions never touch a disk on the way to the customer.

The trap: "The courier app writes its position to the orders table, and the customer app polls `GET /orders/{id}`": polling courier locations from the database for a million active orders.

**Q (High): Draw the order's state machine.**

Answer: An overall state (placed, confirmed, in delivery, delivered, or cancelled or failed) and two parallel tracks. The restaurant track: sent, accepted, preparing, ready, or rejected or timed out. The delivery track: unassigned, assigned, at restaurant, picked up, at drop-off, delivered, or back to unassigned if a courier drops it. Every transition is a conditional update with an event in the outbox; every waiting state has a timer; cancellation rules depend on how far the order has progressed.

The trap: A single linear status that can't represent the restaurant preparing while a courier travels, or transitions with no timeouts.

**Q (Medium): How do you handle payment across all these services?**

Answer: As part of the saga, using authorize-then-capture. At checkout, authorize the total with an idempotency key from the order ID, which reserves the money without moving it. If the order is cancelled before pickup, void the authorization. Capture at pickup or delivery, with its own idempotency key. Partial refunds cover missing items. Payouts to the restaurant and courier are recorded in a ledger and settled later. Uncaptured authorizations expire on their own, so a bug can't leave money held forever.

The trap: Charging at checkout and refunding failures, or using two-phase commit across services for a 45-minute order.

**Q (Medium): When should a courier be dispatched?**

Answer: So they arrive about when the food is ready. When the restaurant accepts, it gives a prep time; adjusted by a model of that restaurant's accuracy, that gives an estimated ready time. Dispatch starts looking at the ready time minus the expected travel time and a buffer, and scores couriers on how closely their arrival matches it. Arriving early wastes courier time; arriving late leaves food cold. If the restaurant marks the order ready early, dispatch is triggered immediately.

The trap: Dispatching a courier the moment the order is placed, so they wait 20 minutes at the restaurant.

**Q (Medium): Can one courier carry two orders?**

Answer: Yes, if it doesn't hurt either order much. Dispatch checks whether adding an order (same restaurant, or a pickup roughly on the way) delays the existing order's delivery by more than a limit, for example 5 minutes, and offers the combined route as one offer. Batching increases courier earnings per hour and lowers cost per delivery. The customer's ETA reflects the batched route.

The trap: Batching without a limit on the added delay, so the first customer's food arrives cold.

**Q (Medium): The customer's app times out on "Place order" and they tap it again. Do they get two orders?**

Answer: No. The app sends an idempotency key generated when the user first tapped Place order, reused on retries. The order service stores it uniquely per customer, in the same transaction that creates the order, so a retry returns the existing order. The payment authorization uses a key derived from the order ID, so it also happens at most once.

The trap: No idempotency key, or a payment key generated per attempt, so a retry creates a second authorization.

**Q (Low): The restaurant's tablet loses its connection for 10 minutes during dinner.**

Answer: New orders can't be delivered to the tablet, so the restaurant service retries and falls back to an automated phone call. Orders that pass their acceptance deadline time out, and customers are refunded and told. The restaurant is automatically marked unavailable for new orders after a few timeouts, so customers stop ordering from it, and is reopened when the tablet reconnects. Orders it already accepted continue normally; the courier can still mark pickup.

The trap: Letting customers keep placing orders with a restaurant that can't receive them.

**Q (Low): How do you keep menu prices consistent between browsing and checkout?**

Answer: Menus are cached by restaurant with a version. The cart records the version it was built from. At checkout, the order service re-prices against the current version; if anything changed, it returns 409 and the app shows the new prices before the customer confirms. The order stores a snapshot of item names and prices, so the order's cost never changes after the fact, even if the menu does.

The trap: Charging current prices silently at checkout, or computing a past order's total from today's menu.

## Mid vs Senior vs Staff

- **Mid-level:** the main services (catalog, orders, restaurants, dispatch, payments), asynchronous messaging between them, courier assignment and live tracking, and order statuses.
- **Senior:** a small synchronous checkout and an orchestrated saga for the rest; a state machine with parallel tracks, timers and conditional transitions; authorize-then-capture with idempotency; defined paths for rejections, timeouts, declines and unavailable items; dispatch timed to food readiness; push-based tracking from an in-memory location store.
- **Staff:** reasons about the marketplace (batching, courier fairness and earnings, escalating pay, auto-pausing unreliable restaurants), who absorbs the cost of each failure, operational visibility of stuck orders, and how the workflow and its compensations are tested, since failure paths are most of the behavior.

## Self-Assessment

- [ ] Explain why placing an order can't be a synchronous chain and design the bounded synchronous part.
- [ ] Draw the order state machine with restaurant and delivery tracks, timers and cancellations.
- [ ] Design the payment saga with authorize, capture, void and refunds, and say why not two-phase commit.
- [ ] Give the handling for each kind of "no": restaurant rejection, item unavailable, timeout, courier decline, no courier.
- [ ] Explain dispatch timing and batching.
- [ ] Design live tracking without the database.

## Links

- **Reuses:** [6.9 Geospatial indexing](../phase-06-databases/09-geospatial-indexing.md), [7.7 Distributed transactions](../phase-07-distributed-systems/07-distributed-transactions.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md), [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md), [10.8 Long-running and multi-step jobs](../phase-10-scaling-patterns/08-long-running-jobs.md)
- **Next:** [11.15 Ticketmaster](15-ticketmaster.md)
