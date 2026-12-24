# 6.1 Data modeling

## Quick Reference

| | |
|---|---|
| Start from | The access patterns: each query, its inputs, its volume and how fresh it must be. Entities come second |
| Relational default | Normalize (one fact in one place), then denormalize a specific read path only when a measured query needs it |
| NoSQL default | One table, or one item collection, per access pattern; data is duplicated on purpose, and every copy has a sync plan |
| Keys | The primary key decides how data is found and, in a distributed store, where it lives; pick it from the dominant query |
| Biggest trap | Drawing the entities and their relationships without listing the queries, then discovering the main screen needs six joins or a full scan |

## What Is This?

Data modeling is deciding how a system's information is split into tables, documents or items, what their keys are, and which facts are stored once and which are copied. It's the step between "we have users, orders and products" and "here is the table that serves the order history page in one read."

In a relational database the model is mostly about the data itself: you describe the entities and relationships correctly, and the database's query planner finds a way to answer whatever is asked. In most NoSQL stores the model is about the queries: the database can only answer questions its keys were designed for, so the tables are shaped around how they'll be read.

In an interview, the data model is where vague designs get exposed. "We store posts in a database" says nothing; "posts are partitioned by author ID and clustered by creation time descending, so a profile page is one partition read" shows you know how the main query is served.

## Why Does It Exist?

The same information can be stored in many shapes, and the shape decides what is cheap and what is expensive:

- Store each fact once and the data can't contradict itself, but showing one screen may need several joins.
- Store everything a screen needs in one record and the screen is one read, but changing a fact means finding and updating every copy.
- Pick a key that matches the main query and it's a single lookup; pick one that doesn't and the same query scans everything, or in a distributed store asks every node.

At small scale almost any model works, because a full scan of ten thousand rows is fast. At large scale the model is the difference between one disk read and a million. And the model is expensive to change once data is in it (6.11), so it's worth getting the main access patterns right up front.

**Check yourself:** A chat app stores messages in a table keyed by message ID. The main screen shows the latest 50 messages in a conversation. What does that query cost as the table grows to billions of rows, and what key would make it cheap?

## How It Works

### Step 1: list the access patterns

Before drawing any tables, write down each operation the system performs:

| # | Access pattern | Input | Output | Volume | Freshness |
|---|---|---|---|---|---|
| 1 | Show a conversation | conversation ID | latest 50 messages, newest first | 20k/s | must include the user's own just-sent message |
| 2 | Send a message | conversation ID, sender, text | new message | 5k/s | — |
| 3 | List a user's conversations | user ID | conversations by last activity | 3k/s | a few seconds stale is fine |
| 4 | Search a user's messages | user ID, text | matching messages | 50/s | minutes stale is fine |

This table drives everything else. Pattern 1 needs messages grouped by conversation and sorted by time. Pattern 3 needs a per-user list sorted by last activity, which isn't a property of any single message. Pattern 4 is full-text search, which belongs in a search index (5.15), not the main store. The volumes tell you which patterns must be a single read and which can afford a join or an index scan.

### Step 2: identify entities and relationships

Now the entities: users, conversations, messages, and the membership relationship between users and conversations. Note the cardinality of each relationship and, importantly, how large "many" gets:

- **One-to-one:** a user and their settings. Usually the same row or document, unless one side is large or rarely read.
- **One-to-many:** a conversation and its messages. Bounded or unbounded? A conversation can have millions of messages, so they can't be embedded in the conversation record.
- **Many-to-many:** users and conversations. Needs a separate membership record (a join table, or two copies keyed each way).

### Step 3: normalize, then decide what to denormalize

**Normalization** means each fact is stored in exactly one place. A user's display name lives in the users table; messages store the sender's user ID, not their name. Changing the name is one update, and nothing can disagree with it. The normal forms (1NF, 2NF, 3NF) formalize this, but the working rule is: if a value depends on something other than this row's key, it belongs in another table.

**Denormalization** means deliberately storing a fact in more than one place so a read doesn't need a join or a second lookup. Examples: storing `last_message_at` and a preview on the conversation row so the conversation list (pattern 3) needs no scan of messages; storing the author's name on each post in a feed.

Denormalization is a trade: faster reads for more expensive, more complicated writes, and the risk of copies disagreeing. Every denormalized field needs an answer to "when the original changes, how does this copy get updated, and how stale may it be?" The options:

| Sync approach | How | Staleness | Use when |
|---|---|---|---|
| Same transaction | Update the original and the copies in one database transaction | None | Copies are few and in the same database |
| Asynchronous from the change stream | A consumer of the outbox or change data capture (8.9) updates the copies | Seconds | Copies are many, in other tables or other stores |
| Batch reconciliation | A periodic job recomputes the copies from the source | Minutes to hours | Counts and summaries where drift is tolerable |
| Never update | The copy is a historical snapshot, not a cache | — | The value should be frozen: the price on an order, the address a parcel was shipped to |

The last row matters: storing the price on an order line isn't denormalization at all. The order should record what the customer paid, even if the product's price changes later. Ask whether a copy is meant to follow the original or to record what it was at the time.

### Relationships in different kinds of store

**Relational.** One-to-many is a foreign key on the "many" side (`messages.conversation_id`). Many-to-many is a join table (`memberships(user_id, conversation_id, joined_at)`), with an index for each direction you query. The database enforces the relationships with foreign keys and joins them at read time.

**Document.** The main decision is embed or reference:

| Embed (nest inside the parent document) | Reference (store an ID, fetch separately) |
|---|---|
| Read together with the parent almost every time | Often read on its own |
| Bounded and small (an order's line items, a user's three addresses) | Unbounded or large (a post's comments, a conversation's messages) |
| Owned by the parent; no one else points to it | Shared by many parents (a product referenced by many orders) |
| Changes with the parent | Changes independently and often |

An embedded array that grows without limit is a classic failure: documents have size limits (16 MB in MongoDB), and every update rewrites a growing document.

**Wide-column (Cassandra, ScyllaDB, Bigtable).** There are no joins, and queries must give the partition key. So you design one table per query, and duplicate data across them. Many-to-many becomes two tables: `conversations_by_user` (partition key `user_id`) and `members_by_conversation` (partition key `conversation_id`). A write that changes membership writes both.

```mermaid
graph LR
  subgraph REL["Relational"]
    U[users] --- M[memberships<br/>user_id, conversation_id]
    M --- C[conversations]
    C --- MSG[messages<br/>conversation_id FK]
  end
  subgraph WC["Wide-column: one table per query"]
    T1[messages_by_conversation<br/>PK: conversation_id, bucket<br/>CK: message_id DESC]
    T2[conversations_by_user<br/>PK: user_id<br/>CK: last_activity DESC]
    T3[members_by_conversation<br/>PK: conversation_id<br/>CK: user_id]
  end
```

### Modeling for a wide-column store

A Cassandra table's primary key has two parts:

- The **partition key** decides which nodes store the row. All rows with the same partition key live together and can be read in one request.
- The **clustering columns** decide the sort order of rows inside the partition, which makes range reads ("the latest 50", "everything between Monday and Friday") cheap.

The rules that follow:

1. Every query must specify the full partition key. Anything else scans the cluster.
2. Rows a query needs together must share a partition key.
3. Partitions must not grow without limit. A rough ceiling is around 100 MB or 100,000 rows per partition; beyond that, reads, repairs and compaction suffer.
4. Partition keys must spread load. One partition gets all its traffic on the same few replicas.

For messages, partitioning by `conversation_id` alone breaks rule 3 for a busy group chat. The fix is a **bucket**: partition by `(conversation_id, month)` or by a bucket number derived from the message ID, and have the reader walk back through buckets until it has 50 messages.

```sql
CREATE TABLE messages_by_conversation (
  conversation_id uuid,
  bucket          int,        -- e.g. yyyymm, bounds partition size
  message_id      timeuuid,   -- time-ordered, unique
  sender_id       uuid,
  body            text,
  PRIMARY KEY ((conversation_id, bucket), message_id)
) WITH CLUSTERING ORDER BY (message_id DESC);
```

### Single-table design in DynamoDB

DynamoDB has the same constraints (partition key plus optional sort key, no joins), plus a pricing model where each request costs money. Single-table design puts several entity types into one table, using generic key attributes (`PK`, `SK`) filled with prefixed values, so that items queried together share a partition key and come back in one `Query` call:

| PK | SK | Attributes |
|---|---|---|
| `USER#42` | `PROFILE` | name, email |
| `USER#42` | `ORDER#2026-12-01#9001` | total, status |
| `USER#42` | `ORDER#2026-12-09#9002` | total, status |
| `ORDER#9001` | `ITEM#1` | product ID, quantity, price |
| `ORDER#9001` | `ITEM#2` | product ID, quantity, price |

