"""worker-cycle-preamble.sh -- the worker loop's MECHANICAL preamble phases in one call.

The worker-loop skill's cycle preamble is ONE call of this script. By hand it was about nine
Bash steps between the re-entry and SELECT, and on a slow served model each one was its own
model response. The script runs those phases in order, each by CALLING that phase's own
script, and ends on one directive line the model follows. These tests pin it against a STAGED
project root whose phase scripts are stubs that only log their own call, so nothing here
reaches the real world, the git tree or a daemon:

  1. the open path calls every phase script once, in the skill's order, with the skill's
     arguments, and ends on PREAMBLE_NEXT=SELECT naming Phase 1's claim-top call;
  2. a user stop and each CLOSED body_state end the turn before any phase runs;
  3. parked: park-due rc 1 ends on PARK_WAIT with its seconds and waiter line; rc 0 and an
     error both continue (fail toward polling, as the skill says);
  4. the reducer poll's rc 1 ends on PARK; no other phase's rc is ever branched on;
  5. iteration-push's escalation headline (it logs to STDERR) is caught and named first, a
     live integrate streak (2+) is named on every cycle, with the paths git blocked on, and so
     is an open merge (MERGE_HEAD), with the paths still unmerged;
  6. an unrecognised body_state and a missing manifest resolve toward running;
  7. the light-prime sentinel decides which half the directive names;
  8. each phase's output is kept in the session's scratch home; with no session bound
     nothing is kept and the directive says the escalation check did not run;
  9. a script that stops early still ends on a directive (MANUAL) naming the by-hand
     section, and exits 0;
 10. every phase command the script runs is still the by-hand list's (the MANUAL fallback,
     "The preamble by hand" in the rare-branches convention), in its order, so a rename or a
     reorder on either side fails here instead of drifting silently; and the skill runs the
     script as its ONE preamble step, before the light prime and claim-top, with no phase
     step left in it to run a second time (rb-269).

COPY, NEVER SYMLINK (guard-2534): _paths.sh derives PROJECT_ROOT from its own location
with a logical cd+pwd, so the copied script addresses the staged root and nothing else.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "worker-loop" / "SKILL.md"
RARE = REPO / "core" / "config" / "conventions" / "worker-loop-rare-branches.md"
AGENT = "preamble-test"
SID = "77777777-6666-5555-4444-333333333333"

# The phases after the closure gate, in the by-hand list's order, as the stubs log them.
PHASES = [
    "heartbeat-tick.sh",
    "iteration-push.sh --no-push",
    "product-repo-freshness.py --pull",
    "agent-watchdog.py --tick",
    "gate-firings-flush.sh",
    "trigger-firings-flush.sh",
    "evolution-spool-flush.sh",
    "world-jobs-tick.py --tick --source worker-preamble",
    "worker_reducer_liveness.py",
]
PARK_DUE = f"body-manifest.py park-due --sid {SID} --agent {AGENT}"
STUBBED = ["body-manifest.py"] + [p.split()[0] for p in PHASES]
HEADLINE = "[iteration-push] ═══ REPEATING MERGE CONFLICT — ESCALATION REQUIRED (g-306-315) ═══"

BASH_STUB = """#!/usr/bin/env bash
n=@NAME@
echo "$n${*:+ $*}" >> "$STUB_DIR/calls.log"
[ -f "$STUB_DIR/$n.out" ] && cat "$STUB_DIR/$n.out"
[ -f "$STUB_DIR/$n.err" ] && cat "$STUB_DIR/$n.err" >&2
[ -f "$STUB_DIR/$n.rc" ] && exit "$(cat "$STUB_DIR/$n.rc")"
exit 0
"""

PY_STUB = """import os, sys, time
n = "@NAME@"
d = os.environ["STUB_DIR"]
with open(os.path.join(d, "calls.log"), "a", encoding="utf-8") as f:
    f.write(" ".join([n] + sys.argv[1:]) + "\\n")
