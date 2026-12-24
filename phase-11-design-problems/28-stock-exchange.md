# 11.28 Stock Exchange

## Quick Reference

| | |
|---|---|
| Core problem | Match buy and sell orders for thousands of symbols at up to a million messages a second, in microseconds, with perfectly fair price-time priority, no lost or duplicated trades, and the ability to reproduce every decision exactly |
| Matching engine | An **in-memory order book** per symbol (price levels, each a FIFO queue of orders, plus an order-ID map for cancels), processed by **one thread per symbol**: deterministic, lock-free, microseconds per order. Symbols are partitioned across threads and machines |
| Sequencing | Every input event (new order, cancel, halt, clock tick) gets a **sequence number** and is written to a replicated **journal** before matching. The engine is a pure function of that sequence: replaying the journal reproduces the exact state and outputs |
| Database | **Out of the hot path.** Durability comes from the replicated journal; trades, orders and balances are written to databases asynchronously from the output stream for clearing, reporting and queries |
| Availability | Hot standby engines replay the same journal and hold identical books; failover by leader election with **fencing** (term numbers), and outputs deduplicated by sequence |
| Market data | Output events become L1/L2/L3 feeds, **multicast** with sequence numbers to colocated participants (gap recovery by retransmission or snapshot), and conflated over WebSockets for everyone else |
| Risk | Pre-trade checks (size, price collars, credit, kill switch) in memory, before sequencing, with per-account state updated from fills |
| Biggest traps | A database round trip in the matching path; multiple threads matching one order book; no replayable log for recovery |

## What's Being Tested

The stock exchange is the interview where the usual web-scale toolkit is the wrong answer. The interviewer wants to see:

- **Whether you notice the latency budget:** microseconds, not milliseconds. A database round trip or a network call per order breaks it by orders of magnitude.
- **Determinism and ordering** (7.3): fairness means price-time priority decided by one authoritative order, not by clocks on different machines. A single thread per order book gives that order for free.
- **Event sourcing in its purest form** (8.8): the sequenced input log is the source of truth, and state is derived by replay. That's how the engine recovers, how standbys stay in sync and how disputes are settled.
- **Replication and failover** (7.4): a standby that's an exact replica, leader election with fencing, and no duplicated or lost executions across a failover.
- **Fan-out with fairness** (10.6): market data reaching every participant at the same time, in order, with gap recovery.
- **Data-structure fluency:** the order book and the matching algorithm, including cancels in O(1).

## Try It First

Attempt this in 45 minutes before reading on: design an exchange that matches orders for 5,000 stock symbols. Brokers submit limit and market orders and cancellations, up to 1 million messages a second at peak, and expect an acknowledgement within 100 microseconds inside the exchange. Every participant receives market data in real time. The exchange must survive a server failure without losing or duplicating a single trade, and regulators can ask it to explain any trade.

## Requirements

### Functional

- Accept limit orders, market orders, cancels and cancel-replaces, with time-in-force options (day, immediate-or-cancel, fill-or-kill).
- Match by **price-time priority**: best price first, then earliest order at that price.
- Send acknowledgements, rejections and fills (executions) to the order's owner.
- Publish market data: trades, top of book (L1), depth by price level (L2) and order-by-order (L3).
- Pre-trade risk checks per member and account; a kill switch per member.
- Trading sessions: opening and closing auctions, continuous trading, halts and circuit breakers.
- Send trades to clearing and keep a complete audit trail.

### Non-functional

- 5,000 symbols; about 2 billion order messages/day; peaks of **1 million messages/s** overall and 100,000/s on the hottest symbol.
- Latency inside the exchange: p99 under 100 µs from order receipt to acknowledgement; low jitter.
- No lost or duplicated orders or trades; identical results on replay.
- Fairness: identical treatment and simultaneous market data for participants with the same connectivity.
- Failover within a second or two, with no change to any accepted order or trade.

### Out of scope

- Broker systems, retail apps and order routing between exchanges.
- Clearing and settlement internals (the exchange sends trades to a clearing house).
- Regulatory surveillance analytics (they consume the output stream).

## Estimation

**Messages.**

- 2 billion order messages/day over a 6.5-hour session ≈ 85,000/s on average, with bursts at the open, the close and around news: **1 million/s** at peak.
- Most messages are cancels and replaces from market makers updating quotes; only a few percent result in trades: perhaps **50 million trades/day**.
- The hottest symbol sees **100,000 messages/s** in bursts.

**Bandwidth and journal.**

