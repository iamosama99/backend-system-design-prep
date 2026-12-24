# 5.4 API gateway

## Quick Reference

| | |
|---|---|
| What it is | A reverse proxy that is the single entry point for an API, applying shared policies before requests reach services |
| Typical jobs | Routing, authentication, rate limiting and quotas, request aggregation, protocol translation, TLS termination, observability |
| Backend-for-frontend | One gateway per client type (web, mobile, partners), shaped to what that client needs |
| Vs load balancer and mesh | A load balancer spreads traffic across copies of one service; a gateway picks the service and applies API policy to traffic entering the system (north-south); a mesh handles calls between services (east-west) |
| Biggest trap | Putting business logic in the gateway, so it becomes a second, shared monolith |

## What Is This?

An API gateway sits between clients and a set of backend services. Every external API call goes through it. It looks at the request, checks who's calling and whether they're allowed, applies limits, and forwards the request to the right service, sometimes calling several services and combining the results. Clients see one API at one address; behind it there might be dozens of services that can change without the clients knowing.

Common implementations are managed services (AWS API Gateway, Google Apigee, Azure API Management) and self-run proxies with gateway features (Kong, Envoy-based gateways, Nginx, Traefik).

## Why Does It Exist?

Once a product is split into several services (8.4), every service needs the same things at its edge: verify the user's token, enforce rate limits, log the request, terminate TLS, handle CORS. Doing these in each service means each team re-implements them, slightly differently, in different languages, and a security fix has to be rolled out everywhere. And clients face a moving target: a mobile app that has to know the address of twelve services, and call five of them to draw one screen, is slow on a phone network and breaks every time the backend is reorganized.

A gateway solves both. Cross-cutting policies live in one place, applied the same way to every request. Clients get one stable API, and the gateway hides how the backend is split.

**Check yourself:** List three things every service would otherwise have to implement itself if there were no gateway.

## How It Works

```mermaid
graph LR
  W[Web app] --> LB[Load balancer]
  M[Mobile app] --> LB
  P[Partner API clients] --> LB
  LB --> GW1[Gateway instance]
  LB --> GW2[Gateway instance]
  GW1 --> AUTH[(Token keys / auth service)]
  GW1 --> RL[(Rate limit store)]
  GW1 --> U[User service]
  GW1 --> O[Order service]
  GW1 --> C[Catalog service]
  GW2 --> U
  GW2 --> O
  GW2 --> C
```

A request typically passes through a chain of filters in the gateway: TLS termination, authentication, authorization of the route, rate limiting, request validation and transformation, routing to the upstream service, then response transformation and logging on the way back.

### Routing

The gateway maps the public API to internal services, by path (`/orders/*` to the order service), host, header, or API version (`/v2/*` to a new deployment). Because the mapping lives in the gateway, a service can be split, merged or moved without changing the public URLs. Routing rules also enable traffic shifting: send 5% of `/checkout` to a new version (9.6).

### Authentication

The gateway verifies who's calling before anything reaches a service. With JWTs, it checks the signature against the identity provider's public keys and checks expiry, without a network call per request. The catch is revocation: a JWT stays valid until it expires, even after the user logs out or is banned. Keep access tokens short-lived (minutes) and refresh them, and for sensitive routes also check a small denylist of revoked token IDs, or call the identity provider to introspect the token (9.1). With opaque tokens or API keys, it looks them up (with a short cache) in the auth service. It then passes the verified identity to services in a trusted header, such as a user ID and scopes. Services can trust that header only if nothing can reach them except through the gateway, or if the gateway signs it.

Authentication (who are you?) fits well at the gateway. Fine-grained authorization (can this user see *this* order?) usually can't be done there, because it needs data the owning service has. The gateway can do coarse checks ("only admins call `/admin/*`"), but object-level checks belong in the service (9.2).

### Rate limiting and quotas

The gateway is the natural place to enforce limits per API key, per user or per IP (5.13): it sees every request and knows who's calling. Limits protect the backend from abuse and from a single client's bug, and quotas enforce commercial plans ("1,000 calls a day on the free tier"). The counters usually live in a shared store such as Redis, so every gateway instance sees the same count.

### Request aggregation

