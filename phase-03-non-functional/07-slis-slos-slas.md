# 3.7 SLIs, SLOs and SLAs

## Quick Reference

| | |
|---|---|
| SLI | Service Level Indicator — a measured metric (e.g. % of requests under 200ms) |
| SLO | Service Level Objective — an internal target for an SLI (e.g. 99.9% of requests under 200ms) |
| SLA | Service Level Agreement — an external, often contractual promise, usually with a penalty for missing it |
| Error budget | 100% − SLO — how much failure is allowed before the target is breached |
| Burn-rate alert | Fires based on how fast the error budget is being consumed, not just absolute failures |

## What Is This?

SLIs, SLOs and SLAs are three layers of the same idea — measuring whether a service is behaving well enough — moving from raw measurement (SLI) to internal target (SLO) to external promise (SLA). The error budget reframes the SLO as a spendable allowance of allowed failure, which turns "are we meeting our target" into an operational tool for deciding what's safe to do right now (ship a risky release, or not).

## Why Does It Exist?

Without an agreed, specific target, "is the service healthy" is a matter of opinion, and incidents get judged inconsistently. SLOs exist to make the target objective and specific enough to measure and alert on, and the error budget exists because a target alone doesn't say what to *do* about it day to day — the budget turns the SLO into an actual resource teams can spend deliberately (ship fast, accept some risk) or conserve (freeze releases after a bad week) instead of treating every single failure as independently alarming.

**Check yourself:** If your SLO is 99.9% availability per month, how much downtime have you "spent" if you've already had 30 minutes of outages this month?

## How It Works

### Choosing SLIs

An SLI is a specific, measured metric meant to reflect what users actually experience. Good SLIs are chosen per-feature from categories like:

- **Availability**: fraction of requests that succeed.
- **Latency**: fraction of requests under some threshold (tied to percentiles — 3.4).
- **Freshness**: how stale served data is allowed to be (relevant for caches, replicated reads, batch pipelines).
- **Correctness**: fraction of responses that were actually right, not just successfully returned (harder to measure, but sometimes the only metric that matters — a fast, available, wrong answer is still a failure).

Where an SLI is measured changes what it sees. Server logs miss requests that never arrived (DNS failures, a dropped connection, a load balancer rejecting traffic; 3.2's measurement point). Load balancer logs catch more. Client-side measurement or synthetic probes from outside catch the most, but are noisier and include users' own bad networks. A common choice is the load balancer for the SLO, plus external probes as a check.

### Setting SLOs

An SLO takes an SLI and attaches a target: "99.9% of requests complete in under 200ms, measured over a rolling 28 days." The target should be set from what users actually need and what's achievable at reasonable cost — not from what sounds impressive, and never from 100%, which is both unachievable in practice and provides no error budget at all to safely make any change. It also can't exceed what the service's hard dependencies allow: with three required dependencies at 99.95% each, the product (3.2's series math) is about 99.85%, so a 99.9% SLO is already out of reach without fallbacks. The window matters too: a rolling 28 or 30 days always reflects recent behavior, while a calendar month resets on the 1st, which suits SLAs and billing but lets a bad last week be forgotten.

### Error budgets

The error budget is simply 100% minus the SLO, expressed as an allowance: a 99.9% SLO gives a 0.1% error budget — in a 30-day month, that's 43.2 minutes of allowed downtime (or, for a request-based SLI, 1 failed request in every 1,000). The budget is meant to be *spent* deliberately: teams can use it to justify shipping a riskier release, running a chaos engineering experiment, or doing risky maintenance — as long as they're still within budget. Once the budget is exhausted for the period, the common practice is a release freeze or a shift in priority toward reliability work until the budget resets.

```mermaid
graph LR
  SLO["SLO: 99.9%"] --> B["Error budget: 0.1% = 43.2 min per 30 days"]
  B --> S1["Spend: ship a risky feature"]
  B --> S2["Spend: planned chaos experiment"]
  B --> R["Budget exhausted: freeze releases, focus on reliability"]
```

### SLAs and penalties

An SLA is the external-facing version of an SLO — often contractual, made to a customer, usually with financial penalties (service credits, refunds) if missed. SLAs are typically set *looser* than the internal SLO they're backed by, so that normal operational variance doesn't trigger contractual penalties — a team might run at a 99.95% internal SLO while only committing to 99.9% in the SLA, keeping margin between "we're worried internally" and "we owe the customer money."

### Burn-rate alerts

