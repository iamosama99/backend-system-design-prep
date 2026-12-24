# 9.6 Deployment Strategies

## Quick Reference

| | |
|---|---|
| Rolling | Replace instances a few at a time behind the load balancer; no extra fleet, but old and new versions run side by side and rollback is another rollout |
| Blue-green | Run the new version as a full second environment, switch traffic at once, switch back to roll back; costs double capacity, and because both versions share the database, schema changes must be expand and contract (6.11) |
| Canary | Send a small slice of traffic to the new version, compare its metrics with a baseline automatically, then promote in stages or roll back |
| Feature flags | Ship code dark and turn behaviour on separately, by percentage, user or tenant; deploy becomes routine and release becomes a switch |
| Biggest traps | Blue-green where the new version migrates the shared database in a way the old one can't read; canaries with no automated comparison; flags that are never removed |

## What Is This?

A deployment strategy is how a new version of a service replaces the old one in production: in what order instances change, how much traffic sees the new version at each step, how you decide whether it's healthy, and how you undo it if it isn't.

Two ideas run through the whole topic:

- **Deploy is not release.** Deploying puts new code on servers; releasing exposes new behaviour to users. Separating them (with feature flags and dark launches) lets code ship continuously while features turn on deliberately.
- **Limit the blast radius.** Every change, code or configuration, may be bad. A good strategy exposes it to a small part of traffic first, measures, and widens only when the evidence says it's safe.

## Why Does It Exist?

Most production incidents are caused by changes: a new deploy, a configuration push, a schema migration, a flag flip. Several of the largest public outages (phase 12) came from changes pushed to every server at once with no staged rollout.

The naive approach, stopping all servers, deploying, and starting them again, fails in every way that matters:

- **Downtime** during every deploy, so teams deploy rarely, which makes each deploy bigger and riskier.
- **Full blast radius:** a bug reaches 100% of users at once.
- **Slow detection:** nobody knows whether the error rate rose because of the deploy or something else.
- **Painful rollback:** another full stop-and-start, under pressure.

Modern teams deploy many times a day. That only works if each deploy is low-risk, observable and reversible, which is what these strategies provide.

**Check yourself:** A team deploys once a month because "deploys are risky". Why does that tend to make each deploy riskier?

## How It Works

### Rolling deployment

Instances are replaced in batches. With 20 instances and a batch of 2: take 2 out of the load balancer (5.3), let in-flight requests finish (**connection draining**), replace them with the new version, wait until their **readiness checks** pass and they rejoin the pool, then move to the next 2.

```mermaid
graph LR
  subgraph t1[Step 1]
    a1[v1] --- a2[v1] --- a3[v1] --- a4[v2 ✓]
  end
  subgraph t2[Step 2]
    b1[v1] --- b2[v1] --- b3[v2 ✓] --- b4[v2 ✓]
  end
  subgraph t3[Done]
    c1[v2] --- c2[v2] --- c3[v2] --- c4[v2]
  end
  t1 --> t2 --> t3
```

Kubernetes Deployments do this by default, controlled by `maxSurge` (how many extra instances may be created above the desired count) and `maxUnavailable` (how many may be down at once).

Properties:

- **No extra fleet:** it uses about the same capacity, plus a small surge.
- **Mixed versions:** for the whole rollout, some requests hit v1 and some v2, possibly within one user's session. Both versions must work with the same database, caches, message formats and API contracts. That's the **N/N−1 compatibility** rule: every version must work alongside the one before it.
- **Health checks gate progress:** the **readiness** check decides whether an instance gets traffic, so it should return 200 only when this instance can serve: started, configuration loaded, caches warmed, not overloaded. A readiness check that passes too early lets a broken version join the pool and the rollout continue. Don't make it check shared dependencies such as the database: when the database blips, every instance goes unready at once, the load balancer has no backends, and a partial degradation becomes a full outage. Handle dependency failures with timeouts and circuit breakers (8.6). The **liveness** check is different: it decides whether to restart the process, so it should only detect a hung process, never dependency trouble, which would just restart healthy instances in a loop.
- **Graceful shutdown:** on SIGTERM, an instance must finish in-flight requests and stop taking new ones. In Kubernetes, removal from the Service's endpoints reaches proxies and load balancers asynchronously, so a pod that exits immediately still receives requests for a few seconds and they fail. A short `preStop` delay, then draining, then exiting avoids a burst of 5xx errors on every deploy.
- **Rollback is another rollout,** taking about as long as the deploy itself.
- **Limited signal:** a rolling deploy doesn't compare versions; if nobody watches the metrics, it simply completes, bug included.

