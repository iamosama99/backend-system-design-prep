# 11.11 Notification System

## Quick Reference

| | |
|---|---|
| Core problem | Turn events from many services into push, email, SMS and in-app notifications that arrive on time, once, only if the user wants them, and without one slow provider holding up the rest |
| Pipeline | Producer event → ingest (store, return 202) → per-recipient processing (preferences, frequency limits, dedup, templates, channel choice) → **a queue per channel and priority** → channel workers → providers (APNs, FCM, email, SMS) → status callbacks |
| Duplicates | Idempotency key on every producer request; a delivery key per (notification, user, channel) with a state machine and a sweeper for stuck deliveries; collapse IDs on push (APNs collapse ID, Android notification tag) so a rare repeat replaces rather than stacks |
| User control | Preferences per category and channel, quiet hours in the user's time zone, frequency caps per category, aggregation ("Ali and 4 others liked your post") |
| Priorities | Separate queues and reserved capacity: security codes and transactional messages can never wait behind a marketing campaign |
| Biggest traps | Sending from inside the request path; duplicates on retry with no idempotency key; one queue for every channel, so a slow SMS provider delays push |

## What's Being Tested

Almost every product needs notifications, and almost every first version is a function call to an email API inside some request handler. The interview checks whether you can turn that into a platform:

- **Decoupling and asynchrony.** A notification is a side effect; the request that caused it shouldn't wait for, or fail because of, a third-party provider. Queues (5.11), and the outbox pattern to publish reliably (8.9).
- **Isolation.** Channels and priorities have wildly different speeds, limits and importance. An SMS gateway that throttles to 100 messages a second must not slow down push notifications, and a 50-million-user marketing blast must not delay a login code.
- **Correctness under retries.** Providers time out ambiguously; workers crash mid-send; producers retry. The interviewer wants idempotency keys and a delivery state machine (7.6), plus an honest statement that providers can't guarantee exactly-once to the device.
- **Respect for the user.** Preferences, quiet hours, frequency caps and aggregation are what separate a notification system from a spam cannon, and they're where much of the logic lives.

## Try It First

Attempt this in 45 minutes before reading on: design a notification service used by all of a company's product teams. It sends push notifications (iOS and Android), email, SMS and in-app messages, for everything from one-time login codes to marketing campaigns to millions of users. Users control what they receive.

## Requirements

### Functional

- Product services send notifications to a user, a list of users or an audience segment, for a notification type (category), with data for a template.
- Channels: push (APNs, FCM), email, SMS and an in-app inbox.
- Users set preferences per category and channel, and quiet hours.
- Schedule notifications for a time, including "9 a.m. in each user's local time".
- Track status per delivery: sent, delivered, opened or clicked, bounced, failed.

### Non-functional

- About 2 billion notifications a day (1.5B push, 400M email, 50M SMS, plus in-app), with campaign bursts of 10× the average.
- Latency: high-priority messages (login codes, security alerts) delivered to the provider within about 2 seconds; transactional within about 30 seconds; marketing can take hours.
- At-least-once processing with deduplication: no notification lost; duplicates rare and harmless.
- Isolation: one channel's or provider's problems don't affect others.
- Highly available ingest: producers can always hand off a notification.

### Out of scope

- Designing the providers themselves (APNs, FCM, email delivery and SMS carriers are external).
- Campaign authoring tools and A/B testing user interfaces.
- Content of notifications (owned by product teams through templates).

## Estimation

**Throughput.**

- 2B/day ÷ 86,400 ≈ 23,000/s on average. Campaign bursts at 10× reach about 170,000/s for push.
- By channel on average: push ≈ 17,000/s, email ≈ 4,600/s, SMS ≈ 600/s.

**Provider limits shape the design** more than our own capacity does:

| Channel | Typical constraint | Consequence |
|---|---|---|
| Push (APNs, FCM) | High throughput over persistent HTTP/2 connections, with per-project quotas and throttling on bursts | Many connections, pacing for big campaigns |
| Email | Per-provider send rates; per-receiving-domain throttling; sender reputation punishes spikes and complaints | Rate shaping per domain, suppression lists, warmed-up IPs |
| SMS | Per-sender-number limits (often single-digit messages per second for a standard number, more for short codes), per-country rules, real cost per message | Pools of numbers, strict rate limits, cost controls |

A campaign of 50 million emails can't be sent in a minute even if our own servers could. It's shaped over minutes to hours.

