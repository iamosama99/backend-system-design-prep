# 11.31 Deployment System

## Quick Reference

| | |
|---|---|
| Core problem | Ship thousands of changes a day to 100,000 hosts across regions, so that a bad change is caught on a few hosts and undone in minutes, before most users notice |
| Artifacts | **Build once:** a hermetic build produces an immutable, **content-addressed** artifact (digest), signed and stored in a registry on a blob store. The same digest is promoted through every environment, never rebuilt |
| Rollout | **Waves** of growing blast radius: canary hosts in one zone → the rest of the zone → the region → other regions one at a time, with bake times and a cap on capacity taken out at once |
| Health gates | **Automated** comparison of new-version hosts against a baseline of old-version hosts at the same time (errors, latency, saturation, crashes, SLO burn), deciding pass, fail (roll back) or hold, without waiting for a human |
| Rollback | Re-deploy the last known-good digest, which is **still on every host**, so rollback is a local switch. The rollback path must not depend on the thing that broke: local caches, a break-glass mode, and a separate, slower pipeline for deploying the deployer and the agents |
| Distribution | Host agents **pull** desired state from regional control planes and fetch artifacts through regional caches and **peer-to-peer** distribution, pre-staged before a wave starts |
| Biggest traps | Deploying to the whole fleet at once; no automated health gates; a rollback that depends on the system being deployed |

## What's Being Tested

Most outages are caused by changes. A deployment system is the machinery that decides how much damage a bad change can do. The interviewer wants to see:

- **Blast radius thinking:** waves, bake times and isolation between zones and regions, so a bad change reaches a small fraction of the fleet before it's caught.
- **Automated verification:** what "healthy" means, measured against a baseline, tied to SLOs (3.7), with an automatic decision.
- **Rollback as a first-class path:** fast, rehearsed, and independent of the components that might be broken.
- **Strategies from 9.6** (rolling, blue-green, canary, feature flags, expand-and-contract migrations) applied at fleet scale.
- **Distribution at scale:** moving gigabytes to tens of thousands of hosts without melting the network or the registry (5.14).
- **Control-plane design:** desired state, reconciliation, leader election and fencing for the orchestrator (7.4).

## Try It First

Attempt this in 45 minutes before reading on: design the deployment platform for a company with 2,000 services running on 100,000 hosts in 5 regions with 3 zones each. Engineers deploy about 5,000 times a day. Artifacts are 200 MB to 1 GB. Design how a change is built, rolled out, verified and rolled back, and how artifacts reach the hosts.

## Requirements

### Functional

- Build artifacts from commits and store them immutably with provenance (commit, build, signer).
- Define a release (service, artifact, configuration) and a rollout plan (waves, bake times, gates).
- Roll out progressively across hosts, zones and regions; pause, resume, abort.
- Evaluate health automatically at each wave; roll back automatically on failure.
- Manual and automatic rollback to the last known-good release within minutes.
- Configuration changes go through the same pipeline.
- Deploy freezes, approvals for sensitive services, and a full audit trail.

### Non-functional

- 2,000 services, 100,000 hosts, 5 regions × 3 zones; about 5,000 deployments/day.
- A bad change should reach at most about 1% of a service's capacity before it's detected, in most cases.
- Rollback completes across all affected hosts in under 10 minutes.
- The deployment system's own failure must not prevent rolling back, and must not take down running services.
- Artifact distribution must not saturate inter-region links or the registry.

### Out of scope

- CI test execution in depth (the deploy system consumes test results).
- Infrastructure provisioning (creating hosts and networks).
- Container scheduling internals (the hosts may run Kubernetes; the same ideas apply above it).

## Estimation

**Deploys.**

- 5,000/day, mostly during working hours across time zones: about 10 rollouts starting per minute at peak. Each takes about 5 hours with bake times, so 5,000 × 5 h ÷ 24 h ≈ **1,000 rollouts in progress** at once on average, more during the working day. The orchestrator is a scheduler of about a thousand long-lived state machines, which is why their timers and state must be durable, not held in memory.

**Hosts and agents.**

- 100,000 hosts, each running an agent. If agents polled every 30 seconds: about 3,300 requests/s to the control plane, spread across regional control planes, or fewer with long-lived watch streams.

**Artifact transfer.**