def _read(ext):
    p = os.path.join(d, n + ext)
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""
# A .sleep file makes this stub outlive its bounded wait (test seam for run_bounded).
_sl = _read(".sleep")
if _sl.strip():
    time.sleep(float(_sl.strip()))
sys.stdout.write(_read(".out"))
sys.stderr.write(_read(".err"))
sys.exit(int(_read(".rc") or 0))
"""


def _stage(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A staged root: the real script and its two sourced helpers, every phase a stub."""
    root = tmp_path / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("worker-cycle-preamble.sh", "_paths.sh", "_platform.sh"):
        shutil.copy2(REPO / "core" / "scripts" / name, scripts / name)
    for name in STUBBED:
        stub = scripts / name
        stub.write_text((PY_STUB if name.endswith(".py") else BASH_STUB).replace("@NAME@", name),
                        encoding="utf-8")
        stub.chmod(0o755)
    sdir = root / "agents" / AGENT / "sessions" / SID
    sdir.mkdir(parents=True)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    return root, sdir, stubs


def _run(root: Path, stubs: Path, *, sid: str = SID, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    for var in ("PROJECT_ROOT", "CORE_ROOT", "MIND_AGENT_DIR"):
        env.pop(var, None)
    env["STORAGE_BACKEND"] = "local"  # guard-955: nothing reaches a remote store
    env["MIND_AGENT"] = AGENT
    env["MIND_SID"] = sid
    env["STUB_DIR"] = str(stubs)
    if env_extra:
        env.update(env_extra)
    for var, sub in (("MIND_WORLD", "world"), ("MIND_META", "meta")):
        (root / sub).mkdir(exist_ok=True)
        env[var] = str(root / sub)
    return subprocess.run(bash_cmd(str(root / "core" / "scripts" / "worker-cycle-preamble.sh")),
                          cwd=str(root), env=env, capture_output=True, encoding="utf-8",
                          timeout=120)


def _set(stubs: Path, name: str, *, out: str | None = None, err: str | None = None,
         rc: int | None = None) -> None:
    for ext, val in ((".out", out), (".err", err), (".rc", None if rc is None else str(rc))):
        if val is not None:
            (stubs / f"{name}{ext}").write_text(val, encoding="utf-8")


def _manifest(sdir: Path, state: str) -> None:
    (sdir / "body-manifest.yaml").write_text(f"body_id: x\nbody_state: {state}\n", encoding="utf-8")


def _calls(stubs: Path) -> list[str]:
    log = stubs / "calls.log"
    return [ln.strip() for ln in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _last(cp: subprocess.CompletedProcess) -> str:
    lines = cp.stdout.strip().splitlines()
    return lines[-1] if lines else ""


def test_open_path_runs_every_phase_once_in_the_skills_order(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    cp = _run(root, stubs)
    assert cp.returncode == 0, cp.stderr
    assert _calls(stubs) == PHASES
    assert "phase -0: body_state=active -- open" in cp.stdout
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=SELECT -- "), last
    assert "Do not re-run Phases -0.4 to 0.5" in last
    assert last.endswith("py -3 core/scripts/worker_execute.py claim-top --top 10 (foreground, timeout 600000)")


def test_user_stop_ends_the_turn_before_any_phase(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    (sdir / "stop-requested").write_text("", encoding="utf-8")
    cp = _run(root, stubs)
    assert cp.returncode == 0
    assert _last(cp).startswith("PREAMBLE_NEXT=END_TURN reason=user-stop "), _last(cp)
    assert _calls(stubs) == []


@pytest.mark.parametrize("state", ["closed-pending-merge", "merged", "closed-stale", '"merged"', "'closed-stale'"])
def test_a_closed_body_ends_the_turn_before_any_phase(tmp_path, state):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, state)
    cp = _run(root, stubs)
    bare = state.strip("\"'")
    assert _last(cp).startswith(f"PREAMBLE_NEXT=END_TURN reason=closed body_state={bare} "), _last(cp)
    assert _calls(stubs) == []


def test_parked_and_not_due_waits_with_the_seconds_and_the_waiter_line(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "parked")
    waiter = "park-waiter: bash core/scripts/example-waiter.sh --sid x"
    _set(stubs, "body-manifest.py", out=f"not-due\n{waiter}\n1234\n", rc=1)
    cp = _run(root, stubs)
    assert _calls(stubs) == [PARK_DUE]
    assert waiter in cp.stdout.splitlines()
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=PARK_WAIT seconds=1234 "), last
    assert "Tool (not Bash): ScheduleWakeup(prompt=<THE PARK PROMPT, in the skill>," in last
    assert "delaySeconds=min(1234,3600)" in last
    assert "\n# THE PARK PROMPT: " in SKILL.read_text(encoding="utf-8"), "the directive names a label the skill lost"


@pytest.mark.parametrize("rc", [0, 2, 3])
def test_parked_and_due_or_an_erroring_check_continues_through_the_preamble(tmp_path, rc):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "parked")
    _set(stubs, "body-manifest.py", out="due\n0\n", rc=rc)
    cp = _run(root, stubs)
    assert _calls(stubs) == [PARK_DUE] + PHASES
    assert _last(cp).startswith("PREAMBLE_NEXT=SELECT -- "), _last(cp)


def test_a_gone_reducer_parks_after_every_phase_ran(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    _set(stubs, "worker_reducer_liveness.py", out="reducer not live\n", rc=1)
    cp = _run(root, stubs)
    assert _calls(stubs) == PHASES
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=PARK -- "), last
    assert "THE PARK SEQUENCE" in last


def test_no_other_phase_rc_is_branched_on(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    for name, rc in (("heartbeat-tick.sh", 2), ("iteration-push.sh", 1), ("product-repo-freshness.py", 2),
                     ("agent-watchdog.py", 3), ("gate-firings-flush.sh", 1), ("trigger-firings-flush.sh", 1),
                     ("evolution-spool-flush.sh", 1)):
        _set(stubs, name, rc=rc)
    cp = _run(root, stubs)
    assert cp.returncode == 0
    assert _calls(stubs) == PHASES
    assert _last(cp).startswith("PREAMBLE_NEXT=SELECT -- "), _last(cp)


@pytest.mark.parametrize("liveness_rc,kind,branch",
                         [(0, "SELECT", "claim-top"), (1, "PARK", "THE PARK SEQUENCE")])
def test_the_escalation_headline_on_stderr_is_caught_and_named_first(tmp_path, liveness_rc, kind, branch):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    _set(stubs, "iteration-push.sh", err=HEADLINE + "\n")
    _set(stubs, "worker_reducer_liveness.py", rc=liveness_rc)
    cp = _run(root, stubs)
    assert HEADLINE in cp.stdout.splitlines()
    last = _last(cp)
    assert last.startswith(f"PREAMBLE_NEXT={kind} escalation=yes -- first Read "), last
    assert last.index('"Merge escalation"') < last.index(branch)


STREAK_DEFER = "[iteration-push] merge DEFERRED (rc=1) — git blocked on: core/scripts/a.py core/scripts/b.py\n"


def _streak(root: Path, content: str | None) -> None:
    """A git dir for the staged root, holding iteration-push's streak file when content is given."""
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    if content is not None:
        # bytes, not write_text: text mode writes CRLF on Windows and `read -r` keeps the CR on the last field
        # (guard-1688); iteration-push.sh writes this file with LF lines
        (root / ".git" / "iteration-push-defer-streak").write_bytes(content.encode("utf-8"))


def test_a_live_integrate_streak_is_named_every_cycle_with_its_paths(tmp_path):
    """: the headline prints once per streak; a streak it did not end is still
    named on every later cycle, with the paths git blocked on, and raises the escalation."""
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    _streak(root, "12 2026-11-27T11:21:06 dirty-defer\n")
    _set(stubs, "iteration-push.sh", err=STREAK_DEFER)
    cp = _run(root, stubs)
    assert [ln for ln in cp.stdout.splitlines() if ln.startswith("phase -0.3 integrate streak:")] == [
        "phase -0.3 integrate streak: 12 failed in a row since 2026-11-27T11:21:06, shape=dirty-defer,"
        " blocked on: core/scripts/a.py core/scripts/b.py"]
    assert "ESCALATION REQUIRED" not in cp.stdout  # no headline this cycle: the streak alone raised it
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=SELECT escalation=yes -- first Read "), last
    assert '"Merge escalation"' in last
    assert "shape=dirty-defer" in RARE.read_text(encoding="utf-8"), "the section lost the branch the line names"


@pytest.mark.parametrize("content", [None, "1 2026-11-27T11:21:06 dirty-defer\n", "garbage\n", ""])
def test_no_streak_or_a_single_defer_raises_nothing(tmp_path, content):
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    _streak(root, content)
    _set(stubs, "iteration-push.sh", err=STREAK_DEFER)
    cp = _run(root, stubs)
    assert "integrate streak" not in cp.stdout
    assert "open merge" not in cp.stdout  # a git dir with no MERGE_HEAD has no open merge to name
    assert "integer expression" not in cp.stderr  # an unreadable count is no streak, and no error either
    assert _last(cp).startswith("PREAMBLE_NEXT=SELECT -- "), _last(cp)


STRAY = "="  # what a mistyped shell redirect leaves behind
LEDGER = "agents/bravo/skill-invocations.jsonl"
CLEAR_STRAY = "bash core/scripts/worker-own-merge.sh clear-leftovers = && bash core/scripts/iteration-push.sh --no-push"


def _git_in(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-c", "user.name=t",
                           "-c", "user.email=t@t", "-C", str(repo), *args],
                          check=check, capture_output=True, encoding="utf-8")


def _way_out(cp: subprocess.CompletedProcess) -> list[str]:
    """The three lines of the way out (what blocks, how to decide, the command), or []."""
    lines = cp.stdout.splitlines()
    at = [i for i, ln in enumerate(lines) if ln.startswith("phase -0.3 way out: ")]
    return [ln.strip() for ln in lines[at[0]:at[0] + 3]] if at else []


def _blocked_root(tmp_path: Path, streak: str, blocked: str, *changed: str) -> tuple[Path, Path]:
    """A staged root whose git holds the stray file, a partner's ledger and a clean file; the first two are changed,
    and so is every further path given."""
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    _streak(root, streak)
    changed = (STRAY, LEDGER, *changed)
    for rel in (*changed, "docs/clean.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("", encoding="utf-8")
    _git_in(root, "add", "--", *changed, "docs/clean.md")
    _git_in(root, "commit", "-qm", "base")
    for rel in changed:
        (root / rel).write_text("1\n", encoding="utf-8")
    _set(stubs, "iteration-push.sh", err=f"[iteration-push] merge DEFERRED (rc=1) — git blocked on: {blocked}\n")
    return root, stubs


def test_the_one_path_that_vetoes_the_pull_is_named_with_its_command(tmp_path):
    """: a Body read five blocked paths, four of them ledgers the pull settles itself, and reported twice
    that a person had to clear them. Only the path outside the shared stores is named, and nothing says to run the
    command unseen: it sets the change aside, which may be work the Body put off committing on purpose."""
    root, stubs = _blocked_root(tmp_path, "8 2026-12-24T07:38:02 dirty-defer\n", f"{STRAY} {LEDGER}")
    os.utime(root / STRAY, (1798005187, 1798005187))
    what, decide, command = _way_out(_run(root, stubs))
    assert what == ("phase -0.3 way out: yours to settle: = (last changed: 2026-12-23T05:53Z). Leave the other blocked "
                    "paths to the pull. Look first: git status --short -- =; git diff HEAD -- = (?? is a new file: open it)"), what
    assert decide.startswith("Your own work, for this goal or a commit you put off: commit it. Another session's: leave it."), decide
    assert command == CLEAR_STRAY
    assert "phase -0.3 way out:" in RARE.read_text(encoding="utf-8"), "the section lost the line it points at"


def test_a_blocked_path_deleted_here_is_named_as_deleted(tmp_path):
    root, stubs = _blocked_root(tmp_path, "8 2026-12-24T07:38:02 dirty-defer\n", f"{STRAY} {LEDGER}")
    (root / STRAY).unlink()
    what, _, command = _way_out(_run(root, stubs))
    assert "yours to settle: = (last changed: deleted)" in what, what
    assert command == CLEAR_STRAY


@pytest.mark.parametrize("streak,blocked,changed", [
    ("8 2026-12-24T07:38:02 dirty-defer\n", LEDGER, ()),                            # the pull's own work
    ("8 2026-12-24T07:38:02 conflict-abort\n", f"{STRAY} {LEDGER}", ()),            # own-merge start resolves a conflict
    ("8 2026-12-24T07:38:02 durable-crossagent-defer\n", f"{STRAY} {LEDGER}", ()),  # clearing destroys a partner's rows
    ("1 2026-12-24T07:38:02 dirty-defer\n", f"{STRAY} {LEDGER}", ()),               # one defer can end by itself
    ("8 2026-12-24T07:38:02 dirty-defer\n", "Updating 1a2b3c4..5d6e7f8", ()),       # git's message named no path
    # "my notes.md" blocks and notes.md does not: a name split at its space must not send that file away
    ("8 2026-12-24T07:38:02 dirty-defer\n", "my notes.md", ("my notes.md", "notes.md")),
    ("8 2026-12-24T07:38:02 dirty-defer\n", "agents/bravo/my file", ("agents/bravo/my file", "file")),
    ("8 2026-12-24T07:38:02 dirty-defer\n", f"{STRAY} my notes.md", ("my notes.md", "notes.md")),
], ids=["stores-only", "conflict", "durable", "first-defer", "unparsed", "split-name", "split-store-name", "split-after-a-whole-name"])
def test_no_command_is_printed_where_it_would_be_the_wrong_one(tmp_path, streak, blocked, changed):
    root, stubs = _blocked_root(tmp_path, streak, blocked, *changed)
    assert _way_out(_run(root, stubs)) == []


def test_the_printed_way_out_run_as_printed_merges_main(tmp_path):
    """The incident in a real clone: main deleted the stray file this checkout had changed, and two ledgers hold
    uncommitted rows. Two pulls defer. The printed command then merges, keeps the ledgers' rows and a copy of the file."""
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    origin, other, kept = tmp_path / "origin.git", tmp_path / "other", tmp_path / "kept"
    own = f"agents/{AGENT}/health/2026-12-24.jsonl"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True, capture_output=True)
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "exclude").write_text("/core/\n/world/\n/meta/\n/agents/*/sessions/\n/agents/*/temp/\n", encoding="utf-8")
    for key, val in (("user.name", "t"), ("user.email", "t@t"), ("commit.gpgsign", "false")):
        _git_in(root, "config", key, val)
    for rel, text in ((".gitattributes", "agents/*/health/*.jsonl merge=union\nagents/*/skill-invocations.jsonl merge=union\n"),
                      (STRAY, ""), (own, '{"r": 0}\n'), (LEDGER, '{"r": 0}\n')):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode("utf-8"))
    _git_in(root, "add", "-A")
    _git_in(root, "commit", "-qm", "base")
    _git_in(root, "remote", "add", "origin", str(origin))
    _git_in(root, "push", "-q", "-u", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, capture_output=True)
    _git_in(other, "rm", "-q", "--", STRAY)
    for rel in (own, LEDGER):
        (other / rel).write_bytes(b'{"r": 0}\n{"r": "theirs"}\n')
    _git_in(other, "commit", "-qam", "drop the stray file")
    _git_in(other, "push", "-q", "origin", "main")
    (root / STRAY).write_bytes(b"1\n")
    for rel in (own, LEDGER):
        (root / rel).write_bytes(b'{"r": 0}\n{"r": "ours"}\n')

    # The two real scripts, pointed at this clone: the preamble and the printed command call them by these paths.
    scripts, real = root / "core" / "scripts", (REPO / "core" / "scripts").as_posix()
    (scripts / "iteration-push.sh").write_text(
        f'#!/usr/bin/env bash\nexec bash "{real}/iteration-push.sh" --repo "{root.as_posix()}" --fetch-interval-min 0 "$@"\n',
        encoding="utf-8")
    (scripts / "worker-own-merge.sh").write_text(
        f'#!/usr/bin/env bash\nexport WORKER_OWN_MERGE_REPO="{root.as_posix()}" WORKER_OWN_MERGE_ARCHIVE_ROOT="{kept.as_posix()}"\n'
        f'exec bash "{real}/worker-own-merge.sh" "$@"\n', encoding="utf-8")

    first, second = _run(root, stubs), _run(root, stubs)
    assert _way_out(first) == [], first.stdout
    command = _way_out(second)[-1]
    assert command == CLEAR_STRAY
    assert _git_in(root, "merge-base", "--is-ancestor", "origin/main", "HEAD", check=False).returncode == 1
    env = {k: v for k, v in os.environ.items() if k not in ("PROJECT_ROOT", "CORE_ROOT", "MIND_AGENT_DIR", "BODY_WM_PATH")}
    env.update(STORAGE_BACKEND="local", MIND_AGENT=AGENT, MIND_SID=SID)
    typed = tmp_path / "typed.sh"
    typed.write_text(command + "\n", encoding="utf-8")
    done = subprocess.run(bash_cmd(str(typed)), cwd=str(root), env=env, capture_output=True, encoding="utf-8", timeout=180)
    assert done.returncode == 0, done.stderr
    assert _git_in(root, "merge-base", "--is-ancestor", "origin/main", "HEAD", check=False).returncode == 0, done.stderr
    assert not (root / STRAY).exists()
    for rel in (own, LEDGER):
        rows = (root / rel).read_text(encoding="utf-8")
        assert '"ours"' in rows and '"theirs"' in rows, (rel, rows)
    [copy] = kept.glob("checkout-leftovers-*/=.worktree")
    assert copy.read_bytes() == b"1\n"
    assert "integrate streak" not in _run(root, stubs).stdout


def _open_merge(root: Path, *, resolved: bool, own: bool) -> None:
    """A REAL open merge in the staged root's git dir: f.py conflicts, so MERGE_HEAD stays, and s.jsonl
    merged cleanly and then took a new unstaged row (a store write during the merge, as on the measured
    Body): modified, never unmerged. resolved: f.py is fixed and added, the merge still uncommitted.
    own: own-merge start's recorded path list exists."""
    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                               "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root), *args],
                              check=check, capture_output=True, encoding="utf-8")
    f, s = root / "f.py", root / "s.jsonl"
    git("init", "-q")
    f.write_text("x = 0\n", encoding="utf-8")
    s.write_text('{"r": 0}\n', encoding="utf-8")
    git("add", "f.py", "s.jsonl")
    git("commit", "-qm", "base")
    main = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git("checkout", "-qb", "other")
    f.write_text("x = 2\n", encoding="utf-8")
    s.write_text('{"r": 0}\n{"r": 1}\n', encoding="utf-8")
    git("commit", "-qam", "theirs")
    git("checkout", "-q", main)
    f.write_text("x = 1\n", encoding="utf-8")
    git("commit", "-qam", "ours")
    assert git("merge", "other", check=False).returncode != 0
    assert (root / ".git" / "MERGE_HEAD").is_file()
    with s.open("a", encoding="utf-8") as fh:
        fh.write('{"r": 2}\n')
    assert git("status", "--porcelain").stdout.count("MM s.jsonl") == 1
    if resolved:
        f.write_text("x = 1\ny = 2\n", encoding="utf-8")
        git("add", "f.py")
    if own:
        (root / ".git" / "OWN_MERGE_PATHS").write_text("f.py\n", encoding="utf-8")


