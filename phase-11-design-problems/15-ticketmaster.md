# 11.15 Ticketmaster

## Quick Reference

| | |
|---|---|
| Core problem | Sell a fixed set of seats to far more people than there are seats, at one moment, without ever selling a seat twice or leaving seats stuck |
| Double booking | The database decides: a conditional `UPDATE seats SET status='held' WHERE ... AND (status='available' OR held_until < now())`, all-or-nothing for multi-seat holds, plus a unique constraint on sold tickets as the final guard |
| Holds | A seat is held for about 10 minutes while the user pays: `status`, `hold_id`, `held_until`. Expired holds count as available immediately (lazy) and a sweeper tidies them up. Only the holder can confirm, and only before expiry |
| Waiting room | At on-sale, every visitor is queued at the edge (a static page and a queue service), admitted at the rate checkout can handle, with a signed access token required by the booking API. Bots are filtered before the queue |
| Browsing | Event pages, venue maps and search are cached at the CDN; seat availability is a short-TTL snapshot per section; the hold is the only authoritative check |
| Biggest traps | Locking seats in app server memory; holds that never expire; letting the on-sale spike hit the booking database directly |

## What's Being Tested

Ticketmaster is the standard **contention** problem (10.5), with an arrival spike on top:

- **Correctness under contention.** Thousands of people click the same good seats in the same second. Exactly one may win each seat. The interviewer wants the database (or one authoritative store) to make that decision atomically, not application code doing check-then-act, and not locks held in one server's memory.
- **A human in the loop.** Paying takes minutes. A seat must be reserved for the buyer during that time, but not forever: if they walk away, the seat must return to sale automatically. Holds with expiry, and the edge cases around expiry during payment, are the heart of the design.
- **Load far beyond capacity.** A stadium tour on-sale can bring millions of people for tens of thousands of seats, a ratio of 100:1 or more. No database scales to that arrival rate, and most of those people will leave without tickets anyway. The answer is to meter arrivals with a virtual waiting room and shed load as early and cheaply as possible (8.7).

Event browsing and search are standard read-heavy caching, worth a few minutes.

## Try It First

Attempt this in 45 minutes before reading on: design a ticketing system like Ticketmaster. Users browse events, view a venue's seat map, choose seats and pay. Popular events go on sale at a set time and sell out in minutes, with millions of people trying to buy at once. No seat may be sold twice.

## Requirements

### Functional

- Browse and search events; view event details and a seat map with availability.
- Select specific seats (reserved seating) or a quantity in a section (best available, or general admission).
- Hold selected seats for a limited time while paying; release them if the user abandons checkout.
- Pay and receive tickets.
- For high-demand on-sales, a fair queue that admits users in order.

### Non-functional

- Never sell the same seat twice. Never sell more general-admission tickets than capacity.
- Browsing: 100M page views a day; fast and highly available.
- On-sale: handle 10 million or more users arriving within minutes for an event with 50,000–80,000 seats.
- Holds expire reliably (no seat stuck unsold because of an abandoned checkout).
- Checkout latency: a hold confirmed or rejected in under a second for admitted users.
- Fairness: users who arrive at the same time have an equal chance; bots and scalpers are kept out as far as possible.

### Out of scope

- Resale marketplaces and ticket transfers.
- Dynamic pricing algorithms.
- Ticket scanning at the venue.
- Payment processing internals (11.24).

## Estimation

**Normal traffic.** 100M page views a day ≈ 1,200/s on average. Bookings outside on-sales are modest: a few hundred a second.

**On-sale for a stadium tour date.**

- Seats: 60,000.
- Arrivals: 10 million people in the first few minutes, many with several tabs and devices: tens of millions of requests per minute if they reach the origin directly.
- If each user refreshes the seat map every few seconds and tries to hold seats: millions of requests per second at the booking service.

**What the booking database can do.** A conditional update on a handful of seat rows takes well under a millisecond of work, but all seats for one event are hot, on one shard, contended. A realistic ceiling is a few thousand seat-hold transactions per second per event, and contention lowers it further as many requests target the same best seats.

**The mismatch:** millions of requests a second against a booking path that sustains thousands. That's a factor of 1,000. No caching or autoscaling closes it, because the scarce resource (seats) and the contended data (one event's seat rows) don't scale. The way out is to **not let most of the traffic reach booking**: queue it at the edge and admit people at a sustainable rate.