- The average service runs on 50 hosts with a 500 MB artifact: 25 GB per deploy, about **125 TB/day** of transfer across all deploys.
- The largest services run on 5,000 hosts: one deploy is **2.5 TB**. From a single registry endpoint at 10 Gbit/s (1.25 GB/s), that's over 30 minutes just to serve the bytes, and it starves every other deploy meanwhile.
- With layer deduplication (often only the top layer, a few tens of MB, changes), regional caches and peer-to-peer distribution, the origin serves each new layer about once per region.

**Rollout duration.** Canary bake 30 minutes, first zone 30 minutes, rest of the first region 1 hour, then the remaining four regions one at a time with 30–60-minute bakes: **4–6 hours** for a careful global rollout. Emergency fixes use a faster plan with shorter bakes, still in waves.

**Canary size for small services.** The average service has 50 hosts, about 3 per zone, so "1% of one zone" is a fraction of a host. The canary is therefore the larger of 1% of the zone and a **floor**: at least 1 host, and enough traffic during the bake for the gates to mean something. To tell a 0.1% error rate from 0.2% with reasonable confidence, the canary needs about **10,000 requests** (10 expected errors vs 20). A host serving 20 requests/s gets there in under 10 minutes; a low-traffic service needs a longer bake instead of more hosts. For a 50-host service, one canary host is 2% of capacity: small services accept a larger first step, which the "in most cases" in the requirement allows for.

**Rollback budget.** Under 10 minutes for 5,000 hosts means rollback can't wait for downloads or for a wave-by-wave schedule: the previous version must already be on each host, and rollback must proceed in large, fast batches.

## Storage Schema

**Artifact registry** (metadata in a database, bytes in a blob store, 5.14):

| Table | Columns |
|---|---|
| `artifacts` | `digest` (sha256, the identity), `service`, `commit_sha`, `build_id`, `builder`, `created_at`, `size`, `layers`, `signature`, `sbom_ref`, `status` (built, verified, quarantined) |
| `layers` | `layer_digest`, `size`, `blob_key`, `ref_count` |

**Releases and rollouts** (a strongly consistent store: Postgres, Spanner or etcd behind the control plane):

| Table | Columns |
|---|---|
| `releases` | `release_id`, `service`, `artifact_digest`, `config_version`, `created_by`, `plan_id`, `state`, `created_at` |
| `rollout_plans` | `plan_id`, `waves` (targets, max unavailable, bake time, gates), `emergency` flag |
| `waves` | `(release_id, wave_no)`, `targets`, `state` (pending, staging, deploying, baking, passed, failed, rolled_back), `started_at`, `finished_at` |
| `gate_results` | `(release_id, wave_no, check)`, `baseline_value`, `canary_value`, `verdict`, `evaluated_at` |
| `known_good` | `(service, environment)` → `release_id` of the last release that passed all waves |
| `locks_and_freezes` | per service rollout lock; global and per-service freeze windows |
| `audit_log` | every action with actor, time and reason |

**Desired state** (what agents watch, per region): `desired(service, host_group) → { release_id, artifact_digest, config_version, generation }`.

**Reported state:** `host_status(host_id, service) → { running_digest, previous_digests, health, generation_applied, reported_at }`.

## High-Level Design

```mermaid
graph LR
  DEV[Merge to main] --> CI[CI: hermetic build + tests]
  CI --> REG[Artifact registry<br/>content-addressed, signed]
  REG --> BLOB[(Blob store)]
  ENG[Engineer or automation] --> API[Deploy API]
  API --> ORCH[Global orchestrator<br/>leader-elected]
  ORCH --> STORE[(Releases, waves,<br/>known-good)]
  ORCH --> RCP1[Regional control plane A]
  ORCH --> RCP2[Regional control plane B]
  RCP1 --> AG1[Host agents<br/>pull desired state]
  AG1 --> CACHE[Regional cache + P2P]
  CACHE --> REG
  AG1 -->|status, health| RCP1
  MET[(Metrics / SLOs)] --> GATE[Health gate evaluator]
  GATE --> ORCH
  BG[Break-glass rollback tool<br/>minimal dependencies] -.-> RCP1
  BG -.-> AG1
```

- **CI** builds each commit once into a signed, content-addressed artifact in the registry.
- **The global orchestrator** turns a release into waves and drives them in order, one wave at a time per service. It writes desired state to **regional control planes**, which serve it to agents in their region.
- **Host agents** reconcile: they fetch the desired artifact through the regional cache and peers, stage it, switch to it, check local health and report back.
- **The gate evaluator** compares new-version hosts with old-version hosts in the same wave and tells the orchestrator to proceed, hold or roll back.
- **Break-glass tools** can set desired state and trigger rollbacks directly in a region, without the global orchestrator.

