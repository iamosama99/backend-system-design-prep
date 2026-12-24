# 1.2 The RESHADED framework

## Quick Reference

| | |
|---|---|
| What it is | A memorable order for a design problem: **R**equirements, **E**stimation, **S**torage schema, **H**igh-level design, **A**PI design, **D**etailed design, **E**valuation, **D**istinctive component |
| What it's for | Giving you a structure to drive the conversation with, not a checklist to recite |
| When to reorder | Rarely — but Estimation can move after High-level design if the numbers aren't needed until then |
| When to skip a step | When a step produces nothing new for this specific problem — never skip Evaluation |

## What Is This?

RESHADED is an acronym for the eight steps most system design answers move through: Requirements, Estimation, Storage schema, High-level design, API design, Detailed design, Evaluation, and Distinctive component. It's the backbone this repo's design-problem pages (phase 11) are built on, and it's the structure to default to in an actual interview.

## Why Does It Exist?

A 45-minute conversation with no structure drifts — candidates either dive straight into boxes and arrows with no agreed scope, or stall for ten minutes asking questions that never turn into a design. RESHADED exists to give you a default order that produces, in sequence, exactly the things an interviewer needs to see: a scoped problem, numbers that justify later decisions, a storage model, an architecture, the contract between client and system, the parts worth going deep on, a check that the design actually works, and the one piece that makes this problem different from a generic CRUD service. It's a tool for pacing yourself, not a script to follow blindly.

**Check yourself:** Why does Estimation come before High-level design instead of after it?

## How It Works

### The eight steps

1. **Requirements** — functional (3-5 core features), non-functional (scale, latency, availability, consistency numbers), and an explicit out-of-scope list (1.4).
2. **Estimation** — traffic, storage, bandwidth, derived from the requirements' numbers, kept to only what will actually inform a decision (4.1-4.5).
3. **Storage schema** — the tables or records, the primary access pattern, and the database type the access pattern points to (5.5, 6.1).
4. **High-level design** — the component diagram: load balancer, app servers, cache, database, queue, and how they connect, drawn and narrated together.
5. **API design** — the endpoints and payloads a client would actually call, which forces the high-level design to be concrete.
6. **Detailed design** — the one or two components the problem is actually testing (the deep dives listed for that problem) explored in real depth.
7. **Evaluation** — walking the design back against the requirements: does it meet the numbers, where are the single points of failure, what happens when a component goes down.
8. **Distinctive component** — the part of this specific problem that a generic design wouldn't need, named explicitly so the interviewer sees you recognize what makes this problem different.

### A short worked walkthrough

