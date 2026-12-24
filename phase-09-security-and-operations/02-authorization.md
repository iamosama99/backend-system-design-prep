# 9.2 Authorization

## Quick Reference

| | |
|---|---|
| Three models | RBAC: permissions come from roles. ABAC: rules over attributes of user, resource and context. ReBAC: permissions follow relationships between objects (Google's Zanzibar) |
| Where checks run | Coarse checks at the gateway (route, scope); object-level checks in the service that owns the data, on every read and write |
| Policy engines | Move rules out of code into a policy decision point (OPA, Cedar, or a Zanzibar-style service like SpiceDB or OpenFGA) that services ask |
| Tenant isolation | Tenant ID comes from the token, never the request; every query is scoped by it, ideally enforced below the app (row-level security, separate schemas or databases) |
| Biggest traps | Checking permissions only at the gateway; trusting IDs from the request without an object-level check; role explosion |

## What Is This?

**Authorization** (authz) is the decision "may this caller perform this action on this resource?", made on every request after authentication has established who the caller is.

It has three inputs:

- **Subject:** who is asking: user 42, the billing service, an API key for Acme Corp.
- **Action:** what they want to do: read, edit, delete, share, approve, refund.
- **Resource:** what they want to do it to: order 9001, document `d_abc`, the `/admin` area, tenant Acme's invoices.

Sometimes a fourth, **context**, also matters: time of day, IP range, whether MFA was used in the last 10 minutes, the resource's state ("only drafts can be edited").

The output is allow or deny. The hard parts are not the yes/no itself but **where the rules live**, **what data they need**, and **making sure every path to the data actually asks**.

## Why Does It Exist?

Because a valid identity says nothing about what that identity should reach. Most serious API breaches are not broken logins: they are a logged-in user changing an ID in a URL and getting someone else's data. **Broken object-level authorization** (also called IDOR, insecure direct object reference) has topped the OWASP API Security Top 10 since that list was first published.

```text
GET /api/invoices/88213   Authorization: Bearer <valid token for user 42>
→ 200 OK  { "customer": "someone else", "amount": 12000, ... }
```

The token was valid; the authentication was fine; nobody checked that invoice 88213 belongs to user 42.

Authorization also gets harder as products grow:

- **Organizations and teams:** users belong to workspaces, workspaces have admins, folders inherit sharing from parents.
- **Multi-tenancy:** a SaaS product stores many customers' data in the same tables, and a single missing `WHERE tenant_id = ?` leaks one customer's data to another.
- **Many services:** each service holds part of the data, and permission rules end up duplicated in a dozen codebases, each slightly different.
- **Compliance and audit:** "who could see this record last March, and why?" needs rules that can be read and logged, not scattered `if` statements.

**Check yourself:** A user can view an order only if they placed it, or if they're an admin of the store it was placed in. Which inputs does that rule need, and which service has them?

## How It Works

### Role-based access control (RBAC)

Users get **roles**; roles get **permissions**. A check asks whether any of the user's roles grants the permission.

```text
roles:        viewer → [doc.read]
              editor → [doc.read, doc.write]
              admin  → [doc.read, doc.write, doc.delete, member.invite]
assignments:  user 42 → editor (in workspace w1)
check:        can user 42 doc.write in w1?  → editor has doc.write → allow
```

RBAC is simple to understand, audit ("who are the admins?") and administer through a UI. It's the right default for most products, especially when roles are **scoped** to a container, such as "editor of workspace w1", not "editor" globally.

Its weakness is **role explosion**. RBAC can only express "role X may do Y". As soon as rules depend on anything else, such as region, department, ownership, or the object's state, the only way to express them in pure RBAC is to create more roles: `editor_emea`, `editor_emea_finance`, `editor_emea_finance_readonly_q4`. Hundreds of roles later, nobody knows what any of them grant, assignments are wrong, and audits are guesswork. The fix is not more roles but a different model for the dimension that's exploding: attributes (ABAC) for conditions, relationships (ReBAC) for ownership and sharing.

### Attribute-based access control (ABAC)

Rules are written over **attributes** of the subject, resource, action and context:

```text
allow doc.read if
  user.department == resource.department
  and resource.classification != "restricted"
  and context.mfaAge < 15 minutes
```

ABAC expresses rules RBAC can't without exploding: region, ownership (`resource.ownerId == user.id`), state (`order.status == "draft"`), time and device. The cost is that the decision needs the attributes at check time, often from several systems, and it's harder to answer "who can access this?" because the answer depends on evaluating rules over every user. In practice most systems use **RBAC plus a few attribute conditions**: roles for the broad strokes, attributes for ownership, tenant and state.

### Relationship-based access control (ReBAC) and Zanzibar

Many products' permissions are really a **graph**: a user is a member of a team, the team is an editor of a folder, the folder contains a document, so the user can edit the document. Sharing, nested groups and inherited permissions in Google Drive, GitHub, Notion or a calendar app all work like this.

**ReBAC** stores relationships as tuples and derives permissions by following them. Google described its global system for this, **Zanzibar**, in a 2019 paper; it serves Drive, Calendar, YouTube, Photos and others. The model:

- **Relation tuples:** `object#relation@subject`, for example `doc:readme#owner@user:alice`, `folder:eng#viewer@group:engineering#member`, `doc:readme#parent@folder:eng`.
- **Namespace configuration** says how relations combine: an `editor` is also a `viewer`; a viewer of a document's parent folder is a viewer of the document.
- **Check(object, permission, user)** walks the graph to answer allow or deny. **Expand** lists the subjects with a permission; **list-objects** style queries ask "which documents can Alice see?".

```mermaid
graph LR
  alice[user:alice] -->|member| eng[group:engineering]
  eng -->|viewer| folder[folder:eng-docs]
  folder -->|parent of| doc[doc:roadmap]
  bob[user:bob] -->|editor| doc
  doc -.->|"viewer of parent ⇒ viewer of doc"| q{{"check: can alice view doc:roadmap? → allow"}}
```

```text
definition user {}
definition group    { relation member: user | group#member }
definition folder   { relation viewer: user | group#member
                      permission view = viewer }
definition document { relation parent: folder
                      relation editor: user
                      relation viewer: user | group#member
                      permission edit = editor
                      permission view = viewer + editor + parent->view }
```

(The schema above is in the style of SpiceDB; OpenFGA's is similar.)

Two problems Zanzibar solved that any centralized permission service faces:

- **Latency at scale:** checks must be fast enough to run on every request, including for lists of results. Zanzibar caches heavily, denormalizes nested groups, and reported checks at millions of queries per second with 95th-percentile latency under 10 ms.
- **The "new enemy" problem:** Alice removes Bob from a folder, then adds a secret document to it. If the permission system evaluates Bob's access to the new document against a stale replica where he's still a member, he sees it. Zanzibar's answer is a consistency token, the **zookie**: when content changes, the application asks Zanzibar for one (it encodes a current timestamp) and stores it with that version of the content; later checks on the content pass it back, so they are evaluated against permission data at least as fresh as the content.

Open-source and hosted implementations include SpiceDB, OpenFGA and Ory Keto. ReBAC is worth it when sharing and inheritance are central to the product; for a product with "owner" and "admin" and nothing more, it's a heavy dependency.

### Where checks run

Authorization happens at several layers, each with a different job:

```mermaid
graph LR
  C[Client] --> GW[Gateway:<br/>valid token? scope for route?<br/>tenant plan includes endpoint?]
  GW --> S[Owning service:<br/>may user 42 edit doc d_abc?<br/>tenant filter on every query]
  S --> PDP[(Policy engine /<br/>permission service)]
  S --> DB[(Database:<br/>row-level security,<br/>least-privilege DB user)]
```

- **Gateway (coarse):** rejects requests without the right scope or role for the route: `/admin/*` needs `admin`, `orders:write` scope needed for `POST /orders`, this API plan doesn't include the export endpoint. It's cheap and stops a lot of junk, but it doesn't know who owns order 9001.
- **Owning service (fine-grained):** the service that holds the object has the data to decide (owner, tenant, state, sharing), so the **object-level check belongs there**, on every read, update, delete and list. That includes internal and admin endpoints, background jobs that act on behalf of a user, and bulk operations.
- **Database (backstop):** row-level security and a least-privileged database user catch the queries the application forgot to scope.
- **Client (UI only):** hiding a button is a convenience, never a control. The API must enforce the same rule.

Checking only at the gateway is the classic mistake: it authenticates the user and checks the route, and the services behind it assume anything that arrives is allowed. Then any path that skips the gateway (an internal call, a new route, a misconfigured rule) or any request with a changed ID goes straight through.

### Object-level checks in code

The fix for IDOR is to make it hard to load an object without checking access. Patterns:

- **Scope the query, don't fetch then check.** `WHERE id = $1 AND tenant_id = $2 AND owner_id = $3` returns nothing for someone else's object. That also avoids loading data you'll refuse to return.
- **One access function per resource type,** used by every handler, so the rule lives in one place.
- **Deny by default:** a handler with no explicit authorization fails a test or a lint check.
- **Return 404 for objects the caller can't see** (not 403), so IDs can't be probed for existence; use 403 when the caller can see the object but not perform this action.
- **Don't rely on unguessable IDs.** UUIDs make enumeration harder but leak through URLs, logs, emails and shared links; they don't replace a check.
- **Check the function, not just the object.** A normal user calling `POST /admin/users/42/suspend` or `DELETE /orgs/{id}` must be refused even with a valid ID of their own; every admin or privileged route needs its own role check (broken function-level authorization, OWASP API5).

**Checking fields, not just objects.** A user may be allowed to update their own profile but not every field on it. A handler that copies the request body straight onto the record (`Object.assign(user, req.body)`, or an ORM `update(req.body)`) lets them send `{ "role": "admin", "tenantId": "other", "emailVerified": true }` along with their new display name. This is **mass assignment**, which OWASP's API list files under broken object property-level authorization. The same applies to reads: returning the whole record exposes fields like `passwordHash` or internal notes. The fix is an explicit allowlist of writable and readable fields per action and role:

```typescript
const SELF_EDITABLE = ["displayName", "avatarUrl", "timezone"] as const;

function profilePatch(body: Record<string, unknown>) {
  // Only allowlisted fields pass; role, tenantId, emailVerified are silently dropped (or rejected with 400).
  return Object.fromEntries(Object.entries(body).filter(([k]) => (SELF_EDITABLE as readonly string[]).includes(k)));
}
```

```typescript
type Actor = { userId: string; tenantId: string; roles: string[] }; // from the verified token (9.1), never the body

async function getInvoice(actor: Actor, invoiceId: string): Promise<Invoice> {
  // Tenant scoping is part of the query, so a forged ID from another tenant finds nothing.
  const invoice = await db.invoices.findOne({ id: invoiceId, tenantId: actor.tenantId });
  if (!invoice) throw new NotFound(); // same response whether missing or not yours

  const allowed = await authz.check({
    subject: `user:${actor.userId}`,
    action: "invoice.read",
    resource: { type: "invoice", id: invoice.id, ownerId: invoice.customerId, status: invoice.status },
  });
  if (!allowed) throw new NotFound();
  return invoice;
}
```

**Lists need filtering, not checking.** "Show me my documents" can't check thousands of objects one by one. Either turn the rule into a query filter (`WHERE tenant_id = ? AND (owner_id = ? OR team_id IN (...))`), ask the permission service for the list of accessible IDs, or, for search, index the access list with each document and filter on it in the search query (5.15). The same applies to retrieval in an LLM system (11.34): filter retrieved documents by the user's permissions **before** they enter the prompt, because the model can't be trusted to withhold what it was given.

### Policy engines

When rules are scattered through `if` statements across many services, they drift, can't be audited and can't change without redeploys. A **policy engine** separates the decision from the code:

- **Policy enforcement point (PEP):** the code that asks and enforces the answer (middleware, a service handler, a sidecar).
- **Policy decision point (PDP):** evaluates policies and returns allow or deny (with reasons).
- **Policy information point (PIP):** where extra attributes come from (user directory, the resource's owner).
- **Policy administration:** where policies are written, reviewed and versioned, usually as code in git.

Options:

| Engine | Model | Typical use |
|---|---|---|
| Open Policy Agent (OPA), Rego language | General-purpose ABAC/RBAC over JSON input | Kubernetes admission, API authorization as a sidecar or library, infrastructure policy |
| Cedar (AWS; Amazon Verified Permissions) | RBAC + ABAC, analyzable policy language | Application permissions with formally checkable policies |
| SpiceDB, OpenFGA, Ory Keto | Zanzibar-style ReBAC with stored relationships | Sharing, nested groups, inherited permissions |
| Casbin and similar libraries | RBAC/ABAC models inside the app | Single service, simple central rules |

Deployment matters for latency: a PDP as a **library or sidecar** answers in microseconds with locally cached policies and data, while a **central service** gives one source of truth and stored relationships but adds a network hop to every check, so it needs caching, high availability, and a decision on what happens when it's down (usually fail closed, deny, for anything sensitive).

### Tenant isolation

In a multi-tenant SaaS product, the worst authorization bug is a cross-tenant leak: one customer sees another's data. Defences, in increasing strength and cost:

- **Tenant ID from the token, never from the request.** The URL or body may name a tenant, but the service compares it with the tenant in the verified token and rejects a mismatch.
- **Every query scoped by tenant,** enforced by a data-access layer that adds the filter automatically, so a developer can't forget it.
- **Row-level security in the database** (Postgres RLS): the app sets `app.tenant_id` per transaction and a policy filters every query, so even an unscoped query returns only that tenant's rows. Two details decide whether it actually works: table owners, superusers and roles with `BYPASSRLS` skip policies, so the app must connect as a separate non-owner role (or the table must use `FORCE ROW LEVEL SECURITY`); and the setting must be per transaction (`SET LOCAL`), or a pooled connection carries the previous request's tenant.
- **Schema or database per tenant:** stronger isolation and easy per-tenant export or deletion, at the cost of operating many schemas or databases and running migrations across all of them. Often used for large or regulated customers.
- **Everything else carries the tenant too:** cache keys, search indexes, object storage paths, queue messages, logs and analytics exports. A cache key `invoice:88213` shared across tenants is a leak waiting to happen; use `t:acme:invoice:88213`.

```sql
ALTER TABLE invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoices FORCE ROW LEVEL SECURITY;   -- applies to the table owner too
CREATE POLICY tenant_isolation ON invoices
  USING (tenant_id = current_setting('app.tenant_id', true)::uuid);
  -- missing_ok = true: with no tenant set, the value is NULL (no rows) or '' (cast error): either way it fails closed
-- the app connects as a role that doesn't own the table and lacks BYPASSRLS
-- per request, inside the transaction:
SET LOCAL app.tenant_id = '6d1f...';
```

### Least privilege

Give every identity, human or machine, only the access it needs, for only as long as it needs it:

- **Services:** each has its own database user with grants on its own tables only, its own cloud IAM role, and tokens scoped to the APIs it calls. A compromised image-resizing service should not be able to read the payments table.
- **Humans:** no standing production admin access. Use **just-in-time** access (request, approve, expire after hours), **break-glass** accounts for emergencies that alert loudly when used, and regular access reviews that remove roles nobody uses.
- **Tokens:** narrow scopes and audiences (`orders:read` for the reporting job, not `*`); downscope when passing a token to another service.
- **Third-party and AI agents:** an integration or LLM agent acting for a user should have at most that user's permissions, and ideally fewer, limited to the tools and data the task needs.

Every authorization decision that matters should also be **logged**: who, what, which resource, allowed or denied, and which policy decided. That is what answers audits and incident questions.

**Check yourself:** A support engineer needs to view one customer's account to debug a ticket. Describe an access design that lets them, without giving them standing access to every customer.

## Trade-offs

| | RBAC | ABAC | ReBAC |
|---|---|---|---|
| Expresses | Job functions ("editors can edit") | Conditions on attributes (department, region, state, time) | Ownership, sharing, groups, inheritance |
| Easy to answer "who has access?" | Yes | Hard: must evaluate rules per user | Yes, by expanding the graph |
| Data needed at check time | User's roles | Attributes of user, resource and context | Stored relationship tuples |
| Fails by | Role explosion | Opaque, hard-to-audit rules | Operating a critical, consistent, low-latency graph service |
| Good default for | Most internal tools and B2B admin roles | Adding conditions to RBAC | Collaboration products with sharing (docs, calendars, file storage) |

Further trade-offs:

- **Rules in code vs a policy engine:** code is simplest for one service with a few rules; a policy engine gives consistency, audits and changes without redeploys, at the cost of a new component, a policy language to learn, and either a network hop or a data-sync problem.
- **Central permission service vs local evaluation:** central gives one truth and immediate revocation but adds latency and a dependency on every request; local (library or sidecar) is fast but needs the relevant data synced to it and may be briefly stale.
- **Fail open vs fail closed:** if the PDP is unavailable, denying everything is safe but is an outage; allowing everything is available but is a breach. Fail closed for anything sensitive, and make the PDP highly available rather than tuning the failure mode.
- **Shared tables vs separate databases per tenant:** shared tables are cheap and simple to operate but rely on every query being scoped; separate databases isolate strongly but multiply operational work.

## Numbers to Know

- Broken object-level authorization: #1 on the OWASP API Security Top 10 in both the 2019 and 2023 editions.
- Zanzibar (2019 paper): trillions of relation tuples, millions of checks per second, 95th-percentile check latency under 10 ms.
- Local policy evaluation (OPA or Cedar as a library or sidecar): well under a millisecond per decision. A remote PDP call: around 1–10 ms within a region, so it needs caching on hot paths.
- A rough smell for role explosion: more roles than there are distinct job functions, or roles named after combinations of departments, regions and permissions.

## Gotchas

- **Checking permissions only at the gateway.** The gateway knows the route and the token's scopes, not who owns object 9001. Services that assume "it got here, so it's allowed" are open to any changed ID, any internal caller and any route the gateway rule missed. Do coarse checks at the gateway and object-level checks in the owning service.
- **Trusting IDs from the request without an object-level check.** A valid token plus someone else's invoice ID returns their invoice. Load objects through queries scoped to the caller's tenant and ownership, use one access function per resource type, and return 404 for objects the caller can't see. Unguessable IDs are not a control.
- **Role explosion.** Encoding region, department or object state into roles creates hundreds of roles that no one can audit. Keep roles for job functions, and move conditions to attributes and ownership or sharing to relationships.
- **Tenant ID taken from the URL or body** instead of the verified token.
- **Mass assignment:** request bodies copied onto records, so a user sets their own `role` or `tenantId`; whole records returned, exposing internal fields.
- **Privileged routes with no role check of their own** (function-level authorization), because "the UI only shows them to admins".
- **Caches, search indexes and exports not keyed by tenant** or filtered by permission.
- **List endpoints and search that skip the checks** applied to single-object reads.
- **Hiding UI controls as the only check.**
- **Background jobs and admin tools with full access** and no record of whose behalf they act on.
- **Stale permission reads** after a revocation (the new-enemy problem) when permissions are cached or replicated.

**Check yourself:** An endpoint `PATCH /users/{id}` lets users update their profile. The handler checks the token is valid and applies the body. What two separate authorization bugs could be in it?

## Interview Questions

**Q (High): A user changes the order ID in the URL and sees someone else's order. What went wrong, and how do you prevent it across a codebase?**

Answer: Broken object-level authorization: the service authenticated the user but never checked that the order belongs to them. Prevent it structurally. Take the user and tenant only from the verified token; load objects with queries scoped by tenant and ownership (`WHERE id = ? AND tenant_id = ? AND customer_id = ?`) rather than fetching by ID and checking later; route every handler through one access function per resource type; deny by default and test it (automated tests that call each endpoint with another user's IDs); return 404 for objects the caller can't see; and add database row-level security as a backstop for tenant scoping.

The trap: "switch the IDs to UUIDs so they can't be guessed" or "the gateway already checks the token". Both still trust an ID taken from the request; only an object-level ownership check in the service, on every read and write, fixes it.

**Q (High): Should authorization happen at the API gateway or in the services?**

Answer: Both, with different jobs. The gateway does coarse, data-free checks: the token is valid, it has the scope for this route, the caller's plan includes this endpoint, admins only on `/admin/*`. It can't do object-level checks because it doesn't have ownership, sharing or state data, and copying all of that into the gateway would make it a shared monolith. The owning service checks access to each specific object on every operation, including list, update and delete, and including calls from other services and background jobs.

The trap: checking permissions only at the gateway, so any changed ID or any path around the gateway is allowed.

**Q (High): How would you model permissions for a Google Drive or Google Calendar–style product with sharing?**

Answer: Relationship-based access. Store tuples such as "user Alice is owner of calendar c1", "group eng is viewer of folder f1", "doc d1's parent is folder f1", and a schema saying that editors are also viewers and that viewers of a parent are viewers of its children. A check walks the graph; list queries ask which objects a user can see. This is the model of Google's Zanzibar, available as SpiceDB or OpenFGA. Handle the new-enemy problem with consistency tokens so a check after a revocation never reads stale relationships, cache aggressively for latency, and index access lists into search so results are filtered by permission.

The trap: forcing sharing into RBAC, which leads to a role per object or per share and explodes.

**Q (Medium): What is role explosion, and how do you fix it?**

Answer: It's what happens when every new condition is expressed by creating another role: per region, per department, per product line, per state. Roles multiply into hundreds, overlap, and nobody can tell what they grant or who should have them, so access reviews fail and permissions creep. Fix it by keeping roles for job functions (viewer, editor, billing admin), scoping them to containers (editor of workspace w1), and moving the other dimensions out: conditions like region or document state into attribute rules (ABAC), ownership and sharing into relationships (ReBAC). Then prune roles nobody uses.

The trap: answering with "a better role naming scheme", which keeps the explosion.

**Q (Medium): A user can edit their own profile. The handler loads the user by the token's user ID and applies the request body. Is that safe?**

Answer: The object check is right, but the field check is missing. Applying the whole body is mass assignment: the user can include `role`, `tenantId`, `emailVerified` or `plan` and grant themselves privileges or move into another tenant. Use an explicit allowlist of fields each role may write for this action (and a separate list of fields each may read, so responses don't leak `passwordHash` or internal notes), reject or drop everything else, and test that privileged fields can't be set through self-service endpoints.

The trap: "it only loads the caller's own record, so there's no IDOR". The object is correct; the properties being written are not checked.

**Q (Medium): How do you keep tenants' data isolated in a multi-tenant SaaS?**

Answer: Derive the tenant only from the verified token. Scope every query by tenant through a data-access layer that adds the filter automatically, and back it with database row-level security so a forgotten filter returns nothing. Carry the tenant into cache keys, search indexes, storage paths, queue messages and exports. Use separate schemas or databases for large or regulated tenants that need stronger isolation or data residency. Test with cross-tenant requests in CI, and log access with the tenant for audits.

The trap: taking the tenant ID from the URL or request body, or isolating the database but sharing cache keys across tenants.

**Q (Medium): When would you use a policy engine like OPA or Cedar instead of permission checks in code?**

Answer: When rules are shared across many services or languages, change often, need review and audit, or must be explained ("why was this denied?"). The engine separates decision from enforcement: services send subject, action, resource and context, and get allow or deny. Run it as a library or sidecar for sub-millisecond decisions, with policies distributed from git and the needed data either passed in or synced. For a single service with simple rules, code is fine. For sharing and inheritance, a ReBAC service fits better than a general engine.

The trap: adding a central policy service called over the network on every request, with no caching and no plan for when it's down.

**Q (Low): What is the "new enemy" problem in permission systems?**

Answer: A revocation followed by new content, evaluated in the wrong order. Alice removes Bob from a folder, then adds a confidential document to it. If Bob's access check for the new document reads a replica or cache that still has him as a member, he sees content that was added only after he was removed. Zanzibar addresses it with a consistency token (zookie): when content is changed, the application obtains one and stores it with that content version, and later checks on the content pass it back, so they use permission data at least as new as the content. More generally: read-your-writes consistency for permission changes, and short cache lifetimes or explicit invalidation for revocations.

The trap: caching permission decisions for minutes with no invalidation, so revocations lag behind content changes.

## Self-Assessment

- [ ] Explain the subject, action, resource and context inputs, and where each comes from.
- [ ] Compare RBAC, ABAC and ReBAC, and pick one for a given product.
- [ ] Place coarse and object-level checks correctly between gateway, service and database.
- [ ] Write an object-level check that prevents IDOR, including for list endpoints.
- [ ] Design tenant isolation that survives a forgotten `WHERE` clause.
- [ ] Explain Zanzibar's relation tuples and the new-enemy problem.

## Links

- **Builds on:** [9.1 Authentication](01-authentication.md)
- **Used in:** [11.30 Google Calendar](../phase-11-design-problems/30-google-calendar.md), [11.34 LLM customer support bot](../phase-11-design-problems/34-llm-support-bot.md)
- **Next:** [9.3 Encryption and secrets](03-encryption-and-secrets.md)
