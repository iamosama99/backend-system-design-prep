# 2.3 HTTP versions and TLS

## Quick Reference

| | |
|---|---|
| HTTP/1.1 | One request in flight per connection (unless pipelined, which nobody uses); needs multiple connections for parallelism |
| HTTP/2 | Multiplexes many streams over one TCP connection; still blocked by TCP-level packet loss |
| HTTP/3 | Runs over QUIC (UDP), multiplexes with per-stream ordering, avoids TCP-level head-of-line blocking |
| TLS 1.3 | 1 round trip to establish; 0-RTT possible with session resumption, but only safe for idempotent requests |

## What Is This?

HTTP has gone through versions that change *how* requests travel over a connection, not what a request or response looks like semantically — methods, status codes and headers are shared across all versions. TLS is the encryption layer HTTP runs over (as HTTPS) to get confidentiality and integrity, and its handshake cost and termination point are part of the latency budget from 2.1.

## Why Does It Exist?

HTTP/1.1 wastes connections: a browser needing six resources from one host either serializes six round trips over one connection or opens six parallel TCP connections (each paying its own handshake). HTTP/2 and HTTP/3 exist to fix that waste by letting many logical requests share fewer underlying connections without blocking each other. TLS exists because a plaintext HTTP request is readable and alterable by anyone on the path between client and server — not an acceptable property for anything carrying credentials, payment details or private data.

**Check yourself:** Before reading on, guess why HTTP/2 wasn't enough to fully solve the connection-sharing problem, given that it already multiplexes requests.

## How It Works

### Methods and status codes: safe and idempotent

These are shared across all HTTP versions:

| Method | Safe (no side effects) | Idempotent (repeat = same result) |
|---|---|---|
| GET, HEAD, OPTIONS | Yes | Yes |
| PUT, DELETE | No | Yes |
| POST | No | No |
| PATCH | No | Not guaranteed |

"Safe" means the request shouldn't change server state at all (so it's fine to prefetch or retry freely). "Idempotent" means repeating it any number of times has the same effect as doing it once (so it's safe to retry after a timeout, since you don't know if the first attempt landed). POST is neither — retrying a POST can double-charge a card or create a duplicate order, which is exactly why idempotency keys exist at the application level for retryable POSTs. Status codes (2xx success, 3xx redirect, 4xx client error, 5xx server error) are likewise version-independent. The ones that matter in a design are the ones that tell a client or proxy whether to retry:

| Code | Meaning | Retry? |
|---|---|---|
| 400, 404 | Bad request, no such resource | No: retrying sends the same mistake |
| 401 / 403 | Not authenticated / authenticated but not allowed | No, until the credentials change |
| 409 | Conflicts with current state (a version mismatch, a duplicate) | Only after re-reading the state |
| 429 | Too many requests from this caller, often with a `Retry-After` header | Yes, after the delay it gives |
| 500 | Unhandled error in the server | Only if the request is idempotent |
| 502 | A proxy got an invalid response from the server behind it | Yes if idempotent |
| 503 | Overloaded or down for maintenance, may carry `Retry-After` | Yes, with backoff |
| 504 | A proxy gave up waiting for the server behind it | Only if idempotent: the server may have done the work |

### HTTP/1.1: keep-alive

HTTP/1.1 connections default to keep-alive — the TCP connection stays open across multiple requests instead of reconnecting each time, avoiding a repeated TCP+TLS handshake. But only one request can be outstanding on a connection at a time in practice (pipelining, which allowed queuing several requests, was never adopted because one slow response still blocked everything behind it). Browsers compensate by opening several parallel connections per host (commonly 6), each with its own handshake cost and congestion window.

### HTTP/2: multiplexing

HTTP/2 introduces streams: many logical requests share one TCP connection, interleaved as frames, so a slow response to request A doesn't block request B from completing on the same connection. This removes *application-level* head-of-line blocking — the thing HTTP/1.1's single-request-at-a-time limitation caused.

```mermaid
graph TB
  subgraph h1["HTTP/1.1: 3 connections, one request each"]
    A1[Conn 1: Req A]
    A2[Conn 2: Req B]
    A3[Conn 3: Req C]
  end
  subgraph h2["HTTP/2: 1 connection, 3 streams"]
    B1[Stream 1: Req A]
    B2[Stream 2: Req B]
    B3[Stream 3: Req C]
  end
```

But HTTP/2's streams still ride on a single TCP connection, and TCP delivers bytes strictly in order (2.2). If one TCP packet is lost, every stream on that connection stalls until it's retransmitted — TCP-level head-of-line blocking still exists, just one layer down from where HTTP/1.1's blocking was.

