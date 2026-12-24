# 11.6 WhatsApp

## Quick Reference

| | |
|---|---|
| Core problem | Deliver every message exactly once, in order, to every device of every recipient, whether they're online now or in three weeks |
| Delivery path | Persistent connections to gateway servers; a session registry maps each device to its gateway; messages are stored in a per-device mailbox first, then pushed; offline devices sync from the mailbox when they reconnect |
| IDs and order | The client gives every message a unique ID (retries reuse it, the server deduplicates); the server assigns a per-conversation sequence number, and clients order by it, never by timestamps |
| Receipts | Sent = stored on the server; delivered = the recipient device acknowledged it; read = the user opened the chat. Receipts are small messages routed like any other, cumulative up to a sequence number |
| Groups | Sender encrypts once with a group sender key; the server fans the ciphertext out to every member device's mailbox (on write); large broadcast channels are a different design |
| Encryption | End-to-end: the server routes and stores ciphertext it can't read; public keys come from a key directory; media is encrypted on the device and uploaded to a blob store |
| Biggest traps | Ordering by timestamps from different machines; retries without message IDs, so duplicates appear; pushing every presence change to every contact |

## What's Being Tested

Chat is the standard real-time design problem. It tests whether you can build **reliable delivery over unreliable connections**. Mobile networks drop constantly, phones sleep, apps are killed, servers restart, and through all of it, messages must arrive once, in order, with accurate ticks. The interviewer is listening for:

- **Store, then push.** A message is durable on the server before anyone is told it was sent, and pushing it to a connection is an optimization on top of a mailbox, not the delivery mechanism itself (10.6).
- **Identity and order.** How duplicates are detected (message IDs, idempotent acceptance) and how order is defined (sequence numbers from one place, not clocks from many, 7.3).
- **Routing at scale.** Hundreds of millions of persistent connections spread over hundreds of gateway servers, and how a message finds the one holding the recipient's connection.
- **Proportion.** Presence and typing indicators are high-frequency and low-value. Designs that treat them like messages collapse under their volume.

End-to-end encryption is asked about at a high level: what the server can and can't see, and how that constrains the rest of the design. No one expects the cryptography.

## Try It First

Attempt this in 45 minutes before reading on: design a messaging app like WhatsApp for 2 billion users. Support one-to-one and group chats (up to 1,000 members), sent/delivered/read receipts, online status and last seen, and delivery to users who are offline. Messages are end-to-end encrypted.

## Requirements

### Functional

- Send a text message to one person or a group; the recipient receives it in real time if online, or when they next come online.
- Message status for the sender: sent (one tick), delivered (two ticks), read (two blue ticks).
- Correct order within each conversation, with no duplicates and no gaps.
- Groups of up to 1,000 members, with membership changes.
- Online status, last seen and typing indicators.
- Media messages (photos, voice notes, documents) referenced by the message.
- Several devices per user (a phone plus linked desktop and web clients).
- End-to-end encryption: only the participants can read messages.

### Non-functional

- 2 billion users, about 1 billion daily active; 100 billion messages a day.
- Delivery latency for online recipients: p99 under 500 ms within a region.
- No message loss once the sender sees "sent". No duplicates shown to the recipient.
- Availability over strict consistency for presence; strong guarantees (durability, order, exactly-once display) for messages.
- Undelivered messages are kept for 30 days and then dropped.

### Out of scope

- Voice and video calls (signaling would use the same connections; media flows peer to peer or through relays).
- Message search on the server (impossible with end-to-end encryption; search happens on the device).
- Cloud backup of chat history (encrypted backups are mentioned under With More Time).
- Very large broadcast channels with millions of followers (contrasted briefly in the group section).

## Estimation

**Messages.**

