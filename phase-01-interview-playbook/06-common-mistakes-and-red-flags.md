# 1.6 Common mistakes and red flags

## Quick Reference

| | |
|---|---|
| Over-engineering | Components added "just in case," with no requirement driving them |
| Under-engineering | No redundancy, no plan for failure, a design that only works when everything goes right |
| Estimates that contradict the design | Numbers from Estimation that the architecture quietly ignores |
| Name-dropping | A tool named with no explanation of what it does or why it's there |
| Not listening, defensiveness | Ignoring a stated constraint, or treating a hint or pushback as an attack instead of information |

## What Is This?

A catalogue of the mistakes that show up most often in system design interviews, independent of which specific problem is being solved — the patterns an interviewer is trained to notice regardless of the prompt.

## Why Does It Exist?

Most of what goes wrong in a design interview isn't a wrong fact about a specific technology — it's a handful of recurring patterns in how candidates reason and communicate. Knowing the list in advance makes them easier to catch in yourself mid-interview, which is a cheaper fix than learning any single additional technology.

## How It Works

### Over- and under-engineering

Over-engineering adds components the stated requirements don't call for — a message queue for a flow with no real asynchrony, a multi-region deployment for a single-region product with no stated latency or compliance need, sharding at a scale that doesn't require it (6.8's trap). Under-engineering is the opposite failure: a design with a single instance of everything, no replication, no plan for a component failing, that only works in the version of the world where nothing ever breaks. Both come from not grounding the design in the actual requirements agreed on in step one.

```mermaid
graph LR
  R[Stated requirements] --> D{Design choice}
  D -->|matches needs| OK[Right-sized]
  D -->|adds beyond needs| OE[Over-engineered]
  D -->|ignores failure| UE[Under-engineered]
```

### Ignoring failure modes and single points of failure

A design that's never asked "what happens when this component is down" hasn't actually been evaluated (the Evaluation step in 1.2 exists specifically to force this). A load balancer, a cache, a database with no replica, a single queue consumer — each of these, left unexamined, is a single point of failure that an interviewer is very likely to probe directly.

**Check yourself:** Pick any component from a design you've practiced and ask yourself right now what happens when it's unavailable.

### Estimates that contradict the design

If Estimation produced "40,000 reads/second" and the design then has no cache and a single database instance, the numbers and the architecture disagree: one Postgres instance serves a few thousand to tens of thousands of simple queries a second (4.1), so that read rate needs a cache or several replicas, and an attentive interviewer will notice the gap immediately. Estimates exist to be used — a number stated early and never referenced again is a sign the estimation step was performed as a ritual, not as an input to the design (1.2's trap).

### Name-dropping tools

Saying "I'd use Kafka here" without being able to explain what a partition is, why ordering only holds within one, or what happens if a consumer falls behind, is quickly exposed by a single follow-up question. Name a tool only when you can defend the one or two properties that make it the right fit — and if you can't, naming a simpler, less impressive-sounding option you do understand is the stronger answer.

### Not listening

Re-asking something the interviewer already told you, or designing in a direction they explicitly steered you away from a few minutes earlier, signals that their input isn't being incorporated — which matters because driving the conversation (1.1) is supposed to be a back-and-forth, not two monologues running in parallel. Asking for a repeat or a clarification is not the same thing: it's normal, and far cheaper than guessing. The red flag is re-asking something that was clearly answered a few minutes ago.

### Defensiveness

Treating a follow-up question or hint as a challenge to be defended against, rather than as information to use, shows up as arguing with "what if this cache goes down?" instead of exploring it, or doubling down on a choice after the interviewer has pointed out a real flaw in it. The stronger response to being wrong is quickly updating and explaining the new reasoning, not holding a position past the point it still makes sense.

**Check yourself:** An interviewer says, "are you sure that handles the case where two requests arrive at once?" What's the defensive response, and what's the better one?

## Trade-offs

(This page is a catalogue of mistakes rather than a technique with its own trade-offs; the closest thing to one is calibrating how much to add beyond the stated requirements.)

- **Adding a small amount of headroom vs strictly matching stated requirements:** some margin above the literal numbers given is reasonable and expected; the line into over-engineering is components that serve no requirement at all, stated or reasonably inferred.

## Gotchas

- Adding components "just in case" with no requirement behind them — every box in the diagram should be traceable to something the system actually needs to do.
- Naming a tool you can't explain under a single follow-up question — if asked "why that one, specifically?", you need an answer more specific than its reputation.
- Arguing with a hint instead of exploring it — a hint is nearly always useful information, not an attack on the design so far.

## Interview Questions

**Q (High): How can you tell, in your own design, whether you've over-engineered a component?**

Answer: Trace it back to a specific stated requirement — if a message queue, a cache, or a second region exists because a number or a feature from Requirements genuinely needs it, it's justified; if it's there because "that's what a scalable system has," it's probably over-engineering. The test is whether removing the component would violate something the interviewer and you agreed on earlier.

The trap: Justifying a component with "it's best practice" instead of a specific requirement it satisfies.

**Q (High): You've just finished describing a design with a single database instance and no replica, for a system you estimated needs 99.9% availability. What's the gap, and how do you fix it?**

Answer: A single unreplicated database is a single point of failure that directly contradicts a 99.9% availability target — if that instance goes down, the whole system is down until it recovers, and no single-server setup realistically hits 99.9% on its own. The fix is a replica (6.7) with a failover plan, which should be named explicitly as closing that specific gap between the stated requirement and the design.

The trap: Stating a strong availability number in Requirements and then never revisiting it when the design doesn't actually support it.

**Q (High): The interviewer asks, "what happens if the cache goes down?" and your actual answer is "it shouldn't." What's wrong with that, and what should you say instead?**

Answer: "It shouldn't" isn't an answer to a failure-mode question — the interviewer is asking what happens when it does, not whether it's likely. The better answer names the actual behavior: requests fall back to the database directly, which now has to absorb load it was previously shielded from, and if that load is more than the database can take, you get a thundering herd; naming that risk and a mitigation is the real answer: shed or rate-limit load to the database and coalesce duplicate requests while the cache is down, run the cache with replicas so one node failing doesn't empty it, and warm it before sending full traffic back.

The trap: Treating "that shouldn't happen" as a sufficient response to a direct failure-mode question.

**Q (Medium): You said "events go through Kafka." The interviewer asks how ordering works and what happens when a consumer falls behind. What does a passing answer sound like?**

Answer: Ordering holds only within a partition, so you pick a partition key that keeps related events together (all events for one order go to the same partition) and accept no ordering across keys. A slow consumer doesn't lose data: messages stay in the log until the retention limit, the consumer's lag grows, and you fix it by adding consumers (up to one per partition) or speeding up processing. If lag outlasts retention, unread messages are deleted. If you can't say this much, name a tool you can defend, such as "a queue with at-least-once delivery," and describe its properties instead.

The trap: Answering the follow-up with the tool's reputation ("Kafka is built for scale, it handles that") because the name was dropped without knowing how it works.

**Q (Medium): You've put a cache in front of the database. The interviewer asks "what if you just added read replicas instead?" How do you respond?**

Answer: Explore it out loud before deciding. Replicas keep a single source of truth with no invalidation logic, but each one costs a full database server and adds replication lag; a cache is cheaper per read and faster, but adds staleness and a failure mode. Compare the two against this design's numbers, then either keep the cache and say why ("40,000 reads a second would need several replicas; the cache does it with a couple of nodes") or switch, or combine them. The hint may be steering you toward something you missed, such as data that changes too often to cache well.

The trap: "No, the cache is better," defending the original choice before considering the suggestion, which treats a hint as an attack.

**Q (Medium): How do you recover gracefully from realizing, mid-interview, that an earlier decision was wrong?**

Answer: Say so plainly and update it — "actually, now that we've added multi-region, I don't think single-leader replication is the right call anymore; let me switch to [alternative] because [reason]" — rather than quietly hoping it doesn't come up again, or defending it past the point it still holds. Interviewers generally read a clean correction as a strength, not a weakness, because it shows the design is actually being reasoned about live rather than recited.

The trap: Noticing the problem internally and saying nothing, hoping the interviewer doesn't notice either.

## Self-Assessment

- [ ] Name three signs that a component in your design is over-engineered for the stated requirements.
- [ ] Give an example of an estimate from a practiced problem and check whether your design for it actually uses that number.
- [ ] Practice answering "what happens when X fails?" for every major component in a design you know well.
- [ ] Describe, out loud, how you'd respond to a hint you initially disagree with.

## Links

- **Builds on:** [1.5 Talking through trade-offs](05-talking-through-tradeoffs.md)
- **Next:** [1.7 Mid vs senior vs staff](07-mid-vs-senior-vs-staff.md)
