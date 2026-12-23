#!/usr/bin/env python3
"""Pick the routine-lens question for a routine goal (aspirations-state-update
Step 5r).

Step 5r rotates one question from reflection-templates.yaml routine_lens so
that each run of a recurring goal is asked a different one over time:

    question_index = hash(goal.id + str(goal.achievedCount)) % len(questions)

The model had to Read the whole templates file on every routine close and then
"compute" that hash, which it cannot do: the pick was whatever it chose, so the
rotation was not real. This script reads the file and does the arithmetic with
a stable hash (SHA-256 of "<goal_id><achieved_count>"; Python's hash() is
salted per process and would not rotate reproducibly).

  routine-question-pick.py --goal-id g-115-12 --achieved-count 7

Prints one JSON object: index, count (number of questions), question. When the
file or the list cannot be read it prints index null, count 0, question "" and
an error line, and exits 0, so the routine path never stalls on it.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "config" / "reflection-templates.yaml"


def pick(goal_id, achieved_count, questions):
    seed = "%s%s" % (goal_id, achieved_count)
    index = int(hashlib.sha256(seed.encode("utf-8")).hexdigest(), 16) % len(questions)
    return index, questions[index]


def load_questions(path=TEMPLATES):
    import yaml
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    qs = (data.get("routine_lens") or {}).get("questions")
    if not isinstance(qs, list) or not qs or not all(isinstance(q, str) and q.strip() for q in qs):
        raise ValueError("routine_lens.questions missing or not a list of strings in %s" % path)
    return qs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--goal-id", required=True)
    ap.add_argument("--achieved-count", required=True, type=int)
    ap.add_argument("--templates", default=str(TEMPLATES), help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        qs = load_questions(args.templates)
        index, question = pick(args.goal_id, args.achieved_count, qs)
        out = {"index": index, "count": len(qs), "question": question}
    except Exception as e:  # noqa: BLE001 — fail-open, reported
        out = {"index": None, "count": 0, "question": "", "error": str(e)[:300]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