**Sizing the SMS sender pool.** SMS averages about 600/s, and a burst of login codes (a big app's morning logins, or a password-reset wave) can reach a few thousand a second. If a standard number sends about 1 message a second (an assumption for the estimate; real limits vary by country, carrier and number type), 2,000/s would need about 2,000 numbers. That's why the SMS channel relies on high-throughput senders where a country offers them (short codes, registered sender IDs) plus a pool of numbers per country, and why SMS workers pace per sender rather than per provider account.

**Storage.**

- Delivery log: 2B deliveries × about 500 bytes ≈ 1 TB/day; kept 90 days ≈ 90 TB. A write-heavy, time-ordered workload, suited to a wide-column store.
- Preferences: 1B users × about 1 KB ≈ 1 TB, read on every notification, so cached.
- Device tokens: about 2 billion tokens (several devices per user), about 200 bytes each ≈ 400 GB.
- In-app inbox: capped per user (say the last 200), about 1 KB each.

**Fan-out for audiences.** A campaign to a segment of 50 million users expands to 50 million per-user jobs. That expansion must be a paced batch job, not one giant synchronous loop.

## Storage Schema

**Notification requests** (from producers; relational or key-value):

| Column | Notes |
|---|---|
| `notification_id` | server-generated |
| `producer`, `idempotency_key` | unique together: a retried request returns the same `notification_id` |
| `type` | category, e.g. `security.login_code`, `orders.shipped`, `social.like`, `marketing.weekly` |
| `priority` | `critical`, `high`, `normal`, `bulk` |
| `audience` | user IDs, or a segment ID |
| `data` | template variables |
| `send_at`, `timezone_mode` | null for now; `local` for "9 a.m. local" |
| `status`, `created_at` | |

**Deliveries** (wide-column store, partitioned by `user_id`, clustered by time; also indexed by `delivery_id`):

| Column | Notes |
|---|---|
| `delivery_id` | deterministic: hash of (`notification_id`, `user_id`, `channel`) |
| `user_id`, `channel`, `notification_id`, `type` | |
| `state` | `pending` → `sending` → `sent` → `delivered` / `opened`, or `suppressed`, `failed`, `bounced` |
| `job` | target, rendered message, priority and collapse key: everything needed to re-enqueue the delivery |
| `lease_until` | set when a worker claims the delivery (`sending`) |
| `provider`, `provider_message_id`, `attempts`, `last_error` | |
| `created_at`, `sent_at`, `updated_at` | |

**Preferences** (key-value by `user_id`): opt-ins per category and channel, quiet hours, time zone, language, global unsubscribe, frequency settings.

**Devices** (by `user_id`): `(user_id, device_id, platform, push_token, app_version, last_seen_at, enabled)`.

**Suppression list** (by address): hard-bounced and complaining email addresses, numbers that replied STOP. Checked before every email or SMS.

**Templates** (versioned): per type, per channel, per language.

**Stuck-delivery index** (time-bucketed by `updated_at`): IDs of deliveries in `pending` or `sending`, removed when they reach a final state. The sweeper scans only this, never the whole delivery log.

**Rate limit counters** (Redis): per user per category per window, per provider, per email domain.

**In-app inbox** (by `user_id`): a capped list of rendered notifications with read state.

## High-Level Design

```mermaid
graph LR
  P1[Order service] -->|outbox| ING
  P2[Auth service] --> ING
  P3[Campaign tool] --> ING
  ING[Ingest API<br/>validate, dedup by key,<br/>store, 202] --> K[[Requests topic]]
  K --> EXP[Audience expander<br/>segments to users, paced]
  K --> PROC
  EXP --> PROC[Processor:<br/>preferences, quiet hours,<br/>frequency caps, dedup,<br/>aggregation, template,<br/>channel choice]
  SCH[Scheduler<br/>due index] --> PROC
  PROC --> SCH
  PROC --> QP1[[push: critical]]
  PROC --> QP2[[push: normal/bulk]]
  PROC --> QE1[[email: transactional]]
  PROC --> QE2[[email: bulk]]
  PROC --> QS[[sms]]
  PROC --> IA[(In-app inbox)]
  QP1 --> WP[Push workers] --> APNS[APNs / FCM]
  QP2 --> WP
  QE1 --> WE[Email workers] --> ESP[Email providers]
  QE2 --> WE
  QS --> WS[SMS workers] --> SMS[SMS providers]
  APNS -. feedback .-> CB[Callback handlers]
  ESP -. bounces, opens .-> CB
  SMS -. delivery receipts .-> CB
  CB --> DL[(Delivery log)]
  WP --> DL
  WE --> DL
  WS --> DL
```

1. **Producers** publish notification requests, ideally through their own outbox (8.9) so a request is never lost if the producer crashes after committing its business transaction.
2. **Ingest** validates the request, deduplicates by `(producer, idempotency_key)`, stores it and returns `202 Accepted` with a `notification_id`. It does nothing slow.
3. **The audience expander** turns segments into user IDs in paced batches.
4. **The processor** handles each (notification, user): it checks preferences and suppression, applies quiet hours and frequency caps, deduplicates, aggregates, picks channels, looks up devices and addresses, renders templates, and enqueues one job per delivery on the right channel-and-priority queue. Deferred work (quiet hours, `send_at`) goes to the scheduler.
5. **Channel workers** consume their queues, call providers with per-provider concurrency and rate limits, retries and circuit breakers, and record results.
6. **Callback handlers** take provider feedback (delivered, bounced, invalid token, opened) and update the delivery log, suppression lists and device tokens.
7. **A sweeper** (not drawn) re-enqueues deliveries left `pending` by a processor crash and deliveries whose worker lease expired mid-send, following each channel's retry policy.

## API Design

```
POST /v1/notifications
  headers: Idempotency-Key: order-81723-shipped
  body: {
    "type": "orders.shipped",
    "priority": "high",
    "recipients": { "user_ids": ["u_123"] },          // or { "segment_id": "seg_weekly_active_fr" }
    "data": { "order_id": "81723", "carrier": "DHL", "eta": "2026-12-24" },
    "channels": ["push", "email"],                       // optional: else from type defaults + preferences
    "send_at": null,                                     // or "2026-12-23T09:00:00", "timezone_mode": "local"
    "collapse_key": "order-81723"                        // optional: newer replaces older on the device
  }
  202: { "notification_id": "ntf_9f2c...", "status": "accepted" }

GET  /v1/notifications/{id}                     -> request status and per-channel counts
GET  /v1/users/{id}/deliveries?cursor=...       -> per-user delivery history (support tool)

GET  /v1/users/{id}/preferences
PUT  /v1/users/{id}/preferences
  body: { "categories": { "marketing": { "push": false, "email": true },
                          "social": { "push": true } },
          "quiet_hours": { "start": "22:00", "end": "08:00" }, "timezone": "Europe/Paris" }

POST /v1/users/{id}/devices        { "platform": "ios", "push_token": "...", "app_version": "8.2" }
GET  /v1/users/{id}/inbox?cursor=  -> in-app notifications
POST /v1/users/{id}/inbox/read     { "upto": "..." }

POST /v1/callbacks/{provider}      // provider webhooks: signed, verified, idempotent
```

- Producers pick the **type**; the platform decides channels, timing and rendering from type configuration and user preferences. That keeps policy (frequency caps, quiet hours, unsubscribe rules) in one place instead of in every team's code.
- The API returns **202 Accepted**: acceptance means the request is durably stored and will be processed, not that anything was sent.

## Detailed Design

### Why notifications leave the request path

The naive version, inside the order service's "ship order" handler:

```typescript
await db.orders.markShipped(orderId);
await email.send(user.email, renderShippedEmail(order));    // provider call inside the request
await push.send(user.deviceToken, "Your order shipped");
return { ok: true };
```

Every failure mode of the providers becomes a failure mode of shipping orders:

- **Latency:** providers take tens to hundreds of milliseconds, sometimes seconds. The user's request waits.
- **Availability:** if the email provider is down, either the request fails (and the order state may already be committed) or the email is silently lost.
- **Retries:** if the handler times out after the email went out and the client retries, the user gets two emails.
- **No policy:** every team re-implements preferences, quiet hours and unsubscribe links, inconsistently.
- **No pacing:** a batch job that ships 100,000 orders hits the provider with 100,000 calls at once.

Instead, the order service writes the business change and an outbox row in one transaction; a relay publishes the outbox row as a notification request; the notification platform does the rest asynchronously. The order service's request finishes as soon as its own transaction commits.

### The pipeline: processing one notification for one user

```typescript
export async function processForUser(req: NotificationRequest, userId: string): Promise<void> {
  const typeCfg = await types.get(req.type);                       // defaults: channels, priority, caps
  const prefs = await preferences.getCached(userId);
  if (prefs.globalUnsubscribe && !typeCfg.mandatory) return record(req, userId, "suppressed", "unsubscribed");

  // 1. Channels the user allows for this category, in the type's order of preference.
  const channels = (req.channels ?? typeCfg.defaultChannels).filter((ch) => prefs.allows(req.type, ch));
  if (channels.length === 0) return record(req, userId, "suppressed", "preferences");

  // 2. Aggregation: fold into a pending digest instead of sending now ("Ali and 4 others liked...").
  //    The digest re-enters this function with isDigest set when its window closes.
  if (typeCfg.aggregateWindowSec && !req.isDigest) {
    const folded = await aggregator.add(userId, typeCfg.aggregationKey(req), req, typeCfg.aggregateWindowSec);
    if (folded) return;
  }

  // 3. Quiet hours: defer non-urgent notifications; the scheduler feeds them back in later.
  const now = DateTime.now().setZone(prefs.timezone);
  if (!typeCfg.bypassQuietHours && prefs.inQuietHours(now)) {
    return scheduler.deferUntil(prefs.quietHoursEnd(now), { req, userId });
  }

  // 4. Frequency caps last, so a token is spent only on a notification that is about to go out.
  if (!typeCfg.mandatory && !(await caps.tryConsume(userId, typeCfg.category))) {
    return record(req, userId, "suppressed", "frequency_cap");
  }

  // 5. One delivery per channel, with a deterministic ID so reprocessing can't double-send.
  const priority = req.priority ?? typeCfg.priority;
  for (const channel of channels) {
    const deliveryId = hash(req.notificationId, userId, channel);
    const target = await targets.resolve(userId, channel);           // device tokens, email, phone
    if (!target || (await suppression.has(channel, target))) {
      await deliveries.insertIfAbsent({ deliveryId, userId, channel, state: "suppressed" });
      continue;
    }
    const message = await templates.render(req.type, channel, prefs.language, req.data);
    const job = { deliveryId, channel, priority, target, message, collapseKey: req.collapseKey };

    // The row stores the whole job, so a crash between this insert and the enqueue below
    // leaves a `pending` row that a retry or the sweeper can re-enqueue. Nothing is lost.
    const created = await deliveries.insertIfAbsent({ ...job, userId, state: "pending" });
    if (!created && (await deliveries.get(deliveryId))?.state !== "pending") continue; // already claimed or done
    await queues.enqueue(queueFor(channel, priority), job);  // a duplicate message is harmless: workers claim by CAS
  }
}
```

The insert and the enqueue are two systems, so the code doesn't pretend they're atomic. Instead, the delivery row is the record of intent, and anything still `pending` gets enqueued again; a duplicate queue message costs one failed claim. A sweeper closes the remaining gaps:

```typescript
// Every few seconds, over the stuck-delivery index only.
export async function sweepStuckDeliveries(): Promise<void> {
  for await (const d of deliveries.stuck({ pendingOlderThanSec: 60, now: Date.now() })) {
    if (d.state === "sending") {
      if (d.leaseUntil > Date.now()) continue;                        // a worker still owns it
      // The worker died mid-send: the provider may or may not have accepted the message.
      if (d.channel === "sms") {                                      // at-most-once for SMS
        await deliveries.transition(d.deliveryId, "sending", "failed", { reason: "ambiguous_send" });
        continue;
      }
      if (!(await deliveries.transition(d.deliveryId, "sending", "pending"))) continue; // lost the race
    }
    await queues.enqueue(queueFor(d.channel, d.job.priority), d.job);
  }
}
```

The order of the steps matters. Folding and deferring come before the frequency cap: if the cap were checked first, every like inside an aggregation window would spend a token and the fourth like would be dropped instead of folded, and a deferred notification would be counted twice, once when deferred and again when it comes back.

Each step exists for a reason worth naming in an interview:

- **Preferences** are per category and channel ("marketing by email yes, by push no"), cached because they're read on every notification. Some types are **mandatory** (security alerts, legal notices) and bypass opt-outs and caps.
- **Frequency caps** are checked last, after aggregation and deferral, using a token bucket per user per category (5.13): "at most 3 social pushes an hour, 2 marketing pushes a week". When exceeded, the notification is dropped or demoted to the in-app inbox, never queued for later in a growing pile.
- **Aggregation** collapses bursts: 30 likes in 10 minutes become one notification. The aggregator holds a per-user, per-key window and emits a single combined notification when it closes.
- **Quiet hours** are evaluated in the user's own time zone, deferring non-urgent notifications until the quiet period ends.
- **Channel choice and fallback:** some types say "push; if the user has no enabled device, email". The processor resolves that before enqueueing.
- **Templates** render per channel and language, with variables escaped per channel (HTML for email, plain text for SMS with length limits, payload size limits for push: about 4 KB).

### A queue per channel and priority

Channels differ in speed, rate limits, cost and failure behavior. Putting them in one queue couples them: if the SMS provider slows to a crawl, SMS jobs pile up at the head of the shared queue, workers spend their time waiting on SMS calls, and push notifications behind them wait too. That's head-of-line blocking.

The fix is **bulkheads** (8.6): separate queues and separate worker pools by channel, and within each channel by priority.

| Queue | Consumers | Capacity policy |
|---|---|---|
| `push.critical` | push workers, reserved pool | always has capacity; login codes, security alerts |
| `push.normal` | push workers | transactional and social |
| `push.bulk` | push workers, paced | campaigns; rate-limited so they can't saturate providers |
| `email.transactional` | email workers, reserved IPs | receipts, password resets |
| `email.bulk` | email workers, separate IPs and paced | marketing, kept apart for sender reputation |
| `sms` | SMS workers | strict per-number and per-country rate limits |

Consequences:

- A slow or failing provider backs up only its own queue. Its workers hit timeouts and a circuit breaker opens, while other channels carry on.
- A 50-million-user campaign fills `push.bulk` and `email.bulk`, which are drained at a paced rate. `push.critical` is consumed by its own reserved workers, so a login code still goes out in a second.
- Each queue scales its workers independently on depth and latency.
- Using separate email IPs and domains for bulk and transactional mail means a marketing campaign that generates complaints can't damage the deliverability of password-reset emails.

### Channel workers and providers

A channel worker takes a delivery job and talks to the provider:

```typescript
export async function sendPush(job: DeliveryJob): Promise<void> {
  // Claim the delivery: only one worker may move it from pending to sending.
  const claimed = await deliveries.transition(job.deliveryId, "pending", "sending", { leaseSec: 60 });
  if (!claimed) return;                               // duplicate queue message, or already handled

  if (breaker.isOpen("apns")) {                       // provider is failing: don't pile on
    await deliveries.transition(job.deliveryId, "sending", "pending");
    return queues.retryLater(job, backoffWithJitter(job.attempt));
  }

  try {
    const res = await apns.send(job.target.token, job.message, {
      apnsId: uuidFromHash(job.deliveryId),           // apns-id must be a UUID; derived from our ID for tracing
      collapseId: job.collapseKey ?? job.deliveryId,  // a repeated send replaces instead of stacking
      timeoutMs: 3_000,
    });
    await deliveries.transition(job.deliveryId, "sending", "sent", { providerMessageId: res.id });
  } catch (err) {
    breaker.record("apns", err);
    if (isInvalidToken(err)) {                        // e.g. APNs 410 Unregistered
      await devices.disableToken(job.target.token);
      await deliveries.transition(job.deliveryId, "sending", "failed", { reason: "invalid_token" });
      return;
    }
    if (isRetryable(err) && job.attempt < 5) {
      await deliveries.transition(job.deliveryId, "sending", "pending");
      return queues.retryLater(job, backoffWithJitter(job.attempt)); // 1s, 2s, 4s... with jitter
    }
    await deliveries.transition(job.deliveryId, "sending", "failed", { reason: String(err) });
    await deadLetters.put(job);
  }
}
```

- **Connection reuse:** APNs and FCM are called over long-lived HTTP/2 connections with many concurrent streams; a worker keeps a pool per provider.
- **Rate limits per provider and target:** a token bucket per provider account, per email receiving domain and per SMS sender number. When the bucket is empty, the worker waits rather than getting throttled or blocked.
- **Retries** only for retryable errors (timeouts, 5xx, throttling), with exponential backoff and jitter, a cap on attempts, then a dead-letter queue for inspection (5.11, 8.6).
- **Circuit breakers** stop hammering a failing provider and let a few trial calls detect recovery.
- **Provider failover:** for email and SMS, it's common to have two providers. When the primary's breaker opens, route to the secondary. Push has no alternative to APNs for iOS, so it waits and retries.

**Feedback loops** keep the system healthy:

- **Invalid push tokens** (the app was uninstalled) are reported by APNs and FCM; disable them immediately. Sending to dead tokens wastes capacity and can get the sender throttled.
- **Email bounces and complaints** arrive by webhook; hard bounces and spam complaints go on the suppression list, so the address is never mailed again. Ignoring them destroys sender reputation and deliverability for everyone.
- **SMS opt-outs** (a reply of STOP) are legally binding in many countries and go on the suppression list.
- **Delivery receipts, opens and clicks** update the delivery state for analytics.

### Retries and deduplication

Duplicates can be introduced at every hop, and each hop needs its own defense:

| Where a duplicate comes from | Defense |
|---|---|
| The producer retries its request after a timeout | `Idempotency-Key` on ingest: `(producer, key)` is unique; a retry returns the original `notification_id` (7.6) |
| The same business event is published twice (outbox relays are at-least-once) | The producer derives the key from the event (`order-81723-shipped`), so both publishes share it |
| The processor handles the same request twice (redelivery after a crash) | The deterministic `delivery_id` from (notification, user, channel) with insert-if-absent: the second attempt finds the delivery already exists |
| A queue redelivers a job (at-least-once queues) | The worker's conditional transition `pending → sending`: only one worker can claim a delivery |
| The processor crashes between creating a delivery and enqueueing it | The row stays `pending` with its job stored; a reprocessing attempt or the sweeper enqueues it |
| The worker crashes after the provider accepted the message but before recording `sent` | **Unavoidable ambiguity.** The sweeper finds the expired lease and retries the delivery. Mitigated with collapse IDs on push (the repeat replaces the first on the device) and, for SMS, marking ambiguous sends failed instead of retrying |

That last row deserves an honest answer in an interview: **exactly-once delivery to a user's phone isn't possible**, because providers don't deduplicate on our IDs and a crash between "provider accepted" and "we recorded it" can't be distinguished from "provider never received it". The choice per channel is:

- **Push:** retry (at-least-once), with a collapse identifier so a repeat shows as one notification: `apns-collapse-id` on APNs, and on Android the notification `tag`, which replaces a notification already in the drawer. FCM's `collapse_key` is different: it only collapses messages still queued for an offline device.
- **Email:** retry; a rare duplicate email is tolerable for transactional mail, and some providers accept an idempotency key to deduplicate on their side.
- **SMS:** each message costs money and a duplicate login code confuses people, so ambiguous sends are often not retried automatically (at-most-once), and the user can request a new code.

### User preferences and frequency limits

Users decide what they get; the platform enforces it uniformly:

- **Categories, not types.** Users see a handful of categories (security, account, orders, social, recommendations, marketing). Each notification type belongs to one, and some categories are mandatory.
- **Channels per category,** with sensible defaults and regulatory constraints (marketing email requires opt-in in many jurisdictions; every marketing email must carry a working unsubscribe link and header).
- **Quiet hours** in the user's time zone, with critical types exempt.
- **Frequency caps** per category, enforced by token buckets, plus a global cap on all non-mandatory notifications per day. A good default stops one team's experiment from sending ten pushes an hour.
- **Smart suppression:** don't push "new message from Ali" if the user is currently active in the app and has already seen it; the in-app inbox shows it instead.

Preferences are read on every notification, so they're cached with short TTLs and invalidated on change. An unsubscribe must take effect quickly. Notifications already in queues are re-checked against preferences just before sending for categories where that matters (marketing).

### Scheduling and priorities

**Scheduled sends** (`send_at` in the future) and **deferrals** (quiet hours, aggregation windows) go to a scheduler (5.17): rows with a due time indexed for efficient scans, or time-bucketed delay queues. A scheduler worker claims due items with a lease (`FOR UPDATE SKIP LOCKED`) and feeds them back into the processor. Items are re-checked against preferences when they come due, since a user might have unsubscribed in between.

**"9 a.m. local time"** for a global audience is a campaign that releases each user at their own 9 a.m. The expander groups users by time zone and schedules one batch per zone, so the work is spread across 24+ hours instead of 50 million jobs due at once. Daylight saving changes are handled by storing the user's IANA time zone (`Europe/Paris`), not a fixed UTC offset.

**Priorities** are enforced by separate queues and reserved worker capacity, not by a priority field in one shared queue that every worker has to scan. Campaigns are **paced**: the expander releases users at a controlled rate (say 20,000 a second), tuned to provider limits and to the backend load that the notification will cause. A push to 50 million users that all open the app within a minute is a self-inflicted traffic spike on the app's own servers.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| SMS provider slow or down | SMS backlog | Separate queue and workers; circuit breaker; failover to a second provider; other channels unaffected |
| Campaign to 50M users | Huge queue and backend spike | Paced expansion; bulk queues separate from critical; reserved capacity for critical; release by time zone |
| Processor or worker crash mid-batch | Redelivered requests, or deliveries left `pending` or `sending` | Deterministic delivery IDs with insert-if-absent; re-enqueue of `pending` rows; conditional state transitions; a lease sweeper |
| Ambiguous provider timeout | Possible duplicate or loss | Per-channel policy: collapse IDs for push; no automatic retry for ambiguous SMS |
| Preference cache stale | A notification after unsubscribing | Short TTLs, invalidation on change, re-check before sending marketing |
| Dead tokens and bad addresses | Wasted sends, throttling, reputation damage | Process feedback: disable tokens, suppression lists for bounces, complaints and STOP |
| Ingest overloaded | Producers can't hand off | Ingest is thin (validate, store, publish), horizontally scaled; producers keep an outbox and retry |
| A buggy producer sends in a loop | Users spammed | Per-producer and per-type rate limits; global per-user caps; a kill switch per notification type |

## Distinctive Component

**The per-user processing step feeding isolated channel queues.** Every notification passes through one place that knows the user (preferences, quiet hours, caps, aggregation, suppression, devices) and turns it into deliveries with deterministic IDs. Those deliveries land on queues separated by channel and priority, consumed by workers that respect each provider's limits and failure behavior. The first part makes notifications welcome; the second makes them reliable and keeps one channel's problems away from the others.

## With More Time

- **Send-time optimization:** choose each user's send time from when they usually engage.
- **Channel optimization:** learn which channel each user responds to.
- **Rich push:** images, actions, and live activity updates.
- **Webhook channel** for business customers, with signatures and retries (8.3).
- **Analytics:** delivery, open and click funnels per type, and alerts when a type's open rate collapses or complaint rate spikes.
- **Multi-region:** regional ingest and workers, with provider endpoints per region and data residency for personal data.
- **Localization pipeline** for templates, with fallback languages.

## Trade-offs

- **Asynchronous platform vs inline sends:** producers are isolated from provider latency and failures, and policy lives in one place. The cost is a platform to run and an extra hop of latency, kept small for critical queues.
- **Queues per channel and priority vs one queue:** isolation and reserved capacity. The cost is more queues and worker pools to operate.
- **At-least-once with collapse IDs vs at-most-once:** push and email favor not losing messages; SMS favors not duplicating. The choice is per channel, made deliberately.
- **Central preferences and caps vs per-team logic:** consistent user experience and regulatory compliance. The cost is that teams must model their notifications as types and categories.
- **Aggregation vs immediacy:** fewer, better notifications. The cost is a delay of up to the aggregation window.
- **Paced campaigns vs fastest possible send:** protects providers, sender reputation and the app's own backend. The cost is campaigns taking minutes to hours.

## Gotchas

- **Sending from inside the request path.** Provider latency and outages become your API's latency and outages, and retries duplicate messages. Write an outbox row with the business change and let the platform send asynchronously.
- **Duplicate notifications on retry with no idempotency key.** Producers, relays, queues and workers all retry. Use an idempotency key at ingest, deterministic delivery IDs, conditional state transitions in workers, and collapse IDs on push.
- **One queue for every channel, so a slow SMS provider delays push.** Separate queues and worker pools per channel and priority, with circuit breakers per provider and reserved capacity for critical messages.
- **Ignoring provider feedback** (invalid tokens, bounces, complaints, STOP replies).
- **Quiet hours computed in server time** instead of the user's time zone.
- **Campaigns released all at once,** overwhelming providers and the app's own servers.
- **Claiming exactly-once delivery** to the device.

## Interview Questions

**Q (High): The checkout service wants to email a receipt. Why shouldn't it just call the email provider in its request handler?**

Answer: Because then the provider's latency and availability become checkout's. A slow provider slows checkout, an outage either fails checkout or loses the email, and a client retry after a timeout sends two receipts. Every team would also re-implement preferences and unsubscribe rules. Instead, checkout writes an outbox row in the same transaction as the order, a relay publishes it to the notification platform, which accepts it with 202 and processes it asynchronously with retries, preferences and rate limits.

The trap: "Call the email API right after the order commits, and wrap it in a try/catch": the provider's latency and outages become checkout's, and a client retry sends a second receipt.

**Q (High): A producer retries after a timeout, and users get two notifications. How do you fix it?**

Answer: Make every hop idempotent. The producer sends an `Idempotency-Key` derived from the business event (`order-81723-shipped`); ingest stores `(producer, key)` uniquely and returns the original `notification_id` for retries. The processor creates deliveries with a deterministic ID from (notification, user, channel) using insert-if-absent. Workers claim a delivery with a conditional `pending → sending` transition, so redelivered queue messages are ignored. If the processor crashed after creating a delivery but before enqueueing it, the `pending` row is enqueued again by the retry or a sweeper. For the remaining ambiguity (a worker crash after the provider accepted), push uses collapse identifiers so a repeat replaces the first.

The trap: "Retry with exponential backoff" and nothing else: duplicate notifications on retry with no idempotency key, or a key checked but recorded after the send.

**Q (High): The SMS provider becomes very slow. What happens to push notifications?**

Answer: Nothing, if channels are isolated. Each channel and priority has its own queue and worker pool, so SMS jobs back up only in the SMS queue. SMS workers hit timeouts, a circuit breaker opens for that provider, and traffic fails over to a secondary SMS provider if one is configured, or waits with backoff. Push workers keep consuming the push queues at full speed.

The trap: "Add more workers to the notification queue": with one queue for every channel, the new workers also get stuck on slow SMS calls and push still waits behind them.

**Q (High): Walk through what happens to one notification request.**

Answer: Ingest validates it, deduplicates by idempotency key, stores it and returns 202. If it targets a segment, the expander turns it into users in paced batches. For each user, the processor checks preferences and suppression, applies frequency caps and quiet hours in the user's time zone, aggregates if the type allows it, picks channels and falls back where needed, resolves devices and addresses, renders templates and creates deliveries with deterministic IDs on the right channel-and-priority queue. Workers send through providers with rate limits, retries and circuit breakers, and callbacks update delivery state, disable dead tokens and suppress bounced addresses.

The trap: Skipping the per-user policy step, so preferences, caps and quiet hours end up scattered across producers.

**Q (High): How do user preferences and frequency limits work?**

Answer: Preferences are per category and channel (users see a handful of categories, not every type), plus quiet hours and a time zone, cached and invalidated on change. Some categories, like security, are mandatory. Frequency caps are token buckets per user per category, plus a global daily cap, checked in the processor. When a cap is hit, the notification is dropped or demoted to the in-app inbox rather than queued. Bursts are aggregated into one notification, and marketing is re-checked against preferences just before sending.

The trap: Letting each producer decide how often to notify, so users get ten pushes an hour from different teams.

**Q (Medium): Marketing wants to push to 50 million users at 9 a.m. local time. How?**

Answer: The expander groups the segment by time zone and schedules a batch per zone, so the campaign rolls around the world over a day. Each batch is released at a paced rate onto the bulk push queue, which has its own workers and rate limits and can't consume the capacity reserved for critical notifications. Pacing also protects the app's backend from tens of millions of users opening it in the same minute. Users are re-checked against preferences and caps when their batch comes due.

The trap: Enqueueing 50 million jobs at once on the same queue as login codes.

**Q (Medium): How do you handle priorities so a login code is never stuck behind a newsletter?**

Answer: With separate queues and reserved capacity, not a priority field. Critical notifications go to their own queue per channel, consumed by a dedicated worker pool that's never used for bulk work, with their own provider connections and, for email, separate sending IPs. Bulk queues are paced and can be slowed or paused under pressure. Monitoring alerts on critical queue latency, not just depth.

The trap: One queue with a priority field, where workers still get stuck on slow bulk jobs, or bulk traffic using up provider rate limits.

**Q (Medium): A user uninstalls the app. What should happen to their push notifications?**

Answer: The next push to that token returns an error from the provider (APNs responds with 410 Unregistered; FCM says the token is not registered). The worker marks the delivery failed with reason "invalid token" and disables that token in the devices table, so it's never used again. If the user has no remaining enabled devices, types with a fallback channel go to email instead. Tokens are also refreshed when the app registers again.

The trap: Ignoring provider feedback and continuing to send to dead tokens, which wastes capacity and can get the sender throttled.

**Q (Medium): Can you guarantee a notification is delivered exactly once?**

Answer: Not to the device. We can process exactly-once effectively (idempotency keys, deterministic delivery IDs, conditional state transitions), but providers don't deduplicate on our IDs, and if a worker crashes after the provider accepted a message but before recording it, we can't tell whether it was sent. So the choice is per channel: push retries with a collapse identifier (APNs collapse ID, Android notification tag) so a repeat replaces the earlier one; email retries, accepting a rare duplicate; SMS often doesn't retry ambiguous sends, because duplicates cost money and confuse people.

The trap: Claiming exactly-once delivery end to end.

**Q (Low): How do you track whether notifications were delivered and opened?**

Answer: Each delivery has a state machine in the delivery log: pending, sending, sent, then delivered, opened or clicked, or failed, bounced, suppressed. Workers record sends; provider webhooks (verified signatures, idempotent processing) record delivery receipts and bounces; tracked links and app events record opens and clicks. Aggregates per type feed dashboards and alerts, for example on a spike in bounces or a collapse in open rate after a template change.

The trap: Treating "the provider returned 200" as "the user received it".

**Q (Low): A bug in one team's service starts sending the same notification in a loop. How do you limit the damage?**

Answer: Several layers catch it. Per-user frequency caps stop any one user getting more than a few per category. Per-producer and per-type rate limits flag and throttle the abnormal volume. Aggregation and collapse keys merge repeats. And each notification type has a kill switch operators can flip to stop it immediately while the team fixes the bug.

The trap: Having no limits on the platform side, trusting every producer to behave.

## Mid vs Senior vs Staff

- **Mid-level:** asynchronous sending through a queue, workers per channel, templates and preferences, and retries. The basic pipeline is right.
- **Senior:** queues isolated by channel and priority with reserved capacity; idempotency at every hop with deterministic delivery IDs; circuit breakers and provider failover; frequency caps, quiet hours in user time zones and aggregation; feedback handling for tokens, bounces and opt-outs; paced campaigns.
- **Staff:** treats notifications as a shared platform with governance: types and categories owned centrally, kill switches, abuse limits on producers, sender reputation as an asset to protect, regulatory requirements (opt-in, unsubscribe, STOP), the backend impact of campaigns, an honest per-channel delivery-guarantee policy, and metrics that measure whether notifications help or annoy users.

## Self-Assessment

- [ ] Explain why notifications must leave the request path and how the outbox pattern hands them off.
- [ ] Draw the pipeline from producer to provider callback.
- [ ] Design queues by channel and priority and explain how they prevent head-of-line blocking.
- [ ] List every hop where a duplicate can appear and the defense at each.
- [ ] Explain why exactly-once delivery to a device isn't possible and choose a policy per channel.
- [ ] Design preferences, frequency caps, quiet hours and time-zone-aware campaigns.

## Links

- **Reuses:** [5.11 Message queue](../phase-05-building-blocks/11-message-queue.md), [5.13 Rate limiter](../phase-05-building-blocks/13-rate-limiter.md), [5.17 Task scheduler](../phase-05-building-blocks/17-task-scheduler.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md), [8.6 Resilience patterns](../phase-08-apis-and-architecture/06-resilience-patterns.md)
- **Next:** [11.12 Yelp (proximity service)](12-yelp.md)