- 100 billion/day ÷ 86,400 ≈ 1.16 million/s on average; assume about 3 million/s at peak (evenings, New Year's Eve).
- Each message is copied to every recipient device. With a mix of one-to-one chats (about 2.5 devices to deliver to, counting the sender's other devices) and groups (tens of members), assume an average of about 4 device copies per message: about 12 million mailbox writes per second at peak, and as many deletes once they're delivered.

**Receipts** roughly triple the message count: a delivered and a read receipt for most messages. They're small and cumulative (one read receipt covers everything up to a sequence number), but they're routed traffic nonetheless.

**Connections.**

- Peak concurrent connected devices: about 500 million.
- A well-tuned gateway server holds 1–2 million mostly idle connections (event-loop I/O, about 10–30 KB of memory each). At 1 million per server that's 500 gateways at peak; plan for about 1,000 to survive the loss of a zone and keep headroom.
- Heartbeats keep NAT mappings alive on mobile networks: one small ping per connection every 30–60 seconds, about 10 million pings per second in total. They're answered by the gateway and never forwarded.

**Storage.** The server is a relay, not an archive:

- A message envelope (headers plus ciphertext) averages about 300 bytes.
- Most copies are delivered within seconds and deleted. Suppose 5% of a day's 400 billion copies are waiting at any moment (devices offline for hours or days): 20 billion × 300 bytes ≈ 6 TB of mailbox data, replicated. Small for what it does.
- Media is separate: encrypted blobs in a blob store, retained for a limited time after delivery, and far larger in total than text.

**Bandwidth.** 3 million messages/s × 4 copies × 300 bytes ≈ 3.6 GB/s ≈ 29 Gbps of message traffic at peak, spread across all gateways. That's modest per server. Connection count, not bandwidth, sizes the gateway tier.

## Storage Schema

**Mailbox** (one queue per recipient device): a wide-column store such as Cassandra or HBase, or a sharded log store. Partitioned by `device_id`, clustered by `inbox_seq`:

| Column | Notes |
|---|---|
| `device_id` | partition key |
| `inbox_seq` | clustering key: a per-device increasing sequence |
| `conversation_id` | one-to-one or group |
| `conv_seq` | the conversation's sequence number: defines display order |
| `message_id` | client-generated, globally unique |
| `sender_user_id`, `sender_device_id` | |
| `kind` | message, receipt, group event, key change |
| `ciphertext` | encrypted for this device |
| `server_ts` | for display and TTL |

TTL of 30 days on every row. Rows are deleted when the device acknowledges them.

That makes the mailbox a queue, with about 12 million inserts and 12 million deletes a second. In a wide-column store, deleting rows one at a time leaves tombstones, and every sync read has to skip over them. Queues built this way are a known bad pattern for these stores. Because acknowledgements are cumulative, each ack becomes **one range delete** (`inbox_seq <= N` in that device's partition). Time-window compaction lets whole expired files be dropped instead of compacted. Or use a log-structured store designed for queues.

**Conversations** (sharded by `conversation_id`):

| Column | Notes |
|---|---|
| `conversation_id` | for one-to-one chats, derived from the sorted pair of user IDs, so both sides agree |
| `type` | direct or group |
| `next_seq` | the sequence counter; only the conversation's owner increments it |
| `members_version` | bumps on every membership change |

**Dedup table**: `(sender_device_id, message_id) → conv_seq`, with a TTL of a few days. It lets a retried send return the original result.

**Group membership**: `group_members(group_id, user_id, role, joined_seq)`, and the reverse `user_groups(user_id, group_id)`.

**Devices and keys (key directory)**: `devices(user_id, device_id, identity_public_key, signed_prekey, registered_at)` and `one_time_prekeys(device_id, key_id, public_key)`, consumed one per new session.

**Session registry** (in memory, Redis or a purpose-built service): `device_id → { gateway_id, connection_id, connected_at }`, with a TTL the gateway renews in batches while the connection lives.

**Last seen** (key-value): `user_id → last_seen_ts`, written on disconnect and periodically, not on every message.

## High-Level Design

```mermaid
graph LR
  A[Sender device] <-->|persistent TLS<br/>connection| GA[Gateway A]
  B[Recipient device] <-->|persistent TLS<br/>connection| GB[Gateway B]
  GA --> CS[Chat service<br/>owner of conversation]
  CS --> DD[(Dedup table)]
  CS --> CV[(Conversations:<br/>next_seq)]
  CS --> MB[(Mailboxes<br/>by device_id)]
  CS --> SR[(Session registry<br/>device to gateway)]
  CS -->|push| GB
  CS -->|offline| PN[Push notification<br/>service: APNs/FCM]
  GM[(Group membership)] --> CS
  KD[(Key directory)] --- A
  A -->|encrypted media| BS[(Blob store)]
  B -->|download| BS
```

**Sending a one-to-one message:**

1. The sender's app encrypts the message for each recipient device (and for the sender's own other devices) and sends one envelope over its connection, with a client-generated `message_id`.
2. The gateway forwards it to the chat service instance that owns the conversation (routed by `conversation_id`).
3. The owner checks the dedup table. A retry of a message already accepted gets the original answer back.
4. The owner assigns the next `conv_seq`, writes one mailbox row per recipient device, records the dedup entry, and acknowledges to the sender. **That acknowledgement is the single tick.**
5. For each recipient device, it looks up the session registry. If the device is connected, it pushes the envelope to that gateway, which writes it to the socket. If not, it asks the push notification service to wake the device.
6. The recipient device acknowledges; the chat service deletes the mailbox row and sends a delivered receipt to the sender. **That's the second tick.**

## API Design

The client speaks a framed protocol over one persistent connection (WebSocket, or a compact binary protocol over TLS on mobile, 8.3). The frames that matter:

```
// client -> server
{ "t": "send", "message_id": "c3a1f0e2-...", "conversation_id": "u:123|u:456",
  "envelopes": [ { "device_id": "456.1", "ciphertext": "..." },
                 { "device_id": "456.2", "ciphertext": "..." },
                 { "device_id": "123.2", "ciphertext": "..." } ],   // sender's own other device
  "client_ts": 1766400000123 }

// server -> client (the single tick)
{ "t": "ack", "message_id": "c3a1f0e2-...", "conv_seq": 9182, "server_ts": 1766400000141 }

// server -> client (a new message)
{ "t": "msg", "inbox_seq": 77310, "conversation_id": "...", "conv_seq": 9182,
  "message_id": "c3a1f0e2-...", "sender": "123.1", "ciphertext": "...", "server_ts": ... }

// client -> server (delivery acknowledgement; cumulative)
{ "t": "delivered", "upto_inbox_seq": 77310 }

// client -> server (read receipt; cumulative per conversation)
{ "t": "read", "conversation_id": "...", "upto_conv_seq": 9182 }

// client -> server on (re)connect
{ "t": "sync", "after_inbox_seq": 77250 }

// presence: subscribe only while a chat is open
{ "t": "presence_sub", "user_id": "456" }   /  { "t": "presence_unsub", "user_id": "456" }
{ "t": "typing", "conversation_id": "...", "state": "start" }   // ephemeral, never stored
```

HTTP endpoints exist for things that aren't real-time:

```
POST /v1/devices                         register a device and upload public keys
GET  /v1/users/{id}/devices/keys         fetch prekey bundles to start encrypted sessions
POST /v1/media/uploads                   presigned URL for an encrypted media blob
POST /v1/groups, /v1/groups/{id}/members group management
```

## Detailed Design

### The delivery path

The delivery path combines three pieces from 10.6: gateways that hold connections, a registry that says which gateway holds which device, and a durable mailbox per device that makes delivery independent of whether anyone is connected.

**Connection gateways.** Each device keeps one long-lived TLS connection to a gateway, chosen by a load balancer at connect time.

- The gateway authenticates the device on connect, registers `device_id → gateway_id` in the session registry with a TTL, and renews those TTLs in batches every few minutes for all of its live connections rather than on every heartbeat.
- It holds no state that can't be rebuilt: if it dies, its devices reconnect elsewhere and resync from their mailboxes.
- It answers heartbeats locally. Forwarding 10 million pings per second to anything else would be pointless load.
- On deploy, it drains: it stops accepting new connections and closes existing ones gradually, with clients reconnecting after a randomized delay, so a deploy doesn't produce a reconnect storm.

**The session registry** maps each connected device to its gateway. It's an in-memory store sharded by `device_id`, with entries that expire if the gateway stops renewing them (the gateway died, or the device vanished without disconnecting cleanly and the gateway dropped it after missed heartbeats). It's allowed to be briefly wrong: a push to a gateway that no longer holds the device fails, and the message is still in the mailbox for the next sync.

**Store-and-forward mailboxes.** Every message copy is written to the recipient device's mailbox before any push. Pushing is an attempt to deliver sooner; the mailbox is what guarantees delivery. This is the "store first, then push" rule from 10.6, and it removes a whole class of failure cases. A gateway crash, a stale registry entry, a phone going through a tunnel: in each case the message is already stored, and the next sync delivers it.

```typescript
export async function acceptMessage(env: SendFrame, sender: DeviceIdentity): Promise<AckFrame> {
  // This instance owns the conversation and runs its sends one at a time (a per-conversation queue),
  // so a retry arriving while the original is still in flight can't pass the dedup check too.
  return conversationQueue(env.conversationId).run(async () => {
    // 1. Idempotency: a retry of an accepted message returns the original result.
    const prior = await dedup.get(sender.deviceId, env.messageId);
    if (prior) return { t: "ack", messageId: env.messageId, convSeq: prior.convSeq, serverTs: prior.serverTs };

    const conv = await conversations.loadOwned(env.conversationId);
    await authorizeSend(sender, conv, env.envelopes); // member? envelopes cover exactly the current devices?

    // 2. Reserve the sequence number durably before any mailbox row carries it. The write is
    //    conditional on this instance's lease. If the owner dies after it, the next owner starts
    //    above it: a number can be skipped (a visible gap) but never reused for another message.
    const convSeq = conv.nextSeq;
    await conversations.persistSeq(conv.id, convSeq + 1, { leaseToken: conv.leaseToken });
    conv.nextSeq = convSeq + 1;
    const serverTs = Date.now();

    // 3. Durable before acknowledging: one mailbox row per recipient device.
    const rows = env.envelopes.map((e) => ({
      deviceId: e.deviceId, conversationId: conv.id, convSeq,
      messageId: env.messageId, sender: sender.deviceId, ciphertext: e.ciphertext, serverTs,
    }));
    await mailboxes.appendAll(rows);            // assigns inbox_seq per device; replicated write
    // A crash here, before the dedup entry, lets a retry be stored again under a new conv_seq.
    // Receivers drop it by message_id (below), so it's never displayed twice.
    await dedup.put(sender.deviceId, env.messageId, { convSeq, serverTs }, { ttlDays: 7 });

    // 4. Best-effort push after the durable write; failures are fine, sync will catch up.
    for (const row of rows) void pushOrNotify(row);

    return { t: "ack", messageId: env.messageId, convSeq, serverTs }; // the single tick
  });
}

async function pushOrNotify(row: MailboxRow): Promise<void> {
  const session = await registry.get(row.deviceId);
  if (session && (await gateways.deliver(session.gatewayId, row.deviceId, toMsgFrame(row)))) return;
  await pushNotifications.wake(row.deviceId, { conversationId: row.conversationId }); // no content: it's encrypted
}
```

**Sync on reconnect.** When a device connects, it sends the last `inbox_seq` it processed. The server streams every mailbox row after it, in order, then switches to live pushes. Because mailbox rows are only deleted after the device acknowledges them, a device that was offline for a week gets everything (up to the 30-day TTL).

**Offline devices and push notifications.** A phone whose app is suspended has no connection. The chat service puts a wake-up request on a message queue (5.11), and notification workers call APNs or FCM (11.11), so a slow push provider never backs up message acceptance. The app wakes, connects and syncs. Since content is encrypted end to end, the push carries no message text, or carries an encrypted payload that the app decrypts locally to show a notification.

### Message IDs and duplicates

Mobile networks lose acknowledgements as often as they lose messages. The sender sends, the server stores the message, the acknowledgement is lost when the train enters a tunnel, and the client, having heard nothing, retries. Without IDs, the server has no way to know the retry is the same message, so it stores and delivers it twice. The recipient sees "On my way" twice.

The fix has three parts:

1. **The client generates the ID** (a UUID) when the user hits send, before the first attempt, and every retry reuses it. Server-generated IDs can't solve this: the lost acknowledgement is exactly what would have carried the ID back.
2. **The server deduplicates on acceptance:** `(sender_device_id, message_id)` is checked before assigning a sequence number, and a duplicate returns the original acknowledgement (7.6).
3. **The receiver deduplicates on display:** the device keeps recently seen message IDs per conversation and ignores repeats, covering the rarer case where a push and a sync both deliver the same row.

At-least-once transport plus deduplication at both ends gives exactly-once display, which is the only "exactly-once" that matters to users.

### Ordering within a conversation

Users expect everyone in a conversation to see the same order, and replies after the messages they reply to. The tempting answer is "sort by timestamp", and it's wrong:

- **Device clocks are unreliable.** Phones can be minutes off, and users change them. Ordering by `client_ts` lets a skewed clock put a message before the one it replies to.
- **Server clocks differ too.** Two messages accepted by different servers within the same few milliseconds can be stamped in the opposite order to the one they were accepted in, because of clock skew between machines (7.3). For two people typing quickly at each other, this happens.
- **Timestamps don't break ties.** Two messages in the same millisecond need another rule, and every device must apply the same one.

**The design: one sequencer per conversation.** Each conversation is owned by exactly one chat service instance at a time (assigned by hashing `conversation_id` over instances, with leases so ownership moves cleanly on failure, 7.4). The owner assigns `conv_seq` by incrementing a counter: 1, 2, 3, .... Every device displays the conversation in `conv_seq` order. Because one place assigns the numbers, there's exactly one order, and every participant sees the same one.

- **Per-sender order is preserved by the client.** A client sends its messages one at a time per conversation, or pipelines them with a client sequence number the owner checks, so two messages from the same person can't be accepted out of order.
- **Gaps are visible.** If a device has seq 41 and receives 43, it knows 42 exists, so it can wait for it or request it rather than displaying a hole silently. If 42 was reserved by an owner that died before using it, the current owner answers the request with "never used", and the device stops waiting.
- **The timestamp is for display only.** "10:42" under a message comes from `server_ts`. Order never does.
- **Ownership failover:** if the owner dies, another instance takes the lease, reads the persisted `next_seq` and continues. Each number is persisted (or allocated in small blocks) *before* a mailbox row uses it, and the write is fenced by the lease, so a new owner never reuses one. A stale owner that still thinks it holds the lease has its writes rejected.

One sequencer per conversation is a bottleneck only if one conversation receives thousands of messages per second, which a chat with at most 1,000 members doesn't. Across billions of conversations, the load spreads evenly.

### Sent, delivered and read receipts

| Tick | Meaning | Triggered by |
|---|---|---|
| One grey (sent) | The server has stored the message durably | The owner's acknowledgement to the sender after mailbox writes |
| Two grey (delivered) | At least one of the recipient's devices has received it | The recipient device acknowledging the mailbox row |
| Two blue (read) | The recipient opened the conversation and saw it | The client sending a read receipt when the chat is visible |

Receipts are **messages themselves**: small envelopes routed through the same path to the sender's devices (all of them, so the sender's desktop shows the same ticks as their phone), stored in mailboxes if those devices are offline. That reuse gives receipts the same durability and ordering without a second system.

Receipts are **cumulative**: "delivered up to inbox seq 77,310" and "read up to conv seq 9,182" cover every earlier message, so opening a chat with 200 unread messages sends one read receipt, not 200.

**Groups** need care. "Delivered" and "read" mean "by every member", so the sender's device tracks per-member receipts and shows two ticks when all have arrived. The server doesn't aggregate. Per-member receipts can be shown on request ("Message info"). For large groups, receipts can be the dominant traffic, so they're batched and can be turned off.

**Privacy:** if a user disables read receipts, their client simply doesn't send them, and by convention doesn't display others' either.

### Group fan-out

A message to a group of 500 members, each with an average of 2 devices, has to reach about 1,000 devices.

**Encrypting once.** Encrypting separately for each of 1,000 devices on the sender's phone would be slow and battery-hungry. Group chats use **sender keys** (from the Signal protocol): each member generates a symmetric sender key for the group and distributes it to the other members once, over their pairwise encrypted sessions. Afterwards, a group message is encrypted once with the sender key and the same ciphertext goes to every member. When membership changes, sender keys are rotated so removed members can't read new messages.

**Fanning out on the server.** The owner of the group conversation assigns one `conv_seq`, then writes a mailbox row for every member device and pushes to those that are online. This is fan-out on write (10.4), and it's the right choice here, unlike for celebrity timelines:

- Every recipient needs the message durably in their own mailbox anyway, for offline delivery.
- Groups are capped (1,000 members), so a fan-out is at most a few thousand writes, batched per mailbox shard and pushed per gateway (one frame per gateway listing its local devices, not one network call per device).
- Mailbox rows are deleted after delivery, so the storage cost of the fan-out is temporary.
- The cost is the single tick. It waits for up to a couple of thousand mailbox writes across shards, so one slow shard delays a large group's send. An alternative is to acknowledge once the message is in a durable per-group log and write the mailboxes from that log asynchronously. That gives a faster tick, but the invariant becomes "in the group log", and sync must also read that log.

**Membership consistency.** A message must go to exactly the members at the moment it's sent. The owner serializes membership changes into the same sequence as messages ("Ali added Sara" is `conv_seq` 812), so every message is clearly before or after each change, and the sender's envelope must match the current member list (`members_version`). If the sender's view is stale, the server rejects it with the new list, and the client re-encrypts for the right devices.

**Broadcast channels are different.** A channel with 5 million followers can't fan out to 5 million mailboxes per post, and its messages don't need end-to-end encryption to each follower. Channels use fan-out on read: posts go into one channel log, and followers' clients fetch from it, with a CDN-like cache for popular channels. Saying this shows you know where the group design stops working.

### Presence, last seen and typing

Presence looks small but can generate more traffic than messaging itself if designed naively.

**The naive design**: every time a user goes online or offline, push the change to all their contacts. Users toggle many times a day (every app open and close), contacts number in the hundreds, and contacts overlap heavily. 1 billion users × 40 changes a day × 300 contacts ≈ 12 trillion presence pushes a day, about 140 million per second, almost all to people who aren't looking at that contact and will never notice.

**The design**: presence is **pulled when someone is looking, and pushed only to those currently looking.**

- When a user opens a chat with Sara, their client subscribes to Sara's presence (`presence_sub`) and gets her current state (online, or last seen at a time). When they leave the chat, they unsubscribe.
- Presence changes are published only to current subscribers, usually zero and rarely more than a handful.
- **Online** is derived from having a live connection with recent heartbeats. A short grace period (say 10–30 seconds) before showing offline prevents flicker when a phone briefly loses signal.
- **Last seen** is written when a user disconnects or the grace period expires, not on every message, and is read on demand.
- **Typing indicators** are ephemeral: sent only to members currently viewing that conversation, rate-limited (at most once every few seconds per conversation), never stored and never queued for offline devices. A typing indicator delivered late is wrong, not just late.
- **Privacy settings** (who can see last seen) are enforced at subscription time.

This turns presence from trillions of pushes into a load proportional to how many conversations are open at once, several orders of magnitude less.

### End-to-end encryption at a high level

End-to-end encryption means the server routes and stores messages it can't read. At a high level, using the Signal protocol:

- **Keys live on devices.** Each device generates an identity key pair and uploads only the public half, along with a signed prekey and a batch of one-time prekeys, to the **key directory**. Private keys never leave the device.
- **Starting a session.** To message a device for the first time, the sender fetches its prekey bundle from the directory and runs a key agreement (X3DH) to derive a shared secret, without the recipient being online.
- **Ongoing messages** use the Double Ratchet: every message advances the keys, so compromising today's keys doesn't reveal past messages (forward secrecy), and the session recovers security after a compromise.
- **Groups** use sender keys, as above.
- **Media:** the sender encrypts the file with a random key, uploads the ciphertext to the blob store through a presigned URL, and sends the URL, the key and a hash inside the encrypted message. The blob store holds only ciphertext.
- **Verification:** users can compare safety numbers to confirm they have the right keys. When a contact's keys change (a new phone), the app shows a notice, because a malicious key directory could otherwise substitute its own keys.

What this means for the server design (9.3):

| The server can see | The server can't see |
|---|---|
| Who sends to whom, when, and how much (routing metadata) | Message text, media content, group names inside encrypted messages |
| Device and connection information | Search terms; no server-side search is possible |
| Group membership (needed to fan out) | Anything needed for server-side spam filtering by content |

So spam and abuse defenses must rely on metadata and user reports. Multi-device support means encrypting for each device. Backups must be encrypted with a key the server doesn't hold. And the key directory becomes the most security-critical service in the system.

### Multiple devices (if asked)

Each linked device (phone, desktop, web) is a separate device with its own keys and its own mailbox:

- The sender encrypts for every device of every recipient and for their own other devices, so the sender's laptop shows messages sent from their phone.
- Delivered ticks appear when any recipient device acknowledges the message; read ticks when any device reports it read.
- Adding a device requires authorization from the primary device (scanning a QR code). A new device starts with an empty mailbox; history can be transferred device-to-device, encrypted, rather than through the server.
- The `envelopes` list in a send must match the recipient's current device list; if not, the server returns the current list and the client re-encrypts. This prevents a message from silently skipping a newly linked device.

## Evaluation

| Failure | What happens | Why it's safe |
|---|---|---|
| Gateway crashes | Up to a million devices disconnect at once | Messages are in mailboxes; devices reconnect with jittered backoff to other gateways and sync |
| Reconnect storm | Hundreds of thousands of TLS handshakes and syncs per second | Randomized reconnect delays, connection rate limits per gateway, TLS session resumption, spare capacity |
| Stale registry entry | A push goes to the wrong gateway | The gateway reports "not here"; the message stays in the mailbox and the next sync delivers it |
| Lost acknowledgement | The sender retries | Dedup by `message_id` returns the original result |
| Conversation owner dies | Sends to its conversations pause for seconds | Lease expires, a new owner loads `next_seq` and continues; clients retry with the same IDs |
| Mailbox shard slow | Sends to devices on that shard slow down | Replicated writes with quorum (7.2); backpressure to senders; sends are retried |
| Push notification provider outage | Offline devices aren't woken | Messages wait in mailboxes; devices sync when the user opens the app |
| Regional outage | Users homed there lose service | Users and conversations can fail over to another region with replicated mailboxes (9.7), accepting a short pause |

The system's central invariant: **a message acknowledged to the sender is in every recipient device's mailbox.** Everything after that (pushes, registry lookups, notifications) is an optimization that can fail without losing anything.

## Distinctive Component

**The per-device mailbox with sequence-numbered sync.** Each device has a durable queue on the server; every message is written there before any push; the device acknowledges by sequence number and the row is deleted; on reconnect, the device asks for everything after its last sequence number. Combined with client-generated message IDs and a per-conversation sequencer, this one structure provides offline delivery, exactly-once display, consistent order, delivered receipts and recovery from every connection failure. The gateways and registry make delivery fast. The mailbox makes it correct.

## With More Time

- **Encrypted backups** of chat history to cloud storage, using a key derived from a user password or stored in a hardware-backed key vault the provider can't read.
- **Voice and video calls:** signaling over the existing connection; media peer to peer, with relay servers when NAT blocks direct connections.
- **Broadcast channels** with fan-out on read and caching (11.20 covers large-audience fan-out).
- **Multi-region:** home each user in a region; cross-region messages travel between regional chat services; mailboxes replicated for disaster recovery.
- **Spam defenses** from metadata: new accounts sending to many non-contacts, rate limits per account, user reports with the reported messages included by the reporter.
- **Disappearing messages:** a per-conversation timer applied on devices; the server's TTL ensures undelivered copies expire too.

## Trade-offs

- **Mailbox per device vs a shared conversation log:** per-device mailboxes fit end-to-end encryption (each device gets its own ciphertext) and make offline sync simple. The cost is fan-out writes per device, acceptable because groups are capped and rows are deleted on delivery.
- **One sequencer per conversation vs timestamps:** a single owner gives one consistent order and visible gaps. The cost is ownership management (leases, failover pauses), affordable because no single chat is busy enough to bottleneck.
- **Client-generated message IDs vs server-generated:** only the client can reuse an ID across retries when the acknowledgement is lost. The cost is a dedup table.
- **Presence by subscription vs broadcasting:** a tiny fraction of the traffic. The cost is that presence for a contact isn't known until you look, which matches how it's used.
- **End-to-end encryption vs server-side features:** privacy at the cost of server-side search, content-based spam filtering and easy history sync, all of which move to devices.
- **Fan-out on write for groups vs read:** needed for offline delivery and bounded by the group size cap. Broadcast channels switch to fan-out on read.

## Gotchas

- **Ordering messages by timestamps from different machines.** Device clocks drift and server clocks are skewed by milliseconds, so concurrent messages appear in different orders for different people. Assign a per-conversation sequence number in one place and order by it.
- **Retries without message IDs, so duplicates appear.** A lost acknowledgement looks like a failed send, and the retry is stored and delivered again. Generate the ID on the client before the first attempt, reuse it on retries, and deduplicate on the server and the receiving device.
- **Pushing every presence change to every contact.** That's trillions of pushes a day nobody looks at. Subscribe to a contact's presence only while their chat is open, debounce online and offline, and keep typing indicators ephemeral.
- **Pushing before storing,** so a gateway crash between the push and the store loses the message.
- **Treating the session registry as authoritative,** with no fallback when it points to the wrong gateway.
- **Acknowledging "sent" before the message is durable.**
- **Every client reconnecting at once** after a gateway deploy or crash, with no jitter.
- **Storing message content readable by the server** when the requirement is end-to-end encryption.

## Interview Questions

**Q (High): The recipient's phone is off. What happens to my message, and what happens when they turn it on?**

Answer: The message is accepted and written to each recipient device's mailbox before the sender gets the single tick. The session registry has no live connection for that device, so the chat service sends a push notification through APNs or FCM (without content, since it's encrypted). When the phone comes online, it connects to a gateway, registers in the session registry and sends a sync with the last `inbox_seq` it processed. The server streams every mailbox row after it, in order. The device acknowledges, the rows are deleted and delivered receipts flow back to the sender, who then sees two ticks. Undelivered rows expire after 30 days.

