# 10.3 Hot Keys and the Celebrity Problem

## Quick Reference

| | |
|---|---|
| The problem | Hashing spreads keys evenly, not traffic. One key (a viral post, a celebrity, a flash-sale product) lands on one shard, partition or cache node, and overloads it while the rest sit idle |
| Detecting | Per-shard imbalance in metrics first, then per-key counts: sampled counters or a Count-Min Sketch with a top-K heap in clients or proxies |
| Fixes | Hot reads: in-process cache with a short TTL, copies on several nodes, request coalescing (single flight), serving stale, CDN. Hot writes: split into N sub-keys with suffixes (and a plan to read them back), aggregate before writing, or one in-memory writer |
| Celebrities | Treat accounts with huge followings differently: pull their posts at read time instead of fanning out, cache their profiles aggressively, partition their follower lists |
| Biggest traps | Assuming even hashing prevents hot spots; splitting a key for writes with no plan to read it back; ignoring celebrities in a fan-out design |

## What Is This?

A **hot key** is a single key, such as a cache entry, a database row, a Kafka partition key or a document, that receives a disproportionate share of traffic. Because each key lives in one place (one shard, one cache node, one partition), that place becomes the bottleneck no matter how many machines the system has.

The **celebrity problem** is the most famous case: in a social network, one account with 100 million followers creates hot keys in several ways at once. Its profile is read constantly, its posts are read by millions, its follower list is enormous, and every post it makes triggers work for every follower.

Hot keys come in two kinds, with different fixes:

- **Read-hot:** a key read far more than others (a viral product page, a trending video's metadata, a popular configuration value).
- **Write-hot:** a key updated far more than others (the like counter on a viral post, the stock of a flash-sale item, a global sequence).

## Why Does It Exist?

Real traffic is skewed. Popularity follows a power law (Zipf-like distribution): a small fraction of items gets most of the traffic, and the most popular item may get thousands of times more than the median. On top of that, popularity changes suddenly: a post goes viral, a celebrity posts, a product launches, news breaks.

Distributed systems partition by key: consistent hashing (7.1), hash sharding (6.8), Kafka partitioning by key (5.12), Redis Cluster slots. These balance the **number of keys** per node, and they do it well. They do nothing about **traffic per key**. If one key gets 30% of all requests, the node holding it gets at least 30% of all requests, whether there are 10 nodes or 1,000.

The consequences are severe because they're localized:

- One cache node at 100% CPU, adding latency for every key on that node, not just the hot one.
- One database shard saturated while the others have spare capacity, so adding shards doesn't help.
- One Kafka partition lagging, delaying every event keyed to it.
- Failover moves the hot key to another node, which promptly overloads too.

**Check yourself:** A Redis Cluster with 30 primaries averages 20% CPU, but one node is at 100% and timing out. Will adding 30 more nodes fix it? Why or why not?

## How It Works

### Detecting hot keys

You can't fix what you can't see, and hot keys are often found only after an outage. Build detection in:

1. **Look for imbalance first.** Per-node and per-partition metrics show the symptom: one cache node's CPU or network much higher than the others, one database shard's latency rising alone, one Kafka partition's consumer lag growing. Alert on skew (max vs median), not just on averages.
2. **Then find the key.** Options, from cheapest:
   - **Sampled counting in clients or proxies:** count a sample (say 1%) of keys accessed per interval and report the top ones.
   - **Count-Min Sketch plus a top-K heap** (7.8): fixed memory, approximate counts, and a small heap of the heaviest keys, computed per app server or per proxy and merged centrally. Accurate for exactly what matters here: the frequent items.
   - **Datastore tools:** Redis can report hot keys when using an LFU eviction policy (`redis-cli --hotkeys`); managed databases offer per-key traffic insights (for example DynamoDB's Contributor Insights).
   - Avoid full command logging on a production cache (like Redis `MONITOR`): it can cut throughput badly.
3. **Act automatically where possible.** Detection that feeds a mitigation (promote this key to the in-process cache, mark this account as a celebrity, split this counter) handles a viral spike in seconds; a dashboard someone reads tomorrow doesn't.

```typescript
// Per-process hot-key tracker: approximate counts in fixed memory, report the top keys every few seconds.
class HotKeyTracker {
  private readonly width = 2048;
  private readonly depth = 4;
  private table = Array.from({ length: this.depth }, () => new Uint32Array(this.width));
  private top = new Map<string, number>(); // small candidate set

  record(key: string) {
    let estimate = Infinity;
    for (let d = 0; d < this.depth; d++) {
      const i = hash(key, d) % this.width;
      estimate = Math.min(estimate, ++this.table[d][i]);
    }
    if (this.top.has(key) || this.top.size < 50) this.top.set(key, estimate);
    else {
      const [minKey, minCount] = [...this.top].reduce((a, b) => (b[1] < a[1] ? b : a));
      if (estimate > minCount) { this.top.delete(minKey); this.top.set(key, estimate); }
    }
  }

  drain(): [string, number][] { // called every N seconds; result sent to a central aggregator
    const result = [...this.top].sort((a, b) => b[1] - a[1]);
    this.table.forEach((row) => row.fill(0)); this.top.clear();
    return result;
  }
}
```

### Hot reads: in-process caches

The most effective defence against a read-hot key is to stop sending its reads over the network at all. Each app server keeps a small **in-process (L1) cache** in front of the shared cache (L2, 5.10):

```mermaid
graph LR
  R[Requests] --> A1[App server 1<br/>L1: hot keys, TTL 2 s]
  R --> A2[App server 2<br/>L1]
  R --> A3[App server N<br/>L1]
  A1 -->|miss| C[(Shared cache node<br/>holding the hot key)]
  A2 -->|miss| C
  A3 -->|miss| C
  C -->|miss| DB[(Database)]
```

- With 200 app servers and a 2-second TTL, the shared cache sees at most about 100 requests per second for that key (one per server per 2 seconds), however many million reads the key gets.
- Keep the L1 small (only the hottest keys, LRU or LFU) and the TTL short (1–10 seconds), because L1 copies can't be invalidated easily across hundreds of servers. Accept that the hot key can be a few seconds stale, or broadcast invalidations through pub-sub for data that changes.
- Add jitter to L1 TTLs so all servers don't refresh at the same moment.
- Many systems promote keys into L1 only when the hot-key detector flags them, keeping memory use small.

### Hot reads: replicating the key and reading replicas

When L1 caching isn't enough or the data must be fresher:

- **Copies under several keys:** store the hot value as `product:42#0` … `product:42#7`, which hash to different cache nodes, and have readers pick a random copy. Reads spread across 8 nodes. Writes must update or delete all copies (5.10).
- **Read replicas of the cache or database:** Redis replicas can serve reads for hot keys; database read replicas spread hot rows' reads (10.1), with the usual lag.
- **CDN for public data:** a viral public page or media file belongs at the edge (5.7), where even a few seconds of caching absorbs most traffic.
- **Serve stale while refreshing:** when the hot key's entry expires, serve the old value while one request refreshes it, instead of all requests missing at once.

### Coalescing duplicate requests

A hot key is especially dangerous at the moment it's missing from the cache: every concurrent request misses at once and they all hit the database for the same value (a **stampede**, 5.10). **Request coalescing** (also called **single flight**) makes concurrent requests for the same key share one fetch:

```typescript
// In-process single flight: concurrent loads of the same key share one promise.
class SingleFlight<T> {
  private inFlight = new Map<string, Promise<T>>();

  async do(key: string, load: () => Promise<T>): Promise<T> {
    const existing = this.inFlight.get(key);
    if (existing) return existing;
    const p = load().finally(() => this.inFlight.delete(key));
    this.inFlight.set(key, p);
    return p;
  }
}

const flights = new SingleFlight<Product>();

async function getProduct(id: string): Promise<Product> {
  const local = l1.get(id);
  if (local) return local;                       // no network call at all
  const shared = await redis.getJson<Product>(`product:${id}`);
  if (shared) {
    l1.set(id, shared, 2_000);                   // fill L1 on a shared-cache hit too, or the hot node keeps every read
    return shared;
  }
  return flights.do(id, async () => {
    const p = await db.products.find(id);       // one DB query per key per server, not one per request
    await redis.setJson(`product:${id}`, p, { ttlSec: 60 });
    l1.set(id, p, 2_000);
    return p;
  });
}
```

In-process coalescing reduces duplicate loads to one per server. Across servers, a short-lived lock in the shared cache (`SET key:lock NX PX 2000`) lets one server rebuild while others serve stale data or wait briefly. CDNs and reverse proxies do the same thing for HTTP (request collapsing).

### Hot writes: splitting a key with suffixes

A write-hot key can't be fixed by caching: every write has to land somewhere durable. The standard fix is to **split the key into N sub-keys** so writes spread across nodes:

- Writer: pick a random suffix 0…N−1 and update `likes:post42#7`.
- Reader: the value is the combination of all N sub-keys.

This only works when updates can be combined: increments (sum), maximum or minimum, set unions, appends. It doesn't work for "set the value to X" or for decisions that need the whole value at once, such as "decrement stock only if stock > 0" across sub-keys (each sub-key can enforce its own share instead, as in 11.17).

**The read path is the part people forget.** Writes became cheap; reads now cost N lookups, and something must know that the key is split and how many parts it has. Options:

- **Read all N and combine** (a multi-get): fine for small N and moderate read rates.
- **Periodic rollup:** a background job sums the sub-keys into a single cached total every second or so; reads hit the total. Reads are cheap and slightly stale.
- **Combine at read time and cache the result** briefly.

And keep a record of which keys are split and into how many parts: either a fixed N for all keys of a type (simple, wastes reads on cold keys), or dynamic splitting for detected hot keys with a small registry (efficient, more moving parts). Changing N for a live key must be handled carefully so no sub-key is forgotten when reading.

```typescript
const SPLITS = 16;

export async function like(postId: string) {
  const shard = Math.floor(Math.random() * SPLITS);
  await redis.incr(`likes:${postId}#${shard}`); // writes spread across up to 16 nodes
}

export async function likeCount(postId: string): Promise<number> {
  const cached = await redis.get(`likes:${postId}:total`);
  if (cached !== null) return Number(cached);
  const keys = Array.from({ length: SPLITS }, (_, i) => `likes:${postId}#${i}`);
  const parts = await redis.mget(keys); // the read side of the split: one multi-get, not one key
  const total = parts.reduce((sum, v) => sum + Number(v ?? 0), 0);
  await redis.set(`likes:${postId}:total`, total, { EX: 2 }); // short-lived rollup for hot readers
  return total;
}
```

### Hot writes: aggregate first, or use a single writer

Two alternatives to splitting (10.2):

- **Aggregate before writing:** buffer increments per key in each process (or in a stream processor), and write one combined update per interval. A million likes per minute on one post, spread over 20 app servers that each flush once per second, become 1,200 writes per minute instead of a million.
- **A single in-memory writer per key:** route all updates for the key, through a queue partitioned by key, to one process that holds the current value in memory and persists it from the log. This suits state that needs one consistent view, like an order book per stock symbol or a live auction's highest bid. Its ceiling is one process's throughput, which is very high for in-memory work.

### Hot partition keys in streams

In Kafka or any keyed stream, all events for a key go to one partition, and so to one consumer. A viral ad or a trending hashtag makes one partition lag while others idle. Common fix, used in click aggregation (11.25) and top-K counting (11.19):

1. **Salt the hot key:** partition by `key + random(0..N−1)` so its events spread over N partitions and consumers. This gives up per-key ordering, which is fine for counting.
2. **Aggregate in two stages:** each consumer pre-aggregates its share (count per ad per minute for its salted keys), and a second stage combines the partial results per real key. MapReduce calls the first stage a combiner.

```mermaid
graph LR
  E[Click events for hot ad 42] --> P1["Partition: ad 42, salt 0"]
  E --> P2["Partition: ad 42, salt 1"]
  E --> P3["Partition: ad 42, salt 2"]
  P1 --> A1[Stage 1: partial count<br/>ad 42, minute 10:05 = 31,200]
  P2 --> A2[Stage 1: 30,950]
  P3 --> A3[Stage 1: 31,410]
  A1 --> F[Stage 2: combine by real key<br/>ad 42, 10:05 = 93,560]
  A2 --> F
  A3 --> F
```

The same "split, then combine" rule applies: salting without the second stage produces three partial counts nobody adds up.

### Celebrity accounts

In social systems, a few accounts have followings millions of times larger than the median. Designs that work for typical users break for them in several places:

- **Fan-out on write** (10.4): copying a new post into every follower's timeline costs one write per follower. For a user with 300 followers that's trivial; for one with 100 million it's 100 million writes per post, minutes of delay for followers, and a queue backlog that delays everyone else's posts. The standard fix is a **hybrid**: fan out on write for normal accounts, and for celebrities, don't fan out at all; their posts are fetched at read time and merged into each follower's timeline.
- **Hot reads of their profile and posts:** handled with L1 caching, replicated keys and CDN caching as above.
- **Huge follower lists:** a single row or partition holding 100 million follower IDs is a hot and oversized key. Partition follower lists into chunks (`followers:celeb#chunk17`), and process them in batches when you must iterate (notifications).
- **Counters:** follower counts, likes and views on celebrity posts are write-hot; use split counters or aggregation (5.18).
- **Notifications:** notifying 100 million followers of a post is a bulk job spread over time with rate limits (10.4), not a synchronous loop.

Implementation detail that matters: the system needs to **know** who the celebrities are. A flag set by a follower-count threshold (say, over 1 million, or the top 0.01% of accounts), updated as accounts grow, chooses the code path. The threshold is a tuning knob: it balances fan-out cost against read-time merge cost.

**Check yourself:** A celebrity with 50 million followers posts. With pure fan-out on write at 100,000 timeline inserts per second, how long until the last follower sees it? What happens to posts from ordinary users made during that time?

## Trade-offs

| Technique | Fixes | Cost |
|---|---|---|
| In-process (L1) cache | Read-hot keys, by orders of magnitude | Seconds of staleness; memory per server; hard to invalidate everywhere |
| Replicated key copies | Read-hot keys across cache nodes | Every write must update all copies |
| Request coalescing | Stampedes on hot misses | Slight latency for waiters; lock logic across servers |
| Serving stale | Stampedes and refresh spikes | Users see slightly old data |
| Split key with suffixes | Write-hot commutative values | Reads touch N keys or need a rollup; must track which keys are split |
| Aggregate before writing | Write-hot counters and metrics | Recent increments in memory can be lost; values lag |
| Single in-memory writer | Write-hot state needing one consistent view | Throughput capped at one process; needs a log for recovery |
| Salting stream keys | Hot partitions | Loses per-key ordering; needs a second aggregation stage |
| Celebrity special-casing | Fan-out explosions | Two code paths; read-time merging for followers of celebrities |

A general rule: **apply the special handling only to keys that are actually hot.** Splitting every counter 16 ways or L1-caching everything multiplies cost for the 99.9% of keys that are cold. Detection plus targeted mitigation is cheaper than uniform over-engineering.

## Numbers to Know

- One Redis node: around 100,000+ simple operations per second; one hot key can't exceed that node's capacity (minus everything else on it).
- In-process caching ceiling: requests to the shared cache for a key ≈ number of app servers ÷ L1 TTL. 200 servers with a 2-second TTL: about 100 per second.
- Count-Min Sketch for hot-key detection: a few KB to a few hundred KB of memory per process for useful accuracy on the top keys.
- Power-law traffic: the top 1% of items often get a large share (often half or more) of requests.
- Celebrity fan-out: 100 million followers at 100,000 timeline writes per second is about 17 minutes per post.
- Split factor N: peak writes on the key ÷ what one node handles comfortably, with headroom, typically 4–64 for counters.

## Gotchas

- **Assuming even hashing prevents hot spots.** Consistent hashing and hash sharding balance keys, not traffic; a key receiving 30% of requests puts 30% of load on one node whatever the cluster size. Monitor per-node and per-partition skew, detect hot keys, and add targeted mitigation.
- **Splitting a key for writes with no plan to read it back.** Writes spread across `key#0…#15`, but readers still read `key`, or nobody sums the parts, or N changes and some parts are forgotten. Design the read side with the split: a multi-get with a fixed N, or a periodic rollup, and a record of which keys are split.
- **Ignoring celebrities in a fan-out design.** Fan-out on write turns one post by a 100-million-follower account into 100 million writes and a backlog that delays everyone. Flag large accounts, skip fan-out for them, and merge their posts at read time.
- **Finding hot keys only after an outage,** because metrics show averages instead of max vs median per node.
- **L1 caches with long TTLs and no invalidation,** serving stale data for minutes.
- **Raising the TTL to fix a stampede,** which only makes it rarer.
- **Salting a stream key without a second aggregation stage.**
- **Splitting every key,** paying N reads for cold data.

**Check yourself:** A trending hashtag makes one Kafka partition lag by 10 minutes while 63 others are idle. What do you change, and what do you give up?

## Interview Questions

**Q (High): One item suddenly gets a huge share of traffic and its cache node is overloaded. What do you do?**

Answer: First confirm it's one key: per-node metrics show the skew, and a hot-key detector (sampled counts or a Count-Min Sketch with a top-K) names the key. For reads, add an in-process cache with a short TTL on every app server, so the cache node sees at most one request per server per TTL; spread the key's copies across several nodes and read a random one; coalesce concurrent misses so only one request rebuilds it; serve stale data while refreshing; and put public content behind a CDN. For writes, split the key or aggregate updates before writing.

The trap: assuming even hashing prevents hot spots, or "adding more cache nodes", which leaves the hot key on one node.

**Q (High): Your fan-out-on-write feed works well in testing. What breaks when an account with 80 million followers joins, and what do you change beyond the timeline?**

Answer: Each of its posts becomes 80 million timeline inserts: at 100,000 inserts per second that's over 13 minutes per post, and the backlog delays every ordinary user's posts behind it. Flag accounts above a follower threshold (kept up to date as accounts grow) and pull their posts at read time instead (10.4). The same account is hot elsewhere too: its profile and posts are read-hot (L1 caches, replicated copies, CDN); its follower list is an oversized key (store it in chunks and iterate in batches); its like, view and follower counters are write-hot (split or aggregate); and notifying its followers is a rate-limited bulk job on its own queue. When an account crosses the threshold, some of its posts were pushed and later ones are pulled, so the merge deduplicates by post ID.

The trap: "The fan-out queue just takes longer for big accounts". That's ignoring celebrities in a fan-out design, and fixing only the timeline still leaves their follower list, counters and notifications hot.

**Q (High): A like counter was split into 16 sub-keys. For a viral post the team raises the split to 64, and the displayed count drops by most of the new likes. What went wrong, and how should the split be designed?**

Answer: Writers now spread over 64 sub-keys, but the read path (in another service, or in a cached rollup job) still sums 16, so likes landing in sub-keys 16 to 63 are invisible. The number of parts has to live in one place that both sides read: a fixed N per key type in shared code, or a small registry (`split:likes:post42 = 64`) for keys split dynamically when the detector flags them. Only ever grow N, and have readers sum every part up to the largest N used. Then choose the read path: a multi-get of all parts for moderate read rates, or a rollup that sums the parts every second into one total that hot readers hit.

The trap: "Pick a random suffix on each write and you're done", which is splitting a key for writes with no plan to read it back.

**Q (Medium): How do you detect hot keys in production?**

Answer: Watch for imbalance first: per-node CPU, network and latency on caches, per-shard load on databases, per-partition lag on Kafka, alerting on max versus median rather than averages. Then identify keys: sample key accesses in clients or proxies and report the top ones, or keep a Count-Min Sketch with a small top-K heap per process and merge them centrally; use datastore tools like Redis's LFU-based hot-key report or managed per-key insights. Feed detections into automatic mitigations such as L1 promotion or key splitting. Avoid full command logging on production caches.

The trap: relying on average metrics, which hide one overloaded node among many idle ones.

**Q (Medium): What is request coalescing, and where does it apply?**

Answer: Concurrent requests for the same missing key share a single fetch instead of each going to the backend. In process, a map of in-flight promises per key means only one load per key per server; across servers, a short lock in the shared cache lets one server rebuild while others serve stale data or wait briefly; CDNs and proxies collapse identical concurrent requests to the origin. It prevents stampedes when a hot entry expires or is invalidated, and it bounds backend load per key by the number of servers rather than the number of requests.

The trap: raising the TTL instead, which only makes the stampede less frequent, not smaller.

**Q (Low): A Kafka topic keyed by ad ID has one partition lagging because one ad went viral. How do you fix it?**

Answer: Add a random salt to the key for that ad (or all keys) so its events spread across several partitions, and aggregate in two stages: consumers compute partial counts per salted key and time window, and a second stage combines partials per real ad ID. Salting gives up per-key ordering, which counting doesn't need. If ordering matters, salting is out: give the hot key a dedicated, faster consumer path, or partition by a finer key whose order is all you need (for example ad ID plus campaign), since adding partitions alone never splits one key. Watch lag per partition so the next hot key is caught early.

The trap: salting the key and forgetting the second stage, leaving several partial counts per ad.

## Self-Assessment

- [ ] Explain why consistent hashing doesn't prevent hot spots.
- [ ] Detect hot keys with per-node skew metrics and a Count-Min Sketch with a top-K.
- [ ] Protect a read-hot key with L1 caches, replicated copies, coalescing and stale serving.
- [ ] Split a write-hot key and design its read path.
- [ ] Fix a hot stream partition with salting and two-stage aggregation.
- [ ] Describe celebrity handling in fan-out, follower lists and counters.

## Links

- **Builds on:** [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md), [7.8 Probabilistic data structures](../phase-07-distributed-systems/08-probabilistic-data-structures.md)
- **Used in:** [11.3 Twitter](../phase-11-design-problems/03-twitter.md), [11.19 Top K trending](../phase-11-design-problems/19-top-k-trending.md), [11.25 Ad click aggregator](../phase-11-design-problems/25-ad-click-aggregator.md)
- **Next:** [10.4 Fan-out on write vs read](04-fan-out-on-write-vs-read.md)
