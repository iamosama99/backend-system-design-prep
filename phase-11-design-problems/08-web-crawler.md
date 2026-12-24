# 11.8 Web Crawler

## Quick Reference

| | |
|---|---|
| Core problem | Download billions of pages and keep them fresh, without overloading any website, wasting effort on duplicates, or getting lost in infinite link spaces |
| URL frontier | Two stages: priority queues decide *what* to crawl next; per-host queues and a min-heap of "next allowed time" decide *when*, so each host gets at most one connection and a delay between fetches |
| Distribution | Partition by host (registered domain) with consistent hashing: each crawler node owns its hosts' queues, politeness timers, robots.txt and DNS cache. Discovered links for other hosts are forwarded in batches |
| Dedup | URLs: normalize, then check a Bloom filter backed by a URL store. Content: an exact hash for identical pages, SimHash for near-duplicates |
| Safety | robots.txt cached per host; crawl-delay and backoff on 429/503; traps limited by URL length, path depth, repeated segments and per-host budgets that shrink when new pages stop yielding new content |
| Biggest traps | Hammering one host; crawling the same content under different URLs; no protection against infinite URL spaces such as calendars |

## What's Being Tested

A web crawler looks simple: fetch a page, extract its links, add them to a queue, repeat. It's a good interview problem because that loop, run at billions of pages, breaks in instructive ways:

- **Politeness is a hard constraint, not an optimization.** A naive distributed crawler sends hundreds of concurrent requests to whatever site has the most links, which is a denial-of-service attack. The interviewer wants a frontier design that enforces per-host limits structurally, and a distribution scheme that keeps all of a host's work on one node.
- **The web is adversarial and messy.** Duplicate content under endless URL variants, calendars that link to next month forever, session IDs in URLs, servers that return 200 for missing pages. A crawler that trusts what it's given wastes most of its capacity.
- **Scale arithmetic.** Seen-URL sets in the tens of billions, frontiers that don't fit in memory, DNS lookups as a hidden bottleneck. The design has to use probabilistic structures (7.8) and disk-backed queues deliberately.

It's also a "pipeline" problem: fetch, parse, deduplicate, store, schedule. A clear diagram of stages with queues between them goes a long way.

## Try It First

Attempt this in 45 minutes before reading on: design a crawler that downloads about 5 billion web pages a month for a search engine, starting from a list of seed URLs, and re-crawls pages to keep them fresh. It must respect robots.txt and never overload a website.

## Requirements

### Functional

- Start from seed URLs, fetch pages, extract links and crawl newly discovered URLs.
- Store fetched content (HTML) and metadata for downstream indexing.
- Re-crawl pages on a schedule that reflects how often they change and how important they are.
- Obey robots.txt (disallow rules and crawl-delay) and identify the crawler with a clear user agent.

### Non-functional

- Throughput: 5 billion pages a month.
- Politeness: at most one concurrent connection per host, with a delay between requests; back off when a site signals overload.
- Robustness: survive malformed HTML, slow and hostile servers, crawler traps and node failures without losing the frontier.
- Efficiency: don't fetch the same URL twice in a crawl cycle; don't store duplicate content.
- Extensibility: new content types (PDFs, images) and processing steps can be added later.

### Out of scope

- Indexing and ranking (the crawler feeds them).
- Rendering JavaScript for every page (discussed under With More Time).
- Crawling content behind logins.

## Estimation

**Fetch rate.** 5B pages/month ÷ (30 × 86,400 s) ≈ 1,930 pages/s on average. Plan for about 3,000/s to allow catch-up after failures.

**Concurrency.** A fetch (DNS, TCP and TLS handshakes, download) takes about 1 second on average, often longer. To sustain 3,000 pages/s needs about 3,000 fetches in flight. Fetching is I/O-bound, so one machine with asynchronous I/O can hold thousands of open connections. The real limit is politeness: if each host may be fetched at most once every few seconds, at least 3,000 × (seconds between fetches per host) distinct hosts must be in rotation at all times, typically tens of thousands.

**Storage.**

| What | Size | Per month |
|---|---|---|
| Raw HTML | ≈100 KB average | 5B × 100 KB = 500 TB; ≈125 TB compressed |
| Metadata per URL (status, hashes, timestamps, next crawl) | ≈200 bytes | ≈1 TB for 5B URLs; more for all known URLs |
| Known URLs (seen, not necessarily crawled) | ≈30 billion | |
| Bloom filter for seen URLs at 1% false positives | ≈10 bits per URL | 30B × 10 bits ≈ 37.5 GB, split across nodes |

Raw content goes to a blob store as large compressed archive files (WARC-style), not one object per page: billions of tiny objects are expensive to store and list.

