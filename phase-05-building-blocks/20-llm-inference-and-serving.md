# 5.20 LLM inference and serving

## Quick Reference

| | |
|---|---|
| Two phases | Prefill processes the whole prompt in parallel (compute-bound, sets time to first token, TTFT); decode generates one token at a time (memory-bandwidth-bound at typical batch sizes, sets time per output token, TPOT) |
| Throughput lever | Continuous batching: many requests share each decode step, joining and leaving the batch every step |
| Memory limit | Model weights plus the KV cache, which grows with context length × concurrent requests |
| Capacity unit | Tokens per second (input and output separately); sizing GPUs and quotas by requests per second is the biggest trap |
| Cost and quotas | Priced and limited per token; route easy requests to small models; reuse cached prompt prefixes |

## What Is This?

Serving a large language model means running it on GPUs (or other accelerators) behind an API, so that applications can send a prompt and receive generated text, ideally streamed back as it's produced. Whether you call a hosted API or run open-weight models on your own GPUs, the serving system has unusual properties compared with an ordinary web service: each request does work proportional to its length rather than a fixed amount, the hardware is extremely expensive and memory-limited, and a response can take tens of seconds to complete.

This page covers what drives latency, throughput, memory and cost, so you can design and size an LLM-backed product. It applies to designs like a chat assistant (11.33) and RAG-based bots (5.19).

## Why Does It Exist?

A typical API request takes milliseconds of CPU; an LLM request can occupy a slice of an expensive GPU for seconds. GPU capacity is scarce and costly, so how many requests share each GPU decides both cost and whether the service can keep up. And the usual intuitions break: a "request" might be 50 tokens or 100,000 tokens in and 10 or 4,000 tokens out, a thousand-fold difference in work, so counting requests says little about load. Interactive users also notice latency differently: they care when the first words appear and whether the text then flows smoothly, more than when the last word arrives.

**Check yourself:** Two requests arrive: one with a 200-token prompt asking for a one-line answer, one with a 50,000-token document asking for a 2,000-token summary. Roughly how different is the work, and which phase dominates each?

## How It Works

### Prefill and decode

Generating text happens in two phases:

1. **Prefill:** the model processes all the prompt's tokens at once, in parallel, computing for each layer the attention keys and values (the **KV cache**) for every prompt token, and produces the first output token. Lots of parallel computation: it's **compute-bound**, and its duration grows with prompt length. It determines **time to first token (TTFT)**.
2. **Decode:** the model then generates output tokens one at a time. Each step processes only the newest token, attending to the cached keys and values of all previous tokens, and appends its own to the cache. Each step must read all of the model's weights from GPU memory to compute very little, so at small and moderate batch sizes decode is **memory-bandwidth-bound** (very large batches eventually make it compute-bound). It determines **time per output token (TPOT)**, or equivalently tokens per second per request.

```mermaid
sequenceDiagram
  participant U as User
  participant S as Serving engine
  participant G as GPU
  U->>S: prompt (3,000 tokens)
  S->>G: prefill: all 3,000 tokens in parallel
  G-->>S: KV cache for 3,000 tokens + first token
  S-->>U: first token (TTFT ~ 300 ms)
  loop each output token
    S->>G: decode step: 1 token, read weights + KV cache
    G-->>S: next token
    S-->>U: stream token (~20-50 ms apart)
  end
```

End-to-end latency ≈ TTFT + (output tokens × TPOT). So a long answer takes long mostly because of decode: 1,000 output tokens at 30 ms each is 30 seconds, whatever the prompt length.

Output tokens are more expensive than input tokens for this reason, and APIs price them several times higher.

### Continuous batching

Because decode is limited by reading weights from memory, a GPU decoding one request at a time wastes most of its compute: reading 140 GB of weights to produce one token. Decoding a batch of 64 requests reads the weights once per step and produces 64 tokens, so throughput rises almost linearly with batch size until compute or memory runs out.

Naive (static) batching groups requests, runs them together until all finish, then starts the next group: short requests wait for the longest one in their batch, and new arrivals wait for the whole batch. **Continuous batching** (iteration-level scheduling) re-forms the batch at every decode step: finished requests leave immediately and new ones join, with their prefill scheduled in between or alongside decode steps. GPU utilization and throughput increase several-fold, and short requests aren't held hostage by long ones. Serving engines such as vLLM, TensorRT-LLM, SGLang and Hugging Face TGI all do this.

