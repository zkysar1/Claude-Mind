"""test_recurring_close_no_retrieval_applicable.py —  regression test.

recurring-close.sh must accept ``--no-retrieval-applicable "<reason>"`` and hand
it to ``iteration-close.sh --phase state-update`` (and to NO other phase), so a
recurring close whose Phase 4.26 retrieval feedback was attested all-noise can
clear the gate in ONE run instead of failing and needing a hand re-run.

PRE-FIX DIVERGENCE, kept verbatim so a later reader can see these tests could
fail (guard-7260). Measured 2026-10-14 on cc-16 (Linux 6.8.0-142-generic) at
HEAD 7087930eff, before the fix:

    $ bash core/scripts/recurring-close.sh --no-retrieval-applicable "mechanical goal"
    recurring-close: unknown flag --no-retrieval-applicable          # rc=2

iteration-close.sh already parsed the flag (L800, ``NO_RETRIEVAL_APPLICABLE="$2"``)
and handed it to phase-4-26-gate.sh inside do_state_update (L2614-2622); the
wrapper's ``-*)`` catch-all was the only thing between a caller and that path.
phase-4-26-gate.py blocks every ``utilization_method=all_noise`` manifest and
passes it only when given the flag, so every such recurring close ended
``state-update=fail(1)`` and the caller re-ran iteration-close.sh by hand.

THE CHAIN for g-115-11742, and what each link is tested against (every link runs
LIVE code; the only substitutions are a recording stub for iteration-close.sh in
the wrapper link, and a fixture manifest for the gate):

  1. wrapper parser + STATE_EXTRA + run_phase dispatch   (recurring-close.sh)
  2. iteration-close.sh's own ``--goal`` / ``--no-retrieval-applicable`` arms and
     its gate-forward fragment (do_state_update, L2614-2622)
  3. the real phase-4-26-gate.sh -> phase-4-26-gate.py verdict + override ledger

NOT covered, deliberately: the ~280 lines of do_state_update BEFORE the gate
(unchanged by this fix) and the writers after it. The ordering the filer asked to
confirm (guard-1235) was read from source: journal-append.sh is invoked at
L2907 and iteration-commit.sh at L2975, both AFTER the gate at L2614-2622, so a
gate pass lets them fire once and a gate block (today's behavior) never fired
them -- a hand re-run did not double-fire either.

Corrected premise (g-115-11742; recorded, not asserted by a test): the goal text
said verify and learning-gate "reject unknown flags". For THIS flag that is not
literally true -- iteration-close.sh's parser is one global case block, so it
accepts the flag on every phase and only do_state_update consumes it. The flag
is still confined to STATE_EXTRA: one consumer, one phase, same as the sibling
flags.

Cross-refs:
  - g-115-11742 (this fix); g-115-3192 (the quality-flag sibling, whose tests pin
    only the parser and the dispatch line -- g-115-3631)
  - guard-7247 (value-taking flag used bare eats the next flag)
  - core/scripts/recurring-close.sh, core/scripts/iteration-close.sh,
    core/scripts/phase-4-26-gate.py
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
RECURRING_CLOSE_SH = CORE_SCRIPTS / "recurring-close.sh"
ITERATION_CLOSE_SH = CORE_SCRIPTS / "iteration-close.sh"

from _bash_helpers import BASH  # rb-1472 / guard-580: never bare "bash"
from _bash_script import run_bash_text

FLAG = "--no-retrieval-applicable"
# Shell metacharacters on purpose: the reason is free text and must survive as ONE
# argv element. No newline -- the stub's record format is one line per call.
REASON = "mechanical goal; 'single' \"double\" $HOME `tick` *glob* and spaces"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _run_wrapper(args: list[str]) -> subprocess.CompletedProcess:
    """Invoke the real wrapper with args that stop at its parser / usage guard.

    Every call here omits goal-id / outcome / source, so the script exits at the
    usage check (or earlier, at the parser) BEFORE touching any store.
    """
    return subprocess.run(
        [BASH, RECURRING_CLOSE_SH.as_posix(), *args],
        capture_output=True,
        text=True,
        env={"MIND_AGENT": "alpha", **os.environ},  # an unbound session is refused before the parser
        cwd=REPO_ROOT.as_posix(),
    )


# ── Link 1a: the parser ──────────────────────────────────────────────────────


def test_flag_with_a_reason_is_not_rejected_as_unknown():
    res = _run_wrapper([FLAG, "purely mechanical goal"])
    out = res.stdout + res.stderr
    assert "unknown flag" not in out, out
    # Fell through to the usage guard (goal/outcome/source absent): the parser took it.
    assert "Usage: recurring-close.sh" in out, out


def test_usage_text_names_the_flag():
    out = (lambda r: r.stdout + r.stderr)(_run_wrapper([]))
    assert FLAG in out, out


def test_unknown_flags_are_still_rejected():
    """This fix widens the parser by one arm; the catch-all must survive."""
    out = (lambda r: r.stdout + r.stderr)(_run_wrapper(["--not-a-real-flag"]))
    assert "unknown flag" in out, out


@pytest.mark.parametrize(
    "args",
    [
        [FLAG],                    # bare and last: no value at all
        [FLAG, ""],                # empty reason: the gate would see "no override"
        [FLAG, "--tree-updated"],  # bare before a flag: would EAT it (guard-7247)
    ],
    ids=["bare", "empty", "eats-next-flag"],
)
def test_a_missing_or_flag_shaped_reason_is_refused_loudly(args):
    """A value flag used bare must fail at the parser, not forward garbage.

    Asserts the SPECIFIC refusal (guard-1082), not merely rc != 0: rc=2 also
    comes from "MIND_AGENT not set" and from the usage guard, and either would
    pass a coarse check for the wrong reason.
    """
    res = _run_wrapper(args)
    out = res.stdout + res.stderr
    assert res.returncode == 2, (res.returncode, out)
    assert FLAG in out and "reason" in out, out
    assert "Usage: recurring-close.sh" not in out, (
        "refused by falling through to the usage guard, i.e. the parser "
        f"swallowed the bad value silently: {out!r}"
    )


# ── Link 1b: STATE_EXTRA ─────────────────────────────────────────────────────


def _state_extra_fragment() -> str:
    text = _text(RECURRING_CLOSE_SH)
    start = text.index("STATE_EXTRA=()")
    end = text.index("run_phase verify", start)
    return text[start:end]


def _eval_state_extra(reason: str, **quality: str) -> list[str]:
    """Run the LIVE STATE_EXTRA block; return the array, NUL-delimited."""
    defaults = {
        "TREE_UPDATED": "",
        "TREE_UPDATED_OVERRIDE": "",
        "ARTIFACTS_COUNT": "",
        "ENCODING_SCORE": "",
        "FINDINGS_COUNT": "",
    }
    defaults.update(quality)
    assigns = "\n".join(f'{k}="${{T_{k}-}}"' for k in defaults)
    script = (
        "set -uo pipefail\n"
        f"{assigns}\n"
        'NO_RETRIEVAL_APPLICABLE="${T_NRA-}"\n'
        f"{_state_extra_fragment()}\n"
        'printf "%s\\0" "${STATE_EXTRA[@]+"${STATE_EXTRA[@]}"}"\n'
    )
    env = {**os.environ, "T_NRA": reason}
    env.update({f"T_{k}": v for k, v in defaults.items()})
    res = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    return [p for p in res.stdout.split("\0") if p != ""]


def test_state_extra_is_empty_when_the_flag_is_not_supplied():
    assert _eval_state_extra("") == []


def test_state_extra_carries_flag_and_reason_as_two_elements():
    assert _eval_state_extra(REASON) == [FLAG, REASON]


def test_state_extra_keeps_the_quality_flags_alongside():
    out = _eval_state_extra(REASON, TREE_UPDATED="true", ARTIFACTS_COUNT="5")
    assert out[out.index(FLAG) + 1] == REASON, out
    assert "--tree-updated" in out and out[out.index("--artifacts-count") + 1] == "5", out


def test_common_array_does_not_carry_the_flag():
    """COMMON reaches verify, learning-gate and state-update alike."""
    m = re.search(r"^COMMON=\((.*)\)$", _text(RECURRING_CLOSE_SH), re.MULTILINE)
    assert m, "COMMON array assignment not found"
    assert FLAG not in m.group(1)


# ── Link 1c: the wrapper's live dispatch, end to end, against a recording stub ──

STUB = r"""#!/usr/bin/env bash
# Records one line per call: argv joined by US (0x1f). Stands in for iteration-close.sh.
{ for a in "$@"; do printf '%s\x1f' "$a"; done; printf '\n'; } >> "$STUB_LOG"
exit "${STUB_RC:-0}"
"""


def _wrapper_fragments() -> str:
    """The LIVE parser, run_phase() and dispatch lines of recurring-close.sh.

    Marker-based extraction, as test_recurring_close_quality_flags.py does for
    STATE_EXTRA. Every marker is an str.index() -- a refactor that moves one makes
    this test fail loudly (ValueError) instead of passing over nothing -- and the
    fragments are sanity-checked below.
    """
    t = _text(RECURRING_CLOSE_SH)
    a = t.index('\nGOAL_ID=""\n') + 1
    w = t.index("while [[ $# -gt 0 ]]; do", a)
    b = t.index("\ndone\n", w) + len("\ndone\n")
    parser = t[a:b]

    c = t.index("\nCOMMON=(--goal", b) + 1
    r = t.index("\nrun_phase() {", c)
    d = t.index("\n}\n", r) + len("\n}\n")
    common_and_run_phase = t[c:d]

    e = t.index("\nVERIFY_EXTRA=()", d) + 1
    s = t.index("\nrun_phase state-update ", e)
    f = t.index("\n", s + 1) + 1
    arrays_verify_state = t[e:f]

    # learning-gate / productivity sit AFTER the force_tree_encoding bypass block,
    # which shells out to siblings that do not exist in the sandbox; take the lines only.
    g = t.index("\nrun_phase learning-gate ", f) + 1
    p = t.index("\nrun_phase productivity ", g)
    h = t.index("\n", p + 1) + 1
    tail = t[g:h]

    assert 'case "$1" in' in parser and "--source" in parser
    assert "run_phase()" in common_and_run_phase and "COMMON=" in common_and_run_phase
    assert "STATE_EXTRA=()" in arrays_verify_state and "run_phase verify" in arrays_verify_state
    assert "learning-gate" in tail and "productivity" in tail
    return "\n".join([parser, common_and_run_phase, arrays_verify_state, tail])


def _drive_wrapper(tmp_path: Path, *extra: str) -> dict[str, list[str]]:
    """Run the live wrapper dispatch; return {phase: argv} as iteration-close.sh saw it."""
    stub_dir = tmp_path / "scripts"
    stub_dir.mkdir(exist_ok=True)
    stub = stub_dir / "iteration-close.sh"
    stub.write_text(STUB, encoding="utf-8")
    stub.chmod(0o755)
    log = tmp_path / "calls.log"
    if log.exists():
        log.unlink()
    script = "\n".join([
        "set -uo pipefail",
        f"SCRIPT_DIR={shlex.quote(stub_dir.as_posix())}",
        'FAILED_PHASE=""',
        _wrapper_fragments(),
    ])
    # From a file: this script runs about 12 KB, over the 8,186 characters a Windows
    # `bash -c` argument can carry ().
    res = run_bash_text(
        script, "g-chain-1", "deep", "--source", "world", "--summary", "unit summary", *extra,
        capture_output=True, text=True, cwd=tmp_path.as_posix(),
        env={**os.environ, "STUB_LOG": log.as_posix()},
    )
    assert res.returncode == 0, res.stderr
    calls: dict[str, list[str]] = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        argv = line.split("\x1f")[:-1]
        calls[argv[argv.index("--phase") + 1]] = argv
    return calls


ALL_PHASES = {"verify", "state-update", "learning-gate", "productivity-check"}


def test_only_state_update_receives_the_flag(tmp_path):
    calls = _drive_wrapper(tmp_path, FLAG, REASON)
    assert set(calls) == ALL_PHASES, sorted(calls)
    su = calls["state-update"]
    assert su.count(FLAG) == 1 and su[su.index(FLAG) + 1] == REASON, su
    for phase in ALL_PHASES - {"state-update"}:
        assert FLAG not in calls[phase], (phase, calls[phase])
        assert REASON not in calls[phase], (phase, calls[phase])


def test_flag_does_not_displace_the_rest_of_the_state_update_argv(tmp_path):
    """The override rides ALONGSIDE --goal/--source/--summary/--outcome, never instead."""
    su = _drive_wrapper(tmp_path, FLAG, REASON)["state-update"]
    for expected in (["--goal", "g-chain-1"], ["--source", "world"],
                     ["--summary", "unit summary"], ["--outcome", "deep"]):
        assert su[su.index(expected[0]) + 1] == expected[1], (expected, su)


def test_no_phase_receives_the_flag_when_it_is_not_supplied(tmp_path):
    """The paired control: omitted flag => byte-identical dispatch to before the fix."""
    calls = _drive_wrapper(tmp_path)
    for phase, argv in calls.items():
        assert FLAG not in argv, (phase, argv)


# ── Link 2 + 3: the wrapper's argv, through iteration-close's live arms and gate-forward ──


def _session(goal_id: str, **over) -> dict:
    """A manifest in the shape the REAL retrieve.sh path writes.

    Same fixture as test_phase_4_26_gate._session (that file is the source of
    truth for the shape): schema 3, goal_id set, non-empty population, and NO
    ``retrieval_performed`` key -- absent means performed (g-115-3126).
    """
    d = {
        "schema_version": 3,
        "goal_id": goal_id,
        "tree_nodes_loaded": ["node-a", "node-b"],
        "supplementary_items": ["rb-001", "guard-001"],
        "utilization_pending": False,
        "utilization_method": "all_noise",
        "inference_stats": {"helpful": 0, "noise": 4, "unknown": 0},
    }
    d.update(over)
    return d


def _iteration_close_pieces() -> tuple[str, str, str]:
    """(--goal arm, --no-retrieval-applicable arm, gate-forward fragment), all LIVE."""
    t = _text(ITERATION_CLOSE_SH)
    loop_start = t.index('\nwhile [[ $# -gt 0 ]]; do\n    case "$1" in\n        --phase)')
    loop_end = t.index("\ndone\n", loop_start)
    loop = t[loop_start:loop_end]
    goal_arm = re.search(r"^[ \t]*--goal\)[^\n]*;;[ \t]*$", loop, re.MULTILINE)
    nra_arm = re.search(
        r"^[ \t]*--no-retrieval-applicable\)[^\n]*;;[ \t]*$", loop, re.MULTILINE)
    assert goal_arm and nra_arm, "iteration-close.sh main parse loop lost an arm"

    a = t.index('    local gate_args=(--goal "$GOAL_ID")')
    end_marker = "        exit 1\n    fi\n"
    b = t.index(end_marker, a) + len(end_marker)
    fragment = t[a:b]
    assert "phase-4-26-gate.sh" in fragment and "NO_RETRIEVAL_APPLICABLE" in fragment
    return goal_arm.group(0), nra_arm.group(0), fragment


def _run_through_the_gate(tmp_path: Path, state_update_argv: list[str], session: dict):
    """Feed a state-update argv to iteration-close's LIVE arms + gate step + REAL gate.

    MIND_AGENT_DIR / MIND_WORLD / MIND_META are the documented test seams
    (_paths.py); without them the real gate would read and write the LIVE agent
    session and the LIVE override ledger. STORAGE_BACKEND=local per guard-955.
    """
    agent = tmp_path / "agent"
    (agent / "session").mkdir(parents=True, exist_ok=True)
    (agent / "session" / "retrieval-session.json").write_text(
        json.dumps(session), encoding="utf-8")
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    meta = tmp_path / "meta"
    meta.mkdir(exist_ok=True)

    goal_arm, nra_arm, fragment = _iteration_close_pieces()
    script = f"""set -uo pipefail
