# 11.21 Google Docs

## Quick Reference

| | |
|---|---|
| Core problem | Many people edit the same document at once. Each sees the others' keystrokes within about 200 ms, nobody's edit is lost, and every copy converges to the same text, including edits made offline |
| Sync model | Send **operations** (insert "x" at 42, delete 3 at 17), never whole documents. Concurrent operations are reconciled by **OT** (a central server orders them and transforms each against what came before) or by a **CRDT** (every character has a unique ID, so merges commute) |
| Routing | All editors of a document connect, through gateways, to **one collaboration server** that owns the document: it holds it in memory and serializes its operations. Ownership is a lease in a coordination service; log writes are fenced |
| Storage | An append-only **operation log** per document (revision 1, 2, 3...) plus periodic **snapshots**. Loading = latest snapshot + operations after it; history and restore come from the same log |
| Presence | Cursors and selections are ephemeral: throttled, transformed like operations, never stored |
| Offline | The client queues operations against its last known revision and sends them on reconnect; the server transforms them against everything since (OT) or merges them (CRDT) |
| Biggest traps | Last-write-wins on the whole document; locking the document while one person edits; sending the full document on every keystroke |

## What's Being Tested

Google Docs is the classic test of concurrency on shared mutable state. The interviewer wants to see:

- **That you recognise the conflict problem.** Two people typing at once create concurrent edits. Overwriting (last-write-wins) loses work; locking kills collaboration (7.10). The expected answer is operation-based sync with a merge algorithm.
- **Whether you can explain OT or CRDTs concretely,** with an example of positions shifting, not just name them, and say when you'd pick each.
- **The single-owner pattern:** putting all of one document's activity on one server, so ordering is local and cheap, and handling that server's failure with leases and fencing (7.4, 7.5).
- **Event-log thinking** (8.8): the document as a log of operations plus snapshots, giving durability, history and replay.
- **Real-time plumbing** (8.3, 10.6): persistent connections, gateways, acknowledgements and catch-up after reconnects.
- **The edges:** presence and cursors, offline editing, very large audiences on one doc.

## Try It First

Attempt this in 45 minutes before reading on: design a collaborative document editor for 1 billion documents and 5 million people editing at any moment. Up to 100 people can edit one document at the same time, and each sees others' typing within a fraction of a second. Edits made offline must merge when the user reconnects, and users can browse and restore old versions.

## Requirements

### Functional

- Create, open and edit rich-text documents (text, formatting, headings, lists, tables, images).
- Several people edit simultaneously; everyone sees changes live, with others' cursors and selections.
- Edits made offline are merged on reconnect.
- Version history: see and restore earlier versions; see who changed what.
- Share a document with view, comment or edit permissions.

### Non-functional

- 1 billion documents; 5 million concurrent editors; 3 million documents open at once.
- Up to 100 simultaneous editors per document, and thousands of viewers.
- Latency: an edit appears for collaborators within 200 ms (same region).
- No acknowledged edit is ever lost; all collaborators converge to the same content.
- Opening a document: under 1 second, even with years of history.

### Out of scope

- Spreadsheets and slides (same ideas, different data models).
- Full-text search across documents (mentioned as a downstream consumer).
- The comment threads' design in depth (they anchor to text ranges and follow the same rules).

## Estimation

**Operations.**

- 5M concurrent editors; at any moment perhaps 10% are typing: 500,000 typists.
- Typing is about 5 characters a second. Clients batch keystrokes and send at most every 100–250 ms, so each typist sends around 4 op batches a second.
- 500,000 × 4 ≈ **2 million op batches a second** at peak, each about 100 bytes.

**Per document.** Bounded by humans: 100 editors × 4 batches/s = 400 ops/s for the busiest document. One server core handles that easily. Ordering per document never needs to be distributed. The catch is durability: if each batch waited for its own replicated log append (several ms), one document would top out at a few hundred batches a second, so the owner **group-commits** whatever is queued into one append.

**Collaboration servers.**

- 3M open documents. An average document is about 50 KB of text and structure, and most are small.
- At 20,000 open documents per server (around 1 GB of document state) and well under its op capacity, that's about **150–200 servers**, with headroom.

**Connections.** 5M editors plus viewers: around 10M connections, at 50,000 per gateway, **about 200 gateways**.

**Storage.**

- Op log: 2M ops/s at peak, perhaps 500,000/s on average × 100 bytes ≈ 50 MB/s, about **4 TB a day** before compression.
- That's why old operations are compacted: after 30 days, fine-grained ops are folded into coarser history checkpoints.
- Snapshots: most of the 1 billion documents are small and rarely opened, so the median is a few KB even if open documents average 50 KB. At about 10 KB each, that's 1B × 10 KB ≈ **10 TB** of current snapshots in a blob store, plus history checkpoints. That's less than three days of raw op log, which is why the log, not the snapshots, is what needs compaction.

