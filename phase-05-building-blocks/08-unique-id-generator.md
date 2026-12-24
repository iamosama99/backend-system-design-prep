# 5.8 Unique ID generator

## Quick Reference

| Scheme | Size | Sortable by time | Coordination | Main weakness |
|---|---|---|---|---|
| Auto-increment | 64-bit | Yes | One database | Bottleneck and single point of failure; leaks counts |
| Ticket server / range allocation | 64-bit | Roughly | A counter, hit once per block | Gaps; ranges lost on crash; the counter must be highly available |
| UUIDv4 | 128-bit | No | None | Random, so poor index locality as a primary key |
| UUIDv7 / ULID | 128-bit | Yes (millisecond) | None | Larger than 64-bit; exposes creation time |
| Snowflake | 64-bit | Yes (millisecond) | Unique machine IDs | Depends on clocks; needs machine ID assignment |

## What Is This?

A way to give every new record, such as a tweet, a message, an order or a short URL, an identifier that no other record will ever have, without the components that create records checking with each other every time. On a single database, an auto-incrementing column does this for free. Once records are created by many servers, across shards, regions or offline clients, you need a scheme that guarantees uniqueness across all of them, and usually more: IDs that sort by creation time, fit in 64 bits, and can be generated at hundreds of thousands per second.

"Design a unique ID generator" is asked on its own and as a sub-problem of URL shorteners, Twitter, chat systems and anything that shards.

## Why Does It Exist?

The single database's auto-increment stops working as soon as writes are spread out. Two shards each counting from 1 produce the same IDs. Sending every insert to one central counter re-creates the bottleneck and single point of failure that sharding was meant to remove. Letting each server pick random numbers works only if the numbers are large enough that collisions are practically impossible, and then they're big and unordered, which hurts database indexes.

ID design also has knock-on effects. IDs that increase over time keep B-tree inserts at the "right edge" of the index, which is far faster than inserting at random positions (6.3). Time-ordered IDs let you sort and paginate by ID instead of by a separate timestamp column. And IDs end up in URLs, logs and client code, so their size and format matter.

**Check yourself:** Why do two shards with their own auto-increment counters produce colliding IDs, and what's the cheapest fix if there are only two shards?

## How It Works

### Requirements to pin down first

- **Unique:** across all generators, forever, including after crashes and restarts.
- **Sortable:** do IDs need to sort roughly by creation time? Exactly, or within a second?
- **Size:** must they fit in 64 bits (a `BIGINT` column, compact indexes)? Or are 128 bits fine? Either way, IDs above 2^53 can't be held exactly in a JavaScript number.
- **Throughput:** IDs per second overall and per generator, at peak.
- **Availability:** can ID generation ever be the reason a write fails?
- **Opaqueness:** is it acceptable for IDs to reveal creation time, volume or the generating machine?

### Auto-increment

The database assigns the next integer. Simple, compact, strictly increasing. It works until you have more than one primary. Variants for a few shards: give each shard a different offset and a common step (shard 1 generates 1, 3, 5...; shard 2 generates 2, 4, 6...), as MySQL's `auto_increment_increment` and `auto_increment_offset` allow. This breaks down when the number of shards changes. Sequential IDs also leak business volume (a competitor can create two orders a day apart and subtract) and make IDs guessable, which matters if object-level permission checks are weak.

### Ticket servers and range allocation

A central counter (a database row, Redis `INCR`, or a dedicated service) hands out IDs. Flickr's ticket server used a MySQL table and `REPLACE INTO` to bump a counter, with two servers counting odd and even numbers for availability. To avoid a network call per ID, generators reserve **ranges**: a server asks for the next block of 1,000 or 100,000 IDs, then hands them out from memory until the block runs out.

```mermaid
sequenceDiagram
  participant A as App server A
  participant B as App server B
  participant T as Range allocator
  A->>T: next block?
  T-->>A: 1,000,001 – 1,010,000
  B->>T: next block?
  T-->>B: 1,010,001 – 1,020,000
  Note over A: hands out IDs from memory
  Note over B: hands out IDs from memory
```

