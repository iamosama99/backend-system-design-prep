# 11.17 Flash Sale

## Quick Reference

| | |
|---|---|
| Core problem | Sell a small, fixed stock (say 10,000 units) to millions of people who all click "Buy" in the same few seconds, without overselling, without collapsing, and without bots taking everything |
| Stock gate | An atomic **decrement-if-positive** in Redis (a Lua script that also enforces the per-user limit). Winners get a short-lived reservation; everyone else is told "sold out" immediately. The relational database never sees the losers |
| Very hot stock key | Split the stock into N buckets on N Redis shards (10,000 units = 20 × 500), route users to a bucket by hash, and probe other buckets when one empties |
| Orders | Winners' reservations go onto a queue (Kafka); order workers create orders in the database at a rate it can sustain, idempotently by reservation ID |
| Payments | Settled asynchronously within a reservation window (10 minutes); unpaid reservations expire and their units go back to the pool |
| Front door | Static pages and a sold-out flag at the CDN, a waiting room or admission gate, rate limits per account and device, and bot defenses before the stock gate |
| Biggest traps | Decrementing stock in the relational database on every request at peak; overselling through check-then-decrement; letting bots take the stock |

## What's Being Tested

A flash sale is the most extreme form of contention (10.5): one item, one counter, and an arrival rate that's hundreds of times the stock. It tests whether you can:

- **Recognize that most requests must fail fast and cheaply.** With 5 million people and 10,000 units, 99.8% of buyers won't get one. The design's main job is to tell them so in milliseconds, without involving the systems that the 0.2% need.
- **Make the stock decision atomic and fast.** Check-then-decrement oversells. Decrementing a row in a relational database works but serializes every request on one row lock, which collapses at peak. An in-memory atomic counter is the expected answer, with the database kept as the source of truth behind it.
- **Handle a hot key that can't be sharded by hashing.** One counter on one Redis node has a throughput ceiling. Splitting the stock into buckets is the standard technique (10.3, 5.18).
- **Separate the fast decision from slow work.** Creating orders and taking payments is slow and can happen after the decision, through a queue, with reservations that expire.
- **Defend against bots.** In a real flash sale, the adversary isn't load; it's scripts that buy in milliseconds. Rate limits, verification and per-account limits are part of the design, not an afterthought (9.4).

## Try It First

Attempt this in 45 minutes before reading on: design a flash sale system. At 12:00:00, 10,000 units of a limited sneaker go on sale at a discount; about 5 million users are waiting, many using several devices, plus bots. Each customer may buy one. Never sell more than 10,000, and keep the rest of the store running.

## Requirements

### Functional

- Show the sale page with a countdown before it starts.
- At the start time, let users try to buy; each successful user gets a reservation and completes checkout and payment.
- Enforce a per-customer limit (one unit per account, and per payment card and shipping address).
- Tell unsuccessful users quickly that the item is sold out.
- Release unpaid reservations back to sale.

### Non-functional

- Never sell more than the stock: zero overselling.
- Survive an arrival spike of over 1 million requests per second in the first seconds.
- Reservation decisions in well under a second.
- Isolate the sale from the rest of the store: normal shopping, search and checkout keep working.
- Fairness: users who click at the same time have similar chances; bots don't win disproportionately.

### Out of scope

- Payment processing internals (11.24), fulfillment and shipping.
- The general product catalog and recommendation systems.
- Pricing strategy.

## Estimation

**Demand vs supply.** 5M interested users for 10,000 units: **500 to 1**.

**Arrival spike.** Most users click within the first few seconds after 12:00:00. Each may click several times, from a phone and a laptop, and the app may retry. Bots send many requests per second each. Peak: **1–2 million requests per second** for a few seconds, then quickly falling once users see "sold out".

**What the relational database can do.** A single-row `UPDATE ... SET stock = stock - 1 WHERE stock > 0` holds a row lock for the duration of each transaction, including the commit's log flush. All requests serialize on that one row. Even at well under a millisecond per transaction, that's at most a few thousand decrements per second for one row in practice, with lock queues, connection pool exhaustion and timeouts long before 1 million per second. And 99.8% of those requests are going to fail anyway.

