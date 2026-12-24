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

**Sticky sessions** (the load balancer pins each client to one instance) are the usual shortcut for keeping in-memory sessions. They work until that instance dies or is redeployed, when every user pinned to it loses their session. They also stop the load from spreading evenly, because a busy client stays on its instance. They put off moving the state; they don't remove the need to.

### Scaling for load, data size, and geography

Scaling isn't only about requests per second:

- **Load**: more concurrent requests — solved mainly by more (or bigger) app server instances, since they're typically the easy part to scale once stateless.
- **Data size**: more data than one database can hold or index efficiently — solved by partitioning/sharding (6.8) or moving cold data to cheaper storage tiers (3.8).
- **Geography**: users far from your servers pay real latency (2.1's round trips) — solved by multi-region deployment, CDNs (5.7), or geo-distributed databases, which is a different problem from "more of the same machine." Serving reads nearby is the easy half. Accepting writes in several regions means two regions can update the same record concurrently, so you need a conflict strategy, and data residency rules may decide where some users' data is allowed to live (9.7).

A design that only scales load (more app servers) while the database still holds everything on one instance in one region has not actually solved data-size or geography scaling — those are separate axes.

### The scale cube

A model for the three independent ways to scale:

- **X-axis**: run multiple identical copies of the whole system behind a load balancer (clone everything) — the simplest, what horizontal scaling usually means by default.
- **Y-axis**: split by function — separate services for separate responsibilities (e.g. an orders service and a search service instead of one monolith) — each can then scale independently based on its own load.
- **Z-axis**: split by data — shard the same logical dataset across multiple databases/instances by some key (e.g. user ID range), so no single instance holds all the data.

Real systems combine all three: a sharded database (Z), behind several independently-scaled services (Y), each running multiple cloned instances (X).

### Coordination limits

Scaling isn't free past a point, because more instances often means more coordination between them — a distributed lock, a consensus protocol, a shared cache's invalidation traffic. Coordination work frequently grows faster than linearly with the number of nodes, which is why horizontal scaling has practical ceilings too, just further out than vertical scaling's. The goal of good distributed design is minimizing what needs coordinating at all (keeping as much work independent/shardable as possible), not assuming coordination overhead disappears just because the scaling is "horizontal."

Two models make the ceiling concrete. **Amdahl's law**: if 5% of the work is serialized (it has to happen in one place, such as taking a global lock or writing to one primary), no number of machines can make the whole more than 20x faster. The **Universal Scalability Law** adds a second term for coordination between nodes (cache invalidation, consensus, cross-shard queries); with it, throughput doesn't just flatten as nodes are added, it can go *down*, because each new node adds more coordination work than it contributes. Both say the same thing in practice: shrink the serialized part and the cross-node chatter, and the fleet keeps scaling.

### Finding the bottleneck

Scaling work always starts by finding which tier hits its limit first, because scaling anything else does nothing. A typical order, as traffic grows on a simple web service:

| Symptom | Likely bottleneck | Usual next move |
|---|---|---|
| App servers at high CPU, database relaxed | App tier | Add stateless app servers behind the load balancer |
| Database CPU or I/O high, mostly reads | Database reads | Fix slow queries and indexes, then cache, then read replicas (10.1) |
| Database high on writes | Database writes | Batch, queue, then shard by the write key (10.2) |
| Connections refused at the database, CPU fine | Connection limits | Connection pooler (2.7) |
| Fine at average, falls over at peaks | Spiky load | Queue the work that can wait, autoscale, shed low-priority load (8.7) |
| Fast near the servers, slow for distant users | Geography | CDN, then regional deployments (9.7) |
| Queries slow as tables grow, traffic flat | Data size | Indexes, archiving cold data, then partitioning |

The way to find it is measurement, not guessing: per-tier latency and saturation (CPU, memory, connections, disk I/O, queue depth) under a realistic load test, read from the top of the request path down. 5.1 walks through these steps in order.

**Check yourself:** A team doubles their app server count but their single Postgres instance is already at 90% CPU. Did they solve their scaling problem?

## Trade-offs

Vertical scaling is simpler to operate (no distributed-systems problems) but has a ceiling and no redundancy. Horizontal scaling has a much higher ceiling and gives redundancy for free, but demands statelessness (or careful state placement) and introduces coordination costs that grow with node count. Most real systems scale vertically for a while (it's cheap and simple) and switch to horizontal once the ceiling or the redundancy requirement forces the issue.

## Gotchas

- "Just add servers" while state still lives on them — adding stateless app server instances behind a load balancer only helps if nothing important is pinned to any specific instance.
- Scaling the app tier while the database is the actual bottleneck — app servers are usually the easiest thing to scale horizontally, which makes it tempting to scale them even when they weren't the constraint.
- Treating scalability as throughput only — a system that handles more requests/second but whose geography or data-size problems are untouched hasn't scaled in every dimension that matters.

**Check yourself:** Why does adding more stateless app servers not help if the thing actually running out of capacity is the database?

## Interview Questions

**Q (High): What has to be true about an app server for horizontal scaling to actually work?**

Answer: It has to be stateless with respect to anything that matters across requests — no per-user data held only in that instance's memory, no assumption that the same client always lands on the same instance. Whatever state exists has to live somewhere shared and reachable by every instance: a database, a shared cache, or round-tripped through the client itself. Without that, adding instances doesn't help, because a request landing on the "wrong" instance gets wrong or missing data.

The trap: answering "turn on sticky sessions" so in-memory sessions keep working. Every user pinned to an instance loses their session when it crashes or is redeployed, and load stops spreading evenly. Adding servers only helps once the state lives off them.

**Q (High): A team scales their app tier from 5 to 50 instances but sees no latency improvement. What's the likely cause, and how would you check?**

Answer: The bottleneck is probably somewhere that didn't scale with the app tier — most commonly the database, which the 50 instances are now hammering with more concurrent connections and queries than it was already struggling to serve. Check database CPU, connection count against its pool/limit (2.7), and query latency directly; if those are saturated while app server CPU is low, the app tier was never the constraint and scaling it did nothing.

The trap: assuming more app servers always helps — it only helps if the app tier itself was the bottleneck; scaling the wrong tier wastes money and doesn't move the actual ceiling.

**Q (High): A team says their system "scales" because load tests show it handles 10x the requests per second. What else would you ask before agreeing?**

Answer: Throughput is one axis of three. Data size: does it still work when the dataset is 10x larger, or do queries that scan a table, indexes that no longer fit in memory, backups and schema migrations become the problem long before request rate does? Geography: can users on another continent get acceptable latency, and can the system serve them from a nearer region without conflicting writes? Then the shape of the load test: was it run with a realistic dataset and cache hit rate, at peak rather than average, and did latency (p99, not mean) stay within target, or did throughput rise while p99 tripled? A system scales when cost and latency stay acceptable as load, data and geography grow, and when it can keep growing without a redesign.

The trap: treating scalability as throughput only. A system can pass a 10x request load test and still fall over when the table grows or when users appear on another continent.

**Q (Medium): What are the three axes of the scale cube, and how do they differ?**

Answer: X-axis clones the entire system identically multiple times behind a load balancer — simplest, but every clone still needs all the data and does all the work types. Y-axis splits the system by function into separate services, letting each scale independently based on its own load profile. Z-axis splits the *data* itself across multiple instances by a shard key, so no single instance holds the whole dataset. Most production systems use all three together — sharded data, behind independently-scaled services, each cloned multiple times.

The trap: treating "horizontal scaling" as meaning only the X-axis (cloning) — splitting by function or by data are also horizontal scaling strategies, often necessary when cloning alone hits a data-size or responsibility-boundary limit.

**Q (Medium): When would you scale vertically before scaling horizontally?**

Answer: Whenever the bigger machine is still available and the component is hard to split. A relational database primary is the classic case: moving to a larger instance is a short maintenance window, while sharding changes every query, transaction and migration. Machines with 100+ cores and terabytes of RAM exist, so many products never need to shard their primary. Vertical scaling also suits early-stage systems where simplicity matters more than headroom. Its limits are a hard ceiling (the biggest machine on offer), a price that rises faster than capacity near the top, and the fact that one big machine is still one failure domain, so you need a replica for availability anyway. Stateless app servers are the opposite case: they're easy to scale out, so scale them horizontally from the start.

The trap: treating vertical scaling as unsophisticated. Buying a bigger database server to postpone sharding by two years is often the right call, as long as you know where the ceiling is.

**Q (Medium): You moved sessions from app-server memory into a single Redis instance. What did you just create, and what do you do about it?**

Answer: A shared single point of failure, and a hop on every request. Before, losing one app server logged out a slice of users; now, losing Redis logs out everyone and may fail every request that checks a session. Every request also pays a network round trip to read its session. Fixes: run the session store replicated across zones with automatic failover; size it for the full request rate, not the user count; or move the session into a signed cookie or token (JWT), so most requests need no lookup at all, at the cost of harder revocation. Decide what happens when the store is down: fail closed for checkout, maybe treat users as logged out for browsing. The same applies to the database, file storage and queues the state moved into. That's why the next steps on the scaling path (5.1) are caches, replicas and sharding: they scale the place the state went.

The trap: answering "the app tier is stateless now, so it scales" and stopping there. The state moved into one shared tier that every request depends on, and that tier is now the thing to scale and make redundant.

**Q (Low): Why does coordination overhead put a practical ceiling on horizontal scaling, even though it has no hard ceiling in principle?**

Answer: As more nodes participate in a system, work that requires agreement between them — distributed locks, consensus, cache invalidation broadcasts — tends to grow faster than linearly with node count, since more nodes often means more pairs or more participants in each coordination round. Past some point, the overhead of keeping nodes coordinated can outweigh the throughput gained by adding them, which is why good distributed design minimizes what actually needs cross-node coordination rather than assuming horizontal scaling is free past vertical scaling's ceiling.

The trap: assuming horizontal scaling is linear just because it's not vertical — real systems hit diminishing returns if too much of the workload requires coordination between nodes.

## Self-Assessment

- [ ] I can explain precisely what "stateless" does and doesn't mean for an app server.
- [ ] I can name the three axes of the scale cube and give an example of each.
- [ ] I can identify, given a bottleneck description, whether scaling the app tier would actually help.
- [ ] I can explain why sticky sessions are not a substitute for moving state off the app servers.
- [ ] I can use Amdahl's law to explain why a serialized step caps how far horizontal scaling goes.

## Links

- **Builds on:** [2.7 Threads, event loops and connection pools](../phase-02-fundamentals/07-threads-event-loops-connection-pools.md)
- **Next:** [3.2 Availability](02-availability.md)
