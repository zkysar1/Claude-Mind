"""test_iteration_push.py — bidirectional GitHub-sync coverage (daemon-safe).

Black-box subprocess tests of iteration-push.sh against HERMETIC tmp git repos:
a bare "origin" plus two clones (A = this machine, B = the other machine).
Never touches the real repo's remotes, never hits the network (file:// clones).

The core scenario under test is the 2026-07-03 multi-machine wedge: machine B
pushes first, machine A's push turns non-fast-forward, and pre-fix the script
retried the same doomed push forever. Post-fix it fetches, merges (never
rebases, never forces), and pushes the merge — both machines' commits reach
origin regardless of which computer they were made on.

Also covers the .gitattributes merge=union lane for APPEND-ONLY agent ledgers
(skill-invocations.jsonl, health/*.jsonl): same-agent-two-machines EOF appends
self-resolve instead of wedging the integrate step.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
import git_attributes_block  # noqa: E402

PUSH_SH = CORE_SCRIPTS / "iteration-push.sh"


@pytest.fixture(autouse=True)
def dead_daemon_hop(tmp_path_factory, monkeypatch):
    """: BODY_WM_PATH stops at the daemon hop (guard-2617), so a script run here that writes working
    memory through the daemon would write the LIVE one. Point the hop (RT_DIR) at a port nothing serves."""
    rt_dir = tmp_path_factory.mktemp("no-daemon")
    (rt_dir / "daemon.port").write_text("1", encoding="utf-8")
    for name in ("RT_PORT_FILE", "RT_PID_FILE", "RT_PARENT_PID_FILE", "RT_SPAWN_LOG"):   # an inherited one overrides RT_DIR
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RT_DIR", str(rt_dir))
    monkeypatch.setenv("RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("RT_NO_AUTOSPAWN", "1")
    return rt_dir


def test_the_daemon_hop_goes_nowhere(dead_daemon_hop):
    """Positive control for dead_daemon_hop: the runtime the wrappers source reads this dir, and nothing serves it."""
    r = subprocess.run([BASH, "-c", 'source "$1" && printf "%s\n" "$RT_DIR" && { rt_is_up && echo up || echo down; }',
                        "_", (CORE_SCRIPTS / "_runtime.sh").as_posix()], capture_output=True, text=True, timeout=60)
    assert r.stdout.splitlines() == [str(dead_daemon_hop), "down"], r.stdout + r.stderr


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=60,
    )


def _must(repo: Path, *args: str) -> str:
    r = _git(repo, *args)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"
    return r.stdout.strip()


def _commit_file(repo: Path, rel: str, content: str, msg: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _must(repo, "add", rel)
    _must(repo, "commit", "-q", "-m", msg, "--", rel)


def _tip(repo: Path, ref: str = "HEAD") -> str:
    return _must(repo, "rev-parse", ref)


def _clone_pair(tmp_path: Path):
    """bare origin + two configured clones with one shared base commit."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)],
                   capture_output=True, text=True, check=True)
    clones = []
    for name in ("cloneA", "cloneB"):
        c = tmp_path / name
        subprocess.run(["git", "clone", "-q", str(origin), str(c)],
                       capture_output=True, text=True, check=True)
        _must(c, "config", "user.name", f"test-{name}")
        _must(c, "config", "user.email", f"{name}@test.local")
        clones.append(c)
    a, b = clones
    _commit_file(a, "base.txt", "base\n", "base commit")
    _must(a, "push", "-q", "-u", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _must(b, "branch", "-q", "--set-upstream-to=origin/main", "main")
    return origin, a, b


def _run_push(repo: Path, *flags: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), *flags],
        capture_output=True, text=True, timeout=120,
    )


def _default_flags(*extra: str) -> list:
    # min-commits 1 + fetch-interval 0 => deterministic push + always-fetch
    return ["--min-commits", "1", "--fetch-interval-min", "0", *extra]


# --------------------------------------------------------------------------- #
# basic push behavior (pre-existing contract)
# --------------------------------------------------------------------------- #
def test_basic_push_when_ahead(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "f1.txt", "one\n", "A: f1")
    r = _run_push(a, *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert "push OK" in r.stderr
    assert _must(a, "rev-parse", "origin/main") == _tip(a)


def test_throttled_below_thresholds(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "f1.txt", "one\n", "A: f1")
    # fresh commit, min-commits 5, age floor 20m => defer
    r = _run_push(a, "--min-commits", "5", "--max-age-min", "20",
                  "--no-fetch", "--strict")
    assert r.returncode == 0
    assert "throttled" in r.stderr
    # origin unchanged (still at base)
    assert _must(a, "rev-parse", "origin/main") != _tip(a)


def test_forced_zero_thresholds_push_what_throttling_would_defer(tmp_path):
    """Graceful-stop D6.65 flush: forced-zero thresholds must push a batch the
    defaults decline.

    Deliberately the SAME scenario as test_throttled_below_thresholds directly
    above — one fresh commit, 1 ahead — asserting the OPPOSITE outcome. That
    pair is the contract graceful-stop D6.65 (graceful-stop-teardown.sh) rests on:
    mid-loop batching is correct because another iteration will always follow,
    but at shutdown there is no next iteration, so a deferred batch is stranded
    (observed: 7 commits unpushed ~12h after a stop). g-115-4134.
    """
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "f1.txt", "one\n", "A: f1")
    r = _run_push(a, "--min-commits", "0", "--max-age-min", "0",
                  "--fetch-interval-min", "0", "--strict")
    assert r.returncode == 0, r.stderr
    assert "throttled" not in r.stderr, \
        "forced-zero thresholds must not defer — the stop path has no next iteration"
    assert "push OK" in r.stderr
    assert _must(a, "rev-parse", "origin/main") == _tip(a)


def test_graceful_stop_flush_precedes_the_s3_flush():
    """The D6.65 git flush must run BEFORE the D6.7 S3 flush, and stay fail-soft.

    Ordering is load-bearing, not cosmetic: iteration-push does fetch+MERGE,
    which mutates git-tracked files under agents/<agent>/ (journal.jsonl,
    experience.jsonl and changelog.jsonl are all tracked — only session/ and
    sessions/ are gitignored). Those paths sit inside the owned-set D6.7 pushes
    to S3, so a merge landing AFTER that flush leaves local newer than S3 —
    exactly the machine-move stranding D6.7 exists to prevent.

    Paired with the behavioral test above per guard-1451 (a structural test is
    never sufficient alone): that one proves the flush flushes, this one proves
    it is wired in at a position where the flush is safe. g-115-4134.
    """
    # D4.5 to D6.8 run in graceful-stop-teardown.sh, which the skill calls (2026-12-18).
    skill = PROJECT_ROOT / "core" / "scripts" / "graceful-stop-teardown.sh"
    src = skill.read_text(encoding="utf-8")

    push_idx = src.find("iteration-push.sh\" --min-commits 0")
    assert push_idx != -1, "D6.65 forced-zero git flush invocation is missing"
    s3_idx = src.find("owncloud-flush.sh")
    assert s3_idx != -1, "D6.7 S3 flush invocation is missing"
    assert push_idx < s3_idx, (
        "D6.65 git flush must precede the D6.7 S3 flush — a merge after the "
        "flush strands local-newer-than-S3 state on a machine move"
    )

    invocation = src[push_idx:src.find("\n", push_idx)]
    # guard-775: without --strict, iteration-push's soft_exit() returns 0 on
    # every path, so the stop can never be aborted by a push failure. Adding
    # --strict here would let a transient network error break the stop sequence.
    assert "--strict" not in invocation, \
        "stop-path flush must stay fail-soft — --strict would let a push failure abort the stop"
    assert "--fetch-interval-min 0" in invocation, \
        "stop-path flush must defeat the fetch throttle — no next iteration will correct a stale origin ref"


def test_up_to_date_noop(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    r = _run_push(a, *_default_flags("--strict"))
    assert r.returncode == 0
    assert "nothing to push" in r.stderr


# --------------------------------------------------------------------------- #
# the multi-machine wedge (fetch + integrate)
# --------------------------------------------------------------------------- #
def test_nonff_heals_by_merge_then_push(tmp_path):
    """THE core fix: B pushed first; A must fetch+merge+push, not wedge."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "from_b.txt", "b\n", "B: change")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: change")

    r = _run_push(a, *_default_flags("--strict"))
    assert r.returncode == 0, f"stderr: {r.stderr}"
    assert "integrating" in r.stderr and "push OK" in r.stderr

    # origin now contains BOTH machines' work; A fully converged (0/0)
    _must(a, "fetch", "-q", "origin", "main")
    counts = _must(a, "rev-list", "--left-right", "--count",
                   "origin/main...main")
    assert counts.split() == ["0", "0"], f"not converged: {counts}"
    files = _must(a, "ls-tree", "-r", "--name-only", "origin/main")
    assert "from_a.txt" in files and "from_b.txt" in files


def test_behind_only_fast_forwards_without_push(tmp_path):
    """A has nothing to push but B pushed: A must still catch up (fetch side)."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "from_b.txt", "b\n", "B: change")
    _must(b, "push", "-q", "origin", "main")

    r = _run_push(a, *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert "integrating" in r.stderr and "nothing to push" in r.stderr
    # A's main advanced to B's commit (fast-forward, no merge bubble)
    assert _tip(a) == _must(a, "rev-parse", "origin/main")
    assert (a / "from_b.txt").exists()


def test_fetch_throttle_skips_fetch(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    # prime FETCH_HEAD (fresh)
    _must(a, "fetch", "origin", "main")
    r = _run_push(a, "--min-commits", "1", "--fetch-interval-min", "60",
                  "--strict")
    assert r.returncode == 0
    assert "fetch throttled" in r.stderr


def test_true_conflict_aborts_cleanly(tmp_path):
    """RMW-file conflict: abort the merge, leave the tree pristine, fail-soft."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "base.txt", "B version\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "A version\n", "A: rewrite base")
    a_tip_before = _tip(a)

    r_strict = _run_push(a, *_default_flags("--strict"))
    assert r_strict.returncode == 1          # strict surfaces the failure
    assert "MERGE CONFLICT" in r_strict.stderr

    # no mid-merge state left behind; local commit intact; tree clean
    assert not (a / ".git" / "MERGE_HEAD").exists()
    assert _tip(a) == a_tip_before
    assert _must(a, "status", "--porcelain") == ""
    # origin untouched (B's tip)
    assert _must(a, "rev-parse", "origin/main") == _tip(b)

    # non-strict: same behavior but exit 0 (never blocks the loop)
    r_soft = _run_push(a, *_default_flags())
    assert r_soft.returncode == 0


def test_conflict_names_the_paths_and_their_merge_drivers(tmp_path):
    """A conflict abort must ATTRIBUTE itself: name each unmerged path and the
    merge driver it resolved to (g-115-6593).

    Before this, every abort site logged "investigate which store conflicted"
    and then ran `git merge --abort` on the next line, destroying the only
    state that could answer it -- 388 integrates / 6 conflict events / 17d on
    cc-02 produced ZERO attributable conflicts, so any gate phrased as
    "agent-ledger conflict count over the window" was unsatisfiable by
    construction.

    THE ORDERING IS THE INVARIANT, and the last assertion is what pins it:
    `git diff --diff-filter=U` returns EMPTY once the merge is aborted, so
    moving the capture below the abort still logs a line -- the NONE REPORTED
    one -- and every other assertion here would still pass. That branch
    existing is what makes this test discriminating rather than decorative.
    """
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "base.txt", "B version\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "A version\n", "A: rewrite base")

    r = _run_push(a, *_default_flags("--strict"))
    assert r.returncode == 1
    assert "MERGE CONFLICT" in r.stderr

    line = [ln for ln in r.stderr.splitlines() if "conflicted paths" in ln]
    assert line, f"no conflict-attribution line in stderr:\n{r.stderr}"
    attribution = line[0]
    assert "base.txt" in attribution, attribution
    assert "merge=" in attribution, attribution
    # Capture must precede the abort -- see the docstring.
    assert "NONE REPORTED" not in attribution, attribution


def test_dry_run_mutates_nothing(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "from_b.txt", "b\n", "B: change")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: change")
    _must(a, "fetch", "-q", "origin", "main")   # make A aware of divergence
    a_tip_before = _tip(a)
    origin_tip_before = _must(a, "rev-parse", "origin/main")

    r = _run_push(a, "--min-commits", "1", "--dry-run", "--strict")
    assert r.returncode == 0
    assert "WOULD merge" in r.stderr
    assert _tip(a) == a_tip_before                       # no merge commit
    _must(a, "fetch", "-q", "origin", "main")
    assert _must(a, "rev-parse", "origin/main") == origin_tip_before  # no push


def test_no_fetch_skips_integrate(tmp_path):
    """--no-fetch preserves the old push-only behavior under an explicit flag."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "from_b.txt", "b\n", "B: change")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: change")
    a_tip_before = _tip(a)

    r = _run_push(a, "--min-commits", "1", "--no-fetch", "--strict")
    assert r.returncode == 1                 # non-ff push fails (old wedge)
    assert "push FAILED" in r.stderr
    assert _tip(a) == a_tip_before           # and nothing was merged


# --------------------------------------------------------------------------- #
# push-race recovery ( — the rb-3970 phantom-window shape)
# --------------------------------------------------------------------------- #
def test_pushrace_recovery_lands_same_invocation(tmp_path):
    """THE 2026-07-18 phantom shape: A's pre-push fetch is THROTTLED, so the
    integrate step compares against a stale tracking ref (BEHIND=0, merge
    skipped) while B has already pushed — A's push rejects non-fast-forward.
    Pre-fix the script deferred and the next iteration re-failed identically
    under the same throttle. Post-fix the in-invocation recovery (unthrottled
    fetch + merge + one retry push) lands the commit in the SAME run."""
    origin, a, b = _clone_pair(tmp_path)
    # Prime A's FETCH_HEAD so a 60-min throttle suppresses the pre-push fetch.
    _must(a, "fetch", "origin", "main")
    # B pushes AFTER A's fetch — A's tracking ref is now stale.
    _commit_file(b, "from_b.txt", "b\n", "B: change")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: change")

    r = _run_push(a, "--min-commits", "1", "--fetch-interval-min", "60",
                  "--strict")
    assert r.returncode == 0, f"recovery should land the push: {r.stderr}"
    assert "fetch throttled" in r.stderr          # the stale-ref precondition
    assert "push rejected (race shape)" in r.stderr
    assert "push-race recovery OK" in r.stderr
    # origin holds BOTH machines' commits; A fully converged
    _must(a, "fetch", "-q", "origin", "main")
    counts = _must(a, "rev-list", "--left-right", "--count",
                   "origin/main...main")
    assert counts.split() == ["0", "0"], f"not converged: {counts}"
    files = _must(a, "ls-tree", "-r", "--name-only", "origin/main")
    assert "from_a.txt" in files and "from_b.txt" in files


def test_pushrace_recovery_conflict_defers_cleanly(tmp_path):
    """Race recovery hits a TRUE content conflict on the recovery merge: it
    aborts cleanly (no MERGE_HEAD debris), defers fail-soft, and never
    forces — same safety contract as the primary integrate step."""
    origin, a, b = _clone_pair(tmp_path)
    _must(a, "fetch", "origin", "main")           # throttle precondition
    _commit_file(b, "base.txt", "B version\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "A version\n", "A: rewrite base")
    a_tip_before = _tip(a)

    r = _run_push(a, "--min-commits", "1", "--fetch-interval-min", "60",
                  "--strict")
    assert r.returncode == 1, f"true conflict must defer: {r.stderr}"
    assert "push rejected (race shape)" in r.stderr
    assert "recovery merge CONFLICT" in r.stderr
    # clean abort: no mid-merge state, local commit intact, tree pristine
    assert not (a / ".git" / "MERGE_HEAD").exists()
    assert _tip(a) == a_tip_before
    assert _must(a, "status", "--porcelain") == ""
    # origin untouched (B's tip) — never forced
    _must(a, "fetch", "-q", "origin", "main")
    assert _must(a, "rev-parse", "origin/main") == _tip(b)


def test_pushrace_shape_is_read_in_a_long_refusal(tmp_path):
    """A refusal longer than a pipe holds is still read as the race. While it was piped into
    `grep -q`, the grep ended at its first match, the printf behind it died, and pipefail turned
    the match into a miss: "push FAILED", no recovery. A few lines did the same on a busy box."""
    origin, a, _b = _clone_pair(tmp_path)
    hook = origin / "hooks" / "update"
    hook.write_text("#!/bin/sh\necho 'cannot lock ref'\nseq 1 60000\nexit 1\n", newline="\n")
    hook.chmod(0o755)
    _commit_file(a, "long.txt", "long\n", "A: refused with a long answer")

    r = _run_push(a, *_default_flags())
    assert "push rejected (race shape)" in r.stderr, r.stderr[-600:]


# --------------------------------------------------------------------------- #
# merge=union lane for append-only agent ledgers
# --------------------------------------------------------------------------- #
def test_union_merge_selfresolves_appendonly(tmp_path):
    """Same agent appends the same ledger on two machines: union keeps both."""
    origin, a, b = _clone_pair(tmp_path)
    # hermetic copy of the real repo's union rules
    _commit_file(a, ".gitattributes",
                 "agents/*/skill-invocations.jsonl merge=union\n"
                 "agents/*/health/*.jsonl merge=union\n",
                 "attrs")
    _commit_file(a, "agents/x/skill-invocations.jsonl",
                 '{"n":1}\n', "ledger base")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")

    # both machines append at EOF from the same base
    ledger = "agents/x/skill-invocations.jsonl"
    (b / ledger).write_text('{"n":1}\n{"n":"from-b"}\n',
                            encoding="utf-8", newline="\n")
    _must(b, "add", ledger)
    _must(b, "commit", "-q", "-m", "B: append", "--", ledger)
    _must(b, "push", "-q", "origin", "main")

    (a / ledger).write_text('{"n":1}\n{"n":"from-a"}\n',
                            encoding="utf-8", newline="\n")
    _must(a, "add", ledger)
    _must(a, "commit", "-q", "-m", "A: append", "--", ledger)

    r = _run_push(a, *_default_flags("--strict"))
    assert r.returncode == 0, f"union merge should self-resolve: {r.stderr}"
    assert "push OK" in r.stderr
    merged = (a / ledger).read_text(encoding="utf-8")
    assert '{"n":1}' in merged
    assert '{"n":"from-a"}' in merged and '{"n":"from-b"}' in merged


def _union_attrs_pre_merge() -> bool:
    """True when origin/main's .gitattributes carries the ledger-merge entries
    but the local checkout does not yet (behind box, merge deferred) — check-attr
    then reports 'unspecified' for box-state reasons, not regression (g-115-1940;
    extended for the g-115-2767 ayoai-ledger migration). Checks BOTH the union
    needle (line-append-safe ledgers) and the ayoai-ledger needle (RMW ledgers)
    so a box behind on EITHER migration skips rather than fails. A needle absent
    locally but present in origin = behind box; absent everywhere returns False
    so a REAL regression (entry removed everywhere) still fails the test."""
    needles = ("skill-invocations.jsonl merge=union",
               "journal.jsonl merge=ayoai-ledger")
    try:
        ga = PROJECT_ROOT / ".gitattributes"
        local = ga.read_text(encoding="utf-8") if ga.is_file() else ""
        missing = [n for n in needles if n not in local]
        if not missing:
            return False  # local carries both migrations — run the test
        r = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), "show", "origin/main:.gitattributes"],
            capture_output=True, text=True, timeout=10,
        )
        origin = r.stdout if r.returncode == 0 else ""
        # Behind box: a needle absent locally but present in origin.
        return any(n in origin for n in missing)
    except Exception:
        return False


def _release_routed_repo(tmp_path: Path) -> Path:
    """A scratch repo routed the way an installed clone is (): a root .gitattributes that
    routes nothing, which is what a deployment is left with when an install keeps its own file
    whole, plus the release's routes in the managed block of .git/info/attributes that
    install-git-hooks.sh writes. Reading the clone's own root file instead would test how old
    that file is, not the release."""
    repo = tmp_path / "attr-repo"
    repo.mkdir()
    _must(repo, "init", "-q")
    (repo / ".gitattributes").write_text("# a root file kept whole from an older release\n",
                                         encoding="utf-8", newline="\n")
    status = git_attributes_block.install(PROJECT_ROOT, None, repo / ".git" / "info" / "attributes")
    assert status.startswith("updated"), status
    return repo


@pytest.mark.skipif(
    _union_attrs_pre_merge(),
    reason="origin/main has the union .gitattributes entries but this checkout "
           "pre-dates the merge — heals when iteration-push integrates origin "
           "(g-115-1940)",
)
def test_real_repo_union_scope_is_evidence_gated(tmp_path):
    """Probe of the routing an installed clone has (the release routes in the managed block, never
    the deployment's own root .gitattributes, g-360-37): line-append-safe ledgers get
    merge=union; RMW ledgers (rewritten/pruned/archived) route to the record-aware
    merge=ayoai-ledger driver (g-115-2767), NOT unspecified — leaving them
    unspecified stranded cross-box MIND commits, and union would resurrect
    pruned/edited lines."""
    paths = {
        "agents/alpha/skill-invocations.jsonl": "union",
        "agents/alpha/health/2026-01-01.jsonl": "union",
        # RMW ledgers → record-aware ayoai-ledger driver (), NOT
        # unspecified: union resurrects pruned/edited lines, and unspecified
        # stranded cross-box MIND commits (the exact reason  added it).
        "agents/alpha/journal.jsonl": "ayoai-ledger",       # index rewrites
        "agents/alpha/changelog.jsonl": "ayoai-ledger",     # pruning
        "agents/alpha/experience.jsonl": "ayoai-ledger",    # archival
        "agents/alpha/aspirations.jsonl": "ayoai-ledger",   # RMW status updates
        # Counters that two loops rewrite (): a reducer handover aborted
        # its integrate on exactly these two paths (merge 3c3c921bac).
        "agents/alpha/aspirations-meta.json": "ayoai-ledger",   # goal_count rewrites
        "agents/alpha/health/.last-check": "ayoai-ledger",      # cadence marker
        # Documents an agent's scripts keep rewriting (): unrouted, each has
        # stopped a box from taking main at all.
        "agents/alpha/experiential-index.yaml": "ayoai-ledger",
        "agents/alpha/weakness-report.yaml": "ayoai-ledger",
        "agents/alpha/developmental-stage.yaml": "ayoai-ledger",
        # The six readings/baselines ledgers that carried
        # merge=ayoai-append-ledger here ( routing + 
        # migration) LEFT the tracked tree on 2026-10-22 (): they now
        # live in the deployment's world/ storage root (world/readings/,
        # gitignored by design), and check-attr reports `unspecified` for the
        # old paths — so they are deliberately absent from this dict. Their
        # routing history (the union-interleaving defect, merge 10069ea4c0,
        # guard-6868) survives in .gitattributes' git log; the driver's behavior
        # stays pinned by test_git_merge_append_ledger.py.
    }
    r = subprocess.run(
        ["git", "-C", str(_release_routed_repo(tmp_path)), "check-attr", "merge", "--",
         *paths.keys()],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr
    for line in r.stdout.strip().splitlines():
        path, _, value = (s.strip() for s in line.split(":", 2))
        assert value == paths[path.replace("\\", "/")], line


@pytest.mark.parametrize("path", ["agents/alpha/aspirations.jsonl",
                                  "agents/alpha/aspirations-meta.json"])
def test_real_repo_queue_ledger_is_pinned_to_lf(path, tmp_path):
    """The agent queue ledger and its counter file are checked out with LF on every box
    (g-378-13965; the counter file, g-115-16059).

    `* text=auto` plus core.autocrlf=true (the Git-for-Windows default) writes CRLF into
    the working copy on every update git makes to the file. The own-cloud cache layer
    compares that copy with the store byte for byte, so identical records read as
    both-diverged and the refresh is declined. The pin fixes the checkout; the
    comparator stays byte-faithful (guard-987).
    """
    r = subprocess.run(
        ["git", "-C", str(_release_routed_repo(tmp_path)), "check-attr", "text", "eol", "--", path],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr
    got = {}
    for line in r.stdout.strip().splitlines():
        _path, attr, value = (s.strip() for s in line.split(":", 2))
        got[attr] = value
    assert got == {"text": "set", "eol": "lf"}, r.stdout



# --------------------------------------------------------------------------- #
# churn self-heal for the dirty-tree merge deadlock ( + )
#
# The deadlock (per ): origin advances a file that THIS machine has
# UNSTAGED churn on. `git merge` refuses BEFORE starting (no MERGE_HEAD), the
# tree is deferred, and the churn re-creates every cycle so it never
# self-heals. Two healable namespaces (all-or-nothing scan first):
#   - agents/<other>/* (owncloud re-materialised sibling state): CLEARED —
#     origin is authoritative, owncloud re-syncs next cycle ().
#   - agents/<self>/* (own ledgers; changelog re-appends on EVERY write, so
#     pre-2249 the defer wedged a behind box forever — cc-05
#     15-ahead/53-behind): COMMITTED pathspec-limited, then merged + pushed
#     ().
# NEVER touches staged entries (guard-741: a concurrent agent's in-flight
# staged work) nor any file outside agents/* (core/world). Any such file in
# the blocking set defers the WHOLE tree untouched.
# --------------------------------------------------------------------------- #
def _run_push_env(repo: Path, agent: str, *flags: str) -> subprocess.CompletedProcess:
    """_run_push with MIND_AGENT set — the script reads it to identify 'self'."""
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), *flags],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "MIND_AGENT": agent},
    )


def _seed_and_sync(a: Path, b: Path, files: dict) -> None:
    """Commit tracked files from A, push to origin, pull into B (shared base)."""
    for rel, content in files.items():
        _commit_file(a, rel, content, f"seed {rel}")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")


def _clear_line(r: subprocess.CompletedProcess, rel: str) -> str:
    """The one log line the self-heal wrote about clearing `rel`."""
    lines = [ln for ln in r.stderr.splitlines()
             if rel in ln and ("nothing lost" in ln or "DISCARDING" in ln)]
    assert len(lines) == 1, r.stderr
    return lines[0]


def _kept_copies(repo: Path, rel: str) -> list:
    """The copies of `rel` the self-heal kept before clearing it."""
    return sorted((repo / ".git" / "iteration-push-cleared").glob(f"*/{rel}"))


def test_selfheal_dirty_tracked_crossagent_clears_and_merges(tmp_path):
    """t1: unstaged tracked agents/<other>/* churn overlapping the merge is
    cleared; the merge retries and succeeds; A's own commit survives; the
    cross-agent file converges to origin's version."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n"})
    # B advances the cross-agent file at origin
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _must(b, "push", "-q", "origin", "main")
    # A has its own framework commit to push
    _commit_file(a, "core/scripts/foo.sh", "echo hi\n", "A: framework work")
    # ...plus UNSTAGED cross-agent churn overlapping the incoming merge
    (a / "agents/bravo/state.jsonl").write_text("dirty-churn\n",
                                                encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"stderr: {r.stderr}"
    assert "self-heal: clearing" in r.stderr
    assert "after churn self-heal" in r.stderr
    assert "push OK" in r.stderr
    #  shipped these DISCARDING lines with no test;  folds
    # the assertion in here rather than filing a third goal. One line PER cleared
    # tracked path. The count line above stays byte-identical (guard-695).
    assert ("self-heal: DISCARDING uncommitted tracked cross-agent work: "
            "agents/bravo/state.jsonl") in r.stderr, r.stderr
    assert "clearing 1 tracked + 0 untracked cross-agent file(s)" in r.stderr
    # Identical to neither HEAD nor origin, so the bytes are kept first, under
    # their blob id, and the line says where (user directive 2026-12-03).
    [kept] = _kept_copies(a, "agents/bravo/state.jsonl")
    assert kept.read_bytes() == b"dirty-churn\n"
    oid = _must(a, "hash-object", "--no-filters", str(kept))
    assert _clear_line(r, "agents/bravo/state.jsonl").endswith(
        f"iteration-push-cleared/{oid}/agents/bravo/state.jsonl"), r.stderr

    # A fully converged; origin holds BOTH A's commit and B's bravo change
    _must(a, "fetch", "-q", "origin", "main")
    counts = _must(a, "rev-list", "--left-right", "--count", "origin/main...main")
    assert counts.split() == ["0", "0"], f"not converged: {counts}"
    tree = _must(a, "ls-tree", "-r", "--name-only", "origin/main")
    assert "core/scripts/foo.sh" in tree and "agents/bravo/state.jsonl" in tree
    # churn discarded → the file is origin's committed version, tree clean
    assert (a / "agents/bravo/state.jsonl").read_text() == "v2-from-b\n"
    assert _must(a, "status", "--porcelain") == ""
    assert not list((a / ".git").glob("iteration-push-restore.*"))   # : the retry landed


def test_selfheal_untracked_crossagent_clears_and_merges(tmp_path):
    """t2: an UNTRACKED agents/<other>/* file that collides with an incoming
    origin ADD is removed; the merge retries and brings origin's version."""
    origin, a, b = _clone_pair(tmp_path)
    # B adds a NEW cross-agent file at origin
    _commit_file(b, "agents/bravo/new.jsonl", "from-b\n", "B: new bravo file")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/bar.sh", "echo bar\n", "A: framework work")
    # A has an UNTRACKED file at the same path (collides with the incoming add)
    (a / "agents" / "bravo").mkdir(parents=True, exist_ok=True)
    (a / "agents/bravo/new.jsonl").write_text("untracked-local\n",
                                              encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"stderr: {r.stderr}"
    assert "self-heal: clearing" in r.stderr
    assert "push OK" in r.stderr
    #  (sq-018/sq-019 addendum): one line PER cleared untracked path.
    assert ("self-heal: DISCARDING untracked cross-agent file: "
            "agents/bravo/new.jsonl") in r.stderr, r.stderr
    assert "clearing 0 tracked + 1 untracked cross-agent file(s)" in r.stderr
    # untracked collision removed → merge brought origin's committed version
    assert (a / "agents/bravo/new.jsonl").read_text() == "from-b\n"
    assert _must(a, "status", "--porcelain") == ""
    [kept] = _kept_copies(a, "agents/bravo/new.jsonl")
    assert kept.read_bytes() == b"untracked-local\n"


def _run_push_shadowed(shim_dir: Path, repo: Path, *flags: str, extra_env: dict = None) -> subprocess.CompletedProcess:
    """iteration-push as alpha with shim_dir first on PATH, set inside the shell: Git for Windows'
    bash.exe puts its own bin dirs ahead of an inherited PATH, so a shim there never runs (guard-4445)."""
    return subprocess.run(
        [BASH, "-c", 'PATH="$(cd "$1" && pwd):$PATH"; shift; exec bash "$@"', "_", shim_dir.as_posix(),
         str(PUSH_SH), "--repo", str(repo), *flags],
        capture_output=True, text=True, timeout=120, env={**os.environ, "MIND_AGENT": "alpha", **(extra_env or {})})


def test_selfheal_clears_nothing_unless_every_unproven_copy_is_kept(tmp_path):
    """Every copy is made before anything is cleared: when one cannot be, the heal
    defers and not even the file already copied is cleared (user directive 2026-12-03)."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _commit_file(b, "agents/bravo/new.jsonl", "from-b\n", "B: new bravo file")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/keep.sh", "echo keep\n", "A: framework work")
    (a / "agents/bravo/state.jsonl").write_text("dirty-churn\n", encoding="utf-8", newline="\n")
    (a / "agents/bravo/new.jsonl").write_text("untracked-local\n", encoding="utf-8", newline="\n")
    # A cp that refuses the second file only: the tracked copy exists when it fails.
    shim = tmp_path / "bin" / "cp"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text('#!/bin/sh\ncase "$*" in *new.jsonl*) exit 1 ;; esac\n'
                    'PATH=/usr/bin:/bin exec cp "$@"\n', encoding="utf-8", newline="\n")
    shim.chmod(0o755)
    r = _run_push_shadowed(shim.parent, a, *_default_flags("--strict"))
    assert r.returncode == 1, r.stderr
    assert "could not keep a copy of agents/bravo/new.jsonl" in r.stderr, r.stderr
    assert "merge DEFERRED" in r.stderr, r.stderr
    assert "DISCARDING" not in r.stderr, r.stderr
    assert len(_kept_copies(a, "agents/bravo/state.jsonl")) == 1   # reached the second copy
    assert (a / "agents/bravo/state.jsonl").read_text() == "dirty-churn\n"
    assert (a / "agents/bravo/new.jsonl").read_text() == "untracked-local\n"


def test_selfheal_restores_a_locally_deleted_crossagent_file(tmp_path):
    """A merge refusal that names no path makes every dirty path blocking (here a
    --ff-only refused once with HEAD unmoved; a moved HEAD is the head-moved
    shape). A deleted partner file has no bytes to keep: it is restored, never
    a defer."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n"})
    _commit_file(b, "base.txt", "base v2\n", "B: base v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/gone.sh", "echo gone\n", "A: framework work")
    (a / "agents/bravo/state.jsonl").unlink()
    flag = tmp_path / "refused-once"
    shim = tmp_path / "bin" / "git"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text('#!/bin/sh\ncase "$*" in *"merge --ff-only"*)\n'
                    f'  [ -e "{flag.as_posix()}" ] || {{ : > "{flag.as_posix()}"; '
                    'echo "fatal: Not possible to fast-forward, aborting."; exit 128; } ;;\n'
                    f'esac\nexec "{Path(shutil.which("git")).as_posix()}" "$@"\n',
                    encoding="utf-8", newline="\n")
    shim.chmod(0o755)
    r = _run_push_shadowed(shim.parent, a, *_default_flags("--strict"))
    assert flag.exists(), r.stderr                       # the refusal happened
    assert r.returncode == 0, r.stderr
    assert "self-heal: clearing 1 tracked + 0 untracked" in r.stderr, r.stderr
    assert "nothing lost" in _clear_line(r, "agents/bravo/state.jsonl")
    assert (a / "agents/bravo/state.jsonl").read_text() == "v1\n"
    assert (a / "base.txt").read_text() == "base v2\n"


def test_selfheal_retry_conflict_puts_every_cleared_path_back(tmp_path):
    """: when the one merge retry does not land, each cleared path holds its
    pre-run bytes again. Without the put-back a file proven identical to the upstream
    is left at the older HEAD version. Here the heal commits this agent's own dirty
    file, so the retry meets a true content conflict (rc 2)."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/alpha/state.jsonl": "v1\n", "agents/bravo/aspirations.jsonl": "v1\n",
                          "agents/bravo/state.jsonl": "v1\n"})
    for rel, body in (("agents/alpha/state.jsonl", "alpha-from-b\n"), ("agents/bravo/aspirations.jsonl", "asp-from-b\n"),
                      ("agents/bravo/state.jsonl", "v2-from-b\n"), ("agents/bravo/new.jsonl", "new-from-b\n")):
        _commit_file(b, rel, body, f"B: {rel}")
    _must(b, "push", "-q", "origin", "main")
    before = {"agents/bravo/aspirations.jsonl": "asp-from-b\n",   # identical to the upstream, tracked
              "agents/bravo/new.jsonl": "new-from-b\n",           # identical to the upstream, untracked
              "agents/bravo/state.jsonl": "dirty-churn\n"}        # differs from both
    for rel, body in {**before, "agents/alpha/state.jsonl": "dirty-self\n"}.items():
        (a / rel).write_text(body, encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, r.stderr
    assert "self-heal: clearing 2 tracked + 1 untracked" in r.stderr, r.stderr
    assert "the merge retry hit a TRUE content conflict" in r.stderr, r.stderr
    for rel, body in before.items():
        assert (a / rel).read_text(encoding="utf-8") == body, f"{rel}\n{r.stderr}"
        assert f"put {rel} back as it was before the clear" in r.stderr, r.stderr
    assert _must(a, "show", "HEAD:agents/alpha/state.jsonl") == "dirty-self"   # own work is committed, not undone
    assert not list((a / ".git").glob("iteration-push-restore.*"))


def _refuse_ff_shim(tmp_path: Path, before_second: str) -> Path:
    """A git shim that refuses the first two `merge --ff-only` calls (the integrate and the
    self-heal's one retry) naming no path, so every dirty path counts as blocking.
    `before_second` is shell run just before the second refusal."""
    real = Path(shutil.which("git")).as_posix()
    count = (tmp_path / "ff-calls").as_posix()
    shim = tmp_path / "bin" / "git"
    shim.parent.mkdir()
    shim.write_text(
        '#!/bin/sh\ncase "$*" in *"merge --ff-only"*)\n'
        f'  n=$(($(cat "{count}" 2>/dev/null || echo 0)+1)); echo "$n" > "{count}"\n'
        f'  [ "$n" = 2 ] && {{ {before_second}; }}\n'
        '  [ "$n" -le 2 ] && { echo "fatal: Not possible to fast-forward, aborting."; exit 128; } ;;\n'
        f'esac\nexec "{real}" "$@"\n',
        encoding="utf-8", newline="\n")
    shim.chmod(0o755)
    return shim.parent


@pytest.mark.parametrize("arm", ["untouched", "rewritten", "unputtable"])
def test_selfheal_retry_refused_puts_every_cleared_path_back(tmp_path, arm):
    """, the refused (rc 1) retry. A file deleted locally goes back to deleted;
    a file written again between the clear and the retry keeps the newer bytes; a
    put-back that fails keeps the copy and says where it is."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": "v1\n", "agents/bravo/state.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/aspirations.jsonl", "asp-from-b\n", "B: bravo asp v2")
    _commit_file(b, "agents/bravo/new.jsonl", "new-from-b\n", "B: new bravo file")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/retry.sh", "echo retry\n", "A: framework work")
    asp, new, gone = (a / "agents/bravo/aspirations.jsonl", a / "agents/bravo/new.jsonl",
                      a / "agents/bravo/state.jsonl")
    asp.write_text("asp-from-b\n", encoding="utf-8", newline="\n")
    new.write_text("new-from-b\n", encoding="utf-8", newline="\n")
    gone.unlink()
    rewrite = f'printf "synced-again\\n" > "{asp.as_posix()}"' if arm == "rewritten" else ":"
    shim_dir = _refuse_ff_shim(tmp_path, rewrite)
    if arm == "unputtable":
        mv = shim_dir / "mv"
        mv.write_text('#!/bin/sh\ncase "$*" in *iteration-push-restore*aspirations*) exit 1 ;; esac\n'
                      'PATH=/usr/bin:/bin exec mv "$@"\n', encoding="utf-8", newline="\n")
        mv.chmod(0o755)

    r = _run_push_shadowed(shim_dir, a, *_default_flags("--strict"))
    assert r.returncode == 1, r.stderr
    assert "self-heal: clearing 2 tracked + 1 untracked" in r.stderr, r.stderr
    assert "merge retry still failed after clearing churn" in r.stderr, r.stderr
    assert new.read_text(encoding="utf-8") == "new-from-b\n", r.stderr
    assert not gone.exists(), r.stderr
    kept = list((a / ".git").glob("iteration-push-restore.*/agents/bravo/aspirations.jsonl"))
    if arm == "untouched":
        assert asp.read_text(encoding="utf-8") == "asp-from-b\n", r.stderr
        assert not list((a / ".git").glob("iteration-push-restore.*"))
    elif arm == "rewritten":
        assert asp.read_text(encoding="utf-8") == "synced-again\n", r.stderr
        assert "aspirations.jsonl changed again after it was cleared" in r.stderr, r.stderr
        assert not list((a / ".git").glob("iteration-push-restore.*"))
    else:
        assert asp.read_text(encoding="utf-8") == "v1\n", r.stderr   # HEAD's bytes: the put-back failed
        assert "aspirations.jsonl could not be put back" in r.stderr, r.stderr
        assert [p.read_text(encoding="utf-8") for p in kept] == ["asp-from-b\n"]