The trap: Holding undelivered messages only in the gateway's memory, or depending on the push notification to carry the message itself.

**Q (High): How do you make sure everyone sees messages in the same order?**

Answer: Each conversation is owned by one chat service instance at a time, which assigns an increasing `conv_seq` to every accepted message. All devices order by `conv_seq`. Clients send their own messages in order, so per-sender order is preserved, and gaps in the sequence are visible to the receiver. Timestamps are shown for display only. Ownership moves with a lease on failure, and the new owner continues from the persisted counter.

The trap: "Sort by the server timestamp; the servers run NTP." Clocks on different machines still differ by milliseconds, so two quick messages can appear in different orders on different phones, and ties have no consistent rule.

**Q (High): My network drops right after I hit send, and the app retries. How do you avoid a duplicate?**

Answer: The client generates a unique `message_id` when the user hits send and reuses it on every retry. The server checks `(sender_device_id, message_id)` before assigning a sequence number; if it has already accepted that message, it returns the original acknowledgement and sequence number without storing anything new. Receiving devices also ignore message IDs they've already displayed, in case a push and a sync both deliver the same row. At-least-once delivery plus deduplication at both ends gives exactly-once display.

The trap: "The server assigns each message an ID when it stores it." The lost acknowledgement is exactly what would have carried that ID back, so the retry looks new and is delivered twice.