**What one Redis node can do.** A Lua script doing a decrement-if-positive runs in microseconds on Redis's single thread: on the order of 100,000 operations per second per node, more with pipelining. A million per second at one key is still too much for one node, hence splitting the stock across shards.

**Orders and payments.** 10,000 winners → 10,000 orders. At a sustainable 2,000 order inserts per second, that's 5 seconds of work. Payments happen over the next several minutes as users enter details. The slow part is human, not machine.

**Bots.** Without defenses, a bot farm with thousands of accounts can send tens of thousands of requests in the first 100 milliseconds, before most humans have even seen the button enable.

## Storage Schema

**Sale configuration** (database, cached at the edge): `sale_id`, `product_id`, `starts_at`, `ends_at`, `total_stock`, `per_user_limit`, `status` (`scheduled`, `live`, `sold_out`, `ended`).

**Stock gate** (Redis, split across shards):

| Key | Value |
|---|---|
| `sale:{id}:stock:{bucket}` | remaining units in this bucket (integer) |
| `sale:{id}:buyer:{user_id}` | reservation ID, with a TTL: enforces one per user |
| `sale:{id}:wins:{bucket}` | a Redis stream: every win and every undo, written by the same scripts; the reconciler's input |
| `sale:{id}:soldout` | flag, also published to the edge |

**Reservations** (database; the durable record of every win):

| Column | Notes |
|---|---|
| `reservation_id` | primary key |
| `sale_id`, `user_id` | `UNIQUE (sale_id, user_id)` |
| `bucket` | which Redis bucket it came from |
| `status` | `reserved`, `ordered`, `paid`, `expired`, `cancelled` |
| `expires_at` | payment deadline |
| `created_at` | |

**Orders** (normal order schema): `order_id`, `reservation_id UNIQUE`, `user_id`, items, totals, `payment_status`.

**Authoritative inventory** (database): `sale_inventory(sale_id, total, reserved, sold)`, updated by the order workers. This is the truth from which the Redis counters can be rebuilt.

## High-Level Design

```mermaid
graph LR
  U[Users and bots] --> CDN[CDN edge<br/>static sale page,<br/>countdown, sold-out flag]
  CDN --> BOT[Bot management<br/>+ rate limits per account/device]
  BOT --> WR[Admission gate /<br/>waiting room]
  WR --> GW[Sale API<br/>isolated fleet]
  GW --> RG[(Redis stock buckets<br/>N shards)]
  GW -->|winners| K[[Kafka: reservations]]
  K --> OW[Order workers<br/>paced]
  OW --> DB[(Reservations, orders,<br/>sale inventory)]
  U -->|checkout| CO[Checkout service]
  CO --> PAY[Payment service]
  CO --> DB
  EXP[Reservation expiry] --> DB
  EXP -->|return units| RG
  GW -->|sold out| CDN
```

1. **Before the sale,** the product page is static on the CDN with the start time; clients count down using server time.
2. **At the start,** buy requests pass through bot management and rate limits at the edge, then an admission gate that caps the rate reaching the sale API.
3. **The sale API** (a dedicated fleet, isolated from the main store) runs the atomic reserve script on a Redis bucket. A win returns a reservation; a loss returns "sold out".
4. **Winners** are written to a Kafka topic. Order workers consume it and create reservation and order records in the database at a sustainable rate.
5. **The user checks out** and pays within the reservation window; payment is settled asynchronously.
6. **Unpaid reservations expire,** and their units return to the Redis buckets.
7. **When stock reaches zero,** a sold-out flag is pushed to the edge, and from then on requests are answered at the CDN without reaching any server.

## API Design

