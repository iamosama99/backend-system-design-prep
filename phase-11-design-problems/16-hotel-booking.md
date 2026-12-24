# 11.16 Hotel Booking

## Quick Reference

| | |
|---|---|
| Core problem | Sell room-nights across date ranges without overselling, while serving a search load a thousand times bigger than the booking load |
| Inventory model | One row per **hotel, room type and night**: `total_rooms`, `reserved_rooms`. A booking reserves a count of a room type, not a specific room; rooms are assigned at check-in |
| Reserving a range | One transaction on the hotel's shard: lock the nights in date order, update every night with a condition (`reserved + n <= limit`), and require that **all** nights updated, or roll back |
| Overbooking | A per-hotel, per-room-type policy: the limit is `total × (1 + overbook_ratio)`, chosen from no-show rates, with a plan for guests who can't be accommodated |
| Idempotency | An `Idempotency-Key` stored uniquely with the reservation in the same transaction; payment keys derived from the reservation ID. A retry returns the original booking, or resumes its payment |
| Paying upfront | Reserve the nights as `pending_payment`, then authorize → confirm (conditional, before the hold expires) → capture; void the authorization if the hold expired first |
| Search vs booking | Search reads a cached, eventually consistent read model (availability and lowest prices per hotel per date); booking does the authoritative check on the primary. "Just sold out" at booking time is an accepted outcome |
| Biggest traps | Availability stored as one row per hotel; booking a date range one night at a time, leaving partial bookings; a retried request booking twice |

## What's Being Tested

Hotel booking looks like Ticketmaster (11.15) without the on-sale spike, and it's tested for different reasons:

- **Data modeling from access patterns** (6.1). How you represent availability decides everything else. The interviewer wants to see a model that's per date and per room type, and that lets the database enforce "never more bookings than rooms" with simple conditional updates.
- **Atomicity across rows.** A stay is several nights. All must be reserved together or none. That's a transaction question (6.5): one transaction, on one shard, with a condition on every row, and a check that every row was updated.
- **Idempotency.** Booking involves money and a flaky network between the user and the server. A retried request must never produce two reservations or two charges (7.6).
- **Read/write separation with honest consistency.** Search is enormous and can be stale; booking is small and must be exact. Candidates who try to make search perfectly consistent, or who let booking trust search results, both miss the point.

It also opens a short business discussion about overbooking, which is a deliberate policy hotels use, not a bug.

## Try It First

Attempt this in 45 minutes before reading on: design the booking backend for a hotel reservation platform like Booking.com. Users search hotels in a city for a date range, see available room types and prices, and book. Bookings span multiple nights. Hotels may allow limited overbooking. No room type may be sold beyond its limit on any night.

## Requirements

### Functional

- Search hotels by location, dates and number of guests, with prices and availability.
- View a hotel's room types, rates and availability for chosen dates.
- Book one or more rooms of a room type for a date range, paying now or guaranteeing with a card.
- Cancel or modify a reservation within the rate's rules.
- Hotels manage their room inventory, rates and overbooking policy.

### Non-functional

- 1 million hotels; 100 million searches a day; 2 million bookings a day.
- Search p99 under 500 ms; booking p99 under 2 seconds.
- Never reserve more than the allowed limit for any room type on any night.
- No duplicate bookings or charges from retries.
- Search results can be minutes old; booking must be exact.

### Out of scope

- Payment processing internals (11.24), loyalty programs and reviews.
- Search ranking and personalization.
- Assignment of specific room numbers (done by the hotel at check-in).

## Estimation

**Look-to-book ratio.** 100M searches vs 2M bookings is 50:1 by request count, but each search covers many hotels and nights: a city search for a 3-night stay might evaluate 2,000 hotels × 3 nights. In terms of inventory rows read, searches outnumber bookings by thousands to one. That ratio is the reason search and booking are separate paths.

**Traffic.**

- Searches: 100M/day ≈ 1,200/s on average, about 5,000/s at peak.
- Bookings: 2M/day ≈ 23/s on average, about 100/s at peak. Small, even with every booking touching several rows.

**Inventory rows.** 1M hotels × an average of 5 room types × 365 nights × 2 years bookable ahead ≈ **3.65 billion rows**. At about 50 bytes each, about 180 GB, plus indexes. That needs sharding for size and maintenance, but the write rate is low.

