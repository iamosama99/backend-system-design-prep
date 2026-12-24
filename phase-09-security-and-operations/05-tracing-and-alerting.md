# 9.5 Tracing and Alerting

## Quick Reference

| | |
|---|---|
| Distributed trace | One request's path across services: a tree of timed **spans** sharing a **trace ID**, each with its own span ID and parent span ID. Every hop propagates the context (W3C `traceparent` over HTTP and gRPC, message headers over queues); one service that drops it breaks the trace |
| Sampling | Head sampling decides at the start (cheap, blind to outcome); tail sampling decides after the trace finishes (keeps errors and slow requests, costs buffering) |
| Alert on symptoms | Page on what users feel (error rate, latency, SLO burn), not on causes like CPU; causes go on dashboards and low-urgency tickets |
| Burn-rate alerts | Page when the error budget is being spent fast (for example 14.4× over 1 hour), ticket when it's spent slowly; use a long and a short window together |
| Biggest traps | Alerting on CPU instead of what users feel; tracing every request at scale, or sampling up front and missing the rare errors; pages with no runbook |

## What Is This?

Two halves of running a production system:

- **Distributed tracing** answers "where did this request spend its time, and where did it fail?" when a single user action crosses a gateway, a dozen services, two databases, a cache and a queue. Metrics (5.9) tell you that checkout latency rose; a trace shows that the slow part was the third call from the pricing service to an overloaded Redis shard.
- **Alerting** decides when a human must act, and gets the right human with the right information. Around it sit **on-call** (who responds), **runbooks** (what they do), and **postmortems** (how the system and team improve afterwards).

This page builds on the monitoring system in 5.9 (metrics, logs and traces, the golden signals) and the SLOs and error budgets in 3.7.

## Why Does It Exist?

In a monolith, a slow request can be profiled on one machine, and one log file tells the story. In a microservice system (8.4), a single request fans out across many processes on many hosts, each with its own logs and metrics. When the p99 of `POST /checkout` doubles, every team's dashboard looks "mostly fine", and finding the cause means correlating timestamps across a dozen services by hand. Tracing ties those pieces together by giving every request one ID that every service records.

Alerting exists because nobody watches dashboards all night, but alerting done badly is worse than useless:

- **Too many alerts** (on every CPU spike, every restarted pod, every warning log) train on-call engineers to ignore pages, so the real one is missed. This is **alert fatigue**.
- **Too few or the wrong ones** mean customers notice outages before the team does.
- **Alerts with no context** wake someone at 3 a.m. with "HighMemory on host-7f3" and no idea what it means for users or what to do about it.

The goal is a small number of pages, each meaning "users are being hurt, or will be soon, and a human needs to act", each linked to what to do next.

**Check yourself:** A page fires: "CPU > 90% on api-12". What two questions should the on-call engineer be able to answer from the alert itself, and usually can't?

## How It Works

### Traces and spans

A **trace** represents one request end to end. It's made of **spans**, each a timed unit of work:

- **Trace ID** (128 bits): shared by every span in the trace.
- **Span ID** (64 bits) and **parent span ID:** these form the tree.
- **Name and kind:** `POST /checkout` (server), `SELECT orders` (client), `publish order.placed` (producer).
- **Start time and duration.**
- **Attributes:** key-value context such as `http.route`, `db.system`, `user.tier`, `order.id`. Unlike metric labels (5.9), high-cardinality values are fine here.
- **Events:** timestamped points inside the span ("cache miss", "retry 2").
- **Status:** OK or error, with the exception recorded.

```mermaid
graph TD
  A["gateway: POST /checkout<br/>0–420 ms"] --> B["checkout-svc: placeOrder<br/>5–415 ms"]
  B --> C["cart-svc: GET /cart<br/>10–40 ms"]
  B --> D["pricing-svc: quote<br/>45–330 ms ⚠"]
  D --> D1["redis GET price:*<br/>50–310 ms ⚠ slow shard"]
  B --> E["payments-svc: authorize<br/>335–400 ms"]
  B --> F["kafka publish order.placed<br/>402–410 ms"]
```