`Query PK = USER#42` returns the profile and every order in date order. `Query PK = USER#42 AND begins_with(SK, "ORDER#2026-12")` returns December's orders. Global secondary indexes (6.3) with their own generic keys (`GSI1PK`, `GSI1SK`) serve other access patterns, such as orders by status.

The benefits are fewer round trips and fewer tables to provision. The costs are real: the table is hard to read without the access-pattern list beside it, adding a new access pattern often means backfilling a new index or rewriting items, and analytics need an export to another system. Many teams use a few tables, one per aggregate, and get most of the benefit.

### Choosing primary keys

The primary key identifies a row; in a distributed store it also places it. Choices:

- **Natural key** (an email, an ISBN): meaningful, but can change (people change email addresses) or turn out not to be unique. Better as a unique constraint than as the primary key.
- **Auto-increment integer:** compact and ordered, so B-tree inserts go to the end of the index. But it needs one central counter, which doesn't work across shards, and it leaks business volume (order 10,452 tells a competitor how many orders you have).
- **Random UUID (v4):** generated anywhere with no coordination. But random keys insert all over the B-tree, splitting pages and keeping the whole index hot in memory (6.3), and they're 16 bytes in every index that references them.
- **Time-ordered unique IDs** (UUIDv7, ULID, Snowflake-style IDs, 5.8): generated without coordination, and roughly ordered by creation time, so inserts stay at the end of the index and "newest first" sorts by the ID. The usual best default for new systems.

