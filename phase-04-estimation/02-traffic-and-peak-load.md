# 4.2 Traffic and peak load

## Quick Reference

| | |
|---|---|
| DAU → requests/sec | DAU × actions/user/day × requests/action ÷ 86,400 |
| Peak factor | Peak RPS is commonly 2–5x average RPS, not 1x |
| Read/write ratio | Most consumer systems read far more than they write (often 10:1 to 100:1+) |
| Per-day vs per-second | The single most common place to drop or add a zero by mistake |

## What Is This?

Converting a business-level number ("10 million daily active users") into an engineering number ("the system must handle N requests per second at peak") is the core move of every estimation exercise. This topic is the mechanics of that conversion, and the specific places it commonly goes wrong.

## Why Does It Exist?

A design decision — how many servers, what cache size, whether sharding is needed yet — can't be justified against a daily user count directly; it has to be justified against a peak request rate, because that's what the infrastructure actually has to survive at any given moment. This conversion exists as its own topic because it has several non-obvious steps (peak factor, requests per user action, read/write split) that are each easy to skip, producing an estimate that looks rigorous but quietly understates what the system needs to handle.

**Check yourself:** If a service has 10 million daily active users, is "10 million requests per day" already the number needed to size servers? What's missing?

## How It Works

### From daily users to requests per second

The base conversion:

```
DAU × actions per user per day × requests per action ÷ 86,400 seconds/day = average requests/sec
```

Example: 10 million DAU, each performing 20 actions/day (opening the app, scrolling, posting), each action triggering roughly 3 requests (load content, fetch an image, check notification counts) → 10,000,000 × 20 × 3 ÷ 86,400 ≈ 6,944 requests/sec average.

This is the *average* — the number actually needed for capacity planning is the *peak*, which is higher.

### Read/write ratio

