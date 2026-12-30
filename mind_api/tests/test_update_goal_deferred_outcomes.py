"""The deferred-outcomes gate on the daemon's update_goal (): the LIVE write path.

The wrappers are daemon-only, so this is the path every close and every field write takes.
core/scripts/tests/test_deferred_outcomes_close_paths.py pins the CLI mirror; the gate's own
logic is pinned in core/tests/gates/test_deferred_outcomes_gate.py. This file pins that the
daemon CALLS the gate on the completed transition, honors its verdict as a 400 with the gate's
output, leaves the record untouched on a refusal, and checks the field on write.

The uncommitted-work and completion-artifact gates run before the deferred-outcomes gate on the
completed path and inspect the real repo, so they are forced to pass here and the gate under
test runs for real (the same device the residual-work tests use).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
UPDATE_WRAPPER = REPO_ROOT / "core" / "scripts" / "aspirations-update-goal.sh"
GID = "g-001-50"


def _post(port: int, path: str, query: dict, body: bytes, *, agent: str = "alpha", timeout: float = 5):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}" if qs else f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _update_goal(port, field, value, gid=GID):
    return _post(port, "/v1/aspirations/update-goal", {"id": gid, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"))


def _seed_goal(port):
    code, _ = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                    json.dumps({"id": GID, "title": "Carrier", "status": "pending",
                                "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200


def _entry(**over):
    e = {"from_goal": "g-377-07", "outcome_index": 2, "text": "the live run reads the withhold line",
         "deferred_at": "2026-09-26T15:17:31", "deferred_by": "alpha"}
    e.update(over)
    return e


MET = {"disposition": "met", "evidence": "87/537 = 16.2 %. Source: msg-20260930-040549"}

TARGET = "g-001-51"
OTHER = "g-001-52"
PARKED = "g-001-53"


def _add_goal(port, gid, title, *, asp="asp-001", source="world"):
    code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": asp, "source": source},
                       json.dumps({"id": gid, "title": title, "status": "pending",
                                   "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200, body


def _redeferred(target, **over):
    return _entry(disposition="re-deferred", re_deferred_to=target, **over)


@pytest.fixture
def aspirations_write_module():
    from mind_api.src.endpoints import aspirations_write
    return aspirations_write


@pytest.fixture
def carrier(running_daemon, aspirations_write_module, monkeypatch):
    """A pending goal on a daemon whose two earlier completion gates are forced to pass."""
    monkeypatch.setattr(aspirations_write_module, "_uncommitted_work_eval",
                        lambda **kw: {"would_block": False, "dirty_framework_files": []})
    monkeypatch.setattr(aspirations_write_module, "_completion_artifact_eval",
                        lambda **kw: {"would_block": False, "missing_artifacts": [], "near_misses": {},
                                      "checked_paths": 0, "goal_id": kw.get("goal_id"),
                                      "override_applied": None, "skipped_reason": None})
    project_root, port = running_daemon
    _seed_goal(port)
    return project_root, port


def _stored(project_root, gid=GID) -> dict:
    live = project_root / "world" / "aspirations.jsonl"
    for line in live.read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == gid:
                    return g
    raise AssertionError("goal not in the tmp world")


def test_an_unaddressed_entry_refuses_the_close_and_leaves_the_record_alone(carrier):
    project_root, port = carrier
    code, _ = _update_goal(port, "deferred_outcomes", [_entry()])
    assert code == 200
    code, body = _update_goal(port, "status", "completed")
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "deferred_outcomes_unaddressed" and err["gate"] == "deferred-outcomes-gate"
    assert err["gate_output"]["would_block"] is True
    assert err["gate_output"]["unaddressed"][0]["reason"] == "no disposition yet"
    assert GID in err["detail"] and "aspirations-update-goal.sh" in err["detail"]
    stored = _stored(project_root)
    assert stored["status"] == "pending", "a refusal must not change the record"
    assert stored["deferred_outcomes"] == [_entry()]


def test_the_close_passes_once_the_entry_has_its_disposition(carrier):
    project_root, port = carrier
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200
    assert _update_goal(port, "status", "completed")[0] == 400
    assert _update_goal(port, "deferred_outcomes", [_entry(**MET)])[0] == 200
    code, body = _update_goal(port, "status", "completed")
    assert code == 200, body
    assert _stored(project_root)["status"] == "completed"


def test_a_goal_with_nothing_deferred_to_it_closes_as_before(carrier):
    project_root, port = carrier  # the control: the same goal, no field
    code, body = _update_goal(port, "status", "completed")
    assert code == 200, body
    assert _stored(project_root)["status"] == "completed"


def test_the_gate_does_not_fire_for_a_transition_that_is_not_a_close(carrier, aspirations_write_module,
                                                                    monkeypatch):
    _, port = carrier
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200
    calls = {"n": 0}
    real = aspirations_write_module._deferred_outcomes_eval

    def _spy(goal):
        calls["n"] += 1
        return real(goal)

    monkeypatch.setattr(aspirations_write_module, "_deferred_outcomes_eval", _spy)
    assert _update_goal(port, "status", "in-progress")[0] == 200
    assert calls["n"] == 0, "the completion gate must not run on an in-progress write"
    assert _update_goal(port, "status", "completed")[0] == 400
    assert calls["n"] == 1  # control: it runs on the close


def test_a_malformed_entry_is_refused_on_write_and_nothing_lands(carrier):
    project_root, port = carrier
    code, body = _update_goal(port, "deferred_outcomes", [_entry(dispostion="met")])
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "deferred_outcomes_invalid" and err["gate"] == "deferred-outcomes-gate"
    assert "dispostion" in err["problems"][0]
    assert "deferred_outcomes" not in _stored(project_root)
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200  # control: spelled right


def test_a_non_list_is_refused_on_write(carrier):
    _, port = carrier
    # An object, not a string: a string never gets here, the structured-field-shape gate refuses it first.
    code, body = _update_goal(port, "deferred_outcomes", {"note": "see the progress note"})
    assert code == 400 and json.loads(body)["error"] == "deferred_outcomes_invalid"


def test_a_list_that_drops_an_entry_is_refused_on_write(carrier):
    project_root, port = carrier
    keep, drop = _entry(), _entry(from_goal="g-377-12", outcome_index=1)
    assert _update_goal(port, "deferred_outcomes", [keep, drop])[0] == 200
    code, body = _update_goal(port, "deferred_outcomes", [keep])
    assert code == 400 and "never removed" in json.loads(body)["problems"][0]
    assert _stored(project_root)["deferred_outcomes"] == [keep, drop]
    code, _ = _update_goal(port, "deferred_outcomes", [keep, drop, _entry(from_goal="g-377-15")])
    assert code == 200  # control: appending keeps every entry


def test_the_field_is_known_to_the_unknown_field_gate(carrier):
    _, port = carrier
    code, body = _update_goal(port, "deferred_outcomes", [_entry()])
    assert code == 200 and "unknown_goal_field" not in body


# --- re_deferred_to liveness (): a re-deferral must name a goal that can still carry it ---

def test_a_redeferral_to_a_live_goal_lands(carrier):
    project_root, port = carrier
    _add_goal(port, TARGET, "Successor that carries the withheld outcome")
    code, body = _update_goal(port, "deferred_outcomes", [_redeferred(TARGET)])
    assert code == 200, body
    assert _stored(project_root)["deferred_outcomes"] == [_redeferred(TARGET)]


def test_a_redeferral_to_a_goal_nothing_has_is_refused_and_nothing_lands(carrier):
    project_root, port = carrier
    code, body = _update_goal(port, "deferred_outcomes", [_redeferred(TARGET)])
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "deferred_outcomes_invalid" and err["gate"] == "deferred-outcomes-gate"
    assert TARGET in err["problems"][0] and "names no goal" in err["problems"][0]
    assert "deferred_outcomes" not in _stored(project_root)
    _add_goal(port, TARGET, "Successor that carries the withheld outcome")  # control: same write, the goal exists now
    assert _update_goal(port, "deferred_outcomes", [_redeferred(TARGET)])[0] == 200


def test_a_redeferral_to_a_closed_goal_is_refused_with_its_status(carrier):
    project_root, port = carrier
    _add_goal(port, TARGET, "Successor that carries the withheld outcome")
    assert _update_goal(port, "status", "completed", gid=TARGET)[0] == 200
    code, body = _update_goal(port, "deferred_outcomes", [_redeferred(TARGET)])
    assert code == 400, body
    assert "is completed" in json.loads(body)["problems"][0]
    assert "deferred_outcomes" not in _stored(project_root)
    _add_goal(port, OTHER, "Second successor goal still open")  # control: a live target lands
    assert _update_goal(port, "deferred_outcomes", [_redeferred(OTHER)])[0] == 200


def test_the_agent_queue_is_searched_too(carrier):
    _, port = carrier
    _add_goal(port, "g-100-01", "Agent queue successor", asp="asp-100", source="agent")
    code, body = _update_goal(port, "deferred_outcomes", [_redeferred("g-100-01")])
    assert code == 200, body  # a target the world queue lacks is not a missing goal


def test_an_entry_already_held_is_not_rechecked_when_its_target_closes(carrier):
    _, port = carrier
    _add_goal(port, TARGET, "Successor that carries the withheld outcome")
    held = _redeferred(TARGET)
    assert _update_goal(port, "deferred_outcomes", [held])[0] == 200
    assert _update_goal(port, "status", "completed", gid=TARGET)[0] == 200
    more = _entry(from_goal="g-377-12", outcome_index=1)
    code, body = _update_goal(port, "deferred_outcomes", [held, more])
    assert code == 200, body  # an unrelated entry is added; the held one is not looked up again
    code, body = _update_goal(port, "deferred_outcomes", [held, more, _redeferred(TARGET, from_goal="g-377-15")])
    assert code == 400 and "entry 3" in json.loads(body)["problems"][0]  # control: a NEW re-deferral to it is refused


def test_a_lookup_that_fails_lets_the_write_land_and_says_so(carrier, aspirations_write_module, monkeypatch, capsys):
    project_root, port = carrier

    def _broken(ctx, source, items):
        def status_of(goal_id):
            raise OSError("store unreadable")
        return status_of

    monkeypatch.setattr(aspirations_write_module, "_deferred_outcomes_status_of", _broken)
    code, body = _update_goal(port, "deferred_outcomes", [_redeferred("g-001-99")])
    assert code == 200, body  # guard-142: the check's own failure is never a refusal
    assert _stored(project_root)["deferred_outcomes"] == [_redeferred("g-001-99")]
    assert f"[deferred-outcomes-gate] {GID}: re_deferred_to liveness NOT CHECKED for g-001-99" in capsys.readouterr().err


# --- the append form (): {"append": <entry>} adds one entry, composed under the goal lock ---

def _append(port, entry, gid=GID):
    return _update_goal(port, "deferred_outcomes", {"append": entry}, gid)


def test_an_append_starts_the_list_and_then_keeps_every_held_entry_and_answer(carrier):
    project_root, port = carrier
    assert _append(port, _entry(from_goal="g-377-12", outcome_index=1))[0] == 200
    assert _stored(project_root)["deferred_outcomes"] == [_entry(from_goal="g-377-12", outcome_index=1)]
    answered = _entry(from_goal="g-377-12", outcome_index=1, **MET)  # the carrier's closer answers it
    assert _update_goal(port, "deferred_outcomes", [answered])[0] == 200
    code, body = _append(port, _entry())
    assert code == 200, body
    assert _stored(project_root)["deferred_outcomes"] == [answered, _entry()]  # the held answer is untouched


def test_an_appended_entry_is_an_open_obligation_that_refuses_the_close(carrier):
    project_root, port = carrier
    assert _append(port, _entry())[0] == 200
    code, body = _update_goal(port, "status", "completed")
    assert code == 400 and json.loads(body)["error"] == "deferred_outcomes_unaddressed", body


def test_a_repeat_of_a_held_obligation_is_refused_and_nothing_lands(carrier):
    project_root, port = carrier
    first = _entry()
    assert _append(port, first)[0] == 200
    code, body = _append(port, _entry(text="reworded", deferred_at="2026-11-01T00:00:00", deferred_by="bravo"))
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "deferred_outcomes_invalid" and err["gate"] == "deferred-outcomes-gate"
    assert "already holds an entry from g-377-07 (outcome 2)" in err["problems"][0]
    assert _stored(project_root)["deferred_outcomes"] == [first]
    assert _append(port, _entry(outcome_index=3))[0] == 200  # control: another outcome of that goal


def test_a_malformed_append_is_refused_and_nothing_lands(carrier):
    project_root, port = carrier
    code, body = _append(port, _entry(dispostion="met"))
    assert code == 400, body
    problems = json.loads(body)["problems"]
    assert problems[0].startswith("append: ") and "dispostion" in problems[0]
    assert "deferred_outcomes" not in _stored(project_root)
    assert _append(port, _entry())[0] == 200  # control: spelled right


def test_an_entry_born_answered_is_refused_and_nothing_lands(carrier):
    project_root, port = carrier
    code, body = _append(port, _entry(**MET))
    assert code == 400 and "no answer" in json.loads(body)["problems"][0], body
    assert "deferred_outcomes" not in _stored(project_root)
    assert _append(port, _entry())[0] == 200  # control: the same entry, unanswered


def test_an_append_that_carries_more_than_the_entry_is_refused(carrier):
    project_root, port = carrier
    code, body = _update_goal(port, "deferred_outcomes", {"append": _entry(), "extra": 1})
    assert code == 400 and "one key" in json.loads(body)["problems"][0], body
    assert "deferred_outcomes" not in _stored(project_root)


def test_an_append_onto_a_field_that_is_not_a_list_is_refused(carrier):
    project_root, port = carrier
    code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                       json.dumps({"id": "g-001-60", "title": "Holds prose", "status": "pending",
                                   "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200, body
    # The writers refuse a string for this field now (structured-field-shape), so the record a carrier
    # written before that gate holds is planted in the tmp store directly.
    live = project_root / "world" / "aspirations.jsonl"
    rows = [json.loads(line) for line in live.read_text(encoding="utf-8").splitlines() if line.strip()]
    for row in rows:
        for g in row.get("goals", []):
            if g.get("id") == "g-001-60":
                g["deferred_outcomes"] = "see the progress note"
    live.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    code, body = _append(port, _entry(), gid="g-001-60")
    assert code == 400 and "not a list" in json.loads(body)["problems"][0], body
    assert _append(port, _entry())[0] == 200  # control: the carrier whose field is empty


def _close_handing_on(carrier, origin, held=(), rest=f"OUTCOME 1: NOT MET - nobody read the live run; "
                                                     f"deferred to {TARGET}"):
    """Close GID with `rest` as its note; TARGET as it is then stored. The records are planted in
    the tmp store, PARKED beside them: the add path would stamp their owner heads itself."""
    project_root, port = carrier
    _add_goal(port, TARGET, "Holds the rest")
    _add_goal(port, PARKED, "Nobody picks this one up")
    live = project_root / "world" / "aspirations.jsonl"
    rows = [json.loads(line) for line in live.read_text(encoding="utf-8").splitlines() if line.strip()]
    for g in (g for row in rows for g in row.get("goals", [])):
        if g.get("id") in (GID, TARGET, PARKED):
            g.pop("owner_ask_provenance", None)
            g["origin_signal"] = origin if g["id"] == GID else "maintain:the rest"
        if g.get("id") == GID:
            g["verification"] = {"outcomes": ["the live run was read"]}
            g["outcome_note"] = rest
        if g.get("id") == TARGET and held:
            g["deferred_outcomes"] = list(held)
        if g.get("id") == PARKED:
            g["status"] = "candidate"
    live.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    code, body = _update_goal(port, "status", "completed")
    assert code == 200, body
    assert _stored(project_root)["status"] == "completed"
    return _stored(project_root, TARGET)


def test_the_goal_that_holds_the_rest_of_the_owners_ask_is_marked(carrier):
    target = _close_handing_on(carrier, "user_directive")
    assert [e["from_goal"] for e in target["deferred_outcomes"]] == [GID]
    mark = target["owner_ask_provenance"]
    assert mark["kind"] == "inherited" and GID in mark["reason"]


def test_the_rest_of_the_fleets_own_goal_is_handed_on_without_a_mark(carrier):
    target = _close_handing_on(carrier, "maintain:a fix")  # the control: the same close, no owner
    assert [e["from_goal"] for e in target["deferred_outcomes"]] == [GID]
    assert "owner_ask_provenance" not in target


def test_a_carrier_that_was_handed_the_entry_by_hand_is_marked_too(carrier):
    held = _entry(from_goal=GID, outcome_index=1)
    target = _close_handing_on(carrier, "user_directive", held=[held])
    assert target["deferred_outcomes"] == [held], "the entry it holds is neither doubled nor changed"
    assert target["owner_ask_provenance"]["kind"] == "inherited"


SENTENCE = f"Part a is done. Part b is carried by {TARGET}."   # it holds no marker word


@pytest.mark.parametrize("rest", [
    SENTENCE, f"OUTCOME 1: MET - half of it, 1 of 2. Source: pytest -q; the rest deferred to {TARGET}",
], ids=["a sentence", "a MET row"])
def test_a_goal_that_answers_without_a_not_met_row_is_marked_too(carrier, rest):
    target = _close_handing_on(carrier, "user_directive", rest=rest)
    assert target["owner_ask_provenance"]["kind"] == "inherited"
    assert "deferred_outcomes" not in target, "only a NOT MET row owes an entry"


@pytest.mark.parametrize("origin", ["user_directive", "maintain:a fix"], ids=["the owner's", "the fleet's"])
def test_the_next_close_may_park_the_fleets_rest_and_never_the_owners(carrier, origin):
    """The walk the first form of the mark let through: an owner's goal hands its rest to an open goal
    by a plain sentence, and that goal then closes naming a parked one."""
    project_root, port = carrier
    owners = origin == "user_directive"
    _close_handing_on(carrier, origin, rest=SENTENCE)
    assert _update_goal(port, "outcome_note", f"Did the smaller half. The rest is carried by {PARKED}.",
                        gid=TARGET)[0] == 200
    code, body = _update_goal(port, "status", "completed", gid=TARGET)
    assert code == (400 if owners else 200), body
    if owners:
        err = json.loads(body)
        assert err["error"] == "residual_work_blocked"
        assert f"leaves what the owner asked for with {PARKED}, which is parked" in err["detail"]
        assert f'The sentence: "The rest is carried by {PARKED}."' in err["detail"]
        assert f"{PARKED} priority HIGH), and retry." in err["detail"]
        assert _update_goal(port, "priority", "HIGH", gid=PARKED)[0] == 200, "the step the refusal names"
        assert _update_goal(port, "status", "completed", gid=TARGET)[0] == 200
    last = _stored(project_root, PARKED)
    assert (last["status"], "owner_ask_provenance" in last) == (("pending", True) if owners else ("candidate", False))


def test_the_entry_and_the_mark_pass_over_a_goal_that_cannot_hold_them(carrier):
    target = _close_handing_on(carrier, "user_directive", rest=(
        f"OUTCOME 1: NOT MET - nobody read the live run; deferred to {TARGET}, found with {PARKED}"))
    assert [e["from_goal"] for e in target["deferred_outcomes"]] == [GID]
    assert target["owner_ask_provenance"]["kind"] == "inherited"
    parked = _stored(carrier[0], PARKED)
    assert "deferred_outcomes" not in parked and "owner_ask_provenance" not in parked


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_appends_both_land_in_either_order(carrier, order):
    project_root, port = carrier
    pair = [_entry(from_goal="g-377-10"), _entry(from_goal="g-377-11")]
    for i in order:
        assert _append(port, pair[i])[0] == 200
    assert _stored(project_root)["deferred_outcomes"] == [pair[i] for i in order]


def _burst(port, entries):
    """Send every entry at the same instant from its own thread; the status codes come back."""
    barrier = threading.Barrier(len(entries))
    codes = []

    def go(entry):
        barrier.wait()
        codes.append(_append(port, entry, gid=GID)[0])

    threads = [threading.Thread(target=go, args=(e,)) for e in entries]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return codes


def test_appenders_that_arrive_together_all_land(carrier):
    project_root, port = carrier
    entries = [_entry(from_goal=f"g-377-{n}") for n in range(10, 22)]
    assert _burst(port, entries) == [200] * len(entries)
    stored = _stored(project_root)["deferred_outcomes"]
    assert sorted(e["from_goal"] for e in stored) == sorted(e["from_goal"] for e in entries)
    assert len(stored) == len(entries), "an entry landed twice or an append overwrote another"


def test_one_obligation_appended_by_several_writers_at_once_lands_exactly_once(carrier):
    project_root, port = carrier
    entries = [_entry(deferred_by=f"agent-{n}") for n in range(6)]  # the same (from_goal, outcome_index)
    assert sorted(_burst(port, entries)) == [200] + [400] * 5
    assert len(_stored(project_root)["deferred_outcomes"]) == 1


def _wrapper(project_root, *args):
    """The real aspirations-update-goal.sh, which iteration-close do_verify runs to flip a goal to
    completed. RT_DIR points it at the fixture daemon (the device test_wrapper_aspirations_update_goal.py uses)."""
    env = os.environ.copy()
    env.update({"MIND_AGENT": "alpha", "MSYS_NO_PATHCONV": "1",
                "RT_DIR": str(project_root / "mind_api" / "state")})
    proc = subprocess.run([shutil.which("bash") or "bash", UPDATE_WRAPPER.as_posix(), *args],
                          env=env, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout + proc.stderr


def test_the_close_writer_exits_nonzero_on_the_refusal_and_zero_once_answered(carrier):
    project_root, port = carrier
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200
    rc, out = _wrapper(project_root, GID, "status", "completed")
    assert rc != 0, out  # do_verify runs this bare under set -e, so a 0 here would read as a close
    assert "deferred_outcomes_unaddressed" in out, out
    assert _stored(project_root)["status"] == "pending"
    assert _update_goal(port, "deferred_outcomes", [_entry(**MET)])[0] == 200  # control: the same goal, answered
    rc, out = _wrapper(project_root, GID, "status", "completed")
    assert rc == 0, out
    assert _stored(project_root)["status"] == "completed"
