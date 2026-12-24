# 10.6 Real-time Updates at Scale

## Quick Reference

| | |
|---|---|
| Gateway tier | Dedicated connection servers hold millions of WebSocket or SSE connections, authenticate on connect, send heartbeats, and keep no state that can't be rebuilt |
| Routing | To reach a user, look them up in a connection registry (user → gateway). To reach a room, gateways subscribe to the rooms their clients are in. Never broadcast everything to every gateway |
| Delivery and catch-up | Store first, then push, with a per-channel sequence number; clients acknowledge, deduplicate and fetch any gap. On reconnect the client sends its last sequence per channel; the server subscribes, then replays the gap from a durable store, or sends a snapshot if it's too large |
| Large rooms and presence | Fan out hierarchically (one copy per gateway, then local sockets), batch and sample high-rate streams, and send presence only to people who are looking |
| Biggest traps | Broadcasting every message to every gateway; no catch-up after a reconnect, so messages are lost; every client reconnecting at once after a deploy |

## What Is This?

8.3 covered the protocols for pushing data from server to client (long polling, SSE, WebSockets) and the basics of scaling them. This page is about the system behind them when there are millions of open connections: chat (11.6), live location tracking (11.13, 11.14), live comments on streams (11.20), collaborative editing (11.21), live auction bids (11.27) and market data (11.28).

The questions it answers:

- Which server holds which user's connection, and how does a message produced anywhere in the system reach that exact server?
- How does one event reach a million viewers without a million separate deliveries through the core?
- What happens to messages sent while a user's connection was down?
- How does the system survive every client reconnecting at the same moment?

## Why Does It Exist?

Request-response systems scale by being stateless: any server handles any request. Real-time systems can't be fully stateless, because **a connection is state**: user 42's socket is open on one particular server, and only that server can write to it.

That creates problems request-response systems don't have:

- **Addressing:** the service that produces an event (a new chat message, a price change) runs on some backend server, not the one holding the recipient's socket. It needs a way to find and reach the right connection server.
- **Fan-out:** one event may go to one user, to 50 group members, or to 2 million viewers of a live stream. Cost must not be "every event goes everywhere".
- **Connections drop all the time:** mobile networks switch, laptops sleep, servers restart for deploys. Every drop opens a window in which events are missed, unless the system is designed to fill it.
- **Reconnects are correlated:** when a gateway with 500,000 connections restarts, or a network blip affects a region, hundreds of thousands of clients reconnect within seconds, all at once, each authenticating and asking for what they missed.

Systems that work in a demo with one server and a hundred users fail on exactly these points at scale.

**Check yourself:** A chat backend has 200 gateway servers. For each new message, it publishes to one global channel that every gateway subscribes to, and each gateway checks whether the recipient is connected locally. At 500,000 messages per second, how many messages does each gateway receive, and how many does it actually use?

## How It Works

### The connection gateway tier

Separate the servers that **hold connections** from the servers that **run business logic**:

```mermaid
graph LR
  C1[Clients] --> LB[L4 / L7 load balancer]
  LB --> G1[Gateway 1<br/>~500k connections]
  LB --> G2[Gateway 2]
  LB --> G3[Gateway N]
  G1 <--> REG[(Connection registry<br/>user → gateway)]
  G1 <--> PS[[Pub-sub / routing layer]]
  G2 <--> PS
  G3 <--> PS
  PS <--> S[Backend services:<br/>chat, location, bids]
  S --> DB[(Durable message store<br/>with sequence numbers)]
  G1 -.->|catch-up reads| DB
```

**Gateways** (also called connection servers or edge servers) do a small set of things:

- Accept the connection and **authenticate it once**, on connect, with a short-lived token (9.1); check that the token is valid and re-check on expiry.
- **Register** the connection (user, device, gateway, connected-at) and **subscribe** to the channels the user is in.
- **Forward** messages arriving for local connections to their sockets, and forward client messages (sends, acks, typing indicators) to backend services.
- Run **heartbeats** and close dead connections.
- Hold no data that isn't also somewhere durable, so a gateway can die without losing anything except the connections themselves.

Keeping gateways simple means they're rarely redeployed (every deploy drops their connections), and a single gateway can hold hundreds of thousands of connections, because each idle connection costs only memory (kernel socket buffers plus a small per-connection object, often tens of KB) and a file descriptor, not CPU. Backend services stay stateless and deploy freely.

### Routing a message to the right connection

Three approaches, often combined:

**1. Broadcast to every gateway.** The producer publishes the event to a channel all gateways subscribe to; each gateway checks whether the recipient is connected locally and drops it otherwise. It's simple, and fine with a handful of gateways. At scale it fails: with G gateways, each event is delivered G times and used at most a few times. 200 gateways and 500,000 events per second means 100 million deliveries per second, with each gateway processing 500,000 events per second to use a tiny fraction of them. Gateway CPU and network go to filtering.

**2. Connection registry (for per-user delivery).** A registry maps each user (and device) to the gateway holding their connection: `conn:user42 → {device-a: gw-17, device-b: gw-03}`, typically in a sharded Redis, with an expiry **per device** refreshed by that device's heartbeats, so one lookup finds every device and a live phone can't keep a dead laptop's entry alive.

- On connect, the gateway writes an entry per device; on disconnect, it removes it (only if it still points at this gateway); the TTL cleans up after crashes.
- To deliver, the sending service looks up the user's gateways and sends the message to each one directly: over an RPC, or through a per-gateway queue or channel (`gw-17.inbox`) that only that gateway consumes.
- Each gateway receives only messages for its own connections.
- If there's no entry, the user is offline: the message is already stored durably; send a push notification instead.

The registry can be briefly wrong: a user reconnected to another gateway a moment ago, or a gateway died before cleaning up. That's acceptable because **delivery doesn't depend on the registry being right**: the message is stored first, and the client's catch-up on (re)connect fills any gap.

