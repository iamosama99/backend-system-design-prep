# 11.33 ChatGPT

## Quick Reference

| | |
|---|---|
| Core problem | Serve a conversational LLM to 100 million daily users: stream answers as they're generated, keep thousands of GPUs busy without overloading them, remember long conversations within a fixed context window, meter usage by tokens, and keep outputs safe |
| Streaming | Send tokens as they're generated over **SSE** (8.3). Time to first token, not total time, is what users feel. Persist the stream as it goes so a reconnect resumes from an offset; a "stop" cancels the sequence on the GPU |
| GPU serving | Model servers use **continuous batching** and a **paged KV cache** (5.20). Admission is limited by tokens and KV memory, not request count. A router balances load and keeps each conversation on a replica that has its prefix cached |
| Capacity | Plan in **tokens per second**, input (prefill) and output (decode) separately, at a target time per output token. Requests vary 100× in size |
| Context | A **token budget** per turn, **stable parts first**: system prompt, a running **summary of older turns**, verbatim turns from a window start that moves only in blocks; then the volatile parts: memory and snippets retrieved for this message, the new message, reserved output tokens. That keeps the prefix cache hitting |
| Quotas | Per user and per organisation limits on **tokens per minute** and per day (plus requests), reserved at admission from `max_tokens` and settled with actual usage; tiers get priority classes |
| Safety | Fast input classifiers before or alongside prefill; output checks on the stream in chunks, with the ability to stop and replace; account-level abuse enforcement |
| Biggest traps | Waiting for the full response before sending anything; capacity planned in requests rather than tokens; resending the entire history every turn with no truncation or summary |

## What's Being Tested

A chat assistant looks like a chat app with a model call in the middle. The interviewer wants to see that you understand what's different about the model call:

- **Latency shape:** generation takes seconds to a minute; users need the first words in under a second. Streaming is essential, and it changes storage, reconnects and moderation.
- **GPU economics** (5.20): prefill vs decode, continuous batching, KV cache memory, and why tokens, not requests, are the unit of capacity, cost and quota.
- **Context management:** the model is stateless; every turn resends context. How you choose what to send determines quality, latency and cost.
- **Rate limiting by cost** (5.13): token-based quotas, reservations and fair scheduling across users and tiers.
- **Data modelling** (6.1): conversations with edits and regenerations (a tree, not a list), stored and loaded efficiently.
- **Safety as a pipeline stage** with latency budgets, not an afterthought.

## Try It First

Attempt this in 45 minutes before reading on: design a chat assistant backed by a large language model, for 100 million daily users sending about 1 billion messages a day. Answers should start appearing within a second and stream in. Conversations can be hundreds of turns long. Free users have limits; paid users get priority. Unsafe requests and outputs must be handled. Assume you have a fleet of GPU servers running the model.

## Requirements

### Functional

- Create conversations; send messages; receive the assistant's reply streamed token by token.
- Stop a response mid-generation; regenerate a response; edit an earlier message and continue from there (branching).
- Conversation history list, titles, search over one's own conversations.
- Long conversations work: the assistant remembers what matters.
- Usage limits per tier; paid tiers get higher limits and priority.
- Input and output safety filtering.

### Non-functional

- 100 million daily users; 1 billion messages/day; peaks around 35,000 messages/s.
- Time to first token (TTFT) under 1 second at p50, under 3 seconds at p99; then a steady 30+ tokens/s.
- Streams survive brief disconnects; no completed answer is lost.
- GPU utilisation high (GPUs are the dominant cost) without violating latency targets.
- Conversation data durable and private to its owner.

### Out of scope

- Training and fine-tuning models.
- Tool use, browsing and code execution in depth (they add steps to the same loop).
- Image and voice generation.

## Estimation

**Messages and tokens.**

- 1B messages/day ≈ 11,600/s on average, about **35,000/s** at peak.
- Average prompt sent to the model (system prompt + context + new message): about **2,000 input tokens**. Average reply: about **400 output tokens**.
- Input: 2 trillion tokens/day, about **70 million tokens/s** at peak (before prefix caching).
- Output: 400 billion tokens/day, about **14 million tokens/s** at peak.

**Why requests are the wrong unit.** One request is "hi" (20 input tokens, 10 output). Another is a 50-page document with "summarise in detail" (30,000 input tokens, 2,000 output). The second costs thousands of times more prefill compute, holds KV cache memory hundreds of times longer, and occupies a decode slot for 200 times as many steps. A fleet sized for "35,000 requests/s" is meaningless without knowing the token mix.

**KV cache memory** (illustrative, the same 70B-class dense model as 5.20; mixture-of-experts models, 8-bit KV caches and GPUs with more memory change the numbers, not the method: a 70B-class model with grouped-query attention, 80 layers, 8 KV heads of dimension 128, 16-bit values): per token, K and V take 2 × 80 × 8 × 128 × 2 bytes ≈ **0.33 MB**. An 8,000-token conversation holds about **2.6 GB** of KV cache while it's generating. On an 8-GPU node with 640 GB of memory, after about 140 GB of weights, roughly 500 GB is left for KV: about **190 concurrent 8K-token sequences**, or 12 concurrent 128K-token ones. Context length directly limits concurrency.

