# 2.1 What happens when you type a URL

## Quick Reference

| | |
|---|---|
| Question tests | Whether you can narrate a request end to end without skipping steps |
| Rough order | DNS → TCP handshake → TLS handshake → HTTP request → routing through CDN/LB/proxy → app server → cache/database → response |

## What Is This?

The classic warm-up question: "walk me through what happens when you type `www.example.com` into a browser and hit enter." It is not really about browsers — it is a forcing function to see whether you know every hop a request takes before a user sees a pixel, and whether you can place later topics (load balancers, CDNs, caches) into that path instead of treating them as disconnected trivia.

## Why Does It Exist?

Every design problem you solve later is "requests travel this path, and we're optimizing one or more hops in it." If you can't narrate the baseline path, you can't explain where your design adds or removes a hop, which is exactly how interviewers judge whether a trade-off claim is grounded.

**Check yourself:** Without reading further, list the hops between typing a URL and the browser rendering the page. Count how many you got in order.

## How It Works

### 1. DNS lookup

The browser needs an IP address for `www.example.com`. It checks, in order: the browser's own cache, the OS cache, then (if still a miss) a recursive resolver — usually the ISP's or a public one like 8.8.8.8 or 1.1.1.1. The resolver walks the hierarchy if it doesn't already have a cached answer:

```mermaid
graph LR
  A[Browser] --> B[Recursive resolver]
  B --> C[Root server]
  C --> D[TLD server .com]
  D --> E[Authoritative server for example.com]
  E --> B
  B --> A
```

Each level returns a referral to the next, until the authoritative server returns the actual A/AAAA record. The resolver caches the answer for the record's TTL, so most lookups in practice hit a cache at some layer and skip most of this chain. See 5.2 for DNS internals (record types, anycast, GeoDNS).

### 2. TCP handshake

With an IP address in hand, the browser opens a TCP connection to the server (or more precisely, to whatever is listening on that IP — usually a load balancer). This is the three-way handshake: SYN, SYN-ACK, ACK. No application data moves yet — this just establishes a reliable, ordered byte stream. This costs one full round trip before anything else can happen.

### 3. TLS handshake

For HTTPS (which is effectively all production traffic now), a TLS handshake follows: the client and server negotiate a cipher suite, the server presents its certificate, and they derive a shared session key. TLS 1.3 does this in one round trip (down from two in TLS 1.2). When the client is resuming an earlier session and the server accepts early data, the client can send its request in the first TLS message (0-RTT), so TLS adds no round trip. The TCP handshake's round trip is still paid either way. See 2.3 for the handshake's steps and the 0-RTT replay trap.

### 4. The request reaches infrastructure, not "the server"

The connection almost never terminates at a single application process. A realistic path is:

```mermaid
graph LR
  A[Client] --> B[CDN edge]
  B -->|cache miss| C[Load balancer]
  C --> D[Reverse proxy]
  D --> E[App server]
  E --> F[Cache]
  E --> G[Database]
```

- A **CDN** edge node may answer directly from cache for static assets (5.7), without the request going any further.
- A **load balancer** (5.3) distributes the connection across many app server instances, often terminating TLS itself.
- A **reverse proxy** (2.4) may sit in front of the app server for routing, compression, or additional TLS termination.
- The **app server** executes business logic, typically stateless so any instance can handle any request.
- The app server checks a **cache** (5.10) before falling through to the **database** on a miss.

### 5. The response path

The response retraces the same hops in reverse, and the TCP connection is usually kept alive (HTTP keep-alive, or a single multiplexed connection under HTTP/2) so the next request on the same page skips the handshake costs.

### Where the time goes

For a cold cache, uncached DNS, and a fresh TLS connection, a rough budget looks like: DNS (tens of ms, often 0 if cached) + TCP handshake (one RTT) + TLS handshake (one RTT, or 0 with resumption plus 0-RTT early data) + server processing + database round trip + network transfer. Each of these is a separate line item you can estimate (4.1) — "it depends on the network" is not a complete answer.

The round-trip time to the server decides how much the setup costs, so the same page feels very different depending on where the user is:

| Step | User 20 ms from the server | User 200 ms from the server | Same far user, CDN edge 10 ms away |
|---|---|---|---|
| DNS (resolver cache miss) | ~20–50 ms | ~20–50 ms (resolver is local) | ~20–50 ms |
| TCP handshake (1 RTT) | 20 ms | 200 ms | 10 ms (to the edge) |
| TLS 1.3 handshake (1 RTT) | 20 ms | 200 ms | 10 ms (terminated at the edge) |
| Request and response (1 RTT) | 20 ms | 200 ms | 200 ms if the edge must go to origin, 10 ms on a cache hit |
| Server and database work | ~50 ms | ~50 ms | ~50 ms (0 on a cache hit) |
| **Time to first byte** | **~130–160 ms** | **~670–700 ms** | **~290 ms on a miss, ~50–80 ms on a hit** |

