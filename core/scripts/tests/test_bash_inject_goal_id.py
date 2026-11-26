"""test_bash_inject_goal_id.py — regression for .

`world/scripts/product-pr-flow.sh` has read `MIND_GOAL_ID` forward-compatibly
since 2026-08-01, and NOTHING in the tree exported it, so its durable diary row
landed `goal_id: ""` on every entry. That diary is what `stranded-claim-sweep.py
--apply` reads, and the sweep decides PER GOAL — so a merged PR, the strongest
signal a product goal emits, was the one signal it could not attribute. On
2026-08-12 it released a LIVE claim on g-335-1131 mid-execution (bravo, cc-05).

`bash-agent-inject.py` is the widest chokepoint that knows the id: it already
exports MIND_AGENT and MIND_SID before every Bash call. It now also exports
MIND_GOAL_ID, sourced from iteration-checkpoint.json.

Seven contracts, in the order they can silently regress:

  1. A FRESH checkpoint yields `export MIND_GOAL_ID=<id>;` in the prefix.
  2. A STALE checkpoint yields NOTHING. This is the load-bearing one: under
     own-cloud the agent-wide checkpoint is a synced mirror of the reducer's
     box, so a non-forked session can read one days old. Exporting a WRONG goal
     id is strictly worse than exporting none — it misattributes where "" merely
     abstains, which is the exact failure the variable exists to fix.
  3. An ABSENT checkpoint yields nothing and does not crash (fail-open).
  4. A goal_id carrying shell metacharacters is REFUSED — the value is
     interpolated unquoted into the export clause.
  5. When this Body forked a WM, the PER-SESSION checkpoint wins over the
     agent-wide one — the same predicate `_paths.body_state_path` uses.
  6. The AGENT-WIDE checkpoint is shared by every session of the agent that forked
     no working memory, so it names the goal of whichever sibling claimed last
     (g-115-13550). It supplies the id only to the session whose id it carries: a
     sibling's anchor, an unstamped one and one stamped by another box's reducer
     supply nothing. The per-session file needs no stamp.
  7. The writer and the hook agree on the key: what loop-state-save init writes is
     what the hook reads.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "bash_agent_inject_goalid", CORE_SCRIPTS / "bash-agent-inject.py")
bai = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bai)

AGENT = "testagent"
SID = "sid-goalid-0001"
SIB = "sid-goalid-0002"        # a sibling session of the same agent


def _stamp(age_seconds: float) -> str:
    """A naive `selected_at` stamp `age_seconds` in the past (the framework's
    `date +%Y-%m-%dT%H:%M:%S` shape — no zone suffix)."""
    return (datetime.now() - timedelta(seconds=age_seconds)).strftime(
        "%Y-%m-%dT%H:%M:%S")


def _write_ckpt(directory: Path, goal_id: str, selected_at: str,
                session_id: str | None = None) -> None:
    """The agent-wide fixtures below pass session_id=SID so that the gate under test is
    the one named in the test (age, charset, the landed predicate) and not the
    whose-anchor gate of contract 6; the per-session fixtures carry no stamp."""
    directory.mkdir(parents=True, exist_ok=True)
    body = {
        "goal_id": goal_id,
        "aspiration_id": "asp-115",
        "source": "world",
        "phase": "selected",
        "selected_at": selected_at,
    }
    if session_id is not None:
        body["session_id"] = session_id
    (directory / "iteration-checkpoint.json").write_text(json.dumps(body), encoding="utf-8")


def _run_hook(monkeypatch, tmp_root: Path, command: str = "echo hi", sid: str = SID) -> str:
    """Drive main() against a tmp agent root, as session `sid`; return the injected command."""
    monkeypatch.setattr(
        bai, "resolve_binding_with_diagnostics",
        lambda sid, root: (SimpleNamespace(agent=AGENT), None))
    monkeypatch.setattr(bai, "_agent_dir",
                        lambda root, name: tmp_root / name, raising=False)
    monkeypatch.setattr(bai, "_mark_binding_resolved",
                        lambda *a, **k: None, raising=False)
    monkeypatch.setattr(bai, "_log_binding_miss_once",
                        lambda *a, **k: None, raising=False)
    monkeypatch.setattr(bai, "_last_resolved_agent",
                        lambda sid, root: AGENT, raising=False)

    payload = {"session_id": sid, "tool_name": "Bash",
               "tool_input": {"command": command}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    try:
        bai.main()
    except SystemExit:
        pass
    text = out.getvalue().strip()
    if not text:
        return ""
    return json.loads(text)["hookSpecificOutput"]["updatedInput"]["command"]


# --- 1. fresh checkpoint -> exported ---------------------------------------

def test_fresh_checkpoint_exports_goal_id(monkeypatch, tmp_path):
    _write_ckpt(tmp_path / AGENT / "session", "g-115-6003", _stamp(60), session_id=SID)
    cmd = _run_hook(monkeypatch, tmp_path)
    assert "export MIND_GOAL_ID=g-115-6003; " in cmd, (
        "a fresh iteration-checkpoint must supply MIND_GOAL_ID -- this is the "
        "whole point of g-115-6003; without it product-pr-flow diary rows stay "
        f"goal_id=\"\". Got: {cmd!r}")


# --- 2. stale checkpoint -> NOT exported (the load-bearing gate) ------------

def test_stale_checkpoint_does_not_export(monkeypatch, tmp_path):
    # 5 days stale -- the exact shape measured on cc-08 2026-08-12, where the
    # agent-wide mirror named  selected 2026-08-07 while the live
    # per-session file named .
    _write_ckpt(tmp_path / AGENT / "session", "g-001-01", _stamp(5 * 86400), session_id=SID)
    cmd = _run_hook(monkeypatch, tmp_path)
    assert "MIND_GOAL_ID" not in cmd, (
        "a STALE checkpoint must NOT supply a goal id. Under own-cloud the "
        "agent-wide checkpoint is a synced mirror of the reducer's box, so a "
        "non-forked session can read one days old. Misattributing work to the "
        "wrong goal is strictly worse than abstaining -- it is the failure this "
        f"variable exists to fix. Got: {cmd!r}")


def test_freshness_boundary_is_the_declared_constant(monkeypatch, tmp_path):
    """Just inside the window exports; just outside does not. Pins the gate to
    GOAL_ID_MAX_AGE_SEC rather than to whatever a future edit hardcodes."""
    ckdir = tmp_path / AGENT / "session"
    _write_ckpt(ckdir, "g-115-1", _stamp(bai.GOAL_ID_MAX_AGE_SEC - 120), session_id=SID)
    assert "export MIND_GOAL_ID=g-115-1; " in _run_hook(monkeypatch, tmp_path)
    _write_ckpt(ckdir, "g-115-2", _stamp(bai.GOAL_ID_MAX_AGE_SEC + 120), session_id=SID)
    assert "MIND_GOAL_ID" not in _run_hook(monkeypatch, tmp_path)


# --- 3. absent / malformed checkpoint -> fail-open --------------------------

def test_missing_checkpoint_is_silent(monkeypatch, tmp_path):
    (tmp_path / AGENT / "session").mkdir(parents=True, exist_ok=True)
    cmd = _run_hook(monkeypatch, tmp_path)
    assert cmd, "hook must still inject PATH/AGENT/SID with no checkpoint"
    assert "MIND_GOAL_ID" not in cmd
    assert f"export MIND_SID={SID};" in cmd, (
        "the goal-id block must never break the clauses that precede it")


def test_corrupt_checkpoint_is_silent(monkeypatch, tmp_path):
    ckdir = tmp_path / AGENT / "session"
    ckdir.mkdir(parents=True, exist_ok=True)
    (ckdir / "iteration-checkpoint.json").write_text("{not json", encoding="utf-8")
    cmd = _run_hook(monkeypatch, tmp_path)
    assert "MIND_GOAL_ID" not in cmd
    assert f"export MIND_SID={SID};" in cmd


def test_missing_selected_at_is_silent(monkeypatch, tmp_path):
    """No timestamp means the freshness gate cannot be evaluated -- abstain
    rather than export an id of unknown age."""
    ckdir = tmp_path / AGENT / "session"
    ckdir.mkdir(parents=True, exist_ok=True)
    (ckdir / "iteration-checkpoint.json").write_text(
        json.dumps({"goal_id": "g-115-6003", "session_id": SID}), encoding="utf-8")
    cmd = _run_hook(monkeypatch, tmp_path)
    assert "MIND_GOAL_ID" not in cmd


# --- 4. shell-injection safety ---------------------------------------------

def test_goal_id_with_shell_metacharacters_is_refused(monkeypatch, tmp_path):
    """The value is interpolated UNQUOTED into the export clause, so a goal_id
    carrying shell syntax would execute. Every real id is [a-z0-9-]."""
    _write_ckpt(tmp_path / AGENT / "session", "g-1; rm -rf /tmp/x", _stamp(60), session_id=SID)
    cmd = _run_hook(monkeypatch, tmp_path)
    assert "MIND_GOAL_ID" not in cmd, (
        f"a goal_id with shell metacharacters must be refused. Got: {cmd!r}")
    assert "rm -rf" not in cmd


# --- 5. per-session checkpoint wins for a forked Body ----------------------

def test_forked_body_prefers_per_session_checkpoint(monkeypatch, tmp_path):
    """Mirrors _paths.body_state_path: the per-session file wins when this Body
    forked a WM. Pins that the two resolvers cannot drift apart -- the agent-wide
    mirror is precisely the stale one on a worker box."""
    sess = tmp_path / AGENT / "sessions" / SID
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    _write_ckpt(sess, "g-115-6003", _stamp(60))
    # Agent-wide mirror is BOTH fresh and different -- so a pass here proves the
    # per-session file was preferred, not merely that the stale gate fired.
    _write_ckpt(tmp_path / AGENT / "session", "g-999-99", _stamp(60), session_id=SID)

    cmd = _run_hook(monkeypatch, tmp_path)
    assert "export MIND_GOAL_ID=g-115-6003; " in cmd, (
        f"forked Body must read its own per-session checkpoint. Got: {cmd!r}")
    assert "g-999-99" not in cmd
    assert "export BODY_ROLE=worker; " in cmd, (
        "sanity: this fixture is the worker shape, so the body clause must fire "
        "too -- if it does not, the fork predicate never ran and contract 5 is "
        "vacuous")


def test_landed_session_drops_worker_routing_and_goal_id(monkeypatch, tmp_path):
    """A worker /stop's last call rebinds its session to reader or assistant (the
    landing, stop/SKILL.md Step 0.6). From then on it routes like any assistant
    session: no BODY_WM_PATH, no BODY_ROLE, and no MIND_GOAL_ID, neither from the
    checkpoint the stop leaves behind nor from the agent-wide mirror, whose goal
    is the reducer's. The autonomous row is the positive control on the same
    fixture: before the landing, the Body routes and exports as a worker."""
    sess = tmp_path / AGENT / "sessions" / SID
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    _write_ckpt(sess, "g-115-6003", _stamp(60))
    _write_ckpt(tmp_path / AGENT / "session", "g-999-99", _stamp(60), session_id=SID)
    for mode, landed in (("autonomous", False), ("assistant", True), ("reader", True)):
        (sess / "binding.yaml").write_text(
            f"session_id: {SID}\nagent: {AGENT}\nmode: {mode}\n", encoding="utf-8")
        cmd = _run_hook(monkeypatch, tmp_path)
        if landed:
            assert "BODY_WM_PATH" not in cmd and "BODY_ROLE" not in cmd, (mode, cmd)
            assert "MIND_GOAL_ID" not in cmd, (mode, cmd)
            assert f"export MIND_SID={SID};" in cmd, (mode, cmd)
        else:
            assert "export BODY_ROLE=worker; " in cmd, cmd
            assert "export MIND_GOAL_ID=g-115-6003; " in cmd, cmd


# --- 6. the agent-wide file is the session's own only when it carries its id -

def test_a_siblings_agent_wide_checkpoint_is_not_exported(monkeypatch, tmp_path):
    """. Two unforked sessions of one agent share
    agents/<agent>/session/iteration-checkpoint.json, which names the goal of
    whichever claimed last. That id must reach the claimer's own Bash calls and
    no one else's: exported elsewhere it tags a sibling's work, for example a
    product-pr-flow diary row that stranded-claim-sweep then acts on per goal.
    The second run, on the SAME fixture, is the positive control: it shows the
    file is exportable (fresh, a valid id), so the whose-anchor gate alone is
    what withheld it from the first."""
    _write_ckpt(tmp_path / AGENT / "session", "g-374-1562", _stamp(60), session_id=SIB)

    mine = _run_hook(monkeypatch, tmp_path, sid=SID)
    assert "MIND_GOAL_ID" not in mine, (
        "a sibling session's agent-wide anchor must NOT be exported into this "
        f"session's Bash calls. Got: {mine!r}")
    assert f"export MIND_SID={SID};" in mine

    theirs = _run_hook(monkeypatch, tmp_path, sid=SIB)
    assert "export MIND_GOAL_ID=g-374-1562; " in theirs, (
        f"the session that wrote the anchor must still get its id. Got: {theirs!r}")


def test_an_unstamped_agent_wide_checkpoint_is_not_exported(monkeypatch, tmp_path):
    """A checkpoint written before the stamp existed, or by a caller with no
    MIND_SID, cannot say whose it is, so it supplies nothing: abstaining is the
    safe side of a misattribution."""
    _write_ckpt(tmp_path / AGENT / "session", "g-115-6003", _stamp(60))
    assert "MIND_GOAL_ID" not in _run_hook(monkeypatch, tmp_path)


def test_a_forked_body_needs_no_stamp_on_its_own_checkpoint(monkeypatch, tmp_path):
    """The per-session file is this Body's by its path, so the gate of contract 6
    must not reach it: a Body's checkpoint written before the stamp existed still
    exports. Pins the gate to the agent-wide read, where the bug was."""
    sess = tmp_path / AGENT / "sessions" / SID
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    _write_ckpt(sess, "g-115-6003", _stamp(60))
    assert "export MIND_GOAL_ID=g-115-6003; " in _run_hook(monkeypatch, tmp_path)


# --- 7. the seam: what the writer stamps is what the hook reads ---------------

def test_the_checkpoint_loop_state_save_writes_is_the_one_the_hook_reads(monkeypatch, tmp_path):
    """Runs the REAL writer. A hand-written fixture agrees with the hook on
    whatever key name the hook uses, so a rename on either side would leave every
    test above green while the export silently stopped; this one crosses the
    seam. The environment carries only what the writer reads (the checkpoint path
    seam and the session id)."""
    ck = tmp_path / AGENT / "session" / "iteration-checkpoint.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.update({"MIND_SID": SID, "MIND_CHECKPOINT_PATH": str(ck)})
    proc = subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "loop-state-save.py"), "init", "--goal-id", "g-115-6003"],
        env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert ck.exists(), "the writer must have anchored the checkpoint at the seam path"

    assert "export MIND_GOAL_ID=g-115-6003; " in _run_hook(monkeypatch, tmp_path, sid=SID)
    assert "MIND_GOAL_ID" not in _run_hook(monkeypatch, tmp_path, sid=SIB)