- Binary messages of about 64 bytes: 1M/s × 64 B = 64 MB/s inbound at peak.
- Journal: 2B × 64 B ≈ **128 GB/day**, replicated and archived.
- Market data: each input produces 1–3 updates; at peak, 2–3 million updates/s, a few hundred MB/s on the L3 feed. Multicast sends it once on the network for all colocated receivers.

**Memory.** At any moment perhaps 10 million resting orders across all symbols, at about 100 bytes each: **1 GB**. Order books fit easily in memory, even in CPU caches for most symbols.

**Latency budget** (illustrative, within one data centre):

| Step | Time |
|---|---|
| Gateway: parse, validate, session checks | 5 µs |
| Risk check (in memory) | 5 µs |
| Sequencer: assign number, replicate to journal quorum | 20–50 µs |
| Matching | 1–5 µs |
| Output to gateway and acknowledgement | 5–10 µs |
| **Total** | **about 40–75 µs** |

**The database alternative.** A database round trip is 0.5–2 ms. If the matching thread for a symbol waited for one per order, that symbol would be capped at about **1,000 orders/s**, 100 times below its peak, with latency 5–20 times over the 100 µs budget, and jitter whenever the database paused.

**Pipelined replication.** If the sequencer replicated one event, waited 20–50 µs for the quorum, and only then started the next, a partition would top out at 20,000–50,000 events/s, below the hottest symbol's 100,000/s. So replication is **pipelined and batched**: the sequencer keeps sending events without waiting, replicas acknowledge the highest `seq` they hold, and everything up to the quorum's acknowledged `seq` is released to the engine together. Throughput is then set by bandwidth (64 MB/s is trivial), while each event still waits one quorum round trip, which is the 20–50 µs in the budget.

## Storage Schema

**Journal (the source of truth):** an append-only, replicated log of sequenced input events.

| Field | Notes |
|---|---|
| `seq` | gap-free, increasing per partition (a partition is a group of symbols handled by one engine) |
| `type` | `NewOrder`, `Cancel`, `Replace`, `Halt`, `Resume`, `SessionChange`, `RiskLimitUpdate`, `TimerTick` |
| `received_at` | timestamp from the gateway's PTP-synchronised clock, carried in the event |
| `session_id`, `client_seq` | the broker's session and its own message number, for deduplication |
| `payload` | order fields: symbol, side, price (integer ticks), quantity, time in force, account |

**Output log:** the engine's sequenced outputs (acks, rejects, fills, book changes), each tagged with the input `seq` that caused it.

**Snapshots:** periodic serialisations of every order book and engine state at a known `seq`, for fast recovery.

**Downstream databases** (written asynchronously from the output log):

| Store | Contents | Used by |
|---|---|---|
| `orders` | every order with its lifecycle | member queries, audit |
| `trades` | every execution with both sides, price, quantity, time, `seq` | clearing, reporting, surveillance |
| `positions`, `limits` | per member and account | risk engine (rebuilt from fills on start) |
| Market data archive | full feed history | replay, analytics, regulators |

**In memory (per engine):** order books, an order-ID index, per-symbol state (halted, auction phase, reference price for price collars).

## High-Level Design

```mermaid
graph LR
  BR[Brokers<br/>FIX / binary sessions] --> GW[Order gateways<br/>parse, session seq, throttle]
  GW --> RISK[Pre-trade risk<br/>in memory per account]
  RISK --> SEQ[Sequencer<br/>assign seq, replicate journal]
  SEQ --> J[(Journal<br/>replicated)]
  SEQ --> ME1[Matching engine primary<br/>partition A: one thread per book]
  SEQ --> ME1S[Hot standby<br/>replays same sequence]
  ME1 --> OUT[Output stream<br/>acks, fills, book changes]
  OUT --> GW
  OUT --> MD[Market data publishers<br/>L1 / L2 / L3]
  MD -->|multicast| COLO[Colocated participants]
  MD --> WS[WebSocket gateways<br/>conflated] --> PUB[Retail and vendors]
  OUT --> DS[Async consumers]
  DS --> CLR[Clearing]
  DS --> DB[(Orders, trades DBs)]
  DS --> SURV[Surveillance]
  OUT --> RISK
  LE[Leader election<br/>Raft cluster] -.term, fencing.-> SEQ
  LE -.-> ME1
```

