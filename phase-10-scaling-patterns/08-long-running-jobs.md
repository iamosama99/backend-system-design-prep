# 10.8 Long-running and Multi-step Jobs

## Quick Reference

| | |
|---|---|
| API shape | Accept the request, store a job, return `202 Accepted` with a job ID and a status URL; the client polls (with `Retry-After`) or receives a webhook or push when it's done |
| Workers | A queue feeds a pool of workers, separated by job type and priority, scaled on queue depth, with per-tenant fairness |
| State and crashes | An explicit state machine (queued → running → succeeded, failed or cancelled) changed by conditional updates. Workers hold a lease renewed by heartbeats; a missed heartbeat lets another worker take over from the last checkpoint, not from zero |
| Multi-step work | Each step is idempotent and retried; an orchestrator (a workflow engine like Temporal or Step Functions, or a hand-built saga table) tracks progress, timeouts and compensations |
| Biggest traps | Holding an HTTP request open for minutes; restarting a three-hour job from zero after a crash; steps that aren't safe to retry |

## What Is This?

Some work takes far longer than a request should: generating a large report, exporting a customer's data, transcoding a video (11.9), judging a code submission (11.29), training a model, migrating an account, or running an order through payment, restaurant confirmation and courier assignment (11.14). Some of it is one long computation; some is a sequence of steps across services, each of which can fail.

This page is the pattern for running such work reliably: an asynchronous API, a pool of workers, a state machine per job, checkpoints so a crash costs minutes rather than hours, and an orchestrator for multi-step workflows, with every step safe to retry. It builds on the task scheduler (5.17), which covers claiming jobs with leases, and on sagas (7.7), which cover undoing partial work across services.

## Why Does It Exist?

HTTP request-response assumes the answer comes back in seconds. Long work breaks that in many ways:

- **Timeouts everywhere:** browsers, mobile networks, load balancers (often 60 seconds idle), API gateways (some cap requests at 29–60 seconds) and clients all give up long before a 10-minute job finishes. The work may complete with nobody waiting for the result, or be killed halfway.
- **Held resources:** a request held open for minutes ties up a connection, a worker thread and memory on an app server; a few hundred of them exhaust it (2.7).
- **Retries multiply the work:** when the client times out, it retries, starting a second copy of the job.
- **Deploys and crashes:** a job running inside a web server dies with every deploy.

And long work fails more often simply because it runs longer: over three hours, a worker is far more likely to be preempted, OOM-killed, rescheduled or hit a transient error in a dependency. A design where any failure means starting over may never finish.

Multi-step work adds partial failure: payment succeeded but the restaurant didn't confirm; five of eight video renditions are done; three of ten accounts were migrated. The system must know exactly where it is, continue from there, and undo what can't be completed.

**Check yourself:** A report export takes 4 minutes. The client calls `POST /exports` and waits. The load balancer's idle timeout is 60 seconds, and the client retries on timeout up to 3 times. What happens?

## How It Works

### The asynchronous API

Accept the request quickly, store a job, and return its identity:

```mermaid
sequenceDiagram
  participant C as Client
  participant API as API
  participant DB as Jobs table
  participant Q as Queue
  participant W as Worker
  C->>API: POST /exports (Idempotency-Key: k1)
  API->>DB: insert job (queued), unique on idempotency key
  API->>Q: enqueue job ID
  API-->>C: 202 Accepted, Location: /jobs/j_81, Retry-After: 5
  W->>Q: take job j_81
  W->>DB: running, progress 0%
  C->>API: GET /jobs/j_81
  API-->>C: 200, state running, progress 0.4
  W->>DB: succeeded, result: s3 key
  W-->>C: webhook / push: job j_81 done
  C->>API: GET /jobs/j_81
  API-->>C: 200, state succeeded, resultUrl is a presigned link
```