One client call can be turned into several backend calls whose results are combined. A mobile home screen that needs the user's profile, their recent orders and recommendations becomes one call to the gateway, which calls the three services in parallel, over a fast internal network, and returns one response. This cuts round trips on slow mobile networks and lets each response be trimmed to what the screen needs.

```typescript
// Aggregation handler in a mobile backend-for-frontend.
async function getHomeScreen(userId: string, deadline: AbortSignal): Promise<HomeScreen> {
  // Optional parts get their own, shorter budget, so a slow one can't hold the response until the deadline.
  const optional = AbortSignal.any([deadline, AbortSignal.timeout(150)]);

  const [profile, orders, recs] = await Promise.allSettled([
    userService.getProfile(userId, { signal: deadline }),
    orderService.recentOrders(userId, { limit: 3, signal: optional }),
    recService.forUser(userId, { limit: 10, signal: optional }),
  ]);

  if (profile.status === "rejected") throw profile.reason; // the screen can't render without it

  return {
    name: profile.value.displayName,
    recentOrders: orders.status === "fulfilled" ? orders.value.map(toOrderSummary) : [],
    recommendations: recs.status === "fulfilled" ? recs.value : [], // degrade, don't fail
  };
}
```

The code shows the two rules that keep aggregation healthy: calls run in parallel under one overall deadline, with a shorter budget for the optional parts, and optional parts degrade to empty rather than failing the whole response.

### Protocol translation

The gateway can speak one protocol to clients and another to services: REST and JSON to browsers, gRPC to internal services (8.2); WebSockets to clients, with messages forwarded to internal services; or a legacy SOAP backend exposed as a REST API. This lets internal services use what suits them without forcing it on clients.

### Backend-for-frontend (BFF)

Different clients need different APIs. A web app wants rich pages, a mobile app wants small payloads and few round trips, and partners want a stable, versioned, documented API. One general-purpose gateway serving all of them accumulates special cases. The BFF pattern gives each client type its own thin gateway layer, usually owned by the team that builds that client, which aggregates and shapes responses for it. Shared policies (TLS, authentication, rate limits) can still live in a common edge layer in front of the BFFs.

```mermaid
graph LR
  W[Web] --> BW[Web BFF]
  M[Mobile] --> BM[Mobile BFF]
  P[Partners] --> BP[Public API gateway]
  BW --> S[Shared services]
  BM --> S
  BP --> S
```

### Gateway vs load balancer vs service mesh

| | Load balancer (5.3) | API gateway | Service mesh (8.5) |
|---|---|---|---|
| Main job | Spread traffic across instances of a service | Apply API policy and route to the right service | Secure and manage service-to-service traffic |
| Traffic | Any traffic entering a tier | External clients entering the system (north-south) | Calls between internal services (east-west) |
| Knows about | Healthy backends, connections | API keys, users, routes, plans, versions | Service identities, retries, timeouts, mTLS |
| Typical features | Algorithms, health checks, TLS termination | Auth, rate limits, quotas, aggregation, transformation, developer portal | Mutual TLS, retries, circuit breaking, traffic splitting, telemetry |
| Where it runs | In front of a fleet | At the edge of the system | A sidecar proxy beside every service, or in the node |

They're often all present: a load balancer in front of a redundant set of gateway instances, the gateway routing to services, and a mesh handling the calls those services make to each other. The underlying software can be the same (Envoy is used for all three), which is part of why they're confused; the difference is the job.

### Keeping the gateway from becoming the problem

Every external request passes through the gateway, so it must be at least as available and as fast as the services behind it:

- **Stateless and horizontally scaled:** run several instances behind a load balancer, across zones; keep shared state (rate-limit counters, token caches) in external stores or local caches.
- **Cheap per request:** verify JWTs locally instead of calling the auth service each time; cache API-key lookups; keep transformations simple.
- **Fail safely when a dependency fails:** decide in advance whether rate limiting fails open or closed if Redis is down (5.13); keep serving with cached keys if the identity provider is briefly unreachable.
- **Isolate routes:** separate connection pools and timeouts per upstream, so one slow service can't use up the gateway's connections and stall every other route (8.6).
- **Deploy configuration carefully:** a bad routing rule affects every API at once, so roll out gateway changes gradually, like code.

**Check yourself:** Your gateway calls the auth service on every request to validate a token. What happens to the whole API when the auth service has a 30-second slowdown?

