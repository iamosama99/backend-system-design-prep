# 8.1 REST API Design

## Quick Reference

| | |
|---|---|
| Resources and methods | Nouns in URLs (`/orders/123/items`), verbs as HTTP methods. GET, PUT and DELETE are idempotent; POST isn't, so retried POSTs need an `Idempotency-Key`; PATCH is idempotent only if the patch is absolute |
| Pagination | Cursor (keyset) pagination for large or changing collections; offset only for small, stable ones |
| Versioning | Add, never change or remove; when a breaking change is unavoidable, version it (`/v2/` or a dated version header) and run both |
| Long operations | `202 Accepted` with a status URL the client polls, or a webhook when it's done |
| Biggest traps | Offset pagination over large or changing data; retried POSTs creating duplicates; breaking changes with no versioning |

## What Is This?

REST (representational state transfer) is a style of designing HTTP APIs around **resources**: things the API exposes, such as an order, a user or a payment, each with a URL. Clients act on resources with the standard HTTP methods: GET to read, POST to create, PUT to replace, PATCH to modify, DELETE to remove. Responses use standard status codes and headers, so caches, proxies, load balancers and client libraries all understand them without knowing anything about the API.

In practice, "REST API" means a JSON-over-HTTP API that follows these conventions. Designing one well is mostly about the decisions that are hard to change later: how URLs are shaped, which operations are safe to retry, how lists are paged, how errors look, and how the API changes without breaking clients that were written against an older version.

## Why Does It Exist?

An API is a contract with code you don't control. Once a mobile app ships calling `GET /orders?page=3`, that app may be running on phones for years. Every decision in the API outlives the server code behind it.

REST's value is that it reuses what HTTP already defines:

- **Shared meaning.** A 404 means the same thing to every client, proxy and monitoring tool. A GET is safe to cache and safe to retry. Infrastructure can act on this without understanding the API.
- **Caching for free.** GET responses with `Cache-Control` and `ETag` headers can be cached by browsers and CDNs (5.7) with no custom code.
- **Retries that are safe by definition.** GET, PUT and DELETE are defined as idempotent, so a client or load balancer can retry them after a timeout (7.6). POST isn't, which is why it needs extra design.
- **Predictability.** A developer who has seen one well-designed REST API can guess how yours works.

The problems this page covers are the ones that bite at scale or over time: duplicates from retries, pagination that gets slow or skips rows as data changes, errors clients can't act on, operations too slow for one request, and changes that break old clients.

**Check yourself:** Why can a load balancer safely retry a timed-out GET on another server, but not a timed-out POST?

## How It Works

### Resources and URLs

Model the nouns of the domain as resources, and nest only where there's real ownership:

| Request | Meaning |
|---|---|
| `GET /orders` | List orders (filtered to the caller's) |
| `POST /orders` | Create an order; returns `201 Created` with a `Location: /orders/ord_8f2k` header |
| `GET /orders/ord_8f2k` | Read one order |
| `PATCH /orders/ord_8f2k` | Change some fields |
| `DELETE /orders/ord_8f2k` | Delete or cancel it |
| `GET /orders/ord_8f2k/items` | Items belonging to that order |
| `POST /orders/ord_8f2k/cancel` | An action that isn't a field update (see below) |

Rules of thumb:

- **Plural nouns, no verbs in paths.** `POST /orders`, not `POST /createOrder`. The method is the verb.
- **Nest one level, maybe two.** `/users/7/orders` is fine; `/users/7/orders/9/items/3/reviews` couples the URL to a hierarchy that may change. Once a resource has its own ID, give it a top-level URL (`/items/3`).
- **Opaque, non-sequential IDs** (`ord_8f2k...`, a UUID, or a Snowflake-style ID from 5.8). Sequential integers leak business volume and invite enumeration of other customers' resources.
- **Actions that aren't CRUD.** Some operations are business actions with side effects: cancel, refund, approve. Model them either as a sub-resource action (`POST /orders/ord_8f2k/cancel`) or as creating a resource (`POST /refunds` with `{"order_id": ...}`). The second is often better, because a refund is a thing with its own state, ID and history. A state change via `PATCH {"status": "cancelled"}` works only when it really is just a field change with no side effects.

### Methods and status codes

| Method | Safe (no side effects) | Idempotent | Typical success |
|---|---|---|---|
| GET | Yes | Yes | 200, or 304 Not Modified with `If-None-Match` |
| HEAD | Yes | Yes | 200 (headers only) |
| PUT | No | Yes: replacing with the same full value twice gives the same result | 200, or 201 if it created the resource |
| DELETE | No | Yes: the resource is gone either way (a second call may return 404, but the state is the same) | 204 |
| PATCH | No | Only if the patch is absolute (`{"email": "a@b.com"}`); not for relative patches (`{"op": "increment"}`) | 200 |
| POST | No | No | 201 with `Location`, or 202 for async work |

Status codes clients actually branch on:

| Code | Use for | Client action |
|---|---|---|
| 400 Bad Request | Malformed request: invalid JSON, wrong types | Fix the request; don't retry |
| 401 Unauthorized | No or invalid credentials | Re-authenticate |
| 403 Forbidden | Authenticated, but not allowed | Don't retry |
| 404 Not Found | No such resource, or one the caller may not know exists | Don't retry |
| 409 Conflict | Conflicts with current state: duplicate unique value, an in-progress request with the same idempotency key | Re-read state, then decide |
| 412 Precondition Failed | `If-Match` ETag no longer matches: someone else changed it | Re-read and reapply |
| 422 Unprocessable Content | Well-formed but fails business validation | Fix the input |
| 429 Too Many Requests | Rate limited (5.13) | Wait for `Retry-After`, then retry |
| 500 Internal Server Error | A bug | Maybe retry, if the operation is idempotent |
| 502 / 503 / 504 | Upstream failure, overload or maintenance, upstream timeout | Retry with backoff and jitter if idempotent (8.6) |

The split that matters most: **4xx means the client must change something; 5xx means the server failed and the same request might work later.** Monitoring and client retry logic both depend on that split, so a server bug reported as 400 hides an outage, and a validation error reported as 500 causes pointless retries.

Use 404 instead of 403 when even confirming that a resource exists would leak information (another tenant's order).

### Idempotency keys for POST

A client that times out on `POST /payments` can't tell whether the payment happened (7.6). Retrying risks a double charge; not retrying risks no charge. The fix is an **idempotency key**: the client generates a unique ID once per intended operation and sends it on every retry.

```
POST /payments
Idempotency-Key: 5f1c9a0e-8b7d-4b9e-a3f2-19c0d7e1b6aa
Content-Type: application/json

{"amount": 5000, "currency": "usd", "order_id": "ord_8f2k"}
```

The server stores the key, scoped to the caller, together with the response, in the same transaction as the work. A retry with a completed key gets the stored response replayed; a retry while the first is still running gets 409; a reused key with a different body gets 422. Keys are kept for at least a day (Stripe keeps them 24 hours). 7.6 has the full design and the code.

Two API-design points on top of that:

- **Require the header on endpoints where a duplicate does harm** (payments, orders, transfers, sending messages), and document it. Optional idempotency keys end up unused.
- **Prefer natural idempotency where you can.** Let the client choose the resource ID and use `PUT /orders/{client_generated_id}`: PUT is idempotent by definition, and a retry hits the same row. This works well when clients can generate good IDs (UUIDv7 or ULID).

### Pagination: offset vs cursor

**Offset pagination** (`GET /orders?limit=50&offset=1000`) maps to `LIMIT 50 OFFSET 1000`. It's simple and supports "jump to page 20", but it has two problems:

1. **It gets slower the deeper you go.** The database must find and discard the first 1,000 rows before returning 50. At offset 1,000,000 it reads a million rows to return fifty. The cost grows with page number, and it's the deep pages that scrapers and sync jobs request.
2. **It skips and repeats rows when data changes.** If a new order is inserted at the top while a client reads page 1 then page 2, every row shifts down by one, so the last row of page 1 appears again at the top of page 2. If a row is deleted, one row is skipped and never seen.

**Cursor pagination** (also called keyset or seek pagination) remembers where the last page ended instead of how many rows to skip:

```
GET /orders?limit=50
→ { "data": [...], "next_cursor": "eyJjIjoiMjAyNi0xMi0xNlQxMDowMDowMFoiLCJpIjoib3JkXzhmMmsifQ" }

GET /orders?limit=50&cursor=eyJjIjoiMjAyNi0xMi0xNlQxMDowMDowMFoiLCJpIjoib3JkXzhmMmsifQ
```

The cursor encodes the sort key of the last row returned. The next query seeks to it through an index:

```typescript
type Cursor = { createdAt: string; id: string };

const encode = (c: Cursor) => Buffer.from(JSON.stringify(c)).toString("base64url");
const decode = (s: string): Cursor => JSON.parse(Buffer.from(s, "base64url").toString());

async function listOrders(customerId: string, limit: number, cursor?: string) {
  const pageSize = Math.min(limit, 100); // cap it: clients will ask for 10,000
  const after = cursor ? decode(cursor) : null;

  // Index on (customer_id, created_at DESC, id DESC). The id breaks ties so no row is skipped
  // when two orders share a timestamp. Two query shapes rather than `($2 IS NULL OR ...)`,
  // so the planner always sees a plain index seek.
  const params: unknown[] = [customerId];
  let seek = "";
  if (after) {
    params.push(after.createdAt, after.id);
    seek = "AND (created_at, id) < ($2::timestamptz, $3)";
  }
  params.push(pageSize + 1); // one extra row to know if there's more
  const { rows } = await db.query(
    `SELECT id, created_at, total FROM orders
     WHERE customer_id = $1 ${seek}
     ORDER BY created_at DESC, id DESC
     LIMIT $${params.length}`,
    params,
  );

  const hasMore = rows.length > pageSize;
  const page = rows.slice(0, pageSize);
  const last = page[page.length - 1];
  return {
    data: page,
    next_cursor: hasMore ? encode({ createdAt: last.created_at, id: last.id }) : null,
  };
}
```

Each page costs the same as the first, because the index seek goes straight to the cursor position. Inserts and deletes elsewhere don't shift anything, because the position is a value, not a count.

| | Offset | Cursor |
|---|---|---|
| Cost of page N | Grows with N | Constant |
| Inserts and deletes during paging | Rows skipped or repeated | Stable |
| Jump to arbitrary page | Yes | No: next (and previous) only |
| Total count | Often shown, but `COUNT(*)` is expensive on big tables | Usually omitted, or approximate |
| Good for | Small admin tables, search results where users rarely go past page 5 | Feeds, timelines, sync, exports, any large or live collection |

Details that matter:

- **Make the cursor opaque** (base64 or encrypted). If clients can see and build cursors, they'll depend on the format, and you can't change it.
- **The sort must be unique.** Sort by `(created_at, id)`, never `created_at` alone, or rows with equal timestamps are skipped at page boundaries.
- **The cursor is tied to the sort and filters.** Changing the filter with an old cursor gives nonsense; encode the filter in the cursor or reject mismatches.
- **Cap the page size** on the server.

### Filtering and sorting

Keep it simple and explicit, and only expose what's indexed:

```
GET /orders?status=shipped&created_after=2026-12-01T00:00:00Z&sort=-created_at&limit=50
```

- **Whitelist filterable and sortable fields.** Each combination needs an index to be fast; an open-ended `?sort=any_field` lets one client run full table scans. Return 400 for unsupported fields.
- **Use a consistent convention** for sort direction (`-` prefix for descending is common) and for ranges (`_after`/`_before`, or `created_at[gte]=`).
- **Sparse fields** (`?fields=id,status,total`) and **expansions** (`?expand=customer`) let clients avoid over-fetching and extra round trips without building a query language. When clients need much more flexibility than this, that's the argument for GraphQL (8.2).
- **Full-text search** goes to a search endpoint backed by a search index (5.15), not to `LIKE '%term%'` over the main table.

### Error format

Clients need a machine-readable reason, not just a status code and a message string. Use one shape for every error. The standard is **Problem Details** (RFC 9457, which replaced RFC 7807), served as `application/problem+json`:

```json
{
  "type": "https://api.example.com/errors/insufficient-funds",
  "title": "Insufficient funds",
  "status": 422,
  "detail": "The account balance is 30.00 USD; the payment needs 50.00 USD.",
  "instance": "/payments/req_7d9f",
  "code": "insufficient_funds",
  "request_id": "req_7d9f",
  "errors": [{ "field": "amount", "message": "exceeds available balance" }]
}
```

- `type` or a stable `code` is what client code branches on. Messages are for humans and will change.
- Field-level errors let forms highlight the right input.
- A **request ID** in every response (and in logs and traces, 9.5) lets support find the failing request.
- Never leak stack traces, SQL or internal hostnames.

### Concurrency control with ETags

Two clients read the same document, both edit it, both save: the second silently overwrites the first (a lost update, 6.6). HTTP solves this with **conditional requests**:

1. `GET /docs/42` returns `ETag: "v17"` (a version or a hash of the content).
2. The client sends `PUT /docs/42` with `If-Match: "v17"`.
3. The server applies the write only if the current version is still `v17`; otherwise it returns **412 Precondition Failed**, and the client re-reads and merges.

This is optimistic locking exposed through HTTP. The server can require it by returning 428 Precondition Required when `If-Match` is missing. The same ETag with `If-None-Match` on GET gives cheap cache revalidation: `304 Not Modified` and no body.

### Long-running operations

Some work takes longer than a request should: generating a report, transcoding a video, provisioning a database. Holding the HTTP request open for minutes ties up connections, and any proxy timeout (often 30–60 seconds) kills it, leaving the client unsure whether the work happened.

Instead, accept the work and return immediately:

```mermaid
sequenceDiagram
  participant C as Client
  participant API as API
  participant Q as Job queue
  participant W as Worker
  C->>API: POST /reports (Idempotency-Key: k1)
  API->>Q: enqueue job op_91
  API-->>C: 202 Accepted, Location: /operations/op_91
  Q->>W: job op_91
  loop until done
    C->>API: GET /operations/op_91
    API-->>C: 200 {"status": "running", "progress": 40}, Retry-After: 5
  end
  W->>API: job finished
  C->>API: GET /operations/op_91
  API-->>C: 200 {"status": "succeeded", "result": "/reports/rep_3"}
```

- `202 Accepted` with a `Location` (or `Operation-Location`) header pointing to an **operation resource** with a status: `pending`, `running`, `succeeded`, `failed`, `cancelled`.
- The operation resource includes progress, an error in the standard format if it failed, and a link to the result when it succeeds. `Retry-After` tells pollers how often to check.
- Let clients **subscribe instead of polling**: a webhook when the operation completes (8.3).
- The POST still needs an idempotency key: a retried submit must return the same operation, not start a second job.
- Support `DELETE` or `POST .../cancel` on the operation if the work can be stopped.

The job itself runs on a queue (5.11) or a scheduler (5.17); multi-step jobs are covered in 10.8.

### Versioning and evolving without breaking clients

Most API changes should never need a new version, if every change is **additive**:

| Safe (non-breaking) | Breaking |
|---|---|
| Adding an optional request field | Adding a required request field |
| Adding a response field | Removing or renaming a response field |
| Adding a new endpoint or resource | Changing a field's type or format (`"amount": "50.00"` to `50`) |
| Adding a new optional query parameter | Changing default behavior, sort order or page size |
| Adding a new error code, if clients handle unknown codes | Making validation stricter |
| | Adding an enum value, if clients switch on it exhaustively |

Two rules make additive change work:

- **Clients must ignore unknown fields** (the tolerant reader). Document it and test it in your SDKs; a client that fails on an unexpected field turns every addition into a breaking change.
- **Treat enums as open.** Tell clients a `status` may gain new values and that they need a default branch.

When a breaking change is unavoidable, **version** it. Common schemes:

| Scheme | Example | Notes |
|---|---|---|
| URL path | `/v1/orders`, `/v2/orders` | Visible, easy to route at the gateway, easy to cache. The most common choice |
| Header with a date | `Stripe-Version: 2024-06-20` | Each account is pinned to the version it started on; the server translates responses for older versions. Fine-grained, but needs a translation layer |
| Media type | `Accept: application/vnd.example.v2+json` | Purist, but awkward for clients and tooling |
| Query parameter | `?api-version=2024-06-01` | Used by Azure; easy, but easy to omit |

Whatever the scheme:

- **Run old and new side by side.** Implement the old version as a thin adapter over the new code, not as a fork of the codebase.
- **Deprecate with notice.** Announce, send `Deprecation` and `Sunset` headers on old-version responses, measure who still calls it (by API key), contact them, then turn it off.
- **Version the whole API, not individual endpoints,** so clients don't have to track a version per endpoint.

For internal APIs with known clients, versioning is often replaced by **expand and contract**: add the new field, migrate every client, then remove the old one, the same pattern as zero-downtime schema changes (6.11).

**Check yourself:** A client paginates `GET /feed?offset=` while new posts are being added at the top every second. What does the user see on page 2? How does a cursor fix it?

## Trade-offs

- **Offset vs cursor pagination:** offset gives page numbers and totals, which suit small, stable admin lists; cursor gives constant cost and stable results under change, which suit anything large or live, at the cost of losing "jump to page N".
- **URL versioning vs date-based header versioning:** URL versions are simple and visible, but every version is a big jump and clients migrate rarely. Dated header versions let you ship many small breaking changes, each opt-in, but require a translation layer per version that you maintain for years.
- **Client-generated IDs with PUT vs POST with idempotency keys:** PUT to a client-chosen ID is naturally idempotent and needs no key table, but the client must generate good unique IDs and you lose control over ID format. POST with a key keeps server-assigned IDs and works for actions that don't create a resource.
- **Expansions and sparse fields vs fixed responses:** flexibility reduces over-fetching and round trips, but every combination is something to test, cache and keep fast. Past a point, the flexibility belongs in GraphQL or a backend-for-frontend (5.4, 8.2).
- **Synchronous vs 202 for slow work:** synchronous is simpler for the client; 202 with an operation resource is the only option once work can take longer than proxy timeouts, and it survives client disconnects.
- **Strict vs lenient validation:** strict validation (reject unknown request fields) catches client typos early, but makes it harder to roll out request fields gradually. Many APIs reject unknown request fields and ignore unknown response fields on the client side.

## Numbers to Know

- Typical proxy and load balancer request timeouts: 30–60 seconds (AWS ALB idle timeout defaults to 60 seconds). Anything slower should be async with 202.
- Offset pagination cost: `OFFSET n` reads and discards n rows; at 1 million it's a million-row scan per page. A keyset query reads only the page.
- Typical page size: default 20–50, server maximum 100–1,000.
- Idempotency key retention: at least 24 hours (Stripe); storage is writes per second × window (1,000/s for a day is 86 million records).
- Deprecation windows for public APIs: commonly 6–24 months between announcement and shutdown.

## Gotchas

- **Offset pagination over large or changing data.** Deep pages get slower in proportion to the offset, and inserts or deletes during paging make rows repeat or disappear. Use cursor pagination with a unique sort key.
- **Retried POSTs creating duplicates.** A timeout doesn't tell the client whether the POST happened. Require an idempotency key on any POST where a duplicate does harm, store the response with it, or use PUT to a client-chosen ID.
- **Breaking changes with no versioning.** Renaming a field, changing a type, or tightening validation breaks clients you can't update, such as mobile apps that stay installed for years. Make changes additive; when you can't, version and run both.
- **Errors as 200 with `{"success": false}`.** Caches, monitoring, retries and client libraries all key on the status code. Use the right status and a structured body.
- **Sorting by a non-unique column with cursors,** which skips rows that share the boundary value. Add the ID as a tie-breaker.
- **Clients that fail on unknown fields,** turning every addition into a breaking change.
- **Lost updates from concurrent PUTs.** Use ETags with `If-Match`.
- **Unbounded `limit`.** A client asks for 100,000 rows in one request and takes down the database.

**Check yourself:** You need to rename `amount` to `amount_cents` in a public API. Lay out every step from now until the old field is gone.

## Interview Questions

**Q (High): Design the API for listing a user's orders, when users can have hundreds of thousands of orders and new ones arrive constantly.**

Answer: `GET /orders?limit=50&cursor=...`, scoped to the authenticated user, sorted by `(created_at DESC, id DESC)` with an index on `(customer_id, created_at DESC, id DESC)`. The response returns the page and an opaque `next_cursor` encoding the last row's `created_at` and `id`; the next query seeks with `(created_at, id) < (cursor values)`. Every page costs the same, and new orders at the top don't shift later pages. Cap `limit` at 100, support a few indexed filters (status, date range), and don't return a total count by default because `COUNT(*)` over a big table is expensive.

The trap: offset pagination over large or changing data, which makes deep pages slow and repeats or skips rows as new orders arrive.

**Q (High): A mobile client's `POST /orders` times out, and it retries. How do you stop duplicate orders?**

Answer: Require an `Idempotency-Key` header. The client generates it once when the user taps "Place order" and reuses it on every retry. The server stores the key (scoped to the user) with a hash of the request and the response, in the same transaction that creates the order. A retry with a completed key gets the original 201 and order ID replayed; one while the first is still running gets 409; a reused key with a different body gets 422. Keep keys at least 24 hours. Alternatively, let the client choose the order ID and use `PUT /orders/{id}`, which is idempotent by definition.

The trap: retried POSTs creating duplicates because the server can't tell a retry from a new order, or generating a new key on each retry.

**Q (High): You need to make a breaking change to a public API. How?**

Answer: First, check that it's really breaking; most changes can be made additive (add a new field alongside the old one). If it is, introduce a new version, either `/v2/` in the path or a dated version header, and implement the old version as an adapter over the new code so there's one codebase. Announce the deprecation, send `Deprecation` and `Sunset` headers on old-version responses, track which API keys still call it, contact them, and turn it off after a long window (often 6–24 months for public APIs). Clients must be told to ignore unknown fields so additions never need a version.

The trap: breaking changes with no versioning, or versioning each endpoint separately so clients must track a version per endpoint.

**Q (High): Which status codes would you return for: invalid JSON, a valid request that fails a business rule, an expired token, another user's order, rate limiting, and a downstream timeout?**

Answer: 400 for malformed JSON; 422 for a well-formed request that fails validation or a business rule; 401 for missing or expired credentials; 404 for another user's order (403 would confirm it exists); 429 with `Retry-After` for rate limiting; 504 (or 503) when a downstream dependency timed out. The key distinction is 4xx (the client must change something; retrying the same request won't help) versus 5xx (the server failed; an idempotent request may succeed on retry).

The trap: returning 200 with an error flag, or 500 for validation errors, which breaks monitoring and causes pointless retries.

**Q (Medium): An endpoint generates a report that takes three minutes. How do you design it?**

Answer: `POST /reports` (with an idempotency key) validates the request, enqueues a job and returns `202 Accepted` with `Location: /operations/op_91`. The operation resource reports `pending`, `running`, `succeeded` or `failed`, progress, a structured error on failure, and a link to the report when done, with `Retry-After` to pace polling. Offer a webhook on completion so clients don't have to poll. The job runs on a queue with retries; a retried POST with the same key returns the same operation.

The trap: holding the request open for three minutes, which proxies and load balancers cut off at 30–60 seconds, leaving the client unsure whether the report is being generated.

**Q (Medium): Two support agents edit the same customer record at the same time. One's changes disappear. How does the API prevent this?**

Answer: Conditional requests. `GET /customers/7` returns an `ETag` (a version number). The client sends it back as `If-Match` on `PUT` or `PATCH`; the server performs the update only if the version still matches, in one atomic `UPDATE ... WHERE id = 7 AND version = 17`, and otherwise returns 412 Precondition Failed. The second agent's client re-reads, shows the conflict and lets them reapply. Requiring `If-Match` (428 when it's missing) makes it impossible to forget.