### Blue-green deployment

Run two complete environments. **Blue** serves all traffic on v1. Deploy v2 to **green**, test it with internal or synthetic traffic, then switch the load balancer (or router, or DNS) so all traffic goes to green. Keep blue running, untouched, so rolling back is switching back.

```mermaid
graph TB
  U[Users] --> LB[Load balancer / router]
  LB -->|100% after switch| G[Green: v2]
  LB -.->|0%, kept warm for rollback| B[Blue: v1]
  G --> DB[(Shared database)]
  B --> DB
```

Properties:

- **Fast, all-at-once switch and fast rollback,** as long as the old environment is still running.
- **No mixed versions behind the load balancer** at steady state, though in-flight requests and long-lived connections (WebSockets, 8.3) still span the switch and need draining.
- **Double capacity** during the deploy, which is expensive for large fleets (cloud and containers make it temporary).
- **Full blast radius at the switch:** all users move at once, so it's often combined with a canary step (switch 5% first).
- **DNS-based switching is slow and leaky:** clients and resolvers cache records past their TTL (5.2). Switch at a load balancer or router you control.

The big catch is **state**. Both environments almost always share the database, caches and queues. If green runs a migration on deploy that renames a column, drops one, or starts writing data in a new format, blue can no longer read it, so the "instant rollback" is broken, or worse, blue writes data green can't read. Blue-green only gives safe rollback when the schema and data formats are compatible with both versions, which means using expand and contract.

### Schema changes alongside deploys

The rule from 6.11 applies to every strategy here: **never ship a schema change and the code that depends on it in one step.** Because two versions always overlap (during rolling and canary deploys, and when blue-green rolls back), each step must work with both the code before it and after it.

Renaming `users.name` to `users.full_name` safely:

| Step | Schema | Code deployed | Safe to roll back? |
|---|---|---|---|
| 1. Expand | Add `full_name` (nullable) | v1, unchanged | Yes: v1 ignores the new column |
| 2. Dual write | | v2 writes both columns, reads `name` | Yes: v1 still reads `name` (but rows v1 writes leave `full_name` stale, so re-run the backfill before step 4) |
| 3. Backfill | Copy `name` → `full_name` in batches | v2 | Yes |
| 4. Switch reads | | v3 reads `full_name`, writes both | Yes: v2 still works |
| 5. Stop old writes | | v4 writes only `full_name` | Only to v3 (which reads `full_name`) |
| 6. Contract | Drop `name` once no running or rollback-target version uses it | v4 | v1–v3 no longer possible |

Practical rules:

- **Migrations run as their own step,** before the code that needs them, not as a side effect of the new version starting up (which, with 20 instances, would also race).
- **Additive changes first, destructive changes last,** after the rollback window for every version that used the old shape has passed.
- **The same applies to message and cache formats:** new consumers must accept old messages, and old consumers must tolerate new optional fields (2.6), because queues and caches hold data from both versions.

### Canary deployment

A **canary** release sends a small share of real traffic to the new version, compares it with the current version, and only then continues. The name comes from canaries in coal mines: a small exposure that warns before everyone is affected.

```mermaid
graph LR
  D[Deploy v2 canary] --> S1[1% traffic<br/>bake 10 min]
  S1 --> A1{Analysis vs<br/>baseline}
  A1 -->|pass| S2[10%<br/>bake 20 min]
  S2 --> A2{Analysis}
  A2 -->|pass| S3[50%]
  S3 --> A3{Analysis}
  A3 -->|pass| F[100%: promote]
  A1 -->|fail| R[Automatic rollback]
  A2 -->|fail| R
  A3 -->|fail| R
```

