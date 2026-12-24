# 2.6 Data formats and schema evolution

## Quick Reference

| | |
|---|---|
| JSON | Human-readable, self-describing, no schema enforcement, larger on the wire |
| Protobuf | Binary, compact, schema-defined with field numbers, strong tooling (codegen), not human-readable |
| Avro | Binary, schema travels with (or alongside) the data, popular for data pipelines (Kafka, Hadoop) |
| Backward compatible | New code can read old data |
| Forward compatible | Old code can read new data |

## What Is This?

A data format defines how structured data is represented on the wire or on disk: as text (JSON) or as binary (Protobuf, Avro). Schema evolution is the separate but related problem of changing that structure over time — adding a field, removing one, renaming one — without breaking producers or consumers that haven't upgraded yet.

## Why Does It Exist?

Different formats trade human-readability and tooling simplicity against size and speed. JSON's self-describing text is easy to debug by eye and needs no shared schema to parse, which is why REST APIs default to it. But at scale, that same self-description (repeating field names every message) costs bandwidth and CPU that a binary, schema-defined format avoids. Schema evolution exists because real systems can't upgrade every producer and consumer atomically — a message written by an old version must still be readable by a new one, and vice versa, during the rollout window.

**Check yourself:** Why can't a company just redeploy every service that reads a given message format at the exact same instant?

## How It Works

### JSON vs Protobuf vs Avro

| | JSON | Protobuf | Avro |
|---|---|---|---|
| Encoding | Text | Binary | Binary |
| Schema | None enforced (though JSON Schema can validate separately) | Required `.proto` definition | Required schema, often shipped with the data |
| Size | Largest (field names repeated per message) | Compact (field numbers instead of names) | Compact |
| Human-readable | Yes | No (needs the schema to decode) | No |
| Typical use | Public REST APIs, config, logs | Internal RPC (gRPC), high-throughput services | Data pipelines, Kafka messages, Hadoop/data lake storage |
| Tooling | Universal, no codegen needed | Strong codegen (typed client/server stubs) | Schema registry-centric, strong in streaming/batch pipelines |

Protobuf and Avro both need a schema to make sense of the binary bytes, but in different ways. Protobuf tags each value with its field number and a wire type (varint, fixed-width, or length-delimited), so a reader can at least skip fields it doesn't know. Avro writes no tags at all, just the values in schema order, so the bytes can only be decoded with the exact schema they were written with (the *writer's schema*); that is why Avro files embed the schema and Kafka messages carry a schema ID.

### Field numbers and defaults (Protobuf)

A Protobuf field is identified by number, not name:

```protobuf
message User {
  int64 id = 1;
  string name = 2;
  string email = 3;
}
```

The wire format encodes `1`, `2`, `3` plus the value — not the strings "id", "name", "email" — which is most of where the size savings come from. Fields have defaults (zero, empty string) rather than requiring every field to be present, which is what makes forward/backward compatibility tractable: an old reader that doesn't know about field 4 simply skips it (and keeps it as an unknown field); a new reader reading an old message that's missing field 4 gets its default value.

Two consequences catch people out. First, in proto3 a plain field that is unset reads exactly like one set to its zero value: a `balance` of 0 and a missing `balance` look the same. When the difference matters, mark the field `optional` (or use a wrapper type) so the reader can ask whether it was set. Second, renaming a field is safe in the binary format, which never sends names, but breaks anything that uses Protobuf's JSON form, where the name is the key.

### Backward and forward compatibility

- **Backward compatible** change: new code can still read data written by old code. Adding a new optional field is backward compatible — new code just sees the default if an old message doesn't have it (in Avro, only if the schema declares that default).
- **Forward compatible** change: old code can still read data written by new code. Adding a new field is also forward compatible: an old Protobuf reader skips the unknown field number, and an old Avro reader ignores a field its own schema doesn't have.

### Avro: writer's schema vs reader's schema

