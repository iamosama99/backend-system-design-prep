# 11.13 Uber

## Quick Reference

| | |
|---|---|
| Core problem | Track millions of moving drivers in real time, match each ride request to a good nearby driver within seconds, and run every trip through a reliable lifecycle that ends in a payment |
| Location ingest | Drivers send a position every ~4 s (hundreds of thousands of updates per second) into an **in-memory index of fixed grid cells** (H3 hexagons or geohash) sharded by city. Raw history goes to Kafka and cold storage, never the primary database |
| Moving-object index | Fixed cells: an update moves a driver ID between two cell sets in O(1). No tree to rebalance; stale drivers expire after ~30 s without updates |
| Matching | Find available drivers in nearby cells, rank by road ETA, then **reserve atomically** in the city shard that owns the driver: compare-and-set from `available` to `offered` with an offer ID and expiry. Only one rider can win a driver |
| Trip lifecycle | An explicit state machine (requested → matching → accepted → arriving → in progress → completed → paid, plus cancellations) in a durable store, changed only by conditional updates and published as events |
| Biggest traps | Writing every location update to the primary database; constantly rebuilding a quadtree for moving drivers; offering the same driver to two riders at once |

## What's Being Tested

Uber combines three classic sub-problems, and the interviewer will usually push on each:

- **A high-rate stream of ephemeral writes.** Driver locations arrive constantly and are worthless seconds later. The question is whether you recognize that they don't belong in a transactional database (10.2) and design an in-memory, sharded, expiring store instead.
- **Spatial indexing for moving objects.** Unlike Yelp's static businesses (11.12), drivers move every few seconds. Index structures that are great for static points (quadtrees, R-trees) become expensive when every point moves. Fixed cells with O(1) moves are the expected answer (6.9).
- **Contention on a scarce resource.** A good driver near a busy venue is wanted by several riders at once. Offering them to two riders is the ride-hailing version of double booking (10.5), and the answer should be an atomic reservation, with a clear story for timeouts and declines.

On top of that, the trip itself is a long-running, multi-party workflow (rider, driver, payments) that must survive app crashes and network drops, which is a state-machine design question.

## Try It First

Attempt this in 45 minutes before reading on: design the core of a ride-hailing service like Uber. Riders see nearby cars, request a ride and get matched to a driver within seconds; drivers' locations update continuously; riders watch their driver approach on a map; trips end with a fare and payment. Assume millions of drivers online at peak worldwide.

## Requirements

### Functional

- Drivers go online and offline and report their location continuously while online.
- Riders see available cars near them on a map.
- A rider requests a ride (pickup, destination, product type); the system matches an available driver, who can accept or decline.
- Both sides see the trip's progress: the driver's location while approaching and during the trip, and status changes.
- Trips can be cancelled by either side, with rules depending on the stage.
- At the end, the fare is computed and the rider is charged.

### Non-functional

- 2 million drivers online at peak worldwide; 30 million trips a day.
- Location updates every 4 seconds per online driver.
- Matching: a driver offered within a few seconds of the request; p99 under 10 seconds end to end in normal supply.
- A driver is never assigned to two trips at once; a rider never gets two drivers for one request.
- Trips and payments are durable and correct; locations can be lossy (a missed update is replaced 4 seconds later).
- Highly available per city: one city's problem must not affect others.

### Out of scope

- Routing and ETA computation internals (a routing service is assumed; 11.22 covers it).
- Payments internals (11.24), driver onboarding, ratings and fraud.
- Shared rides (pooling), scheduled rides and deliveries (11.14 covers food delivery).

## Estimation

**Location updates.** 2M online drivers ÷ one update per 4 seconds = **500,000 updates per second** at peak. Each update is about 100 bytes (driver ID, latitude, longitude, heading, speed, accuracy, timestamp): about 50 MB/s of incoming data.

**What a database would face.** 500,000 transactional writes per second would mean 500,000 write-ahead-log entries, B-tree index updates and replicated writes per second, for values that are overwritten 4 seconds later. Even sharded, that's a large fleet of databases doing work whose result nobody reads.

**Location history.** 500,000 × 100 bytes × 86,400 s ≈ **4.3 TB/day**. Worth keeping for trip receipts, disputes, safety investigations, ETA models and analytics, but in cheap append-only storage (Kafka into a data lake), not the operational database.

**Nearby-cars reads.** Riders with the app open see cars near them, refreshed every few seconds: with about 2 million riders browsing at peak, refreshing every 5 seconds, that's about 400,000 reads per second, each a small spatial query.