Two things fall out of this. First, for a distant user, setup round trips dominate and the server's own 50 ms barely matters; optimizing the database won't fix a 700 ms first byte. Second, terminating TCP and TLS at a nearby edge helps even when the content can't be cached, because the edge keeps warm, already-open connections back to the origin, so only one long round trip remains.

### After the first byte

The HTML is only the start. The browser parses it and discovers stylesheets, scripts, fonts, images and API calls, often dozens of further requests per page view. Most go to the same few hosts over the connections already open (HTTP/2 multiplexes them on one connection), and static ones are usually served by the CDN. This is why "one page view" in an estimate (4.2) is rarely one request to your servers, and why moving static assets to a CDN removes most of the request count from the origin.

### Where later topics fit

| Hop | What can go wrong or get slow | Where it's covered |
|---|---|---|
| DNS | Slow lookup, stale answer after a failover, the DNS provider itself going down | 5.2 DNS |
| Connection setup | Round trips over long distances, connection churn | 2.2 TCP vs UDP, 2.3 HTTP versions and TLS |
| CDN edge | Cache misses hitting the origin, stale or wrongly cached content | 5.7 CDN |
| Load balancer and proxy | Single point of failure, uneven load, bad health checks | 5.3 Load balancer, 2.4 Forward and reverse proxies |
| Gateway | Authentication, rate limits | 5.4 API gateway, 5.13 Rate limiter |
| App servers | Not enough capacity, state stuck on one server | 3.1 Scalability, 2.7 Threads, event loops and connection pools |
| Cache | Stampedes, stale data, cold cache | 5.10 Distributed cache |
| Database | Slow queries, replica lag, too many writes for one machine | 5.5 Databases: SQL vs NoSQL, phase 6 |
| Asynchronous work | Anything not needed for the response | 5.11 Message queue |

**Check yourself:** Which of these steps disappear entirely on the second request to the same site, and why?

## Trade-offs

This topic has no trade-offs of its own — it's a map. Its value is letting you say, precisely, which hop a later design decision affects: a CDN shortens step 4, HTTP/3 shortens steps 2–3, connection pooling removes steps 2–3 for subsequent requests.

## Numbers to Know

