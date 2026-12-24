# 9.1 Authentication

## Quick Reference

| | |
|---|---|
| Sessions vs tokens | Authentication proves who the caller is (authorization, 9.2, decides what they may do). Session: an opaque ID in a cookie, looked up in a server-side store (easy to revoke). Token (JWT): signed claims the server verifies locally (no lookup, hard to revoke) |
| JWT rules | Short-lived access token (5–15 min) plus a refresh token that is stored server-side, rotated on use and revocable; verify signature, `iss`, `aud`, `exp` and pin the algorithm |
| OAuth 2.0 and OIDC | OAuth 2.0 grants an app access to an API (authorization code + PKCE for users, client credentials for services). OpenID Connect adds an ID token that says who the user is: that's what login needs |
| Passwords and MFA | Hash with a slow, salted function (Argon2id or scrypt, which are also memory-hard, or bcrypt); add a second factor, preferably phishing-resistant (passkeys, WebAuthn) |
| Biggest traps | Long-lived JWTs with no way to revoke them; OAuth alone as login; hashing passwords with a fast hash like SHA-256 |

## What Is This?

**Authentication** (often shortened to **authn**) answers "who is making this request?". It's the step where a caller proves an identity, a user with a password and a second factor, a service with a certificate, a partner with an API key, and the system turns that proof into something it can check on every later request: a session cookie or a token.

It's separate from **authorization** (authz, 9.2), which answers "is this identity allowed to do this?". A request with a valid token from user 42 is authenticated; whether user 42 may read order 9001 is an authorization question. Mixing the two up causes real bugs, such as treating "has a valid token" as "may do anything".

In a backend design, authentication shows up in four places:

- **Users logging in** to your product, with passwords, social login or company SSO.
- **Requests after login**, which carry a session cookie or an access token that every service must be able to trust.
- **Third-party apps** acting on a user's behalf (OAuth 2.0), such as a calendar app reading a user's email.
- **Services calling other services**, which need an identity too, not just "anything inside the network is trusted".

## Why Does It Exist?

HTTP is stateless: each request arrives with no memory of the last one. Without authentication, the server can't tell user 42 from user 43, so it can't personalize anything, enforce any permission or bill anyone.

The naive fix, sending the username and password with every request, fails quickly. The password crosses the network and sits in logs and memory thousands of times; every service must see it and check it; there's no way to give a third-party app limited access without giving it the password; and the user can't revoke one device without changing the password everywhere.

So authentication is split into two steps:

1. **Login (credential exchange):** the user proves their identity once, with something strong (password plus a second factor, a passkey, or a corporate identity provider).
2. **Request authentication:** the server issues a **credential with limited scope and lifetime**, a session ID or a token, that the client presents on each request. It can expire, be revoked and be limited to certain actions, and leaking it is less damaging than leaking the password.

As systems grow, that second step gets harder. A monolith can look up a session in its own database. Fifty microservices behind a gateway, mobile apps, partner integrations and background jobs all need to answer "who is this?" quickly, without each calling a central service on every request. Most of this page is about that trade: **checking locally (fast, hard to revoke) vs checking centrally (revocable, an extra lookup)**.

**Check yourself:** Why is a stolen session cookie less damaging than a stolen password, and in what situation is it just as bad?

## How It Works

### Storing passwords

If you store passwords at all (many products delegate this to an identity provider), the database must never contain them in a form that can be read back. A leaked user table is common; it must not turn into a leaked list of passwords, which users reuse on other sites.

Rules:

- **Hash, don't encrypt.** Encryption is reversible by whoever has the key. A password only needs to be compared, so store a one-way hash (hashing vs encryption is covered in 9.3).
- **Use a slow, salted function:** **Argon2id** (current first choice), **scrypt**, or **bcrypt**. They are designed to take tens to hundreds of milliseconds and, for Argon2id and scrypt, a lot of memory per guess, which makes mass guessing on GPUs expensive.
- **Salt every hash.** A random per-user salt (these functions generate and store it inside the hash string) means two users with the same password get different hashes, and precomputed tables (rainbow tables) are useless.
- **Never use a fast hash** like MD5, SHA-1 or SHA-256 on its own. They are built to be fast: one GPU computes billions of SHA-256 hashes per second, so most real passwords in a leaked table fall within hours.
- **Optionally add a pepper:** a secret key, kept outside the database (in a secrets manager or HSM, 9.3), mixed in with an HMAC. A database leak without the pepper is then useless for cracking.
- **Tune the cost and raise it over time.** Store the parameters with the hash (the hash string encodes them), and rehash on the next successful login when the parameters change.

