"""Branch proof for the stop-complete (quiesce) predicate ( outcome 3).

Drives `decide` / `decide_agent` / `live_claude_pids` directly — they are pure,
so every branch is reachable without a fleet, a daemon, or a scheduled window.

Two invariants are under test and only one of them is obvious:

  * the DECLARED case — `verify` must refuse while a stop turn is still writing,
    which on the file signals is a STALE `agent-mode` beside a fresh
    `agent-state` (the D1-written / D7-unwritten window);
  * the case the prose predicate does NOT survive — a WORKER box. Its
    `agents/*/session/` is gitignored and therefore box-local, so `agent-state`
    reads IDLE and `agent-mode` reads newer-than-state on a box that is
    mid-unit. Measured on cc-09 2026-09-17 during this very goal. With the
    reducer stopped (claim rc=4) both file signals and the claim signal say
    "quiesced" and ONLY the live-process signal refuses.

Plus the fail-closed direction: every unreadable or unrecognised signal must
return UNKNOWN (rc=2), never QUIESCED — and a non-vacuity proof that the
all-positive fixture really is the one the quiesced branch needs, so an
always-refuse implementation cannot pass this file.

guard-1165: no module-level os.environ mutation and no sys.modules stubs.
"""

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from stop_complete import (  # noqa: E402
    QUIESCED,
    UNKNOWN,
    WRITING,
    decide,
    decide_agent,
    live_claude_pids,
)

# A fully-positive row: IDLE, agent-mode written AFTER agent-state, no live
# claim, no foreign claude process. The ONE shape that authorizes the window.
QUIET = {
    "agent": "alpha",
    "agent_state": "IDLE",
    "state_mtime": 1000.0,
    "mode_mtime": 2000.0,
    "claim_rc": 4,
    "claude_pids": [],
}


def row(**over):
    r = dict(QUIET)
    r.update(over)
    return r


def test_the_all_positive_row_is_quiesced_and_rc_zero():
    """Non-vacuity: without this the refuse-everything implementation passes."""
    assert decide_agent(QUIET)["verdict"] == QUIESCED
    out = decide([QUIET])
    assert out["verdict"] == QUIESCED
    assert out["rc"] == 0


# ---------------------------------------------------------------------------
# The declared case: a stop caught between D1 and D7.
# ---------------------------------------------------------------------------

def test_agent_mode_older_than_agent_state_is_a_stop_in_flight():
    v = decide_agent(row(state_mtime=2000.0, mode_mtime=1000.0))
    assert v["verdict"] == WRITING
    assert "STALE" in v["reason"]


def test_agent_mode_absent_beside_a_state_file_is_a_stop_that_never_reached_d7():
    v = decide_agent(row(mode_mtime=None))
    assert v["verdict"] == WRITING
    assert "D7" in v["reason"]


def test_equal_mtimes_are_quiesced_not_a_stop_in_flight():
    # D1 and D7 inside one filesystem-timestamp granule is a COMPLETED stop.
    assert decide_agent(row(state_mtime=2000.0, mode_mtime=2000.0))["verdict"] == QUIESCED


# ---------------------------------------------------------------------------
# The worker-box trap — the reason the process signal is load-bearing.
# ---------------------------------------------------------------------------

def test_worker_box_reads_quiesced_on_every_file_signal_while_it_is_writing():
    """All three non-process signals are positive; the live process refuses."""
    file_and_claim_only = row(claude_pids=[])
    assert decide_agent(file_and_claim_only)["verdict"] == QUIESCED, (
        "fixture guard: the worker box's file+claim signals really do read clean"
    )
    v = decide_agent(row(claude_pids=[7855]))
    assert v["verdict"] == WRITING
    assert "7855" in v["reason"]


def test_a_live_claim_is_decisive_even_when_the_box_is_quiet():
    v = decide_agent(row(claim_rc=0))
    assert v["verdict"] == WRITING
    assert "LIVE" in v["reason"]


def test_agent_state_running_is_decisive():
    assert decide_agent(row(agent_state="RUNNING"))["verdict"] == WRITING


