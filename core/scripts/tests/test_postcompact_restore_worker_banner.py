"""A worker Body's post-compaction banner, end to end ().

What it pins. After a compaction a worker Body is told who it is (its binding,
read from its own session files), the goal it holds, and to continue its own
loop. It is NOT told the reducer's things: re-arm the reducer's deadman
sentinel, re-enter /aspirations, or read the agent-wide reasoning snapshot and
execution diary, which belong to the reducer or to another session on the box.

Measured 2026-09-23 on zc-01, worker Body 57c55134. Seven of its compactions got
the reducer's banner. Its first call after six of them was the sentinel re-arm,
and after a stale-anchor one it called Skill(aspirations). With no binding in
any of them, it drifted onto other agents twice right after compactions:
bravo's self.md for its light prime, charlie's session dir for its evidence.
Four more compactions there, and all eight on zc-02, got nothing at all, which
test_postcompact_restore_body_guard.py pins at the hook.

Production shape (guard-920). The hook gets a JSON object on stdin and no
MIND_* env, and on a worker box running-session-id does not exist. The REAL
hook and the REAL restore script run here, copied into a tmp PROJECT_ROOT, so
the Body is detected by the same body_state_path rail production uses. Nothing
re-implements the predicate.
"""
import json
import os
import shutil
import socket
from datetime import datetime, timedelta, timezone
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

AGENT = "bannerworker"
BODY_SID = "sid-body-banner-0001"
RUNNER_SID = "sid-runner-banner-0002"
GOAL = "g-375-04"

# What the reducer's banner shows and a worker's must not. The reducer's goal
# id doubles as the tell for the agent-wide snapshot and diary.
REDUCER_GOAL = "g-999-99"

_COPY = [
    "postcompact-restore.sh",
    "postcompact-restore.py",
    "_paths.sh",
    "_platform.sh",
    "_paths.py",
    "_path_helpers.py",
    "_resolve_agent_from_sid.py",
    "_session_binding.py",
    "_agents.py",
    "worker_stall.py",
    "held_progress.py",
]

# Same resolver the tests invoke; see test_postcompact_restore_body_guard.py for
# why a shutil.which() skip would silently skip on Windows.
pytestmark = pytest.mark.skipif(
    not (os.path.isfile(BASH) or shutil.which(BASH)),
    reason="needs a resolvable bash (checked via the same _bash_helpers.BASH the tests invoke)",
)


@pytest.fixture
def repo(tmp_path):
    """A tmp PROJECT_ROOT: the real hook and restore script, one agent, and the
    reducer's agent-wide state present on purpose, so its absence from a
    worker's banner means something."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in _COPY:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)

    agent_dir = tmp_path / _paths.AGENTS_PARENT_DIR / AGENT
    session = agent_dir / "session"
    session.mkdir(parents=True)
    world = tmp_path / "w"
    meta = tmp_path / "m"
    world.mkdir()
    meta.mkdir()
    # resolve_binding refuses an agent dir with no local-paths.conf.
    (agent_dir / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (world.as_posix(), meta.as_posix()),
        encoding="utf-8")
    _queue(tmp_path, "in-progress")

    (session / "reasoning-snapshot.yaml").write_text(
        "current_reasoning:\n"
        f"  goal: {REDUCER_GOAL} the reducer's goal\n"
        "  next_step: the reducer's next step\n",
        encoding="utf-8")
    (session / "execution-diary.jsonl").write_text(json.dumps({
        "timestamp": "2026-09-23T05:00:00", "goal_id": REDUCER_GOAL,
        "entry_type": "note", "content": "another session's step"}) + "\n",
        encoding="utf-8")
    return tmp_path


def _queue(root: Path, status: str) -> None:
    """The world queue the anchor's live-status check reads."""
    (root / "w" / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-375", "title": "t", "status": "active",
        "goals": [{"id": GOAL, "title": "g", "status": status}]}) + "\n",
        encoding="utf-8")


def _session_dir(root: Path, sid: str) -> Path:
    return root / _paths.AGENTS_PARENT_DIR / AGENT / _paths.SESSIONS_DIRNAME / sid


