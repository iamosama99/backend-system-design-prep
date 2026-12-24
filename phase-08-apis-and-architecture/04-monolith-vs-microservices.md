# 8.4 Monolith vs Microservices

## Quick Reference

| | |
|---|---|
| Monolith and modular monolith | One deployable unit containing the whole application, scaled by running more copies. A modular monolith splits it inside into modules with enforced boundaries and owned data: the right default for most products and teams |
| Microservices | Many small services, each deployed independently and owning its own data, talking over the network. Buy team independence at the price of distributed-system problems |
| Distributed monolith | Services that must be changed and deployed together, share a database, or call each other in long synchronous chains. The costs of both, the benefits of neither |
| When to split | When many teams are blocked on each other in one codebase, or one part has very different scaling, reliability or release needs. Not because the product is new |
| Biggest traps | Microservices for a small team or early product; services sharing one database; long synchronous call chains (latency adds up, availability multiplies down) |

## What Is This?

Two ways to structure the code that runs a backend:

- A **monolith** is one application: one codebase (usually), one build, one deployable, one process type, typically one database. Inside, it may be well organized or a tangle; from the outside it's a single thing that is deployed as a whole. Running 50 copies behind a load balancer is still a monolith.
- **Microservices** split the application into separately deployed services, each built around one business capability (orders, payments, catalog), each owning its own data, and each talking to the others over the network through APIs (8.2) or events (8.8).

Between them sits the **modular monolith**: a single deployable whose code is divided into modules with clear boundaries, where each module owns its tables and other modules may only use its public interface. It gives most of the structure of microservices without the network.

This is an organizational question as much as a technical one. Microservices are mainly a way to let many teams work and release independently.

## Why Does It Exist?

A monolith is the natural starting point and, for a long time, the best one: one codebase to understand, function calls instead of network calls, one database with real transactions, one thing to deploy and monitor.

The problems come with growth, mostly in the number of people:

- **Teams block each other.** With 200 engineers in one codebase, every deploy contains dozens of teams' changes. One team's bug rolls back everyone's release. Merge conflicts, slow test suites and release trains turn a one-line change into a week-long wait.
- **Everything scales together.** If image processing needs 40 CPU-heavy machines and the rest of the app needs 4, the monolith runs 40 copies of everything.
- **One failure takes down everything.** A memory leak in the reporting code crashes the process that also serves checkout.
- **One technology for everything.** The whole application shares one language, framework and dependency versions; upgrading means upgrading everything at once.

Microservices answer each of these by drawing hard boundaries: a team owns a service end to end, deploys it on its own schedule, scales it independently, and picks what suits it. They replace these problems with a different set, which the rest of this page is about.

**Check yourself:** Of the four problems above, which ones does a modular monolith fix, and which ones does it leave unsolved?

## How It Works

### The modular monolith

The goal is to get clean boundaries without paying for the network:

```
src/
  orders/
    index.ts        ← the module's public interface: the only thing other modules may import
    internal/       ← implementation, repositories, domain logic
    tables: orders, order_items        (only this module reads or writes them)
  payments/
    index.ts
    internal/
    tables: payments, refunds
  catalog/
    ...
```

Rules that make it work:

- **Modules talk only through public interfaces,** never by importing each other's internals. Tools enforce this in the build: dependency-cruiser or ESLint boundary rules in TypeScript, Packwerk at Shopify (which runs one of the best-known large modular monoliths), ArchUnit in Java.
- **Each module owns its tables.** Another module never joins against them or writes to them directly; it calls the owning module. This is the hardest rule and the most valuable, because shared tables are what makes a later split impossible.
- **Dependencies point one way,** with no cycles between modules.
- **Cross-module side effects** can use in-process events, so modules don't call each other for everything.

