"""Tests for obligation-abbreviate.py against the real schema and the auditor's own validator.
No agent session file is read: budget, checkpoint and banner are passed in."""
import importlib.util
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


oa = _load("obligation_abbreviate", "obligation-abbreviate.py")
AUDIT = oa._audit()
SCHEMA = AUDIT._load_schema()
BANNER = "CTX: raw 71% | of-autocompact 93% | zone tight | to-compact 9000 tokens | env x | updated y"


def decide(obl, cond, oc=None, zone="tight", cp=None, banner=BANNER):
    return oa.decide(obl, cond, oc, AUDIT, SCHEMA, {"zone": zone} if zone else None, cp, banner)


def test_tight_zone_prints_claim_then_banner():
    r = decide("state-update", "tight")
    assert r["allowed"] and r["obligation"] == "state"
    assert r["journal_lines"] == ["OBLIGATION ABBREVIATED: state — context_budget.zone == tight", BANNER]
    assert "journal-merge.sh" in r["minimum_inline"]


def test_minimum_inline_never_asks_for_the_retired_loop_state_write():
    # Review of PR 768: the abbreviated state and learn paths must not tell the model to
    # wm-set loop_state, the stale overwrite LLM-reduction item 537 retired.
    for obl in ("state-update", "learn"):
        r = decide(obl, "tight")
        assert r["allowed"] and "wm-set loop_state" not in r["minimum_inline"]
        assert "Leave loop_state alone" in r["minimum_inline"]


def test_tight_claim_refused_when_zone_is_not_tight():
    r = decide("learn", "tight", zone="normal")
    assert not r["allowed"] and "observed zone=normal" in r["reason"]
    assert not decide("learn", "tight", zone=None)["allowed"]


def test_routine_on_spark_uses_checkpoint_and_no_banner():
    r = decide("spark", "routine", cp={"outcome_class": "routine"}, zone="normal")
    assert r["allowed"] and r["journal_lines"] == ["OBLIGATION ABBREVIATED: spark — outcome_class == routine"]
    assert decide("spark", "routine", oc="routine", zone="normal")["allowed"]


def test_routine_refused_on_mismatch_or_deep():
    r = decide("verify", "routine", oc="routine", cp={"outcome_class": "deep"})
    assert not r["allowed"] and "checkpoint outcome_class=deep" in r["reason"]
    assert not decide("verify", "routine", oc="deep")["allowed"]


def test_schema_disallowed_condition_and_unknown_phase():
    assert decide("state", "routine", oc="routine")["reason"] == "schema disallows this condition"
    assert decide("reflect", "tight")["reason"] == "unknown obligation phase"


def test_unavailable_banner_refuses_tight():
    r = decide("verify", "tight", banner="CTX: unavailable (no budget file: ...)")
    assert not r["allowed"] and "no banner" in r["reason"]
    assert not decide("verify", "tight", banner=lambda: "")["allowed"]


def test_main_bad_args():
    assert oa.main(["--obligation", "verify"]) == 2