def _head_moves_shim(tmp_path: Path, repo: Path, calls: str = "1") -> Path:
    """A git shim that commits in `repo` just before each `merge --ff-only` whose number
    is in `calls`: another session's commit landing between commit-tree and the fast-forward."""
    real = Path(shutil.which("git")).as_posix()
    count = (tmp_path / "ff-calls").as_posix()
    shim = tmp_path / "bin" / "git"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text(
        '#!/bin/sh\ncase "$*" in *"merge --ff-only"*)\n'
        f'  n=$(($(cat "{count}" 2>/dev/null || echo 0)+1)); echo "$n" > "{count}"\n'
        f'  case " {calls} " in *" $n "*) "{real}" -C "{repo.as_posix()}" commit -q --allow-empty -m "other session" ;; esac ;;\n'
        f'esac\nexec "{real}" "$@"\n',
        encoding="utf-8", newline="\n")
    shim.chmod(0o755)
    return shim.parent


def _streak_shape(repo: Path) -> list:
    return (repo / ".git" / "iteration-push-defer-streak").read_text(encoding="utf-8").split()[::2]


def test_head_moved_under_the_merge_is_its_own_shape(tmp_path):
    """ + : a commit lands between commit-tree and the
    fast-forward. The bounded retry recomputes from the new HEAD and LANDS in
    this run (outcome 1); the race is named, it is not a dirty-defer, and dirty
    files that block nothing are not named or touched."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"core/scripts/live.sh": "echo v1\n"})
    _commit_file(b, "base.txt", "base v2\n", "B: base v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/mine.sh", "echo mine\n", "A: framework work")  # a true merge
    a_before = _tip(a)
    (a / "core/scripts/live.sh").write_text("echo a live edit\n", encoding="utf-8", newline="\n")

    r = _run_push_shadowed(_head_moves_shim(tmp_path, a), a, *_default_flags("--strict"))

    moved = _tip(a)
    assert moved != a_before  # control: the racer commit landed
    assert "other session" in _must(a, "log", "--format=%s"), r.stderr  # it is in history
    # Outcome 1: the retry recomputed and landed in THIS run, not deferred.
    assert r.returncode == 0, r.stderr
    assert "push OK" in r.stderr, r.stderr
    # The race was named (control: the head-moved shape fired and was logged).
    assert "head-moved" in r.stderr, r.stderr
    assert "merge DEFERRED" not in r.stderr and "self-heal" not in r.stderr, r.stderr
    assert "live.sh" not in r.stderr, r.stderr
    assert not (a / ".git" / "iteration-push-defer-streak").exists(), r.stderr
    assert (a / "core/scripts/live.sh").read_text() == "echo a live edit\n"


def test_head_moved_never_heals_a_partner_file_and_the_landing_is_this_run(tmp_path):
    """The retry recomputes from the new HEAD itself, so the landing happens in
    THIS run — no second run, no self-heal, and the partner's uncommitted file
    that blocks nothing is never named or touched."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n"})
    _commit_file(b, "base.txt", "base v2\n", "B: base v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/mine.sh", "echo mine\n", "A: framework work")
    (a / "agents/bravo/state.jsonl").write_text("partner row\n", encoding="utf-8", newline="\n")

    r = _run_push_shadowed(_head_moves_shim(tmp_path, a), a, *_default_flags("--strict"))

    assert r.returncode == 0, r.stderr
    assert "push OK" in r.stderr, r.stderr
    assert "head-moved" in r.stderr, r.stderr  # control: the race was named
    assert "self-heal" not in r.stderr and "DISCARDING" not in r.stderr, r.stderr
    assert "agents/bravo/state.jsonl" not in r.stderr, r.stderr
    assert (a / "agents/bravo/state.jsonl").read_text() == "partner row\n"
    assert not (a / ".git" / "iteration-push-defer-streak").exists(), r.stderr


def test_head_moved_on_the_selfheal_retry_is_absorbed_by_the_retry(tmp_path):
    """The first refusal is a real dirty tree and the self-heal clears it; the commit
    lands during the self-heal's merge retry. The bounded retry recomputes from the
    new HEAD and lands in THIS run (g-378-19991) — no streak, no defer."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/mine.sh", "echo mine\n", "A: framework work")
    (a / "agents/bravo/state.jsonl").write_text("dirty-churn\n", encoding="utf-8", newline="\n")

    r = _run_push_shadowed(_head_moves_shim(tmp_path, a, "2"), a, *_default_flags("--strict"))

    assert "self-heal: clearing" in r.stderr, r.stderr  # control: the first refusal was the dirty tree
    assert "head-moved" in r.stderr, r.stderr  # control: the race was named
    assert r.returncode == 0, r.stderr
    assert "push OK" in r.stderr, r.stderr
    assert "merge DEFERRED" not in r.stderr, r.stderr
    assert not (a / ".git" / "iteration-push-defer-streak").exists(), r.stderr


def test_head_moved_in_pushrace_recovery_is_named_and_heals_nothing(tmp_path):
    """Under a throttled fetch the first merge IS the recovery one. The racer lands
    mid-merge; the bounded retry recomputes from the new HEAD and lands in this run
    (g-378-19991). The race is named, nothing is cleared or touched."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n"})
    _must(a, "fetch", "origin", "main")  # throttle precondition: the first merge is the recovery one
    _commit_file(b, "from_b.txt", "b\n", "B: change")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: change")
    (a / "agents/bravo/state.jsonl").write_text("partner row\n", encoding="utf-8", newline="\n")

    r = _run_push_shadowed(_head_moves_shim(tmp_path, a), a, "--min-commits", "1",
                           "--fetch-interval-min", "60", "--strict")

    assert r.returncode == 0, r.stderr
    assert "push-race recovery OK" in r.stderr, r.stderr
    assert "head-moved" in r.stderr, r.stderr  # control: the race was named
    assert "recovery merge REFUSED" not in r.stderr, r.stderr  # no deferral under the new contract
    assert "self-heal" not in r.stderr, r.stderr
    assert (a / "agents/bravo/state.jsonl").read_text() == "partner row\n"


def test_a_repeating_head_moved_streak_raises_no_escalation(tmp_path):
    """A moved HEAD never prints the escalation headline a worker Body acts on
    (a dirty-defer prints it at 2). Under the bounded retry (g-378-19991) a racer
    is absorbed and never defers at all, so no streak and no escalation can arise
    from this shape."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "base.txt", "base v2\n", "B: base v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/mine.sh", "echo mine\n", "A: framework work")
    # One racer per run, on that run's first ff-attempt (counter reset each run).
    # A shim racing EVERY ff-attempt exhausts the budget instead — covered by
    # test_iteration_push_head_moved_retry.py's persistent-racer test.
    count = tmp_path / "ff-calls"
    runs = []
    for _ in range(3):
        shim = _head_moves_shim(tmp_path, a, "1")
        count.write_text("0", encoding="utf-8", newline="\n")
        runs.append(_run_push_shadowed(shim, a, *_default_flags("--strict")))

    for r in runs:
        assert r.returncode == 0, r.stderr
        # A run lands (push OK) or finds the checkout already converged (nothing to push);
        # neither is a defer.
        assert ("push OK" in r.stderr or "nothing to push" in r.stderr), r.stderr
    assert not (a / ".git" / "iteration-push-defer-streak").exists(), r.stderr
    out = "".join(r.stderr for r in runs)
    assert "ESCALATION REQUIRED" not in out, out


def test_selfheal_staged_crossagent_defers_guard741(tmp_path):
    """t3 (guard-741): a STAGED cross-agent change is a concurrent agent's
    in-flight work — NEVER discarded. The tree defers, staged work preserved."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/baz.sh", "echo baz\n", "A: framework work")
    # A STAGES a change to the cross-agent file (concurrent-agent staged work)
    (a / "agents/bravo/state.jsonl").write_text("staged-by-partner\n",
                                                encoding="utf-8", newline="\n")
    _must(a, "add", "agents/bravo/state.jsonl")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"should defer, not heal: {r.stderr}"
    assert "staged index entries present" in r.stderr
    assert "guard-741" in r.stderr
    assert "merge DEFERRED" in r.stderr
    # staged work NEVER discarded — content preserved AND still staged
    assert (a / "agents/bravo/state.jsonl").read_text() == "staged-by-partner\n"
    assert "agents/bravo/state.jsonl" in _must(a, "diff", "--cached", "--name-only")


def test_selfheal_self_dir_dirty_commits_and_merges(tmp_path):
    """t4 (): the TRUE cc-05 wedge shape — a union-attributed self
    ledger (health/*.jsonl) advanced at origin while THIS box holds an
    UNCOMMITTED append to the same ledger. git refuses the merge
    (checkout-over-dirty) even though content-level merge is clean
    (merge=union). The self churn is COMMITTED (pathspec-limited), the merge
    retries, union keeps BOTH appends, and the push converges. Pre-2249 this
    shape DEFERRED forever (own ledgers re-dirty every write — the cc-05
    15-ahead/53-behind wedge)."""
    origin, a, b = _clone_pair(tmp_path)
    # hermetic copy of the real repo's union rules (same as the union test)
    _commit_file(a, ".gitattributes",
                 "agents/*/skill-invocations.jsonl merge=union\n"
                 "agents/*/health/*.jsonl merge=union\n",
                 "attrs")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _seed_and_sync(a, b, {"agents/alpha/health/day.jsonl": "base\n"})
    # origin appends to alpha's ledger (another box merged alpha's history)
    _commit_file(b, "agents/alpha/health/day.jsonl", "base\nfrom-b\n",
                 "advance alpha ledger")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/qux.sh", "echo\n", "A: framework work")
    # THIS box's uncommitted append to its own ledger (re-appears every write)
    (a / "agents/alpha/health/day.jsonl").write_text("base\nlocal-append\n",
                                                     encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"should commit self churn and heal: {r.stderr}"
    assert "committing 1 SELF-namespace file(s) pre-merge" in r.stderr
    assert "push OK" in r.stderr
    # union kept BOTH sides' appends; tree fully converged and clean
    merged = (a / "agents/alpha/health/day.jsonl").read_text()
    assert "local-append" in merged and "from-b" in merged
    _must(a, "fetch", "-q", "origin", "main")
    counts = _must(a, "rev-list", "--left-right", "--count", "origin/main...main")
    assert counts.split() == ["0", "0"], f"not converged: {counts}"
    assert _must(a, "status", "--porcelain") == ""
    # the self-churn commit is attributed + traceable
    subjects = _must(a, "log", "--format=%s", "-8")
    assert "chore(alpha): pre-merge self-namespace churn" in subjects


def test_selfheal_self_dir_both_diverged_surfaces_conflict(tmp_path):
    """t4b ( rare shape): self file diverged on BOTH sides (origin
    advanced it AND local dirty). The self churn is committed (preserved in
    history), the merge then hits a TRUE content conflict which is aborted
    cleanly and surfaced LOUDLY — strictly better than the pre-2249 silent
    defer-forever: the local bytes are recoverable from the commit."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/alpha/state.jsonl": "v1\n"})
    _commit_file(b, "agents/alpha/state.jsonl", "v2-from-b\n", "advance alpha state")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/qux.sh", "echo\n", "A: framework work")
    (a / "agents/alpha/state.jsonl").write_text("dirty-self\n",
                                                encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"true divergence must surface, not push: {r.stderr}"
    assert "committing 1 SELF-namespace file(s) pre-merge" in r.stderr
    # the retry hit a real conflict; no mid-merge state left behind
    assert not (a / ".git" / "MERGE_HEAD").exists()
    # own bytes preserved in the pre-merge commit (recoverable)
    assert _must(a, "show", "HEAD:agents/alpha/state.jsonl") == "dirty-self"


def test_selfheal_mixed_self_and_crossagent_heals_both(tmp_path):
    """t6 (): blocking set spans BOTH namespaces — self churn is
    committed, cross-agent churn is cleared, merge retries and the push
    converges."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/alpha/state.jsonl": "v1\n",
                          "agents/bravo/state.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/quux.sh", "echo\n", "A: framework work")
    (a / "agents/alpha/state.jsonl").write_text("dirty-self\n",
                                                encoding="utf-8", newline="\n")
    (a / "agents/bravo/state.jsonl").write_text("dirty-bravo\n",
                                                encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"mixed self+cross should heal both: {r.stderr}"
    assert "committing 1 SELF-namespace file(s) pre-merge" in r.stderr
    assert "clearing 1 tracked + 0 untracked cross-agent file(s)" in r.stderr
    assert "push OK" in r.stderr
    # self churn committed; cross churn converged to origin's version
    assert _must(a, "show", "HEAD:agents/alpha/state.jsonl") == "dirty-self"
    assert (a / "agents/bravo/state.jsonl").read_text() == "v2-from-b\n"
    assert _must(a, "status", "--porcelain") == ""


def test_selfheal_mixed_blocking_set_defers_all_or_nothing(tmp_path):
    """t5: a mixed blocking set (one clearable agents/<other>/* + one
    non-clearable core/) defers the WHOLE tree untouched — the scope guard
    returns BEFORE clearing anything, so neither file is cleared."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n",
                          "core/scripts/shared.sh": "c1\n"})
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _commit_file(b, "core/scripts/shared.sh", "c2-from-b\n", "B: shared v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "agents/alpha/note.md", "note\n", "A: own work")
    # BOTH dirty: cross-agent (clearable) + core (never clearable)
    (a / "agents/bravo/state.jsonl").write_text("dirty-bravo\n",
                                                encoding="utf-8", newline="\n")
    (a / "core/scripts/shared.sh").write_text("dirty-core\n",
                                              encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"mixed set must defer: {r.stderr}"
    assert "outside agents/*" in r.stderr
    assert "merge DEFERRED" in r.stderr
    # ALL-OR-NOTHING: neither file cleared (defer touches nothing)
    assert (a / "agents/bravo/state.jsonl").read_text() == "dirty-bravo\n"
    assert (a / "core/scripts/shared.sh").read_text() == "dirty-core\n"


# --------------------------------------------------------------------------- #
# --no-push: the session-start continuity pull ()
# --------------------------------------------------------------------------- #
# owncloud-pull.sh no-ops on local backend by design, so on a local-backend
# deployment NOTHING fetched outside the autonomous loop and every assistant /
# reader session started on whatever the checkout was when the loop last ran
# (observed: 47 commits behind while a session actively read and wrote those
# files). The fix routes owncloud-pull.sh's local-backend branch here rather
# than re-deriving the hardened fetch+integrate. --no-push is what makes that
# safe: becoming current must not publish local state as a side effect of
# STARTING a session.
#
# Each test below is paired with a control that differs ONLY by the flag. A
# "did not push" assertion is otherwise satisfied by any scenario where nothing
# WOULD have pushed anyway, which is a test that passes forever while guarding
# nothing (guard-1832).

def test_no_push_integrates_origin_commits(tmp_path):
    """The POINT of the flag: a behind session becomes current."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "from_b.txt", "b\n", "B: change")
    _must(b, "push", "-q", "origin", "main")
    before = _tip(a)

    r = _run_push(a, *_default_flags("--no-push", "--strict"))
    assert r.returncode == 0, r.stderr
    assert "integrated 1 origin commit" in r.stderr, r.stderr
    assert _tip(a) != before, "local HEAD did not advance — no integrate happened"
    assert (a / "from_b.txt").exists(), "origin's file is not in the working tree"


def test_no_push_does_not_push_when_ahead(tmp_path):
    """THE REGRESSION TEST. Local is ahead, so the unflagged run pushes; the
    flagged run must integrate and stop. Asserts against origin's real ref, not
    just log text."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "from_a.txt", "a\n", "A: local work")
    origin_before = _must(a, "rev-parse", "origin/main")

    r = _run_push(a, *_default_flags("--no-push", "--strict"))
    assert r.returncode == 0, r.stderr
    assert "skipping push decision" in r.stderr, r.stderr
    _must(a, "fetch", "-q", "origin")
    assert _must(a, "rev-parse", "origin/main") == origin_before, \
        "--no-push PUBLISHED local commits — a session must not push by starting"


def test_control_same_scenario_does_push_without_the_flag(tmp_path):
    """Positive control for the test above. Identical setup minus --no-push:
    it MUST push. Without this, the 'did not push' assertion could be passing
    because the scenario never pushes at all."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "from_a.txt", "a\n", "A: local work")
    origin_before = _must(a, "rev-parse", "origin/main")

    r = _run_push(a, *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert "push OK" in r.stderr, r.stderr
    _must(a, "fetch", "-q", "origin")
    assert _must(a, "rev-parse", "origin/main") != origin_before, \
        "control did not push — the paired no-push assertion proves nothing"


def test_no_push_stops_before_push_even_when_integrate_is_a_noop(tmp_path):
    """The seam is placed after integrate, so the flag must still hold when
    there is nothing to integrate — i.e. it is not accidentally coupled to the
    merge path having run."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "from_a.txt", "a\n", "A: local work")

    r = _run_push(a, *_default_flags("--no-push", "--strict"))
    assert "skipping push decision" in r.stderr, r.stderr
    # never reached the push-decision logging below the seam
    assert "pushing " not in r.stderr, r.stderr
    assert "nothing to push" not in r.stderr, r.stderr


# --------------------------------------------------------------------------- #
# blocking-set narrowing ()
# --------------------------------------------------------------------------- #
# The self-heal classifier used to scan the ENTIRE dirty tree, and one path
# outside agents/* vetoed the whole heal. Because nothing clears that path, the
# veto repeated every iteration: measured on ZDS cc-06 as ~2.5h / 20+ cycles of
# merge refusal with 14 dirty files, only some of which the merge touched.
#
# The narrowing consults the set git NAMES in its refusal message, and ONLY at
# the veto and clear sites — never to shrink what gets committed (t8 is the
# regression pin for that, and t_mixed above is the shape that caught it during
# development). Each test below is paired against the property it would silently
# lose, not merely against a log line.
#
# The ESCALATION half of  was implemented concurrently by two agents;
# the surviving mechanism is _ip_defer_streak_tick, covered by
# test_defer_streak_escalates_then_resets / _survives_dry_run below. The
# duplicate _ip_refusal_bump and its two tests were retired with it.


def test_selfheal_nonblocking_outofscope_file_does_not_veto(tmp_path):
    """t6 (, the fix): a dirty core/ file that the incoming merge does
    NOT touch must not veto a heal that would otherwise succeed — and must not
    be touched either. Pre-fix this deferred forever."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/state.jsonl": "v1\n",
                          "core/scripts/shared.sh": "c1\n"})
    # origin advances ONLY the cross-agent file -> only IT blocks the merge
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "agents/alpha/note.md", "note\n", "A: own work")
    (a / "agents/bravo/state.jsonl").write_text("dirty-bravo\n",
                                                encoding="utf-8", newline="\n")
    # ...and an UNRELATED dirty core/ file the merge never touches
    (a / "core/scripts/shared.sh").write_text("dirty-core\n",
                                              encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"non-blocking core/ churn must not veto: {r.stderr}"
    assert "as blocking this merge" in r.stderr, r.stderr
    assert "after churn self-heal" in r.stderr, r.stderr
    # the blocking cross-agent file converged to origin...
    assert (a / "agents/bravo/state.jsonl").read_text() == "v2-from-b\n"
    # ...and the unrelated file was left EXACTLY as found (not cleared, not
    # committed). Narrowing must remove the veto without widening the blast
    # radius of the heal.
    assert (a / "core/scripts/shared.sh").read_text() == "dirty-core\n"


def test_selfheal_nonblocking_crossagent_churn_is_not_cleared(tmp_path):
    """t7: clearing discards a sibling's local churn, so it is now restricted to
    what git actually named. A cross-agent file the merge does not touch must
    survive the heal untouched."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/blocking.jsonl": "v1\n",
                          "agents/bravo/idle.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/blocking.jsonl", "v2-from-b\n", "B: blocking v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "agents/alpha/note.md", "note\n", "A: own work")
    (a / "agents/bravo/blocking.jsonl").write_text("dirty-blocking\n",
                                                   encoding="utf-8", newline="\n")
    (a / "agents/bravo/idle.jsonl").write_text("dirty-idle\n",
                                               encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"should heal: {r.stderr}"
    assert "self-heal: clearing 1 tracked" in r.stderr, r.stderr
    assert (a / "agents/bravo/blocking.jsonl").read_text() == "v2-from-b\n"
    # NOT cleared — git never named it, so the heal has no business touching it
    assert (a / "agents/bravo/idle.jsonl").read_text() == "dirty-idle\n"


def test_selfheal_commits_self_churn_git_did_not_name(tmp_path):
    """t8: the narrowing must NOT reach the commit sites. /
    exist because own ledger churn re-dirties every tick and must be PRESERVED,
    not merely unblocked — so self-namespace churn is committed whether or not
    git named it as blocking. (This exact shape caught a wrong first cut of the
    g-115-4484 fix, which narrowed the classified set wholesale.)"""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/alpha/state.jsonl": "v1\n",
                          "agents/bravo/state.jsonl": "v1\n"})
    # origin advances ONLY bravo's file -> git names ONLY that as blocking
    _commit_file(b, "agents/bravo/state.jsonl", "v2-from-b\n", "B: bravo v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/quux.sh", "echo\n", "A: framework work")
    (a / "agents/alpha/state.jsonl").write_text("dirty-self\n",
                                                encoding="utf-8", newline="\n")
    (a / "agents/bravo/state.jsonl").write_text("dirty-bravo\n",
                                                encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"should heal both halves: {r.stderr}"
    assert "committing 1 SELF-namespace file(s) pre-merge" in r.stderr, r.stderr
    # the self churn is IN HISTORY, not merely un-blocking
    log = _must(a, "log", "--format=%s")
    assert "pre-merge self-namespace churn" in log, log
    assert (a / "agents/alpha/state.jsonl").read_text() == "dirty-self\n"


# --------------------------------------------------------------------------- #
# integrate-defer streak escalation + persisted log ()
# --------------------------------------------------------------------------- #
def test_defer_streak_escalates_then_resets(tmp_path):
    """Three consecutive dirty-defer integrates escalate LOUDLY (banner +
    health JSONL); every defer line is persisted to .git/iteration-push.log;
    a successful integrate clears the streak state. State lives inside .git/
    so it can never appear in porcelain (an untracked non-agents/* file would
    itself trigger the self-heal defer — the bug this feature observes)."""
    origin, a, b = _clone_pair(tmp_path)
    # B pushes a rewrite of a file A ALSO holds dirty (uncommitted): A's merge
    # is refused before starting (would overwrite), and the blocker is outside
    # agents/* and .mind-data/*, so the self-heal defers the whole tree.
    _commit_file(b, "base.txt", "B v2\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    (a / "base.txt").write_text("A dirty uncommitted\n", encoding="utf-8")

    streak = a / ".git" / "iteration-push-defer-streak"
    iplog = a / ".git" / "iteration-push.log"
    env = {**os.environ, "MIND_AGENT": "testagent"}
    (a / "agents" / "testagent").mkdir(parents=True)

    outs = []
    for _ in range(3):
        r = subprocess.run(
            [BASH, str(PUSH_SH), "--repo", str(a), *_default_flags()],
            capture_output=True, text=True, timeout=120, env=env,
        )
        assert r.returncode == 0, r.stderr          # fail-soft, never blocks
        outs.append(r.stderr)
    assert "merge DEFERRED" in outs[0], outs[0]
    assert "INTEGRATE-DEFER STREAK" not in outs[0]
    assert "INTEGRATE-DEFER STREAK" not in outs[1]
    assert "INTEGRATE-DEFER STREAK" in outs[2], outs[2]
    assert streak.is_file() and streak.read_text().split()[0] == "3"
    # escalation record landed in the resolved agent's health JSONL
    health = list((a / "agents" / "testagent" / "health").glob("*.jsonl"))
    assert health, "no health JSONL written at escalation"
    assert "integrate_defer_streak" in health[0].read_text(encoding="utf-8")
    # BYTE-STABLE (): each line must be a fixed point of the
    # json.dumps(rec, ensure_ascii=True) every other ledger writer and
    # re-serializer emits, or the claim box rewrites it and merge=union keeps
    # both byte forms of one record. Per line, the sensitivity control runs
    # FIRST (the same comparator says DIFFERS on this record's compact form),
    # so a red on the pin below is the writer, not a blind comparator.
    lines = [ln for ln in health[0].read_text(encoding="utf-8").splitlines() if ln]
    assert lines, "empty health ledger: nothing to check"
    for ln in lines:
        rec = json.loads(ln)
        compact = json.dumps(rec, separators=(",", ":"))
        assert json.dumps(json.loads(compact), ensure_ascii=True) != compact
        assert json.dumps(rec, ensure_ascii=True) == ln, ln
    # persisted log carries the defer lines (log() tee half of )
    assert iplog.is_file() and "merge DEFERRED" in iplog.read_text(encoding="utf-8")
    # streak state is invisible to porcelain (the .git/ placement invariant)
    assert "iteration-push-defer-streak" not in _must(a, "status", "--porcelain")

    # clear the dirt -> integrate succeeds -> streak state is gone
    _must(a, "checkout", "--", "base.txt")
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), *_default_flags()],
        capture_output=True, text=True, timeout=120, env=env,
    )
    assert r.returncode == 0, r.stderr
    assert "integrated" in r.stderr, r.stderr
    assert not streak.exists(), "streak file must reset on successful integrate"


def test_selfheal_retry_conflict_reports_conflict_shape_not_dirty_defer(tmp_path):
    """When the churn self-heal SUCCEEDS and the retry then hits a true content
    conflict, the streak shape must be conflict-abort — not dirty-defer.

    The two merge failures are distinct shapes (guard-1985) with non-
    interchangeable remedies, and this path used to collapse them: the retry
    aborted a real conflict, then the caller's else-branch logged 'merge
    DEFERRED' and ticked 'dirty-defer'. The resulting alarm pointed the reader
    at staged entries / index.lock / dirty shared files, while its companion
    line ruled OUT the shape that had actually occurred ('NOT ... cross-agent
    churn (auto-cleared)') — the churn HAD been cleared, successfully, which is
    precisely why the conflict became reachable. A conflict is also the one
    shape retrying can never clear, so the wrong label costs unbounded cycles.
    """
    origin, a, b = _clone_pair(tmp_path)
    # B rewrites a tracked file A has ALSO committed differently (-> conflict on
    # retry) and adds an agents/<other>/ file A holds dirty+untracked (-> the
    # first merge is refused before starting, so the self-heal engages).
    _commit_file(b, "base.txt", "B v2\n", "B: rewrite base")
    _commit_file(b, "agents/otheragent/note.txt", "B note\n", "B: add note")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "A v2\n", "A: rewrite base differently")
    (a / "agents" / "otheragent").mkdir(parents=True)
    (a / "agents" / "otheragent" / "note.txt").write_text("A churn\n", encoding="utf-8")

    env = {**os.environ, "MIND_AGENT": "testagent",
           "ITERATION_PUSH_DEFER_STREAK_ALARM": "1"}
    (a / "agents" / "testagent").mkdir(parents=True)

    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), *_default_flags()],
        capture_output=True, text=True, timeout=120, env=env,
    )
    assert r.returncode == 0, r.stderr              # fail-soft, never blocks
    err = r.stderr
    # : the merge is computed off the tree, so the content conflict
    # surfaces BEFORE the dirty-tree check and the churn is never touched.
    # Either order must report the conflict shape, which is what this pins.
    assert (a / "agents" / "otheragent" / "note.txt").read_text(encoding="utf-8") == "A churn\n"
    # ...and the residual failure is reported as a CONFLICT, not a dirty defer
    assert "conflict-abort" in err, err
    assert "dirty-defer" not in err, err
    assert "TRUE cross-machine content conflict" in err, err
    assert "merge DEFERRED" not in err, err
    # the alarm's remedy is the conflict remedy, not the dirty-tree one
    assert "resolve it by hand" in err, err
    assert "index.lock contention" not in err, err
    # the tree is never left mid-merge for the loop to trip over
    assert not (a / ".git" / "MERGE_HEAD").exists()
    # the streak still counts this failure
    streak = a / ".git" / "iteration-push-defer-streak"
    assert streak.is_file() and streak.read_text().split()[0] == "1"
    health = list((a / "agents" / "testagent" / "health").glob("*.jsonl"))
    assert health, "no health JSONL written at escalation"
    assert '"shape": "conflict-abort"' in health[0].read_text(encoding="utf-8")


def test_blocking_shared_file_with_union_driver_is_committed_not_deferred(tmp_path):
    """A BLOCKING shared file outside agents/* that git can merge COMMUTATIVELY
    is COMMITTED, so the wedge never forms.

    g-115-9744. The self-heal rightly refuses to CLEAR core/world/shared work
    (clearing destroys a cadence-written append whose only copy is the working
    tree) and nothing commits it, so the same file re-defers every iteration
    forever — two individually-correct conservatisms composing into a permanent
    per-box wedge (guard-4153). Live blocker: core/config/strategic-scan-
    readings.md, re-armed by aspirations-strategic-scan on every run.

    This is the goal's remedy (b), mirroring the g-115-6572 cross-agent arm one
    path-class over. The `union` leg is load-bearing and is why the sibling
    helper could not simply be reused: _ip_git_mergeable also demands a driver
    registered in .git/config, and `union` is a git BUILT-IN that is never
    registered — measured on the real repo, that file reports `merge: union`
    with an EMPTY `merge.union.driver`, so the helper alone returns False for
    the exact file this goal is about.

    The negative control is test_ordinary_dirty_defer_still_gets_the_clear_it_
    hint: a shared blocker with NO driver must still defer untouched, so this
    fix cannot degenerate into "commit every shared file" (guard-4166), which
    is the goal's explicitly rejected remedy (c).
    """
    origin, a, b = _clone_pair(tmp_path)
    # .gitattributes is version-controlled, so the union attribute reaches both
    # clones exactly as it does in the real repo.
    _seed_and_sync(a, b, {
        ".gitattributes": "core/config/readings.md merge=union\n",
        "core/config/readings.md": "row 1\n",
    })
    # B appends its own roster row at origin, so A's dirty copy blocks the merge.
    _commit_file(b, "core/config/readings.md", "row 1\nrow 2 from B\n",
                 "B: append a roster row")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "agents/alpha/note.md", "note\n", "A: own work")
    # The cadence-written append with no second copy anywhere.
    (a / "core/config/readings.md").write_text(
        "row 1\nrow 3 written locally by the strategic scan\n",
        encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags())
    assert r.returncode == 0, r.stderr
    err = r.stderr

    # the new arm fired, and named the driver it actually resolved
    assert "is git-commutative (merge=union)" in err, err
    assert "COMMIT it, the driver reconciles at the merge (g-115-9744)" in err, err
    assert "git-commutative SHARED file(s) outside agents/*" in err, err

    # ...so the wedge never forms: no defer, and the integrate completed
    assert "merge DEFERRED" not in err, err
    assert "blocking file outside agents/* (core/config/readings.md)" not in err, err

    # NOTHING WAS LOST — the union driver kept BOTH sides. This is the assertion
    # that distinguishes the fix from `git checkout --` (remedy (c)), which
    # would have silently dropped the local row.
    merged = (a / "core/config/readings.md").read_text(encoding="utf-8")
    assert "row 3 written locally by the strategic scan" in merged, merged
    assert "row 2 from B" in merged, merged

    # the shared file is committed, not left dirty for the next iteration
    assert _git(a, "status", "--porcelain", "core/config/readings.md").stdout.strip() == "", \
        "shared file still dirty — the wedge would re-form next iteration"
    subj = _must(a, "log", "--format=%s", "-n", "20")
    assert "git-commutative shared ledger(s)" in subj, subj


def test_partner_union_ledger_that_only_appends_is_committed_not_discarded(tmp_path):
    """A partner's dirty merge=union ledger that only APPENDS is committed, so the
    rows its live owner has not committed yet survive the merge (g-115-13621).

    agents/<partner>/skill-invocations.jsonl is not durable, so before this fix it
    fell through to the clear and `git checkout --` destroyed those rows, which
    exist in no commit: 8 DISCARDING lines for that file in one box's push log
    (2026-08-14..10-02). Negative control: test_selfheal_dirty_tracked_
    crossagent_clears_and_merges, whose partner file has NO merge attribute and
    is still cleared.
    """
    origin, a, b = _clone_pair(tmp_path)
    ledger = "agents/bravo/skill-invocations.jsonl"
    _seed_and_sync(a, b, {
        ".gitattributes": "agents/*/skill-invocations.jsonl merge=union\n",
        ledger: '{"row": 1}\n',
    })
    # Another box appends to bravo's ledger at origin, so A's dirty copy blocks.
    _commit_file(b, ledger, '{"row": 1}\n{"row": "from-b"}\n', "B: bravo row")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "agents/alpha/note.md", "note\n", "A: own work")
    # bravo, live on THIS box, appended a row it has not committed.
    (a / ledger).write_text('{"row": 1}\n{"row": "bravo-uncommitted"}\n',
                            encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags())
    assert r.returncode == 0, r.stderr
    err = r.stderr
    assert (f"cross-agent append-only ledger {ledger} (merge=union) only "
            "appends to HEAD") in err, err
    assert ("partner append-only ledger(s) (merge=union) committed rather than "
            "discarded (g-115-13621)") in err, err
    assert "DISCARDING" not in err, err
    assert "merge DEFERRED" not in err, err

    # NOTHING LOST: the partner's uncommitted row and origin's row both survive.
    merged = (a / ledger).read_text(encoding="utf-8")
    assert "bravo-uncommitted" in merged, merged
    assert "from-b" in merged, merged
    assert _git(a, "status", "--porcelain", ledger).stdout.strip() == "", \
        "ledger still dirty — the next iteration would block on it again"
    subj = _must(a, "log", "--format=%s", "-n", "20")
    assert "partner union ledger(s) committed, not discarded" in subj, subj