def _bind(root: Path, sid: str) -> Path:
    """The binding /start writes; `session_id` is required by resolve_binding."""
    d = _session_dir(root, sid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "binding.yaml").write_text(
        "session_id: %s\nagent: %s\nmode: autonomous\n"
        "started_at: '2026-09-23T05:00:00'\nstarted_by: zakcode\n" % (sid, AGENT),
        encoding="utf-8")
    return d


def _worker(root: Path) -> Path:
    """A worker Body: forked working memory, its manifest, and the anchor its
    claim wrote. No running-session-id: a worker box never writes one."""
    d = _bind(root, BODY_SID)
    (d / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    (d / "body-manifest.yaml").write_text(
        "unitKey: %s\nmindKey: %s\nenv_id: local\nrole: worker\n"
        "reducer_sid: remote\nbody_state: active\n" % (BODY_SID, AGENT),
        encoding="utf-8")
    (d / "iteration-checkpoint.json").write_text(json.dumps({
        "goal_id": GOAL, "aspiration_id": "asp-375", "source": "world",
        "phase": "selected", "selected_at": "2026-09-23T11:35:00"}),
        encoding="utf-8")
    return d


def _run(root: Path, sid: str, zakcode=None):
    """Invoke the hook as the harness does: JSON on stdin, no MIND_* env.

    No ZAKCODE_SESSION either unless `zakcode` names one: a resident's banner names scripts where the
    runner's names the loop skill (g-374-3030), and the runner control below must not take the text of
    whichever harness runs the suite. A resident run also drops CLAUDECODE, which would make it no resident.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_") and k != "ZAKCODE_SESSION"}
    if zakcode is not None:
        env.pop("CLAUDECODE", None)
        env["ZAKCODE_SESSION"] = zakcode
    return subprocess.run(
        # BASH, not a bare "bash" (guard-580); .as_posix() (guard-581).
        [BASH, (root / "core" / "scripts" / "postcompact-restore.sh").as_posix()],
        input=json.dumps({"session_id": sid, "source": "compact"}),
        capture_output=True, text=True, env=env, timeout=60)


def _worker_banner(root: Path) -> str:
    _worker(root)
    r = _run(root, BODY_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "post-compaction, worker Body" in r.stdout, (r.stdout, r.stderr)
    return r.stdout


def test_a_worker_is_told_who_it_is(repo):
    """The binding, from the Body's own files, on a box with no runner file and
    no compact-checkpoint.yaml (which a timed-out PreCompact hook leaves stale
    or missing, g-375-03)."""
    out = _worker_banner(repo)
    body = _session_dir(repo, BODY_SID)
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / AGENT
    assert f"agent:          {AGENT}" in out
    assert f"session:        {BODY_SID}" in out
    assert "role:           worker (body_state active, env_id local, reducer_sid remote)" in out
    assert f"{body.as_posix()}/" in out
    assert (body / "working-memory.yaml").as_posix() in out
    assert (agent_dir / "self.md").as_posix() in out
    assert f"You are agent '{AGENT}'" in out


def test_a_worker_is_told_the_goal_it_holds(repo):
    out = _worker_banner(repo)
    assert f"goal_id:       {GOAL}" in out
    assert "phase:         selected" in out
    assert f"CRITICAL: Your in-flight goal is {GOAL}" in out


def test_a_worker_continues_its_own_loop(repo):
    """Not the reducer's re-entry, and not the reducer's deadman sentinel,
    which worker-loop forbids a worker to arm."""
    out = _worker_banner(repo)
    assert "Skill(worker-loop)" in out
    assert "Re-enter /aspirations loop" not in out
    assert "MANDATORY FIRST CALL" not in out
    assert "<<autonomous-loop-dynamic>>" not in out
    assert "/aspirations precheck" not in out
    assert "Phase -0.5" not in out


def test_a_worker_is_not_shown_other_sessions_state(repo):
    """The agent-wide snapshot and diary are the reducer's or another
    session's. test_the_runner_still_gets_the_full_banner is the positive
    control: the same fixture shows them to the runner."""
    out = _worker_banner(repo)
    assert REDUCER_GOAL not in out
    assert "REASONING SNAPSHOT" not in out
    assert "EXECUTION DIARY" not in out


def test_a_stale_anchor_sends_the_worker_to_its_own_select(repo):
    """A closed goal is not resumed, and fresh work comes from worker-loop's
    SELECT, not the reducer's /aspirations precheck + select."""
    _queue(repo, "completed")
    out = _worker_banner(repo)
    assert "STALE ANCHOR" in out
    assert "re-run worker-loop's Phase 1 SELECT to pick fresh work" in out
    assert "/aspirations precheck" not in out


def _recurring(root: Path, status: str, achieved_at) -> None:
    """GOAL as a recurring goal: a close stamps lastAchievedAt and sets the status
    back to pending until the next occurrence is due."""
    goal = {"id": GOAL, "title": "g", "status": status, "recurring": True,
            "achievedCount": 7}
    if achieved_at is not None:
        goal["lastAchievedAt"] = achieved_at
    (root / "w" / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-375", "title": "t", "status": "active", "goals": [goal]}) + "\n",
        encoding="utf-8")


def _recorded_trial(root: Path) -> None:
    (root / _paths.AGENTS_PARENT_DIR / AGENT / "session" / "recorded-occurrence-trial").write_text(
        "", encoding="utf-8")


def test_without_the_trial_a_recorded_occurrence_is_resumed_as_before(repo):
    """The check is on trial: with no trial file the banner says what it said before."""
    _recurring(repo, "pending", "2026-09-23T12:10:00")
    out = _worker_banner(repo)
    assert f"CRITICAL: Your in-flight goal is {GOAL}" in out
    assert "OCCURRENCE ALREADY RECORDED" not in out


def test_a_recorded_occurrence_is_not_resumed(repo):
    """After a recurring close the record reads pending, so the banner told the worker
    to resume the occurrence it had just closed. Measured 2026-11-25: 17 such banners
    on 11 worker Bodies in 3 days, the worst followed by 81 calls and 74 min before the
    next claim. lastAchievedAt after the anchor's selected_at (11:35) is the occurrence
    recorded; the goal block still prints in full."""
    _recurring(repo, "pending", "2026-09-23T12:10:00")
    _recorded_trial(repo)
    out = _worker_banner(repo)
    assert "OCCURRENCE ALREADY RECORDED" in out
    assert f"do NOT run or close {GOAL} again" in out
    assert "re-run worker-loop's Phase 1 SELECT to pick fresh work" in out
    assert f"CRITICAL: Your in-flight goal is {GOAL}" not in out
    assert f"goal_id:       {GOAL}" in out


@pytest.mark.parametrize("status, achieved_at", [
    ("pending", "2026-09-23T11:00:00"),      # recorded before this selection: still open
    ("in-progress", "2026-09-23T12:10:00"),  # a claim holds it: never called recorded
    ("pending", None),                       # never achieved
    ("pending", "not a timestamp"),          # unreadable: no claim made about it
], ids=["achieved-before-selection", "held", "never-achieved", "unparseable"])
def test_an_open_occurrence_is_still_resumed(repo, status, achieved_at):
    """Positive control for the test above: record shapes that do not prove the
    occurrence recorded keep the resume imperative, trial on."""
    _recurring(repo, status, achieved_at)
    _recorded_trial(repo)
    out = _worker_banner(repo)
    assert f"CRITICAL: Your in-flight goal is {GOAL}" in out
    assert "OCCURRENCE ALREADY RECORDED" not in out


def test_the_runner_keeps_its_resume_on_a_recorded_occurrence(repo):
    """The reducer closes a recurring goal in phases that still need the anchor
    (guard-7366), so the check is worker only: the runner's banner, same record,
    still resumes."""
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session" / "running-session-id").write_text(
        RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "session_id: %s\nactive_context: {}\n" % RUNNER_SID, encoding="utf-8")
    (agent_dir / "session" / "iteration-checkpoint.json").write_text(json.dumps({
        "goal_id": GOAL, "aspiration_id": "asp-375", "source": "world",
        "phase": "selected", "selected_at": "2026-09-23T11:35:00"}),
        encoding="utf-8")
    _bind(repo, RUNNER_SID)
    _recurring(repo, "pending", "2026-09-23T12:10:00")
    _recorded_trial(repo)
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert f"CRITICAL: Your in-flight goal is {GOAL}" in r.stdout, (r.stdout, r.stderr)
    assert "OCCURRENCE ALREADY RECORDED" not in r.stdout


