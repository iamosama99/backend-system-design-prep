# 11.22 Google Maps

## Quick Reference

| | |
|---|---|
| Core problem | Show a zoomable map of the world instantly, and compute fast, traffic-aware routes and ETAs on a road graph of hundreds of millions of intersections, for tens of thousands of route requests a second |
| Map display | The world is cut into a **tile pyramid** (zoom z has 4^z tiles, addressed `z/x/y`). Tiles are **pre-rendered** in batch, stored in a blob store under versioned URLs and served from a **CDN** with long TTLs. Vector tiles let the client draw labels and styles and overzoom deep levels |
| Routing | Road network as a weighted directed graph held **in memory** on routing servers. Plain Dijkstra explores millions of nodes per long route; **contraction hierarchies** (or multi-level partitions) precompute shortcuts so a query touches about a thousand nodes and takes milliseconds |
| Traffic | Phones in navigation send GPS points → stream processing snaps them to road segments and computes per-segment speeds over a sliding window → blended with historical speeds by **freshness and sample count** → pushed into routing weights every minute |
| ETA | Time-dependent: segments reached in 5 minutes use live speeds; segments reached in 90 minutes use the historical profile for that future time |
| Biggest traps | Plain Dijkstra over the whole world per request; rendering tiles on demand; ignoring how fresh traffic data is |

## What's Being Tested

Maps combines three different systems, each with its own trick, and the interviewer checks you know all three:

- **Static content at massive scale** (5.7): map tiles are the same for everyone, so the answer is to precompute them and let a CDN serve them. The interviewer wants the tile pyramid, versioned URLs and an estimate of how many tiles exist.
- **Graph algorithms with preprocessing:** whether you know why Dijkstra alone is too slow on a continental graph and can describe, at a high level, how contraction hierarchies or partition-based routing trade preprocessing for fast queries.
- **Streaming data that changes the answer** (8.10): live traffic from millions of phones, aggregated by event time into speeds, with a clear model of how stale data is handled.
- **Geospatial basics** (6.9): converting coordinates to tiles and cells, snapping GPS points to roads.
- **Partitioning** (6.8): the graph and tiles split by geography, and what happens to routes that cross partitions.

## Try It First

Attempt this in 45 minutes before reading on: design a maps service for 200 million daily users. Users pan and zoom a map of the world, search for places, and request driving directions with an ETA that reflects current traffic. During navigation, the route updates if traffic changes. Up to 10 million people navigate at the same time.

## Requirements

### Functional

- Display a zoomable, pannable map of the world (roads, labels, buildings, terrain).
- Search for places and addresses; convert addresses to coordinates and back.
- Driving directions between two points, with alternatives and an ETA.
- Live traffic shown on the map and used in routes and ETAs.
- Turn-by-turn navigation with rerouting when the user deviates or traffic changes.

### Non-functional

- 200 million daily users; up to 10 million navigating simultaneously.
- Map tiles appear within about 100 ms of panning.
- Routes computed in under 200 ms at p99, including cross-country ones.
- Traffic reflected in routes within a couple of minutes of it forming.
- ETA accuracy within about 10% for most trips.
- Highly available: navigation is relied on while driving.

### Out of scope

- Collecting and editing map data (satellite imagery, street-level cameras, editors).
- Public transit, walking and cycling in depth (same graph ideas, different networks).
- Business reviews and listings (11.12 covers proximity search).

## Estimation

**Tile requests.**

- A map view on a phone shows about 15–30 tiles; panning and zooming in a typical session loads a few hundred.
- 200M users × about 200 tiles/day ≈ 40 billion tile requests/day ≈ **460,000/s** on average, peaking around **1–2 million/s**.
- That's a CDN workload. At a 95–99% hit rate, the origin sees 1–5% of 1–2 million/s: **10,000–100,000 requests/s** at peak. Even the low end is too much to render on demand, but it's easy for a blob store serving pre-rendered files.

**How many tiles exist.**

- Zoom z has 4^z tiles. Zoom 14 (neighborhood level): 4^14 ≈ 268 million. Zoom 18 (individual buildings): 4^18 ≈ 69 billion.
- Most of the planet is ocean or empty land; ocean tiles at a given zoom are identical and stored once.
- **Raster** tiles (pre-drawn images, about 20 KB each) to zoom 18 for populated land: roughly 20 billion tiles × 20 KB ≈ **400 TB per style and per label language**. Possible, but every style or language change multiplies it.
- **Vector** tiles (geometry and attributes, about 30 KB each) to zoom 14, with the client drawing them and **overzooming** to zoom 16–21: about 360 million tiles across all levels × 30 KB ≈ **10 TB** per data version. One set serves every style and language, because the client renders labels.

