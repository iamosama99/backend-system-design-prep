# 2.5 RPC and abstractions

## Quick Reference

| | |
|---|---|
| RPC | Calling a function on another machine as if it were local: client stub → serialize → network → deserialize → server stub → real function |
| What's hidden | Serialization, the network call, deserialization — the abstraction makes it *look* like a normal function call |
| What can't be hidden | Latency, partial failure, and the need for timeouts — these are real differences, not implementation details |
| Fallacies of distributed computing | The network is reliable / latency is zero / bandwidth is infinite / the network is secure / topology doesn't change / there is one administrator / transport cost is zero / the network is homogeneous |

## What Is This?

RPC (remote procedure call) is a pattern for calling code running on another machine using the same syntax as calling a local function. A client-side **stub** looks like the real function to the caller, but actually serializes the arguments, sends them over the network, and waits for a response to deserialize and return. Frameworks like gRPC, Thrift, and JSON-RPC all follow this shape; a REST API call isn't usually called "RPC" by convention, but it's doing the same thing underneath.

## Why Does It Exist?

Abstractions exist so people can build on top of something without understanding every layer beneath it — nobody writing an app server reimplements TCP. Distributed systems lean on a few of them constantly: RPC hides the network behind a function call, a consistency model (2.8) hides replication behind a promise about what reads return, and a failure model (2.9) narrows "anything can go wrong" to a list you can design for. Each one is useful exactly as far as it holds, and every abstraction leaks somewhere; knowing where it leaks is most of the skill. RPC specifically exists so that calling remote functionality doesn't require hand-writing serialization and network code at every call site. The risk, and the reason this topic is a trap-magnet, is that a good abstraction can make a remote call *look* exactly like a local one while being nothing like one underneath — and the differences are exactly the ones that break systems when ignored.

**Check yourself:** Name two things that can happen to a remote call that can never happen to a plain local function call.

## How It Works

### The mechanics of RPC

```mermaid
sequenceDiagram
  participant App as Caller code
  participant Stub as Client stub
  participant Net as Network
  participant Srv as Server stub
  participant Fn as Real function
  App->>Stub: getUser(123)
  Stub->>Stub: Serialize args
  Stub->>Net: Send request
  Net->>Srv: Deliver request
  Srv->>Srv: Deserialize args
  Srv->>Fn: getUser(123)
  Fn->>Srv: User object
  Srv->>Srv: Serialize result
  Srv->>Net: Send response
  Net->>Stub: Deliver response
  Stub->>Stub: Deserialize result
  Stub->>App: User object
```

An **interface definition** (an IDL — Protocol Buffers' `.proto` files, Thrift's `.thrift` files) declares the function signatures and data shapes once, and code generation produces both the client stub and server-side handler skeleton from it, so both sides agree on the contract without hand-writing serialization logic.

### Why remote calls differ from local ones

A local function call cannot fail from the call itself — if the program is running, calling a function runs it (barring a crash of the whole process). A remote call can fail in ways a local call simply cannot:

- **Latency**: a local call is nanoseconds; a remote call pays at least a network round trip (2.1), which is orders of magnitude slower, and that latency is variable.
- **Partial failure**: the request might never arrive, might arrive but the response never comes back, or the server might crash mid-processing — and from the caller's side, a timeout looks *identical* whether the remote side did nothing or did everything and just failed to reply. This is the single hardest difference to internalize: you cannot always tell whether a timed-out operation succeeded.
- **No shared memory or process**: arguments and results must be serialized, which has a cost and can lose fidelity (not every local type maps cleanly to a wire format).

### Call semantics: how many times did it run?

Because a lost reply looks like a lost request, every RPC framework has to pick what happens on failure, and the choice decides how many times the remote function may run:

| Semantics | How it's done | What can go wrong |
|---|---|---|
| At-most-once | Send once, never retry | The call may not run at all |
| At-least-once | Retry until a reply arrives | The call may run more than once |
| "Exactly-once" | Not possible as delivery. Achieved as effect: at-least-once retries plus an idempotent handler or an idempotency key the server deduplicates on | Only as safe as the deduplication |

Most real systems choose at-least-once and make handlers idempotent, which is called effectively-once (7.6).

### The fallacies of distributed computing

A list (originally from Peter Deutsch and others at Sun) of assumptions that feel natural from local-call thinking but are false once a call crosses a network:

1. The network is reliable.
2. Latency is zero.
3. Bandwidth is infinite.
4. The network is secure.
5. Topology doesn't change.
6. There is one administrator.
7. Transport cost is zero.
8. The network is homogeneous.

Every one of these, taken as true, leads to a design that breaks under real conditions — retrying forever assuming reliability, no timeout budget assuming zero latency, no auth assuming a secure network, and so on.

### Sync vs async calls

"Async" means two different things, and they give different guarantees:

- A **synchronous** RPC blocks the caller until a response arrives (or it times out) — simple to reason about, but the caller is stuck waiting, and a slow callee directly slows the caller.
- A **non-blocking** call (a future or promise, `await` in TypeScript) frees the caller's thread while it waits, so it can start other calls in parallel. But the caller still needs the answer: if the callee is down or slow, the caller's request still fails or is slow. This changes resource use, not the dependency.
- A **message on a queue** (5.11) is the only kind that removes the dependency. The caller records the work and returns; the callee processes it whenever it can, even if it was down when the message was sent. The costs are no immediate answer, harder error handling, and messages that may be delivered more than once.

**Check yourself:** Why can a caller not always tell, after a timeout, whether the remote side actually performed the operation?

## Trade-offs

RPC's convenience (looking like a local call) is also its danger: the more it looks like a local call, the easier it is to forget it isn't one. Some frameworks lean into hiding this (older RPC systems tried hard to make remote calls transparent); modern practice (gRPC, well-designed REST) tends to keep the remoteness visible — explicit timeouts, explicit retry policies, explicit error types — rather than pretending the call is local.

## Gotchas

- Treating a remote call like a local function call: no timeout, no handling for "it might have partially succeeded," retries issued as if failure means nothing happened.
- Retrying a non-idempotent call blindly on timeout — if the first attempt actually succeeded server-side (e.g. created a record) before the response was lost, a blind retry duplicates the effect. Idempotency keys or idempotent operation design are the fix, not avoiding retries altogether.
- Retrying immediately, at every layer, with no limit. If three layers each try three times, one user request becomes 27 calls to a struggling dependency. Retries need exponential backoff with jitter, a small attempt limit, one retrying layer, and a retry budget (8.6).
- Calls with no timeout at all — an RPC without a timeout can block its caller indefinitely if the remote side hangs, cascading a single slow dependency into an outage upstream.

**Check yourself:** A payment service call times out. Is it safe to just retry it? What has to be true first?

## Interview Questions

**Q (High): Why is a remote call fundamentally different from a local function call, even when the RPC framework makes them look syntactically identical?**

Answer: A local call either runs (the function executes) or the whole process has crashed — there's no in-between. A remote call can fail in ways with no local equivalent: the request can be lost before arriving, the response can be lost after the server successfully processed it, or the server can crash mid-operation — and from the caller's point of view, a timeout looks the same in all of these cases. The caller genuinely cannot tell whether the operation happened. Latency is also orders of magnitude higher and variable, and the network itself can partition, which a local call stack never has to consider.

The trap: assuming that because the stub looks local, it can be called like a local function, in a loop. Fetching 100 users one call at a time at 5 ms each is half a second; a remote interface needs batch calls (`getUsers(ids)`) where a local one wouldn't.

**Q (High): A service calls a payment provider with no timeout set. The provider starts hanging instead of failing. What happens to your service?**