def test_partner_union_ledger_that_drops_a_head_row_is_never_committed(tmp_path):
    """The boundary of : a partner's union ledger whose copy DELETES a
    row HEAD holds is NOT committed. Committing it would record the deletion
    (guard-1848), and a ledger whose writer only appends does not delete; a stub
    left by a failed integrate is the measured way a copy loses rows
    (g-115-11674). It keeps the clear, which restores HEAD's rows.
    """
    origin, a, b = _clone_pair(tmp_path)
    ledger = "agents/bravo/skill-invocations.jsonl"
    _seed_and_sync(a, b, {
        ".gitattributes": "agents/*/skill-invocations.jsonl merge=union\n",
        ledger: '{"row": 1}\n{"row": 2}\n',
    })
    _commit_file(b, ledger, '{"row": 1}\n{"row": 2}\n{"row": "from-b"}\n',
                 "B: bravo row")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "agents/alpha/note.md", "note\n", "A: own work")
    # The copy lost row 2, which HEAD holds, and gained a row.
    (a / ledger).write_text('{"row": 1}\n{"row": "bravo-new"}\n',
                            encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags())
    assert r.returncode == 0, r.stderr
    err = r.stderr
    assert "only appends to HEAD" not in err, err
    assert ("self-heal: DISCARDING uncommitted tracked cross-agent work: "
            f"{ledger}") in err, err
    [kept] = _kept_copies(a, ledger)
    assert kept.read_text(encoding="utf-8") == '{"row": 1}\n{"row": "bravo-new"}\n'
    subj = _must(a, "log", "--format=%s", "-n", "20")
    assert "partner union ledger(s)" not in subj, subj
    assert "bravo-new" not in _must(a, "log", "-p", "-n", "20", "--", ledger)

    # HEAD's row 2 is back, and origin's row arrived with the merge.
    assert (a / ledger).read_text(encoding="utf-8") == \
        '{"row": 1}\n{"row": 2}\n{"row": "from-b"}\n'


def test_defer_streak_survives_dry_run(tmp_path):
    """--dry-run proves nothing about the merge, so it must not reset a real
    streak (the reset is guarded by DRY_RUN)."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "base.txt", "B v2\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    (a / "base.txt").write_text("A dirty uncommitted\n", encoding="utf-8")

    streak = a / ".git" / "iteration-push-defer-streak"
    r = _run_push(a, *_default_flags())
    assert r.returncode == 0
    assert streak.is_file() and streak.read_text().split()[0] == "1"

    r = _run_push(a, *_default_flags("--dry-run"))
    assert r.returncode == 0
    assert streak.is_file() and streak.read_text().split()[0] == "1", \
        "dry-run must neither tick nor reset the streak"


def test_repeating_conflict_prints_escalation_directive_once(tmp_path):
    """: a conflict-abort is the one shape retrying can never clear,
    so at the 2nd consecutive conflict the tick prints a caller-facing
    ESCALATION REQUIRED directive — exactly once per streak (marker keyed on
    the streak's `since` stamp), with the shape persisted as the streak file's
    3rd field so the repeat is attributable."""
    origin, a, b = _clone_pair(tmp_path)
    # TRUE content conflict: both sides COMMIT divergent rewrites of base.txt
    # (clean tree on A, so the merge starts and conflicts — not a dirty defer).
    _commit_file(b, "base.txt", "B v2\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "A v2\n", "A: rewrite base differently")

    streak = a / ".git" / "iteration-push-defer-streak"
    marker = a / ".git" / "iteration-push-defer-streak-escalated"

    r1 = _run_push(a, *_default_flags())
    assert r1.returncode == 0, r1.stderr            # fail-soft, never blocks
    assert "TRUE cross-machine content conflict" in r1.stderr, r1.stderr
    assert "ESCALATION REQUIRED" not in r1.stderr, "must not escalate at n=1"
    fields = streak.read_text().split()
    assert fields[0] == "1" and fields[2] == "conflict-abort", fields

    r2 = _run_push(a, *_default_flags())
    assert r2.returncode == 0, r2.stderr
    assert "REPEATING MERGE CONFLICT — ESCALATION REQUIRED" in r2.stderr, r2.stderr
    assert marker.is_file(), "one-shot marker must persist the streak's since stamp"
    assert marker.read_text().strip() == streak.read_text().split()[1]

    r3 = _run_push(a, *_default_flags())
    assert r3.returncode == 0, r3.stderr
    assert "ESCALATION REQUIRED" not in r3.stderr, \
        "directive is once-per-streak; n=3 must not re-print"
    assert streak.read_text().split()[0] == "3"


def test_repeating_dirty_defer_prints_its_own_escalation_directive_once(tmp_path):
    """: a repeating DEFER strands the box exactly as a repeating
    CONFLICT does, so it gets an escalation on the same contract.

    THE ASYMMETRY THIS PINS. Before this change the defer lane emitted nothing
    a caller could act on: the ⚠ streak WARNING starts at 3 while the conflict
    lane escalates at 2, it re-prints every cycle instead of once per streak,
    and worker-loop Phase -0.3 greps only the '— ESCALATION REQUIRED (g-'
    headline. Measured cc-08 2026-08-20: two consecutive defers on a dirty
    repo-root blocker-gate-overrides.jsonl, 39 commits behind and climbing,
    ZERO escalation, while origin/main ALREADY CARRIED the fix.

    The n=1 assertion is the discriminator, not decoration: without it this
    test would pass against a directive that fired on EVERY defer, which is the
    noise the once-per-streak marker exists to prevent.
    """
    origin, a, b = _clone_pair(tmp_path)
    # DIRTY-TREE defer (not a conflict): B commits, A leaves base.txt dirty and
    # uncommitted, so git refuses to START the merge. Same shape as
    # test_defer_streak_survives_dry_run above.
    _commit_file(b, "base.txt", "B v2\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    (a / "base.txt").write_text("A dirty uncommitted\n", encoding="utf-8")

    streak = a / ".git" / "iteration-push-defer-streak"
    marker = a / ".git" / "iteration-push-defer-streak-escalated-defer"
    conflict_marker = a / ".git" / "iteration-push-defer-streak-escalated"

    r1 = _run_push(a, *_default_flags())
    assert r1.returncode == 0, r1.stderr            # fail-soft, never blocks
    assert "ESCALATION REQUIRED" not in r1.stderr, "must not escalate at n=1"
    fields = streak.read_text().split()
    assert fields[0] == "1" and fields[2] == "dirty-defer", fields

    r2 = _run_push(a, *_default_flags())
    assert r2.returncode == 0, r2.stderr
    assert "REPEATING INTEGRATE DEFER — ESCALATION REQUIRED" in r2.stderr, r2.stderr
    # A SEPARATE headline from the conflict lane (guard-2586: a fallback path
    # and a failure path must never emit the same message — here the remedies
    # are opposite, clear-the-file vs hand-resolve-the-merge).
    assert "REPEATING MERGE CONFLICT" not in r2.stderr, \
        "the two lanes must stay distinguishable; their remedies are opposite"
    # ...but both carry the tail worker-loop Phase -0.3 branches on, so one
    # predicate covers both shapes.
    assert "— ESCALATION REQUIRED (g-" in r2.stderr, r2.stderr
    # The whole point of carrying $2 through: the blocking path is NAMED, so the
    # escalation is actionable without re-deriving it on the wedged box.
    assert "base.txt" in r2.stderr, r2.stderr
    assert "Blocking path(s):" in r2.stderr, r2.stderr

    assert marker.is_file(), "one-shot marker must persist the streak's since stamp"
    assert marker.read_text().strip() == streak.read_text().split()[1]
    assert not conflict_marker.is_file(), \
        "the defer lane must not consume the conflict lane's marker"

    r3 = _run_push(a, *_default_flags())
    assert r3.returncode == 0, r3.stderr
    assert "ESCALATION REQUIRED" not in r3.stderr, \
        "directive is once-per-streak; n=3 must not re-print"
    assert streak.read_text().split()[0] == "3"
    # n=3 is where the pre-existing ⚠ WARNING starts. It still fires, and that
    # is deliberate — the directive replaced nothing, it filled a hole below it.
    assert "INTEGRATE-DEFER STREAK" in r3.stderr, r3.stderr


def test_streak_reset_clears_BOTH_lane_markers(tmp_path):
    """A surviving marker silently suppresses the NEXT streak of its shape.

    Pins the reset, not the tick: `_ip_defer_streak_reset` removes the streak
    file plus both `-escalated` markers. If only the conflict marker were
    cleared, a box that wedged, recovered and re-wedged on a dirty file would
    escalate exactly once in its lifetime and then go quiet forever — the
    failure mode is invisible because the second wedge looks identical to the
    first from inside the box.
    """
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "base.txt", "B v2\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    (a / "base.txt").write_text("A dirty uncommitted\n", encoding="utf-8")

    streak = a / ".git" / "iteration-push-defer-streak"
    marker = a / ".git" / "iteration-push-defer-streak-escalated-defer"

    _run_push(a, *_default_flags())
    r2 = _run_push(a, *_default_flags())
    assert "REPEATING INTEGRATE DEFER" in r2.stderr, r2.stderr
    assert marker.is_file() and streak.is_file()

    # Clear the blocker; the next run integrates and must reset BOTH.
    _must(a, "checkout", "--", "base.txt")
    r3 = _run_push(a, *_default_flags())
    assert r3.returncode == 0, r3.stderr
    assert not streak.is_file(), "a clean integrate must reset the streak"
    assert not marker.is_file(), \
        "a surviving defer marker suppresses the NEXT dirty-file wedge forever"


# --------------------------------------------------------------------------- #
# tracked .mind-data/ under a NON-local backend ()
# --------------------------------------------------------------------------- #
def test_tracked_mind_data_commits_under_own_cloud(tmp_path):
    """A dirty, merge-blocking .mind-data/ path must be COMMITTED whenever git
    TRACKS .mind-data/ — including under own-cloud, where the old arm gated on
    `_backend = local` and deferred instead.

    This is the g-115-5703 shape, measured on ZDS-Mind (cc-06, own-cloud) where
    .mind-data/ has been git-tracked since 2026-07-28: every close phase
    re-dirties the world/meta ledgers that iteration-commit just staged, so the
    merge deferred on EVERY iteration -- a permanent stall wearing a transient's
    message, silent because rc=2 does not fail the loop.

    Pre-fix this asserts False on the very first assertion: the run logs
    'blocking file outside agents/* (.mind-data/world/changelog.jsonl) — defer'.
    """
    origin, a, b = _clone_pair(tmp_path)
    ledger = ".mind-data/world/changelog.jsonl"

    # Make .mind-data/ TRACKED on both sides — that is what the fix keys on.
    _commit_file(a, ledger, '{"seq":1}\n', "A: seed tracked mind-data ledger")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")

    # B advances the ledger; A holds the SAME path dirty => git refuses the
    # merge with "local changes would be overwritten", which is the real error
    # the deferral message never surfaced.
    _commit_file(b, ledger, '{"seq":1}\n{"seq":2}\n', "B: append")
    _must(b, "push", "-q", "origin", "main")
    (a / ledger).write_text('{"seq":1}\n{"seq":3}\n', encoding="utf-8")

    env = {**os.environ, "MIND_AGENT": "testagent", "STORAGE_BACKEND": "own-cloud"}
    (a / "agents" / "testagent").mkdir(parents=True)
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), *_default_flags()],
        capture_output=True, text=True, timeout=120, env=env,
    )
    out = r.stdout + r.stderr

    assert "blocking file outside agents/*" not in out, (
        "tracked .mind-data/ must not veto the self-heal under own-cloud "
        f"(g-115-5703). Output:\n{out}"
    )
    assert "storage-root" in out, (
        f"expected the storage-root commit path to fire. Output:\n{out}"
    )
    # The heal must COMMIT the ledger, never discard it: A's own row survives.
    assert '{"seq":3}' in (a / ledger).read_text(encoding="utf-8"), \
        "self-heal must commit .mind-data churn, never checkout -- it away"
    assert r.returncode == 0


# --------------------------------------------------------------------------- #
# : serialization churn must not strand the box
#
# Measured 2026-08-10 (echo, cc-03): 3 consecutive integrate-defers, 49 commits
# behind, unable to push -- on two files whose PARSED content was identical to
# HEAD (672 vs 672 record ids, zero records differing on any field; the .yaml
# differed only by CRLF). The predicate was "git says this path differs", which
# cannot tell a partner's real work from a re-serializing writer's key order.
#
# The gate that actually deferred is the STAGED-INDEX one, not a dirty-path arm:
# a cross-agent dirty file is routed to cross_dirty and restored, never deferred.
# Measured on cc-07 (.git/iteration-push.log, 1719 lines): 1 of 1 deferred merges
# came from the staged gate, 0 from any dirty-path arm.
# --------------------------------------------------------------------------- #

def _env_agent(name: str = "testagent") -> dict:
    return {**os.environ, "MIND_AGENT": name, "STORAGE_BACKEND": "local"}


def _run_push_as_agent(repo: Path, agent: str, *flags: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), *flags],
        capture_output=True, text=True, timeout=120, env=_env_agent(agent),
    )


PARTNER_JSONL = "agents/partner/experience.jsonl"
CANON = '{"id":"e1","kind":"note","n":1}\n{"id":"e2","kind":"note","n":2}\n'
REORDERED = '{"n":1,"id":"e1","kind":"note"}\n{"kind":"note","n":2,"id":"e2"}\n'
REAL_EDIT = '{"id":"e1","kind":"note","n":1}\n{"id":"e2","kind":"note","n":999}\n'


def _setup_merge_required(tmp_path):
    """A and B both touch the partner file; A ends up behind AND ahead."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, PARTNER_JSONL, CANON, "seed partner store")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    # B advances the SAME file, so the merge must touch it.
    _commit_file(b, PARTNER_JSONL,
                 CANON.replace('"n":2', '"n":22'), "B: real partner work")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: local work")   # A ahead -> non-ff
    return origin, a, b


def test_staged_serialization_churn_unstages_instead_of_deferring(tmp_path):
    """THE measured case: staged key-order churn must not strand the merge."""
    origin, a, b = _setup_merge_required(tmp_path)
    (a / PARTNER_JSONL).write_text(REORDERED, encoding="utf-8", newline="\n")
    _must(a, "add", PARTNER_JSONL)                    # STAGED, churn-only
    assert _must(a, "diff", "--cached", "--name-only") == PARTNER_JSONL

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert "SEMANTICALLY identical" in r.stderr, r.stderr
    assert "guard-741, defer" not in r.stderr, r.stderr
    # The merge actually completed and B's real work survived.
    _must(a, "fetch", "-q", "origin", "main")
    assert '"n":22' in (a / PARTNER_JSONL).read_text(encoding="utf-8")


def test_staged_real_partner_work_still_defers(tmp_path):
    """FAIL-SAFE CONTROL: a genuine staged difference must still defer.

    Same wedged tree as the test above -- the ONLY difference is that the staged
    content genuinely differs from HEAD. If this ever passes, the discriminator
    has been inverted and the self-heal is discarding a partner's work.
    """
    origin, a, b = _setup_merge_required(tmp_path)
    (a / PARTNER_JSONL).write_text(REAL_EDIT, encoding="utf-8", newline="\n")
    _must(a, "add", PARTNER_JSONL)                    # STAGED, REAL change

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert "guard-741, defer" in r.stderr, r.stderr
    assert "SEMANTICALLY identical" not in r.stderr, r.stderr
    # The staged work is still staged -- nothing was discarded.
    assert _must(a, "diff", "--cached", "--name-only") == PARTNER_JSONL


def test_staged_unparseable_churn_still_defers(tmp_path):
    """A file the comparator cannot parse is NOT proven identical -> defer."""
    origin, a, b = _setup_merge_required(tmp_path)
    (a / PARTNER_JSONL).write_text("this is not json\n", encoding="utf-8",
                                   newline="\n")
    _must(a, "add", PARTNER_JSONL)

    r = _run_push_as_agent(a, "testagent", *_default_flags())
    assert "guard-741, defer" in r.stderr, r.stderr


# --------------------------------------------------------------------------- #
# : a staged entry under the agent's OWN namespace must not defer the
# merge forever. guard-741 protects a PARTNER's staged work; the gate admitted no
# arm for the agent's own entries, so a temp-drain rename that was staged and
# never committed stranded a box 6 ahead / 22 behind (2026-09-10).
#
# The foreign, lookalike, cross-namespace and wrong-backend cases pin shapes the
# namespace partition must NOT take: a narrowing silently drops cases the old
# suite never tested (rb-8315).
# --------------------------------------------------------------------------- #

GUARD741_LINE = ("self-heal: staged index entries present — guard-741, defer "
                 "(never discard partner's staged work)")
STAGED_HEAL_SUBJECT = ("chore(testagent): pre-merge self-namespace churn "
                       "(staged, iteration-push self-heal)")
OWN_DIR = "agents/testagent"
OWN_NOTES = f"{OWN_DIR}/notes.md"
OWN_TEMP_OLD = f"{OWN_DIR}/temp/drain-old.md"
OWN_TEMP_NEW = f"{OWN_DIR}/temp/drain-new.md"
NINE = "".join(f"l{i}\n" for i in range(1, 10))
NINE_A = NINE.replace("l1\n", "l1-from-a\n", 1)      # A edits line 1 ...
NINE_B = NINE.replace("l9\n", "l9-from-b\n", 1)      # ... B edits line 9: a clean merge


def _setup_overlap(tmp_path, *extra):
    """A seeds and B edits every path in `extra` beside the agent's own notes and
    temp file, so a STAGED change to any of them overlaps the merge and git refuses
    it; A ends up behind AND ahead."""
    origin, a, b = _clone_pair(tmp_path)
    paths = (OWN_NOTES, OWN_TEMP_OLD, *extra)
    for rel in paths:
        _commit_file(a, rel, NINE, f"seed {rel}")
    _commit_file(a, PARTNER_JSONL, CANON, "seed partner store")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    for rel in paths:
        _commit_file(b, rel, NINE_B, f"B: touch {rel}")
    _commit_file(b, PARTNER_JSONL, CANON.replace('"n":2', '"n":22'), "B: real partner work")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: local work")   # A ahead -> non-ff
    return origin, a, b


def _stage_edit(a: Path, rel: str) -> None:
    (a / rel).write_text(NINE_A, encoding="utf-8", newline="\n")
    _must(a, "add", rel)


def _staged_names(a: Path) -> list:
    return sorted(_must(a, "diff", "--cached", "--name-only", "--no-renames").splitlines())


def _staged_heal_commits(a: Path) -> list:
    return [ln.split("\t", 1)[0] for ln in _must(a, "log", "--format=%H\t%s", "-8").splitlines()
            if ln.split("\t", 1)[1:] == [STAGED_HEAL_SUBJECT]]


def _commit_name_status(a: Path, sha: str) -> list:
    return sorted(_must(a, "show", "--no-renames", "--name-status", "--format=", sha).splitlines())


def _text(a: Path, rel: str) -> str:
    return (a / rel).read_text(encoding="utf-8")


def test_staged_self_rename_is_committed_and_the_merge_proceeds(tmp_path):
    """THE measured shape: a temp-drain rename inside the agent's namespace."""
    origin, a, b = _setup_overlap(tmp_path)
    _must(a, "mv", OWN_TEMP_OLD, OWN_TEMP_NEW)                 # STAGED rename, never committed
    assert _staged_names(a) == sorted([OWN_TEMP_OLD, OWN_TEMP_NEW])

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert GUARD741_LINE not in r.stderr, r.stderr
    assert "committing 2 STAGED own-namespace path(s)" in r.stderr, r.stderr
    heal = _staged_heal_commits(a)
    assert len(heal) == 1, _must(a, "log", "--format=%s", "-8")
    # BOTH halves of the rename are in the one commit: the delete rides with the add.
    assert _commit_name_status(a, heal[0]) == sorted([f"D\t{OWN_TEMP_OLD}", f"A\t{OWN_TEMP_NEW}"])
    assert _staged_names(a) == []
    # The merge itself landed: B's edit to the old path followed the rename.
    assert "l9-from-b" in _text(a, OWN_TEMP_NEW)
    assert not (a / OWN_TEMP_OLD).exists()
    assert '"n":22' in _text(a, PARTNER_JSONL)
    _must(a, "fetch", "-q", "origin", "main")
    _must(a, "merge-base", "--is-ancestor", "origin/main", "HEAD")


def test_staged_self_modify_is_committed_and_the_merge_proceeds(tmp_path):
    """A staged change that is NOT identical to HEAD is real work: commit it."""
    origin, a, b = _setup_overlap(tmp_path)
    _stage_edit(a, OWN_NOTES)

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert GUARD741_LINE not in r.stderr, r.stderr
    assert "SEMANTICALLY identical" not in r.stderr, r.stderr
    heal = _staged_heal_commits(a)
    assert len(heal) == 1, _must(a, "log", "--format=%s", "-8")
    assert _commit_name_status(a, heal[0]) == [f"M\t{OWN_NOTES}"]
    assert "l1-from-a" in _text(a, OWN_NOTES) and "l9-from-b" in _text(a, OWN_NOTES)
    assert _staged_names(a) == []
    _must(a, "fetch", "-q", "origin", "main")
    _must(a, "merge-base", "--is-ancestor", "origin/main", "HEAD")


def test_staged_self_entry_plus_dirty_self_file_heals_both_and_merges(tmp_path):
    """The tree is not clean after the staged commit: the normal heal then runs."""
    origin, a, b = _setup_overlap(tmp_path)
    _stage_edit(a, OWN_NOTES)
    (a / OWN_TEMP_OLD).write_text(NINE_A, encoding="utf-8", newline="\n")   # dirty, UNSTAGED

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert GUARD741_LINE not in r.stderr, r.stderr
    assert len(_staged_heal_commits(a)) == 1, _must(a, "log", "--format=%s", "-8")
    assert "l1-from-a" in _text(a, OWN_TEMP_OLD) and "l9-from-b" in _text(a, OWN_TEMP_OLD)
    assert _must(a, "status", "--porcelain") == ""
    _must(a, "fetch", "-q", "origin", "main")
    _must(a, "merge-base", "--is-ancestor", "origin/main", "HEAD")


def test_staged_foreign_entry_still_defers_with_the_exact_guard741_line(tmp_path):
    """FAIL-SAFE CONTROL: a partner's staged work is never committed or discarded."""
    origin, a, b = _setup_overlap(tmp_path)
    (a / PARTNER_JSONL).write_text(REAL_EDIT, encoding="utf-8", newline="\n")
    _must(a, "add", PARTNER_JSONL)

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert GUARD741_LINE in r.stderr, r.stderr
    assert "STAGED own-namespace" not in r.stderr, r.stderr
    assert _staged_heal_commits(a) == []
    assert _staged_names(a) == [PARTNER_JSONL]
    assert '"n":22' not in _text(a, PARTNER_JSONL)             # the merge did not proceed


def test_staged_mixed_self_and_foreign_commits_the_self_half_and_defers(tmp_path):
    """The defer wins for the merge; the self half is still committed."""
    origin, a, b = _setup_overlap(tmp_path)
    _stage_edit(a, OWN_NOTES)
    (a / PARTNER_JSONL).write_text(REAL_EDIT, encoding="utf-8", newline="\n")
    _must(a, "add", PARTNER_JSONL)

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert GUARD741_LINE in r.stderr, r.stderr
    heal = _staged_heal_commits(a)
    assert len(heal) == 1, _must(a, "log", "--format=%s", "-8")
    assert _commit_name_status(a, heal[0]) == [f"M\t{OWN_NOTES}"]   # the self half ONLY
    assert _staged_names(a) == [PARTNER_JSONL]                       # the foreign half untouched
    assert '"n":22' not in _text(a, PARTNER_JSONL)                   # no merge: the defer won


@pytest.mark.parametrize("lookalike", ["testagent2", "testagent-x", "testagent.bak"])
def test_staged_lookalike_namespace_is_not_the_agents_own(tmp_path, lookalike):
    """Name-component equality, not a prefix match: agents/testagent2/ is a partner."""
    rel = f"agents/{lookalike}/notes.md"
    origin, a, b = _setup_overlap(tmp_path, rel)
    _stage_edit(a, rel)

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert GUARD741_LINE in r.stderr, r.stderr
    assert "STAGED own-namespace" not in r.stderr, r.stderr
    assert _staged_heal_commits(a) == []
    assert _staged_names(a) == [rel]


def test_staged_rename_out_of_a_partner_namespace_keeps_the_foreign_half_staged(tmp_path):
    """A rename from agents/partner/ into the agent's namespace has a FOREIGN half."""
    old = "agents/partner/drain-old.md"
    origin, a, b = _setup_overlap(tmp_path, old)
    _must(a, "mv", old, OWN_TEMP_NEW)

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert GUARD741_LINE in r.stderr, r.stderr
    heal = _staged_heal_commits(a)
    assert len(heal) == 1, _must(a, "log", "--format=%s", "-8")
    assert _commit_name_status(a, heal[0]) == [f"A\t{OWN_TEMP_NEW}"]    # the self half ONLY
    assert _staged_names(a) == [old]                                    # the partner's half stays staged


@pytest.mark.parametrize("backend,own", [("local", True), ("own-cloud", False), (None, True)])
def test_staged_storage_root_is_the_agents_own_only_on_the_local_backend(tmp_path, backend, own):
    """The dirty-path arm's own rule: .mind-data/ is this box's write only under `local`.

    `None` is the ABSENT-input axis (guard-1515): with STORAGE_BACKEND unset the
    backend resolver falls back to the structural probe, and .mind-data/ is TRACKED
    in this repo, so it still answers `local`."""
    rel = ".mind-data/world/staged-notes.md"
    origin, a, b = _setup_overlap(tmp_path, rel)
    _stage_edit(a, rel)

    env = _env_agent("testagent")
    if backend is None:
        env.pop("STORAGE_BACKEND")
    else:
        env["STORAGE_BACKEND"] = backend
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), *_default_flags()],
        capture_output=True, text=True, timeout=120, env=env,
    )

    if own:
        assert GUARD741_LINE not in r.stderr, r.stderr
        assert len(_staged_heal_commits(a)) == 1, _must(a, "log", "--format=%s", "-8")
        assert _staged_names(a) == []
    else:
        assert GUARD741_LINE in r.stderr, r.stderr
        assert _staged_heal_commits(a) == []
        assert _staged_names(a) == [rel]


def test_staged_self_commit_refused_by_a_hook_logs_the_real_reason_and_keeps_the_index(tmp_path):
    """guard-7024: the refusal's own text is logged, and nothing staged is unstaged."""
    origin, a, b = _setup_overlap(tmp_path)
    _stage_edit(a, OWN_NOTES)
    hook = a / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho REFUSED-BY-TEST-HOOK >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert "STAGED own-namespace path(s) failed (rc=1)" in r.stderr, r.stderr
    assert "self-heal:   | REFUSED-BY-TEST-HOOK" in r.stderr, r.stderr
    assert _staged_heal_commits(a) == []
    assert _staged_names(a) == [OWN_NOTES]                              # index left as found


def test_dirty_shared_yaml_crlf_churn_does_not_block_merge(tmp_path):
    """The .yaml/CRLF half: a shared file differing only by line endings.

    Exercises the dirty-path arm (`*)`) rather than the staged gate, which is
    the case the goal's verification names explicitly.
    """
    origin, a, b = _clone_pair(tmp_path)
    # A's CRLF bytes must count as a modification, as they do on Linux. Under
    # core.autocrlf=true (Git for Windows' system default) `git diff` calls the
    # rewrite clean while `git merge` calls it dirty, so the dirty-path arm is
    # unreachable and the merge just defers;  owns that gap.
    _must(a, "config", "core.autocrlf", "false")
    _commit_file(a, "shared/config.yaml", "alpha: 1\nbeta: 2\n", "seed shared")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _commit_file(b, "shared/config.yaml", "alpha: 1\nbeta: 3\n", "B: real edit")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "from_a.txt", "a\n", "A: local work")
    # A's copy differs from its OWN HEAD by line endings only (a Windows writer).
    (a / "shared/config.yaml").write_text("alpha: 1\r\nbeta: 2\r\n",
                                          encoding="utf-8", newline="")

    r = _run_push_as_agent(a, "testagent", *_default_flags())

    assert "only by serialization" in r.stderr, r.stderr
    assert "blocking file outside agents/*" not in r.stderr, r.stderr


def test_semantic_identity_helper_verdicts():
    """Unit-pin the comparator itself, including the fail-safe direction."""
    sys.path.insert(0, str(SCRIPT_DIR.parent))
    from semantic_identity import compare, IDENTICAL, DIFFERENT, UNPARSEABLE

    assert compare(CANON, REORDERED, "e.jsonl") == IDENTICAL
    assert compare("a: 1\n", "a: 1\r\n", "c.yaml") == IDENTICAL
    assert compare("x", "x", "anything.bin") == IDENTICAL
    assert compare(CANON, REAL_EDIT, "e.jsonl") == DIFFERENT
    # ORDER is content for an append-only store -- must NOT read as identical.
    assert compare('{"id":"a"}\n{"id":"b"}\n', '{"id":"b"}\n{"id":"a"}\n',
                   "e.jsonl") == DIFFERENT
    assert compare(CANON, "not json", "e.jsonl") == UNPARSEABLE
    assert compare("a: [1,2\n", "a: [1,2]\n", "c.yaml") == UNPARSEABLE
    assert compare("p", "q", "blob.bin") == UNPARSEABLE


# ---------------------------------------------------------------------------
# : DURABLE cross-agent state must not be cleared unconditionally.
#
# The agents/* self-heal branch restored/deleted anything git named as blocking
# with NO content check, while both sibling branches refused to (.mind-data/*
# COMMITS, the shared *) arm clears only on a provable `identical`). These pin
# the third branch's version of that refusal, scoped to identity + the learning
# archive. Non-durable cross-agent churn (state.jsonl, new.jsonl) still clears —
# t1/t2 above are the unchanged control.
# ---------------------------------------------------------------------------

def test_selfheal_durable_crossagent_content_divergence_defers(tmp_path):
    """ outcome 1: agents/<other>/aspirations.jsonl with GENUINE
    content divergence defers instead of being checkout-restored to HEAD.
    `checkout --` is unrecoverable, so a wrong clear destroys partner work."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e3","kind":"note","n":3}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur1.sh", "echo dur1\n", "A: framework work")
    # A holds UNCOMMITTED, genuinely-different content on a DURABLE path
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REAL_EDIT, encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"should defer, not clear: {r.stderr}"
    assert "merge DEFERRED" in r.stderr
    assert "g-115-6145" in r.stderr, r.stderr
    # THE POINT: the uncommitted partner work is still on disk, byte-identical.
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == REAL_EDIT


def test_selfheal_durable_crossagent_serialization_only_still_clears(tmp_path):
    """ outcome 2: a DURABLE path differing from HEAD only by key
    ORDER carries nothing to lose, so it still clears (g-115-5717 unregressed).
    Without this the fix would trade a data-loss bug for a permanent stall."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e9","kind":"note","n":9}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur2.sh", "echo dur2\n", "A: framework work")
    # Semantically IDENTICAL to A's HEAD — same records, reordered keys.
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REORDERED, encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"serialization-only must still clear: {r.stderr}"
    assert "self-heal: clearing" in r.stderr
    assert "push OK" in r.stderr
    assert "identical to HEAD, nothing lost" in _clear_line(r, "agents/bravo/aspirations.jsonl")
    assert not (a / ".git" / "iteration-push-cleared").exists()
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == \
        '{"id":"e9","kind":"note","n":9}\n'


# ---------------------------------------------------------------------------
# : the defer predicate must compare local against the INCOMING
# version, not only against HEAD.
#
# HEAD is the version this box is moving AWAY from. own-cloud sync routinely
# writes the partner's incoming bytes into the working copy between fetch and
# merge, which makes local `different` from HEAD and IDENTICAL to origin — a
# file with nothing to lose. The HEAD-only test deferred on it, and could not
# self-clear (each sync re-dirties it), so the box rode to the stranded alarm.
# Measured three times by three operators before the predicate was changed.
# ---------------------------------------------------------------------------

def test_selfheal_durable_untracked_crossagent_defers(tmp_path):
    """: an UNTRACKED durable cross-agent file has NO HEAD side, so
    `git clean` destroys it with no recovery path at all — strictly worse than
    the tracked case. No semantic verdict is possible; defer unconditionally."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "agents/bravo/self.md", "# bravo identity\n",
                 "B: new bravo self.md")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur3.sh", "echo dur3\n", "A: framework work")
    (a / "agents" / "bravo").mkdir(parents=True, exist_ok=True)
    (a / "agents/bravo/self.md").write_text(
        "# LOCAL UNCOMMITTED IDENTITY\n", encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"should defer, not delete: {r.stderr}"
    assert "merge DEFERRED" in r.stderr
    assert "g-115-6145" in r.stderr, r.stderr
    # THE POINT: the unrecoverable file still exists with its local content.
    assert (a / "agents/bravo/self.md").read_text() == \
        "# LOCAL UNCOMMITTED IDENTITY\n"


# ---------------------------------------------------------------------------
# : the defer above is CORRECT and is also half of a DEADLOCK.
#
# iteration-push refuses to clear the file (never clobber partner divergence),
# and iteration-commit.sh's namespace filter refuses to commit it (never commit
# another agent's namespace). Both are right; nothing arbitrates between them,
# so the file stays dirty forever and every later merge defers on it. Measured
# cc-07 2026-08-17: six consecutive integrate failures, behind=12, ahead 27->28,
# sole blocker agents/zeta/aspirations.jsonl. T_recovery = INFINITY.
#
# The arbiter the deadlock lacks already exists — git's own commutative merge
# driver. When one is CONFIGURED for the path, the third option is COMMIT, and
# the driver unions at the merge.
#
# The two legs are independent in production and so are they here: .gitattributes
# is version-controlled, the driver lives in unversioned .git/config. Testing the
# attribute alone would pass on a box where the union guarantee does not exist.
# ---------------------------------------------------------------------------

def _install_ledger_attrs(repo: Path, pattern: str = "agents/*/aspirations.jsonl") -> None:
    """Version-controlled half: the merge ATTRIBUTE, present in every clone."""
    _commit_file(repo, ".gitattributes", f"{pattern} merge=ayoai-ledger\n",
                 "attrs: route the ledger")


def _install_ledger_driver(repo: Path) -> None:
    """Unversioned half: the DRIVER, registered per-clone by install-git-hooks.sh. git runs the
    command through sh, so it is _LEDGER_DRIVER's form: an unquoted Windows BASH path split at its
    space and lost its backslashes there, and the driver never ran (guard-581)."""
    _must(repo, "config", "merge.ayoai-ledger.driver", _LEDGER_DRIVER)
    _must(repo, "config", "merge.ayoai-ledger.name", "test ledger merge")


def _durable_wedge_fixture(tmp_path):
    """The measured deadlock: A holds uncommitted divergence on a partner's
    durable ledger that also blocks an incoming merge."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e3","kind":"note","n":3}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/wedge.sh", "echo wedge\n", "A: framework work")
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REAL_EDIT, encoding="utf-8", newline="\n")
    return origin, a, b


def test_selfheal_durable_crossagent_commits_when_git_can_merge_it(tmp_path):
    """ outcome 1: with BOTH legs present the file is COMMITTED, not
    deferred — so the dirty path that could be neither cleared nor committed is
    gone and the box can integrate again."""
    origin, a, b = _durable_wedge_fixture(tmp_path)
    _install_ledger_attrs(a)
    _install_ledger_driver(a)

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert "g-115-6572" in r.stderr, r.stderr
    # The defer arm must NOT have fired — that is the deadlock half being fixed.
    assert "g-115-6145" not in r.stderr, r.stderr
    # THE POINT: the wedge is gone. The path is no longer dirty, so it can never
    # again block the merge on the next iteration, and the one on the one after.
    assert _must(a, "status", "--porcelain", "--",
                 "agents/bravo/aspirations.jsonl").strip() == ""
    # ...and the partner's divergence was PRESERVED into git rather than
    # discarded: `checkout --` would have destroyed exactly this content.
    assert "999" in _must(a, "show", "HEAD:agents/bravo/aspirations.jsonl")


def test_selfheal_durable_crossagent_defers_when_driver_is_not_configured(tmp_path):
    """ outcome 2 — THE SECOND LEG, and the one that rots silently.

    .gitattributes ships in every clone, so the attribute is present even on a
    box where install-git-hooks.sh never ran. There git falls back to its default
    text merge and the union guarantee does not exist, so committing a partner's
    ledger would be an ordinary conflicting write. Attribute-only must DEFER."""
    origin, a, b = _durable_wedge_fixture(tmp_path)
    _install_ledger_attrs(a)          # attribute present...
    # ...driver deliberately NOT registered.

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"attribute without driver must defer: {r.stderr}"
    assert "g-115-6145" in r.stderr, r.stderr
    assert "g-115-6572" not in r.stderr, r.stderr
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == REAL_EDIT


