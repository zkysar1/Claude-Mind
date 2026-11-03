#!/usr/bin/env python3
"""check-tree-index-parses.py — pre-commit Gate 17 and iteration-push's pre-push check: refuse to
commit or push a knowledge-tree index (`<world>/knowledge/tree/_tree.yaml`) the tree readers cannot load.

WHY: one YAML error in the index fails every reader at once — tree.py read_tree() exits 1, so
retrieve.sh dies on every box that receives the file — and no commit or push gate parsed it.
Measured on a peer deployment, 2026-10-15 (g-115-12629): a hand-edited summary put one lone
apostrophe inside a single-quoted scalar (PyYAML: expected <block end>, line 3781 column 275);
the commit gates that ran and tree-sync-check.sh (rc 0) did not parse the file, iteration-push
merged and pushed it, and two boxes' retrieve.sh answered a ParserError until a hand fix about
14 minutes later. tree-yaml-validate-gate.py already refuses such a Write/Edit; this gate covers
what that one cannot see (a shell write, a hand edit outside the harness, a textual merge) at the
two chokepoints Bash cannot skip.

CHECK: the readers' own acceptance test with the readers' own loader. tree.py read_tree() opens the
file as UTF-8, runs yaml.safe_load, and exits 1 unless the result is a mapping holding `nodes`.
This gate refuses on exactly those three outcomes — bytes that are not UTF-8, a YAML error, a top
level that is not a mapping with `nodes` — so it accepts nothing a reader rejects and rejects
nothing a reader accepts. It reads the STAGED blob (pre-commit) or the blob at the pushed tip
(push), never the working-tree file: a fix made after `git add` is not in the commit.

MODES:
  --staged                every staged add/modify/rename of a tree index (pre-commit)
  --push-range BASE HEAD  tree indexes whose content differs between BASE and HEAD, read at HEAD
                          (iteration-push, before `git push`). An index that is broken at HEAD but
                          identical to BASE is not carried by this push, so it is not refused:
                          refusing it would strand every unrelated commit behind a defect this
                          push did not introduce.
  --file PATH             one file on disk — how to re-check a repair before committing it

FAIL DIRECTION (guard-4349): refuse only on a positive finding. A fault of the gate's own (no git,
an unreadable blob, PyYAML missing, any unexpected exception) exits 0 with a warning and a
fail_open firing, because a hook that refuses on its own fault wedges every commit that stages the
index. The residual gap: a fault lets an unparseable index through, and the edit-time gate and the
next reader are then the only backstops. --file reports a fault as exit 3 instead — a person
re-checking a repair must not read a mistyped path as a pass.

OVERRIDE: `TREE_INDEX_PARSE_OVERRIDE="<why>" git commit ...` (iteration-push passes its environment
through, so the same variable clears the push check). Logged as an override firing, never silent.

Exit 0 = clean / nothing to check / overridden / gate fault; 1 = refused; 3 = --file could not check.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, NamedTuple, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

GATE_ID = "check-tree-index-parses"
OVERRIDE_ENV = "TREE_INDEX_PARSE_OVERRIDE"
# The index sits directly in knowledge/tree/, wherever the world is placed in the repo. A skills
# index (.claude/skills/_tree.yaml) is a different file with a different reader.
TREE_INDEX_SUFFIX = "knowledge/tree/_tree.yaml"


class Problem(NamedTuple):
    line: int       # 1-based; 0 = the finding has no position
    column: int
    message: str
    snippet: str    # the offending line with a caret under the column; "" when there is none


def is_tree_index(path: str) -> bool:
    return path == TREE_INDEX_SUFFIX or path.endswith("/" + TREE_INDEX_SUFFIX)


def find_problem(blob: bytes) -> Optional[Problem]:
    """None when the readers would load `blob`, else what they would choke on."""
    import yaml  # inside on purpose: a missing PyYAML is a gate fault (ImportError), not a verdict
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError as e:
        return Problem(0, 0, f"not valid UTF-8 (byte {e.start}: {e.reason})", "")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        if mark is None:  # e.g. a ReaderError: no mark, the message carries the position
            return Problem(0, 0, str(e).replace("\n", " "), "")
        message = getattr(e, "problem", None) or str(e).replace("\n", " ")
        if getattr(e, "context", None):
            message = f"{message} ({e.context})"
        return Problem(mark.line + 1, mark.column + 1, message,
                       mark.get_snippet(indent=6, max_length=120) or "")
    if not (isinstance(data, dict) and "nodes" in data):
        return Problem(0, 0, "the top level is not a mapping with a `nodes` key "
                             "(tree.py read_tree() exits 1 on this)", "")
    return None


def _git(root: Path, *args: str) -> bytes:
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=120)
    except Exception as e:  # noqa: BLE001 — a broken git is OUR fault, never a verdict on the index
        raise RuntimeError(f"git {args[0]}: {type(e).__name__}: {e}") from e
    if proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} rc={proc.returncode}: "
                           f"{proc.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return proc.stdout


def _targets(root: Path, args: argparse.Namespace) -> list[tuple[str, str, Callable[[], bytes]]]:
    """(path, where it was read, a reader for its bytes) for every tree index this run covers."""
    if args.file:
        return [(args.file, "on disk", Path(args.file).read_bytes)]
    if args.staged:
        names = _git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
        where, spec = "staged", lambda p: f":0:{p}"
    else:
        base, head = args.push_range
        names = _git(root, "diff", "--name-only", "--diff-filter=ACMR", "-z", base, head, "--")
        where, spec = f"at {head}", lambda p: f"{head}:{p}"
    paths = [p for p in names.decode("utf-8", "replace").split("\0") if is_tree_index(p)]
    return [(p, where, lambda s=spec(p): _git(root, "cat-file", "blob", s)) for p in paths]


def _caller(args: argparse.Namespace) -> str:
    return "core/githooks/pre-commit" if args.staged else "core/scripts/iteration-push.sh"


def _log(args: argparse.Namespace, decision: str, trigger: str, reason: str = "", error: str = "") -> None:
    """Telemetry, fail-open: a logging failure never changes the verdict."""
    try:
        from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash" argv[0]
        extra = (["--override-reason", reason[:300]] if reason else []) + \
                (["--gate-error", error[:300]] if error else [])
        subprocess.run(bash_cmd(SCRIPT_DIR / "gate-log.sh", GATE_ID, decision,
                                "--caller", _caller(args), "--trigger", trigger[:200], *extra),
                       capture_output=True, text=True, timeout=30)
    except Exception:  # noqa: BLE001
        pass


def _fault(args: argparse.Namespace, why: str) -> int:
    print(f"[{GATE_ID}] WARNING: could not check the tree index ({why}) — NOT refusing; "
          "the gate fails open on its own faults (guard-4349).", file=sys.stderr)
    if not args.file:
        _log(args, "fail_open", "gate fault", error=why)
    return 3 if args.file else 0


def _refuse(args: argparse.Namespace, findings: list[tuple[str, str, Problem]]) -> int:
    listing = ", ".join(path for path, _, _ in findings)
    # --file is a re-check, not a commit or a push: an inherited override must not make it report a pass.
    override = "" if args.file else os.environ.get(OVERRIDE_ENV, "").strip()
    if override:
        _log(args, "override", listing, reason=override)
        print(f"[{GATE_ID}] OVERRIDDEN ({override}): unparseable tree index let through: {listing}",
              file=sys.stderr)
        return 0
    if args.push_range:  # the pre-commit hook's _gate logs its own block
        _log(args, "block", listing)
    for path, where, problem in findings:
        print(f"[{GATE_ID}] REFUSED: {path} ({where}) cannot be loaded by the tree readers — "
              "tree.py read_tree(), and so retrieve.sh, would fail on every box that receives it.",
              file=sys.stderr)
        at = f"{path}:{problem.line}:{problem.column}" if problem.line else path
        print(f"  {at}: {problem.message}", file=sys.stderr)
        if problem.snippet:
            print(problem.snippet, file=sys.stderr)
        if "'" in problem.snippet:
            print("  A lone apostrophe inside a single-quoted value is the usual cause: write it as two "
                  "apostrophes ('') or switch that value to double quotes.", file=sys.stderr)
    first = findings[0][0]
    print(f"  Re-check a repair without committing:  python3 core/scripts/check-tree-index-parses.py "
          f"--file {first}   (py -3 on Windows)", file=sys.stderr)
    if args.staged:
        print("  A refused commit leaves what it staged STAGED, and every iteration-push then defers "
              "(guard-741) until you fix the file, `git add` it and commit, or unstage it with "
              f"`git restore --staged -- {first}`.", file=sys.stderr)
        print(f"  Override (logged): {OVERRIDE_ENV}=\"<why>\" git commit ...", file=sys.stderr)
    elif args.push_range:
        print("  Nothing was pushed. The check reads the tip being pushed, so a commit that fixes the "
              "file clears it on the next iteration-push.", file=sys.stderr)
        print(f"  Override (logged): {OVERRIDE_ENV}=\"<why>\" bash core/scripts/iteration-push.sh ...",
              file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Refuse a knowledge-tree index the tree readers cannot load.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="check the staged blobs (pre-commit)")
    mode.add_argument("--push-range", nargs=2, metavar=("BASE", "HEAD"),
                      help="check indexes that differ between BASE and HEAD, read at HEAD (pre-push)")
    mode.add_argument("--file", metavar="PATH", help="check one file on disk")
    ap.add_argument("--repo", default=".", help="repository root (default: the current directory)")
    args = ap.parse_args(argv)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="replace")  # the snippet is index content: never die printing it
    findings: list[tuple[str, str, Problem]] = []
    faults: list[str] = []
    try:
        for path, where, read in _targets(Path(args.repo), args):
            try:
                problem = find_problem(read())
            except Exception as e:  # noqa: BLE001 — OUR fault (unreadable blob, no PyYAML), not the index's
                faults.append(f"{path}: {type(e).__name__}: {e}")
                continue
            if problem:
                findings.append((path, where, problem))
    except Exception as e:  # noqa: BLE001
        return _fault(args, f"{type(e).__name__}: {e}")
    if findings:  # a positive finding outranks a fault on some other index
        return _refuse(args, findings)
    if faults:
        return _fault(args, "; ".join(faults))
    if args.file:
        print(f"[{GATE_ID}] OK: {args.file} loads the way the tree readers load it.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