@pytest.mark.parametrize("resolved,own,unmerged,opened",
                         [(False, False, "f.py", "by hand"), (True, True, "none", "by own-merge start")])
def test_an_open_merge_is_named_every_cycle_and_raises_the_escalation(tmp_path, resolved, own, unmerged, opened):
    """2026-11-28: a Body sat 12.8 h mid-merge. No commit or pull could land, the pull only logged it,
    own-merge start refused it, and each cycle printed only the streak. Every cycle now names the open
    merge with the paths still unmerged, and it raises the escalation even with no streak at all."""
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    _open_merge(root, resolved=resolved, own=own)
    cp = _run(root, stubs)
    assert cp.returncode == 0, cp.stderr
    named = [ln for ln in cp.stdout.splitlines() if ln.startswith("phase -0.3 open merge: MERGE_HEAD ")]
    assert len(named) == 1, cp.stdout
    assert f", opened {opened} 0h ago, unmerged: {unmerged} -- " in named[0], named[0]
    assert named[0].endswith("-- no commit or pull lands until it closes"), named[0]
    assert "integrate streak" not in cp.stdout  # the open merge alone raised it
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=SELECT escalation=yes -- first Read "), last
    assert '"Merge escalation"' in last
    assert '"phase -0.3 open merge:"' in RARE.read_text(encoding="utf-8"), "the section lost the branch the line names"