**Contention.** Bookings are spread across a million hotels. Even a popular hotel gets a few bookings a minute. The busiest rows (a big conference hotel on the conference dates) see bursts of contention, but nothing like a ticket on-sale. Plain row-level conditional updates are enough.

**Reservations.** 2M/day × about 2 KB ≈ 4 GB/day; years of history in hundreds of GB.

## Storage Schema

**Room types** (per hotel): `hotel_id`, `room_type_id`, `name`, `max_occupancy`, `total_rooms`, `overbook_ratio`.

**Inventory** (one row per hotel, room type and night; relational; **sharded by `hotel_id`**):

```sql
CREATE TABLE room_inventory (
  hotel_id        BIGINT NOT NULL,
  room_type_id    BIGINT NOT NULL,
  stay_date       DATE   NOT NULL,          -- the night of this date
  total_rooms     INT    NOT NULL,          -- physical rooms of this type available that night
  overbook_limit  INT    NOT NULL,          -- total_rooms * (1 + overbook_ratio), rounded down
  reserved_rooms  INT    NOT NULL DEFAULT 0,
  PRIMARY KEY (hotel_id, room_type_id, stay_date),
  CHECK (reserved_rooms >= 0 AND reserved_rooms <= overbook_limit)
);
```

The `CHECK` constraint is a backstop: even a buggy update can't push a night past its limit.

**Rates** (per hotel, room type, rate plan and night): `price`, `currency`, cancellation policy, whether payment is upfront. Rates vary by night, so a stay's price is the sum of its nights' prices.

**Reservations** (also sharded by `hotel_id`, with a copy or index by `guest_id` for "my trips"):

| Column | Notes |
|---|---|
| `reservation_id` | |
| `hotel_id`, `room_type_id`, `rate_plan_id` | |
| `check_in`, `check_out` | check-out exclusive: nights are `[check_in, check_out)` |
| `rooms` | number of rooms |
| `guest_id`, `guest_details` | |
| `status` | `pending_payment`, `confirmed`, `cancelled`, `expired`, `checked_in`, `completed`, `no_show` |
| `hold_expires_at` | for pending reservations |
| `price_breakdown`, `total`, `currency` | snapshot at booking time |
| `payment_id` | |
| `idempotency_key` | `UNIQUE (guest_id, idempotency_key)` |
| `created_at`, `version` | |

**Search read model** (derived, in a search index and caches): per hotel, per night, per room type, `available = overbook_limit − reserved_rooms` (or a coarser "rooms left" bucket) and the lowest price, plus static hotel attributes for filtering. Updated from inventory and rate changes through change data capture.

## High-Level Design

```mermaid
graph LR
  U[Users] --> GW[API gateway]
  GW --> SRCH[Search service]
  SRCH --> SC[(Search result cache)]
  SRCH --> SIDX[(Search index:<br/>hotels + availability<br/>+ lowest prices by night)]
  GW --> HOT[Hotel detail service]
  HOT --> HC[(Hotel / rate cache)]
  HOT --> PRI
  GW --> BK[Booking service]
  BK --> PRI[(Inventory + reservations<br/>sharded by hotel_id)]
  BK --> PAY[Payment service]
  PRI -->|CDC| K[[Change stream]]
  K --> UPD[Read model updater]
  UPD --> SIDX
  UPD --> HC
  SW[Hold expiry sweeper] --> PRI
  EXT[Hotel PMS / channel managers] <-->|inventory + rate sync| INV[Inventory service] --> PRI
```

- **Search** never touches the inventory database. It reads a search index (built from change events) and caches results by query.
- **The hotel detail page** reads fresher data: rates and availability from a cache that's updated within seconds, or from replicas.
- **Booking** goes to the primary inventory database on the hotel's shard, where the authoritative check happens in one transaction.
- **Hotels' own systems** (property management systems and channel managers that also sell to other sites) sync inventory and rates through an inventory service.

## API Design

