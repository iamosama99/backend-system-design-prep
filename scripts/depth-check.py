#!/usr/bin/env python3
"""Check a concept, design-problem or low-level-design page against PLAN.md's
definition of done: question ordering (High -> Medium -> Low), every question
has an answer and a trap, and the explanation is at least 1.3x the words of
the Q&A section.

Usage: python3 scripts/depth-check.py <path/to/page.md> [...]

Revision pages are exempt from this check (see PLAN.md); don't run it on them.
"""
import re
import sys

PRIORITY_RANK = {"High": 0, "Medium": 1, "Low": 2}

QUESTION_RE = re.compile(
    r"\*\*Q \((High|Medium|Low)\):(.*?)\*\*(.*?)(?=\*\*Q \((?:High|Medium|Low)\):|\Z)",
    re.DOTALL,
)


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def check_file(path: str) -> bool:
    with open(path, encoding="utf-8") as f:
        text = f.read()

    ok = True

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
            print(f"{path}: FAIL — questions are not ordered High -> Medium -> Low")
            ok = False
        last_rank = rank
        if "Answer:" not in body:
            print(f"{path}: FAIL — a {priority} question has no 'Answer:'")
            ok = False
        if "The trap:" not in body:
            print(f"{path}: FAIL — a {priority} question has no 'The trap:'")
            ok = False

    n = len(questions)
    if n < 4:
        print(f"{path}: FAIL — only {n} question(s); a narrow topic needs about 5-6, a broad one 7-10+")
        ok = False

    qa_words = word_count(qa_section)
    explanation_words = word_count(text) - qa_words - word_count("## Interview Questions")
    if qa_words == 0:
        print(f"{path}: FAIL — Q&A section has no words")
        return False
    ratio = explanation_words / qa_words
    if ratio < 1.3:
        print(
            f"{path}: FAIL — explanation is only {ratio:.2f}x the Q&A word count "
            f"(explanation={explanation_words}, qa={qa_words}); needs >= 1.3x"
        )
        ok = False

    if ok:
        print(f"{path}: OK — {n} questions, ordered, ratio {ratio:.2f}x")
    return ok


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    all_ok = True
    for path in sys.argv[1:]:
        if not check_file(path):
            all_ok = False

    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