**Bandwidth comparison.** Sending the full 50 KB document on every keystroke batch would be 2M × 50 KB = **100 GB/s** inbound, plus the same multiplied by every collaborator outbound. Operations cost about 200 MB/s inbound.

## Storage Schema

**Document metadata** (a relational or distributed SQL store, such as Spanner):

| Table | Columns |
|---|---|
| `documents` | `doc_id`, `owner_id`, `title`, `created_at`, `latest_rev`, `latest_snapshot_rev` |
| `permissions` | `doc_id`, `principal` (user, group, link), `role` (viewer, commenter, editor) |

**Operation log** (Bigtable, Cassandra or Spanner, keyed per document):

| Column | Notes |
|---|---|
| `doc_id`, `rev` | primary key; `rev` increases by 1 with each accepted batch, no gaps |
| `author_id`, `client_id`, `client_seq` | `(client_id, client_seq)` deduplicates retried batches |
| `ops` | the transformed operations, serialized |
| `committed_at` | server time, for history display |
| `owner_epoch` | the fencing token of the server that wrote it |

The append is conditional: insert `(doc_id, rev)` only if it doesn't exist. Two servers that both believe they own a document cannot both write revision 1,042.

**Snapshots:** `snapshots(doc_id, rev) → blob_key`, with the content in a blob store (5.14). A snapshot every few hundred revisions or after a period of inactivity.

**History checkpoints:** named versions and coarse checkpoints (`doc_id`, `rev`, `label`, `blob_key`) that outlive compacted operations.

**Ownership:** `doc_owner/{doc_id} → (server_id, epoch)` as a lease in a coordination service (etcd or ZooKeeper, 7.4), with a short TTL renewed by the owner.

**Not stored:** cursors, selections and presence. They live only in the collaboration server's memory.

## High-Level Design

```mermaid
graph LR
  C1[Editor A] -->|WebSocket| G1[Gateway]
  C2[Editor B] -->|WebSocket| G2[Gateway]
  G1 -->|route by doc_id| CS[Collaboration server<br/>owns doc 42 in memory]
  G2 --> CS
  CS --> OL[(Operation log)]
  CS --> SN[Snapshotter] --> BS[(Blob store: snapshots)]
  CS -.lease + epoch.-> CO[(Coordination service)]
  G1 -.lookup owner.-> CO
  G1 -.no owner yet.-> PL[Placement service<br/>picks server by load]
  PL -.assign doc.-> CS
  API[Document API<br/>open, share, history] --> META[(Metadata + permissions)]
  API --> BS
  API --> OL
  OL -->|change stream| DS[Downstream: search index,<br/>notifications, exports]
```

- **Opening a document:** the client asks the document API for the latest snapshot plus any ops after it (or receives them from the collaboration server when it connects), then opens a WebSocket to a gateway and joins the document at its current revision.
- **Editing:** the gateway forwards op batches to the document's owning collaboration server. The owner transforms each batch against concurrent ops, appends it to the log, acknowledges the sender and broadcasts it to the other editors' gateways.
- **Ownership:** gateways find the owner from the coordination service (cached); if there is none, the placement service assigns a collaboration server by load, and that server takes the lease.
- **Downstream:** search indexing, notifications ("Alex edited your document") and exports read the log's change stream, off the editing path.

## API Design

```
// Document API (HTTP)
POST /v1/docs                                   { "title": "Q3 plan" } -> { "doc_id": "d_42" }
GET  /v1/docs/{doc_id}/content                  -> { "rev": 18240, "snapshot": {...}, "ops_after": [...] }
GET  /v1/docs/{doc_id}/history?before_rev=...    -> [ { "rev", "author", "committed_at", "summary" } ]
GET  /v1/docs/{doc_id}/versions/{rev}           -> content at that revision
POST /v1/docs/{doc_id}/restore { "rev": 17000 } -> a new revision whose content equals rev 17000
PUT  /v1/docs/{doc_id}/permissions              { "principal": "user:u_7", "role": "editor" }

// Collaboration channel (WebSocket), client -> server
{ "type": "join",   "doc_id": "d_42", "rev": 18240 }
{ "type": "ops",    "base_rev": 18240, "client_seq": 57, "ops": [ { "ins": "Hello", "at": 120 } ] }
{ "type": "cursor", "anchor": 125, "head": 125 }

// server -> client
{ "type": "ack",      "client_seq": 57, "rev": 18243 }
{ "type": "remote",   "rev": 18244, "author": "u_9", "ops": [ { "del": 3, "at": 40 } ] }
{ "type": "presence", "users": [ { "id": "u_9", "name": "Sam", "color": "#e67", "anchor": 40, "head": 40 } ] }
{ "type": "resync",   "snapshot_rev": 18000, "ops_after": [...] }     // after a long gap
```

