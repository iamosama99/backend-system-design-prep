# 1.7 Mid vs senior vs staff

## Quick Reference

| Level | Must show |
|---|---|
| Mid | A correct end-to-end design for a well-scoped problem |
| Senior | The above, plus failure modes, trade-offs with real alternatives, and depth on at least one component |
| Staff | The above, plus cost, operability, evolution over time, and cross-team or organizational implications |

## What Is This?

How the bar for a system design interview shifts with the seniority of the role being hired for — not a different test, but a different depth and breadth expected from the same format.

## Why Does It Exist?

The same prompt ("design TinyURL") is given to candidates at very different levels, because the format itself scales: a correct, complete, boxes-and-arrows design is a real achievement for a mid-level candidate and a baseline, unremarkable one for a staff candidate. Knowing what's expected at your target level stops you from either under-delivering (staying shallow when more is expected) or over-correcting (going deep on a corner the interviewer doesn't care about, while the core design stays unfinished).

## How It Works

### What each level must show

A **mid-level** candidate needs to produce a correct, complete design for a well-scoped problem: the right storage choice for the access pattern, a sensible architecture, no glaring single point of failure, and the ability to explain it clearly. This is already a real bar — most of the mistakes in 1.6 are ways of failing to clear it. A mid-level candidate can still pass if the interviewer has to steer them with a few hints.

A **senior** candidate is expected to do all of that and also: discuss what happens when individual components fail, present real alternatives for the major decisions with their trade-offs (1.5), and go genuinely deep on at least one component the problem calls for, not just describe it at a surface level. Depth here usually means engaging with a specific mechanism — the race condition in a rate limiter, the replication lag anomaly in a particular read pattern — not just naming that the mechanism exists. A senior candidate is also expected to drive: finding the bottlenecks and failure modes without being prompted, rather than waiting for the interviewer's hints.