### HTTP/3 and QUIC

HTTP/3 runs over QUIC instead of TCP. QUIC rebuilds reliability over UDP (2.2) but crucially gives each stream independent ordering — a lost packet for stream 2 doesn't stall delivery of already-arrived packets for stream 1. This is what finally removes transport-level head-of-line blocking.

QUIC also folds connection setup and TLS setup into the same handshake (since QUIC always carries TLS 1.3), cutting a full round trip off cold connection setup compared to TCP+TLS as separate steps. With a previously established session, QUIC supports **0-RTT**: the client sends encrypted application data in its very first flight, with zero round trips spent waiting before data moves.

QUIC also supports **connection migration**: because a QUIC connection is identified by a connection ID rather than the client's IP:port tuple, a client switching networks (Wi-Fi to cellular) can keep the same connection instead of reconnecting.

### The TLS 1.3 handshake

1. Client sends a "hello" with supported ciphers and a key share.
2. Server responds with its own key share, its certificate, a signature over the handshake made with the certificate's private key (CertificateVerify, which proves it owns the certificate), and a "finished" message. Both sides can now derive the shared session keys.
3. Client sends "finished"; encrypted application data can now flow.

This is one round trip (down from two in TLS 1.2). With session resumption (a pre-shared key from a prior connection), the client can send encrypted data in its very first message — 0-RTT.

**0-RTT's trap**: a 0-RTT request can be replayed by an attacker who captures it (there's no handshake freshness to prevent replay on that first flight). It's only safe to send safe, idempotent requests (a GET with no side effects) as 0-RTT; a non-idempotent request (a POST placing an order) sent via 0-RTT could be replayed and executed twice. Servers add their own defences: single-use session tickets and replay windows that reject a repeated first flight, and, when an edge accepts early data on behalf of the origin, an `Early-Data: 1` header so the origin can refuse a risky request with `425 Too Early` and make the client resend it after the full handshake.

### Where TLS terminates

TLS commonly terminates at a load balancer or CDN edge, not the application server — see 2.1 for why (offloading crypto work, centralizing certificate management). Traffic from there to the app server may continue in plaintext over a trusted internal network, or re-encrypt for compliance reasons (mutual TLS between internal services, common in a service mesh). The terminating hop is also the only place that can inspect the HTTP request, so path routing, caching and header-based rules all have to happen there or later. (The app seeing the proxy's IP instead of the client's is a separate issue: it comes from proxying the TCP connection, whether or not TLS ends there, and is solved with `X-Forwarded-For` or the PROXY protocol.)

**Check yourself:** Why is 0-RTT safe for a GET but risky for a POST?

## Trade-offs

| | HTTP/1.1 | HTTP/2 | HTTP/3 |
|---|---|---|---|
| Connections needed for parallelism | Several | One (mostly) | One |
| App-level HOL blocking | Yes | No | No |
| Transport-level HOL blocking | N/A (one req at a time) | Yes (TCP) | No (QUIC) |
| Adoption/tooling maturity | Universal | Widespread | Growing, needs UDP allowed through middleboxes/firewalls |

HTTP/3 isn't strictly better in every environment — some corporate networks and middleboxes throttle or block UDP, and QUIC's userspace implementation can be more CPU-intensive per connection than kernel TCP.

## Numbers to Know

- TLS 1.3 handshake: 1 round trip; 0-RTT: 0 additional round trips (resumption only).
- TLS 1.2 handshake: 2 round trips.
- QUIC (HTTP/3): combines transport + TLS setup, often 1 round trip total for a fresh connection, 0-RTT for a resumed one.
- Browsers typically open ~6 parallel connections per host under HTTP/1.1.

## Gotchas

- "HTTP/2 removed head-of-line blocking" — only at the application layer; a single TCP connection underneath still blocks all multiplexed streams on packet loss.
- Using 0-RTT for non-idempotent requests, which can be replayed by an attacker who captured the first flight.
- Not saying where TLS terminates when discussing a design — it decides who sees plaintext traffic, where certificates live, and which hop is the first that can route on the HTTP request.

**Check yourself:** If an interviewer asks "does HTTP/2 fix head-of-line blocking?", what's the precise, qualified answer?

## Interview Questions

**Q (High): Does HTTP/2 eliminate head-of-line blocking? Does HTTP/3?**

Answer: HTTP/2 eliminates *application-level* head-of-line blocking — multiple logical requests (streams) share one TCP connection and don't block each other at the HTTP layer. But all those streams still ride one TCP connection, and TCP's in-order delivery means a single lost packet stalls every stream until it's retransmitted — transport-level HOL blocking remains. HTTP/3 runs over QUIC, which gives each stream independent ordering, so a lost packet only stalls the stream it belongs to. Only HTTP/3 removes HOL blocking at both layers.

