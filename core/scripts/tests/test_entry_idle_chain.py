"""entry-idle-chain: aspirations/SKILL.md Phases -0.5e.0 .. -0.5e' in one call
(LLM-reduction item 364).

The five scripts are replaced by stubs in a temp scripts dir (--scripts-dir), so
no real cache, working memory or quiescence state is read. Each stub appends its
name to a log and prints/exits as the test's environment says.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
CHAIN = CORE_SCRIPTS / "entry-idle-chain.py"
sys.path.insert(0, str(CORE_SCRIPTS))
chain = importlib.import_module("entry-idle-chain")

QCC, DIC, DSG, IDLE, QG = ("quiescence-cycle-cache.py", "dry-idle-cycle-cache.py",
                           "dry-spin-guard.py", "idle-tick.sh", "quiescence-gate.py")
KEY = {QCC: "QCC", DIC: "DIC", DSG: "DSG", IDLE: "IDLE", QG: "QG"}

PY_STUB = '''import os, sys
key = {key!r}
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as fh:
    fh.write({name!r} + " " + " ".join(sys.argv[1:]) + "\\n")
sys.stdin.read()  # blocks on an inherited stdin that never closes
out = os.environ.get("STUB_OUT_" + key, "")
if out:
    print(out)
sys.exit(int(os.environ.get("STUB_RC_" + key, "0")))
'''

SH_STUB = '''#!/usr/bin/env bash
echo "idle-tick.sh $*" >> "$STUB_LOG"
cat >/dev/null  # blocks on an inherited stdin that never closes
if [ -n "${STUB_OUT_IDLE:-}" ]; then printf '%s\\n' "$STUB_OUT_IDLE"; fi
exit "${STUB_RC_IDLE:-0}"
'''


@pytest.fixture
def stubs(tmp_path):
    d = tmp_path / "scripts"
    d.mkdir()
    for name in (QCC, DIC, DSG, QG):
        (d / name).write_text(PY_STUB.format(key=KEY[name], name=name), encoding="utf-8")
    (d / IDLE).write_text(SH_STUB, encoding="utf-8")
    return d


def _run(stubs, *args, **stub_env):
    log = stubs.parent / "calls.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("STUB_")}
    env["STUB_LOG"] = str(log)
    env.update({k: str(v) for k, v in stub_env.items()})
    # An open stdin that never reaches EOF: a child that inherited it would hang.
    r_fd, w_fd = os.pipe()
    try:
        proc = subprocess.run([sys.executable, str(CHAIN), "--scripts-dir", str(stubs), *args],
                              stdin=r_fd, capture_output=True, text=True, env=env, timeout=60)
    finally:
        os.close(r_fd)
        os.close(w_fd)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return proc, calls


def _last(proc):
    return proc.stdout.rstrip("\n").splitlines()[-1]


ALL = [f"{QCC} check", f"{DIC} check", f"{DSG} check", "idle-tick.sh", f"{QG} verify-wake"]


def test_all_miss_runs_the_five_in_protocol_order_and_ends_clean(stubs):
    proc, calls = _run(stubs, STUB_OUT_QG='{"outcome": "noop"}')
    assert [c.strip() for c in calls] == ALL
    assert proc.returncode == chain.EXIT_CLEAN == 0
    assert proc.stdout == '{"outcome": "noop"}\nentry-idle: CLEAN verify-wake rc=0\n'


@pytest.mark.parametrize("key,name,ran", [
    ("QCC", "quiescence", 1), ("DIC", "dry-idle", 2), ("DSG", "dry-spin", 3)])
def test_a_check_hit_is_passed_through_verbatim_and_stops_the_chain(stubs, key, name, ran):
    banner = dict((s[0], s[3]) for s in chain.STEPS)[name]
    directive = f"{banner}\nEmit: Bash(DRY_SLEEP=1 bash core/scripts/interruptible-sleep.sh 600, run_in_background=true)"
    proc, calls = _run(stubs, **{f"STUB_OUT_{key}": directive})
    assert [c.strip() for c in calls] == ALL[:ran]
    assert proc.returncode == chain.EXIT_HIT
    assert proc.stdout == f"{directive}\nentry-idle: HIT {name}\n"


def test_idle_tick_directive_stops_before_verify_wake(stubs):
    directive = "=== IDLE TICK ===\nCHECKPOINT_SLEEP=1\n================="
    proc, calls = _run(stubs, STUB_OUT_IDLE=directive)
    assert [c.strip() for c in calls] == ALL[:4]
    assert proc.returncode == chain.EXIT_IDLE_TICK
    assert proc.stdout == f"{directive}\nentry-idle: IDLE-TICK\n"


def test_a_banner_is_the_directive_whatever_the_rc(stubs):
    proc, calls = _run(stubs, STUB_OUT_DIC="=== DRY-IDLE CACHE HIT ===", STUB_RC_DIC=1)
    assert len(calls) == 2 and proc.returncode == chain.EXIT_HIT
    assert _last(proc) == "entry-idle: HIT dry-idle failed=dry-idle:rc=1"


def test_a_crashed_check_falls_through_as_a_miss_but_is_named(stubs):
    proc, calls = _run(stubs, STUB_RC_QCC=1, STUB_RC_IDLE=3)
    assert [c.strip() for c in calls] == ALL
    assert proc.returncode == chain.EXIT_CLEAN
    assert _last(proc) == "entry-idle: CLEAN verify-wake rc=0 failed=quiescence:rc=1,idle-tick:rc=3"
    assert "quiescence exited rc=1 with no directive" in proc.stderr
    assert "idle-tick exited rc=3 with no directive" in proc.stderr


def test_hold_verify_wake_stops_after_idle_tick(stubs):
    proc, calls = _run(stubs, "--hold-verify-wake")
    assert [c.strip() for c in calls] == ALL[:4]
    assert proc.returncode == chain.EXIT_HELD
    assert proc.stdout == "entry-idle: HELD verify-wake\n"


def test_hold_still_honors_a_directive(stubs):
    proc, calls = _run(stubs, "--hold-verify-wake", STUB_OUT_QCC="=== QUIESCENCE CACHE HIT ===")
    assert len(calls) == 1 and proc.returncode == chain.EXIT_HIT


def test_verify_wake_drift_keeps_its_json_and_rc(stubs):
    payload = json.dumps({"outcome": "miss", "drifted": [{"external_id": "pr-7"}]})
    proc, _ = _run(stubs, STUB_OUT_QG=payload, STUB_RC_QG=2)
    assert proc.returncode == chain.EXIT_DRIFT
    assert proc.stdout == f"{payload}\nentry-idle: DRIFT verify-wake rc=2\n"


@pytest.mark.parametrize("rc", [1, 2, 3])
def test_a_failed_verify_wake_is_never_reported_clean(stubs, rc):
    """rc 2 without the "miss" JSON is python's can't-open-file or argparse, not a drift."""
    proc, _ = _run(stubs, STUB_OUT_QG='{"outcome": "error"}', STUB_RC_QG=rc)
    assert proc.returncode == chain.EXIT_VERIFY_ERROR
    assert _last(proc) == f"entry-idle: VERIFY-WAKE-ERROR rc={rc}"
    assert "CLEAN" not in proc.stdout


def test_a_missing_script_is_a_named_failure(stubs):
    (stubs / DSG).unlink()
    (stubs / QG).unlink()
    proc, calls = _run(stubs)
    assert [c.strip() for c in calls] == ALL[:2] + ALL[3:4]
    assert proc.returncode == chain.EXIT_VERIFY_ERROR
    assert _last(proc).startswith("entry-idle: VERIFY-WAKE-ERROR rc=")
    assert "failed=dry-spin:rc=" in _last(proc)


def test_a_usage_error_prints_no_outcome_line(stubs):
    proc, calls = _run(stubs, "--bogus")
    assert proc.returncode not in (0, 10, 11, 12, 20, 21) and calls == []
    assert "entry-idle:" not in proc.stdout


def test_steps_name_the_real_scripts_and_their_real_banners():
    """The chain only stops on the banner text each real script prints."""
    for _name, script, _args, banner in chain.STEPS:
        assert banner in (CORE_SCRIPTS / script).read_text(encoding="utf-8"), script
    assert (CORE_SCRIPTS / chain.VERIFY_WAKE[1]).is_file()
    assert "sys.exit(2 if drifted else 0)" in (CORE_SCRIPTS / chain.VERIFY_WAKE[1]).read_text(encoding="utf-8")


def test_wrapper_follows_the_repo_pattern():
    sh = CORE_SCRIPTS / "entry-idle-chain.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/entry-idle-chain.py" "$@"'):
        assert line in text.splitlines(), line
    if os.name != "nt":
        assert stat.S_IMODE(sh.stat().st_mode) == 0o755
        assert stat.S_IMODE(CHAIN.stat().st_mode) == 0o644


def _entry_block():
    text = (REPO / ".claude" / "skills" / "aspirations" / "SKILL.md").read_text(encoding="utf-8")
    start = text.index("# Phase -0.5e.0:", text.index("# Phase -0.5c.2:"))
    return text[start:text.index("# Phase -0.5d:", start)]


def test_skill_makes_one_chain_call_and_keeps_the_branch_b_input():
    block = _entry_block()
    assert block.count("Bash: MIND_AGENT=<agent> bash core/scripts/entry-idle-chain.sh") == 1
    assert "--hold-verify-wake" in block
    # the entry-battery wiring check reads this assignment form for blocked_sleep_until
    assert re.search(r"= Phase -0\.5a0 battery payload for blocked_sleep_until", block)
    for outcome in ("HIT:", "IDLE-TICK:", "HELD:", "DRIFT", "No such line"):
        assert outcome in block, outcome
    for gone in ("quiescence-cycle-cache.py check", "dry-idle-cycle-cache.py check",
                 "dry-spin-guard.py check", "Bash: core/scripts/idle-tick.sh"):
        assert gone not in block, gone
    # verify-wake is run by hand only on the HELD path, after Branch B
    assert block.count("quiescence-gate.py verify-wake") == 1
    assert block.index("HELD:") < block.index("quiescence-gate.py verify-wake") < block.index("DRIFT")


def test_battery_footer_names_the_chain_before_the_calls_it_runs():
    oeb = importlib.import_module("orchestrator-entry-battery")
    footer = oeb.PROTOCOL_FOOTER
    order = ["stranded-claim-sweep.sh", "entry-idle-chain.sh"] + [s[1] for s in chain.STEPS] + [
        chain.VERIFY_WAKE[1] + " verify-wake", "identity restore"]
    positions = [footer.index(item) for item in order]
    assert positions == sorted(positions), footer


# --digests (LLM-reduction item 526): the loader the outcome leads to runs before the outcome line.
LOADER_STUB = '''#!/usr/bin/env bash
echo "{name} $*" >> "$STUB_LOG"
if [ -n "${{STUB_SLEEP_LOADER:-}}" ]; then sleep "$STUB_SLEEP_LOADER"; fi
if [ -n "${{STUB_ERR_LOADER:-}}" ]; then printf '%s\\n' "$STUB_ERR_LOADER" >&2; fi
if [ -n "${{STUB_OUT_LOADER:-}}" ]; then printf '%s\\n' "$STUB_OUT_LOADER"; fi
exit "${{STUB_RC_LOADER:-0}}"
'''
REC, LOOP = chain.RECOVERY_LOADER, chain.LOOP_LOADER


@pytest.fixture
def dstubs(stubs):
    for name in (REC, LOOP):
        (stubs / name).write_text(LOADER_STUB.format(name=name), encoding="utf-8")
    digest = stubs.parent / "digest.md"
    digest.write_text("# digest\n", encoding="utf-8")
    return stubs, digest


@pytest.mark.parametrize("env,code,outcome", [
    ({"STUB_OUT_QG": '{"outcome": "noop"}'}, 0, "CLEAN verify-wake rc=0"),
    ({"STUB_OUT_QG": '{"outcome": "miss"}', "STUB_RC_QG": 2}, 20, "DRIFT verify-wake rc=2"),
    ({"STUB_OUT_QG": '{"outcome": "error"}', "STUB_RC_QG": 1}, 21, "VERIFY-WAKE-ERROR rc=1"),
])
def test_digests_runs_the_loop_loader_after_verify_wake_and_before_the_outcome(dstubs, env, code, outcome):
    stubs, digest = dstubs
    proc, calls = _run(stubs, "--digests", STUB_OUT_LOADER=digest, **env)
    assert [c.strip() for c in calls] == ALL + [LOOP]
    assert proc.returncode == code
    assert proc.stdout.splitlines()[-2:] == [f"digest: Read {digest}", f"entry-idle: {outcome}"]


def test_digests_runs_the_recovery_loader_on_idle_tick(dstubs):
    stubs, digest = dstubs
    directive = "=== IDLE TICK ===\nCHECKPOINT_SLEEP=1"
    proc, calls = _run(stubs, "--digests", STUB_OUT_IDLE=directive, STUB_OUT_LOADER=digest)
    assert [c.strip() for c in calls] == ALL[:4] + [REC]
    assert proc.returncode == chain.EXIT_IDLE_TICK
    assert proc.stdout == f"{directive}\ndigest: Read {digest}\nentry-idle: IDLE-TICK\n"


def test_digests_runs_no_loader_on_hit_or_held(dstubs):
    stubs, _ = dstubs
    proc, calls = _run(stubs, "--digests", STUB_OUT_QCC="=== QUIESCENCE CACHE HIT ===")
    assert proc.returncode == chain.EXIT_HIT and len(calls) == 1 and "digest:" not in proc.stdout
    proc, calls = _run(stubs, "--digests", "--hold-verify-wake")
    assert proc.returncode == chain.EXIT_HELD and calls[-1].strip() == "idle-tick.sh"
    assert proc.stdout == "entry-idle: HELD verify-wake\n"


def test_digests_in_context_only_when_the_loader_ran_clean_and_printed_nothing(dstubs):
    stubs, _ = dstubs
    proc, _ = _run(stubs, "--digests")
    assert proc.returncode == 0
    assert proc.stdout.splitlines()[-2:] == ["digest: in context", "entry-idle: CLEAN verify-wake rc=0"]


@pytest.mark.parametrize("env,why", [
    ({"STUB_RC_LOADER": 1, "STUB_ERR_LOADER": "tracker unreadable"}, f"{LOOP} rc 1: tracker unreadable"),
    ({"STUB_RC_LOADER": 3}, f"{LOOP} rc 3: no stderr"),
    ({"STUB_OUT_LOADER": "/a.md\n/b.md"}, f"{LOOP} printed 2 lines, expected one path"),
    ({"STUB_OUT_LOADER": "/no/such/digest.md"}, f"{LOOP} returned a missing or empty path"),
])
def test_a_failed_loader_is_not_checked_and_keeps_the_outcome_and_exit_code(dstubs, env, why):
    stubs, _ = dstubs
    proc, _ = _run(stubs, "--digests", **env)
    assert proc.returncode == chain.EXIT_CLEAN
    assert proc.stdout.splitlines()[-2:] == [f"digest: not checked ({why})",
                                             "entry-idle: CLEAN verify-wake rc=0"]


def test_a_missing_or_slow_loader_is_not_checked(dstubs, monkeypatch, capsys):
    stubs, _ = dstubs
    (stubs / LOOP).unlink()
    proc, _ = _run(stubs, "--digests")
    assert proc.returncode == chain.EXIT_CLEAN
    assert proc.stdout.splitlines()[-2].startswith(f"digest: not checked ({LOOP} rc ")
    monkeypatch.setattr(chain, "LOADER_TIMEOUT", 1)
    monkeypatch.setenv("STUB_LOG", str(stubs.parent / "slow.log"))
    monkeypatch.setenv("STUB_SLEEP_LOADER", "5")
    chain._digest(stubs, REC)
    assert capsys.readouterr().out == f"digest: not checked ({REC} timed out after 1s)\n"

    def boom(*a, **k):
        raise OSError("no bash")
    monkeypatch.setattr(chain.subprocess, "run", boom)
    chain._digest(stubs, REC)
    assert capsys.readouterr().out == f"digest: not checked (could not start {REC}: no bash)\n"


def test_without_digests_the_output_is_unchanged_and_no_loader_runs(dstubs):
    stubs, digest = dstubs
    proc, calls = _run(stubs, STUB_OUT_QG='{"outcome": "noop"}', STUB_OUT_LOADER=digest)
    assert [c.strip() for c in calls] == ALL
    assert proc.stdout == '{"outcome": "noop"}\nentry-idle: CLEAN verify-wake rc=0\n'


def test_the_loaders_are_the_real_check_file_loaders():
    for name, digest in ((REC, "blocked-sleep-recovery-digest.md"), (LOOP, "aspirations-loop-digest.md")):
        text = (CORE_SCRIPTS / name).read_text(encoding="utf-8")
        assert "context-reads.py\" check-file" in text and digest in text, name


def test_skill_passes_digests_and_keeps_both_loaders_as_fallbacks():
    block = _entry_block()
    assert "entry-idle-chain.sh --digests" in block
    tick = block[block.index("IDLE-TICK:"):block.index("HELD:")]
    assert "`digest:` path" in tick and "Bash: core/scripts/load-blocked-sleep-recovery.sh" in tick
    text = (REPO / ".claude" / "skills" / "aspirations" / "SKILL.md").read_text(encoding="utf-8")
    body = text[text.index("# ═══ SINGLE ITERATION"):text.index("# ═══ END SINGLE ITERATION")]
    assert "Phase -0.5e's `digest:` path" in body and "Bash: load-loop-digest.sh" in body
