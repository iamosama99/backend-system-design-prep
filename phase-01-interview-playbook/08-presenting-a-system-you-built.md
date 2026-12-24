# 1.8 Presenting a system you built

## Quick Reference

| | |
|---|---|
| Round type | A deep-dive on a real system from your own experience, probed with "why not X?" follow-ups |
| Structure | Context, problem, constraints, design, your role, results, what you'd change |
| Choosing the project | One with real scale, a real decision you made, and a result you can quantify |
| Biggest risk | "We" everywhere, so your own contribution is unclear |

## What Is This?

A round where, instead of a hypothetical prompt, you walk the interviewer through a system you actually built or worked on, and they probe it with follow-up questions the way they'd probe a hypothetical design — testing whether your real decisions hold up under the same scrutiny (1.1).

## Why Does It Exist?

A hypothetical design problem shows how you reason about a scoped, clean prompt; this round shows whether you can do the same thing under the messier conditions of a real system — ambiguous constraints, legacy decisions you inherited, trade-offs made under a deadline. It's also a check on whether what's on your resume reflects real understanding: an interviewer who asks "why didn't you use a queue there?" is testing whether you actually made that call and can defend it, not just whether a queue appears somewhere in the system you're describing.

## How It Works

### Choosing the project

Pick a system where you can point to a real decision you made and a real number describing its result — scale handled, latency improved, cost reduced, an incident avoided. A project you only observed, or where every interesting decision was made by someone else before you joined, gives you little to defend under follow-up questions. A smaller system where you made the calls and know every trade-off cold is a stronger choice than a bigger, more impressive-sounding one you can't go deep on. Match the scope to the level you're interviewing for: a senior story can be one service you designed; a staff story usually spans several teams or systems, with you setting the direction.

**Check yourself:** For a project you'd present, can you name one decision in it you'd defend differently today than you did at the time?

### A structure

1. **Context** — what the system was for, who used it, roughly what scale.
2. **Problem** — what specifically needed solving (a bottleneck, a new requirement, a failure that kept recurring).
3. **Constraints** — what limited the solution space: a deadline, an existing architecture you couldn't rewrite, a team size, a budget.
4. **Design** — what you built, with a diagram if you can sketch one from memory.
5. **Your role** — specifically what you decided and built, separated from what the team or others around you did.
6. **Results** — a number: latency improved from X to Y, cost dropped by Z%, an incident class eliminated.
7. **What you'd change** — in hindsight, with better information or more time, what you'd do differently now.

```mermaid
graph LR
  C[Context] --> P[Problem]
  P --> Co[Constraints]
  Co --> D[Design]
  D --> R[Your role]
  R --> Res[Results]
  Res --> W[What you'd change]
```

### Preparing a diagram

Having a diagram ready — even a simple one sketched from memory, not pulled from an actual internal doc — gives the interviewer something concrete to point at when asking a follow-up ("why does this service call that one synchronously?"). Walking through a system purely verbally, with no visual anchor, makes it harder for both of you to stay oriented once the questions start probing a specific part.

### Pacing and confidentiality

Give the whole story in about five minutes, then stop and let the interviewer pick where to dig. A twenty-minute monologue leaves no time for the follow-ups the round is scored on. Don't reveal anything your employer would treat as confidential: rename internal systems ("our order service"), round figures ("tens of thousands of requests a second"), and say you're doing it. Interviewers expect this; what they don't accept is vagueness about your own decisions.

### Handling "why not X?"

The interviewer's main tool here, same as in a hypothetical design (1.1), is the follow-up — "why didn't you just cache this?", "why not use a queue instead of calling synchronously?" The strongest answer names the real constraint that ruled the alternative out at the time ("we considered a queue, but the team didn't have one in production yet and the deadline didn't allow standing one up"), not a technical-sounding justification invented on the spot to sound more decisive than the real reason was. If, in hindsight, the alternative would genuinely have been better, saying so plainly — and folding it into "what you'd change" — is a stronger answer than defending the original decision past the point it holds up.

**Check yourself:** An interviewer asks "why not just shard the database?" about a system you built that doesn't shard. What's the honest range of good answers?

## Trade-offs

- **Choosing an impressive-sounding project vs one you can go deep on:** a bigger, more impressive system sounds better in the first thirty seconds, but if you can't defend its decisions under follow-up, the round collapses once the questions start; a smaller system you know completely holds up much better.
- **Crediting the team accurately vs over-claiming:** over-claiming ("I built X") when it was really a team effort risks a follow-up question exposing that you can't actually explain a part you claimed; under-claiming ("we built X") so consistently that your own contribution disappears leaves the interviewer unable to evaluate you specifically.

## Gotchas

