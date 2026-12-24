# 5.9 Distributed monitoring

## Quick Reference

| | |
|---|---|
| Three signal types | Metrics (cheap numbers over time), logs (detailed events), traces (one request's path across services) |
| Collection | Pull (the monitoring system scrapes targets, as Prometheus does) or push (services send to a collector) |
| What to watch first | The four golden signals: latency, traffic, errors, saturation |
| Storage | Time-series databases, with downsampling and retention tiers to keep long history cheap |
| Biggest trap | High-cardinality labels (user ID, request ID) that multiply the number of time series until the store falls over |

## What Is This?

Monitoring is how you know whether a system is working, from the outside and the inside, without logging in to each machine. Every service, host and dependency reports measurements; a monitoring system collects them, stores them as time series, shows them on dashboards and raises alerts when something crosses a threshold. In a distributed system with hundreds of services and thousands of instances, it's the only way to answer "is it broken, where, and since when?"

This page covers the monitoring system itself: what it collects, how, and how it stores it. Alerting, SLO burn rates and tracing in depth are in 9.5; the logging pipeline is in 5.16.

## Why Does It Exist?

In a single-server system you can look at the server. In a distributed one, a user's request touches a load balancer, a gateway, several services, caches, queues and databases, across machines that come and go. Failures are partial: one zone slow, one shard erroring, one instance out of memory. Without central monitoring you learn about problems from users, and then guess where to look.

Monitoring turns that around: problems show up as a change in a graph or an alert, ideally before users notice, and the data narrows down which component and which change caused it. It's also what makes the earlier topics measurable: you can't hold an SLO (3.7) or find the next bottleneck (5.1) without it.

**Check yourself:** Your checkout service returns errors for 2% of requests, all from one of six instances. Which signal type would show you that fastest: metrics, logs or traces?

## How It Works

```mermaid
graph LR
  subgraph Services
    S1[Service + metrics endpoint] 
    S2[Service + agent]
  end
  P[Collectors / scrapers] -->|pull /metrics| S1
  S2 -->|push| P
  P --> TS[(Time-series database)]
  TS --> D[Dashboards]
  TS --> AL[Alert evaluator] --> N[Paging / chat]
  RUM[Browser / app telemetry] --> P
  PROBE[External probes, other provider] --> EXT[External alerting service] --> N
  AL -. heartbeat .-> EXT
```

### Metrics, logs and traces

| | Metrics | Logs | Traces |
|---|---|---|---|
| What | Numeric measurements over time, aggregated (request count, latency histogram, CPU) | Timestamped records of individual events, often structured | The path of one request through every service, as a tree of timed spans |
| Answers | Is something wrong? How much? Since when? | What exactly happened in this case? | Where did this request spend its time? Which service failed? |
| Cost per event | Tiny: counters are incremented in memory and sampled | Large: every event is stored | Large: usually sampled |
| Good for | Dashboards, alerts, trends, capacity planning | Debugging specific failures, audits | Latency breakdowns, finding the failing hop in a call chain |

They work together: a metric alert says the error rate rose; a trace of a failing request shows which downstream call failed; logs from that service show the exception. Linking them, with exemplars (trace IDs attached to metric samples) and trace IDs in every log line, is what makes this fast.

### What a metric is

A metric is a name plus labels plus values over time, such as `http_requests_total{service="checkout", status="500", region="eu-west"}`. Each unique combination of name and label values is a separate **time series**. Common types:

- **Counter:** only goes up (requests served, errors). You graph its rate.
- **Gauge:** goes up and down (memory in use, queue depth, connections open).
- **Histogram:** counts observations into buckets (requests under 10 ms, under 50 ms...), so percentiles can be computed across many instances afterwards.

Percentiles can't be averaged: the average of 20 instances' p99s isn't the fleet's p99. Histograms solve this, since buckets from many instances can be added and the percentile computed from the total. The result is only as precise as the bucket boundaries: with buckets at 100 ms and 500 ms, a p99 of "somewhere between them" is all you get, so put boundaries around the SLO threshold.

### Push vs pull collection

**Pull** (Prometheus): each service exposes a `/metrics` endpoint with its current counters; the monitoring system discovers targets (from Kubernetes, Consul, cloud APIs) and scrapes each one every 10–60 seconds.

- The monitor controls the load and knows immediately when a target stops answering (a failed scrape is itself a signal).
- Short-lived jobs that finish between scrapes are missed unless they push to a gateway.
- The scraper must be able to reach every target over the network.

**Push** (StatsD, OpenTelemetry exporters, most commercial agents): services or a local agent send metrics to a collector.

- Works for short-lived jobs, serverless functions and targets behind NAT or firewalls.
- A silent service looks the same as a dead one unless you explicitly alert on missing data.
- A burst of clients can overload the collector, so it needs buffering and backpressure.

Both are common, and many setups mix them: an agent on each host or cluster scrapes local targets, then pushes the samples to a central store. The real question is whether "no data" is detected and alerted on.

### Time-series storage and downsampling

Time-series databases (Prometheus's own storage, Thanos, Cortex/Mimir, VictoriaMetrics, InfluxDB, M3) are optimized for this shape of data: appends of (timestamp, value) per series, queries over ranges of time across many series. They compress heavily, because consecutive timestamps are evenly spaced and consecutive values are similar (delta and XOR encodings bring a sample to around 1–2 bytes).

History is kept cheap with **downsampling** and **retention tiers**: raw 15-second samples for a couple of weeks, 5-minute aggregates for months, 1-hour aggregates for years. Downsampled data keeps min, max, sum and count per interval, so trends and capacity planning still work, but a 30-second spike from last March is gone. Long-term data usually lives in object storage, queried through a layer like Thanos or Mimir.

### Scaling the monitoring system

At large scale the monitoring system is itself a distributed system. Take 10,000 hosts with 1,000 series each: 10 million active series, scraped every 15 seconds, is about 670,000 samples per second, or roughly 1 MB/s and 86 GB a day after compression. One Prometheus server can't hold that, so the pieces are split:

- **Collection** is sharded: each scraper takes a share of the targets (by hash of the target, or one per cluster or team), with two replicas per shard so a scraper failure leaves no gap.
- **Ingestion** goes to a horizontally scaled store (Mimir, Cortex, M3, VictoriaMetrics) that partitions series by a hash of their labels across ingester nodes, writes each sample to several of them, keeps recent data in memory and flushes compressed blocks to object storage. Some setups put a queue such as Kafka between collectors and store to absorb bursts and store outages.
- **Queries** fan out: recent data from the ingesters, older data from object storage, merged and deduplicated across replicas.
- **Alert evaluation** runs as a redundant pair (or sharded by rule group), with the alert router deduplicating notifications so a page is sent once.

### Cardinality

The cost of a metrics system is driven by the number of active time series, and that's the product of the label values. `http_requests_total` with labels for 50 endpoints, 5 status classes, 3 regions and 200 instances is 150,000 series: manageable. Add a `user_id` label with 10 million users and it becomes trillions in principle, and in practice the series created by active users exhaust the store's memory, slow every query and sometimes take the monitoring system down.

Rules: labels should have a small, bounded set of values (endpoint, status class, region, instance); never IDs (user, request, order, session), raw URLs with IDs in the path, or free-text error messages. Per-user or per-request detail belongs in logs and traces, which are built for high-cardinality data.

### Server-side and client-side errors

Server-side metrics only see requests that reached your servers. They miss DNS failures, TLS errors, CDN problems, network drops and anything the load balancer rejected before your code ran, so a server can report 100% success while users can't reach it. Measure from the client side as well:

- **Load balancer and CDN metrics**, which see requests your app never did.
- **Real user monitoring (RUM):** the browser or mobile app reports page load times, failed requests and JavaScript errors.
- **Synthetic probes:** scripted requests from several external locations every minute, which catch total outages even when there's no real traffic.

Also separate error classes: 4xx are usually the client's fault (but a sudden spike in 401s or 404s can mean your deploy broke something), 5xx are yours.

### The four golden signals

For every user-facing service, watch:

1. **Latency:** how long requests take, as percentiles (p50, p99), separately for successes and failures, since fast failures can make latency look better while things are broken.
2. **Traffic:** demand, in requests per second (or messages, or bytes).
3. **Errors:** the rate of failed requests, explicit (5xx) and implicit (a 200 with wrong content, a response slower than the SLO).
4. **Saturation:** how full the most constrained resource is (CPU, memory, connections, queue depth, disk), which predicts trouble before latency shows it.

For resources, the related USE method covers utilization, saturation and errors; for request-driven services, the RED method covers rate, errors and duration. These give every service a standard first dashboard.

### Dashboards

A useful dashboard answers one question quickly. Typically: a top-level service health board with the golden signals per service and region; a board per service with its dependencies; and capacity boards for databases and queues. Put a deploy marker on graphs, since "what changed?" is the first question in most incidents. Show percentiles, not averages, and show rates per second, not raw counters.

### Monitoring the monitor

If the monitoring system shares a failure domain with the system it watches, the same outage takes out both, and you're blind exactly when you need to see. Guards:

- Run monitoring and alerting in a different zone, region or account from production, or use an external provider for at least the critical alerts.
- External probes from outside your network and outside your cloud, so a network-level outage still produces an alert.
- A **dead man's switch:** an alert that always fires, routed to an external service that pages you if it *stops* arriving. If the alerting pipeline dies, you find out.
- Alert on missing data, not just bad values: a series that stops reporting is a signal.
- Keep the monitoring system simpler and more reliable than what it monitors, with minimal dependencies on production services (its own DNS, its own storage).

**Check yourself:** Your Prometheus server runs in the same Kubernetes cluster as the services it scrapes, and alerts go through the cluster's network. The cluster's network fails. What alerts do you receive?

## Trade-offs

- **Metrics vs logs vs traces:** metrics are cheap and fast to query but lose detail; logs keep every detail but cost much more to store and search; traces show the request path but are usually sampled. Use metrics to detect, traces to locate, logs to explain.
- **Pull vs push:** pull gives the monitor control and built-in liveness detection but needs network reach and misses short-lived jobs; push works anywhere but needs explicit missing-data alerts and protection against overload.
- **Resolution vs cost:** 10-second scrapes catch short spikes but double the samples of 20-second scrapes; long raw retention costs storage; downsampling saves cost but loses short events.
- **Self-hosted vs vendor:** a vendor removes operations work and lives in a separate failure domain, but costs scale with series count and data volume; self-hosting (Prometheus plus Thanos or Mimir) is cheaper at scale but is itself a distributed system to run.

## Numbers to Know

- Typical scrape interval: 15–60 seconds.
- Compressed sample size in modern time-series stores: around 1–2 bytes.
- A single Prometheus server handles on the order of a few million active series; beyond that, shard or use a horizontally scalable backend.
- Example retention: raw data 15 days, 5-minute rollups for a year or more.
- Cardinality: series = product of label values; one ID-valued label can multiply series by millions.

## Gotchas

- High-cardinality labels: a user ID, request ID or raw URL as a metric label multiplies the number of time series until the store runs out of memory or queries time out. Keep labels bounded; put per-user and per-request detail in logs and traces.
- Monitoring in the same failure domain as the system it watches: a zone, cluster or network outage takes out the monitoring too, and alerts never fire. Run alerting separately, probe from outside, and use a dead man's switch.
- Averages hiding problems that percentiles show: an average latency of 80 ms can hide a p99 of 3 seconds for the heaviest users. Store histograms, graph p50, p99 and p999, and never average percentiles across instances.
- Server-side metrics only: a DNS, TLS or CDN failure never reaches your servers, so they report everything as healthy. Add client-side and synthetic monitoring.
- Treating "no data" as "no problem": a crashed service stops reporting errors too.

**Check yourself:** A dashboard shows average p99 latency across 40 instances as 120 ms. Why can't you trust that number, and what would you show instead?

## Interview Questions

**Q (High): A teammate adds a `user_id` label to the request latency metric so they can debug slow users. What happens?**

Answer: Every distinct user creates new time series, multiplied by every other label combination (endpoint, status, instance, histogram buckets). With millions of active users that's hundreds of millions of series: the time-series database's memory use explodes, ingestion slows or fails, queries time out, and the monitoring system may go down for everyone. The per-user question belongs elsewhere: record the user ID in structured logs and trace attributes, which are designed for high-cardinality data, and keep metric labels to bounded sets like endpoint, status class and region. If per-customer metrics are truly needed, limit them to a small, fixed set (top enterprise accounts) or a separate analytics pipeline.

The trap: high-cardinality labels overwhelming the time-series store. A metric's cost is the number of distinct label combinations, not the number of metrics.

**Q (High): How would you make sure you still get alerted when the outage takes down your own monitoring?**

Answer: Put alerting outside the failure domain it watches. Run the monitoring and alerting stack in a different zone or region (or account) from production, or use an external service for the critical alerts. Add synthetic probes from outside your network that check the user-facing endpoints every minute. Set up a dead man's switch: an always-firing alert that an external service expects to receive regularly, and that pages someone if it stops arriving, which catches a dead alerting pipeline. Alert on missing data, since a crashed service or scraper produces silence, not errors. And keep the monitoring system's own dependencies minimal: it shouldn't need production DNS, databases or auth to send a page.

The trap: monitoring in the same failure domain as the system it watches. A cluster-wide or region-wide failure then silences the alerts at the moment they matter most.

**Q (High): What would you put on the first dashboard for a new service?**

Answer: The four golden signals, per endpoint and per region: latency as p50, p99 and p999 from histograms (separately for successful and failed requests), traffic as requests per second, errors as a rate split into 4xx and 5xx, and saturation of the tightest resource (CPU, memory, connection pool usage, queue depth). Add the same signals for its main dependencies (database, cache, downstream services) and deploy markers on every graph. That's enough to answer "is it broken, how badly, since when, and did a deploy cause it?" in under a minute.

The trap: averages hiding problems that percentiles show. A dashboard of average latency stays flat while the slowest 1% of requests, often the heaviest users, get dramatically worse.

**Q (Medium): Pull-based or push-based metrics collection: which would you choose?**

Answer: Pull (Prometheus-style) by default for long-running services: the monitor controls scrape rate, so services can't overload it, and a failed scrape directly tells you a target is down. Push for things that don't fit: short-lived batch jobs and serverless functions that may finish between scrapes, and targets the monitor can't reach through the network. In practice many setups mix them, for example an agent on each host that collects locally and pushes onward. Whichever you choose, alert on missing data, because with push a dead service just goes quiet.

The trap: choosing push "because it's simpler" and alerting only on bad values. When a pushing service dies it simply goes quiet, and with no alert on missing data, the dashboard shows no errors while the service is down.

**Q (Medium): Your servers report 99.99% success, but users report the site is down. How is that possible?**

Answer: Server-side metrics only count requests that reached your servers. If DNS is failing, a TLS certificate expired, the CDN or load balancer is rejecting traffic, or a network path is broken, those requests never arrive, and your servers' success rate stays perfect, often with lower traffic. Detect this with signals measured outside your servers: load balancer and CDN error metrics, synthetic probes from external locations, and real user monitoring from browsers and apps. A drop in traffic below the expected level for the time of day is also a useful alert.

The trap: measuring availability only from the server. Users experience the whole path, and many failures happen before the request reaches your code.

**Q (Medium): Why can't you average p99 latencies across instances, and what do you do instead?**

Answer: Percentiles don't combine by averaging. If one instance has a p99 of 2 seconds and nineteen have 100 ms, the average of p99s is 195 ms, but the fleet's actual p99 depends on how many requests each served and how the distributions overlap; it may be close to 2 seconds if the slow instance takes a big share. Record latency as histograms (counts per bucket) on each instance, sum the buckets across instances, then compute the percentile from the combined histogram. Most metrics systems do this natively.

The trap: dashboards that average pre-computed percentiles. They look reasonable and are mathematically meaningless.

**Q (Low): How do you keep two years of metrics history without the storage cost growing out of control?**

Answer: Downsample and tier. Keep raw samples (every 15 seconds) for a short window, such as two weeks, for incident debugging. Keep 5-minute aggregates (min, max, sum, count, histogram buckets) for months, and 1-hour aggregates for years, for trends and capacity planning. Store older data in object storage, queried through a layer like Thanos or Mimir. Drop metrics nobody queries, and limit cardinality, which is the main driver of storage. The cost is that short spikes in old data are smoothed away, which is acceptable for long-range questions.

The trap: keeping full-resolution data forever "just in case". The storage cost grows linearly, and almost nobody queries 15-second resolution from last year.

## Self-Assessment

- [ ] Explain what metrics, logs and traces are each for, and how they link together during an incident.
- [ ] Explain push vs pull collection and how each detects a dead target.
- [ ] Estimate the number of time series a metric produces from its labels, and spot a high-cardinality label.
- [ ] List the four golden signals and design a first dashboard from them.
- [ ] Explain why server-side metrics miss some outages and what to add.
- [ ] Describe how to keep alerting working when production fails.

## Links

- **Deeper in:** [9.5 Tracing and alerting](../phase-09-security-and-operations/05-tracing-and-alerting.md), [5.16 Distributed logging](16-distributed-logging.md), [3.7 SLIs, SLOs and SLAs](../phase-03-non-functional/07-slis-slos-slas.md)
- **Used in:** [11.26 Metrics monitoring and alerting](../phase-11-design-problems/26-metrics-monitoring.md)
- **Next:** [5.10 Distributed cache](10-distributed-cache.md)