# ---------------------------------------------------------------------------
# Fail-closed: rc=4 is necessary, never sufficient; nothing else is evidence.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rc", [1, 2, 3, 124, 127])
def test_a_claim_rc_that_is_neither_live_nor_absent_is_unknown_never_quiesced(rc):
    v = decide_agent(row(claim_rc=rc))
    assert v["verdict"] == UNKNOWN
    assert decide([row(claim_rc=rc)])["rc"] == 2


@pytest.mark.parametrize("field", ["claim_rc", "claude_pids"])
def test_an_unreadable_signal_is_unknown_never_quiesced(field):
    assert decide_agent(row(**{field: None}))["verdict"] == UNKNOWN


def test_an_unreadable_agent_state_is_unknown():
    assert decide_agent(row(agent_state=None, state_mtime=None))["verdict"] == UNKNOWN


def test_an_unrecognised_agent_state_is_unknown_not_quiesced():
    assert decide_agent(row(agent_state="UNINITIALIZED"))["verdict"] == UNKNOWN


def test_no_agents_measured_is_unknown_not_quiesced():
    out = decide([])
    assert out["verdict"] == UNKNOWN
    assert out["rc"] == 2


# ---------------------------------------------------------------------------
# Box-level composition.
# ---------------------------------------------------------------------------

def test_one_writing_agent_refuses_the_whole_box():
    out = decide([QUIET, row(agent="bravo", claim_rc=0)])
    assert out["verdict"] == WRITING
    assert out["rc"] == 1
    assert "bravo" in out["reason"]


def test_writing_outranks_unknown_so_the_operator_hears_the_decisive_one():
    out = decide([row(agent="a", claim_rc=2), row(agent="b", agent_state="RUNNING")])
    assert out["verdict"] == WRITING
    assert "b" in out["reason"] and "a" not in out["reason"].split(":")[0]


# ---------------------------------------------------------------------------
# live_claude_pids — self-exclusion by ancestry.
# ---------------------------------------------------------------------------

# Shape measured on cc-09 2026-09-17: the CLI (7855) -> bash (552938, the
# checker) -> bash -> the CLI's bundled search binary, which keeps comm
# `claude.exe` while carrying someone else's argv. A pid-equality self-exclusion
# counts its own tree; an args match (`pgrep -f claude`) counts its own grep.
SELF_TREE = [
    (7854, 1, "node"),
    (7855, 7854, "claude"),
    (552938, 7855, "bash"),
    (552941, 552938, "bash"),
    (552944, 552941, "claude.exe"),
]


def test_the_checkers_own_claude_tree_is_excluded_root_and_descendants():
    assert live_claude_pids(SELF_TREE, self_pid=552938) == []


def test_a_foreign_claude_is_counted_while_self_is_excluded():
    table = SELF_TREE + [(9001, 1, "claude")]
    assert live_claude_pids(table, self_pid=552938) == [9001]


def test_run_from_outside_any_claude_process_nothing_is_excluded():
    """The driver's own shape: `lxc exec`/`ssh` has no claude ancestry."""
    assert live_claude_pids(SELF_TREE, self_pid=1) == [7855, 552944]


def test_a_pid_whose_parent_is_gone_does_not_hang_the_ancestry_walk():
    table = [(4242, 999999, "claude"), (4243, 4242, "bash")]
    assert live_claude_pids(table, self_pid=4243) == []
    assert live_claude_pids(table, self_pid=7) == [4242]


def test_a_parent_cycle_terminates():
    table = [(10, 11, "bash"), (11, 10, "bash"), (12, 1, "claude")]
    assert live_claude_pids(table, self_pid=10) == [12]


# ---------------------------------------------------------------------------
# The WRAPPER, end to end. The pure module above cannot catch a broken TSV
# round-trip, a heredoc quoting fault, a bad sys.path, or an rc that never
# reaches the caller — and `run-scoped-suite.sh --since` reported
# stop-complete-check.sh as UNMAPPED (referenced by no test), which is the gap
# these two close. guard-580: resolve the interpreter, never a bare "bash".
# ---------------------------------------------------------------------------

