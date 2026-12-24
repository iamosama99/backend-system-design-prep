# 5.13 Rate limiter

## Quick Reference

| | |
|---|---|
| What it does | Caps how many requests a client (user, API key, IP, tenant) can make in a period, rejecting or delaying the rest; enforced at the edge or API gateway, and inside services for specific resources |
| Algorithms | Token bucket (default: allows bursts up to a cap), leaky bucket (smooth output), fixed window, sliding window log, sliding window counter |
| Shared state | Counters in Redis, updated atomically with a script or atomic commands |
| Response | `429 Too Many Requests` with `Retry-After` and remaining-quota headers |
| Biggest traps | Fixed windows allowing double the limit at the boundary; read-then-write races; no decision on fail open vs fail closed |

## What Is This?

A rate limiter counts requests per client and rejects (or queues) those that go over an allowed rate, such as 100 requests per minute per API key, 5 login attempts per minute per account, or 1,000 messages per second per tenant. It's a gate in front of a resource, with a small amount of state per client.

"Design a rate limiter" is one of the most common interview questions, because it's small enough to finish in 45 minutes but tests algorithms, distributed state, atomicity, failure handling and API design.

## Why Does It Exist?

Without limits, one client can consume capacity meant for everyone: a buggy script retrying in a loop, a scraper, a credential-stuffing attack, a customer whose integration suddenly sends 100x its normal volume. Shared resources such as databases, third-party APIs with their own quotas, GPUs and SMS budgets get exhausted, and every other user suffers.

Rate limiting provides:

- **Fairness and protection:** no single client can starve others or overload the backend.
- **Abuse prevention:** brute-force logins, spam, scraping and enumeration become slow and expensive (9.4).
- **Cost control:** expensive operations (sending SMS, LLM tokens, paid third-party calls) are capped per client.
- **Commercial plans:** free tiers get 1,000 calls a day, paid tiers more.

**Check yourself:** Your API has a global limit of 10,000 requests per second but no per-client limits. One customer's batch job sends 9,000 per second. What do your other customers experience?

## How It Works

### Where to limit

```mermaid
graph LR
  C[Clients] --> E[CDN / WAF: per-IP, coarse DDoS limits]
  E --> G[API gateway: per API key, per user, per plan]
  G --> S1[Service: per-tenant limits on expensive operations]
  S1 --> DB[(Database)]
  G --> S2[Service: concurrency limit on a fragile dependency]
  S2 --> X[Third-party API]
  G <--> R[(Redis: shared counters)]
```

- **Edge (CDN, WAF):** coarse, per-IP limits that stop floods before they reach your infrastructure.
- **API gateway (5.4):** the main place for per-client limits, because it sees every request and knows who's calling (API key, authenticated user, plan).
- **Inside a service:** limits that need business context, like 5 password resets per account per hour, or 10 exports per tenant per day, and protection for a specific dependency.
- **Client side:** well-behaved SDKs throttle themselves, which reduces wasted requests but is never a substitute for server-side limits.

### What to limit by

- **API key or client ID:** the standard for APIs; maps to plans and quotas.
- **Authenticated user:** fair per person regardless of how many devices or keys they use.
- **IP address:** the only option before authentication (login pages, sign-up), but crude: thousands of users can share one corporate or mobile carrier NAT address, and attackers rotate through many IPs. Use it as one layer, with generous limits, not the only one.
- **Tenant:** for multi-tenant systems, so one customer can't affect another.
- **Operation:** writes limited more tightly than reads; expensive endpoints (search, export, LLM calls) separately from cheap ones; costs weighted (a request costing 10 units consumes 10 tokens).

Real systems combine several: per-IP at the edge, per-key at the gateway, per-account on sensitive actions.

### The algorithms

**Token bucket.** Each client has a bucket holding up to `capacity` tokens, refilled at `rate` tokens per second. Each request takes one token (or more for costly requests); if the bucket is empty, the request is rejected. It allows bursts up to the bucket size while enforcing the average rate. Only two numbers are stored per client: tokens remaining and the last refill time. This is the most common choice (used by AWS API Gateway and Stripe, among others).