- **Gateways** hold broker sessions, validate messages, enforce per-session sequence numbers and throttles.
- **Risk** checks each order against the account's limits in memory.
- **The sequencer** gives each accepted event the next sequence number for its partition and replicates it to the journal (in memory on a quorum of replicas, with batched disk writes) before releasing it to the engine. Replication is pipelined: many events are in flight at once and acknowledged by highest `seq`.
- **Matching engines** apply events in sequence order to in-memory order books, one thread per book, and emit outputs. Standbys apply the same sequence and discard their outputs unless promoted.
- **Outputs** go back to gateways (acks and fills to the owners), to market data publishers, and to asynchronous consumers that write databases and feed clearing.

## API Design

Exchanges use FIX or compact binary protocols over long-lived TCP sessions, not HTTP. Shown as message types:

```
// Broker -> exchange (each message carries the session's own increasing client_seq)
NewOrder     { client_seq: 1042, client_order_id: "c-88", account: "A17", symbol: "ACME",
               side: BUY, type: LIMIT, price_ticks: 10125, qty: 500, tif: DAY }
Cancel       { client_seq: 1043, client_order_id: "c-88" }
Replace      { client_seq: 1044, client_order_id: "c-88", new_price_ticks: 10130, new_qty: 500 }

// Exchange -> broker
Ack          { client_order_id: "c-88", exchange_order_id: 77120931, seq: 918273645, ts: ... }
Reject       { client_order_id: "c-88", reason: "PRICE_COLLAR" }
Fill         { exchange_order_id: 77120931, price_ticks: 10125, qty: 200, leaves_qty: 300, trade_id: ..., seq: ... }
Cancelled    { exchange_order_id: 77120931, seq: ... }

// Market data (multicast, per channel, with gap-free sequence numbers)
AddOrder     { seq, symbol, order_id, side, price_ticks, qty }        // L3
Executed     { seq, symbol, order_id, qty, trade_id }
Deleted      { seq, symbol, order_id }
Trade        { seq, symbol, price_ticks, qty, ts }
```

- **Prices are integer ticks** (for example, 10,125 = $101.25 with a $0.01 tick), never floating point.
- `client_seq` per session lets the exchange detect gaps and ignore resent duplicates after a reconnect.
- Every output carries the input `seq`, which totally orders everything the exchange did.

## Detailed Design

### The order book and matching

**The book.** For each symbol, two sides:

- **Bids** (buy orders) ordered by price descending; **asks** (sell orders) ordered by price ascending.
- At each price, a **price level**: a FIFO queue of resting orders in arrival order, with the level's total quantity.
- An **order-ID index**: a hash map from order ID to its node in its level's queue, so a cancel removes it in O(1) without searching.
- The price levels themselves are kept sorted: a balanced tree or skip list keyed by price, or, for symbols whose prices stay in a known band, an array indexed by tick offset (O(1) access, very cache-friendly).

**Matching a limit order** (price-time priority): an incoming buy at price P walks the asks from the best (lowest) price while that price is at most P, filling against the oldest order at each level until the incoming quantity is exhausted or no ask crosses. Any remaining quantity rests on the bid side at P, at the back of its level's queue. Sells mirror this. A market order is a limit order with no price limit (and, typically, protection against walking too far through the book).

```typescript
type Side = "buy" | "sell";
interface Order { id: number; account: string; side: Side; price: number; qty: number;   // price in ticks
                  prev?: Order; next?: Order; level?: Level }

class Level {
  head?: Order; tail?: Order; total = 0;
  constructor(readonly price: number) {}
  push(o: Order) { o.level = this; o.prev = this.tail; o.next = undefined;
                   if (this.tail) this.tail.next = o; else this.head = o; this.tail = o; this.total += o.qty; }
  remove(o: Order) { if (o.prev) o.prev.next = o.next; else this.head = o.next;
                     if (o.next) o.next.prev = o.prev; else this.tail = o.prev; this.total -= o.qty; o.level = undefined; }
}

export class OrderBook {
  private bids = new SortedLevels("desc");     // best = highest price
  private asks = new SortedLevels("asc");      // best = lowest price
  private byId = new Map<number, Order>();

  // Called only by the book's single thread, in sequence order. Appends outputs; never blocks.
  limit(o: Order, seq: number, out: Output[]): void {
    const book = o.side === "buy" ? this.asks : this.bids;
    const crosses = (p: number) => (o.side === "buy" ? p <= o.price : p >= o.price);

    for (let lvl = book.best(); o.qty > 0 && lvl && crosses(lvl.price); lvl = book.best()) {
      for (let maker = lvl.head; o.qty > 0 && maker; ) {
        const q = Math.min(o.qty, maker.qty);
        o.qty -= q; maker.qty -= q; lvl.total -= q;
        out.push({ kind: "fill", seq, price: lvl.price, qty: q, makerId: maker.id, takerId: o.id });
        const next = maker.next;
        if (maker.qty === 0) { lvl.remove(maker); this.byId.delete(maker.id); }
        maker = next;
      }
      if (!lvl.head) book.deleteLevel(lvl.price);
    }

    if (o.qty > 0) {
      (o.side === "buy" ? this.bids : this.asks).levelAt(o.price).push(o);
      this.byId.set(o.id, o);
      out.push({ kind: "rested", seq, orderId: o.id, price: o.price, qty: o.qty });
    }
  }

  cancel(orderId: number, seq: number, out: Output[]): void {
    const o = this.byId.get(orderId);
    if (!o || !o.level) { out.push({ kind: "cancelReject", seq, orderId }); return; }
    const lvl = o.level, side = o.side === "buy" ? this.bids : this.asks;
    lvl.remove(o); this.byId.delete(orderId);
    if (!lvl.head) side.deleteLevel(lvl.price);
    out.push({ kind: "cancelled", seq, orderId });
  }
}
```

