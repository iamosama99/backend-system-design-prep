# 11.10 Dropbox

## Quick Reference

| | |
|---|---|
| Core problem | Keep the same files and folders in sync across a user's devices and collaborators, efficiently and without losing anyone's edits |
| Chunking | Split files into blocks of up to about 4 MB, name each block by its SHA-256, and upload only blocks the server doesn't already have. Dropbox itself uses fixed 4 MB blocks; content-defined boundaries (a rolling hash) are the improvement that survives insertions |
| Two stores | A **block store** of immutable, content-addressed blocks (bytes never pass through app servers) and a **metadata service** of files, folders and versions, each file version being an ordered list of block hashes |
| Sync | Each namespace (a user's root, or a shared folder) has an append-only journal; devices keep a cursor per namespace, are told "something changed" over a long-poll or WebSocket, then fetch only the entries after their cursor and download only missing blocks |
| Conflicts | Every commit names the version it was based on; if the file moved on since, the commit is rejected and the client saves a "conflicted copy". Nothing is silently overwritten |
| Biggest traps | Uploading the whole file on every change; routing file bytes through the app servers; silently overwriting edits made on another device |

## What's Being Tested

File sync looks like "upload files to S3", but the interviewer is after three harder ideas:

- **Change efficiency.** Users edit large files a little at a time, and devices are often on slow or metered networks. Sending the whole file on every save doesn't work. The expected answer is chunking with content hashes, deduplication, and transferring only the changed chunks, plus why the choice of chunk boundaries matters.
- **Metadata as the real system.** The bytes are the easy part: immutable blocks in a blob store (5.14). The hard part is the metadata: a consistent tree of files and folders with versions, moves and shares, a journal of changes, and an efficient way for millions of devices to ask "what changed since I last looked?".
- **Concurrency without data loss.** Two devices edit the same file offline; a folder is renamed on one device while a file inside it is edited on another. The interviewer wants to hear optimistic concurrency with base versions (6.5) and a conflict policy that never throws away a user's work (7.10), not last-write-wins on timestamps.

## Try It First

Attempt this in 45 minutes before reading on: design a file-sync service like Dropbox. Users install a client on several devices; files placed in the synced folder appear on all their devices within seconds and can be shared with other users. Files can be large (many GB) and edited often. Devices go offline and come back.

## Requirements

### Functional

- Upload, download, update, rename, move and delete files and folders; changes on one device appear on the user's other devices.
- Share a folder with other users, who see it in their own tree and can edit it.
- File version history: restore previous versions and deleted files for 30 days.
- Work offline; sync changes when the device reconnects.
- Web and mobile access to browse and download files.

### Non-functional

- 500 million registered users, 100 million daily active; about 200 million connected desktop clients at peak.
- Files up to 50 GB; average stored per user about 10 GB.
- A change syncs to other online devices within about 10 seconds for small files.
- Never lose a committed file version or a user's edit. Durability of eleven nines for stored bytes.
- Efficient on bandwidth: a small edit to a large file transfers roughly the size of the edit, not the file.
- Strong consistency for metadata within a namespace (everyone sees the same tree and versions in the same order); eventual propagation to devices.

### Out of scope

- Real-time co-editing inside a document (11.21 covers that).
- Full-text search over file contents, previews and thumbnails (mentioned under With More Time).
- Enterprise admin features, compliance holds and data residency.

## Estimation

**Storage.** 500M users × 10 GB = 5 EB of logical data. Deduplication (identical files and blocks stored once, within whatever scope is allowed) and compression typically save a meaningful fraction. Even at 30% savings, it's several exabytes before redundancy, which is why the block store uses erasure coding rather than plain replication (5.14).

**Change rate.** 100M DAU × about 20 file changes a day = 2 billion commits a day ≈ 23,000/s on average, about 60,000/s at peak (workday mornings across time zones).

**Upload bandwidth, with and without chunking.** Suppose the average changed file is 20 MB but the average edit touches one 4 MB block:

- Whole-file upload: 2B × 20 MB = 40 PB/day ≈ 3.7 Tbps.
- Changed-blocks upload: 2B × 4 MB = 8 PB/day ≈ 740 Gbps, and less after compression and with many changes being smaller than a block.

Chunking cuts upload bandwidth by about 5× on these assumptions, and by far more for large files with small edits (a 2 GB file with one changed paragraph uploads one block, 500× less). It also saves the same on every other device's download.

**Metadata.** If the average user has 2,000 files, that's 10^12 file entries across 500M users. At about 500 bytes per entry, that's 500 TB for current state alone, and roughly 0.5–1 PB once 30 days of versions are kept. It has to be sharded, and the shard key decides which operations are transactional.

**Connections.** 200 million desktop clients each hold one long-lived connection for change notifications. At about a million connections per notification server, that's a few hundred servers.

**Blocks.** At 4 MB per block, 5 EB is about 1.25 trillion blocks; each block index entry (hash, location, size, reference information) is about 100 bytes, roughly 125 TB of block index.

## Storage Schema

**Namespaces.** A namespace is a self-contained tree with its own journal: each user's root folder is one, and each shared folder is another, *mounted* into each member's root namespace at a path. Sharding metadata by `namespace_id` keeps every operation on a tree on one shard, so moves and renames within a namespace are single-shard transactions.

**Mounts** (by user): `(user_id, mount_path, namespace_id, role)`.

**File journal** (sharded by `namespace_id`): an append-only log, the heart of sync:

| Column | Notes |
|---|---|
| `namespace_id` | shard key |
| `journal_id` | increasing within the namespace (a per-namespace counter); the sync cursor |
| `path` | normalized (case-folded for matching, original case kept for display) |
| `file_id` | stable ID that survives renames |
| `rev` | the file's revision after this change |
| `op` | `put`, `delete`, `move`, `mkdir` |
| `size`, `mtime`, `content_hash` | |
| `blocks` | ordered list of SHA-256 block hashes |
| `author_device`, `committed_at` | |

**Current state** (derived from the journal, also by `namespace_id`): `(namespace_id, path) → latest journal entry`, for fast listings and conflict checks. The journal is the history and the source for sync; the current-state table is an index over it.

**Block index** (sharded by block hash): `(scope_id, block_hash) → { storage_location, size, compressed_size, created_at }`. The scope is the deduplication boundary (a user or a team). Two scopes holding the same content get two index entries; whether they point at one physical copy is a storage decision, made only after proof of possession (below). "Is this block missing?" is always asked within the caller's scope.

**Block store**: immutable objects keyed by hash, in an erasure-coded blob store (S3-style or purpose-built).

**Device cursors** (by device): `(device_id, namespace_id) → journal_id` last synced, kept mostly on the device itself.

Metadata lives in a sharded relational database (MySQL or Postgres behind a sharding layer such as Vitess), because the journal append and the current-state update for a commit must be one transaction, and conditional updates on revisions are the concurrency control.

## High-Level Design

```mermaid
graph LR
  D1[Desktop client A] -->|commit, list, cursor| MS[Metadata service]
  D2[Desktop client B] -->|commit, list, cursor| MS
  D1 -->|PUT/GET blocks by hash| BSV[Block servers]
  D2 -->|PUT/GET blocks by hash| BSV
  BSV --> BS[(Block store<br/>content-addressed,<br/>erasure-coded)]
  BSV --> BI[(Block index)]
  MS --> MDB[(Metadata DB<br/>journal + current state,<br/>sharded by namespace)]
  MS --> BI
  MDB -->|journal appended| CH[[Change events]]
  CH --> NS[Notification servers]
  NS <-->|long-poll / WebSocket:<br/>namespace changed| D1
  NS <-->|long-poll / WebSocket| D2
  W[Web and mobile] --> MS
  W -->|download via presigned URLs| BS
```

The two planes:

- **Data plane:** clients upload and download blocks directly to block servers (or with presigned URLs to the blob store). Block servers verify each block's hash and record it in the block index. App servers never handle file bytes.
- **Block reads are authorized.** Knowing a hash must not be enough to fetch a block. When the metadata service returns journal entries or a file's block list, it also returns a short-lived signed token listing the hashes the caller may read (blocks of files in namespaces they can access). Block servers check that token and nothing else, so they stay stateless and fast.
- **Control plane:** the metadata service handles commits (atomically creating new file versions from block lists), listings and cursors. The notification service tells clients when a namespace they care about has changed.

## API Design

```
// 1. Commit a new version of a file (after chunking and hashing locally)
POST /v1/files/commit
  body: { "namespace_id": "ns_42", "path": "/Reports/q4.xlsx",
          "parent_rev": "r_1183",                 // the version this edit was based on (null for new files)
          "size": 52428800, "mtime": "...",
          "blocks": ["sha256:9f2c...", "sha256:a17e...", "..."] }
  200: { "rev": "r_1190", "journal_id": 88123 }
  409: { "error": "missing_blocks", "need": ["sha256:a17e..."], "block_token": "bt_..." } // upload these, then retry
  409: { "error": "conflict", "current_rev": "r_1187" }                // someone else changed it

// 2. Upload / download blocks (block servers; or presigned blob URLs)
PUT /v1/blocks/{sha256}      headers: Block-Token: <signed, from the 409 missing_blocks reply>
                             body: raw block bytes (compressed)  -> 201 (server verifies the hash)
GET /v1/blocks/{sha256}      headers: Block-Token: <signed list of readable hashes, from list_folder>
                             -> block bytes, or 403 if the hash isn't in the token

// 3. Sync
POST /v1/files/list_folder           { "namespace_id": "ns_42", "path": "", "recursive": true }
  200: { "entries": [...], "cursor": "c_ns42_88000", "has_more": true }
POST /v1/files/list_folder/continue  { "cursor": "c_ns42_88000" }
  200: { "entries": [ { "op": "put", "path": "...", "rev": "...", "blocks": [...] }, ... ],
         "cursor": "c_ns42_88123", "has_more": false }

// 4. Change notification (long-poll, or the same over a WebSocket)
POST /v1/notify/wait   { "cursors": ["c_ns42_88123", "c_ns77_1002"], "timeout_s": 60 }
  200: { "changes": true }      or      { "changes": false, "backoff_s": 0 }

// 5. Versions and sharing
GET  /v1/files/revisions?path=...     POST /v1/files/restore { "path": ..., "rev": ... }
POST /v1/sharing/folders { "path": "/Team" }     POST /v1/sharing/folders/{ns}/members
```

The commit endpoint is designed around two ideas: **the client names its base version** (`parent_rev`) for conflict detection, and **the server tells the client which blocks it's missing**, so uploads are driven by the server's knowledge, not the client's guesses.

## Detailed Design

### Chunking and deduplicating by content hash

The client splits every file into blocks, hashes each with SHA-256 and describes the file as an ordered list of block hashes. That one representation does several jobs:

- **Delta sync:** when a file changes, only blocks with new hashes need to be uploaded. The others are already on the server.
- **Deduplication:** identical blocks (in two copies of a file, or in two versions of a file that share most of their content) are stored once.
- **Integrity:** the hash is the block's name, so any corruption in transit or at rest is detectable.
- **Resumability:** a large upload is a series of independent block uploads; a dropped connection loses one block at most.
- **Idempotency:** uploading a block twice writes the same content to the same key.

**Fixed-size vs content-defined boundaries.** The simplest chunker cuts every 4 MB. It works for files that are edited in place (databases, VM images), but it fails badly on insertions. Insert one byte at the start of a file and every block boundary after it shifts, so every block's content and hash changes and the whole file is uploaded again.

**Content-defined chunking (CDC)** places boundaries where the content itself matches a pattern: slide a rolling hash over the bytes, and cut a boundary wherever the hash's low bits are all zero. Boundaries depend only on nearby bytes, so an insertion changes only the block (or two) around it. After that, boundaries realign with the old ones, and every later block keeps its hash.

```mermaid
graph TB
  subgraph fixed["Fixed-size blocks: insert 1 byte at the start"]
    A1[A] --> B1[B] --> C1[C] --> D1[D]
    A2["A' (shifted)"] --> B2["B' (shifted)"] --> C2["C' (shifted)"] --> D2["D' (shifted)"]
  end
  subgraph cdc["Content-defined blocks: insert 1 byte at the start"]
    E1[A] --> F1[B] --> G1[C] --> H1[D]
    E2["A' (changed)"] --> F2[B same] --> G2[C same] --> H2[D same]
  end
```

```typescript
// A simplified Gear-based content-defined chunker (FastCDC-style).
// Targets ~4 MB blocks; min and max sizes bound the variance.
const MIN = 1 << 20, AVG = 4 << 20, MAX = 8 << 20;
const MASK = (1 << 22) - 1;                    // ~1 in 4M positions after MIN is a boundary -> ~4-5 MB average
const GEAR = makeGearTable();                  // 256 random 32-bit values, fixed for all clients

export function* chunk(data: Uint8Array): Generator<{ offset: number; length: number }> {
  let start = 0;
  while (start < data.length) {
    let hash = 0;
    let end = Math.min(start + MAX, data.length);
    let cut = end;
    for (let i = start + MIN; i < end; i++) {   // never cut before MIN
      hash = ((hash << 1) + GEAR[data[i]]) >>> 0;
      if ((hash & MASK) === 0) { cut = i + 1; break; }   // content says: boundary here
    }
    yield { offset: start, length: cut - start };        // a forced cut at MAX if no boundary found
    start = cut;
  }
}
```

The gear table must be identical on every client, or the same content would chunk differently on two machines and nothing would deduplicate.

**Where deduplication applies.** Within a user's own files and versions, deduplication is pure benefit. **Across users**, it's a privacy risk: if uploading a block that someone else already has completes instantly without sending bytes, an attacker can test whether *anyone* has a given file (for example, a leaked document) by timing the upload, or can claim a file's contents just by knowing its hashes. The safe options are deduplicating only within a user or team scope, or requiring proof of possession (the client must actually upload, or prove it has the bytes by answering a server challenge about the content) before cross-user deduplication applies. Saying this in an interview is a strong signal.

**Compression** happens per block before upload (most office files are already compressed internally; text and code compress well), and the block index records both sizes.

### The commit protocol

A commit turns a set of blocks into a new file version atomically. The sequence:

```mermaid
sequenceDiagram
  participant C as Client
  participant M as Metadata service
  participant B as Block servers
  participant DB as Metadata DB
  C->>C: chunk file, hash blocks
  C->>M: commit(path, parent_rev=r_1183, blocks=[h1,h2,h3,h4])
  M->>M: check block index: h2 missing
  M-->>C: 409 missing_blocks [h2]
  C->>B: PUT /blocks/h2 (bytes)
  B->>B: verify sha256 == h2, store, index
  B-->>C: 201
  C->>M: commit(path, parent_rev=r_1183, blocks=[h1,h2,h3,h4])
  M->>DB: transaction: check current rev == r_1183, append journal entry, update current state
  M-->>C: 200 rev=r_1190, journal_id=88123
  DB-->>M: change event for ns_42
```

1. The client chunks and hashes the file and asks to commit the new block list, naming `parent_rev`, the revision its local copy was based on.
2. The metadata service checks the block index and replies with the blocks it doesn't have.
3. The client uploads only those blocks, directly to block servers, which verify each hash before acknowledging.
4. The client retries the commit. Now all blocks exist. In one transaction on the namespace's shard, the service checks that the file's current revision still equals `parent_rev`, appends a journal entry with the next `journal_id`, and updates the current-state row.
5. The journal append triggers a change notification for the namespace.

Because blocks are content-addressed and the commit names its base, every step is safe to retry. If the client crashes after uploading blocks but before committing, those blocks are unreferenced and are eventually garbage-collected.

```typescript
export async function commitFile(req: CommitRequest, device: Device): Promise<CommitResult> {
  await authorize(device.userId, req.namespaceId, "write");

  const missing = await blockIndex.missing(req.blocks, scopeFor(device.userId, req.namespaceId));
  if (missing.length > 0) return { status: 409, error: "missing_blocks", need: missing };

  return metadataDb.transaction(shardOf(req.namespaceId), async (tx) => {
    const current = await tx.currentState.getForUpdate(req.namespaceId, normalize(req.path));
    const currentRev = current && current.op !== "delete" ? current.rev : null;

    // Optimistic concurrency: the edit must be based on the version that's current now.
    if (currentRev !== req.parentRev) {
      return { status: 409, error: "conflict", currentRev };
    }

    const journalId = await tx.namespaces.nextJournalId(req.namespaceId); // per-namespace counter
    const entry = {
      namespaceId: req.namespaceId, journalId, path: req.path,
      fileId: current?.fileId ?? newFileId(), rev: newRev(), op: "put" as const,
      size: req.size, mtime: req.mtime, blocks: req.blocks,
      authorDevice: device.id, committedAt: new Date(),
    };
    await tx.journal.append(entry);
    await tx.currentState.upsert(entry);
    await tx.outbox.add({ type: "namespace_changed", namespaceId: req.namespaceId, journalId }); // 8.9
    return { status: 200, rev: entry.rev, journalId };
  });
}
```

The check-then-write happens under a row lock (`getForUpdate`) inside the transaction, so two simultaneous commits against the same `parent_rev` can't both succeed: the second sees the first's new revision and gets a conflict (6.5, 6.6).

### The metadata service: files, folders and versions

**Why a journal.** Every change to a namespace is an entry in an append-only, totally ordered log. That one structure answers every question sync needs:

- "What's the state now?" → the current-state index built from it.
- "What changed since I last synced?" → entries with `journal_id` greater than my cursor.
- "What did this file look like last Tuesday?" → earlier entries for the file.
- "Undo that delete" → re-commit an earlier entry's block list.

The journal is ordered per namespace, not globally, which is what lets it shard: each namespace's counter lives with its rows on one shard.

**Folders.** Folders are entries too (`mkdir`), and paths are the keys. Operations on folders are the expensive part of a path-keyed design:

- **Rename or move a folder with 100,000 files inside**: with path-keyed entries, every descendant's path changes. Within one namespace, it's one transaction on one shard: append one `move` journal entry for the folder and rewrite descendants' current-state rows (in batches, inside the transaction or as an atomic swap of a subtree). Clients receive a single `move` entry and rename locally without re-downloading anything.
- An alternative is to key entries by `file_id` with a parent pointer, which makes renames cheap (change one row) but makes path lookups and listings need tree walks. Many real systems combine both: stable `file_id`s for identity and path indexes for lookup.

**Versions.** Every `put` creates a new revision whose block list is kept. Version history is just the file's journal entries, and restoring a version is a new commit with an old block list, which uploads nothing because all the blocks already exist. Retention (30 days, longer on paid plans) decides when old entries and their exclusively referenced blocks can be dropped.

**Shared folders as namespaces.** A shared folder is its own namespace with its own journal, mounted into each member's root at some path. An edit inside a shared folder appends to the shared namespace's journal, and every member's devices, which hold a cursor for it, see the change. Sharing a folder means turning a subtree into a new namespace (a one-time migration of its entries) and adding mounts. This is why a device syncs a list of namespaces, each with its own cursor, rather than one cursor for "everything".

### Sync between devices

A device's job is to make its local folder match the server's namespaces, and to push local changes up.

**Downstream (server → device):**

1. **Wait for a signal.** The device holds a long-poll (or WebSocket) to a notification server, listing its cursors: "tell me if any of these namespaces moved past these journal IDs". The notification server subscribes to change events for those namespaces and answers "changes: true" as soon as one arrives, or "false" after a timeout, after which the client immediately waits again (8.3, 10.6). The signal carries no data, only "go look".
2. **Fetch the delta.** The device calls `list_folder/continue` with its cursor and receives the journal entries after it, in order, paginated.
3. **Apply each entry.** For a `put`, compare the new block list with blocks the device already has *anywhere* (its local block cache, other files, the previous version) and download only the missing ones. Then assemble the file in a temporary location and atomically move it into place. For `move` and `delete`, apply locally.
4. **Advance the cursor** only after entries are applied durably, so a crash mid-sync resumes from the right place.

**Upstream (device → server):** a file system watcher notices local changes. The client waits for the file to stop changing (applications save in several steps), chunks and hashes it, commits with `parent_rev` set to the revision it last synced, uploads missing blocks, and commits again.

**Why notify-then-pull rather than pushing data.** The notification is tiny and idempotent (receiving "changed" twice costs one extra cheap call); the data comes from the journal by cursor, which is ordered, paginated and resumable after any disconnect. A device that was offline for a month does the same thing as one that was offline for a second: fetch entries after its cursor. Nothing has to be queued per device on the server.

**Avoiding expensive patterns:**

- Polling `list_folder` on the whole tree every few seconds from 200 million clients would be enormous load and still slow.
- Comparing full trees (hash every file locally and remotely) on every change is fine for a first sync or recovery, never for steady state.
- **LAN sync:** devices on the same network can fetch blocks from each other, discovered by local broadcast, which saves internet bandwidth for teams.
- **Large initial syncs** (a new device, or sharing a 500 GB folder) are paged and rate-limited, and the client prioritizes small and recently used files.

### Conflicting edits

**When conflicts happen:** a user edits `q4.xlsx` on their laptop on a plane while a colleague edits the same file in the shared folder; or the same user edits it on two offline devices. Both edits are based on revision `r_1183`. The first to reconnect commits and the file becomes `r_1190`. The second tries to commit with `parent_rev = r_1183`, which no longer matches.

**What not to do: last-write-wins.** Accepting whichever commit arrives last (or has the latest `mtime`) silently discards the other person's work. Device clocks are also unreliable (7.3), so "latest" might not even be the most recent edit. For user documents, silently losing an edit is the worst failure the product can have (7.10).

**What to do: detect, then keep both.**

1. The server rejects the second commit with `conflict` and the current revision.
2. The client keeps its edit as a separate file in the same folder: `q4 (Priya's conflicted copy 2026-12-22).xlsx`, committed as a new file (which uploads nothing new, since its blocks are already on the server).
3. The client downloads the winning revision into the original name.
4. The user sees both and merges them. Generic files can't be merged automatically, because the service doesn't understand their formats.

This is optimistic concurrency control: no locks while editing (people work offline), a check at commit time, and a deterministic, lossless outcome on conflict.

**Other conflict cases:**

| Case | Resolution |
|---|---|
| Edit a file on device A, delete it on device B | Edit wins over delete: the edit is restored as a new file, since deleting is easier to redo than an edit |
| Rename a folder on A, add a file inside it on B | B's commit targets the old path; the server resolves it by `file_id`/parent to the renamed folder, or B's client replays it under the new path after syncing |
| Two devices create the same new path | The second sees the path exists (`parent_rev` null but a current rev exists) and is renamed to a conflicted copy |
| Case-only renames on case-insensitive file systems | Paths are matched case-insensitively; the original case is kept for display |

Some file types can do better: a service with format knowledge (plain text, or documents in its own editor) can merge, and real-time co-editing avoids conflicts by design (11.21). For arbitrary files, conflicted copies are the safe default.

### Garbage collection of blocks (if asked)

Blocks are shared across files and versions, so deleting a file can't delete its blocks directly. Options:

- **Reference counting** in the block index: increment on commit, decrement on version expiry. Simple to reason about, but every commit becomes a multi-row update across shards, and any bug or crash between steps leaks or, worse, deletes live blocks.
- **Mark and sweep** (the usual choice): periodically scan all live file versions (within retention) to build the set of referenced block hashes, then delete blocks that aren't in it and are older than a grace period. The grace period protects blocks uploaded for a commit that hasn't happened yet. It's a big batch job, but it can run slowly, and a mistake is easy to catch with checks before deleting.

Either way, block deletion is lazy, and a block's bytes are deleted only after verifying, twice, that nothing references them. Losing a live block corrupts every file version that contains it.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Hot namespace (a huge shared team folder) | One metadata shard takes the team's whole write load | Shard by namespace so it's isolated; large teams split into several namespaces; batch commits from one client |
| Notification fan-out to a shared folder with 10,000 members | 10,000 devices pull at once | Notifications are tiny; listings are paged and cached for the namespace; clients add small jitter |
| Metadata shard failover | Commits to its namespaces pause | Replicated shards with automatic failover; clients retry commits safely (idempotent by base revision and blocks) |
| Block store slow | Uploads and downloads slow; metadata unaffected | Block servers in many zones; retries; clients continue with other files |
| Client bug corrupting files | Bad versions propagate to all devices | Version history allows restore; hash checks on every block; staged client rollouts |
| Ransomware encrypts a user's files | Encrypted versions sync everywhere | Version history and bulk restore to a point in time; anomaly detection on mass changes |
| Reconnect storm (notification server restart) | Many clients reconnect and list | Jittered reconnects; cursors make each catch-up cheap |

## Distinctive Component

**Content-addressed blocks plus a per-namespace journal with cursors.** Files are ordered lists of block hashes, chunked by content so edits change few blocks; the server says which blocks it lacks and the client uploads only those, straight to the block store. Every change to a namespace is a journal entry with an increasing ID, committed only if its base revision is still current. Devices wait for a "something changed" signal, then fetch the entries after their cursor and download only blocks they don't have. Delta transfer, deduplication, versioning, resumability, offline sync and lossless conflict handling all fall out of these two structures.

## With More Time

- **Search** over file names and contents (text extraction on upload, an index per user, 5.15).
- **Previews and thumbnails** generated asynchronously after commit.
- **Selective sync and on-demand files:** placeholders that download content only when opened.
- **Delta encoding within blocks** (rsync-style) for very small edits to large blocks.
- **Client-side encryption** for privacy-sensitive users, at the cost of cross-user deduplication and server-side features.
- **Data residency:** namespaces pinned to regional shards and block stores.
- **Audit logs and admin controls** for teams.

## Trade-offs

- **Content-defined chunking vs fixed-size blocks:** CDC survives insertions and deletions with only a block or two changing. The cost is variable block sizes and slightly more CPU when chunking.
- **Block-level dedup within a user or team vs globally:** scoped deduplication avoids leaking file existence across users. The cost is storing some content more than once.
- **Sharding by namespace vs by user or file:** namespace sharding makes moves and renames single-shard transactions and gives each namespace one ordered journal. The cost is hot shards for very large shared folders.
- **Notify-then-pull vs pushing changes:** tiny, idempotent notifications and a cursor-based delta API make sync resumable and stateless per device. The cost is an extra round trip per change.
- **Conflicted copies vs last-write-wins:** never loses an edit. The cost is that users occasionally have to merge manually.
- **Mark-and-sweep GC vs reference counting:** robust to crashes and bugs. The cost is a large periodic batch job and delayed reclamation.

## Gotchas

- **Uploading the whole file on every change.** A one-line edit to a 2 GB file shouldn't send 2 GB. Chunk by content, hash the blocks, ask the server which are missing and upload only those.
- **Routing file bytes through the app servers.** Petabytes a day through the metadata tier would make it the bottleneck and the bill. Clients send blocks straight to block servers or the blob store; app servers handle metadata only.
- **Silently overwriting edits made on another device.** Last-write-wins on timestamps loses work and trusts skewed clocks. Commit with a base revision, reject stale commits and keep the loser as a conflicted copy.
- **Fixed-size chunks for files that get insertions,** so one inserted byte re-uploads everything after it.
- **Polling the full tree** instead of notifications plus cursors.
- **Global deduplication without proof of possession,** leaking whether a file exists anywhere.
- **Deleting blocks by reference counts alone** without a safety check.

## Interview Questions

**Q (High): A user changes one paragraph in a 2 GB file. What gets uploaded?**

Answer: Roughly one block. The client re-chunks the file with content-defined chunking, so the boundaries around unchanged content stay where they were and only the block containing the edit (perhaps two) gets a new hash. It sends the metadata service a commit with the full block list; the service replies with the one or two hashes it doesn't have; the client uploads those blocks directly to the block store and commits again. Other devices receive the new block list and download only the new blocks.

The trap: "The client detects the change and re-uploads the file": uploading the whole file on every change, or using fixed-size blocks without realizing an insertion shifts every later block.

**Q (High): Why don't uploads go through your API servers?**

Answer: Because the bytes are the bulk of the traffic, hundreds of Gbps to Tbps, and the API tier's job is metadata. Streaming bytes through it would make it a bandwidth bottleneck, tie up connections for minutes per upload, and add a hop for no benefit. Instead, the metadata service decides which blocks are needed and hands back a signed block token; clients upload them directly to block servers or with presigned URLs to the blob store, which verify each block's hash and the token. Downloads work the same way, so a hash alone never grants access. The commit then references blocks by hash.

The trap: "The client POSTs the file to our upload service, which writes it to S3": routing file bytes through the app servers, which then need Tbps of capacity for no benefit.

**Q (High): Two devices edit the same file while offline. What happens when they reconnect?**

Answer: Both edits are based on the same revision, say `r_1183`. The first device to commit succeeds, and the file becomes `r_1190`. The second commits with `parent_rev = r_1183`; the metadata service checks this inside a transaction under a row lock, sees that the current revision is `r_1190`, and rejects it as a conflict. The second client saves its version as a conflicted copy next to the original (uploading nothing new, since its blocks exist), then downloads the winning version. The user sees both and merges.

The trap: "The newer `mtime` wins": silently overwriting edits made on another device, trusting device clocks.

**Q (High): How does my laptop find out a file changed on my phone, and what does it download?**

Answer: The phone's commit appends an entry to the namespace's journal and emits a change event. My laptop holds a long-poll or WebSocket to a notification server listing its cursors per namespace; the server answers "changes" for that namespace. The laptop calls `list_folder/continue` with its cursor and gets the journal entries since then, in order. For each changed file, it compares the new block list with blocks it already has locally and downloads only the missing ones, assembles the file and swaps it into place, then advances the cursor.

The trap: Polling the whole folder tree on a timer, or pushing full file contents to every device.

**Q (High): Why content-defined chunking rather than fixed 4 MB blocks?**

Answer: With fixed blocks, inserting or deleting bytes near the start of a file shifts every later boundary, so every block's hash changes and the whole file re-uploads. Content-defined chunking uses a rolling hash to place boundaries where the content matches a pattern, so boundaries move with the content: only the blocks around the edit change, and the rest keep their hashes. Minimum and maximum sizes bound the variance. Every client must use the same parameters, or deduplication stops working.

The trap: Assuming fixed blocks are enough because edits "usually" overwrite in place.

**Q (Medium): How do you model and shard the metadata?**

Answer: Around namespaces: each user's root folder and each shared folder is a namespace with an append-only journal of changes, each entry holding a path, file ID, revision, operation and block list, with a per-namespace increasing journal ID. A current-state index maps paths to their latest entry. Sharding by namespace puts every operation on a tree, including folder moves, on one shard as one transaction, and gives each namespace one ordering for cursors. Shared folders are mounted into members' roots.

The trap: Sharding by user or by file, so moving a folder or committing in a shared folder becomes a cross-shard transaction.

**Q (Medium): Should identical blocks from different users be stored once?**

Answer: It saves storage, but deduplicating globally without care leaks information. If uploading a block someone else has completes instantly, an attacker can test whether any user has a specific file, and knowing a file's hashes could be enough to claim its content. So deduplicate within a user or team, where it's free and safe, and apply cross-user deduplication only with proof of possession: the client must upload the bytes or answer a challenge that requires having them.

The trap: Global deduplication by hash alone, ignoring that it reveals file existence across accounts.

**Q (Medium): When can a block be deleted?**

Answer: Only when no retained file version references it. Blocks are shared by files and versions, so a delete can't remove them directly. Use a periodic mark-and-sweep: collect every block hash referenced by live versions within retention, and delete blocks not in that set that are older than a grace period, which protects blocks uploaded for a commit that hasn't landed yet. Verify before deleting, because deleting a live block corrupts every version containing it.

The trap: Deleting a file's blocks when the file is deleted, or relying on reference counts that a crash can make wrong.

**Q (Medium): How do shared folders work in this design?**

Answer: A shared folder is its own namespace with its own journal and shard, mounted into each member's root namespace at a path of their choosing. Edits inside it append to its journal. Every member's devices keep a cursor for it and receive notifications for it, so they all sync the same changes in the same order. Sharing an existing folder converts that subtree into a new namespace once, and permissions are checked per namespace on commit and listing.

The trap: Copying shared files into each member's namespace, which duplicates every change and makes conflicts across copies unresolvable.

**Q (Low): A user renames a folder containing 100,000 files. What happens?**

Answer: The client sends one move operation. Within the namespace's shard, the service appends one `move` journal entry and updates the current-state rows of all descendants in the same transaction (or swaps the subtree's path prefix). No blocks are touched. Other devices receive the single `move` entry and rename the folder locally, with no downloads. Using stable file IDs means the files' identity and history are unaffected.

