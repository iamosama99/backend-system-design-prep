# 9.3 Encryption and Secrets

## Quick Reference

| | |
|---|---|
| In transit | TLS on every hop, including traffic inside the data center; mTLS when both sides must prove who they are |
| At rest | Disk or volume encryption protects lost hardware; application-level (field) encryption protects data from anyone who can query the database or read a backup |
| Envelope encryption and rotation | Data is encrypted with a data key (DEK); the DEK is encrypted with a key-encryption key (KEK) held in a KMS that never releases it. Store the wrapped DEK and the key version next to the data, and keep old versions for decryption until nothing uses them |
| Secrets | Live in a secrets manager (Vault, AWS Secrets Manager), fetched at runtime by workload identity, short-lived where possible; never in git, images or logs |
| Biggest traps | Secrets committed to git; rotating keys with no way to read data encrypted under old ones; data encrypted at rest but logged in plain text |

## What Is This?

Encryption turns readable data (plaintext) into unreadable data (ciphertext) that only holders of the right key can turn back. In backend systems it appears in three places:

- **In transit:** data moving over a network, between a client and your edge, or between your own services and databases. TLS (2.3) is the standard.
- **At rest:** data sitting on disks, in databases, in object storage, in backups and in queues.
- **End to end:** data encrypted on the sender's device and decrypted only on the recipient's, so the servers in between, including yours, can't read it.

**Secrets** are the small pieces of data that unlock everything else: database passwords, API keys, OAuth client secrets, signing keys, TLS private keys, encryption keys. Managing them, meaning where they're stored, who can read them, how they're delivered to services and how they're changed, is as important as the encryption itself, because strong encryption with a leaked key protects nothing.

Two related tools are often confused with encryption:

| | Reversible? | Needs a key? | Use for |
|---|---|---|---|
| **Encoding** (base64, hex) | Yes, by anyone | No | Representing bytes as text. Not security |
| **Hashing** (SHA-256; Argon2id for passwords) | No | No | Integrity checks, fingerprints, password storage (9.1) |
| **Keyed hashing** (HMAC-SHA256) | No | Yes | Signing webhooks and tokens, blind indexes for lookups on encrypted data |
| **Encryption** (AES-GCM, ChaCha20-Poly1305) | Yes, with the key | Yes | Data you need to read back |

The rule of thumb: if you only need to **compare** a value later (a password, an API key), hash it. If you need to **read it back** (a social security number, a medical note), encrypt it.

## Why Does It Exist?

Because data leaks through many paths, and each layer of encryption closes some of them:

- **Networks are not private.** Traffic crosses shared switches, cloud provider networks, links between data centers and, for users, coffee-shop Wi-Fi. Without TLS, anyone on the path can read or change it. Inside your own network, an attacker who has compromised one machine can sniff traffic between others.
- **Disks get lost, resold and snapshotted.** A decommissioned drive, a misconfigured public snapshot or a stolen backup tape exposes everything on it.
- **Databases get read by the wrong people.** A SQL injection, an over-privileged analyst, a leaked read replica credential, or a backup copied to the wrong bucket. Disk encryption doesn't help here: the database decrypts transparently for anyone who can query it.
- **Secrets spread.** A database password pasted into a config file ends up in git history, container images, CI logs, laptops and chat messages. Once copied, it can't be uncopied.
- **Regulation requires it.** PCI DSS for card data, HIPAA for health records, GDPR's expectations for personal data. Compliance often decides the design: what may be stored, where, and who may hold the keys.

The hard part is not the cipher. AES is not what fails. What fails is **key management** (where keys live, who can use them, how they change) and **plaintext leaking around the encryption** (logs, caches, error reports, analytics).

**Check yourself:** A database has full-disk encryption turned on. An attacker gets a read-only SQL credential. What does the disk encryption protect them from seeing?

## How It Works

### TLS everywhere, including internal traffic

