# 8.2 REST vs gRPC vs GraphQL

## Quick Reference

| | |
|---|---|
| REST | Resources over HTTP with JSON. Universal, cacheable by any HTTP cache, easy to debug. The default for public APIs |
| gRPC | Typed RPC over HTTP/2 with Protobuf. Compact, fast, generated clients, deadlines and streaming built in. The default for internal service-to-service calls |
| GraphQL | One endpoint; the client asks for exactly the fields it needs across related objects. Suits varied clients and screens that combine many entities |
| Choose per boundary | Public API: REST. Between internal services: gRPC. Web and mobile backends with many screens: GraphQL or a backend-for-frontend |
| Biggest traps | GraphQL with no depth or cost limits; gRPC straight from browsers; "GraphQL is faster" (it moves work to the server, it doesn't remove it) |

## What Is This?

Three common ways for one program to call another over a network:

- **REST** (8.1): the API is a set of resources with URLs, acted on with HTTP methods, usually exchanging JSON.
- **gRPC:** the API is a set of typed functions defined in a `.proto` file. Calls are sent as Protocol Buffers (a compact binary format, 2.6) over HTTP/2, and code generators produce client and server stubs in each language (2.5).
- **GraphQL:** the API is a typed graph of objects described by a schema. The client sends a query naming exactly the fields and relationships it wants, and gets back JSON shaped like the query.

They aren't mutually exclusive. A typical large system uses all three: REST for its public API, gRPC between its internal services, and GraphQL (or a backend-for-frontend) in front of its web and mobile apps.

## Why Does It Exist?

Each was built to fix something the others do poorly.

**REST** reuses HTTP's semantics, so every language, proxy, browser and CDN already understands it. But a screen that shows an order with its customer, items and shipment may need four requests, each returning fields the screen doesn't use (over-fetching) and none returning everything it does (under-fetching). On a mobile connection with 200 ms round trips, four sequential requests are most of a second.

**gRPC** came from Google's internal RPC system (Stubby). Inside a data center, services make enormous numbers of calls to each other. JSON parsing and text headers waste CPU, hand-written HTTP clients drift from the server's real contract, and there's no standard way to pass deadlines or stream. gRPC gives a strict schema with generated code, a binary encoding, multiplexed connections, and streaming and deadlines as first-class features.

**GraphQL** came from Facebook's mobile apps. Many client versions and screens each needed different slices of the same data, and every new screen meant a new REST endpoint or more over-fetching. GraphQL lets the client describe the data a screen needs in one request, and the server assembles it.

**Check yourself:** A mobile home screen needs the user's name, their last 3 orders, and each order's first item's image. Count the REST requests with plain resource endpoints, then describe the GraphQL query.

## How It Works

### REST, briefly

Covered in 8.1. What matters for comparison: each resource has a URL, GET responses are cacheable by browsers, CDNs and proxies with standard headers (`Cache-Control`, `ETag`), status codes carry meaning to infrastructure, and any tool that speaks HTTP can call it (`curl`). The contract is usually documented with OpenAPI, from which clients can be generated, but nothing forces the server and the documentation to agree.

### gRPC

The contract is a Protobuf file:

```protobuf
syntax = "proto3";

service OrderService {
  rpc GetOrder(GetOrderRequest) returns (Order);                       // unary
  rpc ListOrders(ListOrdersRequest) returns (stream Order);            // server streaming
  rpc UploadEvents(stream Event) returns (UploadSummary);              // client streaming
  rpc Chat(stream ChatMessage) returns (stream ChatMessage);           // bidirectional
}

message GetOrderRequest { string order_id = 1; }
message Order {
  string id = 1;
  string customer_id = 2;
  int64 total_cents = 3;
  repeated LineItem items = 4;
}
```

Code generation produces a typed client, so a call looks like a local function and the compiler catches contract mismatches:

```typescript
// Generated client (for example with @grpc/grpc-js and ts-proto).
const deadline = new Date(Date.now() + 200); // this call must finish within 200 ms
const order = await orderClient.getOrder({ orderId: "ord_8f2k" }, { deadline });
```

What it gives:

- **Compact, fast encoding.** Protobuf messages carry field numbers instead of field names and binary numbers instead of text, so they're typically several times smaller than the equivalent JSON and cheaper to parse. At hundreds of thousands of internal calls per second, that's real CPU.
- **HTTP/2 multiplexing.** Many concurrent calls share one long-lived connection (2.3), with header compression.
- **Four call types.** Unary (request/response), server streaming, client streaming and bidirectional streaming, all over the same connection.
- **Deadlines.** The caller sets a deadline; it's sent to the server (as the `grpc-timeout` header), and a server that calls further services can pass the remaining time on (8.6).
- **Schema evolution rules.** Fields are identified by number, so adding fields and ignoring unknown ones is safe in both directions, as long as numbers are never reused (2.6).
- **Standard status codes** such as `DEADLINE_EXCEEDED`, `UNAVAILABLE`, `RESOURCE_EXHAUSTED`, which retry and circuit-breaker logic can act on.

What it costs:

- **No direct browser support.** Browser `fetch` doesn't give JavaScript control over HTTP/2 framing or access to trailers, which gRPC uses for status. Browsers need **gRPC-Web** through a translating proxy (Envoy), or the Connect protocol on a server that supports it. Either way, browsers get only unary and server-streaming calls, because `fetch` can't stream a request body.
- **Not human-readable.** You can't `curl` it and read the response; you need `grpcurl` and the schema or server reflection.
- **No HTTP caching.** Calls are POSTs to `/package.Service/Method`; CDNs and browser caches don't help.
- **Load balancing needs care.** Because a client keeps one HTTP/2 connection open and multiplexes everything over it, a connection-level (L4) load balancer sends all of one client's calls to one server. New servers get no traffic until clients reconnect. gRPC needs an L7 load balancer that balances per request, or client-side load balancing over the list of servers (5.3, 8.5).

### GraphQL

The server publishes a schema:

```graphql
type Query {
  me: User
  order(id: ID!): Order
}

type User {
  id: ID!
  name: String!
  orders(first: Int!, after: String): OrderConnection!
}

type Order {
  id: ID!
  total: Money!
  items: [LineItem!]!
  customer: User!
}
```

The client sends one query, usually as a POST to a single `/graphql` endpoint, and gets exactly that shape back:

```graphql
query HomeScreen {
  me {
    name
    orders(first: 3) {
      edges { node { id total { amount currency } items { product { imageUrl } } } }
    }
  }
}
```

On the server, each field has a **resolver**: a function that fetches that field's value given its parent. The engine walks the query, calling resolvers level by level. Mutations (writes) and subscriptions (real-time updates, usually over WebSockets, 8.3) use the same schema.

What it gives:

- **Exactly the data a screen needs, in one round trip.** No over-fetching, no chain of dependent requests from the client.
- **A typed, self-describing schema** that tooling uses for autocompletion, validation and generated client types.
- **Client independence.** New screens and new app versions can ask for different fields without a new endpoint. Fields are deprecated with `@deprecated` and their usage can be measured per field.
- **One graph over many services.** Federation (Apollo Federation, for example) lets each service own part of the schema while clients see one API.

What it costs is the rest of this section.

### GraphQL's N+1 problem and batching

Resolvers run per object. For the query above with 3 orders, each with several items, a naive implementation does:

1. 1 query for the user.
2. 1 query for the user's orders.
3. 1 query per order for its items (3 queries).
4. 1 query per item for its product (say 10 queries).

That's the **N+1 problem**: one query for a list, then one more per element, at each level of nesting. A request for 50 orders with 5 items each is hundreds of database or service calls. Nothing in the query looks expensive to the client.

The standard fix is a **DataLoader**: a per-request batching and caching layer. Resolvers call `loader.load(id)` instead of querying directly; the loader collects every ID requested in the same tick of the event loop, issues one batched query, and hands each resolver its result.

```typescript
import DataLoader from "dataloader";

// Create loaders per request, so cached results never leak between users.
function createLoaders(db: Db) {
  return {
    productById: new DataLoader<string, Product>(async (ids) => {
      const rows = await db.query(`SELECT * FROM products WHERE id = ANY($1)`, [ids]);
      const byId = new Map(rows.map((r: Product) => [r.id, r] as const));
      return ids.map((id) => byId.get(id) ?? new Error(`product ${id} not found`)); // same order as ids
    }),
  };
}

const resolvers = {
  LineItem: {
    // Called once per item, but every call in the same tick becomes one SELECT ... WHERE id = ANY(...)
    product: (item: LineItem, _args: unknown, ctx: Context) => ctx.loaders.productById.load(item.productId),
  },
};
```

With loaders, the query costs one batched call per level of nesting instead of one per object. It doesn't make the work small; it makes it proportional to the depth of the query rather than the number of objects.

### Protecting a GraphQL server

The flexibility that helps clients also lets one query ask for an enormous amount of work:

```graphql
query {
  users(first: 100) {
    friends(first: 100) {
      friends(first: 100) {
        friends(first: 100) { name }   # 100^4 = 100 million objects
      }
    }
  }
}
```

A REST API caps the cost of each endpoint by design. A GraphQL API must cap the cost of each query explicitly:

- **Depth limit:** reject queries nested deeper than, say, 7–10 levels.
- **Cost analysis before execution:** assign each field a cost, multiply list fields by their `first`/`last` argument, and reject queries above a budget. GitHub's GraphQL API works this way: each query has a calculated point cost against a budget of 5,000 points per hour per user, and a query may not request more than 500,000 nodes.
- **Require pagination arguments** on every list field, with a maximum.
- **Rate limit by cost, not by request count** (5.13): one GraphQL request can be a thousand times more expensive than another.
- **Persisted queries (an allowlist):** for your own apps, register the queries at build time and accept only their hashes in production. Arbitrary queries are then impossible, which removes most of the risk. Public GraphQL APIs can't do this and rely on cost limits.
- **Timeouts** on the whole request and on resolvers.
- **Consider disabling introspection** in production for private APIs, so the schema isn't advertised to attackers (it isn't a security boundary, just less exposure).

