# 9.7 Multi-Region Architecture

## Quick Reference

| | |
|---|---|
| Why go multi-region | Latency for users far from one region, surviving a region-wide outage, and data residency laws. Each reason leads to a different design |
| Active-passive | One region serves; another holds an asynchronously replicated copy and takes over on failover. Simple, no write conflicts, but failover loses recent writes and is rarely exercised |
| Active-active | Several regions serve traffic. Reads are easy; writes need a home region per user or tenant (one region owns their writes: no conflicts, residency for free), conflict resolution, or synchronous consensus that pays a cross-region round trip |
| Cells | Independent full copies of the stack, each serving a slice of customers, so a bad deploy or overload hits one cell instead of everyone |
| Biggest traps | Active-active writes with no conflict strategy; a "global" service that actually lives in one region; synchronous cross-region replication without counting the round trip on every write |

## What Is This?

A **region** is a geographic area with its own independent data centers: AWS `us-east-1`, GCP `europe-west1`. Within a region, **availability zones** are separate data centers a few kilometres apart, with round trips of a millisecond or two. Between regions, distances are hundreds to thousands of kilometres, with round trips of tens to hundreds of milliseconds.

A **multi-region architecture** runs the system in more than one region. The compute part is easy: deploy the same stateless services in several places. The hard part is **data**: where it lives, which region may write it, how copies are kept in step, and what happens when the link between regions breaks or a region disappears.

Most systems should start in **one region across several zones** (3.6), which survives individual data-center failures at a fraction of the cost. Multi-region is a deliberate step taken for a specific reason.

## Why Does It Exist?

Three different reasons, which lead to different designs:

1. **Latency.** Light in fiber covers about 200 km per millisecond. A user in Sydney talking to a server in Virginia pays about 200 ms of round trip before any processing, and a page that needs several sequential round trips (TLS setup, API calls) takes over a second. A CDN (5.7) fixes this for static content; dynamic reads and writes need servers and data closer to the user.
2. **Disaster recovery.** Whole regions do fail: power and cooling events, network failures, and cloud control-plane outages that take out a service across an entire region for hours (phase 12). If the business can't accept hours of downtime (RTO) or losing data (RPO), a second region is required (3.6).
3. **Data residency.** Laws and contracts may require that certain data, such as EU customers' personal data, or health and financial records in some countries, is stored and processed in a given jurisdiction. That's not about speed or uptime: it dictates where each customer's data may live.