```
GET /v1/search?city=lisbon&check_in=2027-03-12&check_out=2027-03-15&guests=2&rooms=1&sort=price
  200: { "hotels": [ { "hotel_id": "h_55", "name": "...", "from_price_total": 420.00,
                        "availability_hint": "few_left" } ], "cursor": "..." }   (cached, minutes old)

GET /v1/hotels/{id}/offers?check_in=...&check_out=...&guests=2
  200: { "room_types": [ { "room_type_id": "rt_2", "name": "Double, sea view",
           "available": 3, "rate_plans": [ { "rate_plan_id": "rp_flex", "total": 465.00,
           "nightly": [150, 150, 165], "free_cancel_until": "2027-03-10" } ] } ] }

POST /v1/reservations
  headers: Idempotency-Key: 0d3c...
  body: { "hotel_id": "h_55", "room_type_id": "rt_2", "rate_plan_id": "rp_flex",
          "check_in": "2027-03-12", "check_out": "2027-03-15", "rooms": 1,
          "guest": {...}, "quoted_total": 465.00, "payment_method_id": "pm_..." }
  201: { "reservation_id": "r_81723", "status": "confirmed", "total": 465.00 }
  409: { "error": "unavailable", "nights": ["2027-03-14"] }
  409: { "error": "price_changed", "new_total": 480.00 }

POST  /v1/reservations/{id}/cancel
PATCH /v1/reservations/{id}       { "check_in": "...", "check_out": "..." }   (modify dates)
GET   /v1/reservations/{id}
```

- The client sends the **total it was quoted**. If rates changed between viewing and booking, the server returns `price_changed` rather than charging a different amount.
- `409 unavailable` names the night that failed, so the client can suggest other dates or room types.

## Detailed Design

### Inventory as one row per room type per night

Start from the queries (6.1):

- **Booking:** "Can I reserve 1 Double room at hotel 55 for the nights of 12, 13 and 14 March, and if so, reserve it?" This must be exact and atomic.
- **Hotel page:** "How many of each room type are free for these nights?" Fresh, but read-only.
- **Search:** "Which hotels in Lisbon have any room for 2 guests for these nights, and from what price?" Massive and can be stale.

Each night of each room type is an independent quantity with its own capacity, so the natural unit is a row per `(hotel, room type, night)` holding how many rooms exist and how many are reserved. A booking for three nights touches three rows; availability for a stay is the minimum across its nights.

**The wrong models:**

- **One row per hotel** with availability stored as a blob (a JSON map of dates and room types to counts). Every booking at that hotel reads, modifies and rewrites the same row. Concurrent bookings either serialize on one row lock (every booking at a busy hotel waits for every other) or, with read-modify-write in code, overwrite each other's changes and oversell (6.6). The database also can't enforce a limit inside a blob, and you can't query "nights with fewer than 2 rooms" without parsing it.
- **A row per hotel per night** (all room types together) has the same blob problem at a smaller scale and mixes room types that have separate capacities.
- **One row per physical room per night** works and is sometimes used (it maps directly to "room 412 is booked"), but booking must then find and lock *specific* free rooms, producing more rows and more contention for no benefit, since guests book a room type and the hotel assigns the room at check-in. Count-based rows per room type keep each booking to one update per night.

**Why counts are safe.** A row holds `reserved_rooms` and `overbook_limit`, and every change is a conditional increment, so the database guarantees `reserved_rooms` never exceeds the limit, plus a `CHECK` constraint as a backstop.

### Reserving a date range atomically

A 3-night booking must reserve all three nights or none. Booking one night at a time, in separate transactions or separate API calls, fails the moment the third night is full: the first two are already reserved, and the code must remember to undo them. If it crashes or times out between steps, those nights stay reserved for a booking that doesn't exist. That's a partial booking, and it silently reduces sellable inventory.

**One transaction, one shard, a condition on every row:**

```typescript
export async function reserveRange(
  tx: Tx, hotelId: string, roomTypeId: string, checkIn: string, checkOut: string, rooms: number,
): Promise<void> {
  const nights = nightsBetween(checkIn, checkOut);                    // [check_in, check_out)

  // 1. Lock the nights in date order. Every booking locks in the same order, so overlapping
  //    bookings queue behind each other instead of deadlocking.
  const rows = await tx.query<{ stay_date: string; reserved_rooms: number; overbook_limit: number }>(
    `SELECT stay_date, reserved_rooms, overbook_limit FROM room_inventory
      WHERE hotel_id = $1 AND room_type_id = $2 AND stay_date >= $3 AND stay_date < $4
      ORDER BY stay_date
      FOR UPDATE`,
    [hotelId, roomTypeId, checkIn, checkOut]);

  if (rows.length !== nights.length) throw new ConflictError("unavailable", missingNights(nights, rows)); // not on sale
  const full = rows.filter((r) => r.reserved_rooms + rooms > r.overbook_limit).map((r) => r.stay_date);
  if (full.length > 0) throw new ConflictError("unavailable", full);  // the whole transaction rolls back

  // 2. Increment every night. The condition repeats the check, and the CHECK constraint backs it up.
  const updated = await tx.query(
    `UPDATE room_inventory SET reserved_rooms = reserved_rooms + $5
      WHERE hotel_id = $1 AND room_type_id = $2 AND stay_date >= $3 AND stay_date < $4
        AND reserved_rooms + $5 <= overbook_limit`,
    [hotelId, roomTypeId, checkIn, checkOut, rooms]);
  if (updated.rowCount !== nights.length) throw new ConflictError("unavailable", []);
}
```