import json  # noqa: E402
import subprocess  # noqa: E402

from _runtime_bash import BASH  # noqa: E402

WRAPPER = SCRIPTS / "stop-complete-check.sh"


def _run(*args):
    return subprocess.run(
        [BASH, WRAPPER.as_posix(), *args],
        cwd=str(SCRIPTS.parents[1]), capture_output=True, text=True, timeout=300,
    )


def test_wrapper_never_authorizes_the_window_for_an_agent_it_cannot_read():
    """The fail-closed property, and the only one stable on every box.

    An agent with no session files here has an unreadable `agent-state`, so the
    verdict must not be QUIESCED and rc must not be 0 — whatever this box's
    claim daemon and process table happen to say.
    """
    p = _run("--agent", "no-such-agent-for-tests")
    assert p.returncode != 0, p.stdout + p.stderr
    assert "stop-complete:" in p.stdout
    assert "QUIESCED" not in p.stdout.split("\n")[0]
    assert "-> rc=" in p.stdout


def test_wrapper_json_mode_emits_the_decide_payload_and_rc_agrees_with_it():
    p = _run("--agent", "no-such-agent-for-tests", "--json")
    payload = json.loads(p.stdout)
    assert payload["verdict"] in (QUIESCED, WRITING, UNKNOWN)
    assert payload["rc"] == p.returncode, "the wrapper must pass decide()'s rc through"
    assert [a["agent"] for a in payload["agents"]] == ["no-such-agent-for-tests"]


# ---------------------------------------------------------------------------
# The BOX question (, unit 4). agent-state, agent-mode and the runner claim are
# reducer-side, so a box whose only Body is a worker passes all of them. box-busy.sh is folded in
# by apply_box_busy (pure), and the wrapper passes the probe's rc and first line to it.
# ---------------------------------------------------------------------------

import os  # noqa: E402
import shutil  # noqa: E402
import time  # noqa: E402

from stop_complete import RC, apply_box_busy  # noqa: E402

_QUIET = {"verdict": QUIESCED, "rc": 0, "reason": "all 1 agent(s) quiesced on this box", "agents": []}
_WRITING = {"verdict": WRITING, "rc": 1, "reason": "alpha: runner claim is LIVE", "agents": []}
_UNK = {"verdict": UNKNOWN, "rc": 2, "reason": "alpha: no evidence", "agents": []}
_NONE_SEEN = "BOX stage (this box): NONE_SEEN"
_BUSY = "BOX stage (this box): BUSY - 1 live Body"
_UNKNOWN = "BOX stage (this box): UNKNOWN"


@pytest.mark.parametrize("res,rc,first,expect", [
    (_QUIET, 1, _NONE_SEEN, QUIESCED),      # the only combination that opens the window
    (_QUIET, 0, _BUSY, WRITING),            # a worker Body the reducer-side signals cannot see
    (_QUIET, 2, _UNKNOWN, UNKNOWN),         # cannot rule a Body out
    (_QUIET, 0, _NONE_SEEN, UNKNOWN),       # NONE_SEEN printed with the wrong exit is not a pass
    (_QUIET, 1, _BUSY, UNKNOWN),            # BUSY printed with exit 1 is not a verdict either
    (_QUIET, 1, "", UNKNOWN),               # no output
    (_QUIET, 7, _NONE_SEEN, UNKNOWN),       # any other exit
    (_QUIET, None, "", UNKNOWN),            # the probe never ran
    (_WRITING, 1, _NONE_SEEN, WRITING),     # a quiet probe never downgrades a decisive WRITING
    (_WRITING, 0, _BUSY, WRITING),
    (_WRITING, 2, _UNKNOWN, WRITING),
    (_UNK, 1, _NONE_SEEN, UNKNOWN),
    (_UNK, 0, _BUSY, WRITING),              # precedence WRITING > UNKNOWN
])
def test_apply_box_busy_table(res, rc, first, expect):
    out = apply_box_busy(res, rc, first)
    assert out["verdict"] == expect and out["rc"] == RC[expect], out
    assert out["box_busy"]["rc"] == rc


