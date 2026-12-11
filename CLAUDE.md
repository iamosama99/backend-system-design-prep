# Working from PLAN.md

This repo is built one topic at a time from `PLAN.md`. That file is the source of truth: topic order, page paths, what each page must cover, the traps it must call out, and the definition of done. Read it before writing any page.

## Commands

| Say | What happens |
|---|---|
| `next` | Writes the first ⬜ topic in `PLAN.md` |
| `next high` | Writes the first ⬜ topic marked High |
| `do 6.8` | Writes topic 6.8 now, or rewrites it if it's done |
| `skip 6.10` | Marks a topic ➖ so `next` passes over it |
| `status` | Shows done, skipped and remaining topics per phase |

## Steps for each topic

1. Find the topic's block in `PLAN.md` and its template in `_templates/` (concept, design problem, failure, or low-level design — `PLAN.md` says which section format applies).
2. Read the Quick Reference of each written page listed under **Builds on** or **Reuses** for that topic, so terms and names stay consistent across pages.
3. Write the page at the exact path given in `PLAN.md`.
4. Check it against `PLAN.md`'s "Definition of done", and run `python3 scripts/depth-check.py <page>` where it applies (not for revision pages).
5. Change the topic's ⬜ to ✅ in `PLAN.md`, and update its checkbox in `README.md`.
6. Commit, but only if asked to.

## Rules

- All content is written from scratch — do not copy from Educative or any other source.
- Diagrams are Mermaid. Code examples are TypeScript.
- Don't pad a page to hit a word count: a section that doesn't apply to a topic is left out entirely.
- Keep terminology and naming consistent with already-written pages (check their Quick Reference tables and Links sections).
