# 5.14 Blob store

## Quick Reference

| | |
|---|---|
| What it stores | Large, unstructured, immutable objects (images, video, backups, logs, build artifacts), addressed by bucket and key; for example S3, Google Cloud Storage, Azure Blob Storage, MinIO, Ceph |
| Core design | Metadata (names, sizes, locations) in a database-like service; bytes in large chunk files on storage nodes |
| Uploads | Clients upload directly with presigned URLs, never streamed through app servers; large files with multipart upload |
| Durability | Replication or erasure coding across disks, racks and zones, with enough redundancy per zone to lose a whole zone; "eleven nines" designed durability |
| Cost control | Storage tiers and lifecycle rules; garbage collection of orphaned and incomplete uploads |

## What Is This?

A blob store (or object store) keeps binary large objects, files of any size from a few bytes to terabytes, in a flat namespace: a **bucket** contains **objects**, each identified by a **key** (`users/42/avatar.jpg`; the slashes are just characters, not real folders). Each object has its bytes plus metadata: size, content type, checksum, creation time and custom tags. You put, get and delete whole objects over HTTP; there's no editing part of a file in place.

Almost every product that handles user files keeps them in a blob store, with references to them in its database. "Design S3" or "design a blob store" is also asked as a design question.

## Why Does It Exist?

Files don't fit well anywhere else. In a relational database, multi-MB blobs bloat tables, slow backups and replication, and waste expensive storage and memory meant for rows. On an app server's local disk, they're lost when the server dies, can't be reached from other servers, and stop the app tier from being stateless (5.1). A shared network file system works up to a point but has limited scale and awkward failure modes.

A blob store is designed for this data: very cheap per GB, practically unlimited capacity, extremely durable, scaled to huge aggregate throughput by spreading objects over thousands of disks, and accessible over HTTP from anywhere, including directly from browsers and phones. Giving up in-place updates and complex queries is what makes that possible.

**Check yourself:** Why is "an object is immutable; to change it you write a new version" such a big simplification for a storage system that replicates data across many machines?

## How It Works

### Buckets, keys and metadata

- A **bucket** is a container with its own settings: region, access policy, versioning, lifecycle rules, encryption.
- A **key** names an object within a bucket. Listing by prefix (`users/42/`) gives a folder-like view.
- **Metadata:** system fields (size, ETag/checksum, content type, storage class, creation time) and user-defined key-value pairs and tags.
- **Versioning** (optional): overwriting or deleting a key keeps the previous versions, which protects against accidental deletes and overwrites, at the cost of storage.
- **Consistency:** S3 has provided strong read-after-write consistency for puts and deletes since 2020; some other object stores are eventually consistent for listings or overwrites, which matters for code that writes and then immediately lists.
- **Conditional writes:** S3 accepts `If-None-Match: *` on a PUT (since 2024), which fails if the key already exists, so two writers racing to create the same key can't silently overwrite each other.

### Separating metadata from data

Internally, a blob store is two systems:

```mermaid
graph TB
  C[Client] --> FE[Front-end API servers: auth, routing]
  FE --> MS[(Metadata service: bucket, key -> object ID, size, checksum, chunk locations)]
  FE --> DS[Data service]
  DS --> N1[Storage node]
  DS --> N2[Storage node]
  DS --> N3[Storage node]
```

- The **metadata service** maps `(bucket, key)` to the object's attributes and the locations of its data chunks. It's a large, partitioned, strongly consistent key-value store (or database), sharded by bucket and key, with heavy read traffic for lookups and listings.
- The **data service** stores the bytes. Objects are split into chunks (often several MB to tens of MB), which are written into large append-only files on storage nodes with many disks, replicated or erasure-coded across nodes and failure domains.

Splitting them lets each scale independently: metadata is small but needs fast, consistent lookups and listings; data is huge and needs cheap capacity and throughput. It's also the pattern to use in your own designs: blob bytes in the blob store, and a row in your database with the object's key, size, owner and status.

### Presigned URLs

App servers shouldn't relay file bytes. A 500 MB video upload streamed through an app server ties up a connection and memory for minutes, competes with normal API requests, and multiplies bandwidth (in to the server, out to storage). Instead, the app server **authorizes** the upload and the client **transfers** directly:

1. The client asks the API for permission to upload a file, with its name, size and type.
2. The app server checks the user's permission and quota, creates a database record with status `pending`, and generates a **presigned URL**: a URL to the blob store, signed with the server's credentials, that permits exactly one operation (PUT this key, with this content type, optionally this checksum) until an expiry time, such as 15 minutes.
3. The client uploads directly to the blob store using that URL.
4. The blob store emits an event when the object is created (or the client calls the API to confirm); the app verifies the object (size, type, checksum, a virus or content scan if needed) and marks the record `available`.

Downloads work the same way: for private files, the API checks access and returns a short-lived presigned GET URL, or a CDN signed URL or cookie (5.7).

```mermaid
sequenceDiagram
  participant C as Client
  participant API as App server
  participant DB as Database
  participant S as Blob store
  C->>API: POST /uploads {name, size, type}
  API->>DB: insert file row (status=pending)
  API-->>C: presigned PUT URL (expires in 15 min)
  C->>S: PUT bytes directly
  S-->>API: object-created event
  API->>DB: verify, set status=available
```

```typescript
import { S3Client, PutObjectCommand } from "@aws-sdk/client-s3";
import { getSignedUrl } from "@aws-sdk/s3-request-presigner";

const s3 = new S3Client({});

async function createUpload(userId: string, fileName: string, contentType: string, size: number) {
  if (size > 5 * 1024 ** 3) throw new Error("too large for a single upload; use multipart");
  if (!ALLOWED_TYPES.has(contentType)) throw new Error("unsupported type");

  const fileId = crypto.randomUUID();
  const key = `uploads/${userId}/${fileId}`; // never trust the client's file name as the key
  await db.files.insert({ id: fileId, userId, key, fileName, size, status: "pending" });

  const url = await getSignedUrl(
    s3,
    // A presigned PUT doesn't reliably cap the upload's size: verify it after upload, or use a
    // presigned POST with a content-length-range condition to have the store enforce it.
    new PutObjectCommand({ Bucket: "user-files", Key: key, ContentType: contentType }),
    { expiresIn: 900 },
  );
  return { fileId, url };
}
```

### Multipart upload

Large files are uploaded in parts. The client starts a multipart upload and gets an upload ID, uploads parts (say 8–100 MB each) independently, in parallel and in any order, retrying only parts that fail, and then sends a "complete" request listing the parts, at which point the store assembles them into one object. Benefits: parallel uploads use more bandwidth; a dropped connection costs one part, not the whole file; uploads can be paused and resumed; and objects larger than a single PUT allows (5 GB on S3) become possible (up to 50 TB since late 2025; 5 TB before). Each part can have its own presigned URL, so the client uploads parts directly too. 10.7 covers resumable uploads in depth.

### Orphaned data and garbage collection

Uploads fail halfway, and that leaves debris:

- **Incomplete multipart uploads:** parts uploaded but never completed or aborted are stored, and billed, indefinitely. Add a lifecycle rule to abort incomplete multipart uploads after a few days.
- **Objects with no database record, or records with no object:** the client got a presigned URL and uploaded, but the app never recorded completion (crash, lost event); or the database row was created but the upload never happened. Mark records `pending` with a timestamp; a periodic job deletes `pending` records older than the URL's expiry plus a margin and deletes their objects if present; a reconciliation job compares object listings (or S3 Inventory reports) with the database to find and remove unreferenced objects.
- **Deleted entities:** when a user deletes a post, its images must be deleted too, often asynchronously through a queue, with retries.

Put temporary uploads under a prefix (`uploads/tmp/`) with an expiry rule, and move or copy them to the permanent prefix only once verified; anything left in the temporary prefix is removed automatically.

### Replication vs erasure coding

The store must survive disk, node, rack and whole-zone failures without losing data (3.3).