The trap: Treating the rename as 100,000 deletes and 100,000 creates, re-uploading or re-downloading everything.

**Q (Low): Why not resolve conflicts by keeping the most recently modified version?**

Answer: Because it silently discards the other edit, and "most recent" is judged by device clocks that may be wrong by minutes or set by the user. Even with perfect clocks, both people did real work. For documents, losing an edit without telling anyone is the worst possible outcome. Detecting the conflict through base revisions and keeping both versions costs the user a manual merge but never loses data.

The trap: Last-write-wins by `mtime` on user files.

## Mid vs Senior vs Staff

- **Mid-level:** blocks in a blob store with metadata in a database, uploading changed chunks, some notification mechanism and a conflict policy. Uploads go directly to storage.
- **Senior:** content-defined chunking and why; the commit protocol with missing-block negotiation and base revisions; a per-namespace journal with cursors; notify-then-pull sync; conflicted copies over last-write-wins; shared folders as namespaces; mark-and-sweep GC.
- **Staff:** explains the security implications of cross-user deduplication; how the journal makes sync resumable and stateless per device at 200 million clients; how folder moves and shares interact with sharding; the operational risks (corrupt clients, ransomware, GC deleting live blocks) and the safeguards (versioning, staged rollouts, verification before deletion).

## Self-Assessment

- [ ] Explain content-defined chunking and show why it beats fixed-size blocks for insertions.
- [ ] Walk through the commit protocol, including missing blocks and conflict detection.
- [ ] Design the per-namespace journal and explain how cursors make sync resumable.
- [ ] Handle two offline edits to one file without losing either.
- [ ] Explain the privacy risk of global deduplication and how to avoid it.
- [ ] Describe how blocks are garbage-collected safely.

## Links

- **Reuses:** [5.14 Blob store](../phase-05-building-blocks/14-blob-store.md), [6.5 Transactions and isolation levels](../phase-06-databases/05-transactions-and-isolation-levels.md), [7.10 Conflict resolution and repair](../phase-07-distributed-systems/10-conflict-resolution-and-repair.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md), [10.7 Large file uploads](../phase-10-scaling-patterns/07-large-file-uploads.md)
- **Next:** [11.11 Notification system](11-notification-system.md)