def test_the_runner_still_gets_the_full_banner(repo):
    """Positive control, same fixture: the runner (its SID is running-session-id,
    and it forks no working memory) still gets the reducer's banner, agent-wide
    state included."""
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session" / "running-session-id").write_text(
        RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "session_id: %s\nactive_context: {}\n" % RUNNER_SID, encoding="utf-8")
    _bind(repo, RUNNER_SID)
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "=== CONTEXT RESTORED (post-compaction) ===" in out, (out, r.stderr)
    assert "MANDATORY FIRST CALL" in out
    assert "Re-enter /aspirations loop" in out
    assert "REASONING SNAPSHOT" in out and REDUCER_GOAL in out
    assert "worker Body" not in out


def test_a_resident_gets_the_entry_scripts_through_the_real_hook(repo):
    """The runner control above, run as a resident (): the Zak-Code marker set, Claude Code's
    absent. test_postcompact_restore_resident.py calls main() in-process; this one runs the shell wrapper,
    so it fails if the wrapper stops handing its environment to the script it execs."""
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session" / "running-session-id").write_text(
        RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "session_id: %s\nactive_context: {}\n" % RUNNER_SID, encoding="utf-8")
    _bind(repo, RUNNER_SID)
    r = _run(repo, RUNNER_SID, zakcode="resident-sid")
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "=== CONTEXT RESTORED (post-compaction) ===" in out, (out, r.stderr)
    assert "bash core/scripts/compact-restore-slots.sh" in out
    assert "bash core/scripts/iteration-open.sh --apply" in out
    assert "Re-enter /aspirations loop" not in out
    assert "REASONING SNAPSHOT" in out and REDUCER_GOAL in out, "still the reducer's banner, agent-wide state included"
    assert "resident restore" in r.stderr, r.stderr