- "We" everywhere in the description, so the interviewer can't tell what you specifically decided or built versus what the rest of the team did — be ready to say "I decided X" and "the team decided Y" distinctly.
- No numbers for scale or results — "it got faster" and "it handled a lot of traffic" aren't verifiable or memorable; "p99 dropped from 800ms to 120ms" and "handled 50k requests/second at peak" are.
- No answer to "what would you do differently?" — treating the original design as beyond reconsideration reads as a lack of growth or self-awareness, where the stronger answer treats hindsight as useful information, not as an admission of failure.

## Interview Questions

**Q (High): Five minutes into your story, the interviewer stops you: "You keep saying 'we'. What did you personally do?" How do you answer?**

Answer: Name your own decisions and work, separately from the team's: "I designed the partitioning scheme and wrote the migration that moved 2 billion rows without downtime; a teammate built the consumer service; the choice of Kafka was made before I joined." Then go on using "I" for your parts. The interviewer is scoring you, not the team, and can't do that if every decision belongs to "we."

The trap: "It was really a team effort, we all worked on everything," which leaves the interviewer with nothing of yours to evaluate.

**Q (High): How do you handle a follow-up question about a decision you didn't personally make, on a system you're presenting?**

Answer: Say so directly — "that was decided before I joined the project" or "a teammate owned that part" — and then either explain what you understand about the reasoning if you do, or say plainly that you don't know the full reasoning behind it. Inventing a justification for someone else's decision to avoid admitting you didn't make it is risky, because a good follow-up question can expose that the justification doesn't hold up, which damages credibility more than an honest "I wasn't the one who decided that" would have.

The trap: Claiming ownership of a decision under follow-up pressure, rather than being precise about what was and wasn't yours.

**Q (High): The interviewer asks "why didn't you just use a message queue here?" about a synchronous call in your system. What makes a strong answer versus a weak one?**

Answer: A strong answer names the real constraint at the time — team didn't run a queue in production yet, the deadline didn't allow standing one up, the call genuinely needed an immediate response the caller depended on — and, if honest hindsight says a queue would now be better, says so and connects it to what you'd change. A weak answer invents a technical-sounding reason on the spot that doesn't actually match what happened, which a further follow-up ("so you considered the ordering guarantees you'd lose?") is likely to expose as not having been a real consideration at the time.

The trap: Manufacturing a retroactive technical justification instead of being honest about the real, possibly mundane, constraint.

**Q (High): How specific should "results" be if you don't remember the exact numbers?**

Answer: Specific enough to be useful and honestly qualified if approximate — "latency dropped by roughly half, from somewhere around 500ms to around 250ms, as best I recall" is far more useful than "it got a lot faster," and is honest about the precision you actually have. Fabricating a precise-sounding number you don't actually remember is riskier than an honestly approximate one, since a follow-up asking how that number was measured can expose a fabricated figure.

The trap: Either giving no number at all, or giving an overly precise one you don't actually have confidence in.

**Q (Medium): Why does "what would you do differently?" matter as much as the original design?**

Answer: It tests whether you've continued to reason about the system after shipping it, rather than treating the original decision as final and unexaminable — which is close to the same skill the rest of the interview is testing: can you evaluate a design and name its weaknesses. A candidate with no answer here either hasn't reflected on the system since, or is reluctant to name a flaw in their own past work, both of which are weaker signals than a thoughtful "with what I know now, I'd probably have done X instead, because Y."

The trap: Treating the question as an invitation to criticize the whole project, rather than naming one or two specific, considered changes.

**Q (Medium): Should you prepare more than one project for this round?**

Answer: Yes, if possible — different interviewers may probe different angles (scale, a tricky trade-off, a failure handled well), and having a second project ready covers the case where the first one doesn't fit what they want to dig into, or where a follow-up reveals you know the first one less deeply than you thought going in.

The trap: Preparing only one project in exhaustive depth and having no fallback if the conversation needs a different angle than that project offers.

**Q (Low): Does the system you present need to have been successful?**

Answer: No — a system that had real problems, including ones you didn't fully solve, can be a strong choice if you can speak honestly about what went wrong, what you learned, and what you'd do differently; that can show more self-awareness than a cleanly successful story with no interesting tension in it.

The trap: Only considering unambiguous successes, and ruling out a more interesting, more honestly complicated project because it didn't end perfectly.

## Self-Assessment

- [ ] Walk through one real project using the seven-part structure, out loud, in under five minutes.
- [ ] State two specific numbers (scale and result) for that project, approximate if necessary.
- [ ] Name one decision in that project you'd now make differently, and why.
- [ ] Practice distinguishing "I decided" from "we decided" for every major choice in that project's story.

## Links

- **Builds on:** [1.1 How the interview works](01-how-the-interview-works.md)
- **Next:** [2.1 What happens when you type a URL](../phase-02-fundamentals/01-what-happens-when-you-type-a-url.md)
