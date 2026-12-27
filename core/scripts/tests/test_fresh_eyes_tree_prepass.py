"""fresh-eyes-tree-prepass.py: `no_change` only when every check is quiet."""
import importlib.util
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "fresh-eyes-tree-prepass.py"
_spec = importlib.util.spec_from_file_location("fetp", _P)
fetp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetp)


def test_selftest_cases():
    assert fetp.selftest() == 0


def test_empty_inputs_are_review_not_no_change():
    r = fetp.decide({})
    assert r["verdict"] == "review"
    assert "entry" not in r
    assert len(r["reasons"]) >= 5


def test_balanced_s7_and_same_day_l1_op():
    quiet = {"skew": {"any_flagged": False},
             "emergence": {"s4_new_l1_candidates": [], "s6_cross_domain_leaks": [],
                           "s7_reparent_signals": {"status": "balanced", "findings": []}},
             "stamp": {"timestamp": "2026-12-10T23:00:00",
                       "world_goals_count_at_last_fire": 100},
             "growth_log": [], "entry_count": 100, "cadence": 200, "cap_pct": 10.0,
             "today": "2026-12-18", "world_count": 310}
    assert fetp.decide(quiet)["verdict"] == "no_change"
    # an L1 op on the stamp's own day counts as new (conservative)
    quiet["growth_log"] = [{"op": "L1_ADD", "date": "2026-12-10"}]
    assert fetp.decide(quiet)["verdict"] == "review"