**Ride requests.** 30M trips/day ≈ 350/s on average, perhaps 1,500/s at peak (Friday night, end of a concert). Each request evaluates tens of candidate drivers, calls the routing service for ETAs, and may go through several offers before one is accepted.

**ETA fan-out.** 1,500 requests/s × about 30 candidates each is about 45,000 road-ETA computations a second at peak, more with re-ranking after declines. That's the number that sizes the routing service, and it's why dispatch pre-filters by straight-line distance to a few dozen candidates, asks for their ETAs in one batched call, and caches ETAs per pair of cells for a minute or so.

**Trips.** 30M trips a day × about 2 KB of trip record and events ≈ 60 GB/day. Trivial in size, but every one of those records is money, so durability and correctness matter more than volume.

**Per-city sizing.** The workload is naturally partitioned: a big city might have 50,000 drivers online (12,500 updates/s) and a few hundred requests per second at peak. One in-memory shard per city (or per region of a large city) handles that easily.

## Storage Schema

**Driver live state** (in memory in the city's location shard, which is the **single owner** of every driver's position and status in that city; replicated to a standby by a change log):

| Key | Value |
|---|---|
| `driver:{id}` | `{ lat, lng, heading, cell, status, trip_id, offer_id, offer_expires_at, version, updated_at }` |
| `cell:{h3_index}` | set of driver IDs currently in that cell |

`status` is one of `offline`, `available`, `offered`, `on_trip`. Entries expire if not refreshed (no update for about 30 seconds means the driver is treated as offline).

**Trips** (durable, relational, sharded by `trip_id` or by city):

| Column | Notes |
|---|---|
| `trip_id` | |
| `rider_id`, `driver_id` | `driver_id` null until accepted |
| `city_id`, `product` | |
| `state` | see the state machine below |
| `pickup`, `dropoff` | coordinates and addresses |
| `requested_at`, `accepted_at`, `arrived_at`, `started_at`, `completed_at`, `cancelled_at` | |
| `cancel_reason`, `cancelled_by` | |
| `fare_estimate`, `fare_final`, `surge_multiplier`, `payment_id` | |
| `version` | for conditional updates |
| `idempotency_key` | unique per rider: a retried request returns the same trip |

**Trip events** (append-only, by `trip_id`): every state transition with timestamp and actor, used for auditing, support and rebuilding state.

**Offers** (in the same location shard, logged): `offer_id → { trip_id, driver_id, expires_at, outcome }`.

**Location history** (Kafka topic partitioned by driver, then the data lake): every raw update. A trip's route is extracted from it, or buffered by the trip service and written once at the end.

**Drivers and riders** (durable profiles): vehicle, products, ratings, payment methods.

## High-Level Design

```mermaid
graph LR
  DA[Driver app] <-->|WebSocket:<br/>location, offers| GW[Gateways]
  RA[Rider app] <-->|WebSocket + REST| GW
  GW -->|location updates| LOC[Location service<br/>sharded by city]
  LOC --> IDX[(In-memory driver index<br/>H3 cells, per city)]
  LOC --> K[[Kafka: locations]]
  K --> DL[(Data lake:<br/>history, routes, ML)]
  K --> SURGE[Supply/demand stream job<br/>surge per cell]
  GW -->|request ride| TRIP[Trip service]
  TRIP --> TDB[(Trips DB<br/>durable)]
  TRIP --> DSP[Dispatch service<br/>per city]
  DSP -->|query + reserve<br/>via the owning shard| LOC
  DSP --> ETA[Routing / ETA service]
  DSP -->|offer| GW
  TRIP -->|outbox events| EV[[Trip events]]
  EV --> PAY[Payments]
  EV --> NOTIF[Notifications]
  LOC -->|driver on trip:<br/>publish to trip channel| PS[Pub-sub]
  PS --> GW
```

**Location path:** driver app → gateway → the location service shard for the driver's city → update the in-memory index, append to Kafka, and if the driver is on a trip, publish the position to that trip's channel so the rider's app sees it move.

**Request path:** rider app → trip service creates the trip (`requested`) durably → dispatch for that city asks the city's location shard for candidates, ranks them by ETA, asks the shard to atomically reserve the best driver, and the shard sends the offer → the driver accepts → the trip service moves the trip to `accepted` and the rider is notified.

## API Design

