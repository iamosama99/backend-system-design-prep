# 5.1 From one server to millions

## Quick Reference

| | |
|---|---|
| The idea | Each building block exists to remove one specific bottleneck; add it when that bottleneck appears, not before |
| Typical order | One server → separate database → load balancer + stateless app servers → cache → CDN → read replicas → queues → sharding → multiple regions |
| How to justify a step | Name the bottleneck, the number that shows it, and what the new component costs |
| Biggest trap | Drawing the final, million-user architecture for a system with a thousand users |

## What Is This?

A map of how a typical web system grows, step by step, from a single machine to a multi-region deployment serving millions of users. Each step adds one building block (a load balancer, a cache, a queue, a shard), and each is triggered by a specific limit the previous design ran into. The rest of phase 5 covers each block in depth; this page shows where each one fits and why it appears in the order it does.

## Why Does It Exist?

Interviewers ask "how would this scale to 10x?" in almost every design round, and they're checking two things: whether you know the standard moves, and whether you know *why* each move is made. A candidate who adds Kafka, Redis, sharding and three regions to a system with 500 requests per second has shown they know the names, not the reasons. A candidate who says "peak writes reach 60,000 per second, beyond the thousands to tens of thousands a single Postgres primary handles, so this is where we'd partition, and here's the cost" has shown judgement.

The scaling path also gives you a default answer to "what would you do first?" Most systems hit the same bottlenecks in roughly the same order, because the cheapest fixes come first and the expensive, irreversible ones (sharding, multiple regions) come last.

**Check yourself:** Before reading on, list the components you'd expect a large web application to have. For each one, can you name the specific problem it solves?

## How It Works

### Stage 1: one server

Web server, application and database all run on one machine. This is the right design for a prototype or an internal tool with a few hundred users: one thing to deploy, one thing to back up, no network between components. A single modern server handles thousands of simple requests per second.

**Bottleneck that ends it:** the application and database compete for the same CPU and memory, and the machine is a single point of failure: one reboot takes everything down.

### Stage 2: separate the database

Move the database to its own server. Now each can be sized for its job (the database gets more memory and faster disks), and the web tier can be restarted or redeployed without touching the data. This is also the point to add a standby replica of the database with automatic failover, and backups: it adds no capacity, but the database is now the one component whose loss stops everything.

**Bottleneck that ends it:** the single web server runs out of CPU, or its downtime during deploys becomes unacceptable.

### Stage 3: load balancer and stateless app servers

Put a load balancer (5.3) in front of several app servers. For this to work, the app servers must be stateless (3.1): sessions move to a shared store or a signed token, uploaded files move to object storage (5.14). Any server can now handle any request, servers can be added or removed freely, and a dead server only loses its share of capacity. Watch the database connection count: each app server keeps its own pool, so ten servers with 50 connections each is 500 connections, and Postgres degrades well before its `max_connections` limit. A connection pooler such as PgBouncer in front of the database is usually needed at this stage.

```mermaid
graph LR
  U[Users] --> LB[Load balancer]
  LB --> A1[App server]
  LB --> A2[App server]
  LB --> A3[App server]
  A1 --> DB[(Database)]
  A2 --> DB
  A3 --> DB
```

**Bottleneck that ends it:** the app tier now scales out easily, so the load moves to the database. It's usually reads first: the same rows are fetched over and over.

### Stage 4: cache

Add a cache (5.10), usually Redis or Memcached, in front of the database for hot, read-heavy data: user profiles, product pages, session data, computed results. With a 90% hit rate, the database sees a tenth of the read traffic. This is usually the cheapest big win on the whole path, because most workloads read a small, hot subset of their data most of the time (4.4).

**Cost:** cached data can be stale, so you need an invalidation plan, and a cold or failed cache sends the full load back to the database.

### Stage 5: CDN

Move static assets (images, scripts, stylesheets, video) to a CDN (5.7). The CDN serves them from edge locations close to users, which cuts latency for distant users and removes most of the request count and bandwidth from your servers. For a media-heavy product, the CDN may serve over 90% of all bytes.

### Stage 6: read replicas