```
GET  /v1/sales/{id}
  200: { "sale_id": "s_1", "product": {...}, "starts_at": "2026-12-22T12:00:00Z",
         "server_time": "...", "status": "scheduled" | "live" | "sold_out" }     (CDN, short TTL)

POST /v1/sales/{id}/reserve
  headers: Authorization, Idempotency-Key: <uuid>, X-Challenge-Token: <bot check result>
  201: { "reservation_id": "rv_81723", "expires_at": "2026-12-22T12:10:05Z" }
  409: { "error": "already_reserved", "reservation_id": "rv_81723" }     // per-user limit
  410: { "error": "sold_out" }
  429: { "error": "slow_down", "retry_after_s": 2 }
  403: { "error": "not_started" }

POST /v1/checkout
  headers: Idempotency-Key: <uuid>
  body: { "reservation_id": "rv_81723", "shipping_address": {...}, "payment_method_id": "pm_..." }
  202: { "order_id": "o_9", "status": "payment_pending" }

GET  /v1/orders/{id}           -> status: payment_pending | paid | payment_failed | expired
```

- `reserve` is the only hot endpoint, and it's tiny: authenticate, check a challenge token, run one Redis script, publish one message.
- `410 sold_out` is final, and the client stops retrying. `429` tells clients to back off, with `Retry-After`.
- Checkout returns **202**: payment is settled asynchronously and the order's status is polled or pushed.

## Detailed Design

### Why not decrement stock in the relational database

The straightforward implementation:

```sql
UPDATE sale_inventory SET sold = sold + 1 WHERE sale_id = $1 AND sold < total;
```

It's correct: the condition and the update are atomic, so it can't oversell. The problem is throughput:

- Every request contends for **one row**. The database serializes them on that row's lock; each holds the lock until commit, which includes writing and flushing the log.
- At a million requests per second, requests queue for the lock, connection pools fill, application threads block waiting for connections, timeouts fire, clients retry, and the retries add more load. The database, which also serves the rest of the store, becomes unresponsive.
- Almost all of that work is for requests that will lose: after the first 10,000 successes, every remaining request just reads `sold = total` and updates nothing, while still taking a lock and a connection.

The fix is to move the decision to something that can make it in microseconds, and let the database record only the winners.

### Decrementing stock with atomic counters in Redis

Redis executes commands one at a time on a single thread, and a Lua script runs atomically: no other command interleaves with it. A reserve script can therefore check the per-user limit, decrement the stock if positive and record the buyer as one indivisible step:

```typescript
// KEYS[1] = stock bucket, KEYS[2] = buyer key, KEYS[3] = wins log
// ARGV[1] = reservation ID, ARGV[2] = TTL seconds, ARGV[3] = user ID
const RESERVE_LUA = `
  if redis.call('EXISTS', KEYS[2]) == 1 then
    return {-1, redis.call('GET', KEYS[2])}          -- this user already has a reservation
  end
  local left = tonumber(redis.call('GET', KEYS[1]) or '0')
  if left <= 0 then return {0, ''} end               -- this bucket is empty
  redis.call('DECR', KEYS[1])
  redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[2]) -- one per user, expires with the reservation
  redis.call('XADD', KEYS[3], '*', 'rid', ARGV[1], 'user', ARGV[3])  -- the win is logged atomically
  return {1, ARGV[1]}
`;

// Undo a win that never became durable: only if the buyer key still belongs to this reservation.
const UNRESERVE_LUA = `
  if redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
  redis.call('DEL', KEYS[2])
  redis.call('INCR', KEYS[1])
  redis.call('XADD', KEYS[3], '*', 'undo', ARGV[1])
  return 1
`;
```

**Check-then-decrement oversells.** The non-atomic version:

```typescript
const left = Number(await redis.get(stockKey));   // two requests both read 1
if (left > 0) await redis.decr(stockKey);         // both decrement: stock is now -1, two winners
```

Between the `GET` and the `DECR`, other requests run. With a million requests per second, many read the same positive value and all decrement, selling more units than exist. The same bug exists in SQL as `SELECT stock` followed by `UPDATE stock = stock - 1` without a condition or lock. The decision and the change must be one atomic operation: a Lua script, or `DECR` followed by checking the result and undoing it with `INCR` if it went negative.

**Redis as a gate, the database as the truth.** Redis can lose recent writes on failover (replication is asynchronous). So:

- Every win is recorded durably: the reservation goes to Kafka immediately and into the database shortly after.
- The database's `sale_inventory` has its own conditional update (`reserved + sold < total`), so even if Redis allowed one too many, the database rejects the extra reservation (and that user is told "sold out" a moment later). Redis makes the fast decision; the database guarantees the invariant.
- If Redis is lost mid-sale, the counters are rebuilt from the database: `remaining = total − (reserved + sold)`, split across buckets again.

### Splitting stock across shards

One counter on one Redis node handles on the order of 100,000 scripts per second. At a million requests per second, the single key is a hot key that no hashing can spread, because it's one key (10.3). The fix is to **split the key**, as with sharded counters (5.18):

- Divide the 10,000 units into **N buckets** on N shards (or N keys spread over a cluster): for example 20 buckets of 500.
- Route each request to a bucket by hashing the user ID. Each bucket gets about 1/N of the traffic.
- **When a bucket is empty,** the user's request tries a few other buckets (random probing) before concluding "sold out", so units left in other buckets aren't stranded. Alternatively, a background rebalancer moves remaining units from slow buckets to busy ones.
- **Sold out** is declared when every bucket is empty; a small coordinator (or the last bucket to empty) sets the sold-out flag.

```typescript
const BUCKETS = 20;
const PROBES = 4;

export async function reserve(saleId: string, userId: string): Promise<ReserveResult> {
  if (await soldOutFlag(saleId)) return { status: "sold_out" };             // cached locally, refreshed every 100 ms

  const reservationId = newId("rv");
  const first = hash(userId) % BUCKETS;
  const order = [first, ...sampleOthers(first, BUCKETS, PROBES - 1)];     // own bucket, then a few random ones

  for (const b of order) {
    const keys = keysFor(saleId, b, userId);                              // [stock, buyer, wins] on bucket b's instance
    const [code, value] = await redisFor(b).eval(RESERVE_LUA, keys, [reservationId, "600", userId]);
    if (code === 1) {
      try {
        // Durable before the user is told: Kafka with acks from all in-sync replicas.
        await kafka.send("flash-reservations", { key: userId, value: { reservationId, saleId, userId, bucket: b } });
      } catch {
        // Redis took the unit, but nothing durable knows. Give it back and free the user's slot.
        await redisFor(b).eval(UNRESERVE_LUA, keys, [reservationId]);
        return { status: "retry", retryAfterS: 1 };                        // 503 with Retry-After
      }
      return { status: "reserved", reservationId, expiresAt: Date.now() + 600_000 };
    }
    if (code === -1) return { status: "already_reserved", reservationId: value };
  }
  await maybeMarkSoldOut(saleId);                                          // checks all buckets
  return { status: "sold_out" };
}
```

Redis and Kafka are two systems, so this is a write across two stores, and the code doesn't pretend otherwise. A failed send is compensated on the spot. A crash between the script and the send can't be compensated by the process that crashed, so a **reconciler** covers it: the reserve script logged every win to a per-bucket stream in the same atomic step, and the reconciler undoes any win that, well after it happened, is still missing from the database.

```typescript
// Every 10 s during the sale.
export async function reconcileWins(saleId: string): Promise<void> {
  const cutoff = Date.now() - 30_000;
  if ((await orderWorkers.consumedUpTo("flash-reservations")) < cutoff) return; // workers behind: wait for them
  for (let b = 0; b < BUCKETS; b++) {
    for (const win of await winsLog(saleId, b).olderThan(cutoff)) {
      if (win.undone || (await db.reservations.exists(win.reservationId))) continue;
      // Won in Redis, never made durable: return the unit and free the user's slot.
      await redisFor(b).eval(UNRESERVE_LUA, keysFor(saleId, b, win.userId), [win.reservationId]);
    }
  }
}
```

Each bucket is its own Redis instance (`redisFor(b)`), so the buyer key used by the script is per instance, next to that bucket's stock. In Redis Cluster the same effect needs one hash tag per bucket (`sale:{s1:b7}:stock`, `sale:{s1:b7}:buyer:u1`), because a script may only touch keys in one slot. Either way, a user's buyer key is per bucket. To enforce one per user across buckets, the per-user check happens once more durably in the database (`UNIQUE (sale_id, user_id)` on reservations), and a duplicate found there is rejected and its unit returned. Routing each user to a fixed first bucket keeps this rare.