The allocator is hit once per block, so it's not a throughput bottleneck, and if it's briefly down, servers keep using their current blocks. Costs: IDs are only roughly time-ordered (server B's IDs are all higher than A's, even if A's are newer); a server that crashes loses the unused part of its block, leaving gaps; and the allocator must still be highly available and must never hand out the same block twice, so it needs durable, strongly consistent storage (a replicated database, or etcd/ZooKeeper).

### UUIDv4

128 bits, 122 of them random. Any machine generates them with no coordination at all. The chance of a collision is negligible: you'd need to generate around 2.7 quintillion (2.7 × 10^18) to reach a 50% chance of a single duplicate. Good for client-generated IDs, idempotency keys and anything that must be created offline.

Two problems: they're 16 bytes (36 characters as text), twice a `BIGINT`, which makes every index and foreign key bigger; and they're random, so as a primary key in a B-tree each insert lands on a random page. Once the index is bigger than memory, inserts cause random reads and page splits all over the index, the buffer cache churns, and write throughput drops sharply compared with sequential keys. In InnoDB, where the table is stored in primary-key order, the whole table suffers.

### UUIDv7 and ULID

Both put a millisecond Unix timestamp in the top 48 bits and fill the rest with random bits (UUIDv7 has 74 random bits after the version and variant fields; ULID has 80). They're generated without coordination like UUIDv4, but they sort by creation time to the millisecond, so new inserts land at the end of the index. UUIDv7 is standardized (RFC 9562, 2024), fits existing UUID columns and libraries, and is generated natively by Postgres 18's `uuidv7()`; ULID is the same idea encoded as 26 Crockford base32 characters, which are URL-friendly and sort as strings. Within one millisecond, order is random unless the generator uses a monotonic counter in the random bits, which most libraries do.

They're the easiest good default today when 128 bits are acceptable.

### Snowflake

Twitter's design packs a time-ordered ID into 64 bits:

```
| 1 bit unused | 41 bits: milliseconds since a custom epoch | 10 bits: machine ID | 12 bits: sequence |
```

- **41 bits of milliseconds** cover about 69 years from the chosen epoch.
- **10 bits of machine ID** allow 1,024 generators (often split into 5 bits of data center and 5 of worker).
- **12 bits of sequence** allow 4,096 IDs per millisecond per machine, about 4 million per second per machine.

Each generator needs only its own clock and a unique machine ID; no coordination per ID.

```typescript
const EPOCH = 1_704_067_200_000n; // 2024-01-01T00:00:00Z, chosen once and never changed
const MACHINE_BITS = 10n;
const SEQUENCE_BITS = 12n;
const MAX_SEQUENCE = (1n << SEQUENCE_BITS) - 1n;

class SnowflakeGenerator {
  private lastMs = -1n;
  private sequence = 0n;

  constructor(private readonly machineId: bigint) {
    if (machineId < 0n || machineId >= 1n << MACHINE_BITS) throw new Error("machine ID out of range");
  }

  next(): bigint {
    let now = BigInt(Date.now());

    if (now < this.lastMs) {
      const drift = this.lastMs - now;
      if (drift > 5n) throw new Error(`clock moved backwards by ${drift} ms; refusing to generate IDs`);
      now = this.waitUntil(this.lastMs); // small step back: wait it out
    }

    if (now === this.lastMs) {
      this.sequence = (this.sequence + 1n) & MAX_SEQUENCE;
      if (this.sequence === 0n) now = this.waitUntil(this.lastMs + 1n); // 4,096 used this ms
    } else {
      this.sequence = 0n;
    }

    this.lastMs = now;
    return ((now - EPOCH) << (MACHINE_BITS + SEQUENCE_BITS)) | (this.machineId << SEQUENCE_BITS) | this.sequence;
  }

  private waitUntil(targetMs: bigint): bigint {
    let now = BigInt(Date.now());
    while (now < targetMs) now = BigInt(Date.now());
    return now;
  }
}
```

The IDs are sorted by time across machines to within clock skew (a few milliseconds), and strictly increasing per machine. Instagram used a variant generated inside Postgres, with a shard ID in place of the machine ID, so each ID also says which shard holds the row. Discord, Mastodon and others use Snowflake-style IDs.

Two details matter in practice. JavaScript numbers are exact only up to 2^53, so 64-bit IDs must be sent to browsers as strings. And the epoch is fixed forever once IDs exist. In Node, `waitUntil` spins and blocks the event loop; that's acceptable for the few milliseconds the code allows, and the reason it refuses rather than waits on large backward steps.

### Clock skew and the clock moving backwards

Snowflake relies on the local clock only moving forward. Clocks do jump: NTP corrects a fast clock by stepping it back, a VM migrates to a host with a different time, or someone sets the clock manually. If the clock goes back 10 ms and the generator carries on, it reuses timestamps it has already used, and with the sequence reset to 0 it produces **duplicate IDs**. Defenses:

- Remember the last timestamp used (as the code does) and never generate below it: wait out small backward steps, refuse to generate (and alert) on large ones.
- Configure NTP to slew (adjust gradually) rather than step, and monitor clock offset.
- On startup, persist or look up the last timestamp used, so a restart with a wrong clock can't reuse old timestamps.
- Derive the timestamp from a monotonic clock: read the wall clock once at startup, then add elapsed time from a clock that never steps back (`process.hrtime.bigint()` in Node). Later NTP steps then can't move the generator backwards, at the cost of slowly drifting from wall time until the process restarts (7.3).

Skew between machines doesn't cause duplicates, since machine IDs differ, but it makes cross-machine order approximate: an ID from a machine whose clock runs 5 ms fast can sort ahead of an ID created slightly earlier elsewhere. If exact global order matters, IDs alone can't provide it.

### Assigning machine IDs

Every running generator needs a machine ID no other running generator holds. Options:

- **Static configuration:** fine for a fixed fleet, error-prone with autoscaling.
- **Coordination service lease:** on startup, each instance claims a free ID in ZooKeeper or etcd as an ephemeral node or lease, and loses it if it stops renewing. Strong guarantee, at the cost of a dependency at startup.
- **Database lease table:** claim a row with a conditional update and an expiry, renewed periodically.
- **Derived from something unique:** the last bits of an IP address or a Kubernetes StatefulSet ordinal. Cheap, but only safe if those are guaranteed unique within the bit range.

The danger is two live instances with the same machine ID: they generate identical IDs whenever they create one in the same millisecond with the same sequence number. A lease that expires while the process is paused (a long GC pause) can let another instance claim the same ID; the generator should stop issuing IDs when it can't confirm its lease.

**Check yourself:** An autoscaling group launches 1,500 instances, but your Snowflake layout has 10 bits for the machine ID. What happens, and what are your options?

## Design Walkthrough (RESHADED)

### Requirements

- **Functional:** `nextId()` returns a new ID; IDs are unique across all services and regions.
- **Non-functional:** 64-bit; roughly sortable by creation time (within a few ms); at least 100,000 IDs per second overall at peak, with bursts far higher on single machines; generation never blocks on a network call; no single point of failure.
- **Out of scope:** hiding creation time from users; strictly gapless sequences (invoice numbers need a different design).

### Estimation

100,000 IDs per second is about 8.6 billion a day and 3.2 trillion a year. A 64-bit space holds 1.8 × 10^19, so space isn't a concern. Per machine, Snowflake allows 4,096 per ms, about 4 million per second, far above any one server's insert rate. The constraint is the number of generators: 10 bits gives 1,024 concurrent generators.

### Storage schema

The generator itself is stateless apart from its machine ID lease: `machine_leases(machine_id PK, owner, expires_at)` in etcd or a database. Optionally a persisted last-timestamp per machine ID, to guard against restarts with a wrong clock.

### High-level design

Embed the generator as a library in every service that creates records, so generation is an in-process function call. On startup, each instance claims a machine ID lease, renews it periodically and stops generating if renewal fails. A central ID service (one network call per ID or per batch) is the alternative when many languages need IDs and you'd rather not maintain a library in each.

```mermaid
graph LR
  subgraph Service instance
    APP[App code] --> GEN[Snowflake generator]
  end
  GEN -. claim and renew machine ID .-> ETCD[(etcd / lease table)]
  APP --> DB[(Sharded database)]
```

### API design

In-process: `nextId(): bigint`. As a service: `POST /ids?count=100` returning a batch, so callers amortize the round trip. Expose IDs to clients as strings.

### Detailed design

The bit layout, the per-millisecond sequence with waiting on overflow, the backward-clock check, and machine ID leases, all as described above. Choose the epoch as a recent date to maximize the usable time range.

### Evaluation

- **A generator crashes:** no effect on others; its lease expires and the ID can be reused after it's certainly gone.
- **Clock steps backwards:** small steps are waited out; large ones stop generation on that instance and page someone, rather than risk duplicates.
- **Lease store down:** running instances keep generating with their existing IDs; only new instances can't start.
- **Out of machine IDs:** rebalance the bit layout (fewer sequence bits, more machine bits) before it happens, or generate IDs in a dedicated, smaller fleet.
- **Hot spot:** time-ordered IDs make the newest rows cluster on one shard if the ID is also the range-shard key. Shard by a hash of the ID, or by another key such as user ID (6.8). Don't shard by `id mod N`: the sequence resets to 0 every millisecond, so at low per-machine rates most IDs end in sequence 0, and with N a power of two up to 4,096 nearly every ID lands on the same shard. Use a real hash, or start each millisecond's sequence at a random value.

### Distinctive component

The 64-bit layout and its guards: deciding how many bits go to time, machine and sequence for this system's lifetime, fleet size and per-machine rate, and handling the two ways it can produce duplicates (the clock going backwards and duplicate machine IDs).

## Trade-offs

- **Coordination vs size:** central counters and ranges give compact, mostly ordered IDs but need a highly available allocator; UUIDs need nothing but cost 128 bits; Snowflake gets 64 bits with no per-ID coordination, but needs machine IDs and trustworthy clocks.
- **Ordered vs random:** time-ordered IDs keep indexes compact and inserts fast, and allow pagination by ID; random IDs spread writes evenly when the ID is also the shard key and reveal nothing about timing.
- **Opaque vs informative:** time-ordered and sequential IDs reveal creation time and sometimes volume. If that matters, keep the internal ID and expose a separate random public ID.
- **Library vs service:** a library has no network hop and no extra dependency; a service centralizes the logic and machine ID management but adds latency and a component to keep available.

## Numbers to Know

- Snowflake: 41 bits of milliseconds ≈ 69 years; 10 bits = 1,024 machines; 12 bits = 4,096 IDs per ms per machine.
- UUIDv4: 122 random bits; about 2.7 × 10^18 IDs for a 50% chance of one collision.
- UUIDv7: 48-bit ms timestamp plus 74 random bits; ULID: 48-bit timestamp plus 80 random bits.
- Sizes: `BIGINT` 8 bytes; UUID 16 bytes binary, 36 characters as text; ULID 26 characters.
- JavaScript safe integer limit: 2^53 − 1, so 64-bit IDs go to browsers as strings.

## Gotchas

- Random UUIDs as primary keys: UUIDv4 inserts land at random positions in the B-tree, so once the index outgrows memory every insert can cause random I/O and page splits, and the index bloats. Use UUIDv7, ULID or Snowflake when the ID is the clustered or primary key.
- Ignoring the clock moving backwards in Snowflake: after an NTP step or VM migration, a naive generator reuses timestamps and produces duplicates. Track the last timestamp, wait out small steps, refuse to generate on large ones, and slew rather than step clocks.
- One central counter as a bottleneck and single point of failure: an ID service hit on every insert caps write throughput at its own capacity and takes every write path down with it. Allocate ranges, or generate locally with Snowflake or UUIDs.
- Two instances with the same machine ID, from static configuration or an expired lease, silently generating duplicates.
- Sending 64-bit IDs to JavaScript as numbers, where they lose precision above 2^53.

**Check yourself:** Your orders table uses UUIDv4 primary keys and insert latency has doubled as the table passed 500 GB. What's the likely cause, and what are your options for existing and new rows?

## Interview Questions

**Q (High): Design a service that generates unique 64-bit IDs for a sharded system at 100,000 IDs per second.**

Answer: Use a Snowflake-style layout: 41 bits of milliseconds since a custom epoch (about 69 years), 10 bits of machine ID (1,024 generators) and 12 bits of sequence (4,096 per ms per generator). Embed the generator as a library in each service, so generation is an in-process call with no network hop. Each instance claims a unique machine ID through a lease in etcd or a database table and stops generating if it can't renew. Within a millisecond, increment the sequence; if it overflows, wait for the next millisecond. Guard against the clock moving backwards by remembering the last timestamp. IDs are unique, roughly time-sorted across machines and strictly increasing per machine.

The trap: one central counter as a bottleneck and single point of failure. An ID call per insert to one service caps every write path in the company at that service's throughput and availability.

**Q (High): Why are random UUIDs a poor choice for a primary key in a large relational table?**

Answer: B-tree indexes are ordered. Sequential keys append at the right edge of the index, so the pages being written stay in memory and fill up neatly. Random UUIDv4 keys land on a random page each time; once the index is bigger than the buffer cache, most inserts need a random read to bring a page in, cause page splits, and leave pages half full, so the index grows larger and write throughput falls. In InnoDB the table itself is clustered by primary key, so the whole table pays. The keys are also 16 bytes, which enlarges every secondary index that stores the primary key. UUIDv7 or ULID keep the no-coordination benefit with time-ordered inserts.

The trap: random UUIDs as primary keys because they're easy. The cost doesn't show in testing and appears only once the table is large.

**Q (High): Your Snowflake generator's server has its clock stepped back by 50 ms by NTP. What happens?**

Answer: A naive generator reads the current time, sees a timestamp it already used 50 ms ago, resets the sequence and starts producing the same IDs it produced then: duplicates. A correct generator remembers the last timestamp it used and never goes below it: for a small step, it waits until the clock passes the last timestamp; for a large step, it stops issuing IDs and raises an alert rather than risk duplicates. Prevention: configure NTP to slew instead of step, monitor clock offset, and persist the last timestamp so a restart with a bad clock is also caught.

The trap: ignoring the clock moving backwards in Snowflake. Clocks are not monotonic; a generator that trusts them blindly will eventually produce duplicate IDs.

**Q (Medium): How does range allocation work, and what does it give up?**

Answer: A central allocator owns a counter. Each generator asks for a block (say 10,000 IDs), receives a start value, and hands out IDs from memory until the block is used up, then asks again. The allocator is hit once per block instead of once per ID, so it isn't a bottleneck, and short allocator outages are invisible while blocks last. It gives up strict time ordering (one server's block can be entirely above another's even if its IDs are older), and leaves gaps when a server crashes with an unused block. The allocator needs durable, consistent storage so a block is never issued twice, including across failover.

The trap: running the allocator on a single Redis instance with asynchronous replication. After a failover the new primary may be behind and hand out blocks that were already issued.

**Q (Medium): How do you assign machine IDs to Snowflake generators in an autoscaling environment?**

Answer: With leases. On startup, each instance claims a free ID from a coordination store: an ephemeral node or lease in etcd or ZooKeeper, or a row in a lease table claimed with a conditional update and an expiry. It renews the lease regularly and stops generating IDs if it can't renew before expiry, so a paused or partitioned instance doesn't keep using an ID another instance has taken. When an instance shuts down, its lease is released or expires. Also watch the ceiling: 10 bits allows 1,024 concurrent generators, which some fleets exceed, so the layout may need more machine bits and fewer sequence bits.

The trap: deriving the machine ID from something "probably unique", like part of the IP address or a random number. Two instances that happen to share it generate duplicate IDs with no error.

**Q (Medium): Snowflake IDs from different machines are "roughly" ordered. When does that matter?**

Answer: Ordering across machines depends on their clocks agreeing. With a few milliseconds of skew, an ID created later on one machine can sort before one created earlier on another. For pagination and "newest first" feeds this is invisible. It matters when correctness depends on order: applying events in the order they happened, deciding which of two updates is newer, or guaranteeing a reply sorts after its message when they're created on different machines a few ms apart. For those, use a single sequencer per ordering scope (a log partition, one conversation's sequence counter) or logical clocks (7.3) instead of IDs.