Shown as a waterfall in a tracing UI (Jaeger, Grafana Tempo, Zipkin, Honeycomb, Datadog), the slow span is obvious, along with whether calls ran in parallel or one after another, how many times a call was retried, and which service returned the error.

Tracing also finds problems no single service sees: **N+1 calls** (a span with 200 identical child database spans), **serial calls that could be parallel**, **retry storms** (8.6) and **unexpected dependencies** (a "read-only" endpoint calling the payments service).

### Context propagation

A trace only exists if every hop passes the context on. The standard is **W3C Trace Context**:

```text
traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01
             ^ver ^trace ID (32 hex)               ^parent span ID  ^flags (01 = sampled)
tracestate:  vendor-specific extras
baggage:     tenant=acme,priority=critical   (application key-values carried along)
```

Baggage is forwarded to every downstream hop, including third-party APIs your services call, so it must never carry personal data, tokens or secrets, and services shouldn't trust it as input from outside your edge.

- **Inbound:** a service extracts the context from incoming headers and creates its server span as a child.
- **In-process:** the current span is held in context (async-local storage in Node.js), so code deeper in the call stack creates children without passing IDs by hand.
- **Outbound:** HTTP and gRPC clients inject `traceparent` into outgoing requests.
- **Asynchronous work:** producers put the context in message headers (Kafka record headers, SQS message attributes); consumers extract it. Because one consumer batch may contain messages from many traces, consumers often start a new trace and attach **span links** to each producer's span instead of a single parent.

Auto-instrumentation libraries do this for common frameworks and clients. Breaks happen at custom thread pools, hand-written HTTP clients, queue libraries without instrumentation, proxies that strip unknown headers, and third-party systems. One service that doesn't propagate splits every trace through it into two disconnected halves.

### OpenTelemetry

**OpenTelemetry (OTel)** is the vendor-neutral standard for producing telemetry: traces, metrics and logs. Its parts:

- **API:** what application and library code calls to create spans and record metrics.
- **SDK:** the implementation in each language: sampling, batching, resource attributes (service name, version, region).
- **Auto-instrumentation:** patches common frameworks, HTTP and gRPC clients, database drivers and queue clients.
- **OTLP:** the wire protocol for sending telemetry.
- **Collector:** an agent or gateway that receives telemetry, processes it (batching, redaction, attribute enrichment, sampling) and exports it to one or more backends.
- **Semantic conventions:** standard attribute names (`http.request.method`, `db.system`, `messaging.destination.name`), so dashboards and queries work across services and vendors.

Instrumenting once with OTel lets you switch or combine backends by changing Collector configuration rather than code.

```typescript
import { trace, context, propagation, SpanStatusCode } from "@opentelemetry/api";

const tracer = trace.getTracer("checkout-svc");

export async function placeOrder(cart: Cart, user: User) {
  return tracer.startActiveSpan("placeOrder", async (span) => {
    span.setAttributes({ "user.tier": user.tier, "cart.items": cart.items.length });
    try {
      const quote = await pricing.quote(cart); // instrumented client: child span + traceparent header
      const order = await orders.insert(cart, quote);

      // Carry the trace across Kafka so consumers can link to this span.
      const headers: Record<string, string> = {};
      propagation.inject(context.active(), headers);
      await producer.send({ topic: "order.placed", messages: [{ key: order.id, value: JSON.stringify(order), headers }] });

      return order;
    } catch (err) {
      span.recordException(err as Error);
      span.setStatus({ code: SpanStatusCode.ERROR });
      throw err;
    } finally {
      span.end();
    }
  });
}
```

### Logs that carry trace IDs