TLS gives three things: **confidentiality** (nobody on the path can read), **integrity** (nobody can change bytes undetected) and **server authentication** (the client verifies the server's certificate chains to a trusted authority and matches the hostname).

The common gap is terminating TLS at the load balancer and sending plain HTTP inside the network, on the theory that the internal network is trusted. That theory fails as soon as any machine inside is compromised, a cloud network is misconfigured, or traffic crosses between data centers or regions on links you don't control. The modern stance, often called **zero trust**, is that network location grants nothing: every connection is encrypted and authenticated.

Practical points:

- **Re-encrypt after the load balancer** or pass TLS through to the service, and use TLS to databases, caches, queues and brokers too (Postgres, Redis, Kafka all support it).
- **Automate certificates.** Expired certificates cause outages; manual renewal doesn't scale to hundreds of services. Use ACME (Let's Encrypt) at the edge and an internal certificate authority (a service mesh, cert-manager, Vault PKI, a cloud private CA) inside, with short-lived certificates renewed automatically.
- **TLS 1.3** (2.3) is the default: one round trip to set up, forward secrecy always on, weak ciphers removed. Disable TLS 1.0 and 1.1.
- **The cost is small:** modern CPUs have AES instructions, and with connection reuse the handshake is paid once per connection, not per request.

### Mutual TLS

In ordinary TLS only the server proves its identity. In **mutual TLS (mTLS)** the client presents a certificate as well, and the server verifies it. Both sides then know who they're talking to.

Inside a system, mTLS is how services authenticate each other (9.1): each workload gets a certificate naming it, often a SPIFFE ID such as `spiffe://prod/ns/payments/sa/ledger`, issued by an internal CA and rotated every few hours or days. A service mesh (8.5) does this transparently in sidecars; without a mesh, a library or an agent like SPIRE issues and renews the certificates. The receiving service, or its sidecar, can then enforce "only the checkout service may call the payments API", based on the verified identity rather than an IP address.

mTLS also appears at the edge for partners and devices (banks, IoT), where client certificates replace or add to API keys. The cost is certificate distribution and rotation for every client, which is why it's automated internally and used selectively externally.

### Encryption at rest: which layer protects against what

Encryption at rest can happen at several layers, and each defends against a different threat:

| Layer | Who decrypts | Protects against | Doesn't protect against |
|---|---|---|---|
| Disk or volume (EBS, LUKS, cloud default) | The storage layer, transparently | Stolen or resold disks, raw snapshots | Anyone who can log in or query |
| Database transparent encryption (TDE) | The database engine | Copied data files and backups | Database users, SQL injection, app compromise |
| Object storage server-side (S3 SSE-KMS) | The storage service, if the caller has KMS permission | Disk theft; adds a key permission check and audit log on every read | A caller with both storage and key permissions |
| Application or field-level | Your application, with keys from a KMS | DB admins, read replicas, backups, SQL injection, analytics copies | A compromised application server holding keys |

Turn on disk and storage encryption everywhere: it's free or close to it on every cloud. Add **field-level encryption** for the most sensitive fields (national IDs, bank details, health data, private notes), because those are what leak through database access.

Field-level encryption has costs: encrypted columns can't be searched, sorted or indexed normally. Two workarounds:

- **Blind index:** store an HMAC of the value (with a separate key per field) next to the ciphertext. Exact-match lookups (`WHERE email_hmac = HMAC(?)`) work; range queries and partial matches don't. It leaks equality: anyone who can read the table sees which rows share a value and how often, which matters for low-variety fields (a blind index on "country" or "blood type" is close to plaintext).
- **Tokenization** (below), so most systems handle a meaningless token and only a small vault handles the real value.

### Envelope encryption with a KMS

