# 6.8 Sharding and partitioning

## Quick Reference

| | |
|---|---|
| What it does | Splits data across machines so each holds part of it. The tool for write throughput and data size beyond one machine; replication doesn't help with either |
| Strategies | Range (ordered, good for scans, prone to hot spots), hash (even spread, no cross-key ranges), directory (a lookup table, flexible), geographic (by region, for latency and data residency) |
| Shard key | High cardinality, spreads data and traffic evenly, is in almost every query, keeps what's updated together on one shard, never changes |
| The costs | Cross-shard queries become scatter-gather; cross-shard transactions need 2PC or sagas; resharding is a project; no global auto-increment or unique constraints |
| Biggest trap | Sharding before trying indexes, caching, read replicas and a bigger machine |

## What Is This?

**Partitioning** splits one dataset into pieces, each holding a subset of the rows. When the pieces live on different machines, it's usually called **sharding**, and each piece is a **shard**. Databases have their own names: a shard in MongoDB, a token range or vnode in Cassandra, a tablet in Bigtable, a range in CockroachDB, a region in HBase. The idea is the same: each row belongs to exactly one partition, chosen from its **partition key** (or **shard key**).

That's **horizontal** partitioning: splitting rows. **Vertical** partitioning splits columns or tables instead: moving rarely used or large columns to another table, or moving whole groups of tables (users, orders, analytics) to separate databases.

Partitioning is usually combined with replication (6.7): each partition has a leader and followers, so the cluster survives machine failures.

## Why Does It Exist?

A single database primary has limits: CPU and disk I/O for writes, storage capacity, memory for the working set, and the time it takes to back up, restore or rebuild a replica of a 20 TB database. Read replicas spread reads, but every replica takes every write and holds every byte. When writes or data size outgrow the biggest practical machine, the data has to be split.

Splitting also limits the blast radius: a problem on one shard affects only its share of users.

### When not to shard yet

Sharding is expensive to build and expensive to live with, and it removes things a single database gives for free: joins, transactions and unique constraints across all the data. Before sharding, work through the cheaper options, roughly in this order:

1. **Fix the queries and indexes** (6.3). Many "we need to shard" problems are a missing composite index.
2. **Cache** hot reads (5.10).
3. **Add read replicas** for read volume (6.7).
4. **Scale up.** Cloud machines go to over a hundred cores and terabytes of RAM; a well-tuned Postgres or MySQL on one handles tens of thousands of writes per second.
5. **Partition tables within the one database** (Postgres declarative partitioning, MySQL partitioning) to manage retention and keep indexes small, for example one partition per month of events, dropped when expired.
6. **Archive or move cold data** to cheaper storage.
7. **Split vertically by function:** move unrelated workloads (sessions, analytics events, audit logs) to their own databases.
8. **Then shard**, when the estimates (4.3, 4.4) show the write rate or data size of a single dataset beyond one machine with headroom.

Many large products ran on a single primary per dataset far longer than expected. In an interview, sharding should be justified by numbers.

**Check yourself:** A service has 2 TB of data, 3,000 writes per second and 40,000 reads per second, and the primary is at 85% CPU. What would you try before sharding?

## How It Works

### Range partitioning

Each partition holds a contiguous range of keys: A–F, G–M, and so on; or by date.

- **Good:** range scans over the key are efficient, since neighboring keys are on the same partition. "All events for March" reads one or two partitions. Ranges can be split automatically when they grow (Bigtable, HBase, CockroachDB, Spanner, MongoDB ranged sharding).
- **Bad:** hot spots when writes concentrate in one range. With a timestamp or auto-increment key, every new write goes to the last range, so one partition takes all the writes while the rest sit idle. Skewed key distributions (many names starting with S) also make uneven partitions unless ranges are split by data size, not alphabet.

### Hash partitioning

Apply a hash function to the key and assign partitions by hash value. Since a good hash scatters similar keys, data and load spread evenly regardless of the key's pattern.