**Throughput of the sale.** If each admitted user takes about 3 minutes to pick seats and pay, buying an average of 3 seats, then 60,000 seats need 20,000 successful buyers. Admitting about 2,000 users a minute (with some leaving without buying) sells out in roughly 15–20 minutes. The waiting room's admission rate is set from this, and stops once inventory is gone.

**The waiting room's own load.** 10 million people checking their position every 15–30 seconds is **330,000–670,000 status requests a second**, the largest request rate of the whole sale and far more than booking ever sees. So the waiting room is sized for that, and its status call must not need a per-user lookup: each queue token carries the holder's sequence number (signed), the waiting room publishes one number per event, "admitted up to N", to the edge every second, and the edge computes position (`my_seq − N`) and estimated wait (position ÷ admission rate) by itself. The origin only issues 10 million queue tokens once and about 2,000 access tokens a minute.

**Storage.** 500,000 events a year × an average of 10,000 seats = 5 billion seat rows a year; about 100 bytes each ≈ 500 GB a year. Orders and tickets: tens of GB. Small.

## Storage Schema

**Events** (catalog, cached and indexed for search): `event_id`, `venue_id`, `name`, `performers`, `starts_at`, `on_sale_at`, `status`, `price_tiers`, `queue_enabled`.

**Venues and seat maps** (static per venue layout): sections, rows, seat coordinates for drawing the map. Cached at the CDN.