The trap: using time-ordered IDs as proof of causal order across machines. They encode local clock readings, which are only approximately comparable.

**Q (Medium): When would you use UUIDv7 or ULID instead of Snowflake?**

Answer: When 128 bits is acceptable and you want zero coordination: no machine ID assignment, no leases, nothing to configure, so any process, including clients and offline devices, can generate IDs. They're time-ordered to the millisecond, which keeps index inserts sequential. Snowflake is better when IDs must fit in 64 bits (compact indexes, `BIGINT` columns, a system that already uses 64-bit IDs) or when you want to embed a shard or machine ID. UUIDv7 is standardized, so it's the simpler choice for new systems with UUID columns; ULID is preferable where a compact, URL-friendly string is wanted.

The trap: assuming time-ordered UUIDs are opaque. Their first 48 bits are a readable creation time, which can leak information you didn't mean to expose.

**Q (Low): Your public order URLs use sequential IDs. What's the risk, and how do you fix it without changing the database's primary keys?**

Answer: Sequential IDs reveal business volume (two orders a week apart tell a competitor how many orders you take) and are guessable, so any endpoint with a weak object-level permission check lets someone walk through other users' orders by incrementing the number. Keep the internal sequential or Snowflake key for the database, and add a separate public identifier: a random token or UUIDv4 stored in a unique indexed column, used in URLs and APIs. Fix the permission checks regardless, since unguessable IDs are not access control.

