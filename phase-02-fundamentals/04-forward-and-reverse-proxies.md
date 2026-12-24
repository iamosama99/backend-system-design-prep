# 2.4 Forward and reverse proxies

## Quick Reference

| | |
|---|---|
| Forward proxy | Sits in front of clients, hides them from the server (corporate web proxy, a backend's egress proxy) |
| Reverse proxy | Sits in front of servers, hides them from the client (Nginx, Envoy, HAProxy) |
| Common jobs | TLS termination, caching, compression, routing, request buffering |
| Vs load balancer | An L7 load balancer is a reverse proxy whose main job is spreading load; an L4 load balancer forwards connections or packets and doesn't read HTTP at all |
| Vs API gateway | A gateway adds auth, rate limiting and request shaping on top of what a plain reverse proxy does — see 5.4 |

## What Is This?

A proxy is an intermediary that forwards requests on behalf of someone else. Which side it represents is the whole distinction: a **forward proxy** represents the *client* — it sits between a client and the wider internet, and the server it talks to doesn't know (or care) who the original client was. A **reverse proxy** represents the *server* — it sits between the internet and a group of backend servers, and the client doesn't know (or care) which actual server handled the request.

## Why Does It Exist?

A forward proxy exists to control or hide what's on the client side: a company proxy enforcing browsing policy and logging, or a privacy proxy hiding a user's real IP from the sites they visit (a VPN plays a similar role, though it tunnels at the network layer rather than proxying requests). In a backend, the same idea appears as an **egress proxy**: services send their outbound calls through it, so one place enforces which external hosts may be called, logs them, and gives them a fixed source IP that partners can allow-list. A reverse proxy exists to control what's on the server side: hiding how many servers there are, terminating TLS in one place instead of every server managing its own certificate, caching repeated responses, and routing a path to whichever backend actually serves it — without the client needing to know any of that topology.

**Check yourself:** If a client sends a request through a reverse proxy, does the client know which specific backend server actually handled it?

## How It Works

```mermaid
graph LR
  subgraph fwd["Forward proxy"]
    C1[Client] --> FP[Forward proxy] --> S1[Internet / origin servers]
  end
```

```mermaid
graph LR
  subgraph rev["Reverse proxy"]
    C2[Clients] --> RP[Reverse proxy] --> S2a[Backend server 1]
    RP --> S2b[Backend server 2]
    RP --> S2c[Backend server 3]
  end
```

### What a reverse proxy does

- **TLS termination**: holds the certificate, decrypts incoming HTTPS, and may forward plaintext (or re-encrypted) traffic to backends — see 2.3 for why this is a common place to terminate.
- **Caching**: can serve a repeated response directly without forwarding to a backend at all.
- **Compression**: compresses responses (gzip/Brotli) so backends don't each need to do it.
- **Routing**: directs a request to the right backend based on path, hostname or headers (`/api/*` to one service, `/static/*` to another).
- **Buffering**: can accept a slow client's request fully before forwarding it, so a backend thread isn't held open waiting on a slow upload — and buffer a backend's response so a slow client doesn't hold a backend connection open either.

Nginx, Envoy and HAProxy are the common software reverse proxies, with different strengths:

- **Nginx**: a web server and reverse proxy; good at serving static files, TLS termination and caching, configured with files that are reloaded.
- **HAProxy**: a dedicated high-performance load balancer at L4 (TCP) or L7 (HTTP), known for detailed health checks and connection handling.
- **Envoy**: built for service-to-service traffic. Its configuration is pushed over an API (xDS) while it runs, and it emits detailed metrics and traces per request.

Envoy in particular is also the proxy typically run as a **sidecar** — a proxy process deployed alongside each service instance (one per pod, in Kubernetes terms) rather than as one shared layer in front of everything. A fleet of sidecars, centrally configured, is what forms a service mesh: each service talks to its local sidecar, and the sidecars handle TLS, retries, and routing between services uniformly.

### How proxies relate to load balancers and API gateways

These three overlap in behavior but differ in primary intent:

- A **reverse proxy** is about routing and intermediation generally — it might send every request to the same single backend.
- A **load balancer** (5.3) is specifically about distributing requests across *multiple* backend instances to spread load. An L7 load balancer is mechanically a specialized reverse proxy: it ends the client's HTTP connection and opens its own to a backend. An L4 load balancer is not: it forwards TCP connections or even individual packets without reading HTTP, and in direct-server-return setups the response skips it entirely.
- An **API gateway** (5.4) adds concerns above plain proxying: authentication, rate limiting, request aggregation across multiple backend calls, protocol translation. A gateway is usually built on reverse-proxy mechanics but does more.

In practice: a reverse proxy *can* load-balance, and an L7 load balancer *is* a reverse proxy doing one job well. The terms get used loosely, but an interviewer listening for precision wants you to name which of these three jobs — plain intermediation, load distribution, or API-level concerns — a given component is actually doing.

**Check yourself:** Is Envoy running as a per-service sidecar a "reverse proxy," a "load balancer," both, or neither?

## Trade-offs

A reverse proxy adds a hop and, if misconfigured, a bottleneck or single point of failure — a single proxy instance in front of many backends just moves the single-point-of-failure problem from "one server" to "one proxy," unless it's itself deployed redundantly (multiple instances behind a load balancer, or one per service as a sidecar). Centralizing TLS and caching at a proxy layer simplifies backends but makes the proxy layer's correctness and capacity critical — a bug or capacity limit there affects every backend behind it at once.

## Gotchas

- Mixing up reverse proxy, load balancer, and API gateway as if they're interchangeable terms — they overlap mechanically but differ in intent, and naming the wrong one in an interview signals imprecision about what the component is actually for.
- Treating a single proxy instance as resilient by default — without redundancy, it's a new single point of failure sitting in front of every backend.

**Check yourself:** If a single Nginx instance sits in front of ten backend servers and that instance crashes, what happens to all ten backends from the client's perspective?

## Interview Questions

**Q (High): What's the difference between a forward proxy and a reverse proxy?**

Answer: A forward proxy represents and sits in front of the client — the server being contacted doesn't know who the real client is, only that a proxy is asking. A reverse proxy represents and sits in front of the server(s) — the client doesn't know which actual backend handled its request. Forward proxies are about controlling/hiding what's on the client side (corporate browsing policy, a backend's egress proxy); reverse proxies are about controlling what's on the server side (TLS termination, routing, caching, hiding backend topology).