The costs are significant: more infrastructure (often double or more), cross-region data transfer charges, more complex deploys and operations, and above all **consistency problems**, because no design can give local-latency writes, strong consistency and tolerance of region partitions at the same time (3.5's CAP and PACELC, applied across regions).

**Check yourself:** A product's users are all in North America, and the company wants a 99.99% availability target. Which of the three reasons applies, and which design does that point to?

## How It Works

### Active-passive

One region (primary) serves all traffic. A second region (secondary or standby) receives an **asynchronous** replica of the data and runs a smaller or idle copy of the services (the pilot-light and warm-standby tiers of 3.6). On disaster, traffic and the database leader move to the secondary.

```mermaid
graph LR
  U[All users]
  subgraph R1["Region A: primary"]
    S1[Services] --> D1[(DB leader)]
  end
  subgraph R2["Region B: standby"]
    S2[Services, scaled down] -.-> D2[(DB replica)]
  end
  U --> R1
  D1 -->|async replication, lag = RPO| D2
  U -.->|after failover| R2
```

Properties:

- **No write conflicts:** one region writes at a time.
- **Doesn't help latency** for users far from the primary.
- **Failover loses recent writes:** whatever hadn't replicated when the primary died (seconds of data, usually) is lost or must be reconciled later (6.7).
- **Failover is risky because it's rare.** The standby's capacity, configuration, secrets and runbooks drift unless failover is practised regularly. Many teams discover during a real disaster that the standby can't take full load.
- **Failover must not depend on the failed region:** DNS changes, deploy pipelines, secrets and the runbook itself must work when the primary is gone.

Active-passive is the right default when the goal is disaster recovery with a recovery time of minutes and some data loss is acceptable.

### Active-active

Several regions serve live traffic at the same time, typically each serving nearby users. Reads are straightforward: each region keeps a replica and serves reads locally. **Writes are the design problem.** There are three ways to handle them:

| Approach | How writes work | Cost |
|---|---|---|
| **Multi-leader with conflict resolution** | Every region accepts writes and replicates asynchronously to the others | Concurrent writes to the same record conflict and must be merged (7.10) |
| **Home region per record (partitioned writes)** | Each record (or user, or tenant) has one owning region; writes go there | Users far from their home region pay cross-region latency on writes; moving a user is a migration |
| **Synchronous consensus across regions** | A write commits when a quorum of regions agree (Spanner, CockroachDB, YugabyteDB multi-region) | Every write waits at least one cross-region round trip |

**Multi-leader writes need a conflict strategy decided up front.** Two regions update the same record within the replication lag (a user edits their profile on two devices routed to different regions, two regions sell the last ticket): when the writes meet, something must decide the result.

- **Last-writer-wins** by timestamp is easy and quietly loses one of the writes, with clock skew (7.3) sometimes picking the older one. Acceptable for data where losing an update is harmless (a "last seen" time).
- **Merge by data type:** counters that add, sets that union, CRDTs (7.10) for collaborative data. Correct when the data model fits.
- **Application resolution:** keep both versions and let the app or user decide (shopping carts merged, documents flagged).
- **Avoid conflicts entirely** for data that can't be merged: uniqueness (usernames, email addresses), inventory, balances, seat assignments. Two regions each checking "is this username free?" locally will both say yes. Such data needs a single writer (one region or a consensus-backed store), even if everything else is multi-leader.

**Synchronous replication across regions** gives strong consistency and no data loss on failover, but every write waits for a round trip to a quorum of regions (the nearest majority, so where replicas are placed matters), and often more than one: a write may need consensus messages plus a read of current state. With regions 60–250 ms apart, a write that took 5 ms in one region takes from about 70 ms to half a second, and a request with several sequential writes multiplies that. Spanner-style systems also tie availability to a quorum of regions. Use it where correctness justifies the latency (financial ledgers, global uniqueness, inventory), placing regions close together (several US regions rather than US and Asia) when you can, and keep everything else asynchronous.

### A home region per user or tenant

The most practical active-active design for many products: **partition data by owner, and give each owner a home region**.

- Each user, or each tenant for B2B, is assigned to a region at signup, usually the nearest or the one their residency rules require.
- All of their writes, and reads that need to be fresh, go to that region, which is the single leader for their data. There are no conflicts, because only one region writes each record.
- Other regions may hold read replicas of shared or public data (profiles, catalogs) for local reads.
- A **directory** maps user or tenant to region. It's small, read-heavy and cached everywhere; the region can also be embedded in the user's token (9.1) or in IDs (a region prefix), so most requests don't need a lookup at all.
- **Moving a user** (they relocate, or for rebalancing) is a deliberate migration: copy, catch up, briefly freeze writes, switch the directory entry, then clean up.
- **Data residency comes for free:** EU tenants are homed in EU regions and their data never needs to leave.

```mermaid
graph LR
  U1[User in Germany<br/>home: eu-west] --> E[Edge / global load balancer:<br/>nearest region]
  U2[User in Texas<br/>home: us-east] --> E
  E --> GW1[Gateway in eu-west]
  E --> GW2[Gateway in us-east]
  GW1 -->|home = eu-west: serve locally| EU[(eu-west data:<br/>EU users' records)]
  GW2 -->|home = us-east: serve locally| US[(us-east data:<br/>US users' records)]
  GW1 -.->|traveller whose home is us-east:<br/>forward writes| GW2
```

```typescript
// Gateway middleware: serve locally if this region owns the caller's data, otherwise forward.
const LOCAL_REGION = process.env.REGION!; // e.g. "eu-west"

async function routeToHomeRegion(req: Request, res: Response, next: () => void) {
  const home = req.auth.homeRegion ?? (await directory.homeRegionFor(req.auth.tenantId)); // claim first, cached lookup second
  if (home === LOCAL_REGION) return next();

  const readOnly = req.method === "GET" && !req.headers["x-require-fresh"];
  if (readOnly && replicaHasFreshEnough(req)) return next(); // serve from a local read replica when slight staleness is fine

  // Writes and fresh reads go to the owner region; one cross-region hop, but no conflicts.
  // The hop is authenticated (mTLS or a signed internal token, 9.1), and the target never re-forwards.
  return proxy(req, res, `https://api.${home}.internal.example.com`);
}
```

The cost: a user travelling far from home, or a team collaborating across continents in one tenant, pays cross-region latency on writes. For most products that's a small fraction of traffic and an acceptable trade.

### Routing users to regions

Several layers decide where a request goes (5.2):

- **GeoDNS and latency-based DNS:** the DNS answer depends on the resolver's location or measured latency. Simple and universal, but DNS caching makes changes slow (clients and resolvers keep records past their TTL), and the resolver's location isn't always the user's.
- **Anycast:** one IP address announced from many locations, so the network routes each user to the nearest point of presence. Global load balancers and CDNs use this, then forward to a healthy backend region, which allows failover in seconds without DNS changes.
- **Application-level routing:** the nearest edge or gateway forwards to the user's home region, as above. That's needed whenever "nearest" isn't the same as "owner".
- **Health-based failover:** health checks remove a failed region from DNS answers or from the global load balancer's backends. Check something meaningful (a synthetic request through the stack), and require several failing checks to avoid flapping.

### Failover between regions

Whichever model is used, regional failover needs a plan that has been tested:

- **Static stability:** the surviving regions must handle the extra load **without** needing to create resources during the event, because control planes (autoscaling, instance launches) are often impaired during large outages. Run with enough headroom in each region to absorb a failed region's share, for example three regions each at most about 66% utilized.
- **Decide who triggers it:** automatic failover reacts fast but can flap or fail over on a false alarm (and split brain, 7.4, if the old primary keeps accepting writes). Many teams automate detection and make the final promotion of a database a human decision, or require a quorum of independent health signals.
- **Fence the old primary:** once a new leader is promoted, the old one must stop accepting writes even if it comes back.
- **Know what's lost:** with asynchronous replication, RPO equals replication lag at the moment of failure. Monitor the lag continuously, and have a plan to reconcile writes that existed only in the failed region.
- **Failback** is a second migration, not a button: the old region must catch up before traffic returns.
- **Practise:** regular game days and region evacuation drills, so the runbook, capacity and tooling are known to work.

### "Global" services that live in one region

A common hidden weakness: the system is deployed in three regions, but something every region depends on runs in only one: the authentication service, the feature flag or config service, the service discovery control plane, the secrets manager, a "global" database for user accounts, the deploy pipeline, the CI system that would ship a fix, or a cloud provider's control plane for a "global" service.

When that one region fails, every region fails with it, or loses the ability to change anything. Large cloud outages have repeatedly shown this pattern, where services marketed as global depended on one region's control plane.

How to find and fix it:

- **Map dependencies,** including infrastructure and third-party services, and mark where each one physically runs.
- **Separate data planes from control planes:** a region should keep serving with cached config, cached keys (9.1's JWKS) and the last known flags if the control plane is unreachable. Changing things may be impossible during the outage; serving must not be.
- **Run critical shared services per region** with replicated data (auth, flags, discovery), or at least degrade gracefully when they're gone.
- **Test it:** block one region at the network level in a drill and see what breaks elsewhere.

### Cell-based architecture

Regions protect against a region failing; they don't protect against **your own changes**. A bad deploy, a poison message, a runaway customer or a corrupt config pushed to every region takes all of them down together. **Cells** limit that blast radius.

A **cell** is a complete, independent copy of the service stack (load balancers, services, databases, caches, queues) serving a fixed subset of customers. Cells share nothing at runtime. A thin **cell router** at the front maps each request to its cell, by customer or tenant ID.

```mermaid
graph TB
  R["Cell router:<br/>tenant → cell lookup, cached"]
  subgraph C1["Cell 1: tenants A–F"]
    s1[Services] --> d1[(Data)]
  end
  subgraph C2["Cell 2: tenants G–M"]
    s2[Services] --> d2[(Data)]
  end
  subgraph C3["Cell 3: tenants N–Z"]
    s3[Services] --> d3[(Data)]
  end
  R --> C1
  R --> C2
  R --> C3