def _owed_close_rows(root: Path) -> None:
    """The box's agent-wide diary after `iteration-close --phase verify` ran for
    GOAL and nothing after it: the close is owed (g-115-5048)."""
    diary = root / _paths.AGENTS_PARENT_DIR / AGENT / "session" / "execution-diary.jsonl"
    rows = [{"entry_type": kind, "phase": "phase-5-verify", "goal_id": GOAL,
             "content": f"{kind} phase-5-verify", "timestamp": "2026-09-23T11:36:00"}
            for kind in ("phase_start", "phase_end")]
    with open(diary, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


def test_a_worker_is_not_sent_to_finish_the_reducers_close(repo):
    """A worker runs no iteration-close, and sending it to one is the reducer-only
    re-entry guard-517/guard-463 forbid. So the close-owed branch must not reach it,
    even when the box's diary holds a verify row for the goal it anchors."""
    _queue(repo, "completed")
    _owed_close_rows(repo)
    out = _worker_banner(repo)
    assert "STALE ANCHOR" in out
    assert "CLOSE OWED" not in out
    assert "orchestrator-entry-battery" not in out


def test_the_runner_is_told_when_its_close_is_owed(repo):
    """Positive control through the real hook, same fixture: the runner anchors a
    terminal goal whose verify ran and nothing after it. The banner says the close
    is owed, not that the anchor is stale."""
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session" / "running-session-id").write_text(
        RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "session_id: %s\nactive_context: {}\n" % RUNNER_SID, encoding="utf-8")
    (agent_dir / "session" / "iteration-checkpoint.json").write_text(json.dumps({
        "goal_id": GOAL, "aspiration_id": "asp-375", "source": "world",
        "phase": "selected", "selected_at": "2026-09-23T11:35:00"}),
        encoding="utf-8")
    _bind(repo, RUNNER_SID)
    _queue(repo, "completed")
    _owed_close_rows(repo)
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "CLOSE OWED" in out, (out, r.stderr)
    assert ("no phase_end after that verify for "
            "state-update, learning-gate, productivity-check.") in out
    assert "STALE ANCHOR" not in out
    assert "worker Body" not in out


# After a worker /stop (2026-10-07). Measured on the Body that made this change: its
# stop had closed it, and this banner still told it to continue the worker loop and
# to resume the goal the stop had released. Every case below must drop both.