Traces show where time went; logs (5.16) explain what happened inside a span. The link is to put the **trace ID and span ID in every log line**, which OTel logging integrations or a logger hook do automatically:

```typescript
import pino from "pino";
import { trace } from "@opentelemetry/api";

export const logger = pino({
  mixin() {
    const ctx = trace.getActiveSpan()?.spanContext();
    return ctx ? { traceId: ctx.traceId, spanId: ctx.spanId } : {};
  },
});
// {"level":"error","msg":"card declined","traceId":"4bf92f35...","spanId":"00f067aa...","orderId":"9001"}
```

With that in place, the investigation flows in one direction: a **metric** alert shows the error rate rose; an **exemplar** (a trace ID attached to a metric sample) or a trace search finds a failing request; the **trace** shows which service failed; the **logs** filtered by that trace ID show the exception. Return the trace ID to clients in a response header (or in error bodies), so a support ticket can carry it straight to the right trace.

### Head vs tail sampling

Tracing every request is expensive at scale. At 100,000 requests per second with 20 spans each and about 500 bytes per span, full tracing produces about 1 GB per second, around 86 TB per day, plus CPU for creating and exporting spans. Most of those traces are identical, fast successes. So traces are **sampled**.

**Head sampling** decides at the start of the trace, at the first service, and propagates the decision in the `traceparent` flags so every service keeps or drops the same traces:

- **Cheap:** unsampled requests create no exported spans anywhere.
- **Consistent:** using the trace ID itself (a ratio-based sampler hashes it) gives the same decision everywhere, even without the flag.
- **Blind:** the decision is made before anyone knows if the request will fail or be slow. On a busy endpoint a 1% sample still catches plenty of a common error, but it loses exactly the cases you need: an error on a low-traffic endpoint or for one tenant (a 0.01% error on an endpoint doing 10 requests a second yields about one kept trace a day), a one-in-a-million failure, or the specific failed request a customer is asking about, which is 99% likely to have been dropped.

**Tail sampling** decides after the trace is complete, so it can keep **all errors, all slow traces, everything from a flagged tenant or endpoint, and a small percentage of the rest**:

```mermaid
graph LR
  S1[Service A] --> LB[Collector tier 1:<br/>load-balance by trace ID]
  S2[Service B] --> LB
  S3[Service C] --> LB
  LB --> T1[Collector tier 2:<br/>buffer all spans of a trace<br/>~10–30 s, then decide]
  LB --> T2[Collector tier 2]
  T1 -->|keep: errors, p99+, 1% of rest| BE[(Tracing backend)]
  T2 --> BE
```

- **All spans of a trace must reach the same decision point,** so a first Collector tier routes spans by trace ID to a second tier.
- **That tier buffers every span** for a decision window (often 10–30 seconds), which costs memory proportional to traffic, and long or asynchronous traces may finish after the window.
- **Services still export every span** to the Collector, so the network and CPU cost of producing spans remains; only storage drops.

Common practice combines them: a generous head sample (or full export) to a nearby Collector, tail sampling there to keep errors and slow traces plus a baseline, and metrics (which are never sampled) for accurate rates. Rare-error visibility comes from tail sampling or from error metrics with exemplars, not from a small head sample.

### Alerting on symptoms, not causes

A good page means: users are hurt now (or will be soon), it needs a human, and it needs one now. That leads to **symptom-based alerting**: alert on what users experience, measured as close to them as possible.

| Symptom (page on these) | Cause (dashboards and tickets) |
|---|---|
| Error rate of checkout above the SLO | CPU at 90% on a host |
| p99 latency of search above target | A pod restarted |
| SLO error budget burning fast | Disk at 75% |
| Queue age (oldest message) beyond what users tolerate | Replica lag 2 seconds |
| Synthetic login check failing from several regions | GC pauses increased |