## Trade-offs

- **Central policy vs a new hop and shared dependency:** a gateway gives consistent authentication, limits and logging, at the cost of a few milliseconds per request and a component everything depends on.
- **One gateway vs BFFs:** one gateway is simpler to run but grows special cases for every client; BFFs let each client team move independently, at the cost of more deployments and some duplicated logic.
- **Managed vs self-run:** managed gateways remove operations work and come with developer portals and usage plans, but they add per-request cost at high volume and limit customization; self-run gateways (Kong, Envoy) are cheaper at scale and fully configurable, but you operate them.
- **Thin vs thick gateway:** each feature added to the gateway (aggregation, transformation, caching) is convenient, but the more it does, the more it becomes a shared codebase every team must change and every release must coordinate on.

## Numbers to Know

- Added latency of a self-run gateway hop: typically around a millisecond or less for routing and local JWT checks; several milliseconds more if it calls out to an auth service or a rate-limit store per request.
- Managed gateways usually add more latency than a self-run hop, and charge per million requests, which dominates cost at high volume.
- A single gateway instance (Envoy, Nginx) handles thousands to tens of thousands of requests per second, depending on TLS and filters.

## Gotchas

- Business logic in the gateway: pricing rules, order validation or feature-specific branching in gateway scripts. The gateway becomes a shared monolith that every team has to change, with logic spread between it and the services. Keep it to cross-cutting concerns; aggregation in a BFF is fine, domain decisions belong in services.
- The gateway as a bottleneck or single point of failure: one instance, or a fleet that calls a slow auth service synchronously on every request, puts the whole API at the mercy of one component. Run it redundantly, keep per-request work local, and isolate upstreams from each other.
- Confusing the gateway with a load balancer or a service mesh: they overlap in software but do different jobs at different places in the architecture. Say which job each box does.
- Services trusting identity headers from anyone: if services can be reached without going through the gateway, a caller can forge the `X-User-Id` header. Lock down network access or sign the header.
- Authorization only at the gateway: it can't check object-level permissions, so services still have to.

**Check yourself:** A product team asks to add a discount calculation to the gateway because "it's the one place all checkout requests pass through". What do you tell them?

## Interview Questions

**Q (High): What would you put in an API gateway, and what would you keep out?**

Answer: Put in it the concerns that apply to every request regardless of business domain: TLS termination, authentication (verifying tokens and API keys), coarse route-level authorization, rate limiting and quotas, routing and versioning, request size limits and validation of the envelope, CORS, logging, metrics and tracing headers. Aggregation and response shaping can live in a backend-for-frontend owned by the client team. Keep out business rules: pricing, inventory checks, order workflows, object-level permission checks. Those need the owning service's data and change with the product; in the gateway they create a shared component every team has to modify and coordinate releases on.

The trap: business logic in the gateway. It starts as a small convenience and ends as a second monolith in front of the microservices.

**Q (High): Every request goes through your gateway. How do you stop it becoming a bottleneck or single point of failure?**

Answer: Treat it like any critical tier. Run several stateless instances across zones behind a load balancer, and autoscale them. Keep per-request work local: verify JWT signatures with cached public keys rather than calling the auth service, cache API-key lookups, and keep rate-limit checks to one fast round trip to Redis, with a decided behavior if Redis is unavailable. Give each upstream service its own connection pool, timeout and circuit breaker, so one slow service can't exhaust the gateway's connections and stall everything else. Roll out configuration changes gradually, because one bad rule affects every route.

The trap: drawing one gateway box and moving on. The gateway is a new shared dependency in front of every service, so its availability caps the whole API's.

**Q (High): What's the difference between an API gateway, a load balancer and a service mesh?**

Answer: A load balancer spreads traffic across instances of the same service, with health checks; it doesn't care who the caller is. An API gateway is the entry point for external clients: it knows about users, API keys, routes, versions and plans, and applies authentication, rate limits and routing to the right service. A service mesh manages calls between internal services: a proxy beside every service handles mutual TLS, retries, timeouts, circuit breaking and telemetry. A typical system has all three: a load balancer in front of the gateway instances, the gateway routing external requests to services, and the mesh handling service-to-service calls.

The trap: confusing the gateway with a load balancer or service mesh. They can run on the same software (Envoy), but they solve different problems at different points in the architecture.