## API Design

```
POST /v1/releases
  { "service": "checkout", "artifact": "sha256:9f2c...", "config_version": "cfg-412",
    "plan": "standard-global", "reason": "PROJ-881 fix tax rounding" }
  201: { "release_id": "rel_77", "state": "pending", "waves": [ { "no": 0, "targets": "us-east-1a:1%" }, ... ] }

POST /v1/releases/{id}/pause | /resume | /abort
POST /v1/services/{svc}/rollback   { "to": "known_good" | "rel_70", "scope": "all" | "region:eu-west-1" }
GET  /v1/releases/{id}             -> waves, host counts per state, gate results with graphs

// Agent <-> regional control plane (long-lived watch)
WATCH /v1/desired?host=h-1234       -> stream of { service, artifact_digest, config_version, generation }
POST  /v1/status { host, service, running_digest, generation_applied, health: "healthy" | "unhealthy", details }
```

- Releases reference artifacts **by digest**, never by a mutable tag like `latest`, so what was tested is exactly what runs.
- Every action takes a reason, which goes into the audit log.
- Rollback targets "known good" by default: the last release that completed all waves.

## Detailed Design

### Building and storing artifacts

**Build once, deploy everywhere.** A merge to the main branch triggers one **hermetic** build: pinned dependencies, a clean environment, no network access to arbitrary sources, so the same commit always produces the same output. The result is an artifact (a container image or a tarball) identified by the **SHA-256 digest of its contents**.

- The same digest goes to staging, canary and production. Rebuilding for production would deploy something that was never tested.
- Digests are **immutable**: the registry refuses to overwrite one. Tags (`checkout:prod`) are just pointers and are never what the deploy system uses.
- **Provenance:** the registry records the commit, build ID and builder; the artifact is **signed** by the build system, and hosts verify the signature and digest before running anything. A compromised registry or a man-in-the-middle can't inject code.
- **Layers:** container images are stacks of layers, also content-addressed. A typical change modifies only the top application layer, so hosts already holding the base layers download only tens of MB.
- **Storage:** bytes in a blob store (5.14), metadata in a database. Retention keeps every artifact that's deployed or known-good, plus recent builds; old ones are garbage-collected by reference count.

### Rolling out in waves

Deploying to everything at once means a bad change hits **100% of capacity at once**. A crash on startup takes the whole service down; a subtle bug corrupts data everywhere before anyone notices; and rolling back takes as long as the deploy did. Every large outage caused by a "simple" config push or binary release shares this shape.

**Waves** grow the blast radius only as confidence grows:

| Wave | Targets | Bake | Purpose |
|---|---|---|---|
| 0: canary | 1% of hosts in one zone of one (lower-traffic) region, with a floor of 1 host and about 10,000 requests during the bake | 30 min | Catch crashes and obvious regressions on real traffic |
| 1 | The rest of that zone | 30 min | More traffic, still one zone |
| 2 | The rest of that region | 60 min | Region-level behaviour |
| 3 | One zone of a second region | 30 min | A different traffic mix, still one region |
| 4… | The rest of that region, then each remaining region in turn | 30–60 min each | One region at a time |

Rules applied in every wave:

- **Zones and regions are isolation boundaries.** A wave never spans more than one region, and the next region starts only after the previous one has passed its gates, so a bad change can't take out multiple regions simultaneously. Regional redundancy keeps serving traffic.
- **Max unavailable:** within a wave, hosts are switched in batches so no more than, say, 10% of a service's capacity in a zone is out of rotation at once. Each host drains (stops receiving new requests and finishes in-flight ones) before switching.
- **Bake time** after each wave lets problems that take time to appear (memory leaks, cache expiry, daily jobs, slow data corruption) show up before the next wave.
- **One rollout per service at a time.** A per-service lock prevents two releases interleaving; a newer release can supersede an older one explicitly.
- **Freezes:** during high-risk periods (holiday sales), only emergency plans are allowed.