Causes make bad pages: high CPU may be harmless (a batch job, efficient use of hardware), while a real outage may show no CPU change at all (a dependency timing out leaves the service idle). Alerting on every cause pages for non-problems and still misses problems nobody thought of. Symptoms catch every cause, including unknown ones, and the dashboard of causes helps diagnose once paged.

Exceptions where cause-based alerts are worth it: **imminent exhaustion** that will cause an outage if untouched and can't wait for symptoms, such as a disk that will fill within 4 hours, a certificate expiring in 7 days, or a queue whose lag will exceed retention (8.7). Alert on the predicted time to exhaustion, not a static threshold.

Measure symptoms where users see them: at the load balancer or gateway rather than inside the service (which misses requests that never arrived), plus **synthetic checks** (probes running real user flows from outside) for low-traffic paths where a lack of requests would hide an outage.

### SLO burn-rate alerts

An SLO of 99.9% over 30 days gives an error budget of 0.1% of requests (3.7). **Burn rate** is how fast that budget is being spent compared with spending it evenly: a burn rate of 1 uses exactly the budget over 30 days; 10 uses it in 3 days.

A naive alert ("error rate > 0.1% for 5 minutes") pages on brief blips that barely touch the budget. An alert on "budget exhausted" fires too late. Burn-rate alerts sit in between, and the standard approach from Google's SRE workbook uses **multiple windows and burn rates**:

| Severity | Burn rate | Long window | Short window | Budget spent if it continues for the long window |
|---|---|---|---|---|
| Page | 14.4× | 1 hour | 5 minutes | 2% |
| Page | 6× | 6 hours | 30 minutes | 5% |
| Ticket | 1× | 3 days | 6 hours | 10% |

- **The long window** makes the alert significant: a meaningful fraction of the budget is at stake.
- **The short window** makes it reset quickly: the alert fires only if the problem is still happening now, so it stops shortly after the fix instead of an hour later.
- **Fast burns page; slow burns create tickets** for working hours.

```yaml
# Prometheus rule: 99.9% availability SLO, fast-burn page
- alert: CheckoutErrorBudgetFastBurn
  expr: |
    (
      sum(rate(http_requests_total{route="/checkout",code=~"5.."}[1h]))
      / sum(rate(http_requests_total{route="/checkout"}[1h]))
    ) > (14.4 * 0.001)
    and
    (
      sum(rate(http_requests_total{route="/checkout",code=~"5.."}[5m]))
      / sum(rate(http_requests_total{route="/checkout"}[5m]))
    ) > (14.4 * 0.001)
  labels: { severity: page, team: checkout }
  annotations:
    summary: "Checkout is burning its 30-day error budget 14x too fast"
    impact: "Customers failing to place orders"
    dashboard: "https://grafana.example.com/d/checkout-slo"
    runbook: "https://runbooks.example.com/checkout/error-budget-burn"
```

For latency SLOs, the same approach applies to "the fraction of requests slower than the threshold".

Low-traffic services break the arithmetic: at 50 requests an hour, three failures are a 6% error rate and a 60× burn, so the alert pages on noise. Add a minimum request count to the alert, generate synthetic traffic so there's always a signal, or group several small endpoints into one SLO.

### Alert fatigue

Every page that isn't actionable makes the next one less likely to get attention. Keep the page count low and meaningful:

- **Every page must be urgent, actionable and about user impact.** If the right response is "look tomorrow", it's a ticket. If there's nothing to do, delete it.
- **Review alerts regularly:** for each alert, how often did it fire, and how often did it need action? Tune or delete the noisy ones.
- **Deduplicate and group:** one incident should produce one page, not 200 (one per pod). Group by service and inhibit downstream alerts when an upstream one is firing.
- **Route by ownership:** pages go to the team that owns the service, with the context to act.
- **Track load:** pages per shift, pages outside working hours, and time to acknowledge. Google's SRE book suggests around two incidents per 12-hour shift at most, so each can be handled properly and followed up.

### On-call