When the cache can't absorb enough reads (data too large or too varied to cache well, or queries too diverse), add read replicas (6.7): copies of the database that receive changes from the primary and serve reads. Writes still go to the primary.

**Cost:** replicas lag behind the primary, so a user who writes and then reads from a replica may not see their own change. Read-your-writes (2.8) has to be handled, for example by reading the user's own data from the primary for a short time after they write.

### Stage 7: queues and asynchronous work

Move work that doesn't need to finish before the response (sending email, resizing images, updating search indexes, recording analytics) onto a message queue (5.11) processed by background workers. Request latency drops, spikes are absorbed by the queue instead of overloading the database, and a slow downstream service no longer slows the user's request.

**Cost:** the work happens later, so the product must tolerate a delay, and consumers must handle duplicate deliveries (7.6).

### Stage 8: sharding

When writes or total data size exceed what one primary can handle (even after vertical scaling, caching and replicas), split the data across several databases by a shard key (6.8), such as user ID. Each shard holds part of the data and takes part of the writes.

**Cost:** this is the most expensive step on the path. Queries that span shards become scatter-gather, transactions across shards become hard (7.7), a bad shard key creates hot spots, and resharding later is a major project. That's why it comes late.

### Stage 9: multiple regions

Deploy the whole stack in more than one geographic region (9.7), for latency (serve users from a nearby region), disaster recovery (survive a regional outage) or data residency (keep EU data in the EU). DNS-based or anycast global load balancing (5.2) sends users to a region.

**Cost:** data has to replicate between regions, so you must decide which region owns each write and what happens to conflicting writes; cross-region round trips (50–150 ms) make synchronous replication expensive.

```mermaid
graph TB
  U[Users] --> DNS[GeoDNS / anycast]
  DNS --> CDN[CDN edge]
  CDN --> LB1[Region A load balancer]
  CDN --> LB2[Region B load balancer]
  LB1 --> APP1[Stateless app servers]
  APP1 --> C1[(Cache)]
  APP1 --> Q1[[Queue]] --> W1[Workers]
  APP1 --> S1[(Shard 1 primary + replicas)]
  APP1 --> S2[(Shard 2 primary + replicas)]
  LB2 --> APP2[Stateless app servers]
  APP2 --> C2[(Cache)]
  APP2 --> S3[(Region B replicas)]
  S1 -. replication .-> S3
```

**Check yourself:** A system's app servers are at 20% CPU and its database primary is at 90% CPU, mostly from reads of user profiles. Which two stages would you consider, and in which order?

### The bottleneck behind each step

| Step | Bottleneck it removes | Signal that shows the bottleneck | What it costs |
|---|---|---|---|
| Separate database | App and database fighting for one machine | CPU or memory contention on one host | One more server to run |
| Load balancer + stateless apps | One app server's capacity, and its single point of failure | App CPU high; deploys cause downtime | State must move out of app servers |
| Cache | Repeated reads of the same data | Database read load high on a small hot set | Staleness, invalidation, cold-start risk |
| CDN | Static bytes and distant users | Bandwidth bills; high latency far from the origin | Cache invalidation, cost per GB |
| Read replicas | Read volume the cache can't absorb | Primary busy with diverse reads | Replication lag, read-your-writes handling |
| Queue | Slow or spiky work on the request path | Long request latency; overload during spikes | Eventual completion, duplicate handling |
| Sharding | Write volume or data size beyond one primary | Primary write-bound; data no longer fits | Cross-shard queries, resharding, operational load |
| Multiple regions | Latency for distant users; regional outages | User latency by geography; DR requirements | Cross-region replication and conflicts |

### Where the other building blocks fit

Several blocks don't sit on this linear path but appear alongside it:

- **API gateway (5.4):** appears when there are several services behind one public API and they need shared authentication, rate limiting and routing.
- **Rate limiter (5.13):** appears when one client can hurt everyone else, whether by abuse or by a bug.
- **Blob store (5.14):** appears as soon as users upload files; it's usually part of making the app tier stateless.
- **Monitoring and logging (5.9, 5.16):** needed from the first production deploy; you can't find the next bottleneck without it.
- **Search (5.15):** appears when users need text search the main database can't serve efficiently.
- **Unique IDs (5.8):** become a question at the sharding step, when the database's auto-increment no longer gives globally unique keys.