A **key management service** (AWS KMS, Google Cloud KMS, Azure Key Vault, HashiCorp Vault's transit engine) holds master keys inside hardware security modules (HSMs). Applications never see those keys; they ask the KMS to encrypt or decrypt, and every use is checked against an access policy and written to an audit log.

But you can't send gigabytes through the KMS: calls cost a network round trip, are rate-limited, and some can only encrypt small payloads (AWS KMS encrypts at most 4 KB directly). So data is encrypted in two layers, **envelope encryption**:

1. Ask the KMS for a fresh **data encryption key (DEK)**. It returns the DEK in plaintext and the same DEK encrypted under a **key encryption key (KEK)** that never leaves the KMS.
2. Encrypt the data locally with the plaintext DEK (AES-256-GCM), then discard the plaintext DEK from memory.
3. Store the ciphertext together with the **wrapped (encrypted) DEK** and the ID of the KEK that wrapped it.
4. To decrypt, send the wrapped DEK to the KMS, which checks permissions, unwraps it and returns the plaintext DEK; decrypt locally.

```mermaid
graph LR
  subgraph KMS["KMS (HSM-backed)"]
    KEK[KEK v3<br/>never leaves]
  end
  App[Application] -->|1 GenerateDataKey| KMS
  KMS -->|2 DEK plaintext + DEK wrapped by KEK v3| App
  App -->|3 AES-256-GCM with DEK| CT[Ciphertext]
  App --> Store[(Stored record:<br/>kekId=v3, wrappedDek, iv, tag, ciphertext)]
  CT --> Store
```

```typescript
import { KMSClient, GenerateDataKeyCommand, DecryptCommand } from "@aws-sdk/client-kms";
import { randomBytes, createCipheriv, createDecipheriv } from "node:crypto";

const kms = new KMSClient({});
const KEK_ID = "alias/customer-pii";

type Envelope = { kekId: string; wrappedDek: string; iv: string; tag: string; data: string };

// AAD must be byte-identical at encrypt and decrypt time. JSON.stringify depends on key insertion order,
// so serialize the context canonically (sorted keys) instead.
const aad = (context: Record<string, string>) =>
  Buffer.from(JSON.stringify(Object.keys(context).sort().map((k) => [k, context[k]])));

export async function encrypt(plaintext: Buffer, context: Record<string, string>): Promise<Envelope> {
  const dk = await kms.send(new GenerateDataKeyCommand({
    KeyId: KEK_ID, KeySpec: "AES_256", EncryptionContext: context, // e.g. { tenantId, table }
  }));
  const iv = randomBytes(12); // never reuse an IV with the same key under GCM
  const cipher = createCipheriv("aes-256-gcm", dk.Plaintext!, iv);
  cipher.setAAD(aad(context)); // binds ciphertext to its context (e.g. this tenant and table)
  const data = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  dk.Plaintext!.fill(0); // drop the plaintext key as soon as possible
  return {
    kekId: dk.KeyId!, // the KEK's ARN; KMS also embeds the exact key version in the wrapped blob
    wrappedDek: Buffer.from(dk.CiphertextBlob!).toString("base64"),
    iv: iv.toString("base64"),
    tag: cipher.getAuthTag().toString("base64"),
    data: data.toString("base64"),
  };
}

export async function decrypt(env: Envelope, context: Record<string, string>): Promise<Buffer> {
  const { Plaintext } = await kms.send(new DecryptCommand({
    CiphertextBlob: Buffer.from(env.wrappedDek, "base64"), EncryptionContext: context,
    KeyId: KEK_ID, // pin the KEK from config, not from the stored record: a blob wrapped by any other key is refused
  }));
  const decipher = createDecipheriv("aes-256-gcm", Plaintext!, Buffer.from(env.iv, "base64"));
  decipher.setAAD(aad(context));
  decipher.setAuthTag(Buffer.from(env.tag, "base64"));
  return Buffer.concat([decipher.update(Buffer.from(env.data, "base64")), decipher.final()]);
}
```

Why it's worth the complexity:

- **The master key never leaves the HSM,** so stealing the database gives an attacker ciphertext and wrapped keys they can't use.
- **Every decryption is authorized and logged** by the KMS, which is how you prove who read what.
- **Bulk encryption is local and fast;** the KMS is only called once per DEK. To cut KMS traffic further, cache plaintext DEKs in memory for a short time or reuse one DEK for a batch of records.
- **Rotation is cheap,** because rotating the KEK only means re-wrapping small DEKs, not re-encrypting the data.
- **Crypto-shredding:** give each tenant or user their own DEK (or KEK). Deleting the key makes all their data unreadable everywhere, including backups, which helps with deletion requests.

### Key rotation without losing old data

Keys are rotated on a schedule (yearly for KMS master keys is common, more often for data keys), when people with access leave, and immediately when a key may have leaked. The rule that makes rotation safe: **every ciphertext says which key version encrypted it, and old versions stay available for decryption until no data uses them**.

```mermaid
graph LR
  A[Add key v4,<br/>new writes use v4] --> B[Old records still name v3,<br/>reads decrypt with v3]
  B --> C[Background job re-encrypts<br/>or re-wraps v3 records with v4]
  C --> D[No records reference v3]
  D --> E[Disable v3, wait,<br/>then schedule deletion]
```

- **Rotation is not replacement.** Managed KMS rotation creates a new key version for new encryptions and keeps old versions for decryption automatically. If you manage keys yourself and overwrite the old key, every record encrypted under it is lost permanently, including backups.
- **Re-encryption is a backfill** (6.11): batched, throttled, resumable, idempotent, and tracked by counting records per key version.
- **Compromised key:** rotation alone isn't enough. Data encrypted under the leaked key must be re-encrypted, and the old version disabled as soon as that's done.
- **Disable before delete.** Disable an old version for a while first; if something breaks, it can be re-enabled. Deletion can't be undone, which is why KMS deletions have a waiting period.

### Secrets management

A **secrets manager** (HashiCorp Vault, AWS Secrets Manager, Google Secret Manager, Azure Key Vault) stores secrets encrypted, controls who can read each one, logs every access and supports rotation. How services should get secrets:

- **Authenticate by workload identity,** not by another secret: a Kubernetes service account, a cloud IAM role, a SPIFFE identity. Otherwise the problem just moves to "where do we keep the secret that unlocks the secrets?"
- **Fetch at runtime,** into memory (or a mounted file from a secrets driver), not baked into container images, AMIs or config files in git. Environment variables are common but leak into crash dumps, child processes and debugging output, so files or direct API fetches are safer for high-value secrets.
- **Prefer short-lived, dynamic secrets.** Vault can create a database user per service instance with a lease of hours and revoke it on expiry; cloud IAM roles issue temporary credentials. A leaked credential that expires in an hour is a much smaller problem than one valid for years.
- **Rotate without downtime** with two valid credentials at once: create the new one, deploy or reload services to use it, confirm nothing uses the old one, then revoke it.
- **Least privilege per secret:** each service reads only its own secrets.

When a secret is **committed to git**, deleting the file or rewriting history doesn't help: the repository has been cloned, cached, mirrored, and may have been scanned by bots within minutes if it's public. The only fix is to **rotate the secret immediately**, then clean up. Prevention: pre-commit hooks and CI secret scanning (gitleaks, trufflehog, GitHub push protection), `.gitignore` for local env files, and no long-lived secrets on developer machines at all.

### Keeping plaintext out of logs and side channels

Encryption at rest protects one copy of the data. Applications make many more copies: request logs, error tracker payloads, debug dumps, analytics events, caches, search indexes, message queues, data warehouse exports. A card number encrypted in the database but printed in an exception message is effectively stored in plain text in the logging system, with weaker access controls and longer retention.

Controls:

- **Log by allowlist,** not by dumping whole request bodies or objects. Structured logging with explicit fields makes this natural.
- **Mark sensitive types** in code (a `Secret<T>` or `Sensitive` wrapper whose `toString` and `toJSON` return `[REDACTED]`), so accidental logging is safe by default.
- **Redact in the pipeline** as a backstop: scrubbers in the log shipper or collector that mask patterns like card numbers, tokens and emails before storage (5.16).
- **Strip headers** such as `Authorization` and `Cookie` from logged requests, and keep tokens and keys out of URLs, which end up in access logs, proxies and browser history.
- **Apply the same rules** to caches, queues, search indexes and analytics: encrypt or exclude sensitive fields there too.

```typescript
class Sensitive<T> {
  constructor(private readonly value: T) {}
  reveal(): T { return this.value; }               // explicit, greppable access
  toString() { return "[REDACTED]"; }
  toJSON() { return "[REDACTED]"; }                 // JSON.stringify and most loggers call this
  [Symbol.for("nodejs.util.inspect.custom")]() { return "[REDACTED]"; } // console.log
}

const ssn = new Sensitive(req.body.ssn);
logger.info({ userId, ssn }, "profile updated"); // logs ssn: "[REDACTED]"
```

### Tokenizing card data

Storing card numbers (PANs) puts every system that touches them in scope for PCI DSS audits. **Tokenization** shrinks that scope: the card number is sent directly from the client to a payment provider or an isolated **card vault**, which stores it encrypted and returns a **token** (`tok_8fK2…`), a random value with no mathematical relation to the number.

```mermaid
sequenceDiagram
  participant C as Browser / app
  participant V as Payment provider or card vault (PCI scope)
  participant A as Your backend (out of scope)
  C->>V: card number (via provider's hosted field or SDK)
  V-->>C: token tok_8fK2
  C->>A: place order with tok_8fK2
  A->>V: charge tok_8fK2 for $40
  V-->>A: approved
```

Your services store and pass tokens; only the vault can map a token back to a card, and it only does so to charge it. A breach of your order database leaks tokens that are useless elsewhere. The same pattern works for other sensitive identifiers (national IDs, bank accounts) when most systems only need to refer to the value, not read it. Unlike encryption, a token can't be reversed by anyone holding a key; the mapping exists only in the vault.

### End-to-end encryption basics

With TLS and encryption at rest, the server still sees plaintext while processing. **End-to-end encryption (E2EE)** removes the server from the trust chain: messages are encrypted on the sender's device with keys only the recipients' devices hold. WhatsApp and Signal use the Signal protocol; the shape is:

- **Each device generates key pairs** and uploads only public keys to the server: a long-term identity key, a signed medium-term prekey, and a batch of one-time prekeys.
- **To start a conversation,** the sender fetches the recipient's public key bundle and runs a key agreement (X3DH, now a post-quantum variant) to derive a shared secret, even if the recipient is offline.
- **The double ratchet** derives a new key for every message, so stealing one key exposes neither earlier messages (**forward secrecy**) nor, after a few exchanges, later ones (**post-compromise security**).
- **The server only relays ciphertext,** stores it until delivery, and holds public keys and metadata (who talks to whom, when, message sizes). E2EE hides content, not metadata.
- **Groups** commonly use sender keys: each member encrypts once with their own group key, which was distributed to every member over pairwise encrypted channels, so a message isn't encrypted separately per recipient.

What E2EE costs the backend: the server can't search, index, moderate or run features on message content; multi-device support needs per-device keys and fan-out of encrypted copies; backups must be encrypted with a user-held key or they reopen the hole; and users must be able to verify keys (safety numbers), or a malicious server could hand out its own key. Designing a chat system (11.6) means deciding which of those features to give up or move to the client.

**Check yourself:** Your service encrypts each user's documents with a per-user DEK wrapped by a KMS key. A user exercises their right to deletion, but you have nightly backups kept for 90 days. How can you make their data unreadable in those backups today?

## Trade-offs

- **Internal TLS vs simplicity:** encrypting every internal hop costs certificate management and a little CPU and latency; not doing it means one compromised host can read and alter internal traffic. With a mesh or automated internal CA the operational cost is mostly paid once.
- **Field-level encryption vs queryability:** encrypting columns protects against database-level exposure but removes indexing, sorting, range queries and joins on those columns, and adds a KMS dependency to reads. Use it for a small set of high-risk fields, with blind indexes for exact lookups.
- **Managed KMS vs your own keys:** a cloud KMS gives HSM-backed keys, access policies, audit logs and automatic rotation, but the provider operates it and calls cost latency and money. Customer-managed or external keys (bring your own key, external key stores) give more control for regulated customers, at the cost of running key infrastructure whose outage makes your data unreadable.
- **DEK reuse vs KMS cost:** one DEK per record gives the finest isolation and crypto-shredding but one KMS call per record; one DEK per tenant or batch, cached briefly, cuts KMS calls dramatically with a wider blast radius per key.
- **Static vs dynamic secrets:** static secrets are simple; dynamic, short-lived ones expire on their own and are unique per instance (so leaks are traceable), but make the secrets manager a hard runtime dependency.
- **Tokenization vs encryption:** tokenization removes sensitive data from most systems and shrinks compliance scope, but needs a highly available vault or provider on the payment path. Encryption keeps the data local but keeps every system that holds keys in scope.
- **E2EE vs server features:** E2EE protects content from the server operator and from server breaches, but rules out server-side search, moderation, content-based features and simple account recovery.

## Numbers to Know

- AES-256-GCM: 256-bit key, 96-bit (12-byte) nonce that must never repeat for a given key; with random nonces, keep to well under 2³² messages per key. Modern CPUs encrypt at several GB/s per core with AES instructions.
- TLS 1.3 handshake: 1 round trip (0-RTT with resumption, only for idempotent requests; 2.3).
- KMS calls: a few to tens of milliseconds within a region; request quotas in the thousands to tens of thousands per second per account and region. AWS KMS's direct `Encrypt` is limited to 4 KB of plaintext, which is why bulk data uses envelope encryption.
- Internal workload certificates: lifetimes of hours to a few days, renewed automatically. Public TLS certificates: 90 days with ACME (and maximum lifetimes are being shortened across the industry).
- KMS key deletion waiting period: 7–30 days on AWS, so a mistaken deletion can be cancelled.
- Leaked secrets in public repositories are commonly found by automated scanners within minutes of a push.

## Gotchas

- **Secrets committed to git.** History keeps them forever, clones and forks copy them, and scanners find public ones in minutes. Rotate the secret immediately; rewriting history is cleanup, not the fix. Prevent it with secret scanning in pre-commit and CI and by fetching secrets at runtime from a secrets manager.
- **Rotating keys with no way to read data encrypted under old ones.** Overwriting a key makes every record and backup encrypted with it unreadable. Store the key version with every ciphertext, keep old versions for decryption, re-encrypt in a tracked backfill, and only then disable and delete.
- **Data encrypted at rest but logged in plain text.** Logs, error trackers, caches, queues and analytics exports become unencrypted copies with weaker access control and longer retention. Log by allowlist, wrap sensitive values so they redact themselves, and scrub in the log pipeline.
- **"Encrypted at rest" meaning only disk encryption,** which does nothing against anyone who can query the database.
- **TLS terminated at the load balancer with plain HTTP inside.**
- **Reusing a GCM nonce with the same key,** which breaks both confidentiality and integrity.
- **Encrypting passwords instead of hashing them,** or "encrypting" with base64.
- **Secrets in environment variables printed by a debug endpoint or crash report,** or in URLs that land in access logs.
- **The secret that unlocks the secrets manager stored in a config file,** instead of using workload identity.

**Check yourself:** A teammate proposes rotating the KMS key that wraps your DEKs by creating a new key, updating the config to point at it, and deleting the old one. What happens to existing records, and what should the plan be instead?

## Interview Questions

**Q (High): Explain envelope encryption. Why not just encrypt everything with the KMS key directly?**

Answer: The KMS holds a key-encryption key in an HSM that never leaves it. For each record or batch, the app asks the KMS for a data key, gets it in plaintext and wrapped under the KEK, encrypts the data locally with AES-GCM, discards the plaintext key, and stores the ciphertext with the wrapped key and the KEK version. Decryption sends the wrapped key to the KMS, which checks permissions and audits the call. Direct KMS encryption doesn't scale: every byte would cross the network, calls are rate-limited and add latency, and some KMS APIs accept only a few KB. Envelope encryption keeps bulk work local, keeps the master key in hardware, and makes rotation a matter of re-wrapping small keys.

The trap: storing the plaintext data key next to the data, which turns the scheme into security by obscurity.

**Q (High): A database password was committed to a public GitHub repository an hour ago. What do you do?**

Answer: Treat it as compromised and rotate it now: create a new credential, roll it out to the services that use it (ideally with both valid during the switch), revoke the old one, and check database logs for access using it since the commit. Then remove it from the code and history, and fix the cause: move the secret to a secrets manager fetched at runtime via workload identity, add secret scanning to pre-commit and CI with push protection, and prefer short-lived dynamic credentials so a future leak expires on its own.

The trap: deleting the file or force-pushing a rewritten history and considering it fixed. The secret was likely copied within minutes.

**Q (High): How do you rotate an encryption key without losing access to existing data?**

Answer: Version keys and record the version with each ciphertext (with envelope encryption, the KEK ID is stored with each wrapped DEK). Create the new version and use it for all new writes, while keeping old versions available for decryption. Re-wrap or re-encrypt existing records in a throttled, resumable backfill, tracking how many records still reference each old version. When none remain (including in backups you still need to restore), disable the old version, wait, and then delete it. A managed KMS handles versioning automatically; the re-encryption is still yours.

The trap: replacing the key outright, so everything encrypted under the old one, including backups, becomes unreadable.

**Q (Medium): Your data is "encrypted at rest". Where can it still leak?**

Answer: First, disk-level encryption is transparent to anyone who can query the database, so SQL injection, leaked credentials, over-broad access, replicas and logical backups see plaintext; field-level encryption protects the sensitive columns. Second, the application makes copies: request and error logs, exception trackers, debug dumps, caches, queues, search indexes and analytics exports. Each needs redaction or encryption: log by allowlist, wrap sensitive values so they serialize as redacted, scrub in the log pipeline, keep tokens out of URLs, and apply the same classification to every store.

The trap: "nowhere, the disks are encrypted". That ignores anyone who can query the database, and the data encrypted at rest but printed in plain text in logs and error reports.

**Q (Medium): Should traffic inside your data center or VPC be encrypted?**

Answer: Yes. A private network only protects against outsiders who aren't already in; one compromised host, container or misconfigured peering link exposes all unencrypted internal traffic, including credentials and tokens. Use TLS from the load balancer to services and to databases, caches and brokers, and mTLS between services so each side is authenticated and authorization can be based on identity. Automate certificates with an internal CA or a service mesh. The cost, a little CPU and some certificate management, is small compared to the exposure.

The trap: "TLS terminates at the load balancer, so we're covered".

**Q (Medium): How would you handle credit card numbers in an e-commerce backend?**

Answer: Don't store them. Use the payment provider's hosted fields or SDK so the card number goes directly from the client to the provider, which returns a token; store and use only the token to charge, refund and show the last four digits. That keeps most of your systems out of PCI DSS scope. If you must hold card data, isolate it in a small vault service with its own network, keys and audit, tokenize everywhere else, encrypt with KMS-managed keys, and never log it.

The trap: encrypting card numbers in the main database and calling it done, which keeps every system with access to keys in PCI scope.

**Q (Medium): What's the difference between hashing, encryption and encoding, and when do you use each?**

Answer: Encoding (base64, hex) changes representation and is reversible by anyone; it provides no security. Hashing is one-way: use it to verify a value without storing it, such as API keys (a fast hash is fine for long random keys) or passwords (a slow hash like Argon2id). A keyed hash (HMAC) proves integrity and origin, as in webhook signatures, or builds blind indexes for lookups. Encryption is reversible with a key; use it for data you must read back, such as personal details. Pick by whether you need the original value again.

The trap: encrypting passwords (reversible by anyone with the key) or treating base64 as obfuscation.

**Q (Low): At a high level, how does end-to-end encryption in a chat app work, and what does it cost the backend?**

Answer: Each device generates key pairs and uploads only public keys (identity key, signed prekey, one-time prekeys). A sender fetches the recipient's bundle and derives a shared secret, then a ratchet produces a fresh key per message, giving forward secrecy. The server stores and relays only ciphertext. Costs: no server-side search, moderation or content-based features; per-device keys and fan-out for multi-device; encrypted backups with user-held keys; key-change verification so the server can't substitute keys. Metadata (who, when, how often) is still visible to the server.

The trap: claiming E2EE hides everything; the server still sees metadata, and unencrypted backups undo it.

## Self-Assessment

- [ ] Say which threats disk encryption, database encryption and field-level encryption each protect against.
- [ ] Draw envelope encryption with a KMS and explain where each key lives.
- [ ] Plan a key rotation that never makes old data unreadable.
- [ ] Describe how services should obtain and rotate secrets, and the response to a leaked one.
- [ ] Keep sensitive data out of logs, caches and analytics.
- [ ] Explain tokenization for card data and the basic shape of end-to-end encryption.

## Links

- **Builds on:** [2.3 HTTP versions and TLS](../phase-02-fundamentals/03-http-versions-and-tls.md)
- **Used in:** [11.6 WhatsApp](../phase-11-design-problems/06-whatsapp.md)
- **Next:** [9.4 Protecting against abuse](04-protecting-against-abuse.md)
