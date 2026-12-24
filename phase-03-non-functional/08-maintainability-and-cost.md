# 3.8 Maintainability and cost

## Quick Reference

| | |
|---|---|
| Operability | How easy the system is to run day to day: deploy, monitor, debug |
| Simplicity | How easy the system is to understand — fewer accidental moving parts |
| Evolvability | How easily the system can change as requirements change |
| Cost as a requirement | Storage tiers, egress, and over-provisioning are design inputs, not afterthoughts |

## What Is This?

Maintainability is the property that determines how expensive a system is to live with after launch — not whether it works on day one, but how much effort it takes to keep it working, understand it, and change it over the months and years after. Cost is the other quiet non-functional requirement: an architecturally elegant design that's unaffordable to run isn't actually a good design.

## Why Does It Exist?

Most of a system's lifetime cost isn't building it — it's operating and changing it afterward, often by people who didn't build it. A system optimized purely for initial feature delivery, with no attention to operability or simplicity, accumulates a kind of debt that shows up as slow incident response, fear of changing old code, and rising headcount needed just to keep the lights on. Cost is a requirement for the same reason availability or latency are: a design that technically works but burns an unsustainable amount of money (egress fees, idle over-provisioned capacity) is a design that will eventually be forced to change anyway, just reactively instead of by choice.

**Check yourself:** Why might a system that was fast and cheap to *build* turn out to be expensive over its full lifetime?

## How It Works

### Operability

How easily the people running the system (not just the people who built it) can keep it healthy: clear deploy processes, good observability (logs, metrics, traces — 5.9), understandable alerts, and runbooks for known failure modes. A system with poor operability makes every incident slower and more stressful than it needs to be, regardless of how well the code itself is written.

### Simplicity

How much effort it takes to understand what the system does and why. Simplicity isn't about the problem being simple — some problems are genuinely complex — it's about not adding *accidental* complexity on top of the problem's real, essential complexity: unnecessary abstractions, inconsistent patterns across services, or a design that's more clever than the problem required. A simpler system is easier to debug, easier to onboard new engineers into, and has fewer places for bugs to hide.

### Evolvability