```
// Driver app, over a persistent connection
→ { "t": "location", "lat": 37.7749, "lng": -122.4194, "heading": 92, "speed_mps": 8.1,
    "accuracy_m": 6, "ts": 1766400000123, "seq": 88172 }
← { "t": "offer", "offer_id": "of_7f3e", "trip_id": "tr_81723", "pickup": {...},
    "pickup_eta_s": 240, "expires_at": 1766400015000 }
POST /v1/offers/{offer_id}/accept          → 200 { "trip_id": ... } | 409 offer expired
POST /v1/offers/{offer_id}/decline
POST /v1/trips/{trip_id}/arrived | /start | /complete     (each idempotent)
POST /v1/drivers/me/status   { "status": "available" | "offline" }

// Rider app
GET  /v1/nearby?lat=..&lng=..&product=uberx       → approximate positions of nearby available cars
POST /v1/trips
  headers: Idempotency-Key: <uuid>
  body: { "pickup": {...}, "dropoff": {...}, "product": "uberx", "fare_quote_id": "q_91" }
  202: { "trip_id": "tr_81723", "state": "matching" }
GET  /v1/trips/{trip_id}
POST /v1/trips/{trip_id}/cancel
← (push) { "t": "trip_update", "state": "accepted", "driver": {...}, "eta_s": 240 }
← (push) { "t": "driver_location", "lat": ..., "lng": ..., "heading": ..., "ts": ... }
```

- Location updates carry a **sequence number** and a device timestamp, so the server can drop out-of-order updates (a delayed packet must not move the driver backwards).
- `POST /trips` returns **202** with a trip ID and state `matching`; the result arrives by push. Matching takes seconds and may involve several offers, so the request shouldn't wait for it (10.8).
- `/nearby` returns **approximate** positions for available cars: enough to show supply, with positions slightly rounded for driver privacy.

## Detailed Design

### Ingesting driver locations

Every online driver's app sends its position every 4 seconds over a persistent connection to a gateway (10.6), which forwards it to the location service shard for the driver's current city.

**Why not the primary database.** The tempting design is `UPDATE drivers SET lat = ?, lng = ? WHERE id = ?` on every update. At 500,000 updates per second:

- Each update is a durable, logged, replicated transaction, with an index update on the location column. That's the most expensive kind of write, spent on data that's stale in 4 seconds.
- Replicas fall behind under the write volume, so reads of "nearby drivers" from replicas are wrong anyway.
- The same database usually holds trips and payments, which do need durability, and now they compete with the location firehose.
- Nothing needs those values to survive a crash: if the location store is lost, every driver reports again within 4 seconds.

**What to do instead (10.2):** keep current state in memory and history in a log.

- **Current position** lives in an in-memory store, sharded by city, replicated for availability. Loss is recoverable in seconds.
- **History** is appended to Kafka (partitioned by driver ID), which is cheap sequential writes, and flows to a data lake for receipts, routes, safety reviews, ETA models and analytics.
- **Trip routes** for receipts are assembled from the history, or buffered per trip in the trip service and written once at the end, which is one write per trip instead of hundreds.

**Validating updates:** drop updates older than the last one seen (by sequence number), discard physically impossible jumps (GPS glitches), and snap positions to the road network in a separate stream job if precise routes are needed. Accuracy and speed fields help decide which updates to trust.

### An in-memory geo index for moving drivers

The index must support two operations at high rates: **move a driver** (500,000 per second) and **find available drivers near a point** (hundreds of thousands per second).

**Fixed grid cells.** Divide the world into fixed cells (Uber built and open-sourced H3, a hexagonal grid; geohash or S2 work too). Pick a resolution where a cell is a few hundred meters across. The index is two maps:

- `cell → set of driver IDs`
- `driver → { position, cell, status, ... }`

```typescript
const RES = 9;                     // H3 resolution 9: cells ~0.1 km², edges ~170 m
const STALE_MS = 30_000;

export function onLocation(u: LocationUpdate): void {
  const d = drivers.get(u.driverId);
  if (!d || u.seq <= d.lastSeq) return;            // unknown driver, or out-of-order update
  if (implausibleJump(d, u)) return;                // GPS glitch

  const cell = h3.latLngToCell(u.lat, u.lng, RES);
  if (cell !== d.cell) {
    cells.get(d.cell)?.delete(d.id);                // O(1): leave the old cell
    getOrCreate(cells, cell).add(d.id);             // O(1): join the new cell
    d.cell = cell;
  }
  Object.assign(d, { lat: u.lat, lng: u.lng, heading: u.heading, lastSeq: u.seq, updatedAt: Date.now() });

  locationLog.append(u);                            // Kafka: history, async, batched
  if (d.status === "on_trip") tripChannel.publish(d.tripId, u);  // rider's map; not before acceptance
}

export function availableNear(lat: number, lng: number, rings: number): Driver[] {
  const origin = h3.latLngToCell(lat, lng, RES);
  const now = Date.now();
  const out: Driver[] = [];
  for (const cell of h3.gridDisk(origin, rings)) {  // the origin cell plus k rings of neighbors
    for (const id of cells.get(cell) ?? []) {
      const d = drivers.get(id)!;
      if (d.status === "available" && now - d.updatedAt < STALE_MS) out.push(d);
    }
  }
  return out;
}
```

