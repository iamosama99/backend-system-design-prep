# 5.17 Task scheduler

## Quick Reference

| | |
|---|---|
| What it does | Runs jobs at a given time (one-off) or on a schedule (recurring, like cron), across a fleet of workers |
| Finding due jobs | An index on `(priority, next_run_at)` for scheduled jobs (or time-bucketed partitions), never a scan of the whole table |
| Handing out work | Workers claim jobs with an expiring lease (`SELECT ... FOR UPDATE SKIP LOCKED`, or a conditional update) carrying a fencing token; heartbeats extend it for long jobs |
| Guarantee | At-least-once execution: jobs must be idempotent, because a lease can expire on a job that's still running |
| Biggest trap | Two scheduler instances firing the same job, or one firing it and a slow worker running it twice |

## What Is This?

A task scheduler runs work at the right time: send a reminder email at 9:00 tomorrow, charge subscriptions on the first of each month, expire unpaid orders after 30 minutes, run the nightly report, close an auction at its end time, retry a failed webhook in 5 minutes. A single machine's cron does this for one server; a distributed scheduler does it for millions of jobs across many workers, without losing jobs when machines fail and without running them twice when it shouldn't.

It's asked as a design question ("design a distributed cron" or "design a job scheduler") and appears inside notification systems, calendars, auctions and payment systems.

## Why Does It Exist?

Cron on one server has three problems at scale. It's a single point of failure: if the server is down at 9:00, the 9:00 jobs don't run. It doesn't scale: one machine can only run so many jobs. And if you run cron on several servers for redundancy, every server fires every job.

Applications also need far more jobs than cron's handful of fixed schedules: one timer per order, per user reminder, per auction, created and cancelled dynamically, millions at a time. That needs jobs stored durably in a database, a way to find the ones that are due without scanning everything, and a way to hand each due job to exactly one worker at a time while surviving worker crashes.

**Check yourself:** You run the same cron entry on three servers for redundancy. What happens at 9:00, and what's the simplest fix?

## How It Works

```mermaid
graph LR
  API[Job API: create / cancel] --> DB[(Jobs table: indexed by next_run_at)]
  SCH[Schedulers: find due jobs] --> DB
  SCH --> Q[[Ready queue, per priority]]
  Q --> W1[Worker]
  Q --> W2[Worker]
  W1 -->|heartbeat, complete, fail| DB
  W2 -->|heartbeat, complete, fail| DB
```

### One-off vs recurring jobs

- **One-off (delayed) jobs:** run once at a time: "expire order 9001 at 14:30". After success, they're marked done (and later deleted).
- **Recurring jobs:** run on a schedule, defined by a cron expression (`0 9 * * MON-FRI`) or an interval ("every 15 minutes"), with a time zone. After each run, the scheduler computes the next run time and stores it.

Recurring jobs need decisions about edge cases:

- **Time zones and daylight saving:** "9:00 every day in New York" is a different UTC time in winter and summer; on the spring-forward day, 2:30 doesn't exist, and on the fall-back day, 1:30 happens twice. Store the schedule with its time zone and compute the next run in that zone.
- **Missed runs:** if the system was down from 8:00 to 11:00, should an hourly job run three times on recovery, once, or not at all? Most jobs want "run once now and continue" (coalesce); some, like billing, need every missed run.
- **Overlap:** if a run takes longer than the interval, should the next one start anyway, wait, or be skipped? Usually skip or wait, so two runs of the same job don't overlap.

### Storing schedules

A relational table is the usual store, since it gives transactions, indexes and conditional updates:

```sql
CREATE TABLE jobs (
  id            BIGINT PRIMARY KEY,
  type          TEXT NOT NULL,             -- which handler runs it
  payload       JSONB NOT NULL,
  schedule      TEXT,                      -- cron expression, NULL for one-off
  time_zone     TEXT,
  next_run_at   TIMESTAMPTZ NOT NULL,
  priority      SMALLINT NOT NULL DEFAULT 5,
  tenant_id     BIGINT,
  status        TEXT NOT NULL,             -- scheduled | running | succeeded | failed | dead
  attempts      INT NOT NULL DEFAULT 0,
  max_attempts  INT NOT NULL DEFAULT 5,
  lease_owner   TEXT,
  lease_until   TIMESTAMPTZ,
  lease_token   BIGINT NOT NULL DEFAULT 0,  -- fencing token, incremented on every claim
  idempotency_key TEXT UNIQUE
);
CREATE INDEX jobs_due ON jobs (priority, next_run_at) WHERE status = 'scheduled';
```

