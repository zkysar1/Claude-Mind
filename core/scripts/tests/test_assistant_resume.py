"""assistant-resume.sh — the re-sync imperative for an assistant session that
continues across a compact or a resume while the clone is BEHIND origin
(g-115-11265).

THE DEFECT. core/config/modes/assistant.md syncs once, on the first read of the
mode file in a session. A session whose context continues across an autocompact
never reads it again; the staleness check is warn-only by contract and
postcompact-restore.sh skips every non-runner. Measured on a production assistant
session: about 11 hours across a compact, "75 commit(s) BEHIND" printed and not
acted on, then a 3-file true content conflict at push time.

WHAT THESE TESTS PIN, on both axes (guard-2319). The imperative FIRES for an IDLE
assistant session on compact/resume when the staleness verdict says BEHIND, and it
STAYS SILENT for every other shape. Each silent case first proves, in the SAME tree,
that the baseline fires, then changes exactly one input — so a silent result cannot
be a script that is simply broken (a refusal-only suite is passed perfectly by a
script that always refuses).

Production shape (guard-920): the hook gets ONE JSON object on stdin and inherits no
MIND_* env. The tree is a tmp PROJECT_ROOT holding VERBATIM copies of the script
under test and its dependencies; nothing here re-implements a gate predicate.

The coupling to local-backend-staleness-check.sh is one phrase, "commit(s) BEHIND".
The integration cases run the REAL check against a real two-clone git fixture, so a
reworded warning turns them red instead of silently turning the imperative off.

WHY THE ORCHESTRATOR IS PINNED STATICALLY. Running sessionstart-orchestrator.sh in a
test spawns the runtime daemon and hijacks daemon.port out from under the live fleet
(test_history_vacuum_worker_wiring.py documents the hazard), so its call-site
properties are pinned by reading the file.

Run: py -3 -m pytest core/scripts/tests/test_assistant_resume.py -v
"""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

AGENT = "resyncagent"
SID = "sid-assistant-0001"
BODY_SID = "sid-body-0002"

IMPERATIVE = "RE-SYNC REQUIRED BEFORE YOUR NEXT EDIT"
# The shape local-backend-staleness-check.sh prints. The integration cases below
# run the real check, so this literal cannot drift from it unnoticed.
BEHIND = "⚠ LOCAL-BACKEND STALENESS: this clone is 75 commit(s) BEHIND origin/main."

# Copied verbatim from the live tree. The staleness check rides along for the
# integration cases; the unit cases never invoke it.
_COPY = [
    "assistant-resume.sh",
    "local-backend-staleness-check.sh",
    "_paths.sh",
    "_platform.sh",
    "_resolve_agent_from_sid.py",
    "_session_binding.py",
    "_agents.py",
    "_paths.py",
    "session-state-get.sh",
    "session-mode-get.sh",
]

ORCH = CORE_SCRIPTS / "sessionstart-orchestrator.sh"
ASSISTANT_MD = CORE_SCRIPTS.parent / "config" / "modes" / "assistant.md"

pytestmark = pytest.mark.skipif(
    not (os.path.isfile(BASH) or shutil.which(BASH)),
    reason="needs a resolvable bash (checked via the same _bash_helpers.BASH the tests invoke)",
)


# ─────────────────────────────── fixture tree ────────────────────────────────


def _agent_dir(root: Path) -> Path:
    return root / _paths.AGENTS_PARENT_DIR / AGENT


def _install(root: Path) -> Path:
    """Lay the hermetic tree into `root` (verbatim script copies + one agent)."""
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in _COPY:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)  # a missing copy must raise
    (_agent_dir(root) / "session").mkdir(parents=True, exist_ok=True)
    world, meta = root / "w", root / "m"
    world.mkdir(exist_ok=True)
    meta.mkdir(exist_ok=True)
    # REQUIRED: resolve_binding refuses an agent dir without a local-paths.conf, so
    # every SID resolves to "" and the script exits at its no-agent branch — which
    # looks exactly like a gate refusing (see test_postcompact_restore_body_guard).
    (_agent_dir(root) / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (world, meta), encoding="utf-8"
    )
    _set_state(root, "IDLE")
    _set_mode(root, "assistant")
    _bind(root, SID, "assistant")
    return root


