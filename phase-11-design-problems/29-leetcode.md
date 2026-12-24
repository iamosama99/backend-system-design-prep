# 11.29 LeetCode

## Quick Reference

| | |
|---|---|
| Core problem | Run code written by strangers, in a dozen languages, against hidden test cases, safely and fairly, for millions of submissions a day, with spikes of thousands a second when a contest starts, and rank contestants live |
| Isolation | Submissions run on a **separate judge fleet**, never on API servers, inside a **sandbox**: a gVisor container or a Firecracker microVM per submission, with no network, a read-only filesystem, an unprivileged user and a syscall filter |
| Limits | Every run has **CPU time, wall-clock time, memory, process count, file size and output size limits** enforced by the kernel (cgroups, rlimits), and the whole sandbox is killed and discarded afterwards |
| Flow | Submit → store submission → **enqueue** → return `202` with an ID. Judge workers pull jobs (with leases), compile, run each test case, compare outputs and write the verdict. Results reach the browser over SSE or polling |
| Contest spikes | Scheduled, so **pre-scale** workers and pre-warm sandboxes; separate queues so contest submissions come first; per-user rate limits; show estimated wait instead of failing |
| Leaderboard | A Redis sorted set per contest, score = solved count and penalty time encoded together, updated on each accepted verdict from durable per-user scores, rebuildable after rejudges (11.18) |
| Biggest traps | Running submissions on the API servers; no limits on CPU, memory, time or network; judging inside the request |

## What's Being Tested

LeetCode looks like a CRUD app with a "submit" button, but the button runs hostile code. The interviewer wants to see:

- **Security thinking:** untrusted code is an attacker with a shell. Where it runs, what it can reach and what stops it from escaping are the core of the design (9.4).
- **Isolation technology choices:** why plain containers share too much, and what gVisor and Firecracker add, at what cost.
- **Asynchronous job processing** (5.11, 10.8): queues, workers, leases, retries, priorities and result delivery, instead of a long HTTP request.
- **Capacity planning for predictable spikes:** a contest is a scheduled flash crowd.
- **Fairness:** runtime measurements that don't depend on which machine or neighbour a submission got, and a contest ranking that's correct and rebuildable (11.18).

## Try It First

Attempt this in 45 minutes before reading on: design an online judge with 3,000 problems and 20 million users. Users submit solutions in 15 languages and get a verdict (accepted, wrong answer, time limit exceeded...) within a few seconds. Weekly contests have 50,000 participants, most submitting in the first and last minutes, and show a live leaderboard. Assume some users will deliberately submit malicious code.

## Requirements

### Functional

- Browse problems; write code in an editor; "Run" against sample or custom input; "Submit" against hidden tests.
- Verdicts: Accepted, Wrong Answer (with the first failing case for non-contest problems), Time Limit Exceeded, Memory Limit Exceeded, Runtime Error, Compile Error; runtime and memory with percentiles.
- Contests: timed, with registration, problems revealed at the start, scoring by problems solved and penalty time, and a live leaderboard.
- Submission history per user and problem.

### Non-functional

- 5 million submissions/day normally; contests at up to about 1,000 submissions/s at peak.
- Verdict typically within 5 seconds of submitting (longer during contest peaks, with an honest estimate).
- **Untrusted code must never affect the platform, other users' submissions, or anything outside its sandbox.**
- Consistent runtime measurement: the same code gets the same verdict on resubmission.
- The leaderboard updates within seconds of an accepted verdict.

### Out of scope

- Discussion forums, editorials and courses.
- Mock interviews and video.
- Problem authoring tools (beyond test data versioning).

## Estimation

**Normal load.**

- 5M submissions/day ≈ 60/s on average, peaks around **200/s**. "Run" requests against sample or custom input are about as frequent again (another 200/s at peak), but run only a few cases: about 0.5 CPU-seconds each, including compilation.
- A submission runs about 50–100 test cases. Typical total CPU time: about **1–2 seconds** (compiled languages faster, interpreted slower), plus compilation (up to a few seconds for C++, Java and Rust).
- **The tail matters more than the average.** A judge stops at the first failing test, but a slow solution that *passes* (or fails only on the last case) can run close to the limit on every test: 100 tests × 2 s ≈ **200 CPU-seconds**, a hundred times the typical job. If 1% of submissions are like that, they add about 2 CPU-seconds to the average on their own. Plan with about **4 CPU-seconds per submission** and cap each submission's total CPU time (say 60–120 s across all tests) so one job can't hold a core for minutes.
- At normal peaks: 200/s × 4 + 200/s × 0.5 ≈ **900 cores busy**.