Batching trades per-request speed for throughput: bigger batches mean each decode step takes slightly longer, so TPOT rises. Engines cap batch size or target a TPOT to keep interactive latency acceptable, and a long prefill inserted into the batch can stall everyone's decode briefly, which is why engines split long prefills into chunks.

### Making decode faster

Batching raises throughput but not one request's speed. Techniques that do:

- **Tensor parallelism:** split each layer's weight matrices across the GPUs of one replica (2, 4 or 8, linked by a fast interconnect such as NVLink), so each GPU reads only its slice per step; the replica gets more memory bandwidth and memory, at the cost of communication between GPUs every layer. This is what "a replica of 4 GPUs" means.
- **Quantization:** 8-bit or 4-bit weights halve or quarter the bytes read per decode step, so steps get faster and more memory is left for the KV cache, usually with a small quality loss that must be measured.
- **Speculative decoding:** a small draft model (or extra prediction heads) proposes several next tokens cheaply, and the large model checks all of them in one forward pass, which costs about the same as generating one token because decode is bandwidth-bound. Accepted tokens are kept and the first wrong one is replaced, so output is the same as the large model alone; when most guesses are accepted, TPOT drops by roughly 2–3x.
- **Disaggregated prefill and decode:** run the two phases on separate GPU pools, moving the KV cache between them, so long prefills don't stall other requests' decode and each pool can be sized and tuned for its phase.

### KV cache memory

For each token in a request's context (prompt plus output so far), the model stores keys and values for every layer. Per token:

```
KV bytes per token = 2 (K and V) × layers × KV heads × head dimension × bytes per value
```

For a 70-billion-parameter model like Llama 3 70B (80 layers, 8 KV heads with grouped-query attention, head dimension 128, 16-bit values): 2 × 80 × 8 × 128 × 2 ≈ 320 KB per token. So:

- a 4,000-token conversation holds about 1.3 GB of KV cache;
- a 128,000-token context holds about 42 GB, more than half an 80 GB GPU, for one request;
- 64 concurrent requests averaging 8,000 tokens need about 168 GB of KV cache, on top of about 140 GB of weights in 16-bit precision.

GPU memory therefore caps **concurrency**: free memory after weights ÷ KV cache per request = how many requests fit in the batch. Long contexts shrink the batch, which shrinks throughput, which raises cost per token. Techniques to stretch it: **paged KV cache** (PagedAttention, in vLLM) stores the cache in fixed-size blocks instead of contiguous per-request buffers, removing fragmentation and enabling sharing; quantizing the KV cache (8-bit or lower); grouped-query attention in the model architecture; evicting or offloading caches of idle sessions to CPU memory; and limiting maximum context length per tier of service.

### Prompt caching

Many requests share a long prefix: the same system prompt, tool definitions, a document a user asks several questions about, or the earlier turns of a chat. Recomputing the prefill for that prefix every time wastes compute and adds TTFT. **Prefix (prompt) caching** keeps the KV cache for common prefixes and reuses it when a new request starts with the same tokens, so only the new suffix needs prefill. Engines do it automatically (vLLM's automatic prefix caching, SGLang's radix tree), and hosted APIs offer it with a large discount on cached input tokens and lower latency.

