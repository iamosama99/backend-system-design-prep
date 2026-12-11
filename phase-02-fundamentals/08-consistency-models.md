# 2.8 Consistency models

## Quick Reference

| Model | Guarantee | Feels like |
|---|---|---|
| Linearizability | Every operation appears instantaneous; all clients see the same order, matching real time | A single machine, even though it's distributed |
| Sequential | All clients see the same order of operations, but not necessarily matching real time | Everyone agrees on one history, just maybe a delayed one |
| Causal | Operations that are causally related are seen in order; unrelated ones can be seen in any order | Replies always come after the message they reply to |
| Eventual | Replicas converge given enough time with no new writes | You'll see it... eventually, no promise when |
| Read-your-writes | You always see your own prior writes | Your own posts never vanish from your own view |
| Monotonic reads | Once you've seen a value, you never see an older one | Time doesn't run backward for you specifically |
| Consistent prefix | If you see operations B after A, everyone who's seen B has also seen A | No one sees a reply before the message it replies to |

## What Is This?

A consistency model is a promise about what a read can see, given the writes that have happened. Different systems — and often different features within the same system — deliberately choose different, weaker-than-"obvious" promises because the strongest promise (linearizability) is also the most expensive to maintain across a distributed system.

## Why Does It Exist?

If every replica immediately agreed on every write, there'd be no need for a taxonomy — "consistent" would mean one thing. But keeping replicas in instantaneous agreement across a network requires coordination that costs latency and availability (3.5's CAP/PACELC is this trade-off made explicit). Different features tolerate different amounts of staleness: a bank balance and a social media like count have very different correctness requirements, and treating them identically either over-pays for consistency the like count didn't need, or under-pays for the balance's requirement.

**Check yourself:** Would you notice if a "like" count you just added was delayed by two seconds on someone else's screen? Would you notice the same delay on your bank balance after a withdrawal?

## How It Works

### Linearizability

The strongest common model: every operation appears to take effect instantaneously at some point between its start and end, and all clients observe operations in the *same* order, consistent with real time — if operation A completes before operation B starts (in real time), every client must see A before B. This is expensive because it requires enough coordination that, at any instant, there's effectively one agreed-upon current state, even though the data lives on multiple machines.

### Sequential consistency

Weaker than linearizable: all clients still agree on one single order of operations, but that order doesn't have to match real wall-clock time. Two operations that didn't overlap in real time could be reordered in the agreed history, as long as every client sees the *same* history. This is cheaper to provide than linearizability because it doesn't require real-time coordination, only agreement.

### Causal consistency

Weaker still: only operations that are *causally related* (one happened because of, or in response to, another) must be seen in that order by everyone. Operations with no causal relationship can be seen in different orders by different clients, with no correctness problem, because nothing depended on their relative order. A comment reply is causally related to the comment it replies to — everyone must see the comment before the reply. Two unrelated comments on different posts have no such requirement.

### Eventual consistency

The weakest common guarantee: if writes stop, replicas will *eventually* converge to the same state — but there's no bound on how long "eventually" takes, and no promise about what order writes become visible in along the way. This is cheap (no coordination needed on the write path) and is what most "AP" systems (3.5) default to.

```mermaid
graph TB
  W[Write to replica A] --> A1[Replica A: updated immediately]
  W -.->|async replication, delayed| A2[Replica B: updated later]
  W -.->|async replication, delayed| A3[Replica C: updated later]
  A1 --> E[Eventually: A, B, C converge]
  A2 --> E
  A3 --> E
```

### Session guarantees

These are practical, user-facing promises systems often layer on top of eventual consistency to make it tolerable, without paying for full linearizability:

- **Read-your-writes**: after you write something, you will always see it in your own subsequent reads — even if other users might not yet. Without this, a user who posts a comment and immediately refreshes might see it vanish, which looks like a bug even if it's "technically" eventual consistency working as designed.
- **Monotonic reads**: once you've observed a value, you will never observe an *older* value afterward, even if a later read happens to hit a replica that's more stale. Without this, a user could refresh and see their comment count drop.
- **Consistent prefix**: if you see write B, you also see every write that causally preceded B — you'll never see a reply before the message it replies to, even under eventual consistency generally allowing reordering.

These guarantees are usually implemented by routing a given user's reads consistently (e.g. always to the same replica, or using a version/timestamp cursor that reads refuse to go backward past).

### Choosing per feature

A single system commonly mixes models by feature: a bank balance or inventory count needs strong consistency (an overdraft or oversell is a real, costly bug); a "like" count or view count tolerates eventual consistency (briefly showing a stale count is invisible to users and costs nothing). Choosing per feature, rather than one consistency level for the whole system, is usually both cheaper and more correct than defaulting everything to the strongest available guarantee.