**Q (High): How does a message find the server holding the recipient's connection?**

Answer: Every device keeps a persistent connection to a gateway. On connect, the gateway writes `device_id → gateway_id` to a session registry, an in-memory store sharded by device, with a TTL the gateway renews in batches. After storing a message, the chat service looks up each recipient device and sends the message to that gateway, which writes it to the socket. If the entry is missing or stale, the push fails harmlessly: the message is already in the mailbox and arrives on the next sync. Group pushes are batched per gateway.

The trap: Broadcasting every message to every gateway, or treating the registry as authoritative so a stale entry loses messages.

**Q (High): Define the single tick, the double tick and the blue ticks precisely.**

Answer: The single tick means the server has stored the message durably in every recipient device's mailbox, and is sent with the acknowledgement. The double tick means a recipient device has received it: the device acknowledges the mailbox row, and the chat service sends a delivered receipt. Blue ticks mean the recipient opened the chat with the message visible, and the client sends a read receipt up to that sequence number. Receipts are small messages routed and stored like any other, cumulative so one covers many messages, and sent to all of the sender's devices. In groups, the sender's client shows two ticks when every member's receipt has arrived.

The trap: Sending "delivered" when the server pushes to the gateway rather than when the device acknowledges, so a message lost on the last hop shows as delivered.

