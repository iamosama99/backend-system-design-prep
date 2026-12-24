# 1.3 45-minute time plan

## Quick Reference

| | |
|---|---|
| Working time | A 45-minute slot gives about 35-38 minutes of design after intros and your own questions |
| Requirements + estimation | ~5-7 min |
| Storage + high-level design + API | ~11-13 min |
| Detailed design (the deep dive) | ~12-14 min, the largest block |
| Evaluation + wrap-up / other lengths | ~5-6 min; for 35 or 60 minutes, change the deep dives, not the requirements |

## What Is This?

A rough budget for how to spend a 45-minute design interview across RESHADED's steps (1.2), so that the parts carrying the most scoring weight — detailed design and evaluation — don't get squeezed out by the parts that come first.

## Why Does It Exist?

Every step in RESHADED could expand to fill the entire session if left unchecked: requirements can always get one more clarifying question, estimation can always get one more significant figure. Without a rough internal clock, it's easy to spend half the interview on the first two steps and reach the end with no time for the technical depth that's actually being scored. A time plan isn't a rigid schedule to announce to the interviewer — it's a budget to keep roughly in your head so you notice when you're behind.

## How It Works

### Minutes per step, for a 45-minute session

A "45-minute" interview rarely gives you 45 minutes of design. Introductions take a few minutes at the start and the interviewer usually leaves about five at the end for your questions, so plan for roughly 35-38 working minutes. The budget below fits that window; the minutes in the diagram count from the moment the prompt is given.

| Step | Minutes | What you're producing |
|---|---|---|
| Requirements | 3-4 | 3-5 core features, key non-functional numbers, an out-of-scope list |
| Estimation | 2-3 | Only the numbers that drive a decision later |
| Storage schema + High-level design | 8-9 | Tables/records, the component diagram |
| API design | 3-4 | The main endpoints, enough to make the architecture concrete |
| Detailed design | 12-14 | The deep dive(s) — this is where senior signal mostly comes from |
| Evaluation | 3-4 | Bottlenecks, failure modes, a check against the requirements |
| Wrap-up | 2 | A short summary: what was built, known weak points, what you'd do with more time |

```mermaid
graph LR
  A[0-4 min: Requirements] --> B[4-7 min: Estimation]
  B --> C[7-16 min: Storage + high-level design]
  C --> D[16-19 min: API design]
  D --> E[19-32 min: Detailed design]
  E --> F[32-38 min: Evaluation + wrap-up]
```

### Check-ins with the interviewer

Rather than silently following your own clock, narrate checkpoints: "I want to spend the next ten minutes on how the feed is ranked — does that match what you want to see, or is there another area you'd rather I go deeper on?" This does two things — it keeps the interviewer's expectations aligned with where you're spending time, and it gives them a natural opening to redirect you if your instinct about what's "the point" of the problem is wrong.

**Check yourself:** At minute 18 the interviewer asks you to spend more time on the API's pagination. Which later step should shrink to pay for it?

### Recovering when behind

If you notice you're behind schedule, the fix is to cut scope, not quality. Cut in this order: first shrink the API design to the one or two endpoints that matter, then drop the second deep dive, then defer a feature to the out-of-scope list you set in Requirements. Don't cut the evaluation or the wrap-up summary; they are short and they carry the signal that you can judge your own design. Say what you're cutting and why ("I'll focus the deep dive on the ranking pipeline rather than also covering notifications, given the time left") rather than silently rushing every remaining step and producing a shallow version of all of them.

### 35- and 60-minute variants

A 35-minute session compresses hardest on requirements and estimation — move faster to assumptions, confirm them briefly, and get to the architecture sooner — while still protecting at least one real deep dive and a wrap-up; a session with zero depth and zero evaluation, even if every box got drawn, under-delivers on signal. A 60-minute session doesn't need more requirements gathering; the extra time goes to a second deep dive, more thorough evaluation (walking through two or three distinct failure scenarios instead of one), or discussing how the design evolves at 10x the original scale.

**Check yourself:** Given only 35 minutes, would you rather keep two shallow deep dives or one deep one?

## Trade-offs

- **A strict internal schedule vs a flexible one:** a strict schedule protects against running out of time but can feel mechanical if followed too literally mid-conversation; a flexible one adapts better to where the interviewer steers you but risks losing track of the clock entirely.
- **Narrating check-ins vs just managing time silently:** narrating costs a few seconds and some perceived certainty, but keeps the interviewer aligned and gives you a chance to be redirected before wasting ten minutes in the wrong place.

## Gotchas