Making canaries work:

- **Compare against a baseline, not against history.** Compare the canary with instances running the old version **at the same time, under the same traffic**. Comparing with "last week" or with the whole fleet mixes in time-of-day effects and noise. Netflix's Kayenta approach goes further: deploy a fresh **baseline** cluster of the old version, the same size as the canary, so both have equally cold caches and new processes, and differences are the code's.
- **Automate the decision.** Define the metrics (error rate, latency percentiles, saturation, crash rate, plus business signals such as checkout conversion or login success), compare canary and baseline statistically, and promote or roll back without waiting for a human to look at a dashboard. Tools: Argo Rollouts, Flagger, Spinnaker with Kayenta, and cloud deploy services.
- **Enough traffic to see a difference.** At 1% of a low-traffic service, a doubled error rate may be three errors versus two. Either run longer, use a larger slice, or canary on the metrics that have volume.
- **Bake time:** some bugs only show after minutes or hours (memory leaks, caches expiring, scheduled jobs, connection pools slowly exhausted). Each stage waits long enough to see them.
- **Choose what the canary slice is:** a fraction of requests, of instances, of users (sticky by user ID, so a user doesn't flip between versions), of tenants (internal ones first), or of a whole zone, region or cell (9.7). Larger systems roll out in **waves**: one cell, then one region, then the rest, with bake time between.
- **Configuration is code:** config changes, flag defaults, firewall rules and data files pushed to every server need the same staged rollout. Pushing a config change globally in seconds bypasses all of this.

```typescript
type Stats = { requests: number; errors: number; p99Ms: number };

// A deliberately simple gate. Real tools use statistical tests across many metrics.
function canaryVerdict(canary: Stats, baseline: Stats): "promote" | "rollback" | "wait" {
  if (canary.requests < 5_000) return "wait"; // not enough data to judge yet
  const errRate = (s: Stats) => s.errors / s.requests;
  if (errRate(canary) > Math.max(errRate(baseline) * 1.5, errRate(baseline) + 0.001)) return "rollback";
  if (canary.p99Ms > baseline.p99Ms * 1.2) return "rollback";
  return "promote";
}
```

### Feature flags

A **feature flag** is a runtime switch around a code path, evaluated per request:

```typescript
if (flags.isEnabled("new-checkout-flow", { userId: user.id, tenantId: user.tenantId, country })) {
  return newCheckout(cart);
}
return legacyCheckout(cart);
```

Kinds of flags, with different lifetimes:

| Kind | Purpose | Lifetime |
|---|---|---|
| Release | Ship unfinished or risky features dark; roll out gradually | Days to weeks, then removed |
| Experiment | A/B tests, measured against a metric | Until the experiment concludes |
| Operational (kill switch) | Turn off an expensive or failing feature during an incident (8.7) | Long-lived, deliberately |
| Permission / entitlement | Enable features per plan or customer | Long-lived; arguably product configuration |

How they're evaluated:

- **Percentage rollouts must be sticky:** hash the flag name plus user ID to a bucket, so the same user consistently sees the same version as the percentage rises.
- **Evaluate locally.** SDKs download the rules and evaluate in-process in microseconds, receiving updates by streaming or polling. A network call per evaluation adds latency and makes the flag service a critical dependency.
- **Safe defaults:** if the flag service is unreachable at startup, each flag falls back to a hard-coded default, usually "off" for new features.
- **Changes are audited and gradual,** like deploys: who changed which flag, when, and to what. A flag flipped to 100% globally is an unstaged deploy.

```typescript
import { createHash } from "node:crypto";

function bucket(flag: string, userId: string): number {
  const h = createHash("sha256").update(`${flag}:${userId}`).digest();
  return h.readUInt32BE(0) % 10_000; // 0–9999, stable per flag and user
}

function isEnabled(rule: { percent: number; allowTenants: string[] }, flag: string, ctx: { userId: string; tenantId: string }) {
  if (rule.allowTenants.includes(ctx.tenantId)) return true; // e.g. internal tenants first
  return bucket(flag, ctx.userId) < rule.percent * 100;      // percent 5 → buckets 0–499
}
```

Flags cost something too. Every flag doubles the code paths through that point; ten interacting flags make combinations nobody has tested. Old flags hide dead code and make behaviour hard to reason about, and a forgotten flag can be flipped by accident years later. (Knight Capital's 2012 loss of about $440 million in 45 minutes involved old code reactivated by a repurposed flag on a server that hadn't received the new deploy.) Treat flags as temporary by default: each release flag gets an owner and an expiry date, the codebase is scanned for stale flags, and removing the flag is part of finishing the feature.

### Dark launches and shadow traffic

Two ways to test new code under real production load before any user depends on it:

- **Dark launch:** deploy and run the new code path for real users without showing its results. For example, the client calls the new recommendations service on every page load and discards the result, so the service, its database and its caches face real traffic and real scale. Load builds up gradually under a flag before the feature becomes visible.
- **Shadow traffic (mirroring):** copy production requests to the new version in parallel with the real one. The user gets the old version's response; the new version's response is compared and discarded. Proxies and meshes support this directly (Envoy request mirroring, Istio's `mirror`).

```mermaid
graph LR
  U[User request] --> P[Proxy]
  P -->|served| V1[v1: current]
  P -.->|copy, fire-and-forget| V2[v2: shadow]
  V1 --> R[Response to user]
  V2 --> C[Compare responses,<br/>latency, errors, then discard]
  V1 -.-> C
```

Shadowing is excellent for rewrites and migrations (a new search engine, a rewritten pricing service, a database move with shadow reads, 6.11), because differences in output are measured on real inputs. Its hazards:

- **Side effects:** a shadowed request that writes to the database, charges a card, sends an email or publishes an event does it twice. Shadow only reads, or point the shadow at isolated or stubbed dependencies, or mark shadow requests so downstream services skip side effects.
- **Load:** shadowing 100% doubles the load on the new service and on anything it calls. Shadow a fraction, and make sure shared dependencies have room.
- **Noise in comparisons:** timestamps, random IDs and ordering differ legitimately; compare normalized responses.

### Rollback vs roll forward

When a deploy goes wrong:

- **Roll back** to the last known-good version. It's the default first move for mitigation: the old version is tested, ready and usually fast to restore. Keep it cheap: immutable, versioned artifacts (container images), the previous version still available, and a one-command or automatic rollback.
- **Roll forward** by deploying a fix. Appropriate when rolling back is unsafe or impossible (the new version already wrote data the old one can't read, or ran an irreversible migration), when the fix is small, understood and quick through the pipeline, or when the old version has its own serious problem (a security fix).

Rolling back is only easy if the change was designed to be reversible, which is the real lesson: backward-compatible schemas (expand and contract), tolerant readers for data formats, behaviour behind flags (so "rollback" can mean turning a flag off in seconds), and no destructive step until the rollback window has passed. Teams that "always roll forward" usually do so because their changes aren't reversible, and they pay with slower recovery.

**Check yourself:** A canary at 5% shows error rates identical to the baseline, but memory use on canary instances is climbing steadily. What should the automated analysis do, and why does bake time matter here?

## Trade-offs

| | Rolling | Blue-green | Canary |
|---|---|---|---|
| Extra capacity | Small surge | Double, during the deploy | Small (canary and baseline instances) |
| Blast radius before detection | Grows batch by batch | All users at the switch | A chosen slice (1–10%) |
| Rollback speed | Slow (another rollout) | Instant (switch back), if the old environment is kept and the data is compatible | Fast (shift traffic back) |
| Mixed versions | Yes, throughout | Briefly, at the switch | Yes, deliberately |
| Detection | Only if someone watches | Only after the switch | Built in: automated comparison |
| Complexity | Lowest; default in Kubernetes | Two environments, a router | Traffic splitting, metrics analysis, promotion logic |

Further trade-offs:

- **Speed vs safety:** each canary stage with bake time adds minutes to hours to a rollout. Fast rollouts reduce the time a fix takes to reach everyone; slow ones catch more problems. Emergency paths that skip stages should exist but be rare and logged.
- **Flags vs deploys for control:** flags give instant on/off and per-user targeting without redeploying, but add code paths, testing combinations and a runtime dependency. Use them for risky behaviour changes and kill switches, not for every change.
- **Shadow traffic vs cost and risk:** shadowing gives real-input comparisons that no test suite matches, but doubles load and risks duplicated side effects.
- **Rollback vs roll forward:** rollback is the safer default for mitigation; roll forward avoids churn when the fix is trivial or rollback is unsafe. Design changes so that rollback is always available.

## Numbers to Know

- Typical canary stages: 1% → 5–10% → 25–50% → 100%, with bake times of 10 minutes to a few hours per stage, longer for slow-burning issues.
- Regional or cell waves for large systems: one cell, then one region, then the rest, often spread over hours or days for infrastructure and configuration.
- Kubernetes rolling update defaults: `maxSurge` 25% and `maxUnavailable` 25%.
- Local flag evaluation: microseconds. Remote evaluation per request: a network round trip, which is why SDKs cache rules locally.
- Rollback targets: minutes. A rollback that takes as long as the original rollout (a rolling deploy across a large fleet) can exceed an hour.
- Knight Capital, 2012: about $440 million lost in 45 minutes after old code was reactivated by a repurposed flag on one server that missed the deploy.

## Gotchas

- **Blue-green where the new version migrates the shared database in a way the old one can't read.** Both environments use the same database, so a renamed or dropped column, or data written in a new format, breaks the "instant rollback" to blue. Run migrations as separate expand steps before the code, keep both versions compatible, and contract only after the rollback window.
- **Canaries with no automated comparison.** Sending 5% of traffic to a new version helps only if something compares it with a baseline and acts. Without that, the canary just slows down a deploy that completes regardless. Define metrics and thresholds, compare against a concurrent baseline, and promote or roll back automatically.
- **Flags that are never removed.** Stale flags pile up into untested combinations and dead code, and an old flag can be flipped by mistake. Give each release flag an owner and expiry date, track stale flags, and remove the flag as part of finishing the feature.
- **Readiness checks that pass before the instance can really serve,** so broken instances join the pool, or that check the shared database, so one database blip pulls every instance out at once.
- **No graceful shutdown,** so every deploy drops the requests still in flight on the instances being replaced.
- **Migrations run automatically by every instance at startup,** racing each other and coupling schema to code.
- **Shadow traffic with side effects** (writes, payments, emails sent twice).
- **Configuration and flag changes pushed globally at once,** skipping the staging applied to code.
- **Switching blue-green through DNS,** where cached records keep traffic on the old environment.

**Check yourself:** Your team wants to adopt blue-green deploys for a service that runs database migrations on startup. What has to change first?

## Interview Questions

**Q (High): Compare rolling, blue-green and canary deployments. Which would you choose?**

Answer: Rolling replaces instances in batches with no extra fleet; versions coexist and rollback is another rollout. Blue-green runs a full second environment and switches all traffic at once, giving instant rollback at double the capacity cost, but every user moves together and both versions share the database. Canary sends a small slice of traffic to the new version, compares it with a baseline, and promotes in stages, which limits blast radius and detects problems with real traffic. For most user-facing services I'd use canary with automated analysis, built on rolling mechanics, with feature flags for risky behaviour changes; blue-green fits where a clean switch matters and capacity is affordable.

The trap: picking blue-green for its instant rollback without considering the shared database.

**Q (High): How do you deploy a change that needs a database schema change without downtime and keep rollback possible?**

Answer: Expand and contract. First add the new shape (new column, new table) in a migration that the current code ignores. Then deploy code that writes both shapes and still reads the old, backfill existing rows in throttled batches, deploy code that reads the new shape, then stop writing the old one. Only after every version that used the old shape is past its rollback window, drop it. Run migrations as their own pipeline step, not on instance startup. At every step, the running version and the one before it both work, so rolling, canary and blue-green rollbacks stay safe.

The trap: "use blue-green, and green runs the migration when it starts; if anything breaks we switch back to blue". The new version has migrated the shared database in a way the old one can't read, so the rollback environment is already broken.

**Q (High): What makes a canary deployment actually catch problems?**

Answer: Automated comparison against a concurrent baseline. Choose metrics that reflect user impact (error rate, latency percentiles, crash and restart rate, and business signals like checkout success), compare the canary with instances running the old version at the same time, ideally a fresh baseline of the same size, and decide promote or roll back with statistical tests and thresholds, without waiting for a human. Make each stage large and long enough to have signal, with bake time for slow problems like memory leaks, and roll out in waves across zones, regions or cells.

The trap: "send 5% of traffic to it and watch the dashboards". A canary with no automated comparison depends on someone noticing a small difference in time, and the rollout proceeds anyway.

**Q (Medium): What are feature flags for, and what are their costs?**

Answer: They separate deploy from release: code ships dark and behaviour is enabled per user, tenant or percentage, rolled out gradually and turned off in seconds without a redeploy. They also serve as kill switches during incidents, for A/B experiments and for entitlements. Costs: more code paths and flag combinations to test, a runtime dependency (mitigated by local evaluation with safe defaults), and flag debt, where old flags hide dead code and can be flipped by accident. Each release flag needs an owner and an expiry, and removal is part of finishing the feature.

The trap: "flags are free, wrap everything and clean up later". Later never comes: flags that are never removed pile up into untested combinations and dead code.

**Q (Medium): What's the difference between a dark launch and shadow traffic, and what can go wrong with shadowing?**

Answer: A dark launch runs the new code path for real users without showing its output, usually ramped by a flag, so the new system meets real load. Shadow traffic copies production requests to a new version in parallel, discards its responses, and compares them with the current version's, which is ideal for rewrites and migrations. Shadowing goes wrong through side effects (duplicate writes, charges, emails, events), so shadow only reads or isolate the shadow's dependencies; through extra load on shared dependencies; and through noisy comparisons unless responses are normalized.

The trap: mirroring write traffic to a shadow that talks to production databases or payment providers.

**Q (Medium): A deploy is causing errors. Do you roll back or roll forward?**

Answer: Roll back by default: it restores a known-good version quickly, and mitigation comes before diagnosis. Roll forward when rollback is unsafe (the new version wrote data or ran a migration the old version can't handle), when the fix is small, understood and fast through the pipeline, or when the old version has its own critical problem. If a flag guards the change, turning it off is faster than either. The deeper point is to keep rollback available by design: compatible schemas and formats, immutable versioned artifacts, and destructive changes only after the rollback window.

The trap: "we always roll forward", which usually means changes weren't made reversible and recovery is slower than it should be.

**Q (Low): How would you roll out a configuration change to a global fleet safely?**

Answer: The same way as code. Validate the config in CI (schema checks, and loading it in a test instance), version it, and push it in stages: a canary set of instances, then one cell or zone, then a region, then the rest, with automated health checks and bake time between waves and automatic rollback on failure. Instances should keep running the last good config if a new one fails to parse. Several large public outages came from configuration or data files pushed everywhere at once, bypassing the staging code deploys had.

The trap: treating configuration as safer than code and pushing it globally in seconds.

## Self-Assessment

- [ ] Describe rolling, blue-green and canary deploys and compare them on capacity, blast radius and rollback speed.
- [ ] Plan an expand-and-contract migration so that every step can be rolled back.
- [ ] Design automated canary analysis with a baseline, metrics, stages and bake time.
- [ ] Implement sticky percentage rollouts with feature flags, and manage flag debt.
- [ ] Explain dark launches and shadow traffic and how to avoid duplicated side effects.
- [ ] Decide between rollback and roll forward in a given incident.

## Links

- **Builds on:** [5.3 Load balancer](../phase-05-building-blocks/03-load-balancer.md), [6.11 Zero-downtime migrations](../phase-06-databases/11-zero-downtime-migrations.md)
- **Used in:** [11.31 Deployment system](../phase-11-design-problems/31-deployment-system.md)
- **Next:** [9.7 Multi-region architecture](07-multi-region-architecture.md)