### Authorization per field

A REST endpoint has one place to check permissions. In GraphQL, a query can reach the same object through many paths: `order(id:)`, `me.orders`, `product.reviews.author.orders`. Checking access only at the top-level field leaves the nested paths open. A query for your own order's `customer { email }` can then walk on to another customer's data. Enforce authorization in the business layer that resolvers call (or on each type), keyed by the object being returned rather than by the path used to reach it. Mutations need the same checks as REST writes.

### Caching differences

| | REST | gRPC | GraphQL |
|---|---|---|---|
| HTTP caches (browser, CDN) | Yes: GET plus `Cache-Control` and `ETag` per URL | No: all calls are POST | Not by default: POST to one URL. Persisted queries sent as GET with a hash can be cached by a CDN |
| Client-side cache | Per URL | Application code | Normalized cache in the client (Apollo, Relay) keyed by type and ID, shared across queries |
| Server-side cache | Per resource or response | Per method, in application code | Per resolver or per object (DataLoader caches within one request; Redis across requests) |
| Partial invalidation | Per URL | n/a | Per object, but whole responses vary by query shape |

REST's advantage is that caching is free and standard: a public product page behind a CDN can serve millions of requests with no server work. GraphQL responses vary with every query's shape, so whole-response caching is rare; caching happens at the object level instead.