**Q (Medium): How does a message to a 1,000-member group work?**

Answer: The sender encrypts once with their sender key for the group and sends one envelope. The group's owner assigns one `conv_seq`, checks the envelope matches the current member list, and writes a mailbox row for each member device, batched by mailbox shard. It then pushes to online devices, one frame per gateway listing its local devices. Offline members get it on sync. Membership changes are sequenced in the same stream, so each message is clearly before or after them, and sender keys rotate when someone leaves. Fan-out on write is fine because groups are capped and rows are deleted on delivery. Broadcast channels with millions of followers switch to fan-out on read.

The trap: Having the sender's phone encrypt and send 1,000 separate copies, or using the same fan-out design for a 5-million-follower channel.

**Q (Medium): How do you implement online status and last seen without overwhelming the system?**

Answer: Presence is subscription-based. A client subscribes to a contact's presence only while viewing a chat with them, gets the current state, and receives changes until it unsubscribes. Online is a live connection with recent heartbeats, with a grace period of 10–30 seconds before showing offline to avoid flicker. Last seen is written on disconnect, not on every action. Typing indicators go only to people viewing the conversation, are rate-limited, and are never stored or queued. Privacy settings are checked at subscription time.

The trap: "When a user comes online, notify all their contacts." That's about 12 trillion pushes a day, almost all to people who aren't looking.

