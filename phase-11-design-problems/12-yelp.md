# 11.12 Yelp (Proximity Service)

## Quick Reference

| | |
|---|---|
| Core problem | "Find good coffee shops within 1 km of me": a two-dimensional nearby search over hundreds of millions of places, ranked by distance, rating and relevance |
| Index choice | Places rarely move, so a read-optimized index built ahead of time: geohash or S2 cells (simple, storable in any database) or an in-memory quadtree (adapts to density). The index for 200M places is about 5 GB of raw entries, 10–20 GB as in-memory structures, and fits on one server |
| Radius search | Pick a cell size at least as big as the radius, search the user's cell **and its 8 neighbors**, then filter by exact distance. Never only the user's cell |
| Caching | Read-heavy and slow-changing: cache place details for hours, and search results keyed by a **rounded** location (a cell), category and filters, never raw coordinates |
| Ratings | Store `review_count` and `rating_sum` on the business and update them when a review is written; read the average in O(1). Rank with a Bayesian average so one 5-star review doesn't beat a thousand 4.6s |
| Biggest traps | Range queries on separate latitude and longitude indexes; searching a single geohash cell; recomputing average ratings on every read |

## What's Being Tested

The proximity service is the standard geospatial problem, and the interviewer is checking three things:

- **Do you know why ordinary indexes fail in two dimensions, and what replaces them?** A B-tree sorts along one dimension; "near me" is a question about two. The answer is a spatial index: grid cells (geohash, S2, H3), a quadtree, or an R-tree (6.9). The interviewer wants a choice justified by the data: places are static, so the index can be built offline and optimized for reads.
- **Do you handle the edges?** Every grid-based scheme has cell boundaries, and the user is often near one. Searching only their own cell misses the café across the street. Searching the neighbors and filtering by true distance is the expected fix.
- **Do you see the workload's shape?** Searches outnumber writes by thousands to one, places change rarely, and popular areas get most of the traffic. That calls for precomputation and caching everywhere, including the ratings shown on every result.

## Try It First

Attempt this in 45 minutes before reading on: design the backend of a service like Yelp. Users search for businesses near a location (within a radius, by category, with filters like "open now"), view business pages and write reviews with star ratings. There are about 200 million businesses worldwide.

## Requirements

### Functional

- Search businesses near a location within a radius (for example 500 m to 25 km), by category and keyword, with filters (open now, price level, minimum rating).
- Sort by a relevance score combining distance, rating and popularity, or by distance alone.
- View a business's details, photos, hours and reviews.
- Write, edit and delete a review with a 1–5 star rating; the business's average rating and review count update.
- Business owners add and update their listings.

### Non-functional

- 200 million businesses; 100 million daily active users.
- Search latency: p99 under 200 ms.
- Read-heavy: about 5 searches per user per day, while businesses change rarely and reviews arrive at a few per second on average.
- New businesses and changes appear in search within minutes; ratings may lag by seconds to minutes.
- Highly available reads.

### Out of scope

- Routing and directions (11.22).
- Moving objects like drivers (11.13 covers those).
- Reservations, ads and recommendation feeds.

## Estimation

**Read traffic.**

- 100M DAU × 5 searches = 500M searches/day ≈ 5,800/s on average; about 20,000/s at peak (lunch and dinner time in dense regions).
- Each search returns about 20 results, so business detail lookups for result cards are about 400,000 per second at peak, almost all served from cache.

**Write traffic.**

- Reviews: 500,000 a day ≈ 6/s on average.
- Business updates: a few hundred thousand a day ≈ a few per second.

The read-to-write ratio is in the thousands.

**Data size.**

| Data | Calculation | Size |
|---|---|---|
| Business records | 200M × ≈1 KB | ≈200 GB |
| Geo index entries | 200M × (8-byte cell ID + 8-byte business ID + 8 bytes coordinates) | ≈5 GB raw; 10–20 GB with in-memory structure overhead |
| Reviews | 2B reviews × ≈1 KB | ≈2 TB |
| Photos | billions of images | blob store and CDN |

The key number is the geo index: **about 5 GB of raw entries**, perhaps 10–20 GB once held in hash maps and sorted arrays with per-object overhead. That still fits in the memory of a single server, so the spatial search itself doesn't need sharding. It can be fully replicated on every search server, and throughput scales by adding replicas.

## Storage Schema