The trap: saying "HTTP/2 fixed head-of-line blocking" as an unqualified statement — it fixed it at one layer and left it at another.

**Q (High): Which HTTP methods are safe and which are idempotent, and why does that matter in system design?**

Answer: Safe methods (GET, HEAD, OPTIONS) shouldn't change server state. Idempotent methods (the safe ones plus PUT and DELETE) can be repeated with the same effect as doing them once: putting the same value twice, or deleting the same resource twice, leaves the same end state. POST and PATCH are neither by default. This matters because retries are everywhere: clients, proxies, load balancers and service meshes retry on timeouts, and 0-RTT data can be replayed. An idempotent request is safe to retry blindly; a POST that creates an order isn't, which is why payment APIs add an idempotency key (7.6) so a retried POST is recognized and not applied twice.

The trap: assuming idempotent means "returns the same response". A second DELETE may return 404 instead of 204; what's the same is the server's state, not the status code.

**Q (Medium): What's unsafe about using TLS 1.3's 0-RTT for a POST request?**

Answer: 0-RTT data is sent before the handshake confirms freshness with the server, using a resumed session key — which means an attacker who intercepts that first flight can replay it verbatim, and the server has no way to distinguish the replay from the original. For a safe, idempotent request (GET) a replay is harmless. For a non-idempotent request (POST placing an order, transferring funds) a replay can duplicate the side effect. The fix is on both sides: clients send only safe requests as early data, and servers keep replay windows and refuse early data for anything else with `425 Too Early`, so the client resends it after the full handshake.

The trap: enabling 0-RTT broadly for latency wins without restricting it to safe/idempotent requests.

**Q (Medium): Where should TLS terminate in a typical production architecture, and what does that choice affect?**

Answer: Usually at a load balancer or CDN edge, to centralize certificate management and offload crypto work from application servers. That choice determines whether traffic onward to the app server is plaintext (fine within a trusted private network, a compliance issue otherwise, in which case you re-encrypt or use mutual TLS), where private keys live and who must rotate certificates, and which hop is the first that can read the request to route, cache or apply rules. An L4 load balancer that passes TLS through can't route by path; an L7 one that terminates TLS can.

The trap: describing an architecture without saying where TLS terminates, leaving "is traffic encrypted between the load balancer and the app server?" unanswered.

**Q (Medium): A mobile user walks from Wi-Fi to cellular mid-download. What happens under HTTP/2 versus HTTP/3?**

Answer: Under HTTP/2 the connection is TCP, identified by the client's IP address and port. When the phone's IP changes, that connection is dead; the client must open a new TCP connection, redo the TLS handshake and restart or resume the download. HTTP/3 runs over QUIC, which identifies a connection by a connection ID rather than by the address pair, so the client keeps the same connection from its new address and the transfer continues after a short path validation. This is connection migration, and it's one of the reasons mobile apps benefit from HTTP/3 more than desktop browsers.

The trap: assuming a load balancer in front of QUIC servers just works. Migration needs routing by connection ID, so packets from the new address reach the same backend; a load balancer that hashes on IP and port sends them elsewhere and the migration fails.

**Q (Low): Why does a browser open several parallel TCP connections under HTTP/1.1 but typically just one under HTTP/2?**

Answer: HTTP/1.1 allows only one outstanding request per connection in practice, so parallelism requires parallel connections — each paying its own handshake cost. HTTP/2 multiplexes many requests as streams over a single connection, so one connection already gives the parallelism that used to require several, which is also why HTTP/2 made aggressive multi-connection tricks (domain sharding) counterproductive.

The trap: assuming more connections are always better for parallelism — under HTTP/2, extra connections mostly just add redundant handshake and congestion-control overhead.

## Self-Assessment

- [ ] I can state, precisely, at which layer each HTTP version still has head-of-line blocking.
- [ ] I can explain why 0-RTT is safe for some requests and unsafe for others.
- [ ] I can say where TLS commonly terminates in a production stack and what that implies for the rest of the path.
- [ ] I can say which status codes a client should retry, and why a 504 is not proof the work wasn't done.
- [ ] I can explain how QUIC connection migration works and what a load balancer must do to support it.

## Links

- **Builds on:** [2.2 TCP vs UDP](02-tcp-vs-udp.md)
- **Deeper in:** [5.3 Load balancer](../phase-05-building-blocks/03-load-balancer.md), [5.7 CDN](../phase-05-building-blocks/07-cdn.md)
- **Next:** [2.4 Forward and reverse proxies](04-forward-and-reverse-proxies.md)