To benefit: put stable content first (instructions, tool definitions, reference documents) and variable content last (the user's question); keep the prefix byte-for-byte identical across requests (a context window that slides one turn at a time changes the start of the prompt on every request, so trim old content in large blocks instead); and, when self-hosting, route requests with the same prefix to the same replica so its cache is warm (prefix-aware routing).

### Streaming responses

Since decode produces tokens one at a time over seconds, send them as they're generated rather than waiting for the end. Users see the first words after the TTFT, and the perceived wait drops from 20 seconds to under one. The usual transport is server-sent events (SSE) over HTTP, or WebSockets for bidirectional sessions (8.3). Things to design for:

- Every layer must stream: load balancers, gateways and proxies must not buffer the response, and idle timeouts must be longer than generations.
- **Cancellation:** if the user stops or closes the page, propagate it to the engine so the GPU stops generating tokens nobody will read.
- **Mid-stream failures:** a replica can fail after half an answer was sent; the client needs to detect it and retry or show the partial result.
- **Post-processing** (safety filters, citation checks) on partial output has to work incrementally, or buffer slightly.

### Routing between small and large models

Many requests don't need the largest model: classification, extraction, short factual answers, routine rewrites. A small model is typically several to tens of times cheaper and faster per token. A **router** sends each request to the cheapest model likely to handle it, by task type, a lightweight classifier, rules (prompt length, customer tier), or escalation (try the small model, and fall back to a large one if confidence is low or validation fails). Done well, it cuts cost substantially without hurting quality, but it needs evaluation to confirm the small model's quality on the routed traffic.

Routing also matters across replicas and providers: send requests to replicas with free KV cache capacity and matching cached prefixes, separate long-context traffic onto replicas configured for it, and fail over between providers or regions when one is saturated.

### GPU capacity planning

Plan in tokens:

1. **Demand:** peak requests per second × average input tokens and output tokens per request. Treat input (prefill) and output (decode) tokens separately, since they cost differently.
2. **Supply per replica:** benchmark your model on your hardware and serving engine at your context lengths and latency targets: how many output tokens per second can one replica produce across its batch while keeping p99 TPOT and TTFT within target, and how many prompt tokens per second can it prefill?
3. **Memory check:** weights + KV cache for the target concurrency at your typical context lengths must fit (with headroom); if not, concurrency (and throughput) is lower than compute alone suggests.
4. **Replicas:** demand ÷ supply per replica, plus headroom for peaks and failures. Weights for a 70B model in 16-bit precision (~140 GB) don't fit on one 80 GB GPU, and two leave only about 20 GB for KV cache, so a 16-bit replica is usually 4 GPUs; 8-bit or 4-bit quantization halves or quarters the weights.

Example: 50 requests per second at peak, averaging 2,000 input and 500 output tokens: 100,000 input tokens per second and 25,000 output tokens per second. If one replica sustains 2,500 output tokens per second across its batch within latency targets and keeps up with the corresponding prefill, you need about 10 replicas at peak, plus headroom: perhaps 13. Check memory: 2,500 tokens per second at about 30 ms per token is about 75 concurrent streams, each holding about 2,250 tokens of context on average, so 75 × 2,250 × 320 KB ≈ 55 GB of KV cache. With 140 GB of 16-bit weights that's about 195 GB, so each replica needs 4 × 80 GB GPUs (or 2 with 8-bit weights). The same 50 requests per second with 200-token outputs would need less than half the decode capacity, but the same 100,000 prompt tokens per second of prefill, so the saving is smaller than the output ratio suggests.

GPUs take minutes to start and load weights, and are often scarce, so autoscaling reacts slowly: keep warm headroom, queue briefly with admission control rather than failing (8.7), and scale on token throughput or queue depth, not CPU.

### Token-based quotas and rate limiting

Because a single request can cost a thousand times another, limits must count tokens (5.13):

- **Tokens per minute** per user, API key or tenant, using a token bucket whose tokens are LLM tokens. Reserve the estimate up front (input tokens plus the requested maximum output) and refund the difference when the request finishes.
- **Concurrent requests** per client, since long generations hold GPU memory for their whole duration.
- **Requests per minute** as a guard against floods of tiny calls.
- **Context and output caps** per plan (`max_tokens`), which bound the worst-case cost of any single request.
- **Priority classes:** interactive users ahead of batch jobs; batch work can use cheaper, off-peak or asynchronous processing.

### Cost per request

```
cost ≈ input tokens × input price + output tokens × output price − cached-prefix discount
```

On self-hosted GPUs: cost per token = GPU cost per hour ÷ tokens per hour actually served, so utilization (batch size) dominates. Ways to reduce it: shorter prompts (trim retrieved context, summarize history), prompt caching for shared prefixes, capping output length, routing to smaller models, quantized models on self-hosted GPUs, batching offline work, and caching complete responses for repeated identical requests where appropriate. A RAG system's retrieved context often makes input tokens the largest cost, which is another reason reranking down to a few good chunks pays off (5.19).

**Check yourself:** A chat product doubles its maximum context from 32K to 128K tokens. What happens to GPU memory per long conversation, to batch size, and to cost per token, if hardware stays the same?

## Trade-offs

- **Latency vs throughput:** larger batches raise tokens per second per GPU and lower cost, but raise each request's TPOT; interactive traffic needs smaller batches or dedicated capacity, batch traffic can run with large ones.
- **Context length vs concurrency:** supporting long contexts uses KV cache memory that would otherwise hold more concurrent requests.
- **Hosted API vs self-hosting:** hosted APIs need no GPU operations, scale instantly within quota and provide the strongest models, priced per token; self-hosting open-weight models gives control over data, latency and cost at high, steady volume, at the cost of capacity planning, scarce GPUs and running the serving stack.
- **Large vs small models:** quality against cost and latency; routing gets much of both, if you can measure quality per route.
- **Quantization:** 8-bit or 4-bit weights cut memory and raise throughput, usually with a small quality loss that must be measured on your tasks.

## Numbers to Know

- KV cache for a 70B model with grouped-query attention: about 320 KB per token in 16-bit; about 42 GB for a 128K-token context.
- Weights: about 2 bytes per parameter in 16-bit (70B ≈ 140 GB), about 1 byte in 8-bit, about 0.5 bytes in 4-bit; a 16-bit 70B replica is typically 4 × 80 GB GPUs.
- Speculative decoding: commonly 2–3x lower time per output token when the draft model's guesses are mostly accepted.
- Typical interactive targets: TTFT under about 0.5–1 s; 20–100 output tokens per second per request.
- Continuous batching: often several times the throughput of static batching on the same hardware.
- Hosted pricing patterns: output tokens commonly cost several times input tokens; cached input tokens are heavily discounted.
- A rough English token is about 0.75 words, or about 4 characters.

## Gotchas

- Sizing GPUs by requests per second instead of tokens: request sizes vary by orders of magnitude, so a fleet sized for "50 requests per second" can be badly over- or under-provisioned. Size on input and output tokens per second at your latency targets, from a benchmark.
- Ignoring KV cache memory for long contexts: each concurrent request needs KV cache proportional to its context length, so long contexts shrink the batch and collapse throughput, or cause out-of-memory failures. Budget memory per request, use paged KV caches, and cap or tier context lengths.
- Rate limiting by request count when cost is per token: one client sending long prompts with long outputs can consume most of the capacity while staying within a requests-per-minute limit. Limit tokens per minute and concurrent requests.
- Not streaming, so users stare at a blank screen for the whole generation.
- Not propagating cancellation, so GPUs keep generating for users who left.
- Putting variable content at the start of the prompt, which defeats prefix caching.

**Check yourself:** Your API limit is 60 requests per minute per key. One customer starts sending 100K-token documents for summarization at 50 requests per minute. What happens to other customers, and what limits would have prevented it?

## Interview Questions

**Q (High): How would you estimate the GPUs needed to serve a chat product?**

Answer: In tokens, not requests. Estimate peak requests per second and the distribution of input and output tokens per request (for chat, conversation history grows the input over a session). That gives input tokens per second to prefill and output tokens per second to decode. Benchmark one replica of the chosen model, on the chosen GPUs and serving engine, with continuous batching at realistic context lengths, to find the output tokens per second it sustains while meeting the p99 TTFT and TPOT targets. Check memory: weights plus KV cache at the target concurrency must fit. Replicas = peak demand ÷ per-replica capacity, plus headroom for failures and slow scale-up. Then validate with a load test replaying realistic request mixes.

The trap: sizing GPUs by requests per second instead of tokens. Two products with the same request rate can differ tenfold in GPU needs because of prompt and output lengths.

**Q (High): Your service supports 128K-token contexts. Throughput falls sharply when users paste long documents. Why?**

Answer: KV cache memory. Each token in a request's context needs keys and values for every layer, around 320 KB per token for a 70B model, so a single 128K-token request holds over 40 GB. GPU memory left after the weights is shared among the batch, so a few long requests leave room for only a handful of others: batch size drops, decode steps serve fewer requests, and tokens per second per GPU fall. Mitigations: paged KV cache to avoid fragmentation, KV cache quantization, prefix caching so repeated documents aren't re-prefilled, routing long-context requests to replicas sized for them, charging or limiting long contexts separately, and trimming context (retrieve relevant parts instead of pasting everything).

The trap: ignoring KV cache memory for long contexts, and planning capacity as though every request used the same memory.

**Q (High): How should an LLM API rate-limit its customers?**

Answer: On the resource that's actually scarce: tokens and concurrency. Use a token bucket of LLM tokens per minute per key or tenant, reserving the request's input tokens plus its maximum output tokens when it starts and refunding the unused part when it finishes; a cap on concurrent in-flight requests per customer, since long generations hold GPU memory; a requests-per-minute limit only as a guard against floods of tiny calls; and per-plan caps on context and output length. Return 429 with `Retry-After` and quota headers. Separate interactive and batch priorities so batch jobs don't starve interactive users.

The trap: rate limiting by request count when cost is per token. A customer within a request limit can still consume most of the fleet with long prompts and outputs.

**Q (Medium): What's the difference between prefill and decode, and how does each affect what users experience?**

Answer: Prefill processes the whole prompt in parallel to build the KV cache and produce the first token; it's compute-bound and grows with prompt length, so it sets time to first token. Decode generates each further token one at a time, reading all model weights per step; it's memory-bandwidth-bound and sets the gap between tokens. Users feel TTFT as "how long until it starts" and TPOT as "how fast the text flows". Long prompts (big RAG contexts, long chat histories) hurt TTFT; long answers hurt total time. Prompt caching cuts prefill for shared prefixes; batching and smaller or quantized models speed up decode.

The trap: quoting a single "latency" number for an LLM call. Total time depends mostly on output length, and the two phases are improved by different techniques.

**Q (Medium): What is continuous batching, and why does it matter so much?**

Answer: Decode is limited by reading the model's weights from GPU memory at each step, so processing one request at a time leaves the GPU's compute mostly idle; batching many requests reuses each weight read for all of them. Static batching waits until every request in a batch finishes before starting new ones, so short requests wait for long ones and slots sit empty. Continuous batching re-forms the batch at every decode step: finished requests leave and new ones join immediately. That keeps the GPU full, often multiplying throughput on the same hardware and cutting queueing delay. The trade-off is that larger batches slightly slow each step, so engines cap batch size to meet latency targets.

The trap: assuming that adding GPUs is the main way to increase throughput. Batching and memory management often give more than additional hardware would.

**Q (Medium): Your LLM costs are too high. Where would you look first?**

Answer: Break cost down by tokens: input vs output, by feature and by customer. Common wins: trim input (fewer, better retrieved chunks after reranking; summarize long chat histories); restructure prompts so stable parts come first and benefit from prompt caching; cap output length; route simple tasks (classification, extraction, short answers) to a smaller model, verified with an evaluation set; batch offline work at lower priority or through batch APIs; cache full responses for repeated identical requests where it's safe. If self-hosting, raise utilization (bigger batches for non-interactive work) and consider quantization.

The trap: switching everything to the cheapest model without measuring quality per task. Routing needs evaluation, or the savings come with silent quality loss.

**Q (Low): Why should streaming responses support cancellation end to end?**

Answer: Generation continues on the GPU until it finishes or is stopped. If a user closes the tab or presses stop and the cancellation doesn't reach the serving engine, the GPU keeps generating tokens nobody reads, using batch slots and KV cache memory that other requests are waiting for. Under load, abandoned generations can be a meaningful share of capacity. Propagate the client disconnect through the gateway and services to the engine, which removes the request from the batch and frees its cache.

The trap: treating a dropped connection as the end of the request. On the GPU it isn't, unless something tells the engine.

## Self-Assessment

- [ ] Explain prefill and decode, which is compute-bound and which memory-bound, and how each maps to TTFT and TPOT.
- [ ] Explain continuous batching and the latency-throughput trade-off of batch size.
- [ ] Compute KV cache memory for a given model and context length, and its effect on concurrency.
- [ ] Size a GPU fleet from token demand and a per-replica benchmark.
- [ ] Design token-based quotas and rate limits.
- [ ] Reduce cost per request with prompt caching, model routing and context trimming.

## Links

- **Builds on:** [5.13 Rate limiter](13-rate-limiter.md)
- **Deeper in:** [5.19 Vector search and RAG](19-vector-search-and-rag.md), [8.3 Real-time communication](../phase-08-apis-and-architecture/03-real-time-communication.md), [8.7 Backpressure and load shedding](../phase-08-apis-and-architecture/07-backpressure-and-load-shedding.md)
- **Used in:** [11.33 ChatGPT](../phase-11-design-problems/33-chatgpt.md), [11.34 LLM customer support bot](../phase-11-design-problems/34-llm-support-bot.md), [11.35 AI code assistant](../phase-11-design-problems/35-ai-code-assistant.md)
- **Next:** [6.1 Data modeling](../phase-06-databases/01-data-modeling.md)