- **Replication:** store 3 full copies in different failure domains. Simple, fast to read and to recover (copy from a surviving replica), but 200% storage overhead.
- **Erasure coding:** split each chunk into k data fragments, compute m parity fragments, and store the k + m fragments on different nodes; any k of them can reconstruct the data. With 10 + 4 (Reed-Solomon), the overhead is 40% and the data survives any 4 lost fragments. The costs: writes and reconstruction need CPU, a degraded read must fetch k fragments from k nodes, and repairs move more data across the network.

Common practice: replicate new or hot, small data for speed, and erasure-code large or cold data for cost. To survive the loss of a whole zone, no zone may hold more fragments than there are parity fragments. A 10 + 4 code spread over three zones puts at least 5 fragments in one zone, one more than it can lose, so a zone outage makes the data unreadable. Zone-tolerant layouts pay for that: a 6 + 3 code with 3 fragments per zone (1.5x overhead), a wider code over more zones, or erasure coding within each zone plus a copy in a second zone (2.8x for 10 + 4). Stores that erasure-code within a single zone are cheaper but lose availability when that zone does. Durability comes from this redundancy plus continuous background checking: storage nodes verify checksums on stored data (scrubbing) and repair damaged or missing fragments before more failures accumulate.

### Storage tiers and lifecycle rules

Most stored bytes are rarely read after their first weeks. Blob stores offer tiers priced by how often data is accessed:

| Tier (S3 names) | Storage cost (rough) | Retrieval | Use for |
|---|---|---|---|
| Standard | ~$23 per TB-month | Instant, no fee | Active data |
| Infrequent Access | ~$12.5 per TB-month | Instant, per-GB retrieval fee | Data read about monthly |
| Glacier Instant Retrieval | ~$4 per TB-month | Instant, higher retrieval fee | Rarely read, needed quickly |
| Glacier Flexible / Deep Archive | ~$1–3.6 per TB-month | Minutes to hours to restore | Archives, compliance, backups |

**Lifecycle rules** move objects between tiers automatically by age or tag (move to Infrequent Access after 30 days, to Deep Archive after a year, delete after seven years), and expire old versions and incomplete uploads. Colder tiers have minimum storage durations and retrieval fees, so moving data that's still read often costs more, not less.

### Serving through a CDN

Public or widely read blobs (images, video, static assets) are served through a CDN with the blob store as the origin (5.7). The CDN absorbs repeated reads, cuts latency, and reduces egress charges from the blob store. Use content-addressed or versioned keys so objects can be cached for a long time. Keep the bucket private and give the CDN access through origin access control (OAC; the older origin access identity is legacy), so users can't bypass the CDN and its access checks. For private content, use CDN signed URLs or cookies.

**Check yourself:** A user uploads a 2 GB video over a flaky mobile connection that drops every few minutes. What does the upload flow need for this to ever succeed?

## Design Walkthrough (RESHADED)

### Requirements

- **Functional:** create buckets; put, get, delete and list objects by key prefix; multipart upload; presigned URLs; versioning; lifecycle rules.
- **Non-functional:** durability of eleven nines (designed); availability of 99.9–99.99%; objects from bytes to 50 TB; strong read-after-write consistency for new objects; scales to exabytes and millions of requests per second; low cost per GB.
- **Out of scope:** in-place edits; file-system semantics (rename, locking); querying object contents.

### Estimation

Suppose 100 PB of logical data and 10 billion objects (average 10 MB). With a 6 + 3 erasure code spread over three zones (3 fragments per zone, so a whole zone can be lost), physical storage is 150 PB; with 20 TB disks that's about 7,500 disks, more with headroom for growth and repairs. Metadata: 10 billion objects × about 1 KB per entry (key, attributes, chunk locations) ≈ 10 TB, replicated, which needs a partitioned metadata store but fits in a modest cluster. Request rates: if 100,000 GETs per second average 10 MB, that's 1 TB/s of read throughput, which is why data is spread across thousands of disks and popular objects are served by a CDN.

### Storage schema

- **Metadata:** `objects(bucket, key, version_id, size, checksum, content_type, storage_class, created_at, chunk_ids[], user_metadata)`, partitioned by `(bucket, key prefix)` with a sorted index on key for prefix listing.
- **Chunks:** `chunk_id → [fragment locations]` in the data service's placement map.
- **Multipart:** `uploads(upload_id, bucket, key, parts[{number, size, checksum, chunk_ids}], started_at)`.

