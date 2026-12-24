# 10.5 Handling Contention

## Quick Reference

| | |
|---|---|
| The problem | Many requests compete for the same limited thing (a seat, a room-night, the last unit, the highest bid). Check-then-act in code lets two of them both win |
| Tools, in order | Let the database decide atomically first: a conditional `UPDATE ... WHERE status = 'available'` (check rows affected), a decrement with a floor, or a unique constraint. Then optimistic concurrency for low contention, row locks (`SELECT ... FOR UPDATE`) for multi-row decisions, exclusion constraints for date ranges |
| Holds | Reserve an item for a few minutes while the user pays: a status plus `held_until`, treated as free once expired, and confirmed only by the holder |
| Extreme contention | One writer per item through a partitioned queue, in-memory counters (Redis) in front of the database, and a virtual waiting room to meter arrivals |
| Biggest traps | Check-then-act in application code; a distributed lock where one conditional UPDATE works; holds that never expire, so stock stays stuck |

## What Is This?

**Contention** is many concurrent requests trying to change the same piece of state, where only some of them can succeed. It's at the heart of booking and commerce problems:

- **Double booking:** two people get the same concert seat (11.15), the same hotel room on the same night (11.16), the same driver (11.13) or the same courier (11.14).
- **Overselling:** 1,000 orders accepted for 100 units in a flash sale (11.17).
- **Lost updates:** two bids both read the current highest bid as $100 and both "win" at $110 (11.27).

The rules themselves are simple ("only if available", "only if stock > 0", "only if higher than the current bid"). The difficulty is enforcing them when thousands of requests evaluate the rule at the same instant, on many servers.

## Why Does It Exist?

Because the obvious code is wrong under concurrency:

```typescript
// Check-then-act: correct when requests arrive one at a time, broken when they overlap.
const seat = await db.queryOne("SELECT status FROM seats WHERE id = $1", [seatId]);
if (seat.status !== "available") throw new Conflict("taken");
await db.query("UPDATE seats SET status = 'booked', user_id = $2 WHERE id = $1", [seatId, userId]);
```

```mermaid
sequenceDiagram
  participant A as Request A (Alice)
  participant DB as Database
  participant B as Request B (Bob)
  A->>DB: SELECT status → available
  B->>DB: SELECT status → available
  A->>DB: UPDATE → booked by Alice
  B->>DB: UPDATE → booked by Bob (overwrites)
  Note over A,B: Both were told success, and Alice's ticket is now Bob's
```

The gap between the check and the act is only milliseconds, but at high concurrency it's hit constantly, and on popular items (an on-sale moment, the last room for a holiday) it's hit by design: thousands of people want exactly the same thing at exactly the same time. Default isolation levels (read committed, 6.5) don't prevent it. Neither does running the check and the update "in a transaction" unless the transaction locks or conditions on what it read.

Testing rarely catches this, because tests run one request at a time. It shows up in production, under load, as angry customers holding the same ticket.

**Check yourself:** Wrapping the check-then-act code above in `BEGIN ... COMMIT` at read committed isolation: does that fix it? Why or why not?

## How It Works

The principle: **make the check and the change one atomic operation, enforced by the system that owns the data.** Pick the simplest mechanism that does that.

### Conditional updates

Put the check in the `WHERE` clause of the update, and look at how many rows changed:

```typescript
async function bookSeat(seatId: string, userId: string): Promise<boolean> {
  const result = await db.query(
    `UPDATE seats SET status = 'booked', user_id = $2, booked_at = now()
      WHERE id = $1 AND status = 'available'`,
    [seatId, userId],
  );
  return result.rowCount === 1; // 0 means someone else got it: tell the user, offer another seat
}

async function buyOne(productId: string): Promise<boolean> {
  const result = await db.query(
    "UPDATE inventory SET stock = stock - 1 WHERE product_id = $1 AND stock > 0", [productId],
  );
  return result.rowCount === 1; // never goes below zero, whatever the concurrency
}
```

The database evaluates the condition and applies the change under the row's lock, so concurrent updates to the same row are serialized: exactly one changes `available` to `booked`, and the rest match zero rows. No explicit lock, no retry loop, one round trip. (That's at read committed, the default. At repeatable read or serializable in Postgres, the losers get a serialization error instead of zero rows, and must be retried or reported the same way.) This is the first tool to reach for whenever the decision involves a single row (6.6).

