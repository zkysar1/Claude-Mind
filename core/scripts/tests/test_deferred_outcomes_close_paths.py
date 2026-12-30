"""The CLI mirror of the deferred-outcomes gate (), driven end to end.

core/scripts/aspirations.py cmd_update_goal is the CLI twin of the daemon's update_goal
(mind_api/tests/test_update_goal_deferred_outcomes.py pins the live half). Both call
gates.deferred_outcomes; this file pins that the CLI really does, with the real script, a
hermetic world and the exit code an operator sees. A CLI-only fix is inert in production
(the daemon is the live path) and a daemon-only fix leaves the CLI open (guard-742, guard-2323).

Every refusal is paired with a control on the same fixture that must pass: "exit 1" is also
what an argparse error, a missing file or a traceback produces, so each refusal asserts the
gate's own text as well (guard-1641).

Hermetic: MIND_WORLD and MIND_AGENT_DIR point at tmp dirs and STORAGE_BACKEND is pinned to
local (guard-955: an own-cloud box derives the store key from the customer prefix, not the tmp
path, so an unpinned subprocess write would land in the PRODUCTION store).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
ASP_PY = CORE_SCRIPTS / "aspirations.py"

GID = "g-115-90"


def _entry(**over):
    e = {"from_goal": "g-377-07", "outcome_index": 2, "text": "the live run reads the withhold line",
         "deferred_at": "2026-09-26T15:17:31", "deferred_by": "alpha"}
    e.update(over)
    return e


MET = {"disposition": "met", "evidence": "87/537 = 16.2 %. Source: msg-20260930-040549"}


def _write(path: Path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def _rec(gid: str, status: str = "pending") -> dict:
    return {"id": gid, "title": "t", "description": "", "status": status, "priority": "MEDIUM"}


def _redeferred(target, **over):
    return _entry(disposition="re-deferred", re_deferred_to=target, **over)


def _seed(tmp: Path, others=(), agent_goals=(), **goal_over) -> None:
    """`others` are goals beside the carrier in the world queue, `agent_goals` sit in the agent queue."""
    goal = {"id": GID, "title": "carrier", "description": "", "status": "pending",
            "priority": "MEDIUM", **goal_over}
    (tmp / "meta").mkdir(parents=True, exist_ok=True)
    _write(tmp / "world" / "aspirations.jsonl",
           [{"id": "asp-115", "title": "t", "status": "active", "goals": [goal, *others]}])
    _write(tmp / "agent" / "aspirations.jsonl",
           [{"id": "asp-001", "title": "t", "status": "active", "goals": list(agent_goals)}])


def _run(tmp: Path, field: str, value: str, gid: str = GID):
    """Drive the real CLI update-goal. --override-uncommitted is not a workaround: the close
    path also runs gates.uncommitted_work, which inspects the REAL repo working tree and not this
    test's tmp world, so without it these cases pass or fail by whether the repo is dirty.
    It is scoped to that one gate; the gate under test still runs for real."""
    env = dict(os.environ)
    env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(tmp / "world"),
                "MIND_META": str(tmp / "meta"), "MIND_AGENT": "alpha",
                "MIND_AGENT_DIR": str(tmp / "agent")})
    return subprocess.run(
        [sys.executable, str(ASP_PY), "--source", "world", "update-goal", gid, field, value,
         "--override-uncommitted", "hermetic deferred-outcomes test; repo dirtiness is unrelated"],
        capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=120)


def _stored(tmp: Path, gid: str = GID) -> dict:
    for line in (tmp / "world" / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        for g in json.loads(line).get("goals", []):
            if g["id"] == gid:
                return g
    raise AssertionError("goal vanished from the tmp world")


def _blob(res) -> str:
    return (res.stdout or "") + (res.stderr or "")


def _refused_by_the_gate(res, text: str, why: str) -> None:
    assert res.returncode == 1, f"{why}: expected the gate's exit 1, got {res.returncode}\n{_blob(res)[-1500:]}"
    assert text in _blob(res), f"{why}: exit 1 but not this gate's refusal\n{_blob(res)[-1500:]}"


class TestClose:
    def test_a_carrier_with_an_unaddressed_entry_cannot_close(self, tmp_path):
        _seed(tmp_path, deferred_outcomes=[_entry()])
        res = _run(tmp_path, "status", "completed")
        _refused_by_the_gate(res, "unaddressed entry of 1", "unaddressed entry")
        assert _stored(tmp_path)["status"] == "pending", "a refusal must not change the record"

    def test_a_goal_with_nothing_deferred_to_it_closes(self, tmp_path):
        _seed(tmp_path)  # the control: the same goal, no field
        res = _run(tmp_path, "status", "completed")
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["status"] == "completed"

    def test_an_empty_list_closes(self, tmp_path):
        _seed(tmp_path, deferred_outcomes=[])
        assert _run(tmp_path, "status", "completed").returncode == 0

    def test_the_close_passes_once_every_entry_has_its_disposition(self, tmp_path):
        #  is the successor the second entry is re-deferred to: it must be a live goal ()
        _seed(tmp_path, others=[_rec("g-377-77")],
              deferred_outcomes=[_entry(), _entry(from_goal="g-377-12", outcome_index=1)])
        _refused_by_the_gate(_run(tmp_path, "status", "completed"), "unaddressed entries of 2", "two entries")
        both = [_entry(**MET), _entry(from_goal="g-377-12", outcome_index=1,
                                      disposition="re-deferred", re_deferred_to="g-377-77")]
        res = _run(tmp_path, "deferred_outcomes", json.dumps(both))
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["deferred_outcomes"] == both
        res = _run(tmp_path, "status", "completed")
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["status"] == "completed"


class TestWrite:
    def test_a_malformed_entry_is_refused_and_nothing_lands(self, tmp_path):
        _seed(tmp_path)
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_entry(dispostion="met")]))
        _refused_by_the_gate(res, "deferred_outcomes write", "typo key")
        assert "deferred_outcomes" not in _stored(tmp_path)
        ok = _run(tmp_path, "deferred_outcomes", json.dumps([_entry()]))  # control: the same entry, spelled right
        assert ok.returncode == 0, _blob(ok)[-1500:]
        assert _stored(tmp_path)["deferred_outcomes"] == [_entry()]

    def test_a_list_that_drops_an_entry_is_refused(self, tmp_path):
        keep, drop = _entry(), _entry(from_goal="g-377-12", outcome_index=1)
        _seed(tmp_path, deferred_outcomes=[keep, drop])
        res = _run(tmp_path, "deferred_outcomes", json.dumps([keep]))
        _refused_by_the_gate(res, "never removed", "dropped entry")
        assert _stored(tmp_path)["deferred_outcomes"] == [keep, drop]
        ok = _run(tmp_path, "deferred_outcomes", json.dumps([keep, drop, _entry(from_goal="g-377-15")]))
        assert ok.returncode == 0, _blob(ok)[-1500:]  # control: appending keeps every entry

    def test_the_field_is_registered_so_the_unknown_field_gate_lets_it_in(self, tmp_path):
        _seed(tmp_path)
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_entry()]))
        assert "unknown_goal_field" not in _blob(res) and res.returncode == 0, _blob(res)[-1500:]


class TestRedeferralLiveness:
    """: a re-deferral must name a goal that can still carry the outcome."""

    def test_a_live_target_lands(self, tmp_path):
        _seed(tmp_path, others=[_rec("g-115-91")])
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_redeferred("g-115-91")]))
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["deferred_outcomes"] == [_redeferred("g-115-91")]

    def test_a_target_nothing_has_is_refused_and_nothing_lands(self, tmp_path):
        _seed(tmp_path)
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_redeferred("g-115-91")]))
        _refused_by_the_gate(res, "names no goal", "absent target")
        assert "g-115-91" in _blob(res)
        assert "deferred_outcomes" not in _stored(tmp_path)

    def test_a_closed_target_is_refused_with_its_status(self, tmp_path):
        _seed(tmp_path, others=[_rec("g-115-91", "completed"), _rec("g-115-92")])
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_redeferred("g-115-91")]))
        _refused_by_the_gate(res, "is completed", "closed target")
        assert "deferred_outcomes" not in _stored(tmp_path)
        ok = _run(tmp_path, "deferred_outcomes", json.dumps([_redeferred("g-115-92")]))  # control: the live one
        assert ok.returncode == 0, _blob(ok)[-1500:]

    def test_the_agent_queue_is_searched_too(self, tmp_path):
        _seed(tmp_path, agent_goals=[_rec("g-001-91")])
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_redeferred("g-001-91")]))
        assert res.returncode == 0, _blob(res)[-1500:]

    def test_an_entry_already_held_is_not_rechecked_when_its_target_closes(self, tmp_path):
        held = _redeferred("g-115-91")
        _seed(tmp_path, others=[_rec("g-115-91", "completed")], deferred_outcomes=[held])
        more = _entry(from_goal="g-377-12", outcome_index=1)
        res = _run(tmp_path, "deferred_outcomes", json.dumps([held, more]))
        assert res.returncode == 0, _blob(res)[-1500:]
        res = _run(tmp_path, "deferred_outcomes",  # control: a NEW re-deferral to the closed goal
                   json.dumps([held, more, _redeferred("g-115-91", from_goal="g-377-15")]))
        _refused_by_the_gate(res, "is completed", "new re-deferral to a closed goal")

    def test_a_lookup_that_fails_lets_the_write_land_and_says_so(self, tmp_path):
        _seed(tmp_path)
        queue = tmp_path / "agent" / "aspirations.jsonl"
        queue.unlink()
        queue.mkdir()  # the other queue cannot be read, so the target's liveness cannot be looked up
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_redeferred("g-115-91")]))
        assert res.returncode == 0, _blob(res)[-1500:]  # guard-142: the check's own failure is never a refusal
        assert f"[deferred-outcomes-gate] {GID}: re_deferred_to liveness NOT CHECKED for g-115-91" in _blob(res)
        assert _stored(tmp_path)["deferred_outcomes"] == [_redeferred("g-115-91")]
        control = tmp_path / "control"  # the same write with a readable queue is refused
        _seed(control)
        _refused_by_the_gate(_run(control, "deferred_outcomes", json.dumps([_redeferred("g-115-91")])),
                             "names no goal", "readable queue")


class TestTheOwnersMark:
    """A close that hands an outcome on hands the owner's ask on with it (the CLI half)."""

    REST, PARKED = "g-115-91", "g-115-92"
    ROW = f"OUTCOME 1: NOT MET - nobody read the live run; deferred to {REST}"

    def _close(self, tmp: Path, origin: str, note: str = ROW, **carrier_over) -> dict:
        """Close GID with `note`, a parked goal beside the carrier; the carrier as it is then stored."""
        _seed(tmp, others=[{**_rec(self.REST), **carrier_over}, _rec(self.PARKED, "candidate")],
              origin_signal=origin, verification={"outcomes": ["the live run was read"]}, outcome_note=note)
        res = _run(tmp, "status", "completed")
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp)["status"] == "completed"
        return _stored(tmp, self.REST)

    def test_the_goal_that_holds_the_rest_of_the_owners_ask_is_marked(self, tmp_path):
        carrier = self._close(tmp_path, "user_directive")
        assert [e["from_goal"] for e in carrier["deferred_outcomes"]] == [GID]
        mark = carrier["owner_ask_provenance"]
        assert mark["kind"] == "inherited" and GID in mark["reason"]

    def test_the_rest_of_the_fleets_own_goal_is_handed_on_without_a_mark(self, tmp_path):
        carrier = self._close(tmp_path, "maintain:a fix")  # the control: the same close, no owner
        assert [e["from_goal"] for e in carrier["deferred_outcomes"]] == [GID]
        assert "owner_ask_provenance" not in carrier

    def test_a_carrier_that_was_handed_the_entry_by_hand_is_marked_too(self, tmp_path):
        held = _entry(from_goal=GID, outcome_index=1)
        carrier = self._close(tmp_path, "user_directive", deferred_outcomes=[held])
        assert carrier["deferred_outcomes"] == [held], "the entry it holds is neither doubled nor changed"
        assert carrier["owner_ask_provenance"]["kind"] == "inherited"

    def test_a_goal_that_a_plain_sentence_names_is_marked_too(self, tmp_path):
        """No marker word in it, so nothing but the words "carried by" tells who holds the rest."""
        carrier = self._close(tmp_path, "user_directive", f"Read part a. The rest is carried by {self.REST}.")
        assert carrier["owner_ask_provenance"]["kind"] == "inherited"
        assert "deferred_outcomes" not in carrier

    def test_the_entry_and_the_mark_pass_over_a_goal_that_cannot_hold_them(self, tmp_path):
        carrier = self._close(tmp_path, "user_directive", self.ROW + f", found with {self.PARKED}")
        assert [e["from_goal"] for e in carrier["deferred_outcomes"]] == [GID]
        assert carrier["owner_ask_provenance"]["kind"] == "inherited"
        parked = _stored(tmp_path, self.PARKED)
        assert "deferred_outcomes" not in parked and "owner_ask_provenance" not in parked

    def test_the_owners_rest_is_not_left_with_a_parked_goal(self, tmp_path):
        note = f"Read part a. The rest is carried by {self.PARKED}."
        _seed(tmp_path, others=[_rec(self.PARKED, "candidate")], origin_signal="user_directive", outcome_note=note)
        res = _run(tmp_path, "status", "completed")
        _refused_by_the_gate(res, f"outcome_note leaves what the owner asked for with {self.PARKED}, which is parked",
                             "the rest is parked")
        assert f'The sentence: "The rest is carried by {self.PARKED}."' in _blob(res)
        assert f"aspirations-update-goal.sh --source <its queue> {self.PARKED} priority HIGH" in _blob(res)
        assert _stored(tmp_path)["status"] == "pending"
        fleets = tmp_path / "control"  # the same close of the fleet's own goal
        _seed(fleets, others=[_rec(self.PARKED, "candidate")], origin_signal="maintain:a fix", outcome_note=note)
        assert _run(fleets, "status", "completed").returncode == 0
        # The step the refusal names: raised, that goal is committed and the same close lands.
        assert _run(tmp_path, "priority", "HIGH", gid=self.PARKED).returncode == 0
        ok = _run(tmp_path, "status", "completed")
        assert ok.returncode == 0, _blob(ok)[-1500:]
        assert _stored(tmp_path, self.PARKED)["owner_ask_provenance"]["kind"] == "inherited"


