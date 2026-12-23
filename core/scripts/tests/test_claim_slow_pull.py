"""claim-top against a pre-claim pull that outlives the claim's time budget ().

WHAT WAS MEASURED. 2026-12-22, one worker box: a claim took 1119 s, 983 s of it in
the pre-claim `iteration-push.sh --no-push`, while claim-top gave the claim
wrapper 600 s. Two claim-top runs claimed nothing after about 22 and 20 minutes.

WHAT IS PINNED. The wrapper runs the pull detached and waits CLAIM_PULL_WAIT_S for
it: a pull still running then refuses the claim with a reason, is not killed, and
the next claim waits on it instead of starting a second one. claim-top captures
the wrapper into files, so a surviving grandchild cannot hold the run open
(guard-4375), and a wrapper past its budget ends in a printed line, not a
traceback.

HARNESS. test_claim_closed_pipe_effects.py's tree: the REAL wrapper beside stub
helpers and a stub _runtime.sh, with a sleeping pull; claim_top() runs for real
with only the walk and the agent's state stubbed.
"""
from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(SCRIPT_DIR.parent), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import worker_execute as we  # noqa: E402
from test_claim_closed_pipe_effects import CLAIM, GOAL, LAUNCHER, _lines, _tree  # noqa: E402

SLOW_PULL = textwrap.dedent("""\
    #!/usr/bin/env bash
    echo started >> "${LOG_DIR}/pull-started"
    sleep "${STUB_PULL_S:-0}"
    printf '%s\\n' "$*" >> "${LOG_DIR}/pull-finished"
    exit 0
    """)


def _claim_top(tmp_path: Path, monkeypatch, wrapper: Path) -> None:
    """Point claim_top at `wrapper` and give it one eligible row and no agent state."""
    rows = json.dumps([{"goal_id": GOAL, "source": "world", "verdict": "eligible"}])
    monkeypatch.setattr(we, "_CLAIM", wrapper)
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, rows, ""))
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "state")
    for name in ("_resume_if_parked", "landed_hint", "_turn_open_hint"):
        monkeypatch.setattr(we, name, lambda *a, **k: "")


def _last_line(capsys) -> str:
    return capsys.readouterr().out.strip().splitlines()[-1]


def test_slow_pull_refuses_with_a_reason_and_the_next_claim_reuses_it(tmp_path, monkeypatch, capsys):
    wrapper = _tree(tmp_path, CLAIM.read_text(encoding="utf-8"))
    (wrapper.parent / "iteration-push.sh").write_text(SLOW_PULL, encoding="utf-8", newline="")
    # A git dir of its own keeps the wrapper's pull record inside tmp_path.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    logs = tmp_path / "logs"
    logs.mkdir()
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"ok": True, "goal": {"id": GOAL, "title": "T"}}), encoding="utf-8")
    for var in ("MIND_SID", "MIND_GOAL_ID"):
        monkeypatch.delenv(var, raising=False)
    for var, value in {"MIND_AGENT": "alpha", "STUB_LAUNCHER": LAUNCHER, "STUB_REPLY": str(reply),
                       "STUB_COUNT": str(tmp_path / "calls"), "LOG_DIR": str(logs),
                       "BODY_WM_PATH": str(tmp_path / "body-wm.yaml"),
                       "STUB_PULL_S": "6", "CLAIM_PULL_WAIT_S": "1"}.items():
        monkeypatch.setenv(var, value)
    _claim_top(tmp_path, monkeypatch, wrapper)
    # The pull (6 s) outlives the claim's own budget (4 s).
    monkeypatch.setattr(we, "_CLAIM_TIMEOUT_S", 4)

    rc = we.claim_top(10, "alpha", None)

    line = _last_line(capsys)
    assert rc == 1 and line.startswith(f"NO-CLAIM {GOAL}: the pre-claim pull is still running"), line
    assert not (tmp_path / "calls").exists(), "nothing may be claimed while the pull runs"
    assert _lines(logs / "pull-finished") == [], "the pull must still be running, not finished"
    assert (tmp_path / ".git" / "claim-pull.pid").exists()

    monkeypatch.setenv("CLAIM_PULL_WAIT_S", "60")
    monkeypatch.setattr(we, "_CLAIM_TIMEOUT_S", 90)
    rc = we.claim_top(10, "alpha", None)

    assert rc == 0 and _last_line(capsys) == f"CLAIMED {GOAL}"
    assert _lines(logs / "pull-started") == ["started"], "the second claim must not start a pull"
    assert _lines(logs / "pull-finished") == ["--no-push"], "and the first one was not killed"
    assert not list((tmp_path / ".git").glob("claim-pull.*")), "a consumed pull leaves no record"


def test_a_wrapper_past_its_budget_ends_in_a_printed_line(tmp_path, monkeypatch, capsys):
    wrapper = tmp_path / "stuck-claim.sh"
    wrapper.write_text("#!/usr/bin/env bash\nsleep 30\n", encoding="utf-8", newline="")
    _claim_top(tmp_path, monkeypatch, wrapper)
    monkeypatch.setattr(we, "_CLAIM_TIMEOUT_S", 2)
    t0 = time.monotonic()

    rc = we.claim_top(10, "alpha", None)

    assert time.monotonic() - t0 < 20
    line = _last_line(capsys)
    assert rc == 1 and line.startswith(f"NO-CLAIM {GOAL}: aspirations-claim.sh ran past 2 s"), line


def test_a_surviving_grandchild_does_not_hold_the_run(tmp_path, monkeypatch):
    """The wrapper exits at once but leaves a child holding its stdout, as a detached
    or orphaned `git` does. Captured through pipes this would sit until the child ends."""
    wrapper = tmp_path / "leaves-a-child.sh"
    wrapper.write_text('#!/usr/bin/env bash\nsleep 30 &\necho "claimed"\nexit 0\n',
                       encoding="utf-8", newline="")
    monkeypatch.setattr(we, "_CLAIM", wrapper)
    monkeypatch.setattr(we, "_CLAIM_TIMEOUT_S", 15)
    t0 = time.monotonic()

    rc, out, _err = we._claim_once(GOAL, "alpha", "world", "")

    assert (rc, out.strip()) == (0, "claimed")
    assert time.monotonic() - t0 < 12
