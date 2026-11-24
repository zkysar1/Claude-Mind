"""test_iteration_push_upstream_resolve.py — : the integrate
resolves the UPSTREAM name ONCE and proves the landed tree.

Pre-fix, _ip_merge_upstream passed the NAME origin/$BRANCH to `merge-tree`
and AGAIN to `commit-tree`; a fetch landing between the two resolved it a
second time, so the merge commit recorded as its second parent a commit the
merge never included — and every later correct merge treated that parent's
changes as already integrated (omni-3015 finding 2, ZDS-Mind cc-11,
2026-10-15: 58 files stranded at an older state on origin/main until a hand
repair). Post-fix the name is resolved into an id before either shape and
that id is what the merge merges and what the commit records; after
commit-tree the script re-runs the merge against the same id and refuses to
land a commit whose tree is not what merge-tree computes.

Hermetic: a bare origin plus two clones under tmp_path, file:// only.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push import (  # noqa: E402
    PUSH_SH, _clone_pair, _commit_file, _default_flags, _must, _tip,
)

GIT_IMPL = textwrap.dedent("""\
    #!/usr/bin/env bash
    # The actual wrapper body. $1 = marker, $2 = advance script, $3 = real
    # git, $4 = advance log. Once, on the FIRST `commit-tree` of this run,
    # move the advance clone's work to origin — i.e. move origin/main in the
    # window between the merge-tree and the commit-tree (the external fetch
    # of the incident, simulated at the point the pre-fix code was blind to
    # it). The marker is touched ONLY if the advance push succeeds — a
    # marker that survives a failed move would let the test pass about a
    # ref that never moved.
    set -u
    marker="$1"; advance="$2"; real="$3"; advlog="$4"; shift 4
    if [ ! -e "$marker" ]; then
      _ct=0
      for a in "$@"; do
        if [ "$a" = "commit-tree" ]; then _ct=1; break; fi
      done
      if [ "$_ct" = 1 ]; then
        if "$advance" >"$advlog" 2>&1; then
          touch "$marker"
        fi
      fi
    fi
    exec "$real" "$@"
""")

ADVANCE = textwrap.dedent("""\
    #!/usr/bin/env bash
    # Simulate the incident's external fetch: (1) create one new commit on
    # the advance clone and push it to the bare origin; (2) move the
    # INTEGRATE CLONE's remote-tracking ref refs/remotes/origin/main to the
    # new tip — that is what a `git fetch` landing in the window does.
    # Step 2 is the load-bearing half: git resolves the NAME origin/main
    # against the local remote-tracking ref, which only a fetch moves.
    # Uses the REAL git binary, never the wrapper: a call rewritten through
    # the wrapper would re-enter it with shifted arguments and fail.
    set -eu
    advrepo="__ADVREPO__"
    intrepo="__INTREPO__"
    realgit="__REALGIT__"
    f="$advrepo/advance.txt"
    n="$(cat "$advrepo/.advance-n" 2>/dev/null || echo 0)"
    n=$((n + 1))
    echo "$n" > "$advrepo/.advance-n"
    printf 'advance-%s\\n' "$n" >> "$f"
    "$realgit" -C "$advrepo" add advance.txt
    "$realgit" -C "$advrepo" commit -q -m "advance $n" -- advance.txt
    "$realgit" -C "$advrepo" push -q origin main
    # A real fetch into the integrate clone: copies the new objects AND
    # moves refs/remotes/origin/main to the new tip. (A bare update-ref
    # fails on the nonexistent object — the 2026-10-16 second red.)
    "$realgit" -C "$intrepo" fetch -q origin