### High-level design

Stateless front-end servers authenticate requests (signatures, including presigned ones) and route them. A put streams data to the data service, which splits it into chunks, places fragments on storage nodes across zones, and returns chunk IDs; only after the data is durable does the front end write the metadata entry, which makes the object visible. A get looks up metadata, then reads chunks (in parallel for large objects). Background services run scrubbing and repair, garbage collection of unreferenced chunks, and lifecycle transitions.

```mermaid
graph LR
  C[Clients / CDN] --> FE[Front-end servers]
  FE --> MD[(Partitioned metadata store)]
  FE --> PL[Placement service]
  FE --> SN[(Storage nodes across zones)]
  BG[Repair, GC, lifecycle workers] --> SN
  BG --> MD
```

### API design

```
PUT    /{bucket}/{key}                         body: bytes  -> ETag
GET    /{bucket}/{key}            (Range supported)
DELETE /{bucket}/{key}
GET    /{bucket}?prefix=users/42/&continuation-token=...
POST   /{bucket}/{key}?uploads                 -> uploadId
PUT    /{bucket}/{key}?partNumber=N&uploadId=U -> part ETag
POST   /{bucket}/{key}?uploadId=U              body: list of parts -> completes
```

### Detailed design

Writing data before metadata is the key ordering: if a write fails partway, there's at most orphaned chunk data (cleaned up by GC), never a metadata entry pointing at missing data. Erasure-code each chunk 6 + 3 with 3 fragments in each of three zones, so losing any one zone still leaves the 6 needed; within a zone, fragments go on different racks. Range GETs let clients and CDNs fetch parts of large objects. Scrubbing reads every fragment periodically and repairs those that fail their checksums.

### Evaluation

- **Disk or node failure:** reads reconstruct from remaining fragments; repair recreates lost fragments elsewhere. The time to repair must be short compared with the time for further failures to accumulate, which is what makes eleven nines reachable.
- **Zone failure:** the other two zones hold 6 of each chunk's 9 fragments, exactly enough to reconstruct it, so data stays readable, with every read degraded and slower; a second failure before the zone returns would make some chunks unreadable, so repair priority rises.
- **Hot object:** a viral object's reads are served by the CDN; without one, its chunks' nodes become hot.
- **Metadata hot spots:** sequential key names (timestamps as prefixes) can concentrate writes on one metadata partition; stores either split partitions automatically or recommend spreading key prefixes.

### Distinctive component

The split between metadata and data, with data written durably first and metadata as the commit point, plus erasure coding across failure domains with continuous scrubbing and repair. That combination is what gives a blob store its durability at low cost.

## Trade-offs

- **Blob store vs database for files:** a blob store is cheaper per GB, scales without limit and offloads transfer from your servers; the database keeps everything in one transaction but bloats, slows and costs far more. Keep metadata in the database and bytes in the blob store.
- **Presigned direct uploads vs proxying:** direct uploads scale with the blob store and take load off app servers, but validation must happen after the upload (asynchronous scanning, a pending state); proxying lets you inspect bytes in flight at large infrastructure cost.
- **Replication vs erasure coding:** replication is simpler and faster to read and repair; erasure coding saves most of the storage overhead at the cost of CPU and repair traffic.
- **Hot vs cold tiers:** cold tiers cut storage cost by up to 10–20x but add retrieval fees, minimum durations and, for archives, hours of delay.

## Numbers to Know

- S3 designed durability: 99.999999999% (eleven nines) per object per year; availability SLA for Standard: 99.9%.
- Single PUT up to 5 GB; multipart up to 10,000 parts of 5 MB to 5 GB (except the last); objects up to 50 TB (raised from 5 TB in December 2025).
- Request rates: at least 3,500 writes and 5,500 reads per second per key prefix on S3, scaling with more prefixes.
- Erasure coding examples: 10 data + 4 parity, 1.4x overhead, tolerates any 4 lost fragments but not a zone loss when spread over three zones; 6 + 3 over three zones, 1.5x, tolerates a zone loss. Triple replication: 3x overhead, tolerates 2 lost copies.
- Rough tier prices: Standard ~$23 per TB-month; Deep Archive ~$1 per TB-month.