**Routing requests.**

- About 500 million route requests a day ≈ 6,000/s on average, **20,000/s** at peak.
- Navigation adds periodic re-checks for faster routes: 10M sessions re-checking every 2–5 minutes ≈ another **30,000–80,000/s**.

**Road graph.**

- After simplification (merging degree-2 nodes along a road into geometry), the world's drivable road network is roughly **500 million nodes and 1.2 billion directed edges**.
- Memory: about 16 bytes per node (coordinates, offsets) and 20 bytes per edge (target, travel time, flags): 8 GB + 24 GB ≈ 32 GB. Contraction hierarchy shortcuts roughly double the edges: **60–100 GB** for the world, or 10–30 GB per continent.
- That fits in a large server's memory, so routing servers hold whole continents in RAM.

**Dijkstra cost.** A cross-country route with plain Dijkstra settles a large share of the continent's nodes, tens of millions, taking seconds and hundreds of MB of per-query state. At 20,000 queries a second, that's a fleet of tens of thousands of cores. A contraction-hierarchy query settles about a thousand nodes in about a millisecond.

**Traffic pings.**

- 10M navigating phones, each sending a batch of GPS points every 5 seconds: **2 million batches/s** at peak. With one point a second, a batch holds 5 points at about 100 bytes each: 500 bytes.
- 2M × 500 bytes ≈ **1 GB/s**, about **3.6 TB an hour** into Kafka and the stream processor, reduced to speeds for about 100 million road segments.
- That sizes the ingest tier: at a comfortable 10 MB/s per partition (4.1), `gps.points` needs on the order of 100–200 partitions, and the map-matching job a matching number of workers. It's also why raw points go to the data lake compressed, and only per-segment speeds (100M small values a minute) reach routing.

## Storage Schema

**Map feature database** (the source of map data, edited and versioned):

| Table | Columns | Notes |
|---|---|---|
| `features` | `feature_id`, `type` (road, building, water, POI...), `geometry`, `attributes` (name, class, speed limit, one-way, lanes), `version` | spatial index by S2 cell (6.9) |
| `turn_restrictions` | `from_segment`, `via_node`, `to_segment`, `kind` | for routing |

**Tiles** (blob store, 5.14, behind the CDN): `tiles/{tileset}/{data_version}/{z}/{x}/{y}.mvt`. A tile index stores content hashes, so identical tiles (open ocean) share one object.

**Routing graph artifacts** (blob store): `graphs/{region}/{data_version}/{graph.bin, ch.bin, partitions.bin}`. Compiled offline and loaded into routing servers' memory.

**Traffic:**

| Store | Key | Value |
|---|---|---|
| Live speeds (in memory and a key-value store) | `segment_id` | `{ speed_kph, samples, updated_at }` |
| Historical profiles (columnar, from batch) | `(segment_id, hour_of_week)` (often 15-minute slots) | typical speed and its spread |
| Incidents | `incident_id` | `{ segment_ids, kind, reported_at, expires_at, source }` |

**Places** (for search): `places(place_id, name, category, location, s2_cell, address)` plus a text search index (5.15).

**Navigation sessions:** `sessions(session_id, user_id, route, current_position, eta, updated_at)` in a key-value store with a TTL.

## High-Level Design

```mermaid
graph LR
  C[Mobile and web clients] -->|tiles z/x/y| CDN[CDN]
  CDN -->|miss| TS[(Tile store<br/>versioned)]
  C -->|directions, search| GW[API gateway]
  GW --> RS[Routing servers<br/>graph + CH in memory]
  GW --> SRCH[Search and geocoding]
  GW --> NAV[Navigation service]
  NAV --> RS
  C -->|GPS batches| ING[Ingest]
  ING --> K[[Kafka: gps.points]]
  K --> MM[Stream: map matching<br/>+ segment speeds]
  MM --> LS[(Live speeds)]
  LS -->|every minute| CUS[Customization job<br/>per continent]
  CUS -->|versioned metric| RS
  LS --> TT[Traffic overlay tiles<br/>short TTL]
  TT --> CDN
  MAP[(Map feature DB)] --> TB[Batch: tile rendering]
  TB --> TS
  MAP --> GB[Batch: graph build<br/>+ CH preprocessing]
  GB --> GA[(Graph artifacts)] --> RS
  K --> LAKE[(Data lake)] --> HP[Batch: historical speed profiles]
  HP --> RS
```

