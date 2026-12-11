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

Abstractions exist so people can build on top of something without understanding every layer beneath it — nobody writing an app server reimplements TCP. RPC specifically exists so that calling remote functionality doesn't require hand-writing serialization and network code at every call site. The risk, and the reason this topic is a trap-magnet, is that a good abstraction can make a remote call *look* exactly like a local one while being nothing like one underneath — and the differences are exactly the ones that break systems when ignored.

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

A **synchronous** RPC blocks the caller until a response arrives (or it times out) — simple to reason about, but the caller is stuck waiting, and a slow callee directly slows the caller. An **asynchronous** call returns immediately (a future/promise, or firing a message onto a queue — 5.11) and the caller continues, handling the result later or not needing one at all. Async decouples the caller's latency from the callee's, at the cost of more complex error handling and the loss of a simple call-and-get-answer mental model.

**Check yourself:** Why can a caller not always tell, after a timeout, whether the remote side actually performed the operation?

## Trade-offs

RPC's convenience (looking like a local call) is also its danger: the more it looks like a local call, the easier it is to forget it isn't one. Some frameworks lean into hiding this (older RPC systems tried hard to make remote calls transparent); modern practice (gRPC, well-designed REST) tends to keep the remoteness visible — explicit timeouts, explicit retry policies, explicit error types — rather than pretending the call is local.

## Numbers to Know

- See 4.1 for concrete latency numbers; the point of this topic is that *any* of those numbers (even same-zone, under 1ms) is still non-zero and variable, unlike a local call.

## Gotchas

- Treating a remote call like a local function call: no timeout, no handling for "it might have partially succeeded," retries issued as if failure means nothing happened.
- Retrying a non-idempotent call blindly on timeout — if the first attempt actually succeeded server-side (e.g. created a record) before the response was lost, a blind retry duplicates the effect. Idempotency keys or idempotent operation design are the fix, not avoiding retries altogether.
- Calls with no timeout at all — an RPC without a timeout can block its caller indefinitely if the remote side hangs, cascading a single slow dependency into an outage upstream.

**Check yourself:** A payment service call times out. Is it safe to just retry it? What has to be true first?

## Interview Questions

**Q (High): Why is a remote call fundamentally different from a local function call, even when the RPC framework makes them look syntactically identical?**

Answer: A local call either runs (the function executes) or the whole process has crashed — there's no in-between. A remote call can fail in ways with no local equivalent: the request can be lost before arriving, the response can be lost after the server successfully processed it, or the server can crash mid-operation — and from the caller's point of view, a timeout looks the same in all of these cases. The caller genuinely cannot tell whether the operation happened. Latency is also orders of magnitude higher and variable, and the network itself can partition, which a local call stack never has to consider.

The trap: treating a timeout as proof of failure and retrying without considering that the original call may have already succeeded.

**Q (Medium): Why is it dangerous to blindly retry a failed RPC?**

Answer: If the call wasn't idempotent and it actually succeeded on the server before the response was lost, a retry performs the operation a second time — placing a duplicate order, double-charging a card. Safe retries require either a genuinely idempotent operation, or an idempotency key the server can use to recognize and discard a duplicate attempt of the same logical operation.

The trap: assuming "it timed out" means "it didn't happen" — those are not the same fact, and conflating them is exactly how duplicate side effects happen.

**Q (Medium): Name three of the "fallacies of distributed computing" and give a concrete design mistake each one causes.**

Answer: "The network is reliable" leads to code with no retry or timeout logic at all. "Latency is zero" leads to a design with no latency budget, falling over when a dependency is merely slow rather than down. "The network is secure" leads to internal service-to-service calls with no authentication, assuming the network boundary alone protects them — which fails the moment an attacker is already inside that boundary. Each fallacy is an assumption that feels obviously true from a single-machine mindset and obviously false the moment a call actually crosses a network.

The trap: treating this as a trivia list to recite rather than a lens — the useful move in an interview is naming which fallacy a specific design choice is implicitly relying on.

**Q (Low): When would you choose an asynchronous call over a synchronous one?**

Answer: When the caller doesn't need the result immediately, or shouldn't be blocked waiting on a slower dependency — firing a "send welcome email" call asynchronously means a slow email provider doesn't slow down user signup. Async decouples the caller's latency and availability from the callee's, usually by handing the call to a queue (5.11) rather than waiting on a direct response, at the cost of more complex failure handling (no immediate answer to check).

The trap: making everything async "for decoupling" even when the caller genuinely needs the result before it can proceed — that just adds complexity without removing a real dependency.

## Self-Assessment

- [ ] I can state, precisely, why a timeout doesn't tell you whether a remote operation happened.
- [ ] I can name at least four fallacies of distributed computing and a design mistake each causes.
- [ ] I can explain when a retry is safe and when it isn't.

## Links

- **Builds on:** 2.3
- **Deeper in:** 2.6 (data formats for serialization), 5.11 (async via queues)
- **Next:** 2.6