Rather than alerting only once the error budget is already fully exhausted (too late to react usefully), a burn-rate alert fires based on *how fast* the budget is being consumed. A burn rate of 1x means the budget is being spent exactly fast enough to exhaust it right at the end of the measurement window — sustainable. A burn rate of 10x means the budget will be exhausted in a tenth of the window's time if the current failure rate continues — this is what should page someone immediately, because waiting for the budget to literally hit zero means waiting until it's already too late to respond within the window.

Burn rate = the error rate observed over a recent window ÷ the error rate the SLO allows (1 − SLO). With a 99.9% SLO, 1% of requests failing over the last hour is a burn rate of 0.01 ÷ 0.001 = 10x.

A single threshold either pages too late for slow leaks or too often for short blips, so the standard setup uses **multiple windows and multiple burn rates**. For a 30-day budget:

| Burn rate | Measured over | Budget consumed if it holds | Action |
|---|---|---|---|
| 14.4x | 1 hour | 2% | Page |
| 6x | 6 hours | 5% | Page |
| 1x | 3 days | 10% | Ticket |

Each alert also checks a short window, about a twelfth of the long one (5 minutes for the 1-hour alert), and fires only if both windows exceed the rate. The long window shows the burn is significant; the short one shows it's still happening, so the alert stops soon after the problem is fixed instead of staying on for an hour.

### Using the error budget to decide on releases

The practical day-to-day use: before shipping something risky, check the current error budget status. Plenty of budget remaining → ship, accepting the small risk. Budget nearly exhausted → delay the risky change, or spend engineering effort on reliability instead of new features until the budget recovers. This turns "should we ship this" from a judgment call into a data-driven policy both engineering and product can agree to in advance.

**Check yourself:** Why is a burn-rate alert more useful operationally than an alert that only fires once the error budget hits zero?

## Trade-offs

