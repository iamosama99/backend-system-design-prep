# 1.4 Clarifying requirements

## Quick Reference

| | |
|---|---|
| Functional requirements | 3-5 core features — enough to design in the time given, no more |
| Non-functional requirements | Scale, latency, availability, consistency, durability — each with a number |
| Access pattern | Read/write ratio and how data is queried, since this drives storage and caching choices |
| Out of scope | Named explicitly, so the interviewer knows what you're deliberately not designing |
| Turning vague goals into numbers | "Fast" becomes "p99 under 200ms"; "a lot of users" becomes "10M DAU" |

## What Is This?

The first step of RESHADED (1.2): turning an intentionally vague prompt ("design Twitter") into a concrete, bounded problem — a short list of features, a set of numeric targets, and an explicit list of what's out of scope — that can actually be designed in the time available.

## Why Does It Exist?

"Design Twitter" has no fixed scope: Twitter the real product has search, ads, direct messages, trending topics, video, and a dozen other systems, none of which fit in 45 minutes. If you start designing without narrowing it down, you either design something far too large to finish, or you design something the interviewer didn't actually want to see, and discover the mismatch halfway through. Clarifying requirements exists to agree on a bounded version of the problem with the interviewer before spending any time on the design itself — so that the thing you build in the next 35 minutes is the thing being evaluated.

**Check yourself:** Why is "an explicit out-of-scope list" worth stating out loud instead of just quietly not mentioning the features you're skipping?

## How It Works

### Functional requirements: 3-5 core features

Pick the handful of features that define the product's core loop — for Twitter, that's roughly: post a tweet, follow a user, view a home timeline, like/retweet. Resist the pull to list everything the real product does; a list of ten features guarantees a shallow design, because the time to design any one of them shrinks as the list grows. If the interviewer doesn't push back on a short list, it's usually because a short, well-chosen list is exactly what they wanted.

### Non-functional requirements, with numbers

Every non-functional requirement needs a number attached, or it isn't actually usable later:

| Vague | Turned into a number |
|---|---|
| "Fast" | p99 latency under 200ms |
| "A lot of users" | 10M daily active users |
| "Highly available" | 99.9% uptime, or: tolerate losing one availability zone |
| "Consistent" | Strongly consistent for X, eventually consistent for Y (per-feature, not globally — 2.8) |
| "Durable" | Zero acknowledged writes lost (RPO of 0) for messages; tolerate losing one availability zone without data loss |

These numbers feed directly into Estimation (the next RESHADED step) and justify design decisions later — "I'm using a cache here because p99 under 200ms with this traffic needs it" is a complete sentence only because a number was attached earlier.

### Read/write ratio and access patterns

Beyond raw scale, how the data will actually be queried shapes storage choice more than almost anything else (6.1): is this read-heavy or write-heavy (put a number on it: "about 100 reads per write"), are queries point lookups or range scans, does the access pattern need joins. Twitter's home timeline is overwhelmingly read-heavy (an assumption such as 100:1 timeline reads to posts is reasonable to state) with a specific access pattern (recent posts from people you follow) — that single fact is what later justifies a hybrid fan-out design (10.4) instead of a naive query.

### An explicit out-of-scope list

State plainly what you are not designing — "I'll leave out search, trending topics, and ads, and focus on posting and the home timeline." This serves two purposes: it shows the interviewer you're aware those features exist and chose to exclude them (rather than having forgotten them), and it protects you from being asked midway through why you haven't covered something you deliberately set aside.

```mermaid
graph LR
  P[Vague prompt] --> F[3-5 functional requirements]
  P --> N[Non-functional requirements with numbers]
  P --> O[Explicit out-of-scope list]
  F --> D[Bounded, designable problem]
  N --> D
  O --> D
```

**Check yourself:** The interviewer says "design Instagram" with no further detail. What are the first three questions you'd ask?

### Turning vague goals into numbers

When the interviewer gives you a vague constraint, convert it immediately: ask a clarifying question if the number genuinely matters to a decision ("roughly how many daily active users should I design for?"), or state a reasonable assumption out loud and let them correct it if it's wrong ("I'll assume around 10M daily active users unless you'd like a different number"). Either approach is fine; silently designing around an unstated assumption is not, because the interviewer can't correct a number they never heard.

### Asking questions you then use

Every clarifying question should change something about the design that follows. Asking "is this global or single-region?" and then never mentioning multi-region concerns again wastes the question and signals that the clarification was a ritual, not a real input. If a question's answer wouldn't change anything, it probably wasn't worth the time to ask.

