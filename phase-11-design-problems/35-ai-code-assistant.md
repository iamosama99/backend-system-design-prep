# 11.35 AI Code Assistant

## Quick Reference

| | |
|---|---|
| Core problem | Suggest code inline as developers type, within about 300 ms and at tens of thousands of requests a second, and answer questions about whole codebases, using only the context that fits and without leaking private code |
| Inline completions | A **small, fill-in-the-middle code model** in regional GPU pools, behind a persistent connection. The client debounces, sends prefix and suffix plus a few ranked snippets, and streams back a short suggestion. Large models are reserved for chat and explicit generate commands |
| Cancellation | Every new keystroke makes the previous request stale: the client cancels it, the server removes it from the queue or **drops the sequence from the GPU batch**, and late responses are discarded by sequence number |
| Caching | Client "typed-through" cache (keep showing the rest of a suggestion while the user types what it predicted), recent-completion cache, and server-side **prefix KV caching** with session affinity |
| Context | A tight **token budget**: code around the cursor first, then the suffix, imports and definitions of nearby symbols, snippets from recently edited files, and (for chat) retrieved chunks from a repository index. Never the whole repository |
| Indexing | Parse files into syntax-aware chunks; embeddings, keyword and symbol indexes per repository and branch; **incremental sync by content hashes**; exclusion rules for secrets and generated files; access checks matching repository permissions |
| Privacy | Client-side exclusions and secret redaction; no retention and no training on business tiers; encryption; regional or self-hosted deployment; indexes that can store vectors and hashes without code |
| Biggest traps | A large model for every keystroke; sending the whole repository as context; no cancellation while the user keeps typing |

## What's Being Tested

An AI code assistant is an LLM system with an extreme latency target and very sensitive input. The interviewer wants to see:

- **A latency budget, broken down:** debounce, network, queueing, prefill, decode, post-processing, and what each implies for model size and placement (5.20).
- **Request lifecycle at keystroke speed:** most requests become stale before they finish; cancellation and caching are what make the system affordable.
- **Context engineering:** choosing a few thousand tokens out of a repository of millions, by relevance and cost.
- **Retrieval over code** (5.19): syntax-aware chunking, hybrid search, symbol graphs and incremental indexing.
- **Real-time protocols** (8.3): persistent connections, streaming, cancellation messages.
- **Privacy and security:** code is a company's intellectual property, and repositories contain secrets.

## Try It First

Attempt this in 45 minutes before reading on: design an AI coding assistant used by 2 million developers a day. As they type, it shows inline suggestions that must appear within about 300 ms of a pause. It also has a chat panel that answers questions about the developer's codebase ("where is the retry logic for payments?"). Enterprise customers require that their code isn't retained or used for training.

## Requirements

### Functional

- Inline completions in the editor: single lines and short blocks, shown as ghost text, accepted with Tab.
- Completions aware of the code before and after the cursor and of the rest of the project.
- A chat panel for questions about the code, explanations, and multi-file edit suggestions.
- Repository indexing for chat, kept up to date as files change.
- Organisation policies: excluded files and paths, data retention, allowed models.

### Non-functional

- 2 million daily developers; inline completion peaks around **100,000 requests/s**.
- Inline: suggestion visible within about 300 ms of the pause at p50, 500 ms at p90; stale suggestions never shown.
- Chat: first tokens within about 1–2 seconds.
- Code never leaks between organisations; excluded files and secrets never leave the developer's machine; retention follows the organisation's policy.
- Cost per developer must be reasonable: inline completion is the most frequent request in the system.

### Out of scope

- Training the models.
- Autonomous agents that run commands and tests in depth (they build on the chat and indexing parts).
- The editor extension's UI framework.

## Estimation

**Inline completion requests.**

- A developer types actively for about an hour a day. Requests fire on short pauses (after debouncing), roughly every 2–3 seconds of typing: about **1,500 requests per developer per day**.
- 2M × 1,500 = **3 billion requests/day**, about 35,000/s on average and around **100,000/s** at weekday peaks.
- Typically more than half are cancelled or superseded before completion, because the developer kept typing.

**Tokens.**

- Prompt per inline request: about 1,500 tokens (prefix, suffix, snippets). Output: about 30 tokens on average (often one line).
- Input: 3B × 1,500 ≈ **4.5 trillion tokens/day**. Output: about 90 billion tokens/day.
- The workload is overwhelmingly **prefill**. Consecutive requests from the same file share most of their prefix, so prefix caching turns much of that into cache hits.

**Latency budget for an inline suggestion** (target about 300 ms from the pause):

| Step | Budget |
|---|---|
| Client debounce (waiting for a pause) | 50–100 ms |
| Network round trip to a regional endpoint over an open connection | 20–50 ms |
| Queueing and routing | under 10 ms |
| Prefill of 1,500 tokens on a small model (with prefix cache hits, less) | 15–40 ms |
| Decode of about 30 tokens at 3–5 ms/token on a small model | 90–150 ms |
| Post-processing (trim, dedupe against suffix, checks) | under 5 ms |

