#!/usr/bin/env python3
"""Check a concept, design-problem, failure or low-level-design page against
PLAN.md's definition of done.

Every page:
  - questions ordered High -> Medium -> Low, each with "Answer:" and "The trap:"
  - enough questions (at least 4; at least 8 for a design problem)
  - explanation at least 1.3x the words of the Q&A section
  - at least one Mermaid diagram
  - every relative link resolves (links to pages PLAN.md lists but that are
    not written yet are allowed)
  - the Links section's "Next" points at the following topic in PLAN.md

Concept pages (phases 1-10) also:
  - Quick Reference table has 2-5 rows
  - Self-Assessment has 4-6 items
  - at least two "Check yourself" prompts

Usage: python3 scripts/depth-check.py <path/to/page.md> [...]

Revision pages are exempt from this check (see PLAN.md); don't run it on them.
"""
import os
import re
import sys

PRIORITY_RANK = {"High": 0, "Medium": 1, "Low": 2}

QUESTION_RE = re.compile(
    r"\*\*Q \((High|Medium|Low)\):(.*?)\*\*(.*?)(?=\*\*Q \((?:High|Medium|Low)\):|\Z)",
    re.DOTALL,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def section(text: str, name: str) -> str:
    m = re.search(
        r"^## " + re.escape(name) + r"\s*\n(.*?)(?=^## |\Z)", text, re.DOTALL | re.MULTILINE
    )
    return m.group(1) if m else ""


def plan_topics() -> list:
    """(topic id, page path) for every topic in PLAN.md that has a page, in order."""
    with open(os.path.join(ROOT, "PLAN.md"), encoding="utf-8") as f:
        plan = f.read()
    topics = []
    for m in re.finditer(
        r"^### \S+ (\d+\.\d+) .*?$\n(.*?)(?=^### |^## |\Z)", plan, re.MULTILINE | re.DOTALL
    ):
        path = re.search(r"`([^`]+\.md)`", m.group(2))
        if path:
            topics.append((m.group(1), path.group(1)))
    return topics


def page_kind(rel_path: str) -> str:
    phase = re.match(r"phase-(\d+)", rel_path)
    n = int(phase.group(1)) if phase else 0
    if n == 11:
        return "design"
    if n == 12:
        return "failure"
    if n == 14:
        return "lld"
    return "concept"


def check_file(path: str, topics: list) -> bool:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    rel = os.path.relpath(os.path.abspath(path), ROOT)
    kind = page_kind(rel)
    planned = {os.path.normpath(p) for _, p in topics}

    problems = []

    qa_match = re.search(
        r"^## Interview Questions\s*\n(.*?)(?=^## |\Z)", text, re.DOTALL | re.MULTILINE
    )
    if not qa_match:
        print(f"{path}: FAIL — no '## Interview Questions' section found")
        return False
    qa_section = qa_match.group(1)

    questions = QUESTION_RE.findall(qa_section)
    if not questions:
        print(f"{path}: FAIL — no questions matched the '**Q (High|Medium|Low): ...**' format")
        return False

    last_rank = -1
    for priority, _q_text, body in questions:
        rank = PRIORITY_RANK[priority]
        if rank < last_rank:
            problems.append("questions are not ordered High -> Medium -> Low")
        last_rank = rank
        if "Answer:" not in body:
            problems.append(f"a {priority} question has no 'Answer:'")
        if "The trap:" not in body:
            problems.append(f"a {priority} question has no 'The trap:'")

    n = len(questions)
    if n < 4:
        problems.append(f"only {n} question(s); a narrow topic needs about 5-6, a broad one 7-10+")
    if kind == "design" and n < 8:
        problems.append(f"only {n} questions; a design problem needs at least 8")

    qa_words = word_count(qa_section)
    explanation_words = word_count(text) - qa_words - word_count("## Interview Questions")
    if qa_words == 0:
        print(f"{path}: FAIL — Q&A section has no words")
        return False
    ratio = explanation_words / qa_words
    if ratio < 1.3:
        problems.append(
            f"explanation is only {ratio:.2f}x the Q&A word count "
            f"(explanation={explanation_words}, qa={qa_words}); needs >= 1.3x"
        )

    if not re.search(r"^```mermaid", text, re.MULTILINE):
        problems.append("no Mermaid diagram")

    if kind == "concept":
        qr = section(text, "Quick Reference")
        rows = [
            line for line in qr.splitlines()
            if line.startswith("|") and not re.match(r"^\|\s*:?-", line)
        ]
        qr_rows = max(0, len(rows) - 1)
        if not 2 <= qr_rows <= 5:
            problems.append(f"Quick Reference has {qr_rows} rows; needs 2-5")
        sa = section(text, "Self-Assessment")
        sa_items = len(re.findall(r"^\s*(?:[-*]|\d+\.)\s", sa, re.MULTILINE))
        if not 4 <= sa_items <= 6:
            problems.append(f"Self-Assessment has {sa_items} items; needs 4-6")
        cy = len(re.findall(r"check yourself", text, re.IGNORECASE))
        if cy < 2:
            problems.append(f"only {cy} 'Check yourself' prompt(s); needs 2-3")

    page_dir = os.path.dirname(os.path.abspath(path))
    for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text):
        if re.match(r"^[a-z]+:", target):
            continue
        abs_target = os.path.normpath(os.path.join(page_dir, target))
        if not os.path.exists(abs_target) and os.path.relpath(abs_target, ROOT) not in planned:
            problems.append(f"broken link: {target}")

    ids = [p for _, p in topics]
    if rel in ids:
        i = ids.index(rel)
        if i + 1 < len(topics):
            want = topics[i + 1][0]
            m = re.search(r"\*\*Next:\*\*\s*\[(\d+\.\d+)", section(text, "Links"))
            have = m.group(1) if m else "none"
            if have != want:
                problems.append(f"Links 'Next' should be {want}, page has {have}")

    for p in dict.fromkeys(problems):
        print(f"{path}: FAIL — {p}")
    if not problems:
        print(f"{path}: OK — {n} questions, ordered, ratio {ratio:.2f}x")
    return not problems


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    topics = plan_topics()
    all_ok = True
    for path in sys.argv[1:]:
        if not check_file(path, topics):
            all_ok = False

    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
