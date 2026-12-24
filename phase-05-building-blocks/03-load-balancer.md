# 5.3 Load balancer

## Quick Reference

| | |
|---|---|
| Problem it solves | One server can't take all the traffic, and a dead server shouldn't take any of it |
| Layers | L4 (connection-level, fast, protocol-blind) and L7 (request-level, routes on content) |
| Common algorithms | Round robin, weighted round robin, least connections or least requests, IP hash, consistent hashing |
| Default choice for HTTP APIs | L7, least outstanding requests, shallow active health checks, no stickiness unless a feature needs it |
| Biggest trap | Treating the load balancer itself as a single, unreplicated box |

## What Is This?

A load balancer sits in front of a group of servers and decides, for each incoming connection or request, which server handles it. Callers talk to one address; the load balancer spreads the work across the fleet behind it and stops sending traffic to any server that stops answering.

## Why Does It Exist?

A single server has a ceiling: a fixed number of CPU cores, a fixed amount of memory, a fixed number of sockets it can hold open. Once traffic grows past what one machine can serve, the only way to keep serving it is to run many machines and split the work between them. Splitting it by hand, by telling half of your users to use server A and half to use server B, doesn't survive a server dying, a deploy, or uneven load. A load balancer automates the split and reacts to the fleet's actual health, so ten servers look, from the outside, like one very capable server.

It also decouples the number of servers from anything a client needs to know. Clients and DNS records point at the load balancer's address, not at individual servers, so servers can be added, removed or replaced without anyone upstream noticing.

**Check yourself:** Why doesn't DNS round robin alone solve the same problem? (See the trap in 5.2 DNS: no health checks, and clients and resolvers cache an answer for the TTL, so a dead server keeps getting traffic until the cache expires.)

## How It Works

### L4 vs L7

An **L4** (transport-layer) load balancer works below HTTP. It looks at IP addresses and ports, picks a backend when a new TCP connection (or UDP flow) starts, and then sends every packet of that connection to the same backend without reading the contents. It's fast and protocol-agnostic, so it can balance anything that runs over TCP or UDP, but it can't route on a URL path, a header or a cookie, because it never parses them.

An **L7** (application-layer) load balancer terminates the client's connection, reads each HTTP request, and then decides where to send it. This lets it route `/api/*` to one fleet and `/static/*` to another, retry a failed request against a different backend, terminate TLS, compress responses, and use headers or cookies for routing or stickiness. The cost is more CPU per request and the need to understand the protocol.

Most public web traffic goes through an L7 load balancer (AWS ALB, Envoy, Nginx, HAProxy in HTTP mode). L4 is used for raw TCP services such as databases and message brokers, as a cheap first tier in front of a fleet of L7 proxies, and wherever per-request logic isn't needed. Large L4 tiers scale out by having the network routers spread packets across several balancer machines (ECMP), with each machine using consistent hashing on the connection's addresses so that every machine picks the same backend for a given connection; Google's Maglev works this way.

**Long-lived connections and HTTP/2.** An L4 balancer balances connections, not requests. That's fine when clients open many short connections. It breaks down with HTTP/2 and gRPC (2.3), where a client opens one connection and multiplexes thousands of requests over it for hours: an L4 balancer pins all of them to whichever backend it picked when the connection opened. A few busy clients then overload a few backends, and new backends added by autoscaling get nothing until clients reconnect. The fixes are an L7 balancer that understands HTTP/2 and spreads individual requests (streams) across backends, client-side load balancing where the client holds connections to many backends, or servers that close connections after a maximum age so clients reconnect and rebalance.

**Client IP preservation.** An L7 balancer opens its own connection to the backend, so the backend sees the balancer's IP as the source. The balancer adds the original address in a header (`X-Forwarded-For`, or the standard `Forwarded`). For non-HTTP traffic, the PROXY protocol prepends the client address to the TCP stream. Some L4 balancers keep the client's IP on the packets instead (transparent mode, or direct server return, where backends reply to clients directly). Backends must trust these headers only when the request came from the balancer; otherwise any client can claim any IP.

### Algorithms

