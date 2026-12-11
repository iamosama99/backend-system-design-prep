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

For HTTPS (which is effectively all production traffic now), a TLS handshake follows: the client and server negotiate a cipher suite, the server presents its certificate, and they derive a shared session key. TLS 1.3 does this in one round trip (down from two in TLS 1.2); TLS 1.3 with session resumption can do it in zero additional round trips (0-RTT). See 2.3 for the handshake's steps and the 0-RTT replay trap.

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

For a cold cache, uncached DNS, and a fresh TLS connection, a rough budget looks like: DNS (tens of ms, often 0 if cached) + TCP handshake (one RTT) + TLS handshake (one RTT, or 0 with resumption) + server processing + database round trip + network transfer. Each of these is a separate line item you can estimate (4.1) — "it depends on the network" is not a complete answer.

**Check yourself:** Which of these steps disappear entirely on the second request to the same site, and why?

## Trade-offs

This topic has no trade-offs of its own — it's a map. Its value is letting you say, precisely, which hop a later design decision affects: a CDN shortens step 4, HTTP/3 shortens steps 2–3, connection pooling removes steps 2–3 for subsequent requests.

## Numbers to Know

- DNS lookup (uncached): tens of milliseconds, highly variable; cached: ~0.
- TCP handshake: 1 round trip.
- TLS 1.3 handshake: 1 round trip (0 with valid session resumption).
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

**Q (Medium): Why does the first request to a site feel slower than the second?**

Answer: The first request pays for an uncached DNS lookup, a fresh TCP handshake, and a fresh TLS handshake — each costing at least one round trip — before any HTTP request is even sent. The second request, on a kept-alive or multiplexed connection, skips the TCP and TLS setup entirely and often hits warm DNS and application caches too.

The trap: assuming the slowdown is server-side processing, when most of it is connection setup that happens before the server does any work.

**Q (Medium): Where does TLS typically terminate, and why does that matter?**

Answer: Often at the load balancer or a dedicated edge/CDN layer, not at the application server — this offloads expensive cryptographic work from app servers and lets one place manage certificates. It matters because traffic between the termination point and the app server may then be plaintext (acceptable inside a trusted private network, a compliance problem if not), and because whoever terminates TLS is the one who sees the real client IP unless it's forwarded explicitly (e.g. via `X-Forwarded-For`).

The trap: assuming TLS termination has no implications for the rest of the request path — it changes who sees plaintext and who sees the original client IP.

**Q (Low): Why can a CDN answer a request without it ever reaching the origin server?**

Answer: For static or cacheable content, the CDN edge node nearest the client stores a copy from a previous request (or a push) and serves it directly, matching on cache keys like the URL and relevant headers. Only on a cache miss does the edge fetch from the origin, and even then often through an intermediate "shield" layer rather than hitting the origin on every miss.

The trap: assuming every request reaches the application, which breaks capacity estimates that forget to subtract CDN-served traffic.

**Q (Low): Why is the TCP handshake a separate step from the TLS handshake, instead of one combined step?**

Answer: TCP and TLS solve different problems at different layers. TCP (transport layer) establishes a reliable, ordered byte stream between two IPs and ports, with no idea what will be sent over it. TLS (above transport) then negotiates encryption on top of that already-established stream. They're layered rather than combined so the same TCP connection mechanism works whether or not TLS runs on top of it, though QUIC (HTTP/3) does combine transport and encryption setup into fewer round trips — see 2.2 and 2.3.

The trap: assuming HTTP/3's faster setup means TCP and TLS merged — it actually replaces TCP with QUIC (over UDP), which folds connection and encryption setup together.

## Self-Assessment

- [ ] I can list, in order, every hop between a browser and a database response, without skipping any.
- [ ] I can say which of those hops disappear on a warm connection and why.
- [ ] I can point to the exact hop a given optimization (CDN, connection pooling, HTTP/3) affects.

## Links

- **Deeper in:** 5.2 (DNS), 5.3 (load balancer), 5.7 (CDN)
- **Next:** 2.2
