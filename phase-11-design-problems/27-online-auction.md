# 11.27 Online Auction

## Quick Reference

| | |
|---|---|
| Core problem | Accept bids on millions of auctions so the highest valid bid always wins, even when thousands of bids hit one auction in its final seconds; show every watcher the current price live; and close each auction exactly on time |
| Accepting bids | The auction row holds the current price, leader and version. A bid is applied by one **conditional update** (`WHERE version = ?` or `WHERE status = 'open' AND end_at > clock_timestamp()`), together with an append to the bids table, in one transaction. Never read-check-write in application code |
| Proxy bidding | Bidders give a hidden maximum; the system bids for them by the minimum increment. The leader's maximum is part of the auction state that the conditional update protects |
| Time | **The server's clock decides.** A bid counts if its conditional update executes before `end_at` by the database's clock (`clock_timestamp()`, not the transaction-start `now()`). Client countdowns are display only, corrected by a server time offset. Optional soft close extends the end when late bids arrive |
| Live updates | Watchers hold WebSocket or SSE connections; gateways subscribe per auction and receive **coalesced state** (latest price, leader, end time) a few times a second. Outbid alerts go to the user's own channel and push notifications |
| Closing | Bids are already refused after `end_at`, so closing is safe even if late. A scheduler with a time-indexed job table runs an idempotent close (winner, reserve check, order, notifications) at `end_at` |
| Biggest traps | Read-then-write bid checks that lose updates; trusting client clocks for the deadline; watchers polling for new bids |

## What's Being Tested

An auction is a contention problem (10.5) with a deadline and an audience. The interviewer looks for:

- **Correct concurrency on one row** (6.6): two bidders racing must never result in a lower bid overwriting a higher one. The expected answer is an atomic conditional update or optimistic concurrency with a version, not a check in application code.
- **Time as a correctness issue:** which clock decides whether a bid was in time, how clients display countdowns, and how to be fair to bidders with slow networks.
- **Real-time fan-out** (10.6): many watchers on a hot auction, updated within a second, without polling.
- **Scheduled work** (5.17): closing millions of auctions on time, many at the same minute, exactly once.
- **Domain detail:** proxy bidding, minimum increments, reserve prices, sniping and soft close, and non-paying winners.

## Try It First

Attempt this in 45 minutes before reading on: design an online auction site with 10 million active auctions. Users bid and can set a maximum bid that the system uses on their behalf. Popular auctions get a thousand bids a second in their final seconds and have a million people watching. Every watcher sees the price update live, and the auction must close exactly at its end time with the right winner.

## Requirements

### Functional

- Sellers create auctions: start price, optional reserve price, bid increments, start and end time, optional buy-it-now price.
- Bidders place bids, including a maximum (proxy) bid; the system bids up to that maximum automatically.
- Everyone viewing an auction sees the current price, bid count, leader (anonymised) and time remaining, live.
- Outbid bidders are notified immediately.
- At the end time, the highest valid bid wins if it meets the reserve; the winner is asked to pay.
- Optional soft close: a late bid extends the auction by a few minutes.

### Non-functional

- 10 million active auctions; 1 million new auctions/day.
- 50 million bids/day; peaks of 5,000 bids/s overall and 1,000 bids/s on one auction.
- 20 million concurrent viewers; up to 1 million on one auction.
- A bid is acknowledged within 200 ms; watchers see new prices within 1 second.
- No accepted bid is ever lost or ordered wrongly; no bid accepted after the end.
- Auctions close within seconds of their end time.

### Out of scope

- Search and browsing (an index like 5.15, with an "ending soon" sort).
- Payments (11.24) and shipping.
- Seller reputation and dispute handling.

## Estimation

**Bids.**

- 50M bids/day ≈ 580/s on average. Bidding clusters at auction ends, and auctions cluster at popular end times (Sunday evening), so peaks of about **5,000 bids/s** overall.
- The hottest auction (a rare item or a charity auction with a celebrity) can see **1,000 bids/s** in its last seconds, all on one row.

**Watchers.**

- 20M concurrent viewers across auctions; most auctions have a handful, the hottest have **1 million**.
- Polling every 2 seconds would be 10 million requests a second overall, and 500,000/s on one auction's data.
- With push and coalescing (at most 4 updates a second per auction), the hottest auction sends 4 messages a second to each of a few hundred gateways, which write to their local sockets.

**Closings.**

- 1M auctions end per day on average (12/s), but sellers pick round times: tens of thousands can end in the same minute, thousands in the same second (exactly 20:00:00).