| Algorithm | What it does | Good fit | Weak spot |
|---|---|---|---|
| Round robin | Cycles through servers in order | Servers of equal size, similar request cost | Ignores current load: a slow server still gets its turn |
| Weighted round robin | Round robin, but bigger servers get a proportionally bigger share | Mixed instance sizes | Weights are static; they don't react to a server that's struggling right now |
| Least connections / least requests | Sends the next request to the server with the fewest open connections, or fewest requests in flight | Requests with very different durations | Each balancer instance only counts its own traffic; a server that fails fast looks idle |
| IP hash | Hashes the client IP to pick a backend, so the same client lands on the same server | Cheap session affinity without a cookie | Uneven when many clients share one NAT or proxy IP; `hash mod N` remaps almost every client when N changes |
| Consistent hashing | Maps backends and keys onto a ring, so only a fraction of keys move when a backend is added or removed | Routing by a stable key (user ID, cache key) to a backend that holds state for it | A hot key still overloads one backend; see 7.1 for the mechanism |

Least connections adapts to slow servers on its own: a server that answers slowly holds its connections longer, its count rises, and it receives fewer new requests. Two refinements matter in practice. **Least outstanding requests** counts requests in flight rather than connections, which is what matters when connections are reused (HTTP keep-alive, HTTP/2). **Power of two choices** picks two backends at random and sends the request to the less loaded of the two. It avoids the herd effect where every balancer sends its next request to the same "least loaded" server, and it needs no global view; Envoy's least-request balancer works this way by default.

For consistent hashing in load balancers, the common variants are ring hash, Maglev hashing (a lookup table that gives a more even spread and faster lookups) and consistent hashing with bounded loads, which caps each backend at a little above the average load and sends the overflow to the next backend on the ring, so a hot key can't overload a single server.

### Health checks

The load balancer checks each backend in two ways. **Active checks** probe it periodically: a TCP connect, an HTTP `GET /healthz`, or a gRPC health check; a backend that fails enough probes in a row is taken out of rotation. **Passive checks** (outlier detection) watch real traffic and eject a backend that returns too many errors or times out, which catches problems between probes. Many balancers can also bring a recovered backend back gradually (slow start), so a cold server isn't handed a full share of traffic at once; this is usually an option you have to turn on.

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

A **shallow** health check (can this process accept a connection and return 200?) tells you the server is up. A **deep** health check (can this server reach the database?) tells you more, but it ties the server's health to a dependency it doesn't own, which is one of the Gotchas below.

**When every backend fails.** Many balancers fail open: if all backends (or too many) fail their health checks, they stop trusting the checks and send traffic to all of them, on the theory that a widespread failure is more likely a broken check than a dead fleet. AWS ALB and NLB route to all targets when none are healthy, and Envoy enters "panic mode" and ignores health status when fewer than 50% of hosts are healthy, by default. Know which behaviour your balancer has, because it decides whether a bad health check causes a total outage or none at all.

### TLS termination

The load balancer commonly terminates TLS: it holds the certificate, decrypts incoming HTTPS, and talks to the backends either in plain HTTP or over a separate internal TLS connection. This centralizes certificate management and takes the handshake cost off the app servers. If the backend hop is plain HTTP, traffic inside your network is unencrypted, which is acceptable only if that network is trusted; otherwise re-encrypt to the backends (9.3). An L4 balancer can instead pass TLS straight through, so the backend terminates it and the balancer never sees the plaintext, at the cost of losing all L7 routing.

### Sticky sessions

A load balancer can pin a client to the same backend for the life of a session, usually via a cookie it sets or by hashing the client IP. This helps when a server holds session state in memory, but it works against the reason a fleet of stateless servers exists in the first place (see the Gotchas).

### Global vs local load balancing

A **local** (or regional) load balancer spreads traffic across servers within one data center or region. A **global** load balancer sits a layer above: using DNS (GeoDNS, latency-based routing) or anycast, it sends a client to the nearest or healthiest region, and the regional load balancer takes it from there. Global load balancing is also the first step in a multi-region failover: if a whole region goes unhealthy, it stops sending traffic there (9.7).

### Making the load balancer redundant