## Gotchas

- Streaming uploads through app servers instead of using presigned URLs: every byte passes through your fleet, tying up connections and memory for minutes and multiplying bandwidth costs. Authorize in the API, transfer directly between client and blob store.
- Large blobs in the database: images and files in database rows bloat storage, backups, replication and the buffer cache, and slow every query on the table. Store the key in the database and the bytes in the blob store.
- Leaving orphaned data when uploads fail halfway: incomplete multipart uploads and objects with no database record accumulate and are billed forever. Lifecycle rules to abort incomplete uploads, a pending state with expiry, and a reconciliation job.
- Using the client's file name as the object key, which allows overwriting other files and path tricks; generate keys server-side.
- A public bucket "just for the CDN", which lets anyone bypass the CDN's access controls and pay-per-request protections.
- Moving data that's still read regularly to a cold tier, where retrieval fees exceed the storage savings.

**Check yourself:** Your app stores user avatars in a `BYTEA` column, and the database backup now takes 9 hours. What would you change, and how would you migrate?

## Interview Questions

**Q (High): How would you handle user uploads of photos and videos up to 2 GB?**

Answer: Clients upload directly to the blob store. The client asks the API to start an upload (file name, size, type); the API checks permissions and quotas, creates a `pending` file record with a server-generated key, and returns presigned URLs: a single PUT URL for small files, or a multipart upload with a presigned URL per part for large ones, so parts upload in parallel and a dropped connection only retries one part. When the object is created, an event (or a client confirmation) triggers verification (size, type, checksum, scanning, then transcoding or thumbnails via a queue), and the record becomes `available`. Serve the results through a CDN.

The trap: streaming uploads through app servers instead of using presigned URLs. It works in a demo and becomes your largest scaling and cost problem in production.

**Q (High): Why not store images in the database alongside the rest of the user's data?**

Answer: Databases are built for many small rows, with indexes, transactions and replication tuned for that. Large blobs inflate table size, so backups, restores and replica builds take far longer; replication traffic grows; the buffer cache fills with image bytes instead of hot rows; and storage costs several times more per GB than object storage. Serving them means app servers read large values from the database and stream them out, with no CDN. Store the bytes in a blob store and the metadata (key, size, owner, content type, status) in the database, which keeps the database small and lets a CDN serve the files.

The trap: large blobs in the database because it keeps "everything in one place". The convenience costs you backups, replication and the database's memory.

**Q (High): Uploads sometimes fail halfway. What gets left behind, and how do you clean it up?**

Answer: Three kinds of debris: incomplete multipart uploads whose parts are stored and billed but never assembled; objects that finished uploading but whose completion was never recorded, so nothing references them; and database records for uploads that never happened. Clean-up: a lifecycle rule that aborts incomplete multipart uploads after a few days; records created as `pending` with a timestamp, and a periodic job that expires stale pending records and deletes their objects; temporary uploads in a prefix with an expiry rule, moved to a permanent location only after verification; and a periodic reconciliation between the bucket's object listing (or an inventory report) and the database to delete objects nothing references.

The trap: leaving orphaned data when uploads fail halfway. Nobody notices until the storage bill shows terabytes of parts from uploads that never finished.

**Q (Medium): How do presigned URLs work, and how do you keep them safe?**

Answer: The server signs a request description (method, bucket, key, expiry, optionally headers like content type and length) with its credentials, and puts the signature in the URL's query string. The blob store verifies the signature and expiry, so whoever holds the URL can perform exactly that operation until it expires, without having credentials themselves. Keep them safe by generating keys on the server (never trusting client-supplied paths), using short expiries (minutes), restricting content type (and size, with a presigned POST policy's `content-length-range`), issuing one URL per object, and verifying the uploaded object afterwards before using it. Treat presigned GET URLs like temporary passwords: anyone with the link can download until it expires.

The trap: long-lived presigned URLs for private content, which turn into shareable public links once they leak into logs, chat or browser history.

**Q (Medium): What's the difference between replication and erasure coding, and when would a blob store use each?**

