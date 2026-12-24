# 9.8 Containers, Serverless and Autoscaling

## Quick Reference

| | |
|---|---|
| Containers vs VMs | A container is an isolated process sharing the host's kernel: starts in about a second, packs densely. A VM has its own kernel: stronger isolation, boots in tens of seconds to minutes |
| Kubernetes basics | Pods (one or more containers sharing an IP) are created by Deployments, reached through Services (a stable name and virtual IP), and scaled by the Horizontal Pod Autoscaler and a node autoscaler |
| Scaling signal and lag | Scale on what saturates first: CPU for CPU-bound work, in-flight requests or latency for I/O-bound services, queue depth or age for workers. New capacity takes tens of seconds to several minutes to arrive (metrics, autoscaler loop, maybe a new node, image pull, warm-up) |
| Serverless | No servers to manage, scales per request and to zero, billed per invocation and duration. Pays off for spiky or low traffic; costs more for steady heavy load, and cold starts add latency |
| Biggest traps | Scaling an I/O-bound service on CPU; scaling app servers until the database falls over; serverless for steady heavy traffic or latency-critical paths |

## What Is This?

Three related ways of running and sizing the stateless compute tier of a system (3.1):

- **Containers** package an application with its dependencies into an image that runs the same way everywhere. **Kubernetes** is the dominant system for running many containers across a cluster of machines: placing them, restarting them, connecting them and scaling them.
- **Autoscaling** changes the number of running instances (and of machines underneath) automatically, based on load.
- **Serverless** functions (AWS Lambda, Google Cloud Run functions, Azure Functions) and serverless containers (Cloud Run, AWS Fargate) go a step further: you provide code or an image, and the platform runs as many copies as there are requests, down to zero, billing only for what runs.

In an interview, these come up when you say "the app tier scales horizontally": the follow-ups are how, on what signal, how fast, and what happens to everything behind it.

## Why Does It Exist?

Running services directly on hand-managed servers has well-known problems: "works on my machine" differences between environments, servers sized for peak load that sit mostly idle, slow manual scaling, and recovery from crashed processes that depends on someone noticing.

- **Containers** fix packaging and density: the same image runs in development, CI and production, and many containers share a machine with resource limits, so hardware is used better than one application per VM.
- **Orchestrators** fix operations at scale: declare "run 20 copies of this image with these resources", and the system keeps that true, replacing failed instances, spreading copies across zones, and rolling out new versions (9.6).
- **Autoscaling** fixes the mismatch between fixed capacity and changing load: traffic often varies 3–10× between night and peak, and paying for peak all day is expensive.
- **Serverless** removes the remaining server management and idle cost entirely, for workloads where that fits.

None of these makes the data tier scale. They make the stateless tier elastic, which moves the bottleneck to the database, caches and downstream services. Much of this page is about not forgetting that.

**Check yourself:** An app tier autoscales from 10 to 100 instances during a spike. Each instance holds a pool of 20 database connections. What happens at the database?

## How It Works

### Containers vs virtual machines

```mermaid
graph TB
  subgraph VM[Virtual machines]
    H1[Hardware] --> HV[Hypervisor]
    HV --> G1[Guest OS kernel] --> A1[App A]
    HV --> G2[Guest OS kernel] --> A2[App B]
  end
  subgraph CT[Containers]
    H2[Hardware] --> OS[Host OS kernel]
    OS --> RT[Container runtime]
    RT --> C1[App A + libs]
    RT --> C2[App B + libs]
  end
```

| | Container | Virtual machine |
|---|---|---|
| Isolation | Process-level, using kernel namespaces (what it can see) and cgroups (what it can use); shares the host kernel | Hardware-level; each VM has its own kernel |
| Start time | Milliseconds to a few seconds, once the image is on the node | Tens of seconds to minutes |
| Size | Image of tens to hundreds of MB | Disk image of GBs |
| Density | Dozens to hundreds per host | A handful to dozens per host |
| Security boundary | Weaker: a kernel exploit can escape to the host | Stronger |

