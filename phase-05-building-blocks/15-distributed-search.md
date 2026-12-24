# 5.15 Distributed search

## Quick Reference

| | |
|---|---|
| Core structure | Inverted index: for each term, the list of documents containing it (Lucene, under Elasticsearch and OpenSearch) |
| Text processing | Analyzers tokenize and normalize text (lowercase, stemming, synonyms) the same way at index and query time |
| Scaling | Shard by document; each query is scattered to every shard and the results gathered and merged |
| Ranking | BM25 by default: rarer terms count more, repeated terms count less and less, long documents are normalized |
| Biggest trap | Treating the search index as the source of truth, or writing to it separately from the database instead of feeding it from a change stream |

## What Is This?

A search system answers "find documents matching these words, best matches first" over large collections: products, posts, messages, logs, help articles. A relational database's `LIKE '%term%'` scans every row and can't rank by relevance; a B-tree index (6.3) helps only with prefix matches on whole values. Search engines use a different structure, the inverted index, which makes finding every document containing a word fast regardless of collection size, and they score each match for relevance.

Distributed search spreads that index over many machines so it can hold billions of documents and serve many queries per second. Elasticsearch and its fork OpenSearch, both built on the Lucene library, are the common choices; Solr, Vespa and managed services fill the same role.

## Why Does It Exist?

Users expect to type a few words and get relevant results in milliseconds, with typos forgiven, word forms matched ("running" finds "run"), filters ("in stock, under $50") and facets ("brand: 12 results"). None of that fits the database's indexes, and running it on the primary database would put a heavy, unpredictable read workload on the system of record.

So search becomes a separate, derived store: a copy of the data reshaped for text retrieval and ranking, updated from the source of truth, scaled independently, and allowed to be slightly behind.

**Check yourself:** Why can't a B-tree index on a `title` column answer "titles containing the word 'wireless'" efficiently?

## How It Works

```mermaid
graph LR
  DB[(Primary database)] -->|change stream / outbox| K[[Kafka]]
  K --> IX[Indexer: build documents, analyze text]
  IX --> ES[(Search cluster: shards + replicas)]
  U[User query] --> API[Search API]
  API --> ES
  API -->|hydrate details if needed| DB
```

### The inverted index

For each document, the text is broken into terms. The index stores, for each term, a **posting list**: the IDs of documents containing it, usually with term frequency and positions.

| Term | Posting list |
|---|---|
| wireless | 2, 5, 9, 14 |
| headphones | 2, 9, 31 |
| noise | 9, 14 |

The query "wireless headphones" looks up both posting lists and intersects them (documents 2 and 9). Posting lists are sorted and compressed, so intersections are fast merges. Positions allow phrase queries ("noise cancelling" as adjacent words).

Lucene builds the index as immutable **segments**: new documents go into an in-memory buffer, which is periodically written out as a new segment (a **refresh**, every second by default in Elasticsearch), after which they become searchable. Segments are merged in the background, much like LSM compaction (6.4). An update is a delete plus a re-insert, and deleted documents are only removed when segments merge. This is why search indexes are **near real-time**, not instantly consistent, and why heavy update rates cost merge work.

### Tokenizing and analyzers

An **analyzer** turns text into terms, in three stages:

1. **Character filters:** strip HTML, normalize characters.
2. **Tokenizer:** split into tokens, by whitespace and punctuation, or with language-specific rules (Chinese and Japanese need dictionary-based segmentation, since words aren't separated by spaces).
3. **Token filters:** lowercase, remove accents, remove stop words ("the", "and"), **stemming** ("running", "runs" → "run"), synonyms ("tv" → "television"), n-grams for partial matching and autocomplete.

The same analyzer must be applied at index time and query time, or the query's terms won't match the stored ones. Changing an analyzer changes the stored terms, so it requires reindexing. Fields that shouldn't be analyzed, like IDs, status values and tags used for exact filtering, are indexed as keywords.

### The indexing pipeline

Documents in the search index are usually not copies of database rows: they're **denormalized** for search, with a product document including its brand name, category path, price, stock status and review score, gathered from several tables. The pipeline:

1. Capture changes from the source of truth, using change data capture from the database log or a transactional outbox (8.9), published to a topic (5.12).
2. An indexer consumes the changes, fetches any related data, builds the search document and writes it to the index, using the entity ID as the document ID so repeated writes overwrite rather than duplicate.
3. Bulk writes in batches for throughput.

For a full rebuild (new analyzer, new mapping, corruption), build a new index from the source of truth (a database snapshot plus replay of changes since), then switch an **alias** from the old index to the new one atomically. Queries use the alias, so the switch is invisible.

### Keeping the index in sync with the database

The index is a derived copy, so the source of truth must stay in the database and the index must follow it reliably. The mistake to avoid is the **dual write**: application code that writes to the database and then to the search index. If the second write fails, or the process crashes between them, or two updates race and arrive in the wrong order, the index silently disagrees with the database, and nothing repairs it.

Instead:

- **Change data capture or an outbox** (8.9): the database commit is the only write the application makes; the change stream delivers every committed change, in order per entity, to the indexer, which retries until it succeeds.
- **Idempotent, ordered updates:** use the entity ID as the document ID, and a version number (Elasticsearch's external versioning) so an older change arriving late doesn't overwrite a newer one.
- **Reconciliation:** periodically compare counts or checksums between database and index, and reindex what differs.
- **Product design for lag:** a new or edited item may take a second or more to appear in search. If a user must see their own change immediately, show it from the database on their screen.

### Sharding by document vs by term

To spread the index across machines, there are two ways to split it:

- **Document-based (local) partitioning:** each shard holds a complete inverted index for a subset of documents. Indexing touches one shard per document. Every query goes to every shard (scatter), each returns its top results, and a coordinator merges them (gather). This is what Elasticsearch, OpenSearch and Solr do.
- **Term-based (global) partitioning:** each shard holds the full posting lists for a subset of terms ("a" to "f" on shard 1). A query only goes to the shards owning its terms, but multi-term queries must combine posting lists across shards, which is heavy network traffic, and indexing one document updates many shards. Rarely used in practice.

Document partitioning wins because indexing is simple and load is even; its cost is that every query touches every shard.

In Elasticsearch and OpenSearch, an index's number of primary shards is fixed when the index is created, because each document's shard is `hash(routing key) % primaries`. Changing it means the `_split` or `_shrink` APIs (multiples and factors only) or a full reindex into a new index behind an alias. So size primaries for expected growth (aiming at the 10–50 GB per shard guideline), or use time-based indexes, where each new day or month gets a new index with its own shard count. Shards are replicated: replicas give availability and serve queries in parallel, so read throughput scales with replicas while index size and write throughput scale with shards.

### Scatter-gather queries

```mermaid
sequenceDiagram
  participant C as Coordinator node
  participant S1 as Shard 1
  participant S2 as Shard 2
  participant S3 as Shard 3
  C->>S1: query, top 10
  C->>S2: query, top 10
  C->>S3: query, top 10
  S1-->>C: 10 IDs + scores
  S2-->>C: 10 IDs + scores
  S3-->>C: 10 IDs + scores
  Note over C: merge, keep global top 10
  C->>S1: fetch documents for chosen IDs
  C->>S3: fetch documents for chosen IDs
```

The query phase collects IDs and scores from every shard; the fetch phase retrieves the full documents only for the final top results. Consequences:

- **Latency is the slowest shard's latency** (3.4's tail amplification). One slow node, a long GC pause or a hot shard slows every query. More shards means more chances of a slow one.
- **Deep pagination is expensive:** page 1,000 at 10 results per page (results 9,991–10,000) requires each shard to return its top 10,000, and the coordinator to sort `shards × 10,000` entries to keep 10. Cost grows with page depth and shard count. Elasticsearch caps `from + size` at 10,000 by default. Use **cursor-style pagination** instead: `search_after` with the sort values of the last result, so each shard returns only the next page. For full exports, use a point-in-time snapshot with `search_after`, or read from the database or a data export rather than the search API.
- **Routing** can avoid scatter for some workloads: if every query is within one tenant, route documents and queries by tenant ID, so a query hits only that tenant's shard.

### Ranking: BM25 basics

Relevance scoring decides which matches come first. The default in Lucene-based engines is **BM25**, which scores a document for each query term by:

- **Term frequency (TF):** more occurrences of the term in the document score higher, with diminishing returns: the tenth occurrence adds much less than the second.
- **Inverse document frequency (IDF):** terms that are rare across the collection count more. "Headphones" is more informative than "black".
- **Length normalization:** a match in a short title counts more than the same match in a 5,000-word page.

Scores for each query term are summed. On top of text relevance, real systems boost by field (a title match beats a body match), freshness, popularity, ratings, personalization and business rules, often with a second-stage re-ranker (a learned model over the top few hundred results). Since IDF is computed per shard by default, small or skewed shards can score slightly inconsistently; the `dfs_query_then_fetch` search type gathers global term statistics first, at the cost of an extra round trip.

Many systems now combine BM25 with vector similarity (hybrid search), covered in 5.19.

### Filters, facets and aggregations

Structured filters (`in_stock = true`, `price < 50`, `category = audio`) don't affect scoring and are cached as bitsets, so they're cheap. Aggregations compute facets ("brands: Sony 120, Bose 85") and statistics over the matching documents. They're computed per shard and merged; some, like top terms with exact counts across shards, are approximate by default.

**Check yourself:** A product listing page shows page 500 of results, 20 per page, on a 20-shard index. How many entries must each shard return and the coordinator sort?

## Trade-offs

- **Search engine vs database full-text search:** Postgres full-text search (tsvector with a GIN index) is enough for modest collections and simple relevance, with no separate system to sync. A dedicated engine offers better relevance tuning, analyzers, facets and horizontal scale, at the cost of a second store to keep in sync and operate.
- **More shards vs fewer:** more shards allow more data and parallel indexing, but each query fans out further, adding coordination cost and tail latency; very many small shards waste memory and slow the cluster's metadata handling.
- **Refresh interval vs indexing throughput:** a 1-second refresh makes changes searchable quickly but creates many small segments; a longer interval during bulk loads raises indexing throughput.
- **Denormalized documents vs freshness:** embedding related data (brand name, rating) makes queries fast and simple, but a change to the related data (a brand rename) must update every document containing it.

## Numbers to Know

- Default refresh interval (Elasticsearch): 1 second, so new documents are searchable after about a second.
- Recommended shard size: roughly 10–50 GB per shard.
- Default pagination cap: `from + size` ≤ 10,000.
- Typical query latency: tens of milliseconds for well-designed queries; p99 is driven by the slowest shard.
- Index size: often similar to, or larger than, the raw text, depending on stored fields, positions and n-grams.

## Gotchas

- Using the search index as the primary database: search engines are near real-time, have weaker durability and consistency guarantees than a database, need reindexing when mappings change, and lose data in ways a database doesn't. Keep the source of truth in the database and treat the index as rebuildable.
- Writing to the database and the index separately: a failure or crash between the two writes, or two updates racing, leaves them permanently out of sync. Feed the index from the database's change stream (CDC or outbox), with idempotent, versioned writes.
- Deep pagination across shards: page N makes every shard return N × page-size results for the coordinator to sort. Use `search_after` cursors, cap page depth, and use exports for bulk access.
- Different analyzers at index and query time, so queries silently match nothing.
- Changing an analyzer or mapping without reindexing, so old and new documents are indexed differently.
- Too many tiny shards, which slow the cluster for no benefit.
- Picking the primary shard count without planning for growth: it's fixed at index creation, so outgrowing it means a split or a full reindex.

**Check yourself:** A product is marked out of stock in the database, but search keeps showing it as available. List three places in the pipeline where that could go wrong.

## Interview Questions

**Q (High): How do you keep a search index in sync with the primary database?**

Answer: Make the database the only thing the application writes, and feed the index from the database's change stream. Use change data capture from the write-ahead log or binlog (Debezium) or a transactional outbox table written in the same transaction (8.9), published to Kafka. An indexer consumes changes, builds denormalized documents and writes them using the entity ID as the document ID, with the row's version for external versioning so late, out-of-order changes are ignored. It retries until success, so every committed change eventually reaches the index. Add periodic reconciliation between database and index, a full rebuild path using a new index and an alias swap, and accept, in the product, that search is about a second behind.

The trap: writing to the database and the index separately. Any failure between the two writes leaves the index wrong with no mechanism to fix it.

**Q (High): Why shouldn't the search index be the system of record?**

Answer: It's built for retrieval, not as a source of truth. Documents become visible after a refresh, not on write; durability and consistency guarantees during node failures are weaker than a database's, and replicas can briefly disagree; there are no multi-document transactions; changing an analyzer or mapping requires reindexing all data, which needs a source to reindex from; and it's routine to delete and rebuild an index after a bad mapping or corruption. Keep authoritative data in a database, and make the index fully rebuildable from it.

The trap: using the search index as the primary database because it already holds all the fields. The first mapping change or cluster incident shows there's nothing to rebuild from.

**Q (High): A user requests page 2,000 of search results. Why is that expensive, and how should pagination work?**

Answer: Results are spread across shards. To return results 39,981–40,000, each shard must find and return its own top 40,000, because any of them could be in the global range, and the coordinator must merge `shards × 40,000` entries to keep 20. Cost grows with page depth times shard count, in memory and CPU. Elasticsearch blocks `from + size` beyond 10,000 by default for this reason. Use `search_after`: each request passes the sort values of the last result seen, so each shard returns only the next 20 after that point. Cap how deep users can page (few people go past page 10), and use a point-in-time snapshot with `search_after`, or a database export, for bulk access.

The trap: deep pagination across shards with offset-based paging, which looks fine in testing with one shard and small offsets.

**Q (Medium): How does an inverted index work, and why is it fast?**

Answer: Each document's text is analyzed into terms, and the index stores, for each term, a sorted list of document IDs containing it (with frequencies and positions). A query looks up the posting lists of its terms and combines them: intersection for AND, union for OR, position checks for phrases. Because lists are sorted and compressed, intersections are fast linear merges, and the cost depends on the lengths of the posting lists for the query's terms, not the total number of documents. Rare terms have short lists; very common terms have long lists, which is why stop words are often dropped or handled specially.

The trap: describing search as "an index on the text column". A B-tree orders whole values, which helps prefix lookups, not finding a word anywhere in the text.

**Q (Medium): Why do search systems shard by document rather than by term?**

Answer: With document partitioning, each shard has a complete index for its subset of documents: indexing a document touches one shard, shards are evenly loaded, and adding shards is straightforward; the cost is that every query goes to every shard and results are merged. With term partitioning, a query touches only the shards owning its terms, but multi-term queries must move large posting lists between shards to intersect them, very common terms create hot shards, and indexing one document updates many shards. Document partitioning's costs are more predictable, so it's the standard.

The trap: assuming term partitioning is better because a query touches fewer shards. The network cost of combining posting lists across shards outweighs it.

**Q (Medium): What does BM25 reward, and what does it ignore?**

Answer: It rewards documents where the query terms appear more often (with diminishing returns), where the terms are rare in the collection overall (IDF), and where the matches are in shorter fields (length normalization). It ignores everything else: whether the document is popular, recent, well reviewed, in stock, or relevant to this particular user, and the meaning of words beyond exact terms after analysis. Real ranking combines BM25 with field boosts, business signals and often a learned re-ranker or semantic vector similarity.

The trap: assuming default BM25 scoring is "the relevance". It's a text-matching baseline; good product search almost always adds signals on top.

**Q (Low): Search query latency has good median but a terrible p99. What would you check?**

Answer: Scatter-gather means every query waits for the slowest shard, so look for anything that slows individual shards or nodes: a hot shard (uneven routing, or one oversized shard), garbage-collection pauses on a node, segment merges or a bulk reindex competing for disk, an overloaded node holding several busy shards, expensive queries (wildcards with leading `*`, huge aggregations, deep pagination) from some clients, and too many shards per query. Fixes include balancing shard sizes, adding replicas so the slower copy can be avoided (adaptive replica selection), limiting expensive query types, routing by tenant to avoid fan-out, and separating indexing and query load.

The trap: looking only at average node metrics. With fan-out, one slow shard sets the tail for every query.

## Self-Assessment

- [ ] Explain how an inverted index answers a multi-word query and a phrase query.
- [ ] Describe what an analyzer does and why index-time and query-time analysis must match.
- [ ] Design an indexing pipeline fed by change data capture, including rebuilds with an alias swap.
- [ ] Compare document- and term-based sharding, and explain scatter-gather and its tail latency.
- [ ] Explain why deep pagination is expensive and how `search_after` fixes it.
- [ ] Explain what BM25 rewards and what real ranking adds on top.

## Links

- **Builds on:** [5.12 Pub-sub and Kafka](12-pub-sub-and-kafka.md)
- **Deeper in:** [6.3 Indexing](../phase-06-databases/03-indexing.md), [8.9 Outbox and change data capture](../phase-08-apis-and-architecture/09-outbox-and-cdc.md), [5.19 Vector search and RAG](19-vector-search-and-rag.md)
- **Used in:** [11.23 Quora](../phase-11-design-problems/23-quora.md)
- **Next:** [5.16 Distributed logging](16-distributed-logging.md)