@pytest.fixture
def fake_repo(tmp_path):
    return _install(tmp_path)


def _set_state(root: Path, state: str) -> None:
    (_agent_dir(root) / "session" / "agent-state").write_text(state + "\n", encoding="utf-8")


def _set_mode(root: Path, mode) -> None:
    f = _agent_dir(root) / "session" / "agent-mode"
    if mode is None:
        f.unlink()
    else:
        f.write_text(mode + "\n", encoding="utf-8")


def _bind(root: Path, sid: str, mode: str) -> Path:
    """Phase-2.6 binding; `session_id` is REQUIRED or the SID resolves to no agent."""
    d = _agent_dir(root) / _paths.SESSIONS_DIRNAME / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "binding.yaml").write_text(
        "session_id: %s\nagent: %s\nmode: %s\n"
        "started_at: '2026-10-29T04:00:00'\nstarted_by: claude-code\n" % (sid, AGENT, mode),
        encoding="utf-8",
    )
    return d


def _fork_wm(root: Path, sid: str) -> None:
    """Only a worker Body forks a per-session working-memory.yaml."""
    (_agent_dir(root) / _paths.SESSIONS_DIRNAME / sid / "working-memory.yaml").write_text(
        "slots: {}\n", encoding="utf-8"
    )


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.pop("ASSISTANT_RESUME_STALENESS_OUT", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # the "writes nothing" case must not see .pyc
    env.update(extra)
    return env


def _argv(root: Path):
    # BASH + .as_posix(), never a bare "bash" / str(Path) (guard-580/581).
    return [BASH, (root / "core" / "scripts" / "assistant-resume.sh").as_posix()]


def _run(root, payload, staleness=BEHIND, **extra_env):
    """Invoke the script as the orchestrator does: JSON on stdin, verdict in env."""
    env = _env(**extra_env)
    if staleness is not None:
        env["ASSISTANT_RESUME_STALENESS_OUT"] = staleness
    if not isinstance(payload, str):
        payload = json.dumps(payload)
    return subprocess.run(
        _argv(root), input=payload, capture_output=True, encoding="utf-8",
        errors="replace", env=env, timeout=60,
    )


def _compact(sid=SID, source="compact"):
    return {"session_id": sid, "source": source}


def _assert_fires(root, payload=None, **kw):
    r = _run(root, _compact() if payload is None else payload, **kw)
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert IMPERATIVE in r.stdout, (r.stdout, r.stderr)
    return r


def _assert_silent(root, payload=None, **kw):
    # `is None`, not `or`: an EMPTY payload is a case under test, not "no payload".
    r = _run(root, _compact() if payload is None else payload, **kw)
    assert r.returncode == 0, (r.returncode, r.stderr)  # a refusal is a clean skip
    assert IMPERATIVE not in r.stdout, r.stdout
    assert r.stdout.strip() == "", r.stdout
    return r


# ──────────────────────────── axis 1: it FIRES ──────────────────────────────


def test_compact_behind_idle_assistant_is_told_to_resync(fake_repo):
    """Outcome 1: the session is shown an imperative it must act on before its next
    edit — and the imperative carries the constraints the goal fixes."""
    r = _assert_fires(fake_repo)
    out = r.stdout
    assert "iteration-push.sh --no-push" in out, out
    # The shell prints the root with forward slashes on Windows; as_posix() is str() elsewhere.
    assert fake_repo.as_posix() in out, "the command must name the clone root it runs in"
    assert "BEFORE you Edit, Write or commit" in out, out
    assert "git pull --ff-only" in out and "rebase" in out and "guard-1863" in out, out
    assert "tell the user" in out, out


def test_resume_source_is_covered_too(fake_repo):
    """A --resume re-opens the old context without re-reading the mode file."""
    _assert_fires(fake_repo, _compact(source="resume"))


def test_landed_worker_assistant_is_covered(fake_repo):
    """A worker Body whose /stop LANDED it as an assistant is an assistant session
    now. It forks a working-memory.yaml and reports its OWN binding mode while the
    agent-wide file says autonomous — so this fires only if the script asks the
    canonical effective-mode reader instead of reading agent-mode itself."""
    _set_mode(fake_repo, "autonomous")
    _bind(fake_repo, BODY_SID, "assistant")
    _fork_wm(fake_repo, BODY_SID)
    _assert_fires(fake_repo, _compact(sid=BODY_SID))


# ─────────────────────────── axis 2: it STAYS SILENT ───────────────────────────


@pytest.mark.parametrize("source", ["startup", "clear", ""])
def test_a_fresh_context_is_left_to_the_mode_file(fake_repo, source):
    """startup/clear start a context that re-reads assistant.md, which syncs."""
    _assert_fires(fake_repo)  # baseline in this tree
    _assert_silent(fake_repo, _compact(source=source))


def test_a_running_loop_stands_the_imperative_down(fake_repo):
    """OBSERVER discipline (assistant.md, guard-135/340): while the loop is RUNNING
    its own iteration-push keeps the tree current, and an observer must not race it."""
    _assert_fires(fake_repo)
    _set_state(fake_repo, "RUNNING")
    _assert_silent(fake_repo)


@pytest.mark.parametrize("mode", ["autonomous", "reader", None])
def test_only_assistant_mode_gets_it(fake_repo, mode):
    """reader writes nothing; autonomous IS the loop; an absent agent-mode file is
    the reader default."""
    _assert_fires(fake_repo)
    _set_mode(fake_repo, mode)
    _assert_silent(fake_repo)


def test_a_live_worker_body_is_not_an_assistant(fake_repo):
    """The control for the landed-worker case: same forked WM, binding still
    autonomous, so it keeps the loop's own per-cycle sync."""
    _set_mode(fake_repo, "autonomous")
    _bind(fake_repo, BODY_SID, "assistant")
    _fork_wm(fake_repo, BODY_SID)
    _assert_fires(fake_repo, _compact(sid=BODY_SID))
    _bind(fake_repo, BODY_SID, "autonomous")
    _assert_silent(fake_repo, _compact(sid=BODY_SID))


@pytest.mark.parametrize(
    "verdict",
    [
        pytest.param(None, id="no-verdict-handed-in"),
        pytest.param("", id="check-silent-current"),
        pytest.param(
            "⚠ LOCAL-BACKEND STALENESS: NOT MEASURED — could not reach 'origin'.",
            id="not-measured-is-not-behind",
        ),
        pytest.param(
            "⚠ ANOTHER MACHINE HAS PUSHED: unlanded commits in the last 120m authored by: p@x",
            id="peer-push-alone-is-not-behind",
        ),
    ],
)
def test_only_a_behind_verdict_triggers_it(fake_repo, verdict):
    _assert_fires(fake_repo)
    _assert_silent(fake_repo, staleness=verdict)


def test_an_unbound_sid_is_silent(fake_repo):
    _assert_fires(fake_repo)
    _assert_silent(fake_repo, _compact(sid="sid-never-bound-9999"))


def test_a_payload_without_a_session_id_is_a_diagnosed_skip(fake_repo):
    r = _assert_silent(fake_repo, {"source": "compact"})
    assert "no session_id on stdin" in r.stderr, r.stderr


@pytest.mark.parametrize("payload", ["", "not json at all", "[]"])
def test_garbage_payloads_are_clean_skips(fake_repo, payload):
    _assert_fires(fake_repo)
    _assert_silent(fake_repo, payload)


def test_it_writes_nothing(fake_repo):
    """Contract: stdout only. In particular never running-session-id /
    latest-session-id, which are runner-owned (guard-340)."""

    def snap():
        return {
            p.relative_to(fake_repo).as_posix(): hashlib.sha1(p.read_bytes()).hexdigest()
            for p in sorted(fake_repo.rglob("*"))
            if p.is_file()
        }

    # The ONE exemption: sourcing _platform.sh memoizes platform detection into
    # core/scripts/.platform-memo.sh on a tree's first run (every tree that has ever
    # started a session already has it). It is the sibling's file, so it is named
    # here instead of hidden behind a warm-up run — a warm-up would also absorb a
    # write this script makes on ITS first run (mutation M7 in the closure: a
    # truncate of running-session-id slipped through that design).
    fresh = snap()
    _assert_fires(fake_repo)
    first = snap()
    changed = {k for k in first if fresh.get(k) != first[k]}
    assert changed <= {"core/scripts/.platform-memo.sh"}, changed
    _assert_fires(fake_repo)
    assert snap() == first


# ───────────────────────── bounded stdin ( class) ───────────────────


def _spawn_never_eof(root, bound):
    kw = {"start_new_session": True} if hasattr(os, "killpg") else {}
    return subprocess.Popen(
        _argv(root), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        env=dict(_env(ASSISTANT_RESUME_STDIN_TIMEOUT_S=bound), ASSISTANT_RESUME_STALENESS_OUT=BEHIND),
        **kw,
    )


def _reap(p):
    if p.poll() is None:
        if hasattr(os, "killpg"):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            p.kill()
    try:
        p.stdin.close()
    except Exception:
        pass
    p.wait(timeout=10)
    return p.stdout.read(), p.stderr.read()


def _wait(p, bound):
    t0 = time.time()
    while p.poll() is None and time.time() - t0 < bound:
        time.sleep(0.1)
    return time.time() - t0


def test_a_never_eof_stdin_is_bounded_and_says_so(fake_repo):
    p = _spawn_never_eof(fake_repo, "2")
    try:
        elapsed = _wait(p, 20.0)
        still_running = p.poll() is None
    finally:
        out, err = _reap(p)
    assert not still_running, "still blocked on a never-EOF stdin: the unbounded read is back"
    assert elapsed < 10.0, "exited, but took %.1fs; the 2s bound was not honored" % elapsed
    assert p.returncode == 0, (p.returncode, err)  # fail open
    assert "did not reach EOF" in err, err
    assert IMPERATIVE not in out, out


def test_discrimination_the_unbounded_read_really_blocks(fake_repo):
    """With the bound pushed to an hour the child must STILL be blocked at the
    window; if it exits early the previous test's exit was not the bound's doing."""
    p = _spawn_never_eof(fake_repo, "3600")
    try:
        _wait(p, 3.0)
        blocked = p.poll() is None
    finally:
        _reap(p)
    assert blocked, "exited within 3s despite a 3600s bound: the never-EOF case reads nothing"


# ─────────── integration: the REAL staleness check feeds the REAL script ─────────


def _git_ready() -> bool:
    try:
        r = subprocess.run(
            [BASH, "-c", "command -v git >/dev/null && timeout 1 true"],
            capture_output=True, timeout=30,
        )
        return r.returncode == 0
    except Exception:
        return False


needs_git = pytest.mark.skipif(not _git_ready(), reason="needs git and a GNU-style timeout in bash")


def _git(cwd, *args, email="me@box-a", date=None):
    env = dict(
        os.environ,
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t", GIT_COMMITTER_NAME="t",
        GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email,
    )
    if date is not None:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    r = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, (args, r.stdout, r.stderr)
    return r.stdout


@pytest.fixture
def behind_clone(tmp_path):
    """A clone whose origin has 3 commits it lacks, authored by a different box."""
    return _make_behind_clone(tmp_path)


@pytest.fixture
def stale_behind_clone(tmp_path):
    """The same, but the newest commit the clone holds from origin is three days old.
    Its own subdirectory, so one test can hold both clones."""
    (tmp_path / "stale").mkdir()
    return _make_behind_clone(tmp_path / "stale",
                              base_date="@%d +0000" % (int(time.time()) - 3 * 86400))


def _make_behind_clone(tmp_path, base_date=None):
    origin, seed, clone = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "clone"
    _git(tmp_path, "init", "--bare", str(origin))
    _git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(origin), str(seed))
    _git(seed, "checkout", "-b", "main")
    (seed / "f.txt").write_text("0\n", encoding="utf-8")
    _git(seed, "add", "f.txt")
    _git(seed, "commit", "-m", "base", date=base_date)
    _git(seed, "push", "-u", "origin", "main")
    _git(tmp_path, "clone", str(origin), str(clone))
    _git(clone, "config", "user.email", "me@box-a")
    for i in range(3):
        (seed / "f.txt").write_text("%d\n" % (i + 1), encoding="utf-8")
        _git(seed, "commit", "-am", "peer %d" % i, email="peer@box-b")
    _git(seed, "push", "origin", "main")
    return _install(clone)