How easily the system can be changed as requirements shift — new features, changed business rules, a new scale target. A system with good evolvability has clear boundaries (so a change in one place doesn't ripple unpredictably elsewhere) and tests that give confidence a change didn't break something else. Evolvability is directly in tension with over-engineering for flexibility nobody asked for yet — the goal is being able to change what actually changes often, not building abstract flexibility for every conceivable future requirement.

```mermaid
graph TB
  M[Maintainability] --> O[Operability: easy to run]
  M --> S[Simplicity: easy to understand]
  M --> E[Evolvability: easy to change]
```

### Cost as a requirement

Cost should be budgeted and reasoned about explicitly, the same way latency or availability targets are, through at least three concrete levers:

- **Storage tiers**: not all data needs to live on the fastest, most expensive storage. Hot data (frequently accessed) justifies SSD/high-performance storage; cold data (rarely accessed, e.g. old logs or archived records) belongs on far cheaper tiers (object storage with infrequent-access pricing, or even tape-like archival tiers), often at a fraction of the cost with a higher retrieval latency that's acceptable for data nobody's actively using.
- **Egress**: moving data *out* of a cloud provider or region is frequently priced far higher than storing or ingesting it, and this cost compounds at scale (serving a lot of traffic, or replicating a lot of data cross-region). A design that doesn't account for egress can have a very different real-world cost than its compute/storage estimate alone suggests.
- **Over-provisioning**: capacity held "just in case," sized well beyond actual peak need (4.2), costs money every hour it sits idle. Some headroom is necessary (3.4's point about latency near full utilization), but headroom should be sized deliberately from real peak-load numbers, not padded arbitrarily out of caution. Autoscaling (9.8) replaces static peak-sized fleets for stateless tiers, so you pay for the peak only while it lasts.
- **Pricing model**: the same machine costs very different amounts depending on how you buy it. Committed or reserved capacity (one to three years) is much cheaper than on-demand for the steady baseline; spot or preemptible instances are cheaper still but can be reclaimed at short notice, so they suit batch jobs and stateless workers that can be interrupted. A common pattern is committed capacity for the baseline, on-demand for daily peaks, spot for batch.

Track cost the way you track latency: as a unit metric, such as cost per thousand requests, per active user or per GB stored. A total bill that grows with traffic is fine; a cost per request that grows is a design problem.

**Check yourself:** Why might storing all data — hot and cold alike — on the same high-performance storage tier be a cost mistake even if it's never a correctness mistake?

## Trade-offs

Investing in operability, simplicity, and evolvability costs time upfront (better tooling, cleaner boundaries, documentation) that doesn't show up as a shippable feature — which makes it easy to under-invest in, especially under deadline pressure. The cost of under-investing shows up later, usually at the worst time (during an incident, or when a seemingly simple change takes weeks because nobody can safely predict its blast radius). Cost optimization similarly trades engineering effort (tiering data, right-sizing capacity) against the ongoing bill — not worth obsessing over at small scale, increasingly critical as scale grows and small inefficiencies multiply.

## Numbers to Know

Rough public-cloud list prices, worth knowing as orders of magnitude rather than exact figures (they vary by provider, region and discount):

| Item | Rough price |
|---|---|
| Object storage, standard tier | ~$20–25 per TB per month |
| Object storage, infrequent-access tier | ~$10–13 per TB per month |
| Archive tier (retrieval takes hours) | ~$1–4 per TB per month |
| Block storage (SSD volumes) | ~$80–125 per TB per month |
| Internet egress | ~$50–90 per TB |
| Cross-region transfer | ~$20 per TB |
| Cross-zone transfer within a region | ~$10–20 per TB (often charged in both directions) |

The ratios matter most: archive storage is roughly 10–20x cheaper than standard, and serving a petabyte a month to the internet costs more per month than storing that petabyte. For media, downloads and other data-heavy products, egress can become the largest line on the bill.

## Gotchas

- A design that needs its own dedicated team just to keep running — a sign maintainability was sacrificed for some other goal (often raw performance or an exotic technology choice) without accounting for the ongoing operational cost.
- Ignoring egress and storage costs at scale — an architecture that looks cheap based on compute alone can have its real cost dominated by data movement or storage tier choices that weren't part of the original estimate.
- Adding a new technology for a single feature — each additional technology in a stack adds an ongoing maintainability cost (more to monitor, more to upgrade, more expertise required) that has to be worth it for more than just the one feature that motivated adopting it.

**Check yourself:** A team adopts a new specialized database solely to support one minor feature. What ongoing costs does that decision create beyond the feature itself?

## Interview Questions

**Q (High): Why does a technically correct, well-performing design still fail as "good" if it has poor maintainability?**

Answer: Most of a system's real lifetime cost is operating and changing it after launch, not building it. A design that's fast and correct on day one but hard to understand, hard to run, and hard to change accumulates operational drag over time — slower incident response, fear of touching old code, rising effort just to keep it working — that eventually outweighs whatever initial elegance or performance it had. "Good design" has to account for the whole lifecycle, not just the moment it first ships.

The trap: evaluating a design purely on functional correctness and performance at launch, without asking who has to operate and change it for the next several years.

**Q (Medium): How should cost be treated as a design requirement, rather than an afterthought discovered on the first bill?**

Answer: Like any other non-functional requirement — estimated and budgeted alongside latency, availability, and scalability, using concrete levers: choosing storage tiers based on actual access patterns (hot vs cold data), accounting for egress costs explicitly for any design moving significant data across regions or out of a provider, and sizing capacity headroom from real peak-load numbers rather than padding arbitrarily. Treating cost this way means it's reasoned about during design, not discovered as a surprise after launch.

The trap: treating cost purely as an operations/finance concern to deal with later, rather than a factor that should influence architecture decisions (like storage tiering or replication topology) from the start.

**Q (Medium): Why can simplicity be a legitimate design goal even for a genuinely complex problem?**

Answer: Simplicity isn't about the problem being easy — some problems have real, unavoidable (essential) complexity. It's about not adding *extra*, avoidable (accidental) complexity on top of that: unnecessary abstraction layers, inconsistent patterns between services, cleverness that isn't earning its keep. A genuinely complex problem solved simply still has irreducible complexity in it, but nothing extra has been piled on top that makes it harder to understand or change than it has to be.

The trap: using "the problem is complex" to justify complexity in the solution that actually comes from avoidable design choices, not from the problem itself.

**Q (Medium): Where does egress cost hide in a typical cloud architecture?**

Answer: Anywhere data crosses a billing boundary. The obvious one is serving users from the origin instead of a CDN. Less obvious: cross-zone traffic within a region (a service in zone A calling a database replica in zone B on every request is charged in both directions), cross-region replication of large datasets, logs and metrics shipped to a third-party vendor, a NAT gateway charging per GB for traffic to the cloud's own services, and analytics jobs that read a data lake from another region. At scale these can exceed the compute bill. The fixes are routing to same-zone replicas where possible, a CDN for anything public, compressing and sampling telemetry, and keeping compute in the region where its data lives.

The trap: ignoring egress and storage costs at scale, because the architecture diagram shows compute and the bill turns out to be dominated by data moving between the boxes.

**Q (Medium): A team wants to add a graph database to power one "people you may know" feature. How do you evaluate that?**

Answer: Compare the new technology's lasting cost with what the existing stack can do. The costs: another system to provision, monitor, back up, secure, upgrade and be on call for; another way to model data that has to be kept in sync with the source of truth; and expertise held by a few people. Then ask whether the current stack covers the need: friends-of-friends is a two-hop query that a relational database with the right index, or a nightly batch job that precomputes suggestions, handles well. Adopt the new system when the need is central, recurring and clearly beyond the existing tools, and when the team accepts it as a platform, not a one-off.

The trap: adding a new technology for a single feature. The feature ships quickly, and the operational cost lasts for as long as the system does.

**Q (Low): A team plans to cut its object storage bill by moving every object older than 30 days to the archive tier. What could make that cost more, not less?**

Answer: Cheaper tiers charge in other ways. Reads cost a retrieval fee per GB, and archive restores take hours, so data that is still read occasionally (a user opening an old photo, an audit export) can cost more in retrievals and break a user-facing path. Colder tiers bill a minimum storage duration (commonly 30 to 180 days), so data deleted soon after the move is charged for the full minimum anyway. Each transition and each request is billed per object, so millions of small objects can cost more to move than they save; some tiers also bill a minimum object size. Before moving anything, look at the real access pattern by age and object size: move large objects that are almost never read and will be kept for a long time, and keep the rest where they are.

The trap: answering "old data is cold, so archive everything past 30 days". Age alone doesn't make data cold, and retrieval fees, minimum durations and per-object charges can wipe out the savings.

## Self-Assessment

- [ ] I can name the three components of maintainability (operability, simplicity, evolvability) and distinguish them from each other.
- [ ] I can name three concrete cost levers (storage tiers, egress, over-provisioning) and explain how each is reasoned about at design time.
- [ ] I can distinguish essential complexity (inherent to the problem) from accidental complexity (added by the solution).
- [ ] I can list where egress hides in a cloud architecture and how to cut it.
- [ ] I can explain the hidden costs of moving data to a colder storage tier.

## Links

- **Deeper in:** [4.4 Memory and server count](../phase-04-estimation/04-memory-and-server-count.md), [5.9 Distributed monitoring](../phase-05-building-blocks/09-distributed-monitoring.md)
- **Next:** [4.1 Numbers to memorize](../phase-04-estimation/01-numbers-to-memorize.md)
