# 8.5 Service Discovery and Service Mesh

## Quick Reference

| | |
|---|---|
| Service discovery | How a service finds the current network addresses of healthy instances of another service, as instances come and go |
| Client-side vs server-side | Client-side: the caller looks up instances in a registry and picks one. Server-side: the caller sends to one stable address (a load balancer or virtual IP) that picks for it |
| Registries | Consul, etcd, ZooKeeper, Eureka; in Kubernetes, the API server plus cluster DNS (`orders.shop.svc.cluster.local`) |
| Service mesh | A proxy beside every service instance (a sidecar) handles mTLS, retries, timeouts, load balancing, traffic splitting and metrics, configured centrally by a control plane |
| Biggest traps | Hard-coded hosts; retries configured in both the mesh and the app, multiplying load; a mesh for a handful of services |

## What Is This?

In a system with many services (8.4), each service runs as many instances that start, stop, move and fail all the time: autoscaling adds ten instances, a deploy replaces all of them, a machine dies. Their IP addresses change constantly.

**Service discovery** is how a caller finds out, at the moment it makes a call, which instances of `orders` exist and are healthy, and where they are. It has two parts: a **registry** that holds the current list, and a **lookup** path that callers use to read it.

A **service mesh** goes further. It puts a small proxy next to every instance; all traffic in and out of the service goes through it. The proxies do discovery and load balancing, and also encrypt traffic with mutual TLS, apply retries and timeouts, split traffic for canaries, and report metrics, all configured from one place without changing application code.

## Why Does It Exist?

With three servers that never change, a config file with their addresses works. That stops working when:

- **Addresses change constantly.** Containers get new IPs on every restart; autoscaling changes the instance count every few minutes.
- **Instances fail.** A caller needs to stop sending to a dead or unhealthy instance within seconds, not after someone edits a config file.
- **Every service repeats the same plumbing.** Each team writes its own retries, timeouts, TLS setup, load balancing and metrics, in each language, differently.
- **Security between services.** Inside a data center, traffic between services is often unencrypted and unauthenticated: anything that gets onto the network can call the payments service.

Discovery solves the first two. A mesh solves the last two, by moving the plumbing out of each application into shared infrastructure.

**Check yourself:** A service's config lists `10.0.3.17:8080` as the address of the inventory service. List three everyday events that will break it.

## How It Works

### Registration

Instances get into the registry in one of two ways:

- **Self-registration:** the instance registers itself on startup and sends heartbeats, or holds a lease that expires if it stops renewing (an etcd lease with a TTL, a Consul TTL check, a Eureka heartbeat). If it crashes, the lease lapses and it's removed.
- **Third-party registration:** the platform registers instances for them. Kubernetes is the common case: when a pod becomes **ready** (its readiness probe passes), the control plane adds its IP to the service's endpoints; when it fails the probe or terminates, it's removed. The application does nothing.

Either way, **health** decides membership. An instance that is running but can't serve (database connection lost, still warming up) must fail its readiness check so it leaves the pool; otherwise discovery happily routes traffic to it.

### Client-side discovery

The caller queries the registry, caches the list of instances, and picks one itself for each request:

```mermaid
graph LR
  A[Checkout instance<br/>with discovery client] -->|lookup: which instances of orders?| R[(Registry)]
  R -->|reply: 10.0.1.5, 10.0.2.8, 10.0.3.2| A
  A -->|call, choosing an instance itself| O2[orders 10.0.2.8]
  O1[orders 10.0.1.5] -.registers.-> R
  O2 -.registers.-> R
  O3[orders 10.0.3.2] -.registers.-> R
```

- **Pros:** no extra hop; the client can use smart load balancing (least outstanding requests, zone-aware routing), and balances per request, which suits gRPC's long-lived HTTP/2 connections (8.2).
- **Cons:** every client in every language needs the discovery library, and logic is spread across all callers. Netflix's Eureka with its client-side balancer is the classic example; gRPC's built-in resolvers and load-balancing policies are a modern one.