- Spending so long on requirements, estimation, and the high-level design that there's no time left for a deep dive — which is where most of the signal a senior or staff candidate needs to show actually comes from.
- Going quiet for a minute or more while thinking through a hard part — narrate the thinking, even half-formed, rather than leaving the interviewer watching silence with no sense of whether you're stuck or making progress.
- Running out of time with no summary — ending abruptly mid-detail instead of taking the last two minutes to state the bottlenecks, what you'd change with more time, and what the design does well.

## Interview Questions

**Q (High): You're at minute 25 of 45 and just starting the high-level design. What do you do?**

Answer: Cut scope deliberately and say so: commit to a simpler architecture than you might otherwise draw, pick exactly one deep dive instead of the two you'd planned, and say out loud that you're doing this because of time — "given where we are, I'll keep the architecture simple and spend the remaining time on the ranking pipeline, since that's the part most specific to this problem." That protects at least one real deep dive and a short evaluation, instead of rushing every remaining step shallowly.

The trap: Continuing at the original pace and running out of time with no deep dive and no wrap-up at all.

**Q (High): Why does detailed design deserve more time than requirements and estimation combined, even though requirements comes first?**

Answer: Requirements and estimation produce scope and numbers, which are necessary but largely undifferentiated between candidates who've practiced the format — most people converge on similar requirements for TinyURL. Detailed design is where a candidate's actual technical depth shows, and where follow-up questions concentrate, so it's the step most correlated with the signal interviewers are trying to extract.

The trap: Treating every RESHADED step as equally deserving of time just because it's a named step.

**Q (High): The interviewer hasn't said anything for two minutes while you're mid-thought on a hard trade-off. Is silence the right move?**

Answer: No — narrate the thinking even if it's not fully resolved: "I'm weighing whether to shard by user ID or by region here; sharding by user ID keeps queries simpler, but region gets us data locality — let me think through which matters more for this problem's latency requirement." An interviewer watching silence can't tell the difference between productive thinking and being stuck, and loses the chance to nudge you if you're about to go down an unproductive path.

The trap: Thinking the quality of the final decision excuses two minutes of silence it took to get there.

**Q (Medium): How should the time plan change between a 35-minute and a 60-minute version of the same problem?**

Answer: A 35-minute session compresses requirements and estimation the hardest, moving quickly to confirmed assumptions, while still protecting one real deep dive and a short wrap-up. A 60-minute session doesn't add more time to requirements — it adds a second deep dive, a more thorough evaluation across multiple failure scenarios, or a discussion of how the design holds up at a much larger scale.

The trap: Scaling every step proportionally to the extra time, instead of recognizing which steps actually benefit from more depth.

**Q (Medium): Why bother narrating check-ins with the interviewer instead of just managing your own time silently?**

Answer: A check-in ("I'd like to spend the next ten minutes on X — does that sound like the right area?") surfaces a mismatch between what you think the point of the problem is and what the interviewer wants to see, while there's still time to correct course. Finding out at minute 35 that you spent your deep dive on the wrong component is a much more expensive mistake than a five-second question would have prevented.

The trap: Assuming your instinct about what's "the point" of the problem is automatically right and never checking it.

**Q (Medium): You have two minutes left. What do you say?**

Answer: A summary the interviewer can write down: one sentence on what the design does ("posts fan out to cached timelines, celebrities are merged at read time"), the two or three bottlenecks or risks you know about ("the fan-out workers lag during spikes; the timeline cache is the availability risk"), and what you'd do next with more time ("rate-limit fan-out per author, add a second region"). It shows you can judge your own design, which is a large part of the senior signal.

The trap: Using the last two minutes to squeeze in one more detail of the deep dive, so the interview ends mid-sentence with no summary of bottlenecks or next steps.

**Q (Low): Is it a bad sign to run slightly over on one step if you make it up later?**

Answer: Not inherently — the budget is a guide, not a hard rule, and running five minutes over requirements because the interviewer added an unusual constraint is fine if you compress elsewhere and still reach a deep dive and a wrap-up. What matters is the total shape of the session, not hitting every checkpoint exactly.

The trap: Treating the per-step minutes as fixed rules rather than a rough allocation to recover toward.

## Self-Assessment

- [ ] State the rough minute budget for each RESHADED step in a 45-minute session, without looking.
- [ ] Describe what you'd cut, in order, if you were running 10 minutes behind at the halfway point.
- [ ] Explain why detailed design gets the largest time allocation.
- [ ] Give an example of a spoken check-in you'd use with an interviewer mid-session.

## Links

- **Builds on:** [1.2 The RESHADED framework](02-reshaded-framework.md)
- **Next:** [1.4 Clarifying requirements](04-clarifying-requirements.md)
