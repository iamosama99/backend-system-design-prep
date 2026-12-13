# 2.9 Failure models

## Quick Reference

| Failure type | What happens | Easy to detect? |
|---|---|---|
| Crash | Process stops entirely, cleanly | Relatively — it just stops responding |
| Omission | A message is dropped (send or receive) | Hard — looks like slowness or silence |
| Timing | A response arrives, but too late | Hard — indistinguishable from a slow success |
| Byzantine | A node responds, but with wrong/inconsistent/malicious data | Hardest — the node *looks* fine |
| Partial failure | Some but not all parts of an operation/system fail | Hard — the system is neither fully up nor fully down |
| Gray failure | A component is technically "up" but degraded enough to cause real problems | Hardest to detect with simple health checks |

## What Is This?

A failure model is an assumption about *how* things fail — not whether they can, but what form the failure takes. Distributed systems design (and its health checks, retries, and consensus protocols) depends heavily on which failure model is assumed, because a mechanism correct under one model (e.g. "nodes only crash cleanly") can be completely wrong under another (e.g. a node that's lying rather than crashed).

## Why Does It Exist?

A single machine mostly fails in one simple way: it crashes, and then it's just off. Distributed systems fail in far messier ways, because failure now happens on a network connecting independent machines, and the network itself can fail independently of any machine. Naming these failure modes precisely matters because the fix for each is different — you can't retry your way out of a Byzantine failure the way you can retry past a dropped packet.

**Check yourself:** If a server stops responding to your request, is that necessarily because the server crashed?

## How It Works

### Crash failures

The simplest and most forgiving case: a process stops entirely and permanently (until restarted), and does nothing further — no corrupted output, no delayed responses, just silence. Most consensus and replication protocols are designed primarily around tolerating crash failures, because they're the easiest to reason about: you can treat a crashed node as simply absent.

### Omission failures

A message that should have been sent or received is dropped — a request never arrives, or a response never arrives, while the sending and receiving processes themselves are both still running fine. This is a network-level failure, not a process failure, and from the caller's perspective it's indistinguishable from the receiver being slow or dead (2.5's point about RPC failure modes is this exact problem).

### Timing failures

A response does eventually arrive — but later than some assumed bound, so a system expecting a timely answer treats it as failed even though it wasn't, strictly, wrong. In an asynchronous network (no guaranteed upper bound on message delay, which is the practical reality of most production networks), timing failures and omission failures look identical until the late response actually shows up, if it ever does.

### Byzantine failures

The hardest case: a node continues responding, but with arbitrary, inconsistent, or actively incorrect data — not just "down" but actively misleading. This can come from a bug, corrupted state, or a genuinely malicious/compromised node. Byzantine fault tolerance (protocols that work correctly even when some fraction of nodes behave arbitrarily, including lying) is expensive and mostly reserved for contexts with low trust between nodes (blockchain consensus, some safety-critical systems) — most internal distributed systems assume crash failures instead, which is cheaper, and accept that a true Byzantine failure (as opposed to a plain bug causing wrong output) is out of scope.

### Partial failure

A defining feature of distributed systems with no single-machine equivalent: some but not all components of an operation or system fail, leaving the system in neither a fully-working nor fully-broken state. A write that updates three replicas might succeed on two and fail on the third; a request fanning out to five services might get four responses and one timeout. There's no single "is it up or down" answer — the system is in a state a single-machine mental model doesn't have a word for.

```mermaid
graph TB
  R[Request fans out] --> S1[Service A: succeeds]
  R --> S2[Service B: succeeds]
  R --> S3[Service C: times out]
  S1 --> Q{Partial result: 2 of 3 succeeded}
  S2 --> Q
  S3 --> Q
```

### Network partitions

A network partition splits a cluster into groups that can't communicate with each other, while each group is internally fine. From inside either group, the other group looks identically "down" to a true crash — there's no way, from inside a partition, to distinguish "the other side crashed" from "the other side is alive but unreachable." This ambiguity is exactly what CAP (3.5) is about: a system has to decide how to behave when it can't tell which case it's in.

### Why slow and dead look the same

This is the thread running through omission, timing, and partition failures: from a caller's point of view, a node that's dead and a node that's merely slow or unreachable produce the *same observable symptom* — no timely response. A timeout can't distinguish them. This is why health checks, timeouts, and retry policies all have to be designed around "no response" meaning "unknown," not "definitely down."

### Gray failures

A component that external monitoring reports as healthy (it responds to a shallow health check, its process is running) but that is actually degraded enough to cause real problems — serving slow responses, failing a subset of requests, or leaking resources. Gray failures are dangerous specifically because standard health checks miss them: the check asks "are you alive?" and gets "yes," while the real question — "are you actually serving correctly and fast enough?" — goes unasked. Catching gray failures requires deeper health checks (5.3's shallow vs deep distinction) or monitoring actual request success/latency rather than trusting self-reported health.

**Check yourself:** Why can't a timeout, by itself, tell you whether you're looking at an omission failure, a timing failure, or a partition?

## Trade-offs

Designing for only crash failures is cheaper and sufficient for most internal systems where nodes are trusted (your own services, not adversarial). Designing for Byzantine failures is far more expensive (extra rounds of communication, cryptographic verification) and is only worth it where trust genuinely can't be assumed. The practical trade-off most systems make is: assume crash failures, treat omission/timing/partition as the normal cost of operating over a network (handled via timeouts, retries, and quorum-based protocols), and explicitly decide whether Byzantine tolerance is needed at all rather than assuming it by default.

## Gotchas

- Treating a timeout as proof a request failed — the request may have succeeded on the other end; only the response was lost or delayed (an omission or timing failure), which matters enormously for whether a retry is safe (2.5).
- Designing only for clean crash failures when the real risk is a gray failure or Byzantine-ish misbehavior (a buggy node returning wrong but well-formed data) — a system that only checks "is the process alive" misses both.
- Ignoring servers that are slow but alive: a health check or load balancer that only distinguishes up/down, not slow/healthy, can keep routing traffic to a gray-failing node that's actively hurting overall latency.

**Check yourself:** A load balancer's health check pings a server and gets a fast "OK" response, but real user requests to that server are timing out. What kind of failure is this, and why did the health check miss it?

## Interview Questions

**Q (High): Why can't a timeout alone tell you whether an operation actually failed?**

Answer: A timeout only tells you that a response didn't arrive within the expected window — it can't distinguish between the request never arriving (omission), the response being delayed but still coming (timing failure), the remote process having crashed after fully completing the operation, or a network partition making an otherwise-healthy remote side unreachable. All of these produce the identical observable symptom: silence. This is why blind retries on timeout are risky for non-idempotent operations — the operation may have already succeeded, and you simply don't know.

The trap: treating "timed out" and "failed" as synonyms, which leads directly to unsafe retry logic.

**Q (High): Your failover handles a server crashing cleanly. What kinds of failure will it not handle?**

Answer: A clean crash is the easy case: the process stops, connections reset, health checks fail and traffic moves away. Harder cases: a server that is slow but alive (a failing disk, a long GC pause, CPU throttling), which still passes a shallow health check and keeps receiving traffic; omission failures, where some requests or replies are silently dropped; a network partition, where the server is healthy but some peers can't reach it, so different nodes disagree about whether it's alive; a process that comes back after a pause and acts on stale state, such as a "leader" that doesn't know it was replaced; and a bug that returns wrong but well-formed data. Each needs something extra: latency-aware routing and outlier ejection, end-to-end probes, fencing tokens, and checksums or validation.

The trap: designing only for clean crashes. Most real outages come from partial, slow or confused components, which a crash-only design keeps sending traffic to.

**Q (Medium): What's a Byzantine failure, and why do most production systems not design for it?**

Answer: A Byzantine failure is when a node keeps responding but with arbitrary, inconsistent, or actively wrong data — not silence, but active misinformation, whether from a bug, corruption, or compromise. Most internal systems assume crash failures instead, because tolerating true Byzantine behavior requires much more expensive protocols (extra communication rounds, cryptographic checks) and most organizations' own services are trusted, not adversarial — the realistic failure there is a bug producing wrong output, which monitoring and testing address more cheaply than full Byzantine fault tolerance would.

The trap: assuming "we handle failures" automatically covers Byzantine cases — most failure handling (retries, crash detection, failover) is built around crash/omission/timing failures and does nothing against a node that's lying.

**Q (Medium): What is a gray failure, and why do simple health checks often miss it?**

Answer: A gray failure is a component that's technically running and responds to a shallow liveness check, but is degraded in a way that causes real problems — serving a fraction of requests slowly or incorrectly, leaking resources, or degrading just enough to hurt tail latency without crashing. A simple health check asks only "are you alive" (a fast ping, or a lightweight endpoint returning 200) and gets a healthy answer, because the process genuinely hasn't crashed — the degradation the check needed to catch is in actual request handling, which the shallow check never exercises.

The trap: trusting "passes health check" as equivalent to "handling real traffic correctly," which lets a gray-failing node keep receiving traffic indefinitely.

**Q (Low): Why does a network partition look, from inside either half, identical to the other half having crashed?**

Answer: From inside a partitioned group, every node outside it is simply unreachable — there's no information available to distinguish "those nodes crashed" from "those nodes are fine but the network between us is broken." Both produce the same symptom: no response from the other side. This ambiguity is exactly why CAP forces a choice — a system can't tell which case it's in, so it has to decide in advance whether to prioritize staying available (assuming the other side might still be alive and serving) or staying consistent (assuming it might not be, and refusing to risk a conflicting answer).

The trap: assuming a system can detect and specifically handle "it's a partition, not a crash" — operationally, it usually can't, which is the entire reason CAP is a forced trade-off rather than an engineering problem to solve away.

**Q (Low): What's the difference between an omission failure and a timing failure?**

Answer: An omission failure is a message that never arrives or an action that never happens: a dropped packet, a lost request, a reply that's never sent. A timing failure is a response that arrives, but outside the time it was required to: a reply after the caller's timeout, a heartbeat that arrives late enough for the node to be declared dead. From the caller's side they often look identical, since both end with a timeout, but they call for different handling: omission is fixed by retries and acknowledgements, timing by deadlines, latency-aware routing and tolerating late replies safely (for example, ignoring a reply to a request already retried elsewhere).

The trap: assuming a late reply can be ignored safely. A timing failure means the work may have happened, so a late reply, or a late side effect, can still show up after you've moved on.

## Self-Assessment

- [ ] I can list crash, omission, timing, Byzantine, partial, and gray failures and give a one-line example of each.
- [ ] I can explain exactly why a timeout can't distinguish most of these failure types from each other.
- [ ] I can explain why a gray failure specifically defeats a shallow, "is the process alive" health check.

## Links

- **Builds on:** [2.5 RPC and abstractions](05-rpc-and-abstractions.md)
- **Deeper in:** [3.5 CAP and PACELC](../phase-03-non-functional/05-cap-and-pacelc.md), [3.2 Availability](../phase-03-non-functional/02-availability.md)
- **Next:** [3.1 Scalability](../phase-03-non-functional/01-scalability.md)