Avro decodes with two schemas: the writer's schema (what the bytes were written with, looked up by ID) and the reader's schema (what this consumer's code expects). It matches fields by name and resolves the differences:

- A field in the writer's schema but not the reader's is skipped.
- A field in the reader's schema but not the writer's takes the reader's **default**. If there is no default, decoding fails.
- Renaming a field needs an alias in the reader's schema, or it counts as one field removed and another added.

So in Avro, defaults decide compatibility: adding a field is backward compatible only if it has a default, and removing a field is forward compatible only if the removed field had one. A schema registry checks exactly these rules when a new version is registered.

Both directions matter during a rolling deploy: for a window, old and new code run side by side, both producing and consuming messages.

```mermaid
graph LR
  P1[Old producer] --> Q[Message bus]
  P2[New producer] --> Q
  Q --> C1[Old consumer]
  Q --> C2[New consumer]
```

Every arrow in that diagram needs to keep working during the rollout, which is why schema changes are restricted to safe operations: add a new optional field, don't remove or renumber an existing one, don't change a field's type in place.

### Schema registries

In streaming systems (Kafka with Avro, commonly), a **schema registry** stores every version of every schema centrally, and producers/consumers reference a schema ID rather than embedding the full schema with every message — keeping messages small while still letting any consumer fetch the exact schema a given message was written with, to check compatibility rules automatically before a new schema version is allowed to be registered.

### Versioning events on a queue

For event-driven systems, the same compatibility rules apply to events on a queue (5.11) or topic (5.12), with one extra twist: old events stay on the topic for as long as retention lasts, so even fully upgraded consumers may read old versions when they replay. The options, from cheapest:

- **Additive change** (new field with a default), checked by the registry. Registries offer modes that fix the deploy order: *backward* (new consumers can read old events, so upgrade consumers first), *forward* (old consumers can read new events, so upgrade producers first), and *full* (both). The *transitive* variants check against every earlier version, not just the last one, which matters when consumers replay old events.
- **A version field in the event envelope**, so consumers can branch on it, or convert old events to the current shape as they read them (upcasting).
- **A new topic for a breaking change**: the producer publishes to both the old and the new topic during the migration, consumers move over one by one, and the old topic is retired once nothing reads it.

**Check yourself:** Why does Protobuf encode field numbers instead of field names on the wire, and what compatibility property does that enable?

## Trade-offs

JSON costs bandwidth and parsing CPU at scale but needs zero shared tooling and is debuggable by reading it. Protobuf and Avro cost tooling investment (schemas, codegen, registries) but pay that back in size and speed for high-throughput internal traffic. Most systems use both: JSON at public-facing edges where human-readability and client simplicity matter, binary formats internally where throughput matters.

## Numbers to Know

No fixed figures — the relevant comparison is relative: uncompressed Protobuf messages are commonly a few times smaller than the equivalent JSON (gzip narrows the gap a lot, since repeated field names compress well), and encode/decode is faster, which matters at high request volumes but is often not worth the complexity below that scale.

## Gotchas

- Reusing or renumbering a Protobuf field: if field 3 (`email`, a string) is deleted and number 3 is later given to `phone` (also a string), old messages that still carry an email get read as a phone number, with no error. Protobuf convention is to mark retired field numbers (and names) `reserved`, so the compiler refuses to reuse them.
- Assuming every consumer upgrades at the same time as the producer — in any system with independent deploys, there's always a window where old and new versions coexist, and a non-additive schema change breaks whichever side hasn't upgraded yet.

**Check yourself:** If you delete field 3 from a Protobuf message and don't reserve its number, what can go wrong months later?

## Interview Questions

**Q (High): Why would you choose Protobuf or Avro over JSON for a high-throughput internal service, and what do you give up?**

Answer: Binary formats are smaller on the wire (field numbers instead of repeated field name strings) and faster to encode/decode, which matters at high request volume or large message sizes. You give up human-readability (can't eyeball a raw message in logs without decoding it) and the zero-tooling simplicity of JSON — you now need a shared schema, codegen, and usually a registry to manage schema versions across services.

The trap: picking a binary format for a low-traffic internal API where the tooling overhead isn't paid back by any meaningful size or speed win.

**Q (Medium): What makes a schema change backward compatible versus forward compatible, and why do you need both during a rollout?**

Answer: Backward compatible means new code can read data written by old code (e.g. a new reader handles a message missing a newly-added field by using its default). Forward compatible means old code can read data written by new code (e.g. an old reader simply ignores a field it doesn't recognize). During a rolling deploy, producers and consumers upgrade at different times, so messages written by old producers must still work with new consumers (backward) and messages written by new producers must still work with old consumers still running (forward) — missing either breaks part of the fleet for the duration of the rollout.

The trap: checking compatibility in only one direction and assuming that's sufficient, when a rolling deploy needs both simultaneously.

**Q (Medium): Why is reusing a retired Protobuf field number dangerous?**

Answer: The wire format identifies fields by number, not name. If field 3 was `string email` and is later deleted, then reassigned to `string phone`, any message still encoded by an old producer will be read by a new consumer with the email address in `phone`: silent data corruption, not a decode error, because both are length-delimited and the parser has no way to tell them apart. (If the wire types differ, say a string reused as an integer, the main runtimes treat the mismatched value as an unknown field, so the new field just looks unset, which is a quieter bug.) The convention is to mark retired field numbers as `reserved` so they're never reassigned.

The trap: deleting a field and immediately reusing its number for something new, assuming the old field is simply "gone" rather than still potentially present in old, unread, or replayed messages.

**Q (Medium): A producer adds a new required field to an event on a Kafka topic and deploys. What breaks, and how should the change have been made?**

Answer: Consumers that haven't redeployed still run the old schema. With Avro, a new field without a default makes the new schema unable to read old events still on the topic: any upgraded consumer, or one replaying history, fails on them (old consumers are fine, since they just ignore the extra field). With Protobuf there's no "required" in proto3, but a consumer that treats the field's absence as an error fails the same way. Worse, events stay on the topic for days, so even upgraded consumers replaying old data must handle the field being missing. The safe sequence is to add the field as optional with a default, deploy consumers that can handle both versions, then start producing it, and let a schema registry reject changes that break compatibility.

The trap: assuming every consumer upgrades at the same time as the producer. On a queue, old and new versions of both producers and consumers, and old events, coexist for as long as retention lasts.

**Q (Low): What problem does a schema registry solve that embedding the full schema in every message would also solve, just less efficiently?**

Answer: Both let a consumer know the exact structure a message was written with. A schema registry lets producers send just a small schema ID instead of the full schema text with every message, keeping messages compact, while still letting any consumer fetch the full schema for that ID centrally — and lets the registry enforce compatibility rules on new schema versions before they're allowed to be registered at all.

The trap: assuming a registry is only a lookup convenience — it's also the enforcement point that can reject a breaking schema change before it ever reaches production traffic.

## Self-Assessment

- [ ] I can explain why Protobuf's field numbers (not names) matter for compatibility.
- [ ] I can distinguish backward and forward compatibility and say why a rolling deploy needs both.
- [ ] I can explain why field-number reuse is a real production hazard, not a style nitpick.
- [ ] I can explain how Avro resolves a writer's schema against a reader's schema, and why defaults decide compatibility.
- [ ] I can list the ways to roll out a breaking change to events on a topic.

## Links

- **Builds on:** [2.5 RPC and abstractions](05-rpc-and-abstractions.md)
- **Used in:** [11.32 Data infrastructure](../phase-11-design-problems/32-data-infrastructure.md)
- **Next:** [2.7 Threads, event loops and connection pools](07-threads-event-loops-connection-pools.md)