**Bandwidth.** 1,930 pages/s × 100 KB ≈ 193 MB/s ≈ 1.5 Gbps of downloads on average. Comfortable for a data center, but worth noting with compression (`Accept-Encoding: gzip, br`) and conditional requests on re-crawls, which return 304 Not Modified with no body.

**DNS.** First lookups are few: 50 million distinct hosts a month ÷ 2.6 million seconds ≈ 20 per second. Re-resolution is the bigger share. With about 30,000 hosts in rotation (the politeness math above) and cache entries expiring every few minutes, that's on the order of 100 lookups per second. Volume isn't the danger; latency is. A lookup through a public recursive resolver takes tens to hundreds of milliseconds, and a standard *blocking* resolver ties up a fetcher for each one. A crawler that resolves synchronously on the fetch path loses a large share of its fetchers to DNS waits. Hence a local caching resolver with an asynchronous client, and prefetching.

**The frontier** holds billions of pending URLs: far more than memory, so it must be disk-backed with in-memory buffers at each queue's head and tail.

## Storage Schema

**URL store** (key-value, sharded by host so it lives with the crawler node that owns the host), keyed by a 64-bit hash of the normalized URL:

| Field | Notes |
|---|---|
| `url_hash` | key |
| `url` | normalized URL |
| `host` | for partitioning and per-host stats |
| `status` | discovered, queued, fetched, error, disallowed, trap-suspect |
| `last_fetched_at`, `http_status`, `etag`, `last_modified` | for conditional re-crawls |
| `content_hash`, `simhash` | dedup |
| `change_rate` | estimated from observed changes, for scheduling |
| `next_crawl_at`, `priority` | |
| `depth`, `discovered_from` | for trap detection and debugging |

**Host store** (per host, on the owning node):

| Field | Notes |
|---|---|
| `host` | key |
| `robots_txt`, `robots_fetched_at` | parsed rules, refreshed about daily |
| `crawl_delay_ms`, `last_fetch_at`, `backoff_until` | politeness state |
| `ip_addresses`, `dns_expires_at` | DNS cache |
| `pages_crawled`, `budget`, `novelty_rate` | trap and budget control |

**Content store** (blob store): compressed archive files of about 1 GB, each holding many fetched pages with their HTTP headers, plus an index from `url_hash` to (file, offset).

**Content fingerprint index** (key-value): `content_hash → canonical url_hash`, and a SimHash index for near-duplicate lookups.

**Frontier** (front priority queues and back per-host queues, described below): served from disk-backed queues on each crawler node, for example in RocksDB. For durability, every change (new URLs, fetch results, host politeness state) is also appended to a **replicated log partitioned by host group** (5.11). That log is the source of truth: when a node dies, the new owner of a host group rebuilds its local queues from the log. The same log carries URLs forwarded from other nodes, so a forwarded batch isn't lost if the receiver is down.

## High-Level Design

```mermaid
graph LR
  SEED[Seed URLs] --> FR
  subgraph NODE["Crawler node, owns a set of hosts"]
    FR[URL frontier<br/>priority + per-host queues] --> FE[Fetchers<br/>async HTTP]
    DNS[Caching async<br/>DNS resolver] --> FE
    RB[robots.txt cache] --> FR
    FE --> PA[Parser<br/>links, text, metadata]
    PA --> CD{Content seen?<br/>hash + SimHash}
    CD -->|new| ST[(Content store<br/>blob archives)]
    PA --> UF[URL filter<br/>normalize, robots,<br/>trap rules]
    UF --> UD{URL seen?<br/>Bloom + URL store}
    UD -->|new, my host| FR
  end
  UD -->|new, other host| RT[Router<br/>consistent hash of host]
  RT --> OTHER[Owning crawler node]
  ST --> IDX[Indexing pipeline]
```

The loop on each crawler node:

1. The **frontier** hands a fetcher the next URL whose host is allowed to be fetched now.
2. The **fetcher** resolves DNS (from a local cache), checks robots.txt (from a local cache), fetches the page with a timeout and size limit, and records the result.
3. The **parser** extracts links, text and metadata (canonical link, `noindex`/`nofollow`, language).
4. **Content dedup** checks the exact hash and SimHash. Duplicates are recorded as pointing to a canonical page and not stored again.
5. **URL processing**: each extracted link is normalized, filtered (scheme, file type, trap rules, robots disallow), and checked against the seen set. New URLs for hosts this node owns go into its frontier; URLs for other hosts are batched and forwarded to their owners.
6. The **scheduler** sets each fetched URL's next crawl time.

## API Design