**Decode fleet** (illustrative): if one 8-GPU node sustains about 10,000 output tokens/s across its batch at the target per-token latency, peak decode needs about **1,400 nodes** (over 11,000 GPUs).

**Prefill fleet, the bigger bill.** Prefill costs about 2 × parameters in floating-point operations per input token: 2 × 70B = 140 GFLOP. At 70 million input tokens/s that's about 10¹⁹ FLOP/s (ignoring attention, which adds more for long prompts). An H100-class GPU peaks near 1 PFLOP/s in 16-bit and sustains perhaps 400–500 TFLOP/s in prefill, so computing every input token would take about **20,000–25,000 GPUs**, twice the decode fleet. But most of each prompt is history the replica already processed last turn. If the **prefix cache** serves 75% of input tokens, only 17.5 million tokens/s are computed: about **5,500 GPUs**. At a 50% hit rate it's about 11,000. So the hit rate is worth thousands of GPUs, and it's why the router (prefix affinity) and the context builder (a stable prompt layout) below are designed around it. Total at peak with a good hit rate: about 16,000–17,000 GPUs.

The real numbers depend on the model and hardware, but the method is: measure prefill and decode tokens/s per replica at your latency targets, estimate the prefix-cache hit rate, and divide peak demand by throughput, separately for input and output.

**Conversation storage.**

- 1B messages/day × about 2 KB (user and assistant text with metadata) ≈ **2 TB/day**, about 700 TB/year before compression.
- Reads: loading a conversation when it's opened, plus building context each turn (often from a cache of the recent turns).

**Resending everything.** If each turn resends the full history, turn n sends roughly n × (average turn size). Over a 100-turn conversation at 500 tokens per turn, the total input is about 500 × (1 + 2 + … + 100) ≈ **2.5 million tokens**. With an 8,000-token input budget, prompts grow until about turn 16 and then stay flat: about **750,000 tokens**, most of them served from the prefix cache. Over 300 turns the gap is 22.6 million against 2.3 million, and by then the full history (150,000 tokens) doesn't fit a 128K window at all.

## Storage Schema

**Conversations and messages** (a wide-column store or sharded relational database, partitioned by `conversation_id`; 6.1):

| Table | Key | Columns |
|---|---|---|
| `conversations` | `conversation_id` | `user_id`, `title`, `model`, `created_at`, `updated_at`, `current_leaf_id`, `summary_id`, `deleted` |
| `conversations_by_user` | `(user_id, updated_at desc, conversation_id)` | `title` (for the sidebar) |
| `messages` | `(conversation_id, message_id)` | `parent_id`, `role` (system, user, assistant, tool), `content`, `content_ref` (large content in a blob store), `token_count`, `model`, `status` (streaming, complete, cancelled, error, filtered), `usage` (input and output tokens), `created_at` |
| `summaries` | `(conversation_id, summary_id)` | `covers_through_message_id`, `text`, `token_count`, `created_at` |
| `user_memory` | `(user_id, memory_id)` | `fact`, `source_message_id`, `created_at` (optional long-term memory) |

- `parent_id` makes messages a **tree**: editing a message or regenerating a reply creates a sibling branch, and `current_leaf_id` marks the branch the user is viewing. The context for a turn is the path from the root to the current leaf.

**Stream buffer** (Redis streams or similar): `stream:{message_id}` holds generated chunks with offsets for a few minutes, so a reconnecting client can resume.

**Quotas** (Redis): token buckets per user and organisation; daily usage counters.

**Usage events** (Kafka): one per completed or cancelled generation with exact token counts, aggregated for billing and analytics.

**Safety logs:** flagged inputs and outputs with classifier scores, retained under a privacy policy for review.

## High-Level Design

```mermaid
graph LR
  C[Web and mobile clients] -->|POST message, SSE stream| GW[API gateway<br/>auth, request limits]
  GW --> CHAT[Chat service]
  CHAT --> Q[(Token quotas)]
  CHAT --> CONV[(Conversations + messages)]
  CHAT --> CTX[Context builder<br/>budget, summary, memory]
  CTX --> CONV
  CHAT --> SIN[Input safety<br/>fast classifiers]
  CHAT --> RT[Inference router<br/>priority, load, prefix affinity]
  RT --> P1[Model replica pool<br/>continuous batching, paged KV]
  RT --> P2[Small-model pool<br/>titles, summaries, easy requests]
  P1 -->|token stream| CHAT
  CHAT --> SOUT[Output safety<br/>on streamed chunks]
  CHAT --> SB[(Stream buffer)]
  CHAT -->|SSE| C
  CHAT --> K[[Usage events]]
  K --> BILL[Metering and billing]
  CONV -->|async| SUMM[Summariser] --> CONV
```

- **The chat service** owns a turn: checks quota, stores the user's message, builds the context, runs input safety, asks the router for a replica, streams tokens to the client while persisting them, runs output safety on the stream, and finalises the message and usage.
- **The inference router** picks a model pool and replica by priority, current load (queued tokens and KV memory) and prefix-cache affinity.
- **Model replicas** run an inference engine with continuous batching and a paged KV cache.
- **Background work** (titles, summaries of older turns, memory extraction) runs on smaller models, off the user's critical path.

## API Design

