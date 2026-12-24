# 2.7 Threads, event loops and connection pools

## Quick Reference

| | |
|---|---|
| Thread-per-request | One OS/application thread handles one request start to finish; blocking I/O just blocks that thread |
| Event loop | A single (or few) thread(s) handle many requests, switching between them at I/O waits instead of blocking |
| CPU-bound work | Limited by processor speed; more threads than cores doesn't help past saturation |
| I/O-bound work | Limited by waiting on network/disk; many concurrent waits are cheap, especially with an event loop |
| Connection pool | A fixed, reused set of database connections, sized to the database's actual capacity, not the app's request volume |

## What Is This?

This is about how a server handles many requests at once at the process level, and the specific, common way that choice interacts badly with a shared downstream resource: the database connection limit. Two concurrency models — thread-per-request and the event loop — and one sizing tool — Little's Law — tie it together.

## Why Does It Exist?

A server needs to handle many requests concurrently, but how it does that has real consequences: threads cost memory and OS scheduling overhead per thread; blocking I/O on a thread-per-request model wastes a whole thread sitting idle waiting for a network response. The database, meanwhile, can only sustain a limited number of concurrent connections — far fewer than the number of concurrent requests a fleet of app servers might be handling. Connection pooling and correct sizing exist because an app tier that scales up without bound can quietly overwhelm a database that can't.

**Check yourself:** If a thread is blocked waiting on a network call, is the CPU doing any useful work during that wait?

## How It Works

### Thread-per-request vs event loop

**Thread-per-request**: each incoming request gets its own thread (often from a pool), which runs the request's logic start to finish, including blocking on I/O (a database query, an external API call) by simply pausing that thread until the response arrives. Simple to reason about — code reads top to bottom — but each blocked thread holds its stack and OS resources while doing nothing useful, and threads aren't free: each reserves a stack (1 MB by default on the JVM, more on Linux), though only the part actually used takes real memory, and every extra runnable thread adds scheduling and context-switch overhead, so there's a practical ceiling on how many you can run concurrently (often thousands, not millions).

**Event loop**: a single thread (or a small, fixed pool of them) runs a loop that dispatches work and, instead of blocking on I/O, registers a callback/continuation and moves on to other ready work, resuming the original request only when its I/O completes. This means one thread can have many requests "in flight" at once — none of them consuming a thread while waiting — at the cost of code that's harder to read linearly (callbacks, async/await, promises) and the risk that any accidentally blocking call on that thread stalls everything else sharing it.

```mermaid
graph TB
  subgraph tpr["Thread-per-request"]
    T1[Thread 1: Req A - blocked on DB]
    T2[Thread 2: Req B - blocked on DB]
    T3[Thread 3: Req C - running]
  end
  subgraph el["Event loop"]
    E[Single thread]
    E -->|dispatches| R1[Req A: waiting on DB, not blocking thread]
    E -->|dispatches| R2[Req B: waiting on DB, not blocking thread]
    E -->|dispatches| R3[Req C: running]
  end
```

**Lightweight threads** are the third option: goroutines in Go, virtual threads in Java 21. Code is written in the blocking, top-to-bottom style, but the runtime parks a waiting lightweight thread and runs another on the same OS thread, much as an event loop does. You get event-loop-like concurrency (hundreds of thousands of waits) without callbacks. They don't remove the limits downstream: a million virtual threads still share the same database connection pool.

### CPU-bound vs I/O-bound work

- **CPU-bound**: the bottleneck is processor time — image resizing, encryption, heavy computation. Adding more threads than available cores doesn't help once cores are saturated; it just adds context-switching overhead.
- **I/O-bound**: the bottleneck is waiting on something external — a database query, a network call, disk access. The CPU is mostly idle during that wait, which is exactly where an event loop or many lightweight threads can pack in far more concurrent work than the number of CPU cores would suggest, because the work isn't actually using the CPU most of the time.