def _stopped(root: Path, *, mode=None, body_state=None) -> Path:
    """The worker above after its /stop armed stop-requested; `mode` is the binding
    its last call wrote (the landing), `body_state` what the stop-hook's close set."""
    d = _worker(root)
    (d / "stop-requested").touch()
    for name, old, new in (("binding.yaml", "mode: autonomous", mode),
                           ("body-manifest.yaml", "body_state: active", body_state)):
        if new is not None:
            text = (d / name).read_text(encoding="utf-8")
            (d / name).write_text(text.replace(old, old.split(":")[0] + ": " + new),
                                  encoding="utf-8")
    return d


def _stopped_banner(root: Path, **kwargs) -> str:
    _stopped(root, **kwargs)
    r = _run(root, BODY_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "continue the worker loop" not in out, out
    assert "IN-FLIGHT GOAL" not in out and GOAL not in out, out
    return out


@pytest.mark.parametrize("mode", ["assistant", "reader"])
def test_a_landed_session_is_told_its_mode(repo, mode):
    out = _stopped_banner(repo, mode=mode, body_state="closed-pending-merge")
    assert f"post-compaction, stopped worker Body, now {mode} mode" in out
    assert f"ACTION: serve the user in {mode} mode" in out
    assert f"core/config/modes/{mode}.md" in out
    agent_wm = repo / _paths.AGENTS_PARENT_DIR / AGENT / "session" / "working-memory.yaml"
    assert f"working memory: {agent_wm.as_posix()} (agent-wide" in out


def test_a_closed_session_that_did_not_land_is_told_how_to_land(repo):
    """A Body closed by a stop from before the landing existed, or by one whose
    landing write failed. The closed set comes from worker_stall, so this also
    fails if that import silently stops resolving."""
    out = _stopped_banner(repo, body_state="closed-pending-merge")
    assert "this worker Body is CLOSED (body_state closed-pending-merge)" in out
    assert f"/stop {AGENT} lands this session" in out


def test_a_stop_in_progress_is_finished_not_resumed_as_work(repo):
    out = _stopped_banner(repo)
    assert "a /stop of this worker Body is in progress" in out
    assert ".claude/skills/stop/SKILL.md" in out and "Step 0.6" in out


# --- the held-goal progress check (held_progress.py, 2026-11-21) ----------------------
#
# A worker held a goal 12.6 h through 14 compactions, never wrote to it, and stopped
# coming back to its cycle top after 1.5 h, so the cycle top alone never sees that case.
# Every compaction passes this banner: it logs each one, and with the trial on it warns
# when the in-flight goal's record has stood still and, at the hand-back count, sends
# the Body to claim-top, which releases it after a fresh read from the store.

def _ago(hours):
    t = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def _held_queue(root: Path, changed_h: float, sid: str = BODY_SID, **extra) -> None:
    (root / "w" / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-375", "title": "t", "status": "active",
        "goals": [{"id": GOAL, "title": "g", "status": "in-progress",
                   "claimed_by_sid": sid, "last_modified": _ago(changed_h), **extra}]}) + "\n",
        encoding="utf-8")


def _logged(root: Path, *hours_ago) -> Path:
    log = _session_dir(root, BODY_SID) / "held-progress-compactions.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("".join(json.dumps({"at": _ago(h)}) + "\n" for h in hours_ago))
    return log


def _trial(root: Path) -> None:
    (root / _paths.AGENTS_PARENT_DIR / AGENT / "session" / "held-progress-trial").write_text(
        "", encoding="utf-8")


def test_every_worker_restore_logs_its_compaction(repo):
    """Logged with the trial off too, so the count is there the moment a Body joins it."""
    _worker_banner(repo)
    out = _worker_banner(repo)
    log = _session_dir(repo, BODY_SID) / "held-progress-compactions.jsonl"
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2
    assert "PROGRESS CHECK" not in out


def test_with_the_trial_on_an_unmoved_record_is_warned_about(repo):
    _trial(repo)
    _held_queue(repo, 5)
    _logged(repo, 4, 3, 2)
    out = _worker_banner(repo)
    assert f"PROGRESS CHECK: {GOAL}, which this session holds" in out, out
    assert "through 4 compactions" in out, "the three logged and this one"
    assert "Your next call, before resuming it" not in out
    assert out.index("PROGRESS CHECK") < out.index("ACTION: continue the worker loop")


def test_at_the_hand_back_count_the_banner_sends_the_body_to_claim_top(repo):
    _trial(repo)
    _held_queue(repo, 5)
    _logged(repo, 6, 4.5, 4, 3.5, 3, 2)
    out = _worker_banner(repo)
    assert "through 6 compactions" in out, "the one before the change does not count"
    assert "Your next call, before resuming it: py -3 core/scripts/worker_execute.py claim-top" in out