```typescript
import argon2 from "argon2";

// OWASP's minimum for Argon2id: 19 MiB of memory, 2 iterations, 1 degree of parallelism.
const PARAMS = { type: argon2.argon2id, memoryCost: 19_456, timeCost: 2, parallelism: 1 };

export async function hashPassword(password: string): Promise<string> {
  return argon2.hash(password, PARAMS); // salt generated and embedded in the result
}

export async function checkLogin(user: UserRow, password: string): Promise<boolean> {
  const ok = await argon2.verify(user.passwordHash, password); // constant-time comparison
  if (ok && argon2.needsRehash(user.passwordHash, PARAMS)) {
    await db.users.update(user.id, { passwordHash: await hashPassword(password) });
  }
  return ok;
}
```

Around the hash, login itself needs protecting: rate limits per account and per IP, the same error message for "no such user" and "wrong password" (so attackers can't list valid emails), and defences against credential stuffing (9.4).

### Sessions: state on the server

The classic approach. After login, the server creates a random **session ID** (128 bits or more from a secure random generator), stores `sessionId → { userId, createdAt, expiresAt, device }` in a session store, and sends the ID in a cookie. On each request, it looks the ID up.

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as App server
  participant S as Session store (Redis)
  B->>A: POST /login (password + second factor)
  A->>S: SET sess:9f2c… {userId: 42} EX 86400
  A-->>B: Set-Cookie sid=9f2c… (HttpOnly, Secure, SameSite=Lax)
  B->>A: GET /orders (Cookie: sid=9f2c…)
  A->>S: GET sess:9f2c…
  S-->>A: {userId: 42}
  A-->>B: 200 orders for user 42
```

Properties:

- **Revocation is instant:** delete the session and the next request fails. "Log out of all devices" is a delete by user ID.
- **The cookie reveals nothing:** it's a random string, so leaking it in a log exposes access, not data.
- **Every request costs a lookup.** In a monolith that's one Redis call (well under a millisecond). Across many services, each needs access to the store, or the gateway resolves the session once and passes an identity downstream.
- **The store becomes critical:** if Redis is down, nobody is logged in. Replicate it, and never keep sessions in one app server's memory (that forces sticky sessions and logs users out on every deploy).

Cookie flags matter: `HttpOnly` (JavaScript can't read it, so cross-site scripting can't steal it), `Secure` (HTTPS only), `SameSite=Lax` or `Strict` (not sent on most cross-site requests). Rotate the session ID at login and at privilege changes, so an ID planted before login (session fixation) is worthless afterwards.

### Cross-site request forgery (CSRF)

Because the browser attaches cookies automatically, any site the user visits can make the browser send a request to your API with the user's session: a hidden form that posts to `/account/email`, for example. The attacker can't read the response, but the state change happens. That's **CSRF**, and it's the price of cookie-based authentication. A bearer token in an `Authorization` header is immune, because the browser never adds it on its own.

- **`SameSite=Lax`** stops cookies on cross-site `POST`s and subresource requests, which removes most CSRF. It still sends them on top-level `GET` navigations (so `GET` must never change state), and "site" means the registrable domain, so a compromised or user-content subdomain (`uploads.example.com`) counts as same-site.
- **Check the origin** of every state-changing request: reject it unless the `Origin` header (or `Sec-Fetch-Site: same-origin`) matches your own origin.
- **CSRF tokens** for forms and older browsers: a random value tied to the session, embedded in the page and required on every state-changing request; a cross-site page can't read it.
- **No state changes on `GET`,** and require JSON content types for APIs, which a plain cross-site form can't send without a CORS preflight.

### Tokens and JWTs: state in the token

A **JSON Web Token** carries the identity itself. It has three base64url-encoded parts joined by dots: `header.payload.signature`.

```text
header:  { "alg": "RS256", "kid": "2026-11-key-a", "typ": "JWT" }
payload: { "iss": "https://auth.example.com", "sub": "user_42", "aud": "api.example.com",
           "exp": 1797500000, "iat": 1797499100, "jti": "c1a9…", "scope": "orders:read" }
signature: RSASSA(header + "." + payload, private key)
```

- **Signed, not encrypted.** Anyone can decode the payload. Never put secrets or personal data you wouldn't show the user in a JWT (an encrypted variant, JWE, exists but is rarely needed).
- **Symmetric vs asymmetric signing.** `HS256` uses one shared secret to sign and verify, so every verifier can also mint tokens. `RS256` or `ES256` sign with a private key held only by the auth server, and services verify with the public key. Use asymmetric signing whenever more than one service verifies.
- **Key distribution:** the auth server publishes its public keys at a **JWKS** endpoint (`/.well-known/jwks.json`). The `kid` header says which key signed the token. Verifiers cache the key set and refetch when they see an unknown `kid`, which is how keys rotate without downtime: publish the new key, start signing with it, and remove the old one after the longest token lifetime has passed.
- **Standard claims:** `iss` (who issued it), `sub` (who it's about), `aud` (who it's for), `exp` (expiry), `iat` (issued at), `jti` (unique token ID, useful for revocation).

Verifying a JWT means checking **all** of these, not just decoding it:

```typescript
import { createRemoteJWKSet, jwtVerify } from "jose";

const jwks = createRemoteJWKSet(new URL("https://auth.example.com/.well-known/jwks.json")); // cached

export async function authenticate(authHeader: string | undefined) {
  const token = authHeader?.replace(/^Bearer /, "");
  if (!token) throw new Unauthorized();
  const { payload } = await jwtVerify(token, jwks, {
    issuer: "https://auth.example.com",
    audience: "api.example.com",   // a token minted for another API must be rejected here
    algorithms: ["RS256"],          // pin it: never trust the token's own "alg" header
    clockTolerance: 30,             // seconds of clock skew allowed on exp/nbf
  });
  if (await revoked.has(payload.jti as string)) throw new Unauthorized(); // optional denylist
  return { userId: payload.sub!, scopes: String(payload.scope ?? "").split(" ") };
}
```

Pinning the algorithm closes two well-known holes: tokens with `"alg": "none"` (no signature at all), and algorithm confusion, where an attacker signs an `HS256` token using the server's public RSA key as the HMAC secret.

The benefit of JWTs is that **any service can verify a request with no network call**, using a cached public key. That's why gateways and microservices like them. The cost is that a JWT is valid until it expires, whatever happens in the meantime: the user logs out, changes their password, is fired or has their laptop stolen.

### Expiry, refresh tokens and revocation

The standard answer to "JWTs can't be revoked" is to make them short-lived and pair them with something that can be revoked:

- **Access token:** a JWT, valid for 5–15 minutes, sent on every API call and verified locally.
- **Refresh token:** a long random opaque string (days to weeks), **stored server-side** (hashed), sent only to the auth server's token endpoint to get a new access token.

```mermaid
sequenceDiagram
  participant C as Client
  participant API as API / gateway
  participant AS as Auth server
  C->>API: GET /orders (access token, 10 min left)
  API-->>C: 200 (verified locally, no call to auth)
  Note over C: 10 minutes later the access token expires
  C->>API: GET /orders (expired token)
  API-->>C: 401
  C->>AS: POST /token grant_type=refresh_token (refresh token R1)
  AS->>AS: R1 valid, not revoked, not used before?
  AS-->>C: new access token + new refresh token R2 (R1 now invalid)
```

Revocation then works at two speeds:

- **Revoke the refresh token** (logout, password change, admin action): the user can't get new access tokens, and loses access within one access-token lifetime at most.
- **When minutes are too long** (a compromised account, a fired employee with admin rights), add a check:
  - a **denylist** of revoked `jti` values (or user IDs) in Redis, kept only until those tokens would have expired anyway, so it stays small;
  - a **token version** per user (`tv` claim); bumping it invalidates all older tokens, at the cost of a cached lookup per request;
  - **token introspection** (RFC 7662), where the resource server asks the auth server about each token, which is accurate but brings back the central lookup.

**Refresh token rotation** issues a new refresh token on every use and invalidates the old one. If an old one is ever presented again, someone has a copy: the auth server revokes the whole token family and forces a fresh login. That turns a stolen refresh token into a detected one.

```typescript
async function refresh(presented: string) {
  const hash = sha256(presented); // a fast hash is fine: the token is random, not a password
  const result = await db.transaction(async (tx) => {
    // Claim the token atomically: only one caller can flip used_at from NULL.
    const claimed = await tx.query(
      `UPDATE refresh_tokens SET used_at = now()
        WHERE hash = $1 AND used_at IS NULL AND revoked_at IS NULL AND expires_at > now()
        RETURNING id, family_id, user_id`, [hash]);
    if (claimed.rowCount === 1) {
      const { family_id, user_id } = claimed.rows[0];
      const next = randomToken(32);
      await tx.query(
        `INSERT INTO refresh_tokens (hash, family_id, user_id, expires_at)
         VALUES ($1, $2, $3, now() + interval '30 days')`, [sha256(next), family_id, user_id]);
      return { accessToken: await signAccessToken(user_id), refreshToken: next };
    }
    // Not claimable: unknown, expired, revoked, or already used. Already used means a copy exists.
    const old = await tx.query(`SELECT family_id FROM refresh_tokens WHERE hash = $1 AND used_at IS NOT NULL`, [hash]);
    if (old.rowCount === 1) {
      await tx.query(`UPDATE refresh_tokens SET revoked_at = now() WHERE family_id = $1`, [old.rows[0].family_id]);
    }
    return null; // return, don't throw, so the family revocation commits
  });
  if (!result) throw new Unauthorized();
  return result;
}
```

The conditional `UPDATE` is what makes rotation safe under concurrency: a read-then-write version lets two simultaneous refreshes with the same token both succeed and fork the family. The sketch has one known limit: a legitimate client that refreshes twice in parallel (two browser tabs, a mobile retry after a timeout) looks like reuse and gets logged out. Production systems usually allow a short grace window, a few seconds in which the previous token may be presented again and gets the same successor back, or they serialize refreshes in the client.

Where the browser keeps tokens matters too. A token in `localStorage` can be read by any script injected into the page. The safer pattern for web apps is to keep tokens on the server side of the web app (a backend-for-frontend) and give the browser only an `HttpOnly` session cookie, which brings back the session model for the browser while services still use tokens behind it.

### OAuth 2.0: delegated access

OAuth 2.0 solves a different problem: letting an application access an API **on a user's behalf**, with limited permissions, without ever seeing the user's password. Four roles:

- **Resource owner:** the user.
- **Client:** the app that wants access (a mobile app, a web app, a third-party integration).
- **Authorization server:** issues tokens after the user consents (your auth service, Google, Okta, Auth0, Keycloak).
- **Resource server:** the API that accepts the tokens.

The output is an **access token** with **scopes** (`calendar.read`, `orders:write`) that the resource server checks.

**Authorization code flow with PKCE** is the standard flow for any client acting for a user, including mobile apps and single-page apps:

```mermaid
sequenceDiagram
  participant U as User's browser
  participant C as Client app
  participant AS as Authorization server
  participant RS as Resource server (API)
  C->>C: make code_verifier (random), code_challenge = SHA256(verifier)
  C->>U: redirect to AS /authorize?client_id&redirect_uri&scope&state&code_challenge
  U->>AS: user logs in and approves scopes
  AS->>U: redirect to redirect_uri?code=abc&state=…
  U->>C: code=abc (client checks state matches)
  C->>AS: POST /token code=abc + code_verifier (+ client secret if it has one)
  AS->>AS: SHA256(code_verifier) == stored code_challenge?
  AS-->>C: access token (+ refresh token, + ID token with OIDC)
  C->>RS: API call with Authorization: Bearer ACCESS_TOKEN
```

- The short-lived **code** travels through the browser, where it could be intercepted; the **tokens** travel only on the direct back-channel call to `/token`.
- **PKCE** (Proof Key for Code Exchange, RFC 7636) stops an intercepted code from being useful: only the client that made the original `code_verifier` can redeem it. It was designed for apps that can't keep a secret (mobile and browser apps). The OAuth security best practice (RFC 9700) makes it mandatory for public clients and recommends it for confidential ones too, and the OAuth 2.1 draft builds it into the flow. Use the `S256` challenge method (base64url of the SHA-256 hash), never `plain`.
- **`state`** ties the response to the request the client started, blocking forged redirects (CSRF on the login flow). The `redirect_uri` must match a pre-registered value exactly.

**Client credentials** is the flow for a service acting **as itself**, with no user: it authenticates to the authorization server with its own credentials (a secret, or better a signed JWT assertion or mTLS) and gets an access token with the scopes granted to that service. It's common for partner APIs and machine-to-machine calls.

Older flows to avoid: the **implicit** flow (tokens returned in the URL fragment, exposed to the browser history and scripts) and the **resource owner password** grant (the app collects the user's password, which is exactly what OAuth exists to prevent). Both are dropped in OAuth 2.1. Devices with no browser, such as TVs and CLIs, use the **device authorization grant** (show a code, approve on a phone).

### OpenID Connect: OAuth plus identity

OAuth 2.0 alone **doesn't tell the client who the user is**. An access token is meant for the resource server: its format is not defined for the client, it may be opaque, and its audience is the API. A client that "logs the user in" because it received an access token is making an assumption OAuth doesn't support. The classic failure: a malicious app obtains an access token that some user granted to *it*, then presents it to your app's "log in with X" endpoint; if your app just calls an API with that token and reads back a user ID, the attacker is logged in as that user, because nothing checks the token was issued to your app.

**OpenID Connect (OIDC)** is a thin identity layer on top of OAuth 2.0:

- The client asks for the `openid` scope, and the token response includes an **ID token**: a JWT whose `aud` is the client itself, with `sub` (a stable user ID), `iss`, `exp`, `nonce`, and optional claims like `email`.
- The client verifies the ID token's signature, issuer, **audience (its own client ID)**, expiry and `nonce` (which binds the token to this login attempt). Then it knows who logged in, for this app, just now.
- Standard extras: a **discovery document** (`/.well-known/openid-configuration`) listing endpoints and keys, and a **UserInfo** endpoint for profile claims.

The rule to remember: **the ID token is for the client to learn who the user is; the access token is for the API to decide what the caller may do.** Don't send ID tokens to APIs, and don't treat access tokens as proof of login.

### Single sign-on

**Single sign-on (SSO)** lets a user log in once at an **identity provider (IdP)**, such as Okta, Microsoft Entra ID or Google Workspace, and then access many applications without logging in again.

- Each app is a client of the IdP (OIDC for modern apps, **SAML 2.0** for many enterprise ones). When an unauthenticated user arrives, the app redirects to the IdP.
- The IdP has its own session cookie. If the user already logged in there, it returns an identity assertion straight away, with no prompt; that's the "single" part.
- Each app then creates **its own session** for the user. Logging out of one app doesn't end the others or the IdP session; single logout is possible but unreliable, which is why short app sessions and IdP-side deprovisioning matter.
- For B2B products, "support SSO" means each customer company can connect its own IdP, so its employees log in with company accounts and are cut off when they leave. **SCIM** is the companion protocol for creating and removing accounts automatically.

### Service-to-service authentication

Inside a microservice system, "the request came from inside the network" is not an identity. An attacker who gets into one service, or a misconfigured route, can then call everything. Each service should be able to tell which service is calling it (and often on behalf of which user). Common approaches, often combined:

- **Mutual TLS with workload identity:** each service gets a short-lived certificate naming it (for example a SPIFFE ID), issued and rotated automatically, often by a service mesh (8.5). Both sides verify certificates on every connection, so the receiver knows the calling service cryptographically.
- **Service tokens from client credentials:** a service gets an OAuth access token for itself and sends it as a bearer token; the receiver checks issuer, audience and scopes.
- **Propagating the user:** the gateway verifies the user's token and either forwards it or exchanges it for a short-lived **internal token** (token exchange, RFC 8693) whose audience is the downstream service and whose scopes are narrower. Downstream services then know both "called by the checkout service" and "on behalf of user 42".
- **API keys** for third parties: long random strings identifying a customer or integration, stored hashed, scoped, rotatable, with more than one active per customer so they can rotate without downtime. They identify a client but not a user, and they don't expire on their own, so treat them as secrets (9.3).

The gateway (5.4) is the natural place to authenticate external callers; it then passes a verified identity downstream. Services can trust that identity only if they can be sure it came from the gateway: by mTLS, by a signed internal token, or by strict network isolation.

### Multi-factor authentication

A password alone fails often: reuse across sites, phishing, guessing, leaks. **MFA** requires a second, different kind of factor:

| Factor | How it works | Strength |
|---|---|---|
| SMS or email codes | A one-time code sent to the phone or inbox | Weak: SIM swapping, interception, and users type the code into phishing pages |
| TOTP apps | A code derived from a shared secret and the current 30-second window (RFC 6238) | Good against password leaks; still phishable, since a fake site can relay the code within the window |
| Push approval | Approve a prompt in an app | Convenient; vulnerable to "MFA fatigue" (spamming prompts until the user taps yes) unless number matching is required |
| WebAuthn / passkeys / security keys | A key pair per site; the device signs a challenge, and the browser binds the signature to the real site's origin | Phishing-resistant: a fake domain gets a signature that's useless for the real one |

Design points: offer passkeys first; require **step-up authentication** (a fresh factor) for sensitive actions such as changing the email address, adding a payout account or viewing secrets; and treat **account recovery** as part of authentication, because a "forgot password" flow that only needs access to an email inbox is the real strength of the account.

**Check yourself:** A user reports their laptop was stolen. With 15-minute access tokens and 30-day rotating refresh tokens, what do you revoke, and how long can the thief still call your API?

## Trade-offs

| | Server-side sessions | Self-contained tokens (JWT) |
|---|---|---|
| Per-request check | Lookup in a session store | Local signature check with a cached public key |
| Revocation | Instant: delete the session | Not possible until expiry, unless you add a denylist or a lookup |
| Scales across services | Every service needs the store, or a gateway resolves sessions | Any service verifies independently |
| Size on each request | A short ID | Hundreds of bytes to a few KB, sent on every call |
| Exposure if leaked | Access until revoked; reveals nothing | Access until expiry; payload readable |
| Best fit | Browser apps, monoliths, anything needing instant logout | Gateways and microservices, mobile and API clients, short-lived access |

The common production design uses both: an `HttpOnly` session cookie between the browser and a backend-for-frontend or gateway, short-lived JWTs between the gateway and services, and long-lived, revocable refresh tokens kept server-side.

Other trade-offs:

- **Access-token lifetime:** shorter means faster effective revocation but more refresh traffic to the auth server; longer means fewer refreshes but a longer window for stolen tokens. 5–15 minutes is the usual middle.
- **Build vs buy identity:** an identity provider (Auth0, Okta, Cognito, Keycloak, Entra ID) gives OIDC, SSO, MFA, passkeys and breach detection, at a per-user cost and with a critical external dependency. Building it yourself is cheaper per user and fully controllable, but every password-reset and token-rotation bug is yours.
- **Hash cost vs login latency and capacity:** a hash costing 100 ms of CPU blocks a core for 100 ms per login attempt. That's fine for normal logins but becomes a denial-of-service lever during credential stuffing, so the login endpoint also needs rate limits.
- **MFA strength vs friction:** passkeys are both stronger and faster for users once set up; SMS is easy to roll out but the weakest. Requiring MFA everywhere reduces account takeover but increases support load from lost devices.

## Numbers to Know

- Access tokens: 5–15 minutes. Refresh tokens: days to weeks (7–90 days is common), rotated on every use. Sessions: idle timeouts of minutes (banking) to weeks (consumer apps).
- Session IDs and refresh tokens: at least 128 bits of randomness from a cryptographically secure generator.
- Argon2id minimum (OWASP): 19 MiB memory, 2 iterations, 1 thread. bcrypt: cost 10 or higher, and it only uses the first 72 bytes of a password. Target roughly 100 ms or more per hash on your hardware.
- Fast hashes: a single modern GPU computes tens of billions of MD5 and billions of SHA-256 hashes per second, so an 8-character password hashed with SHA-256 is cheap to crack.
- JWT verification with a cached key: tens of microseconds of CPU. A JWT is typically 500 bytes to 2 KB.
- TOTP: a 6-digit code per 30-second window; servers usually accept one window either side for clock skew.

## Gotchas

- **Long-lived JWTs with no way to revoke them.** A 30-day JWT verified only by signature stays valid after logout, password change and account deletion, and a stolen one works for a month. Use 5–15 minute access tokens, keep revocable refresh tokens server-side with rotation and reuse detection, and add a denylist or token version for cases that can't wait.
- **Using OAuth alone as login.** OAuth 2.0 is authorization: it proves some app was granted access, not who is using your app. An access token issued to a different client can be replayed at your login. Use OpenID Connect and verify the ID token, including that its audience is your client ID and its nonce matches.
- **Hashing passwords with a fast hash like SHA-256.** Even salted, GPUs test billions of guesses per second. Use Argon2id, scrypt or bcrypt with tuned costs, and upgrade old hashes at the next login.
- **Not checking `aud` and `iss`, or trusting the token's `alg`.** A valid token for another service, or one signed with `none`, gets accepted.
- **Sensitive data in the JWT payload,** forgetting it's only base64-encoded.
- **Tokens in `localStorage`,** where any injected script can read them; prefer `HttpOnly` cookies with a backend-for-frontend.
- **Cookie sessions with no CSRF defence,** or state changes on `GET`: `SameSite`, an `Origin` check and CSRF tokens for forms.
- **Session IDs not rotated at login,** allowing session fixation.
- **Login and reset endpoints that reveal whether an account exists,** through different messages or response times.
- **Trusting identity headers from inside the network** without mTLS, a signed token, or strict isolation.
- **SMS as the only second factor** for high-value accounts.

**Check yourself:** A colleague proposes adding a `role: "admin"` claim to 24-hour JWTs so services don't need to look up roles. What goes wrong when an admin is demoted?

## Interview Questions

**Q (High): Sessions or JWTs: which would you use, and why?**

Answer: It depends on who checks the credential. Server-side sessions give instant revocation and leak nothing, at the cost of a store lookup per request; they suit browser apps and monoliths. JWTs let any service verify a request locally with a cached public key, which suits gateways, microservices and mobile or API clients, but they can't be revoked before expiry. Most systems use both: an `HttpOnly` session cookie to a backend-for-frontend or gateway, short-lived JWTs (5–15 minutes) between the gateway and services, and revocable refresh tokens stored server-side.

The trap: picking JWTs "because they're stateless" and then issuing day-long tokens, so logout and account suspension don't work.

**Q (High): How do you revoke a JWT?**

Answer: You can't change a signed token, so limit how long it lives and control its renewal. Issue access tokens for 5–15 minutes and pair them with refresh tokens kept server-side; revoking the refresh token (logout, password change, admin action) stops new access tokens, so access ends within one access-token lifetime. Rotate refresh tokens on every use and revoke the whole family if an old one is reused. For immediate cut-off, keep a denylist of revoked `jti`s or user IDs in Redis until those tokens would expire, or a per-user token version checked against a cache; both add a lookup, so apply them where the risk justifies it.

The trap: "JWTs are stateless, so you can't revoke them; just give them a day's expiry". That leaves long-lived JWTs verified by signature alone, valid after logout, password change or account suspension.

**Q (High): What's the difference between OAuth 2.0 and OpenID Connect? Can you use OAuth for "Log in with Google"?**

Answer: OAuth 2.0 is delegated authorization: a user lets an app call an API with certain scopes, and the app gets an access token meant for that API. It defines nothing about who the user is, and the access token's audience is the API, not your app. OpenID Connect adds identity on top: with the `openid` scope, the token response includes an ID token, a signed JWT whose audience is your client ID and which carries the user's `sub`, issuer, expiry and your `nonce`. "Log in with Google" should use OIDC and validate the ID token. Treating an access token as proof of login lets an attacker replay a token issued to their own app.

The trap: "OAuth is a login protocol". It's authorization; OIDC adds authentication.

**Q (High): How should passwords be stored?**

Answer: As a slow, salted, memory-hard hash: Argon2id (or scrypt or bcrypt) with costs tuned so one hash takes about 100 ms or more on your servers, a random salt per user stored in the hash string, and the parameters encoded so they can be raised later, rehashing at the user's next login. Optionally add a pepper (an HMAC key outside the database). Never store them encrypted, since that's reversible, and never use a fast hash. Protect the login endpoint with rate limits and credential-stuffing defences, and return the same error for unknown users and wrong passwords.

The trap: salted SHA-256. The salt stops precomputed tables but not GPUs testing billions of guesses per second.

**Q (High): Walk through the OAuth authorization code flow with PKCE. Why is PKCE needed?**

Answer: The client generates a random `code_verifier` and sends its SHA-256 hash as the `code_challenge`, with `state`, scopes and a registered `redirect_uri`, when redirecting the user to the authorization server. The user logs in and consents; the server redirects back with a short-lived code. The client checks `state`, then posts the code and the original `code_verifier` to the token endpoint over a direct connection; the server checks the hash matches and returns tokens. The code passes through the browser and could be intercepted (by a malicious app registered for the same redirect scheme, logs, or history); PKCE makes an intercepted code useless without the verifier, which never left the client. Current guidance (RFC 9700) makes it mandatory for public clients such as mobile apps and SPAs, and recommends it for server-side clients as well.

The trap: "a mobile app or SPA should use the implicit flow, since it can't keep a client secret", or collecting the password with the password grant. Both are deprecated; the answer is authorization code with PKCE.

**Q (Medium): How do microservices authenticate each other, and how does a downstream service know which user a request is for?**

Answer: Each service needs its own identity: mutual TLS with short-lived workload certificates (often issued by a service mesh), or OAuth client-credentials tokens with an audience and scopes. For user context, the gateway verifies the user's token once, then forwards it or exchanges it for a short-lived internal token scoped to the downstream service (token exchange), so the callee can verify both the calling service and the user cryptographically. Plain `X-User-Id` headers are acceptable only if services are reachable solely through the gateway.

The trap: "it's inside the VPC, so it's trusted". One compromised service can then impersonate any user to every other service.

**Q (Medium): Where should a single-page web app keep its tokens?**

Answer: Preferably not in the browser at all. Run a thin backend-for-frontend that performs the OAuth flow, keeps the access and refresh tokens server-side, and gives the browser an `HttpOnly`, `Secure`, `SameSite` session cookie; the BFF attaches tokens when it calls APIs. If tokens must live in the browser, keep the access token in memory only, use short lifetimes and rotating refresh tokens, and lock down cross-site scripting with a strict content security policy. `localStorage` is readable by any script that runs on the page.

The trap: storing a long-lived token in `localStorage`, where one XSS bug exposes every user's session.

**Q (Medium): You moved the web app from tokens in `localStorage` to an `HttpOnly` session cookie. What new attack must you now defend against, and how?**

Answer: Cross-site request forgery. The browser attaches the cookie to any request to your domain, including one triggered by a form or script on an attacker's page, so the attacker can make a logged-in user change their email or transfer money without reading anything. Defend in layers: `SameSite=Lax` or `Strict` on the session cookie; never change state on `GET`; check the `Origin` header (or `Sec-Fetch-Site`) on every state-changing request and reject foreign origins; require a JSON content type on APIs, which forces a CORS preflight for cross-origin callers; and use CSRF tokens for HTML forms. Remember that `SameSite` treats subdomains of the same registrable domain as same-site.

The trap: "the cookie is `HttpOnly` and `Secure`, so we're safe". Those flags stop scripts reading it and plain-HTTP leaks; neither stops another site making the browser send it.

**Q (Medium): Which MFA methods would you offer, and what's the weakest part of most MFA setups?**

Answer: Passkeys or security keys first, because WebAuthn binds each signature to the real site's origin, so phishing pages can't relay it; TOTP apps as a fallback; push with number matching; SMS only as a last resort. Require step-up authentication for sensitive actions. The weakest part is usually recovery: if losing the second factor can be fixed by clicking an email link or calling support with easily found personal details, the account is only as strong as that path. Use recovery codes, multiple registered factors, and slower, verified recovery for high-value accounts.

The trap: treating SMS codes as strong MFA, or forgetting that account recovery bypasses the second factor.

**Q (Low): How do you rotate the signing key for JWTs without logging everyone out?**

Answer: Use asymmetric keys with a `kid` header and publish public keys at a JWKS endpoint that verifiers cache. Add the new public key to the JWKS first and wait for caches to refresh; then start signing new tokens with the new private key; keep the old public key published until the longest-lived token it signed has expired, then remove it. Verifiers that see an unknown `kid` refetch the JWKS (with a rate limit). If a key is compromised, remove it immediately and accept that tokens signed with it must be reissued.

The trap: one symmetric secret shared by all services, so rotating it means a coordinated redeploy of everything, and any service can forge tokens.

## Self-Assessment

- [ ] Explain the difference between authentication and authorization with an example.
- [ ] Compare sessions and JWTs, and design a hybrid with access tokens, refresh tokens and revocation.
- [ ] List every check needed to verify a JWT, and explain algorithm pinning.
- [ ] Draw the authorization code flow with PKCE and explain what PKCE and `state` each prevent.
- [ ] Explain why OAuth alone isn't login and what OIDC's ID token adds.
- [ ] Store passwords correctly and pick MFA methods by phishing resistance.

## Links

- **Builds on:** [8.1 REST API design](../phase-08-apis-and-architecture/01-rest-api-design.md)
- **Next:** [9.2 Authorization](02-authorization.md)