```typescript
// orders/index.ts: the public interface of the orders module.
export interface OrdersApi {
  placeOrder(cmd: PlaceOrder): Promise<OrderId>;
  getOrderSummary(id: OrderId): Promise<OrderSummary | null>;
}

// payments/internal/refunds.ts depends on the interface, not on orders' tables or classes.
export class RefundService {
  constructor(private readonly orders: OrdersApi) {}

  async refund(orderId: OrderId) {
    const order = await this.orders.getOrderSummary(orderId); // an in-process call today
    if (!order) throw new NotFound(orderId);
    // ...
  }
}
```

If the orders module is later extracted into a service, `OrdersApi` gets a second implementation that makes a gRPC call, and `RefundService` doesn't change. The difference is that the call can now fail, time out and be slow, so the caller needs timeouts, retries and a fallback (8.6). That's the real cost of the split, and it's why it's worth deferring until it pays.

### What microservices give

- **Independent deployment.** A team ships its service many times a day without coordinating with anyone, as long as it keeps its API compatible (8.1).
- **Team autonomy and ownership.** A team owns a service end to end: code, data, on-call, roadmap. Amazon's "two-pizza teams" and "you build it, you run it" are the organizational idea behind the architecture.
- **Independent scaling.** Scale the search service to 200 instances and the admin service to 2.
- **Fault isolation,** if designed for it: a crash in recommendations doesn't kill checkout, provided checkout doesn't wait on recommendations synchronously.
- **Technology fit.** The ML service can be in Python, the high-throughput router in Go.
- **Smaller codebases,** each understandable by one team.

### What microservices cost

- **Every call can fail.** An in-process call that always worked becomes a network call that can be slow, time out, or succeed on the server while the client sees a failure (2.5, 2.9). Every call needs timeouts, retries with backoff, idempotency and fallbacks (7.6, 8.6).
- **No transactions across services.** Placing an order that reserves stock and charges a card was one database transaction; now it's a saga with compensations (7.7), and in-between states are visible.
- **Queries across services are hard.** "Orders with their customer names, filtered by product category" was a join; now it's API composition or a read model built from events (8.8).
- **Latency adds up.** Each hop adds a network round trip, serialization and queuing, and the tail compounds (3.4).
- **Operations multiply.** Fifty services means fifty pipelines, dashboards, alerts and on-call rotations, plus service discovery (8.5), distributed tracing (9.5), centralized logging (5.16), and contract testing between services.
- **Debugging crosses boundaries.** A bug may span four services, three teams and a queue.
- **Data consistency becomes eventual.** Copies of data in other services lag behind the owner.

A small team pays all of these costs and gets almost none of the benefits, because its "independent teams" are the same five people.

### Finding service boundaries

Boundaries are the most important and least reversible decision. A wrong boundary means every feature changes two services in lockstep.

- **Split by business capability, not by technical layer.** Good: orders, payments, catalog, shipping, notifications. Bad: "the database service", "the validation service", "the frontend API service". Layer splits mean every feature touches every service.
- **Use bounded contexts** from domain-driven design: areas where a word has one consistent meaning. "Product" in the catalog (description, images) is a different model from "product" in inventory (stock count, warehouse), and each context should own its own model rather than sharing one giant `Product`.
- **Things that change together stay together.** If two components are always modified in the same pull request, they belong in one service.
- **Minimize chatty communication.** If service A needs 10 calls to B to handle one request, the boundary is in the wrong place.
- **Align with teams.** A service should be owned by one team; a team can own several services.
- **Start coarse.** It's far easier to split a service that's too big than to merge services that are too small. Many teams that started with very fine-grained "nanoservices" later merged them.

### A database per service

Each service owns its data store, and no other service reads or writes it directly. Others go through the owner's API or consume the owner's events.

Why it's non-negotiable: if the payments service reads the orders table directly, the orders team can't rename a column, change the schema or move to a different database without breaking payments. The services can no longer be deployed independently, which was the point of splitting them. A shared database also lets one service's heavy query or lock slow down every other service.

"Database per service" means separate ownership, not necessarily a separate database server: separate schemas with separate credentials on one cluster is a common, cheap starting point.

How the problems it creates get solved:

| Need | Approach |
|---|---|
| Read another service's data | Call its API; or keep a local, read-only copy updated from its events (8.8, 8.9) |
| Update data in several services atomically | Saga with compensations (7.7); outbox for reliable events (8.9) |
| Join across services | API composition in a gateway or BFF (5.4), or a read model built from events |
| Reporting across the business | Stream changes from every service into a data warehouse (6.10) |

### The distributed monolith

The worst outcome: the system is split into services, but they're still coupled, so you pay every cost of microservices and get none of the benefits. Signs:

- **Services must be deployed together,** in a set order, because an API change in one breaks another.
- **A shared database,** or services reading each other's tables.
- **Long synchronous call chains,** where one user request passes through five or six services in sequence.
- **Shared libraries containing business logic,** so a change requires redeploying every service that uses them.
- **Every feature changes several services,** owned by several teams.
- **One service down means the whole product is down.**

The synchronous-chain problem has simple arithmetic:

```mermaid
graph LR
  U[User request] --> A[API 99.9%] --> B[Orders 99.9%] --> C[Pricing 99.9%] --> D[Inventory 99.9%] --> E[Users 99.9%]
```

- **Availability multiplies down:** if the request needs all five and each is up 99.9% of the time independently, the request succeeds 0.999⁵ ≈ 99.5% of the time. That's about 3.6 hours of failure a month instead of 43 minutes. Ten services in series is about 99.0%.
- **Latency adds up:** five sequential hops at 20 ms each is 100 ms before any real work, and the p99 of the chain is worse than any single service's p99, because the request is slow whenever any hop is slow: with five hops, about 5% of requests (1 − 0.99⁵) hit at least one hop's p99 (3.4). Adding up the hops' p99s gives a pessimistic upper estimate, not the chain's p99, because all five are rarely slow at once.

Fixes: make calls in parallel where possible; replace synchronous calls with local copies of the data kept up to date by events, so a service can answer from its own store; make non-essential calls optional with fallbacks (8.6); and if two services can't function without each other, merge them.

### Conway's law

"Organizations which design systems are constrained to produce designs which are copies of the communication structures of these organizations" (Melvin Conway, 1968). In practice:

- Service boundaries end up matching team boundaries, whatever the architecture diagram says. Eric Raymond's restatement: if four groups work on a compiler, you get a four-pass compiler.
- A service owned by two teams becomes a coordination bottleneck. A team that owns pieces of five services is constantly blocked by other teams.
- The **inverse Conway manoeuvre:** design the team structure to match the architecture you want, and the architecture follows.

This is why "microservices for a team of five" fails: there's no team boundary for the service boundaries to follow, so the split only adds network calls.

### When to split, and how

Reasons that justify extracting a service:

- **Several teams are blocking each other** in one codebase: deploy queues, release coordination, ownership disputes. This is the main one.
- **A component has very different resource needs** (GPU inference, video transcoding) or **very different reliability needs** (payments must be isolated from experimental features).
- **A component has a different change rate** or compliance scope (PCI data in its own service shrinks what has to be audited).
- **A clear, stable boundary already exists** in the modular monolith, with little chatty traffic across it.

Reasons that don't:

- "It's best practice," "it scales better" (a stateless monolith scales horizontally fine, 5.1), or "we might need it later."
- An early product whose domain boundaries aren't known yet. Getting boundaries wrong in a monolith is a refactor; getting them wrong across services is a migration.

The usual path is the **strangler fig** pattern: put a routing layer (the gateway, 5.4) in front of the monolith, build or extract one capability as a service, route its traffic to the new service, move its data ownership (often via CDC during the transition, 8.9), and repeat. The monolith shrinks gradually; there's never a big-bang rewrite.

The move goes both ways. Amazon Prime Video published in 2023 that it moved an audio and video quality monitoring system from distributed serverless components to a single process, cutting its infrastructure cost by over 90%, because the components exchanged large amounts of data that was cheap in memory and expensive across the network.

**Check yourself:** Three services each read the `customers` table directly. The customers team wants to split `name` into `first_name` and `last_name`. What happens, and what should the architecture have been?

## Trade-offs