## Trade-offs

Every step trades simplicity for capacity. A single server is trivial to reason about: one place for data, one log, no partial failures. Each step adds a network hop, a new failure mode and something else to operate. That's why the order matters: the early steps (separate database, stateless app servers, cache, CDN) give large gains for modest complexity and are reversible; the late steps (sharding, multiple regions) give the largest capacity but are expensive to build, hard to undo and change how every feature is written.

The opposite mistake is waiting too long on a step whose bottleneck is already visible. Sharding takes months; if the estimate (4.5) says writes will exceed one primary within a year, starting the design for it now is reasonable. The skill is matching each step to a measured or estimated bottleneck, with the expensive steps planned ahead of need rather than built ahead of need.

## Numbers to Know

Rough points where each step tends to appear (they vary widely with workload, so use them as defaults to adjust, not facts):

| Scale | Typical design |
|---|---|
| Up to ~1,000 requests per second | One or two app servers, one database, maybe a cache |
| ~1,000–10,000 requests per second | Load-balanced stateless app tier, cache, CDN, a few read replicas |
| ~10,000–100,000 requests per second | Heavy caching, queues for async work, a sharded or partitioned write path for the busiest data |
| Beyond that, or global users | Sharding broadly, multiple regions, dedicated services per domain |

A single Postgres primary on a large machine commonly handles thousands to tens of thousands of writes per second and several TB of data, which is further than most products ever need.

## Gotchas

- Jumping to the final architecture for a small system: drawing sharding, Kafka and multiple regions for a design with a few hundred requests per second. It signals that you're reciting a template, and every extra component is something you then have to defend under questioning.
- Adding a component without naming the bottleneck it removes: "add a cache" with no statement of what's being read repeatedly, or "add a queue" with nothing slow or spiky to move off the request path. Each addition should come with its reason and its cost.
- Scaling the tier that isn't the bottleneck, such as adding app servers while the database is saturated (3.1).
- Sharding before trying the cheaper steps: indexes, a bigger machine, caching and read replicas usually go a long way first.

**Check yourself:** For each component in your last design, could you say what would break, and at what load, if you removed it?

## Interview Questions

**Q (High): Your system has 2,000 daily users. The interviewer asks you to design it. Do you start with sharding and a cache?**

Answer: No. 2,000 daily users is a few requests per second at most. One app server (two for redundancy behind a load balancer) and one database with a standby replica cover it with lots of room to spare. Say that explicitly, then describe what you'd watch and what you'd add first as it grows: a cache when the database's read load climbs, read replicas next, sharding only if writes outgrow one primary. If the interviewer then says "now it's 50 million users", walk up the path, naming the bottleneck at each step.

The trap: jumping to the final architecture for a small system. A design that's sized for the stated scale, with a clear path to the next stage, shows more judgement than one that's sized for scale nobody asked for.

**Q (High): Walk me through how you'd scale a simple web app from one server to millions of users.**

Answer: Go in order and name the trigger for each step. Separate the database onto its own server when the two compete for resources. Add a load balancer and multiple stateless app servers when one app server isn't enough or its downtime matters; move sessions and files out of the app servers. Add a cache when the database is busy serving the same reads. Put static assets on a CDN. Add read replicas when reads outgrow what the cache absorbs, and handle read-your-writes. Move slow or deferrable work onto queues. Shard when writes or data size exceed one primary. Go multi-region for distant users, disaster recovery or data residency. For each, say what it costs: staleness, lag, operational complexity.

The trap: listing components without the bottleneck behind each one. The ordering and the reasons are what the question is really asking about.

**Q (High): You add a Redis cache to a design. The interviewer asks why. What makes a good answer?**

Answer: Name the specific reads being cached and the number that justifies it. For example: "The product page is read 50,000 times per second at peak, and 90% of views are for the top 1% of products, which is about 2 GB of data. Caching it takes the database from 50,000 to about 5,000 reads per second, which a primary with two replicas handles." Then the cost: "Prices change, so updates delete the cache entry; we accept a few seconds of staleness elsewhere; and we need to warm the cache after a restart so the database isn't hit with the full load."