def _append(entry):
    return json.dumps({"append": entry})


class TestAppend:
    """: {"append": <entry>} adds one entry to the stored list, under the lock (the CLI half)."""

    def test_an_append_keeps_every_held_entry_and_answer_and_starts_an_empty_list(self, tmp_path):
        answered = _entry(**MET)
        _seed(tmp_path, deferred_outcomes=[answered])
        res = _run(tmp_path, "deferred_outcomes", _append(_entry(from_goal="g-377-12", outcome_index=1)))
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["deferred_outcomes"] == [answered, _entry(from_goal="g-377-12", outcome_index=1)]
        control = tmp_path / "control"  # a carrier with no entries yet
        _seed(control)
        assert _run(control, "deferred_outcomes", _append(_entry())).returncode == 0
        assert _stored(control)["deferred_outcomes"] == [_entry()]

    def test_a_repeat_of_a_held_obligation_is_refused_and_nothing_lands(self, tmp_path):
        held = _entry()
        _seed(tmp_path, deferred_outcomes=[held])
        res = _run(tmp_path, "deferred_outcomes", _append(_entry(text="reworded", deferred_by="bravo")))
        _refused_by_the_gate(res, "already holds an entry from g-377-07 (outcome 2)", "repeat")
        assert _stored(tmp_path)["deferred_outcomes"] == [held]
        ok = _run(tmp_path, "deferred_outcomes", _append(_entry(outcome_index=3)))  # control: another outcome
        assert ok.returncode == 0, _blob(ok)[-1500:]

    def test_a_malformed_append_is_refused_and_nothing_lands(self, tmp_path):
        _seed(tmp_path)
        _refused_by_the_gate(_run(tmp_path, "deferred_outcomes", _append(_entry(dispostion="met"))),
                             "append: ", "typo key")
        assert "deferred_outcomes" not in _stored(tmp_path)
        assert _run(tmp_path, "deferred_outcomes", _append(_entry())).returncode == 0  # control: spelled right

    def test_an_entry_born_answered_is_refused(self, tmp_path):
        _seed(tmp_path)
        _refused_by_the_gate(_run(tmp_path, "deferred_outcomes", _append(_entry(**MET))),
                             "no answer yet", "born answered")
        assert "deferred_outcomes" not in _stored(tmp_path)

    def test_an_append_onto_a_field_that_is_not_a_list_is_refused(self, tmp_path):
        _seed(tmp_path, deferred_outcomes="see the progress note")
        _refused_by_the_gate(_run(tmp_path, "deferred_outcomes", _append(_entry())), "not a list", "stored prose")
        assert _stored(tmp_path)["deferred_outcomes"] == "see the progress note"

    def test_an_appended_entry_is_an_open_obligation_that_refuses_the_close(self, tmp_path):
        _seed(tmp_path)
        assert _run(tmp_path, "deferred_outcomes", _append(_entry())).returncode == 0
        _refused_by_the_gate(_run(tmp_path, "status", "completed"), "unaddressed entry of 1", "appended entry")