```typescript
// Orchestrator: drive one release through its waves. Runs only on the elected leader (see below).
// Every step is resumable: wave state and timer deadlines are stored, so after a failover the new leader
// calls driveRelease again and skips waves already passed (transitionWave is a conditional update).
export async function driveRelease(rel: Release, plan: RolloutPlan): Promise<void> {
  for (const wave of plan.waves) {
    if (await isPausedOrAborted(rel.id)) return;
    await transitionWave(rel.id, wave.no, "pending", "staging");
    await prestage(rel, wave.targets);                               // artifacts downloaded before any switch

    await transitionWave(rel.id, wave.no, "staging", "deploying");
    for (const batch of batches(wave.targets, wave.maxUnavailablePct)) {
      await setDesired(batch, rel);                                  // regional control planes; agents reconcile
      await waitForHosts(batch, { converged: true, healthy: true, timeout: "10m" });
      const early = await gates.quickCheck(rel, batch);              // crash loops, readiness failures
      if (early === "fail") return rollback(rel, "early health failure in " + wave.no);
    }

    await transitionWave(rel.id, wave.no, "deploying", "baking");
    await durableTimer.waitUntil(rel.id, wave.no, "bake_done", { after: wave.bakeTime });  // persisted deadline: a new leader resumes the wait
    const verdict = await gates.evaluate(rel, wave);                                 // canary vs baseline
    await recordGateResults(rel.id, wave.no, verdict);
    if (verdict.outcome === "fail") return rollback(rel, verdict.reason);
    if (verdict.outcome === "inconclusive") { await pause(rel.id); await page(rel.owner, verdict); return; }
    await transitionWave(rel.id, wave.no, "baking", "passed");
  }
  await markKnownGood(rel);
}
```

### Automated health gates

Without automated gates, someone watches dashboards after each deploy. They get bored, deploy at the end of the day, miss slow regressions, compare against the wrong time window, and decide late. Meanwhile, waves proceed on a timer and the blast radius grows. With 5,000 deploys a day, human judgement can't be the safety mechanism.

**What to measure.**

- **Service-level signals** (5.9): request error rate, latency percentiles, throughput, saturation (CPU, memory, queue depth), crash and restart counts, readiness failures.
- **SLO burn rate** (3.7): is this wave consuming error budget faster than allowed?
- **Dependency signals:** errors in the service's callers and callees, because a change can break a client without its own metrics moving.
- **Business metrics** where relevant: checkout completion, sign-ups.
- **Logs:** a spike in new error signatures.

**Compare against a baseline, not a fixed threshold.** A 1% error rate might be normal at 3 a.m. and terrible at noon. The gate compares hosts running the new version with hosts running the old version **in the same zone at the same time**, serving the same mix of traffic. That cancels out time of day, traffic spikes and incidents elsewhere. For the canary, keep a matching baseline group on the old version, ideally freshly restarted too, so "new process" effects (cold caches) don't bias the comparison.

```typescript
export async function evaluate(rel: Release, wave: Wave): Promise<GateVerdict> {
  // Called after the persisted bake deadline has passed; it only reads metrics, so re-running it after a failover is safe.
  const canary = hostsRunning(rel.artifactDigest, wave.targets);
  const baseline = hostsRunning(previousDigest(rel.service), sameZones(wave.targets));
  if (baseline.length === 0) return { outcome: "inconclusive", reason: "no baseline hosts" };

  const checks = [
    compare("error_rate", canary, baseline, { maxRelativeIncrease: 0.2, minAbsolute: 0.001 }),
    compare("latency_p99_ms", canary, baseline, { maxRelativeIncrease: 0.15 }),
    compare("cpu_utilisation", canary, baseline, { maxRelativeIncrease: 0.25 }),
    compare("restarts", canary, baseline, { maxAbsolute: 0 }),
    minTraffic(canary, { requests: 10_000 }),                         // too little traffic -> insufficient_data, not pass
    sloBurnRate(rel.service, wave.targets, { window: "30m", maxBurn: 2 }),
  ];
  const results = await Promise.all(checks);
  if (results.some(r => r.verdict === "fail")) return { outcome: "fail", reason: summarise(results), results };
  if (results.some(r => r.verdict === "insufficient_data")) return { outcome: "inconclusive", results };
  return { outcome: "pass", results };
}
```

- **Statistical care:** small canaries are noisy. Use enough traffic (or a longer bake) to make comparisons meaningful, and statistical tests (comparing distributions, not single averages) to avoid both false alarms and missed regressions.
- **Three outcomes:** pass (continue), fail (roll back automatically), inconclusive (pause and page the owner). Proceeding when the data is insufficient defeats the purpose.
- **Owners configure gates** per service (which metrics matter, thresholds), with sensible defaults so every service gets gates without effort.
- **Gate results are stored** with the release, so it's clear why a release was promoted or rolled back.

### Rollback

**Rollback is a deployment to the last known-good release,** but it has different requirements: it happens during an incident, so it must be fast, reliable and possible when other things are broken.

**Fast:**

