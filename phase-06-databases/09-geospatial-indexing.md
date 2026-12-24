# 6.9 Geospatial indexing

## Quick Reference

| | |
|---|---|
| The problem | "What's near this point?" is a two-dimensional question; an ordinary B-tree sorts in one dimension |
| Grid cells | Geohash, S2 and H3 map the map into cells with IDs; nearby points share or neighbor cells, so a 1D index on the cell ID answers proximity queries |
| Trees | Quadtrees split dense areas into smaller squares; R-trees (PostGIS's GiST index) group nearby shapes into bounding boxes |
| Static vs moving | Places: build an index once, cache it, update rarely. Moving drivers: keep current positions in memory, keyed by cell, updated every few seconds |
| Biggest trap | Searching only the user's own cell, which misses places just across the cell edge |

## What Is This?

A geospatial index answers questions about location: which restaurants are within 2 km of me, which drivers are closest to this pickup, which delivery zone contains this address. These queries come up in proximity services (Yelp), ride-hailing (Uber), food delivery and maps.

The common idea behind every approach is to divide the surface of the Earth into regions with identifiers, so a "near me" query becomes "look up the few regions around me, then check exact distances for the points inside them".

## Why Does It Exist?

Locations are two numbers, latitude and longitude, and nearness depends on both at once. A B-tree index (6.3) sorts by one value. So the obvious approach fails:

- An index on `latitude` alone finds everything in a horizontal band around the globe at the user's latitude: every place in that band, on every continent.
- An index on `longitude` alone finds a vertical band from pole to pole.
- Using both separate indexes means fetching both large bands and intersecting them. A composite index on `(latitude, longitude)` only narrows by the latitude range; the longitude condition is then checked on every row in the band, because after a range on the first column the second can't narrow the seek.

At 200 million places, each band holds millions of rows, for a query that should return twenty. A geospatial index makes nearby points close together in the index, so the query reads only the neighborhood.

**Check yourself:** A database has 100 million places and a composite B-tree index on `(lat, lng)`. A query asks for places within 1 km. Roughly what fraction of the index does it read, and why?

## How It Works

### Space-filling curves and geohash

The trick behind geohash (and S2) is a **space-filling curve**: a path that visits every cell of a grid, chosen so that cells close together on the path are usually close together on the map. Then each point gets a one-dimensional value (its position on the curve), and a B-tree on that value keeps nearby points mostly together.

**Geohash** builds the value by repeatedly halving the world:

1. Longitude range −180 to 180: is the point in the east half? Write 1, else 0. Halve the range.
2. Latitude range −90 to 90: north half? 1, else 0. Halve.
3. Alternate between longitude and latitude, producing interleaved bits.
4. Encode every 5 bits as a base-32 character.

The result is a string like `gcpvj0` for a point in central London. Each extra character divides the cell into 32 smaller cells, and every point in a cell shares that cell's string as a prefix. So "everything in cell `gcpvj`" is a prefix range on a B-tree index: `WHERE geohash LIKE 'gcpvj%'`, or an equality match on a stored fixed-length column.

| Length | Cell size (roughly, at the equator) |
|---|---|
| 4 | 39 km × 20 km |
| 5 | 4.9 km × 4.9 km |
| 6 | 1.2 km × 0.6 km |
| 7 | 153 m × 153 m |
| 8 | 38 m × 19 m |

**Choosing precision:** pick a cell size at least as large as the search radius. Then the circle around the user fits inside the 3 × 3 block of cells centered on the user's cell. For a 1 km search, length 5 (about 5 km cells) is safe; length 6 works when combined with neighbors and a radius under about 600 m.

**The edge problem.** Two points a meter apart can sit on opposite sides of a cell boundary and have different geohashes, sometimes with no common prefix at all (across the equator or the prime meridian). A user near the edge of their cell has nearby places in the neighboring cell. So a proximity search always queries the user's cell **and its 8 neighbors**, then filters every candidate by exact distance:

```mermaid
graph TD
  subgraph NB["Search the 3x3 block, not one cell"]
    A[NW] --- B[N] --- C[NE]
    D[W] --- E[User's cell] --- F[E]
    G[SW] --- H[S] --- I[SE]
  end
  E --> X[Then filter candidates by exact distance ≤ radius and sort]
```

Other geohash caveats: cells aren't square away from the equator (a degree of longitude shrinks with latitude, so cells get narrower toward the poles), and the curve has jumps where adjacent cells are far apart in the ordering, which is why neighbors are computed explicitly rather than by adjacent prefix ranges.

```typescript
import { encode, neighbors } from "./geohash";   // any geohash library

// Cell size at the equator in meters: [width (east-west), height (north-south)].
const CELL_M: Record<number, [number, number]> = { 4: [39_100, 19_500], 5: [4_890, 4_890], 6: [1_220, 610] };

function precisionFor(radiusM: number, lat: number): number {
  // The 3 × 3 block covers the circle only if the radius fits in one cell in both directions,
  // and cells get narrower east-west with latitude.
  for (const p of [6, 5, 4]) {
    const [w, h] = CELL_M[p];
    if (radiusM <= Math.min(w * Math.cos((lat * Math.PI) / 180), h)) return p;
  }
  throw new Error("radius too large for a 3 × 3 geohash search; use a coarser covering or PostGIS");
}

async function nearbyPlaces(lat: number, lng: number, radiusM: number, limit = 20) {
  const precision = precisionFor(radiusM, lat);
  const center = encode(lat, lng, precision);
  const cells = [center, ...neighbors(center)];          // 9 cells

  const { rows } = await db.query(
    `SELECT id, name, lat, lng FROM places WHERE geohash${precision} = ANY($1)`,
    [cells],                                              // B-tree index on each geohash column
  );

  return rows
    .map((p) => ({ ...p, distanceM: haversineM(lat, lng, p.lat, p.lng) }))
    .filter((p) => p.distanceM <= radiusM)               // cells are a superset: filter exactly
    .sort((a, b) => a.distanceM - b.distanceM)
    .slice(0, limit);
}

function haversineM(lat1: number, lng1: number, lat2: number, lng2: number): number {
  const R = 6_371_000, rad = Math.PI / 180;
  const dLat = (lat2 - lat1) * rad, dLng = (lng2 - lng1) * rad;
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(a));
}
```

Fixed-precision geohash has one more weakness: density varies wildly. A 5 km cell in Manhattan has thousands of restaurants; in the countryside, none. For "the 20 nearest" in a sparse area, the search has to widen to a coarser precision until enough results are found.

### Quadtrees

A **quadtree** adapts to density. Start with one square covering the area. When a square holds more than some threshold of points (say 100), split it into four equal quadrants, and repeat. Dense cities end up as deep trees with tiny squares; empty areas stay as large squares.

```mermaid
graph TD
  W[World] --> NW[NW]
  W --> NE[NE: dense, split]
  W --> SW[SW]
  W --> SE[SE]
  NE --> NE1[NE.NW]
  NE --> NE2[NE.NE: still dense, split]
  NE --> NE3[NE.SW]
  NE --> NE4[NE.SE]
  NE2 --> L1[...]
```

To find nearby places: descend to the leaf containing the user, then expand to neighboring leaves until enough results are found, filtering by exact distance. "The 20 nearest" works naturally, because leaves in sparse areas are large.

Quadtrees are usually built **in memory** on each search server from the places table, which works well for static data. 200 million places at about 100 bytes of indexed data each is around 20 GB, which fits in memory on one large server, and can be replicated across search servers and rebuilt nightly or updated incrementally as places are added.

They suit moving objects badly. A driver who moves must be removed from one leaf and inserted into another; leaves split and merge as drivers cluster and spread; and all of that needs locking against concurrent searches. With a million drivers updating every few seconds, constantly rebuilding or rebalancing the tree is a waste.

### R-trees and PostGIS

An **R-tree** groups nearby objects into bounding rectangles, groups those rectangles into larger ones, and so on, like a B-tree for rectangles. A search descends only into rectangles that overlap the query area. R-trees handle shapes as well as points (delivery zones, building outlines, routes), which grid cells can only approximate.

**PostGIS** (the Postgres extension) provides geometry and geography types, a GiST index that works as an R-tree, and functions such as `ST_DWithin` (within a distance) and the `<->` operator for nearest-neighbor ordering:

```sql
CREATE INDEX places_location_gist ON places USING gist (location);  -- location: geography(Point)

SELECT id, name, ST_Distance(location, $1::geography) AS meters
  FROM places
 WHERE ST_DWithin(location, $1::geography, 2000)      -- uses the index
 ORDER BY location <-> $1::geography                   -- k-nearest-neighbor ordering
 LIMIT 20;
```

For most products, PostGIS is the right first answer: it's correct at cell edges, handles polygons, and keeps location data transactional with everything else. It scales to hundreds of millions of rows on one machine and further with read replicas, since place data is read-heavy.

### S2 and H3

**S2** (from Google) projects the sphere onto the six faces of a cube and orders each face with a Hilbert curve, which keeps locality better than geohash's curve. Cells form a hierarchy of 31 levels, from a cube face down to about a square centimeter, and each cell has a 64-bit ID. Its **region coverer** approximates any circle or polygon with a small set of cells of mixed sizes, which become a handful of ID ranges to scan in an ordinary B-tree or key-value store. Cells are close to equal-area everywhere, avoiding geohash's distortion near the poles. MongoDB's `2dsphere` index is built on S2, and it's widely used in mapping and location services.

**H3** (from Uber) tiles the Earth with hexagons at 16 resolutions. Hexagons have one property squares don't: all six neighbors are the same distance from the center, so "cells within k steps" (a k-ring) approximates a circle well, and movement between cells is uniform in every direction. That makes H3 good for aggregating and analyzing by area: supply and demand per hexagon for surge pricing, delivery time by zone, heat maps. Hexagons don't subdivide exactly into seven children, so containment across resolutions is approximate. And a sphere can't be tiled by hexagons alone: each resolution has 12 pentagons, with five neighbors instead of six, which neighbor code must handle.

| | Geohash | Quadtree | R-tree (PostGIS) | S2 | H3 |
|---|---|---|---|---|---|
| Shape | Rectangles | Squares, adaptive | Bounding boxes | Near-squares on a sphere | Hexagons |
| Adapts to density | No (fixed precision) | Yes | Yes | Covering uses mixed levels | No (fixed resolution) |
| Storage | String column + B-tree | Usually in memory | GiST index in Postgres | 64-bit IDs in any store | 64-bit IDs in any store |
| Best at | Simple proximity in any database or Redis | Static places, k-nearest | Shapes, polygons, exact queries | Covering arbitrary regions at scale | Aggregation, zones, movement analysis |

### Redis GEO

Redis stores locations in a sorted set, using a 52-bit geohash as each member's score. `GEOADD` adds or moves a member; `GEOSEARCH ... BYRADIUS` returns members within a radius (it checks the neighboring geohash areas and filters by distance internally). Because it's in memory and updates are one command, it's a common choice for **moving objects**: current driver or courier positions.

### Static places vs moving objects

The two workloads need different designs:

| | Static places (restaurants, stores) | Moving objects (drivers, couriers) |
|---|---|---|
| Size and change rate | Hundreds of millions; a few thousand changes a day | A million active; each updates every 3–5 seconds |
| Write load | Negligible | ~200,000–300,000 updates per second |
| Read pattern | Very read-heavy, cacheable | Read on every ride request; must be seconds-fresh |
| Index | PostGIS, or a geohash column with a B-tree, or an in-memory quadtree rebuilt periodically | In-memory: Redis GEO, or a map of cell ID → set of object IDs |
| Durability | The source of truth, in a database | Current position is ephemeral; history goes to a log or time-series store asynchronously |

For moving objects, the update path should be as cheap as possible:

```typescript
import * as h3 from "h3-js";

// In-memory cell index for live drivers: cell -> set of driver IDs, plus each driver's last cell.
const cellDrivers = new Map<string, Set<string>>();
const driverCell = new Map<string, string>();
const positions = new Map<string, { lat: number; lng: number; at: number }>();

function updateDriver(driverId: string, lat: number, lng: number) {
  const cell = h3.latLngToCell(lat, lng, 8);          // ~0.7 km² hexagons
  const prev = driverCell.get(driverId);
  if (prev !== cell) {                                // most pings stay in the same cell: no index change
    if (prev) cellDrivers.get(prev)?.delete(driverId);
    if (!cellDrivers.has(cell)) cellDrivers.set(cell, new Set());
    cellDrivers.get(cell)!.add(driverId);
    driverCell.set(driverId, cell);
  }
  positions.set(driverId, { lat, lng, at: Date.now() }); // exact position for distance ranking
}

function candidateDrivers(lat: number, lng: number, rings = 1): string[] {
  const cells = h3.gridDisk(h3.latLngToCell(lat, lng, 8), rings); // the cell and its neighbors
  return cells.flatMap((c) => [...(cellDrivers.get(c) ?? [])]);
}
```

Partition this by city or region so each instance holds a manageable set of drivers, replicate it for availability, and expire drivers who stop sending updates. Stored location history, needed for trips and billing, is written asynchronously to a durable store, not on the hot update path.

**Check yourself:** A ride app writes every driver ping (one million drivers, every 4 seconds) into a Postgres table with a GiST index, and queries it for each ride request. What breaks first, and what would you change?

## Trade-offs

- **Geohash vs PostGIS:** geohash works in any database or cache with a plain B-tree and is easy to shard by cell, but needs neighbor handling, fixed precision and exact-distance filtering in the application. PostGIS gives exact, edge-correct queries and polygons inside the database, with less control over sharding.
- **Grid cells vs quadtrees:** fixed grids are simple and update in constant time, which suits moving objects; quadtrees adapt to density, which suits static places and k-nearest queries, but are costly to keep updated.
- **S2 vs H3:** S2 is best for covering arbitrary regions with cell ranges and indexing at many scales; H3's hexagons are best for aggregating by area and uniform neighbor distances.
- **Precision:** finer cells mean fewer false candidates per cell but more cells to query for a given radius; coarser cells mean fewer lookups but more distance filtering. Pick cells about the size of the typical search radius.

## Numbers to Know

- 1 degree of latitude ≈ 111 km; 1 degree of longitude ≈ 111 km × cos(latitude), so about 79 km at 45°.
- Geohash: 5 characters ≈ 4.9 km cells, 6 ≈ 1.2 × 0.6 km, 7 ≈ 153 m.
- H3: resolution 7 ≈ 5 km² per hexagon, resolution 8 ≈ 0.7 km², resolution 9 ≈ 0.1 km².
- S2: 31 levels (0–30); level 30 cells are about 1 cm².
- Driver location updates: 1 million drivers every 4 seconds ≈ 250,000 updates per second.
- 200 million places at ~100 bytes each ≈ 20 GB: fits in memory for an in-memory index.

## Gotchas

- **Searching only the user's own geohash cell.** A user near the edge of their cell misses places a few meters away in the neighboring cell. Always query the cell and its 8 neighbors (or a covering of cells around the search circle), then filter by exact distance.
- **Rebuilding a quadtree constantly for millions of moving drivers.** Each move means a delete and an insert, with splits and merges and locking against readers. Use a fixed grid (geohash, H3 or S2 cells) in memory, where an update only changes the index when the driver crosses into a new cell.
- **Range queries on two separate B-tree indexes.** Indexes on latitude and longitude each return a band around the globe; intersecting them reads millions of rows to find a handful. Use a spatial index (GiST/R-tree, a geohash or S2 cell column) instead.
- **Treating cell membership as distance.** Cells are a coarse filter; corners of the 3 × 3 block are farther than the radius. Always filter and sort by actual distance.
- **Fixed precision in areas of very different density**: too many candidates downtown, none in the countryside. Widen the search adaptively or use a density-adaptive structure.
- **Euclidean distance on raw latitude and longitude**, which is wrong away from the equator; use haversine or a geography type.
- **Writing every location ping to the primary database** on the hot path.

**Check yourself:** A user is standing exactly on a geohash cell boundary, searching within 500 m. List the cells you query at precision 6 and explain why.

## Interview Questions

**Q (High): How would you find restaurants within 2 km of a user, out of 200 million?**

Answer: The places data is read-heavy and changes rarely, so build a spatial index once and serve it from replicas or memory. Simplest: PostGIS with a GiST index and `ST_DWithin(location, user_point, 2000)`, ordered by distance, with read replicas for scale. Without PostGIS: store a geohash per place (length 5, about 5 km cells), index it, query the user's cell and its 8 neighbors, then filter by exact haversine distance and sort. For "the 20 nearest" in areas of mixed density, an in-memory quadtree on the search servers adapts better. Cache results by cell for popular areas.

The trap: searching only the user's own geohash cell, which misses nearby places across the cell boundary.

**Q (High): Why not put B-tree indexes on latitude and longitude and query a bounding box?**

Answer: Each index sorts by one dimension. The latitude index returns every place in a horizontal band around the whole world, the longitude index every place in a vertical band from pole to pole, and intersecting them means reading millions of rows from each to return a handful. A composite `(lat, lng)` index narrows by the latitude range and then checks longitude for every row in the band. A spatial index (R-tree, or a space-filling curve such as geohash or S2) keeps points that are close in both dimensions close together in the index.

The trap: range queries on two separate B-tree indexes, which look reasonable and work in a small test dataset.

**Q (High): How would you track the locations of a million drivers updating every few seconds, and find the nearest ones to a rider?**

Answer: That's about 250,000 updates per second of ephemeral data, so keep current positions in memory, not in the primary database. Map each position to a fixed grid cell (geohash, S2 or H3), and maintain cell → set of drivers. Most updates stay within the same cell and only update the stored position; crossing a cell moves the driver between two sets. A rider's request looks up their cell and neighboring cells (a k-ring in H3), collects candidate drivers, ranks them by distance or estimated arrival time, and filters by availability. Redis GEO is a ready-made version. Partition by city, replicate for failover, expire drivers who stop pinging, and write location history to a durable log asynchronously.

The trap: rebuilding a quadtree constantly for millions of moving drivers, or writing every ping to a database with a spatial index.

**Q (Medium): What precision of geohash would you use, and what goes wrong at the edges?**

Answer: Pick a cell at least as large as the search radius, so the circle fits within the 3 × 3 block around the user's cell: for 1–2 km searches, length 5 (about 5 km); for a few hundred meters, length 6. At the edges, two nearby points can have completely different geohashes, because they're on opposite sides of a cell boundary, so the search must include all 8 neighboring cells and filter by exact distance. Cells also narrow toward the poles, so the same precision means different widths at different latitudes.

The trap: assuming a shared prefix means nearby and a different prefix means far, which is false at every boundary.

**Q (Medium): When would you choose H3 or S2 over geohash?**

Answer: S2 when you need to cover arbitrary regions (a circle, a city polygon, a delivery zone) with a small set of cells of mixed sizes, turned into ID ranges for a B-tree or key-value store, with near-equal cell areas anywhere on Earth. H3 when you aggregate or analyze by area: hexagons have equidistant neighbors, so k-rings approximate circles well and flows between cells are uniform, which is why Uber uses it for supply, demand and surge pricing per zone. Geohash is fine for simple proximity searches and has the most library and database support.

The trap: picking by brand name without saying which property (covering, equal area, hexagonal neighbors) the design needs.

**Q (Medium): How does a quadtree handle areas of very different density, and when is it a poor fit?**

Answer: It splits any square holding more than a threshold of points into four, recursively, so dense downtown areas end up as many small leaves and sparse rural areas as a few big ones. Each leaf holds a manageable number of points, and a "nearest 20" search expands outward through neighboring leaves until it has enough. It's a poor fit for data that moves constantly: every move is a delete and insert, possibly causing splits and merges, all synchronized with concurrent searches. It's best for static data built in memory and refreshed periodically.

The trap: proposing a quadtree for both restaurants and drivers without separating static from moving data.

**Q (Low): How does Redis GEO work, and what is it good for?**

Answer: It's a sorted set where each member's score is a 52-bit geohash of its position. `GEOADD` sets or moves a member's position in O(log N); `GEOSEARCH` by radius or box checks the relevant geohash ranges, including neighbors, and filters by distance. Because updates are cheap and everything is in memory, it suits current positions of moving objects within a city-sized set. Its limits are memory, durability (it's a cache of current state, not history), and a single sorted set living on one node, so large deployments shard by region.

The trap: using it as the durable store for location history.

## Self-Assessment

- [ ] Explain why separate latitude and longitude indexes can't answer proximity queries efficiently.
- [ ] Describe how geohash encodes a point, choose a precision for a radius, and explain the 3 × 3 neighbor search.
- [ ] Describe how a quadtree adapts to density and why it's a poor fit for moving objects.
- [ ] Compare geohash, quadtrees, R-trees (PostGIS), S2 and H3, with a use case for each.
- [ ] Design separate paths for static places and moving drivers, with numbers for each.

## Links

- **Builds on:** [6.3 Indexing](03-indexing.md)
- **Deeper in:** [6.8 Sharding and partitioning](08-sharding-and-partitioning.md), [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md)
- **Used in:** [11.12 Yelp (proximity service)](../phase-11-design-problems/12-yelp.md), [11.13 Uber](../phase-11-design-problems/13-uber.md), [11.14 Food delivery](../phase-11-design-problems/14-food-delivery.md), [11.22 Google Maps](../phase-11-design-problems/22-google-maps.md)
- **Next:** [6.10 OLTP vs OLAP](10-oltp-vs-olap.md)