- **Good:** even distribution; no hot spots from sequential keys.
- **Bad:** range queries across keys go to every partition, because neighboring keys are scattered. Compound keys recover ranges within a partition: Cassandra hashes the partition key (`user_id`) to place the partition, then keeps rows sorted by the clustering key (`created_at`) inside it, so "this user's events in March" is still one partition.

**Don't use `hash(key) % N` with N = number of nodes.** When N changes from 10 to 11, almost every key maps to a different node, and nearly all the data has to move. Two standard fixes:

- **A fixed number of logical partitions,** many more than nodes (say 1,024 or 4,096), with a map from logical partition to physical node. Adding a node moves a few whole logical partitions to it; keys never change partition. Used by Elasticsearch, Couchbase, Riak, Redis Cluster (16,384 hash slots) and most application-level sharding.
- **Consistent hashing** (7.1): nodes and keys are placed on a ring, and adding a node takes over only a fraction of the keys from its neighbors. Used by Cassandra and Dynamo-style stores, with virtual nodes to even out the load.

### Directory-based partitioning

A lookup service stores the shard for each key or group of keys: `tenant 4812 → shard 7`. Routing asks the directory (cached heavily).

- **Good:** complete flexibility. Move one tenant without touching others; give a huge tenant its own shard; put small tenants together; place tenants in specific regions.
- **Bad:** the directory is an extra lookup and a critical dependency. It must be highly available and fast, so it's replicated and cached, and the cache must be invalidated when a tenant moves.

It's common in multi-tenant SaaS, where tenant sizes vary by orders of magnitude.

### Geographic partitioning

Partition by the user's or tenant's region: EU users' data in EU data centers, US users' in the US.

- **Good:** lower latency for users near their data; meets data residency laws (GDPR and others); a regional outage affects only that region.
- **Bad:** regions are uneven in size; users move or travel; cross-region features (a US user messaging an EU user) need cross-region reads or writes. Usually combined with hash partitioning inside each region (9.7).

```mermaid
graph TD
  K[Shard key] --> R[Range: key ranges per shard]
  K --> H[Hash: hash of key → logical partition → node]
  K --> D[Directory: lookup table key → shard]
  K --> G[Geographic: region → regional cluster]
  R --> R1[+ range scans, auto-split<br/>− hot spots on sequential keys]
  H --> H1[+ even spread<br/>− no cross-key range scans]
  D --> D1[+ move any key or tenant<br/>− extra lookup, critical dependency]
  G --> G1[+ latency, residency<br/>− uneven sizes, cross-region features]
```

### Choosing a shard key

The shard key is the most consequential decision in a sharded design, and the hardest to change later. A good key:

1. **Has high cardinality:** many distinct values, so it can spread across many shards. `country` has about 200 values, and a few of them hold most users; `user_id` has millions.
2. **Spreads load evenly:** both data volume and request rate. Cardinality alone isn't enough if one value gets most of the traffic.
3. **Is in almost every query,** so queries go to one shard. If the main screens query by user, shard by user.
4. **Keeps transactional units together:** rows that must change atomically (a user and their account settings; an order and its line items) share the key, so the transaction stays on one shard.
5. **Never changes:** changing a row's shard key means moving it between shards.

Examples:

| System | Shard key | Why | What becomes cross-shard |
|---|---|---|---|
| Chat | `conversation_id` | Messages of a conversation read and written together | A user's list of conversations (keep a separate table sharded by `user_id`) |
| Multi-tenant SaaS | `tenant_id` | Every query is within a tenant; tenants are isolated | Cross-tenant analytics (send to a warehouse) |
| E-commerce orders | `customer_id` | Order history and checkout are per customer | Merchant dashboards (a second copy sharded by `merchant_id`, or analytics) |
| Social posts | `author_id` | A profile page is one shard | Home timelines (built by fan-out, 10.4) |
| URL shortener | short code (hashed) | Every lookup is by code | Nothing important |

### Hot shards

A shard key can spread keys evenly and still concentrate traffic:

- **Timestamp or sequential keys in range partitioning:** all current writes go to the newest range. Fix: hash partitioning, or prefix the key with a hash bucket (`bucket = hash(device_id) % 16`, key `(bucket, timestamp)`) so writes spread across 16 ranges while time-range reads query all 16 buckets in parallel.
- **Celebrity keys in hash partitioning:** one user with 100 million followers, one viral post, one huge tenant. All requests for that key go to the one shard holding it. Fixes: cache the hot key's reads (and replicate the cache entry, 5.10); split the key's writes across sub-keys (`post_id#0` … `post_id#15`) and combine on read (5.18); move a huge tenant to its own shard via the directory; handle celebrities with a different code path (10.3, 10.4).
- **Uneven tenant sizes:** with directory partitioning, rebalance by size; with hash partitioning, the biggest tenants may need splitting by a second key.

Monitor per-shard request rate, CPU and size, not just cluster averages: a cluster at 20% average can have one shard at 100%.

### Routing requests

Something has to turn a key into a shard:

- **A client library** in each application server holds the shard map and connects directly. Fastest, but every service needs the library and the current map.
- **A proxy layer** (Vitess's VTGate, MongoDB's mongos, ProxySQL, Citus's coordinator) accepts normal queries and routes them. Applications stay simple.
- **The database itself:** in Cassandra, any node can coordinate and forward; in CockroachDB and Spanner, the database routes internally.

The shard map lives in a strongly consistent store (ZooKeeper, etcd, or the database's own config servers) and changes only during rebalancing.

```typescript
const LOGICAL_SHARDS = 1024;

// Logical shard -> physical cluster. Changes only when shards are moved; cached and refreshed.
let shardMap: string[] = await loadShardMap();        // length 1024, e.g. "cluster-3"
const pools: Record<string, Pool> = connectAll();

function logicalShardFor(key: string): number {
  return murmur3(key) % LOGICAL_SHARDS;                // stable: never depends on cluster count
}

function poolFor(key: string): Pool {
  return pools[shardMap[logicalShardFor(key)]];
}

// Single-shard query: the common, cheap case.
async function ordersForCustomer(customerId: string) {
  return poolFor(customerId).query(
    `SELECT * FROM orders WHERE customer_id = $1 ORDER BY created_at DESC LIMIT 20`, [customerId]);
}

// Scatter-gather: every cluster is asked; latency is the slowest one. Avoid on hot paths.
async function latestOrdersEverywhere(limit = 20) {
  const perCluster = await Promise.all(
    Object.values(pools).map((p) =>
      p.query(`SELECT * FROM orders ORDER BY created_at DESC LIMIT $1`, [limit])),
  );
  return perCluster.flatMap((r) => r.rows)
    .sort((a, b) => b.created_at.getTime() - a.created_at.getTime())
    .slice(0, limit);
}
```

### Cross-shard queries

A query that doesn't include the shard key, or that spans many key values, must ask every shard and merge the results (**scatter-gather**). It works, but its latency is the slowest shard's, every shard does work for every such query, and adding shards doesn't add capacity for it. Pagination and sorting across shards need each shard to return its top results and a merge step, and deep pages get expensive.

Options when a common query doesn't fit the shard key:

- **A second copy sharded by the other key:** `orders_by_merchant`, maintained from the change stream (8.9). Doubles writes, gives single-shard reads.
- **A global secondary index** or lookup table (6.3).
- **A search index or analytical store** for ad-hoc and reporting queries (5.15, 6.10).

### Cross-shard joins and transactions

**Joins:** a join between two tables on different shards means fetching from both and joining in the application or proxy. Avoid it by:

- **Co-locating related tables** on the same shard key, so `orders` and `order_items` for a customer are on the same shard and join locally (Citus calls these co-located tables).
- **Replicating small reference tables** (countries, currencies, plans) to every shard.
- **Denormalizing** the needed fields into the main table (6.1).

**Transactions:** a transaction across shards has no single database to make it atomic. Options are two-phase commit (atomic, but slow and blocking if the coordinator fails), sagas with compensating actions (not atomic, but available), or a distributed SQL database that does it for you at a latency cost (7.7). The best option is a shard key that keeps transactions on one shard. Transfers between two users on different shards are the classic case that can't be avoided, and are usually modeled as a ledger with a saga.

**Constraints and IDs:** unique constraints are enforced per shard only, so global uniqueness (usernames, emails) needs a lookup table sharded by that value. Auto-increment doesn't work across shards; use a distributed ID scheme (5.8). Embedding the logical shard number in the ID lets any service route by ID alone: Instagram's early IDs packed 41 bits of timestamp, 13 bits of logical shard ID and 10 bits of sequence into 64 bits.

### Resharding

Eventually shards fill up, or one gets hot, and data must move. With a fixed number of logical shards, moving means relocating whole logical shards between physical clusters, without changing which logical shard any key belongs to. The usual online process:

```mermaid
graph LR
  A["Step 1: snapshot logical shard to new cluster"] --> B["Step 2: stream changes from the log until caught up"]
  B --> C["Step 3: briefly pause writes for the shard, or verify it's fully caught up"]
  C --> D["Step 4: update shard map, route to new cluster"]
  D --> E["Step 5: verify, then delete the old copy"]
```

Pausing writes for one logical shard (a fraction of a percent of users) for a second or two is usually acceptable. Vitess, Citus and MongoDB's balancer automate variants of this; DynamoDB, Bigtable and CockroachDB split and move partitions automatically.

If the number of logical shards itself was too small, every key must be rehashed into a new layout, which means a full migration (6.11). That's why systems start with many more logical shards than they need, such as 1,024 on 4 machines.

### Vertical partitioning

Vertical partitioning splits by column or by function rather than by row:

- **By column:** move large or rarely read columns (a profile's bio and settings JSON, a product's long description) into a separate table, so the hot table is narrow and more of it fits in memory.
- **By function:** separate databases for separate domains (accounts, orders, catalog, analytics events), each sized and tuned for its workload. This is often the first real scaling step, and it aligns with service boundaries (8.4). Joins across the split become application-level.

It buys time but doesn't remove the limit: a single domain that outgrows one machine still needs horizontal sharding.

**Check yourself:** You shard orders by `customer_id`. The merchant dashboard shows "today's orders for my store". How many shards does that query touch, and what would you build so it touches one?

## Trade-offs

| Strategy | Gains | Costs |
|---|---|---|
| Range | Efficient range scans; natural auto-splitting | Hot spots on sequential keys; skew without size-based splits |
| Hash | Even distribution, simple | No cross-key range scans; needs logical shards or consistent hashing to rebalance |
| Directory | Move any key or tenant; isolate big tenants | Extra lookup; a critical, cached dependency |
| Geographic | Latency, residency, regional isolation | Uneven sizes; cross-region features; users who move |
| Sharding in the application | Full control; works with any database | Routing, resharding and cross-shard logic are yours to build |
| Sharding middleware (Vitess, Citus) or distributed SQL | Routing and resharding handled; SQL kept | Another system to run, or consensus latency per write |

The deeper trade: sharding converts a scaling limit into permanent complexity. Every feature from then on has to ask "which shard?", and every query that doesn't fit the key needs its own solution.

## Numbers to Know

- A single primary on large hardware: thousands to tens of thousands of writes per second and several TB (5.5); sharding is justified when estimates exceed that with headroom.
- Shard sizes: commonly kept to hundreds of GB up to a few TB, so backups, restores and replica rebuilds take hours, not days.
- Logical shards: typically 2^10 to 2^14 (Redis Cluster uses 16,384 hash slots), far more than physical nodes.
- `hash % N` going from N to N + 1 moves about N/(N + 1) of keys; a fixed logical-shard map or consistent hashing moves about 1/(N + 1).
- Scatter-gather latency: the maximum over all shards, so p99 grows with the number of shards.

## Gotchas

- **Sharding before trying indexes, replicas, caching and a bigger machine.** Sharding costs joins, transactions, unique constraints and a lot of engineering. Justify it with estimates showing write rate or data size beyond one well-tuned primary.
- **A shard key that creates hot spots.** Timestamps or sequential IDs with range partitioning send all writes to one shard; a celebrity ID or a huge tenant concentrates traffic on one shard under any scheme. Use hashing or bucketed prefixes for time-ordered keys, and handle hot keys explicitly with caching, key splitting or dedicated shards.
- **A key that forces frequent cross-shard joins.** If the main queries and transactions don't include the shard key, they become scatter-gather and distributed transactions. Choose the key from the dominant access pattern, co-locate related tables on the same key, and serve other patterns from a second copy or an index.
- **`hash % number_of_nodes`,** which moves almost all data when a node is added.
- **Assuming unique constraints and auto-increment still work globally.** They work per shard only.
- **Too few logical shards at the start,** making the first resharding a full data migration.
- **Watching cluster averages instead of per-shard metrics,** so a hot shard goes unnoticed.

**Check yourself:** For a design you know, name the shard key and list which important queries and transactions don't include it. What happens to each?

## Interview Questions

**Q (High): How do you choose a shard key?**

Answer: From the access patterns. It should have high cardinality, spread both data and traffic evenly, appear in nearly every important query so each goes to one shard, keep rows that change together in one transaction on the same shard, and never change for a given row. For a multi-tenant SaaS, `tenant_id`; for a chat system, `conversation_id`; for a social profile store, `user_id`. Then list what the key doesn't serve (merchant views of orders sharded by customer, for instance) and say how each is handled: a second copy sharded differently, a global index, or an analytical store.

The trap: a key that forces frequent cross-shard joins, or that's chosen for even distribution alone without checking the main queries include it.

**Q (High): When would you shard a relational database, and what would you try first?**

Answer: When estimates show the write rate or data size of one dataset beyond what a single well-tuned primary on large hardware can handle with headroom. Before that: fix slow queries and indexes, cache hot reads, add read replicas for read volume, scale the machine up, partition big tables inside the database for retention, archive cold data, and split unrelated workloads into separate databases. Each of those is far cheaper than sharding, which costs cross-shard joins, transactions, global unique constraints, and a permanent routing and resharding burden.

The trap: sharding before trying indexes, replicas, caching and a bigger machine, because the problem "sounds big".

**Q (High): You shard an events table by timestamp. What goes wrong?**

Answer: With range partitioning, all new events go to the partition holding the current time range, so one shard takes 100% of the writes while the others only serve old reads. The cluster's write capacity is one shard's. Fix: partition by a hash of a high-cardinality key such as `device_id`, keeping timestamp as a sort key within the partition; or add a hash bucket prefix, `(hash(device_id) % 16, timestamp)`, so writes spread across 16 ranges and a time-range read queries the 16 buckets in parallel and merges.

The trap: a shard key that creates hot spots. Timestamps and auto-increment IDs look evenly distributed over time but concentrate all current writes.

**Q (High): One user has 50 million followers and their shard is overloaded. What do you do?**

Answer: The key distributes evenly, but one key's traffic doesn't. For reads, cache the celebrity's data and replicate the cache entry across several cache nodes. For writes that pile onto that key (likes, follower counts), split them across sub-keys and sum on read (sharded counters). For fan-out (delivering their posts to 50 million timelines), switch celebrities from fan-out on write to fan-out on read (10.4). If it's a tenant rather than a user, move it to a dedicated shard through a directory.

The trap: resharding or adding shards, which doesn't help: the hot key still lives on exactly one shard.

**Q (Medium): Why is `hash(key) % N` a bad way to assign shards?**

Answer: Changing N, by adding or removing a node, changes the result for almost every key: going from 10 to 11 nodes moves about 91% of the data. Instead, hash into a fixed, large number of logical partitions (say 1,024) and keep a map from logical partition to physical node; adding a node moves only a few whole logical partitions. Or use consistent hashing with virtual nodes, which moves only about 1/(N + 1) of keys when an (N + 1)th node joins (7.1).

The trap: ignoring resharding in the initial design; the cost shows up as a full migration the first time capacity changes.

**Q (Medium): How do you handle a query that needs data from every shard?**

Answer: Scatter-gather: send it to every shard in parallel, have each return its partial result (top N, partial aggregate), and merge. That's fine for rare or internal queries, but its latency is the slowest shard's and its cost grows with the number of shards. For frequent queries, avoid it: maintain a second copy of the data sharded by the query's key (from the change stream), a global index, or a search or analytics store built for that query.

The trap: putting scatter-gather on a hot user-facing path, where p99 latency grows with every shard added.

**Q (Medium): Users are sharded by `user_id`. How do you guarantee usernames are unique across all shards?**

Answer: A unique index on each shard only checks that shard's rows, so two users on different shards can take the same name. Make the username itself the key of a separate lookup table, `usernames(username PRIMARY KEY, user_id)`, sharded by username, so all claims on one name land on one shard and its unique index decides. Sign-up first inserts the claim (an `INSERT ... ON CONFLICT DO NOTHING`, or a conditional put), then creates the user on the user's shard. The two writes aren't one transaction, so handle the gap: create the user only after the claim succeeds, and have a cleanup job release claims whose user was never created. Renames claim the new name before releasing the old one.

The trap: "add a unique index on username", which on a sharded table only enforces uniqueness within each shard, or checking every shard before inserting, which is slow and still races.

**Q (Medium): How do you move data when resharding, without downtime?**

Answer: With a fixed set of logical shards mapped to physical clusters, move one logical shard at a time: copy a snapshot to the target, stream ongoing changes from the source's log until the copy is caught up, briefly pause writes for that logical shard (or confirm it's fully caught up), switch the shard map so traffic goes to the new location, verify, and delete the old copy. Routers must pick up the new map quickly, and anything cached by the old location must be invalidated. Tools such as Vitess and MongoDB's balancer automate this.

The trap: planning to reshard by rehashing every key into a new layout, which turns rebalancing into a full migration.

**Q (Low): What is vertical partitioning, and when is it enough?**

Answer: Splitting by columns or by function instead of by rows: moving large or rarely used columns into a separate table so the hot table is narrow, or moving whole domains (accounts, orders, analytics events) into separate databases. It's often the first scaling step, since unrelated workloads stop competing for one machine and each database can be tuned separately. It's enough as long as each domain fits on one primary; a single domain that outgrows one machine still needs horizontal sharding.

The trap: assuming vertical splits scale indefinitely; they just give each domain its own single-machine limit.

## Self-Assessment

- [ ] Explain range, hash, directory and geographic partitioning, with a strength and weakness of each.
- [ ] Choose a shard key for a given design and list which queries and transactions it doesn't serve, with a plan for each.
- [ ] Identify hot shards from timestamps and celebrity keys, and fix each.
- [ ] Explain why `hash % N` fails and how logical shards or consistent hashing fix it.
- [ ] Walk through an online move of a logical shard.
- [ ] List the steps to try before sharding, and the estimate that would justify it.

## Links

- **Builds on:** [5.5 Databases: SQL vs NoSQL](../phase-05-building-blocks/05-sql-vs-nosql.md), [6.7 Replication](07-replication.md)
- **Deeper in:** [7.1 Consistent hashing](../phase-07-distributed-systems/01-consistent-hashing.md), [10.2 Scaling writes](../phase-10-scaling-patterns/02-scaling-writes.md), [10.3 Hot keys and the celebrity problem](../phase-10-scaling-patterns/03-hot-keys.md), [7.7 Distributed transactions](../phase-07-distributed-systems/07-distributed-transactions.md), [5.8 Unique ID generator](../phase-05-building-blocks/08-unique-id-generator.md)
- **Used in:** [11.1 TinyURL](../phase-11-design-problems/01-tinyurl.md), [11.3 Twitter](../phase-11-design-problems/03-twitter.md), [11.5 Instagram](../phase-11-design-problems/05-instagram.md), [11.7 Typeahead suggestion](../phase-11-design-problems/07-typeahead.md), [11.18 Leaderboard](../phase-11-design-problems/18-leaderboard.md), [11.22 Google Maps](../phase-11-design-problems/22-google-maps.md)
- **Next:** [6.9 Geospatial indexing](09-geospatial-indexing.md)