## Trade-offs

- **A short feature list vs a comprehensive one:** a short list (3-5) can be designed in depth within 45 minutes; a comprehensive one guarantees shallow coverage of everything and depth on nothing.
- **Asking the interviewer vs stating an assumption:** asking takes a few seconds and gets a real answer, but too many questions in a row starts to look like stalling; stating an assumption keeps momentum but risks building on a wrong number if the interviewer doesn't correct it in time.

## Gotchas

- A feature list that's really the full real-world product's feature list — too long to design well in the time given, and a sign requirements weren't actually scoped down.
- Non-functional requirements stated without numbers ("needs to be fast and reliable") that can't be checked against later, because nothing was pinned down to verify a design decision against.
- Asking several clarifying questions and then designing as if none of the answers mattered — the interviewer notices when a stated requirement never resurfaces.

## Interview Questions

**Q (High): The interviewer says "design a chat app." What do you ask before drawing anything?**

Answer: Enough to bound the problem: is this one-to-one, group chat, or both; roughly what scale (DAU, messages/day); does it need to support offline users (store-and-forward) and delivery receipts; is end-to-end encryption required. Each of these materially changes the design — group chat changes fan-out, offline support changes the storage model — so each is worth asking before committing to an architecture.

The trap: Jumping straight to a WebSocket-based architecture before confirming whether this is one-to-one, group, or both, since group chat changes the fan-out design significantly.

**Q (High): Why is "highly available" not a usable requirement on its own?**

Answer: Because it doesn't tell you what to design toward — 99.9% uptime (about 8.7 hours of downtime a year) and 99.99% (about 52 minutes a year) call for very different amounts of redundancy, failover automation, and cost. Without a number, you can't later justify a specific design choice ("I added a standby replica because the availability target requires surviving one zone failure") because there's nothing concrete to justify it against.

The trap: Nodding along to "highly available" and never pinning it to an actual number before moving on.

**Q (High): You ask the interviewer whether the system needs to be multi-region, they say yes, and you never mention regions again for the rest of the session. What went wrong?**

Answer: The question was asked but its answer was never used — if multi-region matters, it should shape the high-level design (regional routing, replication strategy, conflict handling) and show up again in Evaluation as a failure mode to discuss. Asking a question without letting its answer change the design wastes the time spent asking it and can look like you didn't actually register the answer.

The trap: Treating the clarifying-questions phase as a checklist to get through rather than information to actually build on.

**Q (Medium): How many functional requirements is "too many" for a 45-minute session?**

Answer: There's no hard number, but past 5 core features, each one gets less design time, and the deep dive — where most of the scoring signal is — gets squeezed. For most product-design prompts, 3-5 features that define the core loop (post, follow, view a feed, for a social app) is the right range; anything approaching the real product's full feature set is a sign the scope needs to be cut, not expanded.

The trap: Listing every feature the real product has, out of a feeling that leaving one out is incomplete, rather than deliberately scoping to what's designable.

**Q (Medium): Should you always ask the interviewer for scale numbers, or is it OK to assume them?**

Answer: Either is fine as long as it's explicit — ask if the number materially changes your design (sharding decisions often hinge on scale) and you don't have a confident default; state an assumption out loud ("I'll assume 10M DAU unless you'd like a different number") if you have a reasonable one and want to keep momentum. What's not fine is silently picking a number and never surfacing it, since the interviewer then has no chance to correct it.

The trap: Asking for every number instead of reasoning to a sensible default for the ones that don't change the design much.

**Q (Low): Does the out-of-scope list need to be exhaustive?**

Answer: No — a few of the most obvious omissions (search, ads, notifications, for a social app) is enough to show you're aware of what the real product has and chose not to design it. An exhaustive list would take time away from the design itself for little added benefit.

The trap: Spending several minutes enumerating every possible excluded feature instead of naming the two or three most relevant ones and moving on.

## Self-Assessment

- [ ] Write 3-5 functional requirements for a design problem you haven't prepared, in under two minutes.
- [ ] Attach a number to each of latency, availability, consistency, and durability for a given prompt.
- [ ] State an out-of-scope list out loud for a product you know well.
- [ ] Explain how an access pattern (not just scale) should change a storage decision.

## Links

- **Builds on:** [1.2 The RESHADED framework](02-reshaded-framework.md)
- **Next:** [1.5 Talking through trade-offs](05-talking-through-tradeoffs.md)