The crawler is an internal system; its interfaces are for operators and downstream consumers:

```
POST /v1/seeds                 { "urls": [...], "priority": "high" }       add seeds
POST /v1/hosts/{host}/policy   { "max_rps": 0.5, "budget": 100000, "paused": false }
GET  /v1/hosts/{host}          politeness state, budget, error rates, trap flags
GET  /v1/urls/{url_hash}       last fetch result, next crawl time
GET  /v1/stats                 fetch rate, frontier size, errors by type, dedup rates

// Output to the indexing pipeline (Kafka topic "crawled-pages"):
{ "url": "...", "url_hash": "...", "fetched_at": "...", "http_status": 200,
  "content_ref": { "archive": "crawl-2026-12/part-08817.warc.gz", "offset": 18273645 },
  "content_hash": "...", "simhash": "0x9f3a...", "canonical_of": null,
  "outlinks": 143, "language": "en" }
```

The policy endpoint matters operationally: when a site owner complains, the fix is to lower that host's rate or pause it immediately, without a deploy.

## Detailed Design

### The URL frontier: priority and politeness

The frontier decides two different things, and the classic design (from the Mercator crawler) splits it into two stages accordingly:

- **Front queues: what to crawl next.** URLs are placed into one of F queues by priority (for example, 10 levels, from "important and likely changed" to "obscure and stable"). A selector pulls from them with a bias toward higher priorities, without starving lower ones.
- **Back queues: when each host may be fetched.** There are B back queues, and each holds URLs for exactly one host at a time. A min-heap holds one entry per back queue: the earliest time that queue's host may be fetched again.

```mermaid
graph TB
  IN[New URLs with priority] --> P{Prioritizer}
  P --> F1[Front queue: priority 1]
  P --> F2[Front queue: priority 2]
  P --> FN[Front queue: priority F]
  F1 --> SEL[Biased selector]
  F2 --> SEL
  FN --> SEL
  SEL --> ROUTE{Host already has<br/>a back queue?}
  ROUTE -->|yes| BQ1[Back queue: example.com]
  ROUTE -->|no, take an empty one| BQ2[Back queue: news.site]
  BQ1 --> H[(Min-heap:<br/>next allowed time per back queue)]
  BQ2 --> H
  H --> FT[Fetcher takes the queue<br/>whose time has come]
```

A fetcher:

1. Pops the heap's minimum: the back queue whose host may be fetched soonest. If that time is in the future, it waits.
2. Takes the URL at the head of that queue and fetches it. While this fetch is in progress, the host is not in the heap, so no other fetcher can touch it: **at most one connection per host**, by construction.
3. Reinserts the queue into the heap with `next allowed time = now + delay`, where the delay is the larger of the host's robots.txt crawl-delay, a minimum (say 1–2 seconds), and a multiple of how long the last fetch took (a slow server is a busy server; waiting, say, 10× the fetch time adapts automatically).
4. When a back queue empties, it's refilled from the front queues: the selector pulls URLs, sends any for hosts that already have a back queue to that queue, and assigns the queue to the first URL for a new host.

The number of back queues should be a few times the number of fetchers, so there's always a host ready while others wait out their delays.

```typescript
interface BackQueue { host: string; urls: DiskQueue<UrlEntry>; nextAllowedAt: number }

export class Frontier {
  private heap = new MinHeap<BackQueue>((q) => q.nextAllowedAt);
  private byHost = new Map<string, BackQueue>();

  constructor(private front: PriorityFrontQueues, private hosts: HostStore, private backQueueCount: number) {}

  // Invariant: a back queue is in the heap only while no fetcher holds it, and each host has at
  // most one back queue. That is what makes "one connection per host" true by construction.
  async next(): Promise<{ url: UrlEntry; queue: BackQueue }> {
    for (;;) {
      await this.fillBackQueues();                     // give free slots to new hosts
      const q = await this.heap.popOrWait();           // removed from the heap: now held by this fetcher
      const wait = q.nextAllowedAt - Date.now();
      if (wait > 0) await sleep(wait);                 // politeness: never early
      const url = await q.urls.shift();
      if (url) return { url, queue: q };               // stays out of the heap until done()
      this.byHost.delete(q.host);                      // empty: free the slot for another host
    }
  }

  async done(queue: BackQueue, fetchMs: number, status: number, retryAfterMs?: number): Promise<void> {
    const host = await this.hosts.get(queue.host);
    let delay = Math.max(host.crawlDelayMs ?? 0, 1_000, 10 * fetchMs);
    if (status === 429 || status === 503) {
      host.backoffMs = Math.min((host.backoffMs || 30_000) * 2, 6 * 3_600_000); // exponential, capped
      delay = Math.max(delay, retryAfterMs ?? 0, host.backoffMs);
    } else if (status < 500) {
      host.backoffMs = 0;
    }
    await this.hosts.save(host);
    queue.nextAllowedAt = Date.now() + delay;
    this.heap.push(queue);                             // back in rotation only after the delay
  }

  private async fillBackQueues(): Promise<void> {
    while (this.byHost.size < this.backQueueCount) {
      const url = await this.front.takeBiased();       // favors high priority, never starves low
      if (!url) return;                                // front queues empty for now
      const existing = this.byHost.get(url.host);
      if (existing) { await existing.urls.push(url); continue; } // the host keeps its one queue
      const q: BackQueue = { host: url.host, urls: DiskQueue.for(url.host), nextAllowedAt: Date.now() };
      this.byHost.set(url.host, q);                    // claim the host before any await
      await q.urls.push(url);
      this.heap.push(q);                               // schedulable only once it has a URL
    }
  }
}
```