def test_selfheal_durable_crossagent_defers_for_unmergeable_paths(tmp_path):
    """ outcome 3: scope is not over-wide. self.md carries NO merge
    attribute — an identity file is not commutative and there is nothing to
    union — so it still defers even with the driver fully configured."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/self.md": "# bravo v1\n"})
    _commit_file(b, "agents/bravo/self.md", "# bravo v2\n", "B: bravo self v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/scope.sh", "echo scope\n", "A: framework work")
    _install_ledger_attrs(a)          # routes aspirations.jsonl, NOT self.md
    _install_ledger_driver(a)
    (a / "agents/bravo/self.md").write_text(
        "# LOCAL UNCOMMITTED IDENTITY\n", encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"unmergeable path must still defer: {r.stderr}"
    assert "g-115-6145" in r.stderr, r.stderr
    assert (a / "agents/bravo/self.md").read_text() == \
        "# LOCAL UNCOMMITTED IDENTITY\n"


# : the clear decision must compare local vs the INCOMING origin
# version, not local vs HEAD.
#
# Under own-cloud the sync applies locally the exact bytes the pending merge is
# about to deliver. That content is identical to origin and DIFFERENT from the
# stale HEAD, so the HEAD-only predicate deferred forever and the wedge could
# never self-clear — measured three times by two operators, each freed by
# hand-proving the blob equal to origin. The pair below pins both directions:
# identical-to-origin now clears, and different-from-BOTH still defers
# ( unregressed).
# ---------------------------------------------------------------------------

def test_selfheal_durable_crossagent_identical_to_origin_clears(tmp_path):
    """ outcome 1: a durable cross-agent file whose content is
    byte-identical to the INCOMING origin version no longer defers.

    RED against pre-fix HEAD (the HEAD-only predicate sees `different` and
    defers), because A's local copy matches what B pushed, not A's HEAD."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    incoming = '{"id":"e7","kind":"note","n":7}\n'
    _commit_file(b, "agents/bravo/aspirations.jsonl", incoming, "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur6538a.sh", "echo dur\n", "A: framework work")
    # The own-cloud sync has already landed B's exact bytes in A's worktree:
    # DIFFERENT from A's HEAD (still CANON), IDENTICAL to origin/main.
    (a / "agents/bravo/aspirations.jsonl").write_text(
        incoming, encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, f"identical-to-origin must clear: {r.stderr}"
    assert "push OK" in r.stderr, r.stderr
    assert "identical to origin/main, nothing lost" in _clear_line(r, "agents/bravo/aspirations.jsonl")
    assert not (a / ".git" / "iteration-push-cleared").exists()
    # Nothing was lost: the merge delivered the very bytes the clear discarded.
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == incoming


def test_selfheal_durable_crossagent_differs_from_both_still_defers(tmp_path):
    """ outcome 2: content that diverges from BOTH HEAD and origin
    still defers and is never cleared — g-115-6145 unregressed.

    This is the arm that must NOT widen: here the local bytes exist nowhere
    else, so a clear would destroy them with no recovery path.

    ITS FORCED-FAILURE CONTROL IS A MUTATION, MEASURED RATHER THAN ASSUMED
    (guard-3534), and it needs one because this arm is green both before and
    after the fix by construction — so a pre-fix run cannot prove it tests
    anything. Inverting the origin comparison (`!= identical` ->
    `= identical`) makes the predicate clear on genuine divergence and takes
    this test RED. Dropping the HEAD leg instead does NOT fail it: that
    mutation was run and this test stayed green, because REAL_EDIT differs
    from origin too. Carried here from a duplicate implementation of this
    same goal (cc-07, 2026-08-18) whose test twin was dropped in the merge —
    the measurement is the only part of it that was not redundant."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e8","kind":"note","n":8}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur6538b.sh", "echo dur\n", "A: framework work")
    # Matches neither HEAD (CANON) nor origin (e8) — genuinely unique local work.
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REAL_EDIT, encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, f"divergent-from-both must defer: {r.stderr}"
    assert "merge DEFERRED" in r.stderr
    assert "g-115-6538" in r.stderr, r.stderr
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == REAL_EDIT


def test_selfheal_durable_crossagent_comparator_failure_defers_without_claiming_content(tmp_path):
    """: when the semantic comparator CANNOT RUN, the defer must not
    assert a CONTENT difference it never measured.

    Pre-fix, `_ip_semantic_verdict` normalised BOTH "the comparator said it
    could not parse" and "the comparator did not run at all" to `unparseable`,
    and `unparseable` shares the defer branch with `different` -- so the log
    line read "differs in CONTENT from BOTH HEAD and $UPSTREAM" whenever the
    comparator had simply failed. That is guard-2390's shape exactly: a sentinel
    returned to FORCE a control-flow branch reaching an audit record as if it
    were measured data. The consequence is not a wrong answer but a PERMANENT
    one -- every durable cross-agent file defers every cycle, the box wedges,
    and the log reads like normal conservative operation.

    THE FIXTURE IS CHOSEN SO THE OLD LOG LINE IS PROVABLY FALSE, not merely
    unproven. The working-tree bytes here are REORDERED -- semantically
    IDENTICAL to HEAD, differing only in key order. With a working comparator
    this exact input CLEARS (see
    test_selfheal_durable_crossagent_serialization_only_still_clears, which
    asserts rc==0 on it). So a run that defers AND claims a content difference
    is asserting something the neighbouring test disproves.

    THE FORCED FAILURE IS THE FLEET'S REAL ONE, not an arbitrary stub: a
    `python3` that RESOLVES but yields no verdict. On the native-Windows boxes
    that is the Microsoft Store stub, which exits 49 with empty stdout, and the
    comparator's `2>/dev/null` hides it.

    SCOPE OF THE SHADOW, measured rather than assumed. `python3` is invoked
    exactly once DIRECTLY in iteration-push.sh (the comparator), but the script
    shells out to sibling scripts that use it too, so the shadow reaches them
    as well: a pre-fix run of this test emits
    `tree-lock: check failed rc=49 (plumbing, not a lock) -- proceeding
    unguarded`. That degradation is fail-open by design and touches none of the
    assertions below, but do NOT describe this stub as comparator-only -- an
    earlier draft of this docstring did, and the run's own output disproved it.

    MUTATION-PROVED, not assumed (guard-3534): with the pre-fix
    iteration-push.sh swapped in, this test FAILS on the `comparator
    UNAVAILABLE` assertion (rc=1); with the fix it passes. Verified 2026-09-06.
    Use `bash core/scripts/mutation-proof-test.sh` to re-run that control --
    guard-1621 -- rather than hand-rolling the copy-aside/restore, whose safety
    depends on the turn surviving to run the restore.
    """
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e7","kind":"note","n":7}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur6637.sh", "echo dur\n", "A: framework work")
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REORDERED, encoding="utf-8", newline="\n")

    shim = tmp_path / "py-stub"
    shim.mkdir()
    stub = shim / "python3"
    stub.write_text("#!/bin/sh\nexit 49\n", encoding="utf-8", newline="\n")
    stub.chmod(0o755)

    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--strict")],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "MIND_AGENT": "alpha",
             "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"},
    )

    # 1. FAIL-SAFE DIRECTION UNCHANGED. A blind comparator must still defer and
    #    must still never clear -- a wrong `identical` destroys partner work.
    assert r.returncode == 1, f"comparator failure must still defer: {r.stderr}"
    assert "merge DEFERRED" in r.stderr, r.stderr
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == REORDERED

    # 2. THE REGRESSION ASSERTION. This pair is what makes the test a check on
    #    the fix rather than a restatement of behaviour that already existed:
    #    the run must SAY the comparator was unavailable, and must NOT claim the
    #    content difference it could not have measured.
    assert "comparator UNAVAILABLE" in r.stderr, (
        "defer did not distinguish a failed comparator from a real difference: "
        + r.stderr)
    assert "differs in CONTENT" not in r.stderr, (
        "asserted a CONTENT difference on bytes that are semantically IDENTICAL "
        "to HEAD, while the comparator never ran: " + r.stderr)


# ---------------------------------------------------------------------------
#  (carrying ): the push-race RECOVERY merge runs the same
# dirty-tree self-heal as the integrate arm.
#
# The recovery merge used to stop at its first refusal on the premise that churn
# "was already self-healed moments ago". That holds only when the first merge ran.
# Under a throttled fetch it did not: the integrate step sees BEHIND=0, the push is
# rejected, and the recovery merge is the FIRST merge to meet a partner file that
# own-cloud sync has already rewritten on disk. Seen by hand by zeta on cc-02
# (2026-09-17, 2026-10-30) and cc-03 (2026-10-07), each time with a recovery log
# line that named no path.
#
# Every test below reaches the dirty path ONLY at the recovery merge: A primes
# FETCH_HEAD, B pushes afterwards, and a 60-minute throttle then makes the integrate
# step skip its fetch. The precondition helper asserts that, so a fixture that
# drifted back to the first-merge shape fails loudly instead of passing vacuously.
# ---------------------------------------------------------------------------

_RECOVERY_FLAGS = ("--min-commits", "1", "--fetch-interval-min", "60", "--strict")


def _put(path, data):
    """str -> UTF-8 with LF; bytes -> verbatim (an undecodable file is a fixture too)."""
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8", newline="\n")


def _recovery_dirty_fixture(tmp_path, rel, base, incoming, local):
    """A tracked partner file `rel` that is dirty on A and changed on origin, with
    the dirt meeting git only at the recovery merge. Under the integrate arm's
    own flags (no throttle) the same state blocks at the FIRST merge instead."""
    origin, a, b = _clone_pair(tmp_path)
    # Every write here is LF, so check out LF too, as on Linux: Git for Windows' system gitconfig sets
    # core.autocrlf=true, and the merge would write the incoming bytes back as CRLF.
    _must(a, "config", "core.autocrlf", "false")
    _seed_and_sync(a, b, {rel: base})
    _must(a, "fetch", "origin", "main")        # prime FETCH_HEAD so the throttle holds
    _put(b / rel, incoming)
    _must(b, "add", rel)
    _must(b, "commit", "-q", "-m", "B: partner v2", "--", rel)
    _must(b, "push", "-q", "origin", "main")   # origin moves AFTER A's fetch
    _commit_file(a, "core/scripts/rec10143.sh", "echo rec\n", "A: framework work")
    _put(a / rel, local)
    return origin, a, b


def _assert_blocked_at_the_recovery_merge(r):
    """The precondition every recovery test stands on: the first merge never ran."""
    assert "fetch throttled" in r.stderr, r.stderr
    assert "commit(s) local lacks" not in r.stderr, r.stderr
    assert "push rejected (race shape)" in r.stderr, r.stderr


@pytest.mark.parametrize("rel,base,incoming", [
    ("agents/bravo/aspirations.jsonl", CANON, '{"id":"e7","kind":"note","n":7}\n'),
    ("agents/bravo/self.md", "# bravo v1\n", "# bravo v2\n"),
], ids=["ledger", "identity-file-without-a-merge-driver"])
def test_pushrace_recovery_clears_a_durable_file_byte_identical_to_upstream(
        tmp_path, rel, base, incoming):
    """ outcome 1: a durable cross-agent file whose working copy hash
    equals the upstream blob no longer wedges the recovery merge. The proof is the
    hash equality asserted below; clearing is content-neutral because the merge
    restores those same bytes one step later, so no commit is needed."""
    origin, a, b = _recovery_dirty_fixture(tmp_path, rel, base, incoming, incoming)
    # POSITIVE CONTROL for the fixture: A's copy IS the upstream blob, and not HEAD's.
    assert _must(a, "hash-object", rel) == _must(b, "rev-parse", f"HEAD:{rel}")
    assert _must(a, "hash-object", rel) != _must(a, "rev-parse", f"HEAD:{rel}")

    r = _run_push_env(a, "alpha", *_RECOVERY_FLAGS)
    _assert_blocked_at_the_recovery_merge(r)
    assert r.returncode == 0, f"identical-to-upstream must clear and land: {r.stderr}"
    assert "push-race recovery OK" in r.stderr, r.stderr
    # Proven identical to what the merge brings: the line says so, and no copy is kept.
    assert "identical to origin/main, nothing lost" in _clear_line(r, rel)
    assert not (a / ".git" / "iteration-push-cleared").exists()
    assert "g-115-6145" not in r.stderr, r.stderr
    assert (a / rel).read_text() == incoming
    assert _must(a, "status", "--porcelain") == ""
    _must(a, "fetch", "-q", "origin", "main")
    counts = _must(a, "rev-list", "--left-right", "--count", "origin/main...main")
    assert counts.split() == ["0", "0"], f"not converged: {counts}"


def test_pushrace_recovery_commits_a_git_mergeable_durable_ledger(tmp_path):
    """ check 1: a mergeable cross-agent ledger that first blocks at the
    RECOVERY merge (not the first merge) exits 0 with 'push-race recovery OK'. It is
    COMMITTED under its configured driver (g-115-6572), never cleared."""
    rel = "agents/bravo/experience.jsonl"
    e3 = '{"id":"e3","kind":"note","n":3}\n'
    e4 = '{"id":"e4","kind":"note","n":4}\n'
    origin, a, b = _recovery_dirty_fixture(tmp_path, rel, CANON, CANON + e3, CANON + e4)
    _install_ledger_attrs(a, "agents/*/experience.jsonl")
    _install_ledger_driver(a)

    r = _run_push_env(a, "alpha", *_RECOVERY_FLAGS)
    _assert_blocked_at_the_recovery_merge(r)
    assert r.returncode == 0, f"a mergeable ledger must heal at the recovery merge: {r.stderr}"
    assert "g-115-6572" in r.stderr, r.stderr
    assert "g-115-6145" not in r.stderr, r.stderr
    assert "push-race recovery OK" in r.stderr, r.stderr
    merged = (a / rel).read_text()
    ids = {json.loads(line)["id"] for line in merged.splitlines() if line.strip()}
    assert ids == {"e1", "e2", "e3", "e4"}, merged       # the driver unioned both sides
    assert _must(a, "status", "--porcelain") == ""


def test_pushrace_recovery_still_defers_a_durable_file_that_differs_from_both(tmp_path):
    """ check 2 /  outcome 2: a durable file with no merge
    driver that differs from BOTH HEAD and upstream still defers at the recovery
    merge. Not cleared (its bytes exist nowhere else) and not committed."""
    rel = "agents/bravo/self.md"
    local = "# LOCAL UNCOMMITTED IDENTITY\n"
    origin, a, b = _recovery_dirty_fixture(tmp_path, rel, "# bravo v1\n", "# bravo v2\n", local)
    _install_ledger_attrs(a)          # a driver exists, but routes aspirations.jsonl, not self.md
    _install_ledger_driver(a)
    head_blob = _must(a, "rev-parse", f"HEAD:{rel}")

    r = _run_push_env(a, "alpha", *_RECOVERY_FLAGS)
    _assert_blocked_at_the_recovery_merge(r)
    assert r.returncode == 1, f"must defer, not clear or commit: {r.stderr}"
    assert "recovery merge refused" in r.stderr, r.stderr
    assert "g-115-6145" in r.stderr, r.stderr
    assert (a / rel).read_text() == local                          # never cleared
    assert _must(a, "rev-parse", f"HEAD:{rel}") == head_blob       # never auto-committed
    _must(a, "fetch", "-q", "origin", "main")
    assert _must(a, "rev-parse", "origin/main") == _tip(b)         # origin untouched, never forced


def test_pushrace_recovery_still_defers_on_a_staged_index_entry(tmp_path):
    """guard-741 at the recovery merge: a STAGED entry is a concurrent agent's
    in-flight work and is never discarded, exactly as at the integrate merge."""
    rel = "agents/bravo/state.jsonl"
    origin, a, b = _recovery_dirty_fixture(tmp_path, rel, "v1\n", "v2-from-b\n",
                                           "staged-by-partner\n")
    _must(a, "add", rel)

    r = _run_push_env(a, "alpha", *_RECOVERY_FLAGS)
    _assert_blocked_at_the_recovery_merge(r)
    assert r.returncode == 1, f"a staged entry must defer: {r.stderr}"
    assert "staged index entries present" in r.stderr and "guard-741" in r.stderr, r.stderr
    assert "recovery merge refused" in r.stderr, r.stderr
    assert (a / rel).read_text() == "staged-by-partner\n"
    assert rel in _must(a, "diff", "--cached", "--name-only")


def test_pushrace_recovery_heal_retries_once_and_a_true_conflict_aborts_cleanly(tmp_path):
    """The recovery heal is bounded to ONE merge retry. Here the heal commits this
    agent's own diverged file, the retry then hits a TRUE content conflict, and that
    aborts cleanly: no MERGE_HEAD, no second heal pass, the local bytes recoverable
    from the pre-merge commit, origin untouched."""
    rel = "agents/alpha/state.jsonl"
    origin, a, b = _recovery_dirty_fixture(tmp_path, rel, "v1\n", "v2-from-b\n", "dirty-self\n")

    r = _run_push_env(a, "alpha", *_RECOVERY_FLAGS)
    _assert_blocked_at_the_recovery_merge(r)
    assert r.returncode == 1, f"true divergence must surface, not push: {r.stderr}"
    assert "surfaced by the churn self-heal retry" in r.stderr, r.stderr
    assert r.stderr.count("committing 1 SELF-namespace file(s) pre-merge") == 1, r.stderr
    assert r.stderr.count("the merge retry hit a TRUE content conflict") == 1, r.stderr
    assert not (a / ".git" / "MERGE_HEAD").exists()
    assert _must(a, "show", f"HEAD:{rel}") == "dirty-self"
    _must(a, "fetch", "-q", "origin", "main")
    assert _must(a, "rev-parse", "origin/main") == _tip(b)


@pytest.mark.parametrize("arm", ["recovery", "integrate"])
def test_durable_file_byte_identical_to_upstream_clears_even_when_not_utf8(tmp_path, arm):
    """ outcome 1, the literal case: the proof is hash equality, so it must
    not depend on the bytes being parseable. The semantic comparator decodes UTF-8
    before it reaches its own byte short-circuit and answered `unparseable` for an
    identical pair that is not valid UTF-8, so such a durable file deferred every
    cycle. Both arms share the verdict function, so both are pinned."""
    rel = "agents/bravo/self.md"
    incoming = b"# caf\xe9 v2\n"
    with pytest.raises(UnicodeDecodeError):    # POSITIVE CONTROL: the fixture really is undecodable
        incoming.decode("utf-8")
    origin, a, b = _recovery_dirty_fixture(tmp_path, rel, "# bravo v1\n", incoming, incoming)
    assert _must(a, "hash-object", rel) == _must(b, "rev-parse", f"HEAD:{rel}")

    if arm == "recovery":
        r = _run_push_env(a, "alpha", *_RECOVERY_FLAGS)
        _assert_blocked_at_the_recovery_merge(r)
        landed = "push-race recovery OK"
    else:
        r = _run_push_env(a, "alpha", *_default_flags("--strict"))
        assert "commit(s) local lacks" in r.stderr, r.stderr   # the FIRST merge is the one that met it
        landed = "push OK"
    assert r.returncode == 0, f"byte-identical must clear whatever its encoding: {r.stderr}"
    assert landed in r.stderr, r.stderr
    assert "identical to origin/main, nothing lost" in _clear_line(r, rel)
    assert "g-115-6145" not in r.stderr, r.stderr
    assert (a / rel).read_bytes() == incoming
    assert _must(a, "status", "--porcelain") == ""


# ---------------------------------------------------------------------------
# : a defer must not abandon self-namespace churn already collected.
#
# self_paths is populated inside the classification loop but STAGED after it, so
# every one of the six defer arms used to `return 1` past the staging. The
# routine trigger is the  arm: a partner's durable store goes dirty
# from own-cloud sync, the classifier correctly refuses to clear it, and this
# Body's own ledger churn is stranded uncommitted as collateral — where it
# cannot travel on refs/workers/<agent>/<sid> and the reducer never sees it.
# Measured cc-07 2026-08-16: 3 consecutive dirty-defer cycles at behind=17
# ahead=6 with agents/alpha/{aspirations,changelog,experience}.jsonl dirty
# throughout.
#
# Both tests below assert the SAME two properties together, because either one
# alone is satisfiable by a wrong fix: committing self churn (the repair) AND
# leaving the partner file untouched (, which must not be weakened to
# get it). The existing durable-defer tests above are the no-self-churn control.
# ---------------------------------------------------------------------------

def test_selfheal_defer_commits_self_churn_before_giving_up(tmp_path):
    """ outcomes 1+2. A durable partner file defers the merge; the
    self-namespace churn dirty alongside it is committed anyway."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON,
                          "agents/alpha/ledger.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e7","kind":"note","n":7}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/g6373a.sh", "echo a\n", "A: framework work")
    # SELF churn (must survive) + DURABLE partner divergence (must defer)
    (a / "agents/alpha/ledger.jsonl").write_text(
        "dirty-self\n", encoding="utf-8", newline="\n")
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REAL_EDIT, encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))

    # THE DEFER IS UNCHANGED — still defers, still clears nothing.
    assert r.returncode == 1, f"must still defer: {r.stderr}"
    assert "merge DEFERRED" in r.stderr
    assert "g-115-6145" in r.stderr, r.stderr
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == REAL_EDIT, \
        "the defer was weakened — partner work was cleared"
    # THE FIX — self churn reached a commit despite the defer.
    assert _must(a, "show", "HEAD:agents/alpha/ledger.jsonl") == "dirty-self", \
        "self-namespace churn was abandoned by the defer (the g-115-6373 bug)"
    assert "g-115-6373" in r.stderr, r.stderr


def test_selfheal_defer_commits_self_churn_when_self_sorts_after_partner(tmp_path):
    """The ordering half, and the reason the fix RECORDS the defer rather than
    breaking out of the loop.

    `git diff --name-only` is sorted, so whether a self path is classified
    before the blocking partner path is decided by how the agent's own name
    sorts against the partner's. Here it sorts AFTER (zeta > bravo), so the
    defer is reached while self_paths is still EMPTY. A fix that committed
    what it had at the moment of the defer would pass the test above and fail
    this one — leaving the bug live for every agent whose name sorts late."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON,
                          "agents/zeta/ledger.jsonl": "v1\n"})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e8","kind":"note","n":8}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/g6373b.sh", "echo b\n", "A: framework work")
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REAL_EDIT, encoding="utf-8", newline="\n")
    (a / "agents/zeta/ledger.jsonl").write_text(
        "dirty-self-late\n", encoding="utf-8", newline="\n")
    # Pin the premise rather than assuming it: if git ever stopped emitting the
    # dirty set sorted, this test would silently stop testing ordering at all.
    dirty = _must(a, "diff", "--name-only").splitlines()
    assert dirty.index("agents/bravo/aspirations.jsonl") \
         < dirty.index("agents/zeta/ledger.jsonl"), \
        f"premise broken — partner must be classified first: {dirty}"

    r = _run_push_env(a, "zeta", *_default_flags("--strict"))

    assert r.returncode == 1, f"must still defer: {r.stderr}"
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == REAL_EDIT
    assert _must(a, "show", "HEAD:agents/zeta/ledger.jsonl") == "dirty-self-late", \
        "self churn classified AFTER the defer point was abandoned"


# --------------------------------------------------------------------------- #
#  (wedge shape B): the streak alarm's remedy must match the defer's
# SHAPE. A durable-cross-agent defer and an ordinary dirty-tree defer reach the
# alarm identically, but their remedies are OPPOSITE — the dirty-tree hint says
# "clear it", which for a durable path DESTROYS the partner divergence that
#  deferred to protect. Same class as the conflict-abort/dirty-defer
# split (guard-1985) one layer down.
# --------------------------------------------------------------------------- #
def _run_until_streak_alarm(a: Path, agent: str, n: int = 3) -> list:
    """Run the fail-soft push n times so the 3rd trips INTEGRATE-DEFER STREAK."""
    outs = []
    for _ in range(n):
        r = _run_push_env(a, agent, *_default_flags())
        assert r.returncode == 0, r.stderr          # fail-soft, never blocks
        outs.append(r.stderr)
    return outs


def test_durable_crossagent_defer_streak_names_its_shape_not_clear_it(tmp_path):
    """The alarm on a DURABLE cross-agent defer must state the sanctioned
    procedure and must NOT prescribe clearing.

    guard-2536: the negative assertion ("does not say clear it") is paired with
    a positive reached-the-path marker — the streak file's 3rd field, which is
    the shape string the tick was actually called with. Without that pairing the
    negative would pass just as happily against a run where no alarm fired."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e3","kind":"note","n":3}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur6632.sh", "echo dur\n", "A: framework work")
    # Genuinely divergent from BOTH HEAD and origin, and re-dirties every pass.
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REAL_EDIT, encoding="utf-8", newline="\n")

    outs = _run_until_streak_alarm(a, "alpha")

    # REACHED-THE-PATH: the tick recorded THIS shape, not dirty-defer.
    streak = a / ".git" / "iteration-push-defer-streak"
    assert streak.is_file(), "no streak file — the alarm path never ran"
    fields = streak.read_text().split()
    assert fields[0] == "3", fields
    assert fields[2] == "durable-crossagent-defer", \
        f"wrong shape recorded — the split did not fire: {fields}"

    alarm = outs[2]
    assert "INTEGRATE-DEFER STREAK" in alarm, alarm
    assert "SANCTIONED PROCEDURE" in alarm, alarm
    assert "Do NOT clear them" in alarm, alarm
    # The offending path is named, so the operator need not re-derive the set.
    assert "agents/bravo/aspirations.jsonl" in alarm, alarm
    # NEGATIVE: the dirty-tree remedy must not appear on this shape.
    assert "and clear it" not in alarm, \
        f"durable defer still prescribes the FORBIDDEN action: {alarm}"
    # The partner's uncommitted work survived all three passes.
    assert (a / "agents/bravo/aspirations.jsonl").read_text() == REAL_EDIT


def test_ordinary_dirty_defer_still_gets_the_clear_it_hint(tmp_path):
    """POSITIVE CONTROL for the test above. An ordinary dirty-tree defer is
    unchanged: it still reports shape dirty-defer and still says "clear it".
    Without this, the sibling test would pass against a build that simply
    deleted the dirty-tree hint outright."""
    origin, a, b = _clone_pair(tmp_path)
    # Blocker outside agents/* and .mind-data/* — the plain dirty-tree shape.
    _commit_file(b, "base.txt", "B v2\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    (a / "base.txt").write_text("A dirty uncommitted\n", encoding="utf-8")

    outs = _run_until_streak_alarm(a, "alpha")

    streak = a / ".git" / "iteration-push-defer-streak"
    assert streak.is_file(), "no streak file — the alarm path never ran"
    fields = streak.read_text().split()
    assert fields[2] == "dirty-defer", f"control shape changed: {fields}"

    alarm = outs[2]
    assert "INTEGRATE-DEFER STREAK" in alarm, alarm
    assert "and clear it" in alarm, alarm
    assert "SANCTIONED PROCEDURE" not in alarm, \
        f"durable hint leaked onto an ordinary dirty defer: {alarm}"


# --------------------------------------------------------------------------- #
# tree-lock: publish-only degrade ()
# --------------------------------------------------------------------------- #
# A held tree lock used to end the WHOLE invocation, --push-worker-ref included, which
# made guard-5291's same-iteration SKILL.md publication unsatisfiable for as long as a
# co-resident suite held the lock. The fix hoists ONE safe action above the gate.
#
# WHAT THESE TESTS PIN, and why it is two tests and not one: the flag is NOT safe by
# nature. In its production arg shape --push-worker-ref runs fetch+integrate and MOVES
# HEAD, so exempting it wholesale would let a worker merge into a tree whose co-resident
# Body is mid-suite. The degrade is what makes it safe, so BOTH halves are asserted --
# the push happens AND the tree does not move -- and the merge modes are asserted still
# refused. A test that only checked "the push happened" would pass on the unsafe fix.
LOCK_SH = CORE_SCRIPTS / "tree-lock.sh"


def _lock_as_peer(project_root: Path, sid: str = "peer-body-sid"):
    env = dict(os.environ, MIND_SID=sid)
    env.pop("BODY_WM_PATH", None)
    return subprocess.run(
        [BASH, str(LOCK_SH), "acquire", "--project-root", str(project_root),
         "--reason", "peer suite running", "--ttl", "600"],
        capture_output=True, text=True, timeout=60, env=env,
    )


def _unlock_as_peer(project_root: Path, sid: str = "peer-body-sid"):
    env = dict(os.environ, MIND_SID=sid)
    env.pop("BODY_WM_PATH", None)
    return subprocess.run(
        [BASH, str(LOCK_SH), "release", "--project-root", str(project_root)],
        capture_output=True, text=True, timeout=60, env=env,
    )


def _run_push_as(repo: Path, agent: str, sid: str, *flags: str):
    env = dict(os.environ, MIND_AGENT=agent, MIND_SID=sid)
    env.pop("BODY_WM_PATH", None)   # guard-3375: never let a test resolve a live Body WM
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), *flags],
        capture_output=True, text=True, timeout=120, env=env,
    )


def test_held_lock_still_publishes_worker_carrier_ref(tmp_path):
    """A peer lock must NOT starve the carrier push (outcome 0)."""
    origin, a, b = _clone_pair(tmp_path)
    # give origin a commit `a` lacks, so an integrate WOULD move HEAD if it ran
    _commit_file(b, "upstream.txt", "up\n", "upstream commit")
    _must(b, "push", "-q", "origin", "main")
    # : a carrier with no commit off origin/main outside agents/ is skipped, so give `a`
    # one. This test is about the held lock, not about that skip.
    _commit_file(a, "local-work.txt", "work\n", "local work outside agents/")

    before = _tip(a)
    assert _lock_as_peer(a).returncode == 0
    try:
        r = _run_push_as(a, "alpha", "unit-sid", "--push-worker-ref",
                         "--fetch-interval-min", "0")
        out = r.stdout + r.stderr
        assert "DEGRADING --push-worker-ref to PUBLISH-ONLY" in out, out
        assert "--push-worker-ref: pushed HEAD" in out, out
        assert "skip, retry next iteration" not in out, out
        # the ref must exist on the REMOTE (guard-1250: ls-remote, never rev-parse)
        ls = _must(a, "ls-remote", "origin", "refs/workers/alpha/unit-sid")
        assert ls.split()[0] == before, f"carrier ref != pre-run HEAD: {ls}"
        # and the tree must NOT have moved -- this is the half that makes it safe
        assert _tip(a) == before, "publish-only degrade moved HEAD (tree-moved hazard)"
        assert "integrating" not in out, out
    finally:
        _unlock_as_peer(a)


def test_held_lock_still_refuses_every_merge_mode(tmp_path):
    """The gate keeps its breadth for anything that touches the tree (outcome 1)."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "upstream.txt", "up\n", "upstream commit")
    _must(b, "push", "-q", "origin", "main")

    before = _tip(a)
    assert _lock_as_peer(a).returncode == 0
    try:
        for flags in ([], ["--no-push"], ["--strict"]):
            r = _run_push_as(a, "alpha", "unit-sid",
                             *flags, "--fetch-interval-min", "0")
            out = r.stdout + r.stderr
            assert "skip, retry next iteration" in out, (flags, out)
            assert "DEGRADING" not in out, (flags, out)
            assert _tip(a) == before, f"{flags} merged under a peer lock"
    finally:
        _unlock_as_peer(a)


# --------------------------------------------------------------------------- #
# tree-lock: SELF-held publish-only degrade ()
# --------------------------------------------------------------------------- #
# The foreign branch above cannot see the loop's OWN push: run-full-suite.sh takes the
# lock under the launching session's sid, the close-path push runs under that same sid,
# and `check` rightly returns 0 for a self-held lock -- so the merge sailed through and
# voided the run (VERDICT: INVALID (tree-moved)). Like the foreign pair, every degrade
# test asserts BOTH halves -- the publish lands AND HEAD does not move -- and the
# parametrized control runs the identical scenario with the lock STALE, proving the
# fixture really would have moved HEAD. Without that control, "HEAD unchanged" could
# come from a fixture that never merges at all.
SUITE_SID = "suite-launcher-sid"


def _lock_as_self(project_root: Path, holder_pid: int, ttl: str = "600"):
    """Acquire in run-full-suite.sh's production shape: reason + a LONG-LIVED holder pid."""
    env = dict(os.environ, MIND_SID=SUITE_SID)
    env.pop("BODY_WM_PATH", None)
    return subprocess.run(
        [BASH, str(LOCK_SH), "acquire", "--project-root", str(project_root),
         "--reason", "full-suite run", "--holder-pid", str(holder_pid), "--ttl", ttl],
        capture_output=True, text=True, timeout=60, env=env,
    )


def _origin_ahead_of(a: Path, b: Path) -> None:
    """Give origin a commit `a` lacks, so any integrate on `a` WOULD move HEAD."""
    _commit_file(b, "upstream.txt", "up\n", "upstream commit")
    _must(b, "push", "-q", "origin", "main")


def test_self_held_live_lock_publishes_carrier_and_does_not_move_head(tmp_path):
    """out1 + out4, worker lane: the carrier ref ADVANCES while HEAD stays put."""
    origin, a, b = _clone_pair(tmp_path)
    carrier = f"refs/workers/alpha/{SUITE_SID}"
    _must(a, "push", "-q", "origin", f"HEAD:{carrier}")   # carrier already at an OLDER sha
    old_ref = _tip(a)
    _commit_file(a, "unit.txt", "unit work\n", "unit commit")
    _origin_ahead_of(a, b)

    before = _tip(a)
    assert _lock_as_self(a, os.getpid()).returncode == 0
    r = _run_push_as(a, "alpha", SUITE_SID, "--push-worker-ref", "--fetch-interval-min", "0")
    out = r.stdout + r.stderr
    assert "held by THIS session" in out and "to PUBLISH-ONLY" in out, out
    ls = _must(a, "ls-remote", "origin", carrier)
    assert ls.split()[0] == before != old_ref, f"carrier did not ADVANCE to HEAD: {ls}"
    assert _tip(a) == before, "self-held degrade moved HEAD (tree-moved hazard)"
    assert "integrating" not in out, out
    assert not (a / "upstream.txt").exists(), out


def test_self_held_live_lock_plain_push_lands_without_moving_head(tmp_path):
    """out1 + out4, reducer lane: the close-path push still publishes as a fast-forward."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "close.txt", "deep close\n", "reducer close commit")
    before = _tip(a)
    assert _lock_as_self(a, os.getpid()).returncode == 0
    r = _run_push_as(a, "alpha", SUITE_SID, *_default_flags())
    out = r.stdout + r.stderr
    assert "DEGRADING to PUBLISH-ONLY: pushing main" in out, out
    assert "publish-only push OK" in out, out
    assert _tip(origin, "main") == before, f"reducer commit never reached origin: {out}"
    assert _tip(a) == before, out


def test_self_held_live_lock_rejected_push_does_not_fetch_or_recover_by_merging(tmp_path):
    """The push-race recovery MERGES, so the degrade must not reach it -- nor fetch."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "close.txt", "deep close\n", "reducer close commit")
    _origin_ahead_of(a, b)   # after a's last fetch: a's tracking ref is stale
    before, origin_before, tracking_before = _tip(a), _tip(origin, "main"), _tip(a, "origin/main")
    assert _lock_as_self(a, os.getpid()).returncode == 0
    r = _run_push_as(a, "alpha", SUITE_SID, *_default_flags())
    out = r.stdout + r.stderr
    assert "NOT recovering" in out, out
    assert "in-invocation recovery" not in out and "integrating" not in out, out
    assert _tip(a) == before, "a rejected publish-only push merged anyway"
    assert _tip(origin, "main") == origin_before, out
    assert _tip(a, "origin/main") == tracking_before, "publish-only FETCHED (tracking ref moved)"


def test_self_held_live_lock_defers_a_push_that_cannot_fast_forward(tmp_path):
    """Known-behind: no doomed push attempt, no merge, one line saying why."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "close.txt", "deep close\n", "reducer close commit")
    _origin_ahead_of(a, b)
    _must(a, "fetch", "-q", "origin", "main")   # a KNOWS it is behind; nothing merged
    before, origin_before = _tip(a), _tip(origin, "main")
    assert _lock_as_self(a, os.getpid()).returncode == 0
    r = _run_push_as(a, "alpha", SUITE_SID, *_default_flags())
    out = r.stdout + r.stderr
    assert "deferred until the lock releases" in out, out
    assert "pushing main" not in out, out
    assert _tip(a) == before and _tip(origin, "main") == origin_before, out


def test_self_held_live_lock_no_push_does_not_integrate(tmp_path):
    """The worker's Phase -0.3 pull under its own suite: nothing it may do, so nothing."""
    origin, a, b = _clone_pair(tmp_path)
    _origin_ahead_of(a, b)
    before = _tip(a)
    assert _lock_as_self(a, os.getpid()).returncode == 0
    r = _run_push_as(a, "alpha", SUITE_SID, "--no-push", "--fetch-interval-min", "0")
    out = r.stdout + r.stderr
    assert "held by THIS session" in out and "--no-push has nothing" in out, out
    assert _tip(a) == before, out


@pytest.mark.parametrize("flags", [["--push-worker-ref"], [], ["--no-push"]],
                         ids=["worker-ref", "plain", "no-push"])