On-call is a rotation of engineers who respond to pages. Practices that keep it sustainable and effective:

- **Primary and secondary** responders, with automatic **escalation** if a page isn't acknowledged within minutes.
- **The team that builds a service is on call for it** ("you build it, you run it"), which gives the people who can fix noisy alerts a reason to.
- **Follow-the-sun** rotations across time zones for global teams, so nobody is routinely woken at night.
- **Handoffs** that summarize open issues, and compensation or time off for out-of-hours load.
- **Incident roles** for big incidents: an **incident commander** who coordinates and decides, separate people for hands-on mitigation and for communications (status page, support, leadership), and a scribe recording the timeline.
- **Mitigate first, then find the root cause:** roll back, fail over, turn off the feature flag, shed load (8.7). Diagnosis can continue after users stop being affected.

### Runbooks

A **runbook** is the page's instructions, linked from the alert itself. A useful one answers:

- **What this alert means** and what users are experiencing.
- **How to confirm it:** dashboards, queries, trace searches.
- **Likely causes** and how to tell them apart.
- **Mitigations,** in order of safety: roll back the last deploy, turn off a flag, fail over, scale up, drain a bad zone.
- **When and whom to escalate** to.
- **Last reviewed** date and owner.

Runbooks go stale, so update them in every postmortem that touched them. When a runbook's steps are fully mechanical ("restart the stuck consumer"), automate them, and keep paging only for what needs judgement.

### Postmortems

After a significant incident, a **postmortem** (or incident review) records what happened and what will change. The defining feature is that it's **blameless**: it assumes people acted reasonably with the information and tools they had, and asks why the system made the failure easy and the detection slow. Blame makes people hide information, and hidden information is what causes the next incident.

A typical structure:

- **Summary and impact:** who was affected, how many, for how long, how much error budget was spent.
- **Timeline:** when it started, when it was detected (and how: an alert or a customer?), when mitigated, when resolved. The gaps show detection time and recovery time.
- **Root cause and contributing factors:** usually several (a bad config, a missing validation, a retry storm that amplified it, an alert that fired late).
- **What went well, what went badly, where we got lucky.**
- **Action items** with owners and dates, prioritized: prevent recurrence, detect faster, mitigate faster. Action items that never get done are the most common way postmortems fail.

Public postmortems from large outages (phase 12) are good practice material for this format.

**Check yourself:** Your service has a 99.9% SLO. A bug makes 2% of requests fail. With the burn-rate table above, which alert fires, and roughly how long until the whole monthly budget is gone if nobody acts?

## Trade-offs

- **Head vs tail sampling:** head sampling is cheap and simple but keeps a random sample, missing rare errors; tail sampling keeps the interesting traces but needs a Collector tier that buffers every span and routes by trace ID. Most systems combine a head sample with tail-based retention of errors and slow traces.
- **Sampling rate vs visibility:** more traces cost more storage and processing; fewer traces mean rare paths have no examples. Keep metrics unsampled for accurate rates and use traces for examples.
- **Auto vs manual instrumentation:** auto-instrumentation covers frameworks and clients with no code, but only shows generic spans; manual spans and attributes for business steps ("apply coupon", tenant, plan) make traces useful for real questions, at the cost of code.
- **Symptom vs cause alerts:** symptom alerts catch every failure that matters with few false pages, but say little about why; cause alerts point at the problem but are noisy and miss unknown causes. Page on symptoms, use causes on dashboards, and page on causes only for imminent exhaustion.
- **Alert sensitivity vs noise:** a fast alert catches problems early but fires on blips; a slow one is quiet but late. Multi-window burn-rate alerts give both a short detection time for big problems and few false pages.
- **Paging the owning team vs a central operations team:** owners fix root causes and noisy alerts; a central team gives consistent response but often lacks the knowledge to fix things and becomes a relay.

## Numbers to Know