**Contest load.**

- 50,000 participants × about 10 runs and submissions each over 90 minutes ≈ 500,000 jobs; 90/s on average.
- Bursts: in the first minutes, everyone submits the easy problem; in the last minutes, everyone submits final attempts: 5–10× the average, about **1,000 jobs/s**.
- Contest jobs skew towards slow attempts (brute force that times out late), so use the same 4 CPU-seconds: 1,000/s × 4 ≈ **4,000 cores** for the peak minutes, plus normal traffic throttled to about half: roughly **4,500 cores**, 5× the normal peak.
- With one dedicated core and a 256 MB limit plus about 100 MB of overhead per sandbox, 4,500 sandboxes need about 1.6 TB of RAM: about **70 hosts with 64 cores**. That's the number to pre-scale to before a contest.

**Sandbox overhead.**

- A fresh gVisor container starts in roughly 100–300 ms; a Firecracker microVM boots in about 125 ms, or faster when restored from a snapshot. Pre-warmed pools hide this.
- Memory per sandbox: the submission's limit (256 MB) plus overhead.

**Storage.**

- Submissions: 5M/day × about 2 KB of code ≈ 10 GB/day, about 3.6 TB/year, in a blob store or a database text column; metadata in rows.
- Test data: 3,000 problems × up to tens of MB ≈ tens of GB, versioned in a blob store and cached on every judge.

**Leaderboard.** 50,000 participants per contest: a sorted set of a few MB. Trivial for Redis; the interest is in correct scoring and rejudges, not scale.

## Storage Schema

**Problems and tests:**

| Table | Columns |
|---|---|
| `problems` | `problem_id`, `slug`, `title`, `statement_ref`, `difficulty`, `time_limit_ms`, `memory_limit_mb`, `checker` (exact, float tolerance, special checker program), `test_set_version`, `visibility` |
| `test_sets` | `(problem_id, version)`, `blob_key`, `content_hash`, `num_cases`, `created_by`, `created_at` |

**Submissions:**

| Column | Notes |
|---|---|
| `submission_id`, `user_id`, `problem_id`, `contest_id` (nullable) | |
| `language`, `language_version`, `code_ref` | code in a blob store or a text column |
| `kind` | `run` (sample or custom input) or `submit` |
| `status` | `queued`, `compiling`, `running`, `done`, `system_error` |
| `verdict`, `failed_case`, `runtime_ms`, `memory_kb` | the result |
| `test_set_version` | the tests it was judged against (for rejudges) |
| `attempt`, `lease_owner`, `lease_until` | worker leasing (10.8) |
| `created_at`, `judged_at` | |

**Contests:**

| Table | Columns |
|---|---|
| `contests` | `contest_id`, `start_at`, `end_at`, `problems` (with points), `penalty_per_wrong_s`, `freeze_at` |
| `contest_registrations` | `(contest_id, user_id)`, `registered_at` |
| `contest_scores` | `(contest_id, user_id)`, `solved`, `penalty_s`, `per_problem` (attempts before AC, solved_at), `version` |

**Redis:** `lb:contest:{id}` sorted set; queue backlog metrics; per-user rate-limit buckets.

**Queues:** separate queues by priority and language family: `judge.contest`, `judge.submit`, `judge.run`.

## High-Level Design

```mermaid
graph LR
  U[Users] --> CDN[CDN: problem pages, editor assets]
  U --> API[API servers<br/>no code execution]
  API --> DB[(Problems, submissions,<br/>contest scores)]
  API --> RL[(Rate limits)]
  API -->|enqueue| Q[[Queues<br/>contest / submit / run]]
  Q --> W[Judge workers<br/>isolated network]
  W --> SB[Sandboxes<br/>gVisor or Firecracker<br/>no network, limits]
  W --> TC[(Test data cache<br/>by version)]
  TC --> BLOB[(Blob store:<br/>test sets, code)]
  W -->|verdict| RAPI[Results API<br/>narrow, authenticated]
  RAPI --> DB
  RAPI -->|event| K[[Results topic]]
  K --> PUSH[Result push<br/>SSE / WebSocket]
  PUSH --> U
  K --> SCORE[Contest scorer]
  SCORE --> DB
  SCORE --> LB[(Redis leaderboard)]
  U --> LBAPI[Leaderboard API] --> LB
  AS[Scheduled autoscaler] --> W
```