No load balancer instance is immune to failure; the goal is for no single instance to be a single point of failure. The common patterns are two instances sharing a floating virtual IP (keepalived with VRRP), with the standby taking the address if the active one dies; several active instances behind DNS or anycast; or, for L4 tiers, ECMP spreading traffic across many balancer machines. Cloud load balancers (AWS ALB and NLB, Google Cloud Load Balancing) are already redundant across zones behind one name.

### Connection draining

When a backend is about to be removed, for a deploy, a scale-down or a failed health check, the load balancer stops sending it *new* requests but lets requests already in flight finish, up to a timeout, before the backend is shut down. Without draining, removing a backend mid-deploy cuts off in-progress requests. The backend has to cooperate: on a shutdown signal it should stop accepting new connections, finish current work and then exit, rather than exiting immediately.

**Check yourself:** A backend's p99 latency has crept up but it still passes health checks. Does least-connections routing send it less traffic, and what would make it send it more?

## Trade-offs

- **L4 vs L7:** L4 is cheaper and protocol-agnostic but balances connections, not requests, and can't route on content; L7 costs more CPU but enables path-based routing, per-request balancing of HTTP/2, retries and TLS termination.
- **Round robin vs least requests:** round robin is simple and needs no state; least requests adapts to uneven request cost but needs per-backend counters, and with many balancer instances each sees only part of the picture (power of two choices handles this well).
- **Managed vs self-run (Nginx, HAProxy, Envoy):** a managed load balancer removes the redundancy and patching work but limits fine-grained control; a self-run one gives full control of routing logic at the cost of operating it.
- **Sticky sessions vs none:** stickiness is cheap to add but can mask a design problem (session state that should be in a shared store); statelessness costs an extra network hop to fetch that state but survives any backend dying.

## Numbers to Know

- Health checks: typically a probe every 5–30 seconds, with 2–5 consecutive failures to mark a backend unhealthy, so detection takes from about 10 seconds to a couple of minutes. Passive outlier detection reacts within a few failed requests.
- Connection draining timeouts: commonly 30–300 seconds; AWS's default deregistration delay is 300 seconds, which slows deploys if left unchanged for short requests.
- Envoy's panic threshold: 50% of hosts healthy, by default.
- Added latency: an L4 hop adds tens of microseconds; an L7 proxy hop typically adds well under a millisecond, plus a TLS handshake on new client connections.
- Throughput: a single L7 proxy instance (Envoy, HAProxy, Nginx) handles tens of thousands of requests per second or more, depending on TLS and features; L4 balancers handle millions of packets per second per machine.

## Gotchas

- Sticky sessions by default: they're an easy knob, but they push you back toward servers that hold state. Losing one server loses every session pinned to it, and uneven stickiness creates uneven load that no algorithm fixes.
- The load balancer as a single point of failure: one unreplicated instance is exactly the weakness it was meant to remove. Its redundancy has to be designed in, just like the servers behind it.
- Health checks that test dependencies so deeply that one database blip fails every server at once: every backend fails together, turning a partial problem into a full outage. Use shallow liveness checks, and alert on the dependency separately.
- Long-lived HTTP/2 or gRPC connections behind an L4 balancer: every request on a connection goes to one backend, so load follows connections, not traffic.
- Trusting `X-Forwarded-For` from any source: unless the header is set by your own balancer, a client can spoof its IP and get around IP-based rate limits or allow lists.

## Interview Questions

**Q (High): Some requests take 50 ms and others 5 seconds, so round robin overloads some servers. You switch to least connections. Does that fix it, and when does it still go wrong?**

Answer: Mostly, yes. A server busy with slow requests holds more connections, so least connections sends it fewer new ones, which is exactly the adaptation round robin lacks. It still goes wrong in four ways. A backend that fails fast (returns errors in 1 ms) holds almost no connections, so it looks the least busy and attracts more traffic than anyone, which turns a failing server into a black hole; passive health checks that eject error-prone backends fix that. With many load balancer instances, each counts only its own connections, sees one or two per backend, and makes near-random choices, or they all pick the same idle server at once; power of two choices handles that well. With keep-alive or HTTP/2, open connections don't reflect requests in flight, so count outstanding requests instead. And a newly added server has zero connections and gets flooded, so use slow start.