A tighter SLO (more nines) gives users a better guarantee but shrinks the error budget, meaning less room to ship risky changes or absorb unplanned incidents before breaching it — and achieving tighter SLOs costs more engineering and infrastructure investment (3.2's point about the cost of each additional nine). A looser SLO is cheaper to maintain and gives more operational breathing room, at the cost of a weaker promise to users. SLAs looser than the internal SLO trade a bit of ambition for a buffer against contractual penalties from ordinary operational noise.

## Numbers to Know

- A 99.9% SLO over 30 days ≈ 43.2 minutes of allowed budget; 99.99% ≈ 4.32 minutes — same math as 3.2's nines table, just reframed as a spendable allowance rather than a pass/fail target.
- Burn rate = observed error rate over the alert window ÷ (1 − SLO). At 1x the budget lasts exactly the window; at 14.4x, one hour uses 2% of a 30-day budget.
- Common multi-window alerts: 14.4x over 1 hour and 6x over 6 hours page; 1x over 3 days opens a ticket.

## Gotchas

- Setting a 100% target — unachievable in any real system, and it leaves zero error budget, meaning literally any failure or any risky change is a "breach," which makes the SLO useless as a decision-making tool.
- SLOs on CPU, memory, or other internals users don't actually feel — an SLO should track what users experience (latency, availability, correctness), not an internal signal that may or may not correlate with real user impact.
- Mixing up SLOs and SLAs — an SLO is an internal target used to drive engineering decisions; an SLA is an external, often financially-binding promise. Treating them as the same thing risks either overcommitting externally or under-tracking internally.

**Check yourself:** Why does an SLO on "average CPU utilization under 70%" fail to tell you anything directly about whether users are having a good experience?

## Interview Questions

**Q (High): What's the difference between an SLI, an SLO, and an SLA?**

Answer: An SLI is the raw measured metric — e.g. the percentage of requests completing under 200ms. An SLO is an internal target attached to that SLI — e.g. "99.9% of requests under 200ms, over a rolling 28 days" — used to drive engineering decisions like release pacing. An SLA is the external, often contractual version of that promise made to customers, usually with financial penalties for missing it, and typically set looser than the internal SLO to leave a buffer against ordinary variance.

The trap: treating SLO and SLA as interchangeable terms — conflating an internal engineering target with an external contractual commitment can lead to either overcommitting to customers or failing to track the internal signal that actually drives day-to-day decisions.

**Q (High): What is an error budget, and how should a team actually use it day to day?**

Answer: The error budget is 100% minus the SLO, reframed as a spendable allowance of permitted failure — a 99.9% SLO gives 43.2 minutes of allowed downtime per 30-day month. Teams use it as a live decision input: if there's budget remaining, it's reasonable to accept the small risk of shipping a new feature or running an experiment; if the budget is nearly or fully exhausted, the team should pause risky changes and prioritize reliability work until it recovers. This turns the abstract SLO target into a concrete, continuously-checked resource that governs release and operational decisions.

The trap: treating the SLO purely as a pass/fail compliance number checked after the fact, rather than as a live budget that should actively influence what's safe to do right now.

**Q (High): A product manager asks for a 100% availability SLO. How do you respond?**

Answer: Explain that 100% is both unachievable and harmful. Unachievable because users already experience failures you don't control (their network, their ISP, their phone), and because your own dependencies aren't 100%. Harmful because a 100% target leaves no error budget: every deploy, migration or experiment becomes a risk you're not allowed to take, so change slows to a crawl and the target is still missed. Propose a target based on what users notice and what the business loses: if users retry quietly and nothing is lost, 99.9% may be plenty; for checkout, perhaps 99.95%. The gap below 100% is the budget the team spends on shipping changes.

The trap: accepting a 100% target, or "as close to 100% as possible", which in practice means no target and no budget to make decisions with.

**Q (High): A team proposes the SLO "CPU utilization stays below 70%". What's wrong with it, and what would you replace it with?**

Answer: CPU is something users can't feel. A service can be at 30% CPU and timing out on every request because a dependency is down, or at 90% CPU and serving everyone fast. An SLO should measure the user's experience: the share of requests that succeed (availability), the share served within a threshold (latency, such as 99% under 300 ms), and for data pipelines, freshness or correctness. CPU, memory and queue depth still matter, but as signals for capacity planning and debugging, not as SLOs or paging alerts.

The trap: setting SLOs on CPU or other internals users don't feel. They page people for harmless load and stay green during real user-facing outages.

**Q (Medium): Why is a burn-rate alert better than simply alerting when the error budget reaches zero?**

Answer: An alert that only fires once the budget is fully exhausted gives no advance warning — by the time it fires, the SLO has already been breached for the period, and there's no time left to react within the window. A burn-rate alert instead measures how *fast* the budget is being consumed relative to the time remaining in the period — a high burn rate (e.g. 10x the sustainable rate) signals the budget will be exhausted well before the window ends if nothing changes, giving the team time to respond while there's still budget left to protect.

The trap: relying only on a "budget is now zero" alert, which by definition can only ever inform you after the SLO has already failed for the period.

**Q (Medium): Sales wants to put 99.99% availability in an enterprise contract. Your internal SLO is 99.95%, and the last six months measured between 99.93% and 99.98%. What do you tell them?**

Answer: Don't sign it. The SLA is a contract with penalties, so it must sit below what you reliably achieve, and the SLO is your early-warning target, so it sits between the two. Here the proposed SLA is above both the SLO and most of the measured months: you'd be paying credits in most months. Offer 99.9% in the contract, which leaves the 99.95% SLO as the internal alarm well before any credit is owed. Also check what the contract counts: the measurement window (a calendar month), what counts as downtime (does a slow response count? does planned maintenance?), and how credits are claimed and capped. If the customer truly needs 99.99%, that's an engineering project with a cost (more redundancy, faster failover), priced into the deal, not a number to type into the contract.

The trap: treating the SLO and SLA as the same number, e.g. "we target 99.95% internally, so promising 99.99% is close enough", or putting the internal SLO straight into the contract. The SLA must be looser than the SLO, which must be at or below what's measured.

**Q (Low): Where should you measure an availability SLI, and what does each choice miss?**

Answer: At the application, an SLI only counts requests that reached your code; it misses DNS failures, TLS errors, load balancer rejections and crashes before logging, so it reads high. At the load balancer it catches most server-side failures and is the usual choice for an SLO. Client-side telemetry or external synthetic probes see what users see, including CDN and DNS problems, but also include users' own flaky networks, so they're noisier and harder to act on. A common setup is a load-balancer SLI for the SLO, with probes from several regions to catch what the load balancer can't see.

The trap: answering "from our application logs", which by construction can't count the requests that failed before reaching the application, so the SLO stays green during some of the worst outages.

## Self-Assessment

- [ ] I can define SLI, SLO, and SLA and explain the relationship between all three without conflating any pair.
- [ ] I can compute an error budget in minutes/month from a given SLO percentage.
- [ ] I can explain why a burn-rate alert is more actionable than a zero-budget alert.
- [ ] I can explain why an SLA is typically set looser than the SLO backing it.
- [ ] I can compute a burn rate from an observed error rate and pick the multi-window thresholds for a 30-day budget.

## Links

- **Builds on:** [3.2 Availability](02-availability.md), [3.4 Latency and throughput](04-latency-and-throughput.md)
- **Used in:** [11.26 Metrics monitoring and alerting](../phase-11-design-problems/26-metrics-monitoring.md), [11.31 Deployment system](../phase-11-design-problems/31-deployment-system.md)
- **Next:** [3.8 Maintainability and cost](08-maintainability-and-cost.md)
