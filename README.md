# Backend System Design Interview Prep: Study Index

154 topics, built one at a time from [PLAN.md](PLAN.md). Check off each topic as you study it. Priority: **High** expect it in most interviews and study first, Medium comes up often but not every time, Low rare or a senior/staff follow-up.

Short on time? Do every High topic first, then the revision pages (phase 13).

## Phase 0: Setup

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [x] | 0.1 | 0.1 Scaffold the repo | – | a folder for every phase; `README.md` with every topic's link, priority, one-line summary and a study checkbox; `CLAUDE.md` pointing Claude… |
| [x] | 0.2 | 0.2 Pilot two topics | – | writes 5.3 Load balancer and 11.1 TinyURL ahead of their turn, so you can judge depth, style and length before the rest are written |

## Phase 1: Interview playbook

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [x] | 1.1 | [1.1 How the interview works](phase-01-interview-playbook/01-how-the-interview-works.md) | High | formats (product design, infrastructure design, deep-dive rounds), what interviewers score (navigating the problem, design, technical… |
| [x] | 1.2 | [1.2 The RESHADED framework](phase-01-interview-playbook/02-reshaded-framework.md) | High | the eight steps and what each produces, a short worked walkthrough, when to reorder or skip a step, how it compares with other common… |
| [x] | 1.3 | [1.3 45-minute time plan](phase-01-interview-playbook/03-45-minute-time-plan.md) | High | minutes per step, check-ins with the interviewer, recovering when behind, 35- and 60-minute variants |
| [x] | 1.4 | [1.4 Clarifying requirements](phase-01-interview-playbook/04-clarifying-requirements.md) | High | functional requirements (3–5 core features), non-functional requirements (scale, latency, availability, consistency, durability),… |
| [x] | 1.5 | [1.5 Talking through trade-offs](phase-01-interview-playbook/05-talking-through-tradeoffs.md) | High | a pattern for every choice (chose X over Y because Z, the cost is W, revisit if V), the common axes (consistency vs availability, latency… |
| [x] | 1.6 | [1.6 Common mistakes and red flags](phase-01-interview-playbook/06-common-mistakes-and-red-flags.md) | High | over- and under-engineering, ignoring failure modes, single points of failure, estimates that contradict the design, name-dropping tools,… |
| [x] | 1.7 | [1.7 Mid vs senior vs staff](phase-01-interview-playbook/07-mid-vs-senior-vs-staff.md) | Medium | what each level must show, depth vs breadth by level, signalling your level without overreaching |
| [x] | 1.8 | [1.8 Presenting a system you built](phase-01-interview-playbook/08-presenting-a-system-you-built.md) | Medium | the project deep-dive round, choosing the project, a structure (context, problem, constraints, design, your role, results, what you'd… |

## Phase 2: Fundamentals

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 2.1 | [2.1 What happens when you type a URL](phase-02-fundamentals/01-what-happens-when-you-type-a-url.md) | High | DNS lookup and its caches, TCP and TLS handshakes, CDN, load balancer, reverse proxy, app server, cache and database, the response path,… |
| [ ] | 2.2 | [2.2 TCP vs UDP](phase-02-fundamentals/02-tcp-vs-udp.md) | Medium | connection setup, reliability and ordering, flow and congestion control, head-of-line blocking, where UDP fits (DNS, calls, games, QUIC),… |
| [ ] | 2.3 | [2.3 HTTP versions and TLS](phase-02-fundamentals/03-http-versions-and-tls.md) | Medium | methods and status codes (safe and idempotent methods), keep-alive, HTTP/2 multiplexing, HTTP/3 and QUIC (0-RTT, connection migration), the… |
| [ ] | 2.4 | [2.4 Forward and reverse proxies](phase-02-fundamentals/04-forward-and-reverse-proxies.md) | Medium | forward vs reverse proxy, what a reverse proxy does (TLS termination, caching, compression, routing), Nginx, Envoy and HAProxy, sidecars,… |
| [ ] | 2.5 | [2.5 RPC and abstractions](phase-02-fundamentals/05-rpc-and-abstractions.md) | Medium | why abstractions matter, how RPC works (stubs, serialization, interface definitions), why remote calls differ from local ones (latency,… |
| [ ] | 2.6 | [2.6 Data formats and schema evolution](phase-02-fundamentals/06-data-formats-and-schema-evolution.md) | Low | JSON vs Protobuf vs Avro (size, speed, tooling), backward and forward compatibility, field numbers and defaults, schema registries,… |
| [ ] | 2.7 | [2.7 Threads, event loops and connection pools](phase-02-fundamentals/07-threads-event-loops-connection-pools.md) | Medium | thread-per-request vs event loop, blocking vs non-blocking I/O, CPU-bound vs I/O-bound work, database connection limits and pooling… |
| [ ] | 2.8 | [2.8 Consistency models](phase-02-fundamentals/08-consistency-models.md) | High | linearizability, sequential, causal and eventual consistency; session guarantees (read-your-writes, monotonic reads, consistent prefix);… |
| [ ] | 2.9 | [2.9 Failure models](phase-02-fundamentals/09-failure-models.md) | Medium | crash, omission, timing and Byzantine failures; partial failure; network partitions; why slow and dead look the same; gray failures |

## Phase 3: Non-functional characteristics

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 3.1 | [3.1 Scalability](phase-03-non-functional/01-scalability.md) | High | vertical vs horizontal scaling, stateless services and where state goes, scaling for load, data size and geography, the scale cube,… |
| [ ] | 3.2 | [3.2 Availability](phase-03-non-functional/02-availability.md) | High | the nines as downtime per year, availability of components in series and in parallel, redundancy, active-active vs active-passive, failover… |
| [ ] | 3.3 | [3.3 Reliability and durability](phase-03-non-functional/03-reliability-and-durability.md) | High | reliability (MTBF, MTTR, faults vs failures), durability (replication, fsync, backups, erasure coding), how both differ from availability |
| [ ] | 3.4 | [3.4 Latency and throughput](phase-03-non-functional/04-latency-and-throughput.md) | High | percentiles (p50, p99, p999), why averages hide problems, tail latency amplification under fan-out, latency budgets, queueing and why… |
| [ ] | 3.5 | [3.5 CAP and PACELC](phase-03-non-functional/05-cap-and-pacelc.md) | High | what C, A and P actually mean, why partition tolerance isn't optional, CP vs AP examples, PACELC's latency vs consistency trade-off when… |
| [ ] | 3.6 | [3.6 Fault tolerance and disaster recovery](phase-03-non-functional/06-fault-tolerance-and-disaster-recovery.md) | Medium | redundancy by server, rack, zone and region; RPO and RTO; backups and point-in-time recovery; DR tiers (backup and restore, pilot light,… |
| [ ] | 3.7 | [3.7 SLIs, SLOs and SLAs](phase-03-non-functional/07-slis-slos-slas.md) | Medium | choosing SLIs (availability, latency, freshness, correctness), setting SLOs, error budgets, SLAs and penalties, burn-rate alerts, using the… |
| [ ] | 3.8 | [3.8 Maintainability and cost](phase-03-non-functional/08-maintainability-and-cost.md) | Low | operability, simplicity, evolvability, cost as a requirement (storage tiers, egress, over-provisioning) |

## Phase 4: Estimation

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 4.1 | [4.1 Numbers to memorize](phase-04-estimation/01-numbers-to-memorize.md) | High | latency numbers (memory, SSD, network within a zone and across regions), powers of two, seconds in a day, what one server handles (web… |
| [ ] | 4.2 | [4.2 Traffic and peak load](phase-04-estimation/02-traffic-and-peak-load.md) | High | daily users to requests per second, read/write ratio, peak factor, spikes from events, requests per user action |
| [ ] | 4.3 | [4.3 Storage and bandwidth](phase-04-estimation/03-storage-and-bandwidth.md) | High | size × count × retention, replication and index overhead, five-year growth, hot vs cold data, ingress vs egress |
| [ ] | 4.4 | [4.4 Memory and server count](phase-04-estimation/04-memory-and-server-count.md) | Medium | cache sizing from the hot set (the 80/20 rule), servers from peak load and per-server capacity, headroom, rough cost |
| [ ] | 4.5 | [4.5 Worked examples](phase-04-estimation/05-worked-examples.md) | High | full estimates for a URL shortener, a Twitter timeline, YouTube storage and a chat service, each showing which design decision the numbers… |

## Phase 5: Building blocks

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 5.1 | [5.1 From one server to millions](phase-05-building-blocks/01-from-one-server-to-millions.md) | High | the scaling path (one server, separate database, load balancer, stateless app servers, cache, CDN, read replicas, sharding, queues,… |
| [ ] | 5.2 | [5.2 DNS](phase-05-building-blocks/02-dns.md) | Medium | the resolution path (resolver, root, TLD, authoritative), caching and TTLs, record types, GeoDNS and latency-based routing, anycast,… |
| [x] | 5.3 | [5.3 Load balancer](phase-05-building-blocks/03-load-balancer.md) | High | L4 vs L7, algorithms (round robin, weighted, least connections, IP hash, consistent hashing), health checks, sticky sessions, TLS… |
| [ ] | 5.4 | [5.4 API gateway](phase-05-building-blocks/04-api-gateway.md) | High | routing, authentication, rate limiting, request aggregation, protocol translation, backend-for-frontend, gateway vs load balancer vs… |
| [ ] | 5.5 | [5.5 Databases: SQL vs NoSQL](phase-05-building-blocks/05-sql-vs-nosql.md) | High | what relational databases guarantee, the NoSQL families at a glance, choosing from access patterns and consistency needs, how each scales,… |
| [ ] | 5.6 | [5.6 Key-value store · also asked as a design question](phase-05-building-blocks/06-key-value-store.md) | High | a Dynamo-style design: partitioning with consistent hashing, replication, tunable consistency (N, R, W), sloppy quorums and hinted handoff,… |
| [ ] | 5.7 | [5.7 CDN](phase-05-building-blocks/07-cdn.md) | High | push vs pull, cache keys and Cache-Control, invalidation vs versioned URLs, origin shielding, dynamic content acceleration, edge compute,… |
| [ ] | 5.8 | [5.8 Unique ID generator · also asked as a design question](phase-05-building-blocks/08-unique-id-generator.md) | High | requirements (unique, sortable, size, throughput), auto-increment, ticket servers and range allocation, UUIDv4, UUIDv7, Snowflake, ULID,… |
| [ ] | 5.9 | [5.9 Distributed monitoring](phase-05-building-blocks/09-distributed-monitoring.md) | Medium | metrics, logs and traces; push vs pull collection; time-series storage and downsampling; server-side and client-side errors; the four… |
| [ ] | 5.10 | [5.10 Distributed cache · also asked as a design question](phase-05-building-blocks/10-distributed-cache.md) | High | where to cache, cache-aside, read-through, write-through and write-behind, eviction (LRU, LFU, TTL), invalidation and consistency with the… |
| [ ] | 5.11 | [5.11 Message queue · also asked as a design question](phase-05-building-blocks/11-message-queue.md) | High | why go async (decoupling, buffering spikes), point-to-point vs pub-sub, delivery guarantees, acknowledgements and visibility timeouts,… |
| [ ] | 5.12 | [5.12 Pub-sub and Kafka](phase-05-building-blocks/12-pub-sub-and-kafka.md) | High | topics, partitions and offsets; consumer groups; ordering within a partition; choosing the partition key; replication and acks; retention… |
| [ ] | 5.13 | [5.13 Rate limiter · also asked as a design question](phase-05-building-blocks/13-rate-limiter.md) | High | where to limit, the algorithms (token bucket, leaky bucket, fixed window, sliding window log, sliding window counter), atomic counters in… |
| [ ] | 5.14 | [5.14 Blob store · also asked as a design question](phase-05-building-blocks/14-blob-store.md) | High | buckets, keys and metadata; separating metadata from data; multipart upload; presigned URLs; replication vs erasure coding; storage tiers… |
| [ ] | 5.15 | [5.15 Distributed search](phase-05-building-blocks/15-distributed-search.md) | Medium | inverted indexes, tokenizing and analyzers, the indexing pipeline, sharding by document vs by term, scatter-gather queries, BM25 ranking… |
| [ ] | 5.16 | [5.16 Distributed logging](phase-05-building-blocks/16-distributed-logging.md) | Low | structured logs, collection agents, a Kafka pipeline, storage and indexing, retention tiers, sampling, correlation IDs, cost |
| [ ] | 5.17 | [5.17 Task scheduler · also asked as a design question](phase-05-building-blocks/17-task-scheduler.md) | Medium | one-off vs recurring jobs, storing schedules, finding due jobs efficiently, leasing jobs to workers, at-least-once execution, retries and… |
| [ ] | 5.18 | [5.18 Sharded counters](phase-05-building-blocks/18-sharded-counters.md) | Medium | the hot counter problem, splitting a counter into shards, summing on read vs periodic rollups, choosing the shard count, batching writes,… |
| [ ] | 5.19 | [5.19 Vector search and RAG](phase-05-building-blocks/19-vector-search-and-rag.md) | Medium | embeddings, similarity measures, approximate nearest-neighbor indexes (HNSW, IVF), vector databases vs pgvector, hybrid search, the RAG… |
| [ ] | 5.20 | [5.20 LLM inference and serving](phase-05-building-blocks/20-llm-inference-and-serving.md) | Medium | prefill vs decode, time to first token and tokens per second, continuous batching, KV cache memory, GPU capacity planning, streaming… |

## Phase 6: Databases

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 6.1 | [6.1 Data modeling](phase-06-databases/01-data-modeling.md) | High | modeling from access patterns, normalization vs denormalization, relationships in relational, document and wide-column stores, single-table… |
| [ ] | 6.2 | [6.2 NoSQL families](phase-06-databases/02-nosql-families.md) | Medium | key-value, document, wide-column, graph, time-series and search stores; what each queries well and badly; NewSQL (Spanner, CockroachDB) |
| [ ] | 6.3 | [6.3 Indexing](phase-06-databases/03-indexing.md) | High | B-tree structure, lookups and range scans, composite indexes and column order, covering indexes, selectivity, the write cost of indexes,… |
| [ ] | 6.4 | [6.4 Storage engines](phase-06-databases/04-storage-engines.md) | Medium | B-trees vs LSM trees (memtable, SSTables, compaction, Bloom filters), write-ahead logs, read, write and space amplification, row vs column… |
| [ ] | 6.5 | [6.5 Transactions and isolation levels](phase-06-databases/05-transactions-and-isolation-levels.md) | High | what ACID means precisely, the anomalies (dirty read, non-repeatable read, phantom, lost update, write skew), the isolation levels and how… |
| [ ] | 6.6 | [6.6 Locking and concurrency control](phase-06-databases/06-locking-and-concurrency-control.md) | High | pessimistic locks (SELECT FOR UPDATE), optimistic concurrency with version columns, MVCC, deadlocks and lock ordering, atomic conditional… |
| [ ] | 6.7 | [6.7 Replication](phase-06-databases/07-replication.md) | High | single-leader (sync, async, semi-sync), multi-leader, leaderless, replication lag and the anomalies it causes, failover and split brain,… |
| [ ] | 6.8 | [6.8 Sharding and partitioning](phase-06-databases/08-sharding-and-partitioning.md) | High | range, hash, directory and geographic partitioning; choosing a shard key; hot shards; cross-shard queries and transactions; resharding;… |
| [ ] | 6.9 | [6.9 Geospatial indexing](phase-06-databases/09-geospatial-indexing.md) | Medium | why separate latitude and longitude indexes fail, geohash (precision, neighbors, edges), quadtrees, S2 and H3, PostGIS and Redis GEO,… |
| [ ] | 6.10 | [6.10 OLTP vs OLAP](phase-06-databases/10-oltp-vs-olap.md) | Low | transactional vs analytical workloads, column stores, warehouses and lakes, ETL vs ELT, star schemas, keeping analytics off the production… |
| [ ] | 6.11 | [6.11 Zero-downtime migrations](phase-06-databases/11-zero-downtime-migrations.md) | Low | expand and contract, online schema change tools, batched backfills, moving to a new database (dual writes vs CDC, shadow reads, cutover),… |

## Phase 7: Distributed systems

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 7.1 | [7.1 Consistent hashing](phase-07-distributed-systems/01-consistent-hashing.md) | High | why hash-mod-N breaks when nodes change, the ring, virtual nodes, adding and removing nodes, replicas on the ring, bounded loads,… |
| [ ] | 7.2 | [7.2 Quorums](phase-07-distributed-systems/02-quorums.md) | High | N, R and W; why R + W > N overlaps; tuning for reads or writes; sloppy quorums and hinted handoff; read repair; why quorums alone don't… |
| [ ] | 7.3 | [7.3 Time and ordering](phase-07-distributed-systems/03-time-and-ordering.md) | Medium | why wall clocks can't order events (skew, NTP jumps), monotonic vs wall clocks, Lamport timestamps, vector clocks, hybrid logical clocks,… |
| [ ] | 7.4 | [7.4 Consensus and leader election](phase-07-distributed-systems/04-consensus-and-leader-election.md) | Medium | what consensus is for, Raft (terms, log replication, majorities), Paxos at a high level, ZooKeeper and etcd, split brain, why clusters have… |
| [ ] | 7.5 | [7.5 Distributed locks](phase-07-distributed-systems/05-distributed-locks.md) | High | when you need one, Redis locks and how they fail, the Redlock debate, leases, fencing tokens, ZooKeeper and etcd locks, alternatives… |
| [ ] | 7.6 | [7.6 Idempotency and delivery guarantees](phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md) | High | at-most-once, at-least-once and "exactly-once" (really effectively-once), idempotency keys, naturally idempotent operations, deduplication… |
| [ ] | 7.7 | [7.7 Distributed transactions](phase-07-distributed-systems/07-distributed-transactions.md) | High | why cross-service transactions are hard, two-phase commit and its blocking problem, sagas (choreography vs orchestration, compensating… |
| [ ] | 7.8 | [7.8 Probabilistic data structures](phase-07-distributed-systems/08-probabilistic-data-structures.md) | Medium | Bloom filters (false positives, no false negatives, sizing), Count-Min Sketch, HyperLogLog (about 1% error in 12 KB), when approximate… |
| [ ] | 7.9 | [7.9 Gossip and failure detection](phase-07-distributed-systems/09-gossip-and-failure-detection.md) | Low | heartbeats and timeouts, phi accrual detectors, gossip-based membership, SWIM, convergence time, false positives |
| [ ] | 7.10 | [7.10 Conflict resolution and repair](phase-07-distributed-systems/10-conflict-resolution-and-repair.md) | Low | concurrent writes in multi-leader and leaderless systems, last-write-wins and lost data, keeping siblings with vector clocks,… |

## Phase 8: APIs and architecture

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 8.1 | [8.1 REST API design](phase-08-apis-and-architecture/01-rest-api-design.md) | High | resources and URLs, methods and status codes, idempotency keys for POST, offset vs cursor pagination, filtering and sorting, versioning,… |
| [ ] | 8.2 | [8.2 REST vs gRPC vs GraphQL](phase-08-apis-and-architecture/02-rest-vs-grpc-vs-graphql.md) | High | strengths of each, gRPC for internal calls and streaming, GraphQL's N+1 problem and batching, caching differences, choosing per boundary… |
| [ ] | 8.3 | [8.3 Real-time communication](phase-08-apis-and-architecture/03-real-time-communication.md) | High | short polling, long polling, SSE, WebSockets and webhooks from the server's side; what persistent connections cost; scaling WebSockets;… |
| [ ] | 8.4 | [8.4 Monolith vs microservices](phase-08-apis-and-architecture/04-monolith-vs-microservices.md) | High | modular monoliths, what microservices give and cost, finding service boundaries, a database per service, the distributed monolith, Conway's… |
| [ ] | 8.5 | [8.5 Service discovery and service mesh](phase-08-apis-and-architecture/05-service-discovery-and-mesh.md) | Low | client-side vs server-side discovery, registries (Consul, etcd, Kubernetes DNS), service meshes (sidecars, mTLS, retries, traffic… |
| [ ] | 8.6 | [8.6 Resilience patterns](phase-08-apis-and-architecture/06-resilience-patterns.md) | High | timeouts and deadline propagation, retries with exponential backoff and jitter, retry budgets, circuit breakers, bulkheads, fallbacks and… |
| [ ] | 8.7 | [8.7 Backpressure and load shedding](phase-08-apis-and-architecture/07-backpressure-and-load-shedding.md) | Medium | what happens when work arrives faster than it's served, bounded queues, signalling backpressure (429, 503, Retry-After), shedding by… |
| [ ] | 8.8 | [8.8 Event-driven architecture](phase-08-apis-and-architecture/08-event-driven-architecture.md) | Medium | events vs commands, choreography vs orchestration, event sourcing (append-only log, snapshots, rebuilding state), CQRS, eventually… |
| [ ] | 8.9 | [8.9 Outbox and change data capture](phase-08-apis-and-architecture/09-outbox-and-cdc.md) | Medium | the dual-write problem, the transactional outbox, CDC from the database log (Debezium), ordering and duplicates, uses (search sync, cache… |
| [ ] | 8.10 | [8.10 Batch and stream processing](phase-08-apis-and-architecture/10-batch-and-stream-processing.md) | Medium | batch (MapReduce, Spark) vs stream (Flink, Kafka Streams), event time vs processing time, windows, watermarks and late events, state and… |

## Phase 9: Security and operations

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 9.1 | [9.1 Authentication](phase-09-security-and-operations/01-authentication.md) | High | sessions vs tokens, JWTs (signing, expiry, refresh tokens, revocation), OAuth 2.0 (authorization code with PKCE, client credentials),… |
| [ ] | 9.2 | [9.2 Authorization](phase-09-security-and-operations/02-authorization.md) | Medium | role-based, attribute-based and relationship-based access (Zanzibar), where checks run, policy engines, tenant isolation, least privilege,… |
| [ ] | 9.3 | [9.3 Encryption and secrets](phase-09-security-and-operations/03-encryption-and-secrets.md) | Medium | TLS everywhere including internal traffic, mTLS, encryption at rest, envelope encryption with a KMS, key rotation, secrets managers,… |
| [ ] | 9.4 | [9.4 Protecting against abuse](phase-09-security-and-operations/04-protecting-against-abuse.md) | Medium | DDoS at the network and application layers, WAFs and CDN shielding, quotas, bot detection, injection, SSRF, request size limits, credential… |
| [ ] | 9.5 | [9.5 Tracing and alerting](phase-09-security-and-operations/05-tracing-and-alerting.md) | Medium | distributed tracing (trace and span IDs, context propagation, head vs tail sampling), OpenTelemetry, logs carrying trace IDs, alerting on… |
| [ ] | 9.6 | [9.6 Deployment strategies](phase-09-security-and-operations/06-deployment-strategies.md) | Medium | rolling, blue-green and canary deploys, metric-based promotion, feature flags, dark launches and shadow traffic, schema changes alongside… |
| [ ] | 9.7 | [9.7 Multi-region architecture](phase-09-security-and-operations/07-multi-region-architecture.md) | Medium | why go multi-region (latency, disaster recovery, data residency), active-passive vs active-active, cross-region replication and conflicts,… |
| [ ] | 9.8 | [9.8 Containers, serverless and autoscaling](phase-09-security-and-operations/08-containers-serverless-autoscaling.md) | Low | containers vs VMs, Kubernetes basics (pods, deployments, services, autoscalers), choosing scaling signals (CPU, queue depth, custom… |

## Phase 10: Scaling patterns

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 10.1 | [10.1 Scaling reads](phase-10-scaling-patterns/01-scaling-reads.md) | High | the order of moves (fix queries and indexes, cache, read replicas, CDN, precomputed read models, sharding), cache hit-ratio math,… |
| [ ] | 10.2 | [10.2 Scaling writes](phase-10-scaling-patterns/02-scaling-writes.md) | High | batching, queueing writes, write-optimized storage, sharding by the write key, fewer indexes, aggregating before writing, backpressure |
| [ ] | 10.3 | [10.3 Hot keys and the celebrity problem](phase-10-scaling-patterns/03-hot-keys.md) | High | detecting hot keys, splitting a key with suffixes, replicating hot reads, in-process caches, coalescing duplicate requests, special… |
| [ ] | 10.4 | [10.4 Fan-out on write vs read](phase-10-scaling-patterns/04-fan-out-on-write-vs-read.md) | High | push (precomputed timelines), pull (merge at read time), hybrid for celebrities, the cost math, storing timelines (capped lists), skipping… |
| [ ] | 10.5 | [10.5 Handling contention](phase-10-scaling-patterns/05-handling-contention.md) | High | double booking and overselling, row locks, conditional updates, unique constraints, optimistic concurrency, holds with expiry, one writer… |
| [ ] | 10.6 | [10.6 Real-time updates at scale](phase-10-scaling-patterns/06-real-time-updates-at-scale.md) | High | connection gateway servers, routing a message to the right connection (pub-sub, connection registry), presence, fan-out to large rooms,… |
| [ ] | 10.7 | [10.7 Large file uploads](phase-10-scaling-patterns/07-large-file-uploads.md) | Medium | presigned URLs, multipart and resumable uploads, checksums, processing after upload (thumbnails, transcoding, scanning), tracking upload… |
| [ ] | 10.8 | [10.8 Long-running and multi-step jobs](phase-10-scaling-patterns/08-long-running-jobs.md) | Medium | returning a job ID and letting clients poll or receive a webhook, worker pools, job state machines, checkpoints, workflow engines… |

## Phase 11: Design problems

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [x] | 11.1 | [11.1 TinyURL](phase-11-design-problems/01-tinyurl.md) | High | generating short keys (hash and check for collisions, a counter with base62, or a pre-generated key service), the redirect path at 100… |
| [ ] | 11.2 | [11.2 Pastebin \*](phase-11-design-problems/02-pastebin.md) | Medium | metadata in a database and content in a blob store, serving popular pastes from a CDN, expiring old pastes |
| [ ] | 11.3 | [11.3 Twitter](phase-11-design-problems/03-twitter.md) | High | the home timeline (hybrid fan-out), storing tweets (Snowflake IDs, sharding choices), search and trending |
| [ ] | 11.4 | [11.4 Newsfeed](phase-11-design-problems/04-newsfeed.md) | High | the ranking pipeline (candidates, features, scoring, filtering), the feed cache, paginating a feed that changes underneath the user |
| [ ] | 11.5 | [11.5 Instagram](phase-11-design-problems/05-instagram.md) | High | the photo upload pipeline (presigned upload, resizing into variants), image storage and CDN delivery, reusing the feed design |
| [ ] | 11.6 | [11.6 WhatsApp](phase-11-design-problems/06-whatsapp.md) | High | the delivery path (connection gateways, a session registry, store-and-forward for offline users), sent, delivered and read receipts,… |
| [ ] | 11.7 | [11.7 Typeahead suggestion](phase-11-design-problems/07-typeahead.md) | High | a trie with the top suggestions cached at each node, rebuilding it offline from query logs, serving from memory with sharding, the latency… |
| [ ] | 11.8 | [11.8 Web crawler](phase-11-design-problems/08-web-crawler.md) | High | the URL frontier (priority plus per-host politeness queues), deduplicating URLs and content, DNS caching, robots.txt, crawler traps,… |
| [ ] | 11.9 | [11.9 YouTube](phase-11-design-problems/09-youtube.md) | High | upload and transcoding (chunked upload, a pipeline of tasks per resolution), adaptive bitrate streaming through a CDN, metadata and view… |
| [ ] | 11.10 | [11.10 Dropbox \*](phase-11-design-problems/10-dropbox.md) | High | chunking and deduplicating by content hash, the metadata service (files, folders, versions), sync between devices (change notifications,… |
| [ ] | 11.11 | [11.11 Notification system \*](phase-11-design-problems/11-notification-system.md) | High | the pipeline (event, preferences, a queue per channel, providers such as APNs, FCM, email and SMS), retries and deduplication, user… |
| [ ] | 11.12 | [11.12 Yelp (proximity service)](phase-11-design-problems/12-yelp.md) | Medium | choosing a geospatial index for places that rarely move, radius search across cell boundaries, caching a read-heavy workload, aggregating… |
| [ ] | 11.13 | [11.13 Uber](phase-11-design-problems/13-uber.md) | High | ingesting driver locations every few seconds into an in-memory geo index, matching riders to drivers without offering one driver twice, the… |
| [ ] | 11.14 | [11.14 Food delivery \*](phase-11-design-problems/14-food-delivery.md) | Medium | the order state machine across customer, restaurant and courier, assigning couriers and live tracking, paying through a saga |
| [ ] | 11.15 | [11.15 Ticketmaster \*](phase-11-design-problems/15-ticketmaster.md) | High | seat holds that expire, preventing double booking, a virtual waiting room for on-sale spikes, caching event browsing |
| [ ] | 11.16 | [11.16 Hotel booking \*](phase-11-design-problems/16-hotel-booking.md) | Medium | inventory as one row per room type per night, reserving a date range atomically, overbooking policy, idempotent booking requests, cached… |
| [ ] | 11.17 | [11.17 Flash sale \*](phase-11-design-problems/17-flash-sale.md) | Medium | decrementing stock under extreme contention (atomic counters in Redis, stock split across shards), queueing orders, a waiting room and rate… |
| [ ] | 11.18 | [11.18 Leaderboard \*](phase-11-design-problems/18-leaderboard.md) | Medium | sorted sets in Redis, scaling past one node, a user's rank among millions, daily and weekly boards, rebuilding after data loss |
| [ ] | 11.19 | [11.19 Top K trending \*](phase-11-design-problems/19-top-k-trending.md) | High | counting heavy hitters on a stream (Count-Min Sketch plus a heap), time windows and late events, a batch path for exact results, combining… |
| [ ] | 11.20 | [11.20 Live comments \*](phase-11-design-problems/20-live-comments.md) | Medium | fan-out to millions of viewers (gateways subscribe only to streams their viewers watch), sampling and rate-limiting comments on huge… |
| [ ] | 11.21 | [11.21 Google Docs](phase-11-design-problems/21-google-docs.md) | Medium | concurrent edits (operational transformation vs CRDTs), routing everyone on a document to the same collaboration server, an operation log… |
| [ ] | 11.22 | [11.22 Google Maps](phase-11-design-problems/22-google-maps.md) | Medium | pre-rendered map tiles by zoom level on a CDN, routing on a huge graph (partitioning, contraction hierarchies at a high level), live… |
| [ ] | 11.23 | [11.23 Quora](phase-11-design-problems/23-quora.md) | Low | the question and answer model, ranking answers by votes, a feed of followed topics, search and related questions |
| [ ] | 11.24 | [11.24 Payment system](phase-11-design-problems/24-payment-system.md) | High | idempotent payment requests, a double-entry ledger, payment provider integration (async callbacks), the payment state machine,… |
| [ ] | 11.25 | [11.25 Ad click aggregator \*](phase-11-design-problems/25-ad-click-aggregator.md) | High | ingesting clicks through Kafka, aggregating per ad per minute in a stream processor, deduplicating by click ID, a batch path to reconcile,… |
| [ ] | 11.26 | [11.26 Metrics monitoring and alerting](phase-11-design-problems/26-metrics-monitoring.md) | Medium | collecting metrics (push vs pull), time-series storage (compression, downsampling, retention), queries and alert evaluation, controlling… |
| [ ] | 11.27 | [11.27 Online auction \*](phase-11-design-problems/27-online-auction.md) | Medium | accepting concurrent bids with a conditional update on the highest bid, fairness near the deadline, live bid updates to watchers, closing… |
| [ ] | 11.28 | [11.28 Stock exchange \*](phase-11-design-problems/28-stock-exchange.md) | Medium | the matching engine (an in-memory order book, single-threaded per symbol), sequencing every event for deterministic replay, keeping the… |
| [ ] | 11.29 | [11.29 LeetCode](phase-11-design-problems/29-leetcode.md) | Medium | running untrusted code safely (containers, gVisor or Firecracker, resource limits), a submission queue and workers, contest spikes, the… |
| [ ] | 11.30 | [11.30 Google Calendar](phase-11-design-problems/30-google-calendar.md) | Low | recurring events (a rule plus exceptions, expanded on read), time zones and daylight saving, sharing and free/busy queries, reminders |
| [ ] | 11.31 | [11.31 Deployment system](phase-11-design-problems/31-deployment-system.md) | Low | building and storing artifacts, rolling out across a fleet in waves with health gates, rollback, distributing artifacts to thousands of… |
| [ ] | 11.32 | [11.32 Data infrastructure](phase-11-design-problems/32-data-infrastructure.md) | Low | ingesting from databases and event streams, lake and warehouse layers, batch and streaming pipelines, data quality checks and schema… |
| [ ] | 11.33 | [11.33 ChatGPT](phase-11-design-problems/33-chatgpt.md) | High | streaming tokens to the client, scheduling and batching on a GPU fleet, storing conversations and fitting them into the context window,… |
| [ ] | 11.34 | [11.34 LLM customer support bot](phase-11-design-problems/34-llm-support-bot.md) | Medium | retrieval over help articles and account data, guardrails, handing off to a human with context, evaluation and feedback |
| [ ] | 11.35 | [11.35 AI code assistant](phase-11-design-problems/35-ai-code-assistant.md) | Low | the latency budget for inline completions (a small model, caching, cancelling stale requests), choosing context (open files, retrieval from… |

## Phase 12: System failures

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 12.1 | [12.1 AWS S3, 2017](phase-12-system-failures/01-aws-s3-2017.md) | Low | a mistyped command during debugging removed far more servers than intended, taking down two subsystems S3 depends on; they needed a full… |
| [ ] | 12.2 | [12.2 GitHub, 2018](phase-12-system-failures/02-github-2018.md) | Low | a 43-second network partition triggered automatic database failover to the other coast; writes landed on both sides and took about a day to… |
| [ ] | 12.3 | [12.3 Cloudflare, 2019](phase-12-system-failures/03-cloudflare-2019.md) | Low | a firewall rule with a regular expression that backtracked badly was pushed everywhere at once and pinned CPU on servers worldwide |
| [ ] | 12.4 | [12.4 Facebook, 2021](phase-12-system-failures/04-facebook-2021.md) | Low | a backbone maintenance command disconnected the data centers, Facebook's DNS servers withdrew their routes, and the tools engineers needed… |
| [ ] | 12.5 | [12.5 CrowdStrike, 2024](phase-12-system-failures/05-crowdstrike-2024.md) | Low | a faulty content update to a kernel-level security agent crashed about 8.5 million Windows machines, many of which needed a manual fix |
| [ ] | 12.6 | [12.6 AWS us-east-1, 2025](phase-12-system-failures/06-aws-us-east-1-2025.md) | Low | a race condition in DynamoDB's DNS automation left its regional endpoint with an empty record; services that depended on DynamoDB failed in… |

## Phase 13: Revision

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 13.1 | [13.1 Top questions](phase-13-revision/01-top-questions.md) | High | every High question in the repo, grouped by phase, each linked to its full answer |
| [ ] | 13.2 | [13.2 Gotchas and traps](phase-13-revision/02-gotchas-and-traps.md) | High | every trap in one place, one line each, for the night before an interview |
| [ ] | 13.3 | [13.3 Trade-off tables](phase-13-revision/03-tradeoffs.md) | High | head-to-heads such as SQL vs NoSQL, cache strategies, queue vs log, REST vs gRPC vs GraphQL, push vs pull fan-out, geohash vs quadtree, OT… |
| [ ] | 13.4 | [13.4 Numbers](phase-13-revision/04-numbers.md) | Medium | every figure from 4.1 and the Numbers to Know sections, on one page |
| [ ] | 13.5 | [13.5 Problem–pattern map](phase-13-revision/05-problem-pattern-map.md) | Medium | a table of design problems against the pages they reuse, built from the Reuses lines |
| [ ] | 13.6 | [13.6 Mock interviews](phase-13-revision/06-mock-interviews.md) | High | ten timed prompts, a scoring checklist for each level, and how to review your answer against the design page |

## Phase 14: Low-level design (optional)

| | # | Topic | Priority | Summary |
|---|---|---|---|---|
| [ ] | 14.1 | [14.1 SOLID and design patterns](phase-14-low-level-design/01-solid-and-design-patterns.md) | High | SOLID with examples, the patterns LLD rounds use most (strategy, factory, observer, state, decorator, builder, singleton and its risks),… |
| [ ] | 14.2 | [14.2 Concurrency](phase-14-low-level-design/02-concurrency.md) | High | race conditions, mutexes and read-write locks, atomic operations, deadlocks and lock ordering, producer-consumer with bounded queues, races… |
| [ ] | 14.3 | [14.3 LRU cache](phase-14-low-level-design/03-lru-cache.md) | High | a hash map plus a doubly linked list, O(1) get and put, eviction, TTLs, thread safety, the LFU variant |
| [ ] | 14.4 | [14.4 Rate limiter](phase-14-low-level-design/04-rate-limiter.md) | Medium | token bucket and sliding window classes behind one interface, per-key limiters, an injectable clock for tests, thread safety |
| [ ] | 14.5 | [14.5 Parking lot](phase-14-low-level-design/05-parking-lot.md) | Medium | lots, levels, spots and vehicle types, tickets and payment, a strategy for assigning spots, a strategy for fees, two cars racing for one… |
| [ ] | 14.6 | [14.6 Elevator system](phase-14-low-level-design/06-elevator-system.md) | Low | an elevator state machine, scheduling requests (SCAN, LOOK), dispatching across several elevators, requests from inside vs outside the car |
| [ ] | 14.7 | [14.7 Splitwise](phase-14-low-level-design/07-splitwise.md) | Medium | users, groups and expenses, split types (equal, exact, percentage) as strategies, balances, simplifying debts, rounding |
| [ ] | 14.8 | [14.8 Movie ticket booking](phase-14-low-level-design/08-movie-ticket-booking.md) | Medium | theaters, screens, shows, seats and bookings; seat holds with a timeout; concurrent seat selection; the payment state machine; pricing rules |