- Agents keep the **previous N versions** on disk. Rolling back is switching a symlink or a container image reference and restarting: seconds per host, no download.
- Rollback uses an **emergency plan**: large batches, short or no bakes, health checks only for liveness. Speed matters more than caution when the current version is known bad.
- Automatic rollback is triggered by gates; manual rollback is one command or button.

**Independent of what broke.** A rollback that depends on the system being deployed fails exactly when it's needed. Common versions of that mistake:

- **The deploy system deploying itself:** a bad release of the orchestrator or agent can't roll itself back if it's the thing that's broken.
- **Rollback needs the registry**, which is down or overloaded, so hosts can't fetch the old version.
- **The new version breaks connectivity** (a bad network config, a bad agent), so hosts can't receive the rollback instruction.
- **The service's own config service or feature-flag service** is the thing that broke, and rolling back requires it.
- **A database migration the old version can't read** (9.6), so rolling back the code breaks it differently.

Designs that avoid it:

- **Previous versions cached on hosts,** so no fetch is needed.
- **Regional control planes** that work without the global orchestrator, and a **break-glass tool** with minimal dependencies (direct access to regional desired state, static credentials stored securely for emergencies) to set a service back to known-good.
- **The deployer and the agents are deployed by a separate, simpler, slower path:** for example, the agent is updated through the OS package system in very slow waves, and the orchestrator is deployed by a previous stable version of itself or a separate minimal pipeline. A bad agent release is caught on a handful of hosts.
- **Agents fail safe:** if an agent loses contact with its control plane, it keeps running whatever it's running. It never stops services because the control plane is unreachable.
- **Expand-and-contract migrations** (6.11): every schema change is compatible with both the old and new code, so rolling back code never requires rolling back data.
- **Feature flags** for risky behaviour, so it can be turned off without a deploy at all.
- **Rehearsal:** rollbacks are exercised regularly (some teams roll back a fraction of releases deliberately), so the path is known to work.

### Distributing artifacts to thousands of hosts

**The problem.** A 1 GB artifact to 5,000 hosts is 5 TB. Served from one registry, it saturates the registry's bandwidth and the inter-region links, takes most of an hour, and slows every other deploy.

**The solution, in layers:**