Run history (each attempt's start, end, outcome and error) goes in a separate table, so the jobs table stays small and hot.

### Finding due jobs efficiently

The core query is "which jobs are due now?" Scanning the whole jobs table every second costs time proportional to all jobs, including the millions scheduled for next month, and gets slower as the table grows. Instead:

- **An index on `(priority, next_run_at)`** (partial, covering only scheduled jobs): for each priority level, the query `WHERE status = 'scheduled' AND priority = $p AND next_run_at <= now() ORDER BY next_run_at LIMIT 100` reads only the due jobs at the front of that priority's slice of the index. With a handful of priority levels, the scheduler queries them highest first. (Ordering by `priority, next_run_at` without fixing the priority would make the database walk every future job of a higher priority before reaching due jobs of a lower one.)
- **Time-bucketed storage:** at very large scale, partition jobs by time bucket (one partition or key range per minute), so the scheduler reads the current bucket only. Cassandra- or DynamoDB-based schedulers commonly do this, with a shard ID inside each bucket to spread load.
- **A two-tier design:** jobs due far in the future stay in the database; a loader moves jobs due in the next few minutes into a fast structure such as a Redis sorted set scored by run time, or a delay queue, from which they're dispatched precisely.
- **Polling interval vs precision:** polling every second gives about one second of precision; jobs rarely need better. Add small random jitter to recurring schedules so millions of "midnight" jobs don't all fire in the same second.

### Leasing jobs to workers

When several scheduler or worker instances poll for due jobs, each job must go to only one of them. Options:

**Row locks with SKIP LOCKED (Postgres, MySQL 8):** each worker claims a batch inside a transaction; rows locked by other workers are skipped instead of waited on, so workers don't block each other or double-claim.

```typescript
// Claim up to batchSize due jobs of one priority level. Each claim bumps lease_token,
// which the worker must present on every heartbeat and on completion.
async function claimDueJobs(workerId: string, priority: number, batchSize: number, leaseSeconds: number): Promise<Job[]> {
  const { rows } = await db.query(
    `UPDATE jobs SET status = 'running', lease_owner = $1,
            lease_until = now() + make_interval(secs => $4),
            lease_token = lease_token + 1, attempts = attempts + 1
     WHERE id IN (
       SELECT id FROM jobs
       WHERE status = 'scheduled' AND priority = $2 AND next_run_at <= now()
       ORDER BY next_run_at
       LIMIT $3
       FOR UPDATE SKIP LOCKED
     )
     RETURNING *`,
    [workerId, priority, batchSize, leaseSeconds],
  );
  return rows;
}

// Heartbeat and completion succeed only for the current lease holder.
async function heartbeat(jobId: string, token: number, leaseSeconds: number): Promise<boolean> {
  const { rowCount } = await db.query(
    `UPDATE jobs SET lease_until = now() + make_interval(secs => $3)
     WHERE id = $1 AND status = 'running' AND lease_token = $2`,
    [jobId, token, leaseSeconds],
  );
  return rowCount === 1; // false: the lease was lost, so stop working on this job
}

async function completeJob(jobId: string, token: number): Promise<boolean> {
  const { rowCount } = await db.query(
    `UPDATE jobs SET status = 'succeeded', lease_owner = NULL, lease_until = NULL
     WHERE id = $1 AND status = 'running' AND lease_token = $2`,
    [jobId, token],
  );
  return rowCount === 1; // false: another worker holds a newer lease; discard this result
}
```

**Conditional update (compare-and-set):** `UPDATE jobs SET status='running', lease_owner=$me, lease_until=... WHERE id=$id AND status='scheduled'`; only the worker whose update affects a row owns it. Works in any database, including DynamoDB with condition expressions.

**Dispatcher plus queue:** one or more scheduler instances find due jobs and publish them to a message queue (5.11); workers consume from the queue. The scheduler must still avoid publishing the same job twice, by atomically marking it `queued` before or while publishing (an outbox, 8.9, avoids losing jobs between the two steps).

Whichever way, the claim is a **lease**: ownership with an expiry, not forever. If the worker dies, the lease expires and another worker can claim the job.

### At-least-once execution

A worker can crash after doing a job's work but before marking it complete; the lease then expires and another worker runs it again. Or the network can fail the "complete" call after the work succeeded. Exactly-once execution isn't achievable for the same reasons as exactly-once delivery (5.11), so the scheduler guarantees **at least once**, and job handlers must be **idempotent**: check whether the email for this reminder ID was already sent, upsert rather than insert, pass an idempotency key to the payment provider (7.6).

### Retries and backoff

When a job fails, record the error and reschedule it: `next_run_at = now() + backoff(attempts)` with exponential backoff and jitter (30 s, 1 min, 2 min, 4 min...), up to `max_attempts`, after which it's marked `dead` and alerted on, like a dead-letter queue. Distinguish errors: a timeout from a dependency should be retried; invalid input should fail immediately without retries.

### Priorities and fairness

- **Priorities:** claim from each priority level in turn, highest first (as `claimDueJobs` does), or keep separate queues per priority with workers that prefer higher ones. Watch for starvation: if high-priority work never runs out, low-priority jobs never run; reserve some capacity or age priorities upward over time.
- **Fairness between tenants:** one tenant scheduling a million jobs shouldn't delay everyone else's. Limit concurrent jobs per tenant, round-robin between tenants' queues, or give each tenant a share of worker capacity (rate limiting, 5.13).
- **Isolation by job type:** slow or resource-heavy job types get their own worker pools, so a backlog of reports doesn't delay password-reset emails.

### Heartbeats for long jobs

A lease must be long enough for the job to finish, but a fixed long lease means a crashed worker's job sits unclaimed for that long. The fix is a short lease (say 30–60 seconds) renewed by **heartbeats**: while working, the worker extends `lease_until` every few seconds. If it dies, heartbeats stop, the lease expires soon after, and another worker takes over.

Without heartbeats you get one of two failures: a lease longer than any job means a crashed worker's job waits a long time to be retried (effectively lost for that period); a lease shorter than some jobs means a slow but healthy worker's job is claimed by a second worker and runs twice, concurrently.

Heartbeats alone don't fully prevent double execution: a worker paused by a long garbage-collection pause or a network partition can miss its heartbeats, lose the lease, then wake up and keep working, unaware. Defenses: the worker checks it still holds the lease before committing results, and writes that matter carry a **fencing token** (the job's `lease_token`, which every claim increments) that the jobs table and downstream stores check, rejecting writes from an older lease holder (7.5).

