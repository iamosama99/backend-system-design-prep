# 8.3 Real-Time Communication

## Quick Reference

| | |
|---|---|
| Polling | Short polling asks on a timer: simple and stateless, but slow and wasteful. Long polling holds each request until there's data or a timeout: near real-time over plain HTTP |
| Server-sent events (SSE) | One long HTTP response streaming events from server to client. One-way, auto-reconnects with `Last-Event-ID`. The default for server-to-client updates |
| WebSockets | A full-duplex connection upgraded from HTTP. For two-way, frequent, low-latency messages: chat, games, collaborative editing |
| Webhooks | Server-to-server: your server POSTs an event to a URL the customer registered. Needs signatures, retries and idempotent receivers |
| Biggest traps | WebSockets for one-way updates where SSE is simpler; connection state in app servers with no plan for reconnects; webhooks without signature checks or retries |

## What Is This?

HTTP's basic model is request and response: the client asks, the server answers. Real-time features need the opposite as well: the server telling the client that something happened (a new message, a price change, a job finished) without being asked.

There are five common ways to do it, and this page looks at them from the server's side, where the costs are:

1. **Short polling:** the client asks repeatedly on a timer.
2. **Long polling:** the client asks, and the server doesn't answer until it has something.
3. **Server-sent events (SSE):** the server keeps one HTTP response open and writes events into it.
4. **WebSockets:** the connection is upgraded to a two-way channel where either side can send at any time.
5. **Webhooks:** for server-to-server notification, the provider makes an HTTP request to the receiver's server when an event happens.

The first four are for clients (browsers, apps) that can't receive incoming connections. Webhooks are for other servers that can.

## Why Does It Exist?

Clients behind NAT, firewalls and mobile networks can't accept incoming connections, so the server can't simply call them. Everything server-to-client has to ride on a connection the client opened. The question is how long that connection stays open and who gets to speak on it.

The choice matters because it decides what the server pays:

- **Polling** costs requests: 1 million clients polling every 5 seconds is 200,000 requests per second, almost all returning "nothing new".
- **Persistent connections** (long polling, SSE, WebSockets) cost connections: 1 million users online means 1 million open sockets held somewhere, each with memory, a file descriptor and state, and each needing a plan for when it drops.

Webhooks exist because the alternative for integrations, every customer polling your API for changes, is the same waste at the API level, and slower.

**Check yourself:** A dashboard shows a build's status, which changes about three times over ten minutes. What does short polling every 2 seconds cost per viewer, and what would SSE cost instead?

## How It Works

### Short polling

```
GET /jobs/91        → {"status": "running"}
(2 seconds later)
GET /jobs/91        → {"status": "running"}
(2 seconds later)
GET /jobs/91        → {"status": "done"}
```

Each request is an ordinary, stateless HTTP request that any server can answer. Latency is up to one interval; cost is one request per client per interval regardless of whether anything changed. It's the right choice when updates are rare, a few seconds of delay is fine, and the number of clients is modest. Cheap responses help: `ETag` plus `If-None-Match` lets the server return `304 Not Modified` with no body.

### Long polling

The client sends a request; the server holds it open until there's new data or a timeout (often 20–30 seconds, below proxy timeouts), then responds. The client immediately sends the next request, passing the last position it saw so nothing is missed between requests.

```
GET /messages?after=1042        (held ~ until a message arrives)
→ 200 [{id: 1043, ...}]
GET /messages?after=1043        (held; nothing for 25 s)
→ 204 No Content                (timeout; client asks again)
```

Delivery is near-instant, and it works anywhere HTTP works. But every message costs a full request and response with headers, a burst of messages arrives one round trip at a time, and the server holds one open request per waiting client, which ties up a thread in thread-per-request servers (2.7). It was the standard before SSE and WebSockets were widely supported, and it's still used as a fallback and in APIs (SQS long polling for consumers, for example, 5.11).

### Server-sent events (SSE)

