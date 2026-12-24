# 1.5 Talking through trade-offs

## Quick Reference

| | |
|---|---|
| The pattern | Chose X over Y because Z; the cost is W; revisit if V |
| Common axes | Consistency vs availability, latency vs throughput, cost vs performance, simplicity vs flexibility |
| What backs a choice | An estimate or a stated requirement, not intuition alone |
| What's missing from "it depends" | The thing it depends on |

## What Is This?

The habit of naming, for every real design decision, what you chose, what you gave up, and why this problem's requirements favored the choice you made — rather than presenting one option as though it were the only reasonable one.

## Why Does It Exist?

Almost every decision in a system design has a real alternative that would also work, just with different costs. An interviewer who hears only "I'll use Redis for the cache" has no way to tell whether you considered Memcached and had a reason to prefer Redis, or whether Redis was the only cache you've heard of. Talking through trade-offs is how you demonstrate the second thing is false — that you understand the alternative and are choosing deliberately, with this problem's actual constraints in mind, which is close to the core of what "technical judgment" means in this interview format.

**Check yourself:** What's the difference between naming a trade-off and just mentioning two technology names?

## How It Works

### A pattern for every choice

A trade-off is a complete statement when it has three parts:

1. **Chose X over Y because Z** — the decision and the reason, tied to a requirement or constraint from this problem.
2. **The cost is W** — what you're giving up by not choosing Y.
3. **Revisit if V** — the condition under which you'd reconsider.

The reason Z should come from this problem: a requirement, a number from Estimation, an access pattern. "The team already knows Postgres" is a real-world reason, but it says nothing about the technical fit the interviewer is assessing, so give it second, after the problem-specific one.

For example: "I'm using a write-behind cache instead of write-through, because write latency matters more than the risk of losing the last few writes on a crash for this feature. The cost is: a crash can lose unflushed writes. I'd revisit this if the data being cached were something we couldn't afford to lose at all, like a financial balance."

```mermaid
graph LR
  A[Decision: X over Y] --> B[Reason: tied to this problem's Z]
  B --> C[Cost: what Y would have given us]
  C --> D[Revisit condition: V]
```

### The common axes

Most trade-offs in a system design interview land on one of a small number of recurring axes:

- **Consistency vs availability** (2.8, 3.5) — during a network partition, a stronger consistency guarantee costs availability; even with no partition, it usually costs latency, because more replicas have to agree before a request returns (PACELC); most feature-level decisions ("does the like count need to be exact right now?") map onto this axis.
- **Latency vs throughput** (3.4) — batching requests raises throughput but adds latency per request; processing immediately does the opposite.
- **Cost vs performance** — more replicas, bigger caches, and multi-region deployments all buy performance or resilience at a real dollar cost, which matters more as the conversation reaches staff-level depth (1.7, 3.8).
- **Simplicity vs flexibility** — a single database is simpler to run than a polyglot setup, but a more flexible multi-database approach can fit each access pattern better; the simpler option is often the right default until a specific need outgrows it.

**Check yourself:** Which axis does "buffer writes and flush them to the database every 100 ms" sit on? (Latency vs throughput: fewer, larger writes raise throughput, and each write waits up to 100 ms longer.)

### Backing choices with estimates

A trade-off is more convincing when it's backed by a number from Estimation rather than stated as a general preference: "at 40,000 reads/second, and with one Postgres instance handling a few thousand to tens of thousands of simple queries a second (4.1), the database alone would need several replicas; a cache with a 90% hit rate leaves it about 4,000 reads a second, which one primary and a replica handle easily" ties the decision to a figure from earlier in the session instead of asserting "caching is good practice." This is also what keeps Estimation from being wasted work (1.2) — the numbers it produces are exactly what should be showing up again here.

### Cost awareness

Especially at senior and staff level, naming the dollar cost of a decision — more machines, cross-region data transfer, a managed service's pricing model — shows awareness that a design isn't evaluated on technical merit alone. This doesn't require exact pricing; "replicating across three regions roughly triples storage and compute cost, and adds cross-region egress on every write" is enough to show the awareness is there.

## Trade-offs

(This page is about the skill of discussing trade-offs, so the meta-trade-off worth naming is in how much to use it.)

- **Naming a trade-off for every decision vs only the significant ones:** naming every single decision's trade-off, including trivial ones, slows the conversation and dilutes which trade-offs actually mattered; reserving it for decisions with a real alternative keeps the signal high.

## Gotchas

