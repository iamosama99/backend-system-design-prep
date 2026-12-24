# 2.8 Consistency models

## Quick Reference

| Model | Guarantee | Feels like |
|---|---|---|
| Linearizability | Every operation appears instantaneous; all clients see the same order, matching real time | A single machine, even though it's distributed |
| Sequential | All clients see one order that keeps each client's own operations in sequence, but not necessarily matching real time | Everyone agrees on one history, just maybe a delayed one |
| Causal | Operations that are causally related are seen in order; unrelated ones can be seen in any order | Replies always come after the message they reply to |
| Eventual | Replicas converge given enough time with no new writes | You'll see it... eventually, no promise when |
| Session guarantees | Read-your-writes, monotonic reads, consistent prefix: promises to one user layered on eventual | Your own posts don't vanish, time doesn't run backward, replies don't come before questions |

## What Is This?

A consistency model is a promise about what a read can see, given the writes that have happened. Different systems — and often different features within the same system — deliberately choose different, weaker-than-"obvious" promises because the strongest promise (linearizability) is also the most expensive to maintain across a distributed system.

## Why Does It Exist?

If every replica immediately agreed on every write, there'd be no need for a taxonomy — "consistent" would mean one thing. But keeping replicas in instantaneous agreement across a network requires coordination that costs latency and availability (3.5's CAP/PACELC is this trade-off made explicit). Different features tolerate different amounts of staleness: a bank balance and a social media like count have very different correctness requirements, and treating them identically either over-pays for consistency the like count didn't need, or under-pays for the balance's requirement.

**Check yourself:** Would you notice if a "like" count you just added was delayed by two seconds on someone else's screen? Would you notice the same delay on your bank balance after a withdrawal?

## How It Works

### Linearizability

The strongest common model: every operation appears to take effect instantaneously at some point between its start and end, and all clients observe operations in the *same* order, consistent with real time — if operation A completes before operation B starts (in real time), every client must see A before B. This is expensive because it requires enough coordination that, at any instant, there's effectively one agreed-upon current state, even though the data lives on multiple machines.

### Sequential consistency

Weaker than linearizable: all clients still agree on one single order of operations, and that order keeps each client's own operations in the order the client issued them, but it doesn't have to match real wall-clock time. Two operations that didn't overlap in real time could be reordered in the agreed history, as long as every client sees the *same* history. This is cheaper to provide than linearizability because it doesn't require real-time coordination, only agreement.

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
- **Consistent prefix**: writes become visible in the order they were made, so what you see is always some prefix of the real history, possibly an old one, but never one with gaps or reordering. You'll never see a reply before the message it replies to. It is narrower than causal consistency: it is about the order of one sequence of writes (usually a partition or a log), not about tracking every dependency across the system.

Strictly, the session guarantees from the original research are read-your-writes, monotonic reads, monotonic writes (your writes are applied in the order you made them) and writes-follow-reads (a write you make after reading something is ordered after what you read). Consistent prefix comes from the same line of work and is usually taught alongside them.

These guarantees are usually implemented by routing a given user's reads consistently (e.g. always to the same replica, or using a version/timestamp cursor that reads refuse to go backward past).

### Choosing per feature

A single system commonly mixes models by feature: a bank balance or inventory count needs strong consistency (an overdraft or oversell is a real, costly bug); a "like" count or view count tolerates eventual consistency (briefly showing a stale count is invisible to users and costs nothing). Choosing per feature, rather than one consistency level for the whole system, is usually both cheaper and more correct than defaulting everything to the strongest available guarantee.

A useful way to decide is to describe, for each feature, what a user would see if the read were stale, and whether that is a bug:

| Feature | If a read is stale, the user sees | Model to choose |
|---|---|---|
| Like or view count | A number a few seconds old | Eventual |
| Own profile edit | Their change missing after saving: looks broken | Eventual plus read-your-writes |
| Comment thread | A reply shown before the comment it answers | Causal, or consistent prefix within a thread |
| Username sign-up | Two people both told the name is free | Linearizable check on the uniqueness constraint |
| Account balance, stock count | An overdraft or an oversold item | Linearizable (or serializable transactions) on the update |
| Search results, recommendations | Results that are minutes old | Eventual, with no session guarantees needed |