**Politeness beyond one host.** Several hosts can share one server (shared hosting: thousands of small sites on one IP). Per-host limits alone could still overload that IP, so the frontier also keeps a per-IP limiter, and partitioning by registered domain (`example.co.uk`, not `blog.example.co.uk`) keeps a site's subdomains on one node.

**Prioritization** inputs: link-based importance (a PageRank-like score from the link graph), the host's overall quality, the URL's depth from the host's home page, whether it's in a sitemap, and for re-crawls, how likely it is to have changed. High-priority URLs (news home pages) are re-crawled every few minutes; obscure, stable pages every few months.

**Persistence.** The frontier is billions of URLs. Each queue is a disk-backed FIFO with an in-memory buffer at its head (for fetchers) and tail (for new URLs). Changes are appended to the replicated log described under the schema, and the heap and host state are checkpointed to it regularly. A restarted node, or a node taking over a dead node's hosts, replays from the last checkpoint.

### Distributing work by host

With 3,000 fetches per second and billions of URLs, the crawl runs across many nodes. How work is split determines whether politeness is even possible:

- **Random or round-robin distribution of URLs** spreads one host's URLs over every node. Each node is polite on its own, and together they hit the host with as many concurrent connections as there are nodes. Coordinating per-host timers across nodes would need a shared, strongly consistent rate limiter on every fetch.
- **Partitioning by host** puts every URL of a host on exactly one node. That node's frontier enforces politeness locally, with no coordination. It also keeps robots.txt, DNS results, connection reuse (keep-alive to the same host) and per-host trap statistics on one node.

Assign hosts to nodes with **consistent hashing** on the registered domain (7.1), so adding or removing a node moves only a small fraction of hosts. When a parser on node A finds a link to a host owned by node B, it doesn't fetch it. It batches such URLs and forwards them to B every few seconds, and B deduplicates and enqueues them.

Two refinements:

- **Very large hosts** (a huge site with billions of pages) could overload one node's share. They get their own node or a dedicated allowance, still with a single politeness controller.
- **Rebalancing on failure:** when a node dies, its hosts move to their next owners on the ring, which load the hosts' frontier queues from replicated storage. A short pause in crawling those hosts is acceptable.

### Deduplicating URLs

Many different strings refer to the same page. Before checking whether a URL was seen, normalize it:

```typescript
const TRACKING = /^(utm_\w+|fbclid|gclid|mc_cid|mc_eid|ref|sessionid|phpsessid|sid|jsessionid)$/i;

export function normalizeUrl(raw: string, base: string): string | null {
  let u: URL;
  try { u = new URL(raw, base); } catch { return null; }          // resolve relative links
  if (u.protocol !== "http:" && u.protocol !== "https:") return null;
  u.hostname = u.hostname.toLowerCase().replace(/\.$/, "");
  if ((u.protocol === "http:" && u.port === "80") || (u.protocol === "https:" && u.port === "443")) u.port = "";
  u.hash = "";                                                      // fragments never reach the server
  u.pathname = u.pathname.replace(/\/{2,}/g, "/") || "/";           // URL already resolves . and ..
  const params = [...u.searchParams.entries()]
    .filter(([k]) => !TRACKING.test(k))
    .sort(([a], [b]) => a.localeCompare(b));                        // order-independent
  u.search = params.length ? new URLSearchParams(params).toString() : "";
  return u.toString();
}
```

Then check the **seen set**. With tens of billions of URLs, an exact set of URL hashes is hundreds of gigabytes; a **Bloom filter** (7.8) per node, for that node's hosts, answers "definitely new" or "probably seen" in about 10 bits per URL:

- "Definitely new" → add to the URL store and the frontier.
- "Probably seen" → skip it. At a 1% false-positive rate, about 1 in 100 genuinely new URLs is wrongly skipped. For a crawler that's an acceptable loss (important pages are linked from many places and will be rediscovered), and it's why a Bloom filter fits here. Where a miss matters, the URL store can be checked to confirm.

The Bloom filter can't delete entries, so it's rebuilt each crawl cycle from the URL store. Re-crawls don't go through the seen check at all: they're scheduled from the URL store by `next_crawl_at`.

Pages also declare their own canonical URL (`<link rel="canonical">`). The parser records it, and the crawler prefers the canonical form for scheduling.

### Deduplicating content

Normalization can't catch everything: the same article appears at `/article/123`, `/article/123/print`, `/2026/12/22/headline` and on a mirror site. Studies of the web have consistently found a large share of pages, often quoted around a quarter to a third, to be exact or near duplicates.

- **Exact duplicates:** hash the page body after removing obvious noise (whitespace normalization). If the hash is already in the fingerprint index, record the URL as a duplicate of the canonical one, don't store the content again, and lower the priority of re-crawling it.
- **Near duplicates:** pages identical except for a timestamp, ad block or session token hash differently. **SimHash** builds a 64-bit fingerprint where similar documents get fingerprints differing in only a few bits: hash each feature (shingles of words) and, for each bit position, add the feature's weight if the bit is 1 or subtract it if 0; the sign of each total gives the fingerprint bit. Two pages with fingerprints within a Hamming distance of about 3 are near-duplicates. Finding near matches among billions of fingerprints uses several tables, each keyed by a different block of the fingerprint bits, so any fingerprint within the distance must match exactly in at least one block.

Content dedup also feeds trap detection: if a host keeps producing new URLs whose content is near-duplicate, those URLs are probably a trap.

### DNS caching

DNS is the bottleneck people forget. Every new host needs a lookup, standard resolver libraries are often synchronous, and a public recursive resolver can take tens to hundreds of milliseconds per query.

- Each crawler node runs a **local caching resolver** and uses an **asynchronous DNS client**, so thousands of lookups can be in flight without blocking fetchers.
- **Cache results with the record's TTL**, but with a floor (say, a few minutes), because hosts with very short TTLs would otherwise be looked up on every fetch. Host partitioning makes the cache effective: all of a host's fetches happen on one node.
- **Prefetch:** when a host is assigned a back queue, resolve it ahead of its first fetch.
- **Negative caching:** cache failures (NXDOMAIN) for a while, so dead hosts don't cost a lookup per discovered link.

### robots.txt

Before fetching anything from a host, fetch `https://host/robots.txt`:

- **Parse and cache** it in the host store for about a day. Apply `Disallow` and `Allow` rules for the crawler's user agent (falling back to `*`), and honor `Crawl-delay` in the politeness delay. Read `Sitemap` lines as extra URL sources.
- **Errors:** a 404 means no restrictions. A 5xx or timeout means the site may be in trouble: treat it as "disallow everything" for now and retry later, rather than crawling a site you can't read rules for.
- **Check URLs at enqueue time and again at fetch time**, since robots.txt may change in between.
- **Identify the crawler** in the user agent with a URL explaining it and a contact, and provide the per-host policy endpoint so complaints can be handled immediately.
- **Respect `noindex` and `nofollow`** in page meta tags and headers downstream.

### Crawler traps and infinite URL spaces

Some sites generate an unlimited number of URLs, deliberately or not:

- **Calendars:** `/calendar?month=2026-12` links to `?month=2027-01`, which links to the next month, forever.
- **Session IDs and tokens in URLs:** every visit generates a new URL for the same page.
- **Relative-link loops:** a misconfigured link resolves to `/a/b/a/b/a/b/...`.
- **Faceted navigation:** filters combine into millions of URLs (`?color=red&size=m&sort=price&page=37`).
- **Soft 404s:** a server that returns 200 with "page not found" for every path, so every invented link "works".
- **Deliberate traps:** pages that generate random links to catch scrapers.

No single rule catches all of them, so the defenses are layered:

| Defense | Catches |
|---|---|
| Maximum URL length (say 2,000 characters) and path depth (say 15 segments) | Relative-link loops, ever-deeper paths |
| Repeated path segments (`/a/b/a/b`) | Loops |
| Stripping known session and tracking parameters | Session IDs |
| Per-host page budget, set from the host's importance | Any unbounded space on a low-value site |
| **Novelty rate**: the share of recent fetches from a host (or URL pattern) that produced new content | Calendars, facets and soft 404s: new URLs, no new content |
| Content near-duplicate rate per URL pattern | Soft 404s, parameter variations |
| Detecting soft 404s by fetching a random nonsense path on the host | Hosts that answer 200 to everything |