Why this is correct and efficient:

- **Atomicity:** the transaction commits every night or none. A failure on any night aborts all of them, and a crash before commit leaves nothing behind.
- **Isolation without serializable:** `SELECT ... FOR UPDATE` locks exactly the nights involved, and the conditional `UPDATE` re-checks under the lock. This is correct under the default Read Committed isolation level; serializable isn't needed (6.5).
- **Deadlock avoidance:** two bookings for overlapping ranges (12–15 and 13–16 March) both lock in ascending date order, so one waits for the other rather than each holding a night the other needs (6.6).
- **One shard:** all of a hotel's inventory rows live on the same shard (sharded by `hotel_id`), so this is a local transaction. No cross-shard coordination is ever needed for a booking.
- **Short transactions:** lock, check, update, insert the reservation, commit. Payment calls never happen while these locks are held.

A simpler variant skips the `SELECT ... FOR UPDATE` and relies on the conditional `UPDATE` alone, checking `rowCount === nights.length` and rolling back otherwise. That's correct too, but the explicit locking step gives better error messages (which night is full) and a deterministic lock order.

### Overbooking policy

Hotels overbook on purpose: a share of guests don't show up or cancel late, and an empty room is lost revenue. Typical no-show rates of a few percent mean a hotel with 100 rooms might accept 103–105 bookings for a night.

In this design, overbooking is just the limit:

- `overbook_limit = floor(total_rooms × (1 + overbook_ratio))`, set per hotel and room type (and optionally per night: more overbooking on nights with historically high no-shows, none during a sold-out conference).
- Every reservation check uses `overbook_limit`, never `total_rooms`, so the policy is enforced by the same conditional update.
- **The policy belongs to the hotel**, because the hotel bears the cost when everyone shows up. The platform exposes the setting and may cap it.
- **Plan for "walking" guests:** when more guests arrive than rooms exist, the hotel relocates them to a comparable nearby hotel at its own cost. The system needs to show the hotel which nights are overbooked and by how much, so they can stop selling or plan relocations.
- Some room types (suites, accessible rooms) are usually never overbooked: ratio 0.

Changing the ratio or `total_rooms` (rooms out of service for renovation) updates future inventory rows. Lowering a limit below `reserved_rooms` must be rejected or handled as a deliberate overbooking that the hotel acknowledges.

### Idempotent booking requests

The booking request is the one that matters most to retry safely: the user taps Book on a train, the request reaches the server and the reservation is created, the response is lost, and the app retries. Without protection, that's two reservations and possibly two charges.

