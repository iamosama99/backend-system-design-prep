# 5.3 Load balancer

## Quick Reference

| | |
|---|---|
| Problem it solves | One server can't take all the traffic, and a dead server shouldn't take any of it |
| Layers | L4 (connection-level, fast, protocol-blind) and L7 (request-level, routes on content) |
| Common algorithms | Round robin, weighted round robin, least connections, IP hash, consistent hashing |
| Default choice for HTTP APIs | L7, least connections, active health checks, no stickiness unless a feature needs it |
| Biggest trap | Treating the load balancer itself as a single, unreplicated box |

## What Is This?

A load balancer sits in front of a group of servers and decides, for each incoming connection or request, which server handles it. Callers talk to one address; the load balancer spreads the work across the fleet behind it and stops sending traffic to any server that stops answering.

## Why Does It Exist?

A single server has a ceiling: a fixed number of CPU cores, a fixed amount of memory, a fixed number of sockets it can hold open. Once traffic grows past what one machine can serve, the only way to keep serving it is to run many machines and split the work between them. Splitting it by hand — telling half of your users to hit server A and half to hit server B — doesn't survive a server dying, a deploy, or uneven load. A load balancer automates the split and reacts to the fleet's actual health: it's the component that turns "ten servers" into something that looks, from the outside, like one very capable server.

It also decouples the number of servers from anything a client needs to know. Clients and DNS records point at the load balancer's address, not at individual servers, so servers can be added, removed, or replaced without anyone upstream noticing.

**Check yourself:** Why doesn't DNS round robin alone solve the same problem? (See the trap in 5.2 DNS: no health checks, and clients and resolvers cache an answer for the TTL, so a dead server keeps getting traffic until the cache expires.)

## How It Works

### L4 vs L7

An **L4** (transport-layer) load balancer works below HTTP: it looks at IP addresses and ports, picks a backend for a new TCP or UDP connection, and then forwards packets for that connection without inspecting them further. It's fast and protocol-agnostic — it can balance anything that runs over TCP/UDP — but it can't make decisions based on a URL path, a header, or a cookie, because it never parses them.

An **L7** (application-layer) load balancer terminates the connection, reads the HTTP request, and then decides where to send it. This lets it route `/api/*` to one fleet and `/static/*` to another, retry a request against a different backend if one fails, terminate TLS, compress responses, and inspect headers or cookies for routing or stickiness. The cost is more CPU per request and a dependency on understanding the protocol.

Most public-facing web traffic goes through an L7 load balancer (ALB, Envoy, Nginx, HAProxy in L7 mode); L4 shows up for raw TCP services, as a cheaper first tier in front of L7, or wherever per-request logic isn't needed.

### Algorithms

| Algorithm | What it does | Good fit | Weak spot |
|---|---|---|---|
| Round robin | Cycles through servers in order | Servers of equal size, similar request cost | Ignores current load — a slow server still gets its turn |
| Weighted round robin | Round robin, but bigger servers get a proportionally bigger share | Mixed instance sizes | Weight is static; doesn't react to a server that's struggling right now |
| Least connections | Sends the next request to the server with the fewest active connections | Requests with very different durations | Needs the load balancer to track live connection counts per backend |
| IP hash | Hashes the client IP to pick a backend, so the same client lands on the same server | Cheap session affinity without a cookie | Uneven if clients sit behind a shared NAT/proxy IP; rebalances badly when a server is added or removed |
| Consistent hashing | Maps both backends and keys onto a ring, so only a fraction of keys move when a backend is added or removed | Routing by a stable key (user ID, cache key) when the backend set changes often | More setup than the others; see 7.1 for the mechanism |

### Health checks

The load balancer periodically probes each backend — a TCP connect, an HTTP `GET /healthz`, or a gRPC health check — and stops routing to any backend that fails enough checks in a row. A backend that comes back healthy is phased back in, not suddenly handed a full share of traffic.

```mermaid
graph LR
  C[Clients] --> LB[Load balancer]
  LB -->|healthy| S1[Server 1]
  LB -.->|unhealthy, skipped| S2[Server 2]
  LB -->|healthy| S3[Server 3]
  LB -. health check .-> S1
  LB -. health check .-> S2
  LB -. health check .-> S3
```

A **shallow** health check (can this process accept a connection and return 200?) tells you the server is up. A **deep** health check (can this server reach the database?) tells you more, but it ties the server's health to a dependency it doesn't own — see the Gotchas below.

### TLS termination

The load balancer commonly terminates TLS: it holds the certificate, decrypts incoming HTTPS, and talks plain HTTP (or re-encrypts with a simpler internal cert) to the backends. This centralizes certificate management and takes the encryption cost off the app servers, at the cost of traffic being unencrypted between the load balancer and the backend unless that hop is secured separately (see 9.3).