```typescript
// A minimal client-side discovery client: watch the registry, cache healthy instances,
// and spread calls across them.
class DiscoveryClient {
  private instances: string[] = [];
  private next = 0;

  constructor(private readonly registry: Registry, private readonly service: string) {
    // Watch rather than poll per request: the registry pushes changes, and lookups stay local.
    registry.watch(service, (healthy) => {
      this.instances = healthy.map((i) => `${i.host}:${i.port}`);
    });
  }

  pick(): string {
    if (this.instances.length === 0) throw new Error(`no healthy instances of ${this.service}`);
    return this.instances[this.next++ % this.instances.length]; // round robin
  }
}
```

If the registry becomes unreachable, the client keeps using its last known list rather than failing every call: stale addresses are better than none.

### Server-side discovery

The caller sends every request to one stable name or address; something in between knows the instances and picks one:

```mermaid
graph LR
  A[Checkout] -->|orders.shop.svc.cluster.local| LB[Load balancer or<br/>virtual IP]
  LB --> O1[orders pod]
  LB --> O2[orders pod]
  LB --> O3[orders pod]
  REG[(Registry / control plane)] -.endpoints.-> LB
```

- **Pros:** clients need nothing but DNS and HTTP; language-independent.
- **Cons:** an extra component to run and scale, and a possible extra hop. Examples: an AWS load balancer with an autoscaling group registering targets, or a Kubernetes Service.

### Kubernetes discovery

Kubernetes combines both registration and server-side discovery:

1. A **Service** named `orders` in namespace `shop` selects pods by label. The control plane tracks ready pods' IPs as its endpoints (EndpointSlices).
2. Cluster DNS (CoreDNS) resolves `orders.shop.svc.cluster.local` (or just `orders` from inside the namespace) to a stable **ClusterIP**, a virtual IP.
3. On each node, kube-proxy (iptables or IPVS rules, or an eBPF data plane such as Cilium) rewrites connections to the ClusterIP to one of the ready pod IPs.

The balancing happens **per connection**, at layer 4. For HTTP/1.1 clients that open many connections, that spreads load fine. For gRPC or HTTP/2, where one connection carries all requests, every request from a client goes to one pod. The fixes are a **headless Service** (`clusterIP: None`), whose DNS returns all pod IPs so a client-side balancer can use them, an L7 proxy, or a mesh.

**Shutdown races deregistration.** When a pod is deleted, Kubernetes sends SIGTERM and starts removing the pod from the Service's endpoints at the same time. The removal takes a few seconds to reach every node's kube-proxy, external load balancers and client-side caches, so requests keep arriving after the signal. A server that exits on SIGTERM drops them. Keep serving through that window: a `preStop` hook that sleeps a few seconds (or a delay in the SIGTERM handler), then stop accepting new connections, finish in-flight requests and exit, all within `terminationGracePeriodSeconds` (30 seconds by default).

### Registries

| Registry | Notes |
|---|---|
| Kubernetes API + CoreDNS | Built in; third-party registration via readiness probes. The default inside Kubernetes |
| Consul | Service catalog with health checks, a DNS interface and an HTTP API; works across VMs, containers and data centers; Raft for consistency among its servers |
| etcd | A consistent key-value store (Raft, 7.4) with watches and leases. Kubernetes stores its state in it; used directly for registration via leased keys |
| ZooKeeper | Consistent store with ephemeral nodes that vanish when a session dies; used by older Hadoop/Kafka-era systems |
| Eureka | Netflix's registry; deliberately favours availability, serving possibly stale lists during partitions |
| DNS (plain) | Universal, but TTLs and client-side caching mean slow updates, and it carries no health or weight information |

A registry is on the critical path of every call's setup, so it must be highly available. The consistent ones (etcd, Consul, ZooKeeper) run 3 or 5 nodes for a majority quorum; clients cache results so a registry outage doesn't immediately stop traffic.