def _real_check(root, threshold, backend="local", **extra_env):
    # cwd is the clone root, as in the production hook (the harness runs it from the
    # project dir). It is load-bearing: the check builds FETCH_HEAD from `git -C
    # <root> rev-parse --git-dir`, which prints a RELATIVE `.git`, so its fetch
    # throttle reads the cwd repo's FETCH_HEAD. Run from another repo with a recent
    # fetch (this test run's own cwd, measured 2026-10-29: `_last` came from that
    # repo, THROTTLED=1, BEHIND=0) and it reports a confident zero for a clone that
    # is 3 commits behind.
    r = subprocess.run(
        [BASH, (root / "core" / "scripts" / "local-backend-staleness-check.sh").as_posix()],
        cwd=str(root), capture_output=True, encoding="utf-8", errors="replace", timeout=60,
        env=_env(STORAGE_BACKEND=backend, LOCAL_STALENESS_BEHIND_THRESHOLD=str(threshold),
                 **extra_env),
    )
    return r


@needs_git
def test_the_real_check_behind_line_triggers_the_imperative(behind_clone):
    """The pinned coupling. If the check's wording changes, THIS goes red; without it
    the imperative would just stop appearing and nothing would say so."""
    check = _real_check(behind_clone, threshold=2)
    assert check.returncode == 0, (check.returncode, check.stderr)  # warn-only
    assert "commit(s) BEHIND" in check.stdout, (
        "the staleness check did not report BEHIND for a clone 3 commits behind: "
        "%r / %r" % (check.stdout, check.stderr)
    )
    _assert_fires(behind_clone, staleness=check.stdout)


