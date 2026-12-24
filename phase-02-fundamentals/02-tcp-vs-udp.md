# 2.2 TCP vs UDP

## Quick Reference

| | |
|---|---|
| TCP | Connection-oriented, reliable, ordered, flow/congestion controlled. Costs a handshake. |
| UDP | Connectionless, no delivery or ordering guarantees, no handshake. App builds reliability if it needs any. |
| Use TCP for | Anything where losing or reordering data breaks correctness: HTTP, databases, file transfer |
| Use UDP for | Latency-sensitive streams that tolerate loss, or where the app builds its own reliability: DNS, voice/video calls, games, QUIC |

## What Is This?

TCP and UDP are the two transport-layer protocols almost everything is built on. TCP gives you a reliable, ordered, two-way byte stream and handles the retransmission and flow control for you. UDP gives you a bare datagram: fire a packet at a destination, with no guarantee it arrives, arrives once, or arrives in order. Everything built on top — HTTP, gRPC, DNS, QUIC, RTP for media — picks one of these (or, for QUIC, reimplements TCP-like guarantees over UDP) based on what it actually needs.

## Why Does It Exist?

Not every application wants the same guarantees, and guarantees aren't free. TCP's reliability and ordering come from retransmission, acknowledgements, and buffering — which cost time. An application that would rather drop a stale video frame than wait for a retransmitted one has no use for that cost. UDP exists so an application can opt out of guarantees it doesn't need and build exactly the reliability it does need, no more.

**Check yourself:** Name one thing TCP guarantees that a live video call would actively not want.

## How It Works

### Connection setup

TCP requires a three-way handshake (SYN, SYN-ACK, ACK) before any data moves — this is why TCP has a per-connection setup cost. UDP has no handshake: the first packet sent is the first data the receiver gets. This is the single biggest reason UDP is lower-latency for a one-off exchange: DNS queries, for instance, are a single UDP request-response with no connection to set up or tear down (falling back to TCP only for large responses).

### Reliability and ordering

TCP numbers every byte, acknowledges receipt, and retransmits anything not acknowledged in time. It also buffers out-of-order packets and only hands data to the application in order. UDP does none of this — a dropped packet is just gone, and packets can arrive out of order with no built-in way to detect it. If an application needs reliability over UDP, it implements its own (sequence numbers, acks, retransmission) — which is exactly what QUIC does.

### Head-of-line blocking

Because TCP delivers bytes strictly in order, if packet 5 of 10 is lost, packets 6–10 sit in the receive buffer unusable until packet 5 is retransmitted and arrives — even though 6–10 already arrived fine. This is TCP head-of-line (HOL) blocking, and it's a per-connection problem: one lost packet stalls everything else sharing that connection. UDP has no such blocking, because there's no in-order delivery promise to maintain in the first place — each datagram is independent.

```mermaid
sequenceDiagram
  participant S as Sender
  participant R as Receiver
  S->>R: Packet 1 (ok)
  S--xR: Packet 2 (lost)
  S->>R: Packet 3 (arrives, but held)
  S->>R: Packet 4 (arrives, but held)
  Note over R: Packets 3,4 blocked waiting for 2
  S->>R: Packet 2 (retransmitted)
  Note over R: Now 2,3,4 delivered to app in order
```

### Flow and congestion control

TCP's flow control stops a fast sender from overwhelming a slow receiver (the receiver advertises a window of how much it can buffer). Congestion control stops a sender from overwhelming the *network* — TCP starts with a small congestion window and increases it as acknowledgements confirm packets are getting through, backing off sharply on loss (which it interprets as a congestion signal). UDP has neither: an application can blast packets at any rate, which is powerful but means a UDP application that doesn't rate-limit itself can flood a network or get most of its own packets dropped.

### Where UDP fits