The client makes one ordinary GET; the server responds with `Content-Type: text/event-stream` and never finishes the response. It writes events as lines of text:

```
id: 1043
event: message
data: {"from": "ana", "text": "hi"}

id: 1044
event: typing
data: {"from": "ben"}

```

The browser's `EventSource` API parses events and, crucially, **reconnects automatically** when the connection drops, sending the last `id` it received as a `Last-Event-ID` header. The server resumes from there, so nothing is missed. The server can set the reconnect delay with a `retry:` line.

```typescript
import express from "express";

const app = express();

app.get("/streams/orders/:orderId", async (req, res) => {
  const { orderId } = req.params;
  if (!(await canView(req.user, orderId))) return res.sendStatus(404);

  res.set({
    "Content-Type": "text/event-stream",
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no", // stop nginx-style proxies from buffering the stream
  });
  res.flushHeaders();

  type Ev = { seq: number; type: string; data: unknown };
  const lastSeen = Number(req.header("Last-Event-ID") ?? 0);
  let sentUpTo = lastSeen;
  const send = (e: Ev) => {
    if (e.seq <= sentUpTo) return; // replay and live overlap: dedupe by seq
    sentUpTo = e.seq;
    res.write(`id: ${e.seq}\nevent: ${e.type}\ndata: ${JSON.stringify(e.data)}\n\n`);
  };

  // 1. Subscribe first, buffering live events, so nothing published during the replay is missed.
  //    Pub-sub means any server can serve this connection.
  const buffered: Ev[] = [];
  let replaying = true;
  const unsubscribe = pubsub.subscribe(`order:${orderId}`, (e: Ev) => (replaying ? buffered.push(e) : send(e)));

  // 2. Then replay anything missed while disconnected, from durable storage, not from memory.
  for (const e of await eventStore.since(orderId, lastSeen)) send(e);

  // 3. Drain the buffer and go live; send() drops whatever the replay already covered.
  for (const e of buffered) send(e);
  replaying = false;

  // 4. A comment line every 15 s keeps proxies and load balancers from closing an idle connection.
  const heartbeat = setInterval(() => res.write(": ping\n\n"), 15_000);

  req.on("close", () => {
    clearInterval(heartbeat);
    unsubscribe();
  });
});
```

The order matters: subscribe first, then replay, dedupe by seq. Replaying first would miss any event published between the end of the replay and the start of the subscription. This relies on `seq` increasing per order.

SSE's strengths: it's plain HTTP, so it passes through proxies, load balancers, authentication middleware and HTTP/2 multiplexing unchanged; reconnection and resume are built into the browser; and it's simple to implement. Its limits: it's one-way (the client sends anything else with normal HTTP requests), text only, and the browser `EventSource` can only make GET requests without custom headers, so authentication uses cookies or a short-lived token in the URL. Over HTTP/1.1, browsers allow about 6 connections per origin, which SSE streams can use up when a user opens several tabs; HTTP/2 removes that limit by multiplexing. LLM token streaming is a common modern use (5.20).

### WebSockets

The client sends an HTTP request asking to upgrade the connection:

```
GET /ws HTTP/1.1
Upgrade: websocket
Connection: Upgrade
Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==
```

The server answers `101 Switching Protocols`, and from then on the TCP connection carries WebSocket frames, text or binary, in both directions, with a few bytes of framing per message instead of HTTP headers.

What it gives: true two-way, low-overhead messaging, suited to chat, multiplayer games, collaborative editing and anything where the client sends frequent messages too.

What it leaves to you:

- **Reconnection.** The browser API doesn't reconnect. Your client must detect the drop, reconnect with backoff and jitter, and resume.
- **Resume.** There's no `Last-Event-ID`; you design your own sequence numbers and replay.
- **Liveness.** The server sends protocol ping frames and closes connections that don't answer with a pong; otherwise a dead connection (a phone that walked into a tunnel) looks open for minutes. Browser JavaScript can't send protocol pings, so a client that wants to detect a dead server needs an app-level heartbeat message.
- **Authentication and origin.** The browser `WebSocket` API can't set an `Authorization` header. Authenticate with a cookie, a short-lived single-use ticket in the URL (fetched over a normal authenticated request), or a token in the first message, accepting nothing else until it's verified. Browsers send cookies on cross-site upgrade requests, so check the `Origin` header against an allowlist; otherwise any website can open a connection as the logged-in user (cross-site WebSocket hijacking). Long-lived connections also outlive tokens: re-check or close when the session expires.
- **A message protocol.** WebSockets carry raw frames; you define message types, acknowledgments, errors and versioning.
- **Infrastructure fit.** Proxies and load balancers must support the upgrade, and HTTP-level middleware (auth, rate limiting, logging) sees only the initial request.

### Comparison

| | Short polling | Long polling | SSE | WebSockets |
|---|---|---|---|---|
| Direction | Client pulls | Client pulls, server answers when ready | Server to client | Both ways |
| Latency | Up to the interval | Near-instant | Near-instant | Near-instant |
| Server cost | A request per client per interval | An open request per client, plus a request per message | An open connection per client | An open connection per client |
| Reconnect and resume | Not needed | Client sends its position | Built in (`Last-Event-ID`) | You build it |
| Works through proxies and HTTP tooling | Yes | Yes | Yes (disable buffering) | Needs upgrade support |
| Best for | Rare updates, few clients | Fallback; simple near-real-time | Notifications, feeds, dashboards, progress, LLM streaming | Chat, games, collaborative editing, high-frequency two-way |

The default question: **does the client need to send frequent messages on the same channel?** If not, SSE (or even polling) is simpler than WebSockets, and the client's occasional actions go over normal HTTP requests.

### What persistent connections cost

A request-response server is stateless between requests: any server can take any request, and a deploy just stops sending new requests to old servers. A server holding a million open connections is different:

- **Memory and file descriptors.** Each connection holds a socket (a file descriptor, so the process's descriptor limit must be raised far above the common default of 1,024), kernel send and receive buffers, TLS state, and application state (subscriptions, user identity). Budget tens of KB per connection; a well-tuned event-loop server (2.7) can hold hundreds of thousands of mostly idle connections, but not on a thread-per-connection design.
- **Heartbeats.** Load balancers, NATs and proxies close connections that look idle (AWS ALB's default idle timeout is 60 seconds). Send a heartbeat more often than the shortest idle timeout on the path.
- **Uneven load.** Load balancers balance new connections, not existing ones. After a scale-out, new servers sit empty while old ones stay full, until connections churn. Some systems ask a fraction of clients on overloaded servers to reconnect.
- **Deploys.** Restarting a server drops every connection on it. Drain gradually: stop accepting new connections, tell clients to reconnect elsewhere (a close message, or just closing them in batches), and wait.
- **Slow consumers.** A client on a poor network reads more slowly than messages are published. Its socket's outbound buffer grows (the `ws` library reports it as `bufferedAmount`), and thousands of such clients exhaust memory. Bound each connection's outbound queue; when it's full, drop or coalesce messages that newer ones supersede (typing indicators, positions, counters), or close the connection and let the client resume from its sequence number. This is backpressure (8.7) applied per connection.
- **Reconnect storms.** If a server with 100,000 connections dies, or a network blip drops everyone, all those clients reconnect at once and hit authentication, the connection registry and the replay store together. Clients must reconnect with exponential backoff and **jitter** (8.6), and the server should be able to shed reconnections (8.7).

### Scaling WebSockets (and SSE)

The core design is to keep connections in a dedicated tier that holds sockets and nothing else, and keep everything that matters out of it:

```mermaid
graph LR
  C1[Client A] --> LB[Load balancer]
  C2[Client B] --> LB
  LB --> G1[Connection server 1]
  LB --> G2[Connection server 2]
  G1 -.register A to G1.-> REG[(Connection registry: Redis)]
  G2 -.register B to G2.-> REG
  G1 --> APP[Stateless app services]
  APP --> DB[(Durable message store)]
  APP --> PS[[Pub-sub: Redis or Kafka]]
  PS --> G1
  PS --> G2
```

1. **Connection servers** terminate WebSockets or SSE, authenticate, and track which users and channels each local connection is subscribed to. They don't own any data.
2. **App services** handle the logic (store a chat message, update a document) over normal request paths, and write the durable record first.
3. **Fan-out** goes through pub-sub (5.12): the app publishes "new message in conversation 42"; every connection server subscribed to that channel receives it and writes it to its local sockets. Alternatively, a **connection registry** maps user ID to connection server, so a message for one user is routed to exactly the right server.
4. **On reconnect**, the client lands on any connection server and sends its last sequence number. The server subscribes first, then replays what was missed **from the durable store**, deduping by seq. The connection server holds nothing that can't be rebuilt.

That last point is the difference between a system that survives server restarts and one that loses messages: if the only copy of "messages not yet delivered to Ana" is in the memory of the server Ana was connected to, a deploy loses them. Sticky sessions aren't needed for WebSockets after the upgrade (the connection itself is pinned), and shouldn't be relied on to route reconnects back to "their" server. 10.6 covers fan-out to millions of connections in depth.

### Webhooks

When something happens in your system that a customer's server cares about (a payment succeeded, a build finished), you POST a JSON event to a URL they registered:

```
POST https://customer.example.com/hooks/payments
Content-Type: application/json
Webhook-Id: evt_7Kd92
Webhook-Timestamp: 1765880000
Webhook-Signature: v1,K5oZfzN95Z9UVu1EsfQmfVNQhnkZ2pj9o9NDN/H/pI4=

{"id": "evt_7Kd92", "type": "payment.succeeded", "created": 1765880000, "data": {"payment_id": "pay_31"}}
```

Three things make webhooks work in production.

**Signatures**, so the receiver knows the request came from you and wasn't altered. The sender computes an HMAC-SHA256 over the timestamp and the raw body, using a secret shared with that customer, and sends it in a header (Stripe's `Stripe-Signature`, GitHub's `X-Hub-Signature-256`, or the Standard Webhooks headers above). The receiver recomputes and compares. The timestamp is part of the signed content, and the receiver rejects requests older than a few minutes (Stripe's libraries default to 5), which stops an attacker replaying a captured request later.

```typescript
import { createHmac, timingSafeEqual } from "node:crypto";

const TOLERANCE_SECONDS = 300;

function verifyWebhook(rawBody: Buffer, headers: Record<string, string>, secret: string): boolean {
  const id = headers["webhook-id"];
  const signatures = headers["webhook-signature"];
  const timestamp = Number(headers["webhook-timestamp"]);
  if (!id || !signatures || !Number.isFinite(timestamp)) return false;
  if (Math.abs(Date.now() / 1000 - timestamp) > TOLERANCE_SECONDS) return false; // replay protection

  // Sign the raw bytes as received. Re-serializing parsed JSON changes whitespace and key order.
  const expected = createHmac("sha256", secret).update(`${id}.${timestamp}.${rawBody}`).digest();

  // The header can carry several signatures during secret rotation: accept any valid one.
  return signatures.split(" ").some((sig) => {
    const [, value] = sig.split(",");
    const given = Buffer.from(value ?? "", "base64");
    return given.length === expected.length && timingSafeEqual(given, expected); // constant-time compare
  });
}
```

**Retries.** The receiver's server will sometimes be down, slow or returning errors. The sender treats any non-2xx response or timeout as a failure and retries with exponential backoff over hours or days (Stripe retries for up to three days). Deliveries go through a queue (5.11), with a per-endpoint delivery log customers can inspect and replay from, and endpoints that fail for days are disabled with a notification. One slow customer endpoint must not hold up deliveries to others, so isolate delivery per endpoint (8.6 bulkheads).

**Safe delivery.** The customer chooses the URL, so the delivery workers make HTTP requests to arbitrary addresses from inside your network. A customer who registers `http://169.254.169.254/...` (the cloud metadata endpoint) or an internal admin host can read the responses through the delivery log: server-side request forgery (SSRF). Resolve the hostname and reject private, loopback and link-local addresses at delivery time, not only at registration, because DNS can change in between. Don't follow redirects, send traffic out through an egress proxy from an isolated network, and don't show full response bodies.

**Idempotent receivers.** Retries mean duplicates: the receiver processed an event but its 200 was lost, so the sender sends it again. Receivers deduplicate by event ID (7.6), recording it in the same transaction as the effect. Receivers should also acknowledge fast (return 200 after storing the event) and process asynchronously, so slow processing doesn't trigger timeouts and retries. Webhooks aren't ordered either: `payment.refunded` can arrive before `payment.succeeded` after a retry. Receivers that care about order check a version or timestamp, or treat the webhook as a nudge and fetch the current state from the API.

**Check yourself:** A connection server holding 80,000 WebSocket connections is restarted during a deploy. Walk through what each client does, and what makes sure no chat message is lost.

## Trade-offs

- **Polling vs push:** polling is stateless and trivial to scale, but wastes requests and adds latency up to the interval. Push delivers instantly, but every connected client costs a held connection and the system must handle reconnects.
- **SSE vs WebSockets:** SSE is plain HTTP with built-in reconnect and resume, and works with existing HTTP infrastructure; it's one-way and text-only. WebSockets are two-way and binary-capable, with lower per-message overhead, but you build reconnection, resume, heartbeats and a message protocol yourself. Choose WebSockets when the client sends frequently on the same channel.
- **Subscription pub-sub vs connection registry:** with subscription pub-sub, each connection server subscribes to the channels its clients are in, and every subscribed server receives each event. It's simple and suits channels with many subscribers (a live sports score). For per-user delivery it means millions of tiny channels with constant subscribe and unsubscribe traffic. A registry routes each message to the one server holding the user, at the cost of keeping the registry correct as connections come and go.
- **Webhooks vs polling for integrations:** webhooks deliver promptly and save the customer from polling, but require signatures, retries, delivery logs and customers with a reachable, idempotent endpoint. Many providers offer both: webhooks as the trigger, plus a list endpoint (`GET /events?after=`) for catching up after an outage.
- **Webhook payload: full data vs thin notification:** full payloads save a round trip but can be stale or out of order by the time they're processed; thin "something changed, fetch it" notifications always lead to current data, at the cost of an extra API call.

## Numbers to Know

- 1 million clients polling every 5 seconds: 200,000 requests per second.
- Long-poll hold time: 20–30 seconds, under typical 30–60 second proxy timeouts.
- AWS ALB default idle timeout: 60 seconds. Heartbeat every 15–30 seconds.
- Browser HTTP/1.1 limit: about 6 connections per origin (shared by SSE streams across tabs); HTTP/2 multiplexes many streams over one.
- Per connection: one file descriptor plus tens of KB of kernel and application memory; a tuned event-loop server holds hundreds of thousands of idle connections.
- Webhook signature tolerance: about 5 minutes. Retry horizon: hours to days (Stripe: up to 3 days).

## Gotchas

- **WebSockets for one-way updates where SSE is simpler.** Notifications, dashboards and progress bars only need server-to-client. SSE gives reconnection and resume for free and passes through HTTP infrastructure; client actions go over normal requests.
- **Connection state in app servers with no plan for reconnects.** Connections drop on every deploy, network change and server failure. Keep connection servers stateless apart from sockets, give every event a sequence number, and on reconnect subscribe first, then replay from a durable store, deduping by seq.
- **Webhooks without signature checks or retries.** Without signatures, anyone who learns the URL can forge events ("payment succeeded"). Without retries, every blip on the receiver's side loses events. Sign with HMAC over timestamp and raw body, verify in constant time, and retry with backoff for days.
- **No heartbeats,** so load balancers silently close idle connections and servers keep dead ones open.
- **Reconnecting without jitter,** so every client hammers the servers at the same instant after an outage.
- **Webhook receivers that do slow work before returning 200,** causing timeouts, retries and duplicate processing.
- **Verifying signatures over re-serialized JSON** instead of the raw body, so valid requests fail verification.
- **Assuming webhooks arrive in order.**
- **Delivering webhooks to any URL a customer registers,** letting them reach internal hosts and the cloud metadata endpoint (SSRF).

**Check yourself:** You receive `subscription.cancelled` and then, ten seconds later, a retried `subscription.renewed` for the same subscription. What should your receiver do, and how does it know?

## Interview Questions

**Q (High): How would you push live updates to users? Compare the options.**

Answer: Start with what flows where. If the server only pushes (notifications, order status, dashboards, streamed LLM output), use SSE: one long HTTP response, automatic reconnect with `Last-Event-ID` for resume, works through standard proxies and auth. If the client also sends frequent messages on the same channel (chat with typing indicators, games, collaborative editing), use WebSockets, and build reconnect, resume, heartbeats and a message protocol. If updates are rare and a few seconds of delay is fine, short polling is simplest. Long polling is a fallback where streaming isn't possible. For server-to-server notification, webhooks.

The trap: WebSockets for one-way updates where SSE is simpler.

**Q (High): How do you scale WebSockets to millions of concurrent connections?**

Answer: A dedicated connection tier of event-loop servers that only hold sockets, authenticate, and track local subscriptions, behind an L4 or L7 load balancer that supports upgrades. App logic runs in stateless services that write to a durable store first, then publish to pub-sub (Redis or Kafka); connection servers subscribed to the relevant channels push to their local sockets, or a registry routes per-user messages to the right server. Each server holds hundreds of thousands of connections with raised descriptor limits and heartbeats. Clients reconnect to any server with backoff and jitter and resume from their last sequence number, replayed from the durable store. Deploys drain gradually, and the system sheds reconnections during storms.

The trap: connection state in app servers with no plan for reconnects, so a restart loses messages.

**Q (High): How do you design webhooks so customers can trust and rely on them?**

Answer: Sign every request: HMAC-SHA256 over an event ID, a timestamp and the raw body, with a per-customer secret, sent in a header; receivers verify in constant time and reject timestamps older than about 5 minutes to stop replays. Support multiple active secrets for rotation. Because customers choose the URLs, block deliveries to private and metadata addresses (checked at delivery time) and send through an egress proxy. Deliver through a queue with retries and exponential backoff over a few days, per-endpoint isolation so one slow customer doesn't delay others, a delivery log with manual replay, and automatic disabling with notification after persistent failure. Document that delivery is at-least-once and unordered: receivers deduplicate on event ID and return 200 quickly before processing. Offer an events list endpoint to catch up.

The trap: webhooks without signature checks or retries.

**Q (High): A user's WebSocket connection drops for 30 seconds in a tunnel. How do they get the messages they missed?**

Answer: Every message is written to a durable store with a per-conversation (or per-user) sequence number before it's pushed. The client tracks the highest sequence it has processed. On reconnect, to any server, it sends that number. The server subscribes to live events first, buffering them, then replays everything after that number from the store, then drains the buffer, deduping by seq so the overlap isn't delivered twice. The connection server's memory is never the only copy.

The trap: relying on the connection server's memory or on sticky sessions to get the user back to "their" server.

**Q (Medium): What does a persistent connection cost a server compared to a request?**

Answer: A request uses resources for milliseconds; a connection uses them for as long as the user is online. Each one holds a file descriptor (so raise the limit well above 1,024), kernel socket buffers, TLS state and application state, roughly tens of KB, which is fine on event-loop servers but not thread-per-connection ones. Connections need heartbeats to survive idle timeouts on load balancers and NATs, make load uneven because balancers place only new connections, make deploys disruptive because restarting drops them, and create reconnect storms when many drop at once.

The trap: sizing connection servers by requests per second rather than by concurrent connections and memory.

**Q (Medium): You're the receiver of a payment provider's webhooks. How do you handle them?**

Answer: Read the raw body, verify the signature and timestamp, and reject failures with 400 before parsing. Insert the event ID into a dedup table with a unique constraint, store the event, and return 200 immediately; process asynchronously from a queue. Processing is idempotent on the event ID. Don't assume order: check the object's version or timestamp, or treat the webhook as a trigger and fetch the current state from the provider's API. Run a periodic reconciliation against the provider's events list in case deliveries were missed.

The trap: doing the business work before responding, so slow processing causes timeouts, retries and duplicates.

**Q (Medium): When is long polling still a reasonable choice?**

Answer: When you need near-real-time delivery over infrastructure that can't hold streaming responses (some corporate proxies buffer them), as a fallback for clients where SSE or WebSockets fail, and for consumer APIs where the client pulls batches (SQS consumers use long polling to avoid empty receives). It costs a full request per batch of messages and an open request per waiting client, so it's a fallback, not a first choice, for browser push.

The trap: implementing long polling without passing the client's last position, so messages that arrive between two polls are lost.

**Q (Low): Why do SSE streams sometimes arrive in one burst instead of event by event?**

Answer: Something on the path is buffering the response: a reverse proxy (nginx buffers proxied responses by default), a compression middleware waiting for a full block, or a CDN. The fix is to disable buffering for the stream (`X-Accel-Buffering: no` for nginx, or proxy configuration), skip compression on `text/event-stream`, flush after each event, and route streams around caching layers.

The trap: blaming the client or the network, when the proxy is holding the events.

**Q (Low): How do you load balance long-lived connections evenly?**

Answer: Load balancers only choose a server when a connection opens, so a server that came up after a scale-out gets only new connections while the old ones stay full. Use least-connections balancing for new connections, cap connections per server, and rebalance by asking a fraction of clients on overloaded servers to reconnect (with jitter) so the balancer spreads them. Connection lifetimes can also be capped (reconnect every few hours) so load evens out naturally.

The trap: assuming that adding servers immediately relieves the overloaded ones.

## Self-Assessment

- [ ] Compare short polling, long polling, SSE and WebSockets on direction, latency, cost and reconnection.
- [ ] Pick the right mechanism for a given feature and justify it.
- [ ] Implement an SSE endpoint that resumes from `Last-Event-ID`.
- [ ] Design a connection tier with pub-sub fan-out and replay from a durable store.
- [ ] Explain what persistent connections cost and how to handle deploys and reconnect storms.
- [ ] Design webhooks with signatures, replay protection, retries and idempotent receivers.

## Links

- **Builds on:** [2.3 HTTP versions and TLS](../phase-02-fundamentals/03-http-versions-and-tls.md), [5.12 Pub-sub and Kafka](../phase-05-building-blocks/12-pub-sub-and-kafka.md)
- **Deeper in:** [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md)
- **Used in:** [11.6 WhatsApp](../phase-11-design-problems/06-whatsapp.md), [11.10 Dropbox](../phase-11-design-problems/10-dropbox.md), [11.20 Live comments](../phase-11-design-problems/20-live-comments.md), [11.21 Google Docs](../phase-11-design-problems/21-google-docs.md), [11.24 Payment system](../phase-11-design-problems/24-payment-system.md), [11.33 ChatGPT](../phase-11-design-problems/33-chatgpt.md), [11.35 AI code assistant](../phase-11-design-problems/35-ai-code-assistant.md)
- **Next:** [8.4 Monolith vs microservices](04-monolith-vs-microservices.md)
