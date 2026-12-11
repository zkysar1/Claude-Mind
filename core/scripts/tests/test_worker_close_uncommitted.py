"""Pins a worker Body's completed deep close checking its own uncommitted work ().

THE DEFECT: iteration-close.sh set the uncommitted-work auto-override for every completed deep
close by a BODY_ROLE=worker Body, on the premise that worker-loop Phase 3.8 had committed the
unit's files and pushed the carrier ref. Nothing checked the premise, so a close could land
'completed' while its change sat uncommitted on the Body's disk: a blind review of ten sampled
worker closes on 2026-12-05 found three such closes, each with its artifact absent from main.

THE CONTRACT PINNED HERE:
  1. gates.uncommitted_work.worker_unit_dirty keeps the dirty framework files (untracked ones
     included) written at or after the claim as the unit's own. Dirt older than the claim, a
     file whose latest edit-log row since the claim names another session, and a deleted file
     never count as the unit's own.
  2. uncommitted-work-gate.py --worker-own exits 3 with the refusal on stderr when the unit left
     a framework file uncommitted. Otherwise it exits 0: silent on a clean pass, one NOTE line on
     stderr when it could not check (its own faults included) or set a peer's file aside. The
     claim time is naive UTC whatever the box's TZ. It logs a firing for a refusal and for a
     check that could not run, never for a pass (one firing append can cost seconds).
  3. do_verify asks that question whenever a worker's close is about to skip the status write's
     gate on an auto reason (a completed deep close, or a drained close, which tells the check
     --drain so the closer's own writes are a peer's), and refuses on rc 3, unless a co-resident
     Body holds the tree lock (allowed, and the override reason says so). It keeps the reason on
     rc 0, and on any other rc after a WARN. A reducer, a recurring goal, a routine or
     non-completed undrained close and a caller's own override never run it.
  4. With --drain the gate counts the claim's sessions alone, as the domain-suite gate does.

HOW THESE TESTS RUN THE REAL CODE. The gate tests build throwaway git repos and run the real
function and the real CLI. The wiring tests extract the real auto-override block from do_verify at
test time and run it under the file's own `set -euo pipefail` against stand-in scripts that record
their argv, so no store is read.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runtime_bash import BASH  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import _do_verify_body  # noqa: E402

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
UWG = CORE_SCRIPTS / "uncommitted-work-gate.py"
GATE_ID = "worker-close-uncommitted-gate"
ME, PEER = "a" * 32, "b" * 32


def worker_unit_dirty(*args, **kwargs):
    """The function under test, imported at call time: this file still collects, and its other
    tests still run, on a tree where the function is missing (as in a mutation proof)."""
    from gates.uncommitted_work import worker_unit_dirty as fn
    return fn(*args, **kwargs)


# ─── 1. worker_unit_dirty ─────────────────────────────────────────────────

def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _repo(tmp_path: Path) -> Path:
    """A repo whose files are all committed, so the tree starts clean."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    (work / "core" / "scripts").mkdir(parents=True)
    (work / "core" / "scripts" / "base.py").write_text("x = 1\n", encoding="utf-8")
    (work / "core" / "scripts" / "old.py").write_text("y = 1\n", encoding="utf-8")
    (work / "requirements.txt").write_text("a\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "base")
    return work


def _write(repo: Path, rel: str, text: str, mtime: float | None = None) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(p, (mtime, mtime))


def _ledger(tmp_path: Path, rows: list[dict]) -> Path:
    p = tmp_path / "uncommitted-edits.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return p


def test_a_file_written_since_the_claim_is_the_units_own_whether_tracked_or_new(tmp_path):
    repo = _repo(tmp_path)
    claim = time.time() - 600
    _write(repo, "core/scripts/base.py", "x = 2\n")
    _write(repo, "core/scripts/tests/test_new.py", "def test_x():\n    pass\n")
    _write(repo, ".claude/skills/some-skill/SKILL.md", "# a new skill\n")
    out = worker_unit_dirty(repo, claim, {ME}, None)
    assert out["own"] == [".claude/skills/some-skill/SKILL.md", "core/scripts/base.py",
                          "core/scripts/tests/test_new.py"], out
    assert out["peer"] == out["older"] == out["unknown_age"] == []


def test_dirt_older_than_the_claim_is_another_units_leftover(tmp_path):
    repo = _repo(tmp_path)
    claim = time.time() - 600
    _write(repo, "core/scripts/old.py", "y = 2\n", mtime=claim - 3600)
    _write(repo, "requirements.txt", "b\n")   # not framework code: never counted at all
    out = worker_unit_dirty(repo, claim, {ME}, None)
    assert out == {"own": [], "peer": [], "older": ["core/scripts/old.py"], "unknown_age": []}


def test_the_slack_keeps_a_write_made_just_before_the_recorded_claim(tmp_path):
    repo = _repo(tmp_path)
    claim = time.time() - 600
    _write(repo, "core/scripts/base.py", "x = 2\n", mtime=claim - 30)
    assert worker_unit_dirty(repo, claim, {ME}, None, slack_s=60)["own"] == ["core/scripts/base.py"]
    assert worker_unit_dirty(repo, claim, {ME}, None, slack_s=0)["older"] == ["core/scripts/base.py"]


def test_another_sessions_latest_write_since_the_claim_makes_the_file_a_peers(tmp_path):
    repo = _repo(tmp_path)
    claim = time.time() - 600
    _write(repo, "core/scripts/base.py", "x = 2\n")
    _write(repo, "core/scripts/old.py", "y = 2\n")
    now = time.time()
    rows = [{"file": "core/scripts/base.py", "mtime": now - 300, "sid": ME},
            {"file": "core/scripts/base.py", "mtime": now - 100, "sid": PEER},  # the peer wrote last
            {"file": "core/scripts/old.py", "mtime": now - 100, "sid": PEER},
            {"file": "core/scripts/old.py", "mtime": now - 50, "sid": ME}]      # this unit wrote last
    out = worker_unit_dirty(repo, claim, {ME}, _ledger(tmp_path, rows))
    assert out["peer"] == ["core/scripts/base.py"] and out["own"] == ["core/scripts/old.py"], out


def test_an_unattributed_row_or_one_older_than_the_claim_excuses_nothing(tmp_path):
    repo = _repo(tmp_path)
    claim = time.time() - 600
    _write(repo, "core/scripts/base.py", "x = 2\n")
    _write(repo, "core/scripts/old.py", "y = 2\n")
    rows = [{"file": "core/scripts/base.py", "mtime": time.time() - 60, "sid": ""},  # names no session
            {"file": "core/scripts/old.py", "mtime": claim - 3600, "sid": PEER}]      # before the claim
    out = worker_unit_dirty(repo, claim, {ME}, _ledger(tmp_path, rows))
    assert out["own"] == ["core/scripts/base.py", "core/scripts/old.py"] and out["peer"] == [], out


def test_a_missing_ledger_excuses_nothing(tmp_path):
    repo = _repo(tmp_path)
    _write(repo, "core/scripts/base.py", "x = 2\n")
    out = worker_unit_dirty(repo, time.time() - 600, {ME}, tmp_path / "absent.jsonl")
    assert out["own"] == ["core/scripts/base.py"]


def test_a_deleted_file_has_no_age_and_is_reported_not_counted(tmp_path):
    repo = _repo(tmp_path)
    (repo / "core" / "scripts" / "old.py").unlink()
    out = worker_unit_dirty(repo, time.time() - 600, {ME}, None)
    assert out["unknown_age"] == ["core/scripts/old.py"] and out["own"] == []


# ─── 2. uncommitted-work-gate.py --worker-own ─────────────────────────────

def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _uwg(repo: Path, *args: str, goal: str = "g-999-01", tz: str | None = None):
    env = dict(os.environ, MIND_AGENT="nobody-test-agent", STORAGE_BACKEND="local")
    env.pop("MIND_SID", None)
    if tz:
        env["TZ"] = tz
    return subprocess.run([sys.executable, str(UWG), "--goal-id", goal, "--repo-path", str(repo),
                           "--worker-own", *args], cwd=str(PROJECT_ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)


def _err(p: subprocess.CompletedProcess) -> str:
    """stderr without _paths' warning about the test agent's missing local-paths.conf."""
    return "".join(ln for ln in p.stderr.splitlines(keepends=True)
                   if not ln.startswith("[_paths] WARN:"))


def test_worker_own_refuses_on_3_naming_the_files_and_the_remedy(tmp_path):
    repo = _repo(tmp_path)
    _write(repo, "core/scripts/base.py", "x = 2\n")
    p = _uwg(repo, "--since", _iso(time.time() - 600), "--sid", ME)
    assert p.returncode == 3, p.stdout + p.stderr
    err = _err(p)
    assert err.startswith("uncommitted-work-gate: REFUSED: g-999-01") and "core/scripts/base.py" in err
    assert "iteration-push.sh --push-worker-ref" in err and "--override-uncommitted" in err
    assert p.stdout == ""


def test_worker_own_is_silent_on_a_clean_tree_and_on_dirt_older_than_the_claim(tmp_path):
    repo = _repo(tmp_path)
    clean = _uwg(repo, "--since", _iso(time.time() - 600))
    assert (clean.returncode, clean.stdout, _err(clean)) == (0, "", "")
    _write(repo, "core/scripts/old.py", "y = 2\n", mtime=time.time() - 7200)
    old = _uwg(repo, "--since", _iso(time.time() - 600))
    assert (old.returncode, old.stdout, _err(old)) == (0, "", "")


def test_worker_own_reads_the_claim_time_as_utc_whatever_the_box_tz(tmp_path):
    """A box east of UTC read a naive claim time as local, which opens the window hours early."""
    repo = _repo(tmp_path)
    claim = time.time() - 600
    _write(repo, "core/scripts/old.py", "y = 2\n", mtime=claim - 7200)   # two hours before the claim
    p = _uwg(repo, "--since", _iso(claim), tz="Asia/Tokyo")
    assert (p.returncode, _err(p)) == (0, ""), p.stderr


def test_worker_own_fails_open_when_no_claim_time_can_be_read(tmp_path):
    repo = _repo(tmp_path)
    _write(repo, "core/scripts/base.py", "x = 2\n")
    p = _uwg(repo, goal="not-a-goal-id")
    assert p.returncode == 0 and "fail-open" in _err(p), p.stderr


def _load_cli():
    spec = importlib.util.spec_from_file_location("_uwg_cli_under_test", UWG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cli_in_process(monkeypatch, tmp_path, *argv):
    """Run the CLI's main() here, with its firings sent to a tmp META dir."""
    import _gate_log
    meta = tmp_path / "meta"
    meta.mkdir()
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setenv("MIND_AGENT", "nobody-test-agent")
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.setattr(_gate_log, "META_DIR", meta)
    monkeypatch.setattr(sys, "argv", ["uncommitted-work-gate.py", *argv])
    rc = _load_cli().main()
    recs = [json.loads(ln) for f in meta.glob("gate-firings*.jsonl")
            for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return rc, recs


def test_a_refusal_logs_exactly_one_block_firing(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    _write(repo, "core/scripts/base.py", "x = 2\n")
    rc, recs = _cli_in_process(monkeypatch, tmp_path, "--goal-id", "g-999-01", "--repo-path", str(repo),
                               "--worker-own", "--since", _iso(time.time() - 600))
    assert rc == 3 and len(recs) == 1, recs
    assert (recs[0]["gate_id"], recs[0]["decision"]) == (GATE_ID, "block")
    assert recs[0]["extra"]["own"] == 1 and "core/scripts/base.py" in recs[0]["trigger_matched"]


def test_a_clean_pass_logs_no_firing(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    rc, recs = _cli_in_process(monkeypatch, tmp_path, "--goal-id", "g-999-01", "--repo-path", str(repo),
                               "--worker-own", "--since", _iso(time.time() - 600))
    assert (rc, recs) == (0, [])


def test_a_check_that_could_not_run_logs_a_fail_open_firing(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    rc, recs = _cli_in_process(monkeypatch, tmp_path, "--goal-id", "not-a-goal-id", "--repo-path",
                               str(repo), "--worker-own")
    assert rc == 0 and [(r["gate_id"], r["decision"]) for r in recs] == [(GATE_ID, "fail_open")], recs


def _cli_with_ledger(monkeypatch, ledger: Path, *argv: str, closer: str) -> int:
    """main() here, closing as session `closer`, with the edit log the gate reads pointed at `ledger`."""
    monkeypatch.setenv("MIND_AGENT", "nobody-test-agent")
    monkeypatch.setenv("MIND_SID", closer)
    monkeypatch.setattr(sys, "argv", ["uncommitted-work-gate.py", *argv])
    cli = _load_cli()
    real = cli._load_domain_suite_gate

    def with_ledger():
        dsg = real()
        dsg.edits_ledger = lambda agent: ledger
        return dsg

    monkeypatch.setattr(cli, "_load_domain_suite_gate", with_ledger)
    return cli.main()


def test_a_drained_close_does_not_charge_the_closers_own_write_to_the_unit(monkeypatch, tmp_path, capsys):
    """The closer's latest write is the unit's own on a close the closer ran, and a peer's on a
    drained close, whose closer ran none of the unit (g-375-146)."""
    repo = _repo(tmp_path)
    now = time.time()
    _write(repo, "core/scripts/base.py", "x = 2\n", mtime=now - 60)
    ledger = _ledger(tmp_path, [{"file": "core/scripts/base.py", "mtime": now - 60, "sid": ME}])
    argv = ("--goal-id", "g-999-01", "--repo-path", str(repo), "--worker-own", "--since", _iso(now - 600))
    assert _cli_with_ledger(monkeypatch, ledger, *argv, closer=ME) == 3
    capsys.readouterr()
    assert _cli_with_ledger(monkeypatch, ledger, *argv, "--drain", closer=ME) == 0
    assert "last written by another session" in capsys.readouterr().err


# ─── 3. do_verify's auto-override block, run for real ─────────────────────

BLOCK_START = 'local AUTO_OVERRIDE_UNCOMMITTED=""'
UWG_STUB = r'''import json, os, sys
with open(os.environ["T_CALLS"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"script": "uncommitted-work-gate.py", "argv": sys.argv[1:]}) + "\n")
sys.exit(int(os.environ.get("T_RC_UWG", "0")))
'''
TL_STUB = r'''#!/usr/bin/env bash
"$T_PY" -c 'import json, os, sys; open(os.environ["T_CALLS"], "a").write(json.dumps({"script": "tree-lock.sh", "argv": sys.argv[1:]}) + "\n")' "$@"
exit "${T_RC_TL:-0}"
'''
WORKER_REASON = "auto: worker Body — HEAD pushed to refs/workers/<agent>/<sid> in worker-loop Phase 3.8"


def _auto_override_block() -> str:
    """The real auto-override block of do_verify: from its `local` line, through the reason chain,
    to the closing fi of the worker check that follows it."""
    lines = _do_verify_body().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == BLOCK_START)
    indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
    check = next(i for i in range(start + 1, len(lines))
                 if lines[i].startswith(f"{indent}if ") and "uncommitted-work-gate.py" in lines[i])
    end = next(i for i in range(check + 1, len(lines)) if lines[i] == f"{indent}fi")
    block = "\n".join(lines[start:end + 1])
    assert "auto: worker Body" in block and "auto: drained close" in block and "--worker-own" in block, block
    return block


def _run_block(tmp_path: Path, *, role="worker", outcome="deep", status="completed", drain="",
               ov_unc="", recurring="false", uwg=0, tl=0, with_tree_lock=True):
    scripts, core = tmp_path / "scripts", tmp_path / "core"
    scripts.mkdir(exist_ok=True)
    (core / "logs").mkdir(parents=True, exist_ok=True)
    (scripts / "uncommitted-work-gate.py").write_text(UWG_STUB, encoding="utf-8")
    if with_tree_lock:
        (scripts / "tree-lock.sh").write_text(TL_STUB, encoding="utf-8")
    calls = tmp_path / "calls.jsonl"
    calls.unlink(missing_ok=True)
    # Under the file's own `set -euo pipefail`, and called as a plain command as do_verify is
    # (`verify) do_verify ;;`), so errexit is live inside the block.
    harness = f"""
set -euo pipefail
SCRIPT_DIR="$T_SCRIPTS"; CORE_ROOT="$T_CORE"; PROJECT_ROOT="$T_ROOT"
GOAL_ID="g-999-01"; SOURCE="world"; GOAL_STATUS="$T_STATUS"; DRAIN="$T_DRAIN"; OUTCOME="$T_OUTCOME"
OVERRIDE_UNCOMMITTED="$T_OV_UNC"; BODY_ROLE="$T_ROLE"
python3() {{ "$T_PY" "$@"; }}
_probe_is_recurring() {{ printf '%s' "$T_RECURRING"; }}
{_extract("_winpath")}
_slice() {{
{_auto_override_block()}
    printf 'AUTO=%s\\n' "$AUTO_OVERRIDE_UNCOMMITTED"
}}
trap 'echo "GATES_NAMED=${{_GATE_REFUSED:-}}"' EXIT
_slice
"""
    env = {**os.environ, "T_SCRIPTS": scripts.as_posix(), "T_CORE": core.as_posix(),
           "T_ROOT": tmp_path.as_posix(), "T_CALLS": str(calls), "T_PY": Path(sys.executable).as_posix(),
           "T_STATUS": status, "T_DRAIN": drain, "T_OUTCOME": outcome, "T_OV_UNC": ov_unc,
           "T_ROLE": role, "T_RECURRING": recurring, "T_RC_UWG": str(uwg), "T_RC_TL": str(tl),
           "STORAGE_BACKEND": "local"}
    p = subprocess.run([BASH, "-c", harness], capture_output=True, text=True, timeout=120, env=env)
    assert "GATES_NAMED=" in p.stdout, p.stdout + p.stderr
    auto = next((ln[len("AUTO="):] for ln in p.stdout.splitlines() if ln.startswith("AUTO=")), None)
    named = next(ln[len("GATES_NAMED="):] for ln in p.stdout.splitlines() if ln.startswith("GATES_NAMED="))
    rows = ([json.loads(ln) for ln in calls.read_text(encoding="utf-8").splitlines()]
            if calls.exists() else [])
    return p.returncode, auto, named, rows, p.stderr


def test_a_worker_close_that_left_its_own_files_uncommitted_is_refused(tmp_path):
    rc, auto, named, rows, err = _run_block(tmp_path, uwg=3)
    assert (rc, auto, named) == (1, None, "uncommitted-work-gate"), err
    assert [r["script"] for r in rows] == ["uncommitted-work-gate.py", "tree-lock.sh"]
    assert rows[0]["argv"][:5] == ["--goal-id", "g-999-01", "--source", "world", "--worker-own"]
    assert rows[1]["argv"] == ["check", "--project-root", tmp_path.as_posix()]
    assert "REFUSED" in err and "g-115-17097" in err


def test_a_worker_close_with_nothing_of_its_own_uncommitted_keeps_the_phase_3_8_reason(tmp_path):
    rc, auto, named, rows, err = _run_block(tmp_path, uwg=0)
    assert (rc, named, err) == (0, "", "") and auto.startswith(WORKER_REASON)
    assert [r["script"] for r in rows] == ["uncommitted-work-gate.py"]


def test_a_tree_lock_held_by_a_co_resident_body_allows_the_close_and_the_reason_says_so(tmp_path):
    rc, auto, named, rows, _ = _run_block(tmp_path, uwg=3, tl=1)
    assert (rc, named) == (0, "") and "tree lock" in auto and auto.startswith("auto: worker Body")
    assert [r["script"] for r in rows] == ["uncommitted-work-gate.py", "tree-lock.sh"]


def test_a_missing_tree_lock_helper_is_not_a_held_lock(tmp_path):
    rc, auto, named, _, _ = _run_block(tmp_path, uwg=3, with_tree_lock=False)
    assert (rc, auto, named) == (1, None, "uncommitted-work-gate")


@pytest.mark.parametrize("code", [1, 2, 127])
def test_only_the_checks_own_refusal_code_refuses_and_a_fault_warns(tmp_path, code):
    rc, auto, named, rows, err = _run_block(tmp_path, uwg=code)
    assert (rc, named) == (0, "") and auto.startswith(WORKER_REASON)
    assert [r["script"] for r in rows] == ["uncommitted-work-gate.py"]
    assert "WARN" in err and f"rc={code}" in err and "NOT checked" in err, err


@pytest.mark.parametrize("kw, reason", [
    ({"role": ""}, "auto: iteration-commit.sh scheduled in state-update"),
    ({"role": "", "drain": "1"}, "auto: drained close"),
    ({"recurring": "true"}, WORKER_REASON),
    ({"ov_unc": "a partner's files, named"}, ""),
    ({"outcome": "routine"}, ""),
    ({"status": "blocked"}, ""),
])
def test_the_check_runs_only_when_a_workers_close_skips_the_gate_on_an_auto_reason(tmp_path, kw, reason):
    rc, auto, named, rows, _ = _run_block(tmp_path, uwg=3, **kw)
    assert (rc, named, rows) == (0, "", []) and auto.startswith(reason) and (reason or auto == "")


@pytest.mark.parametrize("outcome", ["deep", "routine"])
def test_a_drained_worker_close_runs_the_check_told_it_is_a_drain(tmp_path, outcome):
    """--drain is no way around the check (test_iteration_close_drain: every gate runs on a drained
    close). A drained close of either outcome skips the status write's gate on the drain reason, so
    the check runs, told --drain, and its refusal refuses the drain too."""
    rc, auto, named, rows, _ = _run_block(tmp_path, drain="1", outcome=outcome, uwg=0)
    assert (rc, named) == (0, "") and auto.startswith("auto: drained close")
    assert [r["argv"] for r in rows] == [["--goal-id", "g-999-01", "--source", "world", "--worker-own", "--drain"]]
    rc, auto, named, _, _ = _run_block(tmp_path, drain="1", outcome=outcome, uwg=3)
    assert (rc, auto, named) == (1, None, "uncommitted-work-gate")