**3. Subscription-based pub-sub (for rooms and topics).** For channels with many members (a group chat, a live stream's comments, a stock symbol), gateways **subscribe only to channels that have at least one local member**. When the first local client joins room R, the gateway subscribes to `room:R`; when the last one leaves, it unsubscribes (reference counting). A published event reaches only the gateways that need it, each once.

```typescript
// Gateway: reference-counted channel subscriptions, plus direct per-user delivery via the registry.
const localSockets = new Map<string, Set<WebSocket>>(); // channel → local sockets
const GW_ID = process.env.GATEWAY_ID!;

async function onConnect(ws: WebSocket, user: { id: string; device: string }, rooms: string[]) {
  await registry.hset(`conn:${user.id}`, user.device, GW_ID);
  // Expire this device's field, not the whole hash (HEXPIRE, Redis 7.4+; on older versions store
  // "gateway|lastHeartbeat" and ignore stale fields on read). Refreshed by heartbeats.
  await registry.hexpire(`conn:${user.id}`, 90, [user.device]);
  for (const room of rooms) await join(ws, `room:${room}`);
}

async function join(ws: WebSocket, channel: string) {
  let set = localSockets.get(channel);
  if (!set) {
    set = new Set();
    localSockets.set(channel, set);
    await pubsub.subscribe(channel, (msg) => deliverLocal(channel, msg)); // first local member: subscribe once
  }
  set.add(ws);
}

async function leave(ws: WebSocket, channel: string) {
  const set = localSockets.get(channel);
  if (!set) return;
  set.delete(ws);
  if (set.size === 0) {
    localSockets.delete(channel);
    await pubsub.unsubscribe(channel); // last local member gone: stop receiving it
  }
}

function deliverLocal(channel: string, msg: string) {
  for (const ws of localSockets.get(channel) ?? []) {
    if (ws.bufferedAmount < 1_000_000) ws.send(msg); // slow client: skip and let it catch up later
  }
}
```

In practice: per-user events (direct messages, notifications, "your driver is arriving") use the registry; shared channels (group rooms, live streams, symbols) use subscriptions. A small group chat can also be delivered per member through the registry.

### Delivery: store first, then push

The connection is a delivery optimization, not the record:

1. The sender's message goes to a backend service, which **writes it durably** with a message ID and a **sequence number** per channel (conversation, room, or user inbox), and acknowledges the sender.
2. The service then routes it to the recipients' gateways (registry or pub-sub), which push it to sockets.
3. Clients **acknowledge** what they've received (per message, or "up to sequence N"), which drives delivery receipts and lets the server know what's been seen.
4. Delivery is **at-least-once**: a message may arrive twice (pushed live and again in catch-up), so clients deduplicate by message ID or sequence number.

Sequence numbers come from the channel's owner (a per-conversation counter in the database, a Kafka partition offset, a single writer per channel), not from timestamps on different machines (7.3), so every client sees messages in the same order and can detect gaps: if the last sequence was 41 and 43 arrives, 42 is missing and must be fetched.

### Catching up after a reconnect

Connections drop constantly, and whatever was pushed during the gap never arrived. The fix is built into the protocol:

```mermaid
sequenceDiagram
  participant C as Client
  participant G as Gateway (any)
  participant S as Message store
  Note over C: Connection dropped at seq 1041 for room 7
  C->>G: reconnect with token and lastSeq room7=1041, dm-alice=88
  G->>G: register connection, subscribe room7, buffer live messages
  G->>S: messages in room7 after 1041 (limit 500)
  S-->>G: 1042…1063
  G-->>C: replay 1042…1063
  G-->>C: buffered and live messages from 1064 onwards
  Note over C: Deduplicate by seq where live and replay overlap
```

- The client tracks the **last sequence number** it processed per channel (or one offset for a per-user inbox) and sends it on reconnect. SSE does this automatically with `Last-Event-ID` (8.3); WebSocket clients do it themselves.
- The gateway (or a sync service) reads what's newer from the **durable store**: the messages table, a log like Kafka, or a Redis stream with a retention window, and replays it before or alongside live traffic.
- **Subscribe first, then replay,** and deduplicate by sequence number, so nothing published between the replay query and the subscription is missed.
- **Bound the replay.** If the client is too far behind (offline for days, thousands of messages in a busy room), send a **snapshot** (current state, latest N messages, unread counts) and let it page back on demand.
- For ephemeral data where only the latest matters (a driver's location, a stock price, a cursor position), catch-up is simply "send the current value".

Without catch-up, every network blip, phone sleep and deploy silently loses messages, and users see conversations with holes they can't detect.

### Heartbeats

Connections die silently: a phone loses signal, a NAT drops its mapping, a proxy times out an idle connection. TCP may not notice for many minutes, so both sides send **application-level heartbeats**:

- The client or server sends a ping every 15–30 seconds (more often than the shortest idle timeout on the path, such as a load balancer's 60 seconds), and closes the connection if no pong or traffic arrives within a couple of intervals.
- Heartbeats refresh the registry entry's TTL, so dead connections disappear from routing.
- On mobile, heartbeats cost battery and data: use the longest interval the network path allows, and rely on platform push notifications when the app is in the background rather than keeping a socket alive.

### Presence

Presence ("online", "last seen 5 minutes ago", "typing…") looks simple and is one of the most expensive features at scale, because it's high-frequency state that everyone wants to know about everyone else.

- **Tracking:** a presence key per user with a TTL, refreshed by heartbeats (`presence:42 = online`, expires in 60 s). Offline is the absence of the key, or an explicit update on clean disconnect. Debounce flapping: a mobile user switching networks shouldn't broadcast offline and online in quick succession.
- **Don't push every change to every contact.** A user with 500 contacts going online and offline 20 times a day, across 100 million users, is trillions of presence events. Instead:
  - Send presence only to people who are **looking**: the client subscribes to presence for the contacts visible on screen or the open chat, and unsubscribes when they scroll away.
  - Fetch presence lazily when a conversation opens, rather than streaming it continuously.
  - Batch and rate-limit updates (at most one per user per few seconds).
  - For large groups or channels, show counts ("2,341 online"), approximate and updated periodically, not individual lists.
- **Typing indicators** are ephemeral: send them only to the current conversation's active members, never store them, and drop them under load.

### Fan-out to large rooms

A live stream with 2 million viewers, a sports score with 10 million followers, or market data for a popular symbol: one event must reach a huge number of sockets.

- **Hierarchical fan-out:** the event is published once; each gateway with viewers of that room receives it once (subscription-based pub-sub); each gateway writes it to its local sockets. With 2 million viewers across 400 gateways, the core sends 400 copies, and gateways do the rest in parallel. For very large fan-out, add a relay tier between the core and gateways.
- **Room affinity:** if a stream's viewers are spread across all gateways, every gateway subscribes to it. Routing viewers of the same room to a subset of gateways (by room ID at connection time, or with a dedicated connection to a room's gateway pool) means fewer subscriptions per event and larger local batches. Don't put all viewers of one huge room on one server, though: it becomes a hot spot (10.3).
- **Batch per tick:** instead of one socket write per event, gateways buffer events per room for a short interval (50–200 ms) and send one frame with all of them. Fewer writes, fewer wakeups, same perceived latency.
- **Sample and rate-limit high-rate streams:** a stream with 50,000 comments per second can't show them all, and no human can read them. Show a sample (prioritizing the viewer's friends, verified accounts, or top-scored comments), cap the rate per viewer (say 10 per second), and aggregate reactions into counts (11.20).
- **Conflate ephemeral data:** for positions, prices and cursors, if a client is behind, skip intermediate values and send only the latest.
- **Slow clients get dropped or downgraded,** not buffered without limit: if a socket's send buffer is full, skip updates for it (it will catch up or receive the latest state) or disconnect it, so one slow phone can't consume a gateway's memory (8.7).

### Reconnect storms

Every client of a gateway reconnects at once when that gateway restarts, crashes or is drained for a deploy; every client in a region reconnects at once after a network blip or a load-balancer failover. Each reconnect costs a TLS handshake, token validation, registry writes, subscriptions and a catch-up query. Hundreds of thousands of them in a few seconds can overload the authentication service, the registry, the message store and the remaining gateways, which then drop connections themselves, causing more reconnects: a cascading failure.

Defences:

- **Client backoff with jitter:** reconnect after a random delay that grows exponentially with each failed attempt (8.6), with "full jitter" (a random value between 0 and the current cap) so clients spread out instead of retrying in waves. The first reconnect after a healthy connection drops is spread too, over a window sized for how many clients drop together: 400,000 clients spread over 5 seconds is 80,000 reconnects per second; over half a second it's 800,000.
- **Graceful drains for deploys:** don't restart a gateway with all its connections open. Mark it as draining (the load balancer stops sending new connections), then close existing connections gradually, in batches over several minutes, or send clients a "reconnect" message with a randomized delay so they move to other gateways at a controlled rate.
- **Rolling gateway deploys slowly** (one or a few gateways at a time, 9.6), and deploy gateways rarely by keeping logic out of them.
- **Admission control on connect:** a token bucket on new connections per gateway; excess connections get a fast rejection with a retry hint rather than a slow failure (8.7).
- **Cheap handshakes:** verify signed tokens locally rather than calling an auth service per connection, use TLS session resumption, and defer subscriptions for channels the client isn't viewing.
- **Protect catch-up:** bound replay size, serve snapshots for far-behind clients, and cache recent messages per channel so a thousand clients catching up on the same room don't each query the database.
- **Capacity for the surge:** remaining gateways must absorb the connections of a failed one; with N gateways, each needs headroom for about 1/(N−1) more.

```typescript
// Client: lastSeq per channel only ever advances by one, so it never skips a hole; gaps are re-requested.
// Reconnects use full jitter, including the first one after a healthy connection drops.
const replayPending = new Set<string>();

function connect(lastSeq: Record<string, number>, attempt = 0) {
  const ws = new WebSocket(`wss://rt.example.com/connect?token=${token()}`);
  let opened = false;

  ws.onopen = () => {
    opened = true;
    replayPending.clear();
    ws.send(JSON.stringify({ type: "resume", lastSeq })); // server subscribes, then replays everything after these
  };
  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    const last = lastSeq[msg.channel] ?? 0;
    if (msg.seq <= last) return;                          // duplicate from the replay overlap
    if (msg.seq > last + 1) {                             // gap: 42 is missing and 43 arrived (we were skipped as slow)
      if (!replayPending.has(msg.channel)) {
        replayPending.add(msg.channel);
        ws.send(JSON.stringify({ type: "replay", channel: msg.channel, after: last }));
      }
      return;                                             // drop it: the replay re-sends it in order
    }
    lastSeq[msg.channel] = msg.seq;                       // contiguous, so a later resume can't skip anything
    replayPending.delete(msg.channel);
    render(msg);
  };
  ws.onclose = (e) => {
    const next = opened ? 0 : attempt + 1;                // healthy connection: start over; failed attempt: back off
    const cap = Math.min(60_000, 5_000 * 2 ** next);      // first window 0–5 s, then 10, 20, 40, 60 s
    const hint = Number(e.reason?.match(/retry=(\d+)/)?.[1] ?? 0); // server-suggested delay when draining
    const delay = hint > 0 ? hint + Math.random() * 1_000 : Math.random() * cap; // full jitter
    setTimeout(() => connect(lastSeq, next), delay);
  };
}
```

**Check yourself:** A gateway holding 400,000 connections must be restarted for a kernel patch. Describe how you'd do it so that clients lose no messages and the rest of the system doesn't notice a spike.

## Trade-offs

| | Broadcast to all gateways | Connection registry | Subscription pub-sub |
|---|---|---|---|
| Per-event cost | One delivery per gateway | One lookup plus one delivery per recipient device | One delivery per gateway with members |
| Best for | Few gateways; events most gateways need | Per-user delivery (DMs, notifications) | Rooms, topics, streams with many members |
| State to manage | None | Registry entries per connection, with TTLs | Subscription lists per gateway, reference counting |
| Fails when | Gateways and event rates grow | Registry is slow or unavailable (fall back to stored delivery and catch-up) | Huge numbers of tiny channels churn subscriptions |

Other trade-offs:

- **Separate gateway tier vs combined servers:** separating connection holding from logic lets backends deploy freely and gateways stay stable, at the cost of an extra hop and an internal routing layer.
- **Push everything vs catch-up only:** pushing gives the lowest latency; catch-up guarantees completeness. Use both: push for speed, sequence numbers and catch-up for correctness.
- **Fidelity vs scale in big rooms:** sampling, batching and conflation make million-viewer rooms possible but mean viewers don't see every event. Decide what must be complete (bids, chat messages in small groups, trades) and what can be sampled (comments in huge streams, reactions, positions).
- **Presence accuracy vs cost:** real-time presence for everyone is very expensive; on-demand, debounced presence is cheap and good enough.
- **Heartbeat frequency:** frequent heartbeats detect dead connections fast but cost bandwidth, CPU and mobile battery.

## Numbers to Know

- Connections per gateway: hundreds of thousands to over a million on tuned servers (file descriptor limits, kernel buffers). Memory per idle connection: roughly 10–50 KB depending on the stack and buffers.
- Broadcast cost: gateways × events. 200 gateways × 500,000 events/s = 100 million deliveries per second.
- Heartbeats: every 15–30 seconds; load balancer idle timeouts are often 60 seconds (AWS ALB default) or configurable up to much longer.
- Registry TTL: a few heartbeat intervals (for example 60–120 seconds).
- Batching interval for large rooms: 50–200 ms per frame.
- Reconnect backoff: full jitter over a first window of a few seconds (wide enough for everyone who drops at once), doubling per failed attempt to a cap of 30–60 s.
- Draining a gateway: spread over minutes, for example 400,000 connections at 2,000 per second takes about 3–4 minutes.

## Gotchas

- **Broadcasting every message to every gateway.** Each event is delivered once per gateway and dropped by almost all of them, so cost grows with gateways × events and gateways spend their CPU filtering. Use a connection registry for per-user delivery and subscriptions only to channels with local members for rooms.
- **No catch-up after a reconnect, so messages are lost.** Anything pushed while a connection was down never arrives, and the user can't tell. Store messages durably with per-channel sequence numbers, have clients send their last sequence on reconnect, replay the gap (or send a snapshot), and deduplicate.
- **Every client reconnecting at once after a deploy.** Restarting a gateway with hundreds of thousands of connections triggers a reconnect storm that overloads auth, the registry, the message store and other gateways. Drain gateways gradually, have clients reconnect with exponential backoff and full jitter, rate-limit new connections, and keep handshakes cheap.
- **Messages pushed before they're stored,** so a crash loses them.
- **Ordering by timestamps from different machines** instead of per-channel sequence numbers.
- **Pushing every presence change to every contact.**
- **Unbounded per-socket send buffers,** letting slow clients exhaust gateway memory.
- **Business logic in gateways,** forcing frequent gateway deploys and reconnect storms.
- **All viewers of one giant room on one server.**

**Check yourself:** A user's phone was offline for 3 days, and they're in a group with 40,000 new messages. What should happen when they reconnect?

## Interview Questions

**Q (High): How does a message sent by user A reach user B's WebSocket when they're connected to different servers?**

Answer: Clients connect to a gateway tier. On connect, B's gateway writes B → gateway into a connection registry (Redis with a TTL refreshed by heartbeats). A's message goes to the chat service, which stores it with a sequence number and acknowledges A, then looks up B's gateways in the registry and sends the message to each gateway's inbox; that gateway writes it to B's socket and B acknowledges. If B has no entry, they're offline and get a push notification; the message waits in the store for catch-up. For group rooms, gateways subscribe to the room's channel only if they have members.

The trap: broadcasting every message to every gateway and letting each one filter.

**Q (High): Messages are stored before they're pushed, gateways skip slow sockets, and clients resume from their last sequence number on reconnect. Users still report rare, permanent holes in conversations. Where are messages being lost?**

Answer: Catch-up only fills gaps the client knows about, so look at how the cursor moves. If the client sets "last sequence" to whatever arrived most recently, then when 42 is skipped (slow socket, a dropped pub-sub message) and 43 arrives, it records 43, and the next resume asks for messages after 43: 42 is gone for good. A second hole: the gateway replays history and only then subscribes, so anything published between the replay query and the subscription is never delivered. Fixes: advance the cursor only by one, and on a jump request a replay from the last contiguous number; on reconnect, subscribe and buffer first, then replay, deduplicating by sequence; and bound replays with snapshots for clients far behind.

The trap: "We have catch-up on reconnect, so nothing can be lost." A cursor that skips holes, or a replay that runs before the subscription, means no catch-up for exactly those messages.

**Q (High): How do you deploy or restart gateways without a reconnect storm?**

Answer: Mark the gateway as draining so the load balancer sends it no new connections, then move existing clients gradually: close connections in batches over minutes, or send each client a reconnect message with a randomized delay. Clients reconnect with exponential backoff and full jitter. Other gateways rate-limit new connections and need headroom for the moved load. Handshakes stay cheap (local token verification, session resumption), catch-up is bounded and cached per channel, and gateway deploys are rare because gateways contain little logic.

The trap: every client reconnecting at once after a deploy, overloading auth, the registry and the message store.

**Q (Medium): How would you deliver live comments to 2 million viewers of one stream?**

Answer: Fan out hierarchically. Comments are published once to the stream's channel; only gateways with viewers of that stream subscribe, each receiving one copy and writing it to its local sockets; a relay tier can sit between if needed. Gateways batch comments per room every 100 ms or so into one frame. Since nobody can read thousands of comments per second, sample them (favouring friends and top comments), rate-limit per viewer, and aggregate reactions into counts. Drop updates for slow clients instead of buffering them, and spread the stream's viewers across a group of gateways.

The trap: sending every comment to every viewer individually through the core, or putting all viewers of a popular stream on one server.

**Q (Medium): How do you implement presence for 100 million users?**

Answer: Track it with a per-user key refreshed by heartbeats, with a TTL so crashed clients become offline automatically, and debounce flapping. Don't push every change to every contact; that's trillions of events. Clients subscribe to presence only for the contacts or conversation currently on screen, fetch it lazily when a chat opens, and receive batched, rate-limited updates. Large groups show approximate counts. Typing indicators go only to active members of the open conversation and are never stored.

The trap: pushing every presence change to every contact.

**Q (Medium): Why separate connection gateways from backend services?**

Answer: Connections are long-lived state; business logic changes often. If the same servers hold sockets and run logic, every logic deploy drops connections and triggers reconnects. Separate gateways stay small, stable and rarely deployed, hold many connections each, and are sized for connection counts; stateless backends scale and deploy freely, sized for message processing. The routing layer between them (registry plus pub-sub) is the price, along with one extra hop.

The trap: putting business logic in gateways, which forces frequent restarts and reconnect storms.

**Q (Low): How do you keep message order consistent for all members of a conversation?**

Answer: Assign a sequence number per conversation at a single point: a counter row updated atomically in the database, a Kafka partition per conversation (the offset), or a single writer per conversation. Deliver with that number, have clients order and deduplicate by it, and detect gaps (fetch missing numbers). Don't order by client timestamps or by the clocks of different servers, which disagree. Order across conversations usually doesn't matter and isn't guaranteed.

The trap: ordering messages by timestamps from different machines.

## Self-Assessment

- [ ] Draw a gateway tier with a connection registry, pub-sub and a durable store, and trace a message end to end.
- [ ] Compare broadcast, registry and subscription routing and pick one per kind of traffic.
- [ ] Design catch-up with per-channel sequence numbers, replay, snapshots and deduplication.
- [ ] Design presence that doesn't push every change to every contact.
- [ ] Fan out to a million viewers with hierarchical delivery, batching and sampling.
- [ ] Prevent and survive reconnect storms during deploys and failures.

## Links

- **Builds on:** [5.12 Pub-sub and Kafka](../phase-05-building-blocks/12-pub-sub-and-kafka.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md)
- **Used in:** [11.6 WhatsApp](../phase-11-design-problems/06-whatsapp.md), [11.13 Uber](../phase-11-design-problems/13-uber.md), [11.14 Food delivery](../phase-11-design-problems/14-food-delivery.md), [11.20 Live comments](../phase-11-design-problems/20-live-comments.md), [11.21 Google Docs](../phase-11-design-problems/21-google-docs.md), [11.27 Online auction](../phase-11-design-problems/27-online-auction.md), [11.28 Stock exchange](../phase-11-design-problems/28-stock-exchange.md)
- **Next:** [10.7 Large file uploads](07-large-file-uploads.md)