- Trace ID: 128 bits (32 hex characters); span ID: 64 bits (16 hex characters).
- Span size: a few hundred bytes to a few KB. 100k req/s × 20 spans × 500 bytes ≈ 1 GB/s ≈ 86 TB/day if every trace is kept.
- Typical head sample rates at scale: 0.1–10%; tail-sampling decision windows: around 10–30 seconds.
- Error budget for 99.9% over 30 days: 43.2 minutes of full outage, or 0.1% of requests.
- Multi-window burn-rate alerts for a 30-day SLO: 14.4× over 1 hour (2% of budget) and 6× over 6 hours (5%) page; 1× over 3 days (10%) tickets.
- On-call load: about two incidents per 12-hour shift at most (Google SRE).
- Time to acknowledge a page: typically expected within 5–15 minutes, with escalation to the secondary after that.

## Gotchas

- **Alerting on CPU instead of what users feel.** High CPU can be healthy, and real outages (a dependency timing out, a bad response returned quickly) can show none. Page on error rate, latency, SLO burn and queue age measured close to users; keep resource metrics on dashboards, and alert on them only as predicted time to exhaustion.
- **Tracing every request at scale, or sampling up front and missing the rare errors.** Full tracing costs terabytes per day; a 1% head sample keeps common errors on busy paths but drops most rare ones, those on low-traffic endpoints or tenants, and the specific failed request a customer reports. Tail-sample to keep all errors and slow traces plus a baseline, and rely on unsampled metrics with exemplars for rates.
- **Pages with no runbook.** The responder starts from zero at 3 a.m., mitigation is slow, and knowledge stays in one person's head. Every paging alert links a runbook with meaning, impact, dashboards, mitigations and escalation, and the runbook is updated after incidents.
- **A service that doesn't propagate trace context** (a custom client, a queue, a proxy that strips headers), splitting every trace through it.
- **High-cardinality values as metric labels** instead of span attributes (5.9).
- **One page per pod** instead of grouped alerts for a service.
- **Alerts measured inside the service,** which miss requests that never reached it.
- **Blameful postmortems,** or action items with no owner or date.

**Check yourself:** A team has 40 alerts that page; on-call is woken about 4 times a night, and most pages auto-resolve within 10 minutes. What would you change first?

## Interview Questions

**Q (High): How does distributed tracing work?**

Answer: Each request gets a trace ID at its entry point. Every unit of work (handling a request, a database query, an outgoing call, publishing a message) is a span with its own ID, its parent's ID, timing, attributes and status. The trace context travels with the request: in the W3C `traceparent` header over HTTP and gRPC, and in message headers over queues, where consumers link to the producer's span. Each service exports its spans (via OpenTelemetry to a Collector), and the backend assembles them by trace ID into a tree, shown as a waterfall. Logs carry the same trace ID so you can jump from a span to its logs.

The trap: forgetting propagation across asynchronous boundaries and uninstrumented clients, which splits traces into disconnected pieces.

**Q (High): Should you trace every request? How do you sample without missing the errors?**

Answer: Not at scale: tens of thousands of requests per second with dozens of spans each means terabytes per day, mostly identical successes. Head sampling (decide at the first service, propagate the decision) is cheap but blind, so rare errors are almost never kept. Tail sampling buffers all spans of a trace in a Collector tier, routed by trace ID, and decides after completion: keep every error and slow trace, specific tenants or endpoints, and a small percentage of the rest. Metrics stay unsampled for accurate rates, and exemplars link them to kept traces.

The trap: "trace everything" (tracing every request at scale costs terabytes a day), or "sample 1% at the edge", which samples up front and misses the rare errors and the specific failed requests you need.

**Q (High): What should you alert on?**

Answer: Symptoms users feel, measured close to them: error rate, latency against target, availability from synthetic checks, freshness or queue age for asynchronous work, ideally expressed as SLO burn rates. A page should be urgent, actionable and about user impact. Causes such as CPU, memory and pod restarts belong on dashboards for diagnosis. The exception is imminent exhaustion that will cause an outage, like a disk filling or a certificate expiring, alerted as time remaining. Each paging alert has an owner and a runbook.