### Errors

REST and gRPC put the outcome in the status code. GraphQL usually returns **HTTP 200 with an `errors` array** alongside partial `data`, because one field can fail while others succeed. (The draft GraphQL-over-HTTP spec has servers answering `application/graphql-response+json` with 400 for queries that fail validation, but resolver errors are still 200.) Monitoring that counts 5xx responses therefore sees no errors at all during a GraphQL outage. Track GraphQL errors from the response body, per field and per resolver.

### Choosing per boundary

```mermaid
graph LR
  P[Partners and third parties] -->|REST + OpenAPI| GW[API gateway]
  B[Browser app] -->|GraphQL or BFF| GQL[GraphQL / BFF layer]
  M[Mobile app] -->|GraphQL or BFF| GQL
  GW -->|gRPC| S1[Orders service]
  GQL -->|gRPC| S1
  GQL -->|gRPC| S2[Users service]
  S1 -->|gRPC| S3[Inventory service]
  S1 -.->|events| K[[Kafka]]
```

| Boundary | Default | Why |
|---|---|---|
| Public API for third parties | REST | Everyone can call it, it's easy to document and debug, CDN caching works, and its cost per call is predictable |
| Between internal services | gRPC | Strict generated contracts, compact encoding, deadlines and streaming; you control both ends |
| Web and mobile apps with many screens | GraphQL, or a REST backend-for-frontend (5.4) | Each screen gets exactly its data in one round trip; client teams move without waiting for new endpoints |
| Browser to backend, simple app | REST | GraphQL's tooling and protection aren't worth it for a few screens |
| Streaming between services | gRPC streams | Built in, with flow control |
| Server pushing to browsers | SSE or WebSockets (8.3) | Neither REST nor plain gRPC does this from a browser |
| Fire-and-forget between services | Events on a queue or log (5.11, 5.12) | No API call at all; the receiver can be down |