**Storage.**

- Auctions: 10M active × about 1 KB = 10 GB (plus closed auctions archived).
- Bids: 50M/day × about 100 bytes = 5 GB/day.
- Small. The difficulty is contention and timing, not volume.

## Storage Schema

**Auctions** (relational, sharded by `auction_id` when needed):

| Column | Notes |
|---|---|
| `auction_id` (PK), `seller_id`, `title`, `category` | |
| `start_price_minor`, `reserve_price_minor`, `buy_now_price_minor`, `currency` | money in integer minor units |
| `increment_rule` | e.g. a table of price bands and increments |
| `start_at`, `end_at` | server time (UTC); `end_at` may move forward with soft close |
| `status` | `scheduled`, `open`, `closed`, `cancelled` |
| `current_price_minor` | the visible price |
| `leader_id`, `leader_max_minor` | the current winner and their hidden maximum |
| `bid_count`, `version` | `version` increments with every change |
| `extensions` | count of soft-close extensions |

**Bids** (append-only, partitioned by `auction_id`):

| Column | Notes |
|---|---|
| `auction_id`, `bid_id` | `bid_id` is a time-ordered ID |
| `bidder_id`, `max_amount_minor` | what the bidder offered |
| `received_at` | server time at acceptance |
| `outcome` | `pending` (while being decided), `leading`, `outbid`, `rejected_too_low`, `rejected_closed` |
| `price_after_minor`, `auction_version` | the auction state this bid produced |
| `idempotency_key` | unique per `(auction_id, idempotency_key)`; inserting the row is the claim, so retried submissions apply once |

**Close jobs** (scheduler, 5.17): `close_jobs(auction_id, run_at, status, lease_owner, lease_until, attempts)`, indexed on `(status, run_at)`.

**Results:** `auction_results(auction_id, winner_id, final_price_minor, reserve_met, closed_at, order_id)`.

**Watch lists:** `watches(user_id, auction_id)` for notifications and "my watched items"; live viewers aren't stored, they're connections.

**Connection registry** (Redis, as in 10.6): `conn:{user_id} → set of gateway IDs`, written by gateways on connect with a short TTL refreshed by heartbeats. It's how a personal `outbid` message finds the user's live connections.

**Outbox** for events: `BidAccepted`, `Outbid`, `AuctionExtended`, `AuctionClosed`.

## High-Level Design

```mermaid
graph LR
  B[Bidders and watchers] -->|POST bid| API[Bid service]
  API --> DB[(Auctions + bids<br/>conditional updates)]
  DB -->|outbox| K[[Kafka: auction events<br/>key auction_id]]
  K --> PUB[Live publisher<br/>coalesce per auction]
  PUB --> GW[Gateways<br/>subscribed per auction]
  GW -->|WebSocket / SSE| B
  K --> NOTIF[Notifications<br/>outbid, won, ending soon]
  NOTIF --> REG[(Connection registry<br/>user to gateways)]
  NOTIF -->|personal outbid| GW
  NOTIF -->|mobile push| B
  GW -.register on connect.-> REG
  SCH[Scheduler<br/>close_jobs by run_at] --> CLOSE[Close worker<br/>idempotent]
  CLOSE --> DB
  CLOSE --> ORD[Order + payment]
```

- **Bids** go to the bid service, which applies them to the auction row with a conditional update and appends the bid, in one transaction, then publishes an event through the outbox.
- **Live updates:** a publisher consumes auction events, keeps the latest state per auction, and sends coalesced updates to the gateways subscribed to that auction, which push them to viewers.
- **Notifications:** outbid alerts go to the affected bidder's live connections (found in the connection registry) and as push notifications.
- **Server time:** every API response and live message carries `server_time`, so clients can correct their countdowns.
- **Closing:** a scheduler fires close jobs at each auction's end time; the close worker finalises the result idempotently.

## API Design