```typescript
export async function createReservation(guestId: string, req: BookingRequest, idemKey: string) {
  // Fast path for retries that arrive after the first attempt committed. If that attempt crashed
  // before paying, resume the payment instead of returning a hold that will silently expire.
  const prior = await db.reservations.findByKey(guestId, idemKey);
  if (prior) return prior.status === "pending_payment" ? completePayment(prior, req.paymentMethodId) : prior;

  const reservation = await db.transaction(shardOf(req.hotelId), async (tx) => {
    const total = await priceStay(tx, req);                       // sum of nightly rates, rate plan rules
    if (Math.abs(total - req.quotedTotal) > 0.005) throw new ConflictError("price_changed", { newTotal: total });

    await reserveRange(tx, req.hotelId, req.roomTypeId, req.checkIn, req.checkOut, req.rooms);

    // The key is stored in the same transaction as the work, with a unique constraint.
    // A concurrent retry that got past the fast path fails here and returns the winner's result.
    return tx.insert("reservations", {
      reservationId: newId("r"), ...req, guestId, total,
      status: req.payUpfront ? "pending_payment" : "confirmed",
      holdExpiresAt: req.payUpfront ? addMinutes(new Date(), 15) : null,
      idempotencyKey: idemKey,
    });
  }).catch(async (err) => {
    if (isUniqueViolation(err, "reservations_guest_idem_key")) return db.reservations.findByKey(guestId, idemKey);
    throw err;
  });

  return reservation.status === "pending_payment" ? completePayment(reservation, req.paymentMethodId) : reservation;
}

// Payment runs outside the inventory transaction. It spans two systems, so the order is fixed and
// every failure has a compensation: authorize (money reserved, not moved), confirm, then capture.
async function completePayment(r: Reservation, paymentMethodId: string): Promise<Reservation> {
  const id = r.reservationId;
  const auth = await payments.authorize(r.total, paymentMethodId, { idempotencyKey: `auth:${id}` });

  // Conditional: pending_payment -> confirmed, only while hold_expires_at > now().
  const confirmed = await confirmReservation(id);
  if (!confirmed) {                                   // the sweeper expired the hold first
    await payments.void(auth.id, { idempotencyKey: `void:${id}` });
    throw new ConflictError("hold_expired");          // nobody is charged for a room they didn't get
  }
  await payments.capture(auth.id, { idempotencyKey: `cap:${id}` }); // retried; a reconciler flags confirmed-but-uncaptured
  return { ...r, status: "confirmed" };
}
```

The rules (7.6):

- **The client generates the key** once per booking attempt and reuses it on retries.
- **The key is recorded in the same transaction** as the inventory change and the reservation, with a unique constraint. If the key were recorded after the transaction, a crash in between would let a retry book again.
- **Concurrent duplicates** (two copies of the request arriving at once) can't both commit: the unique constraint rejects the second, which returns the first's result.
- **Payment uses idempotency keys derived from the reservation ID** (`auth:`, `cap:`, `void:`), so retrying payment never charges twice, however many times the client or the server retries, and a retried booking request resumes a payment that the first attempt didn't finish.

### Pay-now bookings: holds that expire

For rates paid upfront, inventory is reserved before payment so the room can't be sold to someone else while the card is charged, which is the same hold idea as 11.15:

- The reservation is created as `pending_payment` with `hold_expires_at` 15 minutes ahead, and its nights are already counted in `reserved_rooms`.
- Payment is **authorized** first, which reserves the money without moving it. Then a conditional update moves the reservation to `confirmed` (`WHERE status = 'pending_payment' AND hold_expires_at > now()`). Only if that succeeded is the payment **captured**.
- If payment fails or the user abandons, the hold expires. A sweeper (5.17) finds pending reservations past `hold_expires_at` using an index and, in one transaction per reservation, marks the reservation `expired` (conditionally, still `pending_payment`) and decrements `reserved_rooms` for its nights. The conditional status change ensures inventory is released exactly once, even if the sweeper and a late payment confirmation race. Whoever loses that race gets zero rows: if it's the confirmation, the authorization is voided, so the guest is never charged for a room they didn't get. That's why the page authorizes before confirming and captures after; charging first would turn this race into a refund.
- Pay-at-hotel rates skip the hold: the reservation is `confirmed` immediately, guaranteed by a card the hotel can charge for no-shows.

### Cancellations and modifications

**Cancelling** releases inventory, in one transaction: change the reservation from `confirmed` to `cancelled` with a conditional update, and only if that succeeded, decrement `reserved_rooms` for each night. The conditional status change makes cancellation idempotent: a second cancel request finds the status already `cancelled` and releases nothing. Refunds follow the rate plan's rules, through the payment service with an idempotency key.

**Modifying dates** (from 12–15 to 13–16 March) is release-and-reserve in one transaction on the hotel's shard: lock all affected nights in date order, release the old range, reserve the new range with the same conditions, and update the reservation. If the new range isn't available, the transaction rolls back and the original booking stands. The user never ends up with neither.

### Cached search vs consistent booking

Search is the expensive part of the system by volume, and it doesn't need to be exact:

- **A search read model:** a search index with each hotel's static attributes (location, stars, amenities) and, per room type and night, the available count (`overbook_limit − reserved_rooms`, often bucketed as "many", "few", "none") and the lowest price. It's updated from the inventory and rate tables through change data capture (8.9), typically within seconds to a minute.
- **A search** filters hotels by location and attributes and keeps those where some room type has availability for every night in the range and fits the guests, then computes a "from" price for the stay. Results are **cached by query** (city, dates, guests, filters, sort) for a few minutes, because many people search the same city and dates.
- **The hotel page** uses fresher data: per-room-type availability and rates for the chosen dates from a cache updated within seconds, or read from replicas.
- **Booking** is the only exact step: the transaction on the primary.