**Businesses** (relational, the source of truth; sharded by `business_id` if needed):

| Column | Notes |
|---|---|
| `business_id` | primary key |
| `name`, `categories`, `address`, `phone`, `price_level` | |
| `lat`, `lng` | WGS84 coordinates |
| `geohash` | precomputed to 12 characters; any shorter prefix is its cell at a coarser level |
| `timezone`, `hours` | weekly schedule plus special dates, in the business's local time |
| `review_count`, `rating_sum` | maintained aggregates |
| `status`, `updated_at` | open, permanently closed, pending verification |

```sql
CREATE INDEX businesses_geohash ON businesses (geohash);     -- prefix range scans per cell
-- or, with PostGIS: a GiST (R-tree) index on a geography column
CREATE INDEX businesses_geo ON businesses USING GIST (location);
```

**Reviews** (relational, in the same database as businesses and sharded by `business_id`, so a business's reviews live on the same shard as its row and a review write can update the aggregates in one local transaction):

| Column | Notes |
|---|---|
| `review_id` | |
| `business_id`, `user_id` | unique together: one review per user per business |
| `rating` | 1–5 |
| `text`, `photos`, `created_at`, `updated_at`, `status` | status covers moderation (visible, filtered, removed) |

A second table, `user_reviews(user_id, created_at, review_id)`, sharded by user, serves a user's profile. It lives on other shards, so it's filled asynchronously from review events.

**Search index** (derived): an in-memory geo index on each search server, or a search engine such as Elasticsearch or OpenSearch with a geo-point field (BKD trees) plus text and filter fields. Built from the businesses table and kept current through change data capture (8.9).

**Caches**: business details by ID; search results by (cell, category, filters, sort).

## High-Level Design

```mermaid
graph LR
  U[Client] --> LB[Load balancer]
  LB --> SS[Search service<br/>in-memory geo index<br/>+ ranking]
  LB --> BS[Business service]
  LB --> RS[Review service]
  SS --> RC[(Search result cache)]
  SS --> BC[(Business cache)]
  BS --> BC
  BC -. miss .-> DB[(Businesses + reviews DB<br/>sharded by business_id,<br/>primary + replicas)]
  RS -->|one local transaction:<br/>insert review,<br/>update count and sum| DB
  DB -->|CDC| K[[Change stream]]
  K --> IDX[Index updater]
  IDX --> SS
  OWN[Business owners] --> BS --> DB
  PH[Photos] --> CDN[CDN + blob store]
```

- **Search path:** the search service picks cells for the location and radius, looks up candidate businesses in its in-memory index, filters by exact distance and attributes, ranks them, and hydrates the top results from the business cache.
- **Write path:** business changes go to the primary database; a change stream updates every search server's index within seconds to minutes. Review writes insert the review and update the business's aggregates in one transaction on the business's shard.
- Photos are served from a CDN (5.7).

## API Design

```
GET /v1/search?lat=37.7764&lng=-122.4241&radius_m=1000&q=coffee&category=cafes
             &open_now=true&min_rating=4&sort=best&limit=20&cursor=...
  200: {
    "results": [
      { "business_id": "b_81723", "name": "Ritual Coffee", "distance_m": 340,
        "rating": 4.5, "review_count": 2841, "price_level": 2, "open_now": true,
        "thumbnail": "https://cdn.example/b/81723/t.webp" }
    ],
    "cursor": "eyJjIjoiOXEoOHl5IiwibyI6MjB9",
    "radius_used_m": 1000
  }

GET  /v1/businesses/{id}                 -> details, hours, photos, rating summary
GET  /v1/businesses/{id}/reviews?sort=recent&cursor=...
POST /v1/businesses/{id}/reviews         { "rating": 4, "text": "...", "photos": [...] }   (Idempotency-Key)
PUT  /v1/reviews/{review_id}             { "rating": 5, "text": "..." }
DELETE /v1/reviews/{review_id}
POST /v1/businesses                      (owners; enters verification)
PATCH /v1/businesses/{id}
```

- `radius_used_m` tells the client if the server widened a search in a sparse area.
- The cursor is opaque: it encodes the query's cells and a position, so the next page continues the same result list.

## Detailed Design

### Why separate latitude and longitude indexes don't work

The tempting first query:

```sql
SELECT * FROM businesses
WHERE lat BETWEEN 37.767 AND 37.785
  AND lng BETWEEN -122.435 AND -122.413;
```

with a B-tree on `lat` and another on `lng`. The database can use one index to narrow one dimension, but each one alone selects an enormous set:

- `lat BETWEEN 37.767 AND 37.785` is a band about 2 km tall that wraps **all the way around the Earth**: every business in that band in California, Nevada, Spain, Greece, China and Japan.
- `lng BETWEEN ...` is a band 2 km wide running **from pole to pole**.

The answer is the small intersection of two huge sets. The database either scans one band and filters every row by the other condition, or builds two large bitmaps and intersects them. Either way, the work is proportional to the size of the bands, not to the number of nearby businesses. In a dense dataset that's millions of rows touched to return twenty. A composite index on `(lat, lng)` doesn't fix it either: it's sorted by latitude first, so the longitude condition can't narrow the scan within the latitude range.

A spatial index fixes this by making "nearby in 2D" into "nearby in the index", so a query touches only the region around the point.

### Choosing a geospatial index for places that rarely move

The deciding property: **businesses almost never move.** A business's location is set once and changes on a move or correction. So the index can be built ahead of time, optimized purely for reads, and updated in small increments. (Contrast with drivers in 11.13, whose positions change every few seconds.)

The options from 6.9:

| Index | How it works | Strengths | Weaknesses |
|---|---|---|---|
| **Geohash** | Interleave the bits of latitude and longitude into one string; each extra character splits a cell into 32 | A plain string column with a B-tree index answers "everything in this cell" as a prefix range scan; trivial to store, cache and shard | Cells are fixed in size regardless of density; neighbors don't always share a prefix |
| **S2 / H3 cells** | Hierarchical cells on a sphere (S2: squares projected from a cube; H3: hexagons) with 64-bit IDs | Better-shaped cells than geohash, good covering algorithms for circles and polygons, used in production at large scale | Needs a library; less obvious to explain |
| **Quadtree** | Recursively split a square into four until each leaf holds at most N places | Adapts to density: tiny cells downtown, huge ones in the desert; natural for k-nearest | Usually an in-memory structure rebuilt from data; updates rebalance nodes |
| **R-tree** (PostGIS GiST) | Groups nearby points into nested bounding boxes | Built into PostGIS; exact distance queries with `ST_DWithin`; handles polygons | Tied to one database instance; scale by replicas |

**A reasonable answer:**

- **At moderate scale,** PostGIS with a GiST index and read replicas, or a search engine with geo-point fields, is perfectly good and the least custom code.
- **At this scale (20,000 searches a second, 200M places),** a dedicated search service holding a geohash- or S2-based index (or a quadtree) **in memory on every server**. The index is 10–20 GB in memory, so each server holds all of it. It's built at startup from a snapshot and kept current from the change stream. No network hop for the spatial part of a query.

Geohash is the easiest to explain on a whiteboard, so the rest of this page uses it. The same ideas apply to S2 cells.

**Geohash cell sizes** (approximate, at the equator; cells get narrower east to west toward the poles):

| Length | Cell size |
|---|---|
| 4 | 39 km × 19.5 km |
| 5 | 4.9 km × 4.9 km |
| 6 | 1.2 km × 0.61 km |
| 7 | 153 m × 153 m |
| 8 | 38 m × 19 m |

### Radius search across cell boundaries

The trap: compute the user's geohash at some precision and return businesses in that cell. A user standing near the edge of their cell is closer to businesses in the next cell than to most of their own, and those are never returned. On average, a large share of the true results are outside the user's own cell.

The algorithm:

1. **Choose a precision whose cell is at least as large as the radius.** For a 1 km radius, length 6 cells (about 1.2 km × 0.6 km) are too narrow in one direction; length 5 (about 4.9 km) is safe. Pick the finest precision where a cell's smaller side is at least the radius **at the user's latitude**: cells narrow east to west by cos(latitude), so a length-5 cell is about 4.9 km wide at the equator, 3.5 km at 45° and 2.4 km at 60°. Using equator widths in Oslo lets a 4 km circle spill out of the 3 × 3 block.
2. **Take the user's cell and its 8 neighbors.** A circle of radius *r* centered anywhere in a cell whose sides are at least *r* fits inside that 3 × 3 block of cells.
3. **Fetch candidates from all 9 cells.** Each is a prefix lookup in the index.
4. **Filter by exact distance** (haversine), because the 3 × 3 block is much larger than the circle. Drop anything farther than the radius.
5. **Apply filters and rank.**

```mermaid
graph TB
  subgraph grid["3 x 3 block of length-5 geohash cells"]
    NW[9q8zj] --- N[9q8zn] --- NE[9q8zp]
    W[9q8yv] --- C["9q8yy (user's cell)"] --- E[9q8yz]
    SW[9q8yt] --- S[9q8yw] --- SE[9q8yx]
  end
  C -. "radius crosses into neighbors" .-> E
```

Here all nine happen to share the prefix `9q8`, but the last characters don't follow any visible pattern (the cell north of `9q8yy` is `9q8zn`). Neighbors must be **computed**, not guessed from prefixes. Cells that touch can have completely different prefixes: at the prime meridian and the equator, and at every boundary between larger parent cells, two adjacent cells may share no prefix at all. A geohash library's neighbor function computes them from the cell's bounds.

```typescript
const BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz";
// Cell width and height in meters at the equator, indexed by geohash length.
// Height is the same everywhere; width shrinks with cos(latitude).
const CELL_W_M = [0, 5_009_000, 1_252_000, 156_500, 39_100, 4_890, 1_220, 153, 38];
const CELL_H_M = [0, 4_992_000, 624_000, 156_000, 19_500, 4_890, 610, 153, 19];

export function encode(lat: number, lng: number, length: number): string {
  let latLo = -90, latHi = 90, lngLo = -180, lngHi = 180, bits = 0, ch = 0, even = true, out = "";
  while (out.length < length) {
    if (even) { const mid = (lngLo + lngHi) / 2; if (lng >= mid) { ch = (ch << 1) | 1; lngLo = mid; } else { ch <<= 1; lngHi = mid; } }
    else      { const mid = (latLo + latHi) / 2; if (lat >= mid) { ch = (ch << 1) | 1; latLo = mid; } else { ch <<= 1; latHi = mid; } }
    even = !even;
    if (++bits === 5) { out += BASE32[ch]; bits = 0; ch = 0; }
  }
  return out;
}

export function precisionFor(radiusM: number, lat: number): number {
  const shrink = Math.cos((lat * Math.PI) / 180);
  for (let len = 8; len >= 1; len--) {
    if (Math.min(CELL_W_M[len] * shrink, CELL_H_M[len]) >= radiusM) return len; // finest cell whose smaller side >= radius
  }
  return 1;
}

export function nearby(index: GeoIndex, lat: number, lng: number, radiusM: number, filter: (b: Biz) => boolean): Hit[] {
  const len = precisionFor(radiusM, lat);
  const center = encode(lat, lng, len);
  const cells = [center, ...neighbors(center)];          // 9 cells, computed from cell bounds
  const hits: Hit[] = [];
  for (const cell of cells) {
    for (const b of index.inCell(cell)) {               // prefix range over sorted geohashes
      const d = haversineMeters(lat, lng, b.lat, b.lng);
      if (d <= radiusM && filter(b)) hits.push({ biz: b, distanceM: d });
    }
  }
  return hits;
}
```

**Dense and sparse areas.** Fixed-size cells hold very different numbers of businesses: a 5 km cell in Manhattan can contain 50,000 businesses, and one in rural Nevada none. Two adjustments:

- **Too many candidates** (dense city, large radius): searching 9 cells with 50,000 businesses each is slow. Use finer cells covering the circle (more, smaller cells, as S2 region coverings do), and apply category filters inside the index (a per-category index per cell, so "coffee" only scans cafés).
- **Too few results** (sparse area): if fewer than the requested results come back, widen the radius in steps (one precision level coarser each time) up to a limit, and report `radius_used_m` to the client.

A quadtree handles density automatically, because its leaves are small where places are dense, which is the main reason to choose it. With geohash or S2, density is handled by choosing levels per query.

### Ranking

Results are ranked by a score combining:

- **Distance:** closer is better, with diminishing importance (300 m and 400 m are about the same to a user).
- **Quality:** the rating, adjusted for how many reviews back it (below).
- **Relevance:** text match on name, categories and review keywords.
- **Popularity and freshness:** check-ins, recent review activity.
- **Filters** like "open now" are applied before ranking, using the business's hours in its own time zone.

The search service ranks candidates in memory, then hydrates the top 20 from the business cache.

**Keywords and categories.** The geo index alone can't answer `q=coffee`. Each search server also keeps, per cell, an inverted index from tokens (name words, categories, frequent review keywords) to business IDs. A query takes the posting lists for its terms in the 9 cells, intersects them, and only then filters by distance and ranks. That's enough for "coffee" or "thai". If the product needs full-text relevance (stemming, synonyms, typo tolerance), the same design runs on OpenSearch or Elasticsearch instead: a `geo_point` filter plus text scoring, with indexes split by region. That's a common production choice, and it trades the custom in-memory service for an operated cluster.

**Pagination:** the result list for a query is ranked once; the cursor encodes the query and an offset into that ranked list, cached for a few minutes, so page 2 doesn't re-rank and reorder.

### Caching a read-heavy workload

Almost everything here is read far more than it's written, and changes slowly:

- **Business details** (name, address, hours, rating summary) are cached by `business_id` with a TTL of hours, and invalidated on update through the change stream. Result hydration is a multi-get from this cache.
- **Search results** are cacheable if the key is designed for reuse. Two users a few meters apart send different coordinates; a cache keyed on raw `lat,lng` would have a hit rate of almost zero. Instead, **round the location to a cell** (for example, geohash length 6 or 7, around 150 m–1 km) and key the cache on `(cell, radius bucket, category, filters, sort)`. Everyone in the same cell searching for coffee shares one entry. The small loss of precision is corrected by recomputing exact distances from the user's real position when serving the cached candidates.
- **TTL** for search results: minutes. "Open now" changes with time, so it's applied after the cache, or the key includes a time bucket.
- **Hot areas** (downtown at lunchtime, tourist districts) get most of the traffic and naturally have the highest hit rates.
- **Photos** are served from a CDN with immutable URLs.
- **The index itself** is effectively a cache of the businesses table, held in memory on every search server.

### Aggregating reviews and ratings

Every search result shows an average rating and a review count. Computing them on read:

```sql
SELECT AVG(rating), COUNT(*) FROM reviews WHERE business_id = $1;
```

is cheap for one business with ten reviews, but each search shows 20 businesses, at 20,000 searches a second, and popular places have tens of thousands of reviews. That's 400,000 aggregate queries a second over large row sets, all to produce numbers that change a few times a day.

**Maintain the aggregates on write instead.** The businesses row holds `review_count` and `rating_sum`; the average is `rating_sum / review_count`, computed for free when the row is read (or cached).

```typescript
export async function createReview(userId: string, businessId: string, rating: number, text: string) {
  if (!Number.isInteger(rating) || rating < 1 || rating > 5) throw new HttpError(400, "rating must be 1-5");

  await db.transaction(async (tx) => {
    // The unique (business_id, user_id) constraint rejects a second review from the same user.
    await tx.insert("reviews", { reviewId: newId(), businessId, userId, rating, text, status: "visible" });
    // Atomic increments: no read-modify-write race between concurrent reviews.
    await tx.query(
      `UPDATE businesses SET review_count = review_count + 1, rating_sum = rating_sum + $2
        WHERE business_id = $1`, [businessId, rating]);
  });
  // No separate publish: CDC on the businesses row refreshes the cache and the search index.
}

export async function editReview(reviewId: string, newRating: number): Promise<void> {
  await db.transaction(async (tx) => {
    const old = await tx.getForUpdate("reviews", reviewId);
    await tx.update("reviews", reviewId, { rating: newRating });
    await tx.query(`UPDATE businesses SET rating_sum = rating_sum + $2 WHERE business_id = $1`,
      [old.businessId, newRating - old.rating]);                   // apply the difference
  });
}
```

Details that matter:

- **Atomic increments** (`SET review_count = review_count + 1`), not reading the average, computing a new one and writing it back, which loses updates when two reviews arrive at once (6.5).
- **Keep the sum and count, not the average.** An average can't be updated correctly for edits and deletions without knowing the count, and floating-point drift accumulates. A sum and a count can be adjusted exactly.
- **Edits and deletions** adjust the sum by the difference, or subtract the rating and decrement the count. Moderation removing a fake review does the same.
- **Reconciliation:** a nightly job recomputes the exact sum and count from the reviews table and fixes any drift from bugs.
- **Write contention isn't a problem** at a few reviews per second, even for the most popular businesses. If it were, as it is for check-ins or view counts, sharded counters (5.18) would spread the increments.
- If reviews and businesses are in different databases, update the aggregate asynchronously from a review event (consumed idempotently by review ID), accepting a few seconds of lag.

**Ranking by rating needs a smarter number than the raw average.** A business with one 5-star review has an average of 5.0, higher than one with 2,000 reviews averaging 4.7, but it shouldn't rank higher. A **Bayesian average** pulls businesses with few reviews toward the global mean:

```
score = (C × m + rating_sum) / (C + review_count)
```

where `m` is the mean rating across all businesses (say 3.8) and `C` is a confidence constant (say 20 reviews). The one-review business scores (20 × 3.8 + 5) / 21 ≈ 3.86; the 2,000-review business scores (20 × 3.8 + 9,400) / 2,020 ≈ 4.69. Display the plain average; rank by the adjusted one.

### Keeping the index current

When a business is created, moves, changes hours or closes, the change is committed to the businesses table. Change data capture streams it to an index updater that applies it to every search server's in-memory index (remove the old cell entry, insert the new one), usually within seconds. Each server also rebuilds from a full snapshot periodically (say nightly) to correct any drift, loading the new index beside the old one and swapping atomically. New businesses can be held in a pending state until verified, so spam listings don't appear in search.

## Evaluation

| Concern | Effect | Mitigation |
|---|---|---|
| Peak search load | 20,000+ searches/s | Stateless search servers with the full index in memory; add replicas; result caching by cell |
| Dense city, large radius | Too many candidates per query | Finer cell coverings, per-category indexes per cell, candidate caps |
| Sparse area | Too few results | Widen the radius stepwise and report it |
| Search server restart | Index must be rebuilt | Load from a snapshot file in the blob store (minutes); serve from other replicas meanwhile |
| Change stream lag | New or edited businesses late in search | Monitor lag; acceptable within minutes; direct business pages read the database or cache |
| Aggregates drift | Wrong rating shown | Nightly reconciliation from the reviews table |
| Fake reviews | Manipulated ratings | Moderation pipeline; removals adjust aggregates; ranking uses Bayesian averages |
| Database primary failure | Writes pause | Replicas and failover (6.7); search continues from the in-memory index |

## Distinctive Component

**The read-optimized spatial index with neighbor-aware radius search.** Because places rarely move, the whole geo index (about 5 GB of raw entries, 10–20 GB in memory, for 200 million businesses) is built ahead of time and held in memory on every search server. A query picks a cell size at least as large as the radius at the user's latitude, scans the user's cell and its eight computed neighbors, filters by exact distance and ranks. That turns a two-dimensional search into nine one-dimensional lookups with no misses at cell edges. Combined with aggregates maintained on write and caches keyed by rounded location, almost every request is served from memory.

## With More Time

- **Polygon search:** "businesses in this neighborhood" or "in the visible map area", using S2 region coverings.
- **Personalized ranking** using a user's history and preferences.
- **Multi-region deployment** with indexes per continent and data residency.
- **Review spam detection:** graph signals (reviewer networks), velocity, and text classifiers.
- **Map view:** clustering results at low zoom levels.
- **Business analytics** for owners (views, clicks, calls), counted asynchronously (11.25).

## Trade-offs

- **In-memory index on every server vs a database spatial query:** in memory is fastest and scales linearly with replicas, because the index is small. The cost is custom code and a change stream to keep it current. A database (PostGIS) is simpler at moderate scale.
- **Geohash vs quadtree:** geohash is simpler to store, cache and reason about. A quadtree adapts to density automatically. Either is fine for static places.
- **Aggregates on write vs computing on read:** O(1) reads at the cost of transactional updates and reconciliation.
- **Caching by rounded cell vs exact coordinates:** a usable hit rate at the cost of approximate candidate sets, corrected by recomputing exact distances.
- **Bayesian average for ranking vs raw average:** fairer ranking at the cost of a slightly opaque score, so the plain average is displayed.
- **Seconds-to-minutes freshness for listings:** a change stream instead of synchronous index updates keeps writes simple.

## Gotchas

- **Range queries on separate latitude and longitude indexes.** Each condition alone selects a band around the whole planet; the database touches millions of rows to return twenty. Use a spatial index (geohash, S2, quadtree or R-tree).
- **Searching a single geohash cell.** Users near a cell edge miss places just across it. Choose a cell at least as large as the radius, search it and its 8 computed neighbors, and filter by exact distance.
- **Recomputing average ratings on every read.** Hundreds of thousands of aggregate queries a second for numbers that change a few times a day. Maintain `review_count` and `rating_sum` on write with atomic increments, and reconcile periodically.
- **Assuming adjacent cells share a geohash prefix.**
- **Choosing precision from equator cell widths,** so at high latitudes the circle spills outside the 3 × 3 block.
- **Caching search results by raw coordinates,** giving a near-zero hit rate.
- **Ranking by raw average rating,** letting one 5-star review beat thousands of good ones.
- **Updating the average by read-modify-write,** losing concurrent reviews.

## Interview Questions

**Q (High): Why not put B-tree indexes on latitude and longitude and query a bounding box?**

Answer: Each index can narrow only one dimension, and each dimension alone matches a huge set: a 2 km latitude range is a band around the entire Earth, and a 2 km longitude range runs from pole to pole. The database scans one band and filters by the other, or intersects two huge bitmaps, so the work grows with the size of the bands, not with the handful of nearby results. A composite index sorted by latitude can't use the longitude condition within the range either. A spatial index (geohash or S2 cells, a quadtree, or an R-tree) keeps nearby points near each other in the index, so a query touches only the area around the user.

The trap: "Index `lat` and `lng` and let the query planner combine them": range queries on separate latitude and longitude indexes, which touch every business in two planet-sized bands.

**Q (High): A user stands right at the edge of a geohash cell. Do you miss nearby places?**

Answer: You do if you search only their cell, because the closest places may be just across the boundary. Pick a cell size at least as large as the radius (measured at the user's latitude, since cells narrow toward the poles), search the user's cell plus its 8 neighbors, which always contain the whole circle, then filter by exact haversine distance and rank. Neighbors are computed from cell bounds, because adjacent cells don't always share a prefix.

The trap: "Encode the user's location to a geohash and `WHERE geohash LIKE '9q8yy%'`": searching a single geohash cell misses the café across the edge; finding neighbors by matching prefixes misses cells that share none.

**Q (High): Which geospatial index would you use, and why?**

Answer: Places rarely move, so I want a read-optimized index built ahead of time. At this scale, 200 million businesses at about 24 bytes per index entry is about 5 GB raw, 10–20 GB in memory, so I'd keep a geohash- or S2-based index in memory on every search server, built from a snapshot and updated from a change stream. Each query is a handful of in-memory lookups, and throughput scales with replicas. A quadtree is a good alternative because it adapts to density. At smaller scale, PostGIS with a GiST index and replicas is simpler.

The trap: "Shard the geo index across 50 nodes by geohash prefix": sharding an index that fits in one server's memory, or choosing a structure designed for constantly moving points.

**Q (High): How do you show average ratings on every search result?**

Answer: Store `review_count` and `rating_sum` on the business row and update them in the same transaction that inserts, edits or deletes a review, using atomic increments. The average is `rating_sum / review_count`, read with the business from cache in O(1). A nightly job recomputes them from the reviews table to correct drift. Ranking uses a Bayesian average so businesses with very few reviews don't outrank well-established ones.

The trap: "`SELECT AVG(rating)` with an index on `business_id` is fast enough": recomputing average ratings on every read, 400,000 aggregate queries a second for numbers that change a few times a day.

**Q (High): How would you cache search results?**

Answer: Key the cache on a rounded location, a geohash cell of about 150 m to 1 km, plus radius bucket, category, filters and sort, so everyone in the same area searching for the same thing shares an entry. When serving from cache, recompute distances from the user's exact position and re-filter by radius. Use a TTL of minutes, and apply "open now" after the cache or include a time bucket in the key. Business details are cached separately by ID for hours and invalidated on change.

The trap: Caching by raw latitude and longitude, which gives almost no hits because every user's coordinates differ.

**Q (Medium): The 9-cell search in Manhattan returns 150,000 candidates. What do you do?**

Answer: Reduce the candidate set before distance filtering. Use finer cells that cover the circle more tightly (an S2 region covering at a mix of levels, or several smaller geohash cells), keep per-category sub-indexes within each cell so "coffee" scans only cafés, and cap candidates per cell by a precomputed quality order. A quadtree avoids the problem by splitting dense areas into small leaves. In sparse areas, do the opposite: widen the radius until there are enough results.

The trap: Using one fixed cell size everywhere, which is too coarse in cities and too fine in the countryside.

**Q (Medium): A place with one 5-star review ranks above one with 2,000 reviews averaging 4.7. How do you fix it?**

Answer: Rank by a Bayesian average: `(C × m + rating_sum) / (C + review_count)`, where `m` is the global mean rating and `C` is a confidence constant. With few reviews, the score stays near the global mean; with many, it approaches the business's own average. The one-review place scores about 3.86 and the established one about 4.69. Display the plain average, but rank with the adjusted score, combined with distance and relevance.

The trap: Ranking by raw average, which rewards businesses with very few reviews.

**Q (Medium): Two users submit reviews for the same business at the same moment. Could the aggregate be wrong?**

Answer: Not if the update is an atomic increment inside the review transaction: `UPDATE businesses SET review_count = review_count + 1, rating_sum = rating_sum + $rating`. The database serializes the row updates, and both are applied. It would be wrong with read-modify-write in application code (read the average, compute, write back), where one update overwrites the other. The unique constraint on `(business_id, user_id)` also stops a user reviewing twice through a retry.

The trap: Read-modify-write on the average, which loses one of the concurrent reviews.

**Q (Medium): A new restaurant opens. How quickly does it appear in search, and how?**

Answer: The owner creates the listing, which goes into the businesses table, perhaps pending verification. Once it's active, change data capture publishes the change, and an index updater adds it to every search server's in-memory index, usually within seconds. Its details are cached on first read. A periodic full rebuild from a snapshot corrects any updates the stream missed. Search is allowed to lag by minutes, while the business page itself reads from the database or cache directly.

The trap: Rebuilding the whole index on every change, or writing synchronously to every search server in the request.

**Q (Low): Would you shard the geo index?**

Answer: Not for size or throughput at this scale: 10–20 GB fits in memory on one server, so full replicas are simpler, and throughput scales by adding them. Sharding would make sense for much larger datasets or very large indexes per region, and then by geography (S2 cell ranges), with dense areas split further so one city isn't one hot shard. Searches near shard boundaries would query two shards.

The trap: Sharding by habit, adding scatter-gather and boundary cases to an index that fits on one machine.

**Q (Low): How do you implement "open now"?**

Answer: Store each business's hours in its local time with its IANA time zone, plus special dates like holidays. At query time, convert the current time to the business's time zone and check the schedule, handling hours past midnight. Apply it as a filter after candidate retrieval, or include a time bucket in cached results, since the answer changes over the day.

The trap: Comparing hours in the server's time zone, which is wrong for every business in a different one, or caching "open now" results for hours.

## Mid vs Senior vs Staff

- **Mid-level:** a spatial index (geohash or quadtree), radius search with neighbor cells, a cache and stored rating aggregates. Correct core mechanics.
- **Senior:** explains why one-dimensional indexes fail; sizes the index and decides to keep it in memory on every server; chooses precision from the radius; handles dense and sparse areas; designs caches keyed by rounded location; maintains aggregates with atomic updates and reconciliation; ranks with a Bayesian average.
- **Staff:** compares index families against the access pattern and operations (PostGIS at small scale, in-memory or search-engine indexes at large scale), plans index freshness through CDC with snapshot rebuilds, considers abuse (fake listings and reviews) as part of ranking quality, and explains how the design would change for polygons, map views or moving objects.

## Self-Assessment

- [ ] Explain why separate latitude and longitude indexes fail, in terms of bands around the Earth.
- [ ] Choose a geohash precision for a radius and explain why 9 cells cover the circle.
- [ ] Compare geohash, S2, quadtrees and R-trees for static places.
- [ ] Design a search result cache with a reusable key.
- [ ] Maintain rating aggregates on write, including edits, deletions and reconciliation.
- [ ] Compute a Bayesian average and explain why it ranks better than the raw average.

## Links

- **Reuses:** [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [5.18 Sharded counters](../phase-05-building-blocks/18-sharded-counters.md), [6.1 Data modeling](../phase-06-databases/01-data-modeling.md), [6.9 Geospatial indexing](../phase-06-databases/09-geospatial-indexing.md)
- **Next:** [11.13 Uber](13-uber.md)