**Seats** (inventory per event; relational; sharded by `event_id` so an event's seats are together):

| Column | Notes |
|---|---|
| `event_id`, `seat_id` | primary key |
| `section`, `row`, `number`, `price_tier` | |
| `status` | `available`, `held`, `sold` |
| `hold_id` | which hold currently has it |
| `held_until` | hold expiry |
| `order_id` | when sold |
| `version` | optional, for optimistic concurrency |

```sql
CREATE INDEX seats_by_section ON seats (event_id, section, status);
CREATE INDEX seats_expired_holds ON seats (event_id, held_until) WHERE status = 'held';
```

**General-admission inventory** (per event, per tier): `(event_id, tier, capacity, sold, held)`, updated with atomic conditional increments.

**Holds**: `hold_id`, `event_id`, `user_id`, `seat_ids`, `created_at`, `expires_at`, `status` (`active`, `confirmed`, `expired`, `released`), `idempotency_key`, with `UNIQUE (user_id, idempotency_key)`.

**Orders and tickets**: `orders(order_id, user_id, event_id, hold_id UNIQUE, total, payment_id, status)` and `tickets(ticket_id, order_id, event_id, seat_id)` with a **unique constraint on `(event_id, seat_id)`**. Even if every other check had a bug, the database won't let two tickets exist for one seat.

**Queue state** (Redis or a purpose-built queue service, per event): a sequence counter for issuing positions, the "admitted up to" number, the current admission rate, and a record of issued tokens for abuse checks. Tokens are signed, so checking one needs no lookup.

## High-Level Design

```mermaid
graph LR
  U[Users] --> CDN[CDN edge<br/>event pages, venue maps,<br/>waiting room page]
  CDN --> WR[Waiting room service<br/>queue tokens, positions,<br/>admission]
  WR --> QS[(Queue state<br/>per event)]
  CDN --> GW[API gateway<br/>verifies access token,<br/>rate limits, bot checks]
  GW --> CAT[Catalog / search]
  CAT --> SC[(Search index + cache)]
  GW --> AV[Availability service<br/>seat map snapshots]
  AV --> AC[(Availability cache<br/>1-2 s TTL)]
  GW --> BK[Booking service]
  BK --> DB[(Seats, holds, orders<br/>sharded by event)]
  DB --> AV
  BK --> PAY[Payment service]
  SW[Hold sweeper] --> DB
  WR -->|admission rate from<br/>inventory + checkout load| BK
```

- **Browsing** (event pages, venue maps, search) is served from the CDN and caches.
- **On-sale traffic** lands on a static waiting-room page at the edge. The waiting room service issues queue tokens and admits users at a controlled rate, giving each admitted user a short-lived signed access token.
- **The booking API** (behind the gateway, which rejects requests without a valid access token for queued events) places holds with conditional updates, confirms orders after payment and releases holds.
- **A sweeper** marks expired holds; the availability service publishes seat map snapshots from the database a couple of times a second.

## API Design

```
GET  /v1/events?q=...&city=...&date_from=...            (cached)
GET  /v1/events/{id}                                     (cached at the CDN)
GET  /v1/events/{id}/availability                        (snapshot: per section counts + seat bitmap, 1-2 s old)

POST /v1/events/{id}/queue                               (join the waiting room)
  200: { "queue_token": "qt_...signed", "position": 184233, "estimated_wait_s": 1500 }
GET  /v1/queue/status        headers: Queue-Token: qt_...     (answered at the edge: token seq − "admitted up to")
  200: { "position": 2210, "estimated_wait_s": 70, "admitted": false }
  200: { "admitted": true, "access_token": "at_...signed(event, user, exp=10min)" }

POST /v1/events/{id}/holds
  headers: Authorization: <user>, Event-Access: at_..., Idempotency-Key: <uuid>
  body: { "seat_ids": ["S12-R4-7", "S12-R4-8"] }       // or { "section": "S12", "quantity": 2 }
  201: { "hold_id": "h_81723", "seats": [...], "expires_at": "2026-12-22T10:13:00Z" }
  409: { "error": "seats_unavailable", "unavailable": ["S12-R4-8"] }
  410: { "error": "sold_out" }

DELETE /v1/holds/{hold_id}                               (release early)

POST /v1/orders
  headers: Idempotency-Key: <uuid>
  body: { "hold_id": "h_81723", "payment_method_id": "pm_..." }
  201: { "order_id": "o_9", "tickets": [...] }
  409: { "error": "hold_expired" }                        (payment voided or refunded)
```

- Holds are **all-or-nothing**: either every requested seat is held, or none, with the list of seats that weren't available.
- The **access token** binds an admitted user to one event for a limited time; the gateway verifies it without calling the waiting room service, so the check is cheap.
- **Idempotency keys** on holds and orders mean retries from a struggling network never create two holds or charge twice (7.6).

## Detailed Design

### Preventing double booking

The wrong way is check-then-act in application code:

```typescript
const seat = await db.seats.get(eventId, seatId);
if (seat.status === "available") {
  await db.seats.update(eventId, seatId, { status: "held", holdId });   // two requests can both get here
}
```

Two requests read "available" before either writes, and both hold the same seat. Under on-sale contention this isn't rare; it's guaranteed.

**Let the database make the decision in one atomic statement** (10.5, 6.6). The condition and the change happen together, so only one request can match the row:

```sql
UPDATE seats
   SET status = 'held', hold_id = $hold, held_until = now() + interval '10 minutes'
 WHERE event_id = $event
   AND seat_id = ANY($seats)
   AND (status = 'available' OR (status = 'held' AND held_until < now()));
```

If the number of rows updated equals the number of requested seats, the hold succeeded. Otherwise, some seat was taken, and the whole hold must be undone, which is why it runs in a transaction:

```typescript
export async function placeHold(
  userId: string, eventId: string, seatIds: string[], idemKey: string, holdId = newId("h"),
): Promise<Hold> {
  const existing = await holds.findByIdempotencyKey(userId, idemKey);
  if (existing) return existing;                                // retried request: same answer

  const sorted = [...seatIds].sort();                            // consistent order avoids deadlocks

  return db.transaction(eventShard(eventId), async (tx) => {
    const updated = await tx.query<{ seat_id: string }>(
      `UPDATE seats
          SET status = 'held', hold_id = $1, held_until = now() + interval '10 minutes'
        WHERE event_id = $2 AND seat_id = ANY($3)
          AND (status = 'available' OR (status = 'held' AND held_until < now()))
        RETURNING seat_id`,
      [holdId, eventId, sorted]);

    if (updated.length !== sorted.length) {
      const got = new Set(updated.map((r) => r.seat_id));
      throw new ConflictError("seats_unavailable", sorted.filter((s) => !got.has(s))); // rolls back all
    }
    const hold = { holdId, eventId, userId, seatIds: sorted, expiresAt: addMinutes(new Date(), 10) };
    await tx.insert("holds", { ...hold, status: "active", idempotencyKey: idemKey });
    return hold;
  }).catch(async (err) => {
    // A concurrent retry with the same key committed first: return its hold, not a 409.
    if (isUniqueViolation(err, "holds_user_idem_key")) return holds.findByIdempotencyKey(userId, idemKey);
    throw err;
  });
}
```

- **All or nothing:** a buyer who wants two seats together doesn't want one of them. If any seat fails, the transaction rolls back and the others are untouched.
- **Consistent lock order:** sorting seat IDs means two transactions wanting overlapping seats lock them in the same order, avoiding deadlocks (6.6).
- **Expired holds are available** directly in the condition, so a seat becomes buyable the instant its hold expires, without waiting for any cleanup job.
- **Per-user limits** (at most 6 tickets per event) are checked in the same transaction against the user's active holds and orders, after locking that user's row for the event (`SELECT ... FOR UPDATE` on a `user_event_limits` row), so two simultaneous holds by one user can't both pass the check.
- **Concurrent retries:** the fast-path lookup can miss a retry that's still in flight; the unique `(user_id, idempotency_key)` constraint makes the second insert fail, and it returns the first hold.

**Confirming** after payment:

```sql
UPDATE seats SET status = 'sold', order_id = $order
 WHERE event_id = $event AND hold_id = $hold AND status = 'held' AND held_until > now();
```

Only the holder (by `hold_id`) can confirm, and only before expiry. Then the tickets are inserted, and the unique constraint on `(event_id, seat_id)` in the tickets table is the final guard: a ticket for an already-sold seat can't exist, whatever bug got that far.

**General admission** (no specific seats) is the same idea on a counter:

```sql
UPDATE ga_inventory SET held = held + $qty
 WHERE event_id = $e AND tier = $t AND sold + held + $qty <= capacity;
```

A counter can't expire lazily the way seat rows do: `held` only goes down when something decrements it. So for general admission the sweeper runs every few seconds and, in one transaction per expired hold, moves the hold from `active` to `expired` (conditionally) and decrements `held` only if that status change happened, so each hold's quantity comes back exactly once. Sweeper lag leaves tickets briefly unsellable, never oversold.

### Why not lock seats in app server memory

A tempting shortcut: keep a map of held seats in the booking server's memory, or use a mutex per seat. It fails in every direction:

- **There are many app servers.** A lock in server A's memory means nothing to server B, which happily holds the same seat. Routing all requests for an event to one server makes that server a single point of failure and a bottleneck.
- **Processes restart.** A deploy or crash wipes every hold, so users mid-payment lose their seats, or worse, seats held in memory but never written are double-sold after the restart.
- **Expiry needs a clock and a cleanup** that also lives in that one process.
- **Nothing else can see it:** the availability map, support tools and the sweeper all read the database.

Holds must live in shared, durable state that every server reads and that survives restarts. The database is the natural place. A shared in-memory store like Redis can act as a fast gate in front of it (below), but the database remains the source of truth.

### Seat holds that expire

A hold is a reservation with a deadline:

- `status = 'held'`, `hold_id`, `held_until = now() + 10 minutes` on each seat, plus a `holds` row with the user and expiry.
- **Expiry is enforced lazily:** every query that asks "is this seat available?" treats `held` with `held_until < now()` as available. A hold therefore ends exactly on time, even if no job runs.
- **A sweeper** periodically resets expired holds to `available` and marks their `holds` rows `expired`, using the partial index on `held_until` (scan only expired held seats, never the whole table, 5.17). This keeps the availability map honest and the data tidy. The sweeper's updates are conditional (`WHERE hold_id = $h AND held_until < now()`), so it can never release a hold that was just confirmed or extended.
- **The user sees a countdown** and can release early (`DELETE /holds/{id}`), which returns seats to sale immediately.
- **Extending during payment:** when the user submits payment, the hold is extended by a couple of minutes (conditionally, if it's still theirs and unexpired), so a slow payment provider doesn't make the hold expire mid-charge.

**Holds that never expire** are a classic failure. A user selects four front-row seats, gets distracted and closes the tab. Without expiry, those seats are stuck as `held` forever, unsold at a sold-out show. Even a hold system with a cleanup job is fragile if the condition doesn't treat expired holds as available: when the job lags or fails, seats stay stuck. Lazy expiry in the condition plus a sweeper covers both.

**Payment and expiry together.** The sequence at checkout:

1. Extend the hold by a short grace period (conditional on still holding it).
2. Authorize the payment with an idempotency key derived from the hold ID.
3. Confirm the seats with the conditional update (`hold_id` matches, not expired).
4. If confirmation succeeds, insert tickets and capture the payment.
5. If confirmation fails (the hold expired despite everything), void the authorization and tell the user. Nobody is charged for seats they didn't get.

Authorizing before confirming, and capturing only after, means the failure case costs a voided authorization instead of a refund.

### A virtual waiting room for on-sale spikes

When 10 million people arrive for 60,000 seats, the booking system can't serve them all at once, and doesn't need to: at most 20,000 or so will buy. The waiting room's job is to make that controlled and fair instead of a crash.

```mermaid
sequenceDiagram
  participant U as User
  participant E as CDN edge
  participant W as Waiting room service
  participant G as API gateway
  participant B as Booking service
  U->>E: GET event page (on-sale started)
  E-->>U: static waiting room page (cached at edge)
  U->>W: join queue (bot checks first)
  W-->>U: queue_token (signed, position)
  loop every 15-30 s
    U->>W: status(queue_token)
    W-->>U: position, estimated wait
  end
  W->>W: admit next N users per minute<br/>(rate from checkout capacity + inventory)
  U->>W: status(queue_token)
  W-->>U: admitted + access_token (10 min)
  U->>G: POST /holds (access_token)
  G->>G: verify token signature + event + expiry
  G->>B: place hold
```

How it works:

1. **Before the on-sale,** the event is flagged `queue_enabled`. The event page's buy button, and every booking API for that event, require an access token.
2. **Arrival:** visitors get a static waiting-room page from the CDN, so the arrival spike hits the edge, which is built for it, not the origin.
3. **Joining:** the client asks the waiting room service for a queue token, after bot checks (CAPTCHA, device and account signals, verified-fan registration). The token is signed and records the user, the event and the position.
4. **Ordering and fairness:** users who arrive *before* the on-sale time are given **random** positions among themselves (their tokens get sequence numbers when the queue opens) (so a script that connects at 9:59:59.999 has no advantage over a person who arrived at 9:58); users who arrive after are placed in arrival order.
5. **Waiting:** the client checks its status every 15–30 seconds, and the edge answers from the signed token's sequence number and the published "admitted up to" number, with no call to the origin. At 330,000–670,000 checks a second, that's the only way this call stays cheap.
6. **Admission:** the waiting room admits users in order at a controlled rate, sized so that admitted users can complete checkout without overloading booking: roughly (sustainable checkouts per minute ÷ expected conversion), adjusted live from booking latency and error rates (backpressure, 8.7).
7. **Access token:** an admitted user gets a signed token valid for about 10 minutes for this event. The gateway verifies the signature, event and expiry locally on every booking call, and rejects requests without one, before they reach booking.
8. **Sold out:** when inventory (seats available plus active holds that may expire) reaches zero, the waiting room stops admitting and tells everyone still waiting immediately, rather than letting them wait for nothing. If holds expire and seats come back, admission resumes for a few more users.

**Why the spike can't hit the booking database directly.** Without the waiting room, millions of users hammer the seat map and hold endpoints simultaneously. Requests contend on the same rows, the database's connection pool and locks saturate, latency climbs until requests time out, clients retry (multiplying load), and the system serves almost nobody, often collapsing entirely at the exact moment it matters. Autoscaling app servers makes it worse, because more servers mean more concurrent transactions against the same rows. The waiting room turns an uncontrolled spike into a steady flow the booking path is sized for.

**Bots and scalpers** are the waiting room's other job: per-account and per-payment-method ticket limits, verified accounts or pre-registration lotteries for the biggest events, CAPTCHA at queue entry, rate limits per IP and device (5.13), and detection of many accounts behind one payment card or device. Access tokens are bound to the account, so they can't be shared.

### Extreme contention (if asked)

Even with a waiting room, the best seats are contested.

**A fast gate in Redis** can reject most losing requests before they reach the database, the technique 11.17 (flash sale) builds its whole design on. For seats, the one rule specific to this page is cleanup: the gate must be all-or-nothing across a multi-seat request and undone whenever the database says no, or good seats stay blocked at the gate after the database has released them.

```typescript
// All-or-nothing: claim every seat key or none. Keys share a hash tag, so they sit on one node.
const GATE = `
  for _, k in ipairs(KEYS) do if redis.call('EXISTS', k) == 1 then return 0 end end
  for _, k in ipairs(KEYS) do redis.call('SET', k, ARGV[1], 'PX', ARGV[2]) end
  return 1`;
// Delete only the keys this hold still owns.
const UNGATE = `
  for _, k in ipairs(KEYS) do if redis.call('GET', k) == ARGV[1] then redis.call('DEL', k) end end`;

export async function holdWithGate(userId: string, eventId: string, seatIds: string[], idemKey: string) {
  const keys = seatIds.map((s) => `seat:{${eventId}}:${s}`);
  const holdId = newId("h");
  if (!(await redis.eval(GATE, keys, [holdId, String(HOLD_MS)]))) throw new ConflictError("seats_unavailable");
  try {
    return await placeHold(userId, eventId, seatIds, idemKey, holdId);   // the database still decides
  } catch (err) {
    await redis.eval(UNGATE, keys, [holdId]);                             // rollback: free the gate too
    throw err;
  }
}
```

Releasing, confirming or sweeping a hold runs `UNGATE` as well. The key's TTL equals the hold's expiry, so a key that cleanup misses blocks a seat for at most one hold period and can never sell it: the database remains the source of truth, and if Redis fails the gate is bypassed. For general admission, see 11.17's split counters.

**Best-available allocation by a single writer:** instead of everyone clicking specific seats, users ask for "2 tickets in section 112", and one allocator per event (or per section) processes requests in order from a partitioned queue, choosing seats itself (10.5). There's no contention on individual rows because only one process writes them. That's how very large on-sales often work: picking specific seats is a feature for less contended events.

### Caching event browsing

Outside on-sales, the system is a read-heavy catalog:

- **Event pages, venue maps, performer pages and images** are effectively static and served from the CDN with long TTLs, purged on change (5.7).
- **Search** ("concerts in Chicago this weekend") uses a search index (5.15) with results cached for minutes.
- **Seat availability** is the dynamic part. Reading the seats table for every seat map view during an on-sale would hammer the very rows being booked. Instead, the availability service builds a **snapshot** per event every second or two from the database (per-section counts and a compact bitmap of available seats) and serves it from a cache. Users see availability that may be a second or two old, so occasionally a seat shown as free is already taken. The hold's conditional update is the authoritative check, and the client shows "those seats were just taken" and refreshes the map. That's an acceptable experience; reading live seat state for millions of viewers isn't an acceptable load.
- During a queued on-sale, only admitted users see the seat map, which limits its load too.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| On-sale arrival spike | Millions of requests per minute | Static waiting room at the edge; admission at a sustainable rate; gateway rejects booking calls without access tokens |
| Contention on best seats | Many conditional updates fail | Fast fail with clear errors; Redis gate in front; best-available allocation by a single writer per event |
| Booking database slow | Holds time out | Waiting room lowers admission rate automatically (backpressure); bounded queues and timeouts |
| Sweeper falls behind | Expired holds shown as held | Lazy expiry in every availability condition; seats are buyable regardless |
| Payment provider slow | Holds near expiry | Hold extended on payment submission; authorize before confirming; void on failure |
| Redis gate lost | More traffic to the database | Database still enforces correctness; admission rate drops while it's down |
| Waiting-room status polling | 330,000–670,000 requests/s | Status computed at the edge from signed tokens and one published number; no per-user lookup |
| Bots | Tickets taken by scalpers | Pre-registration, CAPTCHA, per-account limits, device and payment signals, random ordering for early arrivals |
| Duplicate requests | Two holds or charges | Idempotency keys on holds and orders; unique `hold_id` on orders; unique `(event_id, seat_id)` on tickets |

## Distinctive Component

**Holds with expiry, enforced by the database, behind a waiting room.** Each hold is a single conditional update that only one request can win, all-or-nothing across seats, with expiry built into the availability condition so seats return to sale on time without depending on a job; confirmation requires the hold's ID before its deadline, and a unique constraint on tickets is the last line of defense. In front of that, a waiting room at the edge turns millions of simultaneous arrivals into a steady, fair flow sized to what the booking path can sustain. Correctness comes from the first part; survival on on-sale day comes from the second.

## With More Time

- **Resale and transfers** with the same seat-ownership guarantees.
- **Dynamic pricing** based on demand during the sale.
- **Lottery-based sales** (register in advance, winners get access codes) for the most extreme demand.
- **Mobile tickets with rotating barcodes** to prevent screenshot resale.
- **Multi-region:** the catalog and waiting room globally distributed; booking for an event in one region (its seats live on one shard).
- **Analytics** on queue behavior, conversion and bot detection.

## Trade-offs

- **Database conditional updates vs distributed locks:** one atomic statement per hold, with the database as the single source of truth. Distributed locks add leases and fencing for no benefit (7.5).
- **Lazy expiry plus sweeper vs sweeper only:** seats free up exactly on time even when the sweeper lags. The cost is that every availability query includes the expiry condition.
- **Waiting room vs letting everyone in:** the system survives and users get a predictable wait. The cost is a queue experience and infrastructure to run it.
- **Availability snapshots vs live reads:** the seat map scales to millions of viewers. The cost is occasional "seat just taken" errors.
- **Pick-your-seat vs best-available:** choice for users vs much lower contention. Best-available with a single writer is the better fit for the most extreme on-sales.
- **Authorize, confirm, then capture:** nobody is charged for seats they didn't get. The cost is a more complex checkout sequence.

## Gotchas

- **Locking seats in app server memory.** Other servers can't see the lock, restarts lose it, and expiry lives in one process. Holds belong in shared, durable state, enforced by conditional updates in the database.
- **Holds that never expire.** Abandoned checkouts leave seats stuck unsold. Give every hold a `held_until`, treat expired holds as available in every condition, sweep them in the background, and confirm only before expiry.
- **Letting the on-sale spike hit the booking database directly.** Contention and retries collapse the system at the moment it matters. Queue users in a waiting room at the edge and admit them at a sustainable rate, with access tokens checked at the gateway.
- **Check-then-act** to decide seat availability.
- **Partial multi-seat holds,** giving a buyer one of the two seats they wanted.
- **Live seat-map reads** from the seats table for every viewer.
- **Charging before confirming the hold,** then needing refunds when it expired.
- **First-come-first-served on early arrivals,** rewarding bots that connect a millisecond before the sale.
- **A waiting-room status call that hits the origin,** so the queue meant to protect the system becomes its biggest load.

## Interview Questions

**Q (High): How do you make sure two people can't buy the same seat?**

Answer: The database decides atomically. A hold is one conditional update: set the seat to held with my hold ID and an expiry, where the seat is available or its hold has expired. Only one transaction can match a given row. Multi-seat holds run in a transaction and require every row to update, or they roll back. Confirming requires the same hold ID and an unexpired hold. Tickets have a unique constraint on event and seat, so even a bug further up can't produce two tickets for one seat.

The trap: "Read the seat; if it's available, update it": check-then-act in application code, where two requests both read `available`.

**Q (High): A user holds two seats and closes the browser. What happens to the seats?**

Answer: The hold has `held_until` 10 minutes ahead. Every availability check treats a held seat with an expired `held_until` as available, so the seats become buyable the instant the hold expires, with no job required. A sweeper later resets their status for tidiness and marks the hold expired, using an index on expired holds and conditional updates so it can't release a hold that was just confirmed. The user can also release a hold early, which frees the seats immediately.

The trap: "A cron job releases abandoned holds every hour": expiry that depends entirely on a cleanup job, or holds that never expire, so front-row seats sit unsold at a sold-out show.

**Q (High): 10 million people show up at 10 a.m. for 60,000 seats. What happens?**

Answer: They don't reach booking all at once. The event is queue-enabled: visitors get a static waiting-room page from the CDN, pass bot checks and receive signed queue tokens, with early arrivals randomized and later ones in arrival order. A waiting room service admits users at a rate the booking path can sustain, adjusted live from its latency and remaining inventory, and gives each a short-lived access token. The gateway rejects booking calls without one. When inventory runs out, everyone still waiting is told immediately.

The trap: "Autoscale the booking service and add read replicas": letting the on-sale spike hit the booking database directly, where more servers mean more contention on the same rows.

**Q (High): The user's hold expires while their card is being charged. What happens?**

Answer: The checkout sequence prevents most cases and handles the rest. On payment submission, the hold is extended conditionally by a short grace period. Payment is authorized first, not captured. Then the seats are confirmed with a conditional update requiring the hold ID and an unexpired hold. If confirmation succeeds, tickets are issued and the payment captured. If it fails, the authorization is voided and the user is told the seats were released. Nobody pays for seats they didn't get.

The trap: Capturing payment first and confirming later, so an expired hold means a charged customer with no tickets.

**Q (High): Why not keep holds in a map in the booking server's memory? It's much faster.**

Answer: Because there are many booking servers, and a hold in one server's memory is invisible to the others, which will happily hold the same seat. A restart or crash wipes the holds, so users lose seats mid-checkout or seats get double-sold after recovery. Expiry would depend on that one process's timers, and nothing else, like the seat map or support tools, can see the state. Holds need shared, durable state. A shared Redis gate can speed things up, but the database stays authoritative.

The trap: "A `ConcurrentHashMap` of held seats with a mutex per seat is fastest": locking seats in app server memory, which other servers can't see and a restart wipes.

**Q (Medium): How do you show the seat map to millions of people without hammering the seats table?**

Answer: Serve a snapshot. An availability service reads the event's seats every second or two and builds per-section counts and a compact bitmap of available seats, cached and served to every viewer. Event pages and venue layouts are static on the CDN. The map can be a second or two stale, so a seat shown as free may already be taken. The hold's conditional update is the real check, and the client shows "just taken" and refreshes. During queued on-sales, only admitted users see the map.

The trap: Querying live seat status for every map view, putting read load on exactly the rows under write contention.

**Q (Medium): How do you make the queue fair and keep bots out?**

Answer: Users who arrive before the on-sale time get random positions among themselves, so connecting a millisecond early gives no advantage; later arrivals queue in order. Entry requires passing bot checks such as CAPTCHA and device and account signals, and for the biggest events, verified pre-registration or a lottery. Queue and access tokens are signed and bound to the account. Per-account and per-payment-method ticket limits, and detection of many accounts sharing a card or device, stop scalpers buying in bulk.

The trap: Strict first-come-first-served from the moment the page opens, which rewards bots with the fastest connections.

**Q (Medium): A user selects four seats. Two are available, two were just taken. What happens?**

Answer: The hold is all-or-nothing. The conditional update runs in a transaction and returns the seats it updated; if that's fewer than four, the transaction rolls back, so the two available seats aren't held, and the response lists the unavailable ones. The client refreshes the map. Seat IDs are sorted before locking, so overlapping requests lock rows in the same order and don't deadlock.

The trap: Holding the two available seats anyway, leaving the user with a partial hold they didn't ask for, or locking seats in request order and causing deadlocks.

**Q (Medium): When would you use Redis instead of only the database for holds?**

Answer: At extreme contention, as a fast gate in front of the database: one Lua script claims every requested seat key or none, with a TTL equal to the hold's expiry, and rejects most losing requests in microseconds. Winners still do the database conditional update, which remains the source of truth. If the database rejects the hold, or the hold is later released, confirmed or swept, the gate keys owned by that hold are deleted, so seats aren't blocked at the gate after the database freed them. If Redis fails, the system falls back to the database alone with a lower admission rate.

The trap: "`SET NX` on each seat and we're done": making Redis the only record of holds, so a failure or eviction loses them, or never deleting gate keys when the database rolls back, so free seats look taken for 10 minutes.

**Q (Low): How would best-available allocation reduce contention?**

Answer: Instead of everyone requesting specific seats, users request a quantity in a section or price level, and one allocator per event or section processes requests in order from a partitioned queue, choosing seats itself. Because only one process writes those seats, there's no row contention, and seats can be assigned in a sensible order, keeping groups together. It's how the largest on-sales often work; picking specific seats suits less contested events.

The trap: Assuming more database replicas or app servers will solve contention on the same rows.

**Q (Low): How do you sell general admission tickets without overselling?**

Answer: Keep an inventory row per event and tier with capacity, sold and held counts, and hold with one atomic conditional update: increase `held` by the quantity only if `sold + held + quantity <= capacity`. A counter can't expire lazily, so the sweeper returns expired holds' quantities every few seconds, in one transaction per hold with a conditional status change, so each comes back exactly once. Confirming moves the quantity from held to sold. Under extreme demand, split counters in Redis (11.17) filter losers first.

The trap: Reading the remaining count, checking it in code and then writing, which oversells under concurrency.

## Mid vs Senior vs Staff

- **Mid-level:** seats with statuses, holds with an expiry and a cleanup job, a payment step, caching for event pages. Uses a database transaction or lock to prevent double booking.
- **Senior:** conditional updates with lazy expiry and all-or-nothing multi-seat holds; confirmation tied to the hold ID; a unique constraint as the final guard; the authorize-confirm-capture sequence; a waiting room with signed access tokens checked at the gateway; availability snapshots instead of live reads.
- **Staff:** sizes the on-sale (arrivals vs sustainable checkout rate) and sets admission from it with live backpressure; designs fairness (randomized early arrivals) and anti-bot measures as product requirements; chooses best-available with single writers for extreme events; plans how each component degrades (Redis gate lost, sweeper lag, payment slowness) without ever risking a double sale.

## Self-Assessment

- [ ] Write the conditional update for a hold, including expired holds, and make multi-seat holds all-or-nothing.
- [ ] Explain why app-memory locks fail and where holds must live.
- [ ] Design hold expiry that works even when the cleanup job is late.
- [ ] Order the checkout steps so no one is charged for seats they didn't get.
- [ ] Design a waiting room: tokens, admission rate, fairness, access tokens and sold-out handling.
- [ ] Explain how the seat map is served without load on the seats table.

## Links

- **Reuses:** [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [5.13 Rate limiter](../phase-05-building-blocks/13-rate-limiter.md), [6.6 Locking and concurrency control](../phase-06-databases/06-locking-and-concurrency-control.md), [8.7 Backpressure and load shedding](../phase-08-apis-and-architecture/07-backpressure-and-load-shedding.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md)
- **Next:** [11.16 Hotel booking](16-hotel-booking.md)
