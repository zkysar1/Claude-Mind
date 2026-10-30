"""Recovery must not blank the live reducer's team-state in_flight (2026-10-27).

THE INCIDENT. Worker Body zc-08 was recovered (`/start --recover`) while cc-04
held alpha's runner claim. session-manifest-clear.sh ran `team-state.py
clear-in-flight --agent alpha` unconditionally (rb-671), and in_flight is
AGENT-keyed: every instance of alpha shares that one row, so the clear blanked
the LIVE reducer's in-flight goal and made a working agent look idle to every
partner's selector (guard-2474 clause 1).

The fix asks `reducer_self_fence.live_holder_elsewhere` first and keeps the row
when a LIVE claim sits on another box. Every other outcome keeps rb-671's clear,
so both directions are pinned here (guard-4166: a fix whose effect is an absence
needs a positive control).

guard-1165: no module-level os.environ mutation, no sys.modules stubs. The
status call is injected, so no daemon is reached.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from reducer_self_fence import live_holder_elsewhere  # noqa: E402

LIVE_ON_CC04 = ("[runner-claim] status: LIVE (backend=own-cloud) — 'alpha' is RUNNING on "
                "'cc-04', heartbeat 401s old (threshold 3900s), token-fp 21305e03e6b030ba\n")
NO_ENV_FILE = Path("/nonexistent/.env.local")


def _runner(rc=0, out=LIVE_ON_CC04, calls=None):
    def run(argv, **kwargs):
        if calls is not None:
            calls.append(argv)
        return SimpleNamespace(returncode=rc, stdout=out, stderr="")
    return run


def _ask(machine="zc-08", backend="own-cloud", **runner_kw):
    env = {"MACHINE_ID": machine}
    if backend is not None:
        env["STORAGE_BACKEND"] = backend
    return live_holder_elsewhere("alpha", str(SCRIPTS), NO_ENV_FILE,
                                 run=_runner(**runner_kw), environ=env)


def test_a_live_claim_on_another_box_keeps_the_row():
    assert _ask(machine="zc-08") == "cc-04"


def test_the_holder_itself_still_clears_its_own_row():
    """Positive control: a crashed reducer recovered on its own box is rb-671's case."""
    assert _ask(machine="cc-04") is None


def test_no_live_claim_keeps_rb671s_clear():
    assert _ask(rc=4, out="[runner-claim] status: STALE ...\n") is None


def test_an_unreadable_holder_is_not_evidence():
    assert _ask(out="[runner-claim] status: LIVE but no holder line\n") is None


def test_a_failed_status_call_is_not_evidence():
    def boom(argv, **kwargs):
        raise OSError("daemon unreachable")
    env = {"MACHINE_ID": "zc-08", "STORAGE_BACKEND": "own-cloud"}
    assert live_holder_elsewhere("alpha", str(SCRIPTS), NO_ENV_FILE, run=boom, environ=env) is None


def test_a_non_owncloud_backend_never_runs_the_status_call():
    """guard-955 pins tests to STORAGE_BACKEND=local, and the isolated-world
    rb-671 test runs this path: it must not reach a daemon (guard-1547)."""
    calls = []
    assert _ask(backend="local", calls=calls) is None
    assert calls == []


def test_an_unset_backend_is_treated_as_owncloud():
    calls = []
    assert _ask(backend=None, calls=calls) == "cc-04"
    assert len(calls) == 1 and "status" in calls[0]


def test_manifest_clear_asks_before_it_clears():
    """Wiring: the check must sit in front of the clear, and skip it."""
    text = (SCRIPTS / "session-manifest-clear.sh").read_text(encoding="utf-8")
    ask = text.index("live_holder_elsewhere(agent_name")
    clear = text.index('"clear-in-flight"')
    assert ask < clear
    assert "sys.exit(0)" in text[ask:clear], "a kept row must exit before the clear"