- DNS lookup (uncached): tens of milliseconds, highly variable; cached: ~0.
- TCP handshake: 1 round trip.
- TLS 1.3 handshake: 1 round trip (0 when a resumed session sends 0-RTT early data; TCP's round trip still applies).
- Same-datacenter round trip: under 1 ms. Cross-region round trip: 50–150 ms depending on distance.
- See 4.1 for the full table of latency numbers worth memorizing.

## Gotchas

- Treating "the server" as one machine, instead of a chain of CDN, load balancer, proxy, app server, cache and database, each of which can be the bottleneck or the point of failure.
- Forgetting that DNS and TLS each cost a round trip *before* the first byte of the actual response — a design that "has low latency" still pays this tax on a cold connection.

**Check yourself:** If someone claims a redesign "cuts latency by caching database queries," what unavoidable cost on a fresh connection does that claim leave out?

## Interview Questions

**Q (High): Walk me through what happens between typing a URL and the page rendering.**

Answer: DNS resolves the hostname to an IP (browser cache → OS cache → recursive resolver → root → TLD → authoritative, with caching at every layer). The browser opens a TCP connection to that IP (three-way handshake), then negotiates TLS (certificate exchange, session key derivation — one round trip in TLS 1.3). The HTTP request then typically passes through a CDN edge (serving static content directly on a cache hit), a load balancer distributing across app server instances, possibly a reverse proxy, into an app server, which checks a cache before querying a database on a miss. The response retraces the path, usually over a connection kept alive for subsequent requests.

The trap: stopping at "it looks up the IP and connects to the server" without naming the intermediate infrastructure or the cost of each round trip.

**Q (High): A user in Sydney opens your site, hosted only in Virginia, on a fresh connection. Roughly how long before the first byte of HTML arrives, and where does the time go?**

Answer: Count round trips before any application work. A Sydney–Virginia round trip is around 200 ms. DNS may need a lookup to reach the authoritative server (zero if cached, up to one round trip or more if not). The TCP handshake costs one round trip. TLS 1.3 costs one more (TLS 1.2 costs two). Then the HTTP request and response take a final round trip, plus server time. That's three to four round trips, so 600–800 ms before the first byte, of which the server's own work might be 50 ms. This is why a CDN or edge termination close to the user helps so much: it moves the TCP and TLS round trips to a 10 ms hop, even if the request still has to travel to Virginia over an already-open connection.

The trap: forgetting the round trips DNS and TLS add before the first byte, and blaming the server or the database for latency that is really connection setup over a long distance.

**Q (Medium): Why does the first request to a site feel slower than the second?**

Answer: The first request pays for an uncached DNS lookup, a fresh TCP handshake, and a fresh TLS handshake — each costing at least one round trip — before any HTTP request is even sent. The second request, on a kept-alive or multiplexed connection, skips the TCP and TLS setup entirely and often hits warm DNS and application caches too.

The trap: assuming the slowdown is server-side processing, when most of it is connection setup that happens before the server does any work.

**Q (Medium): Your app servers log the same few IP addresses as the source of every request. Why, and how do you get the real client IP?**

Answer: Every hop that ends the client's TCP connection and opens a new one to the next hop (a CDN edge, an L7 load balancer, a reverse proxy) becomes the source address the next hop sees. That has nothing to do with where TLS ends: a proxy that passes TLS through untouched still hides the client's address if it proxies the TCP connection. The original address has to be carried explicitly: HTTP proxies add it to an `X-Forwarded-For` (or the standard `Forwarded`) header, and L4 proxies that don't parse HTTP use the PROXY protocol, which prepends the client's address to the connection. The app should trust only the addresses added by its own infrastructure, which means reading the entry appended by the last trusted proxy, not the first one in the list.

The trap: reading the leftmost `X-Forwarded-For` entry as the client IP. Any client can send that header with a made-up value, so rate limits or IP allow-lists keyed on it can be bypassed. The edge must overwrite or append to it, and the app must read what the edge added.

**Q (Medium): You say "the request reaches the server". What does it actually reach in a production system?**

Answer: A chain, not a machine. Usually DNS steers the user to a CDN edge or a global load balancer; the edge either answers from cache or forwards to a regional load balancer; that passes it to a reverse proxy or API gateway; the proxy routes to one of many stateless app servers; the app server reads from a cache and falls back to a database, which itself is a primary with replicas. Each hop can fail, add latency, or become the bottleneck, and each is a separate building block in phase 5. Naming the hops lets you answer "where would you put a cache?" or "what fails if one zone goes down?" with a specific box rather than "the server".

The trap: treating "the server" as one machine. That hides every place the design can scale, cache or break, and it's the first thing an interviewer probes.

**Q (Low): Why can a CDN answer a request without it ever reaching the origin server?**

Answer: For static or cacheable content, the CDN edge node nearest the client stores a copy from a previous request (or a push) and serves it directly, matching on cache keys like the URL and relevant headers. Only on a cache miss does the edge fetch from the origin, and even then often through an intermediate "shield" layer rather than hitting the origin on every miss.

The trap: assuming every request reaches the application, which breaks capacity estimates that forget to subtract CDN-served traffic.

**Q (Low): Why is the TCP handshake a separate step from the TLS handshake, instead of one combined step?**

Answer: TCP and TLS solve different problems at different layers. TCP (transport layer) establishes a reliable, ordered byte stream between two IPs and ports, with no idea what will be sent over it. TLS (above transport) then negotiates encryption on top of that already-established stream. They're layered rather than combined so the same TCP connection mechanism works whether or not TLS runs on top of it, though QUIC (HTTP/3) does combine transport and encryption setup into fewer round trips — see 2.2 and 2.3.

The trap: saying the browser could send its TLS hello alongside the SYN to save a round trip. The hello needs an established connection to travel on, so the two handshakes run one after the other; only TCP Fast Open (data in the SYN, on a repeat visit) or QUIC (one handshake for both) removes that extra round trip.

## Self-Assessment

- [ ] I can list, in order, every hop between a browser and a database response, without skipping any.
- [ ] I can say which of those hops disappear on a warm connection and why.
- [ ] I can point to the exact hop a given optimization (CDN, connection pooling, HTTP/3) affects.
- [ ] I can estimate time to first byte for a distant user by counting round trips, and say how much a nearby edge saves.
- [ ] I can explain why the app sees a proxy's IP and how the real client IP is passed on safely.

## Links

- **Deeper in:** [5.2 DNS](../phase-05-building-blocks/02-dns.md), [5.3 Load balancer](../phase-05-building-blocks/03-load-balancer.md), [5.7 CDN](../phase-05-building-blocks/07-cdn.md)
- **Next:** [2.2 TCP vs UDP](02-tcp-vs-udp.md)