**Leaky bucket.** Requests enter a fixed-size queue that drains at a constant rate; if the queue is full, new requests are dropped. Output is perfectly smooth, which suits protecting a downstream that can't handle bursts (a legacy system, a strict third-party rate). The cost is added latency while requests wait in the queue. Used as a meter instead of a queue (each request "pours" into a bucket that drains at the rate, and is rejected if it would overflow), it makes the same decisions as a token bucket whose capacity equals the leaky bucket's size; the difference is only whether excess requests wait or are rejected.

**Fixed window counter.** Count requests per client in fixed windows (`12:00:00–12:00:59`); reject once the count exceeds the limit; reset when the window changes. Very cheap: one counter with an expiry. Its flaw: a client can send the full limit at the end of one window and again at the start of the next. With a limit of 100 per minute, 100 requests at 12:00:59 and 100 at 12:01:00 means 200 requests in two seconds, double the intended rate.

**Sliding window log.** Store the timestamp of every request (in a Redis sorted set); on each request, remove timestamps older than the window and count the rest. Exact, with no boundary problem, but memory grows with the limit: a client allowed 10,000 requests per hour stores up to 10,000 timestamps.

**Sliding window counter.** Keep fixed-window counts for the current and previous windows, and estimate the count over the last full window by weighting the previous window by how much of it still overlaps:

```
estimate = current_count + previous_count × (1 − elapsed_in_current_window / window_length)
```

At 15 seconds into a minute, with 40 requests so far this minute and 80 last minute: 40 + 80 × 0.75 = 100. It assumes the previous window's requests were evenly spread, so it's approximate, but it removes the boundary burst, uses two counters per client, and is accurate enough in practice (Cloudflare reported an error rate of a few thousandths of a percent of requests with it).

```mermaid
graph LR
  subgraph FW["Fixed window, limit 100/min"]
    W1["12:00 window: 100 requests in last second"] --> W2["12:01 window: 100 requests in first second"]
  end
  W2 --> R["200 requests within ~2 seconds: allowed"]
```

| Algorithm | Memory per client | Bursts | Accuracy | Notes |
|---|---|---|---|---|
| Token bucket | 2 values | Allowed up to capacity | Exact for its model | Default choice |
| Leaky bucket | Queue | Smoothed | Exact | Adds latency; protects fragile downstreams |
| Fixed window | 1 counter | Up to 2x at boundaries | Loose | Simplest |
| Sliding window log | 1 entry per request | None | Exact | Memory-heavy at high limits |
| Sliding window counter | 2 counters | Mostly prevented | Approximate | Good balance |

### Atomic counters in Redis

With many gateway instances, counters must be shared, usually in Redis. The naive implementation reads the count, checks it in application code and writes it back. Two instances handling requests from the same client at the same time both read 99, both decide the request is allowed, and both write 100: two requests got through where one should have. Under load, a client can exceed its limit by a large factor.

Fixes, from simplest:

- **Atomic increment:** for a fixed window, `INCR key` returns the new count atomically; compare it with the limit. The key also needs an expiry, set only once per window. A `MULTI` block can't do "expire only if the count is 1", because commands inside it can't see each other's results. Instead, send `INCR` and `EXPIRE key 60 NX` together in a `MULTI` (the `NX` option, Redis 7+, sets the expiry only if there isn't one), or do both in a Lua script, so a crash between them can't leave a counter that never expires.
- **A Lua script:** Redis runs a script atomically, so read-check-update logic for a token bucket or sliding window runs without interleaving.

```typescript
// Token bucket in Redis, executed atomically as a Lua script.
const TOKEN_BUCKET = `
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_ms = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])

-- Redis's own clock, so every gateway instance sees the same time
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)

local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts = tonumber(state[2]) or now
now = math.max(now, ts) -- never move the refill clock backwards

tokens = math.min(capacity, tokens + (now - ts) * refill_per_ms)
local allowed = tokens >= cost
if allowed then tokens = tokens - cost end

redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', key, math.ceil(capacity / refill_per_ms) + 1000)
return { allowed and 1 or 0, math.floor(tokens) }
`;

async function allow(clientId: string, capacity: number, perSecond: number, cost = 1) {
  const [allowed, remaining] = (await redis.eval(TOKEN_BUCKET, {
    keys: [`rl:${clientId}`],
    arguments: [String(capacity), String(perSecond / 1000), String(cost)],
  })) as [number, number];
  return { allowed: allowed === 1, remaining };
}
```

The script reads the time with `TIME` on the Redis node rather than taking it from the caller: with each gateway passing its own clock, skew between instances would make refill run fast or slow, and a gateway whose clock lags could move the stored timestamp backwards so the same interval is credited twice. Redis 7 replicates a script's effects rather than re-running it, so calling `TIME` inside a script is safe. In a Redis Cluster, all keys a script touches must be in the same hash slot, which is natural here since each client has one key.

### Responding to limited requests

Reject with **`429 Too Many Requests`**, and tell the client what to do:

- `Retry-After: 30` (seconds until it's worth retrying).
- Quota headers on every response, so clients can pace themselves. Many APIs send `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`; the IETF draft being standardized replaces them with two structured fields, `RateLimit-Policy` (the quota) and `RateLimit` (what's left and when it resets).
- A body explaining which limit was hit.

Use `503 Service Unavailable` with `Retry-After` for load shedding (8.7), when the server is overloaded rather than the client over its quota. Alternatives to outright rejection: delaying requests (leaky bucket), degrading the response (cached or reduced results), or, for abuse, silently dropping or challenging (CAPTCHA).

### When the limiter's store is down

If Redis is unreachable, the limiter can't check counts. It must do one of:

- **Fail open:** allow requests without limiting. Availability is preserved, but you're unprotected during the outage, which is when attackers or runaway clients do the most damage.
- **Fail closed:** reject requests. Protection is preserved, but your whole API is down because of a dependency that's only there to protect it.

Most APIs fail open for general traffic, since the limiter shouldn't be what takes down the product, with fallbacks: a local, per-instance in-memory limit (the global limit divided by the number of instances) that applies while Redis is down, and short timeouts on the Redis call so a slow Redis doesn't add latency to every request. Sensitive limits fail closed: login attempts, password resets, payment attempts, SMS sending, where the cost of an unlimited burst is real money or compromised accounts. Decide this per limit, in advance.

### Limits across regions

With gateways in several regions, a client can send traffic to all of them. Options:

- **Per-region limits:** each region enforces its own share (global limit ÷ regions, or weighted by expected traffic). Simple, local and fast, but a client concentrated in one region gets less than its full limit, and one spread across regions can slightly exceed it.
- **Global counters with asynchronous sync:** each region counts locally and periodically shares counts with the others, approximating a global limit. Accurate enough for most quotas, with a small overshoot window.
- **A single global store:** every check crosses regions, adding tens of milliseconds to each request; rarely worth it except for low-volume, high-value limits.

For most APIs, approximate limits are fine: the goal is protection and fairness, not exact accounting. Strict daily or monthly quotas used for billing can be reconciled afterwards from logs.

**Check yourself:** A login endpoint allows 5 attempts per minute per account. Redis is down for 10 minutes. Should this limit fail open or closed? What about the general 1,000-per-minute API limit?

## Design Walkthrough (RESHADED)

### Requirements

- **Functional:** limit requests per client according to configurable rules (per API key, per user, per IP, per endpoint); return 429 with retry information; support bursts within limits; rules changeable without a deploy.
- **Non-functional:** adds under 1–2 ms at p99; handles the full API traffic (say 1 million requests per second); highly available, never the reason the API is down; accurate enough (small overshoot acceptable); works across many gateway instances.
- **Out of scope:** billing-grade usage metering (done offline from logs), DDoS mitigation at the network layer.

### Estimation

1 million requests per second, each a single Redis script call: 1 million Redis operations per second. At around 100,000+ per node, that's about 10–20 Redis primaries with headroom, sharded by client key. Memory: 10 million active clients × about 100 bytes (key, two fields, overhead) ≈ 1 GB, which is small; throughput, not memory, decides the cluster size.

### Storage schema

One Redis hash per client and rule: `rl:{rule}:{clientId} → { tokens, ts }`, with an expiry so inactive clients disappear. Rules stored in a config service: `{ rule_id, match: {api_key_plan, endpoint}, capacity, refill_per_second, fail_mode }`, cached in every gateway.

### High-level design

Rate limiting runs as a filter in each gateway instance. For each request: identify the client, find the matching rules from a local cache of the rule config, run the token-bucket script against the Redis shard for that client, and either forward the request or return 429. Rules are pushed from the config service to the gateways.

```mermaid
graph LR
  C[Client] --> GW[Gateway instance: rate-limit filter]
  GW -->|EVALSHA token bucket| RC[(Redis cluster, sharded by client key)]
  CFG[Rules config service] -. push rules .-> GW
  GW -->|allowed| SVC[Backend services]
  GW -->|limited| R429[429 + Retry-After]
```

### API design

Internal: `allow(clientId, ruleId, cost) → { allowed, remaining, resetAt }`. External: quota headers (`RateLimit-Policy` and `RateLimit`, or the older `X-RateLimit-*` trio), and `429` with `Retry-After` when limited. Admin: `PUT /rules/{id}` to change limits.

### Detailed design

Token bucket per client and rule, executed as an atomic Lua script with Redis's own clock. Script loaded once and called by hash (`EVALSHA`) to save bandwidth. Hot clients (very high volume) can use a local token bucket that reserves batches of tokens from Redis (take 100 at a time), cutting Redis calls by 100x at the cost of a little accuracy. Redis calls have a timeout of a few milliseconds and a circuit breaker; on failure, the rule's configured fail mode applies, with a local per-instance limit as a fallback for fail-open rules.

### Evaluation

- **Redis shard down:** its replica is promoted; counts lost in the failover reset a few clients' buckets to full, a small, acceptable overshoot. While unavailable, rules fail open with local limits or fail closed, per rule.
- **Hot client:** one client's key lives on one shard; local token reservation keeps its load on Redis low.
- **Latency:** one round trip to Redis in the same zone, under a millisecond typically.
- **Many regions:** per-region buckets with each region's share of the limit, or asynchronous count sharing.

### Distinctive component

The atomic check-and-update in the shared store, and the explicit fail-open/fail-closed decision. Getting both right is what separates a working distributed limiter from one that leaks under concurrency or takes down the API.

## Trade-offs

- **Accuracy vs cost:** the sliding window log is exact but stores every request; counters are cheap but approximate. For protection, approximate is fine.
- **Bursts vs smoothness:** token buckets let clients burst, which suits interactive use; leaky buckets smooth traffic, which suits fragile downstreams but adds latency.
- **Central vs local counting:** a shared store gives accurate global limits but adds a network call and a dependency; local per-instance limits are free and always available but only approximate the global limit, and drift as the instance count changes.
- **Fail open vs closed:** availability vs protection, decided per limit by what an unlimited burst would cost.

## Numbers to Know

- Added latency for a Redis-backed check in the same zone: typically under 1 ms.
- One Redis node: around 100,000+ script executions per second for small scripts.
- Fixed window worst case: 2x the limit across a window boundary.
- Sliding window counter error: very small in practice (Cloudflare reported a few thousandths of a percent of requests misjudged).
- Common shapes: login 5–10 attempts per minute per account; general APIs hundreds to thousands per minute per key.

## Gotchas

- Fixed windows letting through double the limit at the boundary: a client sending its full quota at the end of one window and again at the start of the next gets twice the limit in a moment. Use a sliding window counter or token bucket.
- Read-then-write races in Redis: reading the count, checking it in the app and writing it back lets concurrent requests from many gateway instances all pass. Use `INCR` or a Lua script so the check and update are atomic.
- No plan for when the limiter's store is down: fail open leaves you unprotected; fail closed takes the API down. Decide per limit, add local fallbacks, and keep the Redis call's timeout short.
- Limiting only by IP, which punishes many users behind one NAT address and barely slows attackers with many IPs.
- No `Retry-After` or quota headers, so clients retry immediately and make things worse.

**Check yourself:** Your limiter uses `GET` to read a counter and `SET` to write the incremented value. Twenty gateway instances each receive one request from the same client at the same instant when the count is 99 of 100. How many get through?

## Interview Questions

**Q (High): Design a rate limiter for a public API handling 1 million requests per second across many gateway instances.**

Answer: Put the limiter in the API gateway as a filter. Identify the client by API key (or user), match rules from a locally cached config (per plan, per endpoint), and check a token bucket per client and rule stored in a sharded Redis cluster, using an atomic Lua script so concurrent checks can't both pass. Return 429 with `Retry-After` and quota headers when limited. At 1 million checks per second, use 10–20 Redis primaries with replicas, and reduce load from the heaviest clients by reserving batches of tokens locally. Short Redis timeouts and a circuit breaker; general limits fail open with local per-instance fallbacks, sensitive ones fail closed. Across regions, per-region shares of each limit.

The trap: no plan for when the limiter's store is down. The interviewer will ask, and "it won't go down" isn't an answer.

**Q (High): What's wrong with a fixed window counter, and what would you use instead?**

Answer: It resets at window boundaries, so a client can use its whole limit at the end of one window and again at the start of the next, sending double the limit within a couple of seconds. With a 100-per-minute limit, 200 requests in two seconds pass. Use a sliding window counter, which weights the previous window's count by how much of it still overlaps the last full window, or a token bucket, which enforces an average rate with a bounded burst. Both use a couple of values per client. Use a sliding window log only if exactness matters and limits are small.

The trap: fixed windows letting through double the limit at the boundary, because they look correct when tested one window at a time.

**Q (High): Your Redis-based limiter lets clients exceed their limits under heavy concurrency. Why?**

Answer: Almost certainly a read-then-write race: the code reads the current count, compares it with the limit in application code, then writes the new count. Concurrent requests for the same client on different gateway instances interleave, all read the same old value, all pass, and all write. The fix is to make the check and update atomic in Redis: `INCR` returns the new value atomically for counter-based schemes (compare the returned value to the limit), and a Lua script runs a token-bucket or sliding-window update atomically, since Redis executes a script without interleaving other commands.

The trap: read-then-write races in Redis. A shared counter that's updated non-atomically isn't a limit under concurrency.

**Q (High): Redis, which holds your rate-limit counters, becomes unreachable. What should the limiter do?**

Answer: Decide per limit, in advance. For general API limits, fail open: allow traffic so the limiter isn't the cause of a full outage, but fall back to a local in-memory limiter per gateway instance (global limit divided by instance count), so there's still rough protection, and alert. For limits that guard money or security (login attempts, password resets, SMS or payment attempts), fail closed or fall back to a strict local limit, since an unlimited burst there means compromised accounts or real costs. In all cases, use a short timeout and a circuit breaker on Redis so a slow Redis doesn't add latency to every request.

The trap: having no plan for when the limiter's store is down, which in practice means the default behavior of the client library decides, during an incident.

**Q (Medium): Token bucket or leaky bucket?**

Answer: Token bucket when you want to allow short bursts while enforcing an average: a client can save up to `capacity` tokens and spend them at once, then is held to the refill rate. That fits interactive APIs, where users naturally make bursts of requests. Leaky bucket when the downstream must receive a smooth, constant rate, such as a legacy system or a partner API with a strict per-second limit: requests are queued and released at a fixed rate, at the cost of added latency and a queue that can fill. Used as a meter without a queue, a leaky bucket makes the same accept-or-reject decisions as a token bucket of the same size.

The trap: choosing a leaky bucket for user-facing traffic, which delays requests that would have been fine, and fills its queue during spikes.

**Q (Medium): Should you rate-limit by IP address?**

Answer: As one layer, especially before authentication (login, sign-up, password reset pages) and at the edge against floods. But not as the only one. Many legitimate users can share one IP (corporate networks, universities, mobile carrier NAT), so a per-IP limit tight enough to stop abuse blocks them; and attackers spread requests across thousands of IPs (botnets, residential proxies), so per-IP limits barely slow them. Combine it with per-account limits (attempts against one account from any IP), per-API-key and per-user limits after authentication, and other abuse signals (9.4).

The trap: rate limiting only by IP. It's simultaneously too strict for shared networks and too weak against distributed attackers.

**Q (Medium): How do you enforce a limit across three regions?**

Answer: Choose how exact it needs to be. Most often, give each region a share of the limit (equal, or weighted by where the client's traffic usually goes) and enforce it locally: no cross-region calls, so no added latency, with some imprecision when a client's traffic is uneven across regions. For closer accuracy, count locally and share counts between regions asynchronously every second or so, accepting a brief overshoot. Only for low-volume, high-stakes limits is a single global store worth the cross-region round trip on each check. Billing-grade quotas are reconciled from logs afterwards rather than enforced exactly in real time.

The trap: a single global counter store, which adds a 50–150 ms cross-region round trip to every request to make a protection mechanism exact.

**Q (Medium): What should a client see when it's rate-limited?**

Answer: A `429 Too Many Requests` response with a `Retry-After` header saying when to try again, and on every response, quota headers (`RateLimit-Policy` and `RateLimit`, or the common `X-RateLimit-Limit`, `-Remaining` and `-Reset`) so well-behaved clients can slow down before hitting the limit. The body should say which limit was hit (per minute, per day, which endpoint). Clients should retry with backoff and jitter after the indicated time. Use 503 for server overload rather than a client exceeding its quota, so clients can tell "you're sending too much" from "we're struggling".

The trap: returning a 429 without `Retry-After`. Clients then retry immediately in a tight loop, which increases the load the limiter is trying to reduce.

**Q (Low): One API key sends 50,000 requests per second, and the Redis shard holding its bucket is at 100% CPU while the others are idle. What do you do?**

Answer: It's a hot key: every check for that client runs the script on the one shard that owns its key, and resharding or adding nodes doesn't split a single key. Take most of the checks off Redis. Each gateway instance keeps a local token bucket for the hot client and reserves tokens from the shared bucket in batches (say 100 at a time with one script call), serving requests locally until its batch runs out; Redis calls for that client drop by about 100x. The cost is accuracy: tokens reserved by an instance that then sees little traffic are briefly unavailable to others, so keep batches small relative to the limit and let reservations expire. Detect hot clients automatically from call rates, so only they pay that cost.

The trap: "add read replicas" or "give it its own Redis cluster". Every check is a write, so replicas don't help, and one key still lives on one node.

## Self-Assessment

- [ ] Explain where to put rate limits and what to key them by.
- [ ] Describe the five algorithms, their memory cost and burst behavior, and pick one for a scenario.
- [ ] Explain the fixed-window boundary problem with numbers.
- [ ] Implement an atomic token bucket in Redis and explain the race it prevents.
- [ ] Decide fail open or fail closed for different limits, with fallbacks.
- [ ] Design limits for a multi-region API, and return correct 429 responses.

## Links

- **Builds on:** [5.4 API gateway](04-api-gateway.md), [5.10 Distributed cache](10-distributed-cache.md)
- **Deeper in:** [9.4 Protecting against abuse](../phase-09-security-and-operations/04-protecting-against-abuse.md), [8.7 Backpressure and load shedding](../phase-08-apis-and-architecture/07-backpressure-and-load-shedding.md), [5.20 LLM inference and serving](20-llm-inference-and-serving.md)
- **Used in:** [11.11 Notification system](../phase-11-design-problems/11-notification-system.md), [11.15 Ticketmaster](../phase-11-design-problems/15-ticketmaster.md), [11.17 Flash sale](../phase-11-design-problems/17-flash-sale.md), [11.20 Live comments](../phase-11-design-problems/20-live-comments.md), [11.33 ChatGPT](../phase-11-design-problems/33-chatgpt.md)
- **Next:** [5.14 Blob store](14-blob-store.md)