- **Layer deduplication:** hosts already have the base image layers; only changed layers are fetched. A typical code change is a 20–100 MB layer.
- **Regional caches:** each region (or zone) has pull-through registry mirrors. A layer crosses the inter-region link once per region; hosts fetch from their local mirror.
- **Peer-to-peer distribution:** hosts in a zone share pieces of layers with each other (BitTorrent-style, as in Uber's Kraken or Dragonfly). The origin or cache seeds a few copies; each host downloads pieces from many peers and serves its pieces to others. Total time grows roughly with the logarithm of the number of hosts, not linearly.
- **Pre-staging:** before a wave's first switch, the orchestrator tells all its hosts to download the artifact. The deploy itself is then just a switch, and failed downloads are found before any host changes version.
- **Rate limits** on download bandwidth per host and per zone, so pre-staging doesn't starve production traffic on shared links.
- **Verification:** every host checks the digest and signature after download, so peers or caches can't serve tampered bytes.

```mermaid
graph TB
  R[(Central registry)] -->|once per region| M1[Regional mirror: us-east]
  R --> M2[Regional mirror: eu-west]
  M1 --> S1[Seed hosts]
  S1 <-->|pieces| H1[Host]
  S1 <--> H2[Host]
  H1 <--> H2
  H2 <--> H3[Host]
  H1 <--> H4[Host]
```

### The host agent and the control plane

**Pull, not push.** A central system pushing to hosts (SSH to each, run commands) doesn't scale to 100,000 hosts, fails when hosts are briefly unreachable, and gives no consistent view of what's running. Instead, each host runs an **agent** that watches its **desired state** from the regional control plane and reconciles:

```typescript
// Host agent: converge the running version to the desired one; report honestly; never stop on lost contact.
export async function reconcile(svc: string): Promise<void> {
  const desired = await controlPlane.desired(svc).catch(() => null);
  if (!desired) return;                                           // control plane unreachable: keep running as-is
  const running = await local.running(svc);                       // undefined on a host's first install
  if (running?.digest === desired.artifactDigest && running.config === desired.configVersion)
    return report(svc, await local.isReady(svc) ? "healthy" : "unhealthy");
  if (await local.failedRecently(svc, desired.generation))         // this generation already failed here:
    return report(svc, "unhealthy", "awaiting new desired state");  // don't retry it in a loop; the orchestrator decides

  const artifact = await local.ensure(desired.artifactDigest);    // cached, or fetched via mirror and peers
  if (!verify(artifact, desired.artifactDigest, TRUSTED_SIGNERS)) return report(svc, "unhealthy", "verification failed");

  await lb.drain(svc, { timeout: "30s" });                         // stop new traffic, finish in-flight requests
  await local.switchTo(svc, desired.artifactDigest, desired.configVersion);   // previous version kept on disk
  const healthy = await local.waitReady(svc, { timeout: "60s" });
  if (!healthy) {
    await local.markFailed(svc, desired.generation);                // remembered across reconcile loops
    if (running) {
      await local.switchTo(svc, running.digest, running.config);    // local safety: back to what worked
      if (await local.waitReady(svc, { timeout: "60s" })) await lb.undrain(svc);   // back in rotation
    }
    return report(svc, "unhealthy", "failed readiness after switch");
  }
  await lb.undrain(svc);
  await local.pruneVersions(svc, { keep: 3 });
  return report(svc, "healthy", { generation: desired.generation });
}
```

- **Desired state is declarative:** "service X on host group G should run digest D with config C, generation N". Agents converge to it, so a host that was down during a wave catches up when it returns.
- **Generations** let the orchestrator know which hosts have applied which change.
- **Regional control planes** serve desired state from a replicated store in each region, so a region keeps working (including rollbacks) if the global orchestrator or another region is unavailable.
- **Watch streams** (long-lived connections) instead of frequent polling keep control-plane load low and changes fast.

### The orchestrator: consistency and failover

The orchestrator holds rollout state: which wave each release is in, gate results, locks. It must not run twice for the same release (two leaders could both advance waves or fight over rollback).

- **Leader election (7.4):** orchestrator replicas elect a leader through a consensus store (etcd, ZooKeeper). Only the leader drives rollouts.
- **Fencing:** writes to rollout state and desired state carry the leader's term, and are rejected if a newer term exists, so a paused old leader can't advance a wave after losing leadership.
- **Durable state machine:** wave transitions are conditional updates (`WHERE state = 'baking'`), so a new leader resumes from exactly where the old one stopped, re-evaluating the current wave's gates rather than restarting the rollout.
- **Running services don't depend on the orchestrator:** if it's down, nothing deploys, but everything keeps running, and regional break-glass rollback still works.

### Configuration and data changes

- **Configuration is code:** many major outages come from config pushes (a bad flag, a wrong limit, a broken routing rule). Config versions go through the same release objects, waves and gates as binaries. A global config pushed everywhere in one step is the same mistake as a global binary push.
- **Feature flags** separate deploy from release (9.6): code ships dark, then behaviour is enabled gradually by percentage, with the same gates watching the metrics. Turning a flag off is the fastest rollback there is.
- **Schema migrations** follow expand-and-contract: add new columns or tables (compatible with old code), deploy code that uses them, backfill, then remove old structures in a later release. Each step can be rolled back on its own.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Whole-fleet deploy | 100% outage from one bad change | Waves by zone and region, max unavailable, bake times, one region at a time |
| Undetected regressions | Bad changes promoted | Automated canary-vs-baseline gates, SLO burn rates, inconclusive = pause |
| Slow rollback | Long incidents | Previous versions on hosts; emergency rollback plan in large batches |
| Rollback blocked by the failure | No way back | Break-glass regional tools, independent deploy path for the deployer and agents, fail-safe agents |
| Registry and network overload | Slow, failing deploys | Layer dedup, regional mirrors, P2P, pre-staging, rate limits |
| Tampered artifacts | Malicious code on hosts | Content-addressed digests, signatures verified on every host |
| Orchestrator split brain | Conflicting rollout actions | Leader election, term fencing, conditional state transitions |
| Config and schema changes | Same blast radius as code | Same waves and gates for config; expand-and-contract migrations; feature flags |

## Distinctive Component

**Waves with automated gates, and a way back that doesn't need the way forward.** Each release is a signed, content-addressed artifact moved through waves of growing blast radius, from a 1% canary in one zone to one region at a time, with every wave judged automatically by comparing new-version hosts against old-version hosts under the same traffic. Failure triggers rollback to a version that's already on every host, through regional control planes and fail-safe agents that keep working without the global orchestrator, while the deployer itself is shipped by a separate, slower path. A bad change is meant to be caught on a few hundred hosts and gone within minutes.

## With More Time

- **Progressive delivery by user cohort** (internal users first, then a percentage of customers) in addition to hosts.
- **Automatic bake-time tuning** from historical detection times.
- **Change correlation:** linking every alert to recent deploys and config changes across services.
- **Dependency-aware rollouts** for changes that span services.
- **DORA metrics** (deployment frequency, lead time, change failure rate, time to restore) per team.
- **Supply-chain security:** SLSA provenance levels and admission policies on hosts.

## Trade-offs

- **Speed vs safety:** longer bakes and smaller waves catch more, but a global rollout takes hours; emergency plans trade caution for speed when the current state is already bad.
- **Automated vs human decisions:** gates scale and react instantly but can be noisy; inconclusive results pause for humans.
- **Pull vs push:** agents pulling desired state scale and self-heal, at the cost of agents to build and keep safe.
- **P2P vs central distribution:** much faster and cheaper at scale, with more moving parts and verification needs.
- **Keeping old versions on hosts:** disk space in exchange for rollbacks without downloads.
- **Same pipeline for config:** slower config changes, in exchange for the same protection as code.

## Gotchas

- **Deploying to the whole fleet at once.** A bad change hits all capacity in every region before anyone can react. Roll out in waves by zone and region with bake times and a cap on capacity taken out.
- **No automated health gates.** Humans watching dashboards miss slow regressions and decide late while waves keep going. Compare new-version hosts against a same-time baseline automatically, and pause or roll back on failure.
- **A rollback that depends on the system being deployed.** The deployer, the registry, the network config or the flag service may be what broke. Keep previous versions on hosts, provide regional break-glass tools, keep agents fail-safe, and deploy the deployer through a separate path.
- **Rebuilding artifacts per environment,** so production runs something untested.
- **Mutable tags** like `latest` in releases.
- **Fixed thresholds instead of baselines** in gates.
- **Treating config pushes as exempt** from waves and gates.
- **Schema changes the previous version can't read,** making rollback impossible.

## Interview Questions

**Q (High): Why not deploy to every host at once? It's faster.**

Answer: Because a bad change then affects 100% of capacity in every region before anyone can react: a crash on startup is a full outage, and a subtle bug corrupts data everywhere. Rolling out in waves (a 1% canary in one zone, the rest of the zone, the region, then other regions one at a time) with bake times and a cap on how much capacity is out at once means most bad changes are caught on a small fraction of hosts, while other zones and regions keep serving.

The trap: Deploying to the whole fleet at once.

**Q (High): How does the system decide whether a wave is healthy?**

Answer: Automatically, by comparing hosts running the new version with hosts running the old version in the same zone at the same time: error rate, latency percentiles, saturation, restarts, SLO burn rate and dependency errors, using statistical comparisons with enough traffic or bake time to be meaningful. The outcome is pass (continue), fail (roll back automatically) or inconclusive (pause and page the owner). Results are stored with the release.

The trap: No automated health gates, or fixed thresholds that ignore time of day and traffic.

**Q (High): The new release of your deployment agent breaks networking on hosts. How do you roll back?**

Answer: Design so that this can't block rollback. Agents are deployed through a separate, slower path (an OS package channel in tiny waves), so a bad agent reaches few hosts. Agents keep previous versions on disk and fail safe: losing the control plane never stops services. For affected hosts, a break-glass path with minimal dependencies (out-of-band access or the host's own package rollback) reverts the agent. The general rule: the rollback path mustn't depend on the component being deployed.

