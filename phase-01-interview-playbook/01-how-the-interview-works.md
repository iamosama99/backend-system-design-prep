# 1.1 How the interview works

## Quick Reference

| | |
|---|---|
| Common formats | Product design (TinyURL, Twitter), infrastructure design (a rate limiter, a key-value store), deep-dive on a system you built |
| What's scored | Navigating the problem, the design itself, technical depth, communication, trade-offs |
| Who leads | You do — the interviewer steers, but doesn't drive |
| A hint means | You've missed something or spent too long somewhere — treat it as a signal, not an interruption |

## What Is This?

A system design interview is a 30-60 minute conversation where you're given an open-ended prompt — "design TinyURL," "design a rate limiter," "tell me about a system you built" — and asked to produce an architecture for it out loud, usually on a whiteboard or a shared online canvas. There's rarely one correct answer; the interviewer is watching how you get there as much as what you end up with.

## Why Does It Exist?

Writing correct code under pressure and designing a system that will hold up at scale are different skills, and most companies want evidence of both before hiring for a backend or senior role. A system design round is the proxy for "can this person reason about a problem that has no single right answer, make decisions with incomplete information, and explain those decisions to a teammate" — all things that matter more as scope and seniority grow, and that a coding round doesn't test well.

**Check yourself:** If there's no single correct answer, what is the interviewer actually scoring you against?

## How It Works

### The formats

- **Product design** (TinyURL, Twitter, WhatsApp, Instagram): you're asked to design a recognizable product end to end — requirements, estimation, storage, API, architecture, and a deep dive into whatever's distinctive about it. This is the most common format and what most of phase 11 in this repo covers.
- **Infrastructure design** (a rate limiter, a distributed cache, a key-value store): narrower in scope than a full product, but deeper — the interviewer wants you to get further into the mechanism (consistent hashing, eviction policy, quorum reads) because there's less breadth to cover. Several building blocks in phase 5 are explicitly called out as also asked this way.
- **Deep-dive / "tell me about a system you built"**: instead of a hypothetical prompt, you walk through something real from your own experience, and the interviewer probes it with "why not X?" follow-ups. This tests whether your past decisions hold up under questioning as much as the decisions themselves (see 1.8).

The same RESHADED structure (1.2) underlies the first two formats; the deep-dive format is closer to behavioral, with technical follow-ups layered on.

### What interviewers score

- **Navigating the problem** — do you ask clarifying questions, scope the problem down to something that fits the time, and move through it with a structure, rather than freezing or wandering?
- **The design itself** — is it correct, does it actually satisfy the requirements you agreed on, and does it avoid obvious single points of failure?
- **Technical depth** — when pushed with a follow-up ("what if that cache goes down?"), do you have a real answer, or does the design fall apart under one question?
- **Communication** — can you explain a decision clearly, in a way a teammate (not just another engineer who already agrees with you) could follow?
- **Trade-offs** — for every real decision, can you say what you gave up and why that was the right call for this problem, rather than presenting one option as if it were the only one?

These five show up across almost every company's rubric in some form, even when the exact words differ.