Containers usually run **inside** VMs in the cloud: the VM is the security and billing boundary, and containers pack applications inside it. For untrusted code (multi-tenant platforms, user-submitted code, 9.4), **microVMs** such as Firecracker, which powers AWS Lambda and Fargate, give VM isolation with boot times of around a hundred milliseconds, and sandboxed runtimes like gVisor add a user-space kernel between the container and the host.

Images are built in **layers** (base OS, runtime, dependencies, application code), cached and shared between images, so a code change ships only the top layer. Small images (a slim or distroless base) pull faster, which matters for scale-up time.

### Kubernetes basics

Kubernetes works by **declared desired state**: you submit objects describing what should exist, and controllers continuously work to make reality match.

```mermaid
graph LR
  D[Deployment<br/>image v42, replicas: 6] --> RS[ReplicaSet]
  RS --> P1[Pod]
  RS --> P2[Pod]
  RS --> P3[Pod …]
  HPA[Horizontal Pod Autoscaler] -->|adjusts replicas| D
  S[Service: checkout<br/>stable DNS + virtual IP] -->|routes to ready pods<br/>matching labels| P1
  S --> P2
  S --> P3
  I[Ingress / Gateway] --> S
  CA[Node autoscaler<br/>Cluster Autoscaler / Karpenter] -->|adds nodes for<br/>unschedulable pods| N[(Nodes)]
```