The trap: A rollback that depends on the system being deployed.

**Q (High): How do you get a 1 GB artifact onto 5,000 hosts quickly?**

Answer: Mostly by not moving 5 TB. Content-addressed layers mean hosts fetch only changed layers, often tens of MB. Each region has pull-through mirrors, so a layer crosses inter-region links once. Within a zone, hosts share pieces peer to peer, so the origin seeds a few copies and transfer time grows roughly logarithmically. The orchestrator pre-stages downloads before a wave's first switch, with bandwidth limits, and every host verifies the digest and signature.

The trap: Every host downloading the full artifact from one central registry.

**Q (High): Push from a central server, or agents that pull?**

Answer: Agents that pull. Each host's agent watches its desired state (service, digest, config, generation) from a regional control plane and converges to it: download, verify, drain, switch, check readiness, report. That scales to 100,000 hosts, heals hosts that were down during a wave, works per region if the global orchestrator is down, and gives an accurate picture of what's running. Central pushing over SSH fails partially and leaves unknown state.

The trap: A central process pushing commands to every host, with no reconciliation when some fail.

**Q (Medium): Why build once and promote the same artifact, instead of building per environment?**

Answer: Because a rebuild isn't the same thing: dependency versions, compilers or build flags can differ, so production would run something staging never tested. One hermetic build produces a content-addressed, signed artifact; staging, canary and production all reference that digest. Hosts verify the signature and digest, so nothing else can be substituted, and the registry records provenance.