@needs_git
def test_a_check_below_its_threshold_leaves_the_imperative_silent(behind_clone):
    """The control: same clone, same 3 commits behind, but the check's own threshold
    says that is not worth a warning — and the imperative follows the check, not git."""
    check = _real_check(behind_clone, threshold=10)
    assert check.returncode == 0, (check.returncode, check.stderr)
    assert "commit(s) BEHIND" not in check.stdout, check.stdout
    _assert_silent(behind_clone, staleness=check.stdout)


@needs_git
def test_an_own_cloud_clone_days_behind_triggers_the_imperative(stale_behind_clone):
    """Own-cloud syncs the stores through the cloud, never the framework code: a clone
    whose newest commit from origin is three days old prints the BEHIND line, and the
    imperative follows it. The check used to return before measuring on own-cloud."""
    check = _real_check(stale_behind_clone, threshold=2, backend="own-cloud")
    assert check.returncode == 0, (check.returncode, check.stderr)
    assert "FRAMEWORK STALENESS" in check.stdout, (check.stdout, check.stderr)
    assert "3 commit(s) BEHIND" in check.stdout, check.stdout
    _assert_fires(stale_behind_clone, staleness=check.stdout)


@needs_git
def test_an_own_cloud_clone_that_merged_recently_stays_silent(behind_clone, stale_behind_clone):
    """The control: the same 3 commits behind at the same threshold, but the newest commit
    the clone holds is minutes old, the state of a loop box between two merges. The stale
    clone fires in the same run, so the silence is the age gate and not a dead check."""
    assert "commit(s) BEHIND" in _real_check(stale_behind_clone, threshold=2, backend="own-cloud").stdout
    check = _real_check(behind_clone, threshold=2, backend="own-cloud")
    assert check.returncode == 0, (check.returncode, check.stderr)
    assert check.stdout.strip() == "", check.stdout
    _assert_silent(behind_clone, staleness=check.stdout)