```
GET  /v1/auctions/{id}
  200: { "auction_id": "a_1", "status": "open", "current_price_minor": 12500, "currency": "EUR",
         "min_next_bid_minor": 13000, "bid_count": 41, "leader": "b***7", "end_at": "2026-12-22T20:00:00Z",
         "version": 87, "server_time": "2026-12-22T19:58:12.304Z" }

POST /v1/auctions/{id}/bids
  headers: Idempotency-Key: 4f0c...
  body: { "max_amount_minor": 20000 }
  200: { "outcome": "leading", "current_price_minor": 13000, "your_max_minor": 20000, "version": 88,
         "server_time": "..." }
  200: { "outcome": "outbid", "current_price_minor": 20500, "min_next_bid_minor": 21000 }   // proxy beat you
  409: { "error": "auction_closed", "end_at": "..." }
  422: { "error": "bid_too_low", "min_next_bid_minor": 13000 }

WS   /v1/live  ->  { "subscribe": ["a_1"] }
  <- { "type": "state", "auction_id": "a_1", "version": 88, "current_price_minor": 13000,
       "bid_count": 42, "end_at": "...", "server_time": "..." }
  <- { "type": "outbid", "auction_id": "a_1", "current_price_minor": 20500 }      // personal

POST /v1/auctions                (seller creates)
POST /v1/auctions/{id}/watch
```

- **Every response includes `server_time`**, which clients use to correct their countdowns.
- Live messages carry **state with a version**, not individual bids. A client that misses some just applies the newest version it receives.
- Bids require an `Idempotency-Key`, so a retried tap on "Bid" applies once (7.6).

## Detailed Design

### Accepting concurrent bids

**The lost-update bug.** The obvious implementation reads, checks and writes:

```typescript
// WRONG: read-then-write in application code.
const a = await db.one(`SELECT current_price_minor FROM auctions WHERE auction_id = $1`, [id]);
if (bid > a.current_price_minor) {
  await db.exec(`UPDATE auctions SET current_price_minor = $1, leader_id = $2 WHERE auction_id = $3`, [bid, user, id]);
}
```

Alice bids 120 and Bob bids 110, at the same moment, on an auction at 100. Both read 100. Both checks pass. Alice's update runs first (120), then Bob's (110) overwrites it. The auction shows 110 with Bob leading, and Alice's higher bid is lost. Under default isolation levels this isn't prevented (6.5), and in testing it never shows up, because tests rarely race. Under load in the final seconds, it happens routinely.

**The fix: let the database decide atomically** (6.6, 10.5). The simplest version, without proxy bidding, is one statement:

```sql
UPDATE auctions
SET current_price_minor = $bid, leader_id = $user, bid_count = bid_count + 1, version = version + 1
WHERE auction_id = $id
  AND status = 'open'
  AND end_at > clock_timestamp()                        -- the database's clock at this moment, see below
  AND $bid >= current_price_minor + $min_increment
RETURNING version;
```

`clock_timestamp()` rather than `now()`: in Postgres, `now()` is the time the **transaction started**. A bid whose transaction began at 19:59:59.9 and then waited a second for the row lock would still see `now()` before `end_at` and be accepted after the end. `clock_timestamp()` reads the clock when the condition is evaluated.

If no row is updated, the bid lost the race or was too low or too late, and the service re-reads to tell the bidder which. Two concurrent bids serialise on the row lock: the second one's `WHERE` is evaluated against the first one's result, so 110 can't overwrite 120.

**With proxy bidding**, the new state depends on the leader's hidden maximum, so the decision has more inputs. A bid of maximum `B` from user `X`, against price `P`, leader `L` with maximum `M`, and increment `inc`:

- If `B < P + inc` (or, with no bids yet, below the start price): reject as too low.
- If `X` is already the leader: raise their maximum to `B`. The price doesn't change (unless it's below the reserve and the higher maximum now meets it).
- If `B > M`: `X` becomes the leader; the price becomes `min(B, M + inc)`. `L` is outbid.
- If `B <= M`: `L` stays the leader; the price becomes `min(M, B + inc)`. `X` is immediately outbid by the proxy. (Ties go to the earlier bidder, `L`.)

That logic is easiest in code, protected by **optimistic concurrency**: read the row with its version, compute the new state, write it back only if the version hasn't changed, and retry if it has.