**Q (Medium): With end-to-end encryption, what can the server see, and how does that change the design?**

Answer: The server sees routing metadata (sender, recipients, time, size, group membership) and ciphertext. It can't see content. Devices generate their own keys and publish public keys to a key directory. Senders establish sessions from prekey bundles, ratchet keys per message, and use sender keys for groups. Media is encrypted on the device before upload. As a result, search runs on the device, spam detection relies on metadata and reports, each device gets its own encrypted copy, backups need a key the server doesn't hold, and the key directory needs strong protection and key-change notifications.

The trap: Proposing server-side search or content scanning in a design that claims end-to-end encryption.

**Q (Medium): A gateway holding a million connections crashes. Walk through the recovery.**

Answer: A million devices lose their connections. Messages already accepted are safe in mailboxes, and messages in flight on the dead gateway are retried by senders with the same IDs. Registry entries for those devices expire or are overwritten when they reconnect. Clients reconnect with exponential backoff and random jitter to spread the load, the load balancer sends them to healthy gateways, and each sends a sync with its last `inbox_seq` and receives what it missed. Gateways rate-limit new connections and use TLS session resumption to keep handshake cost down.

The trap: Every client reconnecting immediately, creating a storm that takes down the next gateway too, or losing messages that existed only in the crashed gateway's memory.