@needs_git
def test_the_own_cloud_age_gate_reads_the_age(stale_behind_clone):
    """Three days stale, the age gate raised to five days: silent. Read against the case
    above, it is the age of the newest held commit that decides, not the backend alone."""
    assert "commit(s) BEHIND" in _real_check(stale_behind_clone, threshold=2, backend="own-cloud").stdout
    check = _real_check(stale_behind_clone, threshold=2, backend="own-cloud",
                        LOCAL_STALENESS_OWN_CLOUD_LAG_MIN=str(5 * 24 * 60))
    assert check.returncode == 0, (check.returncode, check.stderr)
    assert check.stdout.strip() == "", check.stdout


@needs_git
def test_own_cloud_never_reports_a_peer_push(behind_clone):
    """On own-cloud every box pushes all day, so another machine's recent commits are the
    normal state. Positive control first: the local backend reports the same clone's."""
    local = _real_check(behind_clone, threshold=10)
    assert "ANOTHER MACHINE HAS PUSHED" in local.stdout, (local.stdout, local.stderr)
    check = _real_check(behind_clone, threshold=10, backend="own-cloud")
    assert check.returncode == 0, (check.returncode, check.stderr)
    assert "ANOTHER MACHINE" not in check.stdout, check.stdout


# ───────────────────────── static pins on the wiring ───────────────────────────