- **Display:** clients compute which tiles cover the view and fetch them by URL from the CDN. Base tiles change only with map data releases. A separate traffic overlay changes every minute.
- **Routing:** routing servers hold the compiled graph for their region in memory. Every minute a customization job turns live speeds into a new metric (edge and cell weights) that replicas swap in; historical profiles are used when computing ETAs for segments reached later.
- **Traffic pipeline:** GPS points stream through Kafka into a processor that snaps them to road segments and computes current speeds.
- **Batch pipelines:** tile rendering and graph building run on each map data release; historical profiles are recomputed from the data lake regularly.

## API Design

```
GET https://tiles.example.com/v/{data_version}/{z}/{x}/{y}.mvt
  Cache-Control: public, max-age=31536000, immutable

GET https://tiles.example.com/traffic/{z}/{x}/{y}.mvt?t={minute}
  Cache-Control: public, max-age=60

GET /v1/directions?origin=52.52,13.40&destination=48.14,11.58&mode=drive&depart_at=now&alternatives=2
  200: { "routes": [ { "summary": "A9", "distance_m": 584000, "eta_s": 19800,
                       "polyline": "...", "legs": [...], "traffic": [ { "from_idx": 120, "to_idx": 180, "level": "slow" } ] } ] }

POST /v1/navigation/sessions { "route_id": "...", "destination": "..." }  -> { "session_id": "..." }
POST /v1/navigation/sessions/{id}/locations { "points": [ { "lat", "lng", "speed", "heading", "ts" }, ... ] }
  200: { "eta_s": 18420, "reroute": null }   // or a better route

GET /v1/places/search?q=coffee&near=52.52,13.40
GET /v1/geocode?address=Unter+den+Linden+77,+Berlin
GET /v1/reverse-geocode?lat=52.516&lng=13.381
```

- Base tile URLs contain the **data version**, so they can be cached forever: a new map release uses new URLs, and no purges are needed (5.7).
- The traffic overlay changes each minute; the `t` parameter (rounded to the minute) makes each minute's tile a distinct cache entry with a short TTL.
- Location uploads during navigation double as traffic data (anonymised separately) and as the trigger for ETA updates and reroutes.

## Detailed Design

### Map tiles

**The tile pyramid.** The map is projected flat (Web Mercator) and cut into a square grid at each zoom level: zoom 0 is one tile for the world, and each level splits each tile into four. A tile is addressed by `(z, x, y)`. The client knows its viewport, computes the tiles that cover it, and requests them by URL. Neighbouring tiles load in parallel, and the result is a seamless map.

```typescript
// Which tile contains a point at zoom z (Web Mercator, as used by most web maps).
export function lonLatToTile(lon: number, lat: number, z: number): { z: number; x: number; y: number } {
  const n = 2 ** z;
  const x = Math.floor(((lon + 180) / 360) * n);
  const latRad = (lat * Math.PI) / 180;
  const y = Math.floor(((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n);
  return { z, x, y };
}

// Tiles covering a viewport: all x,y between the corner tiles.
// (A view crossing the antimeridian has west > east and is split into two ranges first.)
export function tilesForView(west: number, south: number, east: number, north: number, z: number) {
  const a = lonLatToTile(west, north, z), b = lonLatToTile(east, south, z);
  const tiles = [];
  for (let x = a.x; x <= b.x; x++) for (let y = a.y; y <= b.y; y++) tiles.push({ z, x, y });
  return tiles;
}
```

**Why pre-render.** Rendering a tile means querying every feature in its bounding box from the map database, simplifying geometry for the zoom level, and (for raster tiles) drawing roads, areas and labels while avoiding label collisions. That's tens to hundreds of milliseconds of CPU per tile. At 1–2 million tile requests a second, rendering on demand would need hundreds of thousands of cores and hammer the feature database. A CDN miss storm, for example when a city's tiles are first requested after a release, would also send heavy rendering work to the origin in a burst.

But the tiles are the same for everyone until the map data changes. So the work belongs in batch:

- **Render pipeline:** a batch job (8.10) partitions the world by tile, reads features per area, and writes tiles to the blob store for every zoom level up to a cut-off. Tiles are independent, so it parallelises across thousands of workers.
- **Incremental updates:** a map edit (a new road) marks the tiles that intersect it as dirty at every zoom level. The next release re-renders only those, typically a tiny fraction of the world.
- **Versioned URLs:** each release has a data version in the URL. Clients pick up the new version from a small manifest, the CDN caches each tile indefinitely, and nothing needs to be purged.
- **Deduplication:** identical tiles (open ocean, empty desert) are stored once and referenced by hash.

