"""The owner-split entry point both callers use ().

`core/scripts/reflection-ownership-split.py` is the ONE caller-facing door for
the ownership rule — the iteration-close nudge and review-hypotheses Mode 2 both
go through it, so that the rule cannot drift between them (guard-2676: one
implementation, N callers). These tests pin the door: the two line SHAPES the
close distinguishes on, the degraded path, and the guarantee that a caller
resolving identity for itself cannot change the answer.

THE LINE LABEL IS LOAD-BEARING, NOT COSMETIC. iteration-close.sh echoes this
script's line verbatim, so the script — the only place holding the split —
decides whether the close says LLM-ACTION (work exists for THIS agent) or INFO
(only other agents' work exists). A caller re-deriving that from a bare count is
exactly the drift the goal was filed about.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS / "reflection-ownership-split.py"

# RELATIVE, never absolute (guard-566 / guard-4364). `ownership_of` frees a LIVE
# owner's record once resolved_at is STRANDED_HOURS (72h) old, so a fixed
# "2026-09-17T10:00:00" here was a live-owner fixture only until 2026-09-20T10:00;
# after that the identity test's held record silently became `reclaimable` and
# this file read as a CLI identity regression (, measured 2026-09-22:
# liveness {"bravo": "alive"}, reclaimable ["h-1"], held []). Mirrors FRESH in
# test_reflection_ownership.py.
FRESH = (datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds")

# An owner that is NOT a fleet agent (guard-1699): a real agent name standing in
# for "some other agent" changes what the test tests whenever that agent's
# liveness verdict moves (alive -> held, dormant/retired -> reclaimable). An
# off-roster owner probes as `unknown`, which abstains regardless of age, so the
# identity assertion depends on the caller-supplied --agent and nothing else.
OFFROSTER_OWNER = "offroster-owner-zz9"


def _run(records, agent, extra=()):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--stdin", "--agent", agent, *extra],
        input=json.dumps(records), text=True, capture_output=True, timeout=120)
    assert proc.returncode == 0, f"rc={proc.returncode} stderr={proc.stderr[:400]}"
    return proc.stdout.strip()


def _rec(rid, owner, outcome="CONFIRMED", resolved_at=FRESH):
    r = {"id": rid, "outcome": outcome, "resolved_at": resolved_at}
    if owner is not None:
        r["resolved_by"] = owner
    return r


def test_script_exists_and_is_the_documented_entry_point():
    """Anchors the path both callers hardcode. If this file moves, the close
    silently loses its nudge (the `||` there is non-fatal by design), so the
    move must break a test instead."""
    assert SCRIPT.is_file()
    close = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    assert "reflection-ownership-split.py" in close, (
        "iteration-close.sh no longer invokes the owner split — the nudge has "
        "regressed to an ownerless count (g-115-10004)")


def test_own_records_produce_an_llm_action_line_naming_ids():
    out = _run([_rec("h-1", "bravo"), _rec("h-2", "bravo")], "bravo", ["--nudge"])
    assert out.startswith("LLM-ACTION:"), out
    assert "h-1" in out and "h-2" in out, "own records must be named by id"
    assert "mine: 2" in out


def test_unowned_records_are_actionable():
    out = _run([_rec("h-1", None)], "bravo", ["--nudge"])
    assert out.startswith("LLM-ACTION:")
    assert "unowned: 1" in out


def test_empty_queue_is_silent():
    """No line at all — the close must not print a nudge when there is nothing
    to say in either direction."""
    assert _run([], "bravo", ["--nudge"]) == ""


def test_non_reflectable_only_queue_is_silent():
    """The outcome filter still runs first: a queue of EXPIRED/UNRESOLVABLE
    records is not reflection work and must not fire the nudge (g-115-6173)."""
    recs = [_rec("a", "bravo", outcome="EXPIRED"),
            _rec("b", "bravo", outcome="UNRESOLVABLE"),
            {"id": "c", "resolved_by": "bravo"}]
    assert _run(recs, "bravo", ["--nudge"]) == ""


def test_json_mode_reports_every_bucket_and_the_identity_it_used():
    out = json.loads(_run([_rec("h-1", "bravo"), _rec("h-2", None)], "bravo"))
    assert out["self_agent"] == "bravo"
    assert out["mine"] == ["h-1"]
    assert out["unowned"] == ["h-2"]
    assert out["actionable"] == 2
    assert out["degraded"] is False


def test_identity_is_taken_from_the_caller_not_guessed():
    """guard-2601 at the process boundary: the SAME queue must classify
    differently for two different agents. If this ever returns the same answer
    for both, the script has started resolving identity for itself and the
    predicate is answering a question nobody asked."""
    recs = [_rec("h-1", OFFROSTER_OWNER)]
    as_owner = json.loads(_run(recs, OFFROSTER_OWNER))
    assert as_owner["mine"] == ["h-1"] and as_owner["actionable"] == 1
    # As zeta the same record is another (unknown-liveness) agent's -> abstain.
    as_zeta = json.loads(_run(recs, "zeta"))
    assert as_zeta["mine"] == [] and as_zeta["held"] == ["h-1"]


def test_unknown_owner_liveness_abstains_and_is_reported_by_owner():
    """An unreadable/absent liveness verdict must ABSTAIN (guard-5623 permits
    proceeding only on dormant/retired/unknown-WITH-corroboration, and this
    script sees no corroboration), and must name WHO it is waiting on."""
    out = json.loads(_run([_rec("h-1", "nosuchagent-xyz")], "bravo"))
    assert out["held"] == ["h-1"]
    assert out["held_by"] == {"nosuchagent-xyz": 1}
    assert out["actionable"] == 0


def test_held_only_queue_emits_info_not_llm_action():
    """The reverse half of the fix. It must still SAY something — a silent
    filter makes a live owner's backlog invisible to everyone at once — but it
    must not ask the agent to act on records it may not touch."""
    out = _run([_rec("h-1", "nosuchagent-xyz")], "bravo", ["--nudge"])
    assert out.startswith("INFO:"), out
    assert "guard-5623" in out
    assert "nosuchagent-xyz" in out


def test_unparseable_input_degrades_loudly_not_to_a_silent_zero():
    """A broken read must not render as 'no reflection work'. That is the one
    answer it is never safe to invent (guard-2298)."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--stdin", "--agent", "bravo"],
        input="{not json", text=True, capture_output=True, timeout=120)
    assert proc.returncode == 0, "must fail OPEN — a close may never wedge here"
    out = json.loads(proc.stdout)
    assert out["degraded"] is True and out["error"]
    assert out["actionable"] == 0