- **`202 Accepted`** with a `Location` header pointing at a job resource (8.1). The response comes back in milliseconds.
- **Idempotency key:** a retried `POST` (because the client didn't see the 202) returns the same job instead of creating another (7.6). A unique constraint on the key enforces it.
- **Status endpoint:** `GET /jobs/{id}` returns state, progress, timestamps, errors and, when finished, a link to the result (a presigned download URL for large outputs, 10.7).
- **Polling** with `Retry-After` hints and backoff, so thousands of clients don't hammer the status endpoint every 100 ms. Status reads should be cheap: a cached row lookup.
- **Push instead of poll** where possible: a webhook to the customer's server (signed, retried, 8.3), a message over an existing WebSocket or SSE connection (10.6), an email for very long jobs.
- **Cancellation:** `DELETE /jobs/{id}` or `POST /jobs/{id}/cancel` sets a flag that workers check between steps or chunks.

### Worker pools

Jobs go on a queue (5.11) and a pool of workers processes them:

- **Separate pools by job type and priority.** A flood of bulk exports shouldn't delay password-reset emails or a customer's video transcode. Separate queues, or priority lanes, keep short urgent jobs moving.
- **Size by resource:** CPU-heavy jobs (transcoding, judging code) get one job per core; I/O-heavy jobs can run many concurrently per worker.
- **Scale on queue depth or age** of the oldest job, not CPU (9.8). Little's law gives the target: workers ≈ jobs per second × seconds per job.
- **Fairness between tenants:** one customer queueing 50,000 jobs shouldn't starve everyone else. Use per-tenant queues or concurrency caps, and round-robin between tenants.
- **Limits per job:** maximum run time, memory and output size; untrusted workloads run in sandboxes (9.4).
- **Protect dependencies:** cap total worker concurrency against what the database and downstream APIs can take (9.8).

### The job state machine

Each job has one authoritative record, and its state moves only through defined transitions:

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running: worker claims lease
  running --> running: heartbeat / checkpoint
  running --> retrying: transient failure, attempts left
  retrying --> running: backoff elapsed, claimed again
  running --> succeeded
  running --> failed: permanent error or attempts exhausted
  queued --> cancelled
  running --> cancelled: cancel requested, worker stops at next check
  failed --> queued: manual retry
```

The record holds: state, attempt number, lease owner and expiry, last heartbeat, checkpoint, progress, timestamps, error details and the result location. Transitions are conditional updates (`WHERE id = ? AND state = 'running' AND attempt = ?`), so a duplicate message or a stale worker can't move a job backwards or complete it twice (10.5).

Distinguish **transient** failures (a timeout, a 503, a lost lease: retry with backoff and jitter) from **permanent** ones (invalid input, a missing file, a rejected card: fail immediately with a clear error). Retrying permanent failures wastes capacity and delays the user's error message. Jobs that exhaust their retries go to a dead-letter list for inspection.

### Leases and heartbeats

A worker that crashes mid-job must not leave the job stuck in `running` forever, so claiming a job takes a **lease** with an expiry (5.17):

- The worker claims the job (`SELECT ... FOR UPDATE SKIP LOCKED`, a conditional update, or a queue's visibility timeout) and sets `lease_until = now + 60s`.
- While working, it **heartbeats** every 10–20 seconds, extending the lease.
- If the worker dies, heartbeats stop, the lease expires, and another worker claims the job, with a higher attempt number.
- **A slow but alive worker may lose its lease** (a long GC pause, a network partition) and keep working while another worker has taken over. Guard against the zombie: every write the job makes (checkpoints, results, state changes) is conditional on the attempt number it holds (a fencing token, 7.5), so the stale worker's writes are rejected. Workers also stop if a heartbeat reveals they've lost the lease.

Heartbeat interval vs lease length is a trade-off: a short lease detects crashes quickly but risks false takeovers during pauses; a long lease is safe against pauses but leaves a crashed job idle longer. A lease of about three heartbeat intervals is common.

### Checkpoints

A three-hour job that restarts from zero after a crash at 2 h 50 m wastes nearly three hours, and if failures happen more than once every three hours, it never finishes. **Checkpointing** records progress durably so a new attempt resumes where the last one stopped.

What a checkpoint holds depends on the job:

- **A cursor** into the input: "processed rows up to ID 48,210,000", "read Kafka offset 9,301,221", "pages 1–340 of the export written".
- **Completed units:** which chunks, files or accounts are done.
- **Partial outputs:** written to durable storage (object storage, parts of a multipart upload) with deterministic names, so re-running a chunk overwrites rather than duplicates.

Rules:

- **Write the output before the checkpoint that claims it's done,** never the reverse, so a crash in between re-does a chunk instead of skipping it.
- **Make chunk processing idempotent,** because the last chunk before a crash will run again.
- **Checkpoint often enough** that a lost interval is cheap (every few seconds to minutes of work), but not so often that checkpoint writes dominate.

```typescript
// A resumable export: processes the table in chunks, checkpoints after each one,
// heartbeats to keep its lease, and fences every write with its attempt number.
async function runExport(jobId: string, attempt: number) {
  const job = await jobs.get(jobId);
  let cursor: string = job.checkpoint?.cursor ?? "";        // resume where the last attempt stopped
  let part: number = job.checkpoint?.part ?? 1;

  const abort = new AbortController();
  const hb = setInterval(() => {
    jobs.heartbeat(jobId, attempt)                           // UPDATE ... SET lease_until = now()+60s WHERE id=? AND attempt=?
      .then((ok) => { if (!ok) abort.abort(); })             // lost the lease: another attempt owns the job now
      .catch((err) => log.warn("heartbeat failed; retrying next tick", err)); // the lease covers a few missed beats
  }, 15_000);

  try {
    while (!abort.signal.aborted) {
      if (await jobs.cancelRequested(jobId)) return jobs.transition(jobId, attempt, "cancelled");
      const rows = await db.query("SELECT * FROM orders WHERE id > $1 ORDER BY id LIMIT 50000", [cursor]);
      if (rows.length === 0) break;

      await storage.putPart(`exports/${jobId}/part-${part}.csv`, toCsv(rows)); // deterministic name: re-running overwrites
      cursor = rows[rows.length - 1].id; part++;
      const saved = await jobs.checkpoint(jobId, attempt, { cursor, part }, { progress: await estimate(cursor) });
      if (!saved) return;                                    // fenced out: a newer attempt exists
    }
    if (abort.signal.aborted) return;                        // lost the lease mid-run: the new attempt finishes the job
    await jobs.transition(jobId, attempt, "succeeded", { result: `exports/${jobId}/` });
  } finally {
    clearInterval(hb);
  }
}
```

For very large jobs, go further and **split the work into independent chunks** that are themselves jobs: a parent job fans out 500 chunk jobs (each a few minutes), workers process them in parallel, and the parent completes when all chunks have (a map step followed by a reduce step). Transcoding splits a video into segments this way; a data migration splits by account. Failures then cost one chunk, and parallelism cuts total time.

### Multi-step workflows

When a job is a sequence of steps that call different services, such as charging a card, confirming with a restaurant, assigning a courier and sending a receipt, the system needs to persist which steps have completed, retry steps that fail transiently, wait (sometimes for minutes or days, for a human or an external callback), time out, and compensate completed steps when a later one fails permanently (sagas, 7.7).

There are two ways to build this.

**Hand-built orchestration:** a workflow table with the current step and state, a worker that advances it (claiming it with a lease like any job), and code for retries, timers and compensations.

```typescript
// Minimal hand-built orchestrator. Steps up to the pivot (assignCourier) can be undone; after it the order is
// committed, so later steps are retried until they succeed, never compensated. Undo progress is stored too.
const PIVOT = 2;
const steps: Step[] = [
  { name: "chargeCard",       run: (o) => payments.charge(o.id, o.total, { idempotencyKey: `charge:${o.id}` }),
                              undo: (o) => payments.refund(o.id, { idempotencyKey: `refund:${o.id}` }) },
  { name: "confirmRestaurant", run: (o) => restaurants.confirm(o.id),  undo: (o) => restaurants.cancel(o.id) },
  { name: "assignCourier",    run: (o) => couriers.assign(o.id),       undo: (o) => couriers.release(o.id) },
  { name: "sendReceipt",      run: (o) => email.receipt(o.id, { dedupeKey: `receipt:${o.id}` }) },
];

async function advance(wf: WorkflowRow, attempt: number) {
  if (wf.state === "compensating") return compensate(wf, attempt, wf.undoFrom); // resume an interrupted undo
  for (let i = wf.stepIndex; i < steps.length; i++) {
    const policy = i > PIVOT ? { forever: true } : { attempts: 5, permanent: isPermanentError };
    try {
      await withRetries(() => steps[i].run(wf.order), policy);
      await workflows.saveStep(wf.id, attempt, i + 1);    // durable progress after each step, fenced by attempt
    } catch (err) {
      // Step i failed, but a timed-out call may have succeeded anyway, so undo it too (undos are idempotent
      // and do nothing if the step never took effect). Record the decision before undoing anything.
      await workflows.startCompensating(wf.id, attempt, i, String(err));
      return compensate(wf, attempt, i);
    }
  }
  await workflows.complete(wf.id, attempt);
}

async function compensate(wf: WorkflowRow, attempt: number, from: number) {
  for (let j = from; j >= 0; j--) {
    await withRetries(() => steps[j].undo?.(wf.order), { forever: true }); // a compensation must eventually succeed
    await workflows.saveUndo(wf.id, attempt, j - 1);                       // a crash resumes from here
  }
  await workflows.fail(wf.id, attempt);
}
```

That's manageable for a few short workflows. It grows hard quickly: timers that survive restarts, waiting for external signals, versioning workflows while instances are in flight, visibility into thousands of running instances, and testing all failure paths.

**Workflow engines** provide those pieces:

- **Temporal** (and Cadence, which it grew from) offers **durable execution**: you write the workflow as ordinary code (TypeScript, Go, Java, Python), and the engine records every step's result in an event history. If a worker crashes, another replays the history to rebuild the workflow's state and continues from the same point. Steps that touch the outside world are **activities**, with their own timeouts, retries and heartbeats. Workflow code must be deterministic (no direct I/O, random numbers or clock reads outside the engine's APIs), because replay must take the same path.
- **AWS Step Functions** defines workflows as state machines in JSON (Amazon States Language), invoking Lambda functions and AWS services per state, with built-in retries, catches, parallel branches, maps over items and waits. Standard workflows can run for up to a year; Express workflows are for short, high-volume flows (up to 5 minutes).
- **Others:** Azure Durable Functions, Netflix Conductor, Camunda; and Airflow or Dagster for scheduled batch pipelines (DAGs of data tasks rather than per-request business workflows).

```typescript
// The same order flow as a Temporal workflow: plain code, made durable by the engine.
import { proxyActivities } from "@temporalio/workflow";
import type * as acts from "./activities";

const { chargeCard, confirmRestaurant, assignCourier } = proxyActivities<typeof acts>({
  startToCloseTimeout: "30 seconds",
  retry: { maximumAttempts: 5, nonRetryableErrorTypes: ["CardDeclined", "RestaurantClosed"] },
});
// Compensations and steps after the pivot keep retrying until they succeed (no attempt limit).
const { refund, cancelRestaurant, sendReceipt } = proxyActivities<typeof acts>({
  startToCloseTimeout: "30 seconds",
  retry: { maximumInterval: "5 minutes" },
});

export async function placeOrder(order: Order): Promise<void> {
  try {
    await chargeCard(order);                    // result recorded in history; never re-run after success
    await confirmRestaurant(order);
    await assignCourier(order);                 // the pivot: after this, only go forward
  } catch (err) {
    await cancelRestaurant(order);              // idempotent, and harmless if the restaurant was never asked
    await refund(order);                        // likewise if the charge never happened; compensations are plain code
    throw err;
  }
  await sendReceipt(order);                     // outside the try: a failing receipt never refunds the order
}
```

When to use which:

- **Hand-built** for a few short, simple flows, where adding infrastructure isn't justified and the team understands the failure handling.
- **A workflow engine** when there are many workflows, long waits (hours to months), human steps, complex branching or compensations, a need to see the state of every running instance, or when the team keeps re-implementing timers and retries. The cost is a new critical system to run (or pay for), a programming model to learn (determinism rules, versioning workflow code), and engine-specific limits.

### Idempotent steps

Every reliable job system delivers work **at least once**: leases expire on slow workers, queue messages are redelivered, engines retry activities after timeouts where the call actually succeeded. So **every step must be safe to run twice**:

- **External calls carry idempotency keys** derived from the job and step (`charge:{orderId}`), so a retried charge returns the original result instead of charging again. Payment providers like Stripe support `Idempotency-Key` headers for exactly this.
- **Writes are upserts or conditional,** keyed by something deterministic (`INSERT ... ON CONFLICT DO NOTHING`, `UPDATE ... WHERE state = 'pending'`).
- **Outputs have deterministic names** (`exports/{jobId}/part-7.csv`), so re-running overwrites rather than duplicating.
- **Side effects that can't be made idempotent** (sending an SMS through a provider without deduplication) force a choice about the crash window between recording and sending. Record first (a row with a unique constraint, checked before sending) and a crash after the record skips the send: at most once. Send first and record afterwards, and a crash in between sends it again on retry: at least once. Pick per side effect: a duplicate reminder SMS is usually better than a missing one-time code, and the reverse holds for a "your card was charged" message.
- **Compensations are idempotent too,** since they're retried just like forward steps.

A step that isn't safe to retry turns every timeout into a dilemma: retry and maybe double-charge, or don't and maybe never charge.

**Check yourself:** A workflow's "charge card" step times out after 30 seconds. The engine retries it. The first call actually succeeded at second 31. What prevents a double charge, and what would happen without it?

## Trade-offs

- **Polling vs push for completion:** polling is simple and works through any firewall but wastes requests and adds delay; webhooks and push are immediate but need delivery retries, signatures, and a fallback when the receiver is down. Offer polling always and push as an addition.
- **Lease length vs recovery time:** short leases detect dead workers quickly but risk takeovers during pauses (needing fencing); long leases are tolerant but leave failed jobs idle.
- **Checkpoint frequency:** frequent checkpoints lose little on a crash but cost writes; rare ones are cheap but lose more. Aim for a lost interval that's small relative to the job.
- **One long job vs many chunks:** chunking gives parallelism and small failure units, at the cost of a coordinator, more job records and a combine step.
- **Hand-built orchestration vs a workflow engine:** hand-built has no new infrastructure but re-implements durable timers, retries, versioning and visibility; an engine provides them, at the cost of a critical dependency and a programming model with determinism and versioning rules.
- **Retry aggressively vs fail fast:** retries recover transient failures without humans, but retrying permanent errors wastes capacity and delays a clear error; classify errors.

## Numbers to Know

- Request time limits: load balancers often 60 seconds idle; some API gateways cap integrations at around 29–60 seconds; mobile clients often give up after 30–60 seconds.
- Heartbeats: every 10–30 seconds; lease about three heartbeat intervals (for example 60–90 seconds).
- Checkpoint interval: every few seconds to a few minutes of work, so a crash loses a small fraction of the job.
- Chunk size: minutes of work per chunk is a good default for fan-out jobs.
- AWS Step Functions: Standard workflows up to 1 year; Express workflows up to 5 minutes. AWS Lambda: 15-minute maximum per invocation, so longer work needs a different runtime or chunking.
- Polling: start at a few seconds and back off (honour `Retry-After`); a million clients polling every second is a million status reads per second.

## Gotchas

- **Holding an HTTP request open for minutes.** Load balancers, gateways and clients time out, the client retries and starts duplicate jobs, and app servers run out of connections and threads. Return `202` with a job ID and status URL, and notify on completion by webhook or push.
- **Restarting a three-hour job from zero after a crash.** Long jobs will be interrupted; without checkpoints they waste hours and may never finish. Checkpoint progress durably (cursor, completed chunks, partial outputs), resume from it, and split big jobs into chunk jobs.
- **Steps that aren't safe to retry.** At-least-once execution means every step can run twice: a retried charge without an idempotency key charges twice, and an insert without a unique key duplicates rows. Use idempotency keys for external calls, upserts and conditional writes, and deterministic output names.
- **No fencing on job writes,** so a worker that lost its lease overwrites the new attempt's progress.
- **Retrying permanent errors** until the retry budget runs out.
- **One shared queue for all job types,** so bulk jobs delay urgent ones.
- **Jobs stuck in `running`** because leases don't expire or nobody alerts on stale heartbeats.
- **Non-deterministic code in Temporal workflows** (direct I/O, `Date.now()`, random values), which breaks replay.
- **No cancellation path,** so users can't stop a job they no longer need.

**Check yourself:** A chunk job writes `part-7.csv`, then the worker is killed before it saves the checkpoint. What does the next attempt do, and what makes that safe?

## Interview Questions

**Q (High): An endpoint generates a report that can take 5 minutes. How do you design the API?**

Answer: Make it asynchronous. `POST /reports` with an idempotency key validates the request, stores a job as `queued`, enqueues it and returns `202 Accepted` with a `Location` of `/jobs/{id}` and a `Retry-After`. Workers process it and update state and progress. The client polls `GET /jobs/{id}` with backoff, or gets a webhook, push or email when it's done; the finished job returns a presigned URL to the report. Support cancellation, and keep the status endpoint cheap.

The trap: holding an HTTP request open for minutes, which times out at the load balancer and triggers duplicate jobs on retry.

**Q (High): A data migration processes 10 million accounts as one job that runs for 9 hours, and workers are preempted about every 4 hours. Redesign it.**

Answer: As one job that restarts from zero it rarely finishes: if preemptions arrive at random about every 4 hours, a 9-hour run gets through untouched only about one time in ten. Split it into chunk jobs (say 1,000 chunks of 10,000 accounts, a few minutes each) under a parent that completes when all chunks have. Each chunk claims a lease, heartbeats, checkpoints a cursor by account ID, and fences its writes with its attempt number. Migrating an account must be idempotent (conditional on a per-account version or "migrated" flag), because the last batch before a preemption runs again. Cap total concurrency against what the database can take, send accounts that keep failing to a dead-letter list instead of failing the whole run, and report progress as chunks done over total.

The trap: "Retry the job if it fails" or "give it a longer lease", which restarts a nine-hour job from zero after every preemption.

**Q (High): How do you make job steps safe to retry?**

Answer: Assume at-least-once execution, because leases expire, messages are redelivered and timeouts hide successes. Give every external call an idempotency key derived from the job and step, so the provider returns the original result on a retry. Make database writes upserts or conditional updates keyed deterministically, use deterministic names for outputs, and record non-idempotent side effects in a table with a unique constraint before performing them. Compensations get the same treatment.

The trap: steps that aren't safe to retry, so a timed-out payment step is either double-charged or never charged.

**Q (Medium): When would you use a workflow engine like Temporal or Step Functions instead of building it yourself?**

Answer: When workflows are numerous, long-running or complex: waits of hours or days, human approvals, external callbacks, branching, parallel steps and compensations, and a need to see and manage every running instance. The engine provides durable state, timers, retries, heartbeats and history. A couple of short, linear flows can be hand-built with a state table and a worker. The engine's costs are a critical dependency, its programming model (Temporal's deterministic workflow code and versioning; Step Functions' state-machine definitions and limits), and operational knowledge.

The trap: building a home-grown engine piece by piece (durable timers, then retries, then versioning) without noticing until it's a large, fragile system.

**Q (Medium): What do leases and heartbeats protect against, and what do they not?**

Answer: They prevent jobs from being stuck forever when a worker crashes: the lease expires and another worker takes over. They don't guarantee only one worker is active: a worker paused by GC or a partition can lose its lease without knowing and keep writing. So jobs also need fencing (writes conditional on the attempt number) and idempotent steps, and workers should stop when a heartbeat reveals they've lost the lease. Lease length trades crash detection time against false takeovers.

The trap: assuming a lease means exactly one worker, and letting a zombie worker overwrite the new attempt's results.

**Q (Medium): An order workflow can wait up to 3 days for a manual fraud review. Meanwhile you need to add a step to it. How do you handle the wait, and the thousands of instances already in flight?**

Answer: The wait is durable state, not a sleeping worker: in Temporal, wait for a signal with a timeout; in Step Functions, a task-token callback that the review tool completes; hand-built, a row with `waiting_for = 'review'` and a deadline that a timer sweep checks. Define the timeout path too (escalate or cancel and refund). For the change, in-flight instances must keep their old path. Temporal replays each instance's history through the current code, so an unguarded new step breaks replay; wrap it in `patched()` (or route new runs to new worker versions) until old instances drain. Step Functions executions keep the definition they started with. A hand-built engine stores a workflow version per instance and keeps the old step list until those instances finish.

The trap: "Deploy the new code and running workflows will pick up the step", which in Temporal fails replay with non-determinism errors for every instance in flight.

**Q (Low): How would you design progress reporting for a long job?**

Answer: Workers write progress to the job record at checkpoints, as a fraction (rows processed over the estimated total, chunks done over chunks) plus a stage name for multi-step jobs, and optionally an estimated time remaining from recent throughput. The status endpoint reads it from a cached row; push channels send updates only when progress changes meaningfully (every few percent), not on every row. Indeterminate stages say so rather than showing a stuck bar. Progress writes piggyback on checkpoints so they don't add load.

The trap: updating progress in the database for every item processed, turning reporting into the job's bottleneck.

## Self-Assessment

- [ ] Design an asynchronous job API with `202`, idempotency, a status resource, polling and push.
- [ ] Draw a job state machine and implement transitions with conditional updates.
- [ ] Explain leases, heartbeats and fencing, and what each protects against.
- [ ] Add checkpoints and chunking so a crash costs minutes, not hours.
- [ ] Compare a hand-built saga orchestrator with Temporal and Step Functions.
- [ ] Make every step of a workflow idempotent, including external calls and compensations.

## Links

- **Builds on:** [5.17 Task scheduler](../phase-05-building-blocks/17-task-scheduler.md), [7.7 Distributed transactions](../phase-07-distributed-systems/07-distributed-transactions.md)
- **Used in:** [11.9 YouTube](../phase-11-design-problems/09-youtube.md), [11.14 Food delivery](../phase-11-design-problems/14-food-delivery.md), [11.29 LeetCode](../phase-11-design-problems/29-leetcode.md)
- **Next:** [11.1 TinyURL](../phase-11-design-problems/01-tinyurl.md)