DNS-based discovery has a classic failure: clients that cache DNS answers longer than the TTL (older JVMs cached forever by default) keep calling IPs that no longer belong to the service. Set short TTLs and make sure clients honour them, or prefer a watch-based mechanism.

### Service mesh

A mesh has two parts:

- **Data plane:** a proxy (commonly Envoy; Linkerd uses its own Rust proxy) deployed as a **sidecar** in every pod. iptables rules redirect all the pod's inbound and outbound traffic through it. The application thinks it's calling `http://orders`; the sidecar does the rest.
- **Control plane:** (Istio's istiod, Linkerd's control plane, Consul) watches the registry and the mesh's configuration, and pushes routing rules, endpoints and certificates to every proxy.

```mermaid
graph LR
  subgraph checkoutPod["Pod: checkout"]
    A[checkout app] --> SA[sidecar proxy]
  end
  subgraph ordersPod["Pod: orders"]
    SB[sidecar proxy] --> B[orders app]
  end
  SA -->|mTLS, retries, timeouts,<br/>load balancing, metrics| SB
  CP[Control plane] -.config, endpoints, certificates.-> SA
  CP -.-> SB
```

What it provides without application changes:

- **Mutual TLS between all services.** The control plane acts as a certificate authority, issues each workload a short-lived certificate encoding its identity (often a SPIFFE ID such as `spiffe://cluster.local/ns/shop/sa/checkout`), and rotates them automatically. Every call is encrypted, and each side knows who the other is.
- **Authorization policy** on that identity: "only `checkout` may call `payments` on `POST /charges`".
- **Load balancing** per request at L7, with outlier detection that ejects instances returning errors.
- **Retries, timeouts and circuit breaking** configured per route (8.6).
- **Traffic splitting:** send 5% of traffic to version 2 for a canary, route by header for testing in production, mirror traffic to a new version (9.6).
- **Uniform metrics and tracing:** request rate, errors and latency for every service pair, in every language, plus trace headers propagated (the application still has to forward trace headers it receives to its outgoing calls, 9.5).

A newer variant avoids per-pod sidecars: Istio's ambient mode uses one shared proxy per node for mTLS and L4, and optional per-service proxies for L7 features, which cuts the resource cost.

### What a mesh costs

- **Latency:** every call passes through two extra proxies (the caller's sidecar and the receiver's). Each adds a small amount, usually well under a millisecond at the median and more at the tail and under load. Negligible for most services; significant for chatty, latency-critical paths with many hops.
- **Resources:** a sidecar per pod, each using CPU and tens of MB or more of memory. With thousands of pods, that's a lot of machines.
- **Operational complexity:** the control plane is now critical infrastructure; upgrades touch every pod; misconfiguration (a bad routing rule, an expired root certificate) can break all service-to-service traffic at once.
- **Debugging:** a failed call may be the app, the caller's sidecar, the receiver's sidecar or the policy. Engineers need to understand Envoy's configuration and logs.

### Retries in two places

The most common mesh mistake is configuring retries in the mesh while the application's HTTP client also retries:

- The app makes up to 3 attempts; the caller's sidecar retries each up to 3 times: up to 9 requests reach the receiver for one logical call.
- If the receiver is struggling because it's overloaded, that's 9 times the load at exactly the wrong moment, and it can turn a slowdown into an outage (8.6).

Pick **one layer** to own retries for each call. A common split: the mesh retries only failures where the request provably never reached the application (a failed connection attempt, or an HTTP/2 stream the server refused without processing) and enforces timeouts, while the application owns retries that require knowing whether an operation is idempotent. A connection reset after the request was sent is not in the safe group: the server may already have done the work. 8.6 is the reference for which failures are safe to retry; its retry budgets cap the total either way.

**Check yourself:** A gRPC client in Kubernetes calls a Service backed by 10 pods. You scale to 20 pods, but CPU stays high on the original 10. Why, and what are two fixes?

## Trade-offs