The same pattern covers many rules:

- Auction bid: `UPDATE auctions SET high_bid = $2, high_bidder = $3 WHERE id = $1 AND high_bid < $2 AND ends_at > now()`.
- Assign a driver: `UPDATE drivers SET status = 'offered', offer_trip = $2 WHERE id = $1 AND status = 'idle'`.
- State machine transitions: `UPDATE orders SET status = 'shipped' WHERE id = $1 AND status = 'paid'`.

### Unique constraints

When "only one" can be expressed as uniqueness, let the database's unique index enforce it. Insert, and treat a uniqueness violation as "already taken":

```sql
CREATE TABLE tickets (
  event_id bigint NOT NULL,
  seat_id  text   NOT NULL,
  user_id  bigint NOT NULL,
  UNIQUE (event_id, seat_id)          -- two tickets for one seat cannot both exist
);
```

Unique constraints are the strongest guarantee available: they hold even if application code has a bug, if two services write the same table, or if someone runs a manual script. They also serve as idempotency guards: a unique `idempotency_key` column turns a retried request into a harmless conflict (7.6).

### Exclusion constraints for ranges

Hotel and calendar bookings claim **ranges** (check-in to check-out), and two bookings conflict if their ranges overlap, which a plain unique constraint can't express. Two approaches:

- **One row per unit of inventory per night** (room type × date with an available count), and book a range by decrementing every night in it within one transaction, with conditional updates (`WHERE available > 0`) that must all succeed or the transaction rolls back (11.16). Lock rows in a consistent order (by date) to avoid deadlocks.
- **A range constraint:** Postgres exclusion constraints reject overlapping ranges for the same resource.

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE TABLE room_bookings (
  room_id bigint    NOT NULL,
  stay    daterange NOT NULL,                  -- [check_in, check_out)
  EXCLUDE USING gist (room_id WITH =, stay WITH &&)  -- no two bookings of a room may overlap
);
```

### Optimistic concurrency

For records that users edit, where conflicts are rare but must be detected, add a **version** column. Read the record with its version, and update only if the version hasn't changed:

```typescript
async function updateWithRetry(id: string, change: (doc: Doc) => Doc, attempts = 3) {
  for (let i = 0; i < attempts; i++) {
    const { data, version } = await db.queryOne("SELECT data, version FROM docs WHERE id = $1", [id]);
    const next = change(data);
    const r = await db.query(
      "UPDATE docs SET data = $2, version = version + 1 WHERE id = $1 AND version = $3",
      [id, next, version],
    );
    if (r.rowCount === 1) return next;   // nobody changed it since we read it
    await sleep(10 * 2 ** i + Math.random() * 10); // lost the race: re-read and retry
  }
  throw new Conflict("too much contention; ask the user to retry or merge");
}
```

No locks are held while the user or the code thinks, so it scales well when conflicts are rare. Under heavy contention on one row it degrades badly: most attempts fail and retry, and work is wasted. Over HTTP the same idea uses `ETag` and `If-Match` headers, returning `412 Precondition Failed` when the version moved.

### Row locks

When the decision depends on several rows, or on logic too complex for one `WHERE` clause, lock the rows first with `SELECT ... FOR UPDATE`, decide, write and commit (6.6). Other transactions that want those rows wait.

Two variants are particularly useful under contention:

- **`SKIP LOCKED`** to pick any available item rather than a specific one: "give me any free seat in section B", "claim the next job". Concurrent requests skip rows others are holding instead of queuing behind them.
- **`NOWAIT`** to fail immediately instead of waiting, when the caller would rather show "try another" than queue.

```sql
-- Assign any free seat in a section: concurrent buyers get different seats, nobody waits.
-- A seat whose hold has lapsed counts as free here too, exactly as in hold() below.
WITH s AS (
  SELECT id FROM seats
   WHERE event_id = $1 AND section = 'B'
     AND (status = 'available' OR (status = 'held' AND held_until < now()))
   ORDER BY row_num, seat_num
   LIMIT 1
   FOR UPDATE SKIP LOCKED
)
UPDATE seats SET status = 'held', held_by = $2, held_until = now() + interval '10 minutes'
  FROM s WHERE seats.id = s.id
