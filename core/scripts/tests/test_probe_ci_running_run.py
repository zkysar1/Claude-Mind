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
    run = {"status": status, "conclusion": conclusion, "createdAt": "2026-01-01T00:00:00Z",
           "name": "build", "displayTitle": "a change"}
    out = _probe(monkeypatch, capsys, run)
    assert out["checked"] == 1
    assert out["workflows"][0]["result"] == verdict
    assert out["status"] == verdict