- **Cancel-replace** keeps an order's time priority only if the change can't hurt others (a quantity decrease). A price change or quantity increase is a cancel plus a new order at the back of the queue.
- **Time-in-force:** immediate-or-cancel orders never rest (any remainder is cancelled); fill-or-kill orders check that the whole quantity is available before matching anything.
- **Self-trade prevention:** if the taker and maker belong to the same account, cancel one side instead of trading.

### One thread per order book

**Why single-threaded.** Price-time priority is a statement about order: whoever arrived first at a price trades first. If two threads matched the same book:

- They'd need locks around every price level, and contention on the busiest book would serialise them anyway, with extra overhead and jitter.
- Without perfect locking, two takers could match the same resting order and **overfill** it, or a cancel could race a fill.
- The interleaving would depend on thread scheduling, so the same input could produce different trades on a replay or on the standby: **non-determinism**, which destroys replay-based recovery and replication.

One thread per book, consuming a sequenced input stream, has none of these problems: there's exactly one order of events, no locks, and the hot data stays in that core's caches. A modern core processes on the order of a million or more simple order operations per second, far above the hottest symbol's 100,000.

**Scaling out.** Symbols are independent: an order for ACME never touches the book for XYZ. So the exchange scales by **partitioning symbols** across threads, cores and machines, each partition with its own sequencer stream, engine and standby. A partition holds many quiet symbols or a few busy ones, balanced by message rate. Busy symbols can be moved between partitions at session boundaries.

**The engine's thread** doesn't do I/O, allocate memory in steady state, or wait on anything. Inputs arrive through a lock-free ring buffer (the LMAX Disruptor pattern) from the sequencer, and outputs go into another ring buffer for publishing. The thread is pinned to a core and busy-polls, avoiding context switches. That's where microsecond latency with low jitter comes from.

### Sequencing every event for deterministic replay

**The sequencer** is the point where the order of events is decided:

1. It receives risk-checked events from gateways for its partition.
2. It assigns the next sequence number: `seq = last + 1`.
3. It streams the event to the journal replicas without waiting for earlier events to be acknowledged. Replicas acknowledge the highest contiguous `seq` they hold (in memory; disks are written in batches behind it).
4. When a quorum has acknowledged up to some `seq`, it releases every event up to that point, in order, to the matching engine and the standby.

Because the journal is written **before** matching, an acknowledged order is never lost: whatever happens afterwards, it's in the journal and will be replayed.

**Determinism rules.** The engine's output must depend only on the input sequence:

- No reading the system clock inside the engine. Time comes from the events (`received_at`), and scheduled actions (session open, auction uncross, halt expiry) are themselves **sequenced events** (`TimerTick`, `SessionChange`) inserted by the sequencer.
- No randomness, no iteration over hash maps whose order depends on memory addresses, no dependence on thread timing.
- Configuration changes (new symbols, tick sizes, risk limits) are sequenced events too.

**What the log gives:**

- **Recovery:** load the latest snapshot (taken at some `seq`), replay the journal from `seq + 1`, and the engine is in exactly the state it was in before the crash, with exactly the same outputs (which downstream consumers deduplicate by `seq`).
- **Replication:** a hot standby consumes the same sequence and stays identical, ready to take over.
- **Audit:** any trade can be explained by replaying the sequence up to it; regulators get a complete, ordered record.
- **Testing:** production journals replayed against a new engine version must produce identical outputs before the version is deployed.