**GPU fleet for inline** (illustrative, a 2B-parameter model on H100-class GPUs). Prefill dominates: 100,000 requests/s × 1,500 tokens = 150 million input tokens/s, at about 2 × 2B = 4 GFLOP per token, is 6 × 10¹⁷ FLOP/s. At 400–500 TFLOP/s sustained per GPU, that's about **1,200–1,500 GPUs** if every token were computed. Consecutive keystrokes in the same file share most of the prompt, so with a prefix-cache hit rate of 70–80% only about **300–450 GPUs** of prefill remain. Decode adds little: 100,000 × 30 = 3 million output tokens/s, perhaps 100–200 GPUs at small, latency-tuned batches. Cancellation matters at this scale too: work on requests that become stale is pure waste, and dropping them early is what keeps the fleet near the lower figure.

**Large model comparison.** A 70B-class model decodes at perhaps 20–40 ms per token under load, so 30 tokens alone take 600–1,200 ms, before prefill. It also costs 35 times as much per token in compute (140 vs 4 GFLOP): the same traffic would need about **40,000–50,000 GPUs** of prefill before caching, more than ten thousand after, to produce suggestions that arrive after the developer has moved on.

**Chat.** Far fewer requests, perhaps 20 per developer per day (40 million/day, about 500/s), but with large contexts (8,000–30,000 tokens) and longer outputs, on a larger model.

**Repository index.** A large organisation's code: 50,000 repositories, 500 million lines. At about 50 lines per chunk, 10 million chunks; with 768-dimensional float32 embeddings (3 KB each), about 30 GB of vectors per organisation, plus keyword and symbol indexes. Updates: thousands of commits an hour, each changing a few files.

## Storage Schema

Inline completion is mostly stateless; storage serves indexing, policy and telemetry.

**Repository index** (per organisation, per repository and branch):

| Table | Columns |
|---|---|
| `file_manifest` | `(org_id, repo_id, branch, path)`, `content_hash`, `language`, `indexed_at`, `excluded` |
| `chunks` | `(org_id, repo_id, branch, chunk_id)`, `path`, `start_line`, `end_line`, `kind` (function, class, block), `symbol_names`, `content_hash`, `embedding`, `text` (or only a reference, in privacy mode) |
| `symbols` | `(org_id, repo_id, branch, symbol)`, `kind`, `definition_location`, `references` |

**Organisation policy:** `org_policy(org_id, retention_mode, training_opt_in, excluded_globs, allowed_models, region)`.

**Access:** repository permissions are checked against the code host (which repositories each user can read), cached briefly.

**Telemetry** (aggregated, no code content under business policies): `completion_events(request_id, user_hash, language, latency_ms, shown, accepted, accepted_chars, still_present_after_5m, model_version, context_strategy)`.

**Client-side state** (in the editor extension): recently edited files and their token sets, a completion cache, an optional local index for small projects or privacy-first setups.

## High-Level Design

```mermaid
graph LR
  subgraph IDE[Editor extension]
    ED[Keystrokes] --> DB[Debounce + cancel]
    DB --> CTX[Context gatherer<br/>prefix, suffix, snippets]
    CTX --> RED[Exclusions + secret redaction]
    CACHE[Completion cache] --> ED
  end
  RED -->|persistent HTTP/2 or WebSocket| GW[Regional completion gateway<br/>auth, policy, quotas]
  GW --> ROUTE[Router<br/>session affinity for prefix cache]
  ROUTE --> SM[Small FIM model pool<br/>continuous batching, cancellable]
  RED -->|chat| CHAT[Chat service]
  CHAT --> RET[Retrieval: hybrid + symbols<br/>permission-checked]
  RET --> IDX[(Repository index)]
  CHAT --> LM[Large model pool]
  HOST[Code host webhooks / client sync] --> INDEXER[Indexer<br/>parse, chunk, embed, incremental]
  INDEXER --> IDX
  GW --> TEL[[Telemetry, no code]]
```

- **The editor extension** does more than forward keystrokes: it decides when to ask, gathers and ranks context, applies exclusions and redaction, caches, and cancels.
- **Regional gateways** terminate long-lived connections close to developers, authenticate, apply organisation policy and quotas, and route to model pools.
- **The inline pool** runs a small fill-in-the-middle model with continuous batching, prefix caching and immediate cancellation.
- **Chat** uses retrieval over the repository index and a larger model, streaming answers.
- **The indexer** keeps per-repository indexes current from code-host events or client sync.

## API Design