Answer: Every request that reaches the payment call waits indefinitely, holding a thread or event-loop slot, a connection from the pool and its memory. New requests keep arriving at the same rate, so in-flight work piles up until the pool or thread limit is reached; from then on, even requests that don't touch payments queue behind the stuck ones and the whole service stops responding. Upstream callers then time out on you, or hang too if they also lack timeouts, and the slowdown spreads. Every remote call needs a timeout shorter than the caller's own deadline, ideally passed down as a deadline (8.6), plus a bulkhead or separate pool so one slow dependency can't take every worker.

The trap: calls with no timeout, or a default library timeout of minutes. A hanging dependency is worse than a failing one, because failures return quickly and hangs hold resources.

**Q (Medium): Why is it dangerous to blindly retry a failed RPC?**

Answer: If the call wasn't idempotent and it actually succeeded on the server before the response was lost, a retry performs the operation a second time — placing a duplicate order, double-charging a card. Safe retries require either a genuinely idempotent operation, or an idempotency key the server can use to recognize and discard a duplicate attempt of the same logical operation.

The trap: assuming "it timed out" means "it didn't happen" — those are not the same fact, and conflating them is exactly how duplicate side effects happen.

**Q (Medium): Name three of the "fallacies of distributed computing" and give a concrete design mistake each one causes.**

Answer: "The network is reliable" leads to code with no retry or timeout logic at all. "Latency is zero" leads to a design with no latency budget, falling over when a dependency is merely slow rather than down. "The network is secure" leads to internal service-to-service calls with no authentication, assuming the network boundary alone protects them — which fails the moment an attacker is already inside that boundary. Each fallacy is an assumption that feels obviously true from a single-machine mindset and obviously false the moment a call actually crosses a network.

The trap: treating this as a trivia list to recite rather than a lens — the useful move in an interview is naming which fallacy a specific design choice is implicitly relying on.

**Q (Medium): What do the stub and the interface definition actually do in an RPC framework like gRPC?**

Answer: The interface definition (a `.proto` file for gRPC) declares the services, methods and message types in a language-neutral way. A code generator turns it into a client stub and a server skeleton for each language. The client stub looks like a local function: it serializes the arguments, sends them over the network (HTTP/2 for gRPC), waits for the response, deserializes it and returns it or raises an error. The server skeleton does the reverse and calls your handler. The definition is also the contract between teams: changes to it are where compatibility rules (2.6) are enforced.

The trap: letting the stub's local-function look hide the network. The generated method can still time out, fail partway or succeed without you hearing back, so the calling code needs deadlines and error handling that a real local call wouldn't.

**Q (Low): When would you choose an asynchronous call over a synchronous one?**

Answer: When the caller doesn't need the result to finish its own work — "send welcome email" after signup is the classic case. Putting that work on a queue (5.11) means a slow or down email provider doesn't slow or fail signup; the message waits until the email service can take it. A promise-based call does not give you this: it frees the thread, but signup would still wait for, and fail with, the email call. The cost of the queue is no immediate answer to check, so failures have to be handled later (retries from the queue, a dead-letter queue, an alert).

The trap: making everything async "for decoupling" even when the caller genuinely needs the result before it can proceed — that just adds complexity without removing a real dependency.

## Self-Assessment

- [ ] I can state, precisely, why a timeout doesn't tell you whether a remote operation happened.
- [ ] I can name at least four fallacies of distributed computing and a design mistake each causes.
- [ ] I can explain when a retry is safe and when it isn't.
- [ ] I can compare at-most-once, at-least-once and effectively-once call semantics.
- [ ] I can say why a promise-based call and a queued message are different kinds of "async".

## Links

- **Builds on:** [2.3 HTTP versions and TLS](03-http-versions-and-tls.md)
- **Deeper in:** [2.6 Data formats and schema evolution](06-data-formats-and-schema-evolution.md), [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md)
- **Next:** [2.6 Data formats and schema evolution](06-data-formats-and-schema-evolution.md)