**Raster vs vector tiles.**

- **Raster:** pre-drawn images. Simple clients, but each style (day, night, satellite labels), language and screen density is a separate set, and every zoom level must be rendered separately.
- **Vector:** encoded geometry and attributes per tile; the client draws them with a style sheet. One set serves all styles and languages, tiles are smaller, rotation and tilt are smooth, and the client can **overzoom**: zoom 14 data is drawn at zoom 16–21 with more detail. That cuts the tile count from tens of billions to hundreds of millions.

Modern maps use vector tiles, with raster for imagery (satellite and terrain). The pipeline is the same: precompute, version, serve from the CDN.

**The long tail.** Pre-rendering every zoom-18 raster tile of the Sahara is wasteful. A practical hybrid is **render once lazily**: if a deep-zoom tile isn't in the store, render it on the first request, store it, and serve it from the CDN forever after. That's fine for rarely viewed areas, as long as popular areas and all lower zooms are pre-rendered, and the lazy renderer is rate-limited so a crawler can't overload it.

**Overlays.** Traffic, weather and transit are separate layers drawn on top of the base map. The traffic overlay is re-generated every minute from live speeds, for roads at the zoom levels where traffic is shown, and cached with a short TTL. Keeping it separate means base tiles stay immutable.

### Routing on a huge graph

**The graph.** Nodes are intersections (and points where road attributes change); directed edges are road segments with a length, a travel time (from the speed) and flags (toll, ferry, highway, access restrictions). One-way streets are single directed edges. Turn restrictions ("no left turn") and turn costs are modelled on the node, or by turning edges into nodes (an edge-based graph).

**Why plain Dijkstra fails.** Dijkstra expands nodes in order of distance from the start until it reaches the destination. For a 500 km trip, it explores everything within 500 km of driving in every direction: tens of millions of nodes, with a priority queue and distance array for each query. That takes seconds and hundreds of MB, per request. At 20,000 route requests a second, it isn't viable.

Simple improvements help but don't solve it:

- **A\*** with a straight-line-distance heuristic steers the search toward the destination, but road networks don't follow straight lines, and the gain is a small constant factor.
- **Bidirectional search** (from both ends until they meet) roughly halves the explored area.

**Contraction hierarchies (CH).** The idea: long routes almost always use a small set of important roads (highways, arterials), so precompute shortcuts that let a search skip unimportant roads.

- **Preprocessing:** order nodes by importance (minor residential intersections first, highway junctions last). Remove ("contract") nodes in that order. When removing node v, if the shortest path between two of its neighbours u and w went through v, add a **shortcut** edge u→w with the combined weight. The result is the original graph plus shortcuts, with every node given a rank.
- **Query:** run a bidirectional Dijkstra where both searches only follow edges to **higher-ranked** nodes. Both climb the hierarchy quickly onto the shortcut-rich network of important nodes and meet near the top. A continental query settles a few hundred to a few thousand nodes and takes about a millisecond.
- **Unpacking:** shortcuts are expanded back into the original edges to produce the drawn route and turn-by-turn instructions.

```typescript
// CH query: bidirectional Dijkstra that only relaxes edges to higher-ranked nodes.
export function chDistance(g: ChGraph, source: number, target: number): number {
  const fwd = new UpwardSearch(g.upOut, source);    // edges u->v with rank(v) > rank(u)
  const bwd = new UpwardSearch(g.upIn, target);     // reverse edges, also upward
  let best = Infinity;

  while (!fwd.exhausted() || !bwd.exhausted()) {
    for (const [side, other] of [[fwd, bwd], [bwd, fwd]] as const) {
      if (side.exhausted()) continue;
      if (side.peekDistance() >= best) { side.stop(); continue; }   // can't improve the best meeting
      const u = side.settleNext();
      const d = other.distanceTo(u);
      if (d !== undefined) best = Math.min(best, side.distanceTo(u)! + d);
    }
  }
  return best;      // the path is recovered from parent pointers and shortcuts are unpacked
}
```

**The catch: traffic changes the weights.** CH preprocessing depends on the edge weights: which shortcuts exist depends on which paths are shortest. Full preprocessing of a continent takes minutes to hours, and live traffic changes weights every minute. Two common answers:

- **Customizable route planning (multi-level partitions):** split the graph into cells (a few thousand nodes each) along natural cuts with few boundary edges, then group cells into larger cells, level by level. The partition depends only on the road structure, not on weights. For each cell, precompute the shortest distances between its boundary nodes (a small table); this **customization** step depends on weights but is local to each cell and fast, taking seconds for a continent in parallel. When traffic changes, only affected cells are re-customized. Queries search fully only in the source and destination cells and jump across the overlay of boundary tables in between.
- **Customizable contraction hierarchies:** fix the node order and shortcut structure using topology alone, and recompute only the shortcut weights when the metric changes, which takes seconds.