**Check yourself:** Which session guarantee specifically prevents a user from seeing their own new post disappear on refresh?

## Trade-offs

Stronger consistency models cost more coordination (and thus latency, and often availability under partition — 3.5). The practical skill being tested is matching the model to the feature: default to eventual plus whatever session guarantees the user experience actually needs, and reserve strong/linearizable consistency for the specific operations where staleness is a real correctness bug (payments, inventory, anything with a hard invariant like "never oversell").

## Numbers to Know

No fixed numbers — this topic is about qualitative guarantees, not latency figures. The numbers that matter are in 3.4 (latency) and 3.5 (CAP/PACELC), which quantify what strong consistency costs.

## Gotchas

- Confusing CAP's "C" (linearizability specifically) with ACID's "C" (consistency meaning the database's own constraints and invariants hold) — these are different uses of the same word, and conflating them produces wrong answers about both.
- Saying "eventually consistent" without saying what the user actually sees in the meantime — "eventual" alone doesn't describe the experience; the session guarantees layered on top (or not) are what determine whether that experience feels broken.
- Defaulting to strong consistency "to be safe" everywhere — this pays a latency and availability cost even on features (like counts, view counts) where staleness was never a real problem.

**Check yourself:** If a feature is "eventually consistent," what else do you need to know before judging whether that's an acceptable choice?

## Interview Questions

**Q (High): What's the difference between linearizability, causal consistency, and eventual consistency?**

Answer: Linearizability requires every client to see every operation in the same order, and that order must match real wall-clock time — effectively, the system behaves like a single machine. Causal consistency only requires operations that are causally related (one depends on or responds to another) to be seen in that order; unrelated operations can be seen in different orders by different clients with no correctness issue. Eventual consistency is the weakest: given no new writes, replicas will converge eventually, but with no bound on when, and no ordering promise along the way. Each is progressively cheaper to provide because each requires progressively less coordination across replicas.

The trap: treating "consistency" as binary (consistent or not) rather than a spectrum of specific, differently-costly guarantees.

**Q (High): How would you decide which consistency model to use for a given feature?**

Answer: By asking what a user or the business actually loses if a read is stale or operations appear out of order. A bank balance or inventory count has a hard invariant that staleness can violate (overdraft, oversell) — that needs strong/linearizable consistency on the specific operation that checks and updates the invariant. A like count or view count has no such invariant — a stale read is invisible to the user and costs nothing, so eventual consistency (often with read-your-writes layered on so the *acting* user doesn't see their own action vanish) is both cheaper and sufficient.

The trap: picking one consistency level for an entire system instead of per feature — this either overpays in latency/availability everywhere, or underpays exactly where it matters.

**Q (Medium): What does "read-your-writes" guarantee, and why is eventual consistency alone not enough for most user-facing products?**

Answer: Read-your-writes guarantees that after a user performs a write, their own subsequent reads will reflect it, even if other users might still see a stale version. Plain eventual consistency makes no such promise — it's possible for a user to write something, refresh, and briefly see it missing, purely because their read happened to hit a replica that hadn't caught up yet. That's technically correct eventual consistency behavior, but it looks like data loss to the user, which is why most products layer read-your-writes (and often monotonic reads) on top rather than exposing raw eventual consistency.

The trap: treating "eventually consistent" as a complete description of user experience — the session guarantees layered on top are what actually determine whether users notice anything wrong.

**Q (Low): Why are CAP's "C" and ACID's "C" easy to confuse, and what's the actual difference?**

Answer: Both use the word "consistency," but CAP's C specifically means linearizability — every client sees operations in the same, real-time-respecting order. ACID's C means the database's own declared invariants and constraints hold after every transaction (foreign keys, uniqueness, application-level invariants) — a property about correctness relative to rules, not about cross-replica ordering. A system can satisfy one without the other: a single-node database with no replicas trivially has CAP-irrelevant "consistency" (there's nothing to disagree with) while still needing ACID's consistency to enforce its constraints.

The trap: using an ACID-consistency argument to answer a CAP-consistency question, or vice versa — they're answering different questions that happen to share a name.

## Self-Assessment

- [ ] I can order linearizable, sequential, causal and eventual consistency from strongest to weakest and say what each actually promises.
- [ ] I can name the three common session guarantees and the specific user-visible bug each one prevents.
- [ ] I can explain why CAP's C and ACID's C are different properties despite the shared name.
- [ ] I can pick a consistency level for a specific feature and justify it by what's actually at stake if it's violated.

## Links

- **Deeper in:** 3.5 (CAP and PACELC)
- **Next:** 2.9
