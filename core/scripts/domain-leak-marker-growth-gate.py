#!/usr/bin/env python3
"""domain-leak-marker-growth-gate.py — refuse a commit that raises the marked-file count.

Gate M4 of core/githooks/commit-msg. The GROWTH half of the domain border wall
(g-115-10050 outcome 2); the sibling of domain-leak-commit-gate.py (M3, the
term-addition gate). M3 stops NEW domain terms reaching framework files; this
stops the EXEMPTION POPULATION growing: every file that claims the marker is
skipped by the domain-term scanner for EVERY blocklist term, with a one-line
rationale as the only review, so a rising count is the wall quietly shrinking
from the inside. The measured growth (bravo, cc-13, 2026-09-15) was ~two new
opt-outs a day while nothing counted them.

WHY THIS LIVES IN commit-msg. A trailer bypass cannot be seen by pre-commit
(the message does not exist yet), which is the same reason M3 lives here.
commit-msg receives the message file as $1 and, for a pathspec commit, git
exports GIT_INDEX_FILE so `git grep --cached` sees exactly what the commit
will contain (pinned by test_hot_path_size_gate.py::test_pathspec_commit_is_seen_as_committed).

WHAT IS COUNTED. A file CLAIMS the marker when at least one line OPENS A COMMENT
with the token, judged by the single source of truth every consumer reads
(_domain_leak_marker, g-115-10246) — a bare prose mention of the token claims
nothing. That is exactly the population the unit-1 census counts, so the
ratchet baseline in meta/audit-baselines.yaml and this gate cannot disagree on
what a "marked file" is. The predicate is read from that module, never
re-declared here: a second copy is the drift g-115-10246 exists to prevent.

GROWTH ONLY (guard-1426). The gate refuses a commit that RAISES the marked-file
count — staged count > HEAD count. A commit that removes opt-outs (or swaps one
for another, net zero) is allowed: the ratchet can only go down, and a whole-
population gate would fail every commit once the backlog existed. The count is
the number of DISTINCT files claiming the marker under scope, not the number
of marker lines, which matches the census key the baseline is seeded from.

SCOPED BY TRACKED CONTENT (guard-6519). The population is read with
`git grep` against the index (--cached) and HEAD over the SHIPPED tier
(core/ .claude/ mind_api/ CLAUDE.md), the SAME scope the unit-1 census uses.
Tracked content at one commit is identical on every box, which is the property
a fleet-merged baseline needs; a working-tree walk would count scratch files
and print a different number per box.

FAIL-OPEN BY CONTRACT (guard-1562). A git error, an empty tree, a missing index
or any unexpected exception ALLOWS the commit with a WARN. A commit hook that
refuses on its own plumbing fault wedges the shared tree for every agent, which
is strictly worse than the marker growth it is trying to bound.

Usage:
  (hook)  --commit-msg-file <path>   exit 1 = refuse, 0 = allow
  (cli)   --check                    report the staged-vs-HEAD delta, exit 1 if it grows
  (cli)   --staged-report            same as --check, always exit 0
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

GATE_ID = "domain-leak-marker-growth-gate"
TAG = "[domain-leak-marker-growth-gate]"
DEFAULT_TRAILER = "domain-leak-marker-override:"
MIN_JUSTIFICATION = 12

# SCOPE: mirrors _domain_leak_marker_census.SCOPE_ROOTS ( unit 1) —
# the shipped tier as git sees it. WIDER than the scanner's scan dirs on
# purpose: the commit gates, the rule-vs-convention gate and the seed transforms
# each read the marker over their own scope, so a marker in core/tests/gates can
# still suppress something. The census's by-directory table shows which part of
# the count sits inside the scanner's own dirs.
SCOPE_ROOTS = ("core", ".claude", "mind_api", "CLAUDE.md")
GIT_TIMEOUT_S = 60

# Single source of truth for the marker construct (). MARKER_ANCHORED_ERE
# is the canonical POSIX ERE and is usable by `git grep -E` directly — no python
# re involved, so the bash and python consumers cannot drift on this path.
from _domain_leak_marker import MARKER_ANCHORED_ERE  # noqa: E402


def _git_grep_claiming(repo: Path, at_head: bool) -> set:
    """Set of repo-relative paths that claim the marker under SCOPE_ROOTS at one
    tree. `at_head` reads the committed HEAD tree (git prefixes each match with
    `HEAD:`, which is stripped); otherwise it reads the STAGED index (--cached,
    bare paths). git grep exits 0 (match) or 1 (no match) — both are a valid
    reading; any other code raises, and the caller fails open."""
    cmd = ["git", "-C", str(repo), "grep", "-lE", "-e", MARKER_ANCHORED_ERE]
    cmd += ["HEAD"] if at_head else ["--cached"]
    cmd += ["--", *SCOPE_ROOTS]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"git grep could not run: {exc}") from exc
    if r.returncode not in (0, 1):
        raise RuntimeError(f"git grep exited {r.returncode}: {r.stderr.strip()[:200]}")
    files = set()
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        if at_head and line.startswith("HEAD:"):
            line = line[len("HEAD:"):]
        files.add(line)
    return files


def in_merge(repo: Path) -> bool:
    r = subprocess.run(["git", "-C", str(repo), "rev-parse", "-q", "--verify", "MERGE_HEAD"],
                       capture_output=True, text=True)
    return r.returncode == 0


def evaluate(repo: Path) -> dict:
    """{head_count, staged_count, delta, newly, removed}.

    `delta` is staged minus head over DISTINCT claiming files; a commit is
    refused only when delta > 0. `newly`/`removed` are the sets, for the
    refusal text and the audit record."""
    head = _git_grep_claiming(repo, at_head=True)
    staged = _git_grep_claiming(repo, at_head=False)
    return {
        "head_count": len(head),
        "staged_count": len(staged),
        "delta": len(staged) - len(head),
        "newly": sorted(staged - head),
        "removed": sorted(head - staged),
    }


def parse_override(message: str, trailer: str = DEFAULT_TRAILER):
    """(justification | None, note). Comment lines are ignored — the hook reads
    the raw message file before git's cleanup strips them. Single-line by
    construction, matching what the audit record stores (g-115-8218)."""
    rx = re.compile(r"^\s*" + re.escape(trailer) + r"\s*(.*?)\s*$", re.IGNORECASE)
    for line in message.splitlines():
        if line.startswith("#"):
            continue
        m = rx.match(line)
        if not m:
            continue
        just = m.group(1)
        if len(just) < MIN_JUSTIFICATION:
            return None, ("trailer found but the justification is too short "
                          "(%d chars; need >= %d)" % (len(just), MIN_JUSTIFICATION))
        return just, ""
    return None, ""


def _ledger_path():
    from _paths import WORLD_DIR  # type: ignore
    if not WORLD_DIR:
        raise RuntimeError("WORLD_DIR unresolved")
    return Path(WORLD_DIR) / "override-bypass-ledger.jsonl"


def write_ledger(repo: Path, ev: dict, justification: str, message: str) -> str:
    """Append the override record through the shared locked appender. Returns ""
    on success, else a WARN reason. Never raises: an audit-write failure must
    not wedge the commit."""
    try:
        from _fileops import locked_append_jsonl  # type: ignore
        subject = next((ln.strip() for ln in message.splitlines()
                        if ln.strip() and not ln.startswith("#")), "")
        try:
            head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                                  capture_output=True, text=True).stdout.strip() or None
        except Exception:
            head = None
        record = {
            "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "gate": GATE_ID,
            "override_token": hashlib.sha1(
                justification.encode("utf-8", errors="replace")).hexdigest()[:12],
            "justification": justification[:1000],
            "agent": os.environ.get("MIND_AGENT") or None,
            "session_id": os.environ.get("MIND_SID") or None,
            "context": {
                "caller": "core/githooks/commit-msg",
                "head_before": head,
                "commit_subject": subject[:200],
                "head_count": ev["head_count"],
                "staged_count": ev["staged_count"],
                "newly_added": ev["newly"],
                "removed": ev["removed"],
            },
        }
        locked_append_jsonl(_ledger_path(), record)
        return ""
    except Exception as e:
        return "audit append failed: %s" % e


def refusal_text(ev: dict, trailer: str, note: str) -> str:
    lines = [
        TAG + " REFUSED — this commit raises the marked-file count.",
        "",
        "  Marked files (claiming the domain-leak-exempt marker) under scope:",
        "    HEAD:   %d" % ev["head_count"],
        "    staged: %d  (net + %d)" % (ev["staged_count"], ev["delta"]),
    ]
    if ev["newly"]:
        lines.append("")
        lines.append("  Newly claiming (this commit ADDS an opt-out):")
        for p in ev["newly"][:25]:
            lines.append("    + " + p)
        if len(ev["newly"]) > 25:
            lines.append("    ... and %d more" % (len(ev["newly"]) - 25))
    lines += [
        "",
        "  Every marker is a permanent hole the domain-term scanner will never look",
        "  through again (g-115-10050). Removing opt-outs is always allowed — the",
        "  ratchet can only go down — so genericize the term and drop the marker",
        "  rather than trading one opt-out for another.",
        "",
        "  Fix — pick one:",
        "    1. Genericize the term ('service', 'remote storage', 'the framework')",
        "       per .claude/rules/domain-free-examples.md and remove the marker.",
        "    2. If the marker is genuinely FUNCTIONAL here, keep it but understand",
        "       you are adding a permanent exemption that the census now counts.",
        "",
        "  Override (audited) — add a ONE-LINE trailer to the commit message:",
        "    " + trailer + " <why a new opt-out is justified>",
        "  (>= %d chars; only the first line is stored)" % MIN_JUSTIFICATION,
    ]
    if note:
        lines += ["", "  NOTE: " + note]
    return "\n".join(lines)


def run_gate(repo: Path, msg_file, out=sys.stdout) -> int:
    if in_merge(repo):
        print(TAG + " merge commit — not gated (merges combine already-gated commits)", file=out)
        return 0
    try:
        ev = evaluate(repo)
    except Exception as e:
        print(TAG + " WARN: could not evaluate marker growth (%s) — allowing commit" % e, file=out)
        return 0
    if ev["delta"] <= 0:
        return 0
    message = ""
    if msg_file:
        try:
            message = Path(msg_file).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            print(TAG + " WARN: cannot read commit message (%s)" % e, file=out)
    justification, note = parse_override(message)
    if justification:
        warn = write_ledger(repo, ev, justification, message)
        print(TAG + " OVERRIDE accepted — marked-file count %d -> %d (%d new) — recorded to "
                    "the override-bypass audit%s"
              % (ev["head_count"], ev["staged_count"], len(ev["newly"]),
                 "" if not warn else " (WARN: " + warn + ")"), file=out)
        return 0
    print(refusal_text(ev, DEFAULT_TRAILER, note), file=out)
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", help="repo root (default: git toplevel of cwd)")
    ap.add_argument("--commit-msg-file", help="commit-msg hook shape: path to the message file")
    ap.add_argument("--check", action="store_true",
                    help="report the staged-vs-HEAD marker delta; exit 1 if it grows")
    ap.add_argument("--staged-report", action="store_true",
                    help="like --check but always exit 0")
    args = ap.parse_args(argv)

    if args.repo:
        repo = Path(args.repo).resolve()
    else:
        try:
            repo = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"],
                                       capture_output=True, text=True).stdout.strip())
        except Exception as e:
            print(TAG + " WARN: not in a git work tree (%s) — nothing to gate" % e)
            return 0

    if args.check or args.staged_report:
        try:
            ev = evaluate(repo)
        except Exception as e:
            print(TAG + " WARN: could not evaluate (%s)" % e)
            return 0
        if ev["delta"] <= 0:
            print(TAG + " CLEAN: marked-file count does not grow (%d -> %d)."
                  % (ev["head_count"], ev["staged_count"]))
            return 0
        print(refusal_text(ev, DEFAULT_TRAILER, ""))
        return 0 if args.staged_report else 1

    return run_gate(repo, args.commit_msg_file)


if __name__ == "__main__":
    sys.exit(main())