**An alternative: hand tokens to app servers.** Instead of a central counter, split stock into batches handed out to each sale API server ahead of time (each server gets 200 "tokens" in memory). A server sells from its local batch with no network call at all, and asks for more when it runs out. It's even faster, but a crashed server takes its unsold tokens with it until they're reclaimed, and load balancing must be even or some servers sell out early. Either way, the idea is the same: split the hot counter so no single point handles all the traffic.

### Queueing orders

A win in Redis is a decision, not an order. Creating the order (reservation row, order row, inventory update, payment intent) involves several database writes, and doing it synchronously for every winner in the same second would put a burst of 10,000 transactions on the database at once, while it's also serving the rest of the store.

Instead (10.2):

1. The sale API publishes each win to a Kafka topic and returns the reservation to the user immediately.
2. **Order workers** consume the topic at a controlled rate, matching what the database sustains comfortably, and for each win:
   - insert the reservation (`UNIQUE (sale_id, user_id)` and `reservation_id` as primary key, so a redelivered message is a no-op);
   - conditionally increment `sale_inventory.reserved` (`reserved + sold < total`), the final guard against overselling;
   - create the order in `payment_pending`.
3. The user's checkout page shows "Reserved, complete your purchase in 10:00", and checkout works once the order row exists, a second or two later. If the user is faster than the worker, checkout waits briefly or reads the reservation from Redis.

Because Kafka holds the wins durably, a worker crash or a slow database delays order creation without losing any wins (5.12).

### A waiting room and rate limits

Even the Redis gate shouldn't receive 2 million requests per second if most of them are retries, duplicates and bots. The front door sheds load in layers, cheapest first (8.7):

1. **The CDN serves everything static:** the product page, images, the countdown. The client computes the countdown from `server_time` in the response, so users with wrong clocks don't click early. The buy button's API isn't called before the start time; early calls get `403 not_started` from the edge.
2. **Sold out is answered at the edge.** Once all buckets are empty, the sold-out flag is published to the CDN (a short-TTL cached response or edge configuration), and every further request gets `410` from the edge without touching any server. For a sale that sells out in 8 seconds, everything after second 8 costs nothing.
3. **Rate limits per account and device** at the gateway (5.13): one reserve attempt per second per account, a few per device. Keying on the account and device fingerprint, not just IP, matters because bots rotate IPs (9.4).
4. **An admission gate or waiting room:** for very large sales, all users go into a queue at the start time with randomized positions among those present at start, and are admitted at the rate the sale API can handle (as in 11.15). For smaller sales, a simple token bucket on the sale API, returning 429 with jittered `Retry-After`, is enough.
5. **Client behaviour:** the app disables the button after a click, retries only on 429 with jittered backoff, and stops on 410.

The sale API runs on its **own fleet**, with its own Redis and its own capacity. A flash sale can't be allowed to consume the resources that normal shopping and checkout need. If it melts down, it melts down alone.

### Blocking bots

Bots are the real adversary in a flash sale. They react in milliseconds, run thousands of accounts, and resell the stock. Defenses, from before the sale to after it:

| When | Defense |
|---|---|
| Before | Require accounts created and verified (email, phone) days before the sale; optional pre-registration and a lottery for the most hyped drops |
| At entry | A challenge (CAPTCHA or proof-of-work) issued before the start and redeemed for a one-time challenge token required by `reserve` |
| At request | Bot management at the edge (device fingerprinting, behavioral signals, known bad networks); rate limits per account, device and payment instrument |
| At reserve | One per account; ordering randomized among simultaneous arrivals so raw speed matters less |
| At checkout | One per payment card, per shipping address (normalized), per phone number |
| After | Review orders for bot patterns (many accounts, one address); cancel and return stock, ideally to a second-chance pool for verified users |

No single defense works alone; together they make buying at scale expensive enough that most bots fail.

### Settling payments asynchronously

Users who win still have to pay, which takes minutes:

- The reservation has a **payment window** (10 minutes). The user enters their address and payment details; checkout submits the payment with an idempotency key derived from the reservation ID and returns 202. When payment succeeds, the user's buyer key is extended to the end of the sale (`EXPIRE`), so a paying customer can't win a second unit in Redis once the window's TTL runs out.
- The payment service authorizes and captures asynchronously (11.24); the order moves from `payment_pending` to `paid`, or to `payment_failed` with a chance to retry within the window.
- **Expiry:** when the window passes without payment, an expiry job (indexed by `expires_at`, 5.17) moves the reservation to `expired` with a conditional update (only if still unpaid), decrements `sale_inventory.reserved`, and returns the unit to a Redis bucket (`INCR`). Returning units immediately reopens the sale for a moment, which can cause a burst of activity; some sales instead collect expired units and release them in a scheduled "second chance" round.
- **Race between payment and expiry:** the conditional status change decides. If payment completes first, the expiry's update matches nothing. If expiry wins, the late payment is refunded or voided.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Arrival spike of millions of requests per second | Overload of the sale API and Redis | CDN for static and sold-out responses, rate limits, admission gate, isolated fleet |
| Hot stock key | One Redis node saturated | Stock split into buckets across shards, with probing |
| Redis failover loses recent decrements | Possible extra reservations | Database conditional update as the final guard; rebuild counters from the database |
| Database overwhelmed by order creation | Slow orders, store-wide impact | Kafka queue and paced order workers; separate database capacity for the sale |
| Bots | Stock taken by resellers | Pre-verification, challenges, device and account limits, randomized ordering, post-sale review |
| Users don't pay | Units locked up | 10-minute window; expiry returns units; second-chance rounds |
| Duplicate reserve or checkout requests | Double reservations or charges | Per-user key in Redis, unique constraints in the database, idempotency keys on checkout and payment |
| Crash or Kafka failure after a Redis win | A unit taken with no durable record | Immediate compensation on a failed send; a reconciler over the wins log returns units missing from the database |
| Sale melts down | Main store affected | Dedicated fleet, Redis and limits; the rest of the store never shares the hot path |

## Distinctive Component

**The in-memory stock gate in front of a queued, durable order path.** An atomic Lua script (decrement-if-positive plus a per-user check) on stock split across Redis shards makes every reservation decision in microseconds and turns away 99.8% of requests before they touch anything slow. Winners flow through Kafka into the database at a rate it can sustain, where a conditional update is the final guarantee against overselling, and payments settle asynchronously within an expiring window. In front of it all, the edge, rate limits and bot defenses make sure the gate sees people rather than scripts, and the sold-out answer is served from the CDN.

## With More Time

- **Raffles and lotteries** instead of first-come-first-served for the most hyped items.
- **Multiple SKUs** (sizes, colors), each with its own split counters.
- **Multi-region sales** with stock allocated per region.
- **Real-time sale dashboards** for operations: requests, reservations, conversions, bot blocks.
- **Load testing and game days** to rehearse the sale at full scale, since a flash sale can't be debugged live.
- **Fraud scoring** at checkout for stolen cards, which flash sales attract.

## Trade-offs

- **Redis gate vs database decrement:** microsecond decisions for millions of requests, at the cost of a second copy of the stock that must be reconciled with the database, which stays authoritative.
- **Split stock vs one counter:** removes the hot key's ceiling. The cost is probing or rebalancing so units aren't stranded in quiet buckets, and slightly fuzzy "sold out" timing.
- **Queued orders vs synchronous creation:** protects the database. The cost is a second or two before the order exists and checkout can proceed.
- **Asynchronous payment with expiring reservations:** decision now, money later. The cost is units returning to sale after expiry.
- **Waiting room vs open gate:** controlled load and fairness, at the cost of users waiting in a queue.
- **Strict bot defenses vs friction:** verification and challenges deter bots but add steps for real customers.

## Gotchas