```
// Inline completions over a persistent connection (WebSocket or HTTP/2 streams)
-> { "type": "complete", "req_id": "r_1042", "seq": 1042, "doc": "sha1(path)", "language": "typescript",
     "prefix": "...code before cursor (truncated)...", "suffix": "...code after cursor...",
     "snippets": [ { "path_hint": "src/retry.ts", "text": "export function backoff(...)" } ],
     "max_tokens": 64, "mode": "line" | "block" }
<- { "type": "chunk", "req_id": "r_1042", "text": "  return backoff(attempt, " }
<- { "type": "done",  "req_id": "r_1042", "finish": "stop", "confidence": 0.71 }
-> { "type": "cancel", "req_id": "r_1041" }
<- { "type": "telemetry_ack" }

-> { "type": "event", "req_id": "r_1042", "action": "accepted", "chars": 27 }   // no code content

// Chat (HTTP, SSE response)
POST /v1/chat
  { "repo": "org/payments", "branch": "main", "messages": [ ... ], "open_files": [ ... ] }
  -> SSE deltas with citations: { "path": "src/retry.ts", "lines": [12, 40] }

// Index sync from the client (privacy mode) or code-host webhooks
POST /v1/index/{repo}/{branch}/manifest     { "files": [ { "path_key", "content_hash" } ] }   (path_key: path, or keyed hash in privacy mode)
  -> { "need": [ "content_hash_a", "content_hash_b" ] }
POST /v1/index/{repo}/{branch}/chunks       { "chunks": [ ... ] }
```

- One persistent, multiplexed connection avoids a TLS handshake per keystroke and makes cancellation a single small message.
- `seq` lets the client discard any response that's older than the latest request.
- Telemetry describes outcomes (shown, accepted, latency) without code.

## Detailed Design

### The latency budget and the small model

**Why not the best model everywhere.** It's tempting to use the strongest model for every suggestion. For inline completion that fails on every axis:

- **Latency:** a large model's per-token decode time under load is several times a small model's; 30 tokens take most of a second, plus prefill. Developers type 3–5 characters a second; a suggestion that arrives after 1 second describes code they've already written differently.
- **Cost:** 100,000 requests a second with 1,500-token prompts is trillions of tokens a day. Multiplying per-token cost several times over makes the feature uneconomic.
- **Capacity:** the GPU fleet needed grows with model size, and much of it would compute suggestions that are cancelled.

**Inline uses a small model specialised for code** (one to a few billion parameters), trained for **fill-in-the-middle**: given the code before the cursor and the code after it, generate what goes between. That's the actual shape of editing (inserting into existing code), not continuing to the end of a file.

**Placement and serving:**

- **Regional GPU pools** near developers, so network round trips are tens of milliseconds.
- **Continuous batching** with small batch sizes tuned for latency rather than maximum throughput.
- **Speculative decoding** (a tiny draft model proposes several tokens; the small model verifies them in one step) cuts decode time further.
- **Short outputs by design:** stop at the end of the line in "line" mode; allow multi-line blocks only when the cursor is in an empty block or after a function signature, and stop at the block's end. Short outputs are faster and more often right.

**Larger models where latency allows:** chat, explicit "generate this function" commands and multi-file edits are user-initiated and tolerate a second or two before streaming starts. A router picks the model by request type and organisation policy.

**Post-processing before showing:**