The trap: last write wins with no version check, or a pessimistic lock held across a human's editing session.

**Q (Medium): How do you design filtering and sorting for a list endpoint?**

Answer: Explicit query parameters for a whitelist of fields that are backed by indexes: `?status=shipped&created_after=...&sort=-created_at`. Reject unsupported fields with 400 rather than running a slow query. Combine with cursor pagination, encoding the sort and filters in the cursor. Offer sparse fields and expansions if clients over-fetch. Text search goes to a search index, not `LIKE` on the database. If clients need arbitrary queries across many related resources, that's a sign for GraphQL or a backend-for-frontend.

The trap: allowing sorting and filtering on any field, so one request can trigger a full table scan.

**Q (Low): Is PATCH idempotent?**

Answer: It depends on the patch. A JSON Merge Patch (RFC 7396) that sets absolute values, `{"email": "a@b.com"}`, gives the same result however many times it's applied, so it's idempotent in effect. A patch that expresses a relative change, such as a JSON Patch (RFC 6902) `add` to an array, or an `increment` operation, isn't. HTTP doesn't define PATCH as idempotent, so clients and proxies won't retry it automatically. Make patches absolute, or pair them with `If-Match` so a retried patch on a changed resource fails with 412 instead of applying twice.

The trap: assuming every non-POST method is idempotent.

