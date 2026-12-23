""": utilization-feedback.py's increment of a displaced id, run against the REAL daemon handler.

core/scripts/tests/test_utilization_feedback_displaced.py fakes the daemon one level below the
client, so it can only say what its author believes the daemon says. These cases run the same client
code through the in-process daemon of conftest.py (running_daemon) and read the STORE afterwards:

  - the daemon's own refusal is parsed by the client's own regex (a reworded refusal turns this red
    before it quietly turns every displaced id back into a refusal);
  - a displaced id's credit lands on the record that HOLDS the id and not on the one re-id'd off
    it, in both stores that carry utilization counters;
  - the record re-id'd OFF an id is credited by ITS id with no retry and no report line;
  - on a counter-spool box the plain call is spooled, the store is untouched, and no key is sent
    (guard-7991).

g-306-784 adds the review-flag write (POST /v1/store/set-field) to the same pins: the real refusal
parses, the flag lands on the record that HOLDS the id and not on the one re-id'd off it, and the
record re-id'd off the id is flagged by its own id with no retry.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from mind_api.tests.test_store_set_field_displacement import (
    _by_id, _guard_rec, _mark_displaced, _post, _rb_pair, _world)

_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

FIELD = "utilization.times_helpful"


@pytest.fixture
def ufb():
    """utilization-feedback.py is hyphenated, so import it by path (a fresh module per test: the
    per-close tally is module state)."""
    spec = importlib.util.spec_from_file_location(
        "ufb_daemon_under_test", _SCRIPTS / "utilization-feedback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def _client_of_this_daemon(running_daemon, ufb, monkeypatch, tmp_path):
    """Point the REAL _rt client at the in-process daemon, hermetically: its own port file, an agent
    header, no bearer from the environment or .env.local, no SID, and the counter lane OFF (the
    spool case turns it on)."""
    _, port = running_daemon
    port_file = tmp_path / "daemon.port"
    port_file.write_text(str(port), encoding="utf-8")
    monkeypatch.setenv("RT_PORT_FILE", str(port_file))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.delenv("MIND_API_TOKEN", raising=False)
    monkeypatch.delenv("UTILIZATION_COUNTERS_SPOOLED", raising=False)
    monkeypatch.setattr(ufb._rt, "_ENV_LOCAL_TOKEN", "")


def _guard_pair(running_daemon):
    """guard-700 kept the id; guard-701 was re-id'd OFF guard-700 by a collision."""
    project_root, port = running_daemon
    for gid, rule in (("guard-700", "check the oven timer before leaving the kitchen"),
                      ("guard-701", "read the whole diff before approving a merge")):
        status, body = _post(port, "/v1/store/append", {"store": "guardrails"},
                             json.dumps(_guard_rec(id=gid, rule=rule)).encode())
        assert status == 200, body
    path = _world(project_root, "guardrails.jsonl")
    _mark_displaced(path, "guard-701", "guard-700")
    return path


def _counter(path, rec_id, name):
    return _by_id(path, rec_id).get("utilization", {}).get(name, 0)


def _summary(ufb, capsys):
    ufb.report_increment_outcomes()
    return [ln for ln in capsys.readouterr().err.splitlines()
            if ln.startswith("[utilization-feedback]")]


def test_the_real_refusal_names_the_key_of_the_record_that_holds_the_id(ufb, running_daemon):
    port, path, key_holder, key_successor = _rb_pair(running_daemon)

    status, body = _post(port, "/v1/store/increment",
                         {"store": "reasoning-bank", "id": "rb-700", "field": FIELD})

    assert status == 409, body
    detail = json.loads(body)["detail"]
    found = ufb._HOLDER_KEY_RE.search(detail)
    assert found and found.group(1) == key_holder, detail
    assert key_successor in detail, "the refusal also names the record re-id'd off the id"


def test_a_displaced_id_lands_on_the_record_that_holds_it(ufb, running_daemon, capsys):
    _, path, _, _ = _rb_pair(running_daemon)

    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_helpful")

    assert _counter(path, "rb-700", "times_helpful") == 1, "the credit never landed"
    assert _counter(path, "rb-701", "times_helpful") == 0, "the record re-id'd off the id was written"
    (line,) = _summary(ufb, capsys)
    assert "1 displaced id(s) landed after one asserted retry" in line
    assert "did not land" not in line