Answer: Replication stores full copies (usually 3) on different nodes or zones: simple, fast reads, fast repairs, but 3x storage. Erasure coding splits data into k fragments plus m parity fragments, any k of which rebuild the data: 10 + 4 gives 1.4x storage while surviving 4 lost fragments, though surviving a whole zone needs a layout where no zone holds more fragments than the parity count (6 + 3 over three zones, 1.5x). The costs are CPU for encoding and rebuilding, reads that need fragments from many nodes when degraded, and more network traffic for repairs. Blob stores commonly use replication for small or recently written objects and erasure coding for large and colder data, where storage cost dominates.

The trap: assuming erasure coding is strictly better because it saves space. It shifts cost to CPU, latency on degraded reads and repair traffic, which matters for hot, small objects.

**Q (Medium): Your storage bill is growing 30% a quarter, but most files are rarely accessed after a month. What would you do?**

Answer: Add lifecycle rules: move objects to an infrequent-access tier after 30 days, to an archive tier after 6–12 months if they're rarely needed and a restore delay is acceptable, and delete what's past its retention. Check access patterns first (storage-class analysis or access logs) so you don't move data that's still read often, since colder tiers charge retrieval fees and have minimum storage durations. Also clean up debris: old object versions in versioned buckets, incomplete multipart uploads, orphaned objects and duplicate derived files (unused thumbnail sizes).

The trap: keeping everything in the standard tier forever. Storage costs compound with growth, and most of the bytes are paying the hot-tier price for data nobody reads.

**Q (Medium): How should private files, such as invoices, be served to their owners?**

Answer: Keep the bucket private. When a user requests a file, the API checks that they're allowed to see it (object-level authorization), then returns a short-lived presigned GET URL, or a CDN signed URL or cookie if the files are cached at the edge. The browser downloads directly from storage or the CDN. Set `Content-Disposition` for downloads and correct content types, and make sure the CDN doesn't cache private objects under a shared key without the signature check.

The trap: unguessable object keys as the only protection. A key that leaks through logs, referrers or sharing becomes a permanent public link; access checks and expiring URLs are what actually protect the file.

**Q (Low): Why is a blob store's metadata service often harder to scale than its data storage?**

Answer: Data scales almost linearly: add disks and nodes, and the placement service spreads new chunks across them. Metadata needs strongly consistent lookups and updates for every operation, and ordered listings by prefix, so it must be partitioned by key range while keeping keys sorted. Workloads with sequential key patterns (timestamps or incrementing IDs as prefixes) concentrate writes on one partition, and huge listings scan many partitions. That's why object stores split hot partitions automatically and historically advised spreading key prefixes, and why metadata stores are built on carefully partitioned, replicated databases.

The trap: designing a blob store as "just a lot of disks". The metadata layer decides consistency, listing performance and hot spots.

## Self-Assessment

- [ ] Explain buckets, keys, metadata and why objects are immutable.
- [ ] Explain why metadata and data are stored separately, and in what order an object is written.
- [ ] Design an upload flow with presigned URLs and multipart upload, including verification.
- [ ] List the kinds of orphaned data and how to garbage-collect each.
- [ ] Compare replication and erasure coding on overhead, durability and performance.
- [ ] Set lifecycle rules for a given access pattern and serve blobs through a CDN safely.

## Links

- **Deeper in:** [10.7 Large file uploads](../phase-10-scaling-patterns/07-large-file-uploads.md), [3.3 Reliability and durability](../phase-03-non-functional/03-reliability-and-durability.md), [5.7 CDN](07-cdn.md)
- **Used in:** [11.2 Pastebin](../phase-11-design-problems/02-pastebin.md), [11.5 Instagram](../phase-11-design-problems/05-instagram.md), [11.8 Web crawler](../phase-11-design-problems/08-web-crawler.md), [11.9 YouTube](../phase-11-design-problems/09-youtube.md), [11.10 Dropbox](../phase-11-design-problems/10-dropbox.md), [11.31 Deployment system](../phase-11-design-problems/31-deployment-system.md)
- **Next:** [5.15 Distributed search](15-distributed-search.md)