The consequence: search can show a room that's sold out by the time the user books, and the booking returns `409 unavailable`. That's the right trade-off. Making search consistent would mean every search reading the primary inventory rows of thousands of hotels across many nights, thousands of times a second, competing with bookings for the same rows. Instead, keep the read model fresh enough that mismatches are rare (seconds of lag), refresh availability on the hotel page, and make the "just sold out" path graceful (show alternatives).

The reverse direction matters too: a booking or cancellation shows up in search within seconds through the change stream, and a hotel's own changes (closing rooms, new rates) the same way.

### External inventory: channel managers (if asked)

Hotels sell the same rooms through several platforms and their own website, usually through a channel manager that holds the hotel's true inventory. Two common integrations:

- **The hotel's system is the source of truth.** The platform receives availability and rate updates (pushed or polled) into its inventory rows, and sends each booking to the hotel's system, which may reject it if the room was just sold elsewhere. Bookings then become asynchronous: `pending_confirmation` until the hotel accepts.
- **Allotments:** the hotel gives the platform a fixed number of rooms per night to sell freely; the platform's own inventory rows are authoritative for that allotment.

Either way, the risk of cross-channel overbooking exists, and the hotel's overbooking and relocation policy covers it.

## Evaluation

| Concern | Effect | Mitigation |
|---|---|---|
| Search volume | Thousands of searches per second across many hotels and nights | Read model in a search index; query result caching; never touches inventory rows |
| Popular hotel and dates | Concurrent bookings on the same rows | Row locks per night in date order; short transactions; contention is modest at hotel booking rates |
| Inventory shard down | Bookings for its hotels fail | Replicas with automatic failover (6.7); searches still work from the read model |
| Read model lag | Search shows sold-out rooms | Seconds of lag; fresher availability on the hotel page; graceful 409 handling at booking |
| Payment provider slow | Holds near expiry | Payment outside the inventory transaction; hold long enough for payment; authorize, confirm, then capture, voiding if the hold expired; idempotent payment keys |
| Sweeper falls behind | Abandoned holds keep inventory reserved longer | Monitor the oldest expired hold; holds count against inventory until released, so lag means unsold rooms, never oversold ones |
| Duplicate requests | Double booking or charge | Idempotency key in the booking transaction; payment keys from the reservation ID |
| Channel manager rejects a booking | Booking can't be fulfilled | Pending-confirmation state; refund and notify; suggest alternatives |

## Distinctive Component

**The per-night, per-room-type inventory row with an all-or-nothing range reservation.** Availability is stored as counts per room type per night, with the overbooking policy built into each row's limit. A booking locks its nights in date order on the hotel's shard and conditionally increments every one of them in a single transaction, recording the idempotency key in the same transaction. That gives no overselling on any night, no partial stays, no duplicate bookings, and no cross-shard coordination. Search reads a separate, slightly stale model and never competes with booking for those rows.

## With More Time