```typescript
export async function placeBid(auctionId: string, bidderId: string, maxMinor: number, idemKey: string): Promise<BidResult> {
  for (let attempt = 0; attempt < 5; attempt++) {
    const result = await db.tx(async tx => {
      // Claim the idempotency key by inserting the bid row first. A concurrent retry with the same
      // key blocks on the unique index until this transaction ends, then inserts nothing.
      const bidId = newId("bid");
      const claim = await tx.exec(
        `INSERT INTO bids (auction_id, bid_id, bidder_id, max_amount_minor, received_at, outcome, idempotency_key)
         VALUES ($1, $2, $3, $4, clock_timestamp(), 'pending', $5)
         ON CONFLICT (auction_id, idempotency_key) DO NOTHING`,
        [auctionId, bidId, bidderId, maxMinor, idemKey]);
      if (claim.rowCount === 0) {                                                    // retried request
        const prior = await tx.one(`SELECT outcome, price_after_minor FROM bids WHERE auction_id = $1 AND idempotency_key = $2`,
                                   [auctionId, idemKey]);
        return { kind: "done", value: fromStoredBid(prior) };
      }
      const record = (outcome: string, price: number | null, version: number | null) => tx.exec(
        `UPDATE bids SET outcome = $3, price_after_minor = $4, auction_version = $5 WHERE auction_id = $1 AND bid_id = $2`,
        [auctionId, bidId, outcome, price, version]);

      const a = await tx.one(`SELECT *, clock_timestamp() AS db_now FROM auctions WHERE auction_id = $1`, [auctionId]);
      if (a.status !== "open" || a.end_at <= a.db_now) {
        await record("rejected_closed", null, null);                                // rejected bids are recorded too
        return { kind: "done", value: { outcome: "rejected_closed" } };
      }

      const next = decide(a, bidderId, maxMinor);       // the proxy rules above; soft close uses a.db_now
      if (next.outcome === "rejected_too_low") {
        await record("rejected_too_low", null, null);
        return { kind: "done", value: next };
      }

      const updated = await tx.exec(
        `UPDATE auctions SET current_price_minor = $1, leader_id = $2, leader_max_minor = $3,
                bid_count = bid_count + 1, version = version + 1, end_at = $4
         WHERE auction_id = $5 AND version = $6 AND status = 'open' AND end_at > clock_timestamp()`,
        [next.price, next.leaderId, next.leaderMax, next.endAt, auctionId, a.version]);
      if (updated.rowCount === 0) return { kind: "retry" };   // someone else changed it: roll back, claim included

      await record(next.outcome, next.price, a.version + 1);
      await tx.exec(`INSERT INTO outbox (event_id, type, payload) VALUES ($1, 'BidAccepted', $2)`,
                    [`bid:${bidId}`, { auctionId, version: a.version + 1, price: next.price, outbid: next.outbidUserId }]);
      return { kind: "done", value: next };
    });
    if (result.kind === "done") return result.value;
    await sleep(jitter(5 * 2 ** attempt));                                           // brief backoff before re-reading
  }
  throw new TooMuchContention(auctionId);                                            // see hot auctions below
}
```

- The `UPDATE` re-checks `version`, `status` and `end_at` (against `clock_timestamp()`), so the check and the write are one atomic step.
- The bid row is inserted **first**, as the idempotency claim. A retry can't slip past a read that found nothing, because the unique index on `(auction_id, idempotency_key)`, not a prior read, decides. If the transaction rolls back for a version conflict, the claim rolls back with it and the next attempt claims again.
- **Every bid is recorded,** including outbid and rejected ones, with the auction version it produced. That gives an audit trail and a deterministic history for disputes.
- `SELECT ... FOR UPDATE` (pessimistic locking) works too: it locks the row while deciding, so there are no retries, but concurrent bidders queue behind the lock. With short transactions, a single row handles a few thousand bids a second either way.

### Hot auctions

At 1,000 bids a second on one auction, optimistic retries multiply: most attempts read a version that's stale by the time they write. Options, in order:

- **Pessimistic locking** on the row: bidders queue on the lock instead of retrying, which wastes less work under contention. Keep the transaction tiny: no network calls inside it.
- **A single writer per auction** (10.5): route all bids for an auction to one partition of a queue, or to an in-memory actor in a bid engine that owns the auction's state. It applies bids in arrival order with no contention at all, persists each accepted bid (or a small batch) to the database before acknowledging, and publishes the new state. One actor can apply tens of thousands of bids a second. If its host fails, another loads the state from the database and continues; a lease with a fencing token (7.5) stops the old owner from writing.
- **Admission control:** per-user bid rate limits and rejecting bids that are already below the current price at the edge (from a cached price) remove useless work before it reaches the writer.

Most auctions never need more than the conditional update. The single-writer path is reserved for auctions flagged as hot, either predicted (a celebrity charity auction) or detected by bid rate.

### Time and fairness near the deadline

**Whose clock?** Client clocks are wrong by seconds or minutes, and anyone can change theirs. If the server trusted a client-supplied timestamp ("I bid at 19:59:59"), a bidder could submit after the end with a forged time. So:

- **A bid is in time if its conditional update executes before `end_at` by the database's clock.** The check is inside the update (`end_at > clock_timestamp()`), so there's one clock and one atomic decision. Application servers' clocks don't matter, and neither do clients'. The close worker locks the same row, so a bid and the close are strictly ordered: once the row is `closed`, no later update can match.
- If bids go through a single-writer actor instead, the bid's acceptance time is stamped by the bid service on receipt (servers are NTP-synchronised to within milliseconds). Queue position is **not** the deciding factor: a bid stamped at 19:59:59.998 on one host can reach the queue after a close event enqueued at 20:00:00.000. So the actor compares each bid's stamp with `end_at` itself, and on the close event it waits out a short grace period (longer than the worst stamp-to-queue delay) before finalising, then rejects anything stamped after `end_at`.

**Client countdowns.** The countdown shown to users is computed from `end_at` and the client's estimate of server time. Each response includes `server_time`; the client keeps an offset (`server_time − local_time`, adjusted by half the round trip) and displays `end_at − (local_now + offset)`. A wrong phone clock then doesn't show a misleading countdown. The display is a convenience; the server decides.

**Sniping and fairness.** In a hard-close auction, the winning strategy is to bid in the last second, giving others no time to respond. That rewards fast connections and bidding bots, and frustrates everyone else. Two design answers:

- **Proxy bidding** makes sniping less useful: bidders enter the most they'll pay, and the system responds instantly on their behalf, so a sniper still has to beat everyone's true maximum.
- **Soft close (anti-sniping):** if a bid is accepted in the final 2 minutes, `end_at` moves to 2 minutes after that bid. The auction ends only after 2 minutes with no bids, so everyone has a chance to respond. The extension happens in the same conditional update as the bid (`end_at = greatest(end_at, clock_timestamp() + interval '2 minutes')`) and is broadcast like any other state change. A cap on extensions prevents an auction running forever.

Which to use is a product decision; the system supports both. Network latency still differs between bidders, but with soft close it stops deciding outcomes.

### Live bid updates to watchers

**Why not poll.** A million watchers polling the auction every 2 seconds is 500,000 requests a second on one auction's data, and each sees changes up to 2 seconds late, just when timing matters most. Multiply by 20 million viewers across the site, and polling becomes the largest load in the system, nearly all of it returning unchanged data.

**Push through gateways (10.6):**

- Viewers open a WebSocket or SSE connection to a gateway and subscribe to the auctions on their screen.
- Gateways are placed by load, not by auction. A gateway subscribes to an auction's channel when its first local viewer subscribes, and unsubscribes when the last leaves.
- The **live publisher** consumes auction events (keyed by auction ID, so per-auction order is preserved), keeps the latest state per auction, and sends it once to each subscribed gateway, which writes it to its local sockets.

**Coalesce state, don't stream every bid.** Watchers need the current price, leader, bid count and end time. At 1,000 bids a second, sending each one is pointless: the client would render 1,000 updates a second. The publisher sends the latest state at most every 250 ms per auction (and immediately for important changes: an extension, the close). A message carries the version, so a client ignores anything older than what it has. A recent-bids list ("last 10 bids") can be included as a small, capped array.