- **API servers** handle pages, accounts and submissions, but never execute code. A submission is stored and enqueued, and the API returns immediately.
- **Judge workers** run on a separate fleet in an isolated network segment with no access to databases or internal services except a narrow results API and the test data cache. Each submission runs in a fresh sandbox.
- **Results** are written back through a narrow results API (the only internal endpoint workers can reach), which updates the database and publishes events: to the user's browser and, for contest submissions, to the scorer, which updates durable scores and the leaderboard.
- **An autoscaler** grows the judge fleet ahead of scheduled contests.

## API Design

```
POST /v1/problems/{slug}/submissions
  headers: Idempotency-Key: ...
  body: { "language": "cpp17", "code": "...", "kind": "submit", "contest_id": "weekly-412" }
  202: { "submission_id": "s_9f2", "status": "queued", "estimated_wait_s": 3,
         "status_url": "/v1/submissions/s_9f2", "events_url": "/v1/submissions/s_9f2/events" }
  429: { "error": "rate_limited", "retry_after_s": 5 }

POST /v1/problems/{slug}/run     { "language": "...", "code": "...", "input": "..." }   (custom input)

GET  /v1/submissions/{id}
  200: { "status": "done", "verdict": "accepted", "runtime_ms": 48, "runtime_percentile": 91.2,
         "memory_kb": 10240 }
  200: { "status": "running", "progress": { "passed": 31, "total": 85 } }
  Retry-After: 1

GET  /v1/submissions/{id}/events      (SSE: status changes until done)

GET  /v1/contests/{id}/leaderboard?page=1
GET  /v1/contests/{id}/leaderboard/me
```

- The submit call returns `202 Accepted` with a status URL (10.8); judging happens elsewhere.
- Progress ("31 of 85 tests passed") is useful feedback during long judgments and costs little.
- During contests, failing-case details are hidden, and the rate limit is stricter.

## Detailed Design

### Why not run code on the API servers

The simplest version: the API receives the code, writes it to a temp file, runs `g++` and the binary, and returns the verdict. Every user who submits then has code execution on the machines that hold:

- **Secrets:** database credentials, API keys and session-signing keys in environment variables and config files, readable by any process the server spawns.
- **Network access:** to the database, caches, internal admin services and the cloud metadata endpoint, which can hand out cloud credentials.
- **Everyone else's requests:** a submission that allocates all memory, forks endlessly or spins every core takes down the API for all users.
- **The filesystem:** other users' submissions, logs and the application code.

And some users will try: reading `/proc`, scanning the network, mining cryptocurrency, attacking other sites from your IP addresses. Running untrusted code on API servers turns every one of those attempts into a breach. Code execution belongs on a separate fleet built to contain it, with nothing worth stealing.

### Running untrusted code safely

Defence in depth: each layer assumes the one inside it might fail.

**Layer 1: a separate, expendable fleet.**

- Judge workers run on their own machines (or node pool) in an isolated network segment.
- They hold **no secrets** beyond a narrowly scoped credential to fetch test data and post results.
- **No route** to databases, caches, internal services or the cloud metadata endpoint. Egress from sandboxes is blocked entirely.
- Hosts are rebuilt regularly from images, so anything that does escape doesn't persist.

**Layer 2: a strong sandbox per submission.** Ordinary containers (Docker with default settings) share the host's kernel: every system call from the submission goes straight to the real kernel, so a single kernel vulnerability can become a host escape. For hostile code, add a boundary:

| Option | How it isolates | Cost |
|---|---|---|
| Plain container (namespaces, cgroups, seccomp) | Shared host kernel, filtered syscalls | Fastest start; weakest boundary |
| **gVisor** | A user-space kernel intercepts the submission's syscalls and implements them itself; only a small, hardened set reaches the host kernel | Some syscall-heavy overhead (I/O); starts like a container |
| **Firecracker microVM** | A minimal virtual machine with its own guest kernel; the boundary is hardware virtualisation | ~125 ms boot (faster from snapshots), some memory per VM; strongest boundary |

Either gVisor or Firecracker is a sound choice; both are used for running untrusted code at large scale. Firecracker gives the strongest isolation; gVisor is lighter to operate on container infrastructure. A **pre-warmed pool** of sandboxes per language hides the start-up cost, and each sandbox is used for exactly one submission and then destroyed.

**Layer 3: inside the sandbox.**