- Trim text that duplicates the suffix (the model often regenerates the closing bracket that's already there).
- Check bracket and indentation balance; drop suggestions that would break syntax.
- Drop low-confidence suggestions (by average token log-probability): showing nothing is better than showing noise, which trains users to ignore suggestions.

### Cancelling stale requests

At typing speed, a request is usually obsolete before it finishes. The developer pauses for 80 ms, a request goes out, they type two more characters, and the suggestion for the old position is useless. Without cancellation:

- The GPU keeps computing results nobody will see, often more than half of all work.
- Queues grow with dead requests, so live requests wait behind them and latency rises.
- Higher latency means more requests become stale before completing, which wastes more work: a feedback loop that degrades the whole pool during peaks.
- Late responses can even be shown at the wrong position if the client doesn't check.

**Cancellation end to end:**

1. **Client:** each request gets an increasing `seq`. On every keystroke, cursor move or file change, the client bumps its latest counter and sends a cancel for the in-flight request on the same connection. Any chunk whose `seq` isn't the latest is discarded, including chunks that arrive during the debounce before the next request goes out.
2. **Gateway:** forwards the cancel to the replica handling the request.
3. **Replica scheduler:** if the request is still queued, removes it; if it's prefilling or decoding, **drops the sequence from the batch** at the next step and frees its KV cache.

```typescript
// Editor extension: one live completion request at a time, cancelled on every new keystroke.
export class InlineCompleter {
  private latest = 0;                                           // bumped by every request AND every cancel
  private inFlight?: { reqId: string; seq: number };
  private debounce?: ReturnType<typeof setTimeout>;

  onEdit(doc: Doc, cursor: Position): void {
    if (this.cache.typedThrough(doc, cursor)) return;          // user typed what we predicted: keep showing the rest
    this.cancelInFlight();
    clearTimeout(this.debounce);
    this.debounce = setTimeout(() => this.request(doc, cursor), this.debounceMs(doc));
  }

  private async request(doc: Doc, cursor: Position): Promise<void> {
    const seq = ++this.latest, reqId = `r_${seq}`;
    let ctx: InlineContext;
    try { ctx = await gatherContext(doc, cursor, { budgetTokens: 1_500 }); }    // ranked, redacted, excluded
    catch (e) { if (e instanceof ExcludedFile) return; throw e; }              // excluded file: no request at all
    if (seq !== this.latest) return;                            // a keystroke arrived while gathering: never send
    this.inFlight = { reqId, seq };

    let text = "";
    for await (const msg of this.conn.stream({ type: "complete", req_id: reqId, seq, ...ctx })) {
      if (seq !== this.latest) return;                          // cancelled or superseded: drop every late chunk
      if (msg.type === "chunk") { text += msg.text; this.ui.showGhost(doc, cursor, postProcess(text, ctx.suffix)); }
      if (msg.type === "done") { this.cache.put(doc, cursor, postProcess(text, ctx.suffix)); this.inFlight = undefined; }
    }
  }

  private cancelInFlight(): void {
    this.latest++;                                              // invalidates the in-flight request immediately,
                                                                // even during the debounce before the next one
    if (this.inFlight) { this.conn.send({ type: "cancel", req_id: this.inFlight.reqId }); this.inFlight = undefined; }
    this.ui.clearGhost();
  }
}
```

```typescript
// Replica side: cancellation removes queued work or evicts the running sequence at the next step.
export function onCancel(reqId: string, sched: Scheduler): void {
  if (sched.queue.remove(reqId)) return;                        // never started: no GPU time spent
  const seq = sched.running.get(reqId);
  if (seq) { sched.markForEviction(seq); }                      // dropped before the next decode step; KV blocks freed
}
```

**Debouncing** reduces how many requests are sent at all. The debounce interval adapts: shorter right after typing a trigger character (`.`, `(`, a newline), longer in the middle of a word, where suggestions are rarely useful.

### Caching

Several layers of caching cut both latency and GPU load:

- **Typed-through cache (client):** if a suggestion is showing and the developer types characters that match its beginning, keep showing the rest, with no new request. This handles the common case where the developer types along with the suggestion.
- **Recent completions (client):** a small cache keyed by a hash of the nearby prefix and suffix. Undo, or moving back to a position, reuses the result.
- **Prefix KV cache (server):** consecutive requests from the same file share a long prefix: the file content above the cursor barely changes between keystrokes. If the request lands on the replica that served the previous one, the KV cache for that shared prefix is reused, and only the changed tail needs prefill (5.20). The router uses **session affinity** (consistent hashing on user and file) with bounded load. That only pays off if the prompt's beginning is identical from one keystroke to the next, so it's laid out **stable first, volatile last**:
  1. File header: path, language, imports.
  2. Context snippets (definitions, similar code from other files), in the repository-level format the model was trained on, where other files come before the current one. They're **pinned per editing region**: recomputed when the cursor leaves its block or a definition changes, not on every keystroke.
  3. The code above the cursor, from an **anchor line** to the cursor. The anchor moves only in blocks (below), so this part only grows at its end while the developer types.
  4. The suffix, short and last: it sits after the line being edited, so it's recomputed every request anyway.

  A sliding window that always took "the last N tokens above the cursor" would change the first line of the prompt every time the developer pressed Enter, and every request would miss the cache.
- **No shared response cache across organisations:** suggestions from one customer's code must never be served to another, so any server-side response cache is scoped to the organisation (and usually unnecessary given the hit rates of the layers above).

### Choosing context

The model sees only what's in the prompt. For inline completion, the budget is tight (about 1,500–2,000 tokens) because prefill time and cost grow with it. For chat, it's larger (8,000–30,000 tokens) but still a tiny fraction of a repository.

**Why not send the whole repository:**

- It doesn't fit: a medium repository is millions of tokens, and even the largest context windows in 2026 are around a million.
- Even when it fits, prefill time and cost scale with it: seconds of latency and orders of magnitude more compute per keystroke.
- Quality drops: models are distracted by large amounts of irrelevant code and attend less reliably to what matters.
- It sends far more code off the machine than needed, which is a privacy problem in itself.

**What goes into an inline prompt, by priority:**

| Priority | Content | Why |
|---|---|---|
| 1 | Code immediately before the cursor (prefix), most recent lines first | The strongest signal of what comes next |
| 2 | Code after the cursor (suffix) | Fill-in-the-middle: the completion must fit what follows |
| 3 | File path, language, imports | Conventions, available libraries |
| 4 | Definitions of symbols used near the cursor (signatures of called functions, types of variables) | Correct names and arguments, found through the language server or a syntax index |
| 5 | Snippets from recently opened and edited files, most similar to the current code | Code the developer is working with right now |
| 6 | Retrieved chunks from the repository index (mostly for chat; for inline only if fast and prefetched) | Distant but relevant code |

```typescript
export async function gatherContext(doc: Doc, cursor: Position, opts: { budgetTokens: number }): Promise<InlineContext> {
  if (policy.isExcluded(doc.path)) throw new ExcludedFile(doc.path);           // excluded files never leave the machine
  let budget = opts.budgetTokens;

  const header = fileHeader(doc);                                              // path, language, imports
  budget -= tokens(header);
  // The prefix starts at a stored anchor, not "N tokens above the cursor": when it outgrows its share,
  // the anchor jumps forward a whole block (to ~60% of the share), so the prompt start changes rarely.
  const share = Math.floor(opts.budgetTokens * 0.55);
  let anchor = anchors.get(doc.uri) ?? 0;
  if (tokensBetween(doc, anchor, cursor.line) > share) {
    anchor = lineWhereTokensBefore(doc, cursor.line, Math.floor(share * 0.6));   // cut at a line boundary
    anchors.set(doc.uri, anchor);
  }
  const prefix = textBetween(doc, anchor, cursor);
  budget -= tokens(prefix);
  const suffix = takeLinesForward(doc, cursor, Math.min(250, Math.floor(budget * 0.3)));
  budget -= tokens(suffix);

  const pinned = snippetCache.forRegion(doc, cursor);                          // unchanged while typing in the same block
  if (pinned) return redactSecrets({ header, snippets: pinned, prefix, suffix, language: doc.language });

  const candidates: Snippet[] = [
    ...(await languageServer.definitionsNear(doc, cursor)).map(d => ({ ...d, score: 1.0 })),
    ...recentFiles.similarTo(windowAround(doc, cursor))                         // Jaccard over token sets, fast and local
      .filter(s => !policy.isExcluded(s.path))
      .map(s => ({ ...s, score: 0.5 + 0.5 * s.similarity })),
  ].sort((a, b) => b.score - a.score);

  const snippets: Snippet[] = [];
  for (const s of candidates) {
    const t = tokens(s.text);
    if (t > budget) continue;
    snippets.push(s); budget -= t;
  }
  snippetCache.setForRegion(doc, cursor, snippets);
  // Assembled in this order: header, snippets, prefix, suffix (stable first, volatile last).
  return redactSecrets({ header, snippets, prefix, suffix, language: doc.language });
}
```

- **Cut at syntax boundaries** (whole lines, ideally whole statements or functions), not mid-token.
- **Similarity on the client** (token-set overlap with a window around the cursor) is cheap and needs no server round trip; it finds the code the developer is actively working with.
- **Symbol definitions** often matter more than anything else: a suggestion that calls `retryWithBackoff(fn, attempts)` with the right parameter order is only possible if that signature is in the prompt.
- For **chat**, the same ranking applies with a larger budget: the question drives retrieval from the repository index (below), plus open files and selected code, with citations back to file and line.

### Indexing a codebase

Chat questions ("where do we validate webhook signatures?") and multi-file edits need code beyond the open files, so repositories are indexed:

**Chunking by syntax.** Files are parsed (tree-sitter or a language server) and split at function, method and class boundaries, with small files kept whole and very long functions split with their signature repeated. Each chunk keeps its path, line range, symbol names and the enclosing class or module. Chunking by fixed line counts would cut functions in half and lose meaning.

**Three indexes, combined:**

- **Embeddings** (code-aware embedding model) for semantic search: "retry logic" finds `withBackoff`.
- **Keyword** search for exact identifiers, error messages and strings.
- **A symbol graph:** definitions, references, imports and call edges, for "who calls this?" and for pulling in the definitions a chunk depends on.

Results are fused, reranked against the question, and expanded with directly related symbols before going into the chat prompt.

**Incremental updates.** Re-indexing a repository from scratch on every commit is wasteful. Instead:

- Keep a **manifest** of `path → content hash` per repository and branch.
- On a push (code-host webhook) or a client sync, compare hashes; only changed files are re-parsed, re-chunked and re-embedded. Chunks are also hashed, so a file edit that leaves most functions unchanged re-embeds only the changed functions.
- A tree of hashes over directories (like a Merkle tree) makes it cheap to find what changed between the client's working copy and the server's index.
- Branches share unchanged chunks by content hash, so a feature branch index costs only its differences.

```typescript
// `pathKey` is the real path for code-host webhooks, or a keyed hash of it in privacy mode. A server can't
// match globs against a hash, so in privacy mode the client applies exclusions before building the manifest;
// the server re-checks only when it has real paths.
export async function syncRepo(repo: RepoRef, branch: string, files: { pathKey: string; hash: string }[],
                               mode: "plain" | "privacy"): Promise<string[]> {
  const known = await manifest.get(repo, branch);                          // pathKey -> hash
  const incoming = new Set(files.map(f => f.pathKey));
  const changed = files.filter(f => known.get(f.pathKey) !== f.hash &&
                                    (mode === "privacy" || !policy.isExcluded(repo.org, f.pathKey)));
  const removed = [...known.keys()].filter(p => !incoming.has(p));
  await chunks.deleteByPaths(repo, branch, removed);
  await manifest.apply(repo, branch, { upsert: changed, remove: removed });
  const missing = await chunks.missingContentHashes(changed.map(f => f.hash));   // reuse chunks seen on other branches
  return missing;                                                          // the client (or code host) sends only these files
}
```

**Access control.** A developer must only retrieve code from repositories they can read. Index queries are filtered to the repositories the user has access to on the code host (checked and cached), and indexes are partitioned by organisation, so there's no path from one organisation's query to another's code.

**Exclusions.** `.gitignore`d files, generated code, vendored dependencies, large data files and organisation-configured paths (secrets, regulated code) are never indexed.

### Keeping code private

Source code is often a company's most valuable asset, and repositories contain secrets. Privacy is a requirement for enterprise adoption, enforced at several layers:

**On the developer's machine:**

- **Exclusion rules** (from the organisation's policy and local settings) stop excluded files from being used as context or sent anywhere.
- **Secret detection and redaction** before sending: API keys, tokens, private keys and connection strings matched by patterns and entropy checks are replaced with placeholders.
- **Minimal context:** sending 1,500 tokens around the cursor, not the file or the project.

**In transit and processing:**

- TLS on every connection; regional processing for organisations that require data residency.
- **Zero retention** for business tiers: prompts and completions are processed in memory and not stored; logs contain metadata only (latency, sizes, acceptance), never code.
- **No training** on customer code unless the organisation explicitly opts in.
- Model providers, if external, are bound by the same terms; otherwise models run in the vendor's or the customer's own cloud account (VPC deployment) or on-premises.

**Indexes:**

- Partitioned and encrypted per organisation, with keys per organisation.
- A **privacy mode** in which the server stores only embeddings, hashes and line ranges, not code text: at query time, the server returns matching chunk references, and the client reads the text from the local working copy to build the prompt. That limits what a server-side breach could expose, but doesn't make the index harmless: embeddings can be partly inverted back into text by trained models, so they're encrypted with the organisation's keys and treated as sensitive as the code.

**Suggestions that match public code.** Models can reproduce code from their training data. A filter compares suggestions above a minimum length against an index of public code and suppresses (or labels, with license information) verbatim matches, according to the organisation's policy.

### Measuring quality

- **Acceptance rate:** suggestions accepted ÷ suggestions shown, per language and context strategy.
- **Characters accepted** per developer per day, and the share of new code that came from suggestions.
- **Persistence:** how much accepted code is still present a few minutes later (accepted-then-deleted suggestions weren't really helpful).
- **Latency** percentiles from keystroke to ghost text, and the share of requests cancelled.
- **Offline evaluation:** benchmarks built from repository history (mask a span from a real commit, ask the model to fill it, check by tests or similarity) gate new models and context strategies before an A/B rollout.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Large model on every keystroke | Seconds of latency, huge cost | Small fill-in-the-middle model for inline; large models for chat and explicit commands |
| Stale requests | Wasted GPU, rising latency, wrong-position suggestions | Client cancel on each keystroke, server queue removal and batch eviction, seq checks |
| Prefill cost | Trillions of tokens a day | Tight budgets, prefix KV caching with session affinity, typed-through cache |
| Whole-repo context | Doesn't fit, slow, costly, privacy exposure | Ranked context within a budget; retrieval from an index for chat |
| Stale or bloated index | Wrong answers, cost | Hash-based incremental sync, syntax-aware chunks, exclusions |
| Cross-org leakage | IP exposure | Per-org partitioning and keys, repo-permission filters, no shared response cache |
| Secrets sent | Credential exposure | Client-side exclusions and secret redaction |
| Retention and training concerns | Lost enterprise trust | Zero retention, no training by default for business, regional or VPC deployment |
| Low-quality suggestions | Users ignore the feature | Confidence thresholds, syntax checks, acceptance and persistence metrics |

## Distinctive Component

**The keystroke loop: small, cancellable, cached and local-first.** The editor extension decides when a suggestion is worth asking for, assembles a ranked 1,500-token context from the code around the cursor, nearby definitions and recently edited files, strips anything excluded or secret, and sends it over an open connection to a nearby pool running a small fill-in-the-middle model. Every new keystroke cancels the previous request all the way into the GPU batch, typed-through and prefix caches skip work that was already done, and only short, syntactically sound, confident suggestions are shown. Bigger models and whole-repository retrieval are reserved for chat, where a second of latency is acceptable and the index is built incrementally, partitioned per organisation and filtered by repository access.

## With More Time

- **Next-edit suggestions:** predicting the next change elsewhere in the file after an edit.
- **Agents** that plan multi-file changes and run tests in a sandbox (11.29's isolation ideas apply).
- **On-device models** for fully offline completion.
- **Per-organisation fine-tuning or adapters** on their own code, with strict isolation.
- **Code review assistance** on pull requests.
- **Smarter triggering** with a tiny classifier predicting whether a suggestion would be accepted.

## Trade-offs

- **Small vs large models:** fast and cheap but less capable, vs better but too slow for inline. Route by request type.
- **Context budget:** more context can improve suggestions but raises prefill time and cost; ranked, small contexts usually win for inline.
- **Debounce length:** shorter feels more responsive and sends more requests (more of them cancelled); longer saves compute but feels sluggish.
- **Server vs local indexing:** shared, fresher org-wide indexes vs keeping code on the machine; privacy mode stores only vectors and hashes.
- **Session affinity vs load balance:** prefix-cache hits vs hot replicas; bounded-load hashing balances them.
- **Showing fewer suggestions:** confidence thresholds lower acceptance-rate noise but may hide some useful completions.

## Gotchas

- **A large model for every keystroke.** Latency of a second or more makes suggestions stale, and cost and GPU capacity multiply. Use a small fill-in-the-middle model for inline completion, in regional pools, and keep large models for chat and explicit commands.
- **Sending the whole repository as context.** It doesn't fit, it's slow and expensive, it distracts the model, and it ships far more code than needed. Rank context within a tight budget, and use a retrieval index for distant code.
- **No cancellation while the user keeps typing.** Stale requests consume GPU time, lengthen queues and raise latency in a feedback loop. Cancel on each keystroke, remove or evict the request on the server, and discard late responses by sequence number.
- **Creating a new HTTPS connection per request,** adding handshake latency to every keystroke.
- **Cutting context mid-token or mid-statement.**
- **A sliding prefix window or per-keystroke snippets at the start of the prompt,** so the prefix cache misses on every request.
- **Re-indexing whole repositories on every commit.**
- **A response cache shared across organisations.**
- **Logging prompts with code** in systems with broad access.

## Interview Questions

**Q (High): Why not use the most capable model for inline completions?**

Answer: The latency budget is about 300 ms from a pause to ghost text. A large model decodes at tens of milliseconds per token under load, so a 30-token suggestion takes most of a second plus prefill, by which time the developer has typed on and the suggestion is stale. At 100,000 requests a second with 1,500-token prompts, the cost and GPU fleet would also be many times larger. A small model trained for fill-in-the-middle, served regionally with speculative decoding and short outputs, meets the budget. Larger models serve chat and explicit generate commands, where a second is acceptable.

The trap: A large model for every keystroke.

**Q (High): Why not send the whole repository as context, given large context windows?**

Answer: Most repositories don't fit even large windows, and when they do, prefill time and cost scale with every token, for every keystroke. Quality usually gets worse, because the model is distracted by irrelevant code. It also sends far more proprietary code off the machine than necessary. Instead, rank context within a budget: the prefix and suffix around the cursor, imports, definitions of nearby symbols, similar snippets from recently edited files, and, for chat, retrieved chunks from a repository index.

The trap: Sending the whole repository as context.

**Q (High): The developer keeps typing while a request is in flight. What happens?**

Answer: Each request has an increasing sequence number. On the next keystroke, the client sends a cancel for the in-flight request on the same connection, clears the ghost text, and debounces a new request. The gateway forwards the cancel; the replica removes the request from its queue if it hasn't started, or evicts the sequence from the batch at the next step and frees its KV cache. Any late chunks with an older sequence are ignored by the client. Without this, more than half of GPU work is wasted and queues grow until latency spirals.

The trap: No cancellation while the user keeps typing.

**Q (High): Break down the latency budget for an inline suggestion.**

Answer: About 50–100 ms of debounce waiting for a pause; 20–50 ms network round trip to a regional endpoint over an already-open connection; under 10 ms of queueing; 15–40 ms prefill of about 1,500 tokens on a small model (less with prefix cache hits); 90–150 ms to decode about 30 tokens; a few ms of post-processing. That totals roughly 200–350 ms, which only works with a small model, regional serving, persistent connections, prefix caching and short outputs.

The trap: Ignoring network, connection setup and queueing, or budgeting for a long multi-line output on every request.

**Q (High): What context do you include in an inline completion prompt?**

Answer: In priority order within about 1,500 tokens: the lines immediately before the cursor, the code after the cursor (for fill-in-the-middle), file path, language and imports, definitions and signatures of symbols used near the cursor from the language server, and snippets from recently opened or edited files that are similar to the code around the cursor, found locally by token-set overlap. Everything is cut at line or statement boundaries, excluded files are skipped and secrets redacted.

The trap: Only the prefix, so suggestions ignore what follows the cursor and invent wrong function signatures.

**Q (Medium): How do you index a large codebase for chat, and keep it current?**

Answer: Parse files into syntax-aware chunks (functions, classes), and build three indexes: embeddings for semantic search, keyword search for identifiers and strings, and a symbol graph for definitions and references. Keep a per-branch manifest of file content hashes; on each push or client sync, only changed files are re-parsed, and chunks are content-hashed so unchanged functions and other branches reuse existing embeddings. Queries are filtered to repositories the user can read, and exclusions keep secrets, generated and vendored code out.

The trap: Re-indexing whole repositories on every commit, or chunking by fixed line counts.

**Q (Medium): An enterprise customer says their code must never be retained or used for training. How do you comply?**

Answer: Zero-retention processing: prompts and completions handled in memory, logs with metadata only; no training on their data; organisation-level exclusions and client-side secret redaction; encryption in transit and per-organisation keys for indexes; regional processing or deployment in their own cloud account; external model providers bound by the same terms. Optionally, a privacy mode where the index stores only embeddings and hashes and the client supplies code text at query time.

The trap: Logging prompts for debugging, or a shared cache that could serve one organisation's code to another.

**Q (Medium): What can you cache in a system where every keystroke changes the input?**

Answer: The typed-through case on the client: while the developer types characters that match the current suggestion, keep showing its remainder with no request. A small client cache keyed by nearby prefix and suffix hashes for undo and revisits. And server-side prefix KV caching: consecutive requests from the same file share most of their prompt, so session-affinity routing sends them to the replica that holds that prefix's KV, leaving only the changed tail to prefill. That works only if the prompt is laid out stable first (file header, snippets pinned per editing region, code above the cursor from an anchor that moves in blocks) and volatile last (the edited line and the suffix).

The trap: Assuming nothing is cacheable because prompts are never identical, or building the prompt from "the last N tokens above the cursor", so its first line shifts on every Enter and the prefix cache never hits.

**Q (Medium): How do you know whether suggestions are actually helpful?**

Answer: Acceptance rate per language and context strategy, characters accepted per developer, persistence (accepted code still present minutes later), latency percentiles and cancellation rates. Offline, benchmarks built from masked spans of real commits gate new models and context strategies, which then go through A/B tests on these metrics. Low-confidence suggestions are suppressed, because noisy suggestions train users to ignore all of them.

The trap: Measuring only the number of suggestions shown.

**Q (Medium): A developer's `.env` file is open in another tab. What stops its contents being sent?**

Answer: Organisation and default exclusion rules (`.env`, key files, configured paths) are applied on the client before context gathering, so excluded files are never used as snippets or indexed. Secret detection (patterns and entropy checks) redacts credentials from any context that is sent, including the current file. The index applies the same exclusions server-side as a second line.

The trap: Applying exclusions only on the server, after the content has left the machine.

**Q (Low): What if a suggestion reproduces a large block of public open-source code?**

Answer: Run a filter on suggestions above a minimum length against an index of public code; depending on the organisation's policy, suppress verbatim matches or show them with the source and license. Usage telemetry records only that a match occurred, without code.

The trap: Ignoring licensing, so proprietary codebases absorb code with incompatible licenses unknowingly.

## Mid vs Senior vs Staff

- **Mid-level:** an editor plugin calling an LLM with the current file; streaming suggestions; a chat panel with RAG over the repository.
- **Senior:** a latency budget that leads to a small FIM model in regional pools; end-to-end cancellation and debouncing; typed-through and prefix caching with session affinity; ranked context within a token budget; syntax-aware, incrementally synced indexes with access filtering; client-side exclusions and redaction.
- **Staff:** designs the economics (prefill dominance, cancellation rates, model routing), privacy architecture for enterprises (zero retention, VPC deployment, vector-only indexes), quality measurement through acceptance and persistence, and safeguards like public-code filtering, treating the editor extension as a core part of the system rather than a thin client.

## Self-Assessment

- [ ] Break down the inline completion latency budget and choose the model accordingly.
- [ ] Implement end-to-end cancellation with sequence numbers.
- [ ] Explain the typed-through cache and prefix KV caching with session affinity.
- [ ] Build a ranked inline context within a token budget.
- [ ] Design syntax-aware, incrementally synced codebase indexes with access control.
- [ ] Describe the privacy controls an enterprise customer needs.

## Links

- **Reuses:** [5.19 Vector search and RAG](../phase-05-building-blocks/19-vector-search-and-rag.md), [5.20 LLM inference and serving](../phase-05-building-blocks/20-llm-inference-and-serving.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md)
- **Next:** [12.1 AWS S3, 2017](../phase-12-system-failures/01-aws-s3-2017.md)