Either way, the expensive structure is computed offline per map release, and the cheap weight update runs every minute with live traffic.

**Who customizes.** A **customization job** per continent takes the current blended segment speeds each minute, computes the cell tables (or CCH shortcut weights) once, and publishes them as a versioned metric. Routing replicas download it and swap it in atomically, as they do with a new graph. Doing the customization on every replica would repeat the same CPU-heavy work hundreds of times, and replicas would briefly disagree about the weights.

**One metric per search, time-dependent ETA after.** A CH or CRP query runs on one fixed set of weights, so it can't use a different speed for each segment depending on when the car will reach it. The common split is:

1. **Choose the route** on the current customized metric (live speeds blended with history for now).
2. **Compute the ETA** by walking the unpacked route segment by segment with `segmentSpeed(seg, now, at)` (below), where `at` is when the car reaches that segment.

For short and medium trips the route chosen this way is the same one a fully time-dependent search would pick. For long trips, the alternatives can also be scored with the time-dependent ETA, and the best one offered. Fully time-dependent CH variants exist, but they're well beyond a 45-minute answer.

**Serving.**

- **Replicate, don't shard, within a region.** The graph is read-only between updates and fits in memory per continent, so each routing server holds a whole continent's graph, and capacity scales by adding replicas behind a load balancer. Sharding a graph across machines for one query would add network hops to a millisecond computation.
- **Partition by continent (6.8).** Road networks don't cross oceans (ferries are edges with schedules), so continents are natural partitions: a route request is sent to the servers for the continent containing its endpoints. For a graph too large for one server, the partition overlay (cells and boundary tables) lets cell data live on different machines.
- **Multiple metrics:** "avoid tolls" or "avoid highways" are different weight functions. With customizable approaches, each is another set of cell tables, computed from the same structure.
- **Alternatives:** compute a few routes that share little with the best one and aren't much longer (penalising the edges of the first route and searching again is a simple version).
- **Deployment:** a new map release produces new graph artifacts; servers load them alongside the old one and switch atomically, so in-flight queries are never served by a half-loaded graph.

### Live traffic and ETA

**Collecting speeds.** Phones in navigation (and users who opt in) send GPS points every few seconds. The pipeline (8.10):