### Sticky sessions

A load balancer can pin a client to the same backend for the life of a session, usually via a cookie it sets or by hashing the client IP. This is useful when a server holds session state in memory, but it works against the reason a fleet of stateless servers exists in the first place — see the Gotchas.

### Global vs local load balancing

A **local** (or regional) load balancer spreads traffic across servers within one data center or region. A **global** load balancer sits a layer above that: using DNS (GeoDNS, latency-based routing) or anycast, it sends a client to the nearest or healthiest region, and the regional load balancer takes it from there. Global load balancing is also the first line of defense in a multi-region failover: if a whole region goes unhealthy, it stops sending traffic there (see 9.7).

### Making the load balancer redundant

A load balancer that can't fail is a myth; the goal is for no single instance of it to be a single point of failure. The common pattern is two or more load balancer instances behind a floating virtual IP (keepalived/VRRP) or behind DNS/anycast, with one active and one or more on standby, or all active at once. Cloud load balancers (ALB, Cloud Load Balancing) hide this behind a managed, already-redundant service.

### Connection draining

When a backend is about to be removed — for a deploy, a scale-down, or because it failed a health check — the load balancer stops sending it *new* connections but lets requests already in flight finish, up to a timeout, before closing it. Without draining, removing a backend mid-deploy cuts off in-progress requests.

**Check yourself:** A backend's p99 latency has crept up but it still passes health checks. Does least-connections routing help here, and why or why not?

## Trade-offs

- **L4 vs L7:** L4 is cheaper and protocol-agnostic but can't route on content; L7 costs more CPU but enables path-based routing, retries, and TLS termination.
- **Round robin/weighted vs least-connections:** round robin is simpler and stateless for the load balancer to run; least-connections adapts to uneven request cost but needs the load balancer to track per-backend state.
- **Hardware/managed vs self-run (Nginx, HAProxy, Envoy):** a managed load balancer (ALB, Cloud Load Balancing) removes the redundancy and patching problem but gives up fine-grained control; a self-run one gives full control of routing logic at the cost of operating it.
- **Sticky sessions vs none:** stickiness is cheap to add and can mask a scaling problem instead of fixing it (session state that should be in a shared cache or database); statelessness costs an extra network hop to fetch that state but survives any backend dying.

## Gotchas

- Sticky sessions become the default reach because they're an easy knob, but they push you back toward servers that hold state — losing one server then loses every session pinned to it, and uneven stickiness creates uneven load no algorithm then fixes.
- The load balancer itself is a single point of failure if it's one unreplicated instance; redundancy has to be designed for it exactly like for the servers behind it.
- A health check that probes a deep dependency (the database, a downstream service) makes every backend fail together the moment that one dependency blips, turning a partial problem into a full outage. Shallow liveness checks plus separate alerting on the dependency avoid this.

## Interview Questions

**Q (High): Your load balancer uses least connections, but one backend is still consistently slower than the others under the same load. What's going on, and what would you check?**

Answer: Least connections balances by connection *count*, not by how much work each connection represents. A backend can have few active connections but still be slow — it might be running on weaker hardware, suffering a noisy neighbor, stuck in GC pauses, or hitting a dependency (its own database connection, a downstream call) that the others aren't. Check per-backend latency and resource metrics, not just connection counts, and consider a least-outstanding-requests or latency-aware variant if the load balancer supports one.

The trap: Assuming the algorithm is broken instead of checking what's different about that one backend.

**Q (High): Why is "just put a load balancer in front of it" not a complete answer to a single point of failure in the design?**

Answer: Because the load balancer is now the thing every request passes through, and one unreplicated load balancer instance is exactly the single point of failure it was meant to remove. It needs the same treatment: at least two instances, a way for traffic to reach a healthy one when another fails (floating IP, DNS, anycast), and health checking that excludes a load balancer instance that itself goes bad.

The trap: Drawing one load balancer box in the diagram and treating the redundancy problem as solved.

**Q (High): A deploy rolls out and users start seeing dropped connections mid-request. What's missing?**

Answer: Connection draining. When a backend is pulled out of rotation for the deploy, the load balancer needs to stop sending it new requests but let in-flight requests finish (up to a timeout) before terminating it, instead of killing the connection immediately.

The trap: Assuming a health check failing fast is enough — a health check stops *new* traffic, it doesn't protect requests already being served.

**Q (High): A teammate enables sticky sessions on the load balancer because users keep getting logged out. Is that the right fix?**