**Q (Low): Should a list response include the total count?**

Answer: Only for small collections. On a large table, `COUNT(*)` with filters is a scan that can cost more than the page itself, and the number is wrong a moment later on live data. Cursor-paginated APIs usually return `has_more` instead. If the UI needs a number, return an approximate count (from table statistics or a counter maintained separately, 5.18), label it as approximate, or compute it on a separate endpoint the client calls only when needed.

The trap: computing an exact count on every page request of a large, filtered collection.

## Self-Assessment

- [ ] Lay out resource URLs for a domain, including actions that aren't simple field updates.
- [ ] Say which methods are idempotent, and pick the status code for each common failure.
- [ ] Implement cursor pagination with a unique sort key, and explain why offset breaks at scale.
- [ ] Design idempotency keys for POST, or avoid them with PUT to a client-chosen ID.
- [ ] Design a 202 + operation resource flow for long-running work.
- [ ] List which changes are breaking, and plan a version rollout and deprecation.

## Links

- **Builds on:** [2.3 HTTP versions and TLS](../phase-02-fundamentals/03-http-versions-and-tls.md), [7.6 Idempotency and delivery guarantees](../phase-07-distributed-systems/06-idempotency-and-delivery-guarantees.md)
- **Deeper in:** [8.2 REST vs gRPC vs GraphQL](02-rest-vs-grpc-vs-graphql.md), [9.1 Authentication](../phase-09-security-and-operations/01-authentication.md)
- **Used in:** [11.4 Newsfeed](../phase-11-design-problems/04-newsfeed.md)
- **Next:** [8.2 REST vs gRPC vs GraphQL](02-rest-vs-grpc-vs-graphql.md)