Properties:

- **Updates are O(1).** Most updates don't even change cell (a driver moving 30 meters in 4 seconds usually stays in a 170-meter cell); those that do are two set operations.
- **Nearby queries** look at the origin cell plus k rings of neighbors (`gridDisk`), the moving-object version of Yelp's "your cell plus neighbors" (11.12). Hexagons have the useful property that all six neighbors are the same distance from the center, which makes rings closer to circles than square cells.
- **Expiry handles disappearances:** a driver whose app crashed or lost signal stops updating and is skipped after 30 seconds, then removed by a sweeper.
- **Sharding by city** (or by region within a huge city) keeps each shard small and isolated, and makes a city's index fit easily in one machine's memory with replicas. A request near a city boundary may query two shards.

**Why not a quadtree for drivers?** A quadtree splits cells when they hold too many points and merges them when they hold too few, which is ideal for static points with uneven density (11.12). With drivers moving every 4 seconds, points constantly cross node boundaries; nodes need splitting and merging all the time; updates must lock or copy parts of the tree while queries traverse it. Rebuilding the whole tree periodically (every few seconds) is the other option, and it means the index is always stale and burns CPU rebuilding a structure that's out of date as soon as it's built. Fixed cells trade some density-awareness (a downtown cell holds more drivers than a suburban one) for O(1) updates with no structure to maintain. Choosing the ring size by density handles the rest.

**Redis GEO** (a sorted set keyed by geohash scores, with radius queries) is a common off-the-shelf alternative, and fine at moderate scale. A custom in-memory service gives more control over status filtering, expiry and per-city sharding. Whichever you pick, **one store owns driver status**: if positions and status live in Redis, the reservation is a Lua script on the driver's key and the index reads status from Redis too. Keeping the index in one place and the status in another means the index filters on a status the reservation never updated.

### Matching riders to drivers

When a ride is requested:

1. **The trip service** creates the trip in state `requested` (durably, with the rider's idempotency key), moves it to `matching`, and hands it to the dispatch service for that city.
2. **Candidate search:** dispatch queries the index for available drivers of the right product within a few rings, widening if there aren't enough.
3. **Ranking by ETA:** straight-line distance is misleading (the closest driver may be across a river, or on a highway going the wrong way). Dispatch asks the routing service for road ETAs from the top candidates to the pickup, and ranks by ETA, adjusted by factors like driver heading and acceptance rate.
4. **Reserve and offer:** dispatch atomically reserves the best driver and sends them an offer that expires in about 15 seconds.
5. **Accept:** the driver accepts; the trip moves to `accepted` with that driver; the rider is notified.
6. **Decline or timeout:** the reservation is released, and dispatch tries the next candidate, excluding drivers who already declined this trip.
7. **No driver:** after a time limit or number of attempts, the trip moves to `no_drivers` and the rider is told.

**Batched matching.** Greedy matching (each request takes its best driver immediately) is simple but globally suboptimal: two simultaneous requests can each grab the driver that would have been better for the other. Many dispatch systems collect requests and available drivers over a short window (a second or two) and solve the assignment as a batch, minimizing total ETA across all pairs. The window adds a little latency in exchange for better matches across the city. Either way, the reservation step below is the same.

### Never offering one driver to two riders

This is the core correctness requirement. Two riders request rides near a stadium at the same moment. Two dispatch workers each search the index, and each sees Driver 42 as available and best. If each then sends an offer, Driver 42 receives two offers, or accepts one while the other rider's app shows them as "on the way". Check-then-act across two workers is a race (10.5).

**The fix: an atomic reservation on the driver's state**, a compare-and-set from `available` to `offered`, made by the one component that owns that state. Here that's the city's location shard: it applies location updates, reservations and releases for its drivers on one event loop, so a check and the change that follows it can't interleave with another dispatcher's (10.5). Large cities split into several regions, and a driver near a boundary still has exactly one owning shard at a time.

```typescript
// Runs inside the city shard that owns the driver (the same process as onLocation).
export function reserveDriver(driverId: string, tripId: string, now = Date.now()): Offer | null {
  const d = drivers.get(driverId);
  if (!d || now - d.updatedAt >= STALE_MS) return null;                   // gone or stale
  const offerExpired = d.status === "offered" && d.offerExpiresAt! < now; // a dead dispatcher's offer
  if (d.status !== "available" && !offerExpired) return null;             // someone else got this driver first

  const offer = { offerId: newId("of"), driverId, tripId, expiresAt: now + 15_000 };
  Object.assign(d, { status: "offered", offerId: offer.offerId, tripId, offerExpiresAt: offer.expiresAt });
  replicationLog.append({ t: "reserved", ...offer });                     // the standby applies the same change
  gateways.send(driverId, { t: "offer", ...offer });                      // only after the state changed
  return offer;
}

export function acceptOffer(driverId: string, offerId: string, now = Date.now()): boolean {
  const d = drivers.get(driverId);
  if (!d || d.status !== "offered" || d.offerId !== offerId || d.offerExpiresAt! < now) return false; // 409
  d.status = "on_trip";                       // provisional: undone if the trip is no longer `matching`
  replicationLog.append({ t: "accepted", driverId, offerId });
  return true;
}
```

What makes this complete:

- **Only one reservation succeeds.** A second dispatcher's call finds `offered` and returns null, and it moves on to its next candidate. Candidate lists can be slightly stale, but the reservation is checked against the authoritative state in its owner.
- **Offers expire.** If the driver doesn't respond within 15 seconds, a timer in the shard returns the driver to `available`, and even without the timer the next reservation treats an expired offer as free. A driver can't be stuck in `offered` because a dispatcher crashed.
- **Acceptance is conditional on the offer ID.** When the driver taps Accept, the shard checks that the driver is still `offered` with *this* `offer_id` and before expiry. An acceptance arriving after the offer expired and the driver was re-offered elsewhere is rejected with 409. The offer ID acts as a fencing token (7.5): a stale acceptance can't take effect.
- **The trip side is conditional too.** The trip service then moves the trip from `matching` to `accepted` only if it's still `matching`. If the rider cancelled a second earlier, that update matches nothing and the trip service tells the shard to release the driver back to `available`. The two writes are in different systems, so the order is fixed (driver first, then trip) and the release is the compensation; a periodic check of `on_trip` drivers against active trips catches any release that was lost.
- **Failover.** The standby has applied the same change log, so it takes over with the same statuses and offers. If it lags, the worst case is an offer the driver never answers, which expires; drivers who are `on_trip` are re-derived from the trips store, the durable truth.

A distributed lock per driver would also work, but it needs leases and fencing to be safe, and it adds a round trip. A single atomic compare-and-set on the state the lock would protect is simpler and stronger (7.5).

### The trip state machine

A trip spans minutes to hours, involves two apps on unreliable mobile networks, and ends in a payment. It's modelled as an explicit state machine in a durable store:

```mermaid
stateDiagram-v2
  [*] --> requested
  requested --> matching
  matching --> accepted: driver accepts offer
  matching --> no_drivers: timeout / attempts exhausted
  matching --> cancelled: rider cancels
  accepted --> arriving
  accepted --> cancelled: rider cancels
  accepted --> matching: driver cancels, re-dispatch
  arriving --> arrived: driver at pickup
  arriving --> cancelled: rider cancels (fee rules)
  arriving --> matching: driver cancels, re-dispatch
  arrived --> in_progress: trip started
  arrived --> cancelled: no-show after wait time
  in_progress --> completed: driver ends trip
  completed --> paid: payment captured
  completed --> payment_failed
  payment_failed --> paid: retry or new method
  no_drivers --> [*]
  cancelled --> [*]
  paid --> [*]
```

Rules that make it robust:

- **Every transition is a conditional update** on the expected current state (and version): `UPDATE trips SET state = 'in_progress', started_at = now() WHERE trip_id = $1 AND state = 'arrived'`. If zero rows change, the transition is invalid or already happened, and the call returns the current state instead of failing. That makes every transition **idempotent**: a driver app that retries "start trip" after a timeout gets the same result.
- **Every transition appends an event** (trip events table) and publishes it through an outbox (8.9) to payments, notifications, receipts and analytics. Downstream systems react to events, not to direct calls inside the transition.
- **Timeouts are first-class:** no driver found within the limit, rider no-show after a wait, driver not arriving. Scheduled timers (5.17) fire transitions, and those are conditional too, so a timer that fires after the trip already moved on does nothing.
- **Cancellation rules depend on state and on who cancels:** a rider cancels free while matching, pays a fee after the driver has been travelling for a while, and can't cancel once in progress (the trip is ended instead). A driver who cancels before pickup sends the trip back to `matching`, excluding that driver, rather than cancelling the rider's trip.
- **Driver status follows the trip:** `accepted` sets the driver to `on_trip`; `completed` or `cancelled` returns them to `available`. These are done by the trip service in response to its own transitions, with the driver's live state treated as a cache of the trip's truth. If the location store loses state, it's rebuilt from active trips.
- **Payment is a separate stage** after `completed`: the fare is computed from the route and time, and the payment service charges with an idempotency key derived from the trip ID (11.24). A failed payment doesn't undo the trip; it moves to `payment_failed` and is retried.

### Live updates to riders

While the driver approaches and during the trip, the rider's map shows the car moving. The location service, which already receives every update, checks whether the driver is on a trip (after acceptance, never during an offer) and publishes the update to a channel for that trip. The rider's gateway subscribes to the channel for the trip its rider is watching and pushes updates down the rider's connection (10.6). It's a channel with exactly two subscribers (the rider's devices), so fan-out is trivial. The client interpolates between 4-second updates so the car moves smoothly instead of jumping.

ETA updates (minutes to pickup) are recomputed periodically from the driver's position and pushed the same way.

### Surge pricing (if asked)

Prices rise when demand exceeds supply in an area. A stream job (8.10) consumes location updates and ride requests and computes, per cell group per minute, the ratio of open requests to available drivers. Smoothing over time and space keeps prices from flickering. The multiplier is attached to fare quotes; the rider accepts a quote (`fare_quote_id`) before requesting, so the price is fixed at request time.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Location shard for a city fails | No matching in that city for seconds | Replicas take over; drivers' next updates (within 4 s) repopulate state; trips are unaffected in the durable store |
| Gateway failure | Drivers' connections drop | Apps reconnect with jitter to other gateways; location resumes within seconds |
| Concert ends: 5,000 requests in minutes in one area | Hot cells, contention on drivers | Atomic reservations; batched matching; surge pricing; queueing requests with honest wait times |
| Routing/ETA service slow | Ranking delayed | Fall back to straight-line distance with a road factor; cache ETAs per cell pair |
| Driver accepts but the network drops | Driver thinks accepted, server unsure | Accept is idempotent by offer ID; the app retries; the server's state is authoritative and pushed back |
| Driver app dies mid-trip | No location updates | Trip stays `in_progress`; the driver's state expires from the live index but not from the trip; when the app reconnects, it resumes from the trip state |
| Trips DB failover | Transitions pause briefly | Retries with idempotent transitions; the live index keeps working |
| Kafka lag | Location history and surge lag | Doesn't affect matching or live tracking |

The design isolates failure by **city** (each city's location and dispatch shards are independent) and by **durability class** (ephemeral locations in memory, trips and payments in durable stores).

## Distinctive Component

**The in-memory, cell-based index of moving drivers combined with atomic reservation.** Locations flow into per-city memory at hundreds of thousands of updates a second, where each update is an O(1) move between fixed cells, and nothing is written to a transactional database. Matching reads candidates from that index, ranks them by road ETA, and claims one with a compare-and-set from `available` to `offered`, with an expiring, fenced offer ID. That combination is what lets the system be both fast and correct: positions are fresh to within seconds, and no driver is ever promised to two riders.

## With More Time

- **Shared rides:** matching a new request into an existing trip's route, with detour limits.
- **Scheduled rides:** reserving supply ahead of time.
- **ETA and routing** with live traffic (11.22).
- **Fraud and safety:** GPS spoofing detection, route deviation alerts, emergency features.
- **Multi-region resilience:** active-active per region with trips homed to the city's region (9.7).
- **Driver incentives and positioning:** nudging drivers toward predicted demand.
- **Analytics:** trip funnels, matching quality, supply and demand forecasts.

## Trade-offs

- **In-memory location state vs a database:** handles hundreds of thousands of updates per second cheaply. The cost is that a lost shard loses current positions for a few seconds, which is acceptable because they're refreshed constantly.
- **Fixed cells vs quadtree for drivers:** O(1) updates and no rebalancing. The cost is uneven driver counts per cell, handled by choosing the ring size per query.
- **Compare-and-set reservation vs distributed locks:** one atomic operation on the state that matters, with no lease and fencing protocol to get right.
- **Batched vs greedy matching:** better overall ETAs. The cost is a second or two of added latency and a more complex matcher.
- **Sharding by city:** isolation and small shards. The cost is handling trips and searches near city boundaries.
- **Asynchronous matching (202 + push) vs synchronous:** a request doesn't hold a connection while several offers are tried. The cost is a push channel to deliver the result.

## Gotchas

- **Writing every location update to the primary database.** 500,000 logged, indexed, replicated writes per second for values stale in 4 seconds. Keep current positions in memory, sharded by city, and append history to a log.
- **Constantly rebuilding a quadtree for moving drivers.** Trees built for static points need splitting, merging and locking as points move, or are always stale if rebuilt periodically. Use fixed cells with O(1) moves.
- **Offering the same driver to two riders at once.** Two dispatchers reading "available" both send offers. Reserve with an atomic compare-and-set to `offered`, expire offers, and accept only with the current offer ID.
- **Matching by straight-line distance only,** sending a driver who's across a river.
- **Offers that never expire,** leaving drivers stuck in `offered` after a dispatcher crash.
- **Keeping driver status in two stores** (an index in one place, reservations in another), so the index offers drivers the reservation already took.
- **Trip transitions that aren't conditional,** so retries or late timers corrupt state.
- **Holding the rider's HTTP request open** while matching runs.
- **Trusting out-of-order location updates,** moving drivers backwards.

## Interview Questions

**Q (High): Drivers send their location every 4 seconds. Where do those updates go?**

Answer: Into an in-memory store, not the primary database. At 2 million drivers that's about 500,000 updates per second of data that's stale in 4 seconds; durable, indexed, replicated database writes would be enormous waste and would compete with trips and payments. Each update goes through a gateway to the location service shard for the driver's city, which owns that driver's live state and updates an in-memory cell index (replicated, rebuilt within seconds from the next updates if lost) and appends the raw update to Kafka for history, receipts, analytics and ETA models. If the driver is on a trip, the update is also published to the trip's channel for the rider's map.

The trap: "`UPDATE drivers SET lat, lng` with a spatial index on the column": writing every location update to the primary database, half a million durable writes a second for values stale in 4 seconds.

**Q (High): How do you index drivers so you can find the nearest available ones quickly?**

Answer: With fixed grid cells, such as H3 hexagons at a resolution of about 170 meters per edge. The index maps each cell to the set of driver IDs in it, and each driver to their position, cell and status. An update that stays in the same cell just overwrites the position; one that crosses a boundary moves the ID between two sets, which is O(1). A nearby query looks at the rider's cell plus k rings of neighbors, filters for available, non-stale drivers of the right product, and widens if there aren't enough. Each city's index is a small in-memory shard.

The trap: Constantly rebuilding a quadtree for moving drivers, or using a structure that needs rebalancing on every move.

**Q (High): Two riders request at the same moment and both want the same nearby driver. What stops a double offer?**

Answer: The offer is gated by an atomic compare-and-set on the driver's state from `available` to `offered`, storing an offer ID and expiry, made by the one component that owns driver status: the city's location shard on its single event loop (or a Lua script, if driver state lives in Redis). Only one dispatcher's reservation succeeds; the other sees `offered` and moves to its next candidate. Offers expire after about 15 seconds and the driver returns to `available`. Acceptance is checked against the current offer ID, so a late acceptance of an expired offer is rejected. Because one shard owns each driver's status, there's no second copy for two dispatchers to read and act on.

The trap: "Dispatch reads the driver's status, and if it's available, sends the offer": both dispatchers read `available` and the same driver is offered to two riders at once.

**Q (High): Walk through the trip lifecycle and how you keep it consistent with flaky mobile networks.**

Answer: The trip is a state machine in a durable store: requested, matching, accepted, arriving, arrived, in progress, completed, paid, plus no-drivers and cancelled. Every transition is a conditional update on the expected state, so retries are idempotent (a repeated "start trip" returns the current state) and late timers do nothing. Every transition appends an event and publishes it through an outbox to payments and notifications. Timeouts like no-shows are scheduled timers that also transition conditionally. The driver's live status follows the trip, and both apps resync their view from the server's trip state after reconnecting.

The trap: Driving the trip from client messages without server-side state checks, so a retried or delayed message moves a trip into the wrong state.

**Q (High): Why rank candidates by ETA rather than distance?**

Answer: Straight-line distance ignores the road network: the closest driver might be across a river with no bridge nearby, on a highway heading the other way, or stuck in traffic. ETA from a routing service with live traffic reflects how long the rider actually waits. Dispatch finds candidates by distance (cells and rings), then asks the routing service for ETAs for the top few dozen, and ranks by ETA plus factors like heading. If routing is slow, it falls back to distance with a road factor.

The trap: Assigning the nearest driver by straight-line distance.

**Q (Medium): A driver neither accepts nor declines an offer. What happens?**

Answer: The offer has an expiry, about 15 seconds. When it passes, a timer (or the next reservation attempt that sees the expired offer) moves the driver back to `available` if they're still `offered` with that offer ID, and dispatch offers the trip to the next candidate, excluding this driver for this trip. Repeated non-responses can mark the driver as unavailable for a while. If the driver taps Accept after expiry, the server rejects it because the offer ID no longer matches.

The trap: Offers with no expiry, leaving drivers stuck in `offered` when a dispatcher crashes or a driver ignores the request.

**Q (Medium): How does the rider see their driver moving on the map?**

Answer: The location service already receives every update. Once the driver has accepted and is on the trip, it publishes each update to a channel for that trip. The rider's gateway subscribes to that channel and pushes updates over the rider's WebSocket. The client interpolates between updates every 4 seconds so the car moves smoothly. ETA to pickup is recomputed periodically and pushed the same way.

The trap: Having the rider's app poll the database for the driver's location every second.

**Q (Medium): The driver's app crashes in the middle of a trip. What happens?**

Answer: The trip is in the durable trips store as `in_progress`, so nothing about the trip is lost. The driver's live entry stops updating and expires from the live index, but the trip doesn't depend on it. The rider sees the car stop moving, maybe with a "reconnecting" notice. When the driver's app restarts, it fetches its active trip from the server and resumes. The route has a gap, which fare computation fills from the road network between the last and next positions.

The trap: Keeping trip state only in the apps or the in-memory location store.

**Q (Medium): Why shard dispatch and location by city, and what about trips near city boundaries?**

Answer: Ride-hailing is local: riders match with drivers nearby, so a city's index and dispatch can be self-contained, small and isolated. An outage in one city doesn't touch others, and one owner per city (or region) can process requests in order. Boundaries are handled by letting a nearby-driver query read neighboring shards' cells near the edge, and by assigning each driver to exactly one shard at a time, based on their current position, so reservations still have one authoritative place.

The trap: One global location index, or shards by driver ID, which scatter every spatial query across all shards.

**Q (Medium): How would you compute surge pricing?**

Answer: A stream job consumes location updates and ride requests and computes, per area per minute, the ratio of open requests to available drivers, smoothed over time and neighboring areas to avoid flicker. The resulting multiplier is attached to fare quotes; the rider sees and accepts a quote before requesting, and the trip stores the multiplier, so the price is fixed at request time.

The trap: Computing surge from the transactional database on each request, or changing the price after the rider has accepted it.

**Q (Low): Where do you keep location history, and how is a receipt's route built?**

Answer: Every raw update is appended to Kafka, partitioned by driver, and lands in a data lake for history, analytics, safety reviews and model training. For receipts, the trip service either buffers the driver's points during the trip and writes the route once when the trip completes, or a job extracts the trip's points from the log by driver and time range, snaps them to roads and stores the route with the trip.

The trap: Writing every point into the trips database during the trip.

**Q (Low): What's the benefit of batched matching over matching each request as it arrives?**

Answer: Greedy matching can make globally bad choices: two simultaneous requests each grab the driver that would have been better for the other, so total wait time is higher. Collecting requests and available drivers for a second or two and solving the assignment together minimizes total ETA. The cost is a short delay and a more complex matcher. The atomic reservation step is still needed to commit each assignment.

The trap: Assuming batching removes the need for atomic reservations.

## Mid vs Senior vs Staff

- **Mid-level:** location updates into an in-memory store, a geospatial lookup for nearby drivers, a matching step that offers a driver, and trip states. Recognizes the double-offer problem when asked.
- **Senior:** sizes the location stream and rejects the database for it; uses fixed cells with O(1) moves and explains why trees don't suit moving points; designs atomic reservations with expiring offers and fenced acceptance; ranks by ETA; models the trip as a conditional state machine with events and timeouts; shards by city.
- **Staff:** reasons about failure isolation (per city, per durability class), the trade-off between greedy and batched matching, marketplace effects (surge, driver positioning), how trip events drive payments and receipts reliably, and how the system behaves under extreme local demand like a stadium emptying.

## Self-Assessment

- [ ] Estimate the location update rate and explain why it doesn't belong in the primary database.
- [ ] Design a cell-based in-memory index for moving drivers with O(1) updates.
- [ ] Explain why quadtrees suit static points but not moving ones.
- [ ] Implement an atomic driver reservation with offer expiry and fenced acceptance.
- [ ] Draw the trip state machine and make every transition idempotent.
- [ ] Explain how the rider sees the driver move in real time.

## Links

- **Reuses:** [6.9 Geospatial indexing](../phase-06-databases/09-geospatial-indexing.md), [7.5 Distributed locks](../phase-07-distributed-systems/05-distributed-locks.md), [10.2 Scaling writes](../phase-10-scaling-patterns/02-scaling-writes.md), [10.5 Handling contention](../phase-10-scaling-patterns/05-handling-contention.md), [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md)
- **Next:** [11.14 Food delivery](14-food-delivery.md)