@pytest.mark.parametrize("stale", ["dead-holder", "expired"])
def test_control_a_stale_self_lock_takes_the_normal_path_and_merges(tmp_path, flags, stale):
    """Positive control: the SAME scenario moves HEAD once the self-lock stops protecting."""
    origin, a, b = _clone_pair(tmp_path)
    _origin_ahead_of(a, b)
    before = _tip(a)
    pid, ttl = (999999, "600") if stale == "dead-holder" else (os.getpid(), "0")
    assert _lock_as_self(a, pid, ttl).returncode == 0
    r = _run_push_as(a, "alpha", SUITE_SID, *flags, "--min-commits", "1",
                     "--fetch-interval-min", "0")
    out = r.stdout + r.stderr
    assert "held by THIS session" not in out, out
    assert _tip(a) != before and (a / "upstream.txt").exists(), (
        f"control never merged, so the degrade tests would prove nothing: {out}")


def test_a_foreign_lock_never_reaches_the_self_held_branch(tmp_path):
    """out2: with a live FOREIGN holder the foreign branch answers, word for word."""
    origin, a, b = _clone_pair(tmp_path)
    _origin_ahead_of(a, b)
    before = _tip(a)
    assert _lock_as_self(a, os.getpid()).returncode == 0   # held by SUITE_SID ...
    for flags, expect in ((["--push-worker-ref"],
                           "tree-lock: held — DEGRADING --push-worker-ref to PUBLISH-ONLY"),
                          ([], "tree-lock: a co-resident Body holds this working tree"),
                          (["--no-push"], "tree-lock: a co-resident Body holds this working tree")):
        r = _run_push_as(a, "alpha", "a-different-sid", *flags,   # ... pushed by another
                         "--fetch-interval-min", "0")
        out = r.stdout + r.stderr
        assert expect in out, (flags, out)
        assert "held by THIS session" not in out, (flags, out)
        assert _tip(a) == before, (flags, out)


# --- the refusal text reaches the reader () -----------------------

def _refusing_pre_commit_hook(repo, text):
    """Install a pre-commit hook that REFUSES, printing `text` on stderr.

    A real hook refusal is the case that motivated this: the framework's own
    check-no-hardcoded-secrets.sh rejected ONE line of the acting agent's
    untracked experience record, and nothing it said ever reached a human.
    """
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f'#!/bin/sh\necho "{text}" >&2\nexit 1\n',
                    encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return hook


def test_selfheal_commit_refusal_text_reaches_the_log_and_is_not_read_as_the_dirty_defer(tmp_path):
    """. The self-heal's pathspec-limited commit ran `-q ... 2>/dev/null`,
    so a pre-commit HOOK refusal produced two adjacent lines that read as one
    causal statement:

        self-heal: pathspec-limited commit of self-namespace churn failed - defer
        merge DEFERRED (rc=1) - git blocked on: <dirty CROSS-AGENT paths>

    The second names what git called dirty; the first names a commit that failed
    for an unrelated reason. Measured 2026-09-18 on cc-03: integrate deferred
    21:04->21:26 (behind 4->19) and a HIGH escalation goal was filed against a
    partner's queue whose three files were all provably mergeable. The
    misattribution points AWAY from the acting agent -- least likely to be
    checked, and its stated remedy (clear the named path) is destructive on a
    partner's unpushed work.
    """
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, ".gitattributes",
                 "agents/*/health/*.jsonl merge=union\n", "attrs")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _seed_and_sync(a, b, {"agents/alpha/health/day.jsonl": "base\n"})
    _commit_file(b, "agents/alpha/health/day.jsonl", "base\nfrom-b\n",
                 "advance alpha ledger")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/qux.sh", "echo\n", "A: framework work")
    (a / "agents/alpha/health/day.jsonl").write_text(
        "base\nlocal-append\n", encoding="utf-8", newline="\n")

    needle = "REFUSED-BY-HOOK-secret-on-line-12"
    hook = _refusing_pre_commit_hook(a, needle)

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    out = r.stdout + r.stderr
    assert r.returncode != 0, f"a refused self-heal commit must still defer: {out}"
    assert needle in out, (
        "the hook's own refusal text is the ONLY thing that says why the commit "
        f"failed, and it must reach the reader: {out}"
    )
    assert "pathspec-limited commit of self-namespace churn failed" in out, out
    assert "SEPARATE STATEMENT" in out, (
        "the defer line must say it is not the dirty-path block reported after "
        f"it — that adjacency is what caused the misattribution: {out}"
    )

    # NEGATIVE CONTROL (guard-3534). Everything above passes just as happily if
    # the needle leaked from somewhere else, or if this shape never reaches the
    # self-heal commit at all. Remove ONLY the hook and the same run must heal.
    hook.unlink()
    r2 = _run_push_env(a, "alpha", *_default_flags("--strict"))
    out2 = r2.stdout + r2.stderr
    assert r2.returncode == 0, f"control failed — the shape must heal without the hook: {out2}"
    assert needle not in out2, "control failed — the needle came from somewhere other than the hook"
    assert "committing 1 SELF-namespace file(s) pre-merge" in out2, out2


# --------------------------------------------------------------------------- #
# --ff-only: the out-of-loop sync tick ()
# --------------------------------------------------------------------------- #
# A root crontab runs this on every Mind clone, so a box with no loop still pulls.
# Each test pins the half that makes it safe unattended: HEAD moves ONLY on a clean
# fast-forward, and origin NEVER moves. Every "did not happen" assertion carries a
# positive control in the same fixture (guard-4166), so it cannot pass on a fixture
# that could never have merged or pushed in the first place.
def _origin_tip(origin: Path) -> str:
    return _must(origin, "rev-parse", "main")


def _ff(repo: Path, *extra: str, env_extra: dict = None) -> subprocess.CompletedProcess:
    """The cron shape: no session, no agent binding, --repo explicit."""
    env = dict(os.environ)
    for k in ("MIND_SID", "MIND_AGENT", "BODY_WM_PATH"):
        env.pop(k, None)
    env.update(env_extra or {})
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), "--ff-only",
         "--fetch-interval-min", "0", *extra],
        capture_output=True, text=True, timeout=120, env=env,
    )


