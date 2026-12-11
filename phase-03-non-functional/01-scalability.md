# 3.1 Scalability

## Quick Reference

| | |
|---|---|
| Vertical scaling | Bigger machine: more CPU, RAM, disk on the same node |
| Horizontal scaling | More machines, same size, sharing the load |
| Stateless service | Holds no per-user data between requests — any instance can handle any request |
| Scale cube | X-axis: clone everything. Y-axis: split by function/service. Z-axis: split by data (sharding) |

## What Is This?

Scalability is a system's ability to handle more load — more users, more data, more geography — by adding resources, without a redesign every time load grows. "Scalable" isn't a yes/no property; it's a question of *what* you can add (machines? bigger machines?) and what you get back (more throughput? lower latency? both?) for adding it.

## Why Does It Exist?

Every system eventually outgrows one machine, and the two ways to respond — make the machine bigger, or use more machines — have very different ceilings and failure characteristics. Scalability as a topic exists because "just add servers" is a real strategy but only works if the system was built so that adding a server actually helps — which requires state to live somewhere that multiple servers can share, not pinned to any one of them.

**Check yourself:** If you add a second app server behind a load balancer, but user sessions are stored in that first server's local memory, what breaks?

## How It Works

### Vertical vs horizontal scaling

**Vertical scaling** (scale up): replace a server with a more powerful one — more CPU, RAM, faster disk. Simple — no architecture change needed — but has a hard ceiling (the biggest machine money can buy) and no redundancy: it's still one machine, so it's still a single point of failure (3.2).

**Horizontal scaling** (scale out): add more machines of the same (or similar) size, splitting load across them. No hard ceiling in principle, and naturally gives redundancy — lose one of many machines, the others keep serving. But it requires the system to be designed for it: state can't live on just one of the machines, or requests landing on different machines get inconsistent results.

```mermaid
graph TB
  subgraph "Vertical"
    V1[Small server] -->|upgrade| V2[Bigger server]
  end
  subgraph "Horizontal"
    H1[Server] --> H2[Server + Server]
    H2 --> H3[Server + Server + Server]
  end
```

### Stateless services and where state goes

A **stateless** app server keeps no data between requests that matters to the next request — every request carries (or looks up) everything it needs. This is what makes horizontal scaling easy: any instance can handle any request, so a load balancer can distribute freely (5.3), and instances can be added or removed without coordinating who "owns" what.

State has to go *somewhere*, though — it doesn't disappear by making the app server stateless. It moves to:
- A shared **database** (5.5) — the default home for anything that must persist.
- A shared **cache** (5.10) — for data that's expensive to recompute but tolerates being stale or lost.
- The **client** itself — a session token or cookie the client re-sends, rather than the server remembering it.

The app tier being stateless doesn't mean the system has no state — it means the state lives in a place designed to be shared across instances, instead of pinned to whichever instance happened to handle an earlier request.

### Scaling for load, data size, and geography

Scaling isn't only about requests per second:

- **Load**: more concurrent requests — solved mainly by more (or bigger) app server instances, since they're typically the easy part to scale once stateless.
- **Data size**: more data than one database can hold or index efficiently — solved by partitioning/sharding (6.7) or moving cold data to cheaper storage tiers (3.8).
- **Geography**: users far from your servers pay real latency (2.1's round trips) — solved by multi-region deployment, CDNs (5.7), or geo-distributed databases, which is a different problem from "more of the same machine."

A design that only scales load (more app servers) while the database still holds everything on one instance in one region has not actually solved data-size or geography scaling — those are separate axes.

### The scale cube

A model for the three independent ways to scale:

- **X-axis**: run multiple identical copies of the whole system behind a load balancer (clone everything) — the simplest, what horizontal scaling usually means by default.
- **Y-axis**: split by function — separate services for separate responsibilities (e.g. an orders service and a search service instead of one monolith) — each can then scale independently based on its own load.
- **Z-axis**: split by data — shard the same logical dataset across multiple databases/instances by some key (e.g. user ID range), so no single instance holds all the data.

```mermaid
graph TB
  X[X-axis: clone the whole app, N times]
  Y[Y-axis: split into services by function]
  Z[Z-axis: split data by shard key]
```

Real systems combine all three: a sharded database (Z), behind several independently-scaled services (Y), each running multiple cloned instances (X).

### Coordination limits

Scaling isn't free past a point, because more instances often means more coordination between them — a distributed lock, a consensus protocol, a shared cache's invalidation traffic. Coordination work frequently grows faster than linearly with the number of nodes, which is why horizontal scaling has practical ceilings too, just further out than vertical scaling's. The goal of good distributed design is minimizing what needs coordinating at all (keeping as much work independent/shardable as possible), not assuming coordination overhead disappears just because the scaling is "horizontal."

**Check yourself:** A team doubles their app server count but their single Postgres instance is already at 90% CPU. Did they solve their scaling problem?

## Trade-offs

Vertical scaling is simpler to operate (no distributed-systems problems) but has a ceiling and no redundancy. Horizontal scaling has a much higher ceiling and gives redundancy for free, but demands statelessness (or careful state placement) and introduces coordination costs that grow with node count. Most real systems scale vertically for a while (it's cheap and simple) and switch to horizontal once the ceiling or the redundancy requirement forces the issue.

## Numbers to Know

See 4.4 for deriving server counts from load; there's no fixed number here beyond "the biggest single machine available" as vertical scaling's ceiling, which itself changes with hardware over time.

## Gotchas

- "Just add servers" while state still lives on them — adding stateless app server instances behind a load balancer only helps if nothing important is pinned to any specific instance.
- Scaling the app tier while the database is the actual bottleneck — app servers are usually the easiest thing to scale horizontally, which makes it tempting to scale them even when they weren't the constraint.
- Treating scalability as throughput only — a system that handles more requests/second but whose geography or data-size problems are untouched hasn't scaled in every dimension that matters.

**Check yourself:** Why does adding more stateless app servers not help if the thing actually running out of capacity is the database?

## Interview Questions

**Q (High): What has to be true about an app server for horizontal scaling to actually work?**

Answer: It has to be stateless with respect to anything that matters across requests — no per-user data held only in that instance's memory, no assumption that the same client always lands on the same instance. Whatever state exists has to live somewhere shared and reachable by every instance: a database, a shared cache, or round-tripped through the client itself. Without that, adding instances doesn't help, because a request landing on the "wrong" instance gets wrong or missing data.

The trap: assuming "stateless" means "the system has no state" — it means the *app tier* doesn't hold state locally; the state still exists, just relocated somewhere shareable.

**Q (High): A team scales their app tier from 5 to 50 instances but sees no latency improvement. What's the likely cause, and how would you check?**

Answer: The bottleneck is probably somewhere that didn't scale with the app tier — most commonly the database, which the 50 instances are now hammering with more concurrent connections and queries than it was already struggling to serve. Check database CPU, connection count against its pool/limit (2.7), and query latency directly; if those are saturated while app server CPU is low, the app tier was never the constraint and scaling it did nothing.

The trap: assuming more app servers always helps — it only helps if the app tier itself was the bottleneck; scaling the wrong tier wastes money and doesn't move the actual ceiling.

**Q (Medium): What are the three axes of the scale cube, and how do they differ?**

Answer: X-axis clones the entire system identically multiple times behind a load balancer — simplest, but every clone still needs all the data and does all the work types. Y-axis splits the system by function into separate services, letting each scale independently based on its own load profile. Z-axis splits the *data* itself across multiple instances by a shard key, so no single instance holds the whole dataset. Most production systems use all three together — sharded data, behind independently-scaled services, each cloned multiple times.

The trap: treating "horizontal scaling" as meaning only the X-axis (cloning) — splitting by function or by data are also horizontal scaling strategies, often necessary when cloning alone hits a data-size or responsibility-boundary limit.

**Q (Low): Why does coordination overhead put a practical ceiling on horizontal scaling, even though it has no hard ceiling in principle?**

Answer: As more nodes participate in a system, work that requires agreement between them — distributed locks, consensus, cache invalidation broadcasts — tends to grow faster than linearly with node count, since more nodes often means more pairs or more participants in each coordination round. Past some point, the overhead of keeping nodes coordinated can outweigh the throughput gained by adding them, which is why good distributed design minimizes what actually needs cross-node coordination rather than assuming horizontal scaling is free past vertical scaling's ceiling.

The trap: assuming horizontal scaling is linear just because it's not vertical — real systems hit diminishing returns if too much of the workload requires coordination between nodes.

## Self-Assessment

- [ ] I can explain precisely what "stateless" does and doesn't mean for an app server.
- [ ] I can name the three axes of the scale cube and give an example of each.
- [ ] I can identify, given a bottleneck description, whether scaling the app tier would actually help.

## Links

- **Builds on:** 2.7
- **Next:** 3.2
