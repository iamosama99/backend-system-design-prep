# 5.16 Distributed logging

## Quick Reference

| | |
|---|---|
| Goal | Collect logs from every service and machine into one place where they can be searched, correlated and kept cheaply |
| Format | Structured (JSON or similar) with standard fields: timestamp, level, service, message, context, and a trace or request ID propagated across every service |
| Pipeline | App → local agent → Kafka (buffer) → processors → hot search store + cheap archive |
| Keeping cost down | Log levels, sampling of high-volume success logs, short hot retention, archive in object storage |
| Biggest traps | Logging everything at full volume; secrets and personal data in logs |

## What Is This?

Every service writes logs: records of what it did, what went wrong, and the context around it. In a distributed system those logs are spread over thousands of containers that come and go, often deleted along with the container. Distributed logging is the pipeline that gets them off each machine, into a central store where engineers can search across all services ("show every log line for request `abc123`", "all errors from the payment service in the last 10 minutes"), and keeps them for as long as needed at a reasonable cost.

Common stacks: the ELK/EFK stack (Elasticsearch or OpenSearch, Logstash or Fluentd/Fluent Bit, Kibana), Grafana Loki, and commercial services such as Datadog, Splunk and Cloud Logging.

## Why Does It Exist?

Metrics (5.9) tell you something is wrong; logs tell you what happened in a specific case: the exception, the input that triggered it, the decision the code made. Without central logging, debugging means guessing which of hundreds of instances handled the request, logging in to it, and hoping the container still exists. Logs are also needed for security investigations and audit trails, which must outlive the machines that produced them.

The challenge is volume. A busy system easily produces terabytes of logs a day, so the pipeline must absorb spikes, keep search fast for recent data, and stop storage and indexing cost from exceeding the cost of the system being logged.

**Check yourself:** A user reports a failed checkout at 14:32. Six services were involved, each running 40 instances. What do you need in place to find that request's logs in under a minute?

## How It Works

```mermaid
graph LR
  subgraph Each host or pod
    APP[Service writes JSON to stdout] --> AG[Agent: Fluent Bit / Vector / OTel collector]
  end
  AG --> K[[Kafka: buffer]]
  K --> PR[Processors: parse, enrich, redact, sample, route]
  PR --> HOT[(Hot store: search index, 7-14 days)]
  PR --> ARC[(Object storage archive: months-years)]
  HOT --> UI[Search UI / alerts]
  ARC -.->|rehydrate on demand| HOT
```

### Structured logs

Write logs as structured records with consistent field names, not free-form strings:

```typescript
logger.info({
  msg: "payment authorized",
  service: "checkout",
  traceId: ctx.traceId,
  userId: ctx.userId,        // an internal ID, not an email or name
  orderId: order.id,
  amountCents: order.totalCents,
  provider: "stripe",
  latencyMs: elapsed,
});
// {"level":"info","time":"2026-12-13T14:32:07.123Z","msg":"payment authorized","service":"checkout","traceId":"4bf92f...","orderId":"9001",...}
```