The trap: Rebuilding for production, or deploying by mutable tag.

**Q (Medium): Two engineers start rollouts for the same service, or the orchestrator fails over mid-rollout. What prevents chaos?**

Answer: A per-service rollout lock allows one active rollout at a time; a newer release can explicitly supersede the old one. The orchestrator elects a leader through a consensus store, and its writes carry its term, so a stale leader's writes are rejected. Wave transitions are conditional updates from the expected state, so a new leader resumes exactly where the old one stopped and re-evaluates the current wave's gates.

The trap: Multiple orchestrator instances driving the same rollout without fencing.

**Q (Medium): A release includes a database schema change. How do you keep rollback possible?**

Answer: Expand and contract. First release: add the new column or table, compatible with old code. Next: deploy code that writes both and reads the new; backfill. Later: stop using the old structure, then remove it in a separate release. At every step, the previous code version still works with the current schema, so rolling back code never needs a data rollback. Feature flags gate the new behaviour.

The trap: A migration the previous version can't read, so rolling back the code breaks it.

**Q (Medium): Most outages at your company come from config changes. How does the deploy system help?**

Answer: Treat config as code: versioned, reviewed, released as part of a release object, and rolled out in the same waves with the same gates and rollback. Global config (rate limits, routing rules, flags) must not be pushed everywhere at once any more than a binary would be. Feature flags change behaviour gradually by percentage with metrics watched by gates.

The trap: A config system that applies changes globally and instantly, outside the deploy pipeline.

**Q (Medium): The canary looked perfect, but the bug appeared six hours later. How could the system catch it?**

Answer: Some bugs are time-dependent: memory leaks, cache expiry, daily batch jobs, certificate or date logic, slow data corruption. Bake times per wave give them time to appear before the blast radius grows, and rollouts are spread across hours with regions done one at a time. Gates keep watching after promotion, linking alerts to recent releases, and keep the previous version on hosts so a late rollback is still fast.

The trap: Promoting immediately after a canary that ran for a few minutes.

**Q (Low): It's a holiday code freeze and a critical bug needs a fix. What happens?**

Answer: Freezes block normal plans but allow an emergency plan with an approval and a reason, logged in the audit trail. The emergency plan still uses waves and gates, but with shorter bakes and larger batches. If possible, a feature flag or rollback is preferred to new code. Afterwards, the change is reviewed like any incident action.

The trap: Bypassing the deploy system entirely during emergencies, which is exactly when mistakes are most likely.

## Mid vs Senior vs Staff

- **Mid-level:** CI builds artifacts; rolling deploys behind a load balancer; health checks; a rollback button.
- **Senior:** build-once content-addressed artifacts with signatures; waves by zone and region with bake times and max-unavailable; automated canary-vs-baseline gates with pass, fail and inconclusive; previous versions cached for fast rollback; pull-based agents with regional control planes; layer dedup, mirrors and P2P distribution; leader-elected orchestrator with fencing.
- **Staff:** makes rollback independent of every component it might need (break-glass paths, deploying the deployer separately, fail-safe agents); treats config and schema changes with the same rigour; measures change failure rate and time to restore; balances rollout speed against blast radius per service tier.

## Self-Assessment

- [ ] Explain build once, content addressing and signing.
- [ ] Design a wave plan with bake times and capacity limits.
- [ ] Design automated gates that compare against a same-time baseline.
- [ ] Make rollback fast and independent of the deploy system and registry.
- [ ] Distribute large artifacts with layers, mirrors, P2P and pre-staging.
- [ ] Design the agent's reconcile loop and the orchestrator's failover.

## Links

- **Reuses:** [3.7 SLIs, SLOs and SLAs](../phase-03-non-functional/07-slis-slos-slas.md), [5.14 Blob store](../phase-05-building-blocks/14-blob-store.md), [7.4 Consensus and leader election](../phase-07-distributed-systems/04-consensus-and-leader-election.md), [9.6 Deployment strategies](../phase-09-security-and-operations/06-deployment-strategies.md)
- **Next:** [11.32 Data infrastructure](32-data-infrastructure.md)