| | Monolith (modular) | Microservices |
|---|---|---|
| Team scaling | Fine to a few teams; coordination cost grows after that | Scales to many teams working independently |
| Deployment | One deploy for everything; simple but coupled | Independent per service; needs mature CI/CD |
| Consistency | Local ACID transactions | Sagas, eventual consistency, outbox |
| Latency | In-process calls (nanoseconds) | Network hops (milliseconds), tail compounds |
| Failure | One process: simple, but a crash takes everything | Isolated, if designed for it; partial failures everywhere |
| Scaling | Whole app scales together | Per service |
| Operations | One app to run and observe | Discovery, tracing, many pipelines and dashboards |
| Refactoring boundaries | A code change | A cross-team migration |

- **Start with a modular monolith** for a new product or a small organization: the cheapest way to learn the domain while keeping the option to split.
- **Move to microservices** as the number of teams grows and coordination becomes the bottleneck, starting with the boundaries that are clearest and most valuable to separate.
- **Coarse services ("macroservices") vs fine-grained:** fewer, larger services owned by one team each get most of the independence benefit with far fewer network hops and moving parts.

## Numbers to Know

- Availability in series: 0.999ⁿ. Five services ≈ 99.5% (about 3.6 hours of downtime a month); ten ≈ 99.0% (about 7.3 hours).
- In-process function call: nanoseconds. Same-datacenter network call: around 0.5 ms round trip before any work; realistically several milliseconds per hop with serialization, TLS and queuing.
- Team size: a team of about 5–10 engineers per service or group of services is the common guideline ("two-pizza teams").
- Prime Video's monitoring service: over 90% infrastructure cost reduction after consolidating into one process (2023).

## Gotchas

- **Microservices for a small team or an early product.** A handful of engineers pay for distributed transactions, network failures, tracing, service discovery and many pipelines, with no team coordination problem to solve, and the domain boundaries aren't known yet. Start with a modular monolith.
- **Services sharing one database.** Schema changes break other services, deploys stop being independent, and one service's load or locks slow the others. Each service owns its data; others use its API or its events.
- **Long chains of synchronous calls.** Latency adds up across hops and availability multiplies down (five services at 99.9% give about 99.5%). Call in parallel, keep local copies of data via events, make non-critical calls optional, or merge services that can't work without each other.
- **Splitting by technical layer** (a "data service", a "validation service"), so every feature touches every service.
- **Shared libraries with business logic,** which force coordinated redeploys.
- **Services owned by several teams,** or teams owning slivers of many services, against Conway's law.
- **A big-bang rewrite** instead of extracting one capability at a time.

**Check yourself:** A request passes through four services in sequence, each with a p99 of 100 ms. What fraction of requests hit at least one hop's p99, and why is the chain's p99 well above 100 ms but usually below the 400 ms you get by adding the p99s?

## Interview Questions

**Q (High): Should a new startup with eight engineers build microservices?**

Answer: No. Start with a modular monolith: one deployable, divided into modules by business capability, each owning its tables and exposing a public interface, with boundaries enforced in the build. The team gets local transactions, simple deploys, easy debugging and fast iteration while the domain is still being discovered. Microservices solve coordination between many teams; with eight engineers there's no such problem, only the costs: network failures, sagas, tracing, many pipelines. When the team grows and a boundary is clear, extract that module into a service; the clean module interface makes it a contained change.

The trap: microservices for a small team or an early product, as "best practice" or "for scale".

**Q (High): Why shouldn't two microservices share a database?**

Answer: It couples them at the schema: the owner can't rename a column, change a table or move to a different database without breaking the other service, so they can no longer be deployed independently, which was the reason to split them. It also hides the dependency (nothing in the API shows it), lets one service's heavy queries or locks degrade the other, and blurs who's responsible for the data's integrity. Instead, each service owns its data; others call its API, or keep a read-only local copy built from its events.

The trap: services sharing one database, then calling it microservices.

**Q (High): What is a distributed monolith, and how do you recognize one?**

