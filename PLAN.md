# Backend System Design Interview Prep: Plan

One repo that covers everything important for backend system design interviews, with the gotchas, traps and most-asked questions for every topic. It follows the order of Educative's [Grokking the System Design Interview](https://www.educative.io/courses/grokking-the-system-design-interview) and the page format of the Frontend concepts prep and Frontend system design repos. All content is written from scratch.

The plan is executed one topic at a time: 154 topics, made up of 2 setup tasks, 97 concept pages, 35 design problems, 6 outage case studies, 6 revision pages and 8 optional low-level design pages.

## Phase overview

| Phase | Folder | Topics | High |
|---|---|---|---|
| 0. Setup | – | 2 | – |
| 1. Interview playbook | `phase-01-interview-playbook/` | 8 | 6 |
| 2. Fundamentals | `phase-02-fundamentals/` | 9 | 2 |
| 3. Non-functional characteristics | `phase-03-non-functional/` | 8 | 5 |
| 4. Estimation | `phase-04-estimation/` | 5 | 4 |
| 5. Building blocks | `phase-05-building-blocks/` | 20 | 12 |
| 6. Databases | `phase-06-databases/` | 11 | 6 |
| 7. Distributed systems | `phase-07-distributed-systems/` | 10 | 5 |
| 8. APIs and architecture | `phase-08-apis-and-architecture/` | 10 | 5 |
| 9. Security and operations | `phase-09-security-and-operations/` | 8 | 1 |
| 10. Scaling patterns | `phase-10-scaling-patterns/` | 8 | 6 |
| 11. Design problems | `phase-11-design-problems/` | 35 | 16 |
| 12. System failures | `phase-12-system-failures/` | 6 | 0 |
| 13. Revision | `phase-13-revision/` | 6 | 4 |
| 14. Low-level design (optional) | `phase-14-low-level-design/` | 8 | 3 |
| **Total** | | **154** | **75** |

## How to execute

Each topic below is one unit of work, sized for one session: a page at a fixed path, what it must cover, and the traps it must call out. A new session only needs this file.

### Commands

| Say | What happens |
|---|---|
| `next` | Writes the first ⬜ topic in this file |
| `next high` | Writes the first ⬜ topic marked High |
| `do 6.8` | Writes topic 6.8 now, or rewrites it if it's done |
| `skip 6.10` | Marks a topic ➖ so `next` passes over it |
| `status` | Shows done, skipped and remaining topics per phase |

Status marks: ⬜ to do, ✅ done, ➖ skipped.

### Steps for each topic

1. Find the topic's block below and its template in `_templates/`.
2. Read the Quick Reference of each written page listed under **Builds on** or **Reuses**, so terms stay consistent.
3. Write the page at the path shown.
4. Check it against the definition of done, and run `python3 scripts/depth-check.py <page>` where it applies.
5. Change the topic's ⬜ to ✅ in this file.
6. Commit, but only if you've asked for commits.

### Definition of done

For every page:

- Everything under **Covers** or **Deep dives** is explained.
- Everything under **Traps** appears in Gotchas and as an interview question with "The trap:".
- Questions run High → Medium → Low, and each has an answer and a trap.
- The number of questions fits the topic: about 5–6 for a narrow one, 7–10 or more for a broad one, at least 8 for a design problem. Don't settle on the same count for every page.
- The explanation has at least 1.3× the words of the Q&A.
- Links use the paths in this plan: Builds on, Deeper in, Reuses, Used in (design problems whose Reuses line lists the topic) and Next (the following topic in this file).
- Nothing is padded: a section that doesn't apply is left out.

By page type:

- **Design problems:** the answer fits in 45 minutes; anything more goes under "With more time".
- **Failure pages:** facts are checked against the public postmortem, which is linked.
- **Revision pages:** no Q&A or depth check; done when every entry links to its source page.

## Priority labels

| Label | Meaning |
|---|---|
| **High** | Expect it in most interviews. Study these first |
| Medium | Comes up often, but not every time |
| Low | Rare, or a senior/staff follow-up |

Short on time? Build and study the High topics first (`next high`), then the revision pages.

## Page format

One topic per page. Diagrams in Mermaid. Code examples in TypeScript; to use another language, change it here before starting.

### Concept pages

| Section | What it gives you |
|---|---|
| Quick Reference | A 2–5 row table to re-anchor in 10 seconds |
| What Is This? | Plain explanation, before any mechanics |
| Why Does It Exist? | The problem it solves |
| How It Works | The mechanism, with a diagram |
| Trade-offs | When to use it, when to avoid it, what it costs |
| Numbers to Know | Figures worth quoting, where relevant |
| Gotchas | What trips people up in interviews and production |
| Interview Questions | High → Medium → Low, each with an answer and **the trap** |
| Self-Assessment | 4–6 things you should be able to do without looking |
| Links | Builds on, Deeper in, Used in, Next |

Two or three **Check yourself** prompts sit inline after the major sections. Building blocks marked "also asked as a design question" add a RESHADED walkthrough after How It Works.

Example of the question style:

> **Q (High): A very popular cache key expires. What happens, and how do you prevent it?**
>
> Answer: Every request for that key misses at once and goes to the database. This is a cache stampede. Let only one request rebuild the value (a per-key lock), serve the old value while it refreshes, or refresh hot keys before they expire.
>
> The trap: Saying "increase the TTL". That only delays the stampede.

### Design problem pages

Built on the RESHADED framework (the eight bold letters).

| Section | What it gives you |
|---|---|
| Quick Reference | The key decisions at a glance |
| What's Being Tested | Why interviewers ask this one |
| Try It First | A prompt to attempt in 45 minutes before reading on |
| **R**equirements | Functional, non-functional, out of scope |
| **E**stimation | Traffic, storage, bandwidth |
| **S**torage schema | Tables, keys, database choice |
| **H**igh-level design | Architecture diagram |
| **A**PI design | Endpoints and payloads |
| **D**etailed design | The deep dives listed for the problem |
| **E**valuation | Bottlenecks and failure modes |
| **D**istinctive component | The part unique to this problem |
| Trade-offs | What was chosen, the alternative, and why |
| Gotchas | The wrong turns candidates take |
| Interview Questions | Follow-ups, High → Medium → Low, each with **the trap** |
| Mid vs Senior vs Staff | What a stronger answer adds |
| Self-Assessment | What you should now be able to do |
| Links | Reuses, Next |

### Failure and low-level design pages

- **Failure pages:** what happened, root cause, why it spread, recovery, lessons, how to use it in an interview, then questions with traps and a link to the postmortem.
- **Low-level design pages:** requirements, class diagram, key decisions and patterns, code, concurrency, extensions, then gotchas, questions with traps and a self-assessment.

## Repo structure

```
Backend system design/
├── PLAN.md                             # this file: order, specs and status
├── README.md                           # study index: links, priorities, study checkboxes
├── CLAUDE.md                           # tells Claude Code to work from this plan
├── _templates/                         # concept, design problem, failure, LLD
├── scripts/depth-check.py              # definition-of-done checks
├── phase-01-interview-playbook/
├── phase-02-fundamentals/
├── phase-03-non-functional/
├── phase-04-estimation/
├── phase-05-building-blocks/
├── phase-06-databases/
├── phase-07-distributed-systems/
├── phase-08-apis-and-architecture/
├── phase-09-security-and-operations/
├── phase-10-scaling-patterns/
├── phase-11-design-problems/
├── phase-12-system-failures/
├── phase-13-revision/
└── phase-14-low-level-design/          # optional
```

---

## Phase 0: Setup

### ✅ 0.1 Scaffold the repo
- **Creates:** a folder for every phase; `README.md` with every topic's link, priority, one-line summary and a study checkbox; `CLAUDE.md` pointing Claude Code at this plan, so `next` works in any new session; the four templates in `_templates/`; `scripts/depth-check.py`; `.gitignore`; a git repository
- **Done when:** every folder in this plan exists, every README link matches a path here, and the depth check runs without errors

### ✅ 0.2 Pilot two topics
- **Does:** writes 5.3 Load balancer and 11.1 TinyURL ahead of their turn, so you can judge depth, style and length before the rest are written
- **Done when:** you've reviewed both and made any changes to the templates or the rules here; both are marked ✅, and `next` continues from 1.1

---

## Phase 1: Interview playbook

How to run the interview itself. Short pages, but they decide how everything else comes across.

### ✅ 1.1 How the interview works · High
`phase-01-interview-playbook/01-how-the-interview-works.md`
- **Covers:** formats (product design, infrastructure design, deep-dive rounds), what interviewers score (navigating the problem, design, technical depth, communication, trade-offs), driving the conversation, whiteboards and online tools, how hints work
- **Traps:** drawing before agreeing on requirements; waiting for the interviewer to lead; treating a hint as an interruption rather than a signal

### ✅ 1.2 The RESHADED framework · High
`phase-01-interview-playbook/02-reshaded-framework.md`
- **Covers:** the eight steps and what each produces, a short worked walkthrough, when to reorder or skip a step, how it compares with other common frameworks
- **Traps:** following the steps as a script even when one adds nothing; ten minutes of estimation that changes no decision; never checking the design against the requirements (skipping Evaluation)

### ✅ 1.3 45-minute time plan · High
`phase-01-interview-playbook/03-45-minute-time-plan.md`
- **Covers:** minutes per step, check-ins with the interviewer, recovering when behind, 35- and 60-minute variants
- **Traps:** no time left for deep dives, where senior signal comes from; going silent while thinking; ending without a summary of bottlenecks and next steps
- **Builds on:** 1.2