def test_apply_box_busy_does_not_mutate_its_input():
    before = dict(_QUIET)
    apply_box_busy(_QUIET, 0, _BUSY)
    assert _QUIET == before


def _stage_wrapper(tmp_path, probe_rc, probe_out):
    """A staged repo: the real wrapper, decision module and _paths.sh; STUB probe, claim runner and ps."""
    root = tmp_path / "repo"
    sc = root / "core" / "scripts"
    sc.mkdir(parents=True)
    for name in ("stop-complete-check.sh", "stop_complete.py", "_paths.sh"):
        shutil.copy(SCRIPTS / name, sc / name)
    (sc / "runner-claim.sh").write_text("#!/usr/bin/env bash\nexit 4\n")  # 4 = released
    (sc / "box-busy.sh").write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' " + repr(probe_out) + "\nexit " + str(probe_rc) + "\n")
    sess = root / "agents" / "alpha" / "session"
    sess.mkdir(parents=True)
    (sess / "agent-state").write_text("IDLE\n")
    (sess / "agent-mode").write_text("assistant\n")
    now = time.time()
    os.utime(sess / "agent-state", (now - 60, now - 60))
    os.utime(sess / "agent-mode", (now, now))  # written AFTER agent-state: the D7 order
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "ps").write_text("#!/usr/bin/env bash\nexit 0\n")  # an empty process table, rc 0
    (shim / "ps").chmod(0o755)
    return root, shim


def _run_staged(root, shim, *args):
    # The stub ps must come first on PATH. Git for Windows' bin/bash.exe puts /mingw64/bin:/usr/bin ahead of a
    # dir injected through the env, so the real ps ran there (guard-4445): prepend inside bash, in MSYS form
    # (/c/..., no drive colon to split PATH on).
    stub = shim.as_posix()
    if len(stub) > 1 and stub[1] == ":":
        stub = "/" + stub[0].lower() + stub[2:]
    env = dict(os.environ, STUB_DIR=stub)
    return subprocess.run(
        [BASH, "-c", 'PATH="$STUB_DIR:$PATH"; exec bash "$0" "$@"',
         (root / "core" / "scripts" / "stop-complete-check.sh").as_posix(), *args],
        cwd=str(root), capture_output=True, text=True, timeout=300, env=env,
    )


def test_wrapper_opens_the_window_only_when_the_probe_says_none_seen(tmp_path):
    """Positive control: with every reducer-side signal quiet and the probe NONE_SEEN, rc 0."""
    root, shim = _stage_wrapper(tmp_path, 1, _NONE_SEEN)
    p = _run_staged(root, shim, "--agent", "alpha", "--json")
    payload = json.loads(p.stdout)
    assert (p.returncode, payload["verdict"]) == (0, QUIESCED), (p.stdout, p.stderr)
    assert payload["box_busy"]["seen"] == "none_seen"


@pytest.mark.parametrize("rc,out,verdict", [(0, _BUSY, WRITING), (2, _UNKNOWN, UNKNOWN)])
def test_wrapper_refuses_when_only_a_worker_is_running(tmp_path, rc, out, verdict):
    """The same quiet reducer-side signals, but the probe sees a Body or cannot rule one out."""
    root, shim = _stage_wrapper(tmp_path, rc, out)
    p = _run_staged(root, shim, "--agent", "alpha", "--json")
    payload = json.loads(p.stdout)
    assert (p.returncode, payload["verdict"]) == (RC[verdict], verdict), (p.stdout, p.stderr)
    assert payload["rc"] == p.returncode


def test_wrapper_refuses_when_the_probe_is_missing(tmp_path):
    root, shim = _stage_wrapper(tmp_path, 1, _NONE_SEEN)
    (root / "core" / "scripts" / "box-busy.sh").unlink()
    p = _run_staged(root, shim, "--agent", "alpha", "--json")
    payload = json.loads(p.stdout)
    assert (p.returncode, payload["verdict"]) == (2, UNKNOWN), (p.stdout, p.stderr)