- **No network:** an empty network namespace, so there's no interface to connect from.
- **Unprivileged user,** all Linux capabilities dropped, `no_new_privs` set.
- **Seccomp filter** allowing only the system calls a normal program needs (read, write, mmap, exit...), blocking things like `ptrace`, `mount` and raw sockets.
- **Read-only root filesystem** with the language toolchain; a small `tmpfs` for the working directory.

### Resource limits

Isolation stops escapes; limits stop a submission from eating the machine. Every limit is enforced by the kernel, not by the submission's cooperation:

| Resource | Limit (example) | Mechanism | Verdict |
|---|---|---|---|
| CPU time | problem's limit, e.g. 2 s per test | rlimit `CPU` and cgroup CPU accounting | Time Limit Exceeded |
| Wall-clock time | CPU limit × 2–3 | supervisor kills the sandbox | Time Limit Exceeded (catches sleeping or blocked programs) |
| CPU cores | 1 dedicated core | cgroup `cpu.max` / cpuset | |
| Memory | problem's limit, e.g. 256 MB | cgroup `memory.max`, swap off | Memory Limit Exceeded |
| Processes and threads | e.g. 32 (more for JVMs) | cgroup `pids.max` | Runtime Error (stops fork bombs) |
| File size written | e.g. 16 MB | rlimit `FSIZE`, small `tmpfs` | Runtime Error |
| Output size | e.g. 64 MB to stdout | supervisor truncates and kills | Output Limit Exceeded |
| Open files | e.g. 64 | rlimit `NOFILE` | |
| Network | none | no interface at all | |

```typescript
// Judge worker: run one test case inside an already-created, single-use sandbox.
export async function runTest(sb: Sandbox, bin: string, test: TestCase, p: ProblemLimits): Promise<TestResult> {
  const run = await sb.exec({
    argv: [bin],
    stdin: test.inputPath,
    user: "nobody",
    cwd: "/work",                                    // tmpfs, size-limited
    limits: {
      cpuMs: p.timeLimitMs,
      wallMs: p.timeLimitMs * 3,
      memoryBytes: p.memoryLimitMb * 1024 * 1024,
      pids: 32,
      fileSizeBytes: 16 << 20,
      stdoutBytes: 64 << 20,
    },
    network: "none",
  });

  if (run.killedBy === "cpu" || run.killedBy === "wall") return { verdict: "TLE", cpuMs: run.cpuMs };
  if (run.killedBy === "memory") return { verdict: "MLE", memoryKb: run.peakMemoryKb };
  if (run.killedBy === "output") return { verdict: "OLE" };
  if (run.exitCode !== 0 || run.signal) return { verdict: "RE", detail: run.signal ?? `exit ${run.exitCode}` };

  const ok = await check(p.checker, test, run.stdoutPath);          // exact, tolerance, or special checker (also sandboxed)
  return { verdict: ok ? "PASS" : "WA", cpuMs: run.cpuMs, memoryKb: run.peakMemoryKb };
}

export async function judge(job: Job): Promise<Verdict> {
  const sb = await pool.acquire(job.language);                      // fresh, pre-warmed, single use
  try {
    const compiled = await compile(sb, job);                        // compile also has time and memory limits
    if (!compiled.ok) return { verdict: "CE", message: compiled.stderr.slice(0, 4096) };
    const tests = await testCache.get(job.problemId, job.testSetVersion);
    let maxCpu = 0, maxMem = 0, totalCpu = 0;
    for (const [i, t] of tests.entries()) {
      const r = await runTest(sb, compiled.binary, t, job.limits);
      if (r.verdict !== "PASS") return { verdict: r.verdict, failedCase: i, cpuMs: r.cpuMs };
      maxCpu = Math.max(maxCpu, r.cpuMs ?? 0); maxMem = Math.max(maxMem, r.memoryKb ?? 0);
      totalCpu += r.cpuMs ?? 0;
      if (totalCpu > job.limits.totalCpuMs) return { verdict: "TLE", failedCase: i, cpuMs: totalCpu };   // cap per submission
      await sb.resetWorkDir();                                       // nothing written by one test survives to the next
      await job.reportProgress(i + 1, tests.length);
    }
    return { verdict: "AC", runtimeMs: maxCpu, memoryKb: maxMem };
  } finally {
    await sb.destroy();                                              // never reused
  }
}
```

- **The whole sandbox is killed** on any limit, not just the main process, so child processes can't linger.
- **Special checkers** (for problems with many valid answers) are trusted problem-setter code, but they read untrusted output, so they run sandboxed too.
- **Compilation is untrusted** as well: compilers can be made to loop or allocate (template metaprogramming, huge `constexpr`), so compiles have their own time and memory limits.
- Limits differ per language (a JVM needs more memory and threads); time limits are often scaled per language, or measured against reference solutions in each language.

