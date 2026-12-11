"""host_is predicate () -- a goal pinned to the one box that can run it.

`intended_agent` names the AGENT and one agent runs Bodies on many boxes, so a
box-local goal was claimed and held for hours by Bodies whose box could not run
the remedy. `host_is` passes only on the named box. Identity is the fleet SSOT
`_session_telemetry._machine_id()`; every test below patches THAT function (or
its env inputs), never a copy of it. The pin also passes on the process hostname
(`socket.gethostname`), so a test that sets the box's identity sets both signals:
leaving the real hostname in play would make a pin naming a real box pass on
that box alone (rb-7949).
"""
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _session_telemetry  # noqa: E402
import predicate  # noqa: E402
from gates.check_schema import classify, valid_types  # noqa: E402

PIN = {"id": "pc-host-zc-05", "type": "host_is", "host": "zc-05", "box_local": True}


def _on_box(monkeypatch, name):
    _signals(monkeypatch, name, name)


def _signals(monkeypatch, machine_id, hostname):
    """The two identities one process can read for its box, set apart."""
    monkeypatch.setattr(_session_telemetry, "_machine_id", lambda: machine_id)
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)


def test_passes_on_the_pinned_box(monkeypatch):
    _on_box(monkeypatch, "zc-05")
    r = predicate.evaluate(dict(PIN))
    assert r.passed is True and r.evaluable is True
    assert r.observed_value == "zc-05" and r.reason == "ok"
    assert r.predicate_id == "pc-host-zc-05"


@pytest.mark.parametrize("here", ["cc-15", "zc-050", "zc-5", "unknown", ""])
def test_fails_on_any_other_box_and_says_so_as_a_measurement(monkeypatch, here):
    """A mismatch MEASURED this box, so `evaluable` stays True: the same pin passes
    on its own box, which makes it a transient gate and not a permanent one."""
    _on_box(monkeypatch, here)
    r = predicate.evaluate(dict(PIN))
    assert r.passed is False
    assert r.evaluable is True, "a host mismatch is not a malformed predicate"
    assert r.reason.startswith("host mismatch")
    assert "zc-05" in r.reason, "the reason must name the box the pin wants"
    assert r.observed_value == here


def test_case_and_surrounding_whitespace_are_ignored(monkeypatch):
    _on_box(monkeypatch, " ZC-05 ")
    assert predicate.evaluate({"type": "host_is", "host": "  zc-05"}).passed is True


@pytest.mark.parametrize("pin", [
    {"type": "host_is"},
    {"type": "host_is", "host": ""},
    {"type": "host_is", "host": "   "},
    {"type": "host_is", "host": None},
    {"type": "host_is", "host": 5},
    {"type": "host_is", "host": ["zc-05"]},
])
def test_a_pin_naming_no_box_is_unevaluable_not_a_pass(monkeypatch, pin):
    """The pin's own malformation must never read as 'this is the box'. It fails
    closed AND is flagged permanent (evaluable=False), so `goal-selector.sh blocked`
    tells the reader to fix the predicate instead of waiting."""
    _on_box(monkeypatch, "")  # even a box whose identity is empty must not match
    r = predicate.evaluate(dict(pin))
    assert r.passed is False and r.evaluable is False
    assert "missing required field: host" in r.reason


def test_unreadable_identity_fails_closed(monkeypatch):
    def boom():
        raise OSError("no hostname")
    monkeypatch.setattr(_session_telemetry, "_machine_id", boom)
    r = predicate.evaluate(dict(PIN))
    assert r.passed is False and r.evaluable is False
    assert r.reason.startswith("evaluator error")


def test_identity_is_the_fleet_ssot_not_a_second_resolution(monkeypatch):
    """Unpatched positive control: whatever `_machine_id()` says this box is, a pin
    naming that string passes, and the same pin plus a suffix does not."""
    here = _session_telemetry._machine_id()
    assert predicate.evaluate({"type": "host_is", "host": here}).passed is True
    assert predicate.evaluate({"type": "host_is", "host": here + "-x"}).passed is False


def test_machine_id_env_is_what_the_pin_compares_against(monkeypatch):
    monkeypatch.setattr(_session_telemetry, "_MACHINE_ID", None)  # drop the cache
    monkeypatch.setenv("MACHINE_ID", "Pinned-Box-9")
    assert predicate.evaluate({"type": "host_is", "host": "pinned-box-9"}).passed is True
    assert predicate.evaluate({"type": "host_is", "host": "other-box"}).passed is False


def test_a_pin_naming_the_hostname_passes_where_machine_id_names_the_box_otherwise(
        monkeypatch):
    """One box, two processes: the filer ran without MACHINE_ID and pinned the
    hostname, and the selector runs with MACHINE_ID set to the box's configured
    name. Compared on MACHINE_ID alone, that goal was hidden on every box, its own
    included (guard-5057)."""
    _signals(monkeypatch, "box-alias", "HOST-1")
    r = predicate.evaluate({"id": "pc-host-host-1", "type": "host_is", "host": "host-1"})
    assert r.passed is True and r.evaluable is True
    assert r.observed_value == "HOST-1"
    assert r.reason.startswith("ok: the pin names this box's hostname")
    assert "'box-alias'" in r.reason


def test_a_pin_naming_the_configured_name_passes_beside_a_different_hostname(monkeypatch):
    _signals(monkeypatch, "box-alias", "HOST-1")
    r = predicate.evaluate({"type": "host_is", "host": "BOX-ALIAS"})
    assert r.passed is True and r.observed_value == "box-alias" and r.reason == "ok"


def test_a_pin_matching_neither_signal_fails_and_names_both(monkeypatch):
    _signals(monkeypatch, "box-alias", "HOST-1")
    r = predicate.evaluate(dict(PIN))
    assert r.passed is False and r.evaluable is True
    assert r.observed_value == "box-alias"
    for name in ("'box-alias'", "'HOST-1'", "'zc-05'"):
        assert name in r.reason, (name, r.reason)


def test_an_unreadable_hostname_leaves_the_machine_id_compare_standing(monkeypatch):
    """The hostname is a second chance to match, never a new way to fail."""
    def boom():
        raise OSError("no hostname")
    monkeypatch.setattr(_session_telemetry, "_machine_id", lambda: "zc-05")
    monkeypatch.setattr(socket, "gethostname", boom)
    assert predicate.evaluate(dict(PIN)).passed is True
    r = predicate.evaluate({"type": "host_is", "host": "zc-06"})
    assert r.passed is False and r.evaluable is True
    assert "(hostname '')" in r.reason


def test_the_type_is_dispatched_and_listed():
    assert "host_is" in predicate.PREDICATE_TYPES
    assert "host_is" in valid_types()


def test_evaluate_all_stops_at_a_failing_pin(monkeypatch):
    """The selector calls evaluate_all(mode='fail_fast', include_skippable=False);
    a failing pin must come back as a failed result there too."""
    _on_box(monkeypatch, "cc-15")
    results = predicate.evaluate_all([dict(PIN)], mode="fail_fast", include_skippable=False)
    assert [r.passed for r in results] == [False]


def test_the_schema_gate_judges_a_pin_by_its_shape_not_by_the_box(monkeypatch):
    """check_schema judges whether a check is MALFORMED. A pin naming another box is
    well formed (verdict ok); a pin naming no box is refused."""
    _on_box(monkeypatch, "cc-15")
    assert classify({"type": "host_is", "host": "zc-05"})["verdict"] == "ok"
    assert classify({"type": "host_is"})["verdict"] == "invalid"