The trap is applying the wrong intuition to the wrong workload: adding threads to a CPU-bound task past the core count buys nothing (there's no idle CPU time to fill), while being stingy with concurrency on an I/O-bound task leaves the CPU idle when it could be juggling far more in-flight requests. On an event-loop server such as Node.js, CPU-heavy work must leave the loop: move it to a worker thread (`worker_threads`) or a separate service, so the loop stays free for I/O.

### Database connection limits and pooling

A database can only sustain a limited number of concurrent connections — each connection costs the database memory and, for Postgres specifically, typically a whole backend process, which doesn't scale to tens of thousands of connections even on powerful hardware. A naive app server opens a new connection per request (or per thread), and if the app tier autoscales to many instances, the total connection count across the fleet can exceed what the database can handle — new connection attempts then queue, fail, or push the database into memory pressure, even though neither the app servers nor the database individually looks overloaded by CPU.

A **connection pool** fixes this by keeping a bounded, reused set of already-open connections per app instance; a request borrows a connection from the pool, uses it, and returns it rather than opening a new one. **PgBouncer** (for Postgres) takes this further as an external pooler sitting between many app connections and a smaller number of actual database connections, letting far more app-side concurrency share a database connection budget the database can actually sustain.

```mermaid
graph LR
  A1[App instance 1] --> PB[PgBouncer pool]
  A2[App instance 2] --> PB
  A3[App instance 3] --> PB
  PB --> DB[(Database: bounded connections)]
```

### Sizing with Little's Law

Little's Law: **L = λ × W** — the average number of requests in a system (L) equals the arrival rate (λ) times the average time each spends in the system (W). Applied to a connection pool: if requests arrive at 1000/sec and each holds a database connection for 20ms (0.02s) on average, the expected number of connections in use at once is 1000 × 0.02 = 20. That's the number to size the pool around, not a guess, and not "however many the app servers happen to request." Three refinements turn it into a real sizing:

- **Use peak rate and a high-percentile hold time**, not averages. Little's Law gives the mean; at 2,000 requests/sec and a p99 hold of 50 ms, the pool needs about 100 connections to avoid queueing at peaks.
- **Divide the database's budget across the fleet.** The database has one connection limit for everyone. If it can take 200 and the app runs on up to 20 instances, each instance's pool gets 10, and the maximum autoscaling size is part of the calculation.
- **The database caps it from the other side.** A database does useful work on only about as many queries at once as it has cores (plus some for disk waits); a common starting point from the Postgres community is roughly twice the core count. More connections than that make each query slower, through lock and CPU contention, without adding throughput.

Little's Law also explains a common incident. When the database slows down, W rises, so L (connections in use) rises with it: the pool runs out because the database is slow, not because the pool is small. Raising the pool size then sends even more concurrent queries to a database that is already struggling.

**Check yourself:** If request rate doubles but each request holds a connection for half as long, does the needed pool size change?

## Trade-offs

| | Thread-per-request | Event loop | Lightweight threads |
|---|---|---|---|
| Code style | Linear, easy to read | Callback/async, harder to trace | Linear, easy to read |
| Memory per in-flight request | Higher (thread stack) | Lower (no dedicated thread) | Low (small, growable stacks) |
| Max practical concurrency | Thousands | Can be much higher for I/O-bound work | Can be much higher for I/O-bound work |
| Risk | Thread pool exhaustion under load | One blocking call stalls the whole loop | Easy to flood a downstream that can't take the concurrency |

Neither model changes how many database connections are *safe* to hold — that limit comes from the database, not the app tier's concurrency model, which is why pooling matters regardless of which model the app server uses.

## Numbers to Know

- A thread reserves a stack of about 1 MB by default on the JVM (platform and runtime dependent); only the pages actually used take real memory, but thousands of threads still cost real memory and scheduling time.
- Postgres default `max_connections` is commonly in the low hundreds — far below what an autoscaled app fleet can collectively attempt without a pooler.
- Little's Law: L = λ × W — always worth deriving live rather than memorizing a specific pool size.

## Gotchas

- Adding threads to a CPU-bound workload past the core count — there's no idle CPU time for extra threads to use, so this just adds scheduling overhead for no throughput gain.
- Autoscaled app servers exhausting database connections: each new app instance opens its own set of connections, and nothing about horizontal app scaling increases what the database can sustain — a pooler (PgBouncer) or a hard per-instance connection cap is required.
- Sizing a connection pool by guesswork ("just set it to 100") instead of deriving it from Little's Law using real request rate and hold time.

**Check yourself:** An app tier autoscales from 10 to 50 instances overnight. What happens to the database if each instance holds a fixed-size local connection pool, and why?

## Interview Questions

**Q (High): Why can an app tier that autoscales smoothly still take down the database?**

Answer: Horizontal scaling of stateless app servers increases request-handling capacity, but each new instance also opens its own set of database connections. The database has a hard, largely fixed ceiling on concurrent connections (memory, and for Postgres, per-connection backend processes), unrelated to how many app servers exist. If the app tier scales without a shared cap on total database connections — typically via a pooler like PgBouncer sitting between the app fleet and the database — the fleet can collectively request more connections than the database can sustain, even though no individual app server is overloaded.

The trap: treating "add more app servers" as a scaling fix without checking whether the database's connection limit scales with it — it doesn't, unless something in front of the database (a pooler) absorbs the difference.

**Q (High): A CPU-bound image-resizing service on an 8-core machine is slow under load. A teammate raises its thread pool from 8 to 200. What happens?**

Answer: Throughput doesn't improve and latency gets worse. With 8 cores, only 8 threads can run at once; the other 192 wait for a core. The OS now context-switches between 200 threads, which costs CPU time and thrashes the CPU caches, and every request takes longer because its time slice is shared with many others. Memory also rises, since each thread has its own stack and working buffers. For CPU-bound work, size the pool near the core count, and scale by adding cores or machines, or by making the work itself cheaper. Large thread pools help only I/O-bound work, where most threads are waiting rather than computing.

The trap: adding threads to a CPU-bound workload. More threads than cores only helps when threads spend most of their time blocked on I/O.

**Q (Medium): When does an event loop outperform thread-per-request, and when does it not help at all?**

Answer: An event loop shines for I/O-bound work — many requests mostly waiting on network or disk calls — because one thread can juggle many of those waits without the memory and scheduling cost of a dedicated thread per request. It does not help CPU-bound work: if a request is actually consuming CPU (not waiting on I/O), an event loop still has to run that computation on some thread, and a single-threaded event loop running CPU-heavy work blocks every other request sharing that thread until it finishes.

The trap: assuming an event loop is a general concurrency upgrade rather than a specific fit for I/O-bound workloads — a CPU-heavy task on an event loop thread can be worse than thread-per-request, because it stalls everything else on that thread.

**Q (Medium): How would you size a database connection pool, given a request rate and average query time?**

Answer: Using Little's Law, L = λ × W: multiply the request arrival rate by the average time a request holds a connection. At 500 requests/sec each holding a connection for 10ms (0.01s), the expected concurrent connections in use is 500 × 0.01 = 5 — size the pool around that, with some headroom for variance in arrival rate and query time, not an arbitrary round number.

The trap: picking a pool size by guesswork ("just set it to 100") instead of from request rate and hold time. An oversized pool lets more queries run at once than the database has cores for, so every query slows down; an undersized one makes requests queue for a connection.

**Q (Medium): What does a connection pooler like PgBouncer solve that the application's own pool doesn't?**

Answer: Each app instance's pool caps that instance's connections, but nothing caps the total: 100 instances with a pool of 20 each is 2,000 Postgres connections, and each Postgres connection is a separate process using several MB of memory, so the database slows down or refuses connections long before its CPU is busy. PgBouncer sits between the apps and the database, accepts thousands of client connections cheaply and multiplexes them onto a small number of real server connections. In transaction mode a server connection is handed out only for the length of a transaction, so 2,000 clients might share 50 real connections. The cost is that session-level features (session variables, some prepared-statement uses, advisory locks held across transactions) don't work in transaction mode.

The trap: switching PgBouncer to transaction mode and assuming the app works unchanged. Consecutive transactions from one client can land on different server connections, so code that sets a session variable, holds a session-level advisory lock or uses `LISTEN` behaves wrongly, often only under load.

**Q (Low): Why does a blocking call on an event-loop thread cause problems that the same call wouldn't cause in a thread-per-request model?**

Answer: In thread-per-request, a blocking call only blocks the one thread handling that one request — other requests on other threads proceed unaffected. In an event loop, a small number of threads (often one) serve *all* in-flight requests by switching between them at I/O waits; a call that blocks instead of yielding occupies that shared thread entirely, stalling every other request waiting on it, not just the one that made the call.

The trap: porting blocking library calls into an event-loop-based service without checking whether they actually yield — an accidental blocking call there has a much larger blast radius than the equivalent in a thread-per-request server.

## Self-Assessment

- [ ] I can explain why CPU-bound and I/O-bound workloads need opposite intuitions about adding concurrency.
- [ ] I can state why horizontal app scaling doesn't automatically scale database connection capacity.
- [ ] I can size a connection pool from a request rate and hold time using Little's Law, not a guess.
- [ ] I can split a database's connection budget across an autoscaled fleet and explain why a slow database exhausts the pool.
- [ ] I can say where lightweight threads (goroutines, virtual threads) fit between thread-per-request and an event loop.

## Links

- **Deeper in:** [3.1 Scalability](../phase-03-non-functional/01-scalability.md), [3.4 Latency and throughput](../phase-03-non-functional/04-latency-and-throughput.md)
- **Next:** [2.8 Consistency models](08-consistency-models.md)