def test_empty_stdin_is_a_malfunction_not_an_empty_queue():
    """guard-3707: a zero-byte reply is a malfunction, not a result."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--stdin", "--agent", "bravo"],
        input="", text=True, capture_output=True, timeout=120)
    out = json.loads(proc.stdout)
    assert out["degraded"] is True
    assert "0 bytes" in out["error"]


# ── --worklist: review-hypotheses Mode 2's Steps 1 and 1.6 (LLM-reduction item 351) ──

LEARN_MD = SCRIPTS.parent / "config" / "review-hypotheses-modes" / "learn.md"


def _load_script_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "reflection_ownership_split_for_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _worklist(records, agent="bravo"):
    return json.loads(_run(records, agent, ["--worklist"]))


def _srec(rid, owner, surprise, horizon="short", outcome="CONFIRMED"):
    r = _rec(rid, owner, outcome=outcome)
    r["surprise"] = surprise
    r["horizon"] = horizon
    return r


def test_worklist_orders_actionable_by_surprise_with_none_last():
    wl = _worklist([_srec("low", "bravo", 2), _srec("none", "bravo", None),
                    _srec("high", "bravo", 9), _srec("mid", None, 5)])
    assert [e["id"] for e in wl["actionable"]] == ["high", "mid", "low", "none"]
    assert wl["actionable"][1]["bucket"] == "unowned"
    assert wl["degraded"] is False and wl["self_agent"] == "bravo"


def test_worklist_labels_a_micro_record_micro_direct():
    """/reflect --on-hypothesis aborts on a micro record (), so the list
    must route it to the direct path, and every other record to /reflect."""
    wl = _worklist([_srec("m", "bravo", 3, horizon="micro"),
                    _srec("s", "bravo", 1, horizon="session")])
    paths = {e["id"]: e["path"] for e in wl["actionable"]}
    assert paths == {"m": "micro-direct", "s": "reflect"}


def test_worklist_drops_non_reflectable_records():
    wl = _worklist([_srec("e", "bravo", 4, outcome="EXPIRED"),
                    _srec("u", "bravo", 4, outcome="UNRESOLVABLE"),
                    _srec("c", "bravo", 1, outcome="CORRECTED")])
    assert [e["id"] for e in wl["actionable"]] == ["c"]
    assert wl["held"] == [] and wl["reclaim_line"] is None


def test_worklist_holds_an_unknown_owner_with_its_liveness():
    wl = _worklist([_srec("h-1", OFFROSTER_OWNER, 8)])
    assert wl["actionable"] == []
    assert wl["held"] == [{"id": "h-1", "resolved_by": OFFROSTER_OWNER,
                           "liveness": "unknown"}]
    assert wl["reclaim_line"] is None


def test_worklist_keeps_the_degraded_output_on_empty_stdin():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--stdin", "--agent", "bravo", "--worklist"],
        input="", text=True, capture_output=True, timeout=120)
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["degraded"] is True and "0 bytes" in out["error"]
    assert out["actionable"] == 0


def test_build_worklist_holds_a_live_owner_with_its_verdict():
    mod = _load_script_module()
    recs = [_srec("h-1", "peer", 6)]
    live = {"peer": "alive"}
    wl = mod.build_worklist(recs, mod.R.split_by_owner(recs, "bravo", live), live)
    assert wl["actionable"] == []
    assert wl["held"] == [{"id": "h-1", "resolved_by": "peer", "liveness": "alive"}]


def test_build_worklist_prints_a_reclaim_line_only_when_reclaimable():
    mod = _load_script_module()
    old = (datetime.now() - timedelta(hours=mod.R.STRANDED_HOURS + 5)
           ).isoformat(timespec="seconds")
    recs = [_srec("d-1", "sleeper", 2), _srec("s-1", "busy", 7),
            _srec("mine-1", "bravo", 1)]
    recs[1]["resolved_at"] = old
    live = {"sleeper": "dormant", "busy": "alive"}
    wl = mod.build_worklist(recs, mod.R.split_by_owner(recs, "bravo", live), live)
    assert [(e["id"], e["bucket"]) for e in wl["actionable"]] == [
        ("s-1", "reclaimable"), ("d-1", "reclaimable"), ("mine-1", "mine")]
    line = wl["reclaim_line"]
    assert line.startswith("Reclaiming 2 stranded reflectable record(s)")
    assert "d-1" in line and "s-1" in line
    assert "sleeper:dormant" in line and "busy:alive" in line
    assert f"{mod.R.STRANDED_HOURS}h" in line
    only_mine = [_srec("mine-1", "bravo", 1)]
    wl = mod.build_worklist(only_mine,
                            mod.R.split_by_owner(only_mine, "bravo", {}), {})
    assert wl["reclaim_line"] is None


def test_learn_mode_reads_the_worklist_and_returns_no_result_block():
    """Mode 2 Step 1 is one call: no whole-queue read for the model to sort and
    filter, and Step 3 reports counts instead of a learn_result block nothing
    reads."""
    text = LEARN_MD.read_text(encoding="utf-8")
    assert "Bash: py -3 core/scripts/reflection-ownership-split.py --worklist" in text
    assert "Bash: pipeline-read.sh --unreflected" not in text
    assert "learn_result" not in text
    assert 'path == "micro-direct"' in text