### The submission queue and workers

**Why not judge inside the request.** Judging takes seconds: compile, then run up to 100 tests with a 2-second limit each. Holding the HTTP request open for that:

- Ties up an API worker or connection per submission. A contest spike of 1,000 submissions a second at 5 seconds each is 5,000 requests open at once, starving every other page.
- Fails badly: if the API server restarts, the client gets an error and resubmits, judging twice; load balancer and browser timeouts cut long judgments off.
- Gives no control over **priority** or **fairness**: whoever's request arrives runs.
- Puts execution next to the API, which the previous section already ruled out.

**The asynchronous flow (10.8):**

1. The API validates the request (language allowed, code size limit, contest open, rate limit), stores the submission as `queued`, and publishes a job to the right queue (5.11). It returns `202` with the submission ID.
2. A judge worker takes the job, **leases** the submission (`status = running`, `lease_until = now + 30 s`), and renews the lease with heartbeats while judging.
3. It writes the verdict with a conditional update (`WHERE submission_id = ? AND lease_owner = me AND status = 'running'`), acknowledges the queue message, and publishes a result event.
4. The browser receives the result over SSE (or polls the status URL with `Retry-After`).

**Queues and priorities.**

- Separate queues: `contest` (highest), `submit`, then `run` (sample tests and custom input). Workers prefer higher-priority queues but reserve some capacity for lower ones so they don't starve.
- **Per-language pools:** workers host pre-warmed sandboxes for groups of languages; jobs route to a pool that has the toolchain.
- **Per-user fairness:** rate limits at the API (say, one submission every 5 seconds, and a cap on queued submissions per user) keep one user from filling the queue (9.4).

**Failures.**

- **Worker crash:** the lease expires; the submission is re-queued with `attempt + 1`. Judging is deterministic (same code, same tests), so running it again is safe.
- **Infrastructure errors** (a sandbox fails to start, the test cache is unavailable) produce `system_error` and a retry, never a user-facing Wrong Answer or Runtime Error. After a few attempts, the submission is parked in a dead-letter queue for investigation, and the user sees "judging failed, please resubmit".
- **Duplicate deliveries** from the queue are harmless: the conditional update accepts only the current lease holder's result.

**Test data.** Each problem's tests are versioned, stored in a blob store and identified by content hash. Workers cache them locally by version, so judging reads tests from local disk. Hidden tests never leave the judge fleet.

### Fair runtime measurement

Users compare runtimes, and Time Limit Exceeded verdicts must be consistent:

- **Measure CPU time,** not wall-clock time: CPU time doesn't count time spent waiting because a neighbour was busy.
- **Dedicated cores:** each sandbox gets a pinned core, and hosts aren't overcommitted. Noisy neighbours on the same core make timings vary.
- **Uniform hardware** per judge pool, so a submission's verdict doesn't depend on which machine it landed on.
- **Same sandbox type for the same problem:** gVisor adds overhead to system calls and I/O, so an I/O-heavy solution runs slower there than in a microVM. Time limits and runtime percentiles are calibrated per sandbox type, or every pool uses the same one.
- **Margins and reruns:** a submission that exceeds the limit by a small margin is rerun before the verdict is final, to rule out noise.
- **Percentiles** ("faster than 91%") compare against accepted submissions in the same language, computed in batch from recent results.

### Contest spikes

Contests are the hardest load, but they're **scheduled**, which makes them manageable:

- **Pre-scale.** Fifteen minutes before the start, the autoscaler grows the judge fleet to the expected peak (from past contests of similar size), and the sandbox pools pre-warm. Scaling reactively from queue depth is too slow when the spike arrives within seconds of the start.
- **Prioritise.** The contest queue gets dedicated capacity. Non-contest submissions and "Run" requests can be slowed (lower rate limits, longer waits) during the contest window.
- **Rate-limit per contestant:** a short cooldown between submissions, and a limit on queued submissions, stop contestants from flooding the queue with variants.
- **Degrade honestly.** If the queue grows, each submission's response includes an estimated wait computed from queue depth and throughput. Users accept a 20-second wait they can see far better than a spinner.
- **Problem reveal at the start.** Everyone loads the problem pages at the same second. Statements are pre-rendered and pushed to the CDN before the start, kept unreadable until the start time (released by switching a cached manifest or signed URLs at T). The origin isn't hit by 50,000 simultaneous page loads.
- **Load-test the path** with synthetic contests, because the first time it fails shouldn't be during a real one.