The trap: saying least connections sends each request to the least loaded server. It sends it to the server with the fewest connections, and a server that's failing quickly has the fewest of all.

**Q (High): Why is "just put a load balancer in front of it" not a complete answer to a single point of failure in the design?**

Answer: Because every request now passes through the load balancer, and one unreplicated instance is exactly the single point of failure it was meant to remove. It needs the same treatment as any critical tier: at least two instances in different zones, a way for traffic to reach a healthy one when another fails (a floating IP, DNS with health checks, anycast, or ECMP for L4 tiers), and monitoring of the balancers themselves. With a managed cloud load balancer, this is built in, and the remaining question becomes its configuration: a bad rule pushed to it affects everything at once.

The trap: drawing one load balancer box and saying the servers behind it are now redundant, so the design has no single point of failure.

**Q (High): A teammate enables sticky sessions on the load balancer because users keep getting logged out. Is that the right fix?**

Answer: It hides the problem rather than fixing it. Users are being logged out because session state lives in each app server's memory, so a request that lands on a different server finds no session. Stickiness keeps sending each user to the same server, which works until that server is deployed, scaled down or crashes, at which point all of its users lose their sessions anyway. It also skews load: a server holding many long-lived or heavy sessions stays busy while new servers added by autoscaling get only new users. The real fix is to move session state out of the app servers, into a shared store like Redis or a signed token the client sends, so any server can handle any request. Use stickiness only where a feature genuinely benefits from affinity, such as a server-side cache warmed per user, and treat it as an optimization that must tolerate losing the pinned server.

The trap: sticky sessions by default. They're an easy switch to flip, and they quietly turn a stateless fleet back into one where losing a server loses users' state.

**Q (High): Your health check endpoint queries the database. During a 20-second database blip, the whole site goes down, even pages that don't need the database. Why?**

Answer: Every app server's health check failed at the same moment, because they all depend on the same database. If the balancer removes every failing backend, it has nowhere to send traffic, including requests that could have been served from cache or didn't touch the database. When the database recovers, servers are re-added only after several passing checks, extending the outage. Some balancers fail open when everything is unhealthy (AWS ALB routes to all targets; Envoy ignores health below 50% healthy hosts), which avoids the total outage but means the checks protect nothing in that state. The real fix is for health checks to test only what the server itself controls: the process is running and can handle a request. Report dependency problems through metrics and alerts, and let the application degrade per feature (serve cached data, return errors only from the affected endpoints). A deep check is reasonable only for dependencies that belong to one instance, such as a local sidecar.

The trap: health checks that test dependencies so deeply that one database blip fails every server at once. Candidates defend the deep check as "more accurate", but it reports a shared problem as every server's problem.

**Q (Medium): A deploy rolls out and users start seeing dropped connections mid-request. What's missing?**

Answer: Connection draining, on both sides. The load balancer should stop sending new requests to a backend being removed and give in-flight requests time to finish, up to a timeout, before the backend is terminated. The backend must also shut down gracefully: on the shutdown signal, stop accepting new connections, finish current requests and close idle keep-alive connections, then exit. In Kubernetes there's an extra race: the pod can receive the shutdown signal before every load balancer has removed it, so a short delay before the server stops accepting traffic avoids errors during that window.

The trap: relying on the health check to take the backend out. A failing health check stops new traffic only after several missed probes, and it does nothing for the requests already being served.

**Q (Medium): Your gRPC services sit behind an L4 load balancer. You add five backends during a traffic spike, but they receive almost no traffic. Why?**

Answer: gRPC runs over HTTP/2, where each client opens one long-lived connection and sends all its requests over it. An L4 balancer picks a backend once per connection, so every existing client stays on the backend it connected to originally, and new backends only get connections from clients that connect after they appear. The load follows the connections, not the requests. Fixes: use an L7 balancer that understands HTTP/2 and spreads individual requests across backends; use client-side load balancing, where each client holds connections to many backends (gRPC supports this with service discovery, or a service mesh sidecar does it); or set a maximum connection age on servers so clients reconnect periodically and rebalance.