Structured logs can be filtered and aggregated by field (`service:checkout AND level:error AND provider:stripe`) without fragile regular expressions, and stay parseable as code changes. Agree on a common schema across services (OpenTelemetry's log data model is a good base): timestamp in UTC, level, service name and version, host or pod, trace and span IDs, and an event name or message.

Log **levels** control volume: DEBUG off in production by default, INFO for significant events (not every function call), WARN for handled problems, ERROR for failures that need attention. Being able to raise a level for one service at runtime, without a deploy, makes debugging possible without permanently high volume.

### Collection agents

Services write to stdout or a local file; an agent on each host (or a sidecar per pod) tails the logs, adds metadata (host, pod, container, region), batches them and ships them on. Agents decouple the application from the pipeline: the app never blocks on a network call to log. Agents buffer to local disk if the next stage is unavailable, and must handle log rotation and container restarts without losing or duplicating too much. Use lightweight agents (Fluent Bit, Vector, the OpenTelemetry Collector), since they run on every node and compete with the services for CPU and memory.

### A Kafka pipeline

Putting Kafka (5.12) between the agents and the storage backends absorbs bursts: an incident that multiplies error logs, or a backend that slows down for maintenance, fills the topic instead of overflowing agents' buffers or dropping logs. It also decouples producers from consumers: the same log stream can feed the search store, an archive writer, a security analytics system and a metrics extractor, each reading at its own pace, and logs can be replayed into a rebuilt index.

Processors (Logstash, Vector, Flink or custom consumers) parse and normalize records, enrich them (add deployment version, geo from IP), **redact** sensitive fields, sample, and route to destinations by type and retention.

Partition the topic by something that spreads load (service plus host, or random), not by a single field like log level, which would send most traffic to one partition.

### Storage and indexing

Two kinds of store serve different needs:

- **A hot, searchable store** for recent logs: Elasticsearch/OpenSearch index every field for fast arbitrary search, at a high storage and memory cost (the index is often comparable in size to the raw logs). Loki indexes only a few labels (service, environment, level) and stores compressed log chunks in object storage, scanning chunks at query time: much cheaper to store, slower for searches not narrowed by labels. Columnar stores (ClickHouse) handle structured logs and aggregations efficiently.
- **A cold archive** in object storage (5.14): compressed (often 5–10x), cheap, kept for months or years for compliance and rare investigations, queried with batch tools (Athena, Spark) or rehydrated into the hot store when needed.

Time-based indexes or partitions (one index per day) make retention simple: drop whole indexes when they expire instead of deleting individual records.

### Retention tiers

| Tier | Typical retention | Store | Use |
|---|---|---|---|
| Hot | 7–14 days | Search index on SSD | Live debugging, incident response |
| Warm | 2–8 weeks | Cheaper nodes, fewer replicas, or label-indexed store | Recent investigations |
| Cold / archive | Months to years | Compressed files in object storage | Compliance, audits, security forensics |

Different log types deserve different retention: audit and security logs may need a year or more by regulation; debug-level application logs rarely need more than days. Keep personal data no longer than its purpose and the law (such as GDPR) allow.

### Sampling

Not every log line is worth storing. Keep 100% of errors, warnings and audit events, but sample high-volume, low-value logs: successful health checks, routine request logs from a service handling 100,000 requests per second. Options:

- **Head sampling:** decide per request at the start (keep 1%) and log consistently for that request, so sampled requests have complete logs. The decision is made before anyone knows whether the request will fail, so error and warning lines must bypass it and always be kept.
- **Rate-based limits:** keep at most N identical messages per minute per service and count the rest, which stops a log storm from one bug.
- **Tail-based decisions:** buffer a request's logs briefly and keep them all if the request failed or was slow, otherwise sample; more expensive but keeps exactly the interesting cases.

Turn high-volume, repetitive events into metrics instead: a counter of requests by status is far cheaper than a log line per request.

### Correlation IDs

A request crossing six services produces logs in six places. To reassemble them, generate an ID at the edge (or accept a trusted one from the client), propagate it in a header on every downstream call and every message put on a queue, and include it in every log line. With distributed tracing, use the W3C `traceparent` header's trace ID as the correlation ID, so logs, traces and metrics exemplars all link together (9.5). Then "show everything for trace `4bf92f…`" returns the request's full story across services.

The propagation must be automatic (middleware for HTTP and gRPC, wrappers for queue producers and consumers, context passing in async code), because a single service that drops the header breaks the chain for everything downstream.

### Secrets and personal data

Logs are copied to many systems, kept for a long time and read by many people, so anything sensitive in them is widely exposed. Common leaks: authorization headers and tokens, passwords in failed-login logs, API keys in URLs, full request bodies containing card numbers or health data, emails and phone numbers. Defenses:

- Log allow-listed fields, not whole request objects or headers.
- Redact known sensitive fields in the logging library, and again in the pipeline as a safety net (pattern-based scrubbing of tokens, card numbers).
- Use internal IDs instead of names and emails.
- Restrict access to logs, and audit who searches them.
- Treat a secret found in logs as compromised: rotate it, and purge the affected logs.

### Cost

Logging cost grows with volume × indexing × retention, and commercial services often charge per GB ingested and per GB indexed. Levers, roughly from most to least effective: don't emit low-value logs (or turn them into metrics); sample routine success logs; shorten hot retention and move older data to the archive; index fewer fields (or use a label-indexed store); compress. Track log volume per service, and make teams see their own logging cost, since one chatty service often accounts for most of the bill.

**Check yourself:** A service logs the full request body of every API call at INFO level. Name two problems this causes, one about cost and one about security.

## Trade-offs

- **Full-text indexing vs label indexing:** indexing every field makes any search fast but costs storage, memory and ingestion CPU; label-only indexing (Loki) is far cheaper but slow for searches across unlabeled fields.
- **Completeness vs cost:** keeping every log line is simple and expensive; sampling and level control cut cost but can lose the one line you needed, which is why errors are never sampled.
- **Agent buffering vs freshness:** bigger buffers and batches make the pipeline robust and efficient but delay logs reaching search by seconds.
- **Self-hosted vs vendor:** a vendor removes operations work but per-GB pricing grows with volume; self-hosting is cheaper at scale but is another distributed system to run.

## Numbers to Know

- Volume: a busy service can produce GBs to TBs of logs a day; a large company, petabytes a month.
- Compression of text logs: commonly 5–10x.
- Search-index storage: often 1–1.5x the raw log size including the index, before replication.
- Typical hot retention: 7–14 days; audit logs often 1 year or more.
- Agent-to-searchable latency: usually seconds.

## Gotchas

- Logging everything at full volume until the pipeline is the bottleneck: a log storm during an incident fills agents, Kafka and the search cluster, so the logs you need most arrive late or are dropped, and the bill grows with every chatty service. Use levels, sampling, rate limits on repetitive messages, and metrics instead of per-request logs.
- Secrets or personal data in logs: tokens, passwords and personal details copied into a widely accessible, long-retained store. Allow-list fields, redact in the library and the pipeline, and rotate anything that leaks.
- Logs with no request ID to correlate: without a propagated trace or request ID in every line, following one request across services means guessing by timestamps. Propagate the ID automatically through HTTP, gRPC and queues.
- Unstructured log messages that need regular expressions to parse and break when wording changes.
- Logging synchronously to a remote endpoint from the request path, so a slow logging backend slows the service.

**Check yourself:** During an outage, your log pipeline's lag goes from 5 seconds to 40 minutes. Why does this happen exactly when you need logs, and what would prevent it?

## Interview Questions

**Q (High): Design centralized logging for 500 microservices producing about 20 TB of logs a day.**

Answer: First the volume: 20 TB a day is about 230 MB/s on average, perhaps 700 MB/s at peak (incidents and daily peaks run about 3x). Services write structured JSON to stdout, with a common schema including service, level and trace ID. A lightweight agent on each node (Fluent Bit or the OpenTelemetry Collector) tails the logs, adds metadata, buffers to disk and ships batches to Kafka, which absorbs bursts and lets several consumers read the stream: at about 10 MB/s per partition, 96–128 partitions with headroom, and a day of retention (20 TB × 3 replicas = 60 TB) so an indexer outage doesn't drop logs. Processors parse, enrich, redact sensitive fields, sample routine logs and route by type. A hot search store (OpenSearch with daily indexes, or Loki for lower cost) keeps 7 days for debugging: 140 TB raw, about 340 TB of SSD with the index (about 1.2x) and one replica; an archive writer stores compressed files in object storage for months or years, queryable by batch tools: at about 7x compression, roughly 3 TB a day, or 1 PB a year. Control cost with levels, sampling and per-service volume reports.

The trap: logging everything at full volume until the pipeline is the bottleneck. 20 TB a day only stays manageable if volume is controlled at the source, not just absorbed downstream.

**Q (High): How do you make sure sensitive data doesn't end up in logs?**

Answer: Defense in layers. In code, log explicit, allow-listed fields rather than whole request objects, headers or bodies, and use internal IDs instead of emails and names. In the logging library, redact known sensitive keys (password, token, authorization, card number) automatically. In the pipeline, scrub patterns (bearer tokens, card numbers, keys) as a safety net before storage. Restrict and audit access to log search, and keep retention short for logs that might contain personal data. If a secret is found in logs, rotate it immediately and purge the affected records.

The trap: secrets or personal data in logs, protected only by "developers know not to log that". The leak usually comes from logging a whole object or header map that someone later added a field to.

**Q (Medium): How do you find all the logs for one user's failed request across ten services?**

Answer: With a correlation ID: a trace ID generated at the edge, propagated in headers on every HTTP and gRPC call (W3C `traceparent`) and in the metadata of every queue message, and written into every log line by the logging library from the request context. Then a single search on that trace ID returns the request's logs from every service, in order. Make propagation automatic through middleware and client wrappers, because one service that forgets breaks the chain for everything after it. Return the ID to the user in error responses, so support can find the request from a report.

The trap: logs with no request ID to correlate, so investigations rely on matching timestamps across services, which fails under real traffic.

**Q (Medium): A service handling 100,000 requests per second produces most of your log volume. How would you sample its logs without losing the ones you need?**

Answer: Sample by value, not uniformly. Keep every error, warning and audit event. For routine request logs, make a per-request decision at the edge (keep, say, 1%) and propagate it with the trace context, so a kept request has complete logs in every service and a dropped one has none, rather than random fragments everywhere. Where it matters, add tail-based keeping: buffer a request's lines briefly in the agent or collector and keep them all if the request failed or was slow. Rate-limit repeated identical messages per service, so one bug's log storm doesn't swamp the pipeline. Record the sample rate on each kept line so counts can be scaled back up, and move per-request success data into metrics, which are cheaper and exact.

The trap: "keep 1% of all lines at random". It drops 99% of the errors, and it breaks correlation, since each service keeps a different 1% of the same request.

**Q (Medium): Your logging bill has doubled in six months. How would you bring it down?**

Answer: Measure first: volume and cost per service and per log type; one or two services usually dominate. Then, in order of impact: stop emitting low-value logs (debug left on, per-request success logs, health checks), turning them into metrics where they're useful; sample routine success logs while keeping all errors; rate-limit repetitive messages; shorten hot retention and move older logs to compressed object storage; index fewer fields, or move high-volume, rarely searched logs to a label-indexed store like Loki. Show each team its own logging cost so volume stays under control.

The trap: only negotiating a cheaper storage tier. Most cost comes from logs that shouldn't be emitted or indexed at all.

**Q (Low): Why put Kafka between log agents and the search cluster?**

Answer: To absorb bursts and decouple stages. Log volume spikes exactly during incidents, and the search cluster can slow down during merges, upgrades or heavy queries. Without a buffer, agents fill their local buffers and start dropping logs, or block. With Kafka, the spike fills a durable topic and the indexers catch up afterwards. It also allows several consumers (search, archive, security analytics) to read the same stream independently, and replaying logs into a rebuilt index.

The trap: "agents can write straight to Elasticsearch; the bulk API is fast enough". It is on an average day; during an incident, or while the cluster merges or upgrades, the agents' buffers fill and they drop logs or block.

## Self-Assessment

- [ ] Describe the pipeline from a service's stdout to a searchable store and an archive.
- [ ] Define a structured log schema and explain why levels and runtime level changes matter.
- [ ] Explain correlation IDs and how they're propagated across HTTP calls and queues.
- [ ] Design retention tiers and sampling rules that keep cost under control without losing errors.
- [ ] List ways secrets and personal data leak into logs and the defenses against each.

## Links

- **Builds on:** [5.9 Distributed monitoring](09-distributed-monitoring.md), [5.12 Pub-sub and Kafka](12-pub-sub-and-kafka.md)
- **Deeper in:** [9.5 Tracing and alerting](../phase-09-security-and-operations/05-tracing-and-alerting.md), [9.3 Encryption and secrets](../phase-09-security-and-operations/03-encryption-and-secrets.md)
- **Next:** [5.17 Task scheduler](17-task-scheduler.md)