### The live contest leaderboard

The scoring rule: rank by problems solved (more is better), then by **penalty time** (less is better). Penalty is the sum, over solved problems, of the minutes from the contest start to the accepted submission, plus a fixed penalty (say 5 minutes) for each wrong submission before acceptance.

**Durable scores first** (11.18). When the scorer receives an accepted verdict for a contest submission, it updates `contest_scores` for that user in a transaction: if the problem wasn't already solved, mark it solved, record the time and attempts, and recompute `solved` and `penalty_s`. Wrong verdicts increment the problem's attempt count. Updates are keyed by submission ID, so a duplicate event changes nothing.

**Then the sorted set.** The scorer writes the user's **absolute** score to Redis:

```typescript
// Higher is better: more solved first, then lower penalty. Penalty fits comfortably under 10^7 seconds.
const PENALTY_RANGE = 10_000_000;
export const encodeScore = (solved: number, penaltyS: number) => solved * PENALTY_RANGE + (PENALTY_RANGE - 1 - penaltyS);

export async function onVerdict(ev: VerdictEvent): Promise<void> {
  if (!ev.contestId) return;
  const s = await db.tx(tx => applyVerdictToContestScore(tx, ev));          // idempotent by submission_id
  if (!s.changed) return;
  await redis.zadd(`lb:contest:${ev.contestId}`, encodeScore(s.solved, s.penaltyS), ev.userId);
}
```

- `ZREVRANGE` gives leaderboard pages; `ZREVRANK` gives a contestant's own rank. 50,000 entries is tiny.
- **Ties** (same solved and penalty) can be broken by the time of the last accepted submission, folded into the score or resolved in application code.
- Popular pages (the top 100) are cached for a few seconds; everyone wants to see the top.
- **Freezing:** some contests freeze the public leaderboard in the last hour for suspense; the sorted set keeps updating, but the public API serves a snapshot taken at freeze time.

**Rejudges.** If a problem's test data turns out to be wrong, the fixed test set gets a new version, and affected submissions are rejudged (queued at low priority, or high priority during a live contest). The scorer then **recomputes** each affected contestant's score from all their submissions, and the sorted set is **rebuilt** from `contest_scores`. Because Redis is a derived view of durable scores, rebuilding is a routine operation, not a crisis.

**After the contest:** plagiarism detection runs in batch (comparing normalised code across submissions for each problem, by token-sequence similarity), disqualified users are removed, final standings are written from `contest_scores`, and ratings are recalculated.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Code execution on API servers | Secret theft, internal network access, outages | Separate judge fleet with no secrets and no internal network routes |
| Sandbox escape | Host compromise | gVisor or Firecracker per submission; seccomp, no capabilities, read-only rootfs; hosts rebuilt regularly |
| Resource abuse | Infinite loops, fork bombs, memory hogs, huge output | Kernel-enforced CPU, wall, memory, pid, file and output limits; whole sandbox killed |
| Network abuse | Attacks or mining from your IPs | No network interface in sandboxes; blocked egress |
| Judging in the request | Exhausted API capacity, retries that judge twice | Queue and workers; `202` with status URL; SSE or polling |
| Contest spike | Long queues, failures | Pre-scaling, pre-warmed pools, priority queues, rate limits, wait estimates |
| Worker crash | Lost or stuck submissions | Leases with heartbeats, idempotent judging, system-error retries, dead-letter queue |
| Timing noise | Inconsistent verdicts | CPU time on dedicated cores, uniform hardware, reruns near the limit |
| Wrong test data | Wrong verdicts and rankings | Versioned test sets, rejudging, leaderboard rebuilt from durable scores |

## Distinctive Component

**The judge: a single-use sandbox inside an expendable fleet.** Every submission runs in its own gVisor container or Firecracker microVM, on machines that hold no secrets and can't reach anything internal, with no network, an unprivileged user, a syscall filter and kernel-enforced limits on CPU, wall time, memory, processes, files and output; and the sandbox is destroyed afterwards. Submissions reach it only through priority queues, with leases so crashed judgments are retried, and verdicts flow back as events that update durable contest scores and a rebuildable leaderboard.

## With More Time

- **Interactive problems** where the solution talks to a judge program over pipes.
- **Database and shell problems** with per-submission database instances.
- **Code similarity detection** during contests, not only after.
- **Language version management** with reproducible toolchain images.
- **Regional judge fleets** for lower latency, with identical hardware classes.
- **Cost optimisation** with spot instances for non-contest work.