Most consumer-facing systems are read-heavy: a social feed might see one write (a post) for every 100+ reads (views of that post by others); a URL shortener might see one write (shortening a URL) for every 100-1000+ reads (redirects). This ratio matters because reads and writes often have very different scaling strategies — reads can be served from caches and replicas (5.10, 6.7's read replicas), while writes usually have to go to a primary source of truth. An estimate that doesn't split read and write traffic can't correctly size either path.

```mermaid
graph LR
  T[Total traffic] --> R["Reads: often 10:1 to 100:1+ of writes"]
  T --> W["Writes: the smaller but often harder-to-scale slice"]
```

### Peak factor

Traffic isn't evenly distributed across the day — there are peak hours (evenings, lunch breaks, depending on the product and audience) where load is substantially higher than the daily average. A **peak factor** (commonly estimated at 2x–5x average, sometimes higher for highly time-concentrated usage) converts average RPS into the peak RPS the system must actually be provisioned for:

```
Peak RPS ≈ Average RPS × peak factor
```

Using the earlier example: 6,944 average RPS × a peak factor of 3 ≈ ~20,800 RPS at peak — the number that should actually drive server count (4.4), not the average.

### Spikes from events

Beyond the normal daily peak, specific events can cause traffic to spike far beyond even the peak factor — a flash sale, a viral post, a major news event, a product launch. These spikes are often an order of magnitude above normal peak and need to be called out explicitly as a separate consideration: does the system need to absorb a 10x spike gracefully (via auto-scaling, queueing, graceful degradation), or is it acceptable for it to degrade under a rare, extreme event? This is a design decision, not something the base peak-factor math alone answers.

### Requests per user action

A single user-visible action often triggers multiple backend requests, not one. Loading a social media feed might trigger: fetching the feed itself, fetching images for each post, logging an analytics event, checking notification counts, and refreshing an ad. Undercounting this (assuming 1 user action = 1 request) significantly understates real request volume — the "requests per action" multiplier in the base formula exists specifically to capture this.

### Putting it together: which requests reach which tier

The total is only the first number. Split it by where each request is served, because each tier is sized separately. Continuing the example of 20,800 peak RPS:

| Slice | Share | Peak RPS | Served by |
|---|---|---|---|
| Static assets (images, scripts) | ~60% | ~12,500 | CDN; almost none reach the origin |
| API reads | ~37% | ~7,700 | App servers; with a 90% cache hit rate, ~770/s reach the database |
| API writes | ~3% | ~600 | App servers and the database primary |

API reads outnumber writes about 12:1 here, inside the usual range. Analytics events aren't in the table: they usually go to a separate ingest pipeline, batched on the client, and are sized on their own. So a headline of "20K requests per second" turns into about 8,300 per second on the app tier, about 770 reads and 600 writes per second on the database. Those last two numbers are the ones that decide whether one primary is enough, and they're far smaller than the headline. Stating the split is also how you show the estimate drove a decision (4.5).

**Check yourself:** Why would assuming "1 user action = 1 request" systematically understate the real request rate a system needs to handle?

## Trade-offs

A higher assumed peak factor means provisioning for a spikier traffic pattern — safer against real spikes, but more expensive if the extra capacity sits idle most of the time (3.8's over-provisioning cost). The right peak factor is workload-specific: a B2B tool used during business hours has a different, more concentrated peak than a global consumer app whose users are spread across time zones (which smooths the peak-to-average ratio somewhat, since "peak hour" for one region is off-hours for another).

## Numbers to Know

- Seconds in a day: 86,400 (from 4.1) — the constant every per-day-to-per-second conversion divides by.
- Peak factor: commonly estimated 2x–5x average RPS absent specific data.
- Read/write ratio for consumer systems: often 10:1 to 100:1+, feature-dependent.

## Gotchas

- Designing for the average instead of the peak — a system provisioned for average RPS will be overwhelmed during every normal peak period, which (depending on the product) might be most of its actual usable hours.
- Forgetting that one user action triggers several requests — this is one of the most common places an estimate silently undercounts actual load by 3-10x.
- Per-day vs per-second slips — mixing up units mid-calculation (forgetting to divide by 86,400, or dividing twice) is the single easiest arithmetic mistake in this whole exercise, and worth double-checking explicitly rather than trusting the first pass.

**Check yourself:** An estimate computes "500,000 requests/day" and uses that number directly to size the number of app servers needed to handle peak load. What's wrong with that step?

## Interview Questions

**Q (High): Walk through converting "20 million daily active users" into a peak requests-per-second figure.**

Answer: Start with DAU × actions/user/day × requests/action to get total daily requests, then divide by 86,400 to get the daily average RPS. Then apply a peak factor (commonly 2-5x, picked based on how concentrated the product's usage pattern is) to get peak RPS — the number actually used for capacity planning. For example: 20,000,000 DAU × 15 actions/day × 2 requests/action = 600 million requests/day; ÷ 86,400 ≈ 6,944 average RPS; at a 3x peak factor, ≈ 20,800 RPS at peak.

The trap: stopping at the average RPS and using it directly for capacity planning — a system sized only for average load will be overwhelmed during every normal peak period.

**Q (High): Why does the read/write ratio matter for an estimate, beyond just getting a correct total traffic number?**

Answer: Reads and writes typically scale through very different mechanisms — reads can be absorbed by caches (5.10) and read replicas (6.7), which can handle very high throughput cheaply; writes usually have to reach a primary source of truth, which is harder to scale horizontally and is often the actual bottleneck even when it's the smaller share of total traffic. An estimate that reports only total RPS, without splitting reads and writes, can't correctly size either path — a system can look adequately provisioned in aggregate while its write path is actually the thing at risk of falling over.

The trap: sizing infrastructure off total request volume alone, when the read-heavy and write-heavy portions of that volume need entirely different scaling strategies.

**Q (High): A service gets 500 million requests a day. A candidate says that's about 6,000 requests per second at peak. What went wrong, and what's the right figure?**

Answer: 500,000,000 ÷ 86,400 ≈ 5,800 requests per second, but that's the daily *average*, not the peak. Apply a peak factor (2–5x depending on how concentrated usage is), giving roughly 12,000–30,000 requests per second to size for. Other slips worth checking at the same step: dividing by 3,600 (seconds in an hour) instead of 86,400, which inflates the answer 24x; dividing twice, once when converting users to requests and again later; and quoting requests per day next to a server capacity in requests per second without converting. Writing the unit next to every number ("5.8K req/s avg, ×3 peak = ~17K req/s") catches most of these.

The trap: per-day vs per-second slips, including calling the average the peak. Write units on every line so a wrong division is visible as soon as it happens.

**Q (Medium): Why would an estimate that assumes "one user action equals one request" be systematically wrong, and in which direction?**

Answer: It would systematically *undercount* real load. A single visible user action — opening a feed, submitting a form — typically fans out into several backend requests (the primary content fetch, image loads, analytics logging, notification checks). Treating each user action as exactly one request ignores this fan-out, understating actual request volume by whatever that multiplier actually is (often 2-10x depending on the feature), which can lead to under-provisioning relative to real load.

The trap: using a plausible-sounding but ungrounded "requests per action" multiplier (or omitting it entirely) without stating the assumption explicitly, which hides exactly where the estimate could be most wrong.

**Q (Medium): Your ticketing site normally peaks at 3x its average load. A major concert goes on sale at 10:00. How do you estimate that load?**

Answer: Scheduled events break the normal peak factor, so estimate them from the event itself. If 2 million people are expected to try for tickets and most arrive within the first two minutes, that's about 2,000,000 ÷ 120 ≈ 17,000 users per second arriving, each making several requests (page load, seat map, refresh loops), so perhaps 50,000–100,000 requests per second, against a normal peak of a few thousand. Numbers like this change the design: put a virtual waiting room in front that admits users at a rate the backend can serve, serve static parts from the CDN, and make seat holds a fast, atomic operation.

The trap: applying the usual peak factor to a known spike. Flash sales, launches and live events can be 10–100x normal peak, concentrated in minutes, and need their own estimate and usually admission control.

**Q (Low): The interviewer gives you 300 million monthly active users, not daily. What do you do with it?**

Answer: Convert to DAU before anything else, because the per-second formula needs daily users. Ask for the DAU/MAU ratio, or state one: a messaging or social app used every day might be 50% or more, a tool people open once a week far lower. At an assumed 30%, 300M MAU is about 90M DAU. Say the ratio out loud, since it moves every number after it by the same factor.

The trap: Plugging 300M straight into the DAU formula, overstating daily traffic by about 3x without anyone noticing.

## Self-Assessment

- [ ] I can convert a DAU figure into average and peak RPS, showing every step including units.
- [ ] I can explain why reads and writes should be estimated separately, not just as a combined total.
- [ ] I can name at least two reasons a naive per-action request count would undercount real traffic.
- [ ] I can split a peak RPS figure by tier (CDN, app servers, database reads and writes) and say which number decides the database design.

## Links

- **Builds on:** [4.1 Numbers to memorize](01-numbers-to-memorize.md)
- **Next:** [4.3 Storage and bandwidth](03-storage-and-bandwidth.md)
