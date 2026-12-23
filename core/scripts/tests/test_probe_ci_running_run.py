"""probe-ci.sh reads a run that has not ended as healthy, however the CLI spells "no conclusion yet".

The CLI prints conclusion "" for a run in progress (measured 2026-12-17). The probe tested only for
null, so one running workflow read "unverified" and the whole component read as failing.

The Python body is taken out of the script and run with subprocess.run replaced, so the test needs no
fake executable on PATH: a native Windows Python cannot start an extensionless one.
"""
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "probe-ci.sh"


def _body() -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    return text.split("<<'PYEOF'\n", 1)[1].rsplit("\nPYEOF", 1)[0]


def _probe(monkeypatch, capsys, run: dict) -> dict:
    def fake_run(cmd, **_kw):
        assert cmd[:3] == ["gh", "run", "list"], cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([run]), stderr="")

    monkeypatch.setenv("PROBE_REPOS", "acme/widget-service")
    monkeypatch.setattr(subprocess, "run", fake_run)
    exec(compile(_body(), str(SCRIPT), "exec"), {"__name__": "probe_ci_body"})
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    "status, conclusion, verdict",
    [
        ("in_progress", "", "ok"),
        ("queued", "", "ok"),
        ("in_progress", None, "ok"),
        ("completed", "success", "ok"),
        ("completed", "failure", "failed"),
        # A run that ended without a conclusion cannot be judged: it must not pass as running.
        ("completed", "", "unverified"),
    ],
)
def test_run_state_gives_this_verdict(monkeypatch, capsys, status, conclusion, verdict):
    # A fresh run: past the stale threshold a run with no conclusion reads as stuck (below).
    run = {"status": status, "conclusion": conclusion, "createdAt": _hours_ago(1),
           "name": "build", "displayTitle": "a change"}
    out = _probe(monkeypatch, capsys, run)
    assert out["checked"] == 1
    assert out["workflows"][0]["result"] == verdict
    assert out["status"] == verdict


def _hours_ago(hours: float) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize(
    "status, conclusion, hours, verdict",
    [
        # Still under the stale threshold (24 h by default): an ordinary run in flight.
        ("queued", "", 1, "ok"),
        ("in_progress", None, 23, "ok"),
        # Past it, a run with no conclusion is stuck: it says nothing about CI health, and with
        # --limit 1 it hides whatever the run before it concluded. 10 and 30 days are the ages the
        # research desk measured reading "ok" (research PR 1028).
        ("queued", "", 240, "unverified"),
        ("waiting", "", 720, "unverified"),
        ("in_progress", "", 25, "unverified"),
        # An old run that did finish is still read on its conclusion; staleness alone is not a verdict.
        ("completed", "success", 720, "ok"),
        ("completed", "failure", 720, "failed"),
    ],
)
def test_a_run_that_never_ends_is_not_read_as_healthy(monkeypatch, capsys, status, conclusion, hours, verdict):
    run = {"status": status, "conclusion": conclusion, "createdAt": _hours_ago(hours),
           "name": "build", "displayTitle": "a change"}
    out = _probe(monkeypatch, capsys, run)
    entry = out["workflows"][0]
    assert entry["result"] == verdict
    assert out["status"] == verdict
    if verdict == "unverified":
        assert entry["reason"] == "stuck_run"
        assert out["unverified"] == ["acme/widget-service (stuck_run)"]


def test_stale_hours_sets_when_a_running_run_counts_as_stuck(monkeypatch, capsys):
    monkeypatch.setenv("PROBE_STALE_HOURS", "2")
    run = {"status": "in_progress", "conclusion": "", "createdAt": _hours_ago(3),
           "name": "build", "displayTitle": "a change"}
    assert _probe(monkeypatch, capsys, run)["workflows"][0]["result"] == "unverified"