**Reconnects** are trivial with state-based updates: on reconnect, the client receives the current state snapshot (from the publisher's cache), and its version supersedes whatever it had. There's no backlog to replay.

**Personal events.** Outbid alerts go only to the outbid user: through their own live connection if they have one (looked up in the connection registry), and as a mobile push notification, since they may not be watching. "Ending soon" reminders for watched auctions are scheduled notifications.

**Final seconds.** Load on gateways peaks at the end of popular auctions, when many viewers join at once. Gateways serve the initial state from the publisher's cache, never from the database, and the bid service is protected by rate limits, so a surge of viewers doesn't become a surge of database reads.

### Closing the auction on time

**Correctness doesn't depend on the closer.** Bids are refused once `end_at` has passed by the database clock, whether or not anything has marked the auction closed. So the outcome (who won, at what price) is fixed at `end_at`. The close job does the follow-up work: recording the result, creating the order, notifying the winner and losers, releasing the seller's listing.

**Scheduling closes (5.17):**

- When an auction is created, a close job is inserted with `run_at = end_at`.
- Scheduler workers poll for due jobs using the index on `(status, run_at)`, claiming them with a lease (`SELECT ... FOR UPDATE SKIP LOCKED` or a conditional update), so each job runs on one worker at a time.
- **Soft close:** the close worker re-reads `end_at` when it runs. If the auction was extended, it reschedules the job for the new `end_at` and exits.
- **Bursts:** tens of thousands of auctions ending at 20:00:00 become tens of thousands of due jobs at once. Workers claim them in batches and the fleet scales for known peaks (the end-time distribution is known days ahead). Closes completing a few seconds late are fine, because the result was already fixed by `end_at`.

**The close is idempotent:**

```typescript
export async function closeAuction(auctionId: string): Promise<void> {
  await db.tx(async tx => {
    const a = await tx.one(`SELECT *, clock_timestamp() AS db_now FROM auctions WHERE auction_id = $1 FOR UPDATE`, [auctionId]);
    if (a.status === "closed") return;                                   // already done: run twice safely
    if (a.end_at > a.db_now) {                                           // extended by a late bid
      await scheduler.reschedule(tx, auctionId, a.end_at);
      return;
    }
    const reserveMet = a.leader_id !== null && a.current_price_minor >= (a.reserve_price_minor ?? 0);
    await tx.exec(`UPDATE auctions SET status = 'closed', version = version + 1 WHERE auction_id = $1 AND status = 'open'`,
                  [auctionId]);
    await tx.exec(
      `INSERT INTO auction_results (auction_id, winner_id, final_price_minor, reserve_met, closed_at)
       VALUES ($1, $2, $3, $4, now()) ON CONFLICT (auction_id) DO NOTHING`,
      [auctionId, reserveMet ? a.leader_id : null, a.current_price_minor, reserveMet]);
    await tx.exec(`INSERT INTO outbox (event_id, type, payload) VALUES ($1, 'AuctionClosed', $2)`,
                  [`close:${auctionId}`, { auctionId, winnerId: reserveMet ? a.leader_id : null, price: a.current_price_minor }]);
  });
}
```

**After closing:**

- `AuctionClosed` flows to the order service (creating an order with a payment deadline), the live publisher (final state to watchers) and notifications (winner, outbid bidders, seller).
- **Reserve not met:** no winner; the seller can relist or make a second-chance offer to the highest bidder.
- **Winner doesn't pay** by the deadline: the order is cancelled, the bidder gets a strike, and the seller can offer the item to the next-highest bidder at their maximum bid.

### Integrity of bidding (if asked)

- **Shill bidding** (sellers or their friends bidding up their own items) is checked: sellers can't bid on their own auctions; patterns of accounts that bid on one seller's items and never win are flagged.
- **Bid retraction** is rare and controlled (an obvious typo, within limits). It's an explicit event that recomputes the auction state from the remaining bids, not a deletion.
- **Bidder eligibility:** verified account and payment method on file, checked before the transaction, cached.
- **Rate limits** per user and per auction stop bots from flooding bids (5.13).

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Concurrent bids | Lower bid overwrites higher | Conditional update with version or status/end checks; bid append in the same transaction |
| Hot auction | Retries and lock queues | Pessimistic lock with tiny transactions; single writer per hot auction; edge rejection of stale bids |
| Late bids | Bids accepted after the end | `end_at > clock_timestamp()` inside the update; in the single-writer path, the actor checks each bid's stamp against `end_at` |
| Client clock skew | Misleading countdowns, forged times | Server time decides; clients correct their display with a server time offset |
| Sniping | Unfair outcomes | Proxy bidding; optional soft close with capped extensions |
| Polling watchers | Massive read load, late updates | Gateways with per-auction subscriptions; coalesced state pushes |
| Closing bursts | Late closes | Indexed scheduler with leases, batch claims, scaled for known peaks; result fixed at `end_at` anyway |
| Duplicate submissions or closes | Double bids or results | Idempotency keys on bids; idempotent close with `ON CONFLICT` |

## Distinctive Component

**The auction row as the single point of decision.** Each auction's price, leader, hidden maximum, version and end time live in one row, and every bid is decided by a conditional update against it, together with the append of the bid and its outbox event, in one transaction. The database's clock is the only clock, so "before the end" is part of the same atomic check. Everything else hangs off that decision: watchers receive coalesced, versioned state through subscribed gateways; outbid users get personal alerts; and a scheduled, idempotent close records a result that was already fixed at `end_at`. Hot auctions move the same decision to a single in-memory writer per auction.

## With More Time

- **Sealed-bid and Dutch auctions** with different winner rules.
- **Bid history views** with anonymised bidders and bid timing.
- **Fraud detection** on bidding patterns and account linking.
- **Regional latency fairness** with edge bid acceptance stamped by synchronised clocks.
- **Recommendations** of similar auctions ending soon.
- **Escrow and buyer protection** integrated with payments.

## Trade-offs

- **Optimistic vs pessimistic concurrency:** optimistic has no lock waits but wastes retries under contention; pessimistic queues bidders but does each bid once. A single writer removes contention but adds an ownership and failover layer.
- **Hard vs soft close:** hard close is predictable but rewards sniping; soft close is fairer but makes end times uncertain.
- **Coalesced state vs every bid:** far less fan-out and simpler reconnects, at the cost of viewers not seeing every intermediate bid live.
- **Database clock vs edge timestamps:** one authoritative clock and simple correctness, at the cost of distant bidders' latency; edge stamping is fairer to them but requires trusting synchronised clocks.
- **Sharding by auction:** each auction's decisions are local to one shard, which works because bids never span auctions.

## Gotchas

- **Read-then-write bid checks that lose updates.** Two bidders read the same price, both pass the check, and the later write wins even if it's lower. Decide with a conditional update (version or status and price conditions) or a row lock.
- **Trusting client clocks for the deadline.** Clients are wrong or lying. Decide "in time" with `end_at > clock_timestamp()` on the database's clock inside the update, and use server time only to correct the displayed countdown.
- **Checking the deadline against `now()` in Postgres,** which is the transaction's start time, so a bid that waited on the row lock past the end still passes.
- **Watchers polling for new bids.** A million watchers polling every 2 seconds is 500,000 requests a second for one auction. Push coalesced, versioned state through gateways subscribed per auction.
- **A close job that's the only thing preventing late bids,** so a delayed scheduler lets bids in after the end.
- **Non-idempotent closes,** producing two orders when the job runs twice.
- **Ignoring proxy bidding** in the concurrency design, so the hidden maximum isn't protected.
- **Deleting retracted bids** instead of recording a retraction event.

## Interview Questions

**Q (High): Two bids arrive on the same auction at the same moment. How do you make sure the higher one wins?**

Answer: The decision is made atomically in the database. The bid service reads the auction with its version, computes the new state (including proxy rules), and writes it with `UPDATE ... WHERE auction_id = ? AND version = ? AND status = 'open' AND end_at > clock_timestamp()`, with the bid row claimed in the same transaction. The second writer matches zero rows, re-reads the new state and re-decides against it. So 110 can never overwrite 120. A `SELECT ... FOR UPDATE` lock achieves the same by queueing.

The trap: Read-then-write bid checks that lose updates.

**Q (High): A bid arrives right at the end. Who decides whether it counts?**

Answer: The database's clock, inside the same conditional update: `end_at > clock_timestamp()`. In Postgres that has to be `clock_timestamp()`, because `now()` is fixed at transaction start, and a bid that waited on the row lock would be judged by when it started waiting. One clock, one atomic decision, no matter how many application servers there are. Clients never supply the bid time: their clocks are wrong or can be changed. Each response carries `server_time` so the client can correct its countdown display, but the display is cosmetic. With a single-writer actor, bids are stamped on receipt by synchronised servers, and the actor compares each stamp with `end_at` rather than trusting queue order.

The trap: Accepting the client's "I bid at 19:59:59" timestamp, or letting the countdown on the user's phone decide whether the bid was in time.

**Q (High): A million people watch an auction's final minute. How do they see new bids?**

Answer: Over WebSocket or SSE connections to gateways placed by load. Each gateway subscribes once to the auction's channel. The live publisher keeps the latest state per auction from the event stream and sends it to subscribed gateways at most every 250 ms (immediately for extensions and the close), as versioned state, not individual bids. Gateways write the same frame to their local viewers. Reconnecting clients just get the current state. Polling would be 500,000 requests a second for one auction.

The trap: Watchers polling for new bids.

**Q (High): How does an auction close exactly on time?**

Answer: The outcome is fixed at `end_at` regardless of the closer, because bids after `end_at` fail the conditional update. A scheduler holds a close job per auction indexed by run time; workers claim due jobs with leases and run an idempotent close: lock the row, re-check `end_at` (reschedule if extended), mark it closed, insert the result with `ON CONFLICT DO NOTHING`, and emit `AuctionClosed` via the outbox. A close that runs a few seconds late, or twice, changes nothing.

The trap: Relying on the close job to stop bids, so a delayed scheduler accepts bids after the end.

**Q (High): How does proxy bidding work, and how does it interact with concurrency?**

Answer: Each bidder gives a maximum; the system bids for the leader up to that maximum by the minimum increment. A new maximum `B` against leader maximum `M` and price `P`: if `B > M`, the new bidder leads at `min(B, M + inc)`; if `B <= M`, the leader stays at `min(M, B + inc)` and the new bidder is immediately outbid; ties go to the earlier bid. The leader's maximum is hidden state in the auction row, so it's read and written under the same version check, which keeps concurrent bids from deciding against a stale maximum.

The trap: Treating each bid as a simple "higher than current price" check that ignores the leader's hidden maximum.

**Q (Medium): How do you stop last-second sniping?**

Answer: Proxy bidding reduces its value: bidders enter their true maximum, and the system responds instantly. A soft close removes it: a bid in the final 2 minutes pushes `end_at` to 2 minutes after that bid, inside the same conditional update, capped at some number of extensions. The new end time is broadcast to watchers and the close job reschedules itself. Whether to use it is a product choice; the system supports both.

The trap: Assuming hard close is fair when the outcome depends on network latency and bots.

**Q (Medium): The hottest auction gets 1,000 bids a second. What happens to your optimistic concurrency?**

Answer: Most attempts conflict and retry, wasting work and adding latency. Switch that auction to pessimistic row locking with a tiny transaction, so bids queue once instead of retrying. Or route its bids to a single writer (a partition or an in-memory actor that owns the auction's state), which applies bids in order without contention and persists each before acknowledging, with lease-based failover. Rate limits and edge rejection of bids already below the cached price cut the load.

The trap: Letting unbounded optimistic retries spin on a hot row.

**Q (Medium): How is an outbid bidder notified?**

Answer: The bid transaction writes an event naming the outbid user through the outbox. The notification service looks up their live connections in the connection registry and sends a personal `outbid` message, and also sends a mobile push, since they may not be watching. It's separate from the public state broadcast, and it's idempotent by event ID.

The trap: Broadcasting outbid alerts to every watcher, or only notifying users who happen to be on the page.

**Q (Medium): Twenty thousand auctions end at exactly 20:00:00. How do you close them all?**

Answer: Close jobs are indexed by `run_at`; at 20:00:00 they all become due. A fleet of workers claims them in batches with `FOR UPDATE SKIP LOCKED` and leases, scaled ahead of time because end times are known days in advance. Closing a few seconds late is harmless, because bids were already refused at `end_at`. Downstream work (orders, notifications) goes through queues, so the burst is absorbed there.

The trap: A single scheduler loop closing auctions one by one, or scanning the whole auctions table for ended ones.

**Q (Medium): The winner doesn't pay. What happens?**

Answer: The close creates an order with a payment deadline. If it passes, the order is cancelled, the buyer gets a strike, and the seller can send a second-chance offer to the next-highest bidder at that bidder's maximum, found from the bids table. If the reserve wasn't met, there's no winner, and the seller can relist or offer to the top bidder.

The trap: Treating the auction as complete at close with no path for non-payment.

**Q (Low): How do you handle a bid retraction?**

Answer: Rarely and explicitly: within policy limits, a retraction is recorded as an event, and the auction state is recomputed from the remaining bids (re-running the proxy logic in bid order) under the same row lock or version check. The original bid stays in the history, marked retracted, for audit and abuse checks.

The trap: Deleting the bid row and leaving the auction's price and leader inconsistent with its bids.

## Mid vs Senior vs Staff

- **Mid-level:** stores auctions and bids, updates the highest bid, uses WebSockets for live prices, a scheduled job to close auctions.
- **Senior:** uses conditional updates or row locks to prevent lost updates, including proxy bidding; makes the database clock the authority and corrects client countdowns; designs gateway subscriptions with coalesced, versioned state; makes the close idempotent and independent of bid acceptance; handles soft close and closing bursts.
- **Staff:** escalates hot auctions to a single writer with fenced failover; frames sniping and fairness as product choices with system support; plans integrity (shill bidding, retractions, non-payment) and capacity for known end-time peaks.

## Self-Assessment

- [ ] Show how read-then-write loses a higher bid, and fix it with a conditional update.
- [ ] Implement proxy bidding under optimistic concurrency.
- [ ] Explain why the server's clock decides and how clients display a correct countdown.
- [ ] Design soft close with extensions that are atomic with bids.
- [ ] Design live updates with gateway subscriptions and coalesced state.
- [ ] Design idempotent, scheduled closes that handle bursts and extensions.

## Links

- **Reuses:** [5.17 Task scheduler](../phase-05-building-blocks/17-task-scheduler.md), [6.6 Locking and concurrency control](../phase-06-databases/06-locking-and-concurrency-control.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md), [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md)
- **Next:** [11.28 Stock exchange](28-stock-exchange.md)