RETURNING seats.id;
```

Keep locked transactions short: never hold a row lock across a call to a payment provider or a user's think time. A lock held for seconds serializes every competitor behind it.

### Distributed locks: usually not needed

A common over-engineered answer is "take a distributed lock on the seat in Redis, then check and update the database". When the data lives in one database, this is strictly worse than a conditional update:

- It adds a network hop and a dependency (Redis) to every booking.
- Locks have leases; a process paused by GC or a slow network can lose its lock without knowing and still write, unless every write carries a **fencing token** the database checks (7.5), at which point the database's own condition was doing the real work.
- Crashed holders block others until the lease expires.

Use a distributed lock when there's no single system that can enforce the rule atomically: coordinating work across several external systems, or ensuring one worker processes something at a time for efficiency. For correctness of data in one database, the database's atomic operations are simpler and safer.

### Holds with expiry

In booking flows, there's a gap between choosing and paying: the user picks seats, then spends minutes entering payment details. Booking at selection time would lock seats for people who abandon; booking at payment time means users fill in card details only to find the seat gone. The answer is a **hold**: a temporary reservation that expires.

```mermaid
stateDiagram-v2
  [*] --> available
  available --> held: select (conditional update)
  held --> booked: pay, while hold still valid and owned
  held --> available: expires (held_until passed) or user releases
  booked --> available: cancellation / refund
```

Rules that make holds work:

- **Store the expiry with the hold** (`status = 'held', held_by, held_until`), and **treat expired holds as available everywhere**, in the same condition that acquires a hold:

```typescript
async function hold(seatId: string, userId: string): Promise<boolean> {
  const r = await db.query(
    `UPDATE seats SET status = 'held', held_by = $2, held_until = now() + interval '10 minutes'
      WHERE id = $1
        AND (status = 'available' OR (status = 'held' AND held_until < now()))`,
    [seatId, userId],
  );
  return r.rowCount === 1;
}

async function confirm(seatId: string, userId: string, paymentId: string): Promise<boolean> {
  const r = await db.query(
    `UPDATE seats SET status = 'booked', payment_id = $3
      WHERE id = $1 AND status = 'held' AND held_by = $2 AND held_until > now()`,
    [seatId, userId, paymentId],
  );
  return r.rowCount === 1; // 0: the hold expired and maybe someone else has it; refund or retry
}
```

- **Expiry must not depend on a cleanup job running.** A background sweeper that resets expired holds to `available` keeps the data tidy and makes counts accurate, but correctness comes from the condition above, so a stalled sweeper never leaves stock stuck. (A stock gate kept outside the database is the exception, covered below.)
- **Confirm only if the hold is still yours and still valid,** checked atomically. If payment took longer than the hold, the confirm fails, and the payment must be voided or refunded (or the hold extended before charging).
- **Hold length is a trade-off:** long enough for a normal checkout (5–15 minutes), short enough that abandoned holds return quickly during a sale. Show the countdown to the user.
- **Limit holds per user** so one person (or bot) can't hold every seat.
- **Redis with a TTL** (`SET seat:42 user7 NX PX 600000`) is a fast way to hold under heavy load, expiring automatically, but the final booking must still be recorded atomically in the database, and the two must be reconciled.

Holds that never expire, because expiry relied on a client calling "release", or on a job that stopped running, or on no expiry at all, leave inventory stuck as "held" by people who left. During a sale, that looks like a sold-out event with empty seats.

### One writer per item through a queue

When contention on a single item is extreme (a flash-sale SKU, a hot auction in its last seconds, an order book), even row-level serialization in the database becomes the bottleneck: every request waits for the row lock, and the database spends its time on lock management. The alternative is to remove concurrency for that item entirely:

```mermaid
graph LR
  C[Requests] --> API[API servers]
  API -->|partition key = item ID| K[(Partitioned log / queue)]
  K --> W1[Worker for items A–F:<br/>applies requests in order,<br/>state in memory]
  K --> W2[Worker for items G–M]
  W1 --> DB[(Database: durable record,<br/>written in batches)]
  W2 --> DB
  W1 -.->|result| N[Notify user / status endpoint]