The trap: adding more backends or switching the L4 algorithm. Every L4 algorithm makes one decision per connection, so none of them can spread requests within a connection that already exists.

**Q (Medium): When would you reach for IP hash or consistent hashing instead of round robin?**

Answer: When the same client or key should land on the same backend repeatedly: cheap affinity without a cookie, or routing to a backend that holds something key-specific in memory, like a local cache shard or the state of one game room. Consistent hashing is the better of the two when the backend set changes often, because it remaps only a small fraction of keys when a node is added or removed, whereas plain IP hash (`hash mod N`) remaps almost every key. Use a bounded-load variant if some keys are much hotter than others, so a hot key spills to the next backend instead of overloading one.

The trap: using IP hash for affinity without considering NAT. Thousands of users behind one corporate or mobile carrier IP all hash to the same backend.

**Q (Medium): Why terminate TLS at the load balancer instead of at each backend?**

Answer: It centralizes certificates and their renewal in one place instead of on every server, takes handshake CPU off the app servers, and lets the balancer read the request for L7 routing. The cost is that the balancer sees plaintext, and the hop from balancer to backend is unencrypted unless you re-encrypt it with internal TLS or mTLS (9.3). Re-encrypting is the right default when that hop crosses a network you don't fully control. TLS passthrough at L4 is the alternative when the balancer must never see plaintext, giving up content-based routing.

The trap: saying TLS is terminated at the load balancer and stopping there, as if the request were now encrypted end to end. Past the balancer it's plain HTTP unless the internal hop is encrypted too.

**Q (Medium): How does a global load balancer decide to stop sending traffic to an entire region?**

Answer: It health-checks each region as a whole, usually by probing a regional endpoint with a synthetic request, or by using an aggregate signal such as the share of healthy backends behind the regional balancer. When a region fails, DNS-based global balancing stops returning that region's address, or an anycast system withdraws the region's route, and traffic shifts to the remaining regions. With DNS, clients move only as their cached answers expire, so failover takes at least one TTL (5.2); with anycast it takes seconds. The surviving regions must have the capacity to absorb the shifted traffic, or the failover just moves the outage (9.7).

The trap: assuming regional failover is instant and free. DNS-based failover is bounded by TTLs and client caching, and it fails if the other regions weren't sized to take the extra load.

**Q (Low): Your backend logs show every request coming from the same few IP addresses. Why, and how do you get the real client IP?**

Answer: Those are the load balancer's addresses. An L7 balancer opens its own connections to the backends, so the TCP source is the balancer. It passes the original client address in `X-Forwarded-For` (or `Forwarded`), appending each hop. For non-HTTP traffic, the PROXY protocol prepends the client address to the connection. The backend should read the address added by your own balancer, the right-most entry that your infrastructure wrote, and only accept the header on requests that came from the balancer's addresses.

The trap: taking the left-most `X-Forwarded-For` value as the client's IP. The client can put anything there, so IP-based rate limits and allow lists built on it can be bypassed.

## Self-Assessment

- [ ] Explain when L4 is enough and when you need L7, including what happens to HTTP/2 and gRPC behind an L4 balancer.
- [ ] Name the main balancing algorithms, a workload each fits, and how least connections goes wrong.
- [ ] Describe active and passive health checks, why checking too deep is a trap, and what fail-open does when every backend is unhealthy.
- [ ] Say where you'd terminate TLS and what that choice costs.
- [ ] Explain why the load balancer itself needs redundancy, and two ways to provide it.
- [ ] Explain connection draining and how a backend learns the real client IP.

## Links

- **Builds on:** [2.3 HTTP versions and TLS](../phase-02-fundamentals/03-http-versions-and-tls.md), [2.4 Forward and reverse proxies](../phase-02-fundamentals/04-forward-and-reverse-proxies.md)
- **Deeper in:** [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md)
- **Used in:** most design problems in phase 11 assume a load balancer in front of the app tier
- **Next:** [5.4 API gateway](04-api-gateway.md)