- **Client-side vs server-side discovery:** client-side avoids a hop and enables smarter, per-request balancing, but needs a library in every language. Server-side keeps clients trivial but adds a component and often balances per connection.
- **Platform discovery (Kubernetes) vs a separate registry (Consul):** within one Kubernetes cluster, built-in Services and DNS are enough. A separate registry helps when services span VMs, several clusters or data centers.
- **Consistent vs available registry:** consistent registries (etcd, Consul, ZooKeeper) never give conflicting answers but need a quorum; availability-first registries (Eureka) keep serving during partitions, possibly with stale lists. Because clients cache anyway and stale addresses are filtered by health checks, many systems prefer availability here.
- **Mesh vs libraries:** a mesh gives uniform mTLS, policy, traffic control and metrics across every language, at the cost of extra proxies, resources and a critical control plane. A shared library (or gRPC's built-in features) is cheaper but has to be implemented and upgraded per language. A mesh pays off with many services, several languages, or a mandate for encryption and identity between all services.
- **Sidecar vs node-level proxy (ambient):** sidecars give per-workload isolation; node proxies reduce resource cost and simplify upgrades.

## Numbers to Know

- Kubernetes Service DNS name: `<service>.<namespace>.svc.cluster.local`.
- Consistent registries: 3 or 5 nodes, tolerating 1 or 2 failures.
- Health check and lease intervals: typically every 5–10 seconds, with removal after 2–3 missed checks; so a dead instance can receive traffic for 10–30 seconds unless callers also eject on errors.
- Mesh overhead per hop: usually sub-millisecond at the median, more at p99; per sidecar, tens of MB of memory and a share of a CPU core under load.
- Retry multiplication: attempts per layer multiplied together (3 in the app × 3 in the mesh = 9).

## Gotchas

- **Hard-coded hosts.** IPs or hostnames in config break on every restart, scale-out and failover. Use discovery: the platform's service names, or a registry.
- **Retries configured in both the mesh and the app, multiplying load.** Up to 9 requests per call with 3 attempts in each, arriving during an overload. Own retries in one layer per call, and cap them with a retry budget.
- **A mesh for a handful of services.** A few services in one language don't need sidecars, a control plane and the operational burden; platform discovery and a good client library are enough.
- **Liveness without readiness,** so instances that are running but not able to serve stay in the pool.
- **Exiting immediately on SIGTERM,** while endpoint removal is still propagating, so every deploy drops a few requests. Sleep in `preStop`, then drain.
- **gRPC behind connection-level balancing,** so new instances get no traffic. Use headless Services with client-side balancing, or an L7 proxy or mesh.
- **Clients caching DNS beyond its TTL,** calling instances that are long gone.
- **No plan for registry failure.** Clients should keep their last known list.

## Interview Questions

**Q (Medium): How do services find each other when instances come and go constantly?**

Answer: Through a registry that tracks healthy instances, and a lookup path. Instances register themselves with heartbeats or leases, or the platform registers them; in Kubernetes, a pod's IP joins its Service's endpoints when its readiness probe passes. Callers either query the registry and pick an instance themselves (client-side discovery, which allows per-request balancing), or call a stable name such as `orders.shop.svc.cluster.local`, where a virtual IP, load balancer or proxy picks an instance (server-side discovery). Clients cache the list and keep it if the registry is unreachable.

The trap: hard-coded hosts in configuration, which break on every restart and scale-out.

**Q (Medium): Compare client-side and server-side discovery.**

Answer: Client-side: the caller holds the instance list and chooses, with no extra hop and smarter balancing (least outstanding requests, zone awareness), and per-request balancing that suits HTTP/2 and gRPC; but every client in every language needs the library. Server-side: the caller sends to one address and an intermediary chooses, so clients stay simple and language-independent, but there's an extra component to scale, often another hop, and balancing may be per connection. Kubernetes Services are server-side by default; a headless Service hands pod IPs to clients for client-side balancing.

The trap: assuming Kubernetes Services balance per request, when kube-proxy balances per connection.

**Q (Medium): What does a service mesh give you, and what does it cost?**

Answer: A proxy beside each instance, configured by a control plane, gives mutual TLS with automatic certificate rotation and workload identity, authorization policies between services, per-request load balancing with outlier ejection, timeouts, retries and circuit breaking, traffic splitting for canaries and mirroring, and uniform metrics, all without code changes in any language. It costs two extra proxy hops per call, a sidecar's CPU and memory per pod, a control plane that becomes critical infrastructure, and harder debugging. It pays off with many services and languages or a requirement for mTLS everywhere.

The trap: a mesh for a handful of services, where its cost and complexity outweigh what it adds.

**Q (Medium): You're rolling out a mesh, and your services' HTTP clients already retry. How do you split retry responsibility?**

Answer: One layer owns retries for each call, because attempts multiply across layers (3 in the app × 3 in the sidecar is 9 requests per logical call, arriving while the receiver is struggling; 8.6 has the arithmetic). Give the mesh the failures that are safe for any request: connection attempts that failed, and streams the server refused without processing. Have the mesh enforce per-route timeouts and outlier ejection too. Leave retries that depend on idempotency (timeouts, resets after the request was sent, 503s on writes) to the application, which knows whether the operation is idempotent or carries a key. Turn off the app's retries for whatever the mesh now handles, and cap the total with a retry budget.

The trap: "keep both, more retries means more resilience": retries configured in both the mesh and the app, multiplying load during an incident.

**Q (Low): You scale a gRPC service from 10 to 20 pods, but the original 10 stay overloaded. Why?**

Answer: gRPC multiplexes all calls over long-lived HTTP/2 connections, and a Kubernetes ClusterIP Service balances by connection, so each client keeps sending everything to the pod it first connected to. New pods only get traffic from new connections. Fixes: a headless Service plus gRPC's client-side load balancing (round robin across all pod IPs), an L7 proxy or mesh that balances per request, or limiting connection age so clients reconnect periodically.

The trap: adding more pods and expecting load to spread.

**Q (Low): How does a service mesh provide mutual TLS without changing application code?**

Answer: The control plane runs a certificate authority. Each workload's sidecar gets a short-lived certificate identifying the workload (a SPIFFE ID derived from its namespace and service account), rotated automatically, often every day or less. Traffic from the app is redirected through its sidecar, which opens a TLS connection to the receiving sidecar; each presents its certificate and verifies the other's. The apps talk plain HTTP to their local sidecar. Authorization policies can then allow or deny calls based on the verified identity rather than IP addresses.

The trap: thinking network location (being inside the cluster) is enough to trust a caller.

**Q (Low): Every deploy causes a short burst of connection errors, even though readiness probes are set up. Why?**

Answer: Pod shutdown and endpoint removal happen in parallel. Kubernetes sends SIGTERM and starts removing the pod from the Service's endpoints at the same moment, but kube-proxy rules, external load balancers and client-side caches take a few seconds to catch up. A server that exits as soon as it gets SIGTERM refuses or resets requests still being routed to it. The fix is to keep serving for that window (a `preStop` sleep of a few seconds), then stop accepting new connections, finish in-flight requests and exit within the termination grace period.

The trap: "the readiness probe takes care of it", when readiness only affects routing after the change propagates and doesn't delay the shutdown.

## Self-Assessment

- [ ] Explain registration by self-registration and by the platform, and why readiness matters.
- [ ] Compare client-side and server-side discovery, with examples.
- [ ] Explain how a Kubernetes Service resolves and balances, and why that's a problem for gRPC.
- [ ] Describe what a service mesh's data plane and control plane do, and what it costs.
- [ ] Explain how retries multiply across layers and how to prevent it.

## Links

- **Builds on:** [5.3 Load balancer](../phase-05-building-blocks/03-load-balancer.md), [8.4 Monolith vs microservices](04-monolith-vs-microservices.md)
- **Next:** [8.6 Resilience patterns](06-resilience-patterns.md)