The trap: relying on random IDs for security. They make enumeration harder but don't replace checking that the caller is allowed to see the object.

## Self-Assessment

- [ ] List the requirements to pin down before choosing an ID scheme.
- [ ] Compare auto-increment, range allocation, UUIDv4, UUIDv7/ULID and Snowflake on size, ordering and coordination.
- [ ] Draw the Snowflake bit layout and derive its limits.
- [ ] Explain why random primary keys hurt B-tree indexes.
- [ ] Explain how a backward clock step can cause duplicates and how to prevent it.
- [ ] Describe safe machine ID assignment in an autoscaling fleet.

## Links

- **Deeper in:** [6.3 Indexing](../phase-06-databases/03-indexing.md), [7.3 Time and ordering](../phase-07-distributed-systems/03-time-and-ordering.md), [6.8 Sharding and partitioning](../phase-06-databases/08-sharding-and-partitioning.md)
- **Used in:** [11.1 TinyURL](../phase-11-design-problems/01-tinyurl.md), [11.2 Pastebin](../phase-11-design-problems/02-pastebin.md), [11.3 Twitter](../phase-11-design-problems/03-twitter.md), [11.6 WhatsApp](../phase-11-design-problems/06-whatsapp.md)
- **Next:** [5.9 Distributed monitoring](09-distributed-monitoring.md)