**Q (Medium): Should the gateway do authorization as well as authentication?**

Answer: Coarse authorization, yes: whether this token has the scope to call `/admin/*` or whether this API key's plan includes this endpoint. Fine-grained authorization, no: whether user 42 may read order 9001 depends on who owns the order, which only the order service knows. If the gateway tried, it would need a copy of every service's ownership data. So the gateway authenticates and passes a verified identity downstream, and each service checks access to the specific objects it returns (9.2).

The trap: relying on the gateway for all access control. A valid token for one user can request another user's object ID, and only an object-level check in the service catches it.

**Q (Medium): What is the backend-for-frontend pattern, and when is it worth it?**

Answer: One gateway layer per client type: a web BFF, a mobile BFF, a public API for partners. Each aggregates backend calls and shapes responses for its client: the mobile BFF returns small payloads with everything a screen needs in one call, the partner API stays stable and versioned. It's worth it when client needs genuinely differ and a single gateway is filling up with per-client special cases, and especially when separate teams own the clients and want to change their API without coordinating. It's overkill when there's one client, or when the clients need nearly the same thing.

The trap: letting BFFs grow business logic. Each BFF should aggregate and reshape; if two BFFs both implement the same rule, it belongs in a service.

**Q (Medium): The gateway aggregates three services for a mobile home screen. One of them, recommendations, is slow today. What should happen?**

Answer: The home screen should still load quickly without recommendations. The gateway calls the three services in parallel with an overall deadline; required data (the profile) must succeed, while optional parts that fail or miss the deadline are replaced by an empty section or a cached fallback. A circuit breaker on the recommendation service stops the gateway from waiting on it at all while it's failing. Without this, the slowest dependency sets the latency of the whole screen, and a failure of the least important service blanks the most important screen.

The trap: aggregating with "wait for everything". The aggregated call becomes as slow as the slowest service and as fragile as the least reliable one.

**Q (Medium): How should services trust the user identity the gateway passes to them?**

Answer: Only if they can be sure the request came through the gateway. Options: network isolation so services accept traffic only from the gateway (security groups, a private network, mesh policies); mutual TLS between gateway and services, so services verify the caller is the gateway; or forwarding a signed token (the original JWT, or a short-lived internal one minted by the gateway) that services verify themselves. A plain `X-User-Id` header is safe only when the first condition is strictly enforced.

The trap: trusting a plain identity header while services are also reachable some other way, such as from another internal service or a misconfigured route. Anyone who can reach the service can claim to be any user.

**Q (Low): When would you use a managed API gateway, and when would you run your own?**

Answer: Managed gateways suit public APIs that need API keys, usage plans, a developer portal and little operations effort, and moderate traffic. They charge per request, so at billions of requests a month the bill becomes significant, and they add some latency and limit custom logic. Running Kong or an Envoy-based gateway on your own infrastructure costs operations effort but is cheaper per request at high volume, adds less latency and can be extended freely. Many companies use both: a managed gateway for the partner-facing API, a self-run one for high-volume first-party traffic.

The trap: picking based on features alone without pricing the per-request cost at the expected volume.

## Self-Assessment

- [ ] List the jobs an API gateway does, and say which belong in it and which belong in services.
- [ ] Explain how authentication works at the gateway and why object-level authorization can't.
- [ ] Describe request aggregation and the rules that stop a slow dependency from slowing the whole response.
- [ ] Explain the backend-for-frontend pattern and when it pays off.
- [ ] Distinguish a gateway from a load balancer and a service mesh by job and by where each sits.
- [ ] Describe how to keep the gateway from becoming a bottleneck or single point of failure.

## Links

- **Builds on:** [5.3 Load balancer](03-load-balancer.md)
- **Deeper in:** [8.4 Monolith vs microservices](../phase-08-apis-and-architecture/04-monolith-vs-microservices.md), [9.1 Authentication](../phase-09-security-and-operations/01-authentication.md), [9.2 Authorization](../phase-09-security-and-operations/02-authorization.md), [8.5 Service discovery and service mesh](../phase-08-apis-and-architecture/05-service-discovery-and-mesh.md)
- **Next:** [5.5 Databases: SQL vs NoSQL](05-sql-vs-nosql.md)