- `base_rev` tells the server which revision the client's ops were written against, so it knows what to transform them against.
- `client_seq` makes retries idempotent: a batch resent after a dropped acknowledgement is recognised and acknowledged again, not applied twice (7.6).

## Detailed Design

### Why not save whole documents, lock, or send everything

Three simple designs each fail in a way that illustrates the problem:

**Last-write-wins on the whole document.** Each client saves its full copy; the latest save wins. Alice adds a paragraph at the top while Bob fixes a typo at the bottom. Bob saves a second later, and Alice's paragraph is gone, because Bob's copy never had it. With autosave every few seconds and several editors, edits vanish constantly, and nobody can tell why. LWW is only safe for data where the newest value should replace everything before it, and a shared document is the opposite (7.10).

**Locking.** Only one person may edit at a time (or one person per paragraph). It prevents conflicts by preventing collaboration: everyone else waits, a user who walks away holding the lock blocks the document until it times out, and paragraph locks still conflict on structure (splitting or merging paragraphs, moving sections). It's how shared files worked before real-time editors, and it's the behaviour users are trying to escape.

**Sending the full document on every keystroke.** Correct-looking at small scale, but a 50 KB document sent four times a second per typist, to the server and then to every other collaborator, is 100 GB/s of inbound traffic at our scale, and it still doesn't solve conflicts: two full copies arriving together still need one to win. Operations are about 100 bytes and carry intent ("insert 'x' after position 120"), which is what makes merging possible.

The working approach: clients send small **operations**, a single authority **orders** them per document, and a merge algorithm (OT or CRDTs) makes concurrent operations compose so everyone converges without losing either edit.

### Operational transformation

The idea: each operation is written against a version of the document. If another operation was applied first, **transform** yours so it still means what you intended.

**Example.** The document is `abc`.

- Alice inserts `X` at position 1, intending `aXbc`.
- At the same time, Bob deletes the character at position 2 (`c`), intending `ab`.
- The server applies Alice's op first: `aXbc`. If it then applies Bob's op unchanged, "delete position 2" removes `b`, giving `aXc`, which is wrong.
- Transformed against Alice's insert before it, Bob's delete moves from position 2 to 3, and the result is `aXb`: both intentions preserved.
- Alice's client receives Bob's transformed op `del@3` and gets `aXb`. Bob's client has `ab` and receives Alice's `ins X@1`; Alice's op came first in server order and Bob's pending op doesn't change it, so Bob also gets `aXb`.

**Transformation functions** define, for every pair of operation types, how one shifts when another is applied first. For plain text with insert and delete:

```typescript
type Op =
  | { kind: "ins"; pos: number; text: string }
  | { kind: "del"; pos: number; len: number };

// Transform `a` so it applies after `b` (b was ordered first by the server).
// `aWinsTie` breaks ties between inserts at the same position consistently (e.g. by client ID).
export function transform(a: Op, b: Op, aWinsTie: boolean): Op[] {
  if (a.kind === "ins") {
    if (b.kind === "ins") {
      const shift = b.pos < a.pos || (b.pos === a.pos && !aWinsTie);
      return [{ ...a, pos: shift ? a.pos + b.text.length : a.pos }];
    }
    // b deletes [b.pos, b.pos + b.len)
    if (b.pos >= a.pos) return [a];                                  // deletion entirely after
    if (b.pos + b.len <= a.pos) return [{ ...a, pos: a.pos - b.len }]; // entirely before
    return [{ ...a, pos: b.pos }];                                    // a's position was deleted
  }

  // a deletes [as, ae)
  const as = a.pos, ae = a.pos + a.len;
  if (b.kind === "ins") {
    if (b.pos <= as) return [{ ...a, pos: as + b.text.length }];
    if (b.pos >= ae) return [a];
    // b inserted inside the range a deletes: keep b's text, delete around it
    const firstLen = b.pos - as;
    return [
      { kind: "del", pos: as, len: firstLen },
      { kind: "del", pos: as + b.text.length, len: a.len - firstLen },
    ];
  }
  const bs = b.pos, be = b.pos + b.len;
  if (be <= as) return [{ ...a, pos: as - b.len }];
  if (bs >= ae) return [a];
  const overlap = Math.min(ae, be) - Math.max(as, bs);                // already deleted by b
  const len = a.len - overlap;
  return len > 0 ? [{ kind: "del", pos: Math.min(as, bs), len }] : [];
}
```