- **Decrementing stock in the relational database on every request at peak.** Every request contends on one row's lock; connection pools and timeouts collapse the database, which also serves the rest of the store. Gate with an atomic in-memory counter and let the database record only winners.
- **Overselling through check-then-decrement.** Reading the stock and decrementing in a separate step lets many requests see the same positive value. Make the check and the decrement one atomic operation (a Lua script or a conditional update).
- **Letting bots take the stock.** Scripts react in milliseconds with thousands of accounts. Require verified accounts, issue challenges, rate-limit by account and device, limit per card and address, randomize ordering, and review orders afterwards.
- **One Redis key for all stock** at millions of requests per second.
- **Answering "sold out" from servers** instead of the edge after stock runs out.
- **Running the sale on the main store's infrastructure.**
- **Reservations that never expire,** locking units with unpaid orders.
- **Telling the user "reserved" before the win is durable,** with no compensation if the publish fails, so units leak and users hold reservations that exist nowhere.

## Interview Questions

**Q (High): Why not just run `UPDATE inventory SET stock = stock - 1 WHERE stock > 0` for each buy request?**

Answer: It's correct, but it can't survive the load. Every request locks the same row until commit, so a million requests per second serialize on one lock; connection pools fill, requests time out, clients retry, and the database, shared with the rest of the store, falls over. Most of that work is for requests that will lose anyway. Instead, an atomic decrement-if-positive in Redis decides in microseconds; only the 10,000 winners go through a queue to the database, which keeps its own conditional update as the final guard.

The trap: "It's an atomic `UPDATE`, so it's safe": correct, but decrementing stock in the relational database on every request at peak serializes a million requests a second on one row lock.

**Q (High): How do you make sure you never sell unit 10,001?**

Answer: Every stock decision is atomic. In Redis, a Lua script checks the stock and decrements only if it's positive, so no two requests can both take the last unit. Behind it, order workers conditionally increment the database's reserved count (`reserved + sold < total`), so even if Redis lost writes in a failover and allowed an extra reservation, the database rejects it and that user is told it sold out. Reading the stock and then decrementing as two steps would oversell.

The trap: "`GET` the stock, and if it's above zero, `DECR` it": overselling through check-then-decrement, because thousands of requests read the same positive value; or treating Redis as the only source of truth.

**Q (High): Bots buy most of the stock in the first 100 milliseconds. How do you stop that?**

Answer: Layered defenses. Before the sale: only accounts verified days ahead, and pre-registration or a lottery for the most hyped drops. At entry: a challenge token required by the reserve call, and bot management at the edge using device and behavioral signals. At request: rate limits per account, device and payment instrument, not just IP, and randomized ordering among simultaneous arrivals so speed matters less. At checkout: one per card, address and phone. Afterwards: review orders for bot patterns and cancel them, returning stock to verified users.

The trap: "Rate-limit by IP and add a CAPTCHA on checkout": bots rotate IPs and take the stock at reserve time, long before checkout.

**Q (High): A single Redis key can't take a million requests a second. What do you do?**

Answer: Split the stock across buckets on several shards: for example 20 buckets of 500 units. Requests go to a bucket chosen by hashing the user ID, so each bucket takes about a twentieth of the traffic. When a user's bucket is empty, they probe a few other buckets before being told it's sold out, so no units get stranded. Sold out is declared when every bucket is empty. Another approach is to hand batches of stock to app servers ahead of time so they sell from local memory.

The trap: Assuming Redis Cluster spreads the load, when all the traffic is on one key that lives on one node.

**Q (High): A user reserves a unit and never pays. What happens?**

Answer: The reservation has a 10-minute payment window. An expiry job, indexed by `expires_at`, moves unpaid reservations to `expired` with a conditional update (only if still unpaid), decrements the reserved count in the database and returns the unit to a Redis bucket, or to a pool for a later second-chance round. If payment and expiry race, the conditional status change decides: a payment arriving after expiry is voided or refunded.

The trap: Reservations that never expire, so unpaid units stay locked while others want them.

**Q (Medium): Redis fails over in the middle of the sale and loses the last second of decrements. Now what?**

Answer: Every win was published to Kafka and recorded in the database, which has its own conditional inventory update, so the truth survives. The new Redis primary has slightly too much stock, so a few extra requests may win in Redis, but the database rejects them when the order workers process them, and those users are told the item sold out. Counters can also be rebuilt from the database: remaining equals total minus reserved minus sold, split across buckets again.