### ✅ 1.4 Clarifying requirements · High
`phase-01-interview-playbook/04-clarifying-requirements.md`
- **Covers:** functional requirements (3–5 core features), non-functional requirements (scale, latency, availability, consistency, durability), read/write ratio and access patterns, an explicit out-of-scope list, turning vague goals into numbers ("fast" becomes "p99 under 200 ms")
- **Traps:** a feature list too long to design in 45 minutes; non-functional requirements without numbers; asking questions and then not using the answers

### ✅ 1.5 Talking through trade-offs · High
`phase-01-interview-playbook/05-talking-through-tradeoffs.md`
- **Covers:** a pattern for every choice (chose X over Y because Z, the cost is W, revisit if V), the common axes (consistency vs availability, latency vs throughput, cost vs performance, simplicity vs flexibility), backing choices with estimates, cost awareness
- **Traps:** naming a technology without a reason ("Kafka, because it scales"); presenting a choice with no downside; "it depends" without saying on what

### ✅ 1.6 Common mistakes and red flags · High
`phase-01-interview-playbook/06-common-mistakes-and-red-flags.md`
- **Covers:** over- and under-engineering, ignoring failure modes, single points of failure, estimates that contradict the design, name-dropping tools, not listening, defensiveness
- **Traps:** adding components "just in case"; naming a tool you can't explain under follow-up questions; arguing with a hint instead of exploring it

### ✅ 1.7 Mid vs senior vs staff · Medium
`phase-01-interview-playbook/07-mid-vs-senior-vs-staff.md`
- **Covers:** what each level must show, depth vs breadth by level, signalling your level without overreaching
- **Traps:** a senior candidate staying at boxes and arrows; going deep on a niche area before the end-to-end design works; a staff candidate never discussing operations, evolution or cost