Answer: It hides the problem rather than fixing it. Users are being logged out because session state lives in each app server's memory, so a request that lands on a different server finds no session. Stickiness keeps sending each user to the same server, which works until that server is deployed, scaled down or crashes, at which point all of its users lose their sessions anyway. It also skews load: a server holding many long-lived or heavy sessions stays busy while new servers added by autoscaling get only new users. The real fix is to move session state out of the app servers, into a shared store like Redis or a signed token the client sends, so any server can handle any request. Use stickiness only where a feature genuinely benefits from affinity, such as a server-side cache warmed per user, and treat it as an optimization that must tolerate losing the pinned server.

The trap: sticky sessions by default. They're an easy switch to flip, and they quietly turn a stateless fleet back into one where losing a server loses users' state.

**Q (High): Your health check endpoint queries the database. During a 20-second database blip, the whole site goes down, even pages that don't need the database. Why?**

Answer: Every app server's health check failed at the same moment, because they all depend on the same database. The load balancer saw every backend as unhealthy and removed all of them, so it had nowhere to send traffic, including requests that could have been served from cache or that didn't touch the database at all. When the database recovered, servers were re-added gradually, extending the outage. Health checks should test what the server itself controls: the process is running and can handle a request (a shallow liveness check). Report dependency problems through metrics and alerts, and let the application degrade per feature (serve cached data, return errors only for the affected endpoints). A deep readiness check is reasonable only for dependencies that are per-instance, such as a local sidecar, not for shared ones.

The trap: health checks that test dependencies so deeply that one database blip fails every server at once, turning a partial outage into a total one.

**Q (Medium): When would you reach for IP hash or consistent hashing instead of round robin?**

Answer: When you need the same client (or the same key) to land on the same backend repeatedly — for cheap session affinity without a cookie, or for routing to a backend that holds something key-specific in memory, like a local cache shard. Consistent hashing is the better of the two when the backend set changes often, since it only remaps a small fraction of keys when a node is added or removed; plain IP hash (hash mod N) remaps almost everything.

The trap: Reaching for IP hash and getting surprised when many clients share one NAT IP and all land on the same backend.

**Q (Medium): What's the difference between a load balancer, a reverse proxy, and an API gateway?**

Answer: A load balancer's job is distributing traffic across a fleet. A reverse proxy is the broader category — anything that sits in front of backends and forwards requests, which can also do TLS termination, caching, and compression (5.3's L7 mode is a reverse proxy that also balances). An API gateway builds further on top: auth, rate limiting, request aggregation, protocol translation — it often sits behind the load balancer, routing already-balanced traffic to the right service. See 2.4 and 5.4 for the full comparison.

The trap: Treating the three as interchangeable names for the same box; in a real architecture they're often three separate layers.

**Q (Medium): Why terminate TLS at the load balancer instead of at each backend?**

Answer: It centralizes certificate storage and renewal in one place instead of on every server, and takes the CPU cost of the TLS handshake off the app servers. The trade-off is that traffic between the load balancer and the backend is then unencrypted unless re-encrypted for that hop (mTLS or a second TLS layer), which matters once that hop crosses a network boundary you don't fully trust.

The trap: Forgetting to say where TLS terminates at all, or assuming "load balancer terminates TLS" means the whole path is now unencrypted end to end when it should be re-encrypted internally.

**Q (Medium): How does a global load balancer decide to stop sending traffic to an entire region?**

Answer: Health checks aren't only run against individual backends — regional endpoints are checked too, often by probing an aggregate health signal or synthetic request per region. If a region's checks fail, DNS-based or anycast-based global load balancing stops returning that region's address (or anycast routes stop announcing it), and traffic shifts to healthy regions. This is the first automatic step in a multi-region failover (9.7).

The trap: Assuming failover is instant — DNS-based global load balancing is bounded by TTLs and cache propagation, so it's not as fast as local, in-process health checking.

**Q (Low): What does weighted round robin give you that plain round robin doesn't?**

Answer: The ability to send instances of different sizes a proportional share of traffic — a larger instance with weight 3 gets three requests for every one a weight-1 instance gets, instead of getting the exact same share despite having more capacity.

The trap: Setting weights once by instance size and never revisiting them as real load patterns diverge from that static assumption.

## Self-Assessment

- [ ] Explain, without notes, when L4 is enough and when you need L7.
- [ ] Name three load balancing algorithms and a workload each one fits.
- [ ] Describe what a health check checks and why checking too deep is a trap.
- [ ] Say where you'd terminate TLS and what that choice costs.
- [ ] Explain why the load balancer itself needs redundancy, and one way to give it some.

## Links

- **Builds on:** [2.3 HTTP versions and TLS](../phase-02-fundamentals/03-http-versions-and-tls.md), [2.4 Forward and reverse proxies](../phase-02-fundamentals/04-forward-and-reverse-proxies.md)
- **Deeper in:** [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md)
- **Used in:** most design problems in phase 11 assume a load balancer in front of the app tier
- **Next:** [5.4 API gateway](04-api-gateway.md)