The trap: adding a component without naming the bottleneck it removes. "Caching improves performance" is true of every system and so says nothing about this one.

**Q (Medium): Why does the cache usually come before read replicas on the scaling path?**

Answer: For a typical read-heavy workload, a cache gives a bigger gain for less cost. Most reads hit a small, hot subset of data, so a modest amount of memory absorbs most of them, and an in-memory lookup is far faster than a database query, even on a replica. A replica is a full copy of the database, with the same storage cost, and it only spreads the load rather than avoiding it. Replicas win when reads are too varied to cache well (ad-hoc queries, long-tail data, reports) or when the data must be fresher than the cache can guarantee. In practice large systems use both.

The trap: treating the order as a rule. If the workload has no hot set, such as an analytics dashboard where every query is different, replicas or a separate analytics store come first.

**Q (Medium): Why is sharding near the end of the path, even though it removes the biggest bottleneck?**

Answer: Because it's the most expensive change and the hardest to reverse. Every query must now know the shard key; queries that don't have it fan out to all shards; joins and transactions across shards stop being simple; a poor choice of key creates hot shards; and changing the shard count later means moving data while serving traffic. Before that, cheaper options usually buy a lot of headroom: indexes and query fixes, a larger machine, caching, read replicas, archiving old data and moving async work to queues. Shard when the write rate or data size of a single primary is genuinely the limit, and plan ahead if the estimate shows that coming.

The trap: sharding before trying the cheaper steps, because sharding sounds like what large systems do.

**Q (Medium): After adding read replicas, users complain that their profile edits "don't save". What's happening?**

Answer: Replication lag. The edit was written to the primary; the page that loads straight afterwards reads from a replica that hasn't received the change yet, so the user sees their old profile. The fix is read-your-writes for the user's own data: read from the primary for a short window after a write, or track the position of the user's last write and only read from a replica that has caught up to it. Other users' reads can stay on replicas.

The trap: assuming adding replicas is free. Every step on the path has a cost, and for replicas it's lag that users notice.

**Q (Medium): When would you move work onto a queue, and when shouldn't you?**

Answer: Move work onto a queue when the user doesn't need its result before the response: sending a confirmation email, generating thumbnails, updating a search index, fanning out notifications. The request returns sooner, spikes are absorbed by the queue rather than hitting downstream systems all at once, and a slow downstream service doesn't slow the user. Don't use a queue when the caller needs the answer to continue, such as checking whether a payment was authorized before showing "order placed"; that would just add latency and a polling step.

The trap: putting a queue in front of everything "for decoupling". A queue on a path where the caller waits for the result makes the system slower and harder to debug.

**Q (Low): When does going multi-region become worth its cost?**

Answer: When one of three requirements appears: latency for users far from your one region (a 150 ms round trip on every request is noticeable for interactive products), an availability or disaster-recovery target that one region can't meet, or a legal requirement to keep certain users' data in a certain place. Before that, a CDN covers most of the latency problem for static content, and a warm standby in another region (3.6) covers disaster recovery more cheaply than serving live traffic from two regions.

The trap: going active-active across regions without a plan for writes. Once two regions accept writes to the same data, you need either a home region per user or a conflict-resolution strategy, and that's the expensive part.

## Self-Assessment

- [ ] List the steps on the scaling path in order, and name the bottleneck that triggers each one.
- [ ] For any component in a design, state the specific problem it removes, the number that shows the problem, and what the component costs.
- [ ] Explain why the cheap, reversible steps come before sharding and multiple regions.
- [ ] Size an initial design to the stated scale and describe what you'd add first as it grows.
- [ ] Place the API gateway, rate limiter, blob store, search and monitoring on the path.

## Links

- **Builds on:** [3.1 Scalability](../phase-03-non-functional/01-scalability.md), [4.5 Worked examples](../phase-04-estimation/05-worked-examples.md)
- **Next:** [5.2 DNS](02-dns.md)