def test_a_displaced_guardrail_id_lands_on_the_record_that_holds_it(ufb, running_daemon, capsys):
    path = _guard_pair(running_daemon)

    ufb.increment_supplementary("guard-700", "guardrail", "times_noise")

    assert _counter(path, "guard-700", "times_noise") == 1, "the credit never landed"
    assert _counter(path, "guard-701", "times_noise") == 0
    (line,) = _summary(ufb, capsys)
    assert "1 displaced id(s) landed after one asserted retry" in line


def test_the_record_re_idd_off_an_id_is_credited_by_its_own_id_with_no_retry(
        ufb, running_daemon, capsys):
    _, path, _, _ = _rb_pair(running_daemon)

    ufb.increment_supplementary("rb-701", "reasoning_bank", "times_helpful")

    assert _counter(path, "rb-701", "times_helpful") == 1
    assert _counter(path, "rb-700", "times_helpful") == 0
    assert _summary(ufb, capsys) == [], "its own id is not displaced: no refusal, no retry, no line"


def test_on_a_spool_box_the_plain_increment_is_spooled_and_no_key_is_sent(
        ufb, running_daemon, monkeypatch, capsys):
    monkeypatch.setenv("UTILIZATION_COUNTERS_SPOOLED", "1")
    _, path, _, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_helpful")

    assert path.read_bytes() == before, \
        "a key leaves the spool lane and writes the content record (guard-7991)"
    assert _summary(ufb, capsys) == []


# --------------------------------------------------------------------------
# : the review flag, the write that follows an increment
# --------------------------------------------------------------------------

FLAG = "auto_flagged_for_review"


def test_the_real_set_field_refusal_names_the_key_of_the_record_that_holds_the_id(
        ufb, running_daemon):
    port, path, key_holder, key_successor = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, body = _post(port, "/v1/store/set-field",
                         {"store": "reasoning-bank", "id": "rb-700", "field": FLAG,
                          "value": "true"})

    assert status == 409, body
    detail = json.loads(body)["detail"]
    found = ufb._HOLDER_KEY_RE.search(detail)
    assert found and found.group(1) == key_holder, detail
    assert key_successor in detail, "the refusal also names the record re-id'd off the id"
    assert path.read_bytes() == before, "the refused write changed the store"


def test_a_displaced_id_is_flagged_on_the_record_that_holds_it(ufb, running_daemon, capsys):
    _, path, _, _ = _rb_pair(running_daemon)

    ufb.set_supplementary_field("rb-700", "reasoning_bank", FLAG, "true")

    assert _by_id(path, "rb-700").get(FLAG) is True, "the flag never landed"
    assert not _by_id(path, "rb-701").get(FLAG), "the record re-id'd off the id was flagged"
    (line,) = _summary(ufb, capsys)
    assert "1 displaced id(s) flagged after one asserted retry" in line
    assert "did not land" not in line


def test_a_displaced_guardrail_id_is_flagged_on_the_record_that_holds_it(
        ufb, running_daemon, capsys):
    path = _guard_pair(running_daemon)

    ufb.set_supplementary_field("guard-700", "guardrail", FLAG, "true")

    assert _by_id(path, "guard-700").get(FLAG) is True, "the flag never landed"
    assert not _by_id(path, "guard-701").get(FLAG)
    (line,) = _summary(ufb, capsys)
    assert "1 displaced id(s) flagged after one asserted retry" in line


def test_the_record_re_idd_off_an_id_is_flagged_by_its_own_id_with_no_retry(
        ufb, running_daemon, capsys):
    _, path, _, _ = _rb_pair(running_daemon)

    ufb.set_supplementary_field("rb-701", "reasoning_bank", FLAG, "true")

    assert _by_id(path, "rb-701").get(FLAG) is True
    assert not _by_id(path, "rb-700").get(FLAG)
    assert _summary(ufb, capsys) == [], "its own id is not displaced: no refusal, no retry, no line"