- Naming a technology with a one-word justification ("Kafka, because it scales") that doesn't connect to anything specific about this problem — any technology "scales" in some generic sense; the question is whether it fits this problem's actual access pattern and failure characteristics.
- Presenting a choice with no downside at all — every real choice costs something; an answer with zero stated cost reads as not having actually considered the alternative.
- Saying "it depends" and stopping there — it depends is true of almost everything, so finish the sentence: depends on what, specifically, for this problem.

## Interview Questions

**Q (High): You say "I'll use a message queue here." The interviewer asks "why not just call the service directly?" How do you answer?**

Answer: Name the trade-off directly: a synchronous call is simpler and gives an immediate result, but couples the caller's availability to the callee's and adds the callee's latency directly to the caller's response time; a queue decouples them, letting the caller return immediately and the work happen asynchronously, at the cost of the caller no longer getting an immediate result and needing a way to find out later whether the work succeeded. Which one's right depends on whether the caller actually needs an immediate answer.

The trap: Saying "it's more scalable" without naming what synchronous calls specifically cost that a queue avoids.

**Q (High): How do you avoid a trade-off answer sounding like you're just listing pros and cons from memory?**

Answer: Tie it to this problem's actual numbers or stated requirements rather than general knowledge — "we estimated 40,000 reads/second, about 4-10x what one Postgres instance serves, so it's a cache or a fleet of replicas, and the cache is cheaper" is specific to this session; "caching generally helps with read-heavy workloads" is generic and could be said about any problem without having listened to a word of it.

The trap: Giving the same trade-off explanation you'd give in any interview, regardless of the numbers or constraints this particular session established.

**Q (High): You propose a cache in front of the database for the redirect path. The interviewer asks "what's the downside?" What should the answer contain?**

Answer: At least one real cost, tied to this design. Here: stale reads (a link that was edited or deleted keeps redirecting until its TTL expires or it's invalidated), another component to run and monitor, and a database that must survive a cold or failed cache, since it was sized for 10% of the traffic. Then say why you accept that cost ("links rarely change, so a 5-minute TTL is fine") and when you'd revisit it ("if links could be revoked for abuse, add explicit invalidation"). A choice whose downside you can't name looks like a choice you didn't actually weigh.

The trap: "Not really, a cache just makes it faster," presenting the choice as all upside.

**Q (High): The interviewer pushes back on your choice of eventual consistency for a feature. How do you respond without just agreeing or just defending?**

Answer: Restate the reasoning behind the original choice (what it bought you — lower latency, higher availability during a partition) and ask what's driving the pushback — is there a requirement you missed that actually needs strong consistency for this feature? If their point reveals a real gap (say, the feature is a balance, not a like count), update the choice and say so; if it's a case where eventual consistency was genuinely fine and the pushback was a probe, hold the position but explain the reasoning more concretely.

The trap: Either caving immediately without checking whether the pushback is valid, or defending the original choice without engaging with what the interviewer actually raised.

**Q (Medium): What's wrong with "it depends" as an answer to "would you use SQL or NoSQL here?"**

Answer: Nothing is wrong with the underlying truth — it genuinely does depend — but "it depends" alone gives the interviewer nothing to evaluate. Finish the thought: "it depends on whether we need multi-row transactions and joins across this data, versus a simpler access pattern that one key in a key-value store covers," and then say which one this specific problem's access pattern points to.

The trap: Leaving the sentence at "it depends" as though naming the existence of a trade-off were the same as reasoning through it.

**Q (Medium): When should cost come into a trade-off discussion, if the interviewer never asks about budget?**

Answer: Whenever a decision has an order-of-magnitude cost difference worth flagging — tripling infrastructure for multi-region active-active, or choosing a managed service with a very different pricing model than self-hosting. You don't need exact numbers; naming that a choice roughly triples cost, or that a managed service trades control for not having to run it yourself, is often enough and signals awareness beyond pure technical merit, which matters more at senior and staff level (1.7).

The trap: Never mentioning cost at all, as if technical correctness were the only axis a real organization would evaluate a design on.

## Self-Assessment

- [ ] State the three-part trade-off pattern (chose X over Y because Z; cost is W; revisit if V) from memory.
- [ ] Name the four common trade-off axes and give an example design decision for each.
- [ ] Back one trade-off in a practice session with a number from estimation rather than a general claim.
- [ ] Finish an "it depends" sentence out loud, for a trade-off you haven't prepared.

## Links

- **Builds on:** [1.4 Clarifying requirements](04-clarifying-requirements.md)
- **Next:** [1.6 Common mistakes and red flags](06-common-mistakes-and-red-flags.md)