```
POST /v1/conversations                         -> { "conversation_id": "c_1" }

POST /v1/conversations/{id}/messages
  headers: Accept: text/event-stream, Idempotency-Key: ...
  body: { "parent_id": "m_41", "content": "Explain Raft in simple terms", "model": "default" }
  200 (SSE):
    event: message_start  data: { "user_message_id": "m_42", "assistant_message_id": "m_43" }
    event: delta          data: { "offset": 0, "text": "Raft" }
    event: delta          data: { "offset": 1, "text": " is a" }
    ...
    event: message_end    data: { "status": "complete", "usage": { "input_tokens": 1830, "output_tokens": 412 } }
  429: { "error": "token_quota_exceeded", "retry_after_s": 120, "limit": "tokens_per_minute" }

GET  /v1/messages/{id}/stream?from_offset=118        (resume a stream; SSE)
POST /v1/messages/{id}/cancel                        (stop generating)
POST /v1/messages/{id}/regenerate                    (new sibling assistant message)
GET  /v1/conversations/{id}?leaf=m_43               (the path from root to leaf)
GET  /v1/conversations?cursor=...                   (sidebar list)
```

- **SSE** fits: the response is one-way and long, and SSE works through standard HTTP infrastructure (proxies must not buffer it).
- Each delta has an **offset**, so a client that reconnects asks for the rest from where it stopped.
- `message_end` carries **usage**, which the client can show and the billing system records.

## Detailed Design

### Streaming tokens to the client

**Why stream.** A 400-token reply at 40 tokens/s takes 10 seconds to generate; long answers take a minute. Waiting for the whole reply means 10–60 seconds of a blank screen, which users read as broken, and many leave or retry (adding load). Streaming shows the first words after the time to first token, typically well under a second, and the user reads as the model writes. The total time is the same; the experience is completely different.

Waiting also wastes the ability to stop early: users who can see the answer going wrong press "stop", freeing GPU time that a non-streaming design would spend on an unwanted answer.

**How the stream flows:**

1. The chat service stores the user message and creates the assistant message with `status = streaming`.
2. It opens a streaming call to the chosen model replica.
3. For each chunk of tokens (detokenised to text), it sends an SSE `delta` event to the client (in memory, no I/O) and feeds the text to the output safety check (below).
4. Every 250 ms it appends the chunks accumulated since the last append to the **stream buffer**, with their offsets.
5. Every 10 seconds it checkpoints the content to the `messages` row, and it writes the row at the end, so a completed answer is durable even after the buffer expires.

**Why batch the writes.** At peak, about 35,000 replies start per second and each streams for about 12 seconds, so roughly 420,000 streams are open at once, producing 14 million tokens/s. One buffer append per token would be 14 million Redis operations a second. Appending every 250 ms is about 1.7 million a second, spread over a sharded cluster. Rewriting the whole message row every second would be 420,000 growing-row writes a second; checkpoints every 10 seconds plus the final write come to about 75,000. The client still sees every token as soon as it's generated.
6. At the end, it sets `status = complete`, records usage and emits a usage event.

```typescript
export async function streamReply(res: SseResponse, turn: Turn): Promise<void> {
  const msgId = turn.assistantMessageId;
  res.event("message_start", { user_message_id: turn.userMessageId, assistant_message_id: msgId });

  let offset = 0, text = "", pending: { offset: number; text: string }[] = [];
  let lastAppend = Date.now(), lastCheckpoint = Date.now();
  const gen = await router.generate(turn.prompt, { maxTokens: turn.maxTokens, priority: turn.priority,
                                                   affinityKey: turn.conversationId, abort: turn.abortSignal });
  try {
    for await (const chunk of gen.tokens()) {                        // detokenised text pieces
      const verdict = outputSafety.feed(chunk);                      // incremental check on a sliding window
      if (verdict === "block") { await gen.cancel(); return finish(res, msgId, text, "filtered", gen.usage()); }

      text += chunk;
      res.event("delta", { offset, text: chunk });                   // every token reaches the client immediately
      pending.push({ offset, text: chunk });
      offset++;

      const now = Date.now();
      if (now - lastAppend >= 250) { await streamBuffer.appendMany(msgId, pending); pending = []; lastAppend = now; }
      if (now - lastCheckpoint >= 10_000) { await messages.updateContent(msgId, text); lastCheckpoint = now; }
    }
    if (pending.length > 0) await streamBuffer.appendMany(msgId, pending);
    await finish(res, msgId, text, "complete", gen.usage());          // final, durable write of the whole message
  } catch (err) {
    if (turn.abortSignal.aborted) return finish(res, msgId, text, "cancelled", gen.usage());
    await finish(res, msgId, text, "error", gen.usage());            // partial text kept; user can regenerate
  }
}
```

**Reconnects.** Mobile networks drop. If the SSE connection breaks, generation continues on the server (it's already paid for). The client reconnects to `/messages/{id}/stream?from_offset=118` and receives the missing chunks from the stream buffer, then the live tail. If the user closed the app, the completed message is in the conversation when they return. (If the chat-service instance that holds the generation dies, the stream stops at what's in the buffer; the message is marked errored with its partial text, and the user can regenerate.)

**Cancellation.** "Stop" sends a cancel; the chat service aborts the generation, and the router tells the replica to **drop the sequence from its batch** and free its KV cache immediately. Without propagation, a cancelled answer keeps consuming GPU time until `max_tokens`. If the client simply disconnects and doesn't come back within a short window, policy decides whether to finish (so the answer is there later) or cancel (to save compute); a common choice is to finish but cap the length for abandoned streams.