## Trade-offs

- **gVisor vs Firecracker:** container-like operations with a user-space kernel boundary vs the strongest isolation with VM overhead; plain containers alone are too thin for hostile code.
- **Single-use sandboxes vs reuse:** no state leaks between users at the cost of start-up time, which warm pools hide.
- **Dedicated cores vs density:** consistent timings cost more machines.
- **Pre-scaling vs reactive autoscaling:** paying for idle capacity before contests vs queues during the spike.
- **Showing failing test cases:** better learning outside contests, but leaks hidden tests; hidden during contests.
- **Leaderboard freezing:** suspense and fairness for late submissions vs live transparency.

## Gotchas

- **Running submissions on the API servers.** Submitted code can read secrets, reach the database and internal services, and take the API down. Run it on a separate fleet with no secrets and no internal network access.
- **No limits on CPU, memory, time or network.** Infinite loops, memory hogs, fork bombs, huge outputs and outbound attacks follow. Enforce every limit in the kernel and kill the whole sandbox.
- **Judging inside the request.** Seconds-long requests exhaust API capacity during spikes and judge twice on retries. Queue the job, return `202`, deliver the verdict asynchronously.
- **Plain containers as the only boundary** for hostile code.
- **Measuring wall-clock time** on shared cores, so verdicts depend on neighbours.
- **Reporting infrastructure failures as user verdicts.**
- **Leaderboards kept only in Redis,** with no way to rebuild after a rejudge.
- **Reactive autoscaling for a scheduled spike.**

## Interview Questions

**Q (High): Why not compile and run submissions on the API servers?**

Answer: Because the submission is an attacker's program. On the API servers it can read secrets from the environment and config, reach the database, caches, internal admin endpoints and the cloud metadata service, read other users' data, and take down the API with a fork bomb or a memory hog. Execution goes to a separate judge fleet in an isolated network segment, holding no secrets, with no routes to internal systems, and each submission runs in its own sandbox there.

The trap: Running submissions on the API servers.

**Q (High): What limits do you put on a submission, and how are they enforced?**