def test_a_box_that_predates_the_pull_flag_says_so_and_continues(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    _set(stubs, "product-repo-freshness.py", err="error: unrecognized arguments: --pull\n", rc=2)
    cp = _run(root, stubs)
    assert "this box predates --pull" in cp.stdout
    assert _last(cp).startswith("PREAMBLE_NEXT=SELECT -- "), _last(cp)


def test_the_product_pull_phase_is_bounded_and_a_slow_pull_detaches(tmp_path):
    """: the product-pull phase must not run unbounded. On a box where the
    pull outlives its budget the phase is NOT killed: it stays detached, keeps writing
    the SAME output file, and the directive says so -- the model reads the log instead
    of the whole preamble blowing the 600 s foreground cap (measured: 81-87 repos at
    ~7 s/repo on the Windows desktop box, 2026-12-10)."""
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "active")
    src = (REPO / "core" / "scripts" / "worker-cycle-preamble.sh").read_text(encoding="utf-8")
    assert "run_bounded product-pull" in src, "the product-pull phase lost its bounded wrapper"
    assert "run product-pull" not in src, "the product-pull phase is unbounded again"
    # Budget: the default must leave the WHOLE preamble inside the 600 s foreground cap.
    assert 'PULL_BUDGET="${WORKER_CYCLE_PULL_BUDGET:-480}"' in src, "the pull budget default moved"
    # Fast budget, and a stub that outlives it: the phase detaches, the directive names
    # the log, and the other phases still ran (the stub keeps writing after we check).
    _set(stubs, "product-repo-freshness.py", out="the slow pull is not done\n")
    (stubs / "product-repo-freshness.py.sleep").write_text("3\n", encoding="utf-8")
    env_extra = {"WORKER_CYCLE_PULL_BUDGET": "1"}
    cp = _run(root, stubs, env_extra=env_extra)
    assert "phase -0.25 product-repo-freshness --pull: rc=124" in cp.stdout
    assert "STILL RUNNING detached" in cp.stdout
    assert _calls(stubs) == PHASES, "the detached pull must not skip the other phases"
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=SELECT pull=detached -- "), last
    assert "phase -0.25 product-pull is STILL RUNNING detached" in last