In a distributed store, separate two decisions: the **partition key** (spread load evenly, group what's read together; high cardinality, no hot values) and the **unique ID** (identify the row). A time-ordered ID makes a fine clustering column but a poor partition key on its own, because all of the current writes share a similar prefix and, in range-partitioned stores, land on the same partition (6.8).

### Time-series data

Metrics, events, sensor readings, logs, prices: data that arrives in time order, is almost never updated, and is mostly read by recent time range. It shapes the model in specific ways:

- **Partition by source and time bucket:** `(sensor_id, day)` or `(metric_name, hour)`, so each partition is bounded and "the last six hours for this sensor" reads a few partitions.
- **Cluster by timestamp** within the partition, usually descending.
- **Write-once, append-only:** no updates means no lost-update problems and works well with LSM-tree storage (6.4).
- **Expire old data** with TTLs, or by dropping whole time partitions (dropping a daily table or partition is instant; deleting billions of rows one by one is not).
- **Roll up** raw points into per-minute and per-hour aggregates for long-range queries, keeping raw data for days and rollups for years.

At scale, a dedicated time-series database (TimescaleDB, InfluxDB, Prometheus for metrics) does the bucketing, compression and rollups for you (6.2).

### A worked example in TypeScript

The conversation-list pattern from Step 1, kept in sync when a message is sent. In a relational database, the denormalized `last_message_at` and preview are updated in the same transaction as the insert. They live on the conversation row, so the list is `memberships` joined to `conversations` on an index, sorted by `last_message_at`. Copying them onto every membership row instead would make each message in a 5,000-member group update 5,000 rows, and concurrent senders would queue on those row locks:

```typescript
async function sendMessage(conversationId: string, senderId: string, body: string) {
  await db.transaction(async (tx) => {
    const messageId = newUuidV7();
    await tx.query(
      `INSERT INTO messages (id, conversation_id, sender_id, body) VALUES ($1, $2, $3, $4)`,
      [messageId, conversationId, senderId, body],
    );
    // Denormalized copy for the conversation list; same transaction, so never stale.
    // One row per conversation, not one per member: the list query joins memberships to it.
    await tx.query(
      `UPDATE conversations
          SET last_message_at = now(), last_message_preview = left($2, 80)
        WHERE id = $1`,
      [conversationId, body],
    );
  });
}
```

In a wide-column store the same write touches `messages_by_conversation` and one `conversations_by_user` row per member, in different partitions with no multi-partition transaction. The usual approach is to write the message first (the source of truth), then update the per-user rows from a queue consumer that retries until it succeeds, accepting that the conversation list is a second behind.

**Check yourself:** A group chat has 5,000 members. Every message updates `conversations_by_user` for each member. What does that do to write volume, and what would you change?

## Trade-offs

| Choice | Gains | Costs |
|---|---|---|
| Normalized relational model | One source for each fact, no sync bugs, any new query possible | Joins on read; reads get slower as data grows unless indexed well |
| Denormalized read model | One read per screen, predictable latency | Write amplification, a sync mechanism per copy, possible drift |
| Embedding in documents | The whole object in one read and one atomic write | Large documents, unbounded growth, duplication when shared |
| Referencing in documents | Small documents, independent updates | Extra reads (an application-side join), no cross-document atomicity by default |
| Table per query (wide-column) | Every query is one partition read at any scale | New queries need new tables and backfills; every write fans out to several tables |
| Single-table design (DynamoDB) | Fewest round trips, fewest tables | Hard to understand and evolve; tightly bound to today's access patterns |

A useful default for interviews: model the source of truth in normalized form, then add denormalized read models (a cache, a materialized view, a search index, a per-user feed table) for the hot read paths, each fed from the source by a named mechanism.

## Numbers to Know

- Cassandra partitions: aim for under about 100 MB and under about 100,000 rows; past that, latency and repair costs rise.
- DynamoDB: items up to 400 KB; a single partition handles roughly 3,000 reads and 1,000 writes per second (in capacity units), so a hot partition key caps throughput regardless of table size.
- MongoDB documents: up to 16 MB, but documents much over a few hundred KB are usually a modeling smell.
- Key sizes: a 64-bit integer or Snowflake ID is 8 bytes; a UUID is 16 bytes, stored as binary; a UUID stored as a 36-character string wastes more than double that in every index.

## Gotchas

- **Modeling entities without listing the queries.** An entity-relationship diagram is correct and still useless if the main screen needs six joins at 20,000 requests per second, or a scan of a table with no matching key. List the access patterns with volumes first, then design tables that serve each one, and walk each query through the model to show which key or index it uses.
- **Denormalizing without a plan to keep copies in sync.** Every duplicated field needs a named sync path (same transaction, change stream consumer, batch repair, or "frozen on purpose") and a stated staleness. Without one, copies drift and nothing brings them back.
- **Designing Cassandra or DynamoDB tables like SQL tables.** Normalized tables with foreign keys, then querying by non-key fields, either fails outright or scans every partition. In these stores, the partition key must be in every query, related data that's read together must share a partition, and there's one table (or index) per access pattern.
- **Unbounded growth inside one record.** An array of followers in a user document, or every message of a conversation in one Cassandra partition, works in testing and breaks with the first popular account.
- **Random UUIDs as clustered primary keys** in B-tree databases (InnoDB stores the table in primary-key order): inserts land on random pages, causing page splits and a larger working set. Prefer a time-ordered ID.
- **Treating a historical snapshot as a denormalized copy** and "fixing" it: the price on an old order should not change when the catalog price does.

**Check yourself:** Pick a design you know and name every field stored in more than one place. For each, say how it's kept in sync and how stale it can be.

## Interview Questions

**Q (High): You're asked to design the database for a new feature. What do you do first?**

Answer: List the access patterns: each read and write, the inputs it has, what it returns and in what order, its peak volume, and how fresh it must be. Only then identify entities and relationships, choose the store, and design keys so each high-volume pattern is a single key lookup or index range scan. Finally, walk each pattern through the model out loud and name the key or index it uses.

The trap: modeling entities without listing the queries. A clean entity diagram can still need a six-way join on the hottest page, and the interviewer will ask how the main query is served.

**Q (High): When would you denormalize, and what does it cost?**

Answer: When a specific, high-volume read is too slow or too expensive with joins or multiple lookups, and the data it copies changes rarely compared with how often it's read: an author name on feed items, a last-message preview on a conversation list, a running count. The costs are more work per write (every copy updated), more storage, and the risk of copies disagreeing. So each copy needs a sync plan: update it in the same transaction if it's in the same database, otherwise from the change stream (outbox or CDC) with retries, or recompute it in batch, and state how stale it may be.

The trap: denormalizing without a plan to keep copies in sync. "We'll also store the name on the post" is half an answer; the other half is what happens when the user renames themselves.

**Q (High): How would you model messages for a chat app in Cassandra?**

Answer: Start from the main query: the latest N messages of a conversation, newest first, then page backwards. So the table is partitioned by conversation and clustered by a time-ordered message ID descending. Because a busy conversation would make one partition grow forever, add a time bucket to the partition key: `PRIMARY KEY ((conversation_id, bucket), message_id)`, where the bucket is, say, the month. The reader queries the current bucket and walks back to earlier buckets until it has enough messages. The user's conversation list is a separate table, `conversations_by_user`, partitioned by user and clustered by last activity, updated whenever a message is sent.

The trap: designing Cassandra or DynamoDB tables like SQL tables, with a messages table keyed by message ID and a "WHERE conversation_id = ?" query, which isn't allowed without the partition key, or a single unbounded partition per conversation.

**Q (Medium): In a document database, when do you embed related data and when do you reference it?**

Answer: Embed when the child is read with the parent almost every time, is bounded in size, belongs only to that parent, and changes with it: an order's line items, a user's addresses. Reference when the child is unbounded (a post's comments), shared by many parents (a product in many orders), large, or updated independently and often. Embedding gives one read and an atomic update of the whole thing; referencing keeps documents small but needs extra reads and gives no atomicity across documents unless you use multi-document transactions.

The trap: embedding a list that grows without limit, such as all comments or all followers. It hits the document size limit, and every append rewrites a growing document.

**Q (Medium): What should the primary key of an orders table be?**

Answer: A system-generated, time-ordered unique ID, such as a UUIDv7 or a Snowflake-style 64-bit ID. It can be generated on any server without coordination (which matters once there are shards), it inserts at the end of a B-tree index instead of at random places, it sorts by creation time, and it doesn't reveal order volume the way a sequential integer does. Natural attributes like an external order number get a unique constraint instead. If the table is sharded, the shard key is a separate decision, probably the customer ID, so a customer's orders live together.

The trap: making the order ID the shard key as well, because it's unique. Then a customer's order history is spread across every shard, and the most common query becomes scatter-gather.

**Q (Medium): What is single-table design in DynamoDB, and when would you avoid it?**

Answer: Storing several entity types in one table with generic partition and sort keys, so that items accessed together share a partition key and come back in one `Query`: a user's profile and orders under `PK = USER#42`, sorted by `SK`. It minimizes round trips. Avoid it when access patterns are still changing (every new pattern may need a new index or a rewrite of items), when the team will struggle to understand an opaque table, or when the data needs ad-hoc or analytical queries. A table per aggregate often gets most of the benefit with less complexity.

The trap: adopting it because it's described as best practice, before the access patterns are stable enough to design keys around.

**Q (Low): How would you model a high-volume time-series workload, such as readings from a million sensors every ten seconds?**

Answer: Writes are append-only, about 100,000 per second, and reads are mostly "this sensor, this time range". Partition by `(sensor_id, day)` so partitions stay bounded and a range read touches one or two partitions; cluster by timestamp. Expire raw data after a retention window by TTL or by dropping whole time partitions. Precompute per-minute and per-hour rollups for long-range dashboards. An LSM-based store or a time-series database fits, because the writes are sequential and never updated.

The trap: partitioning by time alone (all current writes hit one partition) or by sensor alone (partitions grow forever).

## Self-Assessment

- [ ] Write an access-pattern table (input, output, volume, freshness) for a feature before drawing any tables.
- [ ] Explain normalization and denormalization, and give a sync plan and staleness bound for every denormalized field in a design.
- [ ] Model a one-to-many and a many-to-many relationship in a relational, a document and a wide-column store.
- [ ] Design a Cassandra or DynamoDB table with a bounded partition key and a clustering key that serves a "latest N" query.
- [ ] Choose a primary key, and explain why time-ordered IDs beat random UUIDs in a B-tree.

## Links

- **Builds on:** [5.5 Databases: SQL vs NoSQL](../phase-05-building-blocks/05-sql-vs-nosql.md)
- **Deeper in:** [6.3 Indexing](03-indexing.md), [6.8 Sharding and partitioning](08-sharding-and-partitioning.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [5.8 Unique ID generator](../phase-05-building-blocks/08-unique-id-generator.md)
- **Used in:** [11.12 Yelp (proximity service)](../phase-11-design-problems/12-yelp.md), [11.16 Hotel booking](../phase-11-design-problems/16-hotel-booking.md), [11.23 Quora](../phase-11-design-problems/23-quora.md), [11.30 Google Calendar](../phase-11-design-problems/30-google-calendar.md), [11.33 ChatGPT](../phase-11-design-problems/33-chatgpt.md)
- **Next:** [6.2 NoSQL families](02-nosql-families.md)