A **staff** candidate is expected to add a layer beyond the system itself: cost awareness (3.8), operability (can this be run and debugged by an on-call engineer at 3am), how the design evolves as scale grows by an order of magnitude or as requirements change, and — where relevant — the organizational implications of a design choice (does this require a new team, does it create a dependency between two teams that didn't have one before). A staff candidate also shapes the problem itself: questioning a requirement that makes the design much harder for little value, and describing how to get from the system that exists today to the new one (a migration plan, not just an end state). Staff-level signal is as much about judgment on what *not* to build yet as it is about technical depth. Interviewers rate against a level, so a correct design that shows none of these layers is often offered one level down rather than rejected outright.

```mermaid
graph TD
  M[Mid: correct end-to-end design] --> S[Senior: + failure modes, trade-offs, one deep component]
  S --> St[Staff: + cost, operability, evolution, org implications]
```

### Depth vs breadth by level

Breadth — covering every part of RESHADED reasonably — matters at every level, since an incomplete design caps the score regardless of how deep any one part goes. What changes is how much additional depth is expected once that breadth is covered: a mid-level session can end with a solid, complete architecture and no further probing needed; a senior or staff session is expected to keep going into follow-ups after the base design is done, and the candidate's performance under those follow-ups is where the level distinction actually gets made.

**Check yourself:** A senior candidate produces a complete, correct design with time to spare and the interviewer has no more follow-ups. Is that itself a red flag?

### Signalling your level without overreaching

The failure mode in both directions is common: a senior candidate who stays entirely at the level of boxes and arrows, never going deep on anything, under-signals relative to the bar for that level even with a technically correct design. A candidate — often one who's over-prepared on one topic — who goes deep on a niche area before the end-to-end design even works signals poor judgment about sequencing, which itself undercuts the depth they're trying to show. The fix in both cases is the same: get the full design to a working state first, then go deep where the problem (not your personal specialty) calls for it.

A staff candidate who never mentions cost, operability, or evolution — staying entirely at the technical design level the whole session — under-signals for that level even if the technical design itself is excellent, because staff-level judgment is specifically about the layer above the technical design.

**Check yourself:** You're interviewing for senior, the end-to-end design works at minute 20, and you know LSM compaction well. When is it right to bring compaction up, and when is it a niche detour?

## Trade-offs

- **Going deep early vs finishing the end-to-end design first:** depth shown before the overall design is complete risks running out of time with an unfinished architecture, which caps the score regardless of how good the deep part was; finishing the design first and then going deep uses the time better, but requires enough pacing discipline to not get absorbed early (1.3).
- **Volunteering staff-level topics (cost, operability) vs waiting to be asked:** volunteering them signals the judgment proactively, which is the point; waiting to be asked risks the session ending before they come up at all, especially in a compressed 35-minute format.

## Gotchas

- A senior candidate staying at the level of boxes and arrows the entire session, with no real depth on any component, which under-delivers relative to what the level expects even with a technically sound diagram.
- Going deep on a niche area — often one that happens to be the candidate's specialty — before the end-to-end design actually works, leaving a hole in the base design that a later follow-up question exposes.
- A staff candidate who never discusses operations, evolution, or cost at all, treating the session as a purely technical design exercise when staff-level judgment is specifically about the layer above that.

## Interview Questions

**Q (High): What's the single clearest difference between what a senior and a staff candidate is expected to add to the same design?**

Answer: A senior candidate is expected to go deep on the system's own mechanisms — failure modes, real trade-offs, one component explored thoroughly. A staff candidate is expected to add a layer above the system: what it costs to run, whether it's operable by someone other than its designer, how it evolves as scale or requirements change, and sometimes what it implies for how teams around it are organized. The senior bar is about the system; the staff bar is about the system in the context it will actually live in.

The trap: Treating "staff" as just "senior, but deeper on the same things," rather than a different axis of discussion entirely.

**Q (High): A candidate interviewing for a senior role produces a fully correct, complete design in 25 minutes and the interviewer has to invent extra follow-ups to fill the remaining 20. Is that a strong signal?**

Answer: It's a reasonable signal but not an automatically strong one — a correct, complete design is the baseline a senior candidate needs, and the remaining time is exactly where senior-level depth (failure modes, trade-offs, going deep on one piece) is supposed to come from. If the candidate handles the interviewer's improvised follow-ups well, that's the real senior signal; if they handle them shallowly, the fast initial design doesn't make up for it.

The trap: Treating a fast, correct initial design as if it were the whole interview, when the follow-ups that come after it are where the level distinction is actually made.

**Q (High): How should a staff candidate bring up cost or operability if the interviewer never directly asks about it?**

Answer: Volunteer it at natural points — after proposing a multi-region or heavily replicated design, note the cost implication in a sentence; after a complex mechanism, mention what would make it debuggable by someone on-call who didn't design it. Waiting to be asked risks the topic never coming up at all, especially in a time-constrained session, and staff-level judgment is specifically the kind of thing that's supposed to surface without being prompted.

The trap: Assuming that because the interviewer didn't ask about cost or operability, it isn't part of what's being evaluated.

**Q (Medium): A candidate goes deep on a database internals topic (say, LSM tree compaction) at minute 12, before the end-to-end design is drawn. Is that a good sign?**

Answer: Not necessarily — depth that doesn't serve the problem at hand can read as a memorized topic surfacing regardless of fit, rather than judgment about what this specific design needs. If the end-to-end design is also complete and correct, the extra depth is a bonus; if it came at the cost of an unfinished design, it's a sequencing mistake that outweighs the depth shown.

The trap: Diving into compaction at minute 12, while the read path still isn't drawn, because it's the topic the candidate knows best, and running out of time with the end-to-end design unfinished.

**Q (Medium): What does "evolution over time" mean as a staff-level topic, concretely?**

Answer: Discussing how the design would need to change if a key assumption shifted significantly — 10x the traffic, a new region, a new consistency requirement from a product change — and which parts of the current design would survive that shift unmodified versus which would need to be rebuilt. It shows the design wasn't built as a one-off answer to today's numbers but with an awareness of where its limits are.

The trap: Designing only for the numbers given today, with no sense of where the design would first start to strain.

**Q (Low): Does a staff-level candidate need to know more technologies than a senior one?**

Answer: Not necessarily more technologies — the difference is less about breadth of tools known and more about judgment: when to introduce complexity, what a decision costs beyond its technical merit, and how a system fits into the organization running it. A staff candidate with a narrower toolkit but strong judgment about when to use what they know can outperform one who knows more tools but applies them without that judgment.

The trap: Preparing for a staff-level interview by learning more technologies rather than practicing the judgment of when and why to use the ones already known.

## Self-Assessment

- [ ] State, from memory, what's added at each level beyond the one below it.
- [ ] Give an example of a staff-level comment (cost, operability, or evolution) you'd volunteer for a design you know well.
- [ ] Identify, for a practiced design, the one component worth going deep on at senior level and why.
- [ ] Describe the sequencing mistake of going deep before the end-to-end design works, and how to avoid it.

## Links

- **Builds on:** [1.1 How the interview works](01-how-the-interview-works.md)
- **Next:** [1.8 Presenting a system you built](08-presenting-a-system-you-built.md)