**Check yourself:** Your public API is GraphQL, and a single customer's dashboard query takes the database to 100% CPU. What limits should have been in place, and which would have rejected the query before it ran?

## Trade-offs

- **REST:** simple, universal, cacheable, predictable cost per endpoint. Costs: over- and under-fetching, several round trips for composite screens, and a contract that's only as accurate as its documentation.
- **gRPC:** efficient, strongly typed, with streaming and deadlines. Costs: no browser support without a proxy, not human-readable, no HTTP caching, and connection-level load balancing doesn't work.
- **GraphQL:** flexible, one round trip per screen, a typed schema, per-field deprecation. Costs: server complexity (resolvers, loaders, cost limits), harder caching, errors hidden in 200 responses, and an open-ended query surface that must be protected. It moves the composition work from the client to the server; it doesn't make the work disappear.
- **GraphQL vs a backend-for-frontend:** a BFF (5.4) is a small REST service per client type that returns exactly what its screens need. It has REST's simplicity and caching, but each new screen needs server changes by whoever owns the BFF. GraphQL lets the client change without the server, at the cost of protecting an open query language.
- **One protocol everywhere vs per boundary:** one protocol is simpler to operate and staff; mixing them gets the right fit per boundary at the cost of more tooling, gateways and translation.

## Numbers to Know

- Protobuf payloads are typically several times smaller than the same data as JSON, and parse faster; the exact ratio depends on the data (numeric-heavy data gains most).
- Mobile round trip times: 50–300 ms. Saving three sequential requests saves a large share of a screen's load time.
- GitHub GraphQL API limits: 5,000 points per hour per user, and at most 500,000 nodes per query.
- Sensible GraphQL limits: depth 7–10, `first` capped at 100, a per-query cost budget, a request timeout of a few seconds.
- N+1 scale: a list of 50 objects with one nested lookup each is 51 calls without batching, 2 with a DataLoader.

## Gotchas

- **GraphQL with no depth or cost limits.** A single nested query can ask for millions of objects and overload the backend. Enforce depth limits, cost analysis before execution, required pagination with maximums, cost-based rate limits, and persisted queries for your own clients.
- **gRPC straight from browsers.** Browsers can't speak native gRPC; it needs gRPC-Web through a proxy or the Connect protocol, both limited to unary and server streaming. For browser clients, use REST, GraphQL, or gRPC-Web deliberately.
- **"GraphQL is faster."** It reduces client round trips and payload size, but the server still fetches every field, often with more database calls than a tailored endpoint would make. Without batching it's frequently slower on the server.
- **Ignoring N+1.** Resolvers that query per object turn one request into hundreds of queries. Use per-request DataLoaders.
- **Counting only HTTP 5xx for GraphQL.** Errors come back as 200 with an `errors` array; alert on those.
- **Authorization checked only on top-level fields,** so nested paths reach objects the caller may not see. Check access per object, in the layer resolvers call.
- **gRPC behind an L4 load balancer,** which pins each client to one server (fixes in 8.5).
- **Sharing DataLoaders across requests,** which leaks one user's cached data to another and ignores permission checks.

**Check yourself:** Your team proposes replacing every internal gRPC call with GraphQL "to have one API style". What would you lose, and what would you gain?

## Interview Questions

**Q (High): When would you choose REST, gRPC or GraphQL?**

Answer: Per boundary. A public API for third parties: REST, because anyone can call it, it's easy to document and debug, CDNs cache it, and each endpoint's cost is predictable. Internal service-to-service calls: gRPC, for generated typed contracts, compact Protobuf over multiplexed HTTP/2, built-in deadlines and streaming, since we control both ends. Web and mobile apps whose screens combine many entities: GraphQL, or a backend-for-frontend, so each screen gets exactly its data in one round trip and client teams can change queries without waiting for new endpoints. Many systems use all three.

The trap: picking one protocol for everything, or choosing by fashion rather than by who the client is.

**Q (High): What is the N+1 problem in GraphQL, and how do you fix it?**

Answer: Resolvers run per object. Fetching a list of N orders and each order's customer naively runs one query for the list and N more for the customers, and this repeats at every nested level, so one request can become hundreds of queries. The fix is per-request batching with a DataLoader: each resolver calls `load(id)`, the loader collects all IDs requested in the same tick and issues one `WHERE id IN (...)` query, then distributes the results. That makes the cost one query per level rather than per object. Loaders must be created per request so cached data doesn't leak across users.

The trap: assuming GraphQL fetches efficiently by itself because the client sent one request.