def test_without_the_trial_file_the_banner_does_not_warn(repo):
    _held_queue(repo, 5)
    _logged(repo, 4.5, 4, 3.5, 3, 2)
    out = _worker_banner(repo)
    assert "PROGRESS CHECK" not in out and "worker_execute.py claim-top" not in out


@pytest.mark.parametrize("holder, changed_h", [("sid-another-body", 5), (BODY_SID, 0.1)],
                         ids=["another-holder", "written-since"])
def test_a_goal_not_held_here_unchanged_gets_no_progress_check(repo, holder, changed_h):
    _trial(repo)
    _held_queue(repo, changed_h, sid=holder)
    _logged(repo, 4.5, 4, 3.5, 3, 2)
    out = _worker_banner(repo)
    assert "PROGRESS CHECK" not in out


def test_a_record_rewritten_unchanged_still_counts_in_the_banner(repo):
    """2026-11-27: a worker Body re-sent "status in-progress" on its held goal 23 times in 18 h,
    and each write moved last_modified and restarted the count (held_progress.content_base)."""
    _trial(repo)
    _held_queue(repo, 5)
    _logged(repo, 4, 3)
    assert "PROGRESS CHECK" not in _worker_banner(repo), "three compactions: no warning yet"
    _held_queue(repo, 0.1)
    out = _worker_banner(repo)
    assert f"PROGRESS CHECK: {GOAL}, which this session holds" in out, out
    assert "through 4 compactions" in out


def test_a_record_whose_content_moved_restarts_the_banner_count(repo):
    _trial(repo)
    _held_queue(repo, 5)
    _logged(repo, 4, 3)
    _worker_banner(repo)
    _held_queue(repo, 0.1, progress_note="unit 2: the PR merged")
    assert "PROGRESS CHECK" not in _worker_banner(repo)


def test_a_claim_on_a_rehomed_goal_gets_its_progress_check(repo):
    """A same-id rehome leaves a `superseded` pointer in asp-115, first in the file, and the
    live copy elsewhere. The banner read the pointer and never saw the claim: on 2026-11-24
    four Bodies held rehomed goals 1.7 h to 18.5 h with no warning possible."""
    _trial(repo)
    pointer = {"id": "asp-115", "title": "t", "status": "active",
               "goals": [{"id": GOAL, "title": "g", "status": "superseded",
                          "last_modified": _ago(7)}]}
    root = repo / "w" / "aspirations.jsonl"
    root.write_text(json.dumps(pointer) + "\n", encoding="utf-8")
    _logged(repo, 4, 3, 2)
    assert "PROGRESS CHECK" not in _worker_banner(repo), "a lone pointer is no claim"
    _held_queue(repo, 5)
    live = root.read_text(encoding="utf-8")
    root.write_text(json.dumps(pointer) + "\n" + live, encoding="utf-8")
    out = _worker_banner(repo)
    assert f"PROGRESS CHECK: {GOAL}, which this session holds" in out, out
    assert "through 5 compactions" in out, "the three logged, the lone-pointer one and this one"


# --- the freeze (2026-11-24): a note after the first warning does not restart the count -----
#
# zc-08 held  17.6 h through 14 compactions. Fourteen minutes after its second
# warning it wrote "resumed post-compaction, last actions: reads", the count started over,
# and the hand-back came 8.9 h later. With the freeze trial on, the first warning freezes the
# count's base for this claim; a later note still reaches the record for the next holder.

def _freeze_trial(root: Path) -> None:
    (root / _paths.AGENTS_PARENT_DIR / AGENT / "session" / "held-progress-freeze-trial").write_text(
        "", encoding="utf-8")


def _freeze_marker(root: Path) -> Path:
    return _session_dir(root, BODY_SID) / "held-progress-freeze.json"


def test_with_the_freeze_trial_the_first_warning_freezes_the_base(repo):
    _trial(repo)
    _freeze_trial(repo)
    _held_queue(repo, 5)
    _logged(repo, 4, 3, 2)
    out = _worker_banner(repo)
    assert "through 4 compactions" in out and "does not restart" in out, out
    doc = json.loads(_freeze_marker(repo).read_text(encoding="utf-8"))
    assert set(doc) == {GOAL} and doc[GOAL]["claimed_at"] is None