```typescript
// The engine loop: a pure function from (snapshot, journal suffix) to (state, outputs).
export function runEngine(books: Map<string, OrderBook>, startSeq: number,
                          input: SequencedReader, output: OutputWriter): never {
  let expected = startSeq;
  for (;;) {
    const ev = input.nextBlocking();                       // busy-poll on the ring buffer
    if (ev.seq < expected) continue;                       // duplicate delivery: already applied
    if (ev.seq > expected) throw new SequenceGap(expected, ev.seq);   // never skip; recover from the journal

    const out: Output[] = [];
    switch (ev.type) {
      case "NewOrder": books.get(ev.symbol)!.limit(toOrder(ev), ev.seq, out); break;
      case "Cancel":   books.get(ev.symbol)!.cancel(ev.orderId, ev.seq, out); break;
      case "Halt":     haltSymbol(ev.symbol, ev.seq, out); break;
      case "TimerTick": runScheduled(ev.at, ev.seq, out); break;     // time comes from the event
      // ...
    }
    output.publish(ev.seq, out);                           // tagged with the input seq
    expected = ev.seq + 1;
  }
}
```

**Snapshots** bound recovery time. Replaying a full day's journal (2 billion events) takes minutes even at millions of events a second, so the standby or a separate process writes snapshots of all books at regular sequence points, without pausing the primary.

### Keeping the database out of the hot path

The matching path touches no database, no disk on the critical path except the journal's replicated append, and no remote service. Durability comes from the journal, not from writing orders and trades into tables.

Databases still exist, **downstream**:

- Consumers read the output stream and write orders, trades and positions into relational and analytical stores, for broker queries, clearing, end-of-day reports and surveillance (8.8, as read models).
- They're idempotent by `seq` (or trade ID), so a consumer that crashes and replays doesn't create duplicate trades.
- They can lag by milliseconds or seconds without affecting trading. If one falls behind or fails, matching continues; the consumer catches up from the output log.

This separation is what makes the latency budget possible: the decision is made in memory against a replicated log, and everything that needs a database is a projection of that log.

### Failover without losing or duplicating trades

**Components and their replicas:**

- **Journal and sequencer:** a small cluster using consensus (Raft, 7.4). The leader sequences; an event is committed when a majority holds it. If the leader fails, a new one is elected with a higher **term**, and it continues from the last committed `seq`.
- **Matching engine:** a primary and a hot standby, both applying the committed sequence. The standby's outputs are suppressed. On failover, it's promoted: it has already applied every committed event, so it starts publishing from the next `seq`.
- **Disaster recovery site:** another standby in another data centre, receiving the journal asynchronously (with a small potential gap, accepted for a site-level disaster).

**Fencing.** A primary that was declared dead might still be running (a long pause, a network partition). Every output carries the term of the leader that produced it; gateways and market data publishers accept outputs only from the current term, so a stale primary's outputs are ignored. The sequencer of an old term can't commit, because it no longer has a majority.

**No duplicates, no gaps.** Outputs are identified by input `seq`. After a failover, the new primary may republish outputs for the last few sequence numbers that the old one already published; receivers drop anything with a `seq` they've already processed. Because the engine is deterministic, the republished outputs are identical, so there's no conflict to resolve.