The novelty rate is the most general: for each host and URL pattern (the URL with numbers and IDs replaced by placeholders, like `/calendar?month=*`), track how often recent fetches yielded content not seen before. When it falls below a threshold, cut that pattern's priority and budget sharply. A calendar's later months are near-identical empty pages, so the pattern shuts itself off after a few dozen fetches rather than millions.

### Re-crawling and freshness (if asked)

A one-time crawl is easy; keeping billions of pages fresh is the ongoing job:

- Each URL has a `next_crawl_at`, computed from its importance and estimated change rate. If the last few fetches showed changes, shorten the interval; if not, lengthen it (with bounds).
- Re-crawls use **conditional requests** (`If-None-Match` with the stored ETag, `If-Modified-Since`). A 304 Not Modified costs almost no bandwidth and confirms freshness.
- **Sitemaps** with `lastmod` dates and feeds (RSS) give cheap change signals for sites that provide them.
- A scheduler scans the URL store by `next_crawl_at` (an index or time-bucketed queues) and enqueues due URLs into the front queues at their priority.

## Evaluation

| Concern | Effect | Mitigation |
|---|---|---|
| A crawler node dies | Its hosts stop being crawled | Consistent hashing moves its hosts to other nodes, which load the hosts' frontier queues from replicated storage |
| Frontier grows faster than it drains | Disk fills; low-priority URLs never get crawled | Per-host budgets, dropping lowest-priority URLs past a cap, trap detection |
| Slow or hostile servers | Fetchers tied up | Timeouts on connect and read, maximum page size (say 10 MB), async I/O so one slow host costs one connection |
| A site complains | Reputational and legal risk | Per-host policy override applied immediately; conservative default delays |
| DNS resolver overloaded | Fetch rate collapses | Local caching async resolvers, prefetching, TTL floors, negative caching |
| Malformed HTML | Parser crashes | Tolerant parsers, isolated per page, with failures logged and skipped |
| Link forwarding between nodes | Cross-node traffic | Batched, compressed, deduplicated locally before sending |
| Hot host with billions of URLs | One node overloaded | Dedicated capacity for giant hosts, still with one politeness controller |

The throughput bottleneck is usually not CPU or bandwidth but **the number of distinct hosts ready to be fetched** at any moment, since each host is rate-limited. Wide host diversity in the frontier keeps fetchers busy.

## Distinctive Component

**The politeness-aware URL frontier, partitioned by host.** Front queues encode priority; per-host back queues and a min-heap of next-allowed times encode politeness, so no host ever gets more than one connection or less than its delay, without any locks or global coordination. Consistent hashing by registered domain keeps all of a host's state on one node. Dedup and trap detection protect the frontier from filling with useless URLs; the frontier itself protects the web from the crawler.

## With More Time

- **JavaScript rendering:** a separate, much more expensive pool of headless browsers for pages whose content needs scripts, chosen by detecting near-empty HTML shells. Rendered pages cost 10–100× more than plain fetches, so the pool is small and prioritized.
- **Other content types:** PDFs, images and video metadata, each with its own parser.
- **Geographically distributed fetchers** closer to the hosts they crawl, to cut latency.
- **Link graph output** for computing importance scores, fed back into prioritization.
- **Spam and low-quality detection** to deprioritize link farms.
- **Freshness modelling** that predicts change probability per URL from history.

## Trade-offs

- **Partition by host vs by URL:** host partitioning makes politeness local and keeps robots.txt and DNS caches effective. The cost is uneven load from giant hosts and link forwarding between nodes.
- **Bloom filter vs an exact seen set:** a Bloom filter is about six times smaller than a set of 64-bit hashes (37.5 GB versus about 240 GB). The cost is skipping about 1% of new URLs, acceptable for a crawler because important pages are rediscovered via other links.
- **Adaptive delays vs fixed rate per host:** waiting a multiple of the last fetch time backs off automatically from struggling servers. The cost is slower crawling of slow sites.
- **SimHash near-dup detection vs exact hashes only:** catches pages that differ only in boilerplate, at the cost of extra indexes and occasional false matches.
- **Disk-backed frontier vs in-memory:** needed at billions of URLs. The cost is I/O, hidden by buffering each queue's head and tail in memory.
- **Treating robots.txt errors as disallow:** conservative and polite. The cost is temporarily missing sites with flaky servers.

## Gotchas