```

What cells give:

- **Bounded blast radius:** a failure in one cell affects only its customers, for example 1/20th of them with 20 cells.
- **Safer deploys:** roll out cell by cell (9.6), with the first cell as a canary for the whole system.
- **Predictable scale:** each cell has a known maximum size that's been load-tested; growth means adding cells rather than making one system ever bigger.
- **Noisy neighbour isolation:** a heavy customer can be moved to its own cell.

What they cost:

- **The router must be extremely simple and reliable,** because it's shared by everything; it should do little more than a cached lookup.
- **Cross-cell features are hard:** anything that needs data from all customers (global search, analytics, a marketplace between tenants) needs a separate aggregation path.
- **Operating many copies:** more databases and deployments to manage, which requires strong automation.
- **Rebalancing:** moving a customer between cells is a data migration.

Cells and regions combine: each region contains several cells, or cells are placed in specific regions to serve as a customer's home region. AWS uses cell-based designs widely, and companies such as Slack and DoorDash have described moving to them to contain failures. A related idea, **shuffle sharding**, gives each customer a random combination of a few workers out of many, so a poison customer can only take down the few customers who share their exact combination.

**Check yourself:** Your system runs in three regions with a single-leader user database in `us-east`. Every region can serve reads locally. `us-east` goes down. What still works, and what doesn't?

## Trade-offs

| | Single region, multi-zone | Active-passive | Active-active, home region | Active-active, multi-leader | Active-active, synchronous |
|---|---|---|---|---|---|
| Survives region loss | No | Yes, after failover (minutes) | Partly: other regions' users unaffected; failed region's users need failover | Yes | Yes, if a quorum of regions survives |
| Write latency | Local | Local in primary; far for distant users | Local for most users | Local | Cross-region round trip on every write |
| Conflicts | None | None | None | Must be resolved | None |
| Data loss on region failure | n/a (zone failure: none with sync replication) | Replication lag | Home region's replication lag | Unreplicated writes in the failed region | None |
| Complexity and cost | Lowest | Medium; failover rarely exercised | Medium-high: directory, routing, migrations | High: conflict semantics in every data type | High: specialized database, latency budget |

Further trade-offs:

- **Latency vs consistency:** local writes require accepting asynchronous replication (stale reads elsewhere, possible conflicts or loss); strong consistency requires paying the round trip (PACELC's "else, latency or consistency").
- **Cost vs recovery:** standby capacity sits mostly idle; active-active uses all regions but each must keep headroom to absorb another's load.
- **Automatic vs manual failover:** automation reduces recovery time but risks failovers on false alarms and split brain; manual adds minutes but avoids acting on bad signals.
- **Cells vs simplicity:** cells shrink blast radius and make scale predictable, but add a router, cross-cell complexity and many copies to operate. They pay off at large scale or for strict availability targets.

## Numbers to Know

- Light in fiber: about 200 km per millisecond, so about 1 ms of round trip per 100 km of path.
- Round trips: between zones in a region, about 1–2 ms. Between regions, about 60–250 ms: US East to US West about 60–70 ms, US East to Western Europe about 70–90 ms, US to Asia-Pacific about 150–250 ms.
- Synchronous cross-region write: at least one round trip, so tens to hundreds of milliseconds per write, multiplied by the number of sequential writes per request.
- Asynchronous cross-region replication lag: typically under a second when healthy (managed global databases often quote around 1 second), but it can grow to minutes under load or during network trouble; that lag is the RPO.
- Headroom for static stability: with N regions sharing load equally, each must be able to run at N/(N−1) of its normal load. Three regions: each at most about 66% utilized normally.
- DNS-based failover: as slow as the TTL plus caches that ignore it (often minutes); anycast-based global load balancers: seconds.

## Gotchas

- **Active-active writes with no conflict strategy.** Two regions accept concurrent writes to the same record and replication silently resolves them, usually by last-writer-wins, losing data; uniqueness and inventory checks pass in both regions. Decide per data type: home-region ownership, merge semantics (CRDTs), or a single writer or consensus store for data that can't be merged.
- **A "global" service that actually lives in one region.** Auth, config, flags, discovery, secrets or a cloud control plane running in one region makes that region a single point of failure for all of them. Map dependencies, run critical shared services per region, keep data planes serving from cached state when the control plane is gone, and test by cutting a region off.
- **Synchronous cross-region replication without counting the round trip on every write.** 60–250 ms per round trip, often more than one per commit, multiplied by sequential writes per request, breaks latency budgets and throughput. Use synchronous replication only for data that needs it, keep those regions close, and keep everything else asynchronous or home-region based.
- **A standby that has never taken full production load,** whose capacity, config or secrets have drifted.
- **Failover tooling that depends on the failed region.**
- **No headroom,** so surviving regions collapse under the failed region's traffic.
- **Reading from a local replica right after a write that went to the home region,** so users don't see their own changes (6.7).
- **Cross-region data transfer costs** left out of the estimate.

**Check yourself:** A team plans active-active across `us-east` and `ap-southeast` with a strongly consistent database replicating synchronously between them. Checkout does four sequential writes. Estimate the added latency, and suggest an alternative.

## Interview Questions

**Q (High): Your system needs to survive a full region outage. How would you design it?**

Answer: Start from RTO and RPO. If minutes of downtime and seconds of data loss are acceptable, use active-passive: asynchronous replication to a second region, a warm standby with tested capacity, failover through a global load balancer or DNS, fencing of the old primary, and regular drills. If the target is near-zero downtime, run active-active with each region carrying live traffic and enough headroom to absorb a lost region without launching new resources. Either way, remove single-region dependencies (auth, config, secrets, deploy tooling), and make sure failover itself doesn't depend on the failed region.

The trap: "deploy the services in two regions behind a global load balancer". That misses the "global" service that actually lives in one region (auth, config, secrets, the deploy pipeline), which fails everything when that region goes.

**Q (High): How do you handle writes in an active-active multi-region system?**

Answer: Pick per data type. The simplest is a home region per user or tenant: each record has one owning region that takes its writes, the edge routes requests there, and other regions serve reads from replicas, so there are no conflicts. Where records truly must be written in several regions, use multi-leader replication with an explicit merge rule (CRDTs, commutative counters, application-level merging). For data that can't be merged, such as uniqueness, balances and inventory, use a single writer or a consensus store across regions and accept the round-trip latency.

The trap: "every region writes locally and the database replicates". That is active-active writes with no conflict strategy: the default last-writer-wins silently drops updates, and uniqueness checks pass in both regions.

**Q (High): What does synchronous cross-region replication cost, and when is it worth it?**

Answer: Every write waits for at least one cross-region round trip, tens to hundreds of milliseconds depending on distance, and often more than one for consensus. A request doing several sequential writes multiplies that, and throughput per key drops because each commit is slower. Availability also depends on a quorum of regions being reachable. It's worth it for data where losing an acknowledged write or a conflict is unacceptable, such as ledgers, global uniqueness or inventory, ideally with regions close together. Everything else should replicate asynchronously.

The trap: "use synchronous replication everywhere so we never lose data", without counting the round trip on every write or the sequential writes per request.

**Q (Medium): What is a home region, and how do requests get routed to it?**

Answer: The region that owns a user's or tenant's data and accepts their writes, chosen at signup by proximity or residency rules. Users reach the nearest edge through anycast or latency-based DNS; the gateway there reads the home region from a token claim or a cached directory and serves locally if it matches, or forwards writes and fresh reads to the home region. Other regions can serve slightly stale reads from replicas. Moving a user is a deliberate migration with a short write freeze. It gives local latency for most users, no conflicts, and data residency.

The trap: routing purely by the user's current location, so a travelling user's writes land in a region that doesn't own their data.

**Q (Medium): What's a cell-based architecture and why use one?**

Answer: The system is split into independent, complete copies of the stack, each serving a fixed subset of customers, with a thin router mapping customers to cells. Cells share nothing at runtime, so a bad deploy, poison input, overload or noisy customer affects only one cell's customers. Deploys roll out cell by cell, each cell has a tested maximum size so growth means adding cells, and heavy customers can be isolated. The costs are a router that must be extremely reliable, hard cross-cell features (global search, analytics), more infrastructure to operate, and migrations to rebalance.

The trap: thinking multiple regions already limit blast radius. A bad global deploy or config takes down every region at once; cells limit what your own changes can break.

**Q (Medium): Active-passive failover: what usually goes wrong?**

Answer: The standby hasn't been exercised, so it lacks capacity, has drifted config or expired secrets, or depends on something in the primary region. DNS-based failover is slow because of caching. Recent writes are lost because replication was asynchronous, and nobody planned reconciliation. The old primary comes back and accepts writes (split brain) because it wasn't fenced. Failback is attempted before the old region has caught up. Fix these with regular failover drills, static headroom, fencing, lag monitoring, anycast or load-balancer-based routing, and tooling independent of the primary region.

The trap: treating an untested standby as disaster recovery.

**Q (Low): How does data residency shape a multi-region design?**

Answer: It makes location a constraint on data, not just a performance choice. Assign each tenant or user a home region that satisfies their rules, store and process their personal data only there, and keep only non-personal or permitted data in global stores. Watch the side channels: logs, traces, backups, analytics exports, caches and support tools must also stay in-region or be scrubbed. Global features (search, analytics) need either per-region instances or aggregates that contain no personal data. The home-region pattern provides most of this naturally.

The trap: keeping the database in-region while logs, backups or analytics copy the same data to a central region.

## Self-Assessment

- [ ] Name the three reasons for going multi-region and the design each one leads to.
- [ ] Compare active-passive and active-active on latency, data loss, conflicts and cost.
- [ ] Choose a write strategy per data type: home region, merge, or consensus.
- [ ] Design home-region routing from edge to gateway to owner region.
- [ ] Find hidden single-region dependencies and make data planes statically stable.
- [ ] Explain cells, what they protect against that regions don't, and their costs.

## Links

- **Builds on:** [3.6 Fault tolerance and disaster recovery](../phase-03-non-functional/06-fault-tolerance-and-disaster-recovery.md), [5.2 DNS](../phase-05-building-blocks/02-dns.md), [6.7 Replication](../phase-06-databases/07-replication.md)
- **Next:** [9.8 Containers, serverless and autoscaling](08-containers-serverless-autoscaling.md)