SCRIPT_DIR={shlex.quote(CORE_SCRIPTS.as_posix())}
GOAL_ID=""; NO_RETRIEVAL_APPLICABLE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
{goal_arm}
{nra_arm}
        *) shift ;;
    esac
done
gate_step() {{
{fragment}
}}
gate_step
"""
    env = {**os.environ,
           "MIND_AGENT_DIR": agent.as_posix(),
           "MIND_WORLD": world.as_posix(),
           "MIND_META": meta.as_posix(),
           "STORAGE_BACKEND": "local"}
    res = subprocess.run([BASH, "-c", script, "_", *state_update_argv],
                         capture_output=True, text=True, env=env, cwd=REPO_ROOT.as_posix())
    return res, world


def test_wrapper_override_clears_the_gate_in_one_run(tmp_path):
    """The goal's outcome 2: --all-noise + the flag passes phase-4-26-gate in ONE run.

    The argv fed to the gate is whatever the LIVE wrapper handed to
    iteration-close.sh for state-update -- not a hand-built list.
    """
    su = _drive_wrapper(tmp_path, FLAG, REASON)["state-update"]
    res, world = _run_through_the_gate(tmp_path, su, _session("g-chain-1"))

    assert res.returncode == 0, (res.returncode, res.stdout, res.stderr)
    payload = json.loads(res.stdout)
    assert payload["verdict"] == "pass" and payload["override"] is True, payload
    assert payload["override_reason"] == REASON, payload
    assert "all_noise" in payload["original_block_reason"], payload
    ledger = world / "phase-4-26-overrides.jsonl"
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln]
    assert [(r["goal_id"], r["reason"]) for r in rows] == [("g-chain-1", REASON)], rows


def test_without_the_flag_the_same_run_is_blocked(tmp_path):
    """THE PAIRED CONTROL (guard-1082): identical chain, flag omitted => the gate
    blocks. If this ever passes, the harness is not exercising the gate and the
    test above proves nothing."""
    su = _drive_wrapper(tmp_path)["state-update"]
    res, world = _run_through_the_gate(tmp_path, su, _session("g-chain-1"))

    assert res.returncode == 1, (res.returncode, res.stdout, res.stderr)
    assert "BLOCKED: Phase 4.26 gate refuses state-update for g-chain-1" in res.stderr, res.stderr
    assert json.loads(res.stdout)["verdict"] == "block"
    assert not (world / "phase-4-26-overrides.jsonl").exists()
