# 9.4 Protecting Against Abuse

## Quick Reference

| | |
|---|---|
| Layers | Edge (anycast CDN, DDoS scrubbing, WAF, bot management) → gateway (rate limits, quotas, size and cost limits) → service (validation, parameterized queries, object checks) → egress (SSRF controls) |
| DDoS | Network-layer floods are absorbed by capacity at the edge (anycast, scrubbing); application-layer floods look like real requests and are stopped by caching, rate limits, bot detection and cheap rejection |
| Rate limits, quotas, input limits | Key limits on what the attacker can't cheaply change (account, API key, tenant, target account, device); IP is only one signal. Cap body, header and JSON size, page size, query cost and time on every input |
| SSRF | Fetching a user-supplied URL lets the user reach your internal network and cloud metadata. Resolve, check and pin the IP, block private ranges, use an isolated egress proxy |
| Biggest traps | Rate limiting only by IP; no limits on request size or query cost; fetching user-supplied URLs that can reach internal endpoints |

## What Is This?

Abuse is anyone using your system in a way you didn't intend, at a scale or with a purpose that harms it or its users. It covers a wide range:

- **Overwhelming it:** distributed denial-of-service (DDoS) floods, from raw packets to expensive API calls.
- **Exploiting it:** injection (SQL, command, template, prompt), server-side request forgery (SSRF), oversized or deeply nested inputs.
- **Automating against it:** credential stuffing, scraping, scalping, inventory hoarding, fake signups, spam, fake reviews, promo-code and free-tier farming.

Authentication (9.1) and authorization (9.2) assume a legitimate caller and decide what they may do. Abuse protection deals with callers who are authenticated but malicious, or who arrive in such numbers that volume itself is the attack.

## Why Does It Exist?

Every public endpoint will be found, scanned and automated against. Attack tooling is cheap: botnets of compromised devices rent by the hour, residential proxy networks provide millions of real home IP addresses, and lists of billions of leaked username and password pairs circulate freely.

The costs are real and different for each kind of abuse:

- **Availability:** a flood takes the service down for everyone (3.2).
- **Money:** abuse of expensive endpoints (SMS sending, LLM calls, video transcoding, free compute) runs up bills directly. SMS "toll fraud", where bots trigger verification texts to premium numbers, has cost companies millions.
- **Accounts:** credential stuffing takes over real users' accounts, leading to fraud, support load and lost trust.
- **Data:** injection and SSRF leak databases and cloud credentials; the 2019 Capital One breach used SSRF to read credentials from the cloud instance metadata service.
- **Product quality:** spam, fake accounts and fake reviews degrade the product for real users.

No single control stops all of these. The design principle is **defence in depth**: cheap, broad filters as early as possible, and more precise, expensive checks later, applied only to what got through.

**Check yourself:** Why is an attack that sends 10,000 requests per second to `/search?q=<random>` harder to stop than one sending 10 million packets per second of junk UDP?

## How It Works

### Layered defence

```mermaid
graph LR
  I[Internet:<br/>users, bots, botnets] --> E[Edge: anycast CDN,<br/>DDoS scrubbing, WAF,<br/>bot management, cache]
  E --> G[Gateway: authentication,<br/>rate limits and quotas,<br/>size and cost limits]
  G --> S[Services: input validation,<br/>parameterized queries,<br/>object-level checks,<br/>abuse scoring]
  S --> X[Egress proxy:<br/>SSRF controls on<br/>outbound fetches]
  S --> D[(Data)]
```

Each layer stops what it can see cheaply. The edge sees volume and request shape but not accounts; the gateway sees API keys and users; services understand business actions ("five password resets for different accounts from one device") and are the only place that can judge them.

### DDoS at the network layer

Network and transport layer attacks (layers 3 and 4) try to exhaust bandwidth, packet-processing capacity or connection tables:

- **Volumetric floods:** UDP or ICMP junk at hundreds of gigabits to tens of terabits per second.
- **Reflection and amplification:** the attacker sends small requests with the victim's spoofed source IP to open servers (DNS, NTP, memcached, CLDAP), which send much larger responses to the victim. Amplification factors range from tens to tens of thousands of times.
- **SYN floods:** half-open TCP connections fill the server's connection table.

You can't absorb terabits with your own servers, so these are handled before traffic reaches you:

- **Anycast networks** (CDNs, cloud edges, 5.7) announce the same IP addresses from hundreds of locations, so a global flood is split across all of them and absorbed by aggregate capacity.
- **Scrubbing:** a provider filters attack traffic and forwards only clean traffic, either always on or diverted by DNS or BGP when an attack starts.
- **Protocol defences:** SYN cookies (the server keeps no state until the handshake completes), dropping traffic on ports and protocols the service doesn't use, and kernel-level filters.
- **Hide and lock down the origin:** if the origin's IP is known, attackers bypass the CDN entirely. Keep the origin unlisted in DNS, accept traffic only from the CDN's IP ranges, and authenticate the CDN to the origin (authenticated origin pulls with mTLS, or a secret header).

In practice: put internet-facing traffic behind a provider with DDoS protection (Cloudflare, AWS Shield with CloudFront, Google Cloud Armor, Akamai), and make sure there's no unprotected path around it.

### DDoS at the application layer

Application-layer (layer 7) attacks send valid HTTP requests, which pass straight through network defences because each one looks like a real user. They target what's expensive per request:

- **Cache-busting floods:** random query parameters (`/products?x=81723`) so every request misses the CDN cache and hits the origin.
- **Expensive endpoints:** search, login (slow password hashing, 9.1), report generation, GraphQL queries, anything with a big database query.
- **Slow attacks (Slowloris):** open many connections and send headers or bodies one byte at a time, holding connections and threads.
- **Protocol abuse:** HTTP/2 Rapid Reset (2023) opened and cancelled streams in a tight loop and produced record attacks of hundreds of millions of requests per second.

Defences:

- **Cache aggressively** at the CDN, and normalize the cache key (ignore unknown query parameters) so random parameters don't bust it (5.7). Serve stale content during origin trouble.
- **Rate limit** per client at the edge and gateway (5.13), with stricter limits on expensive endpoints.
- **Make rejection cheap:** decide before authentication lookups, body parsing or database calls (8.7).
- **Timeouts on slow clients:** limits on header and body read time, idle connections and connections per IP, which most reverse proxies enforce.
- **Challenge suspicious traffic** (below) rather than blocking outright, so real users caught by a rule can still pass.
- **"Under attack" modes** prepared in advance: stricter rules, challenges on all traffic to a hot path, disabling expensive features (8.7).

### Web application firewalls and CDN shielding

A **WAF** inspects HTTP requests against rules and blocks or challenges matches: managed rule sets for common attacks (SQL injection and cross-site scripting patterns, the OWASP Core Rule Set), known bad bots, custom rules ("block `POST /login` from this ASN"), geo rules and rate-based rules. It's most useful for:

- **Virtual patching:** blocking an exploit pattern for a newly disclosed vulnerability in minutes, while the code fix takes days.
- **Removing noise:** scanners and commodity exploits never reach the application.
- **Rate-based rules at the edge,** before traffic costs you anything.

Limits: WAFs match patterns, so they produce false positives (blocking legitimate requests that look like SQL) and false negatives (encoded or novel payloads pass). A WAF is a layer in front of secure code, never a replacement for parameterized queries and input validation. Roll out new rules in "count" or "log only" mode first.

**CDN shielding** combines the pieces: the CDN absorbs floods with anycast capacity, serves cached content without touching the origin, collapses concurrent misses for the same object into one origin fetch, and through an **origin shield** tier (5.7) funnels the remaining misses through a few locations so the origin sees a small, predictable load.

### Rate limits and quotas: choosing the key

Rate limiting algorithms (token bucket, sliding window) are covered in 5.13. For abuse, the important decision is **what to count by**, because the attacker controls some identifiers and not others:

| Key | Strength | Weakness |
|---|---|---|
| IP address | Works before login; cheap at the edge | Botnets and residential proxies rotate through millions of IPs; IPv6 gives one attacker billions of addresses; carrier NAT and offices put thousands of real users behind one IP |
| IP prefix or ASN | Catches rotation within a range (a /64 for IPv6, a hosting provider's ASN) | Coarse; blocks innocent neighbours |
| User account | Precise for logged-in actions | Attackers create many accounts; doesn't apply before login |
| API key or tenant | Matches business quotas and billing | A leaked key is abused at the key's full limit |
| Target of the action | Login attempts **per account being logged into**, password resets per email, SMS per destination number | Lets attackers lock out victims if it blocks rather than challenges |
| Device or session fingerprint | Survives IP rotation | Can be spoofed; privacy limits on collection |
| Global per endpoint | Protects capacity whatever the source | Blocks everyone once hit; a last-resort ceiling |

Use **several keys at once**, each with its own limit, and act on whichever trips first. For login, for example: per IP (generous, catches crude attacks), per IP prefix, per target account (slows guessing on one account, then requires a challenge rather than a lockout), per device, and a global failure-rate alarm.

**Quotas** are different from rate limits: they cap total consumption over a long period (requests per day, emails per month, compute minutes, LLM tokens) and usually tie to a plan or billing tier. They stop slow, steady abuse that never trips a per-second rate limit, and they cap financial exposure. Expensive resources should be quota'd by **cost**, not by request count: one GraphQL query or one video transcode can cost a thousand simple reads.

### Limits on every input

Anything a client sends can be made huge, deep or slow. Without limits, one request can use a whole server:

- **Body size** at the proxy (`client_max_body_size`, gateway limits), and per endpoint: 10 KB for a login, 1 MB for a JSON API, uploads via presigned URLs to blob storage (5.14) rather than through API servers.
- **Header size and count,** URL length.
- **JSON structure:** maximum nesting depth, array lengths, string lengths, number of fields. A 1 MB JSON document nested 100,000 levels deep can crash a recursive parser.
- **Page size:** `?limit=1000000` must be capped server-side (8.1).
- **Query cost:** GraphQL depth and complexity limits, persisted queries for public clients (8.2); bounded search queries (maximum terms, no leading wildcards); timeouts on database statements.
- **Decompression:** a few KB of gzip or a zip file can expand to gigabytes (a decompression bomb). Limit decompressed size and stream with a counter.
- **Regular expressions:** a vulnerable regex with nested quantifiers on user input can take exponential time (ReDoS). Use linear-time regex engines (RE2) or bound input length.
- **Time:** read timeouts, statement timeouts, overall request deadlines (8.6).

```typescript
import express from "express";

const app = express();
app.use(express.json({ limit: "100kb" }));            // reject large bodies before parsing

app.get("/api/orders", (req, res) => {
  const limit = Math.min(Number(req.query.limit) || 20, 100); // never trust the client's page size
  // ...
});

// Runs after parsing, so it protects your own recursive code (validators, serializers, ORMs);
// the parser itself is protected by the body-size cap above.
function assertDepth(value: unknown, max = 20, depth = 0): void {
  if (depth > max) throw new BadRequest("payload nested too deeply");
  if (value && typeof value === "object") {
    for (const v of Object.values(value)) assertDepth(v, max, depth + 1);
  }
}
```

### Injection

Injection happens when user input is interpreted as code or commands by an interpreter: SQL, a shell, an LDAP query, a template engine, a NoSQL query object, an HTML page, or an LLM prompt. The fix is the same idea in each case: **keep data and code in separate channels**.

- **SQL:** parameterized queries or a query builder, always. Never concatenate input into SQL. Identifiers that can't be parameters (a sort column) come from an allowlist.
- **NoSQL:** reject objects where strings are expected; `{ "password": { "$ne": null } }` sent as JSON can turn a MongoDB lookup into "any password".
- **OS commands:** avoid the shell; pass arguments as an array (`execFile`, not `exec`).
- **Templates and HTML:** auto-escaping templates; never render user input as a template.
- **Prompt injection:** text in user input or retrieved documents can instruct an LLM to ignore its rules. There's no parameterized-query equivalent, so limit what the model can do: least-privilege tools, permission checks outside the model (9.2), human confirmation for consequential actions.
- **Defence in depth:** least-privileged database users (9.2), so a successful injection in the reporting service can't drop tables or read the users table.

```typescript
// Vulnerable: input becomes SQL
await db.query(`SELECT * FROM users WHERE email = '${email}'`);

// Safe: input travels as a parameter, never parsed as SQL
await db.query("SELECT * FROM users WHERE email = $1", [email]);

// Identifiers can't be parameters: allowlist them
const SORTABLE = new Set(["created_at", "total", "status"]);
const sort = SORTABLE.has(req.query.sort as string) ? req.query.sort : "created_at";
```

### Server-side request forgery (SSRF)

Many features fetch a URL the user provides: webhooks (8.3), "import image from URL", link previews, PDF generators that load remote resources, OAuth and OIDC discovery URLs. The server makes the request from **inside your network**, so a user who supplies `http://169.254.169.254/latest/meta-data/iam/security-credentials/` (the cloud instance metadata service), `http://localhost:6379`, `http://10.0.3.17/admin` or `http://internal-billing.svc.cluster.local` gets your server to reach things no outsider should.

Naive defences fail:

- **Blocking the string `localhost` or `169.254.169.254`:** bypassed with `http://2852039166/`, `http://[::ffff:a9fe:a9fe]/`, `0.0.0.0`, or a public DNS name that resolves to a private IP.
- **Checking the URL's IP once, then fetching:** **DNS rebinding** returns a public IP for the check and a private one for the fetch.
- **Validating the first URL only:** the target responds with a redirect to an internal address.

Defences that work:

1. **Allowlist destinations** where possible (known partner domains, your own CDN).
2. **Resolve the hostname, check every resolved IP** against blocked ranges (loopback, private, link-local including the metadata range, carrier-grade NAT, IPv6 unique-local, IPv4-mapped IPv6), and **connect to the IP you checked** so DNS can't change in between.
3. **Disable redirects,** or re-validate each hop.
4. **Allow only `http`/`https` and expected ports.** No `file://`, `gopher://`, internal ports.
5. **Limit time and response size,** and don't return raw responses or detailed errors to the user (they reveal internal services).
6. **Isolate the fetcher:** run outbound fetches through an **egress proxy** in a network segment with no route to internal services (Stripe's open-source Smokescreen is an example), so even a bypass reaches nothing.
7. **Harden the metadata service:** AWS IMDSv2 requires a session token obtained with a `PUT` and limits the response's network hops, which defeats most SSRF reads; block metadata access from workloads that don't need it.

```typescript
import dns from "node:dns";
import net from "node:net";
import https from "node:https";
import ipaddr from "ipaddr.js";

function isPublic(address: string): boolean {
  let ip = ipaddr.parse(address);
  if (ip.kind() === "ipv6" && (ip as ipaddr.IPv6).isIPv4MappedAddress()) ip = (ip as ipaddr.IPv6).toIPv4Address();
  return ip.range() === "unicast"; // excludes private, loopback, linkLocal (169.254/16), uniqueLocal, carrierGradeNat…
}

// For hostnames, validation runs inside the connection's own DNS lookup, so the IP checked is the IP used
// (no rebinding gap). Node never calls this hook for IP literals, which fetchUserUrl checks itself.
const safeLookup = (host: string, opts: dns.LookupOptions, cb: (...args: any[]) => void) =>
  dns.lookup(host, { ...opts, all: true }, (err, addrs: dns.LookupAddress[]) => {
    if (err) return cb(err);
    if (!addrs.length || !addrs.every((a) => isPublic(a.address))) return cb(new Error("destination not allowed"));
    return opts.all ? cb(null, addrs) : cb(null, addrs[0].address, addrs[0].family);
  });

export function fetchUserUrl(raw: string, deadlineMs = 10_000): Promise<Buffer> {
  const url = new URL(raw); // normalizes tricks like https://2852039166/ to https://169.254.169.254/
  if (url.protocol !== "https:" || (url.port && url.port !== "443")) throw new Error("only https on 443");
  const host = url.hostname.replace(/^\[|\]$/g, ""); // [::1] → ::1
  if (net.isIP(host) && !isPublic(host)) throw new Error("destination not allowed"); // IP literals skip lookup
  return new Promise((resolve, reject) => {
    const req = https.get(url, {
      lookup: safeLookup,
      timeout: 5_000,                            // idle: no bytes for 5 s
      signal: AbortSignal.timeout(deadlineMs),   // total: a server dribbling bytes can't hold us forever
    }, (res) => {
      if (res.statusCode !== 200) { res.resume(); return reject(new Error(`status ${res.statusCode}, redirects not followed`)); }
      const chunks: Buffer[] = []; let size = 0;
      res.on("data", (c: Buffer) => { size += c.length; if (size > 5_000_000) req.destroy(new Error("too large")); else chunks.push(c); });
      res.on("end", () => resolve(Buffer.concat(chunks)));
      res.on("error", reject);
    });
    req.on("timeout", () => req.destroy(new Error("idle timeout")));
    req.on("error", reject); // also fires on the overall deadline
  });
}
```

Its limits: it trusts `ipaddr.js`'s range classification (new special-purpose ranges need a library update), it allows only `https` on 443, and it knows nothing about destinations that are public but still yours (your own public admin endpoints, a partner's internal API). Run it behind an isolated egress proxy anyway: application-level checks are one bug away from a bypass, as the IP-literal case shows.

### Running untrusted code

Some products run code users submit: online judges and coding interview platforms (11.29), notebooks, CI systems, serverless platforms, plugins. That's injection by design, so the defence is isolation rather than filtering:

- **Sandbox each run** in a container hardened with seccomp and no extra capabilities, a gVisor-style user-space kernel, or a microVM (Firecracker), never on hosts that hold secrets or reach internal services.
- **No network** (or an egress proxy with an allowlist), a read-only filesystem except a scratch directory, and a non-root user.
- **Hard limits** on CPU time, wall time, memory, process count (stopping fork bombs), output size and disk.
- **Queue and quota submissions** per user (8.7, 10.8), so one user's infinite loops can't monopolize the workers.

### Bot detection

Many abusive requests are technically valid and come from many IPs. Bot detection scores each request or session on many weak signals and combines them:

- **Network:** IP reputation, whether it's a data-center or known proxy ASN, request rate per IP and prefix.
- **Client fingerprint:** TLS handshake fingerprint (JA3/JA4), HTTP/2 settings and header order. A request claiming to be Chrome but with a Python library's TLS fingerprint is a bot.
- **Behaviour:** navigation patterns, timing between actions, mouse and touch events, whether the client loads the page's scripts and assets, hitting endpoints in an order no UI produces.
- **Account signals:** account age, verification state, past behaviour, links to other flagged accounts.

Responses should be **graduated**: allow, add friction (a JavaScript or proof-of-work challenge, an invisible challenge like Cloudflare Turnstile, or a CAPTCHA as a last resort), slow down, serve degraded results, silently flag for review, or block. Silent responses (shadow-banning a spammer, returning plausible but useless data to a scraper) stop the attacker from learning which signal caught them. Managed bot management at the CDN is usually a better start than building this yourself.

### Credential stuffing and account takeover

Attackers take username and password pairs leaked from other sites and try them on yours. Because people reuse passwords, a small fraction succeed, and lists contain billions of pairs. The traffic comes from residential proxies at a few attempts per IP, so per-IP limits barely notice it.

Defences, combined:

- **MFA,** especially phishing-resistant passkeys (9.1), which make a correct password insufficient.
- **Breached-password checks** at signup, password change and login (for example the Have I Been Pwned Pwned Passwords API, which uses k-anonymity: you send the first 5 characters of the SHA-1 hash, so the password never leaves your server).
- **Limits per target account** and per device, plus per IP and prefix, with challenges rather than hard lockouts (lockouts let attackers lock real users out on purpose).
- **Bot detection** on the login endpoint, and watching the global login failure rate: a jump from 5% to 60% failed logins is an attack in progress even if every IP is new.
- **Risk-based login:** a new device, new country or impossible travel triggers step-up authentication.
- **Same response and timing** for wrong password and unknown user, so attackers can't confirm which accounts exist.
- **Notify users** of new-device logins, and give them a way to end sessions (9.1).

### Spam and fake accounts

Fake accounts power most other abuse: spam, fake reviews, promo farming, scraping and fraud. The approach is to make bulk account creation expensive and to limit what new accounts can do:

- **Friction proportional to risk** at signup: email verification, disposable-domain blocklists, phone verification for higher-risk signups (with SMS cost controls), challenges when bot scores are high.
- **Trust that grows over time:** new accounts get low limits (messages, invites, posts with links, listings) that rise with age, verification and good behaviour.
- **Link analysis:** accounts sharing devices, payment instruments, IP ranges or behaviour patterns are clustered and actioned together, since attackers work in batches.
- **Content scoring:** classifiers and rules on posts and messages, with asynchronous review queues; rate limits on identical or near-identical content.
- **Feedback loops:** user reports and moderator decisions feed back into scores and rules.
- **Protect costly side effects:** sending SMS, emails or invitations on someone's behalf has a per-destination limit and a global budget, so your system can't be turned into a spam cannon or an SMS toll-fraud pump.

**Check yourself:** A free tier gives every new account 100 LLM requests per day. Within a week, thousands of new accounts appear, each using exactly 100 requests. Which controls from this page would you apply, and which would make no difference?

## Trade-offs

- **Security vs friction:** every challenge, verification step and limit also hits real users and costs conversions. Apply friction where risk is high (new devices, high bot scores, sensitive actions), not uniformly.
- **False positives vs false negatives:** strict rules block attackers and some customers; loose ones let abuse through. Prefer graduated responses (challenge, slow down) over hard blocks so mistakes are recoverable, and measure both rates.
- **Block vs silent handling:** blocking is clear and cheap but teaches attackers what triggered it; shadow-banning and decoy data slow their learning but are harder to debug and can hurt legitimate users caught by mistake.
- **Managed edge services vs building your own:** CDN-level DDoS protection, WAF and bot management bring capacity and global threat data no single company has, at a cost and with less control. Business-logic abuse (promo farming, fake reviews) still needs your own logic.
- **Fail open vs fail closed for limiters:** if the rate-limit store is down, failing open keeps the service up but removes protection; failing closed protects but turns a Redis outage into a full outage. Fail open for general traffic and closed for sensitive or costly endpoints like login and SMS sending (5.13).
- **Hard input limits vs flexibility:** tight limits occasionally reject legitimate large requests; offer separate paths for big inputs (presigned uploads, async jobs) instead of raising the global limit.

## Numbers to Know

- Largest reported volumetric DDoS attacks: tens of terabits per second (records passed 20 Tbps in 2025). Largest application-layer attacks: hundreds of millions of requests per second (HTTP/2 Rapid Reset, 2023).
- Amplification factors: DNS around 30–50×, NTP several hundred times, memcached up to about 50,000×.
- Credential stuffing success rate: typically around 0.1–2% of attempts, which is thousands of accounts per million attempts.
- Typical body limits: a few KB for login and auth endpoints, about 1 MB for JSON APIs; large files go directly to blob storage with presigned URLs.
- Cloud metadata service address: `169.254.169.254` (link-local), which every SSRF filter must block.
- IPv6: a single customer is often assigned a /64 or larger, about 1.8 × 10¹⁹ addresses, so per-IP limits on IPv6 must aggregate by prefix.

## Gotchas

- **Rate limiting only by IP.** Botnets and residential proxies spread attacks over millions of IPs at a few requests each, IPv6 gives one attacker effectively unlimited addresses, and NAT puts thousands of real users behind one address. Combine keys: account, API key, tenant, target account, device, IP prefix and global failure rates.
- **No limits on request size or query cost.** One 500 MB body, a deeply nested JSON document, `?limit=10000000`, a GraphQL query nested 20 levels deep or a decompression bomb can take down a server. Limit body, header, structure, page size, query cost, decompressed size and time, at the proxy and per endpoint.
- **Fetching user-supplied URLs that can reach internal endpoints.** Webhooks, image imports and link previews become SSRF, reaching cloud metadata credentials and internal admin APIs. Allowlist where possible; otherwise resolve, check every IP, connect to the checked IP, block redirects, and route through an isolated egress proxy.
- **An origin reachable directly,** bypassing the CDN's DDoS protection.
- **Cache keys including arbitrary query parameters,** so random parameters bust the cache.
- **Lockouts after failed logins,** which let attackers lock out real users at will.
- **Treating the WAF as the fix** instead of parameterized queries and validation.
- **Expensive side effects (SMS, email, LLM calls) without per-destination and global budgets.**

**Check yourself:** Your webhook feature lets customers register any HTTPS URL. List three different ways an attacker could use it to reach your internal network, and the control that stops each.

## Interview Questions

**Q (High): How would you protect a public API from abuse?**

Answer: In layers. At the edge, a CDN or DDoS provider with anycast absorbs volumetric attacks, caches what it can with normalized keys, and runs WAF rules and bot management; the origin accepts traffic only from the edge. At the gateway, authenticate, then apply rate limits on several keys (API key, user, tenant, IP prefix) and longer-period quotas tied to plans, weighted by cost for expensive operations, and enforce size limits. In services, validate input, use parameterized queries, check object-level permissions, cap page size and query cost, and apply business-level abuse rules. Outbound fetches go through an egress proxy. Monitor rejection and failure rates so attacks are visible.

The trap: "put a rate limiter on it". A limiter is one layer: it can't absorb a volumetric flood, it does nothing against a single injection or SSRF request, and an origin reachable directly bypasses the edge and its limits entirely.

**Q (High): Why isn't rate limiting by IP enough? What do you key limits on instead?**

Answer: Attackers rotate through botnets and residential proxies, so each IP sends only a few requests; IPv6 gives one host billions of addresses; and many real users share one IP behind carrier NAT or corporate networks, so tight per-IP limits block customers. Use several keys together: the authenticated user or API key, the tenant, the target of the action (login attempts per account being logged into, SMS per destination number), a device fingerprint, the IP prefix or ASN (a /64 for IPv6), and global per-endpoint ceilings and failure-rate alarms. Act on whichever trips first, with challenges rather than hard blocks where real users could be caught.

The trap: "limit each IP to N requests a minute". Residential-proxy rotation stays under any per-IP limit, IPv6 gives one attacker billions of addresses, and office and carrier NATs get real customers blocked.

**Q (High): Your service fetches images from URLs that users provide. What's the risk and how do you make it safe?**

Answer: SSRF: the fetch runs inside your network, so a URL pointing at `169.254.169.254`, `localhost`, private IPs or internal DNS names reaches cloud metadata credentials and internal services. Make it safe by allowlisting domains if possible; otherwise accept only https on standard ports, resolve the hostname, reject it if any resolved address is private, loopback, link-local or otherwise non-public, and connect to the exact IP you checked (to beat DNS rebinding); don't follow redirects or re-validate each; cap time and size; return generic errors. Run the fetcher behind an egress proxy with no route to internal networks, and require IMDSv2 so metadata needs a session token.

The trap: blocking a list of strings like `localhost` and `169.254.169.254`, which alternative encodings, DNS names and redirects bypass.

**Q (Medium): How do you defend the login endpoint against credential stuffing?**

Answer: Assume low-and-slow traffic from residential IPs using real leaked passwords. Offer and encourage MFA, ideally passkeys; check passwords against breach lists at signup and login; limit attempts per target account, per device and per IP prefix, responding with challenges rather than lockouts; run bot detection on the login flow; alert on the global login failure rate; use risk-based step-up for new devices or locations; give identical responses and timing for unknown users and wrong passwords; and notify users of new logins.

The trap: per-IP rate limits and account lockouts, which miss distributed attacks and let attackers lock out real users.

**Q (Medium): What's the difference between network-layer and application-layer DDoS, and how do you handle each?**

Answer: Network-layer attacks (UDP floods, reflection and amplification, SYN floods) aim to exhaust bandwidth and connection state; they're absorbed by capacity: anycast networks spreading the flood across many locations, scrubbing services, SYN cookies, and dropping unused protocols, with the origin hidden behind the edge. Application-layer attacks send valid HTTP requests aimed at expensive work (cache-busting URLs, search, login, slow connections); they pass network filters, so they're handled by caching with normalized keys, rate limits on expensive endpoints, bot detection and challenges, slow-client timeouts, cheap early rejection, and prepared degradation modes.

The trap: assuming a CDN alone stops application-layer floods, when cache-busting requests go straight to the origin.

**Q (Medium): Which limits should every API enforce on its inputs?**

Answer: Body size (globally at the proxy and tighter per endpoint), header size and URL length, JSON depth, array and string lengths, maximum page size regardless of what the client asks, query depth and cost for GraphQL or search, decompressed size for compressed uploads, regex input length or linear-time regex engines, and timeouts on reading the request, on database statements and on the whole request. Large files bypass the API through presigned uploads to blob storage.

The trap: "the proxy caps body size, so we're covered". The body limit is one of many: `?limit=10000000`, a deeply nested GraphQL query or a decompression bomb all fit in a small request, so with no limits on query cost one crafted request still exhausts memory or the database.

**Q (Medium): How do you prevent SQL injection, and does a WAF solve it?**

Answer: Use parameterized queries or a query builder for every query, so input is always sent as data and never parsed as SQL. Values that can't be parameters, such as sort columns or table names, come from an allowlist. Back it up with least-privileged database users per service, and treat NoSQL query objects the same way by rejecting objects where scalars are expected. A WAF is useful for blocking commodity attacks and virtual patching, but it matches patterns, so encoded or unusual payloads get through and legitimate input gets blocked. It's a layer in front of correct code, not a substitute.

The trap: relying on a WAF or on escaping input by hand instead of parameterization.

**Q (Low): How would you reduce fake account signups and the spam they produce?**

Answer: Make bulk creation expensive and early accounts limited. At signup: risk scoring with bot signals, email verification, disposable-domain blocking, phone verification for risky signups with per-number and global SMS budgets, and challenges when scores are high. After signup: low initial limits on messages, links, invites and listings that grow with account age and good behaviour; clustering of accounts sharing devices, payment details or IP ranges so a batch is removed together; content classifiers and near-duplicate detection; user reports feeding the model. Silent measures like shadow-banning slow attackers' learning.

The trap: a CAPTCHA at signup as the only control. Solving services and AI make CAPTCHAs cheap to pass, and they mostly annoy real users.

## Self-Assessment

- [ ] Draw the layers of abuse defence and say what each layer can and can't see.
- [ ] Distinguish network-layer from application-layer DDoS and the defences for each.
- [ ] Choose rate limit and quota keys for login, signup, SMS sending and a paid API.
- [ ] List the input limits an API needs and where to enforce them.
- [ ] Write a URL fetcher that resists SSRF, including DNS rebinding and redirects.
- [ ] Design defences against credential stuffing and fake accounts that don't lock out real users.

## Links

- **Builds on:** [5.7 CDN](../phase-05-building-blocks/07-cdn.md), [5.13 Rate limiter](../phase-05-building-blocks/13-rate-limiter.md)
- **Used in:** [11.29 LeetCode](../phase-11-design-problems/29-leetcode.md)
- **Next:** [9.5 Tracing and alerting](05-tracing-and-alerting.md)