**Q (Low): How do linked devices like a desktop app fit in?**

Answer: Each linked device is its own device, with its own keys, its own mailbox and its own connection. Senders encrypt for every device of every recipient and for their own other devices. The server checks that a send covers the recipient's current device list, and returns the list if it doesn't so the client can re-encrypt. Linking requires approval from the primary device, and history transfers device to device, encrypted. Receipts go to all of a user's devices so ticks match everywhere.

The trap: Treating the user, not the device, as the delivery target, which breaks encryption and lets a newly linked device silently miss messages.

**Q (Low): How are photos sent with end-to-end encryption?**

Answer: The sender's device generates a random key, encrypts the photo with it, gets a presigned upload URL and uploads the ciphertext to the blob store. The message then contains the blob URL, the key and a hash of the ciphertext, inside the normal encrypted envelope. The recipient downloads the blob, checks the hash and decrypts. The blob store only ever holds ciphertext, and blobs are deleted some time after delivery.

The trap: Uploading the photo unencrypted to the server, or sending the photo bytes inline through the chat path.

## Mid vs Senior vs Staff

- **Mid-level:** persistent connections, a way to find the recipient's server, a message store, offline delivery when the user reconnects, and the three ticks described correctly.
- **Senior:** store-then-push with per-device mailboxes and sequence-numbered sync; client-generated IDs with deduplication at both ends; a per-conversation sequencer instead of timestamps; cumulative receipts routed as messages; subscription-based presence; gateway failure and reconnect storms handled with jitter.
- **Staff:** reasons about the invariants (an acknowledged message is in every mailbox; order comes from one sequencer per conversation) and how each failure preserves them; explains how end-to-end encryption shapes the system (per-device fan-out, metadata-only spam defenses, key directory trust, backups); knows where the design stops working (broadcast channels) and what replaces it; plans multi-region homing and failover for conversation ownership.

## Self-Assessment

- [ ] Trace a message from send to blue ticks, naming every store and acknowledgement.
- [ ] Explain why timestamps can't order a conversation and how a per-conversation sequencer does.
- [ ] Show how client-generated IDs and deduplication turn at-least-once delivery into exactly-once display.
- [ ] Design offline delivery with mailboxes, push notifications and sync by sequence number.
- [ ] Estimate the cost of naive presence and design the subscription alternative.
- [ ] Explain what end-to-end encryption hides from the server and three design consequences.

## Links

- **Reuses:** [5.8 Unique ID generator](../phase-05-building-blocks/08-unique-id-generator.md), [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md), [9.3 Encryption and secrets](../phase-09-security-and-operations/03-encryption-and-secrets.md), [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md)
- **Next:** [11.7 Typeahead suggestion](07-typeahead.md)