```mermaid
sequenceDiagram
  participant W1 as Worker 1
  participant DB as Jobs table
  participant W2 as Worker 2
  W1->>DB: claim job 42 (lease 30 s, token 7)
  loop every 10 s
    W1->>DB: heartbeat: extend lease
  end
  Note over W1: long GC pause, heartbeats stop
  Note over DB: lease expires
  W2->>DB: claim job 42 (lease 30 s, token 8)
  W1->>DB: complete job 42 with token 7
  DB-->>W1: rejected: lease token is 8
```

### Scaling without firing a job twice

- **Schedulers:** run several instances for availability. Either all of them poll and claim with `SKIP LOCKED` or conditional updates (safe, since each job can only be claimed once), or they split the work by shard (each instance owns a subset of job ID hashes or time-bucket shards, assigned through a coordination service), or one is elected leader to dispatch while others stand by (7.4). Leader election alone isn't enough if a deposed leader can still dispatch; the claim itself must be atomic or fenced.
- **Workers:** stateless; add more to process more jobs; scale on queue depth or the age of the oldest due job.
- **The jobs store:** partition by job ID or time bucket when one database can't handle the claim and update rate; keep completed jobs out of the hot table.
- **Recurring jobs:** generate the next occurrence atomically with completing the current one (in the same transaction), so a crash can't create two next runs or none.

**Check yourself:** A recurring job's worker finishes the run, inserts the next occurrence, then crashes before marking the current run complete. The lease expires and another worker reruns it. What goes wrong, and how does doing both updates in one transaction fix it?

## Design Walkthrough (RESHADED)

### Requirements

- **Functional:** create one-off jobs (run at time T) and recurring jobs (cron expression with time zone); cancel and update jobs; run each job's handler on a worker; retry failures with backoff; show job status and history.
- **Non-functional:** jobs start within a few seconds of their due time; no job lost when any component fails; each run executes at least once and, outside rare failure cases, exactly once; scales to 100 million scheduled jobs and 10,000 job starts per second at peak; highly available.
- **Out of scope:** multi-step workflows with dependencies between jobs (10.8 covers workflows), sub-second precision.