The trap: "page when CPU, memory or disk crosses 80%". Alerting on CPU instead of what users feel pages for harmless load and stays silent during many real outages, such as a dependency timing out while the service sits idle.

**Q (Medium): Explain SLO burn-rate alerting and why it uses two windows.**

Answer: The error budget is 100% minus the SLO; burn rate is how fast it's spent relative to an even pace over the SLO period. Paging on a high burn rate over a long-enough window means the alert fires only when a meaningful share of the budget is at risk: 14.4× over 1 hour is 2% of a 30-day budget. Requiring the same rate over a short window (5 minutes) as well means the alert reflects what's happening now, so it clears soon after a fix rather than an hour later. Several tiers cover fast burns (page) and slow burns (ticket).

The trap: a single threshold on raw error rate over 5 minutes, which pages for short blips and misses slow, steady budget burns.

**Q (Medium): The on-call team is overwhelmed by alerts. How do you fix it?**

Answer: Measure first: for each alert, how often it fires, how often it led to action, and how often it auto-resolved. Delete alerts nobody acts on; move cause-based and non-urgent alerts to tickets or dashboards; replace threshold alerts with SLO burn-rate alerts; group alerts by service and inhibit downstream ones during an upstream incident; automate mechanical fixes. Ensure every remaining page has a runbook and an owning team. Track pages per shift and review alert quality in a regular meeting or in postmortems.

The trap: tuning thresholds upward one by one, which keeps the same noisy alerts and makes the real ones late.

**Q (Medium): What makes a good runbook and a good postmortem?**

Answer: A runbook, linked from the alert, explains what the alert means and the user impact, how to confirm it (dashboards, queries), likely causes and how to distinguish them, safe mitigations in order (roll back, disable a flag, fail over, shed load), and when to escalate, with an owner and review date. A postmortem is blameless; covers impact, a timeline with detection and mitigation times, root cause and contributing factors, what went well and where the team was lucky; and ends with owned, dated action items for prevention, detection and mitigation, which are tracked to completion.

The trap: "the on-call engineer knows the system", so pages go out with no runbook; and postmortems that conclude "engineer X ran the wrong command", or whose action items never get done.

**Q (Low): How do you trace work that goes through a message queue or a batch consumer?**

Answer: The producer injects the trace context into message headers, such as Kafka record headers, and records a producer span. A consumer handling one message at a time extracts it and creates a child span, so the trace continues. A consumer processing a batch of messages from many traces can't have them all as parents, so it starts its own span and adds span links to each message's producer context; tracing UIs can then navigate between the traces. Record queue time (enqueue to dequeue) as an attribute or separate span, since waiting in the queue is often the latency that matters.

The trap: assuming HTTP auto-instrumentation covers queues; without header propagation, every asynchronous hop starts a new, unrelated trace.

## Self-Assessment

- [ ] Explain traces, spans, trace and span IDs, and draw a trace for a request crossing four services.
- [ ] Describe how context propagates over HTTP, gRPC and message queues.
- [ ] Compare head and tail sampling, including the Collector architecture tail sampling needs.
- [ ] Separate symptom alerts from cause alerts and justify which ones page.
- [ ] Set up multi-window burn-rate alerts for a 99.9% SLO and explain each window.
- [ ] Describe on-call, runbooks and blameless postmortems, and how to reduce alert fatigue.

## Links

- **Builds on:** [3.7 SLIs, SLOs and SLAs](../phase-03-non-functional/07-slis-slos-slas.md), [5.9 Distributed monitoring](../phase-05-building-blocks/09-distributed-monitoring.md)
- **Next:** [9.6 Deployment strategies](06-deployment-strategies.md)
