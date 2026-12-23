"""goal-precondition-set.py step 4d: an opening-probe wait that is blind before its safety time ().

The probe answers UNMEASURED once --since no longer reaches --after, so a window that closes before
--safety-after leaves a span in which the wait cannot open. Store, evaluator and gate log are stubs.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from test_goal_precondition_set_board_tags import PCS, _Store, _main

GATE = "precondition-blind-window"
THEN = datetime(2026, 12, 17, 0, 0, 0)


def _probe(after, since, net, tail=""):
    since_part = f"--since {since} " if since else ""
    return ('bash -c \'source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/opening-probe.sh" '
            f'--after {after} --reply-to msg-1 {since_part}--safety-after {net}{tail}\'')


def _wait(command):
    return {"type": "command_succeeds", "id": "pc-probe", "command": command, "timeout_seconds": 60}


# The four shapes stored on 2026-12-17: (after, short since, net, repaired since).
SHAPES = [("2026-12-02T05:45", "7d", "2026-12-19T05:00", "17d"),
          ("2026-12-08T02:10", "7d", "2026-12-22T12:00", "15d"),
          ("2026-11-13T11:48", "4d", "2026-12-22T12:00", "40d"),
          ("2026-12-08T05:45:13", "8d", "2026-12-22T05:45", "15d")]


@pytest.mark.parametrize("after, short, net, repaired", SHAPES)
def test_the_stored_shapes_read_blind_and_their_repairs_read_clean(after, short, net, repaired):
    span = PCS.probe_blind_span(_wait(_probe(after, short, net)), THEN)
    closes = datetime.fromisoformat(after) + timedelta(days=int(short[:-1]))
    assert (span["closes"], span["safety_after"]) == (closes.isoformat(timespec="seconds"), net)
    assert PCS.probe_blind_span(_wait(_probe(after, span["min_since"], net)), THEN) is None
    assert PCS.probe_blind_span(_wait(_probe(after, repaired, net)), THEN) is None


@pytest.mark.parametrize("command", [
    _probe("2026-12-16T00:00:00", "3d", "2026-12-19T00:00:00"),          # closes exactly at the net
    _probe("2026-12-01T00:00:00", "1d", "2026-12-10T00:00:00"),          # the net has passed
    'bash opening-probe.sh --after 2026-12-16T00:00:00 --since 1d',       # no net to measure against
    'bash board-read.sh --after 2026-12-01T00:00:00 --since 1d --safety-after 2027-01-01T00:00:00',
])
def test_a_wait_with_no_blind_span_is_left_alone(command):
    assert PCS.probe_blind_span(_wait(command), THEN) is None


def test_a_missing_since_is_the_probes_one_day_and_a_later_commands_since_is_not_borrowed():
    cmd = _probe("2026-12-16T00:00:00", "", "2026-12-25T00:00:00", " || bash board-read.sh --since 90d")
    assert PCS.probe_blind_span(_wait(cmd), THEN)["since"] == "1d"


def _rows(logged):
    return [(a[1], k) for a, k in logged if a and a[0] == GATE]


BLIND = _wait(_probe("2099-01-01T00:00:00", "3d", "2099-02-01T00:00:00"))
OVERRIDE = "--override-blind-window"


def test_main_refuses_names_the_span_writes_nothing_and_logs_a_block(monkeypatch, capsys):
    store = _Store()
    rc, _, err, logged = _main(monkeypatch, capsys, store, BLIND)
    assert rc == PCS.RC_USAGE and store.writes == []
    assert "blind from 2099-01-04T00:00:00 to 2099-02-01T00:00:00" in err and "--since 31d" in err
    assert [d for d, _ in _rows(logged)] == ["block"]


def test_the_override_writes_and_logs_its_reason(monkeypatch, capsys):
    store = _Store()
    rc, _, _, logged = _main(monkeypatch, capsys, store, BLIND, OVERRIDE, "held to the net on purpose")
    assert rc == 0 and len(store.writes) == 1
    assert [(d, k["override_reason"]) for d, k in _rows(logged)] == [("override", "held to the net on purpose")]


def test_an_unchanged_wait_is_not_refused(monkeypatch, capsys):
    store = _Store(pcs=[BLIND])
    rc, _, _, logged = _main(monkeypatch, capsys, store, BLIND)
    assert rc == 0 and store.writes == [] and _rows(logged) == []


@pytest.mark.parametrize("why", ["  ", "one\ntwo"])
def test_a_blank_or_two_line_override_is_a_usage_error(monkeypatch, capsys, why):
    rc, _, _, _ = _main(monkeypatch, capsys, _Store(), BLIND, OVERRIDE, why)
    assert rc == PCS.RC_USAGE