- **Room assignment** at check-in, with preferences (high floor, connecting rooms).
- **Dynamic pricing** by occupancy and demand.
- **Multi-room bookings across room types** in one transaction (still on one hotel's shard).
- **Group and corporate allotments** with release dates.
- **Waitlists** for sold-out nights, notified on cancellations.
- **Fraud checks** on bookings and stolen cards.
- **Multi-region:** search globally distributed, booking for each hotel on its home shard (9.7).

## Trade-offs

- **Counts per room type per night vs rows per physical room:** one conditional update per night and less contention. The cost is assigning specific rooms later, which hotels already do.
- **One transaction per booking vs per-night steps:** no partial bookings. The cost is holding several row locks briefly, which is cheap at hotel booking rates.
- **Shard by hotel:** every booking and modification is a local transaction. The cost is that a very large hotel chain's analytics span shards, which the read model and warehouse handle.
- **Eventually consistent search vs consistent search:** search scales independently and never slows booking. The cost is occasional "just sold out" at booking.
- **Holds for pay-now rates:** no one loses a room while paying. The cost is a sweeper and inventory held for up to 15 minutes by abandoned checkouts.
- **Overbooking:** more revenue for hotels. The cost is occasional relocations, owned by the hotel's policy.

## Gotchas

- **Availability stored as one row per hotel.** Every booking at the hotel contends on one row, read-modify-write loses updates, and the database can't enforce limits inside a blob. Use a row per hotel, room type and night with counts and a limit.
- **Booking a date range one night at a time, leaving partial bookings.** If a later night is full, or the process crashes mid-way, earlier nights stay reserved for a booking that doesn't exist. Reserve all nights in one transaction with a condition on each, and require every row to update.
- **A retried request booking twice.** Lost responses lead to retries. Store the client's idempotency key uniquely in the same transaction as the reservation, and derive payment keys from the reservation ID.
- **Locking nights in arbitrary order,** causing deadlocks between overlapping stays.
- **Calling the payment provider inside the inventory transaction,** holding row locks for seconds.
- **Capturing payment before confirming the hold,** so a hold that expired mid-payment means a charged guest with no room.
- **Reading primary inventory for every search.**
- **Cancellations that release inventory without a conditional status change,** so a double cancel releases rooms twice.

## Interview Questions

**Q (High): How would you model room availability?**

Answer: One row per hotel, room type and night, holding `total_rooms`, an `overbook_limit` and `reserved_rooms`, sharded by hotel. Guests book a room type, not a specific room, so counts are enough, and each night is an independent quantity. A booking conditionally increments the rows for its nights, and a `CHECK` constraint keeps `reserved_rooms` within the limit as a backstop. Availability for a stay is the minimum across its nights. Search uses a derived read model built from these rows.

The trap: "A `hotels` row with an `availability` JSON column": availability stored as one row per hotel, which serializes every booking at the hotel and can't be enforced by the database.

**Q (High): How do you reserve three nights so you never end up with only two?**

Answer: In one transaction on the hotel's shard. Lock the three inventory rows with `SELECT ... FOR UPDATE ORDER BY stay_date`, check that every night has room, then conditionally increment all three and require that three rows were updated. Any failure rolls back the whole transaction, so either all nights are reserved or none. Date order prevents deadlocks with overlapping stays. Payment happens outside the transaction.

The trap: "Loop over the nights and call reserveNight for each": booking a date range one night at a time, which leaves partial bookings when a later night fails or the process crashes.

**Q (High): The user taps Book, the reservation is created, but the response is lost and the app retries. What happens?**

Answer: The app sends the same `Idempotency-Key` on the retry. The booking service stored that key with the reservation, in the same transaction as the inventory update, under a unique constraint on guest and key. The retry finds the existing reservation and returns it; if both copies arrive at once, the unique constraint rejects the second, which then returns the first's result. The payment's idempotency key is derived from the reservation ID, so it can't be charged twice either.

The trap: "Check whether this guest already has a booking for those dates": a heuristic, not a key, so a retried request books twice (or a genuine second room is refused), or an idempotency key recorded after the booking transaction, so a crash in between still allows a duplicate.

**Q (High): Search showed a room as available, but booking says it's sold out. Is that a bug?**

Answer: No, it's a deliberate trade-off. Search reads a read model updated from inventory changes within seconds, and results are cached for minutes, because consistent search would mean reading primary inventory rows for thousands of hotels and nights per query, competing with bookings. Booking does the exact check on the primary. To keep mismatches rare: keep read-model lag low, refresh availability on the hotel page, and handle the 409 gracefully by suggesting alternative dates or room types.

The trap: Trying to make search perfectly consistent, or letting booking trust what search returned.

**Q (Medium): How do you implement overbooking?**

Answer: As the limit in each inventory row: `overbook_limit = floor(total_rooms × (1 + ratio))`, set by the hotel per room type, optionally per night, and always checked by the same conditional update. Hotels choose the ratio from their no-show and late-cancellation rates and own the cost when everyone shows up, by relocating guests to comparable hotels. The platform shows hotels which nights are overbooked, never overbooks some room types, and rejects lowering a limit below current reservations unless acknowledged.

The trap: Implementing overbooking as "skip the availability check sometimes", which removes any bound.

**Q (Medium): A guest pays upfront. How do you make sure the room isn't sold while their card is being charged?**

Answer: Reserve first, then pay. The reservation is created as `pending_payment`, with its nights already counted in `reserved_rooms` and a hold expiry about 15 minutes out. Payment runs outside the inventory transaction with idempotency keys from the reservation ID: authorize, then confirm with a conditional update (still pending, not expired), then capture. If the confirmation finds the hold already expired, the authorization is voided. If payment fails or the user abandons, a sweeper expires the hold: in one transaction, it marks the reservation `expired`, only if still pending, and decrements the nights.

The trap: "Charge the card, then mark the reservation confirmed": if the hold expired in between, the guest has paid for a room they don't have; or charging before reserving, so the last room is sold to two paying guests.

**Q (Medium): How do cancellations and date changes update inventory safely?**

Answer: Cancellation is one transaction: a conditional status change from `confirmed` to `cancelled`, and only if that changed a row, decrement each night. A duplicate cancel request changes nothing and releases nothing. A date change locks all affected nights in date order, releases the old range, reserves the new range with the usual conditions and updates the reservation, all in one transaction on the hotel's shard. If the new dates aren't available, the original booking stays intact.

The trap: Releasing inventory without the conditional status check, so retries release rooms twice, or modifying dates as cancel-then-rebook with a gap in between.

**Q (Medium): Two guests book overlapping stays at the same hotel at the same moment. Could they deadlock?**

Answer: They could if each locked its nights in a different order. Locking in ascending date order in every booking means both transactions request the shared nights in the same order, so one waits for the other rather than each holding a night the other needs. Transactions are short (no payment calls inside), so waits are brief. If a deadlock still happens, the database aborts one transaction and the booking service retries it.

The trap: Locking nights in request order or iterating unpredictably, causing deadlocks under load.

**Q (Medium): Why shard by hotel, and what queries does that make harder?**

Answer: Every booking, cancellation and modification touches only one hotel's rows, so sharding by hotel makes each a local transaction on one shard, with no cross-shard coordination. Writes spread naturally across a million hotels. What gets harder is anything across hotels: search and "my trips" for a guest. Those are served from other models: the search index, and a reservations index by guest. Analytics go to a warehouse.

The trap: Sharding inventory by date, which spreads one stay across shards and makes every booking a distributed transaction.

**Q (Low): The hotel also sells rooms on other sites through a channel manager. How does that change the design?**

Answer: The platform's inventory rows are no longer the only truth. Either the hotel gives the platform an allotment of rooms per night, which the platform manages itself, or the hotel's system is authoritative: availability and rates are synced into the platform's rows, and each booking is sent to the hotel's system for confirmation, making booking asynchronous with a `pending_confirmation` state, a refund path and a notification if the hotel rejects. Cross-channel overbooking can still happen, and the hotel's relocation policy covers it.

The trap: Assuming the platform's database is the only place rooms are sold.

**Q (Low): Do you need serializable isolation for bookings?**

Answer: No. Locking the relevant rows with `SELECT ... FOR UPDATE` and using conditional updates (`reserved + n <= limit`) is correct under Read Committed, because the condition is checked and applied atomically on locked rows, and the `CHECK` constraint backs it up. Serializable would also work, but it adds aborts and retries without adding safety for this pattern.

The trap: Assuming the default isolation level protects a read-then-write in application code without locks or conditions.

## Mid vs Senior vs Staff

- **Mid-level:** inventory per room type per date, a transaction to book, a cache for search and an idempotency key on the booking API.
- **Senior:** a schema with limits and a `CHECK` constraint; a range reservation that locks in date order and requires every night to update; overbooking as a per-row limit; idempotency keys stored in the same transaction; holds for pay-now rates with a conditional sweeper; cancellation and modification as single conditional transactions; a separate, eventually consistent search model.
- **Staff:** reasons about the business and integration side: overbooking as a hotel-owned policy with relocation costs, channel managers and allotments as competing sources of truth, look-to-book ratios that justify the read model, and how the design behaves when a hotel's own systems are slow or wrong.

## Self-Assessment

- [ ] Design the inventory table and explain why one row per hotel fails.
- [ ] Write the range reservation transaction, including lock order and the all-rows check.
- [ ] Implement overbooking as a limit and describe who owns its cost.
- [ ] Make booking idempotent, including concurrent duplicates and payment.
- [ ] Design holds for pay-now rates and safe cancellations and modifications.
- [ ] Explain why search is eventually consistent and how booking stays exact.

## Links

- **Reuses:** [6.1 Data modeling](../phase-06-databases/01-data-modeling.md), [6.5 Transactions and isolation levels](../phase-06-databases/05-transactions-and-isolation-levels.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md)
- **Next:** [11.17 Flash sale](17-flash-sale.md)
