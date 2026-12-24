# 5.7 CDN

## Quick Reference

| | |
|---|---|
| What it is | Caching servers (edges) close to users that serve content for your origin; usually pull (the edge fetches from the origin on a miss), sometimes push (you upload content ahead of time) |
| What decides caching | The cache key (URL plus chosen headers, cookies, query parameters) and the origin's `Cache-Control` headers |
| Updating content | Versioned (fingerprinted) URLs for static assets; purges only for content whose URL can't change |
| Protecting the origin | Origin shield (a mid-tier cache), request collapsing, serving stale content while revalidating |
| Biggest traps | Caching personalized responses (one user sees another's data); purging everything on each deploy |

## What Is This?

A content delivery network (CDN) is a large set of servers spread across many locations worldwide (points of presence, or PoPs), run by a provider such as Cloudflare, Akamai, Fastly or CloudFront. You point your domain's static content (and often all traffic) at the CDN. When a user requests a file, DNS or anycast (5.2) sends them to a nearby edge server. If the edge has the file cached, it answers immediately; if not, it fetches it from your server (the origin), stores it and answers.

The result: most users get content from a server tens of milliseconds away instead of hundreds, and most requests never reach your origin.

## Why Does It Exist?

Distance costs latency: every round trip from Sydney to a server in Virginia takes around 200 ms, and a page needs several (2.1). Bandwidth costs money and capacity: serving images and video from one data center means huge outbound traffic from a few machines and a large egress bill. And popular content is requested over and over, identically, by millions of users.

A CDN addresses all three. It moves content close to users, so connection setup and transfer happen over short distances. It absorbs repeated requests at the edge, so the origin serves each file roughly once per edge (or once per shield) rather than once per user. And it spreads load across a network built to handle huge traffic, including attack traffic (9.4).

**Check yourself:** For a site whose HTML is personalized but whose images, scripts and stylesheets are the same for everyone, what share of requests and bytes could a CDN take off the origin?

## How It Works

```mermaid
graph LR
  U1[User, Sydney] --> E1[Edge PoP, Sydney]
  U2[User, Paris] --> E2[Edge PoP, Paris]
  E1 -->|miss| S[Origin shield, US East]
  E2 -->|miss| S
  S -->|miss| O[Origin: load balancer + app / object storage]
```

### Pull vs push

- **Pull (origin pull):** the edge fetches content from the origin the first time it's requested and caches it according to the response headers. Nothing to upload; the CDN fills itself with whatever users actually request. The first request for each object at each location is a miss and pays the trip to the origin. This is the default for websites and APIs.
- **Push:** you upload content to the CDN's storage in advance, and edges serve from there. Useful for large files you know will be requested (a game patch, a video release) or when there's no origin server at all. You manage what's stored and pay for storage.

In practice the distinction blurs: object storage (5.14) commonly acts as the origin for a pull CDN, which gives most of the benefits of push without managing uploads to the CDN itself.

### Cache keys

The cache key decides which requests share a cached response. By default it's roughly the host plus the URL path and query string. Everything not in the key is assumed not to change the response. Two mistakes follow from that:

- **Key too fragmented (too much in it):** including every query parameter, a tracking parameter like `utm_source` or a random cache-buster, or a header with many values such as the full `User-Agent`, splits one object into thousands of cache entries, and the hit rate collapses. Normalize the key: drop parameters that don't affect content, sort the rest, and vary only on headers that matter (`Accept-Encoding`, perhaps a device class).
- **Key too coarse (something missing):** if the response depends on a cookie, the `Authorization` header or the `Accept-Language` header, but that isn't in the key, the first user's version is served to everyone. For personalized content, this leaks one user's data to others.

The `Vary` response header tells caches which request headers the response depends on (`Vary: Accept-Encoding`), so they include them in the key.

Private content can still be served from the edge with **signed URLs** or signed cookies: the application issues a URL with an expiry and a signature, the edge checks the signature before serving, and the cached object itself is shared. This is how paid video and private downloads are usually delivered.

### Cache-Control

The origin tells caches what to do through response headers:

| Directive | Meaning |
|---|---|
| `public, max-age=31536000, immutable` | Cache everywhere for a year; it will never change (for versioned assets) |
| `s-maxage=60` | Shared caches (the CDN) may cache for 60 s, overriding `max-age` for them |
| `private` | Only the user's browser may cache this; never a shared cache like a CDN |
| `no-store` | Don't cache anywhere (sensitive data) |
| `no-cache` | May be stored, but must be revalidated with the origin before each use |
| `stale-while-revalidate=30` | After expiry, serve the stale copy for up to 30 s while fetching a fresh one in the background |
| `stale-if-error=86400` | If the origin is failing, keep serving the stale copy for up to a day |

Revalidation is cheap: the cache sends a conditional request (`If-None-Match` with the `ETag`, or `If-Modified-Since`), and the origin answers `304 Not Modified` with no body if nothing changed.

### Invalidation vs versioned URLs

There are two ways to make users see new content.

**Versioned (fingerprinted) URLs:** put a hash of the file's content in its name (`app.3f9a1c.js`). The HTML references the new name after a deploy. Each version is a different URL, so it can be cached forever with `immutable`; old and new versions coexist, and a browser that loaded old HTML still gets matching old scripts. No purge is needed. The HTML itself stays short-lived or revalidated, so it picks up new asset names quickly.

**Purging (invalidation):** tell the CDN to drop cached copies of a URL, a prefix or a tag. Needed for content whose URL must stay the same: an article page, a user's avatar at a fixed URL, an API response. Purges take seconds to propagate across all PoPs, may be rate-limited or charged, and leave the origin to absorb the refetch. Purge by surrogate key or tag (all objects tagged `product-123`) rather than by wildcard, so only the affected objects are refetched.

```mermaid
graph TB
  D[Deploy] --> B[Build assets with content hashes: app.3f9a1c.js]
  B --> U[Upload new assets to origin storage]
  U --> H[Publish HTML referencing new names, short TTL]
  H --> C["Old assets stay cached and valid; new ones fill on first request"]
```

### Origin shielding and request collapsing

With hundreds of PoPs, a newly published or newly expired object can produce hundreds of simultaneous misses, one per PoP, all hitting the origin. Two features prevent this:

- **Origin shield:** a designated mid-tier cache (often one PoP near the origin, or one per region) that all edges go through on a miss. The origin then sees roughly one request per object per shield instead of one per PoP, and the shield's cache is warm for every edge behind it.
- **Request collapsing (coalescing):** when many requests for the same uncached object arrive at a cache at once, it sends one request upstream and serves all of them from the response.

Together with `stale-while-revalidate`, these keep the origin's load close to "one fetch per object per TTL" even for very popular content.

### Cold cache and origin capacity

A CDN that serves 95% of requests makes the origin look lightly loaded, until the cache is cold: after a large purge, a new CDN configuration, a new region coming online, a launch of new content, or a CDN outage that forces traffic to the origin. Then the origin receives many times its usual traffic. Plan for it: size the origin (or object storage, which scales well) for realistic miss storms, use a shield and request collapsing, warm caches for planned launches by requesting the key objects in advance, purge selectively rather than everything, and keep `stale-if-error` so edges keep serving if the origin struggles.

### Dynamic content acceleration

Even content that can't be cached benefits from going through the CDN:

- TCP and TLS terminate at the nearby edge, so the expensive handshakes happen over a short distance (2.1).
- The edge keeps warm, persistent connections to the origin over the CDN's backbone, often a faster route than the public internet.
- Responses can be compressed at the edge, and small amounts of caching (a 1-second TTL on a hot API response) can absorb bursts.

So personalized pages and API calls are often routed through the CDN with caching disabled or very short, purely for connection and routing benefits.

### Edge compute

Most CDNs now run small programs at the edge (Cloudflare Workers, Fastly Compute, Lambda@Edge, CloudFront Functions): rewriting URLs, redirects, A/B test assignment, checking authentication tokens, adding security headers, assembling a page from cached fragments, or answering simple API requests from an edge key-value store. This moves logic close to users and can turn uncacheable requests into cacheable ones (for example by normalizing the cache key). The limits: tight CPU and memory budgets, restricted runtimes, and state that is hard to keep consistent across hundreds of locations. Keep edge logic small and stateless.

### Video delivery

Video is the largest use of CDNs. Videos are encoded at several bitrates and split into short segments (2–10 seconds), described by a manifest file (HLS or DASH). The player downloads the manifest, then segments one at a time over plain HTTP, switching bitrate as bandwidth changes (adaptive bitrate streaming). Each segment is an ordinary cacheable file, so CDNs serve video exactly as they serve images. Popular videos stay hot at the edges; the long tail of rarely watched videos is mostly fetched from the origin or a shield. Live streaming works the same way with segments produced every few seconds, which makes request collapsing essential, since thousands of viewers request each new segment at the same instant.

### Egress cost

Bandwidth out of a cloud provider to the internet commonly costs $0.05–0.09 per GB at list price; CDN bandwidth is usually cheaper, especially with volume commitments, and egress from a cloud origin to that cloud's own CDN is often discounted or free. For media-heavy products, data transfer is often the largest infrastructure cost (3.8). A high cache hit rate cuts both the origin's egress and its load, and cheap transfer from the origin to the CDN matters as much as the CDN's own price.

**Check yourself:** You deploy a new version of `app.js` at the same URL with a one-day max-age. What do users see for the next day, and how would fingerprinted URLs change that?

## Trade-offs

- **Long TTLs vs freshness:** long TTLs give high hit rates and low origin load but serve stale content until expiry or purge. Versioned URLs remove the trade-off for static assets; for mutable content, a short TTL plus `stale-while-revalidate` is the usual compromise.
- **Pull vs push:** pull needs no management but makes the first request in each location slow; push guarantees warm content but you must decide what to upload, and you pay to store it.
- **Caching more vs safety:** caching API and HTML responses at the edge saves a lot of load but risks serving one user's data to another if the cache key or headers are wrong. Cache only responses that are the same for everyone who maps to the same key.
- **One CDN vs several:** a multi-CDN setup gives resilience against a CDN outage and price leverage, at the cost of inconsistent features, configuration and purge APIs across providers.

## Numbers to Know

- Edge hit ratio for static assets on a well-configured site: commonly 90–99%.
- Latency from user to nearest edge in well-covered regions: typically 5–30 ms, versus 100–300 ms to a distant origin.
- Purge propagation: from under a second to a few minutes, depending on provider.
- Large CDNs run hundreds of PoPs and serve tens to hundreds of terabits per second.
- Video segments: 2–10 seconds each; a 1080p stream is roughly 5 Mbps, 4K roughly 15–25 Mbps.

## Gotchas

- Purging the cache on every deploy instead of versioning asset URLs: full purges cause a burst of misses to the origin, a slow first load for users everywhere, and a window where HTML and assets don't match. Fingerprint static assets and cache them forever; purge only the few objects whose URL must stay fixed.
- Caching personalized responses, which leaks data between users: if a response depends on a cookie or `Authorization` header that isn't in the cache key, the CDN serves the first user's account page to the next user. Mark personalized responses `private` or `no-store`, and default the CDN to bypass caching when an authentication cookie or header is present.
- Forgetting the origin load when the cache is cold: after a purge, a CDN change, a new region or a CDN outage, the origin takes many times its normal traffic. Use a shield and request collapsing, warm caches for launches, and size the origin for realistic miss storms.
- Cache keys with high-cardinality parts (tracking parameters, full user-agent strings), which quietly destroy the hit rate.
- Setting `Set-Cookie` on responses that should be cached; many CDNs then refuse to cache them, or worse, cache the cookie.

**Check yourself:** A logged-in user reports seeing another person's name in the page header. Your CDN caches HTML for 60 seconds. What would you check first?

## Interview Questions

**Q (High): You deploy a new version of your frontend, and some users see a broken page for hours. What happened, and how do you deploy assets properly?**

Answer: Most likely the new HTML references scripts or styles by the same URLs as before, and the CDN or browsers still hold the old versions, or the old HTML is cached while the new assets are already live, so HTML and assets don't match. The fix is fingerprinted asset URLs: each build names files by content hash (`app.3f9a1c.js`), serves them with `Cache-Control: public, max-age=31536000, immutable`, and uploads them before publishing the HTML. The HTML gets a short TTL or revalidation, so it switches to the new names quickly, while users on the old HTML still get the old assets, which remain available. No purge needed.

The trap: purging the cache on every deploy instead of versioning asset URLs. Purges are slow to propagate, hammer the origin, and still leave a window where browsers' own caches serve old files.

**Q (High): A user reports seeing someone else's account details. Your CDN caches API responses. What went wrong?**

Answer: A personalized response was cached under a key that didn't include what made it personal. The first user's response, generated for their session cookie or token, was stored under the plain URL, and the next user requesting that URL got it. Fixes: personalized responses carry `Cache-Control: private` or `no-store`; the CDN is configured to bypass caching whenever an authentication cookie or `Authorization` header is present; and only responses that are identical for everyone sharing the cache key are cached. If a personalized page needs caching, cache the shared parts and fill in the personal parts in the browser or at the edge per request. Also check for web cache deception: a CDN rule that caches by file extension will cache `/account/settings.css` if the application ignores the suffix and returns the account page. Then purge the affected URLs and treat it as a data exposure incident.

The trap: caching personalized responses, which leaks data between users. The CDN can't know a response was personal unless the headers or configuration say so.

**Q (High): Your CDN normally serves 95% of traffic. During a CDN incident, it starts passing everything through to the origin. What happens, and how do you prepare?**

Answer: The origin goes from 5% to 100% of traffic, a 20x jump, and almost certainly falls over, turning a partial CDN problem into a full outage. Prepare by knowing the origin's real capacity and deciding what happens above it: serve static assets from object storage, which scales far better than app servers; use an origin shield so even a degraded CDN doesn't multiply requests per PoP; set `stale-if-error` so edges keep serving cached content while the origin struggles; shed or rate-limit at the origin, prioritizing critical paths (8.7); and for critical sites, consider a second CDN to fail over to.

The trap: forgetting the origin load when the cache is cold. A CDN makes the origin look small, and a cold or bypassed cache exposes the real load.

**Q (Medium): What's the difference between pull and push CDNs, and when would you use each?**

Answer: A pull CDN fetches each object from your origin the first time an edge needs it, then caches it according to its headers. It needs no upload step and fills with whatever users request, at the cost of a slow first request per location. A push CDN stores content you upload in advance and serves from there, so content is warm before anyone asks, but you manage what's stored and pay for storage. Use pull by default for websites and APIs. Use push, or pre-warming a pull CDN, for large, predictable releases (a game patch, a big video launch) where a miss storm at launch would hurt.

The trap: answering "pull, because it's simpler" and stopping there. For a big launch, a pull CDN starts cold in every location at the same moment, so the origin takes a miss storm unless you pre-warm or push the key objects.

**Q (Medium): Your CDN hit rate is 40% for product images, though the image set is small. What would you look at?**

Answer: The cache key. A low hit rate on a small set usually means one object is cached under many keys: query parameters that don't affect the image (tracking tags, timestamps, random cache-busters), `Vary` on a high-cardinality header like the full `User-Agent` or `Cookie`, or different URL forms for the same image (case, parameter order). Normalize the key: whitelist the parameters that change the response (width, format), drop the rest, and vary only on what matters, such as `Accept` for format negotiation. Also check `Cache-Control`: a short or missing max-age, or `Set-Cookie` on image responses, can stop caching altogether.

The trap: raising the TTL. If the same object is stored under thousands of keys, a longer TTL doesn't make those keys share anything.

**Q (Medium): What is an origin shield, and why does it matter for popular content?**

Answer: A designated cache layer between the edges and the origin. On a miss, edges ask the shield rather than the origin; only the shield's misses reach the origin. Without it, a newly published object or an expired popular one causes a miss at every PoP, hundreds of simultaneous fetches to the origin. With it, the origin sees about one fetch per object per shield. Combined with request collapsing (merging simultaneous requests for the same object into one fetch), it keeps origin load roughly constant regardless of how many PoPs or users there are. The cost is an extra hop on misses and paying for the shield tier.

The trap: assuming a CDN automatically protects the origin from stampedes. Without a shield and collapsing, each PoP misses independently.

**Q (Medium): Does a CDN help with API responses that can't be cached?**

Answer: Yes, through connection and routing benefits. The user's TCP and TLS handshakes complete at a nearby edge rather than across an ocean, saving several long round trips on new connections; the edge reuses warm, persistent connections to the origin; traffic travels over the CDN's backbone, which is often faster and more reliable than the public route; and the edge absorbs DDoS traffic and can apply WAF rules and rate limits. Some "uncacheable" responses can be cached for a second or two to absorb bursts on hot endpoints.

The trap: assuming a CDN is only for static files. Most large sites route all traffic through it, cached or not.

**Q (Low): How do CDNs deliver video, and what's different about live streaming?**

Answer: Video is encoded at several bitrates and split into short segments listed in a manifest (HLS or DASH). The player fetches the manifest and then segments over normal HTTP, choosing a bitrate per segment based on measured bandwidth. Segments are just cacheable files, so CDNs serve them like any other object: popular videos stay at the edges, and the long tail comes from shields or the origin. Live streaming produces new segments every few seconds, and every viewer requests each new segment at about the same moment, so request collapsing and short-TTL manifests are essential; the origin must produce each segment once and let the CDN fan it out.

The trap: estimating video bandwidth from one bitrate. Multiple renditions multiply storage, and the CDN egress bill scales with the bitrates actually watched.

## Self-Assessment

- [ ] Explain how a request reaches an edge, what happens on a hit and on a miss, and what the shield does.
- [ ] Design a cache key and `Cache-Control` headers for static assets, HTML and a personalized API response.
- [ ] Explain why fingerprinted URLs beat purging for deploys, and when purging is still needed.
- [ ] Describe what happens to the origin when the cache is cold, and how to prepare for it.
- [ ] Explain how a CDN helps uncacheable traffic, and how video delivery uses it.
- [ ] Estimate the egress cost a CDN saves for a media-heavy product.

## Links

- **Builds on:** [5.2 DNS](02-dns.md)
- **Deeper in:** [9.4 Protecting against abuse](../phase-09-security-and-operations/04-protecting-against-abuse.md), [3.8 Maintainability and cost](../phase-03-non-functional/08-maintainability-and-cost.md)
- **Used in:** [11.2 Pastebin](../phase-11-design-problems/02-pastebin.md), [11.5 Instagram](../phase-11-design-problems/05-instagram.md), [11.9 YouTube](../phase-11-design-problems/09-youtube.md), [11.22 Google Maps](../phase-11-design-problems/22-google-maps.md)
- **Next:** [5.8 Unique ID generator](08-unique-id-generator.md)