The trap: Treating Redis as the only record of reservations.

**Q (Medium): Why queue orders instead of creating them right away?**

Answer: Winners arrive in a burst of thousands within a second, and creating an order means several database writes. Doing them synchronously puts a burst on the database just as it's under stress, shared with the rest of the store. Publishing each win to Kafka lets the user see "reserved" immediately while order workers create orders at a rate the database handles comfortably, idempotently by reservation ID. Kafka keeps wins durable if workers or the database are slow.

The trap: Creating orders synchronously for every winner, turning the order database into the next bottleneck.

**Q (Medium): Once the stock is gone, how do you stop millions of requests from still hitting your servers?**

Answer: Answer sold out at the edge. When all buckets are empty, set a sold-out flag and publish it to the CDN as a short-TTL cached response or edge rule, so every further reserve request gets 410 from the edge. The sale API also checks a locally cached flag before touching Redis. Clients stop retrying on 410. If expired reservations return units, the flag is cleared or a scheduled second-chance round opens.

The trap: Letting every request after sell-out reach the API and Redis just to be told no.

**Q (Medium): How do you enforce one unit per customer?**

Answer: At several layers. The reserve script checks and sets a per-user key atomically with the decrement. The reservations table has `UNIQUE (sale_id, user_id)` as the durable guarantee, catching duplicates across buckets. Checkout limits one per payment card, normalized shipping address and phone number, because bots use many accounts. Idempotency keys make retries return the same reservation.

The trap: Checking the per-user limit in a separate step from the decrement, so two quick clicks both reserve.

**Q (Low): How would you make the sale fairer than first-come-first-served?**

Answer: Two options. A waiting room that gives random positions to everyone who arrives before the start, then admits in that order, so millisecond reaction speed doesn't decide. Or a raffle: users register during a window, winners are drawn at random after it closes and get a time-limited purchase link. Both reduce the advantage of bots and fast connections, at the cost of a less immediate experience.

The trap: Assuming first-come-first-served is fair when bots and connection speed decide who comes first.

**Q (Low): How does a winner learn they've won and proceed?**

Answer: The reserve call returns the reservation ID and expiry immediately after the Redis script succeeds and the win is published to Kafka; if the publish fails, the win is undone and the client is told to retry. The client goes to checkout with a countdown. The order row appears a second or two later when the worker processes the win; checkout waits briefly if the user is faster, or reads the reservation from Redis. Payment is submitted with an idempotency key, and the order status updates asynchronously.

The trap: Making the user wait for order creation and payment inside the reserve request.

## Mid vs Senior vs Staff

- **Mid-level:** an atomic counter in Redis, a queue for orders, rate limiting and a CDN for the product page. Knows check-then-decrement is wrong.
- **Senior:** a Lua script with decrement-if-positive and per-user checks; splitting the hot key into buckets with probing; the database as the final guard and the source for rebuilding counters; queued, idempotent order creation; expiring reservations with conditional expiry; sold-out at the edge; layered bot defenses.
- **Staff:** treats the sale as an event to engineer end to end: isolated infrastructure so it can't hurt the store, load tests and rehearsals, fairness as a product decision (waiting room or raffle), the economics of bots and resale, operational dashboards and kill switches, and how each component's failure (Redis, Kafka, payment) degrades without overselling.

## Self-Assessment

- [ ] Explain why a relational decrement collapses at peak even though it's correct.
- [ ] Write the atomic reserve script and explain why check-then-decrement oversells.
- [ ] Split a hot stock key across shards and handle empty buckets.
- [ ] Design queued order creation with the database as the final guard.
- [ ] Design reservation expiry and the race with late payments.
- [ ] List bot defenses at each stage of the sale.

## Links

- **Reuses:** [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md), [5.13 Rate limiter](../phase-05-building-blocks/13-rate-limiter.md), [5.18 Sharded counters](../phase-05-building-blocks/18-sharded-counters.md), [8.7 Backpressure and load shedding](../phase-08-apis-and-architecture/07-backpressure-and-load-shedding.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md)
- **Next:** [11.18 Leaderboard](18-leaderboard.md)