""")


def _install_ref_mover(tmp_path: Path, advance_repo: Path, integrate_repo: Path,
                       bare_origin: Path) -> tuple:
    """A PATH dir whose `git` wrapper moves origin/main once, on the first
    commit-tree of the run (i.e. after the merge-tree, before the
    commit-tree's own git resolves anything else). Returns the marker and the
    dir, which _push_cmd puts first on PATH; the test asserts BOTH the marker
    and the bare origin ref."""
    bindir = tmp_path / "gitwrap"
    bindir.mkdir()
    real = subprocess.run(
        ["which", "git"], capture_output=True, text=True, check=True,
    ).stdout.strip()
    marker = tmp_path / "ref-moved.marker"
    advlog = tmp_path / "advance.log"
    advance = tmp_path / "advance.sh"
    advance.write_text(
        ADVANCE.replace("__ADVREPO__", str(advance_repo))
               .replace("__INTREPO__", str(integrate_repo))
               .replace("__REALGIT__", real),
        encoding="utf-8",
    )
    advance.chmod(0o755)
    (bindir / "git-impl").write_text(GIT_IMPL, encoding="utf-8")
    (bindir / "git-impl").chmod(0o755)
    (bindir / "git").write_text(
        f"#!/bin/sh\nexec '{bindir / 'git-impl'}' '{marker}' '{advance}' '{real}' '{advlog}' \"$@\"\n",
        encoding="utf-8",
    )
    (bindir / "git").chmod(0o755)
    # The bare origin ref BEFORE the move: the test's independent evidence
    # that the ref moved (a marker alone would be a self-attesting signal).
    (tmp_path / "pre-move-origin.txt").write_text(
        _must(bare_origin, "rev-parse", "refs/heads/main"), encoding="utf-8")
    return marker, bindir


def _push_cmd(repo: Path, *flags: str, stub_dir: Path = None) -> list:
    if stub_dir is None:
        return [BASH, str(PUSH_SH), "--repo", str(repo), *flags]
    # Git Bash puts its own bin dirs ahead of an inherited PATH, so a stub dir placed there
    # cannot shadow git (guard-4445). Prepend it inside the shell instead, through `pwd`:
    # a C:/ path would split at its drive colon (as in test_iteration_push).
    return [BASH, "-c", 'PATH="$(cd "$1" && pwd):$PATH"; shift; exec bash "$@"', "_",
            stub_dir.as_posix(), str(PUSH_SH), "--repo", str(repo), *flags]


def test_ref_move_between_merge_tree_and_commit_tree_records_the_merged_id(tmp_path):
    """Acceptance (1): origin/main moves in the merge-tree..commit-tree
    window; the landed merge's second parent must be the id merge-tree
    merged — the pre-move tip — not the newer tip the name now resolves to.
    Pre-fix, commit-tree re-resolved the name and recorded the NEWER commit
    as second parent (the incident's shape)."""
    origin, a, b = _clone_pair(tmp_path)
    # B's commit: the upstream work A will merge (true-merge shape: A is
    # ahead by a1, origin by b1).
    _commit_file(b, "b1.txt", "b1\n", "B: b1")
    _must(b, "push", "-q", "origin", "main")
    _must(a, "fetch", "-q", "origin")
    pre_move_tip = _tip(a, "origin/main")
    _commit_file(a, "a1.txt", "a1\n", "A: a1")  # local only; the integrate merges

    env = dict(os.environ)
    log_file = tmp_path / "push.log"
    env["ITERATION_PUSH_LOG_FILE"] = str(log_file)
    pre_move_bare = (tmp_path / "pre-move-origin.txt")  # written by the installer
    marker, bindir = _install_ref_mover(tmp_path, b, a, origin)
    pre_move_bare_ref = pre_move_bare.read_text(encoding="utf-8").strip()

    r = subprocess.run(_push_cmd(a, *_default_flags("--no-push"), stub_dir=bindir),
                       capture_output=True, text=True, timeout=120, env=env)
    assert r.returncode == 0, r.stderr
    advlog = tmp_path / "advance.log"
    assert marker.exists(), (
        "origin/main never moved inside the merge window — the test is not "
        "proving the incident shape. advance log:\n"
        f"{advlog.read_text(encoding='utf-8') if advlog.exists() else '<none>'}\n"
        f"push stderr:\n{r.stderr}")
    post_move_bare_ref = _must(origin, "rev-parse", "refs/heads/main")
    assert post_move_bare_ref != pre_move_bare_ref, (
        "the bare origin ref did not actually move — the marker is "
        "self-attesting and the test proves nothing")
    assert _tip(a) != pre_move_tip, "the integrate did not land a merge"
    second_parent = _must(a, "rev-parse", "HEAD^2")
    assert second_parent == pre_move_tip, (
        f"the merge commit's second parent is {second_parent}, not the id "
        f"merge-tree merged ({pre_move_tip}) — a ref that moved between "
        "merge-tree and commit-tree was recorded as a parent the merge "
        "never included (g-115-12628)")
    # The tree must be the merge of the PRE-move state too: the moved commit
    # is neither in the tree nor folded in silently.
    assert _must(a, "cat-file", "-p", "HEAD") .count("tree ") == 1
    assert "advance.txt" not in _must(a, "ls-tree", "-r", "--name-only", "HEAD")


def test_forced_tree_mismatch_after_commit_tree_is_refused(tmp_path):
    """Acceptance (2): after commit-tree, the recomputed merge-tree of HEAD
    and the resolved upstream id must equal the new commit's tree. A merge
    driver whose output grows on every run makes the recomputation differ —
    the integrate must refuse (rc 1, no merge commit) instead of landing a
    tree no merge produced."""
    origin, a, b = _clone_pair(tmp_path)
    marker = tmp_path / "nondet-marker"
    marker.touch()
    # Driver: result = %A (ours) + a marker line GROWING each run + %B.
    # merge-tree runs drivers on blobs, so two runs over the SAME inputs
    # start %A from the same ours-blob each time — but the marker line is
    # appended from a file that grows, so run 1 and run 2 differ.
    driver = (
        f"cp '%A' '%A.tmp' && printf 'NDRIVER' >> '{marker}' && "
        f"printf '\\n' >> '%A' && cat '{marker}' >> '%A.tmp' && "
        f"printf '\\n' >> '%A.tmp' && cat '%B' >> '%A.tmp' && mv '%A.tmp' '%A'; true"
    )
    (a / ".git" / "info" / "attributes").write_text("m.txt merge=nd\n")
    _must(a, "config", "merge.nd.driver", driver)
    _commit_file(a, "m.txt", "base\n", "base m")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _commit_file(b, "m.txt", "base\nb-line\n", "B: m")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "m.txt", "base\na-line\n", "A: m")

    head_before = _tip(a)
    env = dict(os.environ)
    log_file = tmp_path / "push.log"
    env["ITERATION_PUSH_LOG_FILE"] = str(log_file)
    # --strict: the defer must be visible as a non-zero exit (soft_exit is
    # fail-soft by default — the same contract the merge-race tests use).
    r = subprocess.run(_push_cmd(a, *_default_flags("--no-push", "--strict")),
                       capture_output=True, text=True, timeout=120, env=env)
    logged = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
    all_out = r.stderr + "\n" + logged
    assert r.returncode == 1, (
        f"the integrate landed a commit whose tree the recomputed merge "
        f"does not produce — rc={r.returncode}\n{all_out}")
    assert "post-commit-tree check (g-115-12628)" in all_out, all_out
    assert "merge DEFERRED" in all_out, all_out
    assert _tip(a) == head_before, "a merge commit was landed anyway"
    assert "NDRIVERNDRIVER" in marker.read_text(encoding="utf-8"), (
        "the nondeterministic driver ran fewer than twice — the check did "
        "not re-run the merge")