1. **Ingest:** batches of points go to Kafka, keyed by session, so each device's points stay in order.
2. **Anonymise:** strip user identity, assign a short-lived trip ID, and drop points near the trip's start and end, so the data can't reveal where someone lives.
3. **Map matching:** GPS is noisy (5–20 m, worse among tall buildings), so a point can't just be snapped to the nearest road. A hidden-Markov-model matcher considers candidate segments near each point and picks the most likely sequence, using the fact that consecutive points must be connected by a plausible drive. The output is a series of (segment, entry time, exit time) traversals.
4. **Aggregate:** each traversal gives a travel time for the segment. The processor keeps, per segment, a sliding window (say 5 minutes, by **event time**, with a watermark for late batches) and computes a robust speed (a median, so one parked delivery van doesn't fake a jam) and a sample count.
5. **Publish:** current speeds for segments with fresh data are written to the live speed store every minute, read by the customization job (which produces the routing metric) and by the traffic overlay renderer.

Other inputs join the same store: incidents and closures (from road authorities, user reports and detected stopped traffic), which set a segment's weight to "closed" or a heavy penalty until they expire.

**Freshness.** A speed is a measurement with an age and a confidence, not a fact. Treat it that way:

- **Age:** a jam measured 30 minutes ago may have cleared. Using it at full weight keeps routing drivers around a jam that's gone, and shows red roads that are actually clear. Using no live data at all misses a jam that formed five minutes ago.
- **Confidence:** a speed from one car at 3 a.m. is weak evidence; from 40 cars it's strong.
- **Blending:** the speed used for a segment is a weighted mix of live and historical, where the live weight decays with age and grows with sample count.

```typescript
// Speed for a segment at time `at`, blending live data by freshness and confidence.
export function segmentSpeed(seg: Segment, now: number, at: number): number {
  const historical = profiles.speed(seg.id, slotOfWeek(at));            // typical speed at that time
  const live = liveSpeeds.get(seg.id);
  if (!live || at - now > 30 * 60_000) return historical;               // far future: history only

  const ageMin = (now - live.updatedAt) / 60_000;
  const freshness = Math.exp(-ageMin / 10);                             // fades over ~10 minutes
  const confidence = Math.min(1, live.samples / 5);
  const horizon = Math.exp(-((at - now) / 60_000) / 20);                // reach the segment later -> trust live less
  const w = freshness * confidence * horizon;
  return w * live.speedKph + (1 - w) * historical;
}
```

When live data stops arriving (a quiet road at night, or a pipeline delay), segments fall back to historical speeds smoothly rather than freezing at their last value. The pipeline also monitors its own lag: if the stream processor falls behind, routing should know its "live" speeds are older than they look.

**ETA.** A route's ETA is the sum of segment travel times plus turn and intersection costs. It's **time-dependent**: a 3-hour drive enters its last segments 3 hours from now, when today's live conditions are irrelevant but the usual evening rush is not. So each segment's time is computed for the moment the car is expected to reach it: live-heavy for the first minutes, historical-profile-heavy later, as in the `horizon` term above.

Production systems add learned corrections (models trained on actual trip times compared with predictions, by road type, region and time), but the structure is the same. Accuracy is measured continuously by comparing predicted and actual arrival times of completed trips.

### Navigation and rerouting

During navigation, the client follows the route locally (it has the polyline and instructions) and sends location batches every few seconds:

- **Deviation:** if the user leaves the route (missed turn), the client detects it immediately and requests a new route from the current position. Many clients can also compute a short local reroute from cached tiles while waiting.
- **Better route:** every few minutes, or when traffic on the remaining route worsens, the navigation service recomputes from the current position with fresh weights. If a new route saves meaningfully (say 5 minutes or 10%), it offers it. Constant small switches would be confusing, so a threshold matters.
- **ETA updates** come from recomputing the remaining time with fresh speeds, sent back in the location-upload response.
- **Load:** 10M sessions re-checking every few minutes is tens of thousands of route queries a second, the same order as fresh requests. CH queries at about a millisecond each make that affordable.
- **Offline resilience:** the client keeps the route and nearby tiles, so a tunnel or dead zone doesn't stop guidance.

### Search and geocoding (if asked)

- **Place search** combines a text index (names, categories) with proximity: results are filtered to S2 cells around the map view or user (6.9) and ranked by relevance, distance and popularity. The same design as Yelp (11.12).
- **Geocoding** parses an address ("77 Unter den Linden, Berlin") into components and matches them against an address index (country → city → street → house number), interpolating house numbers along a street when the exact one isn't known.
- **Reverse geocoding** finds the nearest address or place to a point with a spatial index lookup.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Tile request volume | Millions per second | Pre-rendered, versioned tiles on a CDN with immutable caching |
| Rendering cost | Hundreds of thousands of cores if on demand | Batch rendering, incremental re-rendering of dirty tiles, lazy render-once for the long tail |
| Route computation | Seconds per long route with Dijkstra | Contraction hierarchies or multi-level partitions; graph in memory |
| Traffic changes weights | Preprocessing invalidated | Customizable structures: offline structure, fast per-minute weight updates |
| Stale traffic | Detours around cleared jams, missed new jams | Blend live and historical by age and sample count; monitor pipeline lag |
| Long trips | ETA wrong using current traffic far ahead | Time-dependent segment times from historical profiles |
| GPS noise | Wrong segments, fake slowdowns | HMM map matching, median speeds, minimum sample counts |
| Privacy | Location traces reveal homes | Anonymised trip IDs, trimmed trip ends, aggregation only |

## Distinctive Component

**Precomputation paired with fast updates.** Both halves of the system move expensive work offline. Tiles are rendered in batch per map release, versioned and cached at the edge indefinitely, so displaying the map is a CDN lookup. The road graph's hierarchy or partition is built per release, so a route query touches a thousand nodes instead of millions. What changes quickly, traffic, is kept as small, cheap updates: a separate overlay layer for display, and per-minute weight customization for routing, with live speeds blended against history by their freshness and confidence.

## With More Time

- **Transit, walking and cycling:** different networks and time-dependent schedules (transit routing uses timetable algorithms, not road CH).
- **Lane-level guidance** and junction views.
- **Offline maps:** downloadable regions of tiles and a compact graph for on-device routing.
- **Predictive traffic models** using events, weather and holidays.
- **EV routing** with charging stops and battery models.
- **Map data pipeline:** imagery processing, user edits, quality review.

## Trade-offs

- **Pre-rendering vs on-demand rendering:** fast, cheap serving and no load spikes, at the cost of storage and batch compute per release; lazy render-once covers the long tail.
- **Vector vs raster tiles:** smaller, restylable, overzoomable, but client rendering needs capable devices; raster stays for imagery.
- **CH vs partition-based routing:** CH has the fastest queries; partitions handle frequent weight changes and very large graphs more easily. Customizable variants of both sit in between.
- **Replicated vs sharded graphs:** replicas keep queries in one process; sharding is only for graphs too big for a machine.
- **Live vs historical speeds:** live is current but noisy and ages fast; historical is stable but misses today's incidents. Blending by freshness gets the best of both.
- **Reroute threshold:** frequent reroutes chase small savings and confuse drivers; a high threshold misses useful detours.

## Gotchas

- **Plain Dijkstra over the whole world per request.** It explores tens of millions of nodes for a long route, seconds each. Preprocess with contraction hierarchies or multi-level partitions, so queries touch about a thousand nodes.
- **Rendering tiles on demand.** Tiles are identical for everyone between releases; rendering per request costs hundreds of thousands of cores and sends miss storms to the origin. Pre-render in batch, version the URLs, serve from a CDN.
- **Ignoring how fresh traffic data is.** A half-hour-old jam keeps rerouting drivers around clear roads; no live data misses new jams. Track age and sample count per segment, blend with history, and use history for segments reached far in the future.
- **Purging CDN tiles on each release** instead of versioning URLs.
- **Rerunning full CH preprocessing for every traffic update.**
- **Snapping GPS points to the nearest road** without map matching, putting highway traffic on the frontage road.
- **Using current traffic for the whole of a long trip's ETA.**

## Interview Questions

**Q (High): Why not run Dijkstra for each route request?**

Answer: On a continental road graph, Dijkstra explores everything closer than the destination in every direction: tens of millions of nodes for a long route, taking seconds and hundreds of MB per query. At 20,000 requests a second, plus navigation re-checks, that's tens of thousands of cores. A* and bidirectional search help by constant factors. Contraction hierarchies precompute shortcuts over a node importance order, so a bidirectional upward search touches about a thousand nodes and returns in about a millisecond.

The trap: Plain Dijkstra over the whole world per request.

**Q (High): How are map tiles served, and why not render them when requested?**

Answer: The map is a pyramid of `z/x/y` tiles. They're pre-rendered in batch per map data release, stored in a blob store and served from a CDN under URLs that include the data version, so they're cached indefinitely and never purged. Rendering a tile means querying features and drawing them, tens to hundreds of milliseconds of CPU; at 1–2 million tile requests a second, on-demand rendering would need hundreds of thousands of cores, for tiles that are identical for every user. Only rarely viewed deep-zoom tiles are rendered lazily, once, and then cached.

The trap: Rendering tiles on demand.

**Q (High): How does live traffic get into routes, and how do you keep it from misleading drivers?**

Answer: Navigating phones send anonymised GPS points into Kafka. A stream processor map-matches them to road segments and computes a median speed per segment over a 5-minute event-time window, with a sample count. Every minute, a customization job turns the speeds into a new routing metric that the routing replicas swap in. Each segment's weight blends live and historical speed, with the live weight decaying with the measurement's age and growing with its sample count, so a cleared jam fades out and a single slow car doesn't create one. Pipeline lag is monitored, because stale "live" data is worse than none.

The trap: Ignoring how fresh traffic data is, either trusting old live data or using only historical speeds.

**Q (High): Explain contraction hierarchies at a high level. What problem do they have with traffic?**

Answer: Preprocessing orders nodes by importance and contracts them from least to most important, adding a shortcut between two neighbours whenever the shortest path between them went through the removed node. Queries run bidirectionally and only move upward in rank, so both sides climb onto a small, shortcut-rich network of important roads and meet quickly. The problem is that shortcuts depend on weights, and traffic changes weights every minute, while full preprocessing takes minutes to hours. Customizable variants fix the structure from topology and recompute only weights, or partition-based routing re-customizes only affected cells, in seconds.

The trap: Rerunning full CH preprocessing on every traffic update, or ignoring traffic in the preprocessed graph.

**Q (High): How do you estimate the arrival time for a three-hour drive starting now?**

Answer: Make it time-dependent. Walk the route, tracking the expected time the car reaches each segment, and use that segment's speed at that time: live speeds (blended with history) for the first minutes, and the historical profile for the right time of week for segments reached an hour or more later, when current traffic says little. Add turn and intersection costs. Learned corrections calibrated against actual trip times improve it, and accuracy is tracked by comparing predicted and real arrivals.

The trap: Using current traffic for every segment, so a jam that will clear long before the driver gets there inflates the ETA.

**Q (Medium): How would you partition routing across servers?**

Answer: Within a continent, replicate rather than shard: the graph with shortcuts is about 10–30 GB per continent and read-only between updates, so each routing server holds a whole continent in memory, and capacity grows by adding replicas. Partition by continent, since roads don't cross oceans, and route requests by endpoint location. If one region outgrows a machine, multi-level cell partitions let cell data live on different servers, with only the overlay crossing machines.

The trap: Hash-sharding nodes across machines, so every route query makes network hops through many shards.

**Q (Medium): A driver misses a turn. What happens?**

Answer: The client detects it's off the route, since it holds the polyline, and requests a new route from its current position and heading. That's an ordinary millisecond CH query, and the client may compute a short local reroute from cached data meanwhile. Separately, the navigation service rechecks routes every few minutes with fresh weights and offers a new route only if it saves more than a threshold, so drivers aren't switched for 20 seconds.

The trap: Rerouting only on deviation and never for traffic, or switching routes for trivial savings.

**Q (Medium): A new road opens. How do tiles and routing pick it up?**

Answer: The map edit goes into the feature database. For tiles, the edit marks intersecting tiles dirty at every zoom; the next release re-renders only those and publishes a new data version, and clients switch to the new URLs via a manifest. For routing, the graph is rebuilt for the affected region, preprocessed, and the new artifacts are loaded by routing servers next to the old graph and swapped atomically. Closures that can't wait for a release go in as incidents that change weights immediately.

The trap: Re-rendering the whole world for one edit, or purging the CDN instead of versioning.

**Q (Medium): Raster or vector tiles?**

Answer: Vector tiles for the base map. The client draws them, so one set serves all styles, languages and screen densities; they're smaller; and the client overzooms zoom-14 data to street level, cutting the tile count from tens of billions to hundreds of millions. Raster stays for satellite and terrain imagery and for very low-powered clients. Either way, tiles are precomputed, versioned and CDN-cached.

The trap: Raster tiles per language and style to zoom 18, multiplying storage and rendering by every variant.

**Q (Medium): GPS points are noisy. How do you turn them into road speeds?**

Answer: Map matching. Snapping each point to the nearest road fails near parallel roads and overpasses. An HMM matcher scores candidate segments near each point by distance and scores transitions by whether a plausible drive connects them, then picks the most likely path. That gives segment traversals with entry and exit times. Per segment, take a median over a window with a minimum sample count, so a stopped delivery van doesn't fake a jam.

The trap: Nearest-road snapping, putting highway speeds on the frontage road beside it.

**Q (Low): How is the traffic layer on the map kept current without breaking tile caching?**

Answer: Traffic is a separate overlay drawn over immutable base tiles. It's regenerated every minute from live speeds for the zoom levels that show traffic, and fetched with a minute-rounded parameter and a 60-second TTL, so each minute is a distinct cache entry shared by everyone viewing that area. Base tiles stay cached for months.

The trap: Baking traffic into base tiles, which then can't be cached for more than a minute.

## Mid vs Senior vs Staff

- **Mid-level:** tiles served from a CDN; a graph with Dijkstra or A* for routing; GPS points for traffic; a geospatial index for places.
- **Senior:** estimates tile counts and chooses vector tiles with versioned URLs and batch rendering; explains why Dijkstra fails and how contraction hierarchies work; replicates the in-memory graph per continent; builds the traffic pipeline with map matching and event-time windows; blends live and historical speeds by freshness; computes time-dependent ETAs.
- **Staff:** separates offline structure from per-minute weight customization so traffic and fast queries coexist; treats freshness and pipeline lag as correctness concerns; plans incremental releases for tiles and graphs; addresses privacy of location data and measures ETA accuracy against real trips.

## Self-Assessment

- [ ] Compute tile counts per zoom level and the storage for raster vs vector tiles.
- [ ] Convert coordinates to tile addresses and explain versioned tile URLs on a CDN.
- [ ] Explain why Dijkstra is too slow and how contraction hierarchies answer queries.
- [ ] Describe how routing handles traffic weight changes without full preprocessing.
- [ ] Design the traffic pipeline from GPS points to segment speeds, including map matching.
- [ ] Blend live and historical speeds by freshness and compute a time-dependent ETA.

## Links

- **Reuses:** [5.7 CDN](../phase-05-building-blocks/07-cdn.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md), [6.9 Geospatial indexing](../phase-06-databases/09-geospatial-indexing.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md)
- **Next:** [11.23 Quora](23-quora.md)