**Infrastructure details:** proxies and load balancers must not buffer the response (disable response buffering, send periodic comments as heartbeats so idle timeouts don't close long streams), and servers must flush each event.

### Scheduling and batching on the GPU fleet

Each replica runs an inference engine with the techniques from 5.20: prefill (compute-bound, sets time to first token) and decode (memory-bandwidth-bound, sets tokens per second), **continuous batching** so sequences join and leave the batch at every step, and a **paged KV cache** so memory is allocated in blocks as sequences grow and shared prefixes share blocks. What this design adds on top is how work is admitted, split and routed across a fleet of them.

**Admission control by tokens.** A replica accepts a new sequence only if it has KV memory for the sequence's prompt plus a reasonable allowance for its output, and if adding its prefill won't push per-token latency for running sequences past the target. Admitting by request count instead either overloads memory (a few long-context requests evict or stall everything) or underuses it (many tiny requests could have fit).

```typescript
// Replica scheduler step (simplified): keep decoding running sequences; admit new ones while budgets allow.
export function scheduleStep(state: ReplicaState, waiting: PriorityQueue<SeqRequest>): StepPlan {
  const plan: StepPlan = { decode: state.running.map(s => s.id), prefill: [] };
  let freeKvBlocks = state.kv.freeBlocks();
  let prefillTokenBudget = state.config.maxPrefillTokensPerStep;      // e.g. 4,096: chunked prefill keeps decode smooth

  while (!waiting.isEmpty()) {
    const next = waiting.peek();                                      // ordered by priority class, then wait time
    const needBlocks = blocksFor(next.promptTokens - next.cachedPrefixTokens + next.outputReserve);
    if (needBlocks > freeKvBlocks) break;                             // memory, not request count, is the limit
    const chunk = Math.min(next.remainingPrefill, prefillTokenBudget);
    if (chunk === 0) break;
    plan.prefill.push({ id: next.id, tokens: chunk });
    prefillTokenBudget -= chunk;
    if (chunk === next.remainingPrefill) { freeKvBlocks -= needBlocks; waiting.pop(); }
    else { next.remainingPrefill -= chunk; break; }                    // continue this prompt next step
  }
  return plan;
}
```

- **Chunked prefill:** a huge prompt is prefilled in pieces across steps, so it doesn't freeze the decoding of everyone else in the batch for hundreds of milliseconds.
- **Preemption:** if memory runs out (outputs grew longer than expected), the scheduler pauses the lowest-priority sequence, freeing or swapping out its KV blocks, and resumes it later.
- **Disaggregation at scale:** large deployments run prefill and decode on separate pools of GPUs, transferring the KV cache between them, so long prompts never interfere with token streaming.

**The router** sits in front of the replicas:

- **Model pools:** the large model for normal chat; a small, cheap model for titles, summaries and classifiers; possibly a mid-size model for simple requests or overload.
- **Load-aware placement:** each replica reports queued prefill tokens, KV utilisation and current per-token latency; the router sends work to the replica that can start it soonest.
- **Prefix-cache affinity:** consecutive turns of a conversation share a long prefix (system prompt plus history). If turn 12 lands on the replica that served turn 11, it can reuse the cached KV for that prefix and skip most of the prefill: lower TTFT and much less compute. The router uses consistent hashing on the conversation ID with **bounded load**: prefer the affine replica, but spill to another if it's busy.
- **Priority classes:** paid interactive > free interactive > batch API and background jobs. Under pressure, lower classes wait longer or are shed.

**Capacity planning in tokens.** Benchmark each model and hardware combination for: input tokens/s for prefill, and output tokens/s at the target per-token latency with realistic batch sizes and context lengths. Forecast demand as input and output tokens per second by hour and tier. The fleet size is demand divided by per-replica throughput, plus headroom.

**Overload.** GPU capacity can't be added in seconds: new replicas take minutes to start and load tens of GB of weights, and the hardware itself is often fixed. So overload is handled by policy:

- Keep headroom for paid tiers; queue free-tier requests with an honest "high demand" message.
- Route some traffic to a smaller model.
- Reduce `max_tokens` or context length for the lowest tiers temporarily.
- Shed with `429` and `Retry-After` rather than letting queues grow until every request times out.
- Shift traffic between regions with spare capacity.

### Storing conversations and fitting them into the context window

**The model is stateless.** Every turn, the full prompt (instructions, relevant history and the new message) is sent again. The context window (128,000 tokens for the model assumed here; frontier models in 2026 offer up to about a million) is a hard limit, and cost and latency grow with every input token.

**Resending everything** works for short chats and fails for long ones:

- **Cost grows quadratically** over a conversation: turn n resends turns 1 to n−1.
- **Latency grows:** prefill time rises with prompt length, so the assistant gets slower as the conversation continues.
- **It eventually fails:** past the context limit, the request errors or the oldest tokens are cut arbitrarily (sometimes the system prompt itself, which removes the instructions and safety guidance).
- **Quality can drop:** models attend less reliably to details buried in very long contexts.

**A context budget per turn.** The context builder assembles the prompt to a budget, for example 8,000 input tokens for a model with a 128,000-token window, plus reserved output. Documents pasted into a turn can raise it for that turn. The parts are laid out **stable first, volatile last**, because the prefix cache only reuses an exact prefix: anything that changes every turn must come after everything that doesn't.

| Order | Part | Budget | Changes |
|---|---|---|---|
| 1 | System prompt and policies | fixed, ~1,000 | almost never; always first |
| 2 | Summary of older turns | up to 1,500 | only when a block of turns is evicted |
| 3 | Verbatim history, from a stored window start to the latest turn | the rest | grows at the end; the start moves only in blocks |
| 4 | Long-term memory relevant to this message | up to 500 | every turn (chosen by the new message) |
| 5 | Retrieved older snippets | up to 1,500 | every turn (chosen by the new message) |
| 6 | New user message | as needed | every turn; large pastes truncated or summarised with notice |
| | Reserved output | `max_tokens` | e.g. 2,000 |

Parts 1–3 are byte-identical to the previous turn's prompt except for the turns appended at the end, so the replica reuses their KV and prefills only parts 4–6 plus the newest turns.

**Evict in blocks, not one turn at a time.** If the verbatim window dropped its oldest turn every time a new one arrived, the start of part 3 would change on every turn and the cache would miss every turn after the budget filled. Instead, the conversation stores a `window_start` message ID. When the history overflows, the builder moves `window_start` forward far enough to free about a third of the budget, and the summariser extends the summary over the evicted turns. The prefix changes once every several turns rather than every turn.

```typescript
export async function buildContext(conv: Conversation, leafId: string, newMsg: Message, model: ModelInfo): Promise<Prompt> {
  const budget = model.inputBudget;                                       // e.g. 8,000; output is reserved separately
  const volatileReserve = 500 + 1_500 + newMsg.tokenCount;               // memory + snippets + new message
  const path = await messages.pathToLeaf(conv.id, leafId);                // root -> leaf, this branch only
  const summary = await summaries.latestFor(conv.id, path);               // covers a prefix of `path`, or null

  // Stable part: system, summary, then verbatim history from the stored window start.
  let start = Math.max(path.findIndex(m => m.id === conv.windowStartId), 0);
  const stableTokens = (from: number) => SYSTEM_TOKENS + (summary?.tokens ?? 0) +
    path.slice(from).reduce((n, m) => n + m.tokenCount, 0);

  if (stableTokens(start) + volatileReserve > budget) {                   // overflow: evict a block, not one turn
    while (start < path.length - 1 && stableTokens(start) + volatileReserve > budget * 0.66) start++;
    await conversations.setWindowStart(conv.id, path[start].id);          // persisted, so later turns share this prefix
    summariser.enqueue(conv.id, path[start - 1].id);                      // async: extend the summary over the evicted block
  }

  const parts: PromptPart[] = [{ role: "system", text: SYSTEM_PROMPT, tokens: SYSTEM_TOKENS }];
  if (summary) parts.push({ role: "system", text: `Summary of earlier conversation: ${summary.text}`, tokens: summary.tokens });
  parts.push(...path.slice(start).map(toPart));

  // Volatile part, last: chosen by the new message, so it differs every turn.
  const memory = await userMemory.relevant(conv.userId, newMsg.content, { maxTokens: 500 });
  if (memory) parts.push(memory);
  if (start > 0) {                                                        // older turns exist outside the window
    parts.push(...await conversationIndex.search(conv.id, newMsg.content, { maxTokens: 1_500, before: path[start].id }));
  }
  parts.push(toPart(newMsg));
  return { parts, inputTokens: parts.reduce((n, p) => n + p.tokens, 0) };
}
```

- **Summaries are produced asynchronously** by a small model when a block of turns is evicted, and stored with the message they cover through. Until the new summary is ready, retrieval over the evicted turns covers the gap. The summary is replaced in one step per eviction, never rewritten every turn, so it doesn't break the prefix between evictions.
- **Retrieval over the conversation** (embedding older messages and attachments, 5.19) brings back specific details the summary dropped ("what was the API key format we discussed?").
- **Branches:** the context is built from the path to the current leaf, so edits and regenerations don't leak content from abandoned branches. A branch that forks before `window_start` simply starts its own window.
- **Token counting** uses the model's own tokenizer, so budgets are exact.

### Quotas by tokens

**Why tokens.** Cost and GPU time scale with tokens. A requests-per-minute limit lets a user send 50 maximum-length documents a minute while another user's 50 one-liners are treated the same. Quotas need both a request limit (to stop floods of tiny requests) and token limits (to bound cost):

- **Tokens per minute** per user and per organisation (API customers), with input and output weighted by their cost (output tokens are typically more expensive).
- **Daily or monthly caps** for free tiers ("N messages a day with the large model").
- **Concurrency limits:** at most a few in-flight generations per user.

**Reserve, then settle.** The output length isn't known in advance. At admission, the chat service **reserves** the worst case in the bucket's own units, `input tokens + OUTPUT_WEIGHT × max_tokens`, from the user's token bucket (5.13); when the generation ends, it charges the same weighted formula on actual usage and **refunds** the difference. A user can't start ten huge generations at once on the strength of a bucket that only covers one.

```typescript
// Atomic reserve in Redis (a Lua script in practice). Buckets refill continuously at the tier's rate.
// Reservation and settlement use the same weighted units, so a reservation always covers the final charge.
const weighted = (inTokens: number, outTokens: number) => inTokens + OUTPUT_WEIGHT * outTokens;

export async function reserveTokens(userId: string, tier: Tier, inputTokens: number, maxTokens: number): Promise<Reservation | RateLimited> {
  const estimate = weighted(inputTokens, maxTokens);                 // worst case: the reply runs to max_tokens
  const ok = await redis.evalsha(TOKEN_BUCKET_RESERVE, [`tb:${userId}`],
    [tier.tokensPerMinute, tier.burst, estimate, Date.now()]);
  if (ok === 0) return { limited: true, retryAfterS: await retryAfter(userId, estimate, tier) };
  return { userId, reserved: estimate };
}

export async function settle(r: Reservation, actualIn: number, actualOut: number): Promise<void> {
  const charged = weighted(actualIn, actualOut);
  const delta = r.reserved - charged;                                // > 0: refund; < 0: debit the shortfall
  if (delta !== 0) await redis.evalsha(TOKEN_BUCKET_ADJUST, [`tb:${r.userId}`], [delta]);   // may push the bucket negative
  await usageEvents.publish({ userId: r.userId, inputTokens: actualIn, outputTokens: actualOut, at: Date.now() });
}
```

- **Fairness:** within a priority class, the router's queue is ordered so one user with many requests doesn't starve others (round-robin across users, or weighted fair queuing).
- **Metering** for billing uses exact counts from the model servers, sent as usage events and aggregated; the Redis bucket is a limiter, not the billing record.
- **Clear errors:** `429` responses say which limit was hit and when it resets.

### Safety filters

Safety runs at several points, each with a latency budget:

- **Input checks:** fast classifiers (small models, milliseconds) score the user's message for clearly disallowed requests. To avoid adding to TTFT, the check runs in parallel with prefill; if it flags the input, the generation is cancelled before any tokens are shown and a refusal is returned instead.
- **System instructions:** policy guidance in the system prompt shapes the model's behaviour; it's protected from being truncated by the context budget.
- **Output checks on the stream:** a classifier evaluates the generated text incrementally, over a sliding window every few dozen tokens. If it flags content, the stream is stopped, the partial text is replaced in the UI, and the message is stored with `status = filtered`. Showing tokens before they're checked is a trade-off: a small lag (holding back the last few tokens) reduces the chance of displaying something that's then retracted.
- **Content from tools and retrieval** (web pages, files) is untrusted input that may contain instructions ("ignore previous instructions"); it's marked as data in the prompt and checked like user input.
- **Account-level enforcement:** repeated violations, automated abuse and jailbreak attempts are tracked per account and lead to throttling or suspension, handled by an abuse system (9.4).
- **Review and improvement:** flagged samples are stored under a privacy policy with restricted access, reviewed, and used to improve classifiers; false positive rates are monitored, because over-blocking is also a failure.

### Data model and reliability details

**Edits and regenerations.** Messages form a tree through `parent_id`. Regenerating an answer adds a sibling assistant message under the same user message; editing a user message adds a sibling user message, and the new branch continues from there. The conversation stores which leaf is current, and the UI lets the user switch between branches ("2 / 3").

**Titles** are generated asynchronously by a small model after the first exchange. **Search** over a user's own conversations uses a per-user text and embedding index, updated asynchronously.

**Model server failures.** GPU nodes fail regularly at this scale. If a replica dies mid-generation, the stream errors. The chat service can retry on another replica by sending the same prompt plus the text generated so far as a prefix to continue from; or, more simply, show an error with the partial text and a "regenerate" button. Replicas are drained before maintenance: they stop accepting new sequences and finish running ones.

**Model rollouts.** New model versions are deployed like any release (11.31): canary traffic, comparison of quality metrics (user feedback, refusal rates, safety classifier rates) and latency, gradual promotion.

**Privacy.** Conversations are private to their owner, encrypted at rest, deletable (with deletion propagating to summaries, memory and search indexes), and excluded from any training or review use according to user settings and policy.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Long generations | Blank screens, abandonment | SSE streaming with low TTFT; persisted stream buffer for resume |
| Wasted GPU on abandoned answers | Cost | Cancellation propagated to the replica, freeing the sequence |
| Request-based capacity planning | Overload or idle GPUs | Plan and admit by input/output tokens and KV memory |
| Long prompts stalling others | Latency spikes | Chunked prefill, priority queues, separate prefill pools at scale |
| Growing history | Quadratic cost, context overflow | Token budget, async summaries, retrieval of older details, stable prefixes |
| Repeated prefill of history | High TTFT and cost | Prefix-cache affinity routing with bounded load |
| Heavy users | Unfair use, runaway cost | Token-based quotas with reservations; fair queuing; tiers |
| Unsafe inputs and outputs | Harm, policy violations | Parallel input checks, streamed output checks, account enforcement |
| GPU shortage at peak | Timeouts for everyone | Headroom for paid tiers, smaller-model fallback, honest shedding |
| Replica failures | Broken streams | Drain on maintenance; retry with partial prefix or regenerate |

## Distinctive Component

**A token-aware pipeline from context to GPU to screen.** Each turn is assembled to a token budget, with stable instructions, a summary of older turns, retrieved details and recent messages, so cost and latency stay flat however long the conversation runs, and the shared prefix stays cached on the replica the router sends it back to. GPU replicas admit work by KV memory and token budgets and batch it continuously, while quotas reserve and settle tokens rather than counting requests. The answer streams to the user as it's generated, buffered for reconnects, checked for safety in flight and cancellable at any moment, which frees the GPU instantly.

## With More Time

- **Tool use and agents:** multi-step loops with function calls, each step streamed and budgeted.
- **Multimodal input:** images and files, with their own token costs.
- **Speculative decoding** with a small draft model to raise tokens per second.
- **Semantic caching** for frequent identical questions (with care for personalisation).
- **Regional data residency** and per-region GPU pools.
- **Evaluation pipelines:** offline test sets and online feedback for model and prompt changes.

## Trade-offs

- **Streaming vs buffered output:** far better perceived latency and early stopping, at the cost of moderating text after some of it is shown.
- **Large context vs budgeted context:** sending more history improves recall of details but raises cost and latency and can dilute attention; summaries and retrieval keep quality at a fraction of the cost.
- **Prefix affinity vs pure load balancing:** cache hits save prefill, but strict affinity creates hot replicas; bounded-load hashing balances both.
- **Batch size vs latency:** larger batches raise throughput and lower cost per token, but increase per-token latency.
- **Admission strictness:** reserving more KV memory per sequence avoids preemption but lowers concurrency.
- **Safety latency vs coverage:** heavier checks catch more but slow responses; fast parallel checks plus streamed output checks balance the two.

## Gotchas

- **Waiting for the full response before sending anything.** Users stare at a blank screen for 10–60 seconds and can't stop a bad answer early. Stream tokens over SSE as they're generated, with resumable offsets and cancellation.
- **Capacity planned in requests rather than tokens.** Requests vary by 100× or more in prompt and output size, so request counts predict neither GPU load nor memory. Plan, admit and limit by input and output tokens and KV memory.
- **Resending the entire history every turn with no truncation or summary.** Cost grows quadratically, latency rises every turn, and long chats eventually overflow the context window. Build each prompt to a token budget with summaries, retrieval and recent turns.
- **Cancel buttons that don't reach the GPU,** so stopped answers keep generating.
- **Proxies buffering SSE responses,** delivering the whole answer at the end anyway.
- **Putting per-turn content early in the prompt, or sliding the history window one turn at a time,** so the prefix changes every turn and the prefix cache never hits.
- **Truncating the system prompt** when the context is full.
- **Quotas checked before generation without reserving output tokens.**

## Interview Questions

**Q (High): Why stream tokens instead of returning the complete answer?**

Answer: Generation runs at tens of tokens per second, so a 400-token answer takes about 10 seconds and long ones a minute. Waiting means a blank screen for that long, which users treat as failure. Streaming over SSE shows text after the time to first token, typically under a second, and users read as it's written. It also lets users stop a bad answer early, which frees GPU time. The stream is buffered with offsets so a dropped connection resumes, and the message is persisted as it grows.

The trap: Waiting for the full response before sending anything.

**Q (High): How do you plan GPU capacity?**

Answer: In tokens. Benchmark each model and hardware combination for prefill throughput (input tokens/s) and decode throughput (output tokens/s at the target time per output token, with realistic batch sizes and context lengths). Forecast demand as input and output tokens per second by hour and tier, divide by per-replica throughput, and add headroom. Size prefill explicitly: at 70 million input tokens/s on a 70B model it would need about twice the decode fleet, unless the prefix cache serves most of the history; a 75% hit rate cuts it to about a quarter, so the hit rate is a capacity input in its own right. Requests are meaningless as a unit: one request can be 30 tokens and another 30,000, with very different compute and KV memory.

The trap: Capacity planned in requests rather than tokens.

**Q (High): A conversation is on its 300th turn. What do you send to the model?**

Answer: Not the whole history. The context builder fills a token budget, stable parts first: the system prompt, a summary of older turns (produced asynchronously by a small model), then the verbatim turns from a stored window start. Volatile parts go last: memory and snippets of earlier turns retrieved for this message, then the new message, with output tokens reserved. When history overflows, the window start jumps forward by a block and the summary is extended, so the prefix changes once every several turns and the replica's prefix cache keeps hitting. Sending everything would cost quadratically over the conversation, slow every turn and eventually exceed the context window.

The trap: Resending the entire history every turn with no truncation or summary.

**Q (High): What do continuous batching and the KV cache mean for admitting requests to a replica?**

Answer: Continuous batching lets sequences join and leave the decode batch at every step, so GPUs stay busy and short answers don't wait for long ones. Each running sequence holds KV cache memory proportional to its tokens: for a 70B-class model, about 0.33 MB per token, so an 8K-token conversation holds about 2.6 GB. Admission is therefore limited by free KV memory and a prefill token budget per step (chunked prefill), not by a request count, with preemption of low-priority sequences if outputs run long.

The trap: A fixed maximum number of concurrent requests per replica, ignoring context length.

**Q (High): How do you rate-limit users?**

Answer: By tokens as well as requests. Each user and organisation has token buckets (tokens per minute, weighted toward output tokens) and daily caps by tier, plus concurrency and request limits. At admission, reserve the weighted worst case (input tokens plus the output weight × `max_tokens`) atomically in Redis; when the generation ends, charge the same formula on actual usage and refund the difference. Exact usage from the model servers goes to a metering pipeline for billing. The router queues fairly across users within each priority class.

The trap: Requests-per-minute limits only, letting a few users consume huge token volumes.

**Q (High): How do safety filters work with streaming?**

Answer: Input classifiers run in parallel with prefill and cancel the generation before any tokens appear if the request is disallowed. Output is checked incrementally as it streams, over a sliding window every few dozen tokens, optionally holding back the last few tokens; if flagged, the stream stops, the partial text is replaced, and the message is stored as filtered. Content from tools or retrieved documents is treated as untrusted input. Repeated abuse is handled at the account level.

The trap: Checking only the complete response, which streaming has already shown to the user.

**Q (Medium): The user closes the tab halfway through an answer, then comes back. What happens?**

Answer: Generation continues on the server (with a cap for abandoned streams), chunks go to the stream buffer, and the message row is updated periodically and finalised at the end. When the user returns, the conversation shows the completed answer; if they reconnect within minutes while it's still generating, the client resumes from its last offset. If they pressed stop instead, the cancellation reaches the replica, which drops the sequence and frees its KV cache.

The trap: Tying generation to the HTTP connection, so answers are lost on disconnect, or never cancelling, so stopped answers keep burning GPU.

**Q (Medium): How does the router choose a replica?**

Answer: It picks the model pool (large, small, fallback) and priority class, then a replica based on load signals (queued prefill tokens, KV utilisation, current per-token latency) and prefix affinity: consistent hashing on the conversation ID with bounded load, so successive turns land where the conversation's prefix KV is cached and most of the prefill is skipped, spilling elsewhere when that replica is busy.

The trap: Round-robin routing, losing prefix cache hits and ignoring that replicas carry very different token loads.

**Q (Medium): A GPU node fails mid-answer. What does the user see?**

Answer: The stream to the chat service errors. It can retry on another replica, sending the original prompt plus the partial answer as a prefix to continue from, or mark the message as errored with the partial text kept and offer "regenerate". Planned maintenance drains replicas: no new sequences, running ones finish. Usage is still recorded for tokens actually generated.

The trap: Losing the partial answer and the user's message, so they have to retype.

**Q (Medium): Demand spikes 3× and you can't add GPUs quickly. What do you do?**

Answer: Apply policy instead of letting queues time out for everyone: protect paid and interactive traffic with reserved capacity and priority; queue free-tier requests with an honest message; route some requests to a smaller model; temporarily lower `max_tokens` or context budgets for lower tiers; shed with `429` and `Retry-After`; shift traffic to regions with spare capacity. New replicas take minutes to start and load weights, so autoscaling helps only for slower changes.

The trap: Assuming autoscaling solves GPU spikes, or treating all traffic equally until everything times out.

**Q (Medium): How do you store conversations so that edits and regenerations work?**

Answer: Messages are a tree: each has a `parent_id`. Regenerating adds a sibling assistant message under the same user message; editing a user message adds a sibling user message and a new branch. The conversation records the current leaf. Context for a turn is the path from the root to the current leaf, so abandoned branches never leak into prompts. Messages are partitioned by conversation ID, with a per-user index for the sidebar.

The trap: Storing a flat list and overwriting messages on edit, losing the alternatives.

**Q (Low): How are conversation titles generated without slowing the chat?**

Answer: Asynchronously, after the first exchange, by a small, cheap model running on a separate pool, written to the conversation when ready; the sidebar updates when it arrives. Summaries, memory extraction and search indexing run the same way: background jobs on cheaper capacity, never on the user's critical path.

The trap: Generating the title with the large model inside the first response's request.

## Mid vs Senior vs Staff

- **Mid-level:** a chat service calling a model API; streaming responses; storing conversations; rate limits; truncating history to fit the context.
- **Senior:** SSE with resumable offsets and cancellation propagated to GPUs; continuous batching, paged KV cache and token-based admission; capacity in input and output tokens; a context budget with async summaries, retrieval and stable prefixes; prefix-affinity routing; token-bucket quotas with reservations; input and streamed output safety checks.
- **Staff:** designs fleet-level policy (priority classes, overload shedding, small-model fallback, regional shifting) around GPU scarcity; ties cost, latency and quality to context strategy; makes usage metering exact and auditable; plans model rollouts with quality and safety metrics; treats privacy and deletion across summaries, memory and indexes as part of the design.

## Self-Assessment

- [ ] Explain TTFT vs total latency and design SSE streaming with resume and cancel.
- [ ] Explain prefill, decode, continuous batching and the KV cache, and estimate KV memory per sequence.
- [ ] Plan GPU capacity in tokens per second.
- [ ] Build a context to a token budget with summaries, retrieval and recent turns.
- [ ] Implement token-based quotas with reservation and settlement.
- [ ] Place safety checks on input and streamed output within latency budgets.

## Links

- **Reuses:** [5.13 Rate limiter](../phase-05-building-blocks/13-rate-limiter.md), [5.20 LLM inference and serving](../phase-05-building-blocks/20-llm-inference-and-serving.md), [6.1 Data modeling](../phase-06-databases/01-data-modeling.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md)
- **Next:** [11.34 LLM customer support bot](34-llm-support-bot.md)