- **Hammering one host.** Distributing URLs across fetchers or nodes without per-host control sends many concurrent requests to one site. Give each host one back queue on one node, one connection at a time, and a delay that respects crawl-delay and grows with response time and 429s.
- **Crawling the same content under different URLs.** Tracking parameters, session IDs, parameter order and print views multiply URLs for one page. Normalize URLs before the seen check, honor canonical links, and dedup content by exact hash and SimHash.
- **No protection against infinite URL spaces such as calendars.** A "next month" link never ends. Limit URL length and depth, detect repeated segments, give each host a budget, and cut patterns whose new URLs stop producing new content.
- **Ignoring DNS,** with blocking lookups throttling the whole crawler.
- **Fetching robots.txt once and never again,** or ignoring it on errors.
- **Storing billions of pages as individual small objects** rather than archive files.
- **An in-memory frontier with no persistence,** losing the crawl state on restart.

## Interview Questions

**Q (High): How do you make sure the crawler never overloads a website?**

Answer: Make it structural. All URLs of a host live on one crawler node, chosen by consistent hashing of the registered domain. In that node's frontier, each host has one back queue at a time, and a min-heap holds each queue's next allowed fetch time. A fetcher takes a host out of the heap while fetching, so there's at most one connection per host, and puts it back with a delay: at least the robots.txt crawl-delay, at least a minimum like a second, and about ten times the last fetch duration. On 429 or 503 it backs off exponentially and honors Retry-After. A per-IP limiter covers shared hosting, and operators can lower any host's rate instantly.

The trap: "Each worker waits a second between requests to the same site." With 50 workers sharing the site's URLs, the site still gets 50 concurrent connections.

**Q (High): The same article is reachable through dozens of URLs. How do you avoid crawling and storing it dozens of times?**

Answer: Two layers. Before enqueueing, normalize URLs: lowercase the host, drop default ports and fragments, resolve relative paths, sort query parameters and strip tracking and session parameters, then check the seen set. Use `rel=canonical` when pages declare it. After fetching, dedup content: an exact hash of the normalized body catches identical pages, and SimHash fingerprints within a small Hamming distance catch near-duplicates that differ only in ads or timestamps. Duplicates are recorded as pointing to the canonical page, not stored, and re-crawled less often.

The trap: "Keep a set of URLs already crawled." Exact strings miss tracking parameters, reordered queries and print views, so the same article is fetched and stored dozens of times.

**Q (High): A site has a calendar with a "next month" link on every page. What stops the crawler?**

Answer: Layered trap defenses. Basic limits on URL length, path depth and repeated segments catch some traps. Every host has a page budget proportional to its importance. Most important is a novelty rate per host and URL pattern (the URL with numbers replaced by placeholders): track how many recent fetches produced new content. Calendar pages beyond the real events are near-duplicates, so the pattern's novelty drops toward zero within a few dozen fetches, and its priority and budget are cut. A random-path probe detects hosts that return 200 for anything.

The trap: "The seen-URL set stops loops." Every calendar month is a new URL, so the seen set never fires and one site uses up millions of fetches.

**Q (High): How do you split the crawl across 50 machines?**

Answer: By host, not by URL. Consistent hashing on the registered domain assigns each host to one node, which owns its frontier queues, politeness timers, robots.txt, DNS cache and trap statistics, so politeness needs no coordination. When a node parses a link to a host it doesn't own, it batches the URL and forwards it to the owner, which dedups and enqueues it. Adding or removing a node moves only a small share of hosts, and their queues are reloaded from replicated storage. Giant hosts get dedicated capacity but still one politeness controller.

The trap: Distributing URLs randomly or round-robin, which breaks per-host politeness and scatters each host's caches.

**Q (High): Design the URL frontier.**

Answer: Two stages. Front queues by priority (importance, depth, change likelihood) decide what's next, with a biased selector that favors high priority without starving low. Back queues decide when: each holds URLs for exactly one host, and a min-heap orders them by next allowed fetch time. Fetchers pop the heap, wait if necessary, fetch one URL and push the queue back with its new time. Empty back queues are refilled from the front queues and assigned to new hosts. There are a few times more back queues than fetchers, so a host is always ready. Queues are disk-backed with in-memory buffers, and state is checkpointed.

The trap: One big FIFO or priority queue, which has no notion of hosts and either hammers sites or idles fetchers while it waits.

**Q (Medium): Why does DNS matter, and how do you handle it?**

Answer: Every new host needs a lookup. Synchronous resolver libraries block a thread per lookup, and public resolvers take tens to hundreds of milliseconds, so at hundreds of new hosts per second, DNS can cap the crawler's throughput. Each node runs a local caching resolver with an async client, caches results with the record TTL plus a floor, caches failures, and resolves hosts ahead of their first fetch. Host partitioning makes the cache effective because a host's fetches all happen on one node.