For a rate limiter: Requirements (limit API calls per user, 429 on excess, works across a fleet) → Estimation (requests/second, number of distinct keys) → Storage schema (a counter per key in Redis) → High-level design (clients → API gateway → rate limiter service → Redis) → API design (the gateway's internal check, not a public endpoint) → Detailed design (the algorithm: token bucket vs sliding window, and the atomic increment-and-check in Redis) → Evaluation (what happens if Redis is down — fail open or closed) → Distinctive component (the algorithm choice and its race condition is what makes this problem different from "any service with a database").

```mermaid
graph TD
  R[Requirements] --> E[Estimation]
  E --> S[Storage schema]
  S --> H[High-level design]
  H --> A[API design]
  A --> D1[Detailed design]
  D1 --> EV[Evaluation]
  EV --> D2[Distinctive component]
```

### When to reorder or skip a step

The order is a default, not a law. Estimation is sometimes more useful once the high-level design exists, because then the numbers can target a specific decision ("is one Redis instance enough, or do we need to shard it?") instead of being abstract. A storage schema step can shrink to a sentence for a problem with no real persistence story. What should never be skipped is Evaluation — it's the step that catches a design that looks complete but doesn't actually satisfy the requirements agreed on in step one, and skipping it is one of the most common reasons a design falls apart under a follow-up question.

**Check yourself:** For a design problem with almost no persistence (say, a stateless gateway that only authenticates and routes requests), what happens to the Storage schema step?

### How it compares with other frameworks

The other common shape is four steps: understand the problem and agree scope, propose a high-level design and get buy-in, deep-dive into a few components, then wrap up with bottlenecks and improvements. The content is largely the same. RESHADED splits the first two steps into Requirements, Estimation, Storage schema, High-level design and API design, and splits the wrap-up into Evaluation and Distinctive component. Naming more steps makes it easier to notice when one has been skipped. Folding the self-check into a general wrap-up makes it easy to drop when time runs short, so RESHADED keeps Evaluation as its own step.

## Trade-offs

- **Following the order strictly vs adapting it:** strict ordering is predictable and easy to practice, but a problem that doesn't fit the mold (a very storage-light or very estimation-light problem) forces an awkward step if followed rigidly; adapting it risks losing structure if done without discipline.
- **Spending time on every step vs weighting by what the problem needs:** giving every step equal time wastes minutes on steps that add nothing for this problem and starves the ones that matter (usually Detailed design and Evaluation).

## Gotchas

- Working through all eight steps as a script regardless of whether a step adds anything for this specific problem — a staff-level signal is skipping a step on purpose and saying why, not omitting it by accident.
- Spending ten minutes on estimation that produces numbers no later decision actually uses.
- Never returning to Evaluation, so a design that looks finished is never checked against the requirements it was supposed to satisfy — and a follow-up question exposes a gap that a minute of self-review would have caught.

## Interview Questions

**Q (High): Why does Evaluation matter even when the design "looks done"?**

Answer: A design can be internally consistent and still miss a requirement agreed on in step one — a latency target the chosen database can't hit, an availability number undermined by a component with no redundancy. Evaluation is the step where you deliberately check the design against those original numbers and name the failure modes, instead of assuming that drawing all the boxes means the job is finished.

The trap: Treating a complete diagram as proof the design is correct, with no explicit check against the requirements.

**Q (High): When is it reasonable to skip or shrink one of the eight steps?**

Answer: When that step would produce nothing specific to this problem — a Storage schema step for a design with almost no persistence, or an Estimation step for a problem where no later decision depends on the numbers. The signal to an interviewer is stronger when you say "I'm skipping detailed estimation here because nothing downstream depends on the exact numbers" than when you silently work through it anyway, or silently skip it and hope no one notices.

The trap: Skipping a step by omission, without naming that you're doing it and why — which reads as having forgotten it, not as a deliberate call.

**Q (High): How does RESHADED change for an infrastructure design prompt (a rate limiter) versus a product design prompt (TinyURL)?**

Answer: The shape is the same, but the weight shifts: a product prompt spends more time in Requirements, Storage schema and High-level design because there's more product surface to scope; an infrastructure prompt compresses those and spends most of its time in Detailed design, since the problem's whole point is the mechanism (an algorithm, a data structure) rather than an end-to-end product.

The trap: Giving an infrastructure prompt the same broad, shallow treatment as a product prompt, leaving no time for the depth it's actually testing.

**Q (Medium): A candidate spends the first 15 minutes of a 45-minute session on Requirements and Estimation. Is that a problem?**

Answer: Likely yes — those two steps together should usually take about 5–7 minutes (1.3), leaving the rest for the architecture, detailed design, and evaluation where most of the scoring signal lives. Fifteen minutes there is a sign of either over-asking questions that don't change the design, or over-polishing estimates with no decision riding on them.

The trap: Treating thoroughness in the early steps as inherently good, without noticing it's crowding out the later steps that matter more.

**Q (Medium): What does "Distinctive component" actually add that isn't already covered by Detailed design?**

Answer: Detailed design walks through the deep dives a problem calls for; Distinctive component is the explicit naming of *why* those deep dives exist — what makes this problem different from a generic service with a database and a cache. For TinyURL, that's key generation; for a rate limiter, it's the algorithm and its race condition. Naming it signals you understand what the interviewer is actually testing, not just that you can describe a mechanism.

The trap: Describing the mechanism in Detailed design without ever stepping back to say what makes this particular problem need it.

**Q (Medium): You're designing a rate limiter. Do you still walk through Storage schema and API design as separate steps?**

Answer: Not as full steps. The "schema" is one line (a counter or token bucket per key, with a TTL, in Redis) and the "API" is one internal check the gateway calls (allow or reject, plus the headers to return). Say both in a sentence each, say why you're moving on ("there's no real data model here; the interesting part is the algorithm"), and spend the time on Detailed design and Evaluation, where this problem is actually tested.

The trap: Drawing a table for the counters and listing REST endpoints for a rate limiter because "RESHADED says S comes next", spending five minutes on steps that add nothing for this problem.

## Self-Assessment

- [ ] Recite the eight RESHADED steps in order, without looking.
- [ ] Explain what each step produces, in one sentence per step.
- [ ] Give an example of a step you'd skip for a specific problem, and say why out loud.
- [ ] Explain why Evaluation should never be skipped.

## Links

- **Builds on:** [1.1 How the interview works](01-how-the-interview-works.md)
- **Next:** [1.3 45-minute time plan](03-45-minute-time-plan.md)