### Estimation

100 million scheduled jobs × about 1 KB per row ≈ 100 GB: fits one well-provisioned database, though the claim rate may not. 10,000 starts per second means 10,000 claims plus at least 10,000 completions (and heartbeats for long jobs) per second: 20,000–30,000 writes per second, which suggests partitioning the jobs table by job ID hash into, say, 8–16 shards, each handling about 625–1,250 claims and 1,250–3,750 writes per second in total, comfortably within a batched Postgres primary's range. Peaks concentrate at round times (midnight, the top of each hour), so jitter in recurring schedules matters as much as raw capacity.

### Storage schema

The `jobs` table above, partitioned by `hash(id)`, with the partial index on `(priority, next_run_at)`; a `job_runs` history table partitioned by time with short retention; and optionally a Redis sorted set per shard holding job IDs due in the next few minutes, scored by run time.

### High-level design

A job API writes jobs to the store. For each shard, scheduler instances poll the due index every second and claim batches with `FOR UPDATE SKIP LOCKED`, pushing claimed jobs onto per-priority ready queues (or workers claim directly from the table if a queue isn't needed). Workers pull from queues, run handlers, send heartbeats, and report success (marking complete and, for recurring jobs, inserting the next occurrence in the same transaction) or failure (rescheduling with backoff). A reaper resets jobs whose leases have expired.

```mermaid
graph LR
  C[Clients] --> API[Job API]
  API --> S1[(Shard 1)]
  API --> S2[(Shard 2)]
  SC1[Scheduler] -->|claim due| S1
  SC2[Scheduler] -->|claim due| S2
  SC1 --> RQ[[Ready queues by priority]]
  SC2 --> RQ
  RQ --> WK[Worker pools by job type]
  WK -->|heartbeat / complete / fail| S1
  WK -->|heartbeat / complete / fail| S2
  RP[Lease reaper] --> S1
  RP --> S2
```

### API design

```
POST   /jobs      { type, payload, runAt? | schedule + timeZone?, priority?, idempotencyKey? } -> { jobId }
DELETE /jobs/{id}
GET    /jobs/{id}            -> status, nextRunAt, attempts, lastError
GET    /jobs/{id}/runs       -> run history
```

`idempotencyKey` makes job creation safe to retry, so a client's retry doesn't schedule the same reminder twice.

### Detailed design

Claiming with `SKIP LOCKED` and a lease; heartbeats every 10 seconds on a 30-second lease; lease tokens checked on completion; exponential backoff with jitter on failure and a dead state after max attempts; next occurrence computed in the schedule's time zone and inserted in the same transaction as completing the current run; per-tenant concurrency limits; separate worker pools per job type.

### Evaluation

- **Worker crash:** heartbeats stop; the lease expires within 30 seconds; the reaper returns the job to `scheduled`; another worker reruns it (the handler is idempotent).
- **Scheduler crash:** other schedulers on the shard keep claiming; nothing is lost because claims are in the database.
- **Database shard failover:** claims pause for the failover; jobs due during it start late but aren't lost; leases granted just before may be reissued after, so idempotency and fencing matter.
- **Thundering herd at midnight:** jitter spreads recurring jobs; claiming in batches and scaling workers on due-job age handles the rest.
- **One tenant floods the system:** per-tenant concurrency limits keep others' jobs on time.

### Distinctive component

Leases with heartbeats and fencing: the mechanism that lets any worker die at any point without losing a job, while keeping duplicate runs rare and harmless.

## Trade-offs

- **Database polling vs a dedicated delay queue:** a database with an index on run time is simple, transactional and queryable (status, history, cancellation), but polling costs reads and precision is about the poll interval; a delay queue or sorted set is precise and cheap per job but harder to query, cancel and audit.
- **Short vs long leases:** short leases (with heartbeats) recover quickly from crashes but cost heartbeat writes; long leases need no heartbeats but delay recovery.
- **Claim from the table vs dispatch through a queue:** direct claiming has fewer moving parts; a queue adds buffering, per-type routing and existing retry tooling, but needs care not to lose or duplicate jobs between table and queue.
- **Strict schedules vs coalescing missed runs:** running every missed occurrence is correct for billing-like jobs but floods the system after an outage; coalescing is gentler but skips work.

## Numbers to Know

- Typical polling interval: 1 second, giving about 1 second of start latency.
- Typical lease: 30–60 seconds with heartbeats every 5–15 seconds.
- A single Postgres instance: thousands of `SKIP LOCKED` claims per second with batching; beyond that, shard the jobs table.
- Cron precision: one minute; most distributed schedulers: about one second.
- Peak skew: a large share of recurring jobs are scheduled at round times, so the peak per second can be 10–100x the average without jitter.

## Gotchas

- Two scheduler instances firing the same job: running cron, or a naive "find due jobs and run them" loop, on several instances for redundancy runs every job on every instance. Claim jobs atomically (`SKIP LOCKED`, conditional updates) or partition jobs between schedulers.
- Scanning the whole jobs table every second: cost grows with every job ever scheduled, not just the ones due now. Index on `(priority, next_run_at)` (partial on scheduled jobs), or bucket jobs by time.
- No heartbeat, so a dead worker's job is lost or a slow one runs twice: a lease shorter than the job lets a second worker take it while the first is still running; a lease much longer than needed delays recovery after a crash. Use short leases with heartbeats, check the lease before committing, and fence writes.
- Non-idempotent handlers, which turn the unavoidable occasional rerun into a double charge or a duplicate email.
- Recurring schedules stored in UTC without a time zone, so "9:00 local time" drifts by an hour twice a year.
- Every customer's "daily" job at exactly midnight, creating a huge spike each night.

**Check yourself:** Your lease is 5 minutes with no heartbeat, and most jobs take 1 minute but a few take 8. What happens to those few jobs, and what happens when a worker crashes mid-job?

## Interview Questions

**Q (High): You run the scheduler on three instances for availability. How do you make sure each job runs once, not three times?**

Answer: Make claiming atomic, so only one instance can take each due job. With a relational store, every instance runs `SELECT ... FOR UPDATE SKIP LOCKED` on due jobs inside a transaction that marks them running with a lease: rows locked by another instance are skipped, so each job is claimed once. Without row locks, use a conditional update (`SET status='running' WHERE id=? AND status='scheduled'`) and treat zero affected rows as "someone else has it". Alternatively, partition jobs between instances by shard, with assignments managed through a coordination service. Leader election can work too, but the dispatch itself must still be atomic or fenced, because a deposed leader may not know it's been replaced.

The trap: two scheduler instances firing the same job, because each one independently reads "due jobs" and runs them.

**Q (High): How does the scheduler find the jobs that are due without slowing down as the table grows?**

Answer: Never scan the table. Keep an index on the due time, ideally a partial index covering only scheduled jobs, and query the front of it per priority level: `WHERE status='scheduled' AND priority=$p AND next_run_at <= now() ORDER BY next_run_at LIMIT 100`, with the index on `(priority, next_run_at)`. The cost is proportional to the number of due jobs, not the total. At larger scale, bucket jobs by time (a partition or key range per minute) so the scheduler reads only the current bucket, or move jobs due in the next few minutes into a sorted set in Redis scored by run time. Keep completed jobs and history out of the hot table so the index stays small.

The trap: scanning the whole jobs table every second. It works with ten thousand jobs and collapses at a hundred million, most of which are due next month.

**Q (High): A worker is running a 20-minute job and crashes halfway. What happens to the job, and how should the design handle it?**

Answer: The worker held a lease on the job. With short leases renewed by heartbeats (say 30 seconds, renewed every 10), the heartbeats stop when the worker crashes, the lease expires within 30 seconds, and the job returns to the scheduled state (the lease reaper resets running jobs whose `lease_until` has passed), where another worker claims it and runs it again from the start, or from a checkpoint if the job saves progress. Because the first run may have done part of the work, the handler must be idempotent or resumable. Without heartbeats, a lease long enough for 20-minute jobs would leave the job stuck for that long after a crash, and a shorter one would hand a still-running job to a second worker.

The trap: no heartbeat, so a dead worker's job is lost or a slow one runs twice. The lease length alone can't serve both crashed and slow workers.

**Q (Medium): The scheduler was down from 8:00 to 11:00. What should happen to an hourly cache-refresh job and an hourly usage-billing job when it comes back?**

Answer: Make it a per-job policy rather than one global behavior. The cache refresh only cares about the latest state, so coalesce: run once now and continue on schedule, skipping the missed 9:00 and 10:00 runs. Billing needs every period accounted for, so run each missed occurrence, but pass the period it covers (`8:00–9:00`, not "now") so each run computes the right window and is idempotent by period, and let the catch-up runs go through at a limited rate rather than all at once. Store the policy with the schedule (`misfire: coalesce | run_all | skip`), and compute missed occurrences from the last successful run time, not from wall-clock "now", so a long outage doesn't silently drop periods.

The trap: "on recovery, fire every overdue occurrence immediately". After a long outage that floods workers and downstreams with thousands of runs at once, and most of them are redundant.

**Q (Medium): How do you handle recurring jobs across time zones and daylight saving changes?**

Answer: Store each schedule with its time zone, such as `0 9 * * *` in `America/New_York`, and compute each next run in that zone, converting to UTC only for `next_run_at`. That keeps "9:00 local" correct across daylight saving transitions. Decide the edge cases explicitly: on spring-forward days, a 2:30 run doesn't exist (run at 3:00, or skip); on fall-back days, 1:30 happens twice (run once). Compute the next occurrence when completing the current one, in the same transaction, so there's always exactly one next run.

The trap: converting the schedule to a fixed UTC time when it's created. Twice a year every job runs an hour off, and users notice.

**Q (Medium): Millions of users schedule daily reports for midnight. What problem does that cause, and what do you do?**

Answer: A thundering herd: the average rate is modest, but at 00:00:00 millions of jobs become due in the same second, overwhelming the claim queries, the workers and any downstream services the jobs call. Spread them: add a stable random offset per job (within a window the product allows, such as midnight to 1 a.m.), or let users pick a time and default to a spread; let workers process a backlog at a controlled rate, scaling on the age of the oldest due job; and limit concurrency per downstream dependency so the herd doesn't pass straight through to it.

The trap: sizing for the average rate. Scheduled work concentrates at round times, so the peak can be 100 times the average.

**Q (Medium): One tenant schedules two million jobs at once. How do you stop that from delaying everyone else's jobs?**

Answer: Add fairness. Limit how many jobs per tenant can be running or queued at once, so the large tenant's jobs wait in their own backlog rather than filling the shared queue. Claim in a way that round-robins across tenants (or weighted by plan) instead of strictly by due time. Separate worker pools or queues by job type and priority, so bulk work doesn't block latency-sensitive jobs like password-reset emails. Monitor lag per tenant, not only overall.

The trap: one global FIFO queue ordered by due time, where whoever schedules the most jobs gets most of the capacity.

**Q (Low): Would you build your own scheduler or use an existing one?**

Answer: Usually use an existing one, unless scheduling is the product. For a single application, a database-backed job library (such as one built on Postgres `SKIP LOCKED`), a managed scheduler (cloud scheduler services, EventBridge Scheduler) or a queue with delayed delivery covers most needs. For multi-step workflows with retries and state, a workflow engine such as Temporal handles leases, heartbeats, retries and history already (10.8). Building a custom one makes sense at very large scale or with unusual requirements, and the work is mostly in the failure handling described above, not the scheduling.

The trap: underestimating it as "a cron loop over a table". The hard parts are crash recovery, duplicate prevention and fairness.

## Self-Assessment

- [ ] Explain the differences between one-off and recurring jobs, including time zones, missed runs and overlap.
- [ ] Design a jobs table and query that finds due jobs without scanning.
- [ ] Explain how workers claim jobs with leases, and why the claim must be atomic.
- [ ] Explain heartbeats and fencing, and what fails without them.
- [ ] Design retries, priorities and per-tenant fairness.
- [ ] Walk through the scheduler design in RESHADED order.

## Links

- **Builds on:** [5.11 Message queue](11-message-queue.md)
- **Deeper in:** [7.5 Distributed locks](../phase-07-distributed-systems/05-distributed-locks.md), [10.8 Long-running and multi-step jobs](../phase-10-scaling-patterns/08-long-running-jobs.md), [7.4 Consensus and leader election](../phase-07-distributed-systems/04-consensus-and-leader-election.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md)
- **Used in:** [11.11 Notification system](../phase-11-design-problems/11-notification-system.md), [11.27 Online auction](../phase-11-design-problems/27-online-auction.md), [11.30 Google Calendar](../phase-11-design-problems/30-google-calendar.md)
- **Next:** [5.18 Sharded counters](18-sharded-counters.md)