- **Pod:** the smallest unit: one or more containers sharing a network namespace (one IP address) and volumes, scheduled together on one node. Usually one application container, sometimes with sidecars (a mesh proxy, 8.5; a log shipper).
- **Deployment:** declares the image, the number of replicas and the rollout policy for stateless pods; it manages ReplicaSets and performs rolling updates (9.6).
- **Service:** a stable DNS name and virtual IP in front of a changing set of pods selected by labels; traffic goes only to pods that pass their readiness probe. This is Kubernetes' built-in service discovery (8.5). **Ingress** or the **Gateway API** brings external HTTP traffic in.
- **Requests and limits:** each container declares the CPU and memory it **requests** (used by the scheduler to place pods and by the autoscaler to compute utilization) and its **limits** (exceeding the memory limit kills the container; exceeding the CPU limit throttles it, which shows up as latency spikes).
- **Probes:** **readiness** (should this pod get traffic now? It reflects the pod's own state, not shared dependencies like the database, 9.6), **liveness** (is it hung and should be restarted?), **startup** (give slow starters time before liveness applies).
- **Others worth naming:** StatefulSets for pods that need stable identities and storage (databases, Kafka brokers), DaemonSets for one pod per node (agents), Jobs and CronJobs for batch work, ConfigMaps and Secrets for configuration, PodDisruptionBudgets to limit how many pods voluntary maintenance can take down at once.
- **Control plane:** the API server, etcd (the cluster's consistent store, 7.4), the scheduler and controllers. Managed offerings (EKS, GKE, AKS) run it for you.

### Autoscalers

Scaling happens at two levels, and both must work:

- **Horizontal Pod Autoscaler (HPA)** changes a Deployment's replica count based on a metric. Its core rule is proportional: `desired = ceil(current replicas × current metric / target metric)`. At 6 pods averaging 90% CPU against a 60% target, it asks for 9. It runs every 15 seconds by default and, to avoid flapping, waits through a stabilization window (5 minutes by default) before scaling down.
- **Vertical Pod Autoscaler (VPA)** adjusts requests and limits per pod, mostly useful for right-sizing rather than reacting to load.
- **Node autoscalers** (Cluster Autoscaler, Karpenter) add machines when pods can't be scheduled for lack of room, and remove underused ones. Without them, the HPA creates pods that sit in `Pending`.
- **Event-driven autoscaling** (KEDA) scales on external signals such as queue length, Kafka consumer lag or a Prometheus query, and can scale to zero.

```yaml
# HPA scaling a queue worker on backlog per pod instead of CPU.
# External metrics need an adapter (KEDA or prometheus-adapter) serving the external metrics API.
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata: { name: thumbnail-worker }
spec:
  scaleTargetRef: { apiVersion: apps/v1, kind: Deployment, name: thumbnail-worker }
  minReplicas: 2
  maxReplicas: 60            # capped by what downstream systems can take, not by budget alone
  metrics:
    - type: External
      external:
        metric: { name: queue_messages_ready, selector: { matchLabels: { queue: thumbnails } } }
        target: { type: AverageValue, averageValue: "100" }  # aim for ~100 waiting messages per pod
  behavior:
    scaleUp:   { stabilizationWindowSeconds: 0,   policies: [{ type: Percent, value: 100, periodSeconds: 30 }] }
    scaleDown: { stabilizationWindowSeconds: 300, policies: [{ type: Percent, value: 20,  periodSeconds: 60 }] }
```

Scale up fast and down slowly: under-provisioning hurts users immediately, over-provisioning for a few extra minutes only costs money.

### Choosing the scaling signal

Scale on **the resource that saturates first** for that workload. The wrong signal means the autoscaler either never reacts or reacts to the wrong thing.

| Workload | Saturates on | Scale on |
|---|---|---|
| CPU-bound (image processing, JSON-heavy APIs, encryption, compression) | CPU | CPU utilization (relative to requests), around 50–70% target |
| I/O-bound API (waits on a database, cache or other services) | Concurrency: threads, connections, event-loop backlog; latency rises while CPU stays low | Requests in flight per pod, requests per second per pod, or latency against target |
| Queue workers | Backlog | Queue depth per worker, consumer lag, or age of the oldest message |
| Memory-bound (caches, large in-memory models) | Memory | Usually not autoscaled horizontally on memory; size explicitly or shard |
| GPU inference (5.20) | GPU utilization, batch queue | Queue length or tokens per second per replica |

**The I/O-bound case is the common mistake.** A Node.js or Go API that spends most of its time waiting on Postgres may serve at its limit with CPU at 20%: requests queue, latency climbs, timeouts start, and a CPU-based autoscaler sees nothing wrong. Scale it on concurrency or request rate per pod, measured against a capacity established by load testing.

For queue workers, **Little's law** gives the target directly: workers needed = arrival rate × processing time per message, plus headroom to drain backlogs.

```typescript
// Desired workers to keep up with arrivals and drain the existing backlog within a target time.
function desiredWorkers(opts: {
  arrivalsPerSec: number;   // e.g. 400 msg/s
  secondsPerMessage: number; // e.g. 0.25 s of processing per message per worker
  backlog: number;           // messages currently waiting
  drainWithinSec: number;    // e.g. clear the backlog within 120 s
  maxWorkers: number;        // ceiling set by what the database and downstreams can take
}): number {
  const steady = opts.arrivalsPerSec * opts.secondsPerMessage;               // 400 × 0.25 = 100
  const drain = (opts.backlog / opts.drainWithinSec) * opts.secondsPerMessage; // extra to clear the backlog
  return Math.min(Math.ceil((steady + drain) * 1.2), opts.maxWorkers);       // 20% headroom, capped
}
```

### Scale-up lag

Autoscaling is not instant. The time from a spike starting to new capacity serving traffic adds up:

```mermaid
graph LR
  A[Spike starts] --> B[Metric scraped and averaged<br/>15–60 s]
  B --> C[Autoscaler loop notices<br/>~15 s]
  C --> D{Room on<br/>existing nodes?}
  D -->|yes| F[Schedule pod, pull image<br/>seconds to a minute]
  D -->|no| E[Provision a node<br/>~1–5 min]
  E --> F
  F --> G[App start and warm-up:<br/>connections, caches, JIT<br/>seconds to minutes]
  G --> H[Readiness passes,<br/>serving traffic]
```

Typical totals: under a minute when nodes have room and images are cached; several minutes when a node must be added and the application is slow to start. Spikes arrive in seconds, so autoscaling alone can't absorb them (8.7). Ways to shorten or cover the gap:

- **Headroom:** target 50–70% utilization so existing instances absorb the first minutes.
- **Scale on leading signals** (request rate, queue growth) rather than lagging averages.
- **Faster starts:** small images, images pre-pulled on nodes, lazy initialization of rarely used parts, startup snapshots for JVMs.
- **Spare node capacity:** low-priority placeholder pods that get evicted to make room instantly, so pods don't wait for a new node.
- **Scheduled scaling** before known events (a sale, a broadcast).
- **Load shedding and degradation** (8.7) to carry the minutes until capacity arrives.

### Scaling the app tier until the database falls over

Stateless app servers are easy to multiply; most things behind them aren't. When the app tier autoscales, every new instance brings load to the shared dependencies:

- **Connections:** each instance opens a connection pool. 100 instances × 20 connections is 2,000 connections, far past what a typical Postgres primary handles well (its default `max_connections` is 100, and each connection is a process using memory). The database spends its time on connection management and fails for everyone.
- **Query load:** if the database was the bottleneck, more app instances just send more queries to it faster, increasing contention and lock waits, so throughput falls as instances rise.
- **Downstream limits:** a partner API's rate limit, a payment provider's quota, a cache cluster's connection cap.
- **Retry amplification:** when the database slows, more instances with retries (8.6) multiply its load further.

Controls:

- **Cap maximum replicas** at what dependencies can take, derived from load tests, not from budget.
- **Pool connections centrally:** PgBouncer or RDS Proxy in front of Postgres, so thousands of app connections share a small number of database connections; size per-instance pools small.
- **Find the real bottleneck first** (3.1): if latency comes from the database, scale the database (indexes, caching, read replicas, sharding: 10.1, 10.2), not the app tier.
- **Protect the dependency:** bulkheads and concurrency limits per dependency (8.6), and admission control (8.7) so overload is rejected at the edge instead of being passed to the database.

### Serverless

Serverless functions run your code in response to events (HTTP requests via a gateway, queue messages, file uploads, schedules), with the platform managing instances entirely.

How they behave, taking AWS Lambda as the reference:

- **One request per instance at a time** in the standard model. Ten concurrent requests use ten execution environments. (Lambda Managed Instances, a newer option running functions on EC2 capacity, lets one environment serve several requests at once.) Instances are reused for later requests ("warm"), and idle ones are reclaimed after a while.
- **Cold starts:** when no warm instance is free, the platform creates one: start a microVM, load the runtime and your code, run initialization (imports, SDK clients, database connections). That adds roughly 100 ms to over a second, more for large packages and JVM or .NET runtimes. **Provisioned concurrency** keeps a number of instances warm, for a fee, and snapshot-based features shorten JVM starts.
- **Concurrency limits:** an account has a regional concurrency quota (1,000 by default, raisable), shared by all functions, plus a limit on how fast concurrency can grow. One function stuck on a slow dependency can use up the account's concurrency and throttle every other function; **reserved concurrency** per function isolates them (a bulkhead) and caps how hard a function can hit a downstream database.
- **Limits on execution:** a maximum duration (15 minutes for Lambda), memory sizes up to about 10 GB, and limits on payload size. Long jobs, persistent connections and large in-memory state don't fit.
- **Statelessness, enforced:** anything in memory may vanish between requests; state goes to databases, caches and object storage.

```typescript
import { Pool } from "pg";

// Created once per execution environment and reused while it stays warm: don't connect per invocation.
const pool = new Pool({ connectionString: process.env.DATABASE_URL, max: 1 }); // 1 per instance; front Postgres with a proxy

export async function handler(event: { pathParameters: { id: string } }) {
  const { rows } = await pool.query("SELECT id, status FROM orders WHERE id = $1", [event.pathParameters.id]);
  return rows.length
    ? { statusCode: 200, body: JSON.stringify(rows[0]) }
    : { statusCode: 404, body: "" };
}
```

Serverless **containers** (Google Cloud Run, Azure Container Apps, AWS Fargate with an autoscaler) sit between functions and Kubernetes: you ship a container image, the platform scales it (Cloud Run can scale to zero), and one instance can serve many concurrent requests, which suits I/O-bound services better and reduces cold starts.

### The serverless cost model

Functions are billed per request plus **memory × duration** (GB-seconds), including time spent waiting on I/O. That makes the cost proportional to traffic, which is ideal at low or spiky volume and expensive at steady high volume.

A rough comparison for a steady 1,000 requests per second, 100 ms each, 512 MB functions, at typical published Lambda list prices (about $0.20 per million requests and $0.0000167 per GB-second):

- Concurrency: 1,000 × 0.1 s = 100 instances busy at all times.
- Compute: 100 × 0.5 GB = 50 GB-seconds per second ≈ 130 million GB-seconds per month ≈ **$2,200**.
- Requests: 2.6 billion per month ≈ **$500**.
- Total ≈ **$2,700 per month**, before the API gateway in front, which is often charged per request as well and can cost as much again.

The same load on containers, where one instance handles many concurrent I/O-bound requests, might need a handful of modest instances costing a few hundred dollars a month. The picture reverses for a function that runs 10,000 times a day: it costs cents, while the cheapest always-on alternative costs more and needs patching and monitoring.

Rules of thumb:

- **Serverless fits:** spiky or unpredictable traffic, low-volume APIs and internal tools, event handlers (file uploaded, message arrived), scheduled jobs, glue between managed services, and prototypes. Scale to zero and no operations work are real savings.
- **Containers or VMs fit:** steady, heavy traffic (cheaper per request at high utilization), latency-critical paths where cold starts break the p99 target, long-running or stateful work, persistent connections (WebSockets, streaming), and workloads needing special hardware or fine control.

**Check yourself:** A checkout API with a 300 ms p99 target receives steady traffic all day and a 5× spike at lunch. Someone proposes moving it to Lambda to "handle the spike". What would you check first, and what alternative might you propose?

## Trade-offs

- **Containers vs VMs:** containers start faster, pack more densely and make environments consistent; VMs isolate more strongly. Run containers inside VMs for trusted workloads, and microVMs or sandboxes for untrusted code.
- **Kubernetes vs simpler platforms:** Kubernetes gives one portable system for scheduling, discovery, rollouts and autoscaling, at the cost of a large operational surface (upgrades, networking, security). A small team with a few services may be better served by a managed container service or serverless containers.
- **Autoscaling vs fixed capacity:** autoscaling cuts idle cost and follows daily cycles, but lags spikes, can oscillate, and can push load onto dependencies. Fixed capacity is predictable and always warm, but you pay for peak all the time. Most systems combine a fixed floor, autoscaling above it and caps based on downstream limits.
- **Scaling signal choice:** CPU is universal and cheap to read but wrong for I/O-bound work; concurrency and queue metrics match user experience but need custom metrics plumbing.
- **Serverless vs containers:** serverless removes operations and idle cost and scales per request, but adds cold starts, per-request pricing that's expensive at steady volume, execution limits and less control. Containers cost more effort and idle capacity but are cheaper and more predictable at sustained load.
- **Scale up fast vs cost:** aggressive scale-up and slow scale-down protect latency but leave extra instances running; conservative settings save money but risk overload during spikes.

## Numbers to Know

- Container start: under a second to a few seconds with the image cached; image pulls add seconds to a minute for large images. VM boot: tens of seconds to minutes. Firecracker microVM boot: around 125 ms.
- Kubernetes HPA: evaluates every 15 seconds by default; default scale-down stabilization window 5 minutes. Rolling update defaults: 25% surge, 25% unavailable.
- New node provisioning: about 1–5 minutes depending on cloud, instance type and autoscaler.
- Typical CPU target for autoscaling: 50–70% of requests, to leave room for spikes and scale-up lag.
- Postgres default `max_connections`: 100; each connection is a backend process using several MB or more.
- Lambda: 15-minute maximum duration, memory 128 MB to about 10 GB, default regional concurrency quota 1,000. Cold starts: about 100 ms to over 1 s depending on runtime and package size.
- Lambda list prices (x86, typical region): about $0.20 per million requests and $0.0000167 per GB-second. A steady 1,000 req/s at 100 ms and 512 MB costs on the order of $2,700 per month in function charges alone.

## Gotchas

- **Scaling an I/O-bound service on CPU.** A service waiting on databases and other services saturates on connections and concurrency while CPU stays low, so the autoscaler never fires while latency climbs. Scale on in-flight requests, request rate per pod or latency, with capacity per pod established by load testing.
- **Scaling app servers until the database falls over.** Each new instance adds connections and queries; past a point, more instances mean more contention and less throughput, and connection storms can take the database down. Cap max replicas by what dependencies can take, pool connections through a proxy, and scale the actual bottleneck.
- **Serverless for steady heavy traffic or latency-critical paths.** Per-request and per-GB-second pricing becomes several times the cost of containers at sustained volume, and cold starts land in the p99 of latency-sensitive endpoints. Use serverless for spiky, low-volume and event-driven work; use containers for steady, heavy and latency-critical services.
- **No node autoscaling,** so new pods sit in `Pending`.
- **Missing or wrong resource requests,** which break both scheduling and utilization-based autoscaling; tight CPU limits that throttle latency-sensitive services.
- **Readiness probes that pass before the app is warm,** sending traffic to instances that time out, or that check the shared database, so one database blip pulls every pod out of the Service at once.
- **Serverless functions opening a database connection per invocation,** or one runaway function using the whole account's concurrency.
- **Expecting autoscaling to absorb a sudden spike** without headroom or load shedding.

**Check yourself:** A queue worker's HPA scales on CPU at 70%. The queue backlog grows from 1,000 to 200,000 messages over an hour while CPU sits at 35%. What's happening, and what should it scale on?

## Interview Questions

**Q (High): What metric would you autoscale on for a typical API service, and why not just CPU?**

Answer: The one that saturates first. For CPU-bound work, CPU utilization relative to requests at around 50–70% is fine. Most APIs are I/O-bound: they wait on databases, caches and other services, so they run out of concurrency (threads, connections, event-loop capacity) while CPU stays low. Scale those on in-flight requests or request rate per pod, or on latency against target, with per-pod capacity found by load testing. Queue workers scale on backlog per worker or message age. Add a minimum floor and a maximum based on what downstreams can take.

The trap: "HPA on 70% CPU" for every service. Scaling an I/O-bound service on CPU means the autoscaler never reacts while latency and timeouts climb.

**Q (High): Your app tier autoscales well, but during spikes the database falls over. What's going on and what do you do?**

Answer: Every new app instance brings a connection pool and more queries. Connections multiply past what the database handles, and if the database was already the bottleneck, more app instances only add contention and retries. Cap maximum replicas at what the database can sustain, put a connection pooler (PgBouncer, RDS Proxy) in front with small per-instance pools, add concurrency limits and circuit breakers per dependency, and shed load at the edge when the database is saturated. Then scale the database itself: fix queries and indexes, add caching and read replicas, and shard writes if needed.

The trap: "raise maxReplicas so the app tier can absorb the spike". That keeps scaling app servers until the database falls over, treating "the app tier is stateless" as "the system scales".

**Q (Medium): When is serverless a good choice, and when isn't it?**

Answer: Good for spiky or unpredictable traffic, low-volume APIs, event-driven handlers, scheduled jobs and glue between managed services: it scales per request and to zero, and there are no servers to run. Poor for steady, heavy traffic, because pay-per-request and per-GB-second pricing becomes several times the cost of well-utilized containers; for latency-critical paths, where cold starts hit the p99; and for long-running work, persistent connections or large in-memory state. It also needs care with database connections and account-wide concurrency limits.

The trap: "always serverless, since there are no servers to manage and it scales to anything". That puts steady heavy traffic or latency-critical paths on serverless, paying several times the cost and putting cold starts in the p99.

**Q (Medium): Why doesn't autoscaling handle a sudden traffic spike, and what fills the gap?**

Answer: The pipeline is slow relative to a spike: metrics are averaged over tens of seconds, the autoscaler runs every 15 seconds or so, pods must be scheduled, a new node may take minutes, images must be pulled, and the app must start and warm up. That's from under a minute to several minutes, against a spike that arrives in seconds. Cover it with headroom (target 50–70% utilization), scaling on leading signals, faster startup, spare node capacity held by low-priority placeholder pods, scheduled scaling before known events, and load shedding and degradation for the rest.

The trap: "the HPA will handle it", with targets near 90% and no headroom or load shedding for the minutes before new pods are ready.

**Q (Medium): Explain pods, Deployments and Services in Kubernetes.**

Answer: A pod is one or more containers that share an IP address and volumes and are scheduled together on a node; it's the unit Kubernetes runs. A Deployment declares the desired image, replica count and rollout strategy for stateless pods and keeps that many running, replacing failures and performing rolling updates. A Service gives a stable DNS name and virtual IP to a changing set of pods selected by labels, sending traffic only to pods that pass readiness checks. The HPA changes a Deployment's replica count, and a node autoscaler adds machines when pods don't fit.

The trap: treating pods as durable servers. They are replaced freely, so nothing that matters can live only on a pod's local disk or memory.

**Q (Medium): Estimate the monthly cost of an API at a steady 1,000 requests per second, 100 ms each, on Lambda with 512 MB, and compare it with containers.**

Answer: Concurrency is 1,000 × 0.1 s = 100 environments busy all the time. Compute is 100 × 0.5 GB = 50 GB-seconds every second, about 130 million GB-seconds a month, roughly $2,200 at about $0.0000167 per GB-second; 2.6 billion requests at $0.20 per million add about $500, so around $2,700, before an API gateway that may charge per request too. If those 100 ms are mostly waiting on a database, a few container instances each serving many concurrent requests handle the same load for a few hundred dollars. At 10,000 requests a day the comparison flips: the function costs cents and an always-on service costs more.

The trap: counting only CPU time. Functions bill memory × wall-clock duration, including time spent waiting on I/O, so an I/O-bound function pays for every millisecond it waits.

**Q (Medium): One Lambda function started timing out on a slow downstream API, and soon unrelated functions in the same account were being throttled. Why, and how do you prevent it?**

Answer: Concurrency is a shared regional pool per account. Slow invocations hold their execution environments longer, so the stuck function's concurrency climbs (arrival rate × duration) until it consumes the whole quota, and every other function gets throttled. Set **reserved concurrency** on functions so each has a guaranteed share and a ceiling, which acts as a bulkhead and also caps how hard a function can hit a downstream database. Add short timeouts and circuit breakers on the dependency, and alert on throttles and concurrency per function.

The trap: "serverless scales automatically, so one function can't affect another". Scaling is bounded by an account-wide quota, and a slow dependency turns into high concurrency.

**Q (Low): What's a cold start and how do you reduce its impact?**

Answer: When a serverless platform has no idle warm instance for a request, it creates one: starts a sandbox, loads the runtime and code, and runs initialization, adding about 100 ms to over a second before the handler runs. Reduce it with small deployment packages and fast runtimes, lazy loading of rarely used dependencies, initializing clients outside the handler so warm invocations reuse them, snapshot-based start features for JVMs, and provisioned concurrency for latency-sensitive functions. For consistently latency-critical endpoints, run containers instead.

The trap: pinging functions on a timer to "keep them warm", which keeps only one instance warm and does nothing when concurrency rises.

**Q (Low): You're building a platform that runs customers' code. Are containers enough isolation?**

Answer: Not on their own. Containers share the host kernel and isolate through namespaces and cgroups, so one kernel vulnerability or misconfiguration (privileged mode, a mounted host path, extra capabilities) lets code escape to the host and reach other tenants. For untrusted code, put a stronger boundary underneath: microVMs such as Firecracker (VM isolation with boot times around 125 ms, as Lambda and Fargate use) or a user-space kernel like gVisor, plus seccomp, a non-root user, no network or an allowlisted egress proxy, and strict CPU, memory and process limits. Trusted internal services can share hosts as ordinary containers inside VMs.

The trap: "each customer gets their own container, so they're isolated". A container is not a security boundary for hostile code.

## Self-Assessment

- [ ] Compare containers, VMs and microVMs on isolation, start time and density.
- [ ] Explain pods, Deployments, Services, probes, requests and limits, and the two levels of autoscaling.
- [ ] Choose a scaling signal for CPU-bound, I/O-bound and queue-based workloads, and size workers with Little's law.
- [ ] Break down scale-up lag and list ways to shorten or cover it.
- [ ] Explain how autoscaling the app tier can overload the database, and the controls that prevent it.
- [ ] Estimate the cost of a serverless workload and decide between serverless and containers.

## Links

- **Builds on:** [3.1 Scalability](../phase-03-non-functional/01-scalability.md)
- **Next:** [10.1 Scaling reads](../phase-10-scaling-patterns/01-scaling-reads.md)