```

- Requests for an item go through a log partitioned by item ID (5.12), so exactly one worker handles each item, in order.
- The worker keeps the item's state in memory (stock left, highest bid) and decides each request sequentially: no locks, no races, very high throughput per item.
- Results go back asynchronously (status endpoint, push, 10.6), and the durable record is written in batches; recovery replays the log from the last checkpoint.

It's the pattern behind matching engines (one thread per symbol, 11.28) and many flash-sale designs. The cost: responses are asynchronous, and the worker's throughput is the item's ceiling (very high for in-memory decisions).

A lighter version for counts is an **in-memory atomic counter**: decrement stock in Redis with an atomic operation, admitting only as many buyers as there are units, and create orders asynchronously from the winners (11.17):

```typescript
// Atomic "decrement if positive" in Redis: one round trip, no race.
const TAKE = `
  local left = tonumber(redis.call('GET', KEYS[1]) or '0')
  if left <= 0 then return -1 end
  return redis.call('DECR', KEYS[1])
`;

export async function tryTake(productId: string): Promise<boolean> {
  const left = await redis.eval(TAKE, { keys: [`stock:${productId}`] });
  return Number(left) >= 0; // winners get a hold and go to checkout; the database order is written next
}
```

Redis here is a gate, not the record of truth, and it's a **second copy of the stock**. Lazy expiry makes an unpaid hold free again in the database, but nothing in that condition touches Redis: without a reconciler, every abandoned checkout permanently removes a unit from the gate, and the sale shows "sold out" with stock left. So this is the one place a background job is required:

```typescript
// Gate reconciler, every few seconds: expire lapsed holds in the database, then hand their units back to the gate.
// A crash between the two steps loses a unit from the gate (under-selling, fixed by the audit), never oversells.
async function returnExpiredHolds() {
  const expired = await db.query(
    `UPDATE stock_holds SET status = 'expired'
      WHERE status = 'held' AND held_until < now()
      RETURNING product_id`,
  );
  for (const { product_id } of expired.rows) await redis.incr(`stock:${product_id}`);
}
setInterval(() => returnExpiredHolds().catch((err) => log.warn("gate reconcile failed", err)), 5_000);
```

Correctness (never overselling) still doesn't depend on that job: confirmation checks the hold in the database. A stalled reconciler only under-sells. A periodic audit compares the gate with the database (units − sold − active holds) and alerts on drift, and the counter is rebuilt from the database if Redis loses data.

### Virtual waiting rooms

For on-sale moments where demand exceeds supply by orders of magnitude (a stadium tour, a sneaker drop), even perfectly correct contention handling can be overwhelmed by sheer arrival rate. A **virtual waiting room** meters arrivals before they reach the booking system (8.7):

- Users arriving before or during the sale are placed in a queue (randomized among those who arrived before the start, then first-come for later arrivals) and see their position.
- Users are admitted at the rate the booking system can serve, receiving a **signed, short-lived admission token** that the booking API requires.
- The queue lives at the edge (CDN workers or a dedicated service), so waiting users cost almost nothing.
- Bot defences, per-account limits and purchase caps (9.4) keep automated buyers from taking the queue.

It turns contention from "a million requests for 50,000 seats in one second" into "2,000 admitted users per minute competing for seats", which conditional updates and holds handle easily, and gives users an honest wait instead of errors.

**Check yourself:** A hotel booking spans three nights. Your code books night 1, then night 2, then finds night 3 sold out. What should happen, and which mechanism makes it happen automatically?

## Trade-offs

| Mechanism | Best for | Cost or limit |
|---|---|---|
| Conditional update | Single-row rules: seat status, stock floor, highest bid, state transitions | Only what fits in one statement on one row; hot rows serialize |
| Unique / exclusion constraint | "Only one" and "no overlap" rules | Must be expressible as a constraint; errors to translate into user messages |
| Optimistic concurrency | User edits, low contention | Retries waste work under high contention |
| Row locks (`FOR UPDATE`, `SKIP LOCKED`) | Multi-row decisions; picking any free item | Waiting, deadlocks, long transactions hurt everyone |
| Distributed lock | Coordinating across systems with no shared atomic store | Leases, fencing tokens, a new failure mode; rarely needed for one database |
| Holds with expiry | Choose-then-pay flows | Hold length tuning; payment and expiry races; abandoned holds |
| One writer per item | Extreme contention on few items | Asynchronous results; per-item throughput capped by one worker |
| In-memory counter gate | Flash-sale stock | Must be reconciled with the database; lost on cache failure without a rebuild |
| Waiting room | Arrival spikes far beyond capacity | Users wait; queue fairness and bots to manage |

The general order: let the database enforce the rule (constraints, conditional updates); use locks when the rule spans rows; add holds when there's a human in the loop; and move to single writers, in-memory gates and waiting rooms only when one item's contention or the arrival rate exceeds what the database can serialize.

## Numbers to Know

- A single hot row under conditional updates or row locks: roughly hundreds to a few thousand updates per second, limited by lock hand-off and commit latency, not by table size.
- Redis atomic operations on one key: around 100,000+ per second on one node.
- An in-memory single writer per item: hundreds of thousands to millions of simple decisions per second; matching engines run at millions of orders per second.
- Typical hold durations: 5–15 minutes for ticketing and checkout; shorter (seconds) for driver or courier offers.
- On-sale demand: popular ticket sales can see millions of users for tens of thousands of seats, a ratio of 10–100× or more, which is what waiting rooms exist for.

## Gotchas

- **Check-then-act in application code.** Reading availability and then writing lets two requests both pass the check; default isolation doesn't stop it, and tests that run one request at a time never show it. Put the check in the write (a conditional update with rows-affected), use a constraint, or lock the rows first.
- **A distributed lock where one conditional UPDATE works.** A Redis lock around a database update adds a hop, a dependency and lease-expiry races that need fencing tokens to be safe, while the database could enforce the rule atomically by itself. Reserve distributed locks for coordination across systems.
- **Holds that never expire, so stock stays stuck.** Holds released only by the client, or by a cleanup job that can stall, leave inventory unavailable while nobody is buying. Store `held_until`, treat expired holds as available in the acquire condition, and confirm only holds that are still valid and owned.
- **An in-memory stock gate with no reconciler,** so abandoned holds never return to it and the sale shows sold out with units left.
- **Ignoring `rowCount`,** so a conditional update that matched nothing is reported as success.
- **Holding a row lock across a payment call** or user think time.
- **Booking a date range one night at a time outside a transaction,** leaving partial bookings.
- **Optimistic concurrency on a hot row,** where nearly every attempt fails and retries.
- **No idempotency on booking requests,** so a retried request books twice (7.6).

**Check yourself:** A payment takes 12 minutes because of a 3-D Secure challenge, but holds last 10. Walk through what happens with the `confirm` code above, and how you'd handle it.

## Interview Questions

**Q (High): How do you prevent two users from booking the same seat?**

Answer: Make the database enforce it atomically. Book with a conditional update, `UPDATE seats SET status='booked', user_id=? WHERE id=? AND status='available'`, and treat zero rows affected as "taken". Back it with a unique constraint on (event, seat) in the tickets table, so no code path can create two tickets. If the flow has a payment step, take a hold first with an expiry and confirm it atomically only if it's still yours and valid. Make the request idempotent so retries don't double-book.

The trap: check-then-act in application code, reading the seat's status and then updating it.

**Q (High): Would you use a distributed lock to prevent overselling?**

Answer: Not if the stock lives in one database. `UPDATE inventory SET stock = stock - 1 WHERE product_id = ? AND stock > 0` is atomic, can't go below zero, and needs no extra system. A distributed lock adds a network hop and a dependency, and its lease can expire while a paused process still writes, so it's only safe with fencing tokens checked by the database, which means the database condition was doing the work anyway. Distributed locks fit coordination across systems without a shared atomic store.

The trap: a distributed lock where one conditional UPDATE works.

**Q (High): Design seat holds for a ticketing checkout.**

Answer: Selecting a seat runs a conditional update setting `status='held', held_by=user, held_until=now()+10 min`, succeeding only if the seat is available or its hold has expired. Every availability check treats expired holds as free, so expiry needs no job; a background sweeper only tidies. Confirmation after payment is another conditional update requiring the hold to be held by this user and unexpired; if it fails, void or refund the payment. Cap holds per user, show a countdown, and make confirmation idempotent with the payment ID.

The trap: holds that never expire, because release depends on the client or on a cleanup job, so stock stays stuck.

**Q (High): A flash sale of 10,000 units sells out in 40 seconds behind a Redis stock gate. An hour later the database shows 1,800 units never paid for and still unsold, while the site says "sold out". What went wrong, and how would you design the sale end to end?**

Answer: Winners who abandoned checkout took a unit from the gate, and their holds expired lazily in the database, but nothing returned those units to Redis. The design: a waiting room admits users at the rate checkout can serve, with bot defences and per-user limits; the gate is an atomic decrement-if-positive, so only 10,000 requests win; each winner gets a database hold with `held_until`; a reconciler every few seconds marks lapsed holds expired and increments the gate for each; orders are created from confirmed holds through a queue at a rate the database sustains. An audit compares the gate with units minus sold minus active holds, and the gate is rebuilt from the database if Redis fails.

The trap: "Holds expire on their own, so the stock comes back automatically." In the database it does; the gate is a separate copy of the stock that lazy expiry never touches.

**Q (Medium): When would you use optimistic concurrency instead of locks?**

Answer: When conflicts are rare and holding locks would be wasteful: users editing documents or settings, admin updates, records changed through an API with think time between read and write. Read the version, write only `WHERE version = ?`, and on a mismatch re-read and retry, or return `412` with `If-Match` over HTTP so the client can merge. Under heavy contention on one row, most attempts fail and retry, so conditional updates, locks or a single writer work better there.

The trap: optimistic concurrency on a hot row, which turns contention into retry storms.

**Q (Medium): How do you book a date range (several nights) without partial bookings or double bookings?**

Answer: Either model inventory as one row per room type per night with an available count, and in one transaction run conditional decrements for every night in the range (locking rows in date order to avoid deadlocks), rolling back if any night fails; or store bookings as date ranges per room and add an exclusion constraint that rejects overlapping ranges for the same room. Make the request idempotent with a booking key. Search can use cached availability; only the booking itself must be atomic.

The trap: booking one night at a time without a transaction, leaving partial bookings when a later night is full.

**Q (Low): What does "one writer per item" mean, and when is it worth it?**

Answer: Route every request for an item through a log partitioned by item ID, so one worker processes that item's requests sequentially with its state in memory: no locks, no races, very high per-item throughput. Durability comes from the log and batched writes to the database; results return asynchronously. It suits extreme contention on a few items: live auctions near closing, flash-sale SKUs, order books in an exchange. The costs are asynchronous responses, a per-item ceiling of one worker, and recovery logic that replays the log.

The trap: using it for ordinary booking traffic where conditional updates are simpler and synchronous.

## Self-Assessment

- [ ] Show the check-then-act race and why default isolation doesn't stop it.
- [ ] Write conditional updates for seats, stock, bids and state transitions, and use rows affected correctly.
- [ ] Use unique and exclusion constraints to make double booking impossible.
- [ ] Choose between optimistic concurrency, row locks and distributed locks.
- [ ] Design holds with expiry that never leave stock stuck.
- [ ] Handle extreme contention with single writers, in-memory gates and waiting rooms.

## Links

- **Builds on:** [6.6 Locking and concurrency control](../phase-06-databases/06-locking-and-concurrency-control.md), [7.5 Distributed locks](../phase-07-distributed-systems/05-distributed-locks.md)
- **Used in:** [11.13 Uber](../phase-11-design-problems/13-uber.md), [11.14 Food delivery](../phase-11-design-problems/14-food-delivery.md), [11.15 Ticketmaster](../phase-11-design-problems/15-ticketmaster.md), [11.16 Hotel booking](../phase-11-design-problems/16-hotel-booking.md), [11.17 Flash sale](../phase-11-design-problems/17-flash-sale.md), [11.27 Online auction](../phase-11-design-problems/27-online-auction.md)
- **Next:** [10.6 Real-time updates at scale](06-real-time-updates-at-scale.md)