The trap: defining them only by position ("in front of X") without saying whose identity each one is hiding from the other side — that's the part that actually distinguishes them.

**Q (High): You add one Nginx reverse proxy in front of your three app servers. What new problem have you created, and how do you fix it?**

Answer: A single point of failure. Before, losing one app server cost a third of capacity; now, losing the proxy takes down everything behind it, so the availability of the whole site is capped by one box. Fix it like any other tier: run at least two proxy instances, and give clients a way to reach whichever is healthy, such as a floating virtual IP with keepalived, DNS with health checks, or a managed cloud load balancer in front of the proxies. The proxy's own configuration then has to be identical across instances and deployed together.

The trap: treating a single proxy instance as resilient because "it's just Nginx and it never crashes". Hosts get rebooted, patched and lose their zone; a box every request depends on needs redundancy regardless of how stable the software is.

**Q (Medium): A partner API only accepts calls from IP addresses on its allow-list, but your services run on autoscaled instances whose IPs change. What do you do?**

Answer: Send those outbound calls through a fixed egress point: a NAT gateway with static IPs, or an egress forward proxy (a small redundant pool with fixed addresses). The partner allow-lists those few addresses, and instances can come and go freely. A forward proxy also gives you one place to restrict which external hosts services may call, to log every outbound call, and to hold the partner's credentials so they aren't spread across services. Like any shared hop it needs at least two instances, or the partner integration has a single point of failure.

The trap: allow-listing each instance's IP, or pinning the service to fixed instances so its IPs don't change. Both break the moment the group autoscales or a host is replaced.

**Q (Medium): What problem does running a proxy as a per-service sidecar solve that a single shared reverse proxy doesn't?**

Answer: A shared reverse proxy is a single piece of infrastructure every service depends on — a bottleneck and a blast radius for misconfiguration or capacity limits. A sidecar runs one proxy instance per service instance, so TLS, retries and routing logic are applied uniformly but the failure and capacity domain is per-instance, not shared. This pattern, scaled across a fleet with central configuration, is what a service mesh is. The costs are real, though: every call between services now passes through two proxies (the caller's and the callee's), each adding a small amount of latency; every pod carries the proxy's CPU and memory, which across thousands of pods adds up to a large share of the fleet; and upgrading the proxy means rolling every pod. This is why some meshes now run one shared proxy per node instead of one per pod.

The trap: saying sidecars are free because the hop is local. The hop is cheap, but there are two per call, and the per-pod CPU and memory, multiplied across the fleet, is usually the cost that decides whether a mesh is worth it.

**Q (Medium): Where does a reverse proxy end and an API gateway begin?**

Answer: An API gateway is a reverse proxy specialized for APIs, and an L7 load balancer is a reverse proxy specialized for spreading load (an L4 one isn't a reverse proxy at all: it forwards connections without reading HTTP). A reverse proxy forwards requests and handles transport concerns: TLS termination, compression, caching, buffering, routing by host or path. An API gateway adds API-level concerns on top: authenticating the caller, per-client rate limits and quotas, request and response transformation, aggregating several backend calls into one, and API keys and usage analytics. Many gateways are built on reverse-proxy engines (Envoy, Nginx), so the line is about responsibility, not software. In a typical architecture, a load balancer spreads traffic, the gateway applies API policy, and service-level proxies or sidecars handle internal hops.

The trap: mixing up reverse proxy, load balancer and API gateway as interchangeable names. In an interview, say which job each box does; one product can do all three, but the jobs are different.

**Q (Low): Why would a reverse proxy buffer a client's request before forwarding it to a backend?**

Answer: Without buffering, a backend thread or connection stays occupied for as long as a slow client takes to finish sending its request body — tying up backend capacity on client-side slowness it has no control over. By accepting and buffering the full request first, the proxy only forwards to the backend once the data is ready, so the backend's resources are held only for the fast, local proxy-to-backend hop.

The trap: assuming buffering is only about responses — it protects backend capacity on the request side too, especially against slow uploads.

## Self-Assessment

- [ ] I can say, for any given proxy, whose side it represents and whose identity it's hiding from the other party.
- [ ] I can distinguish reverse proxy, load balancer and API gateway by primary intent, not just position in the request path.
- [ ] I can explain why an unreplicated reverse proxy is a new single point of failure.
- [ ] I can say when a backend uses a forward (egress) proxy and what it gives you.
- [ ] I can state what a sidecar costs, not just what it solves.

## Links

- **Builds on:** [2.3 HTTP versions and TLS](03-http-versions-and-tls.md)
- **Deeper in:** [5.3 Load balancer](../phase-05-building-blocks/03-load-balancer.md), [5.4 API gateway](../phase-05-building-blocks/04-api-gateway.md)
- **Next:** [2.5 RPC and abstractions](05-rpc-and-abstractions.md)
