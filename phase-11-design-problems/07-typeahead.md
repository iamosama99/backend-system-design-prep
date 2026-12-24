# 11.7 Typeahead Suggestion

## Quick Reference

| | |
|---|---|
| Core problem | Return the top 10 completions for whatever prefix the user has typed so far, in a few milliseconds, hundreds of thousands of times a second |
| Data structure | A trie with the top-K completions precomputed and stored at every node, so a lookup is one walk down the prefix with no subtree search. Served as a compact radix trie (≈20 GB per large locale); flattened into a prefix → top-K table (≈100+ GB) only when sharded |
| Freshness | Rebuilt offline from query logs (hourly or daily batch, with time decay and filtering), plus a small streaming "trending" layer merged in at query time. Never updated live per search |
| Serving | In memory, read-only, immutable snapshots. Full replicas if the index fits in one machine; otherwise shard by a hash of the prefix (or balanced ranges), never by first letter |
| Latency budget | ≈100 ms from the request leaving the client to suggestions on screen: network ≈20–40 ms to a nearby edge, edge-to-server ≤30 ms on a miss, server < 10 ms, render ≈10 ms. The 50–100 ms debounce happens while the user is still typing, before this clock starts |
| Client | Debounce, cancel stale requests, ignore out-of-order responses, cache results by prefix, HTTP-cacheable responses for popular prefixes |
| Biggest traps | A database query on every keystroke; updating the trie live on every search; sharding by first letter |

## What's Being Tested

Typeahead (autocomplete) is a small feature with an extreme latency target and a huge request rate, and it tests whether you can **move work out of the request path** entirely:

- **Precomputation.** Finding the most popular completions of "fa" among hundreds of millions of queries is expensive. Done at request time, it can't meet a 10 ms budget. Done ahead of time and stored at each prefix, it's a single lookup. The interviewer wants to see the top-K stored at every trie node, and the reasoning for it.
- **Separating the read path from the write path.** Suggestions come from what people search for, so there's a tempting design that updates counts live. It's the wrong design: suggestions should be rebuilt offline from logs, filtered and smoothed, and served from immutable snapshots.
- **Sharding with skewed keys.** Prefixes aren't evenly distributed. "s" has far more completions and far more traffic than "x", and one-letter prefixes are hit on nearly every search.
- **The client as part of the system.** Debouncing, cancellation and caching on the client cut load by several times and fix correctness problems (stale responses arriving out of order) that no server design can.

## Try It First

Attempt this in 45 minutes before reading on: design the search-box autocomplete for a large search engine. As the user types, show the 10 most popular queries that start with what they've typed, within about 100 ms. Suggestions should reflect recent popularity, including breaking news within the hour, and never show offensive suggestions.

## Requirements

### Functional

- Given a prefix, return up to 10 suggested completions, ranked by popularity.
- Suggestions reflect query popularity over recent days, weighted toward recent activity.
- Newly trending queries (breaking news) appear within about 15 minutes.
- Filter out offensive, dangerous and personal-information suggestions.
- Suggestions per locale (language and region).

### Non-functional

- 3 billion searches a day; each search triggers several suggestion requests as the user types.
- Suggestions on screen within about 100 ms of the request being sent (the debounce wait comes before that, while the user is still typing); server-side p99 under 10 ms.
- Highly available: if suggestions fail, the search box must still work (suggestions are an enhancement).
- Eventual consistency is fine: a suggestion that's an hour behind is acceptable.

### Out of scope