- **DNS**: single-packet request/response, no need for a connection.
- **Voice and video calls**: a late or lost frame is worse to wait for than to skip — real-time media favors UDP with application-level handling of loss (e.g. interpolating a missing frame).
- **Games**: similar — a stale position update isn't worth retransmitting once a newer one exists.
- **QUIC**: runs over UDP but reimplements reliability, ordering (per-stream, not per-connection — avoiding TCP's HOL blocking), and congestion control at the application/library layer, while also folding in encryption setup. HTTP/3 is HTTP over QUIC. See 2.3.

### Connection costs at scale

TCP connections aren't free to hold open: each one consumes a file descriptor and kernel memory on both ends, so a server holding many connections can hit file-descriptor or memory limits. Opening and closing them quickly has a second cost, on the side that *opens* them. Each outgoing connection takes a local ephemeral port, and whichever side closes first keeps the connection in `TIME_WAIT` (60 seconds on Linux) so delayed packets from it can't be mistaken for a new connection. A client, or a proxy or service calling an upstream, that churns short-lived connections to the same destination IP and port can run out of ports. A server accepting connections on one listening port doesn't use up ephemeral ports this way. This is one reason connection pooling and keep-alive matter (2.7) — reusing TCP connections avoids repeatedly paying the handshake cost and avoids `TIME_WAIT` exhaustion from opening and closing connections rapidly.

**Check yourself:** Why doesn't a lost UDP packet stall delivery of the packets after it, the way a lost TCP packet does?

## Trade-offs

| | TCP | UDP |
|---|---|---|
| Setup cost | One handshake round trip | None |
| Guarantees | Ordered, reliable, flow/congestion controlled | None — app's responsibility |
| Head-of-line blocking | Yes, per connection | No |
| Best for | Correctness-sensitive, not latency-critical-at-any-cost | Latency-sensitive, loss-tolerant, or custom reliability (QUIC) |

Choosing UDP doesn't mean giving up reliability — it means building exactly the reliability needed instead of paying for TCP's one-size-fits-all version.

## Numbers to Know

- TCP handshake: 1 round trip before data flows.
- `TIME_WAIT` duration: 60 seconds on Linux (fixed); other operating systems differ.
- Ephemeral ports: about 28,000 by default on Linux (32768–60999), and the limit applies per destination IP and port. Spreading calls over more destination IPs, or more source IPs, raises it.

## Gotchas

- "UDP is always faster" — true for setup latency, not necessarily for actual data delivery once an application rebuilds reliability on top of it. QUIC runs in user space and costs more CPU per byte than kernel TCP with hardware offloads, and some networks throttle or block UDP, so clients need a TCP fallback.
- Forgetting that QUIC runs over UDP — "HTTP/3 doesn't use UDP" is a common and wrong assumption.
- Ignoring connection costs at scale: treating TCP connections as free, then hitting port exhaustion or `TIME_WAIT` buildup under high connection churn.

**Check yourself:** If someone says "we switched to UDP for speed," what follow-up question checks whether that trade-off was made correctly?

## Interview Questions

**Q (High): When would you choose UDP over TCP, and why?**

Answer: When the application can tolerate loss or reordering better than it can tolerate the latency of TCP's guarantees — real-time video/voice, gaming state updates, or DNS's single request-response exchange. The app either doesn't need reliability (a stale frame is useless anyway) or builds exactly the reliability it needs itself, as QUIC does. TCP is the default otherwise, because most applications (HTTP APIs, databases, file transfer) need ordered, reliable delivery and would have to reimplement it badly if they didn't have it from the transport layer.

The trap: answering "UDP is faster" without explaining what guarantee is being traded away to get that speed.

**Q (Medium): What is TCP head-of-line blocking, and why doesn't UDP have it?**

Answer: TCP must deliver bytes to the application in order, so a lost packet stalls delivery of every packet after it in that connection, even ones that already arrived, until the lost one is retransmitted. UDP has no in-order delivery guarantee at all, so there's nothing to block on — each datagram is handed to the application independently, in whatever order it arrives.

The trap: concluding that an app built on UDP gets ordered delivery without head-of-line blocking for free. UDP avoids the blocking only because it orders nothing. An app that needs ordering must rebuild it, and if it puts everything on one sequence it brings back the same blocking. QUIC avoids it by ordering each stream separately.

**Q (Medium): You expose a public UDP endpoint. What abuse does that open up that a TCP endpoint is mostly protected against?**

Answer: Source-address spoofing, used for reflection and amplification attacks. With TCP, the server's SYN-ACK goes to the claimed source address, and no application data flows until that address answers with the final ACK, so a forged source gets nowhere. UDP has no handshake: an attacker sends small requests with the victim's IP forged as the source, and your server sends larger replies to the victim. Open DNS resolvers and NTP servers have been used this way to flood targets. Defences: don't send much more than you received until the client has proved its address (QUIC caps a server at three times the bytes received before the address is validated, and can demand a retry token), rate-limit per source, and turn off UDP services you don't need.

The trap: saying UDP is safe because there's no connection state to exhaust, so no SYN flood. The risk is not your server being overloaded but your server being used to flood someone else.

**Q (Medium): What's the difference between TCP's flow control and its congestion control?**

Answer: Flow control protects the receiver: the receiver advertises a window saying how much unacknowledged data it can buffer, and the sender never exceeds it, so a slow consumer isn't overrun. Congestion control protects the network: the sender keeps its own congestion window, grows it while acknowledgements arrive (slow start, then gradual increase) and cuts it when packets are lost or delayed, so many senders sharing a link don't collapse it. The effective sending rate is the smaller of the two windows. In design terms, congestion control is why a new TCP connection starts slow and why long-distance transfers on a lossy link can be far below the link's bandwidth.

The trap: using the two terms interchangeably. One is about the other end's buffer, the other about the shared network, and they fail in different ways.

**Q (Medium): A service that calls a downstream API opens a new TCP connection per request. At 5,000 requests per second it starts failing with "cannot assign requested address". Why?**

Answer: Ephemeral port exhaustion caused by TIME_WAIT. The side that closes a TCP connection first keeps it in TIME_WAIT (60 seconds on Linux) so stray packets from the old connection can't be mistaken for a new one. Each of those sockets holds a local port toward the same destination. With roughly 28,000 ephemeral ports by default and 5,000 new connections per second, the client runs out in seconds. The fix is to stop churning connections: HTTP keep-alive and a connection pool, so a handful of long-lived connections carry all the requests. Widening the port range or tuning TIME_WAIT reuse only buys time.

The trap: ignoring connection setup cost at scale. Each new connection costs a handshake round trip and a port held for a minute afterwards, so "one connection per request" works in testing and falls over under real load.

**Q (Low): Does QUIC give up TCP's reliability guarantees to get UDP's speed?**

Answer: No — QUIC rebuilds reliability, ordering, and congestion control on top of UDP at the library/protocol level, rather than relying on the kernel's TCP implementation. It gets to choose how those guarantees work, notably per-stream ordering instead of per-connection ordering, which avoids TCP's head-of-line blocking while still being reliable.

The trap: assuming "runs over UDP" means "best-effort, unreliable" — QUIC is reliable, it's just not using the kernel's TCP state machine to get there.

## Self-Assessment

- [ ] I can explain head-of-line blocking and say precisely why UDP doesn't have it.
- [ ] I can name three real protocols/use cases that pick UDP and say what each is trading away.
- [ ] I can explain why a client churning connections runs out of ephemeral ports even when CPU and memory are idle.
- [ ] I can explain the difference between flow control and congestion control and why a new connection starts slow.
- [ ] I can explain why a UDP service can be abused for amplification and how QUIC limits it.

## Links

- **Builds on:** [2.1 What happens when you type a URL](01-what-happens-when-you-type-a-url.md)
- **Next:** [2.3 HTTP versions and TLS](03-http-versions-and-tls.md)