**Broker sessions.** If a gateway fails, brokers reconnect to another and resend messages after the last `client_seq` the exchange acknowledged. A session's orders span many symbol partitions, so the last applied `client_seq` per session can't live in one engine: each journalled event carries `(session_id, client_seq)`, and a small **session table** (last `client_seq` per session, rebuilt from the journals' recent tail on gateway start) is shared by the gateways. Messages at or below that number are recognised as duplicates and acknowledged again without being applied twice.

### Market data fan-out

Every output that changes the book becomes market data:

- **L1:** best bid and ask with sizes, and last trade.
- **L2:** aggregated quantity at each price level, to some depth.
- **L3:** every order added, modified, executed or cancelled, so participants can rebuild the full book.

**For colocated participants** (trading firms with servers in the exchange's data centre):

- Feeds are published over **UDP multicast**: the switch copies each packet to every subscriber, so the publisher sends once whatever the number of receivers, and everyone receives it at the same time. Exchanges equalise cable lengths so no participant gains nanoseconds from rack placement.
- Each feed channel has its own gap-free sequence numbers. UDP can drop packets, so receivers detect gaps and recover from a **retransmission service** (request a range of sequence numbers) or, for large gaps, a **snapshot service** that sends the current book state with the sequence number it reflects, after which the receiver continues from the live feed.
- Feeds are usually published redundantly on two independent networks (A and B); receivers take whichever copy of each sequence number arrives first.

**For everyone else** (retail apps, websites, vendors over the internet):

- WebSocket gateways (10.6) subscribe per symbol and push **conflated** updates: the latest top of book every 100 ms or so, rather than every change. Clients receive the latest state, which is all a screen can show.
- Trades are delivered in full where required; depth is conflated.

**Fairness** is a regulatory requirement: market data must not reach one participant earlier because of how the exchange sends it. Multicast and identical paths address that inside the data centre. Internet distribution is explicitly a slower tier.

### Pre-trade risk checks

Before an order is sequenced, it's checked against limits, in memory:

- **Order-level:** maximum quantity and notional value, price collars (no limit price more than, say, 10% from the reference price), valid symbol and session state.
- **Account-level:** open order exposure and positions against credit limits set by the member's clearing firm.
- **Member-level:** message rate throttles and a **kill switch** that blocks new orders at the gateways and risk engine instantly, and cancels all of the member's resting orders (a runaway algorithm is the classic case). Those orders sit in every symbol partition, so the kill switch is a `MassCancel(member)` event sequenced into **each partition's** stream; each engine cancels that member's orders in its own books, in order with everything else, so replay reproduces it.

**Reserve at check time.** If exposure were updated only when fills and acks came back, two orders from one account arriving microseconds apart would both pass the credit check before either was reflected. So the risk engine **reserves** the order's worst-case exposure (quantity × limit price) the moment it passes, and releases or adjusts the reservation on reject, cancel or fill, read from the output stream. Risk is partitioned by account, so each account's checks and reservations are single-threaded and consistent. The risk engine's state isn't in the journal, so on restart it rebuilds open exposure from the engines' current books (resting orders) and the day's fills, and holds new orders until that's done. Checks that depend on the book (price collars against the last trade, limit-up/limit-down bands) run inside the matching engine, which has that state.

**Market-wide controls** are sequenced events: trading halts for a symbol (news pending), volatility interruptions that switch a symbol to an auction, and market-wide circuit breakers.

### Sessions and auctions

The day isn't only continuous trading:

- **Opening and closing auctions:** orders accumulate without matching; at the auction time (a sequenced `TimerTick`), the engine computes the single price that maximises matched volume and uncrosses the book at that price. Closing auction prices often set official closing prices, so determinism and auditability matter even more.
- **Halts and volatility auctions** use the same machinery mid-day.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Database in the matching path | ~1,000 orders/s per symbol, millisecond latency, jitter | In-memory books; durability from the replicated journal; databases downstream |
| Concurrent matching on one book | Overfills, races, non-determinism | One thread per book; partition symbols across threads and machines |
| Engine crash | Lost state, unknown trades | Sequenced, replicated journal; snapshots plus replay; hot standby |
| Split brain on failover | Duplicate or conflicting outputs | Raft for sequencing, term-based fencing, outputs deduplicated by seq |
| Broker resends after reconnect | Duplicate orders | Session `client_seq` deduplication |
| Market data loss | Participants with wrong books | Sequenced multicast, A/B feeds, retransmission and snapshot services |
| Runaway algorithms | Erroneous trades, losses | Pre-trade risk checks, price collars, kill switch, circuit breakers |
| Hot symbols | One core's capacity | Single-threaded books handle millions of ops/s; rebalance symbols across partitions |

## Distinctive Component

**A deterministic state machine fed by a sequenced log.** Every event that can affect trading (orders, cancels, halts, even the passage of time) receives a sequence number and is replicated to a journal before one thread per order book applies it, in memory, in microseconds. Because the engine depends on nothing but that sequence, the same log reproduces the same book and the same trades every time: on recovery, on the hot standby, in testing, and for a regulator asking about one trade. Databases, clearing and public market data are projections of the output stream, kept off the path where microseconds matter.

## With More Time

- **More order types:** iceberg (hidden quantity), pegged, stop orders.
- **Multi-leg instruments** (options spreads) that match across books atomically.
- **Speed bumps and batch auctions** as market-design responses to latency races.
- **Cross-region disaster recovery** with defined recovery point objectives.
- **Surveillance** for spoofing and layering on the output stream.
- **Hardware acceleration** (FPGA) for market data and risk checks.

## Trade-offs

- **In-memory with a journal vs a database:** microsecond decisions and determinism, at the cost of building replication, snapshots and recovery yourself.
- **Single thread per book vs parallel matching:** simplicity, fairness and determinism, at the cost of capping each symbol at one core's throughput, which is ample in practice.
- **Synchronous journal quorum vs asynchronous replication:** no lost acknowledged orders at the cost of tens of microseconds per event; asynchronous only for the remote disaster-recovery site.
- **Multicast vs TCP for market data:** simultaneous, efficient delivery at the cost of gap detection and recovery services.
- **Conflated vs full feeds:** smaller, simpler public feeds at the cost of not showing every change.
- **Pre-trade risk in the path:** a few microseconds of latency for protection against catastrophic errors.

## Gotchas

- **A database round trip in the matching path.** It caps a symbol at about 1,000 orders a second and adds milliseconds of latency and jitter. Match in memory, make the journal the durable record, and write databases asynchronously from the output stream.
- **Multiple threads matching one order book.** Locks add contention, races can overfill orders, and scheduling makes results non-deterministic. Use one thread per book and scale by partitioning symbols.
- **No replayable log for recovery.** Without a sequenced journal, a crash loses state, standbys diverge and trades can't be explained. Sequence and replicate every input before matching, snapshot periodically, and replay to recover.
- **Reading the clock inside the engine,** breaking determinism.
- **Ordering events by timestamps from different machines** instead of a sequence number (7.3).
- **Floating-point prices.**
- **Failover without fencing,** letting a stale primary publish.
- **UDP market data without sequence numbers and gap recovery.**

## Interview Questions

**Q (High): Why not persist each order to a database as part of matching?**

Answer: A database round trip is 0.5–2 ms. If the matching thread for a symbol waited for one per order, that symbol would be capped near 1,000 orders a second, 100 times below its peak, with latency far over a 100 µs budget and jitter whenever the database stalled. Durability comes instead from the sequenced journal: each event is replicated to a quorum (in memory, with batched disk writes) before matching. Orders, trades and positions are written to databases asynchronously from the output stream, idempotently by sequence number.

The trap: A database round trip in the matching path.

**Q (High): Why is each order book matched by a single thread?**

Answer: Price-time priority needs one order of events. Multiple threads on one book need locks on price levels, contend on the busiest book anyway, can overfill a resting order or race a cancel against a fill, and make results depend on thread scheduling, so replays and standbys would diverge. One thread consuming a sequenced stream is deterministic, lock-free and cache-friendly, handling over a million operations a second. Throughput comes from partitioning symbols across threads and machines, since books are independent.

The trap: Multiple threads matching one order book.

**Q (High): The matching engine crashes mid-session. How do you restore exactly the right state?**

Answer: From the journal. Every input was sequenced and replicated before it was matched, and the engine is a pure function of that sequence. A hot standby has already applied every committed event and is promoted immediately; otherwise, load the latest snapshot and replay the journal from the snapshot's sequence number. Outputs are tagged with input sequence numbers, so any republished outputs are recognised as duplicates downstream, and because the engine is deterministic, they're identical anyway.

The trap: No replayable log for recovery.

**Q (High): Describe the order book data structure and how a limit order is matched.**

Answer: Two sides, bids descending and asks ascending, each a sorted structure of price levels (a tree, skip list, or a tick-indexed array for bounded prices). Each level is a FIFO doubly linked list of orders with a running total, and a hash map from order ID to its node gives O(1) cancels. An incoming buy at P walks asks from the lowest price while it's at most P, filling against the oldest order at each level, removing filled orders and empty levels; any remainder rests at the back of the bid level at P. Prices are integer ticks.

The trap: Scanning a list of orders to match or cancel, giving O(n) operations on the hottest path.

**Q (High): How do you fail over to a standby without losing or duplicating trades?**

Answer: The sequencer and journal form a Raft group, so committed events survive leader loss and a new leader continues from the last committed sequence number with a higher term. The standby engine applies the same committed sequence, so its state is identical; when promoted, it publishes from the next sequence. Outputs carry the term, and receivers reject outputs from older terms, fencing a stale primary. Outputs are deduplicated by sequence number. Brokers resend after their last acknowledged `client_seq`, and duplicates are detected.

The trap: Failover based on heartbeats alone, with no fencing, so two primaries publish executions.

**Q (Medium): How does market data reach thousands of participants fairly?**

Answer: Colocated participants receive UDP multicast feeds: the network copies each packet to every subscriber at once, and cable lengths are equalised. Each channel is sequenced; receivers detect gaps and recover through a retransmission service or a snapshot of the book at a known sequence number. Feeds are duplicated on A and B networks. Internet clients receive conflated updates over WebSocket gateways subscribed per symbol, an explicitly slower tier.

The trap: Unicast TCP to each participant from the engine, which is slow, unequal and puts fan-out load near the matching path.

**Q (Medium): How do pre-trade risk checks avoid slowing down matching?**

Answer: They run in memory, before sequencing, in a risk engine partitioned by account: maximum order size and value, price collars, credit exposure against limits, message throttles, and a kill switch per member (a mass-cancel event sequenced into every partition). Each passing order reserves its worst-case exposure immediately, so two simultaneous orders can't both use the same credit; reservations are released or adjusted from the acks, cancels and fills in the output stream. Book-dependent checks (collars against the last trade, limit-up/limit-down) run inside the engine. A few microseconds buys protection against runaway algorithms.

The trap: Calling a remote risk service or database per order, or updating exposure only when fills come back, so a burst of orders all pass against the same credit.

**Q (Medium): Why use sequence numbers rather than timestamps to order events?**

Answer: Clocks on different machines disagree by microseconds to milliseconds, even with PTP, and ordering by them would make priority depend on which gateway's clock ran fast. The sequencer assigns one gap-free order per partition, which is the definition of arrival order for matching. Timestamps are still recorded in events for reporting and regulation, but the engine never reads a clock: scheduled actions are sequenced events too, so replay reproduces them exactly.

The trap: Ordering events from different machines by wall-clock timestamps.

**Q (Medium): Volumes double. How do you scale?**

Answer: Partition symbols across more engines: each partition has its own sequencer stream, journal, primary and standby, and symbols are assigned by message rate so partitions are balanced. Books are independent, so no cross-partition coordination is needed. Gateways and market data publishers scale horizontally. A single hot symbol is bounded by one core, which handles millions of operations a second; if needed, it gets a partition to itself.

The trap: Adding threads to existing books instead of partitioning symbols.

**Q (Medium): A broker's connection drops and it resends its last 50 orders. What happens?**

Answer: Each message carries the session's increasing `client_seq`. On reconnect, the exchange tells the broker the last `client_seq` it received, and the broker resends from there. Anything already sequenced is recognised as a duplicate and answered with the original acknowledgement, not applied again. The broker also gets any fills it missed, replayed from the output stream for its session.

The trap: Treating resent orders as new, so the broker ends up with duplicate positions.

**Q (Low): How do trading halts and opening auctions fit into the engine?**

Answer: As sequenced events. A `Halt` event stops matching for a symbol; orders may still be accepted or rejected according to the rules. A `SessionChange` or `TimerTick` at the auction time makes the engine compute the price that maximises matched volume and uncross the book at that price. Because these are in the journal, replay reproduces them exactly, which matters because closing auction prices are official reference prices.

The trap: Triggering halts or auctions from a timer inside the engine, which breaks deterministic replay.

## Mid vs Senior vs Staff

- **Mid-level:** an order book with price-time priority; in-memory matching; a queue in front of the engine; a database for trades.
- **Senior:** single-threaded matching per book with symbol partitioning; a sequencer and replicated journal before matching; deterministic replay with snapshots; a hot standby; databases as downstream projections; sequenced multicast market data with gap recovery; in-memory pre-trade risk.
- **Staff:** designs determinism rules (time and configuration as sequenced events), fencing and output deduplication across failover, fairness in market data distribution, and the operational controls (kill switches, circuit breakers, replay testing of new engine versions) that a regulated venue needs.

## Self-Assessment

- [ ] Explain the latency budget and why a database call per order breaks it.
- [ ] Implement an order book with O(1) cancels and price-time matching.
- [ ] Explain why one thread per book is both faster and safer than several.
- [ ] Describe sequencing, the journal, snapshots and deterministic replay.
- [ ] Design failover with Raft, fencing terms and output deduplication.
- [ ] Design market data distribution with multicast, sequence numbers and gap recovery.

## Links

- **Reuses:** [7.3 Time and ordering](../phase-07-distributed-systems/03-time-and-ordering.md), [7.4 Consensus and leader election](../phase-07-distributed-systems/04-consensus-and-leader-election.md), [8.8 Event-driven architecture](../phase-08-apis-and-architecture/08-event-driven-architecture.md), [10.6 Real-time updates at scale](../phase-10-scaling-patterns/06-real-time-updates-at-scale.md)
- **Next:** [11.29 LeetCode](29-leetcode.md)