"Serializable transactions" in that last row is a different guarantee from linearizability, and interviewers often check that you know it. Serializability is about transactions over many rows: the result equals some one-at-a-time order of the transactions, but that order need not match real time. Linearizability is about single operations on single objects, in real-time order. Having both is called *strict serializability* (Spanner offers it). See 6.5 for isolation levels.

Note that the strong choice is usually needed only for the operation that enforces the invariant (the debit, the reservation, the uniqueness check), not for every screen that displays the data. A balance shown on a dashboard can come from a replica; the withdrawal itself can't.

### How each is implemented

The models differ in cost because they need different machinery:

- **Linearizable:** every read and write goes through a single leader that confirms it's still the leader, or through a consensus group (Raft, Paxos) or a quorum that also repairs stale replicas before answering. Each operation pays at least one round trip to a majority, which across regions means tens to hundreds of milliseconds.
- **Causal:** writes carry dependency information (version vectors, or the position of the writes they depend on), and a replica delays showing a write until its dependencies have arrived. No global coordination, but more metadata.
- **Session guarantees:** the client or a sticky router remembers a position (the log sequence number or timestamp of the user's last write or read) and only reads from replicas at least that fresh.
- **Eventual:** writes are applied locally and replicated asynchronously; conflicting concurrent writes need a merge rule (7.10).

**Check yourself:** Which session guarantee specifically prevents a user from seeing their own new post disappear on refresh?

## Trade-offs

Stronger consistency models cost more coordination (and thus latency, and often availability under partition — 3.5). The practical skill being tested is matching the model to the feature: default to eventual plus whatever session guarantees the user experience actually needs, and reserve strong/linearizable consistency for the specific operations where staleness is a real correctness bug (payments, inventory, anything with a hard invariant like "never oversell").

## Gotchas

- Confusing CAP's "C" (linearizability specifically) with ACID's "C" (consistency meaning the database's own constraints and invariants hold) — these are different uses of the same word, and conflating them produces wrong answers about both.
- Saying "eventually consistent" without saying what the user actually sees in the meantime — "eventual" alone doesn't describe the experience; the session guarantees layered on top (or not) are what determine whether that experience feels broken.
- Defaulting to strong consistency "to be safe" everywhere — this pays a latency and availability cost even on features (like counts, view counts) where staleness was never a real problem.

**Check yourself:** If a feature is "eventually consistent," what else do you need to know before judging whether that's an acceptable choice?

## Interview Questions

**Q (High): What's the difference between linearizability, causal consistency, and eventual consistency?**

Answer: Linearizability requires every client to see every operation in the same order, and that order must match real wall-clock time — effectively, the system behaves like a single machine. Causal consistency only requires operations that are causally related (one depends on or responds to another) to be seen in that order; unrelated operations can be seen in different orders by different clients with no correctness issue. Eventual consistency is the weakest: given no new writes, replicas will converge eventually, but with no bound on when, and no ordering promise along the way. Each is progressively cheaper to provide because each requires progressively less coordination across replicas.

The trap: calling linearizability "the one where every replica has the data" and leaving out the real-time condition, or saying causal consistency gives everyone the same order. Linearizability's defining part is that a read started after a write finished must see it; causal lets different clients see unrelated writes in different orders.

**Q (High): How would you decide which consistency model to use for a given feature?**

Answer: By asking what a user or the business actually loses if a read is stale or operations appear out of order. A bank balance or inventory count has a hard invariant that staleness can violate (overdraft, oversell) — that needs strong/linearizable consistency on the specific operation that checks and updates the invariant. A like count or view count has no such invariant — a stale read is invisible to the user and costs nothing, so eventual consistency (often with read-your-writes layered on so the *acting* user doesn't see their own action vanish) is both cheaper and sufficient.

The trap: picking one consistency level for an entire system instead of per feature — this either overpays in latency/availability everywhere, or underpays exactly where it matters.

**Q (High): A user posts a comment, refreshes and it's gone; refreshes again and it's back. What's happening, and how do you fix it without making everything strongly consistent?**

Answer: The write went to the primary, and reads are served by asynchronously replicated replicas that lag by different amounts. The first refresh hit a replica that hadn't received the comment; the second hit one that had. Two session guarantees are missing: read-your-writes (you always see your own writes) and monotonic reads (you never go back in time). Fixes, from simplest: read the user's own recent content from the primary for a short window after they write; or remember the log position of the user's last write and only read from a replica that has caught up to it; and for monotonic reads, pin each user's session to one replica so their reads don't jump between replicas with different lag. Pinning breaks when the user switches devices or that replica fails, so the sturdier version stores the log position in the user's session or token, which follows them everywhere. Other users can keep reading from any replica.

The trap: reaching for strong consistency everywhere "to be safe". The fix only needs to cover the writer's own session, and routing every read to the primary throws away the read scaling the replicas were added for.

**Q (Medium): What does "read-your-writes" guarantee, and why is eventual consistency alone not enough for most user-facing products?**

Answer: Read-your-writes guarantees that after a user performs a write, their own subsequent reads will reflect it, even if other users might still see a stale version. Plain eventual consistency makes no such promise — it's possible for a user to write something, refresh, and briefly see it missing, purely because their read happened to hit a replica that hadn't caught up yet. That's technically correct eventual consistency behavior, but it looks like data loss to the user, which is why most products layer read-your-writes (and often monotonic reads) on top rather than exposing raw eventual consistency.

The trap: treating "eventually consistent" as a complete description of user experience — the session guarantees layered on top are what actually determine whether users notice anything wrong.

**Q (Medium): What's the practical difference between linearizability and sequential consistency? Give an example where they differ.**

Answer: Both give every client the same single order of operations. Linearizability adds that the order must respect real time: if a write finishes before a read starts, the read must see it. Sequential consistency keeps the single order and each client's own operations in sequence, but drops the real-time rule. Example: Alice sets a flag at 12:00:00 and gets an acknowledgement; Bob reads the flag at 12:00:05 from another replica and sees the old value. Under sequential consistency this is allowed, as long as everyone agrees Bob's read is ordered before Alice's write. Under linearizability it isn't, because Alice's write finished before Bob's read began. That real-time rule is what a lock service or a "has this username been taken?" check needs.

The trap: treating the two as synonyms. The real-time condition is exactly what makes linearizability expensive across regions, and it's what correctness checks across clients rely on.

**Q (Low): Why are CAP's "C" and ACID's "C" easy to confuse, and what's the actual difference?**

Answer: Both use the word "consistency," but CAP's C specifically means linearizability — every client sees operations in the same, real-time-respecting order. ACID's C means the database's own declared invariants and constraints hold after every transaction (foreign keys, uniqueness, application-level invariants) — a property about correctness relative to rules, not about cross-replica ordering. A system can satisfy one without the other: a single-node database with no replicas trivially has CAP-irrelevant "consistency" (there's nothing to disagree with) while still needing ACID's consistency to enforce its constraints.

The trap: using an ACID-consistency argument to answer a CAP-consistency question, or vice versa — they're answering different questions that happen to share a name.

**Q (Low): What does consistent prefix protect against? Give a case where it's violated.**

Answer: Consistent prefix means you see writes in the order they happened: what you see is a prefix of the real sequence, never a later write without the earlier ones. It's violated when a database is partitioned and different partitions replicate at different speeds. In a chat, Alice asks "Are you coming tonight?" (stored on partition 1) and Bob answers "Yes, see you at 8" (partition 2). A reader whose partition 2 replica is ahead sees the answer before the question. The fix is to keep causally related writes in the same partition (one partition per conversation) or to track dependencies so a write isn't shown before the writes it follows.

The trap: assuming one database gives you this for free. A single replicated log preserves order, but once data is split across partitions that replicate independently, order across them is lost unless you design for it.

## Self-Assessment

- [ ] I can order linearizable, sequential, causal and eventual consistency from strongest to weakest and say what each actually promises.
- [ ] I can name the three common session guarantees and the specific user-visible bug each one prevents.
- [ ] I can explain why CAP's C and ACID's C are different properties despite the shared name.
- [ ] I can pick a consistency level for a specific feature and justify it by what's actually at stake if it's violated.
- [ ] I can explain how serializability differs from linearizability, and what strict serializability combines.

## Links

- **Deeper in:** [3.5 CAP and PACELC](../phase-03-non-functional/05-cap-and-pacelc.md)
- **Next:** [2.9 Failure models](09-failure-models.md)