**Check yourself:** Of these five, which one does silence hurt the most? (Communication — an interviewer scoring you can only see what you say out loud, so a correct design reasoned through silently loses much of its credit: the interviewer can't score reasoning they never heard.)

### Driving the conversation

You are expected to lead: propose the next step, make a decision, and move forward, rather than waiting for the interviewer to tell you what to do next. The interviewer's job is to steer when you're off track, push when you need to go deeper, and occasionally inject a constraint ("assume this needs to work across regions") — not to run the session for you. An interview where the candidate waits for direction at every step reads as someone who needs the equivalent of a manager standing over them on the job.

```mermaid
graph LR
  A[Candidate proposes next step] --> B{Interviewer}
  B -->|on track| C[Candidate continues]
  B -->|off track or shallow| D[Hint or follow-up]
  D --> E[Candidate adjusts and continues]
  C --> A
  E --> A
```

### Whiteboards and online tools

In person, this is a physical whiteboard; remotely, it's commonly Excalidraw, Miro, a shared Google Doc, or the interviewing platform's own canvas. The tool matters less than what you put on it: boxes for components, arrows for the direction data flows, and labels for what's inside each box (a database, a cache, a queue) — kept legible and updated as the design evolves, not abandoned after the first five minutes while the rest of the conversation happens only in words.

### How hints work

A hint — "have you thought about what happens if that cache is unavailable?", "how would this handle ten times the traffic?" — is the interviewer's main tool for keeping the session on pace and probing depth where it matters for your level. It almost always means one of: you've missed something the design needs, you've spent too long on a part that isn't the point, or the interviewer wants to see how you handle a wrinkle they've picked deliberately. The right response is to treat it as useful signal and follow it, not to defend the current approach or treat the suggestion as a distraction from where you were going.

**Check yourself:** An interviewer asks "what if two requests arrive for the same key at the same time?" mid-explanation. What are they telling you?

## Trade-offs

- **Breadth vs depth:** spending the full session on requirements and a surface-level architecture leaves no time to show technical depth; going deep on one component in minute ten leaves no end-to-end design to evaluate. Both formats need some of each, in a ratio that shifts with seniority (1.7).
- **Talking vs drawing:** narrating without a diagram makes it hard for the interviewer to follow a design with more than two or three components; drawing without narrating the reasoning behind each box loses the trade-off conversation that's actually being scored.

## Gotchas

- Starting to draw boxes and arrows before requirements are agreed — the design that follows is for a problem that was never actually confirmed, and often has to be redrawn once the real scope comes out.
- Waiting for the interviewer to say what to do next at every step, instead of proposing it yourself and asking for confirmation.
- Treating a hint as an interruption to push back on rather than a signal to act on — arguing with "what about X?" instead of exploring X.

## Interview Questions

**Q (High): The interviewer stays mostly silent for the first ten minutes. What should you be doing, and what would make that silence a problem?**

Answer: You should be driving — asking clarifying questions, stating assumptions out loud, and proposing the next step without waiting to be told. Silence from the interviewer is often intentional, to see whether you can structure the problem yourself. It becomes a problem only if you mistake it for the interviewer having nothing to add and skip asking for confirmation on your scope and assumptions before building on top of them.

The trap: Waiting for the interviewer to break the silence and tell you what to do next.

**Q (High): You get 15 minutes into a design and the interviewer says, "what if this needs to support ten times the traffic?" Is this a sign your design is wrong?**

Answer: Not necessarily — it's commonly a deliberate probe for technical depth, checking whether you understand which parts of your design would need to change (and which wouldn't) at a different scale. Treat it as an invitation to reason about bottlenecks, not as proof the design up to that point was a mistake.

The trap: Scrapping the whole design and starting over instead of extending the existing one to handle the new constraint.

**Q (High): Two minutes in, you already have an architecture in mind for "design a URL shortener." Should you start drawing it?**

Answer: Not yet. Say the idea in one sentence if it helps ("I'm thinking a key-value store behind a cache, but let me pin down scope first"), then agree on the core features, the scale, and what's out of scope. Custom aliases, expiry, analytics and a 100:1 read ratio each change the design; a diagram drawn before they're settled is a design for a problem nobody confirmed, and redrawing it later costs more time than the questions would have.

The trap: Drawing boxes and arrows straight away because it looks decisive, then discovering at minute 15 that the interviewer wanted analytics and expiring links, and redrawing.

**Q (Medium): Halfway through, the interviewer says "assume this now has to work across two regions." You had planned to go deep on the cache next. What do you do?**

Answer: Treat it as the new priority, because it is a signal about what they want to see. Acknowledge it, say what it changes (where the data's primary copy lives, how writes replicate, what a region failure does), adjust the diagram, and only then return to the cache if time allows. If you think the cache matters more, say so and ask, rather than quietly carrying on.

The trap: "Sure, I'll come back to that," then finishing the cache deep dive and never returning to regions, treating the constraint as an interruption instead of the interviewer telling you where the points are.

**Q (Medium): Your interviewer says nothing for a while and then asks a pointed question you don't have a great answer to. How do you respond?**

Answer: Say what you do know, reason out loud toward an answer rather than guessing silently, and be honest about the gap rather than inventing a confident-sounding answer that doesn't hold up to a follow-up. Interviewers generally score how you think under a question you don't have memorized, not whether you have every fact memorized.

The trap: Bluffing with a specific-sounding but made-up number or mechanism instead of reasoning transparently from what you do know.

**Q (Low): Does it matter whether you use a physical whiteboard, Excalidraw, or a Google Doc?**

Answer: Not much — what matters is that the diagram stays legible, labeled, and current as the design evolves, so the interviewer can follow it without you re-explaining the whole thing from scratch. Any of the common tools support that if you keep using them as you talk, rather than drawing once early on and never touching it again.

The trap: Picking a tool and then abandoning it to explain later changes only in words, so the diagram and the conversation drift apart.

## Self-Assessment

- [ ] Name the three common interview formats and how time allocation differs between them (1.2 covers the product vs infrastructure split).
- [ ] List the five things interviewers typically score, without looking.
- [ ] Explain, in one sentence, what a hint usually means and how to respond to it.
- [ ] Describe what "driving the conversation" looks like in the first five minutes of a session.

## Links

- **Next:** [1.2 The RESHADED framework](02-reshaded-framework.md)