### ✅ 1.8 Presenting a system you built · Medium
`phase-01-interview-playbook/08-presenting-a-system-you-built.md`
- **Covers:** the project deep-dive round, choosing the project, a structure (context, problem, constraints, design, your role, results, what you'd change), preparing a diagram, handling "why not X?"
- **Traps:** "we" everywhere, so your own part is unclear; no numbers for scale or results; no answer to "what would you do differently?"

---

## Phase 2: Fundamentals

Grokking's preliminary concepts, plus the networking and concurrency basics interviewers assume.

### ✅ 2.1 What happens when you type a URL · High
`phase-02-fundamentals/01-what-happens-when-you-type-a-url.md`
- **Covers:** DNS lookup and its caches, TCP and TLS handshakes, CDN, load balancer, reverse proxy, app server, cache and database, the response path, where the time goes, and a map of where later topics fit
- **Traps:** forgetting the round trips DNS and TLS add before the first byte; treating "the server" as one machine

### ✅ 2.2 TCP vs UDP · Medium
`phase-02-fundamentals/02-tcp-vs-udp.md`
- **Covers:** connection setup, reliability and ordering, flow and congestion control, head-of-line blocking, where UDP fits (DNS, calls, games, QUIC), connection costs at scale (handshakes, TIME_WAIT, port exhaustion, keep-alive)
- **Traps:** "UDP is always faster"; forgetting that QUIC runs over UDP; ignoring connection setup cost at scale
- **Builds on:** 2.1

### ✅ 2.3 HTTP versions and TLS · Medium
`phase-02-fundamentals/03-http-versions-and-tls.md`
- **Covers:** methods and status codes (safe and idempotent methods), keep-alive, HTTP/2 multiplexing, HTTP/3 and QUIC (0-RTT, connection migration), the TLS 1.3 handshake, where TLS terminates
- **Traps:** "HTTP/2 removed head-of-line blocking" (TCP still has it); 0-RTT on non-idempotent requests, which can be replayed; not saying where TLS terminates
- **Builds on:** 2.2

### ✅ 2.4 Forward and reverse proxies · Medium
`phase-02-fundamentals/04-forward-and-reverse-proxies.md`
- **Covers:** forward vs reverse proxy, what a reverse proxy does (TLS termination, caching, compression, routing), Nginx, Envoy and HAProxy, sidecars, how proxies relate to load balancers and API gateways
- **Traps:** mixing up reverse proxy, load balancer and API gateway; a single proxy instance as a single point of failure
- **Builds on:** 2.3

### ✅ 2.5 RPC and abstractions · Medium
`phase-02-fundamentals/05-rpc-and-abstractions.md`
- **Covers:** why abstractions matter, how RPC works (stubs, serialization, interface definitions), why remote calls differ from local ones (latency, partial failure, timeouts), the fallacies of distributed computing, sync vs async calls
- **Traps:** treating a remote call like a local function call; retrying non-idempotent calls blindly; calls with no timeout
- **Builds on:** 2.3

### ✅ 2.6 Data formats and schema evolution · Low
`phase-02-fundamentals/06-data-formats-and-schema-evolution.md`
- **Covers:** JSON vs Protobuf vs Avro (size, speed, tooling), backward and forward compatibility, field numbers and defaults, schema registries, versioning events on a queue
- **Traps:** reusing or renumbering a Protobuf field; assuming every consumer upgrades at the same time
- **Builds on:** 2.5

### ✅ 2.7 Threads, event loops and connection pools · Medium
`phase-02-fundamentals/07-threads-event-loops-connection-pools.md`
- **Covers:** thread-per-request vs event loop, blocking vs non-blocking I/O, CPU-bound vs I/O-bound work, database connection limits and pooling (PgBouncer), sizing with Little's Law
- **Traps:** adding threads to a CPU-bound workload; autoscaled app servers exhausting database connections; sizing pools by guesswork

### ✅ 2.8 Consistency models · High
`phase-02-fundamentals/08-consistency-models.md`
- **Covers:** linearizability, sequential, causal and eventual consistency; session guarantees (read-your-writes, monotonic reads, consistent prefix); what each looks like to a user; choosing per feature (a balance vs a like count)
- **Traps:** confusing CAP's C (linearizability) with ACID's C; saying "eventually consistent" without saying what the user sees; strong consistency everywhere "to be safe"

### ✅ 2.9 Failure models · Medium
`phase-02-fundamentals/09-failure-models.md`
- **Covers:** crash, omission, timing and Byzantine failures; partial failure; network partitions; why slow and dead look the same; gray failures
- **Traps:** treating a timeout as proof the request failed (it may have succeeded); designing only for clean crashes; ignoring servers that are slow but alive
- **Builds on:** 2.5

---

## Phase 3: Non-functional characteristics

Grokking's non-functional characteristics, plus latency, SLOs and cost.

### ✅ 3.1 Scalability · High
`phase-03-non-functional/01-scalability.md`
- **Covers:** vertical vs horizontal scaling, stateless services and where state goes, scaling for load, data size and geography, the scale cube, coordination limits
- **Traps:** "just add servers" while state still lives on them; scaling the app tier while the database is the bottleneck; treating scalability as throughput only
- **Builds on:** 2.7

### ✅ 3.2 Availability · High
`phase-03-non-functional/02-availability.md`
- **Covers:** the nines as downtime per year, availability of components in series and in parallel, redundancy, active-active vs active-passive, failover time, removing single points of failure, measuring availability
- **Traps:** adding a dependency without noticing that availabilities multiply; promising five nines without counting failover time; assuming failover works when it's never been tested
- **Builds on:** 2.9

### ✅ 3.3 Reliability and durability · High
`phase-03-non-functional/03-reliability-and-durability.md`
- **Covers:** reliability (MTBF, MTTR, faults vs failures), durability (replication, fsync, backups, erasure coding), how both differ from availability
- **Traps:** treating availability and durability as the same thing; acknowledging a write before it's durable; "we replicate, so we don't need backups" (replication copies deletes and corruption too)
- **Builds on:** 3.2

### ✅ 3.4 Latency and throughput · High
`phase-03-non-functional/04-latency-and-throughput.md`
- **Covers:** percentiles (p50, p99, p999), why averages hide problems, tail latency amplification under fan-out, latency budgets, queueing and why latency climbs steeply near full utilization, hedged requests
- **Traps:** quoting averages; ignoring tail amplification when one request fans out to many servers; running servers near full utilization and expecting stable latency
- **Builds on:** 2.7 · **Deeper in:** 4.1

### ✅ 3.5 CAP and PACELC · High
`phase-03-non-functional/05-cap-and-pacelc.md`
- **Covers:** what C, A and P actually mean, why partition tolerance isn't optional, CP vs AP examples, PACELC's latency vs consistency trade-off when there's no partition, where real databases sit (Spanner, Cassandra, DynamoDB, MongoDB)
- **Traps:** "pick two of three"; calling a distributed system CA; labelling a tunable database as simply CP or AP
- **Builds on:** 2.8, 2.9

### ✅ 3.6 Fault tolerance and disaster recovery · Medium
`phase-03-non-functional/06-fault-tolerance-and-disaster-recovery.md`
- **Covers:** redundancy by server, rack, zone and region; RPO and RTO; backups and point-in-time recovery; DR tiers (backup and restore, pilot light, warm standby, active-active); failover drills and chaos engineering
- **Traps:** backups that have never been restored; RPO and RTO targets the architecture can't meet; a recovery plan that depends on the failed region
- **Builds on:** 3.2, 3.3

### ✅ 3.7 SLIs, SLOs and SLAs · Medium
`phase-03-non-functional/07-slis-slos-slas.md`
- **Covers:** choosing SLIs (availability, latency, freshness, correctness), setting SLOs, error budgets, SLAs and penalties, burn-rate alerts, using the budget to decide on releases
- **Traps:** a 100% target; SLOs on CPU or other internals users don't feel; mixing up SLOs and SLAs
- **Builds on:** 3.2, 3.4

### ✅ 3.8 Maintainability and cost · Low
`phase-03-non-functional/08-maintainability-and-cost.md`
- **Covers:** operability, simplicity, evolvability, cost as a requirement (storage tiers, egress, over-provisioning)
- **Traps:** a design that needs its own team to run; ignoring egress and storage costs at scale; adding a new technology for a single feature
- **Deeper in:** 4.4, 5.9

---

## Phase 4: Estimation

Grokking's back-of-the-envelope module, with the numbers worth memorizing.

### ✅ 4.1 Numbers to memorize · High
`phase-04-estimation/01-numbers-to-memorize.md`
- **Covers:** latency numbers (memory, SSD, network within a zone and across regions), powers of two, seconds in a day, what one server handles (web server, Redis, Postgres, a Kafka partition), typical object sizes
- **Traps:** exact figures where an order of magnitude is enough; numbers from the spinning-disk era; forgetting cross-region round trips
- **Builds on:** 3.4

### ✅ 4.2 Traffic and peak load · High
`phase-04-estimation/02-traffic-and-peak-load.md`
- **Covers:** daily users to requests per second, read/write ratio, peak factor, spikes from events, requests per user action
- **Traps:** designing for the average instead of the peak; forgetting that one user action triggers several requests; per-day vs per-second slips
- **Builds on:** 4.1

### ✅ 4.3 Storage and bandwidth · High
`phase-04-estimation/03-storage-and-bandwidth.md`
- **Covers:** size × count × retention, replication and index overhead, five-year growth, hot vs cold data, ingress vs egress
- **Traps:** forgetting replication and indexes; mixing bits and bytes; keeping everything on hot storage
- **Builds on:** 4.1

### ✅ 4.4 Memory and server count · Medium
`phase-04-estimation/04-memory-and-server-count.md`
- **Covers:** cache sizing from the hot set (the 80/20 rule), servers from peak load and per-server capacity, headroom, rough cost
- **Traps:** caching the whole dataset; no headroom for losing a server or a zone; forgetting limits other than CPU (connections, memory, disk I/O)
- **Builds on:** 4.2, 4.3

### ✅ 4.5 Worked examples · High
`phase-04-estimation/05-worked-examples.md`
- **Covers:** full estimates for a URL shortener, a Twitter timeline, YouTube storage and a chat service, each showing which design decision the numbers drove
- **Traps:** estimates that don't change any decision; spending more than about five minutes; refusing to round
- **Builds on:** 4.4

---

## Phase 5: Building blocks

Grokking's building blocks in its order, plus an API gateway and an opening page on why each block exists. Each page explains the concepts it needs and links to the deeper page in phases 6–10.

### ✅ 5.1 From one server to millions · High
`phase-05-building-blocks/01-from-one-server-to-millions.md`
- **Covers:** the scaling path (one server, separate database, load balancer, stateless app servers, cache, CDN, read replicas, sharding, queues, multiple regions), the bottleneck that triggers each step, where each building block fits
- **Traps:** jumping to the final architecture for a small system; adding a component without naming the bottleneck it removes
- **Builds on:** 3.1, 4.5

### ✅ 5.2 DNS · Medium
`phase-05-building-blocks/02-dns.md`
- **Covers:** the resolution path (resolver, root, TLD, authoritative), caching and TTLs, record types, GeoDNS and latency-based routing, anycast, health-checked failover
- **Traps:** expecting fast failover with long TTLs; DNS round robin as load balancing (no health checks, clients cache); forgetting DNS is a dependency that can take everything down
- **Builds on:** 2.1

### ✅ 5.3 Load balancer · High
`phase-05-building-blocks/03-load-balancer.md`
- **Covers:** L4 vs L7, algorithms (round robin, weighted, least connections, IP hash, consistent hashing), health checks, sticky sessions, TLS termination, global vs local load balancing, making the load balancer redundant, connection draining
- **Traps:** sticky sessions by default; the load balancer as a single point of failure; health checks that test dependencies so deeply that one database blip fails every server at once
- **Builds on:** 2.3, 2.4

### ✅ 5.4 API gateway · High
`phase-05-building-blocks/04-api-gateway.md`
- **Covers:** routing, authentication, rate limiting, request aggregation, protocol translation, backend-for-frontend, gateway vs load balancer vs service mesh
- **Traps:** business logic in the gateway; the gateway as a bottleneck or single point of failure; confusing the gateway with a load balancer or service mesh
- **Builds on:** 5.3 · **Deeper in:** 8.4, 9.1

### ✅ 5.5 Databases: SQL vs NoSQL · High
`phase-05-building-blocks/05-sql-vs-nosql.md`
- **Covers:** what relational databases guarantee, the NoSQL families at a glance, choosing from access patterns and consistency needs, how each scales, using more than one database, an introduction to replication and partitioning
- **Traps:** "NoSQL because it scales" (Postgres goes far with replicas and sharding); picking a database before knowing the access patterns; choosing NoSQL, then needing joins or multi-row transactions
- **Builds on:** 2.8, 3.5 · **Deeper in:** 6.1, 6.2, 6.7, 6.8

### ✅ 5.6 Key-value store · High · also asked as a design question
`phase-05-building-blocks/06-key-value-store.md`
- **Covers:** a Dynamo-style design: partitioning with consistent hashing, replication, tunable consistency (N, R, W), sloppy quorums and hinted handoff, versioning with vector clocks, anti-entropy with Merkle trees, gossip membership, an LSM storage engine
- **Traps:** "R + W > N means strongly consistent"; no plan for conflicting concurrent writes; ignoring what happens to writes while a replica is down
- **Builds on:** 5.5 · **Deeper in:** 7.1, 7.2, 7.9, 7.10

### ✅ 5.7 CDN · High
`phase-05-building-blocks/07-cdn.md`
- **Covers:** push vs pull, cache keys and Cache-Control, invalidation vs versioned URLs, origin shielding, dynamic content acceleration, edge compute, video delivery, egress cost
- **Traps:** purging the cache on every deploy instead of versioning asset URLs; caching personalized responses, which leaks data between users; forgetting the origin load when the cache is cold
- **Builds on:** 5.2

### ✅ 5.8 Unique ID generator · High · also asked as a design question
`phase-05-building-blocks/08-unique-id-generator.md`
- **Covers:** requirements (unique, sortable, size, throughput), auto-increment, ticket servers and range allocation, UUIDv4, UUIDv7, Snowflake, ULID, clock skew, assigning machine IDs
- **Traps:** random UUIDs as primary keys (poor index locality); ignoring the clock moving backwards in Snowflake; one central counter as a bottleneck and single point of failure
- **Deeper in:** 6.3, 7.3

### ✅ 5.9 Distributed monitoring · Medium
`phase-05-building-blocks/09-distributed-monitoring.md`
- **Covers:** metrics, logs and traces; push vs pull collection; time-series storage and downsampling; server-side and client-side errors; the four golden signals; dashboards; monitoring the monitor
- **Traps:** high-cardinality labels (a user ID as a label) overwhelming the time-series store; monitoring in the same failure domain as the system it watches; averages hiding problems that percentiles show
- **Deeper in:** 9.5

### ✅ 5.10 Distributed cache · High · also asked as a design question
`phase-05-building-blocks/10-distributed-cache.md`
- **Covers:** where to cache, cache-aside, read-through, write-through and write-behind, eviction (LRU, LFU, TTL), invalidation and consistency with the database, Redis vs Memcached, partitioning and replication, hot keys, stampedes, cold starts
- **Traps:** "raise the TTL" to stop a stampede; updating the cache on writes instead of deleting the entry; treating the cache as the source of truth; no plan for a cold cache after a restart
- **Builds on:** 5.3 · **Deeper in:** 7.1, 10.1, 10.3

### ✅ 5.11 Message queue · High · also asked as a design question
`phase-05-building-blocks/11-message-queue.md`
- **Covers:** why go async (decoupling, buffering spikes), point-to-point vs pub-sub, delivery guarantees, acknowledgements and visibility timeouts, retries with backoff, dead-letter queues, ordering, SQS vs RabbitMQ vs Kafka
- **Traps:** promising exactly-once delivery; consumers that aren't idempotent under at-least-once delivery; a poison message blocking the queue with no dead-letter queue; a queue where the caller needs an answer right away
- **Deeper in:** 7.6, 8.7

### ✅ 5.12 Pub-sub and Kafka · High
`phase-05-building-blocks/12-pub-sub-and-kafka.md`
- **Covers:** topics, partitions and offsets; consumer groups; ordering within a partition; choosing the partition key; replication and acks; retention and replay; consumer lag; rebalancing; compacted topics; what Kafka's exactly-once does and doesn't cover
- **Traps:** expecting ordering across partitions; more consumers in a group than partitions (the extras sit idle); a hot partition key; "Kafka gives exactly-once end to end"
- **Builds on:** 5.11 · **Deeper in:** 8.8, 8.10

### ✅ 5.13 Rate limiter · High · also asked as a design question
`phase-05-building-blocks/13-rate-limiter.md`
- **Covers:** where to limit, the algorithms (token bucket, leaky bucket, fixed window, sliding window log, sliding window counter), atomic counters in Redis, limits by user, IP or API key, 429 responses and headers, limits across regions
- **Traps:** fixed windows letting through double the limit at the boundary; read-then-write races in Redis; no plan for when the limiter's store is down (fail open or closed?)
- **Builds on:** 5.4, 5.10

### ✅ 5.14 Blob store · High · also asked as a design question
`phase-05-building-blocks/14-blob-store.md`
- **Covers:** buckets, keys and metadata; separating metadata from data; multipart upload; presigned URLs; replication vs erasure coding; storage tiers and lifecycle rules; garbage-collecting orphaned parts; serving through a CDN
- **Traps:** streaming uploads through app servers instead of using presigned URLs; large blobs in the database; leaving orphaned data when uploads fail halfway
- **Deeper in:** 10.7

### ✅ 5.15 Distributed search · Medium
`phase-05-building-blocks/15-distributed-search.md`
- **Covers:** inverted indexes, tokenizing and analyzers, the indexing pipeline, sharding by document vs by term, scatter-gather queries, BM25 ranking basics, Elasticsearch, keeping the index in sync with the database
- **Traps:** using the search index as the primary database; writing to the database and the index separately (they drift apart); deep pagination across shards
- **Builds on:** 5.12 · **Deeper in:** 6.3, 8.9

### ✅ 5.16 Distributed logging · Low
`phase-05-building-blocks/16-distributed-logging.md`
- **Covers:** structured logs, collection agents, a Kafka pipeline, storage and indexing, retention tiers, sampling, correlation IDs, cost
- **Traps:** logging everything at full volume until the pipeline is the bottleneck; secrets or personal data in logs; logs with no request ID to correlate
- **Builds on:** 5.9, 5.12

### ✅ 5.17 Task scheduler · Medium · also asked as a design question
`phase-05-building-blocks/17-task-scheduler.md`
- **Covers:** one-off vs recurring jobs, storing schedules, finding due jobs efficiently, leasing jobs to workers, at-least-once execution, retries and backoff, priorities and fairness, heartbeats for long jobs, scaling without firing a job twice
- **Traps:** two scheduler instances firing the same job; scanning the whole jobs table every second; no heartbeat, so a dead worker's job is lost or a slow one runs twice
- **Builds on:** 5.11 · **Deeper in:** 7.5, 10.8

### ✅ 5.18 Sharded counters · Medium
`phase-05-building-blocks/18-sharded-counters.md`
- **Covers:** the hot counter problem, splitting a counter into shards, summing on read vs periodic rollups, choosing the shard count, batching writes, approximate counts, CRDT counters
- **Traps:** one row updated by millions of writers; exact real-time counts where approximate is fine; reading every shard on every request at high read volume
- **Builds on:** 5.10 · **Deeper in:** 7.10, 10.3

### ✅ 5.19 Vector search and RAG · Medium
`phase-05-building-blocks/19-vector-search-and-rag.md`
- **Covers:** embeddings, similarity measures, approximate nearest-neighbor indexes (HNSW, IVF), vector databases vs pgvector, hybrid search, the RAG pipeline (chunk, embed, retrieve, rerank, prompt), keeping embeddings fresh, measuring recall
- **Traps:** exact nearest-neighbor search at scale; chunking without measuring retrieval quality; returning documents the user isn't allowed to see
- **Builds on:** 5.15

### ✅ 5.20 LLM inference and serving · Medium
`phase-05-building-blocks/20-llm-inference-and-serving.md`
- **Covers:** prefill vs decode, time to first token and tokens per second, continuous batching, KV cache memory, GPU capacity planning, streaming responses, routing between small and large models, prompt caching, token-based quotas, cost per request
- **Traps:** sizing GPUs by requests per second instead of tokens; ignoring KV cache memory for long contexts; rate limiting by request count when cost is per token
- **Builds on:** 5.13

---

## Phase 6: Databases

Deeper than Grokking's database lessons: the follow-ups senior interviews push on.

### ✅ 6.1 Data modeling · High
`phase-06-databases/01-data-modeling.md`
- **Covers:** modeling from access patterns, normalization vs denormalization, relationships in relational, document and wide-column stores, single-table design, choosing primary keys, time-series data
- **Traps:** modeling entities without listing the queries; denormalizing without a plan to keep copies in sync; designing Cassandra or DynamoDB tables like SQL tables
- **Builds on:** 5.5

### ✅ 6.2 NoSQL families · Medium
`phase-06-databases/02-nosql-families.md`
- **Covers:** key-value, document, wide-column, graph, time-series and search stores; what each queries well and badly; NewSQL (Spanner, CockroachDB)
- **Traps:** a graph database for a two-hop query SQL handles fine; Cassandra for ad-hoc queries; "document databases have no schema" (the schema moves into code)
- **Builds on:** 5.5

### ✅ 6.3 Indexing · High
`phase-06-databases/03-indexing.md`
- **Covers:** B-tree structure, lookups and range scans, composite indexes and column order, covering indexes, selectivity, the write cost of indexes, local vs global secondary indexes in sharded databases, reading a query plan
- **Traps:** indexing every column; the wrong column order in a composite index; a secondary index in a sharded database that turns every query into scatter-gather
- **Builds on:** 6.1

### ✅ 6.4 Storage engines · Medium
`phase-06-databases/04-storage-engines.md`
- **Covers:** B-trees vs LSM trees (memtable, SSTables, compaction, Bloom filters), write-ahead logs, read, write and space amplification, row vs column storage, which databases use which
- **Traps:** "LSM trees are always faster" (for writes, yes; reads and compaction cost more); compaction stalls and latency spikes; acknowledging writes before the log is flushed
- **Builds on:** 6.3

### ✅ 6.5 Transactions and isolation levels · High
`phase-06-databases/05-transactions-and-isolation-levels.md`
- **Covers:** what ACID means precisely, the anomalies (dirty read, non-repeatable read, phantom, lost update, write skew), the isolation levels and how databases implement them, default levels in Postgres and MySQL, choosing a level
- **Traps:** assuming the default level prevents lost updates or write skew; serializable everywhere regardless of cost; confusing ACID's C with CAP's C
- **Builds on:** 2.8

### ✅ 6.6 Locking and concurrency control · High
`phase-06-databases/06-locking-and-concurrency-control.md`
- **Covers:** pessimistic locks (SELECT FOR UPDATE), optimistic concurrency with version columns, MVCC, deadlocks and lock ordering, atomic conditional updates, choosing by contention level
- **Traps:** read-modify-write in application code with no lock or condition; optimistic locking under heavy contention, which turns into retry storms; holding a lock across a network call
- **Builds on:** 6.5

### ✅ 6.7 Replication · High
`phase-06-databases/07-replication.md`
- **Covers:** single-leader (sync, async, semi-sync), multi-leader, leaderless, replication lag and the anomalies it causes, failover and split brain, read replicas, change data capture from the log
- **Traps:** reading from a replica right after a write, so users don't see their own change; async replication plus failover losing acknowledged writes; multi-leader with no conflict plan
- **Builds on:** 2.8, 3.5

### ✅ 6.8 Sharding and partitioning · High
`phase-06-databases/08-sharding-and-partitioning.md`
- **Covers:** range, hash, directory and geographic partitioning; choosing a shard key; hot shards; cross-shard queries and transactions; resharding; vertical partitioning; when not to shard yet
- **Traps:** sharding before trying indexes, replicas, caching and a bigger machine; a shard key that creates hot spots (timestamps, celebrity IDs); a key that forces frequent cross-shard joins
- **Builds on:** 5.5, 6.7

### ✅ 6.9 Geospatial indexing · Medium
`phase-06-databases/09-geospatial-indexing.md`
- **Covers:** why separate latitude and longitude indexes fail, geohash (precision, neighbors, edges), quadtrees, S2 and H3, PostGIS and Redis GEO, static places vs moving objects
- **Traps:** searching only the user's own geohash cell; rebuilding a quadtree constantly for millions of moving drivers; range queries on two separate B-tree indexes
- **Builds on:** 6.3

### ✅ 6.10 OLTP vs OLAP · Low
`phase-06-databases/10-oltp-vs-olap.md`
- **Covers:** transactional vs analytical workloads, column stores, warehouses and lakes, ETL vs ELT, star schemas, keeping analytics off the production database
- **Traps:** analytics queries on the production primary; a row store for aggregations over billions of rows
- **Builds on:** 6.4

### ✅ 6.11 Zero-downtime migrations · Low
`phase-06-databases/11-zero-downtime-migrations.md`
- **Covers:** expand and contract, online schema change tools, batched backfills, moving to a new database (dual writes vs CDC, shadow reads, cutover), rollback plans
- **Traps:** a migration that locks a large table; shipping a schema change and the code that depends on it in one step; a cutover with no way back
- **Builds on:** 6.3, 6.7

---

## Phase 7: Distributed systems

The ideas behind the building blocks, at the depth follow-up questions reach.

### ✅ 7.1 Consistent hashing · High
`phase-07-distributed-systems/01-consistent-hashing.md`
- **Covers:** why hash-mod-N breaks when nodes change, the ring, virtual nodes, adding and removing nodes, replicas on the ring, bounded loads, rendezvous and jump hashing
- **Traps:** no virtual nodes, so load and rebalancing are uneven; assuming it fixes hot keys (one key still lands on one node); saying "only 1/N of keys move" without saying where
- **Builds on:** 6.8

### ✅ 7.2 Quorums · High
`phase-07-distributed-systems/02-quorums.md`
- **Covers:** N, R and W; why R + W > N overlaps; tuning for reads or writes; sloppy quorums and hinted handoff; read repair; why quorums alone don't give linearizability
- **Traps:** "R + W > N means strongly consistent"; W = 1 for data that must not be lost; forgetting that sloppy quorums may not overlap
- **Builds on:** 6.7

### ✅ 7.3 Time and ordering · Medium
`phase-07-distributed-systems/03-time-and-ordering.md`
- **Covers:** why wall clocks can't order events (skew, NTP jumps), monotonic vs wall clocks, Lamport timestamps, vector clocks, hybrid logical clocks, Spanner's TrueTime
- **Traps:** ordering events from different machines by timestamp; last-write-wins with skewed clocks silently dropping writes; measuring durations with the wall clock
- **Builds on:** 2.9

### ✅ 7.4 Consensus and leader election · Medium
`phase-07-distributed-systems/04-consensus-and-leader-election.md`
- **Covers:** what consensus is for, Raft (terms, log replication, majorities), Paxos at a high level, ZooKeeper and etcd, split brain, why clusters have 2f + 1 nodes, the cost of consensus
- **Traps:** leader election on a heartbeat alone, with no fencing, so two leaders act at once; an even number of nodes; consensus on the hot data path when it's only needed for metadata
- **Builds on:** 6.7, 7.3

### ✅ 7.5 Distributed locks · High
`phase-07-distributed-systems/05-distributed-locks.md`
- **Covers:** when you need one, Redis locks and how they fail, the Redlock debate, leases, fencing tokens, ZooKeeper and etcd locks, alternatives (conditional writes, idempotency, one writer per partition)
- **Traps:** a lock with expiry but no fencing token (a paused process wakes up still believing it holds the lock); relying on a Redis lock for correctness rather than efficiency; reaching for a lock where a conditional write is enough
- **Builds on:** 6.6, 7.4

### ✅ 7.6 Idempotency and delivery guarantees · High
`phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md`
- **Covers:** at-most-once, at-least-once and "exactly-once" (really effectively-once), idempotency keys, naturally idempotent operations, deduplication windows, idempotent consumers
- **Traps:** promising exactly-once delivery; recording the idempotency key after doing the work, so a crash in between causes a duplicate; storing the key but not the original response
- **Builds on:** 2.5, 5.11

### ✅ 7.7 Distributed transactions · High
`phase-07-distributed-systems/07-distributed-transactions.md`
- **Covers:** why cross-service transactions are hard, two-phase commit and its blocking problem, sagas (choreography vs orchestration, compensating actions), try-confirm-cancel, choosing between them
- **Traps:** two-phase commit across services owned by different teams; compensations that can themselves fail and aren't retried; ignoring the in-between states users can see
- **Builds on:** 6.5, 7.6

### ✅ 7.8 Probabilistic data structures · Medium
`phase-07-distributed-systems/08-probabilistic-data-structures.md`
- **Covers:** Bloom filters (false positives, no false negatives, sizing), Count-Min Sketch, HyperLogLog (about 1% error in 12 KB), when approximate answers are fine, where each shows up
- **Traps:** a Bloom filter where false positives are unacceptable and there's no fallback check; needing deletes from a standard Bloom filter; exact distinct counts over billions of events
- **Builds on:** 6.4

### ✅ 7.9 Gossip and failure detection · Low
`phase-07-distributed-systems/09-gossip-and-failure-detection.md`
- **Covers:** heartbeats and timeouts, phi accrual detectors, gossip-based membership, SWIM, convergence time, false positives
- **Traps:** a fixed timeout that flaps under load; all-to-all heartbeats; declaring nodes dead too quickly and triggering expensive rebalancing
- **Builds on:** 2.9

### ✅ 7.10 Conflict resolution and repair · Low
`phase-07-distributed-systems/10-conflict-resolution-and-repair.md`
- **Covers:** concurrent writes in multi-leader and leaderless systems, last-write-wins and lost data, keeping siblings with vector clocks, application-level merges, CRDTs, Merkle-tree anti-entropy, read repair
- **Traps:** last-write-wins for data where losing a write matters; assuming CRDTs merge the way users meant; no anti-entropy, so replicas drift forever
- **Builds on:** 7.2, 7.3

---

## Phase 8: APIs and architecture

How services talk to each other, and how they cope when others fail.

### ✅ 8.1 REST API design · High
`phase-08-apis-and-architecture/01-rest-api-design.md`
- **Covers:** resources and URLs, methods and status codes, idempotency keys for POST, offset vs cursor pagination, filtering and sorting, versioning, error formats, long-running operations (202 and a status URL), evolving an API without breaking clients
- **Traps:** offset pagination over large or changing data; retried POSTs creating duplicates; breaking changes with no versioning
- **Builds on:** 2.3, 7.6

### ✅ 8.2 REST vs gRPC vs GraphQL · High
`phase-08-apis-and-architecture/02-rest-vs-grpc-vs-graphql.md`
- **Covers:** strengths of each, gRPC for internal calls and streaming, GraphQL's N+1 problem and batching, caching differences, choosing per boundary (public API, internal services, mobile backend)
- **Traps:** GraphQL with no depth or cost limits, so one query can overload the backend; gRPC straight from browsers; "GraphQL is faster" (it moves work to the server)
- **Builds on:** 2.6, 8.1

### ✅ 8.3 Real-time communication · High
`phase-08-apis-and-architecture/03-real-time-communication.md`
- **Covers:** short polling, long polling, SSE, WebSockets and webhooks from the server's side; what persistent connections cost; scaling WebSockets; webhook retries, signatures and idempotency
- **Traps:** WebSockets for one-way updates where SSE is simpler; connection state in app servers with no plan for reconnects; webhooks without signature checks or retries
- **Builds on:** 2.3, 5.12 · **Deeper in:** 10.6

### ✅ 8.4 Monolith vs microservices · High
`phase-08-apis-and-architecture/04-monolith-vs-microservices.md`
- **Covers:** modular monoliths, what microservices give and cost, finding service boundaries, a database per service, the distributed monolith, Conway's law, when to split
- **Traps:** microservices for a small team or an early product; services sharing one database; long chains of synchronous calls (latency adds up, availability multiplies down)
- **Builds on:** 5.4

### ✅ 8.5 Service discovery and service mesh · Low
`phase-08-apis-and-architecture/05-service-discovery-and-mesh.md`
- **Covers:** client-side vs server-side discovery, registries (Consul, etcd, Kubernetes DNS), service meshes (sidecars, mTLS, retries, traffic splitting) and what they cost
- **Traps:** hard-coded hosts; retries configured in both the mesh and the app, multiplying load; a mesh for a handful of services
- **Builds on:** 5.3, 8.4

### ✅ 8.6 Resilience patterns · High
`phase-08-apis-and-architecture/06-resilience-patterns.md`
- **Covers:** timeouts and deadline propagation, retries with exponential backoff and jitter, retry budgets, circuit breakers, bulkheads, fallbacks and graceful degradation, hedged requests, cascading failures
- **Traps:** retries at every layer (three layers of three attempts is 27 calls); retries without jitter, which arrive in synchronized waves; no timeout, or one longer than the caller's
- **Builds on:** 2.9, 3.4

### ✅ 8.7 Backpressure and load shedding · Medium
`phase-08-apis-and-architecture/07-backpressure-and-load-shedding.md`
- **Covers:** what happens when work arrives faster than it's served, bounded queues, signalling backpressure (429, 503, Retry-After), shedding by priority, admission control, autoscaling lag, serving stale data or turning features off
- **Traps:** unbounded queues ("we'll catch up"); autoscaling as the only plan for spikes; shedding load at random instead of by priority
- **Builds on:** 5.11, 8.6

### ✅ 8.8 Event-driven architecture · Medium
`phase-08-apis-and-architecture/08-event-driven-architecture.md`
- **Covers:** events vs commands, choreography vs orchestration, event sourcing (append-only log, snapshots, rebuilding state), CQRS, eventually consistent read models, evolving event schemas
- **Traps:** event sourcing for simple CRUD; no plan for changing event schemas; users seeing stale read models with no handling in the product
- **Builds on:** 5.12

### ✅ 8.9 Outbox and change data capture · Medium
`phase-08-apis-and-architecture/09-outbox-and-cdc.md`
- **Covers:** the dual-write problem, the transactional outbox, CDC from the database log (Debezium), ordering and duplicates, uses (search sync, cache invalidation, analytics)
- **Traps:** writing to the database and publishing to Kafka as two steps and hoping both succeed; publishing before the transaction commits; consumers that can't handle redelivery
- **Builds on:** 6.7, 8.8

### ✅ 8.10 Batch and stream processing · Medium
`phase-08-apis-and-architecture/10-batch-and-stream-processing.md`
- **Covers:** batch (MapReduce, Spark) vs stream (Flink, Kafka Streams), event time vs processing time, windows, watermarks and late events, state and checkpoints, exactly-once in stream processors, Lambda vs Kappa
- **Traps:** windowing by processing time when events arrive late; ignoring late data; claiming end-to-end exactly-once without idempotent sinks
- **Builds on:** 5.12, 7.6

---

## Phase 9: Security and operations

Keeping the system safe, observable and deployable.

### ✅ 9.1 Authentication · High
`phase-09-security-and-operations/01-authentication.md`
- **Covers:** sessions vs tokens, JWTs (signing, expiry, refresh tokens, revocation), OAuth 2.0 (authorization code with PKCE, client credentials), OpenID Connect, single sign-on, service-to-service auth, password hashing, MFA
- **Traps:** long-lived JWTs with no way to revoke them; using OAuth alone as login (it's authorization; OIDC adds identity); hashing passwords with a fast hash like SHA-256
- **Builds on:** 8.1

### ✅ 9.2 Authorization · Medium
`phase-09-security-and-operations/02-authorization.md`
- **Covers:** role-based, attribute-based and relationship-based access (Zanzibar), where checks run, policy engines, tenant isolation, least privilege, object-level checks
- **Traps:** checking permissions only at the gateway; trusting IDs from the request without an object-level check; role explosion
- **Builds on:** 9.1

### ✅ 9.3 Encryption and secrets · Medium
`phase-09-security-and-operations/03-encryption-and-secrets.md`
- **Covers:** TLS everywhere including internal traffic, mTLS, encryption at rest, envelope encryption with a KMS, key rotation, secrets managers, hashing vs encryption, tokenizing card data, end-to-end encryption basics
- **Traps:** secrets committed to git; rotating keys with no way to read data encrypted under old ones; data encrypted at rest but logged in plain text
- **Builds on:** 2.3

### ✅ 9.4 Protecting against abuse · Medium
`phase-09-security-and-operations/04-protecting-against-abuse.md`
- **Covers:** DDoS at the network and application layers, WAFs and CDN shielding, quotas, bot detection, injection, SSRF, request size limits, credential stuffing, spam and fake accounts
- **Traps:** rate limiting only by IP; no limits on request size or query cost; fetching user-supplied URLs (webhooks, image imports) that can reach internal endpoints
- **Builds on:** 5.7, 5.13

### ✅ 9.5 Tracing and alerting · Medium
`phase-09-security-and-operations/05-tracing-and-alerting.md`
- **Covers:** distributed tracing (trace and span IDs, context propagation, head vs tail sampling), OpenTelemetry, logs carrying trace IDs, alerting on symptoms, SLO burn-rate alerts, alert fatigue, on-call, runbooks, postmortems
- **Traps:** alerting on CPU instead of what users feel; tracing every request at scale, or sampling up front and missing the rare errors; pages with no runbook
- **Builds on:** 3.7, 5.9

### ✅ 9.6 Deployment strategies · Medium
`phase-09-security-and-operations/06-deployment-strategies.md`
- **Covers:** rolling, blue-green and canary deploys, metric-based promotion, feature flags, dark launches and shadow traffic, schema changes alongside deploys, rollback vs roll forward
- **Traps:** blue-green where the new version migrates the shared database in a way the old one can't read; canaries with no automated comparison; flags that are never removed
- **Builds on:** 5.3, 6.11

### ✅ 9.7 Multi-region architecture · Medium
`phase-09-security-and-operations/07-multi-region-architecture.md`
- **Covers:** why go multi-region (latency, disaster recovery, data residency), active-passive vs active-active, cross-region replication and conflicts, routing users, a home region per user, cell-based architecture
- **Traps:** active-active writes with no conflict strategy; a "global" service that actually lives in one region; synchronous cross-region replication without counting the round trip on every write
- **Builds on:** 3.6, 5.2, 6.7

### ✅ 9.8 Containers, serverless and autoscaling · Low
`phase-09-security-and-operations/08-containers-serverless-autoscaling.md`
- **Covers:** containers vs VMs, Kubernetes basics (pods, deployments, services, autoscalers), choosing scaling signals (CPU, queue depth, custom metrics), scale-up lag, serverless (cold starts, concurrency limits, cost model)
- **Traps:** scaling an I/O-bound service on CPU; scaling app servers until the database falls over; serverless for steady heavy traffic or latency-critical paths
- **Builds on:** 3.1

---

## Phase 10: Scaling patterns

Reusable answers that come up across many design problems.

### ✅ 10.1 Scaling reads · High
`phase-10-scaling-patterns/01-scaling-reads.md`
- **Covers:** the order of moves (fix queries and indexes, cache, read replicas, CDN, precomputed read models, sharding), cache hit-ratio math, read-your-writes with replicas and caches
- **Traps:** adding replicas before fixing a missing index; reading stale data from a replica right after a write; caching with no invalidation plan
- **Builds on:** 5.7, 5.10, 6.3, 6.7

### ✅ 10.2 Scaling writes · High
`phase-10-scaling-patterns/02-scaling-writes.md`
- **Covers:** batching, queueing writes, write-optimized storage, sharding by the write key, fewer indexes, aggregating before writing, backpressure
- **Traps:** a single hot write key no sharding can fix; async writes without telling users their change isn't visible yet; a write-behind cache that loses data on a crash
- **Builds on:** 5.11, 6.4, 6.8

### ✅ 10.3 Hot keys and the celebrity problem · High
`phase-10-scaling-patterns/03-hot-keys.md`
- **Covers:** detecting hot keys, splitting a key with suffixes, replicating hot reads, in-process caches, coalescing duplicate requests, special handling for celebrity accounts
- **Traps:** assuming even hashing prevents hot spots; splitting a key for writes with no plan to read it back; ignoring celebrities in a fan-out design
- **Builds on:** 7.1, 7.8

### ✅ 10.4 Fan-out on write vs read · High
`phase-10-scaling-patterns/04-fan-out-on-write-vs-read.md`
- **Covers:** push (precomputed timelines), pull (merge at read time), hybrid for celebrities, the cost math, storing timelines (capped lists), skipping inactive users, fan-out for notifications
- **Traps:** pure fan-out on write for accounts with millions of followers; pure fan-out on read for heavy readers; precomputing timelines for users who never log in
- **Builds on:** 5.10, 5.11

### ✅ 10.5 Handling contention · High
`phase-10-scaling-patterns/05-handling-contention.md`
- **Covers:** double booking and overselling, row locks, conditional updates, unique constraints, optimistic concurrency, holds with expiry, one writer per item through a queue, virtual waiting rooms
- **Traps:** check-then-act in application code; a distributed lock where one conditional UPDATE works; holds that never expire, so stock stays stuck
- **Builds on:** 6.6, 7.5

### ✅ 10.6 Real-time updates at scale · High
`phase-10-scaling-patterns/06-real-time-updates-at-scale.md`
- **Covers:** connection gateway servers, routing a message to the right connection (pub-sub, connection registry), presence, fan-out to large rooms, catching up after a reconnect, heartbeats, reconnect storms
- **Traps:** broadcasting every message to every gateway; no catch-up after a reconnect, so messages are lost; every client reconnecting at once after a deploy
- **Builds on:** 5.12, 8.3

### ✅ 10.7 Large file uploads · Medium
`phase-10-scaling-patterns/07-large-file-uploads.md`
- **Covers:** presigned URLs, multipart and resumable uploads, checksums, processing after upload (thumbnails, transcoding, scanning), tracking upload state, deduplicating by content hash
- **Traps:** proxying gigabytes through app servers; no resume, so a dropped connection restarts a 5 GB upload; no state machine, so "uploaded" and "processed" get confused
- **Builds on:** 5.14

### ✅ 10.8 Long-running and multi-step jobs · Medium
`phase-10-scaling-patterns/08-long-running-jobs.md`
- **Covers:** returning a job ID and letting clients poll or receive a webhook, worker pools, job state machines, checkpoints, workflow engines (Temporal, Step Functions) vs hand-built sagas, heartbeats, idempotent steps
- **Traps:** holding an HTTP request open for minutes; restarting a three-hour job from zero after a crash; steps that aren't safe to retry
- **Builds on:** 5.17, 7.7

---

## Phase 11: Design problems

Problems marked \* are additions; the rest are in the course. **Reuses** lists the pages each problem draws on.

**Starter**

### ✅ 11.1 TinyURL · High
`phase-11-design-problems/01-tinyurl.md`
- **Deep dives:** generating short keys (hash and check for collisions, a counter with base62, or a pre-generated key service), the redirect path at 100 reads per write, custom aliases and expiry
- **Traps:** truncating a hash with no collision handling; one counter as a bottleneck and single point of failure; 301 redirects when click analytics are needed (browsers cache them)
- **Reuses:** 4.5, 5.8, 5.10, 6.8

### ✅ 11.2 Pastebin \* · Medium
`phase-11-design-problems/02-pastebin.md`
- **Deep dives:** metadata in a database and content in a blob store, serving popular pastes from a CDN, expiring old pastes
- **Traps:** storing large pastes in the database; scanning the whole table to find expired pastes; no size limit
- **Reuses:** 5.7, 5.8, 5.14

### ✅ 11.3 Twitter · High
`phase-11-design-problems/03-twitter.md`
- **Deep dives:** the home timeline (hybrid fan-out), storing tweets (Snowflake IDs, sharding choices), search and trending
- **Traps:** fan-out on write for celebrities; sharding tweets by user ID without discussing celebrity hot shards; building each timeline from scratch on every request
- **Reuses:** 5.8, 5.10, 6.8, 10.3, 10.4

### ✅ 11.4 Newsfeed · High
`phase-11-design-problems/04-newsfeed.md`
- **Deep dives:** the ranking pipeline (candidates, features, scoring, filtering), the feed cache, paginating a feed that changes underneath the user
- **Traps:** offset pagination on a feed; re-ranking on every page fetch, which duplicates and skips posts; treating ranking as a simple ORDER BY
- **Reuses:** 5.10, 8.1, 10.4

### ✅ 11.5 Instagram · High
`phase-11-design-problems/05-instagram.md`
- **Deep dives:** the photo upload pipeline (presigned upload, resizing into variants), image storage and CDN delivery, reusing the feed design
- **Traps:** serving original-size images; processing images inside the upload request; copying the Twitter design without discussing media
- **Reuses:** 5.7, 5.14, 6.8, 10.4, 10.7

### ✅ 11.6 WhatsApp · High
`phase-11-design-problems/06-whatsapp.md`
- **Deep dives:** the delivery path (connection gateways, a session registry, store-and-forward for offline users), sent, delivered and read receipts, ordering within a conversation, group fan-out, end-to-end encryption at a high level
- **Traps:** ordering messages by timestamps from different machines; retries without message IDs, so duplicates appear; pushing every presence change to every contact
- **Reuses:** 5.8, 5.11, 8.3, 9.3, 10.6

### ✅ 11.7 Typeahead suggestion · High
`phase-11-design-problems/07-typeahead.md`
- **Deep dives:** a trie with the top suggestions cached at each node, rebuilding it offline from query logs, serving from memory with sharding, the latency budget, client-side debouncing and caching
- **Traps:** a database query on every keystroke; updating the trie live on every search; sharding by first letter (far more words start with "s" than "x")
- **Reuses:** 5.10, 6.8, 8.10

### ✅ 11.8 Web crawler · High
`phase-11-design-problems/08-web-crawler.md`
- **Deep dives:** the URL frontier (priority plus per-host politeness queues), deduplicating URLs and content, DNS caching, robots.txt, crawler traps, distributing work by host
- **Traps:** hammering one host; crawling the same content under different URLs; no protection against infinite URL spaces such as calendars
- **Reuses:** 5.2, 5.11, 5.14, 7.1, 7.8

**Intermediate**

### ✅ 11.9 YouTube · High
`phase-11-design-problems/09-youtube.md`
- **Deep dives:** upload and transcoding (chunked upload, a pipeline of tasks per resolution), adaptive bitrate streaming through a CDN, metadata and view counts
- **Traps:** transcoding inside the upload request; streaming from the origin instead of the CDN; view counts as one row updated by everyone
- **Reuses:** 5.7, 5.14, 5.18, 10.7, 10.8

### ✅ 11.10 Dropbox \* · High
`phase-11-design-problems/10-dropbox.md`
- **Deep dives:** chunking and deduplicating by content hash, the metadata service (files, folders, versions), sync between devices (change notifications, uploading only changed chunks), conflicting edits
- **Traps:** uploading the whole file on every change; routing file bytes through the app servers; silently overwriting edits made on another device
- **Reuses:** 5.14, 6.5, 7.10, 8.3, 10.7

### ✅ 11.11 Notification system \* · High
`phase-11-design-problems/11-notification-system.md`
- **Deep dives:** the pipeline (event, preferences, a queue per channel, providers such as APNs, FCM, email and SMS), retries and deduplication, user preferences and frequency limits, scheduling and priorities
- **Traps:** sending from inside the request path; duplicate notifications on retry with no idempotency key; one queue for every channel, so a slow SMS provider delays push
- **Reuses:** 5.11, 5.13, 5.17, 7.6, 8.6

### ✅ 11.12 Yelp (proximity service) · Medium
`phase-11-design-problems/12-yelp.md`
- **Deep dives:** choosing a geospatial index for places that rarely move, radius search across cell boundaries, caching a read-heavy workload, aggregating reviews and ratings
- **Traps:** range queries on separate latitude and longitude indexes; searching a single geohash cell; recomputing average ratings on every read
- **Reuses:** 5.10, 5.18, 6.1, 6.9

### ✅ 11.13 Uber · High
`phase-11-design-problems/13-uber.md`
- **Deep dives:** ingesting driver locations every few seconds into an in-memory geo index, matching riders to drivers without offering one driver twice, the trip state machine
- **Traps:** writing every location update to the primary database; constantly rebuilding a quadtree for moving drivers; offering the same driver to two riders at once
- **Reuses:** 6.9, 7.5, 10.2, 10.5, 10.6

### ✅ 11.14 Food delivery \* · Medium
`phase-11-design-problems/14-food-delivery.md`
- **Deep dives:** the order state machine across customer, restaurant and courier, assigning couriers and live tracking, paying through a saga
- **Traps:** one synchronous chain across every service to place an order; no path for a restaurant or courier that declines; polling courier locations from the database
- **Reuses:** 6.9, 7.7, 10.5, 10.6, 10.8

### ✅ 11.15 Ticketmaster \* · High
`phase-11-design-problems/15-ticketmaster.md`
- **Deep dives:** seat holds that expire, preventing double booking, a virtual waiting room for on-sale spikes, caching event browsing
- **Traps:** locking seats in app server memory; holds that never expire; letting the on-sale spike hit the booking database directly
- **Reuses:** 5.10, 5.13, 6.6, 8.7, 10.5

### ✅ 11.16 Hotel booking \* · Medium
`phase-11-design-problems/16-hotel-booking.md`
- **Deep dives:** inventory as one row per room type per night, reserving a date range atomically, overbooking policy, idempotent booking requests, cached search vs consistent booking
- **Traps:** availability stored as one row per hotel; booking a date range one night at a time, leaving partial bookings; a retried request booking twice
- **Reuses:** 6.1, 6.5, 7.6, 10.5

### ✅ 11.17 Flash sale \* · Medium
`phase-11-design-problems/17-flash-sale.md`
- **Deep dives:** decrementing stock under extreme contention (atomic counters in Redis, stock split across shards), queueing orders, a waiting room and rate limits, blocking bots, settling payments asynchronously
- **Traps:** decrementing stock in the relational database on every request at peak; overselling through check-then-decrement; letting bots take the stock
- **Reuses:** 5.11, 5.13, 5.18, 8.7, 10.5

### ✅ 11.18 Leaderboard \* · Medium
`phase-11-design-problems/18-leaderboard.md`
- **Deep dives:** sorted sets in Redis, scaling past one node, a user's rank among millions, daily and weekly boards, rebuilding after data loss
- **Traps:** ORDER BY score on the primary database for every request; sharding by user ID and then needing a global rank; no plan to rebuild if Redis is lost
- **Reuses:** 5.10, 6.8, 10.2

### ✅ 11.19 Top K trending \* · High
`phase-11-design-problems/19-top-k-trending.md`
- **Deep dives:** counting heavy hitters on a stream (Count-Min Sketch plus a heap), time windows and late events, a batch path for exact results, combining counts across partitions
- **Traps:** an exact hash map over billions of items; merging per-partition top-K lists when each partition saw only part of an item's count; recomputing from scratch on every query
- **Reuses:** 5.12, 7.8, 8.10, 10.3

### ✅ 11.20 Live comments \* · Medium
`phase-11-design-problems/20-live-comments.md`
- **Deep dives:** fan-out to millions of viewers (gateways subscribe only to streams their viewers watch), sampling and rate-limiting comments on huge streams, ordering and catch-up, moderation
- **Traps:** viewers polling the database for new comments; sending every comment to every viewer of a million-viewer stream; putting every viewer of a popular stream on one server
- **Reuses:** 5.12, 5.13, 8.3, 10.6

### ✅ 11.21 Google Docs · Medium
`phase-11-design-problems/21-google-docs.md`
- **Deep dives:** concurrent edits (operational transformation vs CRDTs), routing everyone on a document to the same collaboration server, an operation log with snapshots, cursors and presence, offline edits
- **Traps:** last-write-wins on the whole document; locking the document while one person edits; sending the full document on every keystroke
- **Reuses:** 7.10, 8.3, 8.8, 10.6

### ✅ 11.22 Google Maps · Medium
`phase-11-design-problems/22-google-maps.md`
- **Deep dives:** pre-rendered map tiles by zoom level on a CDN, routing on a huge graph (partitioning, contraction hierarchies at a high level), live traffic and ETA updates
- **Traps:** plain Dijkstra over the whole world per request; rendering tiles on demand; ignoring how fresh traffic data is
- **Reuses:** 5.7, 6.8, 6.9, 8.10

### ✅ 11.23 Quora · Low
`phase-11-design-problems/23-quora.md`
- **Deep dives:** the question and answer model, ranking answers by votes, a feed of followed topics, search and related questions
- **Traps:** counting votes on every read; search with SQL LIKE queries
- **Reuses:** 5.15, 5.18, 6.1, 10.4

**Advanced**

### ✅ 11.24 Payment system · High
`phase-11-design-problems/24-payment-system.md`
- **Deep dives:** idempotent payment requests, a double-entry ledger, payment provider integration (async callbacks), the payment state machine, reconciliation
- **Traps:** retrying a charge without an idempotency key; updating balances in place instead of appending ledger entries; trusting provider callbacks with no reconciliation
- **Reuses:** 6.5, 7.6, 7.7, 8.3, 8.9

### ✅ 11.25 Ad click aggregator \* · High
`phase-11-design-problems/25-ad-click-aggregator.md`
- **Deep dives:** ingesting clicks through Kafka, aggregating per ad per minute in a stream processor, deduplicating by click ID, a batch path to reconcile, querying the aggregates
- **Traps:** writing each click to a relational database; counting duplicate clicks; no reconciliation to correct the streaming counts
- **Reuses:** 5.12, 6.10, 7.6, 8.10, 10.3

### ✅ 11.26 Metrics monitoring and alerting · Medium
`phase-11-design-problems/26-metrics-monitoring.md`
- **Deep dives:** collecting metrics (push vs pull), time-series storage (compression, downsampling, retention), queries and alert evaluation, controlling cardinality
- **Traps:** one relational row per data point; unbounded label cardinality; an alerting system that goes down with the system it watches
- **Reuses:** 3.7, 5.9, 6.2, 8.10

### ✅ 11.27 Online auction \* · Medium
`phase-11-design-problems/27-online-auction.md`
- **Deep dives:** accepting concurrent bids with a conditional update on the highest bid, fairness near the deadline, live bid updates to watchers, closing the auction on time
- **Traps:** read-then-write bid checks that lose updates; trusting client clocks for the deadline; watchers polling for new bids
- **Reuses:** 5.17, 6.6, 10.5, 10.6

### ✅ 11.28 Stock exchange \* · Medium
`phase-11-design-problems/28-stock-exchange.md`
- **Deep dives:** the matching engine (an in-memory order book, single-threaded per symbol), sequencing every event for deterministic replay, keeping the database out of the hot path, market data fan-out, risk checks
- **Traps:** a database round trip in the matching path; multiple threads matching one order book; no replayable log for recovery
- **Reuses:** 7.3, 7.4, 8.8, 10.6

### ✅ 11.29 LeetCode · Medium
`phase-11-design-problems/29-leetcode.md`
- **Deep dives:** running untrusted code safely (containers, gVisor or Firecracker, resource limits), a submission queue and workers, contest spikes, the live contest leaderboard
- **Traps:** running submissions on the API servers; no limits on CPU, memory, time or network; judging inside the request
- **Reuses:** 5.11, 9.4, 10.8, 11.18

### ✅ 11.30 Google Calendar · Low
`phase-11-design-problems/30-google-calendar.md`
- **Deep dives:** recurring events (a rule plus exceptions, expanded on read), time zones and daylight saving, sharing and free/busy queries, reminders
- **Traps:** expanding recurring events into rows forever; storing local times without a time zone; finding due reminders by scanning every event
- **Reuses:** 5.17, 6.1, 9.2

### ✅ 11.31 Deployment system · Low
`phase-11-design-problems/31-deployment-system.md`
- **Deep dives:** building and storing artifacts, rolling out across a fleet in waves with health gates, rollback, distributing artifacts to thousands of hosts
- **Traps:** deploying to the whole fleet at once; no automated health gates; a rollback that depends on the system being deployed
- **Reuses:** 3.7, 5.14, 7.4, 9.6

### ✅ 11.32 Data infrastructure · Low
`phase-11-design-problems/32-data-infrastructure.md`
- **Deep dives:** ingesting from databases and event streams, lake and warehouse layers, batch and streaming pipelines, data quality checks and schema changes, orchestration
- **Traps:** schema changes that silently break downstream jobs; real-time and batch numbers that never get reconciled; analytics run against production databases
- **Reuses:** 2.6, 6.10, 8.9, 8.10

**AI systems**

### ✅ 11.33 ChatGPT · High
`phase-11-design-problems/33-chatgpt.md`
- **Deep dives:** streaming tokens to the client, scheduling and batching on a GPU fleet, storing conversations and fitting them into the context window, quotas by tokens, safety filters
- **Traps:** waiting for the full response before sending anything; capacity planned in requests rather than tokens; resending the entire history every turn with no truncation or summary
- **Reuses:** 5.13, 5.20, 6.1, 8.3

### ✅ 11.34 LLM customer support bot · Medium
`phase-11-design-problems/34-llm-support-bot.md`
- **Deep dives:** retrieval over help articles and account data, guardrails, handing off to a human with context, evaluation and feedback
- **Traps:** retrieving documents the user isn't allowed to see; no confidence threshold for escalating; letting the model change accounts without confirmation
- **Reuses:** 5.19, 5.20, 9.2

### ✅ 11.35 AI code assistant · Low
`phase-11-design-problems/35-ai-code-assistant.md`
- **Deep dives:** the latency budget for inline completions (a small model, caching, cancelling stale requests), choosing context (open files, retrieval from the repo), indexing a codebase, keeping code private
- **Traps:** a large model for every keystroke; sending the whole repository as context; no cancellation while the user keeps typing
- **Reuses:** 5.19, 5.20, 8.3

---

## Phase 12: System failures

Low priority to study, but useful whenever an interviewer asks what could go wrong. Check each one against the company's public postmortem before writing.

### ⬜ 12.1 AWS S3, 2017 · Low
`phase-12-system-failures/01-aws-s3-2017.md`
- **What happened:** a mistyped command during debugging removed far more servers than intended, taking down two subsystems S3 depends on; they needed a full restart, and S3 in us-east-1 was down for hours
- **Use it for:** limiting the blast radius of operator tools, safeguards on removing capacity, regional dependencies

### ⬜ 12.2 GitHub, 2018 · Low
`phase-12-system-failures/02-github-2018.md`
- **What happened:** a 43-second network partition triggered automatic database failover to the other coast; writes landed on both sides and took about a day to reconcile
- **Use it for:** risks of automatic failover, cross-region replication lag, split brain

### ⬜ 12.3 Cloudflare, 2019 · Low
`phase-12-system-failures/03-cloudflare-2019.md`
- **What happened:** a firewall rule with a regular expression that backtracked badly was pushed everywhere at once and pinned CPU on servers worldwide
- **Use it for:** staged rollouts for configuration, kill switches, testing for worst-case input

### ⬜ 12.4 Facebook, 2021 · Low
`phase-12-system-failures/04-facebook-2021.md`
- **What happened:** a backbone maintenance command disconnected the data centers, Facebook's DNS servers withdrew their routes, and the tools engineers needed to fix it went down too
- **Use it for:** DNS as a dependency, out-of-band access, recovery tools that depend on the system they recover

### ⬜ 12.5 CrowdStrike, 2024 · Low
`phase-12-system-failures/05-crowdstrike-2024.md`
- **What happened:** a faulty content update to a kernel-level security agent crashed about 8.5 million Windows machines, many of which needed a manual fix
- **Use it for:** staged rollouts for data and config, not just code; validating input to privileged code

### ⬜ 12.6 AWS us-east-1, 2025 · Low
`phase-12-system-failures/06-aws-us-east-1-2025.md`
- **What happened:** a race condition in DynamoDB's DNS automation left its regional endpoint with an empty record; services that depended on DynamoDB failed in a cascade, and recovery took most of a day
- **Use it for:** hidden dependencies, safety checks in automation, why recovery (backlogs, throttled restarts) can take longer than the failure

---

## Phase 13: Revision

Built last, from the pages above.

### ⬜ 13.1 Top questions · High
`phase-13-revision/01-top-questions.md`
- **Contains:** every High question in the repo, grouped by phase, each linked to its full answer

### ⬜ 13.2 Gotchas and traps · High
`phase-13-revision/02-gotchas-and-traps.md`
- **Contains:** every trap in one place, one line each, for the night before an interview

### ⬜ 13.3 Trade-off tables · High
`phase-13-revision/03-tradeoffs.md`
- **Contains:** head-to-heads such as SQL vs NoSQL, cache strategies, queue vs log, REST vs gRPC vs GraphQL, push vs pull fan-out, geohash vs quadtree, OT vs CRDT, ID schemes and consistency levels

### ⬜ 13.4 Numbers · Medium
`phase-13-revision/04-numbers.md`
- **Contains:** every figure from 4.1 and the Numbers to Know sections, on one page

### ⬜ 13.5 Problem–pattern map · Medium
`phase-13-revision/05-problem-pattern-map.md`
- **Contains:** a table of design problems against the pages they reuse, built from the Reuses lines

### ⬜ 13.6 Mock interviews · High
`phase-13-revision/06-mock-interviews.md`
- **Contains:** ten timed prompts, a scoring checklist for each level, and how to review your answer against the design page

---

## Phase 14: Low-level design (optional)

For companies that run a separate LLD or machine-coding round. Stop after Phase 13 if yours doesn't.

### ⬜ 14.1 SOLID and design patterns · High
`phase-14-low-level-design/01-solid-and-design-patterns.md`
- **Covers:** SOLID with examples, the patterns LLD rounds use most (strategy, factory, observer, state, decorator, builder, singleton and its risks), composition over inheritance, how the round is scored
- **Traps:** forcing a pattern where a function would do; singletons everywhere; inheritance where behavior should be swapped in

### ⬜ 14.2 Concurrency · High
`phase-14-low-level-design/02-concurrency.md`
- **Covers:** race conditions, mutexes and read-write locks, atomic operations, deadlocks and lock ordering, producer-consumer with bounded queues, races in async JavaScript
- **Traps:** check-then-act without a lock; one lock around everything; "single-threaded JavaScript can't have races" (async code interleaves)

### ⬜ 14.3 LRU cache · High
`phase-14-low-level-design/03-lru-cache.md`
- **Covers:** a hash map plus a doubly linked list, O(1) get and put, eviction, TTLs, thread safety, the LFU variant
- **Traps:** eviction that scans a list; forgetting to move an entry to the front on a read; mishandling an update to an existing key

### ⬜ 14.4 Rate limiter · Medium
`phase-14-low-level-design/04-rate-limiter.md`
- **Covers:** token bucket and sliding window classes behind one interface, per-key limiters, an injectable clock for tests, thread safety
- **Traps:** keeping every timestamp forever; the wall clock instead of a monotonic one; code that can't be tested without waiting in real time
- **Builds on:** 5.13

### ⬜ 14.5 Parking lot · Medium
`phase-14-low-level-design/05-parking-lot.md`
- **Covers:** lots, levels, spots and vehicle types, tickets and payment, a strategy for assigning spots, a strategy for fees, two cars racing for one spot, adding a new vehicle type
- **Traps:** one class that does everything; vehicle and spot rules hard-coded in if-else chains; assigning one spot to two cars

### ⬜ 14.6 Elevator system · Low
`phase-14-low-level-design/06-elevator-system.md`
- **Covers:** an elevator state machine, scheduling requests (SCAN, LOOK), dispatching across several elevators, requests from inside vs outside the car
- **Traps:** first-come-first-served scheduling; no state machine, so invalid transitions slip through; the dispatcher tightly coupled to one scheduling rule

### ⬜ 14.7 Splitwise · Medium
`phase-14-low-level-design/07-splitwise.md`
- **Covers:** users, groups and expenses, split types (equal, exact, percentage) as strategies, balances, simplifying debts, rounding
- **Traps:** floating-point money (use integer cents); percentages that don't add up to 100; rounding remainders that disappear

### ⬜ 14.8 Movie ticket booking · Medium
`phase-14-low-level-design/08-movie-ticket-booking.md`
- **Covers:** theaters, screens, shows, seats and bookings; seat holds with a timeout; concurrent seat selection; the payment state machine; pricing rules
- **Traps:** holds that never expire; selecting seats without an atomic check; payment and booking states that can disagree
- **Builds on:** 10.5