def _orch() -> str:
    return ORCH.read_text(encoding="utf-8")


def test_the_orchestrator_hands_the_check_s_verdict_to_the_component():
    text = _orch()
    capture = 'STALENESS_OUT="$(bash "$SCRIPT_DIR/local-backend-staleness-check.sh" || true)"'
    assert capture in text, "Step 2.6 must capture the check's stdout to hand it on"
    call = [ln for ln in text.splitlines() if "assistant-resume.sh" in ln and "bash" in ln]
    assert len(call) == 1, call
    assert 'ASSISTANT_RESUME_STALENESS_OUT="$STALENESS_OUT"' in call[0], call[0]
    assert '"$STDIN_JSON"' in call[0], "the component must see the same payload as every step"
    assert call[0].rstrip().endswith("|| true"), "the step must be fail-open"


def test_capturing_the_verdict_did_not_swallow_the_warning():
    """Anti-vacuity twin: the user-visible warning must still be printed."""
    assert "printf '%s\\n' \"$STALENESS_OUT\"" in _orch()


def test_the_component_runs_after_the_check_before_housekeeping_and_on_resume_too():
    # Since  the source=compact block sits ABOVE the advisory steps and
    # Step 2.7 runs in the detached tail, so file position no longer stands in for
    # either property. Pin the properties themselves.
    text = _orch()
    cap = text.find('STALENESS_OUT="$(bash')
    call = text.find('bash "$SCRIPT_DIR/assistant-resume.sh"')
    gate = text.find('if [ "$SOURCE" = "compact" ]')
    gate_end = text.find("\nfi\n", gate)
    spawn = text.find('"$_ss_bash" "$_ss_self" --maintenance')
    assert -1 not in (cap, call, gate, gate_end, spawn), (cap, call, gate, gate_end, spawn)
    assert cap < call, "the component reads the verdict the check above captured"
    assert not gate < call < gate_end, (
        "inside the source=compact block the component would starve source=resume "
        "(guard-404)")
    assert call < spawn, (
        "the component must run in the hook, before the detached tail that runs "
        "Step 2.7 starts; the tail's stdout is /dev/null")


def test_the_orchestrator_does_not_reimplement_the_component():
    """guard-2676: one component, called — not a second copy of its logic. Comments
    may name the imperative; no executable line may carry its key or its text."""
    code = "\n".join(
        ln for ln in _orch().splitlines() if not ln.lstrip().startswith("#")
    )
    for forbidden in ("commit(s) BEHIND", "RE-SYNC REQUIRED"):
        assert forbidden not in code, "found %r: call assistant-resume.sh instead" % forbidden


def test_assistant_md_names_the_compact_resume_resync():
    """Outcome 3."""
    text = ASSISTANT_MD.read_text(encoding="utf-8")
    sec = text.split("## Session-Start Sync", 1)[1].split("\n## ", 1)[0]
    for needle in ("compact", "resume", "assistant-resume.sh", "RE-SYNC REQUIRED"):
        assert needle in sec, "Session-Start Sync section must mention %r" % needle
