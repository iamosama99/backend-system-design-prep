<!--
Concept page template. See PLAN.md for the full page format, the definition of done,
and the question style example. Delete this comment block before publishing the page.

- Diagrams in Mermaid. Code examples in TypeScript.
- Everything under the topic's "Covers" or "Deep dives" in PLAN.md must be explained.
- Everything under "Traps" must appear in Gotchas and as a question with "The trap:".
- Questions run High → Medium → Low, each with an answer and a trap. About 5-6 for a
  narrow topic, 7-10+ for a broad one.
- The explanation needs at least 1.3x the word count of the Q&A section.
- Leave out any section below that doesn't apply to this topic.
-->

# {{Number}} {{Title}}

## Quick Reference

| | |
|---|---|
| | |
| | |

## What Is This?

{{Plain explanation, before any mechanics.}}

## Why Does It Exist?

{{The problem it solves.}}

**Check yourself:** {{a short prompt}}

## How It Works

{{The mechanism, with a Mermaid diagram.}}

```mermaid
graph LR
  A --> B
```

<!-- If this topic is marked "also asked as a design question" in PLAN.md, add a
RESHADED walkthrough here (Requirements, Estimation, Storage schema, High-level design,
API design, Detailed design, Evaluation, Distinctive component). -->

**Check yourself:** {{a short prompt}}

## Trade-offs

{{When to use it, when to avoid it, what it costs.}}

## Numbers to Know

{{Figures worth quoting, where relevant.}}

## Gotchas

- {{Trap 1}}
- {{Trap 2}}

**Check yourself:** {{a short prompt}}

## Interview Questions

**Q (High): {{question}}**

Answer: {{answer}}

The trap: {{the trap}}

**Q (Medium): {{question}}**

Answer: {{answer}}

The trap: {{the trap}}

**Q (Low): {{question}}**

Answer: {{answer}}

The trap: {{the trap}}

## Self-Assessment

- [ ] {{thing you should be able to do without looking}}
- [ ] {{thing you should be able to do without looking}}

## Links

- **Builds on:** {{links}}
- **Deeper in:** {{links}}
- **Used in:** {{design problems whose Reuses line lists this topic}}
- **Next:** {{the following topic in PLAN.md}}