Rich text adds more operation types (format a range, split a paragraph, insert a table row), and each pair needs a transformation. Production editors use a compact op format (sequences of retain, insert and delete with attributes) and well-tested libraries. Getting every pair right is the hard part of OT.

**The server's role.** OT is much simpler with a central server that defines one order:

- The server keeps the document at revision `r` and the list of recent ops.
- A client sends a batch with `base_rev = 18240`. If the server is at 18243, the batch is transformed against ops 18241–18243 in order, then applied as 18244.
- The server appends 18244 to the log, acknowledges the sender, and broadcasts the transformed batch to everyone else.

**The client's role.** A client has at most **one batch in flight**. While waiting for the acknowledgement, new local edits are buffered. When a remote op arrives, the client transforms it against its in-flight and buffered ops (and those against it) before applying it, so the local view stays consistent. When the ack arrives, the buffer becomes the next in-flight batch. This protocol (from the Jupiter system that Google Wave and Docs built on) means the server only ever transforms a client's batch against ops the client hadn't seen, and a client only has to reason about its own unacknowledged edits.

```typescript
type Batch = { clientId: string; clientSeq: number; baseRev: number; ops: Op[] };
type Entry = { rev: number; ops: Op[]; clientId: string; clientSeq: number };

// Collaboration server: one DocSession per open document. Batches are transformed one by one,
// in arrival order, but written to the log together (group commit), so one slow append
// covers everything that queued up behind it.
export class DocSession {
  private waiting: { msg: Batch; done: (a: Ack) => void; fail: (e: unknown) => void }[] = [];
  private flushing = false;

  constructor(
    private readonly docId: string,
    private doc: DocState,          // content at this.rev (acknowledged state only)
    private rev: number,
    private readonly recent: Entry[],
    private readonly epoch: number, // fencing token from the ownership lease
  ) {}

  receive(msg: Batch): Promise<Ack> {
    return new Promise((done, fail) => { this.waiting.push({ msg, done, fail }); void this.flush(); });
  }

  private async flush(): Promise<void> {
    if (this.flushing) return;                                 // the running flush picks new arrivals up
    this.flushing = true;
    try {
      while (this.waiting.length > 0) {
        const group = this.waiting.splice(0);
        const entries: Entry[] = [];
        const acks: (Ack | Error)[] = [];
        for (const { msg } of group) {
          const dup = this.findBySeq(msg.clientId, msg.clientSeq, entries);
          if (dup) { acks.push({ clientSeq: msg.clientSeq, rev: dup.rev }); continue; }   // retried batch
          if (msg.baseRev < this.oldestRecentRev()) { acks.push(new NeedsResync()); continue; }

          let ops = msg.ops;                                   // transform against everything after baseRev,
          for (const prior of [...this.recent, ...entries].filter(r => r.rev > msg.baseRev)) {
            ops = transformAll(ops, prior.ops, msg.clientId < prior.clientId);   // including this group
          }
          const entry = { rev: this.rev + entries.length + 1, ops, clientId: msg.clientId, clientSeq: msg.clientSeq };
          entries.push(entry);
          acks.push({ clientSeq: msg.clientSeq, rev: entry.rev });
        }

        try {
          // Store first: one conditional append of consecutive revs; it fails as a whole if a
          // newer owner (higher epoch) has written any of them.
          if (entries.length > 0) await opLog.appendAllIfAbsent(this.docId, this.epoch, entries);
        } catch (e) {
          group.forEach(g => g.fail(e));                       // nothing acknowledged, nothing broadcast
          throw e;                                             // stale owner: drop the session
        }

        for (const e of entries) {
          this.doc = applyOps(this.doc, e.ops);
          this.rev = e.rev;
          this.recent.push(e);
          broadcast(this.docId, { type: "remote", rev: e.rev, ops: e.ops, author: e.clientId }, { except: e.clientId });
        }
        maybeSnapshot(this.docId, this.rev, this.doc);
        group.forEach((g, i) => { const a = acks[i]; a instanceof Error ? g.fail(a) : g.done(a); });
      }
    } finally {
      this.flushing = false;
    }
  }
  // findBySeq (searches recent entries and the current group), oldestRecentRev omitted
}
```

While one append is in flight, new batches queue; the next append carries all of them. At 400 batches a second and a 10 ms append, each append carries about four batches, so the log never limits a document, and nothing is acknowledged or broadcast before it's stored.

### CRDTs

A CRDT for text (7.10) avoids transformation altogether by never using positions as identities:

- Every character gets a unique, immutable ID, such as `(client ID, counter)`.
- An insert says "put this character after the character with ID `(alice, 17)`", not "at position 42". Positions shift; IDs don't.
- Concurrent inserts after the same character are ordered by a deterministic rule on their IDs, so every replica places them the same way.
- A delete marks a character as removed (a **tombstone**). It isn't physically removed, because a concurrent insert may refer to it.