Answer: A system split into services that are still tightly coupled: services must be deployed together or in order, they share a database or read each other's tables, one user request passes synchronously through a long chain of services, shared libraries carry business logic, and most features change several services owned by different teams. It has every cost of microservices (network calls, partial failures, operational overhead) and none of the benefits (independent deploys, fault isolation). Fixes are to redraw boundaries around business capabilities, give each service its own data, replace synchronous chains with events and local read models, or merge services that can't live apart.

The trap: measuring success by the number of services rather than by whether teams can deploy independently.

**Q (High): A user request calls five services in sequence. What problems do you expect?**

Answer: Latency adds up: five network hops plus each service's own work, and the chain's tail latency is worse than any single service's, because the request is slow whenever any hop is. Availability multiplies down: if each service is available 99.9% and all are required, the request succeeds about 99.5% of the time. A slow service at the end ties up threads and connections in all four upstream services, which can cascade. I'd parallelize independent calls, give each call a timeout from a propagated deadline, keep local copies of data the service needs (updated by events) so it doesn't have to call synchronously, make non-essential calls optional with fallbacks, and question whether some of these services should be one.

The trap: long chains of synchronous calls, treated as harmless because each service is individually fast and reliable.

**Q (Medium): How do you decide where service boundaries go?**

Answer: Around business capabilities and bounded contexts, not technical layers: orders, payments, catalog, each with its own model and data. Check that things that change together stay together, that handling a request doesn't need many calls across the boundary, and that each service can be owned by one team. Start coarse, because splitting a large service later is easier than merging small ones. In an existing system, the modules of a modular monolith with little traffic between them are the natural candidates.

The trap: splitting by technical layer, so every feature needs changes to every service.

**Q (Medium): How do you migrate a large monolith to services?**

Answer: Incrementally, with the strangler fig pattern. First, modularize inside the monolith so boundaries and data ownership are clear. Put a routing layer in front. Pick one capability with a clear boundary and high value from independence, build it as a service, and route its traffic there, keeping the old path as a fallback. Move data ownership: replicate with CDC during the transition, switch writes, then remove the monolith's copy. Repeat one capability at a time, while still shipping features. Never a big-bang rewrite.

The trap: a big-bang rewrite that freezes features for a year and ships with the same boundary mistakes.

**Q (Medium): What does Conway's law mean for architecture?**

Answer: Systems end up mirroring the communication structure of the organization that builds them. Service boundaries drift towards team boundaries; a service owned by two teams becomes a coordination point, and a team that owns slices of many services is blocked constantly. So service boundaries should match team ownership, and the inverse Conway manoeuvre, organizing teams around the architecture you want, is a real design tool. It also explains why microservices don't help a single small team: there are no team boundaries for the services to follow.

The trap: designing service boundaries without considering who will own and change them.

**Q (Low): A query needs data from three services: orders with customer names and product categories. How do you serve it?**

Answer: Either API composition, where a gateway or BFF calls the three services in parallel and joins in memory (fine for a page of results, bad for large filtered queries), or a read model: a service that consumes events from orders, customers and catalog and maintains a denormalized table or search index shaped for this query, accepting that it lags slightly (8.8). For business-wide reporting, stream all services' changes into a warehouse. Reading the other services' tables directly isn't an option.

The trap: joining across services' databases directly.

## Self-Assessment

- [ ] Explain what a modular monolith is and how module boundaries are enforced.
- [ ] List what microservices give and what they cost, and say when the trade is worth it.
- [ ] Find service boundaries by business capability and bounded context.
- [ ] Explain why each service owns its data, and how cross-service reads, writes and reports work without sharing.
- [ ] Recognize a distributed monolith, and compute the latency and availability of a synchronous chain.
- [ ] Plan a strangler-fig migration from a monolith.

## Links

- **Builds on:** [5.4 API gateway](../phase-05-building-blocks/04-api-gateway.md)
- **Deeper in:** [8.5 Service discovery and service mesh](05-service-discovery-and-mesh.md)
- **Next:** [8.5 Service discovery and service mesh](05-service-discovery-and-mesh.md)
