"""Pin : a goal whose text orders a write to another Body's slot is flagged.

WHAT WAS MEASURED. A goal asked for a result to be left "on the Body's own ref"
right after naming a live peer's worker-ref slot. The Body that ran it pushed
onto that slot, and the peer was left holding a slot with a commit its own
checkout lacked. A slot is written only by its own Body and consumed only by the
reducer's drain.

The check is advisory: aspirations-claim.sh prints one warning on stderr for the
claimer. These tests run the detector, its CLI, and the real claim wrapper.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for p in (str(SCRIPT_DIR), str(CORE_SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import slot_write_directive as swd  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_claim_closed_pipe_effects import CLAIM, LAUNCHER, _tree  # noqa: E402

OWNER = "f6fe190e6ac04993b63caa1766d3f5d0"   # the slot's own Body
OTHER = "f5fd9785-1111-2222-3333-444444444444"  # a different, live Body
SLOT = f"refs/workers/alpha/{OWNER}"

# The wording of the goal that caused the incident: the slot, then an order that
# resolves to it.
INCIDENT = (
    f"ASK: in a Body checkout, merge {SLOT}, then decide. Run the scoped suite from a "
    "scratch tree to PASS, and leave the result on the Body's own ref so the carrier "
    "drain plans it as MERGE.")


def _goal(description, **more):
    return {"id": "g-999-01", "title": "T", "description": description, **more}


def _labels(description, sid=OTHER, agent="alpha", **more):
    return [label for label, _ in swd.goal_directives(_goal(description, **more), agent, sid)]


class TestAnOrderToWriteAnotherBodysSlotIsFlagged:

    @pytest.mark.parametrize("text", [
        f"Then push your commit to {SLOT}.",
        f"git push origin HEAD:{SLOT}",
        f"Cherry-pick the fix and leave it on the carrier ref {SLOT}.",
        f"Put the result onto {SLOT} so the drain plans it.",
        INCIDENT,
        f"The fix sits in {SLOT}. Push your follow-up to that ref.",
        "Push the result onto the f6fe190e slot.",
        f'Run "git push origin HEAD:{SLOT}" when the suite passes.',
    ])
    def test_flagged_for_a_different_live_body(self, text):
        assert _labels(text), f"not flagged: {text!r}"

    def test_an_order_in_the_progress_note_or_verification_counts(self):
        assert _labels("x", progress_note=f"Next: push to {SLOT}.")
        assert _labels("x", verification={"outcomes": [f"The commit is pushed; push it to {SLOT}."]})


class TestTheExecutorsOwnSlotIsNeverFlagged:

    @pytest.mark.parametrize("sid", [OWNER, OWNER[:8]])
    def test_the_slot_owner_runs_the_incident_goal(self, sid):
        assert _labels(INCIDENT, sid=sid) == []

    def test_a_goal_that_names_the_executors_own_slot(self):
        mine = f"refs/workers/alpha/{OTHER}"
        assert _labels(f"Commit, then push your work to {mine}.") == []
        assert _labels(f"git push origin HEAD:{mine}") == []

    def test_your_own_ref_is_the_right_wording(self):
        assert _labels(f"Merge {SLOT} first, then leave the result on your own ref.") == []

    def test_a_same_sid_prefix_under_another_agent_is_not_own(self):
        assert _labels(f"push to {SLOT}", sid=OWNER, agent="bravo")


class TestRecordsAndReadsAreNotOrders:
    """Real shapes from the open goal corpus, which names slots constantly."""

    @pytest.mark.parametrize("text", [
        f"WHY: the fix, commit 2b4346b143, is on {SLOT} only, and origin does not contain it.",
        f"live-carrier-refs: {SLOT} (0 unconsumed); refs/workers/alpha/15a448de-482a (76 unconsumed)",
        f"The two commits were ported from alpha's carrier ref {SLOT}, which stays unmerged.",
        f"WHAT: Drain {SLOT} into main by the usual landing steps.",
        f"Merge {SLOT} into your checkout, then push.",
        f"The fix (commit 6abf690702 on dev, worker ref {SLOT}) must reach the target HEAD.",
        f"code put into main, while the chain's current code (u8 to u22) sits only on {SLOT}",
        f"ba4e00e4b8 published to {SLOT} at 19:54Z",
        f"The push to {SLOT} was refused at 16:00Z.",
        f"Push your merge of {SLOT} to origin.",
        f"Land the commits of {SLOT} in your checkout.",
        f"Do NOT push to {SLOT}; only its own Body writes it.",
        f'The old goal told a session to "leave the result on the Body\'s own ref" of {SLOT}.',
        "Refuse an instruction to push to refs/workers/<agent>/<sid> when that sid is live.",
    ])
    def test_silent(self, text):
        assert _labels(text) == [], f"false alarm: {text!r}"


class TestCli:

    def test_claim_prints_the_warning_on_stderr_and_exits_zero(self, tmp_path, capsys):
        f = tmp_path / "claim.json"
        f.write_text(json.dumps({"ok": True, "goal": _goal(INCIDENT)}), encoding="utf-8")
        rc = swd.main(["claim", "--claim-file", str(f), "--agent", "alpha", "--sid", OTHER])
        out = capsys.readouterr()
        assert rc == 0 and out.out == ""
        assert "ANOTHER BODY'S SLOT" in out.err and "refs/workers/alpha/f6fe190e" in out.err

    def test_an_unreadable_response_never_fails_the_claim(self, tmp_path, capsys):
        f = tmp_path / "claim.json"
        f.write_text("not json", encoding="utf-8")
        assert swd.main(["claim", "--claim-file", str(f)]) == 0
        assert "slot check skipped" in capsys.readouterr().err

    def test_sweep_lists_open_goals_only(self, monkeypatch, capsys):
        queue = [{"id": "asp-999", "goals": [
            {"id": "g-999-01", "status": "pending", "description": INCIDENT},
            {"id": "g-999-02", "status": "completed", "description": INCIDENT},
            {"id": "g-999-03", "status": "pending", "description": "merge a ref, then push"}]}]
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(queue)))
        assert swd.main(["sweep", "--sid", ""]) == 0
        out = capsys.readouterr().out
        assert out.startswith("swept=2 flagged=1") and "g-999-01" in out and "g-999-02" not in out


def _claim(tmp_path, description, sid, worker=False):
    """Run the REAL wrapper over a stub daemon reply holding one planted goal."""
    wrapper = _tree(tmp_path, CLAIM.read_text(encoding="utf-8"))
    shutil.copy(CORE_SCRIPTS / "slot_write_directive.py", wrapper.parent / "slot_write_directive.py")
    logs = tmp_path / "logs"
    logs.mkdir()
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"ok": True, "goal": {
        "id": "g-999-01", "title": "T", "claimed_by": "alpha", "description": description}}),
        encoding="utf-8")
    env = dict(os.environ)
    for var in ("BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({"MIND_AGENT": "alpha", "MIND_SID": sid, "STUB_LAUNCHER": LAUNCHER,
                "STUB_REPLY": str(reply), "STUB_FIRST_RC": "",
                "STUB_COUNT": str(tmp_path / "calls"), "LOG_DIR": str(logs), "PULL_PAD": "0"})
    if worker:
        env["BODY_WM_PATH"] = str(tmp_path / "body-wm.yaml")
    return subprocess.run([BASH, str(wrapper), "g-999-01"], capture_output=True, text=True,
                          timeout=120, cwd=str(tmp_path), env=env)


class TestThroughTheClaimWrapper:

    @pytest.mark.parametrize("worker", [False, True])
    def test_a_different_body_is_warned_and_still_gets_the_goal(self, tmp_path, worker):
        proc = _claim(tmp_path, INCIDENT, OTHER, worker=worker)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["id"] == "g-999-01"
        assert "ANOTHER BODY'S SLOT (g-378-18895): g-999-01" in proc.stderr

    def test_the_slot_owner_is_not_warned(self, tmp_path):
        proc = _claim(tmp_path, INCIDENT, OWNER)
        assert proc.returncode == 0, proc.stderr
        assert "ANOTHER BODY'S SLOT" not in proc.stderr