@pytest.mark.parametrize("state", ["a-state-this-gate-never-heard-of", None])
def test_an_unknown_state_or_a_missing_manifest_resolves_toward_running(tmp_path, state):
    root, sdir, stubs = _stage(tmp_path)
    if state is not None:
        _manifest(sdir, state)
    cp = _run(root, stubs)
    assert _calls(stubs) == PHASES
    assert _last(cp).startswith("PREAMBLE_NEXT=SELECT -- "), _last(cp)


@pytest.mark.parametrize("sentinel,half", [(True, "the recency half only"), (False, "then the identity half")])
def test_the_light_prime_sentinel_decides_which_half_is_named(tmp_path, sentinel, half):
    root, sdir, stubs = _stage(tmp_path)
    if sentinel:
        (sdir / "light-prime-done").write_text("", encoding="utf-8")
    cp = _run(root, stubs)
    assert half in _last(cp), _last(cp)


def test_each_phase_output_is_kept_in_the_session_scratch_home(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    _set(stubs, "agent-watchdog.py", out="watchdog said this\n")
    cp = _run(root, stubs)
    keep = root / "agents" / AGENT / "temp" / "scratch" / SID / "preamble"
    assert (keep / "watchdog.out").read_text(encoding="utf-8") == "watchdog said this\n"
    assert "phase -0.2 agent-watchdog --tick: rc=0 | watchdog said this" in cp.stdout
    assert any(ln.startswith("full phase output: ") and ln.endswith(f"/temp/scratch/{SID}/preamble")
               for ln in cp.stdout.splitlines())


def test_an_unbound_session_keeps_nothing_and_says_the_escalation_check_did_not_run(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    cp = _run(root, stubs, sid="")
    assert "phase -0-stop: no-stop-or-unreadable:sid=EMPTY" in cp.stdout
    assert _calls(stubs) == PHASES
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=SELECT escalation=unchecked -- first run "
                           "bash core/scripts/iteration-push.sh --no-push"), last
    assert not (root / "agents" / AGENT / "temp").exists()


def test_a_script_that_stops_early_still_ends_on_a_directive(tmp_path):
    root, sdir, stubs = _stage(tmp_path)
    (root / "core" / "scripts" / "_paths.sh").unlink()
    cp = _run(root, stubs)
    assert cp.returncode == 0, cp.stderr
    last = _last(cp)
    assert last.startswith("PREAMBLE_NEXT=MANUAL -- "), (cp.stdout, cp.stderr)
    assert '"The preamble by hand"' in last and _by_hand(), last
    assert _calls(stubs) == []


def _by_hand() -> str:
    """The rare-branches convention's "The preamble by hand" section, the MANUAL fallback."""
    text = RARE.read_text(encoding="utf-8")
    start = text.index("\n## The preamble by hand")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def _phase_steps() -> list[str]:
    """Each phase the script runs, as the Bash step that runs it by hand."""
    steps = ['Bash: py -3 core/scripts/body-manifest.py park-due --sid "$MIND_SID" --agent "$MIND_AGENT"']
    return steps + [f"Bash: {'py -3' if p.split()[0].endswith('.py') else 'bash'} core/scripts/{p}" for p in PHASES]


def test_every_phase_command_is_still_the_by_hand_lists_in_its_order(tmp_path):
    by_hand = _by_hand()
    root, sdir, stubs = _stage(tmp_path)
    _manifest(sdir, "parked")
    _set(stubs, "body-manifest.py", rc=0)
    _run(root, stubs)
    assert _calls(stubs) == [PARK_DUE] + PHASES
    positions = []
    for step in _phase_steps():
        assert step in by_hand, f"the by-hand preamble no longer runs {step!r}"
        positions.append(by_hand.index(step))
    assert positions == sorted(positions), "the script's phase order no longer matches the by-hand list's"
    for token in ("'closed-pending-merge'", "'merged'", "'closed-stale'", "— ESCALATION REQUIRED (g-"):
        assert token in by_hand, f"the by-hand preamble no longer names {token!r}"


def test_the_skill_runs_the_script_once_and_no_phase_step_by_hand():
    skill = SKILL.read_text(encoding="utf-8")
    call = "Bash: bash core/scripts/worker-cycle-preamble.sh"
    claim = "Bash: py -3 core/scripts/worker_execute.py claim-top --top 10"
    assert skill.count(call) == 1, "the skill must run the preamble script exactly once"
    assert skill.index(call) < skill.index("light-prime-done") < skill.index(claim)
    for step in _phase_steps():
        assert step not in skill, f"a by-hand phase step is still in the skill: {step!r}"
