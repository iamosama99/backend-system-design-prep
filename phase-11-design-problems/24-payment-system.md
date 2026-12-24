# 11.24 Payment System

## Quick Reference

| | |
|---|---|
| Core problem | Move money correctly between buyers, sellers and the platform through external payment providers that are slow, asynchronous and sometimes wrong, so that no one is ever charged twice, no money is lost, and every cent can be explained years later |
| Idempotency | Every request that moves money carries an **idempotency key**, stored with the result in the same transaction as the work. Calls to the provider reuse our **attempt ID** as the provider's idempotency key, so a timed-out call is retried, never duplicated |
| State machine | Payments move through explicit states (`created → authorizing → authorized → capturing → captured`, plus `requires_action`, `failed`, `unknown`, `refunded`), changed only by **conditional updates** from the expected state |
| Provider integration | Synchronous calls return a first answer; the final outcome often arrives by **webhook**. Webhooks are verified, stored, deduplicated and applied through the state machine; payments stuck in a pending state are **polled** |
| Ledger | **Double-entry and append-only:** every movement is a transaction of entries whose debits equal credits. Balances are sums of entries, never edited in place. Corrections are new reversing entries. Ledger tables live **in the same database shard as the payments** they record, so a state change and its entries commit together |
| Reconciliation | Daily matching of our ledger against the provider's settlement reports and bank statements; every mismatch becomes a tracked break, fixed with new entries |
| Biggest traps | Retrying a charge without an idempotency key; updating balances in place instead of appending ledger entries; trusting provider callbacks with no reconciliation |

## What's Being Tested

A payment system is judged on correctness under failure, not on throughput. The interviewer wants to see:

- **Idempotency everywhere money moves** (7.6): from the checkout service to us, from us to the provider, and from the provider's webhooks back to us. Network timeouts are where double charges come from.
- **Handling unknown outcomes.** A timed-out call to a provider may or may not have charged the card. Strong candidates design for "unknown" as an explicit state.
- **Ledger design:** double-entry bookkeeping, immutability, integer money, and how balances relate to entries. Interviewers who've worked on payments probe this hard.
- **State machines with safe concurrent transitions** (6.5): a capture request and a webhook racing must not both win.
- **Asynchronous integration** (8.3): webhooks with signatures, retries and out-of-order delivery, plus a polling fallback.
- **Consistency across services without 2PC** (7.7): sagas between orders, payments and inventory, and the outbox for events (8.9).
- **Reconciliation:** the external world is the final truth, and the system must check itself against it daily.

## Try It First

Attempt this in 45 minutes before reading on: design the payment system for an online marketplace with 10 million orders a day. Buyers pay by card through external payment service providers (PSPs). The platform takes a 10% fee, and sellers are paid out daily. Support authorisation at checkout, capture at shipment, refunds, and a way to prove every balance is correct.

## Requirements

### Functional

- Accept payments for orders by card and wallet methods through one or more PSPs.
- Authorise at checkout; capture when the order ships; cancel authorisations for cancelled orders.
- Full and partial refunds.
- Track each seller's balance and pay sellers out daily, after a holding period.
- Record the platform's fees and the PSP's fees.
- Notify the order service and the buyer of payment outcomes.

### Non-functional

- **Correctness first:** never charge twice, never lose a payment, never pay a seller twice.
- 10 million payments/day: about 115/s on average, about 2,000/s at peak (holiday sales).
- Payment API latency is dominated by the PSP (hundreds of ms to seconds); our own overhead should be under 100 ms.
- Every balance must be explainable from immutable records, kept for 7–10 years.
- High availability for accepting payments; temporary delays in captures and payouts are acceptable.
- PCI DSS compliance: card numbers never touch our servers.

### Out of scope

- Card network internals (acquirers, issuers, interchange) beyond what the PSP exposes.
- Fraud models in depth (a risk check is a step in the flow).
- Tax calculation and invoicing.

## Estimation

**Volume.**

- 10M payments/day ≈ 115/s average; 10–20× at peak sales ≈ **2,000/s**.
- Each payment produces several operations: authorise, capture, possibly refund, plus webhooks: around 5 provider interactions per payment, about **10,000/s** at peak.
- These are small numbers for a database. The design problem is correctness, not scale.

**Ledger.**

- Each payment generates 2–4 ledger transactions (capture, settlement, payout, fees), each with 2–4 entries: about **10 entries per payment**.
- 10M × 10 = **100 million entries/day**, about 1,200/s on average and 20,000/s at peak.
- At about 150 bytes per entry, that's 15 GB/day, about **5.5 TB/year**, kept for up to 10 years: tens of TB. Partitioned by time, with old partitions moved to cheaper storage but still queryable.

**Hot accounts.** The platform's fee revenue account and the PSP receivable account appear in nearly every transaction: up to 2,000 updates a second on one balance row at peak. That's a contention problem to design around (below).

**Money at stake.** At an average order of $50, that's $500 million a day. A bug that double-charges 0.1% of payments costs $500,000 a day and a great deal of trust. This is why every step below is about not doing things twice or not at all.

## Storage Schema