def test_with_the_freeze_trial_a_note_after_the_warning_does_not_restart_the_count(repo):
    _trial(repo)
    _freeze_trial(repo)
    _held_queue(repo, 0.5)  # the Body wrote a note half an hour ago
    _logged(repo, 6.5, 5, 4, 3, 2)
    _freeze_marker(repo).write_text(json.dumps(
        {GOAL: {"since": _ago(7), "claimed_at": None, "at": _ago(3)}}), encoding="utf-8")
    out = _worker_banner(repo)
    assert "through 6 compactions" in out, "five logged after the frozen base and this one"
    # 2026-12-01: the end-unit call first, so the hand-back carries the Body's note; claim-top
    # after it, which hands the goal back without the note only when end-unit did not release it
    assert "Your next call, before resuming it: the end-unit call above, with your note" in out
    assert f"worker_execute.py end-unit {GOAL} --source world --note" in out
    assert "worker_execute.py claim-top --top 10" in out


def test_without_the_freeze_trial_a_note_restarts_the_count_as_before(repo):
    _trial(repo)
    _held_queue(repo, 0.5)
    _logged(repo, 6.5, 5, 4, 3, 2)
    _freeze_marker(repo).write_text(json.dumps(
        {GOAL: {"since": _ago(7), "claimed_at": None, "at": _ago(3)}}), encoding="utf-8")
    out = _worker_banner(repo)
    assert "PROGRESS CHECK" not in out


# --- after a hand-back (2026-11-24): the goal is named as no longer this session's work -----
#
# One worker Body's walk handed  back at 18:32 and it claimed another goal two minutes
# later; of its next 129 calls 60 worked the old goal, whose 61 plan steps read as its work
# after each compaction. Every compaction inside the cooldown names what this box handed back.

def _handed_back(root: Path, goal: str, hours: float, box: str = "") -> None:
    import held_progress
    held_progress.record_handback(root / _paths.AGENTS_PARENT_DIR / AGENT / "session", goal,
                                  box or socket.gethostname(), _ago(hours))


def test_after_a_compaction_a_goal_this_box_handed_back_is_named_not_yours(repo):
    _trial(repo)
    _held_queue(repo, 0.1)
    _handed_back(repo, "g-900-01", 2)
    out = _worker_banner(repo)
    assert "NOT YOURS ANY MORE: this box handed back g-900-01" in out, out
    assert "Remove its steps from your plan" in out
    assert out.index("NOT YOURS") < out.index("ACTION: continue the worker loop")
    assert "PROGRESS CHECK" not in out, "the goal it holds was written to just now"


def test_with_no_goal_held_the_handed_back_goal_is_still_named(repo):
    """The anchor can still name the goal the walk released: the walk had not claimed again."""
    _trial(repo)
    _queue(repo, "pending")
    _handed_back(repo, GOAL, 1)
    out = _worker_banner(repo)
    assert f"NOT YOURS ANY MORE: this box handed back {GOAL}" in out, out


def test_a_handed_back_goal_this_session_holds_again_is_not_named(repo):
    _trial(repo)
    _held_queue(repo, 0.1)
    _handed_back(repo, GOAL, 2)
    assert "NOT YOURS" not in _worker_banner(repo)


@pytest.mark.parametrize("trial, hours, box", [(False, 2, ""), (True, 25, ""), (True, 2, "another-box")],
                         ids=["trial-off", "past-the-cooldown", "another-box"])
def test_no_goal_is_named_off_trial_past_the_cooldown_or_from_another_box(repo, trial, hours, box):
    if trial:
        _trial(repo)
    _held_queue(repo, 0.1)
    _handed_back(repo, "g-900-01", hours, box)
    assert "NOT YOURS" not in _worker_banner(repo)


# --- hours alone never warn (held_progress.py: the time arm, retired 2026-11-26) ----------

def test_six_and_a_half_hours_unmoved_through_two_compactions_gets_no_warning(repo):
    _trial(repo)
    _held_queue(repo, 6.5)
    _logged(repo, 4)
    out = _worker_banner(repo)
    assert "PROGRESS CHECK" not in out and "worker_execute.py claim-top" not in out