**Q (High): How do you stop a GraphQL API from being overloaded by expensive queries?**

Answer: Bound the cost of every query before executing it. Limit depth; require pagination arguments on lists with a maximum; compute a cost per query (multiplying list fields by their page size) and reject anything above a budget; rate limit clients by cost, not request count; set request and resolver timeouts. For our own web and mobile clients, use persisted queries: register queries at build time and accept only their hashes, so arbitrary queries can't run at all. GitHub's public API, for example, charges points per query against an hourly budget and caps nodes per query.

The trap: GraphQL with no depth or cost limits, so one nested query can request millions of objects.

**Q (High): Is GraphQL faster than REST?**

Answer: For the client, it can be: one round trip instead of several, and smaller payloads because only requested fields come back, which matters most on mobile networks. For the server, it isn't: the same data still has to be fetched, resolvers often make more calls than a purpose-built endpoint would, and query parsing, validation and cost analysis add overhead. GraphQL moves composition work from the client to the server. Whether that's a win depends on the round trips saved versus the server cost added, and on getting batching right.

The trap: "GraphQL is faster", which ignores that it moves the work to the server rather than removing it.

**Q (Medium): Why use gRPC between internal services instead of JSON over HTTP?**

Answer: A Protobuf schema generates typed clients and servers, so contract mismatches are caught at compile time and field-number rules make evolution safe. The binary encoding is smaller and cheaper to parse than JSON, which adds up at high call volumes. HTTP/2 multiplexes many calls over one connection. Deadlines are propagated with each call, and the four streaming modes are built in. Status codes like `UNAVAILABLE` and `DEADLINE_EXCEEDED` drive retries and circuit breakers consistently. The costs: no direct browser support, harder debugging without tools like `grpcurl`, no HTTP caching, and the need for L7 or client-side load balancing.

The trap: answering "because it's faster" and stopping there, when the bigger wins are the generated contract and propagated deadlines, and the costs (browser access, debugging, per-request load balancing) decide where it fits.

**Q (Medium): Can a browser call a gRPC service directly?**

Answer: Not with native gRPC. Browser APIs don't expose HTTP/2 framing or response trailers, which gRPC uses for status. The options are gRPC-Web, where the browser speaks a slightly different protocol and a proxy such as Envoy translates to gRPC, or the Connect protocol, which works over plain HTTP if the server implements it. In both, only unary and server streaming work from browsers; client and bidirectional streaming don't, because `fetch` can't stream a request body. Many teams instead put a REST or GraphQL layer in front for browsers and keep gRPC internal.

The trap: gRPC straight from browsers, then discovering it needs a proxy and loses client and bidirectional streaming.

**Q (Medium): How does caching differ between REST and GraphQL?**

Answer: REST GETs are cacheable by every HTTP cache: browser, CDN and reverse proxy, keyed by URL with `Cache-Control` and `ETag`, with no custom code. GraphQL queries are usually POSTs to one URL and vary in shape, so HTTP caches don't help by default. Caching moves into the client (a normalized cache keyed by type and ID, as in Apollo or Relay) and the server (per-object caches behind resolvers). Persisted queries sent as GET with a hash make CDN caching possible for public, non-personalized queries.

The trap: expecting a CDN to cache GraphQL responses the way it caches REST.

**Q (Low): How would you expose one GraphQL API over many microservices?**

Answer: Federation: each service publishes the part of the schema it owns (users, orders, products) and declares how its types link to others by key; a gateway composes them into one schema, plans each query across services and joins the results. Alternatively, a single GraphQL layer whose resolvers call the services over gRPC. Either way, batching across service calls, per-service timeouts and partial results matter, and the gateway must apply cost limits for the whole query.

The trap: one central team owning the entire schema, so every service change waits on them.

## Self-Assessment

- [ ] Explain what each of REST, gRPC and GraphQL is good at, and what each costs.
- [ ] Choose a protocol for a public API, internal services and a mobile backend, and justify each.
- [ ] Explain the N+1 problem and implement a per-request DataLoader.
- [ ] List the protections a GraphQL server needs against expensive queries.
- [ ] Explain why gRPC needs a proxy for browsers and L7 or client-side load balancing.
- [ ] Compare caching across the three.

## Links

- **Builds on:** [2.6 Data formats and schema evolution](../phase-02-fundamentals/06-data-formats-and-schema-evolution.md), [8.1 REST API design](01-rest-api-design.md)
- **Next:** [8.3 Real-time communication](03-real-time-communication.md)
