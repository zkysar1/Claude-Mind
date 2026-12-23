"""fresh-eyes-program-prepass.py: `no_change` only when every check is quiet."""
import importlib.util
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "fresh-eyes-program-prepass.py"
_spec = importlib.util.spec_from_file_location("fepp", _P)
fepp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fepp)


def test_selftest_cases():
    assert fepp.selftest() == 0


def test_empty_inputs_are_review_not_no_change():
    r = fepp.decide({})
    assert r["verdict"] == "review"
    assert "signals" not in r
    assert len(r["reasons"]) >= 4


def test_directive_on_program_day_is_quiet_and_envelope_has_no_judgments():
    quiet = {"today": "2026-12-18", "program_last_updated": "2026-12-01",
             "strategic_focus": {"set_at": "2026-12-01T23:00:00"},
             "board_signals": 0, "pq_signals": 0,
             "last_full_review": "2026-11-18T00:00:00"}
    r = fepp.decide(quiet)
    assert r["verdict"] == "no_change"
    assert set(r["signals"]) == {"self_evolution_signals_count", "confirming_signal_count",
                                 "self_last_updated_days", "explicit_user_directive"}