- Ranking full search results (only the suggestions).
- Spelling correction and fuzzy matching in depth (mentioned under With More Time).
- Deep personalization (a light blend with the user's own history is discussed).

## Estimation

**Requests.**

- 3B searches/day. An average query is about 20 characters, but users pick a suggestion or stop typing early, and the client debounces, so assume about 6 suggestion requests per search: 18 billion requests/day ≈ 210,000/s on average, about 500,000/s at peak.
- Without debouncing, every keystroke is a request: about three times as many. The client design alone is worth hundreds of thousands of requests per second.

**Data size.**

- Distinct queries seen in the last 30 days: billions, mostly unique one-offs (typos, long specific queries). Keep only queries seen at least, say, 20 times by at least 5 distinct users. That filter removes the long tail and most personal information, leaving about 100–200 million candidate queries per large locale.
- A trie over 150 million queries averaging 25 characters: a compressed (radix) trie has on the order of a few hundred million nodes. Storing the top 10 completions at each node as 4-byte references to a query table is about 40 bytes, plus about 20 bytes of node structure: roughly 300M × 60 bytes ≈ 18 GB, plus about 4 GB for the query strings.
- Flattened into a prefix → top-10 table, the size is **not** similar. A flat table needs every prefix, including each character of the chains the radix trie collapses. For 150 million queries of about 25 characters, that's on the order of 1–2 billion distinct prefixes up to 30 characters. At about 70 bytes each (the prefix string as the key, 40 bytes of IDs, hash-table overhead), that's roughly **100–150 GB**.

As a radix trie, the serving index is **about 20–25 GB**. That fits in one server's memory, even twice over during a snapshot swap, so the default is full replicas of the trie. The flattened table is several times larger. It's the right shape only once the index is sharded anyway, where each shard holds a slice of it. That choice shapes the sharding decision below.

**Query logs.** 3B searches × about 200 bytes per log record ≈ 600 GB/day into the data lake, aggregated by a batch job into a few GB of counts.

**Bandwidth.** 500,000 requests/s × about 500 bytes of compressed JSON ≈ 250 MB/s ≈ 2 Gbps at peak. Small. The challenge is request rate and latency, not bytes.

## Storage Schema

**Query log events** (Kafka, then the data lake), one per executed search:

| Field | Notes |
|---|---|
| `ts` | event time |
| `query_normalized` | lowercased, trimmed, whitespace collapsed, Unicode-normalized |
| `locale` | e.g. `en-US` |
| `user_hash` | a salted hash, to count distinct users without storing identities |
| `source` | typed, clicked a suggestion, voice |

**Aggregated counts** (a warehouse table, rebuilt by the batch job):

| Column | Notes |
|---|---|
| `locale`, `query` | key |
| `day` | partition |
| `count`, `distinct_users` | for thresholds and smoothing |

**Snapshot artifacts** (blob store): one immutable file per locale per build, for example `typeahead/en-US/2026-12-22T06/trie.bin`, containing the serialized prefix table and query strings, with a manifest listing the version and checksum.

**Trending overlay** (in memory on serving nodes, refreshed every minute): a small map of prefix → trending queries with scores, for queries surging in the last hour.

**Blocklist** (a small versioned list): terms and patterns that must never be suggested, applied at build time and again at serve time. A new entry also triggers a CDN purge of the affected prefixes, so the removal takes effect within seconds at the edge, and within the short browser max-age everywhere else.

## High-Level Design

```mermaid
graph LR
  U[Browser / app] -->|debounced GET /suggest?q=| E[CDN edge<br/>caches popular prefixes]
  E --> LB[Load balancer]
  LB --> S1[Suggest server<br/>in-memory snapshot]
  LB --> S2[Suggest server<br/>in-memory snapshot]
  U -->|search executed| SE[Search service]
  SE --> K[[Kafka: query log]]
  K --> DL[(Data lake)]
  DL --> B[Batch build:<br/>aggregate, decay, filter,<br/>build trie with top-K]
  B --> BS[(Blob store:<br/>versioned snapshots)]
  BS -->|load + atomic swap| S1
  BS --> S2
  K --> ST[Stream job:<br/>trending queries,<br/>last 15-60 min]
  ST -->|overlay every minute| S1
  ST --> S2
  BL[(Blocklist)] --> B
  BL --> S1
```

There are two completely separate paths:

- **The read path:** client → CDN edge → suggest servers → an in-memory lookup. No database, no writes, no network calls inside the server.
- **The write path:** search events → Kafka → a batch build every hour or day, and a streaming job for trends. The batch build produces an immutable snapshot that servers load and swap in atomically.

The only connection between them is the snapshot file (and the small trending overlay). That separation is what makes the read path fast and predictable.

## API Design

```
GET /v1/suggest?q=fac&locale=en-US&limit=10
  200
  Cache-Control: public, max-age=60, s-maxage=600
  {
    "q": "fac",
    "suggestions": [
      { "text": "facebook" },
      { "text": "facebook login" },
      { "text": "face swap" },
      { "text": "factorial calculator" }
    ],
    "version": "en-US/2026-12-22T06"
  }
```

- **GET with the prefix in the query string**, so responses are cacheable by browsers and CDNs. Non-personalized responses for popular prefixes are cached at the edge for minutes (`s-maxage`), where they can be purged. Browsers get only a minute (`max-age`), because a browser cache can't be purged when a suggestion must be removed urgently.
- **The response echoes `q`**, so the client can discard a response that doesn't match what's currently in the box.
- **No scores in the response**: they're internal, and exposing them invites gaming.
- **Personalized suggestions** (the user's own recent searches) come from a separate call or from the client's local history, so the shared, cacheable response stays shared.

## Detailed Design

### A trie with the top suggestions at each node

A trie stores strings by their characters: each node is a prefix, each edge adds one character, and a node is marked as a complete query with its popularity score.

**The naive trie lookup** for the top 10 completions of "fa":

1. Walk down from the root: f → a. That's cheap: one step per character.
2. Collect every complete query in the subtree under "fa".
3. Sort them by score and return the top 10.

Step 2 is the problem. The subtree under "fa" contains every query starting with "fa", millions of them. Under "a" or "s", tens of millions. Traversing that per keystroke, at 500,000 requests per second, is impossible within 10 ms.

**The fix: store the answer at every node.** At build time, compute each node's top-K completions and store them in the node. A lookup becomes: walk down the prefix (at most about 30 steps), read the list stored there, done. The cost no longer depends on how many queries share the prefix.

```mermaid
graph TD
  R((root)) --> F((f))
  F --> FA((fa<br/>top: facebook, face swap,<br/>fantasy football, ...))
  FA --> FAC((fac<br/>top: facebook, facebook login,<br/>face swap, ...))
  FA --> FAN((fan<br/>top: fantasy football,<br/>fandango, ...))
  FAC --> FACE((face<br/>top: facebook,<br/>facebook login, face swap, ...))
```

**Building it bottom-up.** Each node's top-K is the best K among its own query (if it's a complete query) and its children's top-K lists. Because every child already holds its own top K, merging children's lists is enough: any query in a node's top K must be in the top K of the child it lives under.

```typescript
const K = 10;

interface Node {
  children: Map<string, Node>;
  score: number;          // > 0 if this prefix is itself a complete query
  queryId: number;        // reference into the query string table
  top: number[];          // query IDs of the top K completions, best first
}

// Post-order traversal: children first, then merge their top-K lists with this node's own query.
export function computeTopK(node: Node, scoreOf: (id: number) => number): void {
  const candidates: number[] = node.score > 0 ? [node.queryId] : [];
  for (const child of node.children.values()) {
    computeTopK(child, scoreOf);
    candidates.push(...child.top);
  }
  node.top = topKByScore(candidates, K, scoreOf); // a small heap or partial sort
}

export function lookup(root: Node, prefix: string): number[] {
  let node: Node | undefined = root;
  for (const ch of prefix) {
    node = node.children.get(ch);
    if (!node) return [];                 // no query starts with this prefix
  }
  return node.top;                        // precomputed: no subtree traversal
}
```

The build is a batch computation over the whole trie, a few minutes for hundreds of millions of queries on one large machine, or distributed by first few characters. The cost is memory: K references at every node. Storing K = 10 (or 15–20, to leave room for serve-time filtering) is the usual compromise.

**Compact serving form.** The structure served from memory is a **compressed (radix) trie**, which merges chains of single-child nodes ("facebo" → "ok"). Every prefix along such a chain has the same completions, so one top-K list serves the whole chain, and that is what keeps the index around 20 GB. It serializes into a compact, memory-mappable file.

**Flattening, when sharded.** The trie can also be turned into a plain table, `prefix → [top K query IDs]`, for every prefix up to a maximum length (queries longer than about 30 characters rarely need suggestions). A lookup is then a hash map get, and each key lives on exactly one shard. The cost is size: every chain character becomes its own entry, several times the trie's memory. So flatten only when the index is sharded and each shard holds a slice. Practical refinements:

- **Minimum prefix length:** many products don't suggest for an empty box or a single character, or serve those few prefixes from a precomputed list on the CDN.
- **Score quantization:** scores are needed only to build the lists, not at serve time, so serving stores only IDs in order.

### Rebuilding offline from query logs

Suggestions are derived from what people search for, and they're rebuilt from logs on a schedule rather than updated live:

1. **Collect:** every executed search emits a log event to Kafka, which lands in the data lake (8.10).
2. **Aggregate:** a batch job (Spark or similar), hourly or daily, counts queries per locale per day, with distinct users.
3. **Score with time decay:** combine the last N days with exponential decay so recent popularity counts more, for example `score = Σ count_d × 0.5^(age_d / half_life)` with a half-life of a few days. Yesterday's surge counts fully; last month's barely.
4. **Filter:**
   - **Thresholds:** at least 20 searches by at least 5 distinct users. This removes one-off queries, including most that contain personal information (names with addresses, phone numbers, order IDs), and makes it expensive to plant a suggestion.
   - **Blocklist and classifiers:** offensive, hateful, sexual, violent and dangerous suggestions, plus suggestions that associate real people with crimes. These are removed before the trie is built.
   - **Spam detection:** queries with suspiciously concentrated sources (one IP range, one user agent) are dropped.
5. **Build:** construct the trie, compute top-K per node, and serialize per locale (as a radix trie, or flattened and split per shard if sharded).
6. **Validate:** compare with the previous snapshot (size, top suggestions for a fixed set of probe prefixes, blocklist checks). Refuse to publish a snapshot that looks broken.
7. **Publish:** write the snapshot and its manifest to the blob store; servers pick it up.

**Why not update the trie live on every search?**

- **Write load on the read path.** Every search would update a count at one node and possibly the top-K lists of every ancestor, up to 30 updates per search, at tens of thousands of searches per second, on the same structure serving 500,000 lookups per second. That needs locking or concurrent data structures in the hottest code path, destroying the "read-only, lock-free" property that makes serving fast.
- **Consistency across replicas.** Each server would need the same stream of updates, in order, or suggestions would differ by server.
- **No filtering.** Live updates skip the thresholds, blocklists and spam checks. Anyone could make a suggestion appear by searching for it repeatedly, including offensive text or another person's name and phone number.
- **No smoothing.** Raw live counts swing with noise; decayed batch counts are stable.
- **Most of the value of freshness can be had more cheaply**, with a small trending layer (below).

### Freshness: a streaming trending layer

A daily build is too slow for breaking news: when something happens, people search for it within minutes, and suggestions should follow within about 15 minutes. A small streaming job covers this:

- It consumes the same query log from Kafka and counts queries in sliding windows (the last 15 and 60 minutes) per locale (8.10).
- It compares each query's recent rate with its baseline from the last snapshot, and flags queries whose rate jumped sharply and that pass the same thresholds (distinct users) and filters.
- Every minute, it publishes a small **overlay**: a few thousand trending queries with boosted scores, each expanded to its prefixes, so the overlay is a small prefix → trending entries map.
- Suggest servers merge the overlay with the snapshot at query time: take the snapshot's top-K for the prefix, add overlay entries for the same prefix, re-sort by score and cut to K.

The overlay is small enough to replace wholesale every minute, so it doesn't need incremental updates either. Each server swaps it in atomically, just like a snapshot.

### Serving from memory, with sharding

Suggest servers are simple: load a snapshot into memory (or memory-map the file), answer lookups, merge the overlay, apply the serve-time blocklist and return. There's no I/O in the request path.

**Deploying a new snapshot.** A server downloads the new file in the background, loads it alongside the old one, verifies it, then swaps a single pointer so new requests use the new snapshot, and frees the old one when in-flight requests finish. This needs memory for two snapshots at once. Rollout is gradual across the fleet (a few servers, then the rest), with automatic rollback if error rates or empty-result rates rise. Requests during the rollout might see either version, which is fine for suggestions.

**Replicate or shard?** It depends on size:

- **If one locale's index fits comfortably in one server's memory** (the ≈20 GB radix trie fits; leave room for two copies during a swap), **replicate it in full** on every server for that locale. Any server answers any prefix, load balancing is trivial, and there's no fan-out or routing. Throughput scales by adding replicas. At about 50,000 lookups per second per server, 500,000 per second at peak needs about 10 servers per region plus headroom.
- **If it doesn't fit** (many locales on one fleet, much larger query sets, or per-segment indexes), **shard it**, and route each request to the shard that owns its prefix.

**How to shard prefixes:**

| Scheme | Balance | Routing | Verdict |
|---|---|---|---|
| By first letter | Very uneven: far more English queries start with "s", "c" or "p" than "x", "q" or "z", and traffic is skewed the same way | Trivial | **The trap**: hot, oversized shards and idle ones |
| By range of prefixes with computed boundaries ("a"–"ap", "aq"–"bk", ...) | Balanced, if boundaries are chosen from the actual distribution of data and traffic at build time | A small boundary table in the router | Good; boundaries must be recomputed with each build |
| By hash of the full prefix (with the flattened table) | Even data distribution | Hash the prefix, pick the shard | Good for data; each lookup is a single key, so no tree traversal crosses shards |

With the flattened prefix table, hashing the prefix is the simplest balanced scheme: every lookup is one key on one shard. Range sharding with computed boundaries works with a tree-shaped index and keeps related prefixes together.

**Hot prefixes** are a separate problem from balance. Short prefixes ("a", "f", "th", "fa") appear at the start of an enormous share of searches. Whatever the sharding scheme, the shard holding "f" sees a huge fraction of traffic. Handle hot prefixes with caching rather than sharding: they're cacheable at the CDN and in browsers (non-personalized, change at most hourly), and with full replication they're spread across every server anyway (10.3).

### The latency budget

Suggestions feel instant when they appear within about 100 ms of the user pausing. The debounce wait comes first, during typing; the 100 ms is counted from the moment the request is sent. The budget:

| Step | Time | How |
|---|---|---|
| Debounce wait | 50–100 ms (only while typing quickly) | Client waits for a pause before sending |
| Network to the edge | 10–40 ms round trip | CDN or edge point of presence near the user; a persistent HTTP/2 or HTTP/3 connection, so no new handshake per request |
| Edge cache hit | ≈1 ms | Popular prefixes |
| Edge to suggest server (miss) | 5–30 ms | Regional servers |
| Server processing | < 5 ms p99 | In-memory lookup, overlay merge, serialization |
| Render | ≈10 ms | Small DOM update |

The server is the smallest part of the budget, which is why the precomputed trie matters: a server that does a subtree search or a database call can single-handedly blow the budget. The network round trip is the biggest, which is why requests go to the nearest edge over a connection that's already open.

### Client-side debouncing and caching

The client does as much for latency and load as the server:

- **Debounce:** send a request only after the user pauses typing for about 50–100 ms. Someone typing "facebook login" quickly sends 2–4 requests instead of 14. (Some products send the first keystroke immediately and debounce after.)
- **Cancel stale requests:** when a new request is sent, abort the previous one (`AbortController`). Responses for outdated prefixes are wasted bandwidth and work.
- **Ignore out-of-order responses:** the response for "fa" can arrive after the response for "fac". The client shows a response only if its `q` matches the current text. Without this, the list flickers back to older suggestions.
- **Cache by prefix:** keep results in memory for the session. Backspacing from "face" to "fac" shows cached results instantly. The browser's HTTP cache does the same across sessions for cacheable responses.
- **Reuse a shorter prefix's results while waiting:** filtering the cached list for "fac" to entries starting with "face" gives an instant, approximate answer for "face". It's only a subset of the true top 10 for "face", so it's replaced when the real response arrives.

```typescript
export function createSuggestClient(fetchFn: typeof fetch, debounceMs = 80) {
  const cache = new Map<string, string[]>();          // prefix -> suggestions, per session
  let timer: ReturnType<typeof setTimeout> | undefined;
  let inflight: AbortController | undefined;
  let current = "";

  return function onInput(text: string, render: (items: string[]) => void): void {
    current = text.trim().toLowerCase();
    if (timer) clearTimeout(timer);
    if (current.length === 0) return render([]);

    const cached = cache.get(current);
    if (cached) return render(cached);                // instant on backspace or repeat
    render(approximateFromShorterPrefix(cache, current)); // filtered subset while we wait

    timer = setTimeout(async () => {
      inflight?.abort();                              // cancel the stale request
      inflight = new AbortController();
      const q = current;
      try {
        const res = await fetchFn(`/v1/suggest?q=${encodeURIComponent(q)}&locale=en-US`, {
          signal: inflight.signal,
        });
        const body = (await res.json()) as { q: string; suggestions: { text: string }[] };
        const items = body.suggestions.map((s) => s.text);
        cache.set(body.q, items);
        if (body.q === current) render(items);        // drop out-of-order responses
      } catch {
        /* aborted or failed: suggestions are optional, the search box still works */
      }
    }, debounceMs);
  };
}
```

### Personalization, lightly (if asked)

Users expect their own recent searches to appear. Keeping this separate preserves cacheability:

- The client keeps the user's recent searches locally (or fetches them once per session from a per-user store) and shows matching ones above the global suggestions.
- The global response stays identical for everyone with the same prefix and locale, so it remains cacheable at the edge.
- Deeper personalization (re-ranking global suggestions by the user's interests) needs per-user features at serve time and makes responses uncacheable. That's a deliberate trade-off to make only with evidence that it helps.

## Evaluation

| Concern | Effect | Mitigation |
|---|---|---|
| Hot short prefixes | A huge share of requests for "a", "s", "th" | Edge and browser caching; full replication spreads them across all servers |
| Bad snapshot (corrupt, empty, offensive entries) | Wrong or harmful suggestions everywhere | Validation before publishing; gradual rollout with automatic rollback; serve-time blocklist for urgent removals |
| Build pipeline fails | Suggestions get stale | Servers keep serving the last good snapshot; alert on snapshot age; trending overlay still adds freshness |
| Server memory during swaps | Two snapshots in memory at once | Size servers for it; memory-map files; roll out a few servers at a time |
| Suggest service down | No suggestions | The search box works without them; the client fails silently |
| Manipulation | Coordinated searches to plant a suggestion | Distinct-user thresholds, spam detection, blocklists, human review for sensitive terms |
| Sudden news event | Daily snapshot lacks the new query | Streaming overlay surfaces it within minutes |

Availability is easy here because the read path has no dependencies beyond memory. The risks are content quality and freshness, not uptime.

## Distinctive Component

**The precomputed top-K trie, built offline and served as an immutable snapshot.** Storing each prefix's answer at its node turns a subtree search into one lookup, so latency no longer depends on how common the prefix is. Building it in batch from filtered, decayed logs keeps the read path lock-free and the content safe. A small streaming overlay adds the freshness that batch alone lacks. Everything else (the CDN, the client tricks, sharding) exists to deliver that lookup within the latency budget.

## With More Time

- **Spelling tolerance:** fuzzy matching within an edit distance of one or two (using a trie walk that allows mismatches, or precomputed misspelling maps from logs where users corrected themselves).
- **Mid-word matching:** suggestions that match any word of the query, not just its start (an inverted index over query words).
- **Context-aware suggestions:** using the previous query in the session.
- **Per-vertical suggestions:** products, places, people, each with its own index, blended.
- **Multi-language input:** transliteration and input-method support.
- **A/B testing** of decay rates, thresholds and K with click-through on suggestions as the metric.

## Trade-offs

- **Top-K stored at each node vs searching the subtree:** turns lookups into constant work at the cost of memory (K entries per node) and a build step.
- **Offline rebuild vs live updates:** keeps serving read-only and lock-free, and lets filtering and smoothing happen. The cost is staleness, covered by the trending overlay.
- **Full replication vs sharding:** replication is simpler and spreads hot prefixes automatically while the index fits in memory. Sharding is needed only past that, and must be by hash or computed ranges, not first letter.
- **Debouncing vs instant requests:** fewer requests and less flicker, at the cost of a delay of up to about 100 ms while typing quickly.
- **Shared, cacheable responses vs personalization:** shared responses can be cached at the edge. Personalization is layered on the client to avoid giving that up.
- **Distinct-user thresholds vs coverage:** thresholds remove personal information and spam, at the cost of hiding rare but legitimate completions.

## Gotchas

- **A database query on every keystroke.** `WHERE query LIKE 'fa%' ORDER BY count DESC LIMIT 10` scans or sorts every row with the prefix, millions for short prefixes, at hundreds of thousands of requests per second. Precompute the top-K per prefix and serve from memory.
- **Updating the trie live on every search.** It puts writes and locks on the hottest read path, can't be filtered, and lets anyone plant suggestions. Rebuild offline from logs, and add a small streaming overlay for trends.
- **Sharding by first letter.** Far more queries and traffic start with "s" than "x", so some shards are overloaded and others idle. Replicate fully if the index fits; otherwise shard by a hash of the prefix or by ranges with boundaries computed from the data.
- **Storing only counts at nodes,** so every lookup searches the subtree.
- **No debounce, cancellation or out-of-order check** on the client.
- **Personalizing the shared response,** making it uncacheable for no measured gain.
- **No validation before publishing a snapshot,** so one bad build reaches every user.

## Interview Questions

**Q (High): Why not run `SELECT ... WHERE query LIKE 'fa%' ORDER BY count DESC LIMIT 10` against a database?**

Answer: Even with an index that supports the prefix match, the database has to find every query starting with "fa" (millions for short prefixes) and sort them by count to get the top 10. That's far too slow for a 10 ms budget at 500,000 requests per second. Popularity also changes, so the counts would need constant updates on the same table. Instead, precompute the top 10 for every prefix offline, store it in an in-memory trie or prefix table, and make each request a single lookup.

The trap: "An index on the query column makes `LIKE 'fa%'` fast, and a cache covers the rest." The index finds millions of rows for a short prefix that still have to be sorted, and the cache misses on the long tail.

**Q (High): How do suggestions get updated as people search?**

Answer: Through a pipeline, not live writes. Searches are logged to Kafka and the data lake. An hourly or daily batch job aggregates counts per locale, applies time decay, filters (minimum searches and distinct users, blocklists, spam detection), builds a new trie with top-K at each node, validates it and publishes an immutable snapshot. Servers load it in the background and swap atomically. For breaking news, a streaming job detects queries surging over the last 15–60 minutes and publishes a small overlay every minute, merged at query time.

The trap: "Increment the count in the trie on every search so suggestions are always fresh." That puts locking on the hot read path, skips filtering, and lets anyone plant a suggestion by searching for it.

**Q (High): How would you shard the trie?**

Answer: First check whether sharding is needed. The radix trie, about 20 GB per locale, fits in memory, so full replicas on every server are simplest, and they spread hot prefixes across the fleet automatically. If it doesn't fit, flatten the trie into a prefix → top-K table and shard by a hash of the prefix, so each lookup is one key on one shard, or shard by prefix ranges whose boundaries are computed from the data and traffic at build time. Hot short prefixes are handled by edge and browser caching, not sharding.

The trap: "26 shards, one per letter." The "s" and "c" shards overload while the "x" shard sits idle.

**Q (High): What do you store at each trie node, and why?**

Answer: The top K completions for that prefix (say 10–20 query IDs, best first), computed at build time bottom-up: a node's list is the best K of its own query and its children's lists. Without it, a lookup has to traverse the entire subtree under the prefix and sort, millions of nodes for "s". With it, a lookup is a walk of at most about 30 steps and one list read, so latency doesn't depend on how common the prefix is. The cost is memory and a build step.

The trap: Storing only counts at terminal nodes, so every lookup searches the subtree.

**Q (High): How do you get suggestions on screen within 100 ms of the request?**

Answer: Make the server negligible and the network short. The server does an in-memory lookup and overlay merge in under 5 ms. Requests go to a nearby edge over an already-open HTTP/2 or HTTP/3 connection, and popular prefixes are served from the edge cache. The client debounces by 50–100 ms while typing, cancels stale requests, ignores out-of-order responses, caches results per prefix and shows a filtered subset from a shorter prefix immediately while waiting.

The trap: Sending a request on every keystroke with no cancellation, so stale responses overwrite newer ones and load triples.

**Q (Medium): Something big happens and millions start searching a new phrase. How fast does it appear, and how?**

Answer: Within minutes, through the streaming layer. A stream job counts queries over sliding 15- and 60-minute windows, compares each with its baseline, and flags those with a sharp rise that also pass distinct-user thresholds and safety filters. Every minute it publishes a small overlay of trending queries expanded to their prefixes. Servers swap it in and merge it with the snapshot's top-K at lookup time. The next batch build includes the query normally.

The trap: Waiting for the daily rebuild, or switching to live trie updates to get freshness.

**Q (Medium): How do you keep offensive or private information out of suggestions?**

Answer: In layers. Minimum thresholds on searches and distinct users remove one-off queries, which is where most personal information appears. Blocklists and classifiers remove offensive, dangerous and defamatory suggestions at build time. Spam detection drops queries from concentrated sources. Snapshots are validated before publishing. A serve-time blocklist allows urgent removals without waiting for a rebuild. Trending candidates go through the same filters.

The trap: Building suggestions from raw counts with no filtering, so anyone can plant a suggestion by searching for it repeatedly.

**Q (Medium): How do you roll out a new snapshot without a latency spike or a bad build reaching everyone?**

Answer: Validate it offline first (size, probe prefixes, blocklist checks against the previous version). Servers download it in the background, load it beside the current one, then swap a pointer atomically and free the old one when in-flight requests finish, which needs memory for two copies. Roll out to a few servers first, watch error and empty-result rates, then the rest, with automatic rollback. Keep the last good snapshot so servers keep serving if the pipeline fails.

The trap: Loading the new snapshot in place while serving, causing pauses or half-built results, or pushing it to every server at once.

**Q (Medium): What can the client cache, and what's the catch with reusing a shorter prefix's results?**

Answer: The client caches responses per prefix for the session, so backspacing and retyping are instant, and the browser HTTP cache keeps cacheable responses across sessions. While waiting for "face", it can show the cached results for "fac" filtered to entries starting with "face". The catch is that this is only a subset: the true top 10 for "face" may include queries that weren't in the top 10 for "fac". So it's a placeholder that the real response replaces.

The trap: Treating the filtered shorter-prefix list as the complete answer.

**Q (Low): How would you include a user's own recent searches?**

Answer: Keep them on the client (or fetch them once per session from a per-user store) and show matching ones above the global suggestions. The global response stays the same for everyone with that prefix and locale, so it remains cacheable at the edge. Personalizing the global ranking on the server makes every response unique and uncacheable, so do it only if experiments show it's worth the cost.

The trap: Personalizing the shared response and losing edge caching for a small gain.

**Q (Low): How would you handle typos, like "facebok"?**

Answer: Options include a fuzzy trie walk that allows one or two edits (bounded, because the search space grows quickly), and precomputed corrections mined from logs where users typed a misspelling and then corrected it. Fuzzy results are ranked below exact-prefix matches. It's an extension; the core design is exact prefix matching.

The trap: Unbounded fuzzy search at request time, which destroys the latency budget.

## Mid vs Senior vs Staff

- **Mid-level:** a trie in memory, top suggestions by count, a cache, and some client debouncing. May search the subtree at query time or update counts live.
- **Senior:** top-K stored at every node with the bottom-up build; an offline pipeline from logs with decay and filtering; immutable snapshots with atomic swaps; replication vs sharding decided from the index size, with hash or computed-range sharding; a full latency budget; debounce, cancellation and out-of-order handling on the client.
- **Staff:** treats suggestion quality and safety as product risks with layered defenses; adds the streaming overlay for freshness without compromising the read path; designs validation and gradual rollout of snapshots; quantifies how client behavior and edge caching cut server load; decides deliberately where personalization goes so cacheability isn't lost.

## Self-Assessment

- [ ] Explain why storing top-K at each trie node makes lookups independent of prefix popularity, and build it bottom-up.
- [ ] Describe the offline pipeline from query logs to a deployed snapshot, including decay and filtering.
- [ ] Explain why live updates are the wrong way to get freshness and design the trending overlay instead.
- [ ] Decide between full replication and sharding from the index size, and explain why first-letter sharding fails.
- [ ] Break down the 100 ms latency budget and say what the client contributes.
- [ ] Write client code that debounces, cancels and ignores out-of-order responses.

## Links

- **Reuses:** [5.10 Distributed cache](../phase-05-building-blocks/10-distributed-cache.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md), [8.10 Batch and stream processing](../phase-08-apis-and-architecture/10-batch-and-stream-processing.md)
- **Next:** [11.8 Web crawler](08-web-crawler.md)