def test_ff_only_is_advertised_in_help_for_the_cron_guard():
    """The crontab calls the tick only when --help lists the flag: an older copy of the
    script merely WARNS on an unknown arg and would run a full merge+push from cron."""
    r = subprocess.run([BASH, str(PUSH_SH), "--help"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "--ff-only" in r.stdout, r.stdout


def test_ff_only_fast_forwards_a_clean_behind_clone_and_never_pushes(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up1.txt", "1\n", "B: up1")
    _commit_file(b, "up2.txt", "2\n", "B: up2")
    _must(b, "push", "-q", "origin", "main")
    origin_before = _origin_tip(origin)
    r = _ff(a, "--strict")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "ff-only tick: fast-forwarded 2 commit(s)" in out, out
    assert _tip(a) == origin_before and (a / "up2.txt").exists(), out
    assert _must(a, "rev-list", "--merges", "--count", "HEAD") == "0", "not a fast-forward"
    assert _origin_tip(origin) == origin_before, "the tick moved origin"
    # the census reads the tick's outcome from the persisted log
    assert "ff-only tick: fast-forwarded" in (a / ".git" / "iteration-push.log").read_text(
        encoding="utf-8")


def test_ff_only_dirty_tree_is_logged_and_left_alone(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    (a / "base.txt").write_text("local edit\n", encoding="utf-8", newline="\n")
    before = _tip(a)
    r = _ff(a, "--strict")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "ff-only tick: tree dirty (1 tracked path(s): base.txt" in out, out
    assert _tip(a) == before and not (a / "up.txt").exists(), out
    assert (a / "base.txt").read_text(encoding="utf-8") == "local edit\n"
    # CONTROL: git itself would have allowed this merge (the dirty path is not in the
    # incoming range), so the refusal above is the tick's rule, not git's.
    assert _git(a, "merge", "--ff-only", "-q", "origin/main").returncode == 0


def test_ff_only_non_fast_forward_never_merges_or_pushes(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "local.txt", "l\n", "A: local")
    before, origin_before = _tip(a), _origin_tip(origin)
    r = _ff(a, "--strict")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "ff-only tick: NOT a fast-forward (ahead 1, behind 1)" in out, out
    assert _tip(a) == before and _origin_tip(origin) == origin_before, out
    # CONTROL: the same tree WITHOUT the flag integrates and pushes.
    r2 = _run_push(a, *_default_flags("--strict"))
    assert r2.returncode == 0, r2.stderr
    assert _origin_tip(origin) != origin_before, f"control never pushed: {r2.stderr}"


def test_ff_only_ahead_only_is_up_to_date_and_never_pushes(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "local.txt", "l\n", "A: local")
    origin_before = _origin_tip(origin)
    r = _ff(a, "--min-commits", "1", "--strict")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "ff-only tick: up to date with origin/main (ahead 1)" in out, out
    assert _origin_tip(origin) == origin_before, out
    # CONTROL: the same tree without the flag pushes.
    r2 = _run_push(a, *_default_flags("--strict"))
    assert _origin_tip(origin) != origin_before, f"control never pushed: {r2.stderr}"


def test_ff_only_overrides_push_worker_ref_even_under_a_peer_lock(tmp_path):
    """A held lock publishes --push-worker-ref's carrier ABOVE the ff-only block, so the
    override has to happen at arg-parse time or a tick under a lock would push."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "local.txt", "l\n", "A: local")
    origin_before = _origin_tip(origin)
    ident = {"MIND_AGENT": "alpha", "MIND_SID": "tick-sid"}
    assert _lock_as_peer(a).returncode == 0
    try:
        r = _ff(a, "--push-worker-ref", env_extra=ident)
        out = r.stdout + r.stderr
        assert "DEGRADING" not in out, out
        assert "tree-lock: a co-resident Body holds this working tree" in out, out
        assert _must(a, "ls-remote", "origin", "refs/workers/alpha/tick-sid") == "", out
        assert _origin_tip(origin) == origin_before, out
        # CONTROL: the same call without --ff-only publishes the carrier ref.
        r2 = _run_push_as(a, "alpha", "tick-sid", "--push-worker-ref",
                          "--fetch-interval-min", "0")
        assert _must(a, "ls-remote", "origin", "refs/workers/alpha/tick-sid") != "", r2.stderr
    finally:
        _unlock_as_peer(a)


def test_ff_only_respects_a_peer_tree_lock(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    before = _tip(a)
    assert _lock_as_peer(a).returncode == 0
    try:
        r = _ff(a)
        out = r.stdout + r.stderr
        assert "tree-lock: a co-resident Body holds this working tree" in out, out
        assert _tip(a) == before, out
    finally:
        _unlock_as_peer(a)
    # CONTROL: once the lock is released the same tick fast-forwards.
    r2 = _ff(a, "--strict")
    assert "ff-only tick: fast-forwarded 1 commit(s)" in (r2.stdout + r2.stderr), r2.stderr


def test_ff_only_merge_in_progress_is_left_alone(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    before = _tip(a)
    merge_head = a / ".git" / "MERGE_HEAD"
    merge_head.write_text(_tip(b) + "\n", encoding="utf-8")
    try:
        r = _ff(a, "--strict")
        out = r.stdout + r.stderr
        assert r.returncode == 0, out
        assert "ff-only tick: a merge is in progress (MERGE_HEAD)" in out, out
        assert _tip(a) == before, out
    finally:
        merge_head.unlink()


def test_ff_only_untracked_file_in_the_way_is_refused_not_overwritten(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "incoming.txt", "theirs\n", "B: adds incoming.txt")
    _must(b, "push", "-q", "origin", "main")
    (a / "incoming.txt").write_text("mine, untracked\n", encoding="utf-8", newline="\n")
    before = _tip(a)
    r = _ff(a, "--strict")
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert "ff-only tick: merge --ff-only refused" in out, out
    assert _tip(a) == before, out
    assert (a / "incoming.txt").read_text(encoding="utf-8") == "mine, untracked\n"


# --------------------------------------------------------------------------- #
# --ff-only hands a dirty or non-fast-forward tree to the loop's --no-push
# integrate when this box's worker Body holds no claim ()
# --------------------------------------------------------------------------- #
# tick_claim_probe.py answers from this box's own team-state row, which a hermetic
# clone does not have (for a foreign --repo it answers `unknown`, which is why the
# log-only tests above still hold). These tests put a stub in its place through the
# tests-only ITERATION_PUSH_CLAIM_PROBE seam; the stub prints the probe's one line.
# Every log-only assertion is paired with a `none` run on the SAME tree that does
# integrate (guard-4166), so none of them can pass on a tree that could never merge.
_NONE = "none alpha no in-flight row for this box's 1 Body session(s)"


def _claim_probe(tmp_path: Path, name: str, answer: str) -> dict:
    """env_extra for _ff: a stub in tick_claim_probe.py's place that prints `answer`."""
    stub = tmp_path / f"claim-probe-{name}.sh"
    stub.write_text("#!/usr/bin/env bash\ncat <<'EOF'\n" + answer + "\nEOF\n",
                    encoding="utf-8", newline="\n")
    return {"ITERATION_PUSH_CLAIM_PROBE": str(stub)}


def _non_ff_tree(tmp_path: Path):
    """origin one commit ahead of A, and A one local commit ahead: a clean non-FF."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "local.txt", "l\n", "A: local")
    return origin, a


def test_ff_only_no_claim_hands_a_non_fast_forward_to_the_loop_integrate(tmp_path):
    origin, a = _non_ff_tree(tmp_path)
    origin_before = _origin_tip(origin)
    r = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("ff-only tick: NOT a fast-forward (ahead 1, behind 1); claim probe: " + _NONE
            + " — running the loop's --no-push integrate (g-375-96)") in out, out
    assert "integrated 1 origin commit(s) into main" in out, out
    assert _git(a, "merge-base", "--is-ancestor", origin_before, "HEAD").returncode == 0, out
    assert (a / "up.txt").exists() and (a / "local.txt").exists(), out
    assert not (a / ".git" / "MERGE_HEAD").exists(), out
    assert _origin_tip(origin) == origin_before, "the tick pushed"


@pytest.mark.parametrize("answer", [
    "held alpha row c2503cad names g-1-1 (pending)",
    # A claim of record with no Body row (): the line test_tick_claim_probe.py
    # pins for it, word for word.
    "held alpha c2503cad holds g-1-4 (in-progress) in this box's world queue",
    # A real `unknown` can carry a valid agent, so only the verdict check refuses it.
    "unknown alpha row c2503cad names g-9-9, which does not resolve",
    "",                      # the probe printed nothing: it crashed or was absent
    "none",                  # no agent, so the self-heal could not scope 'self'
    "none - no agent",
    "none al/pha evidence",  # not an agent name
], ids=["held", "held-store-claim", "unknown", "no-answer", "bare-none", "dash-agent",
        "bad-agent"])
def test_ff_only_any_answer_but_none_keeps_the_log_only_line(tmp_path, answer):
    origin, a = _non_ff_tree(tmp_path)
    before, origin_before = _tip(a), _origin_tip(origin)
    r = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "answer", answer))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("ff-only tick: NOT a fast-forward (ahead 1, behind 1) — log only, the merge is "
            "the loop's (claim probe: " + (answer or "no answer") + ")") in out, out
    assert "running the loop's --no-push integrate" not in out, out
    assert _tip(a) == before and _origin_tip(origin) == origin_before, out
    # CONTROL: the same tree integrates once the probe answers `none`.
    r2 = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    assert "running the loop's --no-push integrate (g-375-96)" in (r2.stdout + r2.stderr), r2.stderr
    assert _tip(a) != before, r2.stderr


def test_ff_only_no_claim_hands_an_own_store_dirty_tree_to_the_self_heal(tmp_path):
    """The measured zc-02 shape: every tick refused on the Body's own store file."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, ".gitattributes", "agents/*/health/*.jsonl merge=union\n", "attrs")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _seed_and_sync(a, b, {"agents/alpha/health/day.jsonl": "base\n"})
    _commit_file(b, "agents/alpha/health/day.jsonl", "base\nfrom-b\n", "advance alpha ledger")
    _must(b, "push", "-q", "origin", "main")
    ledger = a / "agents/alpha/health/day.jsonl"
    ledger.write_text("base\nlocal-append\n", encoding="utf-8", newline="\n")
    before, origin_before = _tip(a), _origin_tip(origin)
    # A held claim: log only, the Body's uncommitted write untouched.
    r = _ff(a, "--strict", env_extra=_claim_probe(
        tmp_path, "held", "held alpha row c2503cad names g-1-1 (pending)"))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "ff-only tick: tree dirty (1 tracked path(s): agents/alpha/health/day.jsonl" in out, out
    assert "— log only, the merge is the loop's (claim probe: held alpha" in out, out
    assert _tip(a) == before and ledger.read_text(encoding="utf-8") == "base\nlocal-append\n"
    # No claim: the loop's self-heal commits the Body's own file and the merge lands.
    r2 = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    out2 = r2.stdout + r2.stderr
    assert r2.returncode == 0, out2
    assert "running the loop's --no-push integrate (g-375-96)" in out2, out2
    assert "committing 1 SELF-namespace file(s) pre-merge" in out2, out2
    merged = ledger.read_text(encoding="utf-8")
    assert "local-append" in merged and "from-b" in merged, merged
    assert _git(a, "merge-base", "--is-ancestor", origin_before, "HEAD").returncode == 0, out2
    assert _must(a, "status", "--porcelain", "--untracked-files=no") == "", out2
    assert _origin_tip(origin) == origin_before, "the tick pushed"


def test_ff_only_tick_driven_defer_leaves_the_streak_to_the_loop(tmp_path):
    """A dirty shared file the merge needs defers, and the tick must not count it: the
    once-per-streak escalation belongs to the loop, which is the reader that acts on it."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "base.txt", "theirs\n", "B: edits base")
    _must(b, "push", "-q", "origin", "main")
    (a / "base.txt").write_text("local edit\n", encoding="utf-8", newline="\n")
    before = _tip(a)
    streak = a / ".git" / "iteration-push-defer-streak"
    r = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert "running the loop's --no-push integrate (g-375-96)" in out, out
    assert "merge DEFERRED" in out, out
    assert ("tick-driven integrate did not land (dirty-defer); the defer streak is left "
            "to the loop's own integrate") in out, out
    assert not streak.exists() and "ESCALATION REQUIRED" not in out, out
    assert _tip(a) == before and not (a / ".git" / "MERGE_HEAD").exists(), out
    assert (a / "base.txt").read_text(encoding="utf-8") == "local edit\n"
    # CONTROL: the loop's own call on the same tree counts the same defer.
    r2 = _run_push_env(a, "alpha", "--no-push", "--fetch-interval-min", "0")
    assert streak.exists() and streak.read_text(encoding="utf-8").split()[0] == "1", r2.stderr


def test_ff_only_tick_driven_conflict_aborts_cleanly_and_leaves_the_streak(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "base.txt", "theirs\n", "B: edits base")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "mine\n", "A: edits base")
    before = _tip(a)
    streak = a / ".git" / "iteration-push-defer-streak"
    r = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert "running the loop's --no-push integrate (g-375-96)" in out, out
    assert "MERGE CONFLICT with origin/main — aborted cleanly" in out, out
    assert "tick-driven integrate did not land (conflict-abort)" in out, out
    assert not (a / ".git" / "MERGE_HEAD").exists() and _tip(a) == before, out
    assert not streak.exists(), out
    # CONTROL: the loop's own call counts the conflict.
    r2 = _run_push_env(a, "alpha", "--no-push", "--fetch-interval-min", "0")
    assert streak.exists() and "conflict-abort" in streak.read_text(encoding="utf-8"), r2.stderr


def test_ff_only_dirty_tree_with_nothing_to_integrate_never_asks_the_probe(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    (a / "base.txt").write_text("local edit\n", encoding="utf-8", newline="\n")
    probe = _claim_probe(tmp_path, "none", _NONE)
    r = _ff(a, "--strict", env_extra=probe)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("ff-only tick: tree dirty (1 tracked path(s): base.txt ) — log only, "
            "the merge is the loop's\n") in out, out
    assert "claim probe" not in out, out
    # CONTROL: once origin moves, the same dirty tree does ask the probe.
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    r2 = _ff(a, "--strict", env_extra=probe)
    assert "claim probe: " + _NONE in (r2.stdout + r2.stderr), r2.stderr


# --------------------------------------------------------------------------- #
# --ff-only on a box where no loop runs: fast-forward around agents/* churn ()
# --------------------------------------------------------------------------- #
# The measured cc-14 shape: own-cloud keeps a tracked store file modified, no loop runs
# to commit it, and every tick logged. These tests pin what makes the new path safe
# unattended: it commits nothing, discards nothing, never pushes, and puts the cache's
# bytes back exactly. Each log-only case is paired with a run on the SAME tree that does
# land (guard-4166).
_NOLOOP = ("noloop - no loop runs here: 5 agent(s) configured, none RUNNING; "
           "1 session(s), none a worker Body")
_STORE = "agents/alpha/aspirations.jsonl"


def _rows(*ids: str) -> str:
    """Aspiration rows, one JSON object per line: the shape the registered merge driver keys on.
    A real row always carries its goals list; the driver's aspirations handler adds an empty one
    to a row that lacks it, which would read as a change to every row both sides hold."""
    return "".join(json.dumps({"id": i, "summary": f"row {i}", "goals": []}) + "\n" for i in ids)


# The store as git holds it, then as a peer extends it, twice. The cache's copy is as new
# as the newest of those plus one row of its own, which is the healthy case: the merge
# adds and drops nothing, so the tick puts the copy back byte for byte ().
_BASE, _FROM_B, _FROM_B_AGAIN = _rows("r1"), _rows("r1", "r2"), _rows("r1", "r2", "r3")
_CACHE_BYTES = _rows("r1", "r2", "r3", "r9").encode()
_LEDGER_DRIVER = f"bash {CORE_SCRIPTS.as_posix()}/git-merge-ayoai-ledger.sh %O %A %B %P"


def _register_ledger_driver(repo: Path, command: str = _LEDGER_DRIVER) -> None:
    """Route the store to the ayoai-ledger merge driver in this clone only, the way
    .gitattributes and install-git-hooks.sh do on a real box. The command is absolute
    here because the fixture is not the framework repo."""
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    with open(info / "attributes", "a", encoding="utf-8", newline="\n") as f:
        f.write("agents/*/aspirations.jsonl merge=ayoai-ledger\n")
    _must(repo, "config", "merge.ayoai-ledger.driver", command)


def _noloop(tmp_path: Path) -> dict:
    return _claim_probe(tmp_path, "noloop", _NOLOOP)


def _churn_tree(tmp_path: Path, *, upstream_touches_store: bool):
    """A one commit behind origin, with a tracked store file the cache has modified."""
    origin, a, b = _clone_pair(tmp_path)
    _register_ledger_driver(a)
    _seed_and_sync(a, b, {_STORE: _BASE})
    if upstream_touches_store:
        _commit_file(b, _STORE, _FROM_B, "B: commits its copy of the store")
    else:
        _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    (a / _STORE).write_bytes(_CACHE_BYTES)
    return origin, a, b


def _kept(repo: Path) -> list:
    return sorted((repo / ".git").glob("iteration-push-tick-churn-*"))


def _porcelain(repo: Path) -> str:
    return _git(repo, "status", "--porcelain", "--untracked-files=no").stdout


def test_ff_only_noloop_fast_forwards_past_churn_the_range_does_not_touch(tmp_path):
    origin, a, b = _churn_tree(tmp_path, upstream_touches_store=False)
    before, origin_before = _tip(a), _origin_tip(origin)
    unknown = "unknown - 5 agents have a local-paths.conf here"
    r = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "unknown", unknown))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert f"— log only, the merge is the loop's (claim probe: {unknown})" in out, out
    assert _tip(a) == before, out
    # The same tree once the probe answers that no loop runs here.
    r2 = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out2 = r2.stdout + r2.stderr
    assert r2.returncode == 0, out2
    assert ("no loop runs here, and the incoming range touches none of the 1 modified "
            "agents/* file(s), left in place (g-375-108)") in out2, out2
    assert _tip(a) == origin_before and (a / "up.txt").exists(), out2
    assert _must(a, "rev-list", "--merges", "--count", "HEAD") == "0", "not a fast-forward"
    assert (a / _STORE).read_bytes() == _CACHE_BYTES
    assert _porcelain(a) == f" M {_STORE}\n"
    assert _kept(a) == [] and _must(a, "stash", "list") == ""
    assert _origin_tip(origin) == origin_before, "the tick pushed"


def test_ff_only_noloop_puts_back_the_bytes_of_churn_the_range_touches(tmp_path):
    origin, a, b = _churn_tree(tmp_path, upstream_touches_store=True)
    origin_before = _origin_tip(origin)
    # CONTROL: git alone refuses this fast-forward, so the set-aside is what lands it.
    _must(a, "fetch", "-q", "origin")
    assert _git(a, "merge", "--ff-only", "-q", "origin/main").returncode != 0
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("no loop runs here, so the 1 modified agents/* file(s) the range touches were "
            "set aside and put back byte for byte (g-375-108)") in out, out
    assert _tip(a) == origin_before, out
    assert _must(a, "rev-list", "--merges", "--count", "HEAD") == "0", "not a fast-forward"
    assert (a / _STORE).read_bytes() == _CACHE_BYTES
    assert _porcelain(a) == f" M {_STORE}\n"
    assert _kept(a) == [] and _must(a, "stash", "list") == ""
    assert _origin_tip(origin) == origin_before, "the tick pushed"


def test_ff_only_noloop_cache_bytes_equal_to_upstream_leave_a_clean_tree(tmp_path):
    """Measured on cc-14 2026-10-02 04:45Z: a peer committed the bytes this box's cache
    held, so the tree came back clean after the fast-forward.

    core.autocrlf=true is pinned because it is what makes the put-back file read ' M'
    by size alone (g-115-13040). Unpinned, this test passed with or without the re-stamp
    on any box whose git leaves autocrlf unset, Linux and CI included (g-115-13062 B3)."""
    origin, a, b = _clone_pair(tmp_path)
    _must(a, "config", "core.autocrlf", "true")
    _seed_and_sync(a, b, {_STORE: "base\n"})
    _commit_file(b, _STORE, _CACHE_BYTES.decode(), "B: commits the bytes A's cache holds")
    _must(b, "push", "-q", "origin", "main")
    (a / _STORE).write_bytes(_CACHE_BYTES)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "set aside and put back byte for byte (g-375-108)" in out, out
    assert _tip(a) == _origin_tip(origin) and _porcelain(a) == "", out
    assert "index re-stamped 1, untracked 0, unstaged 0, failed 0 (g-115-13062)" in out, out
    assert (a / _STORE).read_bytes() == _CACHE_BYTES


def test_ff_only_noloop_brings_back_a_file_the_range_deleted_with_its_directory(tmp_path):
    """The range deletes the only tracked file under a directory, so git removes the
    directory too. The cache's bytes still come back, now untracked, and no copy is kept
    for a person to look at."""
    rel = "agents/alpha/sub/only.jsonl"
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {rel: "base\n"})
    _must(b, "rm", "-q", "--", rel)
    _must(b, "commit", "-q", "-m", "B: drops the store")
    _must(b, "push", "-q", "origin", "main")
    (a / rel).write_bytes(_CACHE_BYTES)
    # CONTROL: git alone refuses this fast-forward, so the set-aside is what lands it.
    _must(a, "fetch", "-q", "origin")
    assert _git(a, "merge", "--ff-only", "-q", "origin/main").returncode != 0
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "set aside and put back byte for byte (g-375-108)" in out, out
    # update-index refuses an untracked path with rc 128, which no line recorded (B2).
    assert "index re-stamped 0, untracked 1, unstaged 0, failed 0 (g-115-13062)" in out, out
    assert _tip(a) == _origin_tip(origin), out
    assert (a / rel).read_bytes() == _CACHE_BYTES
    assert _must(a, "ls-files", "--", rel) == "" and _porcelain(a) == ""
    assert _kept(a) == []


def test_ff_only_noloop_never_leaves_a_put_back_path_staged(tmp_path):
    """B1 (). update-index stages what it reads, so a cache rewrite between
    the tick's diff and its update-index landed in the index, and every later tick then
    stopped at "something is staged". A git shim makes that rewrite at exactly that
    moment; the tick must unstage the path and count it."""
    origin, a, b = _clone_pair(tmp_path)
    _must(a, "config", "core.autocrlf", "true")
    _seed_and_sync(a, b, {_STORE: "base\n"})
    _commit_file(b, _STORE, _CACHE_BYTES.decode(), "B: commits the bytes A's cache holds")
    _must(b, "push", "-q", "origin", "main")
    (a / _STORE).write_bytes(_CACHE_BYTES)
    real_git = subprocess.run([BASH, "-c", "command -v git"], capture_output=True,
                              text=True, timeout=30).stdout.strip()
    assert real_git, "no git on the bash PATH"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "git").write_text(
        "#!/usr/bin/env bash\n"
        'case " $* " in\n'
        f'  *" update-index -- {_STORE} "*) printf \'a cache rewrite\\n\' >> "{(a / _STORE).as_posix()}";;\n'
        "esac\n"
        f'exec "{real_git}" "$@"\n', encoding="utf-8", newline="\n")
    (shim / "git").chmod(0o755)
    env = dict(os.environ)
    for k in ("MIND_SID", "MIND_AGENT", "BODY_WM_PATH"):
        env.pop(k, None)
    env.update(_noloop(tmp_path))
    # Git Bash puts its own bin dirs ahead of an inherited PATH, so a shim placed there
    # cannot shadow git (guard-4445). Prepend it inside the shell instead, through `pwd`:
    # a C:/ path would split at its drive colon.
    r = subprocess.run(
        [BASH, "-c", 'PATH="$(cd "$1" && pwd):$PATH"; shift; exec bash "$@"', "_", shim.as_posix(),
         str(PUSH_SH), "--repo", str(a), "--ff-only", "--fetch-interval-min", "0", "--strict"],
        capture_output=True, text=True, timeout=120, env=env)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert (a / _STORE).read_bytes() == _CACHE_BYTES + b"a cache rewrite\n", (
        "the shim never fired, so this run proves nothing: " + out)
    assert _git(a, "diff", "--cached", "--quiet").returncode == 0, "a put-back path was left staged"
    assert _porcelain(a) == f" M {_STORE}\n", out
    assert "index re-stamped 0, untracked 0, unstaged 1, failed 0 (g-115-13062)" in out, out


def _stage_store(a: Path) -> None:
    _must(a, "add", "--", _STORE)


def _unstage_store(a: Path) -> None:
    _must(a, "reset", "-q", "--", _STORE)


def _edit_outside(a: Path) -> None:
    (a / "base.txt").write_text("a session's edit\n", encoding="utf-8", newline="\n")


def _undo_outside(a: Path) -> None:
    _must(a, "checkout", "-q", "--", "base.txt")


def _delete_store(a: Path) -> None:
    (a / _STORE).unlink()


def _undelete_store(a: Path) -> None:
    (a / _STORE).write_bytes(_CACHE_BYTES)


@pytest.mark.parametrize("shape, why, undo", [
    (_stage_store, "something is staged, which is a session's work in progress", _unstage_store),
    (_edit_outside, "base.txt is not a modified agents/* file, so it is a session's work",
     _undo_outside),
    (_delete_store, f"{_STORE} is not a modified agents/* file, so it is a session's work",
     _undelete_store),
], ids=["staged", "outside-agents", "deleted"])
def test_ff_only_noloop_leaves_every_other_dirty_shape_alone(tmp_path, shape, why, undo):
    origin, a, b = _churn_tree(tmp_path, upstream_touches_store=True)
    shape(a)
    before, porcelain = _tip(a), _porcelain(a)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert f"— log only: {why} (claim probe: {_NOLOOP})" in out, out
    assert _tip(a) == before and _porcelain(a) == porcelain, out
    assert _kept(a) == [], out
    # CONTROL: the same tree with only the store churn left does land.
    undo(a)
    r2 = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    assert "set aside and put back byte for byte (g-375-108)" in (r2.stdout + r2.stderr), r2.stderr
    assert (a / _STORE).read_bytes() == _CACHE_BYTES


def test_ff_only_noloop_leaves_local_commits_to_the_session(tmp_path):
    origin, a = _non_ff_tree(tmp_path)
    before, origin_before = _tip(a), _origin_tip(origin)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("ff-only tick: NOT a fast-forward (ahead 1, behind 1) — log only: no loop runs "
            "here, and 1 local commit(s) are a session's own to merge (claim probe: "
            + _NOLOOP + ")") in out, out
    assert _tip(a) == before and _origin_tip(origin) == origin_before, out
    # CONTROL: the same tree does integrate when a worker Body's loop owns the merge.
    r2 = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    assert "running the loop's --no-push integrate (g-375-96)" in (r2.stdout + r2.stderr), r2.stderr
    assert _tip(a) != before, r2.stderr


def test_ff_only_noloop_waits_for_a_person_while_earlier_copies_are_kept(tmp_path):
    origin, a, b = _churn_tree(tmp_path, upstream_touches_store=True)
    kept = a / ".git" / "iteration-push-tick-churn-20261002T000000Z"
    kept.mkdir()
    before = _tip(a)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    # The script joins .git onto the clone root with '/', so on Windows the printed path mixes
    # separators; compare with both sides in '/' form ().
    assert (f"{kept.as_posix()} holds copies an earlier tick could not put back, so a person looks"
            in out.replace("\\", "/")), out
    assert _tip(a) == before and (a / _STORE).read_bytes() == _CACHE_BYTES, out
    # CONTROL: once a person has dealt with it, the same tick lands.
    kept.rmdir()
    r2 = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    assert "set aside and put back byte for byte (g-375-108)" in (r2.stdout + r2.stderr), r2.stderr


def test_ff_only_noloop_refused_fast_forward_puts_the_bytes_back(tmp_path):
    origin, a, b = _churn_tree(tmp_path, upstream_touches_store=True)
    _commit_file(b, "incoming.txt", "theirs\n", "B: adds incoming.txt")
    _must(b, "push", "-q", "origin", "main")
    (a / "incoming.txt").write_text("mine, untracked\n", encoding="utf-8", newline="\n")
    before = _tip(a)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert "ff-only tick: merge --ff-only refused rc=" in out, out
    assert "the 1 agents/* file(s) set aside were put back byte for byte — log only" in out, out
    assert _tip(a) == before, out
    assert (a / _STORE).read_bytes() == _CACHE_BYTES
    assert (a / "incoming.txt").read_text(encoding="utf-8") == "mine, untracked\n"
    assert _kept(a) == [], out


def test_ff_only_noloop_keeps_the_copies_when_a_file_cannot_come_back(tmp_path):
    """Origin turns the store file into a directory, so its copy cannot go back. The
    fast-forward has landed by then; the copy and its INDEX stay for a person, and
    nothing is dropped inside the new directory. (The guard that then holds every later
    churn tick is pinned by the waits_for_a_person test above.)"""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_STORE: "base\n"})
    _must(b, "rm", "-q", "--", _STORE)
    _commit_file(b, _STORE + "/part.jsonl", "x\n", "B: the store becomes a directory")
    _must(b, "push", "-q", "origin", "main")
    (a / _STORE).write_bytes(_CACHE_BYTES)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert ("the 1 copied agents/* file(s) did NOT all come back intact (checkout rc=0, "
            "merge rc=0)") in out, out
    assert _tip(a) == _origin_tip(origin), out
    assert sorted(p.name for p in (a / _STORE).iterdir()) == ["part.jsonl"], "a copy was dropped inside"
    kept = _kept(a)
    assert len(kept) == 1, out
    assert (kept[0] / "0").read_bytes() == _CACHE_BYTES
    assert (kept[0] / "INDEX").read_text(encoding="utf-8").rstrip("\n").split("\t")[2] == _STORE


def test_ff_only_noloop_checks_every_copy_it_puts_back(tmp_path):
    """The raw-hash check after the copy-back is what reports a copy that went bad while
    it was set aside. A post-merge hook runs between the set-aside and the copy-back, so
    it stands in for anything that corrupts the copy there."""
    origin, a, b = _churn_tree(tmp_path, upstream_touches_store=True)
    hook = a / ".git" / "hooks" / "post-merge"
    hook.write_text("#!/bin/sh\nfor d in \"$(git rev-parse --git-dir)\"/iteration-push-tick-churn-*; "
                    "do printf 'corrupted\\n' > \"$d/0\"; done\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert ("the 1 copied agents/* file(s) did NOT all come back intact (checkout rc=0, "
            "merge rc=0)") in out, out
    assert "put back byte for byte" not in out, out
    kept = _kept(a)
    assert len(kept) == 1 and (kept[0] / "INDEX").exists(), out
    # CONTROL: without the hook the same shape reports a clean put-back.
    hook.unlink()
    for d in kept:
        shutil.rmtree(d)
    (a / _STORE).write_bytes(_CACHE_BYTES)
    _commit_file(b, "up2.txt", "2\n", "B: up2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(b, _STORE, _FROM_B_AGAIN, "B: commits its store again")
    _must(b, "push", "-q", "origin", "main")
    r2 = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    assert "set aside and put back byte for byte (g-375-108)" in (r2.stdout + r2.stderr), r2.stderr
    assert (a / _STORE).read_bytes() == _CACHE_BYTES


def test_ff_only_noloop_dry_run_changes_nothing(tmp_path):
    origin, a, b = _churn_tree(tmp_path, upstream_touches_store=True)
    _must(a, "fetch", "-q", "origin")   # --dry-run does not fetch
    before = _tip(a)
    r = _ff(a, "--dry-run", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("ff-only tick (dry-run): no loop runs here; would fast-forward 1 commit(s) "
            "around 1 modified agents/* file(s), 1 of them in the incoming range") in out, out
    assert _tip(a) == before and (a / _STORE).read_bytes() == _CACHE_BYTES and _kept(a) == []


# --------------------------------------------------------------------------- #
# --ff-only on a box with no loop: a cache copy OLDER than HEAD is merged ()
# --------------------------------------------------------------------------- #
# The measured defect (): the tick copied the OLD local bytes back over the
# fast-forward, so a copy that lacked the peers' newer rows stayed a modified file and the
# next commit of the tree published it as a commit that REMOVES those rows. Each case below
# builds that shape and checks what the next commit would publish, not only what the tick
# logged. The set-aside/put-back machinery itself is pinned by the tests above, whose cache
# copy is as new as git (the healthy case, where the merge adds and drops nothing).
def _ids(data: bytes) -> list:
    return [json.loads(x)["id"] for x in data.decode("utf-8").splitlines() if x.strip()]


def _stale_tree(tmp_path: Path, command: str = _LEDGER_DRIVER):
    """A cache copy OLDER than HEAD with a row of its own, and a peer's newer rows incoming:
    (origin, a, b, the cache's bytes, the incoming bytes)."""
    origin, a, b = _clone_pair(tmp_path)
    _must(a, "config", "core.autocrlf", "false")    # LF writes, LF checkouts (as in _recovery_dirty_fixture)
    _register_ledger_driver(a, command)
    _seed_and_sync(a, b, {_STORE: _rows("r1", "r2", "r3", "r4", "r5")})
    incoming = _rows("r1", "r2", "r3", "r4", "r5", "r6", "r7")
    _commit_file(b, _STORE, incoming, "B: two newer rows")
    _must(b, "push", "-q", "origin", "main")
    stale = _rows("r1", "r2", "r3", "r9").encode()   # lacks r4 r5 (HEAD's) and r6 r7 (incoming)
    (a / _STORE).write_bytes(stale)
    return origin, a, b, stale, incoming.encode()


def test_ff_only_noloop_merges_a_cache_copy_older_than_head(tmp_path):
    origin, a, b, stale, incoming = _stale_tree(tmp_path)
    head_ids = set(_ids(_must(a, "show", f"HEAD:{_STORE}").encode()))
    # CONTROL: this fixture can show the defect. Committing the stale bytes as they are
    # would remove the two rows HEAD holds that the copy lacks.
    assert head_ids - set(_ids(stale)) == {"r4", "r5"}
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("1 of them merged with the incoming version (g-115-12850) and the other 0 put back "
            "byte for byte (g-375-108)") in out, out
    assert _tip(a) == _origin_tip(origin), out
    got = _ids((a / _STORE).read_bytes())
    assert sorted(got) == ["r1", "r2", "r3", "r4", "r5", "r6", "r7", "r9"], out
    # What the next commit of the tree would publish: every row HEAD holds stays, and the
    # only difference from HEAD is the copy's own row.
    head_after = set(_ids(_must(a, "show", f"HEAD:{_STORE}").encode()))
    assert head_after <= set(got) and set(got) - head_after == {"r9"}, out
    assert _porcelain(a) == f" M {_STORE}\n" and _kept(a) == [], out


def test_ff_only_noloop_stale_copy_with_no_row_of_its_own_takes_the_incoming_bytes(tmp_path):
    """Nothing local to keep, so the file is the incoming bytes themselves and the tree is
    clean: the driver's own spelling of the same rows would leave it modified for nothing."""
    origin, a, b, stale, incoming = _stale_tree(tmp_path)
    (a / _STORE).write_bytes(_rows("r1", "r2", "r3").encode())
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "1 of them merged with the incoming version (g-115-12850)" in out, out
    assert "(effective base, incoming bytes)" in out, out
    assert _tip(a) == _origin_tip(origin), out
    assert (a / _STORE).read_bytes() == incoming and _porcelain(a) == "", out
    assert _kept(a) == [], out


def test_ff_only_noloop_refused_merge_keeps_the_incoming_bytes_and_the_copy(tmp_path):
    # A driver that always refuses stands in for a true content conflict.
    (tmp_path / "refused").mkdir()
    origin, a, b, stale, incoming = _stale_tree(tmp_path / "refused", "false %O %A %B %P")
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert (f"would not merge with the cache's copy of 1 of the 1 modified agents/* file(s) "
            f"the range touches: {_STORE}. The incoming bytes stand in the worktree") in out, out
    assert "and the next tick that meets churn logs only until a person looks (g-115-12850)" in out, out
    assert _tip(a) == _origin_tip(origin), out
    # The incoming bytes stand, so the next commit of the tree publishes nothing for this file.
    assert (a / _STORE).read_bytes() == incoming and _porcelain(a) == "", out
    kept = _kept(a)
    assert len(kept) == 1, out
    assert (kept[0] / "0").read_bytes() == stale
    assert (kept[0] / "INDEX").read_text(encoding="utf-8").rstrip("\n").split("\t")[2] == _STORE
    index, path, why = (kept[0] / "CONFLICTS").read_text(encoding="utf-8").rstrip("\n").split("\t")
    assert (index, path) == ("0", _STORE) and "ayoai-ledger rc=1" in why, why
    # The tree is clean, so a later tick still follows origin: it is churn that waits for a person.
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    r2 = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    assert r2.returncode == 0 and _tip(a) == _origin_tip(origin), r2.stdout + r2.stderr
    # The cache writes a stale copy again while a peer moves the store: the tick now holds,
    # and names the refusal.
    (a / _STORE).write_bytes(stale)
    _commit_file(b, _STORE, incoming.decode() + _rows("r8"), "B: one more row")
    _must(b, "push", "-q", "origin", "main")
    tip = _tip(a)
    r3 = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out3 = (r3.stdout + r3.stderr).replace("\\", "/")
    assert r3.returncode == 1 and _tip(a) == tip, out3
    assert ("could not put back, so a person looks (CONFLICTS names the files whose merge "
            "with the incoming version was refused)") in out3, out3
    assert (a / _STORE).read_bytes() == stale, out3
    # CONTROL: the same arrangement with the working driver lands and keeps nothing.
    (tmp_path / "ok").mkdir()
    origin2, a2, b2, stale2, incoming2 = _stale_tree(tmp_path / "ok")
    r3 = _ff(a2, "--strict", env_extra=_noloop(tmp_path))
    assert r3.returncode == 0, r3.stdout + r3.stderr
    assert _kept(a2) == [] and _tip(a2) == _origin_tip(origin2)


def test_ff_only_noloop_unregistered_merge_driver_puts_the_copy_back_and_says_so(tmp_path):
    """The attribute alone is not the driver (guard-1290): a clone that never registered it
    cannot merge, so the copy goes back byte for byte, as it did before the merge existed."""
    origin, a, b, stale, incoming = _stale_tree(tmp_path)
    _must(a, "config", "--unset", "merge.ayoai-ledger.driver")
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "set aside and put back byte for byte (g-375-108)" in out, out
    assert (f"{_STORE}: kept as it was, merge driver ayoai-ledger is not registered on this "
            "clone (guard-1290)") in out, out
    assert (a / _STORE).read_bytes() == stale and _kept(a) == [], out
    # CONTROL: the same tree once the driver is registered and a peer adds a row merges.
    _must(a, "config", "merge.ayoai-ledger.driver", _LEDGER_DRIVER)
    _commit_file(b, _STORE, incoming.decode() + _rows("r8"), "B: one more row")
    _must(b, "push", "-q", "origin", "main")
    r2 = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out2 = r2.stdout + r2.stderr
    assert r2.returncode == 0 and "1 of them merged with the incoming version" in out2, out2
    assert sorted(_ids((a / _STORE).read_bytes())) == [f"r{i}" for i in (1, 2, 3, 4, 5, 6, 7, 8, 9)], out2


def test_ff_only_noloop_decides_each_touched_file_on_its_own(tmp_path):
    """Three files in one tick, three outcomes, and each file gets its own copy back: a stale
    store is merged, a file whose merge attribute is unset goes back as it was with a note,
    and a file the range deletes comes back untracked with no note."""
    attrs, plain, gone = _STORE, "agents/alpha/notes.dat", "agents/alpha/sub/gone.jsonl"
    origin, a, b = _clone_pair(tmp_path)
    _register_ledger_driver(a)
    with open(a / ".git" / "info" / "attributes", "a", encoding="utf-8", newline="\n") as f:
        f.write(f"{plain} -merge\n")
    _seed_and_sync(a, b, {attrs: _rows("r1", "r2"), plain: "one\n", gone: "x\n"})
    _commit_file(b, attrs, _rows("r1", "r2", "r3"), "B: a newer row")
    _commit_file(b, plain, "one\ntwo\n", "B: a second line")
    _must(b, "rm", "-q", "--", gone)
    _must(b, "commit", "-q", "-m", "B: drops the third file")
    _must(b, "push", "-q", "origin", "main")
    (a / attrs).write_bytes(_rows("r1", "r9").encode())
    (a / plain).write_bytes(b"one\nlocal\n")
    (a / gone).write_bytes(b"cache\n")
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert ("the 3 modified agents/* file(s) the range touches were set aside, 1 of them merged "
            "with the incoming version (g-115-12850) and the other 2 put back byte for byte") in out, out
    assert f"{plain}: kept as it was, merge attribute is unset, so the file is not mergeable" in out, out
    assert "gone.jsonl:" not in out, out
    assert sorted(_ids((a / attrs).read_bytes())) == ["r1", "r2", "r3", "r9"], out
    assert (a / plain).read_bytes() == b"one\nlocal\n" and (a / gone).read_bytes() == b"cache\n", out
    assert _must(a, "ls-files", "--", gone) == "" and _kept(a) == [], out


_DAY = "agents/alpha/journal/2026/10/2026-10-27.md"


def _journal_tree(tmp_path: Path, cache: bytes):
    """A journal day a peer rewrote one section of, and a cache copy of it: (origin, a)."""
    origin, a, b = _clone_pair(tmp_path)
    _must(a, "config", "core.autocrlf", "false")    # LF writes, LF checkouts (as in _recovery_dirty_fixture)
    with open(a / ".git" / "info" / "attributes", "a", encoding="utf-8", newline="\n") as f:
        f.write("agents/*/journal/**/*.md merge=ayoai-journal-md\n")
    _must(a, "config", "merge.ayoai-journal-md.driver",
          f"bash {CORE_SCRIPTS.as_posix()}/git-merge-journal-md.sh %O %A %B %P")
    _seed_and_sync(a, b, {_DAY: "# d\n\n## 09:00 - G\n\nbase\n"})
    _commit_file(b, _DAY, "# d\n\n## 09:00 - G\n\ntheirs\n", "B: its version of the section")
    _must(b, "push", "-q", "origin", "main")
    (a / _DAY).write_bytes(cache)
    return origin, a


def test_ff_only_noloop_a_journal_section_both_sides_wrote_waits_for_a_person(tmp_path):
    """A conflict the real journal driver reports, not a stub's: the cache and a peer wrote
    the same section differently. The incoming bytes stand and the cache's copy is kept."""
    origin, a = _journal_tree(tmp_path, b"# d\n\n## 09:00 - G\n\nours\n")
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert f"would not merge with the cache's copy of 1 of the 1 modified agents/* file(s) the range touches: {_DAY}." in out, out
    assert (a / _DAY).read_bytes() == b"# d\n\n## 09:00 - G\n\ntheirs\n" and _porcelain(a) == "", out
    kept = _kept(a)
    assert len(kept) == 1 and (kept[0] / "0").read_bytes() == b"# d\n\n## 09:00 - G\n\nours\n", out
    assert "ayoai-journal-md rc=1" in (kept[0] / "CONFLICTS").read_text(encoding="utf-8"), out
    # CONTROL: a copy that wrote a different section of the same day merges, and both stay.
    (tmp_path / "ok").mkdir()
    origin2, a2 = _journal_tree(tmp_path / "ok", b"# d\n\n## 08:00 - H\n\nmine\n")
    r2 = _ff(a2, "--strict", env_extra=_noloop(tmp_path))
    assert r2.returncode == 0, r2.stdout + r2.stderr
    merged = (a2 / _DAY).read_text(encoding="utf-8")
    assert "mine" in merged and "theirs" in merged and "<<<<<<<" not in merged, merged
    assert _kept(a2) == []


# --------------------------------------------------------------------------- #
# : untrack-ahead of a path UPSTREAM deleted AND ignores
# --------------------------------------------------------------------------- #
_SPOOL = "agents/alpha/stats.spool"


def _upstream_untracks_spool(b: Path, *, ignore: bool) -> None:
    """B deletes the spool at origin — with an ignore rule for it when `ignore`
    (the g-306-523 shape: `git rm` plus a .gitignore line in one change)."""
    _must(b, "rm", "-q", "--", _SPOOL)
    if ignore:
        (b / ".gitignore").write_text("**/stats.spool\n", encoding="utf-8", newline="\n")
        _must(b, "add", ".gitignore")
    _must(b, "commit", "-q", "-m", "B: untrack the spool")
    _must(b, "push", "-q", "origin", "main")


def _untracked_and_ignored(a: Path, rel: str) -> bool:
    return (rel not in _must(a, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
            and _git(a, "ls-files", "--error-unmatch", "--", rel).returncode != 0
            and _git(a, "check-ignore", "-q", "--", rel).returncode == 0)


def test_untrack_ahead_clears_the_modify_delete_wedge(tmp_path):
    """Outcome 1, on the shape that wedged cc-10 (and zc-11, zc-05): this box
    committed spool churn after the merge base, origin untracked+ignored the
    spool, and a dirty SELF ledger makes git refuse the first merge — so the
    churn self-heal runs before the retry. That is the path where an untracked
    spool NOT in info/exclude gets re-staged by the self-heal (it commits every
    untracked self-namespace file) and the modify/delete conflict comes back.
    Pre-fix this aborts as a MERGE CONFLICT on every run, forever."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "s1\n",
                          "agents/alpha/health.jsonl": "h1\nh2\nh3\nh4\nh5\n"})
    _upstream_untracks_spool(b, ignore=True)
    _commit_file(b, "agents/alpha/health.jsonl", "h1-from-b\nh2\nh3\nh4\nh5\n",
                 "B: advance alpha health")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, _SPOOL, "s1\ns2-local\n", "A: spool churn")
    (a / "agents/alpha/health.jsonl").write_text("h1\nh2\nh3\nh4\nh5-local\n",
                                                 encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert "committing 1 SELF-namespace file(s) pre-merge" in r.stderr, r.stderr
    assert "MERGE CONFLICT" not in r.stderr, r.stderr
    assert "push OK" in r.stderr, r.stderr
    # this box's bytes survive on disk, untracked and ignored
    assert (a / _SPOOL).read_text(encoding="utf-8") == "s1\ns2-local\n"
    assert _untracked_and_ignored(a, _SPOOL)
    _must(a, "fetch", "-q", "origin", "main")
    counts = _must(a, "rev-list", "--left-right", "--count", "origin/main...main")
    assert counts.split() == ["0", "0"], f"not converged: {counts}"
    health = (a / "agents/alpha/health.jsonl").read_text(encoding="utf-8")
    assert "h1-from-b" in health and "h5-local" in health
    assert _must(a, "status", "--porcelain") == ""


def test_untrack_ahead_leaves_a_deleted_but_not_ignored_path_conflicting(tmp_path):
    """Outcome 2, the negative control: origin deleted the path but did NOT
    ignore it, so nothing declared it machine-local. That stays a true content
    conflict — aborted cleanly, nothing untracked, the local commit intact."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "s1\n"})
    _upstream_untracks_spool(b, ignore=False)
    _commit_file(a, _SPOOL, "s1\ns2-local\n", "A: spool churn")
    a_tip = _tip(a)

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 1, r.stderr
    assert "MERGE CONFLICT" in r.stderr, r.stderr
    assert "untrack-ahead" not in r.stderr, r.stderr
    assert not (a / ".git" / "MERGE_HEAD").exists()
    assert _tip(a) == a_tip
    assert _must(a, "show", f"HEAD:{_SPOOL}") == "s1\ns2-local"


def test_untrack_ahead_keeps_a_clean_copy_on_disk(tmp_path):
    """Outcome 3: this box never touched the spool since the merge base, so the
    integrate is a plain fast-forward that pre-fix DELETES the file from disk
    before it drained (zc-07 lost a 25-line spool at 08:27:14Z, rb-12266)."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "undrained-line\n"})
    _upstream_untracks_spool(b, ignore=True)

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained-line\n"
    assert _untracked_and_ignored(a, _SPOOL)


def test_untrack_ahead_runs_in_the_loops_msys_env(tmp_path):
    """: outcome 3 in the loop's own call shape. iteration-close.sh
    sources _platform.sh, which on Git Bash exports MSYS_NO_PATHCONV=1 and puts
    --repo in C:/ form. Under that variable mktemp's /tmp/... path reached
    git.exe unconverted: git built the scratch repo under C:/tmp while bash
    wrote the upstream .gitignore copies into %TEMP%, so nothing matched and
    the fast-forward removed the undrained spool. Off Windows the variable is
    inert and this is outcome 3 again."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "undrained-line\n"})
    _upstream_untracks_spool(b, ignore=True)

    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", a.as_posix(), *_default_flags("--strict")],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "MIND_AGENT": "alpha", "MSYS_NO_PATHCONV": "1"},
    )
    assert r.returncode == 0, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained-line\n"
    assert _untracked_and_ignored(a, _SPOOL)


# ---------------------------------------------------------------------------
# : the loop's MSYS_NO_PATHCONV=1 reaches every native program the
# script calls, not only the one the test above pins. The script spelled its
# own directory and the repo path as `cd && pwd` gives them, /c/..., so under
# the variable git.exe and python.exe got paths they cannot open:
#  - a /c/... repo path read as "not a git repo" and nothing was pushed;
#  - every python3 "$SCRIPT_DIR/x.py" check failed "can't open file" and never
#    ran (the tree-index gate runs before EVERY push, so a plain push shows it);
#  - the semantic comparator's two mktemp inputs reached python as /tmp/...;
#    with only the directory fixed it opened neither and answered
#    `unparseable`, a defer claiming a content difference nobody measured.
# Off Windows the variable is inert and these are plain end-to-end pushes.
# ---------------------------------------------------------------------------

def _run_push_msys(repo_arg: str, *flags: str) -> subprocess.CompletedProcess:
    """The loop's call: --repo as given, the variable set, MIND_AGENT=alpha."""
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", repo_arg, *flags],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "MIND_AGENT": "alpha", "MSYS_NO_PATHCONV": "1"},
    )


@pytest.mark.parametrize("spelling", ["native", "msys"])
def test_a_push_runs_its_checks_in_the_loops_msys_env(tmp_path, spelling):
    """`native` is iteration-close.sh's call (C:/ form); `msys` is the /c/ form
    a call with no --repo reads from _paths.sh."""
    from test_msys_no_pathconv_inherited import _msys_spelling

    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "f1.txt", "one\n", "A: f1")
    repo = a.as_posix() if spelling == "native" else _msys_spelling(a)

    r = _run_push_msys(repo, *_default_flags("--strict"))
    assert "not a git repo: " not in r.stderr, r.stderr
    assert "can't open file" not in r.stderr, r.stderr
    assert "parse check could not run" not in r.stderr, r.stderr
    assert r.returncode == 0, r.stderr
    assert "push OK" in r.stderr, r.stderr
    assert _must(a, "rev-parse", "origin/main") == _tip(a)


def test_the_semantic_comparator_runs_in_the_loops_msys_env(tmp_path):
    """The serialization-only clear ( outcome 2) in the loop's call:
    only key order differs, so a comparator that READ both sides clears it."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/bravo/aspirations.jsonl": CANON})
    _commit_file(b, "agents/bravo/aspirations.jsonl",
                 '{"id":"e9","kind":"note","n":9}\n', "B: bravo asp v2")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "core/scripts/dur11665.sh", "echo dur\n", "A: framework work")
    (a / "agents/bravo/aspirations.jsonl").write_text(
        REORDERED, encoding="utf-8", newline="\n")

    r = _run_push_msys(a.as_posix(), *_default_flags("--strict"))
    assert "comparator UNAVAILABLE" not in r.stderr, r.stderr
    assert "differs in CONTENT" not in r.stderr, r.stderr
    assert r.returncode == 0, f"serialization-only must clear: {r.stderr}"
    assert "self-heal: clearing" in r.stderr, r.stderr
    assert "push OK" in r.stderr, r.stderr


def test_untrack_ahead_refuses_over_a_staged_index(tmp_path):
    """guard-741: a staged entry may be a concurrent agent's work, and the
    untrack commit is a plain `git commit` (a pathspec commit would re-add the
    file), so it must not run over a non-empty index. It logs and steps aside;
    the spool stays tracked and the merge behaves exactly as before."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "s1\n"})
    _upstream_untracks_spool(b, ignore=True)
    (a / "partner-staged.txt").write_text("partner\n", encoding="utf-8", newline="\n")
    _must(a, "add", "partner-staged.txt")
    a_tip = _tip(a)

    r = _run_push_env(a, "alpha", *_default_flags())
    assert "index already holds staged entries" in r.stderr, r.stderr
    assert "untrack-ahead: untracked" not in r.stderr, r.stderr
    excl = a / ".git" / "info" / "exclude"
    assert "stats.spool" not in (excl.read_text(encoding="utf-8") if excl.exists() else "")
    assert "untrack-ahead" not in _must(a, "log", "--format=%s", f"{a_tip}..HEAD")
    assert "partner-staged.txt" in _must(a, "diff", "--cached", "--name-only")


def test_untrack_ahead_leaves_a_path_upstream_renamed_to_the_merge(tmp_path):
    """A path UPSTREAM renamed is not a deletion, even when upstream also ignores
    the old name: the merge carries this box's change along the rename. Untracking
    the old name first turns that clean merge into a rename/delete conflict, and
    because HEAD then no longer tracks the path, every later run meets the same
    conflict with nothing left to untrack: a new permanent wedge."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "s1\n"})
    _must(b, "mv", _SPOOL, "agents/alpha/stats.jsonl")
    (b / ".gitignore").write_text("**/stats.spool\n", encoding="utf-8", newline="\n")
    _must(b, "add", ".gitignore")
    _must(b, "commit", "-q", "-m", "B: rename the spool, ignore the old name")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, _SPOOL, "s1\ns2-local\n", "A: spool churn")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert "untrack-ahead" not in r.stderr, r.stderr
    assert "MERGE CONFLICT" not in r.stderr, r.stderr
    assert (a / "agents/alpha/stats.jsonl").read_text(encoding="utf-8") == "s1\ns2-local\n"


def test_untrack_ahead_also_guards_the_push_race_recovery_merge(tmp_path):
    """Under a throttled fetch the integrate step compares against a stale ref and
    skips its merge, so the push-race recovery merge is the FIRST merge to see
    upstream's commits. It must keep a clean copy on disk too, or outcome 3's
    loss survives on every pushing box whose fetch was throttled."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "undrained-line\n"})
    _must(a, "fetch", "origin", "main")  # fresh FETCH_HEAD: the 60-min throttle skips the pre-push fetch
    _upstream_untracks_spool(b, ignore=True)
    _commit_file(a, "from_a.txt", "a\n", "A: change")

    r = _run_push_env(a, "alpha", "--min-commits", "1", "--fetch-interval-min", "60",
                      "--strict")
    assert r.returncode == 0, r.stderr
    assert "fetch throttled" in r.stderr, r.stderr
    assert "push-race recovery OK" in r.stderr, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained-line\n"
    assert _untracked_and_ignored(a, _SPOOL)


def test_untrack_ahead_keeps_an_untracked_upstream_ignored_file_out_of_the_self_heal(tmp_path):
    """The shape cc-10 was in: upstream ignores the spool, this box holds it
    UNTRACKED, and a dirty self ledger makes git refuse the first merge. The churn
    self-heal lists untracked files by the LOCAL rules, which lack upstream's until
    the merge lands them, so pre-fix it committed the spool and pushed it back to
    origin: the very file upstream untracked (cc-10 re-added one twice in a morning)."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"agents/alpha/health.jsonl": "h1\nh2\nh3\nh4\nh5\n"})
    (b / ".gitignore").write_text("**/stats.spool\n", encoding="utf-8", newline="\n")
    _must(b, "add", ".gitignore")
    _must(b, "commit", "-q", "-m", "B: ignore the spool")
    _commit_file(b, "agents/alpha/health.jsonl", "h1-from-b\nh2\nh3\nh4\nh5\n",
                 "B: advance alpha health")
    _must(b, "push", "-q", "origin", "main")
    (a / _SPOOL).write_text("undrained\n", encoding="utf-8", newline="\n")
    (a / "agents/alpha/health.jsonl").write_text("h1\nh2\nh3\nh4\nh5-local\n",
                                                 encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert f"untrack-ahead: excluded (untracked, kept on disk): {_SPOOL}" in r.stderr, r.stderr
    assert "committing 1 SELF-namespace file(s) pre-merge" in r.stderr, r.stderr
    assert "push OK" in r.stderr, r.stderr
    assert _SPOOL not in _must(a, "ls-tree", "-r", "--name-only", "origin/main").splitlines()
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained\n"
    assert _untracked_and_ignored(a, _SPOOL)


# --------------------------------------------------------------------------- #
# : the untrack-ahead exclusion is a bridge, not a standing rule
# --------------------------------------------------------------------------- #
def _exclude_lines(a: Path) -> list:
    p = a / ".git" / "info" / "exclude"
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def test_untrack_ahead_exclusion_is_pruned_once_the_merge_lands_the_rule(tmp_path):
    """Outcome 1. untrack-ahead bridges the window until upstream's ignore rule is
    in HEAD with an info/exclude line (g-306-536). The line never expired, so it
    outlived the rule it stood in for: pre-fix it is still there after the run that
    landed the rule. Now that run takes it down, and the committed .gitignore alone
    ignores the path."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "undrained-line\n"})
    _upstream_untracks_spool(b, ignore=True)

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{_SPOOL}") in r.stderr, r.stderr  # the bridge was built ...
    assert f"/{_SPOOL}" not in _exclude_lines(a), _exclude_lines(a)  # ... and taken down
    assert ("pruned from info/exclude (HEAD's .gitignore now ignores it): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained-line\n"
    assert _untracked_and_ignored(a, _SPOOL)  # by the committed rule alone now


def test_untrack_ahead_a_later_retrack_does_not_replace_the_local_copy(tmp_path):
    """Outcome 2, the shape the permanent line turned into silent loss. Upstream
    untracks and ignores the spool, later DROPS the rule (the path is plainly
    untracked again), then re-adds it as tracked. git refuses to overwrite a path
    nothing ignores but treats an info/exclude line as expendable (measured on
    2.43.0): pre-fix the line hid the undrained bytes through all three upstream
    commits and the third merge replaced them with rc=0. Now the line is gone
    before the rule is, so that merge is a loud conflict and the bytes survive."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "s1\n"})
    _upstream_untracks_spool(b, ignore=True)
    r1 = _run_push_env(a, "alpha", *_default_flags("--strict"))  # lands the rule
    assert r1.returncode == 0, r1.stderr
    local = "s1\nundrained-after-the-merge\n"
    (a / _SPOOL).write_text(local, encoding="utf-8", newline="\n")  # the box keeps writing
    _must(b, "pull", "-q", "origin", "main")  # B picks up A's merge before building on it
    (b / ".gitignore").write_text("", encoding="utf-8", newline="\n")  # upstream drops the rule
    _must(b, "add", ".gitignore")
    _must(b, "commit", "-q", "-m", "B: drop the spool rule")
    _must(b, "push", "-q", "origin", "main")
    r2 = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r2.returncode == 0, r2.stderr
    assert (a / _SPOOL).read_text(encoding="utf-8") == local
    _commit_file(b, _SPOOL, "upstream-retracked\n", "B: track the spool again")
    _must(b, "push", "-q", "origin", "main")

    r3 = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r3.returncode == 1, r3.stderr
    assert "MERGE CONFLICT" in r3.stderr, r3.stderr
    assert (a / _SPOOL).read_text(encoding="utf-8") == local  # not replaced by upstream's
    assert _must(a, "show", f"HEAD:{_SPOOL}") == local.strip()  # and committed, so not lost
    assert not (a / ".git" / "MERGE_HEAD").exists()


def test_untrack_ahead_prunes_only_the_redundant_exclude_lines(tmp_path):
    """Boxes that ran the  version already carry the permanent line: its
    merge landed the rule long ago and the line stayed. The next run clears it, and
    nothing else. A comment, a glob and an anchored path no committed rule covers
    are not this mechanism's, and are left byte for byte and in order."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "s1\n"})
    _upstream_untracks_spool(b, ignore=True)
    _must(a, "pull", "-q", "origin", "main")  # the rule lands by a plain pull
    (a / _SPOOL).parent.mkdir(parents=True, exist_ok=True)  # the pull removed the emptied dir
    (a / _SPOOL).write_text("undrained\n", encoding="utf-8", newline="\n")
    excl = a / ".git" / "info" / "exclude"
    keep = ["# kept by hand", "*.local-glob", "/not-covered-by-any-rule.txt"]
    excl.write_text(excl.read_text(encoding="utf-8") + f"/{_SPOOL}\n" + "\n".join(keep) + "\n",
                    encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert ("pruned from info/exclude (HEAD's .gitignore now ignores it): "
            f"{_SPOOL}") in r.stderr, r.stderr
    after = _exclude_lines(a)
    assert f"/{_SPOOL}" not in after, after
    assert [ln for ln in after if ln in keep] == keep, after
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained\n"
    assert _untracked_and_ignored(a, _SPOOL)


def test_untrack_ahead_prunes_after_the_push_race_recovery_merge(tmp_path):
    """The recovery merge never reaches the integrate step's own pruning, so it
    prunes for itself: pre-fix the line it wrote stays after the push lands."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "undrained-line\n"})
    _must(a, "fetch", "origin", "main")  # fresh FETCH_HEAD: the 60-min throttle skips the pre-push fetch
    _upstream_untracks_spool(b, ignore=True)
    _commit_file(a, "from_a.txt", "a\n", "A: change")

    r = _run_push_env(a, "alpha", "--min-commits", "1", "--fetch-interval-min", "60",
                      "--strict")
    assert r.returncode == 0, r.stderr
    assert "push-race recovery OK" in r.stderr, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert f"/{_SPOOL}" not in _exclude_lines(a), _exclude_lines(a)
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained-line\n"
    assert _untracked_and_ignored(a, _SPOOL)


def test_untrack_ahead_prunes_a_line_written_for_a_path_with_glob_characters(tmp_path):
    """The pruner reads back what _ip_exclude_locally wrote. A name with glob
    characters is written backslash-escaped, so it must be matched by its LITERAL
    name, or the line it wrote would never be pruned. Pins the two halves together."""
    odd = "agents/alpha/stats [1].spool"
    origin, a, b = _clone_pair(tmp_path)
    (a / odd).parent.mkdir(parents=True, exist_ok=True)
    (a / odd).write_text("undrained-line\n", encoding="utf-8", newline="\n")
    _must(a, "--literal-pathspecs", "add", odd)
    _must(a, "commit", "-q", "-m", "seed the odd spool")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _must(b, "--literal-pathspecs", "rm", "-q", "--", odd)
    (b / ".gitignore").write_text("**/stats*.spool\n", encoding="utf-8", newline="\n")
    _must(b, "add", ".gitignore")
    _must(b, "commit", "-q", "-m", "B: untrack the odd spool")
    _must(b, "push", "-q", "origin", "main")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{odd}") in r.stderr, r.stderr
    assert ("pruned from info/exclude (HEAD's .gitignore now ignores it): "
            f"{odd}") in r.stderr, r.stderr
    assert not [ln for ln in _exclude_lines(a) if "stats" in ln], _exclude_lines(a)
    assert (a / odd).read_text(encoding="utf-8") == "undrained-line\n"


def test_untrack_ahead_prunes_on_a_no_push_run(tmp_path):
    """A worker box never runs the full push: its loop calls `iteration-push.sh
    --no-push` at the top of every cycle and `--push-worker-ref` after a unit. That
    is the run that lands upstream's rule there, so it must prune too. The prune
    sits before the --no-push exit; pre-fix, and with the prune moved below that
    exit, the line stays on the one kind of box that writes these lines."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {_SPOOL: "undrained-line\n"})
    _upstream_untracks_spool(b, ignore=True)

    r = _run_push_env(a, "alpha", "--no-push", "--fetch-interval-min", "0")
    assert r.returncode == 0, r.stderr
    assert "--no-push: fetch+integrate complete, skipping push decision" in r.stderr, r.stderr
    assert ("untrack-ahead: untracked (kept on disk, now in info/exclude): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert f"/{_SPOOL}" not in _exclude_lines(a), _exclude_lines(a)
    assert ("pruned from info/exclude (HEAD's .gitignore now ignores it): "
            f"{_SPOOL}") in r.stderr, r.stderr
    assert (a / _SPOOL).read_text(encoding="utf-8") == "undrained-line\n"
    assert _untracked_and_ignored(a, _SPOOL)


# --------------------------------------------------------------------------- #
# : an IGNORED local file the merge would replace is copied aside first
# --------------------------------------------------------------------------- #
# git merges with --overwrite-ignore, so when upstream newly TRACKS a path this box holds
# as an untracked file its rules cover, the merge replaces the file with rc 0 and no
# message (a path NO rule covers is refused instead). Measured on git 2.43.0: a path in
# info/exclude (s2), a path a committed rule covers that upstream adds with `add -f` (s3),
# and a rule upstream drops in the SAME commit that tracks the path (s4), through both
# merge shapes the integrate uses (ff = A only behind; tree = A has a local commit too).
# Every case runs a CONTROL first: plain git, on a copy of A's tree, replaces the file.
_SET = "cache/session.spool"  # outside agents/, so no self-heal lane looks at it
_MINE = "bytes-the-box-wrote\n"
_THEIRS = "bytes-upstream-tracks\n"
_SETASIDE_LOG = "set-aside (g-306-581)"


def _track_forced(b: Path, rel: str, content: str, msg: str, *also: str) -> None:
    """B tracks `rel` (add -f: its own rules may cover it) plus any `also` paths in ONE commit."""
    p = b / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _must(b, "add", "-f", "--", f":(literal){rel}", *also)
    _must(b, "commit", "-q", "-m", msg)
    _must(b, "push", "-q", "origin", "main")


def _ignored_then_tracked(tmp_path: Path, shape: str, merge: str, *, rel: str = _SET,
                          mine=_MINE, theirs: str = _THEIRS, seed_extra: dict = None,
                          track: bool = True):
    """A holds `rel` as an untracked file, then B tracks it. shape: s1 = nothing ignores it
    (git refuses), s2 = A's info/exclude, s3 = a committed rule that stays, s4 = a committed
    rule B drops in the commit that tracks the path. merge: ff | tree. `mine` None = absent.
    `track` False leaves B's commit to the test."""
    origin, a, b = _clone_pair(tmp_path)
    seed = {"keep.txt": "k\n", **(seed_extra or {})}
    if shape in ("s3", "s4"):
        seed[".gitignore"] = "cache/*.spool\n"
    _seed_and_sync(a, b, seed)
    if shape == "s2":
        with open(a / ".git" / "info" / "exclude", "a", encoding="utf-8", newline="\n") as f:
            f.write(f"/{rel}\n")
    if track:
        also = ()
        if shape == "s4":
            (b / ".gitignore").write_text("", encoding="utf-8", newline="\n")
            also = (".gitignore",)
        _track_forced(b, rel, theirs, "B: track the spool", *also)
    if mine is not None:
        (a / rel).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(mine, bytes):
            (a / rel).write_bytes(mine)
        else:
            (a / rel).write_text(mine, encoding="utf-8", newline="\n")
    if merge == "tree":
        _commit_file(a, "local.txt", "l\n", "A: a local commit")
    return origin, a, b


def _git_alone_replaces(a: Path, tmp_path: Path, merge: str, rel: str, theirs: str) -> None:
    """CONTROL: on a COPY of A's tree, the merge the integrate would run replaces the
    ignored file with rc 0. Without this a green test could just mean this git refuses."""
    ctl = tmp_path / "control"
    shutil.copytree(a, ctl)
    _must(ctl, "fetch", "-q", "origin")
    if merge == "tree":  # the script's second shape: merge-tree off the worktree, then --ff-only
        mt = _git(ctl, "merge-tree", "--write-tree", "HEAD", "origin/main")
        if mt.returncode != 0:
            pytest.skip("this git lacks merge-tree --write-tree, so the integrate never takes this shape")
        tree = mt.stdout.splitlines()[0]
        commit = _must(ctl, "commit-tree", tree, "-p", "HEAD", "-p", "origin/main", "-m", "m")
        r = _git(ctl, "merge", "--ff-only", commit)
    else:
        r = _git(ctl, "merge", "--ff-only", "origin/main")
    assert r.returncode == 0, r.stderr
    assert (ctl / rel).read_text(encoding="utf-8") == theirs, "plain git no longer replaces it"
    assert "overwritten" not in (r.stdout + r.stderr), "plain git said something"


def _setaside(repo: Path) -> list:
    root = repo / ".git" / "iteration-push-setaside"
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file() or p.is_symlink())


def _loop_integrate(a: Path) -> subprocess.CompletedProcess:
    return _run_push_env(a, "alpha", *_default_flags("--strict", "--no-push"))


def _posix(text: str) -> str:
    return text.replace("\\", "/")


@pytest.mark.parametrize("merge", ["ff", "tree"])
@pytest.mark.parametrize("shape", ["s2", "s3", "s4"])
def test_setaside_keeps_the_bytes_git_would_replace_silently(tmp_path, shape, merge):
    """Outcome 1. The merge still lands (no wedge) and the box's bytes survive in a copy
    under .git, named by one loud log line, through both merge shapes."""
    origin, a, b = _ignored_then_tracked(tmp_path, shape, merge)
    oid = _must(a, "hash-object", "--no-filters", "--", _SET)
    _git_alone_replaces(a, tmp_path, merge, _SET, _THEIRS)

    r = _loop_integrate(a)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert _git(a, "merge-base", "--is-ancestor", _origin_tip(origin), "HEAD").returncode == 0, out
    assert (a / _SET).read_text(encoding="utf-8") == _THEIRS, out  # the merge landed
    assert _setaside(a) == [a / ".git" / "iteration-push-setaside" / oid / _SET], out
    assert _setaside(a)[0].read_text(encoding="utf-8") == _MINE
    assert f"{_SETASIDE_LOG}: {_SET} is ignored here but origin/main newly tracks it" in out, out
    assert f".git/iteration-push-setaside/{oid}/{_SET}" in _posix(out), out
    assert _posix(out).count(_SETASIDE_LOG) == 1, out


@pytest.mark.parametrize("local", ["same", "absent"])
def test_setaside_copies_nothing_when_no_bytes_are_at_risk(tmp_path, local):
    """Outcome 2, the negative controls: bytes identical to upstream's blob, and a path
    absent here, lose nothing, so they leave no copy and no new log line."""
    mine = _THEIRS if local == "same" else None
    origin, a, b = _ignored_then_tracked(tmp_path, "s3", "ff", mine=mine)

    r = _loop_integrate(a)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert (a / _SET).read_text(encoding="utf-8") == _THEIRS, out
    assert _setaside(a) == [] and not (a / ".git" / "iteration-push-setaside").exists(), out
    assert _SETASIDE_LOG not in out, out


def test_setaside_leaves_a_path_no_rule_covers_to_git_which_refuses(tmp_path):
    """The shape that was already loud: nothing ignores the path, so git REFUSES the merge
    and the file stays where it is. No copy, no set-aside line (the copy is for the
    silent shapes), and the refusal is still the one that is logged."""
    origin, a, b = _ignored_then_tracked(tmp_path, "s1", "ff")

    r = _loop_integrate(a)
    out = r.stdout + r.stderr
    assert "untracked working tree files would be overwritten" in out, out
    assert (a / _SET).read_text(encoding="utf-8") == _MINE
    assert _setaside(a) == [] and _SETASIDE_LOG not in out, out


def test_setaside_sees_a_path_upstream_added_by_rename(tmp_path):
    """git pairs a delete with an add into a RENAME unless told not to, and a rename's
    destination is then no longer an "added" path: without --no-renames the helper never
    looks at it and the ignored file is replaced silently."""
    origin, a, b = _ignored_then_tracked(tmp_path, "s3", "ff", track=False,
                                         seed_extra={"moved.txt": _THEIRS})
    (b / "cache").mkdir(exist_ok=True)
    _must(b, "mv", "moved.txt", _SET)
    _must(b, "commit", "-q", "-m", "B: move the file into the ignored directory")
    _must(b, "push", "-q", "origin", "main")
    _must(a, "fetch", "-q", "origin")
    assert "R100" in _must(a, "diff", "--name-status", "HEAD", "origin/main")  # a rename, not an add
    oid = _must(a, "hash-object", "--no-filters", "--", _SET)
    _git_alone_replaces(a, tmp_path, "ff", _SET, _THEIRS)

    r = _loop_integrate(a)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert (a / _SET).read_text(encoding="utf-8") == _THEIRS and not (a / "moved.txt").exists(), out
    assert _setaside(a) == [a / ".git" / "iteration-push-setaside" / oid / _SET], out
    assert _setaside(a)[0].read_text(encoding="utf-8") == _MINE


def test_setaside_measures_newly_tracked_from_the_merge_base_not_from_head(tmp_path):
    """This box's own commit untracked a path (the file kept here, ignored) that upstream
    has tracked all along and never touched. The merge leaves it deleted, so nothing is
    replaced: no copy and no log line, though HEAD lacks a path upstream has."""
    origin, a, b = _clone_pair(tmp_path)
    _seed_and_sync(a, b, {"data/x.cfg": "shared\n", "keep.txt": "k\n"})
    _must(a, "rm", "-q", "--cached", "--", "data/x.cfg")
    _must(a, "commit", "-q", "-m", "A: untrack x.cfg, keep the file")
    with open(a / ".git" / "info" / "exclude", "a", encoding="utf-8", newline="\n") as f:
        f.write("/data/x.cfg\n")
    (a / "data" / "x.cfg").write_text("box-edit\n", encoding="utf-8", newline="\n")
    _commit_file(b, "up.txt", "up\n", "B: an unrelated commit")
    _must(b, "push", "-q", "origin", "main")

    r = _loop_integrate(a)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert (a / "up.txt").exists(), out  # the merge landed
    assert (a / "data" / "x.cfg").read_text(encoding="utf-8") == "box-edit\n", out
    assert _setaside(a) == [] and _SETASIDE_LOG not in out, out


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks and * in a file name")
def test_setaside_keeps_a_symlink_as_a_symlink_and_a_path_with_glob_characters(tmp_path):
    """The copy keeps what the box had: a symlink stays a symlink (its target text is the
    bytes), and a path with spaces and glob characters is matched literally."""
    odd = "cache/odd name [1]*.spool"
    origin, a, b = _ignored_then_tracked(tmp_path, "s3", "ff", rel=odd, mine=None)
    (a / odd).parent.mkdir(parents=True, exist_ok=True)  # mine=None: the builder made no cache/
    (a / odd).symlink_to("target-elsewhere")
    sym_oid = subprocess.run(["git", "-C", str(a), "hash-object", "--stdin"], input="target-elsewhere",
                             capture_output=True, text=True, check=True).stdout.strip()

    r = _loop_integrate(a)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert not (a / odd).is_symlink() and (a / odd).read_text(encoding="utf-8") == _THEIRS, out
    copy = a / ".git" / "iteration-push-setaside" / sym_oid / odd
    assert copy.is_symlink() and os.readlink(copy) == "target-elsewhere", out
    assert f"{_SETASIDE_LOG}: {odd} is ignored here" in out, out


def test_setaside_copies_once_while_a_merge_keeps_failing(tmp_path):
    """A merge that fails every cycle (a true conflict here) runs the helper every cycle.
    The copy is content-addressed, so the second run adds neither a copy nor a log line,
    and the file stays where it is because the merge never landed."""
    origin, a, b = _ignored_then_tracked(tmp_path, "s3", "ff")
    _commit_file(b, "keep.txt", "k-from-b\n", "B: edits keep.txt")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "keep.txt", "k-from-a\n", "A: edits keep.txt too")

    r1 = _loop_integrate(a)
    out1 = r1.stdout + r1.stderr
    assert "MERGE CONFLICT" in out1, out1
    assert len(_setaside(a)) == 1 and _posix(out1).count(_SETASIDE_LOG) == 1, out1
    assert (a / _SET).read_text(encoding="utf-8") == _MINE  # the merge never landed

    r2 = _loop_integrate(a)
    out2 = r2.stdout + r2.stderr
    assert "MERGE CONFLICT" in out2, out2
    assert len(_setaside(a)) == 1 and _SETASIDE_LOG not in out2, out2


@pytest.mark.parametrize("how", ["mkdir", "truncated"])
def test_setaside_failing_to_copy_is_loud_and_fails_open(tmp_path, monkeypatch, how):
    """Every helper in this script is fail-soft: a copy that cannot be made, or that does
    not come back byte for byte, is logged by name and leaves NO copy behind, and the merge
    runs as it did before the helper existed."""
    if how == "truncated" and os.name == "nt":
        pytest.skip("the cp shim needs a POSIX shebang")
    origin, a, b = _ignored_then_tracked(tmp_path, "s3", "ff")
    if how == "mkdir":
        (a / ".git" / "iteration-push-setaside").write_text("in the way\n", encoding="utf-8")
    else:  # cp reports success but leaves an empty file: only the raw-hash check can see it
        shim = tmp_path / "shim"
        shim.mkdir()
        (shim / "cp").write_text('#!/usr/bin/env bash\ncommand -p cp "$@" || exit $?\n'
                                 'for last; do :; done\n: > "$last"\n', encoding="utf-8", newline="\n")
        (shim / "cp").chmod(0o755)
        monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")

    r = _loop_integrate(a)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert f"{_SETASIDE_LOG}: could NOT copy {_SET} aside intact" in out, out
    assert (a / _SET).read_text(encoding="utf-8") == _THEIRS, out  # fail-open: the merge ran
    assert _setaside(a) == [], out  # a bad copy is not left to look like a good one


@pytest.mark.parametrize("site", ["clean", "churn-untouched", "churn-touched"])
def test_setaside_covers_the_cron_ticks_fast_forwards_too(tmp_path, site):
    """The tick merges at three sites that never reach _ip_merge_upstream (a gate is only as
    broad as its entry points). Each takes the same copy before it merges."""
    seed_extra = {} if site == "clean" else {_STORE: _BASE}
    origin, a, b = _ignored_then_tracked(tmp_path, "s3", "ff", seed_extra=seed_extra)
    _register_ledger_driver(a)
    oid = _must(a, "hash-object", "--no-filters", "--", _SET)
    _git_alone_replaces(a, tmp_path, "ff", _SET, _THEIRS)
    env = None
    if site != "clean":
        (a / _STORE).write_bytes(_CACHE_BYTES)  # the cache has modified a tracked store file
        env = _noloop(tmp_path)
        if site == "churn-touched":
            _commit_file(b, _STORE, _FROM_B, "B: commits its copy of the store")
            _must(b, "push", "-q", "origin", "main")

    r = _ff(a, "--strict", env_extra=env)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "ff-only tick" in out and "refused" not in out, out
    assert _git(a, "merge-base", "--is-ancestor", _origin_tip(origin), "HEAD").returncode == 0, out
    assert (a / _SET).read_text(encoding="utf-8") == _THEIRS, out
    assert _setaside(a) == [a / ".git" / "iteration-push-setaside" / oid / _SET], out
    assert _setaside(a)[0].read_text(encoding="utf-8") == _MINE
    assert f"{_SETASIDE_LOG}: {_SET} is ignored here but origin/main newly tracks it" in out, out
    if site != "clean":
        assert (a / _STORE).read_bytes() == _CACHE_BYTES  # the churn still comes back byte for byte


# --------------------------------------------------------------------------- #
# store-regression scan: a stale whole-file copy committed over newer rows ()
# --------------------------------------------------------------------------- #
# The integrate step scans every non-merge commit since the LAST scan for the stale-copy
# signature (store_regression_check.py): ids gone from the experience index without landing
# in its archive, archived ids back in the index, raise-only counters rolled backward, a past
# journal day shortened. The directive carries the headline worker-loop Phase -0.3 greps, so
# one predicate covers it beside the merge-wedge lanes. Every positive case has a look-alike
# control, because a scan whose silence is read as "clean" has to be shown able to fire.
_SR_WM = "iteration-push-store-regression-watermark"
_SR_IDS = [f"e{i}" for i in range(1, 7)]


def _sr_paths():
    from _paths import AGENTS_PARENT_DIR  # the constant the scanner builds its watched paths from
    base = f"{AGENTS_PARENT_DIR.strip('/')}/alpha"
    return f"{base}/experience.jsonl", f"{base}/experience-archive.jsonl"


def _sr_jsonl(ids) -> str:
    stats = {"retrieval_count": 0, "times_useful": 0, "times_noise": 0, "times_inferred_useful": 0}
    return "".join(json.dumps({"id": i, "retrieval_stats": stats}) + "\n" for i in ids)


def _sr_seed(tmp_path):
    """A and B share a six-row experience index: (a, b, index path, archive path)."""
    _, a, b = _clone_pair(tmp_path)
    idx, arc = _sr_paths()
    _seed_and_sync(a, b, {idx: _sr_jsonl(_SR_IDS)})
    return a, b, idx, arc


def _sr_loop(a: Path) -> subprocess.CompletedProcess:
    """The worker loop's own call (Phase -0.3): fetch + integrate, never push."""
    return _run_push(a, *_default_flags("--no-push", "--strict"))


def _sr_stale(b: Path, idx: str, keep) -> str:
    """B commits an index holding only `keep`, as a box with a stale copy does at launch."""
    _commit_file(b, idx, _sr_jsonl(keep), "chore: pre-launch store appends")
    _must(b, "push", "-q", "origin", "main")
    return _tip(b)


def test_store_regression_scan_flags_a_stale_overwrite_once(tmp_path):
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    r0 = _sr_loop(a)
    assert r0.returncode == 0, r0.stderr
    assert "STORE REGRESSION" not in r0.stderr, r0.stderr
    assert wm.read_text(encoding="utf-8").strip() == _tip(a), "the base is HEAD as of the first call"

    stale = _sr_stale(b, idx, _SR_IDS[:4])          # e5 and e6 are gone and in no archive
    r1 = _sr_loop(a)
    assert r1.returncode == 0, r1.stderr            # a finding never blocks the cycle
    assert "integrated 1 origin commit" in r1.stderr, r1.stderr
    assert "— ESCALATION REQUIRED (g-" in r1.stderr, r1.stderr
    assert "STORE REGRESSION IN COMMITTED HISTORY" in r1.stderr, r1.stderr
    assert f"FIRE {stale[:12]} {idx} lost=2 " in r1.stderr, r1.stderr
    assert f"parent={_must(b, 'rev-parse', stale + '^')[:12]}" in r1.stderr, r1.stderr
    assert wm.read_text(encoding="utf-8").strip() == stale

    r2 = _sr_loop(a)
    assert r2.returncode == 0, r2.stderr
    assert "ESCALATION REQUIRED" not in r2.stderr, "the base moved past it: once per finding"


def test_store_regression_scan_first_call_still_examines_what_it_integrates(tmp_path):
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    assert not wm.exists(), "premise: no call has run on this clone yet"
    stale = _sr_stale(b, idx, _SR_IDS[:4])
    r = _sr_loop(a)
    assert r.returncode == 0, r.stderr
    assert f"FIRE {stale[:12]} {idx} lost=2 " in r.stderr, r.stderr
    assert wm.read_text(encoding="utf-8").strip() == stale


def test_store_regression_scan_is_quiet_for_an_archive_sweep(tmp_path):
    """The same two-row drop, but both ids LAND in the archive in the same commit: a move."""
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    assert _sr_loop(a).returncode == 0
    (b / idx).write_text(_sr_jsonl(_SR_IDS[:4]), encoding="utf-8", newline="\n")
    (b / arc).write_text(_sr_jsonl(_SR_IDS[4:]), encoding="utf-8", newline="\n")
    _must(b, "add", idx, arc)
    _must(b, "commit", "-q", "-m", "sweep: archive two rows")
    _must(b, "push", "-q", "origin", "main")
    r = _sr_loop(a)
    assert r.returncode == 0, r.stderr
    assert "integrated 1 origin commit" in r.stderr, r.stderr   # premise: it was in the scanned range
    assert "scanned 1 of 1 candidate commit(s)" in r.stderr, r.stderr
    assert "ESCALATION REQUIRED" not in r.stderr and "FIRE " not in r.stderr, r.stderr
    assert wm.read_text(encoding="utf-8").strip() == _tip(a)


@pytest.mark.parametrize("first_call", ["loop", "tick"])
def test_store_regression_scan_sees_commits_the_tick_fast_forwarded(tmp_path, first_call):
    """The cron tick fast-forwards without running the scan, so it cannot consume a finding for
    a reader that cannot act on it: the loop's NEXT call scans watermark..HEAD and prints it,
    once. `tick` is the harder case, where no loop call has yet put a base down."""
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    start = _tip(a)
    if first_call == "loop":
        assert _sr_loop(a).returncode == 0
    stale = _sr_stale(b, idx, _SR_IDS[:4])

    t = _ff(a, "--strict")
    out = t.stdout + t.stderr
    assert t.returncode == 0, out
    assert _tip(a) == stale, out                                    # premise: the tick landed it
    assert "STORE REGRESSION" not in out, out
    assert wm.read_text(encoding="utf-8").strip() == start, "the tick must not move the base"

    r = _sr_loop(a)                                                 # nothing is behind any more
    assert "origin commit(s)" not in r.stderr, r.stderr
    assert "— ESCALATION REQUIRED (g-" in r.stderr and f"FIRE {stale[:12]}" in r.stderr, r.stderr
    assert "ESCALATION REQUIRED" not in _sr_loop(a).stderr


def test_store_regression_scan_leaves_a_tick_driven_integrate_to_the_loop(tmp_path):
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    assert _sr_loop(a).returncode == 0
    start = wm.read_text(encoding="utf-8").strip()
    stale = _sr_stale(b, idx, _SR_IDS[:4])
    _commit_file(a, "local.txt", "l\n", "A: local")      # not a fast-forward: handed to the loop's integrate
    t = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    out = t.stdout + t.stderr
    assert "running the loop's --no-push integrate (g-375-96)" in out, out    # premise
    assert "integrated 1 origin commit(s) into main" in out, out
    assert "STORE REGRESSION" not in out, out
    assert wm.read_text(encoding="utf-8").strip() == start, "the tick-driven integrate must not move the base"
    r = _sr_loop(a)
    assert "— ESCALATION REQUIRED (g-" in r.stderr and f"FIRE {stale[:12]}" in r.stderr, r.stderr


def _sr_wedge(a: Path, b: Path, idx: str, own: str) -> str:
    """The  wedge: origin and A both rewrote base.txt, so A's integrate is a TRUE content
    conflict that no retry clears. A then commits an index on top, as the launcher's pre-launch
    commit does; that commit stays unmerged for as long as the wedge lasts. Returns A's tip."""
    _commit_file(b, "base.txt", "B version\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "A version\n", "A: rewrite base")
    keep = _SR_IDS[:4] if own == "stale" else _SR_IDS + ["e7"]
    _commit_file(a, idx, _sr_jsonl(keep), "chore: pre-launch store appends")
    return _tip(a)


@pytest.mark.parametrize("own", ["stale", "benign"])
def test_store_regression_scan_still_runs_when_the_integrate_conflicts(tmp_path, own):
    """A box whose integrate keeps conflicting is the one that piles up unmerged local commits, and
    the scan reads watermark..HEAD, which needs nothing from the merge. It used to sit below the
    deferral exit, so a wedged box was never scanned and its base file stayed where the first call
    put it. `benign` is the control: the same wedge with an ordinary commit scans, finds nothing and
    moves the base, so a quiet `stale` run could not be a scan that never ran."""
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    assert _sr_loop(a).returncode == 0
    start = wm.read_text(encoding="utf-8").strip()
    tip = _sr_wedge(a, b, idx, own)

    r = _sr_loop(a)
    assert r.returncode == 1, r.stderr                      # --strict surfaces the conflict: the premise
    assert "MERGE CONFLICT" in r.stderr, r.stderr
    assert _tip(a) == tip, "nothing merged, so HEAD is still the box's own commit"
    assert "scanned 1 of 1 candidate commit(s)" in r.stderr, r.stderr
    assert wm.read_text(encoding="utf-8").strip() == tip
    assert tip != start
    if own == "stale":
        assert "— ESCALATION REQUIRED (g-" in r.stderr, r.stderr
        assert f"FIRE {tip[:12]} {idx} lost=2 " in r.stderr, r.stderr
    else:
        assert "FIRE " not in r.stderr and "STORE REGRESSION" not in r.stderr, r.stderr


def test_store_regression_scan_a_conflicted_tick_leaves_the_finding_to_the_loop(tmp_path):
    """On a wedged box the cron tick hits the conflict every cycle. It must not consume the finding
    for a reader that cannot act on it: the loop's own call, which prints the directive, finds it."""
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    assert _sr_loop(a).returncode == 0
    start = wm.read_text(encoding="utf-8").strip()
    tip = _sr_wedge(a, b, idx, "stale")

    t = _ff(a, "--strict", env_extra=_claim_probe(tmp_path, "none", _NONE))
    out = t.stdout + t.stderr
    assert "running the loop's --no-push integrate (g-375-96)" in out, out    # premise: handed off
    assert "MERGE CONFLICT" in out, out                                       # premise: and it conflicted
    assert "STORE REGRESSION" not in out and "FIRE " not in out, out
    assert wm.read_text(encoding="utf-8").strip() == start, "a tick must not move the base"
    r = _sr_loop(a)
    assert "— ESCALATION REQUIRED (g-" in r.stderr and f"FIRE {tip[:12]}" in r.stderr, r.stderr


def test_store_regression_scan_dry_run_neither_seeds_scans_nor_moves_the_base(tmp_path):
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    assert _run_push(a, *_default_flags("--dry-run")).returncode == 0
    assert not wm.exists(), "a dry-run mutates nothing, so it writes no base either"

    assert _sr_loop(a).returncode == 0
    start = wm.read_text(encoding="utf-8").strip()
    stale = _sr_stale(b, idx, _SR_IDS[:4])
    t = _ff(a, "--strict")                          # the tick lands it; the base stays at `start`
    assert t.returncode == 0 and _tip(a) == stale, t.stdout + t.stderr
    # The stale commit is now inside start..HEAD, so a dry-run that scanned would print it AND
    # consume the range; this one must do neither.
    r = _run_push(a, *_default_flags("--dry-run"))
    assert r.returncode == 0, r.stderr
    assert "STORE REGRESSION" not in r.stderr and "FIRE " not in r.stderr, r.stderr
    assert wm.read_text(encoding="utf-8").strip() == start, "a dry-run proves nothing, so it consumes nothing"
    r2 = _sr_loop(a)                                # CONTROL: the real call still finds it
    assert f"FIRE {stale[:12]}" in r2.stderr, r2.stderr


def test_store_regression_scan_failure_is_logged_and_never_blocks_the_cycle(tmp_path):
    a, b, idx, arc = _sr_seed(tmp_path)
    # On Windows which() finds no python3: the repo's .python-shim entries carry no PATHEXT
    # extension. Wrap this interpreter there instead. Git Bash still reaches the stub below,
    # because no python3 sits in the /mingw64/bin:/usr/bin prefix it puts first (guard-4445:
    # an injected PATH dir adds a missing tool, it cannot shadow one) ().
    real = shutil.which("python3") or (Path(sys.executable).as_posix() if os.name == "nt" else None)
    assert real, "no python3 on PATH"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text(
        "#!/usr/bin/env bash\n"
        'case "${1:-}" in\n'
        '  */store_regression_check.py) echo "simulated detector crash" >&2; exit 2;;\n'
        "esac\n"
        f'exec "{real}" "$@"\n', encoding="utf-8", newline="\n")
    (shim / "python3").chmod(0o755)
    stale = _sr_stale(b, idx, _SR_IDS[:4])
    env = {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}
    r = subprocess.run([BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--no-push", "--strict")],
                       capture_output=True, text=True, timeout=120, env=env)
    assert r.returncode == 0, r.stderr
    assert "integrated 1 origin commit" in r.stderr, r.stderr       # the cycle went on
    assert "store-regression: check could not run (rc=2): simulated detector crash" in r.stderr, r.stderr
    assert "skipped, fail-open" in r.stderr and "ESCALATION REQUIRED" not in r.stderr, r.stderr
    # The base stayed where the crashed call started, so the next healthy call still examines the range.
    r2 = _sr_loop(a)
    assert f"FIRE {stale[:12]}" in r2.stderr, r2.stderr


def test_store_regression_scan_reports_an_unexamined_range_not_a_clean_zero(tmp_path):
    a, b, idx, arc = _sr_seed(tmp_path)
    wm = a / ".git" / _SR_WM
    assert _sr_loop(a).returncode == 0
    wm.write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")   # a base this clone never held
    r = _sr_loop(a)
    assert r.returncode == 0, r.stderr
    assert "store-regression: WARN base 0123456789ab does not resolve" in r.stderr, r.stderr
    assert "NOT examined" in r.stderr and "ESCALATION REQUIRED" not in r.stderr, r.stderr
    assert wm.read_text(encoding="utf-8").strip() == _tip(a)


# --------------------------------------------------------------------------- #
# orphan experience .md registration after the integrate ()
# --------------------------------------------------------------------------- #
# The integrate step runs `experience-reconcile.py --post-merge --apply`, which registers the
# orphan experience .md files git delivered since a watermark under .git, on the box that holds
# the agent's live runner claim. WHAT it registers and what gates it is pinned in
# test_experience_reconcile_post_merge.py; these tests pin the CALL: where it sits, what moves its
# base and that it can never block the cycle. A local-backend clone holds no runner claim, so the
# base file is what is observable without a stand-in; the last test puts one in. Every "did not
# move" assertion has a control that does move it (guard-4166).
_ER_WM = "iteration-push-experience-reconcile-watermark"
_ER_ROW = json.dumps({"id": "exp-g-900-00", "type": "goal_execution", "category": "framework-hygiene",
                      "summary": "seed row", "content_path": "agents/alpha/experience/exp-g-900-00.md"}) + "\n"
_ER_MD = ("---\ntype: goal_execution\ncategory: framework-hygiene\ngoal_id: g-900-01\ndate: 2026-10-31\n---\n\n"
          "# A trace a worker Body wrote and could not index\n\nBody.\n")


def _er_env(a: Path, **extra) -> dict:
    """A non-worker Body's environment. The script is silent inside a worker Body (its fork
    working-memory.yaml exists), so a suite run from one would see nothing happen."""
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_SID", "MIND_AGENT", "BODY_WM_PATH")}
    env["STORAGE_BACKEND"] = "local"
    env["MIND_WORLD"], env["MIND_META"] = str(a.parent / "world"), str(a.parent / "meta")  # the script will not import without them
    env.update(extra)
    return env


def _er_loop(a: Path, **env_extra) -> subprocess.CompletedProcess:
    """The loop's own call: fetch + integrate, never push."""
    return subprocess.run([BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--no-push", "--strict")],
                          capture_output=True, text=True, timeout=120, env=_er_env(a, **env_extra))


def _er_shim(tmp_path: Path, arm: str) -> dict:
    """env_extra whose python3 runs the bash `arm` ($REAL = the real interpreter) for
    experience-reconcile.py and passes every other script through untouched."""
    # On Windows which() finds no python3 (see the store-regression crash test above).
    real = shutil.which("python3") or (Path(sys.executable).as_posix() if os.name == "nt" else None)
    assert real, "no python3 on PATH"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text(
        "#!/usr/bin/env bash\n"
        f'REAL="{real}"\n'
        'case "${1:-}" in\n'
        f"  */experience-reconcile.py) {arm};;\n"
        "esac\n"
        'exec "$REAL" "$@"\n', encoding="utf-8", newline="\n")
    (shim / "python3").chmod(0o755)
    return {"PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}


def _er_behind_by_one(tmp_path: Path):
    """A and B share a base; B pushes one more commit, so A's next integrate lands exactly one."""
    _, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    return a, b


def test_experience_reconcile_hook_seeds_after_the_integrate_and_then_follows_head(tmp_path):
    a, b = _er_behind_by_one(tmp_path)
    wm = a / ".git" / _ER_WM
    start = _tip(a)
    assert not wm.exists(), "premise: no call has run on this clone yet"
    r = _er_loop(a)
    assert r.returncode == 0, r.stderr
    assert "integrated 1 origin commit" in r.stderr, r.stderr          # premise: the merge landed
    assert _tip(a) != start
    assert wm.read_text(encoding="utf-8").strip() == _tip(a), "seeded AFTER the merge, at the tip it made"
    assert "experience-reconcile: first run on this clone: watermark seeded at" in r.stderr, r.stderr
    # A base that only ever seeded would pass everything above: the next integrate must move it.
    _commit_file(b, "up2.txt", "up2\n", "B: up2")
    _must(b, "push", "-q", "origin", "main")
    r2 = _er_loop(a)
    assert r2.returncode == 0, r2.stderr
    assert wm.read_text(encoding="utf-8").strip() == _tip(a) != start
    # Quiet = nothing to report. (Not "no line at all": with MIND_AGENT scrubbed, as here, _paths prints
    # its own unset-agent WARN and the step relays whatever the script wrote.)
    assert "new experience .md" not in r2.stderr and "could not run" not in r2.stderr, r2.stderr


def test_experience_reconcile_hook_dry_run_neither_seeds_nor_moves_the_base(tmp_path):
    a, b = _er_behind_by_one(tmp_path)
    wm = a / ".git" / _ER_WM
    r = subprocess.run([BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--dry-run")],
                       capture_output=True, text=True, timeout=120, env=_er_env(a))
    assert r.returncode == 0, r.stderr
    assert "experience-reconcile:" not in r.stderr and not wm.exists(), "a dry-run mutates nothing"
    assert _er_loop(a).returncode == 0                                  # CONTROL: the real call does seed
    assert wm.read_text(encoding="utf-8").strip() == _tip(a)
    start = _tip(a)
    _commit_file(b, "up2.txt", "up2\n", "B: up2")
    _must(b, "push", "-q", "origin", "main")
    r2 = subprocess.run([BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--dry-run")],
                        capture_output=True, text=True, timeout=120, env=_er_env(a))
    assert r2.returncode == 0, r2.stderr
    assert wm.read_text(encoding="utf-8").strip() == start, "a dry-run proves nothing, so it consumes nothing"


@pytest.mark.parametrize("tick", ["fast-forward", "handed-off"])
def test_experience_reconcile_hook_leaves_the_tick_alone_and_the_loop_catches_up(tmp_path, tick):
    """The cron tick lands commits without running the step, so it cannot consume a range for a
    caller that can act on it: the loop's NEXT call examines watermark..HEAD. `handed-off` is the
    tick whose non-fast-forward is passed to the loop's own --no-push integrate."""
    _, a, b = _clone_pair(tmp_path)
    wm = a / ".git" / _ER_WM
    assert _er_loop(a).returncode == 0                                  # puts the base down
    start = wm.read_text(encoding="utf-8").strip()
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")
    env_extra = None
    if tick == "handed-off":
        _commit_file(a, "local.txt", "l\n", "A: local")                 # not a fast-forward
        env_extra = _claim_probe(tmp_path, "none", _NONE)
    t = _ff(a, "--strict", env_extra=env_extra)
    out = t.stdout + t.stderr
    assert t.returncode == 0, out
    assert _tip(a) != start, out                                        # premise: the tick landed something
    if tick == "handed-off":
        assert "running the loop's --no-push integrate (g-375-96)" in out, out
        assert "integrated 1 origin commit(s) into main" in out, out
    assert "experience-reconcile:" not in out, out
    assert wm.read_text(encoding="utf-8").strip() == start, "the tick must not move the base"
    assert _er_loop(a).returncode == 0                                  # CONTROL: the loop's call does
    assert wm.read_text(encoding="utf-8").strip() == _tip(a)


def test_experience_reconcile_hook_still_runs_when_the_integrate_conflicts(tmp_path):
    """The step reads watermark..HEAD and needs nothing from the merge, so a box whose integrate
    keeps conflicting is examined too. The control is the same hook on a clean integrate above."""
    a, b = _er_behind_by_one(tmp_path)
    wm = a / ".git" / _ER_WM
    assert _er_loop(a).returncode == 0
    start = wm.read_text(encoding="utf-8").strip()
    _commit_file(b, "base.txt", "B version\n", "B: rewrite base")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "base.txt", "A version\n", "A: rewrite base")
    tip = _tip(a)
    r = _er_loop(a)
    assert r.returncode == 1, r.stderr                                  # --strict surfaces the conflict: the premise
    assert "MERGE CONFLICT" in r.stderr, r.stderr
    assert _tip(a) == tip != start, "nothing merged, so HEAD is still the box's own commit"
    assert wm.read_text(encoding="utf-8").strip() == tip, "the base followed HEAD although the merge did not land"


def test_experience_reconcile_hook_failure_is_logged_and_never_blocks_the_cycle(tmp_path):
    a, b = _er_behind_by_one(tmp_path)
    wm = a / ".git" / _ER_WM
    assert _er_loop(a).returncode == 0
    start = wm.read_text(encoding="utf-8").strip()
    _commit_file(b, "up2.txt", "up2\n", "B: up2")
    _must(b, "push", "-q", "origin", "main")
    r = _er_loop(a, **_er_shim(tmp_path, 'echo "simulated reconcile crash" >&2; exit 2'))
    assert r.returncode == 0, r.stderr
    assert "integrated 1 origin commit" in r.stderr, r.stderr           # the cycle went on
    assert "experience-reconcile: could not run (rc=2): simulated reconcile crash" in r.stderr, r.stderr
    assert "skipped, fail-open" in r.stderr, r.stderr
    assert wm.read_text(encoding="utf-8").strip() == start, "a crashed pass must not move the base"
    assert _er_loop(a).returncode == 0                                  # CONTROL: the healthy call catches up
    assert wm.read_text(encoding="utf-8").strip() == _tip(a)


# The driver stands in for the two things a hermetic clone cannot supply: the project root the
# script resolves agent dirs against, and a runner claim (the local backend has none).
_ER_DRIVER = """\
import importlib.util, os, sys
from pathlib import Path
script, clone = Path(sys.argv[1]), Path(os.environ["ER_CLONE"])
spec = importlib.util.spec_from_file_location("experience_reconcile", script)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.PROJECT_ROOT = clone
m._agent_dir = lambda name: clone / "agents" / name
m.discover_agents = lambda: ["alpha"]
m.claim_state = ((lambda: ("held", {"alpha"})) if os.environ["ER_CLAIM"] == "held"
                 else (lambda: ("not-held", "test: this box holds no claim")))
m.main(sys.argv[2:])
"""


@pytest.mark.parametrize("claim", ["held", "not-held"])
def test_experience_reconcile_hook_registers_what_the_integrate_delivered(tmp_path, claim):
    """The goal end to end: an orphan experience .md that arrives by git merge is registered in the
    claim-holder's experience.jsonl by the integrate itself, with no manual step. `not-held` is the
    control: the same arrival on a box that holds no claim is left alone and the base still moves."""
    _, a, b = _clone_pair(tmp_path)
    idx, md = "agents/alpha/experience.jsonl", "agents/alpha/experience/exp-g-900-01.md"
    _seed_and_sync(a, b, {idx: _ER_ROW})
    driver = tmp_path / "er_driver.py"
    driver.write_text(_ER_DRIVER, encoding="utf-8", newline="\n")
    env = {**_er_shim(tmp_path, f'exec "$REAL" "{driver.as_posix()}" "$@"'),
           "ER_CLONE": str(a), "ER_CLAIM": claim}
    wm = a / ".git" / _ER_WM
    assert _er_loop(a, **env).returncode == 0                           # seeds the base
    _commit_file(b, md, _ER_MD, "worker Body: trace for g-900-01")
    _must(b, "push", "-q", "origin", "main")

    r = _er_loop(a, **env)
    assert r.returncode == 0, r.stderr
    assert "integrated 1 origin commit" in r.stderr, r.stderr           # premise: git delivered it
    assert (a / md).is_file(), "premise: the .md is on this box"
    rows = [json.loads(ln) for ln in (a / idx).read_text(encoding="utf-8").splitlines() if ln.strip()]
    ids = [x["id"] for x in rows]
    assert ids.count("exp-g-900-00") == 1, "the seed row is untouched"
    assert wm.read_text(encoding="utf-8").strip() == _tip(a), "the pass examined its range, so the base moved"
    if claim == "held":
        assert ids.count("exp-g-900-01") == 1, ids
        row = next(x for x in rows if x["id"] == "exp-g-900-01")
        assert (row["type"], row["goal_id"], row["content_path"]) == (
            "goal_execution", "g-900-01", md), row
        assert "experience-reconcile: alpha: 1 new experience .md in" in r.stderr, r.stderr
        assert "registered 1, deferred 0" in r.stderr and "registered exp-g-900-01" in r.stderr, r.stderr
        r2 = _er_loop(a, **env)                                         # nothing new: no second row
        assert r2.returncode == 0, r2.stderr
        ids2 = [json.loads(ln)["id"] for ln in (a / idx).read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert ids2.count("exp-g-900-01") == 1, ids2
    else:
        assert "exp-g-900-01" not in ids, ids


# --------------------------------------------------------------------------- #
# : untrack-ahead at the size of the agent stores
# --------------------------------------------------------------------------- #
# One agent-store untrack is ~31,000 tracked paths (31,290; 2,242,488 bytes of path). Measured on the
# hermetic harness at 30,000 clean paths: 719 s, and git rm --cached failed with E2BIG (the list was
# argv, over a 2,097,152-byte ARG_MAX), so the merge that followed DELETED all 30,000 live files from
# the disk. With the list on stdin and one process per step instead of one per path: 17 s, every file kept.
def _argv_limit() -> int:
    return int(subprocess.run(["getconf", "ARG_MAX"], capture_output=True, text=True, check=True).stdout)


def _bulk_seed(a: Path, b: Path, files: dict) -> None:
    """One add and one commit for the whole tree: the per-file helpers cost a git call each."""
    for rel, content in files.items():
        p = a / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
    _must(a, "add", "-A")
    _must(a, "commit", "-q", "-m", "seed the agent stores")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")


def _upstream_untracks_stores(b: Path, tracked: list, rules: str, rules_file: str = ".gitignore") -> None:
    """The step 4 shape: B drops the paths from the index (directory pathspecs, so B's own argv stays small)
    and commits the ignore rules for them in the same change."""
    _must(b, "rm", "-r", "-q", "--cached", "--", *tracked)
    rf = b / rules_file
    rf.parent.mkdir(parents=True, exist_ok=True)
    rf.write_text(rules, encoding="utf-8", newline="\n")
    _must(b, "add", rules_file)
    _must(b, "commit", "-q", "-m", "B: untrack the agent stores")
    _must(b, "push", "-q", "origin", "main")


_DEEP = "agents/alpha/experience/" + "/".join(f"{'d' * 199}{i:x}" for i in range(14))  # 14 components of 200 characters


@pytest.mark.skipif(sys.platform == "win32", reason="a 2.9 KB path is over MAX_PATH there; the stdin form also clears the 32 KB command line")
def test_untrack_ahead_keeps_every_file_when_the_path_list_is_over_the_argv_limit(tmp_path):
    """The untrack handed git the whole path list as ARGUMENTS. Over ARG_MAX git fails with E2BIG, the log
    says 'the merge proceeds as before', and the merge deletes every clean file from the disk. This builds a
    list over THIS box's ARG_MAX out of long paths, so the premise holds without 30,000 files, and edits
    three of them: the edits must survive too."""
    limit = _argv_limit()
    per = len(_DEEP) + len("/f0000.md") + 1
    n = int(limit * 1.2 / per) + 1
    if n > 4000:
        pytest.skip(f"ARG_MAX {limit} needs {n} paths of {per} bytes: not a cheap premise on this box")
    paths = [f"{_DEEP}/f{i:04d}.md" for i in range(n)]
    assert sum(len(p.encode()) + 1 for p in paths) > limit, "premise: the list must not fit in one exec"
    origin, a, b = _clone_pair(tmp_path)
    _bulk_seed(a, b, {p: f"row {i}\n" for i, p in enumerate(paths)})
    _upstream_untracks_stores(b, ["agents/alpha/experience"], "agents/alpha/experience/\n")
    for p in paths[:3]:
        (a / p).write_text("row edited on this box\n", encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr[-2000:]
    assert "update-index --force-remove failed" not in r.stderr, r.stderr[-2000:]
    assert sum(1 for p in paths if (a / p).is_file()) == n, "every live file is still on the disk"
    assert all((a / p).read_text(encoding="utf-8") == "row edited on this box\n" for p in paths[:3])
    assert _must(a, "ls-files", "agents/alpha/experience") == ""
    assert _must(a, "status", "--porcelain") == ""
    _must(a, "fetch", "-q", "origin", "main")
    assert _must(a, "rev-list", "--left-right", "--count", "origin/main...main").split() == ["0", "0"]


def _fork_shims(tmp_path: Path):
    """PATH shims that count each call to the commands the untrack used to run once per path."""
    shim = tmp_path / "shims"
    shim.mkdir()
    log = tmp_path / "forks.log"
    for name in ("sed", "grep", "date", "awk"):
        real = shutil.which(name)
        assert real, name
        (shim / name).write_text(f'#!/bin/sh\necho {name} >> "{log}"\nexec "{real}" "$@"\n',
                                 encoding="utf-8", newline="\n")
        (shim / name).chmod(0o755)
    return {"PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}, log


def _untrack_forks(tmp_path: Path, n: int) -> int:
    origin, a, b = _clone_pair(tmp_path)
    paths = [f"agents/alpha/experience/exp-{i:05d}.md" for i in range(n)]
    _bulk_seed(a, b, {p: f"row {i}\n" for i, p in enumerate(paths)})
    _upstream_untracks_stores(b, ["agents/alpha/experience"], "agents/alpha/experience/\n")
    env, log = _fork_shims(tmp_path)
    r = subprocess.run([BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--strict")],
                       capture_output=True, text=True, timeout=300, env={**os.environ, "MIND_AGENT": "alpha", **env})
    assert r.returncode == 0, r.stderr[-2000:]
    assert sum(1 for p in paths if (a / p).is_file()) == n
    return len(log.read_text(encoding="utf-8").split()) if log.exists() else 0


@pytest.mark.skipif(sys.platform == "win32", reason="sh PATH shims; the fork cost is measured on Linux")
def test_untrack_ahead_forks_do_not_grow_with_the_path_count(tmp_path_factory):
    """A sed and a grep per path in the exclude step, two seds per line in the prune step and a date per log
    line took 12 minutes for 30,000 paths. Counting calls beats timing them: 100 paths against 1,200 must
    cost the same number of sed, grep, date and awk processes (the unfixed script adds about 6 per path)."""
    few = _untrack_forks(tmp_path_factory.mktemp("few"), 100)
    many = _untrack_forks(tmp_path_factory.mktemp("many"), 1200)
    assert few >= 5, f"positive control: the shims must see the script's own calls, saw {few}"
    assert many - few <= 12, f"{few} calls for 100 paths, {many} for 1,200: the untrack forks per path again"


def test_untrack_ahead_honours_ignore_rules_committed_in_agents_gitignore(tmp_path):
    """The ignore mechanism  recommends: the rules live in agents/.gitignore, which reaches this
    fleet's boxes through git and no promoted deployment through the seed (agents/ is excluded from it).
    untrack-ahead reads every ancestor directory's .gitignore from upstream, so that file counts. The identity
    file next to the stores stays tracked."""
    origin, a, b = _clone_pair(tmp_path)
    paths = [f"agents/alpha/experience/exp-{i:03d}.md" for i in range(40)] + ["agents/alpha/aspirations.jsonl"]
    ident = "agents/alpha/self.md"
    _bulk_seed(a, b, {**{p: f"row {i}\n" for i, p in enumerate(paths)}, ident: "identity\n"})
    _upstream_untracks_stores(b, ["agents/alpha/experience", "agents/alpha/aspirations.jsonl"],
                              "/*/experience/\n/*/aspirations.jsonl\n", rules_file="agents/.gitignore")
    (a / "agents/alpha/aspirations.jsonl").write_text("live rows\n", encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr[-2000:]
    assert all((a / p).is_file() for p in paths)
    assert (a / "agents/alpha/aspirations.jsonl").read_text(encoding="utf-8") == "live rows\n"
    assert _git(a, "ls-files", "--error-unmatch", "--", ident).returncode == 0, "the identity file stays tracked"
    assert _must(a, "ls-files", "agents/alpha/experience", "agents/alpha/aspirations.jsonl") == ""
    assert _must(a, "status", "--porcelain") == ""


@pytest.mark.xfail(strict=True, reason="g-115-16885: the untrack decision reads upstream's committed .gitignore files "
                   "only. A box whose only ignore source is its own info/exclude loses a clean store file to the "
                   "merge (measured at 300 and 30,000 paths). Remove this marker when the decision also reads the "
                   "box's own exclude.")
def test_a_box_with_only_an_info_exclude_rule_keeps_a_clean_store_file(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    store = "agents/alpha/aspirations.jsonl"
    _bulk_seed(a, b, {store: "live rows\n"})
    _upstream_untracks_stores(b, [store], "# no rule for the store in the committed files\n")
    (a / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (a / ".git" / "info" / "exclude").write_text("/agents/*/aspirations.jsonl\n", encoding="utf-8", newline="\n")

    r = _run_push_env(a, "alpha", *_default_flags("--strict"))
    assert r.returncode == 0, r.stderr[-2000:]
    assert (a / store).read_text(encoding="utf-8") == "live rows\n"


# --------------------------------------------------------------------------- #
# : untrack-ahead's four give-ups and the ff-only tick no longer let a merge delete a clean file
# --------------------------------------------------------------------------- #
# Untrack-ahead gave up in four places and the merge then ran "as before": git removed every clean tracked
# candidate from the disk. Each test builds the  step 4 shape (upstream untracks the stores and
# ignores them), forces ONE give-up, and asserts that no clean candidate is missing afterwards and that the
# state is logged and counted. Each of them fails on the script as it was before .
_UA_DIR = "agents/alpha/experience"
_UA_FILES = [f"{_UA_DIR}/exp-{i:03d}.md" for i in range(6)]
_UA_ROWS = {p: f"row {i}\n" for i, p in enumerate(_UA_FILES)}
_UA_COUNT = "iteration-push-untrack-protect"
_UA_POSIX = pytest.mark.skipif(sys.platform == "win32", reason="sh shims and hooks; the protection is exercised on POSIX")
_UA_NO_UPDATE_INDEX = 'case " $* " in *" update-index "*"--force-remove"*) echo "fatal: simulated index failure" >&2; exit 128;; esac'
_UA_NO_CHECKOUT_INDEX = 'case " $* " in *" checkout-index "*) echo "fatal: simulated checkout failure" >&2; exit 128;; esac'


def _ua_pair(tmp_path: Path, shape: str):
    """origin, A (this box), B (upstream). B untracks the stores and commits the ignore rule for them. In the
    'tree' shape A also holds a local commit, so the merge is a true merge; in 'ff' A has nothing local."""
    origin, a, b = _clone_pair(tmp_path)
    _bulk_seed(a, b, dict(_UA_ROWS))
    _upstream_untracks_stores(b, [_UA_DIR], f"{_UA_DIR}/\n")
    if shape == "tree":
        _commit_file(a, "agents/alpha/local.txt", "local\n", "A: a local commit")
    return origin, a, b


def _ua_run(a: Path, env_extra: dict = None) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(PUSH_SH), "--repo", str(a), *_default_flags("--strict")],
                          capture_output=True, text=True, timeout=300,
                          env={**os.environ, "MIND_AGENT": "alpha", **(env_extra or {})})


def _ua_git_shim(tmp_path: Path, body: str) -> dict:
    """A git ahead of the real one on PATH. body is sh, run with the caller's arguments first: it may refuse
    (exit) or run the real command itself ($REAL "$@") and act after it."""
    shim = tmp_path / "git-shim"
    shim.mkdir()
    real = shutil.which("git")
    assert real
    (shim / "git").write_text(f'#!/bin/sh\nREAL="{real}"\n{body}\nexec "$REAL" "$@"\n', encoding="utf-8", newline="\n")
    (shim / "git").chmod(0o755)
    return {"PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}


def _ua_racer_body(a: Path) -> str:
    """After the untrack, another session stages a file: the index then holds more than the untrack."""
    return ('case " $* " in *" update-index "*"--force-remove"*)\n'
            '  "$REAL" "$@"; rc=$?\n'
            f'  "$REAL" -C "{a.as_posix()}" add -- agents/alpha/racer.txt >/dev/null 2>&1\n'
            '  exit $rc;;\nesac')


def _ua_count_line(a: Path) -> str:
    return (a / ".git" / _UA_COUNT).read_text(encoding="utf-8").splitlines()[-1]


def _ua_protected(a: Path, r, why: str, n: int = len(_UA_FILES)) -> None:
    """The merge landed, no clean candidate is missing, and the state is logged and counted."""
    out = r.stderr
    assert r.returncode == 0, out[-3000:]
    assert _git(a, "merge-base", "--is-ancestor", "origin/main", "HEAD").returncode == 0, "the merge landed"
    assert [p for p in _UA_FILES if not (a / p).is_file()] == [], out[-3000:]
    assert all((a / p).read_text(encoding="utf-8") == _UA_ROWS[p] for p in _UA_FILES)
    assert _must(a, "ls-files", _UA_DIR) == "", "untracked after the merge, as upstream has it"
    assert _git(a, "check-ignore", "-q", "--", _UA_FILES[0]).returncode == 0
    assert f"untrack-ahead: protect (g-115-16944, why={why}): put back {n} of {n} path(s)" in out, out[-3000:]
    line = _ua_count_line(a)
    assert f" why={why} " in line and f"kept={n} removed={n} restored={n} failed=0" in line, line


def _ua_refused_and_whole(a: Path, r) -> None:
    """The merge did not land (git or the script refused it): every candidate is where it was, nothing counted."""
    assert all((a / p).read_text(encoding="utf-8") == _UA_ROWS[p] for p in _UA_FILES), r.stderr[-3000:]
    assert "protect (g-115-16944" not in r.stderr, r.stderr[-3000:]
    assert not (a / ".git" / _UA_COUNT).exists()


@pytest.mark.parametrize("shape,owner", [("ff", "alpha"), ("tree", "alpha"), ("tree", "bravo")])
def test_untrack_ahead_staged_entries_cost_no_clean_file(tmp_path, shape, owner):
    """Give-up 1: the index already holds a staged entry, so untrack-ahead does not commit over it. A
    fast-forward carries the staged entry along and removed every clean candidate from the disk. In a true
    merge git refuses the staged index; the self-heal then commits this agent's OWN staged entry and retries
    the merge, which has no untrack and removed them the same way. A partner's staged entry is not the
    self-heal's to commit, so that merge never lands: the control."""
    origin, a, b = _ua_pair(tmp_path, shape)
    staged = f"agents/{owner}/staged.txt"
    (a / staged).parent.mkdir(parents=True, exist_ok=True)
    (a / staged).write_text("staged\n", encoding="utf-8", newline="\n")
    _must(a, "add", staged)
    r = _ua_run(a)
    assert "the index already holds staged entries" in r.stderr, r.stderr[-3000:]
    if shape == "ff":
        assert _must(a, "diff", "--cached", "--name-only") == staged, "the session's entry stays staged"
        _ua_protected(a, r, "staged")
    elif owner == "alpha":
        assert _git(a, "ls-files", "--error-unmatch", "--", staged).returncode == 0
        assert _must(a, "diff", "--cached", "--name-only") == "", "the self-heal committed the entry"
        _ua_protected(a, r, "staged")
    else:
        assert _must(a, "diff", "--cached", "--name-only") == staged, "a partner's entry is left staged"
        _ua_refused_and_whole(a, r)


@_UA_POSIX
@pytest.mark.parametrize("shape", ["ff", "tree"])
def test_untrack_ahead_a_failing_update_index_costs_no_clean_file(tmp_path, shape):
    """Give-up 2: git update-index --force-remove fails, the index is restored, and the merge ran."""
    origin, a, b = _ua_pair(tmp_path, shape)
    r = _ua_run(a, _ua_git_shim(tmp_path, _UA_NO_UPDATE_INDEX))
    assert "git update-index --force-remove failed" in r.stderr, r.stderr[-3000:]
    _ua_protected(a, r, "update-index")


@_UA_POSIX
@pytest.mark.parametrize("shape", ["ff", "tree"])
def test_untrack_ahead_an_index_that_held_more_costs_no_clean_file(tmp_path, shape):
    """Give-up 3: after the untrack the index holds more than the untrack (a session staged a file in the
    window). The index is restored and the merge ran: a fast-forward carries the racer's entry along, and in
    a true merge the self-heal commits it (its own namespace) and retries."""
    origin, a, b = _ua_pair(tmp_path, shape)
    (a / "agents/alpha/racer.txt").write_text("racer\n", encoding="utf-8", newline="\n")
    r = _ua_run(a, _ua_git_shim(tmp_path, _ua_racer_body(a)))
    assert "the index held more than the untrack" in r.stderr, r.stderr[-3000:]
    assert _must(a, "diff", "--cached", "--name-only") == ("agents/alpha/racer.txt" if shape == "ff" else ""), r.stderr[-3000:]
    _ua_protected(a, r, "index-held-more")


@pytest.mark.parametrize("shape", ["ff", "tree"])
def test_untrack_ahead_a_refused_commit_costs_no_clean_file(tmp_path, shape):
    """Give-up 4: the untrack commit is refused (a pre-commit hook), the index is restored, and the merge ran."""
    origin, a, b = _ua_pair(tmp_path, shape)
    _refusing_pre_commit_hook(a, "refused by a hook")
    r = _ua_run(a)
    assert "untrack-ahead: commit refused" in r.stderr, r.stderr[-3000:]
    _ua_protected(a, r, "commit-refused")


@pytest.mark.parametrize("shape", ["ff", "tree"])
def test_untrack_ahead_that_holds_leaves_the_protection_dormant(tmp_path, shape):
    """The control for the four above: the same trees with no fault untrack the stores, the merge leaves them
    on the disk, and nothing is restored or counted."""
    origin, a, b = _ua_pair(tmp_path, shape)
    r = _ua_run(a)
    assert r.returncode == 0, r.stderr[-3000:]
    assert all(f"untrack-ahead: untracked (kept on disk, now in info/exclude): {p}" in r.stderr for p in _UA_FILES)
    assert all((a / p).read_text(encoding="utf-8") == _UA_ROWS[p] for p in _UA_FILES)
    assert "protect (g-115-16944" not in r.stderr and not (a / ".git" / _UA_COUNT).exists()


@_UA_POSIX
def test_untrack_ahead_a_failed_restore_raises_the_escalation_headline_and_keeps_the_bytes(tmp_path):
    """The one state the protection cannot undo by itself: the merge removed the files and putting them back
    failed. worker-cycle-preamble.sh reads the headline (grep -F with the tail below); the bytes are in the
    commit the lost-list names, which sits next to the count."""
    origin, a, b = _ua_pair(tmp_path, "ff")
    pre = _tip(a)
    _refusing_pre_commit_hook(a, "refused by a hook")
    r = _ua_run(a, _ua_git_shim(tmp_path, _UA_NO_CHECKOUT_INDEX))
    out = r.stderr
    assert r.returncode == 0, out[-3000:]
    assert "═══ UNTRACK-AHEAD RESTORE FAILED — ESCALATION REQUIRED (g-115-16944) ═══" in out, out[-3000:]
    assert "— ESCALATION REQUIRED (g-" in out
    lost = (a / ".git" / "iteration-push-untrack-lost").read_text(encoding="utf-8").splitlines()
    assert lost[0] == f"pre={pre}" and sorted(lost[1:]) == sorted(_UA_FILES), lost
    assert all(not (a / p).exists() for p in _UA_FILES)
    for p in _UA_FILES:   # nothing is gone for good: every byte is in the commit the list names
        assert _must(a, "show", f"{pre}:{p}") == _UA_ROWS[p].strip()
    assert "kept=6 removed=6 restored=0 failed=6" in _ua_count_line(a)
    assert _must(a, "diff", "--cached", "--name-only") == "", "the restore stages nothing"
    assert not list((a / ".git").glob("iteration-push-untrack-restore-index.*")), "the throwaway index is gone"


def test_untrack_ahead_protection_does_not_bring_back_a_file_that_was_not_on_the_disk(tmp_path):
    """A candidate this box had already deleted (tracked, missing from the disk) is not resurrected."""
    origin, a, b = _ua_pair(tmp_path, "ff")
    gone = _UA_FILES[0]
    (a / gone).unlink()
    _refusing_pre_commit_hook(a, "refused by a hook")
    r = _ua_run(a)
    assert r.returncode == 0, r.stderr[-3000:]
    assert not (a / gone).exists(), "not resurrected"
    assert all((a / p).read_text(encoding="utf-8") == _UA_ROWS[p] for p in _UA_FILES[1:]), r.stderr[-3000:]
    assert "kept=5 removed=5 restored=5 failed=0" in _ua_count_line(a)


@_UA_POSIX
def test_untrack_ahead_protection_leaves_a_dirty_candidate_to_the_merges_own_refusal(tmp_path):
    """A candidate with edits this box has not committed is never removed by the merge: git refuses to merge
    over it. The protection restores only after a merge that LANDED, so the edits stay as written."""
    origin, a, b = _ua_pair(tmp_path, "ff")
    edited = _UA_FILES[0]
    (a / edited).write_text("row edited on this box\n", encoding="utf-8", newline="\n")
    r = _ua_run(a, _ua_git_shim(tmp_path, _UA_NO_UPDATE_INDEX))
    assert "git update-index --force-remove failed" in r.stderr, r.stderr[-3000:]
    assert (a / edited).read_text(encoding="utf-8") == "row edited on this box\n", r.stderr[-3000:]
    assert all((a / p).is_file() for p in _UA_FILES)
    assert "protect (g-115-16944" not in r.stderr, r.stderr[-3000:]


def test_ff_only_tick_keeps_what_upstream_untracks(tmp_path):
    """The tick never untracks, so its fast-forward removed every clean candidate ()."""
    origin, a, b = _ua_pair(tmp_path, "ff")
    r = _ff(a, "--strict")
    r.stderr = r.stdout + r.stderr
    assert _tip(a) == _origin_tip(origin), r.stderr[-3000:]
    _ua_protected(a, r, "tick")


@pytest.mark.parametrize("touches", [False, True])
def test_ff_only_noloop_tick_keeps_what_upstream_untracks(tmp_path, touches):
    """The same on the churn path: a modified store this box keeps, with or without the range touching it."""
    origin, a, b = _clone_pair(tmp_path)
    _register_ledger_driver(a)
    _seed_and_sync(a, b, {_STORE: _BASE})
    _bulk_seed(a, b, dict(_UA_ROWS))
    _upstream_untracks_stores(b, [_UA_DIR], f"{_UA_DIR}/\n")
    if touches:
        _commit_file(b, _STORE, _FROM_B, "B: commits its copy of the store")
        _must(b, "push", "-q", "origin", "main")
    (a / _STORE).write_bytes(_CACHE_BYTES)
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    r.stderr = r.stdout + r.stderr
    assert _tip(a) == _origin_tip(origin), r.stderr[-3000:]
    assert (a / _STORE).read_bytes() == _CACHE_BYTES
    _ua_protected(a, r, "tick")


def test_ff_only_noloop_tick_leaves_an_edited_candidate_to_its_own_put_back(tmp_path):
    """An edited candidate is the churn tick's to set aside and put back, edits and all. The protection restores
    only the clean ones and counts only those: one of the six is edited here, so five are kept and removed."""
    origin, a, b = _ua_pair(tmp_path, "ff")
    edited = _UA_FILES[0]
    (a / edited).write_text("row edited on this box\n", encoding="utf-8", newline="\n")
    r = _ff(a, "--strict", env_extra=_noloop(tmp_path))
    out = r.stdout + r.stderr
    assert r.returncode == 0 and _tip(a) == _origin_tip(origin), out[-3000:]
    assert (a / edited).read_text(encoding="utf-8") == "row edited on this box\n", out[-3000:]
    assert all((a / p).read_text(encoding="utf-8") == _UA_ROWS[p] for p in _UA_FILES[1:]), out[-3000:]
    assert "kept=5 removed=5 restored=5 failed=0" in _ua_count_line(a)


# --------------------------------------------------------------------------- #
# post-commit-tree check () vs a DETERMINISTIC collision merge
# (, ZDS omni-2999). iteration-push's post-commit-tree check re-runs
# merge-tree and compares against the commit-tree it already made: a driver whose
# output is not a function of the inputs (the old wall-clock displaced_at stamp)
# made the second tree differ, so EVERY retry of a merge holding an id collision
# was refused. The stamp is now derived from the record's own created/created_at,
# so the collision merge is deterministic and the check passes — while a genuinely
# nondeterministic driver is still refused.
# --------------------------------------------------------------------------- #
def _collision_goal(id_: str, title: str, created_at: str) -> str:
    return json.dumps({"id": "asp-378", "status": "active",
                       "last_selected": "2026-12-14T00:00:00", "selection_count": 1,
                       "sessions_active": 1,
                       "goals": [{"id": id_, "title": title, "created_at": created_at,
                                  "status": "pending", "recurring": False,
                                  "last_modified": created_at}]},
                      ensure_ascii=True) + "\n"


def _collision_pair(tmp_path: Path):
    """origin/A/B with the store present in the BASE and modified by BOTH sides
    (A: alpha work, B: bravo work) under the SAME id (g-378-02) — a concurrent-
    allocation id collision. The driver runs ONLY on a both-modified conflict, so
    the base must carry the store and each side must change it; an add/add shape
    would never invoke the driver and the merge would be vacuous."""
    origin, a, b = _clone_pair(tmp_path)
    # Base carries the store (empty goals), present in all three.
    _seed_and_sync(a, b, {"agents/alpha/aspirations.jsonl":
                          json.dumps({"id": "asp-378", "status": "active",
                                      "last_selected": "2026-12-14T00:00:00",
                                      "selection_count": 1, "sessions_active": 1,
                                      "goals": []}, ensure_ascii=True) + "\n"})
    _install_ledger_attrs(a, "agents/*/aspirations.jsonl")
    _install_ledger_driver(a)
    # B advances upstream with the bravo-work goal under the contested id.
    _commit_file(b, "agents/alpha/aspirations.jsonl",
                 _collision_goal("g-378-02", "bravo work", "2026-12-14T10:00:05"),
                 "B: bravo work under g-378-02")
    _must(b, "push", "-q", "origin", "main")
    # A holds the alpha-work goal under the same id, plus a local commit so it is
    # both ahead AND behind (the tree-merge shape, not a fast-forward).
    _commit_file(a, "core/scripts/g378.sh", "echo g378\n", "A: framework work")
    _commit_file(a, "agents/alpha/aspirations.jsonl",
                 _collision_goal("g-378-02", "alpha work", "2026-12-14T10:00:00"),
                 "A: alpha work under g-378-02")
    return origin, a, b


def test_post_commit_tree_check_passes_for_a_deterministic_collision_merge(tmp_path):
    """Outcome 2 (positive): the post-commit-tree check PASSES for a merge holding
    an id collision, because displaced_at is now derived from the record's own
    created_at (an input), so both merge-tree runs compute the same tree."""
    usage = _git(tmp_path, "merge-tree", "-h")
    if "--write-tree" not in (usage.stdout + usage.stderr):
        pytest.skip("this git lacks merge-tree --write-tree, so the tree shape never runs")
    origin, a, b = _collision_pair(tmp_path)
    r = _run_push_env(a, "alpha", *_default_flags("--strict", "--no-push"))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    assert "post-commit-tree check" not in out, out[-3000:]
    # The merge landed: origin's tip is an ancestor of HEAD.
    assert _git(a, "merge-base", "--is-ancestor", _tip(origin, "main"), "HEAD").returncode == 0
    merged = (a / "agents/alpha/aspirations.jsonl").read_text(encoding="utf-8")
    goals = [g for line in merged.splitlines() if line.strip()
             for g in json.loads(line).get("goals", [])]
    by_title = {g["title"]: g for g in goals}
    assert {"alpha work", "bravo work"} <= set(by_title), merged
    moved = by_title["bravo work"]
    assert moved["id"] != "g-378-02", merged          # re-id'd off the contested id
    assert moved["displaced_at"] == "2026-12-14T10:00:05", merged


def test_post_commit_tree_check_refuses_a_nondeterministic_driver(tmp_path):
    """Outcome 2 (negative): a driver whose output genuinely varies between two
    runs makes the two merge-tree trees differ, so the post-commit-tree check
    refuses the land. The variance is a per-invocation counter (robust); a wall
    clock is NOT used because the two merge-tree calls usually land in the same
    second and would compute the same stamp. The driver runs the real ledger
    merge, then re-stamps displaced_at — git passes the merged file as %A ($2);
    %O ($1) is the base, %B ($3) theirs, %P ($4) the pathname, so restamping $4
    would be a no-op."""
    usage = _git(tmp_path, "merge-tree", "-h")
    if "--write-tree" not in (usage.stdout + usage.stderr):
        pytest.skip("this git lacks merge-tree --write-tree, so the tree shape never runs")
    origin, a, b = _collision_pair(tmp_path)
    # A genuinely nondeterministic driver: run the real merge, then re-stamp
    # displaced_at with a counter value that increments on every invocation.
    # Two merge-tree runs advance the counter, so the two trees differ.
    nondet = tmp_path / "nondet-driver.sh"
    counter = tmp_path / "nondet-count.txt"
    nondet.write_text(
        "#!/usr/bin/env bash\n"
        f'bash "{CORE_SCRIPTS.as_posix()}/git-merge-ayoai-ledger.sh" "$@" || exit 1\n'
        f"python3 - \"$2\" '{counter.as_posix()}' <<'PY'\n"
        "import json, sys\n"
        "p, cp = sys.argv[1], sys.argv[2]\n"
        "try:\n"
        "    n = int(open(cp).read().strip())\n"
        "except (OSError, ValueError):\n"
        "    n = 0\n"
        "n += 1\n"
        "open(cp, 'w').write(str(n))\n"
        "lines = open(p, encoding='utf-8').read().splitlines()\n"
        "out = []\n"
        "for ln in lines:\n"
        "    if not ln.strip():\n"
        "        continue\n"
        "    r = json.loads(ln)\n"
        "    for g in r.get('goals', []):\n"
        "        if g.get('displaced_from'):\n"
        "            g['displaced_at'] = '2026-01-01T%02d:00:00' % (n % 60)\n"
        "    out.append(json.dumps(r, ensure_ascii=True))\n"
        "open(p, 'w', encoding='utf-8', newline='\\n').write('\\n'.join(out) + '\\n')\n"
        "PY\n",
        encoding="utf-8", newline="\n")
    nondet.chmod(0o755)
    _must(a, "config", "merge.nondet.driver", f"bash {nondet.as_posix()} %O %A %B %P")
    _must(a, "config", "merge.nondet.name", "test nondeterministic merge")
    _commit_file(a, ".gitattributes", "agents/*/aspirations.jsonl merge=nondet\n",
                 "attrs: route to the nondeterministic driver")
    r = _run_push_env(a, "alpha", *_default_flags("--strict", "--no-push"))
    out = r.stdout + r.stderr
    # The merge did NOT land, and the post-commit-tree check is the reason.
    assert _git(a, "merge-base", "--is-ancestor", _tip(origin, "main"), "HEAD").returncode != 0
    assert "post-commit-tree check" in out, out[-3000:]


# --------------------------------------------------------------------------- #
#  / guard-1963 / guard-4129: merge-tree's tree id is its first STDOUT
# line. The merge path read it from a 2>&1 capture, so a merge driver's stderr (the
# [_paths] WARN a checkout with no local-paths.conf prints) came first and was taken
# as the tree: the row-loss guard counted every row lost and every merge on that box
# was refused. A driver's STDOUT also lands before the id, so the line must prove to
# be a tree before anything uses it. The ff-only tick read `git status` the same way,
# so a warning git printed on stderr read as a dirty path. Each test plants its own
# noise, so none depends on whether this checkout has a local-paths.conf.
# --------------------------------------------------------------------------- #
def _route_collision_store_to(a: Path, tmp_path: Path, name: str, body: str) -> None:
    """Route the collision pair's store to a wrapper driver `name` that runs `body`
    and then the real ledger driver. The attrs commit keeps A ahead AND behind."""
    drv = tmp_path / f"{name}-driver.sh"
    drv.write_text("#!/usr/bin/env bash\n" + body +
                   f'exec bash "{CORE_SCRIPTS.as_posix()}/git-merge-ayoai-ledger.sh" "$@"\n',
                   encoding="utf-8", newline="\n")
    drv.chmod(0o755)
    _must(a, "config", f"merge.{name}.driver", f"bash {drv.as_posix()} %O %A %B %P")
    _must(a, "config", f"merge.{name}.name", f"test {name} merge driver")
    _commit_file(a, ".gitattributes", f"agents/*/aspirations.jsonl merge={name}\n",
                 f"attrs: route to the {name} driver")


def test_merge_driver_stderr_is_not_taken_as_the_tree_id(tmp_path):
    """A driver that writes to stderr leaves the merge intact: the tree id is read
    from stdout alone, so the row-loss guard counts against the real merged tree."""
    usage = _git(tmp_path, "merge-tree", "-h")
    if "--write-tree" not in (usage.stdout + usage.stderr):
        pytest.skip("this git lacks merge-tree --write-tree, so the tree shape never runs")
    origin, a, b = _collision_pair(tmp_path)
    _route_collision_store_to(a, tmp_path, "noisyerr",
                              "echo '[_paths] WARN: planted driver noise on stderr' >&2\n")
    r = _run_push_env(a, "alpha", *_default_flags("--strict", "--no-push"))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    assert "would drop append-only ledger rows" not in out, out[-3000:]
    assert "not a tree id" not in out, out[-3000:]
    assert _git(a, "merge-base", "--is-ancestor", _tip(origin, "main"), "HEAD").returncode == 0, out[-3000:]
    merged = (a / "agents/alpha/aspirations.jsonl").read_text(encoding="utf-8")
    assert "alpha work" in merged and "bravo work" in merged, merged


def test_merge_driver_stdout_before_the_tree_id_refuses_the_merge(tmp_path):
    """A driver that writes to stdout puts its line ahead of the tree id even with
    stderr kept apart. The first line is not a tree, so the merge is refused with that
    reason, never counted by the row-loss guard against a tree that does not exist."""
    usage = _git(tmp_path, "merge-tree", "-h")
    if "--write-tree" not in (usage.stdout + usage.stderr):
        pytest.skip("this git lacks merge-tree --write-tree, so the tree shape never runs")
    origin, a, b = _collision_pair(tmp_path)
    _route_collision_store_to(a, tmp_path, "noisyout", "echo 'planted driver noise on stdout'\n")
    before = _tip(a)
    r = _run_push_env(a, "alpha", *_default_flags("--strict", "--no-push"))
    out = r.stdout + r.stderr
    assert "not a tree id" in out, out[-3000:]
    assert "would drop append-only ledger rows" not in out, out[-3000:]
    assert _tip(a) == before, out[-3000:]
    assert _git(a, "merge-base", "--is-ancestor", _tip(origin, "main"), "HEAD").returncode != 0


def test_ff_only_tick_ignores_a_warning_git_status_prints_on_stderr(tmp_path):
    """The dirty list is `git status`'s stdout alone. Read through 2>&1, a warning on
    stderr became a dirty path ("tree dirty (1 tracked path(s): ning: ...") and a clean
    clone that was only behind never fast-forwarded. A git shim plants the warning; its
    marker file proves it ran, so a PATH that never reached the shim cannot pass."""
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(b, "up1.txt", "1\n", "B: up1")
    _must(b, "push", "-q", "origin", "main")
    origin_before = _origin_tip(origin)
    real_git = shutil.which("git")
    assert real_git, "no git on PATH to wrap"
    marker = tmp_path / "shim-saw-status"
    shim = tmp_path / "shim" / "git"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do\n'
        '  if [ "$a" = status ]; then\n'
        "    echo 'warning: planted git noise on stderr' >&2\n"
        f"    : > '{marker.as_posix()}'\n"
        "    break\n"
        "  fi\n"
        "done\n"
        f"exec '{Path(real_git).as_posix()}' \"$@\"\n",
        encoding="utf-8", newline="\n")
    shim.chmod(0o755)
    env = dict(os.environ)
    for k in ("MIND_SID", "MIND_AGENT", "BODY_WM_PATH"):
        env.pop(k, None)
    # PATH is set inside the shell: Git for Windows' bash.exe puts its own bin dirs
    # ahead of an inherited PATH, so a shim there never runs (guard-4445).
    r = subprocess.run(
        [BASH, "-c", 'PATH="$(cd "$1" && pwd):$PATH"; shift; exec bash "$@"', "_",
         shim.parent.as_posix(), str(PUSH_SH), "--repo", str(a), "--ff-only",
         "--fetch-interval-min", "0", "--strict"],
        capture_output=True, text=True, timeout=120, env=env)
    out = r.stdout + r.stderr
    assert marker.exists(), "the git shim never saw a status call: " + out[-3000:]
    assert r.returncode == 0, out[-3000:]
    assert "tree dirty" not in out, out[-3000:]
    assert "ff-only tick: fast-forwarded 1 commit(s)" in out, out[-3000:]
    assert _tip(a) == origin_before, out[-3000:]