The trap: Ignoring DNS entirely, or using the OS's blocking resolver per fetch.

**Q (Medium): How do you handle robots.txt, including when fetching it fails?**

Answer: Fetch it before the first page of a host and cache the parsed rules for about a day. Apply Disallow and Allow for the crawler's user agent, add crawl-delay to the politeness delay, and use listed sitemaps as URL sources. Check rules when URLs are enqueued and again at fetch time. A 404 means no restrictions; a 5xx or timeout means treat the site as fully disallowed for now and retry later, because the server may be struggling. Identify the crawler in the user agent with a contact URL.

The trap: Treating a failed robots.txt fetch as permission to crawl everything.

**Q (Medium): How do you keep pages fresh without re-downloading everything?**

Answer: Schedule each URL individually: `next_crawl_at` comes from importance and an estimated change rate, shortened when recent fetches found changes and lengthened when they didn't. Re-crawls send conditional requests with the stored ETag or Last-Modified, so unchanged pages return 304 with no body. Sitemaps and feeds give cheap change signals. A scheduler enqueues due URLs by time, so news home pages are re-crawled every few minutes and stable pages every few months.

The trap: Re-crawling everything on a fixed cycle, wasting most bandwidth on pages that never change.

**Q (Medium): You use a Bloom filter for seen URLs. What happens on a false positive, and is that OK?**

Answer: A false positive says a URL was seen when it wasn't, so that new URL is skipped. At 1% false positives, about one in a hundred new URLs is missed this crawl. That's acceptable because important pages are linked from many places and are likely rediscovered through another link or the next cycle, and the filter is about six times smaller than an exact set of 64-bit URL hashes. A Bloom filter never gives a false negative, so it never causes a URL to be crawled twice. Where a miss is costly (seeds, sitemap URLs), check the URL store instead.

The trap: Not knowing which direction the error goes, or using a Bloom filter where a skipped item is unacceptable.

**Q (Low): Many modern pages render their content with JavaScript. What do you do?**

Answer: Fetch HTML as usual, and detect pages whose HTML is mostly an empty shell with script bundles. Send those to a separate, smaller pool of headless browsers that render the page and return the DOM and links. Rendering costs 10–100× more than a plain fetch, so the pool is prioritized (important sites first), caches shared scripts, and the same politeness rules apply to every request the browser makes.

The trap: Rendering every page in a headless browser, which multiplies cost, or ignoring JavaScript and missing a large share of content.

**Q (Low): A crawler node crashes. What's lost?**

Answer: Very little if the frontier is persistent. Its hosts move to other nodes via consistent hashing. The new owners load the hosts' queues, politeness state and URL records from replicated storage and resume from the last checkpoint. URLs fetched after the checkpoint may be fetched again, which is harmless because fetches are idempotent and content dedup catches repeats. Forwarded URLs in flight are retried by the senders.

The trap: Keeping the frontier only in memory, so a crash loses the crawl state, or reassigning hosts without their politeness state, so the new owner immediately hammers them.

## Mid vs Senior vs Staff

- **Mid-level:** the fetch-parse-enqueue loop with a queue, a seen-URL set, robots.txt and a delay per host. Workers distributed over machines.
- **Senior:** the two-stage frontier with per-host back queues and a heap; partitioning by host with consistent hashing; URL normalization and a Bloom filter, with the false-positive trade-off explained; exact and near-duplicate content detection; DNS caching; layered trap defenses; conditional re-crawls.
- **Staff:** reasons about the crawler as a good citizen and a resource allocator: crawl budgets by host importance, novelty-driven trap detection, adaptive politeness, operational controls for complaints, and where throughput really comes from (host diversity in the frontier). Plans for JavaScript rendering costs, freshness modelling and the link graph feeding back into priorities.

## Self-Assessment

- [ ] Draw the two-stage frontier and explain how it guarantees one connection per host.
- [ ] Explain why partitioning by host makes politeness possible without coordination.
- [ ] Normalize a messy URL and explain each step.
- [ ] Explain exact and near-duplicate detection, including how SimHash works at a high level.
- [ ] List five kinds of crawler trap and the defense that catches each.
- [ ] Estimate fetch concurrency, storage and Bloom filter size from the crawl rate.

## Links

- **Reuses:** [5.2 DNS](../phase-05-building-blocks/02-dns.md), [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md), [5.14 Blob store](../phase-05-building-blocks/14-blob-store.md), [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md), [7.8 Probabilistic data structures](../phase-07-distributed-systems/08-probabilistic-data-structures.md)
- **Next:** [11.9 YouTube](09-youtube.md)