Because operations refer to IDs, they **commute**: any replica can apply them in any order (as long as an insert's reference character arrives first, which causal delivery guarantees) and end up with the same document. No central transformation is needed, and two offline clients can merge directly.

The costs:

- **Metadata:** every character carries an ID. Naively that's many times the size of the text; libraries like Yjs and Automerge compress runs of characters typed by one user into single items, bringing overhead down to a small multiple.
- **Tombstones:** deleted characters stay as metadata until every replica has seen the deletion, which takes coordination to garbage-collect.
- **Intent:** CRDTs guarantee convergence, not that the result reads well. Two people retyping the same sentence offline get both versions interleaved or adjacent. OT has the same limitation; neither understands meaning.

**OT or CRDT?**

| | OT with a central server | CRDT |
|---|---|---|
| Ordering | Server defines one order; requires the server to be reachable for others to see edits | Any order; peers or servers can merge |
| Offline | Works, but long offline histories mean transforming against many ops | Natural: merge on reconnect |
| Metadata | Small: positions only | IDs per character (compressed in practice) plus tombstones |
| Complexity | Transformation functions for every op pair, notoriously error-prone | The data type is complex, but available as mature libraries |
| Used by | Google Docs, many classic editors | Local-first apps and editors built on Yjs or Automerge |

Either works with the architecture below. The server still owns a document, sequences its updates into a log, persists them and fans them out; with a CRDT it doesn't transform, it just validates, appends and relays. For an interview, pick one, explain it with an example, and know the other's trade-off. A common modern choice is a CRDT (for offline and simplicity) with the server-ordered log kept anyway (for persistence, permissions and history).

### Routing everyone on a document to the same server

Each open document has exactly **one owning collaboration server**, which holds the document state in memory and serializes its operations.

**Why one owner:**

- **Ordering is local.** Assigning revision 18244 is incrementing a number in memory, not a distributed consensus round per keystroke.
- **Transformation needs the recent ops,** which are already in the owner's memory.
- **Broadcast is local:** the owner knows every session on the document.
- **The load is bounded by humans.** Even 100 editors produce a few hundred ops a second, which one server handles easily. Documents are many and small, so they spread across servers well.

**How routing works:**

- A gateway receiving `join d_42` looks up the owner in a cache backed by the coordination service.
- If there's no owner, the gateway asks a placement service, which picks a server by load. That server acquires the lease `doc_owner/d_42` with a new **epoch** (fencing token, 7.5), loads the latest snapshot and the ops after it, and starts the session.
- The owner renews its lease every few seconds. When the last session leaves, it snapshots, waits a minute (users often come back), then releases the document.

**Failover:**

- If the owner crashes, its lease expires (say after 10 seconds). Gateways see their forwarding fail and ask for a new owner, which takes the lease with a higher epoch and loads snapshot + log. Clients' in-flight batches weren't acknowledged, so they resend them. `client_seq` dedup makes that safe.
- **Fencing the log:** a paused old owner (a long GC pause) might wake up and try to append. Appends are conditional on `(doc_id, rev)` not existing, and the log can also reject writes with an epoch below the current one. So the new owner's revisions win, and the old one's append fails, forcing it to drop the session.
- **Acknowledgement after storage:** the owner appends to the log before acknowledging or broadcasting (store, then push; 10.6). A crash can lose un-acknowledged work, which clients resend, but never acknowledged work.

**Hot documents.**

- 100 editors is fine for one server.
- A document opened by 5,000 viewers (a company all-hands agenda) mostly needs broadcast, not ordering. Viewers join in read-only mode. The owner sends each op once per gateway, and gateways fan out to their local viewers, as in live comments (11.20).
- Products cap simultaneous editors (beyond which new users join as viewers) because the experience degrades long before the server does.

### Operation log and snapshots

The log is the document's source of truth (8.8): every accepted batch, in order, with no gaps.

- **Durability:** an op is acknowledged only after the log append succeeds (replicated storage).
- **Loading:** reading a snapshot from the blob store plus the log tail after it. Without snapshots, opening a five-year-old document would replay millions of ops.
- **Snapshotting:** the owner (or a background snapshotter reading the log) writes a snapshot every few hundred revisions, or after a minute of inactivity, and records `latest_snapshot_rev`. The tail to replay stays short, so opening is fast.

```typescript
export async function loadDocument(docId: string): Promise<{ doc: DocState; rev: number }> {
  const meta = await documents.get(docId);
  const snap = meta.latestSnapshotRev > 0
    ? await blobStore.getJson(await snapshots.key(docId, meta.latestSnapshotRev))
    : emptyDoc();
  let doc = snap, rev = meta.latestSnapshotRev;
  for await (const entry of opLog.range(docId, { after: rev })) {        // usually a few hundred at most
    doc = applyOps(doc, entry.ops);
    rev = entry.rev;
  }
  return { doc, rev };
}
```

**History.**

- "See version from yesterday at 3 pm": find the latest snapshot before that revision and replay ops up to it.
- **Who changed what** comes from the authors on each log entry; the history view groups consecutive edits by the same author into sessions.
- **Restore** never rewrites the log. It computes the difference between the current content and the old version and appends it as a new revision, so collaborators currently editing receive it like any other change, and the restore itself is undoable.

**Compaction.** At about 4 TB of ops a day, fine-grained history can't be kept forever. After 30 days, the log for a range of revisions is replaced by history checkpoints at session boundaries (one per editing session or per hour). Users still see "edited by Sam on 3 March", but not every keystroke.

**Downstream consumers** (search indexing, link previews, notifications, exports) follow the log's change stream or the snapshots, never the live editing path.

### Cursors and presence

Collaborators see each other's cursors, selections and names. These are different from content:

- **Ephemeral:** they matter only while the user is connected. They live in the owner's memory and are never written to the log.
- **High-frequency:** a cursor moves on every keystroke and mouse click. Clients send cursor updates at most every 100 ms, and the owner coalesces them, sending only the latest position per user in a combined presence message.
- **Positions must be transformed too.** Sam's cursor at position 40 must move to 43 when Alex inserts 3 characters before it, or everyone sees Sam's cursor jump to the wrong place. Clients transform remote cursors against incoming ops, the same way they transform their own pending ops. With a CRDT, cursors are anchored to character IDs instead, so they move with the text naturally.
- **Presence** (who's here) comes from sessions joining and leaving, with heartbeats to clear users whose connection silently died.
- **Large audiences:** with 5,000 viewers, nobody needs 5,000 cursors. Show editors' cursors and a count of viewers.

### Offline edits

A user edits on a plane for three hours, then reconnects.

**On the client:**

- The client keeps the document and its unacknowledged ops in local storage (IndexedDB), with the last server revision it saw: `base_rev = 18240`.
- Every edit made offline is appended to the local pending queue and applied locally, so the user keeps working normally.

**On reconnect:**

- The client joins with `rev: 18240` and receives the ops it missed (18241–19900), transforming its pending ops against them so its view stays correct.
- It then sends its pending ops as batches, based on the latest revision it has now seen.
- **With OT,** if the gap is huge, transforming thousands of local ops against thousands of remote ops is expensive (each pair is transformed), but it's a one-time cost. If the server no longer has the old ops in memory, it reads them from the log. If the base revision has been compacted away, the server falls back to a three-way merge against a checkpoint, or presents the offline edits as a suggestion.
- **With a CRDT,** reconnecting is just exchanging the updates each side hasn't seen. This is the strongest argument for CRDTs in offline-heavy products.

**Semantic conflicts.** Both sides converge, but if Alex rewrote a paragraph offline that Sam deleted online, the result may not make sense. Products surface this: highlight text changed offline, or show "your offline edits were merged", so users can check.

**Permissions.** If the user's edit access was revoked while they were offline, the server rejects the batch on reconnect, and the client keeps the edits as a local copy the user can save elsewhere.

### Permissions and sharing

- Permissions are checked when a client joins a document (`permissions` table, cached), and the session records the role: viewers can't send ops, commenters can only add comments.
- When a permission changes, the document API notifies the owner, which downgrades or closes affected sessions immediately, rather than waiting for the next join.
- Link sharing ("anyone with the link can view") is a principal type in `permissions`, with the link token checked at join (9.2).

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Concurrent edits | Lost or garbled text | Operations merged by OT or a CRDT, ordered by the document's owner |
| Owner crash | Document unavailable | Lease expiry, new owner loads snapshot + log, clients resend unacked batches |
| Two owners (split brain) | Divergent histories | Epoch fencing and conditional `(doc_id, rev)` appends |
| Lost acknowledged edit | Broken trust | Append to replicated log before ack or broadcast |
| Log append latency | Caps batches per document | Group commit: one append carries every batch queued behind the last one |
| Slow opens on old documents | Millions of ops to replay | Periodic snapshots; short log tail |
| Op log growth | Terabytes a day | Compaction into history checkpoints after 30 days |
| Long offline sessions | Expensive or impossible transforms | Read old ops from the log; CRDT merge; fallback to merge suggestions |
| Large audiences | Fan-out load | Read-only viewers, per-gateway fan-out, editor caps |

## Distinctive Component

**The single owner per document with an operation log.** Every edit to a document flows through one collaboration server that holds the document in memory, transforms or merges each batch against concurrent ones, appends it to a gap-free revision log before acknowledging, and broadcasts it to the other editors. Because the load per document is bounded by human typing speed, one owner is always enough, and ordering costs nothing. Leases with fencing epochs make ownership safe across failures. Snapshots keep loading fast, and the same log gives version history, restore and downstream feeds.

## With More Time

- **Suggestion mode:** edits recorded as proposed operations that an owner accepts or rejects.
- **Comments anchored to ranges** that move with the text (transformed like cursors).
- **Embedded objects** (drawings, spreadsheets) with their own sync models inside the document.
- **Multi-region editing:** documents owned in the region of most collaborators, with ownership migrating as activity moves.
- **End-to-end encryption,** where the server relays and stores encrypted ops it can't read, which pushes merging to clients and favours CRDTs.
- **Undo** that undoes only your own changes, transformed against others' later edits.

## Trade-offs

- **Operations vs full documents:** about 100 bytes per change and mergeable intent, at the cost of the merge algorithm and replay logic.
- **OT vs CRDT:** small metadata and a central order, vs offline-friendly commutative merges with per-character metadata and tombstones.
- **One owner per document vs distributed ordering:** trivially cheap ordering and transforms, at the cost of failover handling (lease timeout, reload) and a routing layer.
- **Snapshot frequency:** frequent snapshots make opening fast and cost storage and write bandwidth; rare ones make opening slow.
- **History granularity:** keystroke-level history forever is unaffordable; compaction keeps sessions and loses individual keystrokes.
- **Client batching interval:** 100–250 ms batches cut messages and log entries at the cost of slightly more latency.

## Gotchas

- **Last-write-wins on the whole document.** One editor's save overwrites another's concurrent changes, silently. Send operations and merge them with OT or a CRDT.
- **Locking the document while one person edits.** It prevents conflicts by preventing collaboration, and abandoned locks block everyone. Real-time editors merge concurrent edits instead.
- **Sending the full document on every keystroke.** It costs about 100 GB/s at scale and still doesn't merge concurrent changes. Send small operations against a base revision.
- **Broadcasting before the log append,** so a crash loses edits others have already seen.
- **No fencing on ownership,** so a paused old owner writes conflicting revisions.
- **No snapshots,** so old documents take minutes to open.
- **Cursors not transformed,** jumping to the wrong place as others type.
- **Retried batches applied twice** without `client_seq` deduplication.

## Interview Questions

**Q (High): Two people edit and save the same document. Why not keep the latest save?**

Answer: Because each save contains only what that person saw. If Alice adds a paragraph at the top and Bob, without it, fixes a typo at the bottom and saves later, Bob's copy replaces Alice's, and her paragraph is gone. With autosave and several editors, this happens constantly and invisibly. Instead, clients send operations (insert, delete) against a known revision, and the server merges concurrent operations with OT or a CRDT, so both edits survive.

The trap: Last-write-wins on the whole document.

**Q (High): Why not lock the document, or each paragraph, while someone edits it?**

Answer: Locking stops conflicts by stopping collaboration. Everyone else waits; a user who leaves the tab open holds the lock until a timeout; paragraph-level locks still conflict on structural edits such as splitting or merging paragraphs and moving sections. The whole point of a real-time editor is that people type at the same time, so concurrent edits must merge, not queue.

The trap: Locking the document while one person edits.

**Q (High): What does the client send to the server when the user types?**

Answer: Small operations, batched every 100–250 ms: "insert 'Hello' at 120 against revision 18240", with a client sequence number. Not the full document: a 50 KB document four times a second per typist would be about 100 GB/s inbound at our scale, plus copies to every collaborator, and full copies still can't be merged. Operations are about 100 bytes and carry intent, which is what makes them transformable.

The trap: Sending the full document on every keystroke.

**Q (High): Walk through operational transformation with an example.**

Answer: The document is `abc`. Alice inserts `X` at 1; Bob, concurrently, deletes position 2 (`c`). The server orders Alice first: `aXbc`. Bob's delete was written against `abc`, so it's transformed against Alice's insert: an insert before position 2 shifts it to 3. Applying `del@3` gives `aXb`. Alice's client receives `del@3` and gets `aXb`; Bob's client receives `ins X@1` and gets `aXb`. Every pair of operation types needs a transformation rule, and the client keeps one batch in flight, transforming incoming ops against its unacknowledged ones.

The trap: Applying concurrent position-based operations without transforming them, which corrupts the text.

**Q (High): Why route all editors of a document to one server, and what happens when it fails?**

Answer: One owner holds the document in memory, assigns revisions by incrementing a counter, transforms against recent ops it already has, and broadcasts locally. No distributed coordination per keystroke. Per-document load is bounded by typing speed, so one server is enough. Ownership is a lease with an epoch in a coordination service. If the owner dies, the lease expires, a new owner takes it with a higher epoch and loads snapshot + log, and clients resend unacknowledged batches, which are deduplicated by client sequence. Conditional appends on `(doc_id, rev)` with the epoch stop a paused old owner from writing.

The trap: Spreading one document's editors across servers that must coordinate every operation, or failover without fencing.

**Q (Medium): OT or CRDT: which would you choose?**

Answer: OT with a central server has small metadata and a single order, but every operation pair needs a correct transform, and long offline sessions are expensive to transform. A CRDT gives characters unique IDs so operations commute and merge in any order, which makes offline editing and peer merging natural, at the cost of per-character metadata and tombstones (mitigated by libraries like Yjs). Either way, I'd keep a server-ordered log per document for persistence, permissions and history. For an offline-heavy product, I'd lean toward a CRDT.

The trap: Claiming either one preserves meaning. Both guarantee convergence, not that concurrent rewrites of the same sentence read well.

**Q (Medium): How do you open a document with five years of history quickly?**

Answer: Snapshots. The full content is saved to a blob store every few hundred revisions or after inactivity, and the document records its latest snapshot revision. Opening reads that snapshot plus the short log tail after it, usually a few hundred ops at most. Version history uses the nearest earlier snapshot plus replay. Old fine-grained ops are compacted into session-level checkpoints after 30 days.

The trap: Replaying the full operation log on every open.

**Q (Medium): A user edits offline for three hours. What happens when they reconnect?**

Answer: The client kept its pending ops in local storage with the last revision it saw. On reconnect it joins at that revision, receives the ops it missed, transforms its pending ops against them, and sends them as new batches. With OT that can mean transforming thousands of ops against thousands, which is costly but one-time; if old ops were compacted, the fallback is a three-way merge or a suggestion. With a CRDT, each side just sends what the other hasn't seen. The UI highlights merged offline edits, and revoked permissions reject the batch.

The trap: Overwriting the server copy with the offline copy, or discarding offline edits.

**Q (Medium): How do collaborators' cursors work?**

Answer: Cursors are ephemeral. Clients send their position at most every 100 ms, the owner coalesces the latest position per user and broadcasts it in presence messages, and nothing is stored in the log. Remote cursor positions must be transformed against incoming ops (with OT), or anchored to character IDs (with a CRDT), so they move with the text instead of jumping. Heartbeats clear users whose connections died.

The trap: Persisting every cursor move as an operation, or not transforming cursor positions.

**Q (Medium): 5,000 people open the same document during an all-hands meeting. What changes?**

Answer: Ordering load is still small: only a few people edit. The issue is broadcast. Beyond an editor cap, new users join as viewers in read-only mode. The owner sends each op once to each gateway that has viewers, and gateways fan out locally. Presence shows editors' cursors and a viewer count instead of 5,000 cursors.

The trap: Sending every op and every cursor to every viewer individually from the owner.

**Q (Low): How does "restore this version" work?**

Answer: Compute the content at the old revision from the nearest snapshot plus ops, compute the difference from the current content, and append that as a new revision. Active collaborators receive it like any other edit, history stays linear and complete, and the restore can itself be undone.

The trap: Rewriting or truncating the log, which breaks connected clients and loses history.

## Mid vs Senior vs Staff

- **Mid-level:** WebSockets for live updates; recognises that overwriting loses edits; sends changes rather than full documents; knows OT and CRDTs exist.
- **Senior:** explains OT with a worked example and the client's in-flight protocol, or a CRDT with IDs and tombstones; designs one owner per document with leases, fencing and store-then-ack; uses an operation log with snapshots for loading and history; handles cursors, offline edits and reconnects.
- **Staff:** chooses between OT and CRDT from product needs (offline, encryption, peer sync); plans log compaction and history granularity as cost decisions; handles semantic conflicts in the product; designs for huge audiences, multi-region ownership and downstream consumers of the log.

## Self-Assessment

- [ ] Explain why last-write-wins, locking and full-document sync each fail.
- [ ] Work through an OT example and write insert/delete transformation rules.
- [ ] Explain how a text CRDT uses character IDs and tombstones, and compare it with OT.
- [ ] Design single-owner routing with leases, epochs and conditional log appends.
- [ ] Design the operation log, snapshots, history and restore.
- [ ] Handle cursors, presence and offline edits.

## Links

- **Reuses:** [7.10 Conflict resolution and repair](../phase-07-distributed-systems/10-conflict-resolution-and-repair.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md), [8.8 Event-driven architecture](../phase-08-apis-and-architecture/08-event-driven-architecture.md), [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md)
- **Next:** [11.22 Google Maps](22-google-maps.md)