Answer: CPU time per test (the problem's limit), wall-clock time (a multiple, to catch sleeping programs), memory (cgroup limit, swap off), process count (stops fork bombs), file size and output size, open files, and no network at all (no interface in the sandbox). The kernel enforces them through cgroups and rlimits, so the program can't ignore them, and the supervisor kills the whole sandbox on any breach and maps it to a verdict (TLE, MLE, RE, OLE). Compilation has its own limits too.

The trap: No limits on CPU, memory, time or network.

**Q (High): Why not just return the verdict in the response to the submit request?**

Answer: Judging takes seconds. Holding requests open ties up API capacity (5,000 open requests during a contest peak), breaks on timeouts and restarts, makes clients resubmit and judge twice, and gives no control over priority. Instead, the API stores the submission, enqueues a job and returns `202` with a status URL. Workers lease the job, judge it, write the verdict with a conditional update and publish an event; the browser gets it over SSE or polls with `Retry-After`.

The trap: Judging inside the request.

**Q (High): Are Docker containers enough isolation? What would you use?**

Answer: Plain containers share the host kernel, so a kernel vulnerability reachable through any allowed syscall can become a host escape. That's acceptable for trusted code, not for code written by attackers. gVisor puts a user-space kernel between the submission and the host, so only a small, hardened set of host syscalls is used; Firecracker runs each submission in a microVM with its own kernel behind hardware virtualisation. Either works, with pre-warmed pools to hide start-up time, plus seccomp, no capabilities, an unprivileged user and a read-only filesystem inside.

The trap: Treating a default container as a security boundary for hostile code.

**Q (High): A contest with 50,000 people starts at 14:30. How do you handle the spike?**

Answer: It's scheduled, so pre-scale: grow the judge fleet to the expected peak 15 minutes before and pre-warm sandboxes. Give contest submissions their own high-priority queue and capacity, slow non-contest work, rate-limit each contestant, and show an estimated wait from queue depth. Push pre-rendered problem statements to the CDN before the start and release them at 14:30, so page loads don't hit the origin. Load-test with synthetic contests.

The trap: Relying on reactive autoscaling, which starts adding capacity after the queue has already exploded.

**Q (Medium): How does the live contest leaderboard work?**

Answer: Each accepted or rejected contest verdict updates the contestant's durable score row (solved count, penalty with per-problem attempts), idempotently by submission ID. Then the scorer writes the absolute score to a Redis sorted set, encoded as `solved × 10^7 + (10^7 − 1 − penalty)` so more solved ranks first and lower penalty breaks ties. Pages come from `ZREVRANGE`, own rank from `ZREVRANK`, the top pages are cached briefly, and after a rejudge the set is rebuilt from the durable scores.

The trap: Keeping scores only in Redis, or incrementing them per event so duplicates double-count.

**Q (Medium): The same code gets "Accepted" once and "Time Limit Exceeded" the next time. How do you make timing fair?**

Answer: Measure CPU time, not wall-clock time; give each sandbox a dedicated pinned core with no overcommit; use uniform hardware per judge pool; and rerun submissions that exceed the limit by a small margin before finalising TLE. Per-language time limits, or limits calibrated against reference solutions, avoid penalising slower languages unfairly.

The trap: Wall-clock timing on shared, overcommitted cores.

**Q (Medium): A judge worker dies halfway through running a submission. What happens?**

Answer: The worker held a lease on the submission, renewed by heartbeats. When heartbeats stop, the lease expires and the job is redelivered with an incremented attempt. Judging is deterministic, so rerunning from the start is safe; the verdict write is conditional on the current lease holder, so a late write from the dead worker is rejected. Repeated infrastructure failures go to a dead-letter queue, and the user sees a system error, never a wrong verdict.

The trap: Reporting infrastructure failures as Runtime Error or Wrong Answer, or losing the submission.

**Q (Medium): A problem's test data was wrong during a contest. How do you fix the results?**

Answer: Publish a corrected test set as a new version, and rejudge every submission for that problem against it, at high priority if the contest is live. The scorer recomputes each affected contestant's score from all their submissions, and the leaderboard sorted set is rebuilt from the durable scores. Users are notified of changed verdicts. Because test sets are versioned and submissions record their version, it's clear what was judged against what.

The trap: Overwriting test data in place, so nobody knows which verdicts used which tests.

**Q (Medium): Someone uses "Run code" with custom input to mine cryptocurrency. How do you stop it?**

Answer: The sandbox has no network, so there's nowhere to send results or receive work, and CPU time is limited to seconds per run. Per-user rate limits and quotas on runs (stricter for new or unverified accounts) cap total CPU consumed, and accounts with suspicious patterns are throttled or blocked. Bot protection on the submit endpoint stops automated abuse at the edge.

The trap: Limiting only by IP, or allowing network access from the sandbox "for package installs".

**Q (Low): How do you detect plagiarism in contests?**

Answer: After the contest, a batch job normalises each problem's accepted submissions (strip comments, rename identifiers, tokenise) and compares them with a similarity measure over token sequences or fingerprints, flagging clusters above a threshold for review. Confirmed cases are disqualified, final standings are recomputed from durable scores, and ratings are updated afterwards.

The trap: Comparing raw source text, which trivial renaming defeats.

## Mid vs Senior vs Staff

- **Mid-level:** a queue and workers for judging; containers for running code; time and memory limits; a sorted set for the contest leaderboard.
- **Senior:** a separate judge fleet with no secrets or internal access; gVisor or Firecracker per submission with seccomp, no network and kernel-enforced limits; async submissions with leases and conditional verdict writes; priority queues and per-user limits; pre-scaling for contests; durable scores behind a rebuildable leaderboard; fair timing.
- **Staff:** treats the judge as an attack surface with layered defences and host rebuilding; plans contest capacity from history and load tests; designs rejudging, versioned tests and plagiarism handling as normal operations; balances isolation strength, start-up cost and timing fairness.

## Self-Assessment

- [ ] Explain what untrusted code could do on an API server.
- [ ] Compare containers, gVisor and Firecracker as sandbox boundaries.
- [ ] List the resource limits and how each is enforced and mapped to a verdict.
- [ ] Design the submission queue, workers, leases and result delivery.
- [ ] Plan capacity and degradation for a scheduled contest spike.
- [ ] Design contest scoring with penalties, a leaderboard and rejudges.

## Links

- **Reuses:** [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md), [9.4 Protecting against abuse](../phase-09-security-and-operations/04-protecting-against-abuse.md), [10.8 Long-running jobs](../phase-10-scaling-patterns/08-long-running-jobs.md), [11.18 Leaderboard](18-leaderboard.md)
- **Next:** [11.30 Google Calendar](30-google-calendar.md)