A relational database with strong transactional guarantees (Postgres, or a distributed SQL store such as Spanner or CockroachDB when one node isn't enough).

**One shard holds everything one payment touches.** Payments, attempts, refunds, the outbox and the ledger tables are in the same database, sharded by `merchant_id`. A payment, its ledger entries and the merchant's `merchant_payable` account are therefore always on one shard, so a state transition and its ledger transaction commit in one local transaction, with no distributed commit. Platform-side accounts that appear in every transaction (`psp_receivable`, `fee_revenue`, `bank_cash`) are split **per shard** (`fee_revenue@shard_07`); the platform's real balance is the sum over shards, computed in reporting. At 2,000 payments a second, a handful of shards is plenty; one Postgres primary may even do.

**Payments:**

| Table | Key | Columns |
|---|---|---|
| `payments` | `payment_id` | `order_id` (unique), `buyer_id`, `merchant_id`, `amount_minor`, `currency`, `state`, `captured_minor`, `refunded_minor`, `psp`, `psp_payment_ref`, `version`, `created_at`, `updated_at` |
| `payment_attempts` | `attempt_id` | `payment_id`, `operation` (authorize, capture, refund, void), `amount_minor`, `state`, `psp_request`, `psp_response`, `created_at` |
| `idempotency_keys` | `(client_id, key)` | `request_hash`, `status` (in_progress, completed), `response`, `resource_id`, `created_at`, `expires_at` |
| `psp_events` | `(psp, event_id)` | `payload`, `signature_ok`, `received_at`, `processed_at` |
| `refunds` | `refund_id` | `payment_id`, `amount_minor`, `state`, `reason` |
| `outbox` | `event_id` | `type`, `payload`, `created_at`, `published_at` |

**Ledger** (same database and shard as the payment tables; insert-only: the application's database role has no `UPDATE` or `DELETE` on these tables; entries are partitioned by month inside each shard so old months can move to cheaper storage):

| Table | Key | Columns |
|---|---|---|
| `accounts` | `account_id` (platform accounts per shard, e.g. `fee_revenue@shard_07`) | `type` (asset, liability, revenue, expense), `owner` (merchant, platform, PSP), `currency` |
| `ledger_transactions` | `txn_id` (deterministic, e.g. `capture:pay_123`) | `kind`, `source_ref`, `effective_at`, `created_at`, `description` |
| `ledger_entries` | `entry_id` | `txn_id`, `account_id`, `direction` (debit, credit), `amount_minor` (always positive), `currency`, `created_at` |
| `account_balances` | `account_id` (or `(account_id, slot)` for hot accounts) | `balance_minor`, `version`, `as_of_entry` |

**Reconciliation:**

| Table | Columns |
|---|---|
| `settlement_lines` | imported from PSP reports: `psp`, `psp_ref`, `our_ref`, `type`, `gross_minor`, `fee_minor`, `net_minor`, `currency`, `settlement_batch`, `settled_on` |
| `bank_lines` | imported bank statements: `bank_ref`, `amount_minor`, `currency`, `value_date`, `description` |
| `recon_breaks` | `break_id`, `kind`, `refs`, `amount_minor`, `status` (open, auto_resolved, resolved), `opened_at`, `owner` |

**Payouts:** `payouts(payout_id, merchant_id, amount_minor, currency, state, bank_ref, period)`.

## High-Level Design

```mermaid
graph LR
  CO[Checkout / order service] -->|Idempotency-Key| API[Payment API]
  API --> PS[Payment service<br/>state machine]
  PS --> LED[Ledger module<br/>inside payment service]
  PS --> DB[(Payments DB, sharded by merchant<br/>payments + ledger + outbox<br/>one local transaction)]
  LED --> DB
  PS --> RISK[Risk check]
  PS --> EX[PSP adapters<br/>attempt ID as PSP idempotency key]
  EX --> PSP1[PSP A]
  EX --> PSP2[PSP B]
  PSP1 -->|webhooks| WH[Webhook receiver<br/>verify, insert psp_events, ack]
  WH --> DB
  EVP[Event processor<br/>psp_events where processed_at is null] --> DB
  DB -->|outbox| K[[Kafka: payment events]]
  K --> CO
  K --> NOTIF[Notifications]
  POLL[Pending-payment poller] --> EX
  REC[Reconciliation jobs] --> DB
  REC --> SFTP[PSP settlement reports]
  REC --> BANK[Bank statements]
  PAY[Payout service] --> LED
  PAY --> BANKAPI[Bank / payout partner]
```

- **The payment API** is called by the checkout and order services (never directly by browsers for anything except the PSP's hosted card fields).
- **The payment service** owns the payment state machine. It creates attempts and calls PSPs through adapters that translate a common interface into each PSP's API.
- **Webhooks** from PSPs are verified, stored in `psp_events` and acknowledged quickly. An event processor then applies every row not yet marked processed through the same state machine.
- **The ledger module** (a library in the payment service, not a separate service) records every money movement as balanced, immutable entries in the same database transaction as the state change that caused it.
- **Events** (payment authorised, captured, failed) go out through the outbox to Kafka for the order service and notifications.
- **Reconciliation and payouts** run as scheduled jobs against PSP reports, bank statements and the ledger.

## API Design

```
POST /v1/payments
  headers: Idempotency-Key: 7c1e...-order_8812
  body: { "order_id": "order_8812", "amount_minor": 4999, "currency": "EUR",
          "payment_method_token": "pm_tok_...",      // from the PSP's hosted fields; no card numbers
          "capture": "manual", "merchant_id": "m_17" }
  201: { "payment_id": "pay_123", "state": "authorized" }
  202: { "payment_id": "pay_123", "state": "requires_action", "redirect_url": "https://psp.example/3ds/..." }
  202: { "payment_id": "pay_123", "state": "processing" }     // outcome pending; will be sent as an event
  409: { "error": "idempotency_key_in_use" }                 // same key, request still in progress
  422: { "error": "idempotency_key_reused_with_different_request" }

POST /v1/payments/{id}/capture   { "amount_minor": 4999 }   + Idempotency-Key
POST /v1/payments/{id}/cancel                               + Idempotency-Key
POST /v1/payments/{id}/refunds   { "amount_minor": 1500, "reason": "item_damaged" } + Idempotency-Key
GET  /v1/payments/{id}

POST /webhooks/psp/{psp}          (from the PSP; signature header verified)
  200 once stored
```

- **Amounts are integers in minor units** (cents) with an explicit currency. Floating point can't represent 0.1 exactly, and rounding errors in money accumulate into reconciliation breaks.
- **Every mutating endpoint requires an `Idempotency-Key`.** Reusing a key with a different body is an error, not a silent replay of the wrong result.
- `processing` is an honest answer when the PSP hasn't decided yet. The order service learns the outcome from an event.

## Detailed Design

### Idempotent payment requests

**The failure that causes double charges.** The checkout service calls `POST /payments`. We charge the card, and the response is lost (a timeout, a load balancer reset, a deploy). The checkout service retries. Without idempotency, the retry creates a second payment and charges the card again. Every layer that retries (the browser, the checkout service, our PSP adapter) can do this.

**Idempotency keys (7.6).**

- The caller generates a key per intended operation, typically derived from the business action (`order_8812:pay`), and sends it with every retry.
- We store the key with a hash of the request and the eventual response, **in the same transaction** that creates the payment. Either both exist or neither does.
- A retry with a completed key returns the stored response without doing anything.
- A retry while the first request is still in progress gets `409`, and the caller retries later. The claim is an `INSERT ... ON CONFLICT DO NOTHING` on the key, so the unique constraint, not a prior read, decides which of two concurrent requests proceeds.
- A key reused with a different request body is rejected, which catches client bugs.
- `order_id` is also unique on `payments`: a second safety net at the business level.

```typescript
export async function createPayment(clientId: string, key: string, req: CreatePaymentRequest): Promise<ApiResponse> {
  const hash = sha256(canonicalJson(req));

  // Phase 1: claim the key and create the payment in one transaction.
  const claimed = await db.tx(async tx => {
    const paymentId = newId("pay");
    // The INSERT is the claim. A concurrent request with the same key blocks here until the
    // first transaction commits, then inserts nothing. (SELECT ... FOR UPDATE can't do this:
    // there is no row to lock yet, so both requests would see "no key" and both proceed.)
    const ins = await tx.exec(
      `INSERT INTO idempotency_keys (client_id, key, request_hash, status, resource_id, expires_at)
       VALUES ($1, $2, $3, 'in_progress', $4, now() + interval '7 days')
       ON CONFLICT (client_id, key) DO NOTHING`, [clientId, key, hash, paymentId]);
    if (ins.rowCount === 0) {
      const existing = await tx.one(
        `SELECT request_hash, status, response FROM idempotency_keys WHERE client_id = $1 AND key = $2`, [clientId, key]);
      if (existing.request_hash !== hash) return { reply: { status: 422, body: { error: "idempotency_key_reused_with_different_request" } } };
      if (existing.status === "completed") return { reply: existing.response };       // replay
      return { reply: { status: 409, body: { error: "idempotency_key_in_use" } } };
    }
    await tx.exec(`INSERT INTO payments (payment_id, order_id, amount_minor, currency, merchant_id, state, version)
                   VALUES ($1, $2, $3, $4, $5, 'created', 0)`,
                  [paymentId, req.orderId, req.amountMinor, req.currency, req.merchantId]);
    // order_id is UNIQUE: the same order under a different key fails here, rolls back the key
    // too, and is mapped to 409 with the existing payment_id.
    return { paymentId };
  });
  if ("reply" in claimed) return claimed.reply;

  // Phase 2: talk to the PSP (outside the DB transaction), then record the response with the key.
  const result = await authorize(claimed.paymentId, req);
  const reply = toApiResponse(result);
  await db.exec(`UPDATE idempotency_keys SET status = 'completed', response = $3 WHERE client_id = $1 AND key = $2`,
                [clientId, key, reply]);
  return reply;
}
```

If the process crashes between phases, the key stays `in_progress` with a payment in `created` or `authorizing`. A recovery job finds such payments, resolves their real state with the PSP (below), and completes the key, so the caller's next retry gets the true outcome instead of a new charge.

**Idempotency toward the PSP.** The same failure exists one hop further: we call the PSP to authorise, and our call times out. Did the PSP charge the card? We don't know. So:

- Each call to the PSP is recorded first as a `payment_attempt` with its own ID, in state `pending`.
- The attempt ID is sent as the **PSP's idempotency key** (all major PSPs support one). Retrying with the same key returns the original result instead of charging again.
- On a timeout, the attempt goes to **`unknown`**, not `failed`. We retry the same attempt with the same key, or query the PSP for the attempt's status. We never create a new attempt for an operation whose outcome is unknown, because a new attempt has a new key, and that's exactly how a double charge happens.
- Only a definite failure from the PSP (card declined) ends the attempt and allows a new one, for example with another payment method.

### The payment state machine

Each payment has an explicit state, and only defined transitions are allowed:

```mermaid
stateDiagram-v2
  [*] --> created
  created --> authorizing
  authorizing --> requires_action: 3-D Secure needed
  requires_action --> authorizing: customer completed challenge
  authorizing --> authorized
  authorizing --> failed: declined
  requires_action --> failed: challenge failed or abandoned
  authorizing --> unknown: timeout
  unknown --> authorized: status check / webhook
  unknown --> failed: status check / webhook
  authorized --> capturing
  authorized --> canceled: order cancelled (void)
  authorized --> expired: not captured in time
  capturing --> captured
  capturing --> authorized: capture declined
  capturing --> unknown_capture: timeout
  unknown_capture --> captured
  unknown_capture --> authorized: PSP has no capture
  captured --> partially_refunded
  captured --> refunded
  partially_refunded --> partially_refunded: another partial refund
  partially_refunded --> refunded
  failed --> [*]
```

**Authorise vs capture.** Authorisation reserves the amount on the buyer's card; capture actually takes it. A marketplace authorises at checkout and captures at shipment, so a cancelled or unavailable order is voided rather than refunded. Authorisations expire after about 7 days, so orders that ship late need a re-authorisation or an earlier capture.

**Transitions are conditional updates.** Several actors can change a payment at once: the API (capture requested), a webhook (PSP says captured), the poller (status check). Each transition is an update that succeeds only from the expected state and version:

```typescript
const ALLOWED: Record<PaymentState, PaymentState[]> = {
  created: ["authorizing"],
  authorizing: ["authorized", "failed", "requires_action", "unknown"],
  requires_action: ["authorizing", "failed"],
  unknown: ["authorized", "failed"],
  authorized: ["capturing", "canceled", "expired"],
  capturing: ["captured", "unknown_capture", "authorized"],    // capture declined -> still authorized
  unknown_capture: ["captured", "authorized"],
  captured: ["partially_refunded", "refunded"],
  partially_refunded: ["partially_refunded", "refunded"],
  failed: [], canceled: [], expired: [], refunded: [],
};

export async function transition(tx: Tx, paymentId: string, from: PaymentState, to: PaymentState,
                                 effects: (tx: Tx) => Promise<void>): Promise<boolean> {
  if (!ALLOWED[from].includes(to)) throw new IllegalTransition(from, to);
  const updated = await tx.exec(
    `UPDATE payments SET state = $3, version = version + 1, updated_at = now()
     WHERE payment_id = $1 AND state = $2`, [paymentId, from, to]);
  if (updated.rowCount === 0) return false;                // someone else moved it first: re-read and decide
  await effects(tx);                                        // ledger entries + outbox event, same transaction
  return true;
}
```

- **No lost updates:** `WHERE state = $2` makes the check and the write one atomic step (6.5). If a webhook moved the payment to `captured` while the API was also capturing, one of them updates zero rows, re-reads, and sees there's nothing left to do.
- **Effects in the same transaction:** the ledger entries and the outbox event for a transition commit with the state change (8.9). There's no window where a payment is `captured` but the ledger or the order service doesn't know.
- **Out-of-order events:** a webhook saying "authorized" arriving after "captured" is simply not an allowed transition from `captured`, so it's recorded and ignored.

### Provider integration and asynchronous callbacks

PSPs are external systems with their own timing:

- **Synchronous responses** often give a final answer (authorised or declined) within a second or two. Sometimes they say "pending" (bank transfers, some wallets, fraud review at the PSP).
- **3-D Secure** and similar flows need the buyer to complete a challenge in their browser, so the payment waits in `requires_action` and finishes later.
- **Webhooks** deliver final outcomes and later events: captured, settled, refunded, disputed (chargebacks), sometimes days later.

**Receiving webhooks (8.3):**

1. **Verify the signature** with the PSP's shared secret (an HMAC over the body and a timestamp, rejecting old timestamps). An unverified webhook is a way for anyone to mark their own payment as paid.
2. **Store the raw event** in `psp_events`, keyed by the PSP's event ID. A duplicate delivery hits the primary key and is acknowledged without reprocessing.
3. **Acknowledge quickly** with `200`. PSPs retry webhooks that time out or fail, so slow processing creates duplicate deliveries.
4. **Process from the table, not from a separate queue:** an event processor repeatedly claims rows with `processed_at IS NULL`, looks up the payment by our reference, maps the event to a state transition, applies it with the conditional update, and sets `processed_at`, all in one transaction. If the transition isn't allowed from the current state (stale or out-of-order), it records that and marks the row processed anyway.

Publishing to a queue after the insert would be a dual write: if the publish failed, the PSP's retry would hit the duplicate check and be acknowledged, and the event would never be processed. With the stored row as the only record, a crash at any point leaves the row unprocessed, and the next pass picks it up.

```typescript
export async function receiveWebhook(psp: string, rawBody: Buffer, headers: Headers): Promise<number> {
  if (!verifySignature(psp, rawBody, headers)) return 401;
  const ev = parseEvent(psp, rawBody);
  await db.exec(
    `INSERT INTO psp_events (psp, event_id, payload, received_at) VALUES ($1, $2, $3, now())
     ON CONFLICT (psp, event_id) DO NOTHING`, [psp, ev.id, rawBody.toString()]);
  return 200;                                     // acknowledged once stored, whether new or duplicate
}

// Event processor: runs continuously on each shard (woken by LISTEN/NOTIFY or a short poll).
export async function processPspEvents(): Promise<void> {
  await db.tx(async tx => {
    const rows = await tx.many(
      `SELECT psp, event_id, payload FROM psp_events WHERE processed_at IS NULL
       ORDER BY received_at LIMIT 100 FOR UPDATE SKIP LOCKED`);       // workers don't collide
    for (const row of rows) {
      await applyPspEvent(tx, parseStoredEvent(row));                   // conditional transition + ledger + outbox
      await tx.exec(`UPDATE psp_events SET processed_at = now() WHERE psp = $1 AND event_id = $2`,
                    [row.psp, row.event_id]);
    }
  });
}
```

**Never trust the browser redirect.** After 3-D Secure, the buyer's browser returns to our site with a "success" URL. Anyone can type that URL. We only treat a payment as authorised after confirming with the PSP server-to-server (a status call or the webhook).

**Polling as a safety net.** Webhooks get lost (misconfigured endpoints, outages on either side, PSP bugs). A poller finds payments in `authorizing`, `unknown`, `capturing` or `requires_action` older than a few minutes and asks the PSP for their status by our attempt ID, with backoff. That bounds how long any payment can stay ambiguous, without depending on webhooks arriving.

**Multiple PSPs.** Adapters behind one interface allow routing by method, country and cost, and failover when a PSP is degraded (8.6 circuit breakers). The rule doesn't change: a payment whose attempt at PSP A is `unknown` must be resolved at A before trying B, or the buyer may be charged by both.

### The double-entry ledger

**Why not a balance column.** The naive design stores `balance` on each seller's account and runs `UPDATE accounts SET balance = balance + 90 WHERE id = ...` on each sale. It fails in several ways:

- **No history:** after the update, nobody can tell why the balance is 4,210.50. Auditors, support agents and reconciliation all need the movements, not just the total.
- **Errors are unrecoverable:** a bug that adds twice overwrites the evidence. There's nothing to compare against.
- **Concurrency bugs** (read-modify-write without proper locking) lose updates silently (6.5).
- **No guarantee money is conserved:** nothing stops crediting a seller without debiting anything, which creates money out of nothing.

**Double-entry bookkeeping.** Every movement of money is a **ledger transaction** made of **entries**, each a debit or credit to one account. For every transaction and currency, **total debits equal total credits**. Money is never created or destroyed, only moved between accounts. Entries are **append-only**: nothing is ever updated or deleted, and a mistake is corrected with a new reversing transaction, so the history includes the mistake and its fix.

**Accounts for the marketplace** (from the platform's point of view):

| Account | Type | Meaning |
|---|---|---|
| `psp_receivable:{psp}` | asset | money the PSP owes us for captured payments, not yet settled |
| `bank_cash` | asset | money in our bank account |
| `merchant_payable:{merchant}` | liability | money we owe a seller |
| `fee_revenue` | revenue | our commission |
| `psp_fee_expense` | expense | fees the PSP charges us |
| `refunds_receivable` / buyer refund flows | | as needed |

Assets and expenses increase with debits; liabilities and revenue increase with credits.

**A $100 sale with a 10% fee and a $3 PSP fee:**

| Event | Debit | Credit |
|---|---|---|
| Capture | `psp_receivable` 100.00 | `merchant_payable:m_17` 90.00, `fee_revenue` 10.00 |
| PSP settles to our bank, net of its fee | `bank_cash` 97.00, `psp_fee_expense` 3.00 | `psp_receivable` 100.00 |
| Payout to the seller | `merchant_payable:m_17` 90.00 | `bank_cash` 90.00 |
| Refund of $30 (seller bears it, fee refunded proportionally) | `merchant_payable:m_17` 27.00, `fee_revenue` 3.00 | `psp_receivable` 30.00 |

Each row balances. At any moment, `merchant_payable:m_17` is exactly what we owe the seller, `psp_receivable` is what the PSP still owes us (and what reconciliation checks against their reports), and `fee_revenue` is our income.

```typescript
type Entry = { accountId: string; direction: "debit" | "credit"; amountMinor: bigint; currency: string };

export async function post(tx: Tx, txnId: string, kind: string, sourceRef: string, entries: Entry[]): Promise<void> {
  // 1) Balanced per currency.
  const sums = new Map<string, bigint>();
  for (const e of entries) {
    if (e.amountMinor <= 0n) throw new Error("amounts are positive; direction gives the sign");
    const signed = e.direction === "debit" ? e.amountMinor : -e.amountMinor;
    sums.set(e.currency, (sums.get(e.currency) ?? 0n) + signed);
  }
  for (const [ccy, s] of sums) if (s !== 0n) throw new UnbalancedTransaction(txnId, ccy, s);

  // 2) Idempotent: txn_id is deterministic (e.g. "capture:pay_123"), so a replay inserts nothing.
  const ins = await tx.exec(
    `INSERT INTO ledger_transactions (txn_id, kind, source_ref, created_at) VALUES ($1, $2, $3, now())
     ON CONFLICT (txn_id) DO NOTHING`, [txnId, kind, sourceRef]);
  if (ins.rowCount === 0) return;

  // 3) Append entries and maintain cached balances (with a guard for accounts that must not go negative).
  for (const e of entries) {
    await tx.exec(`INSERT INTO ledger_entries (entry_id, txn_id, account_id, direction, amount_minor, currency)
                   VALUES ($1, $2, $3, $4, $5, $6)`, [newId("ent"), txnId, e.accountId, e.direction, e.amountMinor, e.currency]);
    await applyToBalance(tx, e);       // UPDATE ... SET balance = balance ± amount WHERE account_id = $1 [AND guard]
  }
}
```

**Balances are derived.** The true balance of an account is the sum of its entries. `account_balances` is a cache of that sum, updated in the same transaction as the entries, so reads are fast and guards ("a wallet can't go below zero") can be enforced atomically. A nightly check recomputes balances from entries and alerts on any difference. Because entries are the record, a broken cache can always be rebuilt.

**Integer money and currencies.** Amounts are `bigint` minor units per currency (JPY has no minor unit; some currencies have three decimals). A transaction balances per currency. Currency conversion is modelled with FX accounts: the euro side and the dollar side each balance, with the conversion rate recorded.

**Hot accounts.** `fee_revenue` and `psp_receivable` appear in nearly every capture: up to 2,000 updates a second on one balance row at peak, serialised by row locks. Options:

- **Split the account** into per-shard accounts (`fee_revenue@shard_07`), which the sharding above already requires, and within a busy shard into slots (`fee_revenue@shard_07#0..15`), posting to a random slot. Reads sum the slots (the sharded-counter idea, 5.18).
- **Don't maintain a cached balance** for internal accounts that have no "must not go negative" guard. Compute them from entries in periodic roll-ups.
- Seller accounts are naturally spread, so they don't need this.

**Immutability enforced.** The ledger tables grant `INSERT` and `SELECT` only. Corrections are reversing transactions with a reference to the original. Some teams also chain a hash of each transaction to the previous one, so tampering is detectable.

### Keeping orders, payments and inventory consistent

A checkout touches the order service, inventory and payments, each with its own database. Two-phase commit across them, let alone with an external PSP, isn't possible or desirable (7.7). Instead, a **saga**:

1. The order service creates the order (`pending_payment`) and reserves inventory (a hold with an expiry, 10.5).
2. It calls `POST /payments` with an idempotency key derived from the order.
3. On `authorized`, the order becomes `confirmed`. On `failed`, the order is cancelled and the inventory hold released.
4. When the order ships, the order service calls capture. If the order is cancelled before shipping, it calls cancel, and the authorisation is voided: the compensation step.
5. Each service publishes its state changes through an outbox (8.9), so events like `PaymentCaptured` reach the order service at least once, and consumers deduplicate by event ID.

Because steps are asynchronous, in-between states are visible ("payment processing"). The product shows them honestly instead of pretending the checkout is atomic.

### Reconciliation

Our database records what we **believe** happened. The PSP's settlement reports and the bank's statements record what **actually** happened to the money. Callbacks get lost, arrive late or carry errors; our own code has bugs; PSPs make mistakes too. Reconciliation is how the system finds out.

**Three levels:**

1. **Internal consistency** (continuous or nightly): every ledger transaction balances; cached balances equal the sums of entries; every `captured` payment has a capture transaction and vice versa.
2. **Ledger vs PSP** (daily): import the PSP's settlement report, listing every capture, refund, chargeback and fee they processed, and the net amount paid out in each settlement batch. Match each line to our records by our attempt ID or the PSP's reference.
3. **PSP vs bank** (daily): each PSP settlement batch should appear as a deposit in our bank statement with the right net amount and date.

**Matching and breaks.** Each mismatch becomes a **break** with a type:

| Break | Likely cause | Resolution |
|---|---|---|
| PSP captured, we show `unknown` or `failed` | Lost webhook, timeout | Move the payment to `captured` through the state machine; post the capture entries; notify the order service, or refund if the order was cancelled |
| We show `captured`, PSP has no record | Bug, or capture never reached the PSP | Investigate; retry the capture or reverse our entries |
| Amount differs | Partial capture, currency rounding, bug | Investigate; post a correcting transaction |
| Fee differs from expected | PSP pricing change or error | Post the actual fee; raise with the PSP |
| Settlement batch missing from bank | Delay or PSP problem | Age it; escalate after the expected settlement window |

- **Auto-resolution rules** handle the common, well-understood cases (a lost webhook with a clear capture line); the rest go to a finance operations queue with ageing and owners.
- **Fixes are new ledger transactions,** never edits, so the history shows the original record, the break and the correction.
- **Metrics:** count and value of open breaks by type and age. A rising number is often the first sign of a bug in the payment flow or a change at a PSP.

**Settlement posting.** The settlement report is also how `psp_receivable` gets cleared: each batch produces the "PSP settles to our bank" transaction, posted on each shard for the lines that belong to that shard's payments, so every ledger transaction stays local to one shard. After matching, `psp_receivable` should equal exactly the captures not yet settled. If it doesn't, something is missing. The bank-side check then compares the batch's net deposit with the sum of those per-shard postings.

### Payouts to sellers (if asked)

- Each day, a payout job computes each seller's available balance: `merchant_payable` minus amounts still in a holding period (for refund and chargeback risk) and any reserves.
- It creates a `payout` record and the ledger transaction (debit `merchant_payable`, credit `bank_cash`, or credit a `payouts_in_transit` account until the bank confirms), with a deterministic ID per merchant and period, so a rerun of the job doesn't pay twice.
- Payout instructions go to the bank or payout partner with the payout ID as the idempotency key. Returns (a closed bank account) come back as events and reverse the transaction.
- Payouts are reconciled against bank statements like everything else.

### Security and compliance (if asked)

- **Card data never touches our servers.** The checkout page uses the PSP's hosted fields or SDK, which send the card number directly to the PSP and give us a token. This keeps our systems largely out of PCI DSS scope.
- **Least privilege:** only the payment service can call PSPs; ledger tables are insert-only; production access is audited.
- **Secrets** (PSP API keys, webhook secrets) are in a secrets manager and rotated (9.3).
- **Audit trail:** every state transition, attempt, webhook and ledger transaction is kept, with who or what caused it.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Client retries after a timeout | Double charge | Idempotency keys stored with the result in the same transaction; unique `order_id` |
| PSP call times out | Unknown charge state | Attempt ID as PSP idempotency key; `unknown` state; retry same key or poll; never a new attempt |
| Concurrent webhook and API transitions | Conflicting states | Conditional updates from expected state; allowed-transition table |
| Lost or forged webhooks | Wrong payment state | Signature verification, dedup by event ID, polling of pending payments, daily reconciliation |
| Balance bugs | Unexplainable money | Append-only double-entry ledger; derived balances; nightly recomputation |
| Hot internal accounts | Lock contention | No cached balance or slotted accounts for internal accounts |
| Partial failures across services | Order and payment disagree | Saga with compensations (void, refund); outbox events |
| PSP outage | Payments fail | Multiple PSPs with circuit breakers; resolve unknowns before failover |

## Distinctive Component

**The append-only double-entry ledger, checked against the outside world.** Every movement of money is a balanced set of immutable entries with a deterministic transaction ID, posted in the same database transaction as the payment state change that caused it, so a replay posts nothing twice and no transition happens without its accounting. Balances are derived from entries and can always be recomputed. Each day, the ledger is matched against PSP settlement reports and bank statements, and every disagreement becomes a tracked break fixed with new entries. Idempotency keys stop duplicates on the way in, the state machine stops impossible transitions, and reconciliation catches whatever gets past both.

## With More Time

- **Disputes and chargebacks:** evidence submission, chargeback ledger flows and merchant debits.
- **Multi-currency balances** and FX with locked rates.
- **Smart PSP routing** by cost and authorisation rates.
- **Fraud and risk scoring** with step-up authentication.
- **Real-time balance views** for sellers, and instant payouts for a fee.
- **Regulatory reporting** and data residency per region.

## Trade-offs

- **Synchronous vs asynchronous outcomes:** returning `processing` honestly makes callers handle pending states, but pretending everything is synchronous leads to wrong answers on timeouts.
- **Auth-then-capture vs immediate capture:** cheaper cancellations (voids instead of refunds) at the cost of authorisation expiry handling.
- **Cached balances vs computed balances:** fast reads and atomic guards vs contention on hot accounts; use each where it fits.
- **Strong relational database vs a NoSQL store:** transactions and constraints that correctness depends on, at the cost of more effort to scale, which payment volumes rarely require.
- **One PSP vs several:** simpler integration vs resilience and better pricing, with more reconciliation and more care around failover.
- **Auto-resolving breaks vs manual review:** faster operations vs the risk of automating a wrong fix; only well-understood break types are automated.

## Gotchas

- **Retrying a charge without an idempotency key.** A timed-out request that actually succeeded is charged again on retry. Require idempotency keys from callers, store them with the result in the same transaction, and reuse the attempt ID as the PSP's idempotency key.
- **Updating balances in place instead of appending ledger entries.** History disappears, bugs overwrite their evidence, and nothing guarantees money is conserved. Use an append-only double-entry ledger with derived balances and reversing corrections.
- **Trusting provider callbacks with no reconciliation.** Webhooks get lost, duplicated, delayed, reordered or forged. Verify signatures, deduplicate, poll pending payments, and reconcile daily against settlement reports and bank statements.
- **Marking a timed-out PSP call as failed** and letting the user retry with a new attempt.
- **Floating-point money.**
- **Trusting the browser's return URL** after 3-D Secure.
- **Read-then-write state checks** instead of conditional updates.
- **Failing over to a second PSP** while the first attempt's outcome is unknown.
- **Storing a webhook and then publishing it to a queue** as two writes, so a failed publish loses an event the PSP thinks was delivered.
- **A ledger in a separate database** from the payment state, while claiming the two commit together.

## Interview Questions

**Q (High): The checkout service's call to create a payment times out and it retries. How do you avoid charging twice?**

Answer: The checkout service sends an idempotency key derived from the order with every attempt. We insert the key, request hash and new payment row in one transaction, and store the response against the key when done. A retry finds the key: if completed, we replay the stored response; if still in progress, we return 409 so the caller retries later; if the body differs, we reject it. `order_id` is also unique on payments. A crash between creating the payment and storing the response is resolved by a recovery job that checks the PSP and completes the key.

The trap: Retrying a charge without an idempotency key, or recording the key after the work so a crash in between causes a duplicate.

**Q (High): Your call to the PSP to authorise a card times out. What do you do?**

Answer: Treat the outcome as unknown, not failed. Every PSP call is a recorded attempt whose ID is sent as the PSP's idempotency key. On a timeout, the attempt and payment go to `unknown`; we retry with the same key, which returns the original result if the charge happened, or query the PSP for the attempt's status, with a poller as a backstop. We never start a new attempt or fail over to another PSP until the first is resolved, because a new key could charge the card again.

The trap: Marking the timeout as a failure and letting a new attempt charge the card a second time.

**Q (High): Why use a ledger of entries instead of a balance column per account?**

Answer: A balance column tells you the total but not why. Bugs overwrite their own evidence, concurrent read-modify-writes lose updates, and nothing ensures money moved from somewhere rather than being created. A double-entry ledger records each movement as entries whose debits equal credits, append-only, with corrections as reversing transactions. Balances are sums of entries, cached in the same transaction for fast reads and guards, and recomputable at any time, which is what audits and reconciliation need.

The trap: Updating balances in place instead of appending ledger entries.

**Q (High): Can you rely on PSP webhooks to learn payment outcomes?**

Answer: Use them, but don't rely on them alone. Verify each webhook's signature, store it by event ID so duplicates are ignored, acknowledge fast, and have a processor apply every stored row not yet marked processed through the state machine, which ignores out-of-order or stale events. Webhooks still get lost or delayed, so a poller checks payments stuck in pending states after a few minutes, and a daily reconciliation matches every captured, refunded and settled transaction against the PSP's settlement report and the bank statement. Every mismatch becomes a tracked break.

The trap: Trusting provider callbacks with no reconciliation.

**Q (High): A capture request from the order service and a "captured" webhook arrive at the same moment. What happens?**

Answer: Each tries a conditional update: `UPDATE payments SET state = ... WHERE payment_id = ? AND state = 'capturing'` (or `authorized` for the API). Only one succeeds. Its transaction also posts the capture ledger transaction with a deterministic ID (`capture:pay_123`) and writes the outbox event. The other sees zero rows updated, re-reads the payment, finds it already captured, and does nothing. Even if both reached the ledger, the deterministic transaction ID would insert only once.

The trap: Read-then-write state checks, so both paths capture or both post ledger entries.

**Q (High): Record a $100 sale with a 10% platform fee in the ledger, then the PSP's settlement with a $3 fee.**

Answer: At capture: debit `psp_receivable` 100, credit `merchant_payable` 90, credit `fee_revenue` 10. At settlement: debit `bank_cash` 97 and `psp_fee_expense` 3, credit `psp_receivable` 100. Each transaction balances. After settlement, `psp_receivable` no longer includes this sale, the seller is owed 90, we earned 10 and paid 3 in fees. The payout later debits `merchant_payable` 90 and credits `bank_cash` 90.

The trap: Single-entry records ("seller balance +90") that can't show where money came from or prove it's conserved.

**Q (Medium): How do orders, inventory and payments stay consistent without a distributed transaction?**

Answer: A saga. The order service creates a pending order and an inventory hold with an expiry, then requests payment authorisation with an idempotency key. On success it confirms the order; on failure it cancels and releases the hold. At shipment it captures; if the order is cancelled first, it voids the authorisation as compensation. State changes travel as outbox events consumed idempotently. 2PC isn't possible with an external PSP and would couple every service's availability.

The trap: Trying 2PC across services and the PSP, or calling the PSP inside a database transaction that holds locks.

**Q (Medium): How do you represent money?**

Answer: As integers in the currency's minor unit (cents) with an explicit currency code, in `bigint`. Floats can't represent 0.10 exactly, and rounding drift turns into reconciliation breaks. Currencies differ in minor units (JPY has none), each ledger transaction balances per currency, and conversions go through FX accounts with the rate recorded. Fee calculations specify a rounding rule and put remainders somewhere explicit.

The trap: Floating-point amounts, or mixing currencies in one balance.

**Q (Medium): How do partial refunds work?**

Answer: A refund is its own resource with an idempotency key. The payment service checks, inside the transaction, that `refunded_minor + amount <= captured_minor` using a conditional update. It records a refund attempt, calls the PSP with the attempt ID as its key, and on success posts a reversing ledger transaction (debit `merchant_payable` and `fee_revenue` proportionally, credit `psp_receivable`) and moves the payment to `partially_refunded` or `refunded`. If the PSP definitely declines the refund, a compensating update subtracts the reserved amount from `refunded_minor` again; if the outcome is unknown, the reservation stays until the attempt is resolved. Refund webhooks and settlement lines are reconciled like captures.

The trap: Refunding without checking the remaining refundable amount atomically, so concurrent refunds exceed the capture.

**Q (Medium): The `fee_revenue` account is updated 2,000 times a second. What happens, and what do you do?**

Answer: Every capture locks the same balance row, so captures serialise on it and latency climbs. Internal accounts like this don't need a real-time cached balance or a no-negative guard, so either skip the cached balance and compute it from entries in periodic roll-ups, or split it into slots, post to a random one, and sum on read. Seller accounts are naturally spread and keep their cached balances.

The trap: Maintaining a single hot balance row for an account that's in every transaction.

**Q (Medium): Reconciliation finds a payment the PSP captured that you show as failed. How did it happen, and what now?**

Answer: Most likely the authorisation or capture call timed out and the outcome was mishandled, or the webhook was lost and polling didn't catch it. The fix runs through the normal machinery: move the payment to `captured` via the state machine (from `unknown`), post the capture ledger transaction, and emit the event. If the order was cancelled meanwhile, issue a refund. Then find the root cause: a rising count of this break type points at a bug or a PSP change.

The trap: Editing the payment row and ledger by hand, with no record of the correction.

**Q (Low): Should card numbers be stored in your database?**

Answer: No. Use the PSP's hosted fields or SDK, so the card number goes from the buyer's browser straight to the PSP and we only receive a token. That keeps our systems largely out of PCI DSS scope and removes the most valuable data from a breach. Tokens are used for future charges, with the PSP holding the card data.

The trap: Accepting raw card numbers in our API, bringing every service and log they touch into PCI scope.

## Mid vs Senior vs Staff

- **Mid-level:** a payments table with statuses; calls a PSP; handles webhooks; knows retries need idempotency keys.
- **Senior:** idempotency end to end, including the PSP attempt key and the `unknown` state; an explicit state machine with conditional transitions and effects in one transaction; webhook verification, dedup and polling; a double-entry, append-only ledger with integer money; a saga with voids and refunds; daily reconciliation with breaks.
- **Staff:** designs for the system being wrong (reconciliation as a core feature, break metrics, auto-resolution limits); handles hot accounts, multi-PSP failover rules and settlement accounting; treats auditability, compliance scope and operational ownership of money as part of the architecture.

## Self-Assessment

- [ ] Implement idempotency keys with the key and the work in one transaction, and explain the in-progress and mismatch cases.
- [ ] Handle a PSP timeout with an `unknown` state and the attempt ID as the PSP's idempotency key.
- [ ] Draw the payment state machine and make transitions safe under concurrency.
- [ ] Post balanced double-entry transactions for a sale, settlement, payout and refund.
- [ ] Process webhooks safely and design the polling fallback.
- [ ] Design daily reconciliation against settlement reports and bank statements, with break handling.

## Links

- **Reuses:** [6.5 Transactions and isolation levels](../phase-06-databases/05-transactions-and-isolation-levels.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md), [7.7 Distributed transactions](../phase-07-distributed-systems/07-distributed-transactions.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md), [8.9 Outbox and CDC](../phase-08-apis-and-architecture/09-outbox-and-cdc.md)
- **Next:** [11.25 Ad click aggregator](25-ad-click-aggregator.md)
