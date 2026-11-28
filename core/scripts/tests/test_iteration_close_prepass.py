"""Pins iteration-close.sh's cheap gates running before the domain suite ().

THE DEFECT: do_verify ran the domain-suite gate first, and where the world sits outside
the project root that gate cannot narrow to the unit's own writes, so any domain-script
change during the claim ran the whole suite (up to 25 min). The closure-evidence,
close-review and uncommitted-work gates after it refuse in seconds, so a refusal there
cost the whole suite, and the retry paid it again (measured 2026-10-22 on g-115-8343 and
2026-10-29 on g-115-9722).

THE CONTRACT PINNED HERE:
  1. domain-suite-gate.py --pre-suite-exit exits 4, before the suite starts, exactly when
     the suite would run; it prints and logs no verdict. Every other path is unchanged.
  2. Each cheap gate's --pre-pass mode refuses with the same code, text and firing as its
     call after the suite, and otherwise prints and logs nothing: the call after the
     suite logs the close's one verdict (guard-502).
  3. do_verify runs the cheap gates only on rc 4, runs all of them so one retry fixes
     every refusal (guard-7003), refuses only on each gate's own refusal code, and skips
     a gate the close would skip or whose input can still change after the suite.
  4. The auto uncommitted-work override is decided before the suite and stays out of
     OVERRIDE_UNCOMMITTED until the status write, because the retry line repeats that
     variable.

HOW THESE TESTS RUN THE REAL CODE. The gate tests run each real script as a subprocess
against a tmp world (STORAGE_BACKEND=local, guard-955). The wiring tests extract the real
functions and the real domain-suite block from iteration-close.sh at test time and run
them against stand-in gates that record their argv, so no store is read and no suite runs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runtime_bash import BASH  # noqa: E402
from test_goal_close_risk_tier import _NOT_DONE, _decisions, _goal, _run_gate  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import STATUS_WRITE, _do_verify_body  # noqa: E402

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
GOAL1 = {"id": "g-1-1", "verification": {"outcomes": ["the node is written"]}}
MET = "OUTCOME 1: MET — build 42 green, sha 1a2b3c4d."
UNMET = "done, all good"


def _env(tmp_path: Path, **extra) -> dict:
    """A tmp world and meta, with gate firings logged into the tmp meta (GATE_LOG_ALLOW_PYTEST)."""
    world, meta = tmp_path / "world", tmp_path / "meta"
    (world / "knowledge").mkdir(parents=True, exist_ok=True)
    meta.mkdir(exist_ok=True)
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "testagent",
                "STORAGE_BACKEND": "local", "GATE_LOG_ALLOW_PYTEST": "1",
                "GATE_FIRINGS_SEGMENTED": "0", "CLOSURE_EVIDENCE_LEDGER_DIR": str(tmp_path)})
    env.update(extra)
    return env


def _firings(tmp_path: Path, gate_id: str) -> list[str]:
    """The decisions logged for gate_id in the tmp meta's gate-firings store."""
    out = []
    for p in sorted((tmp_path / "meta").glob("gate-firings*.jsonl")):
        if "spool" in p.name:
            continue
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                row = json.loads(ln)
                if row.get("gate_id") == gate_id:
                    out.append(row.get("decision"))
    return out


def _json_lines(stdout: str) -> list[dict]:
    return [json.loads(ln) for ln in stdout.splitlines() if ln.strip()]


def _silent(p: subprocess.CompletedProcess) -> tuple:
    """(rc, stdout, stderr) with _paths' own warning about the test agent's missing
    local-paths.conf dropped: the import prints it, never the gate."""
    err = "".join(ln for ln in p.stderr.splitlines(keepends=True)
                  if not ln.startswith("[_paths] WARN:"))
    return p.returncode, p.stdout, err


# ─── 1. domain-suite-gate.py --pre-suite-exit ─────────────────────────────

DSG = CORE_SCRIPTS / "domain-suite-gate.py"
DSG_ID = "domain-suite-gate"
OLD = "2000-01-01T00:00:00"      # every file is newer than this: the suite would run
FUTURE = "2999-01-01T00:00:00"   # nothing is newer than this: a noop


def _dsg(tmp_path: Path, *args: str):
    world = tmp_path / "world"
    scripts = world / "scripts"
    if not scripts.exists():
        (scripts / "tests").mkdir(parents=True)
        (scripts / "tests" / "test_green.py").write_text("def test_ok():\n    assert True\n",
                                                         encoding="utf-8")
    env = _env(tmp_path, DOMAIN_SUITE_LOG_DIR=str(tmp_path / "retained"))
    return subprocess.run([sys.executable, str(DSG), "--goal", "g-999-01", "--source", "world",
                           *args], cwd=str(PROJECT_ROOT), env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=300, check=False)


def test_pre_suite_exit_returns_4_before_the_suite_and_logs_nothing(tmp_path):
    p = _dsg(tmp_path, "--since", OLD, "--pre-suite-exit")
    assert p.returncode == 4, p.stdout + p.stderr
    assert p.stdout.strip() == "", "no verdict line: the call without the flag prints it"
    assert "Returned before it started (--pre-suite-exit)" in p.stderr
    assert "[domain-suite-gate] running" not in p.stderr, "the suite must not start"
    assert not (tmp_path / "world" / "domain-suite-baseline.json").exists(), "the suite ran"
    assert _firings(tmp_path, DSG_ID) == []
    # Control: the same close without the flag runs the suite and logs one verdict.
    p = _dsg(tmp_path, "--since", OLD)
    assert p.returncode == 0, p.stdout + p.stderr
    assert [d["decision"] for d in _json_lines(p.stdout)] == ["pass"]
    assert (tmp_path / "world" / "domain-suite-baseline.json").exists()
    assert _firings(tmp_path, DSG_ID) == ["pass"]


def test_pre_suite_exit_leaves_a_noop_as_it_was(tmp_path):
    p = _dsg(tmp_path, "--since", FUTURE, "--pre-suite-exit")
    assert p.returncode == 0, p.stdout + p.stderr
    assert [d["decision"] for d in _json_lines(p.stdout)] == ["noop"]
    assert _firings(tmp_path, DSG_ID) == ["noop"], "a noop is the whole verdict, logged once"


# ─── 2. the cheap gates' --pre-pass ───────────────────────────────────────

CEG = CORE_SCRIPTS / "closure-evidence-gate.py"
CEG_ID = "closure-evidence-gate"


def _ceg(tmp_path: Path, goal: dict, *args: str, stdin: str = ""):
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps(goal), encoding="utf-8")
    return subprocess.run([sys.executable, str(CEG), "--goal", goal["id"], "--source", "world",
                           "--goal-json", str(gj), *args], input=stdin, cwd=str(PROJECT_ROOT),
                          env=_env(tmp_path), capture_output=True, text=True, encoding="utf-8",
                          timeout=120)


def test_closure_evidence_pre_pass_refuses_exactly_as_after_the_suite(tmp_path):
    goal = {**GOAL1, "outcome_note": UNMET}
    pre = _ceg(tmp_path, goal, "--pre-pass")
    assert pre.returncode == 3, pre.stdout + pre.stderr
    assert "REFUSED. g-1-1 status was NOT changed" in pre.stderr
    assert [d["decision"] for d in _json_lines(pre.stdout)] == ["block"]
    assert _firings(tmp_path, CEG_ID) == ["block"]
    full = _ceg(tmp_path, goal)
    assert full.returncode == 3 and full.stderr == pre.stderr


def test_closure_evidence_pre_pass_is_silent_on_a_pass(tmp_path):
    pre = _ceg(tmp_path, GOAL1, "--summary-stdin", "--pre-pass", stdin=MET)
    assert _silent(pre) == (0, "", "")
    assert _firings(tmp_path, CEG_ID) == []
    # Control: the same close after the suite prints and logs its pass.
    full = _ceg(tmp_path, GOAL1, "--summary-stdin", stdin=MET)
    assert full.returncode == 0
    assert [d["decision"] for d in _json_lines(full.stdout)] == ["pass"]
    assert _firings(tmp_path, CEG_ID) == ["pass"]


def test_closure_evidence_pre_pass_is_silent_under_an_override_and_on_its_own_fault(tmp_path):
    pre = _ceg(tmp_path, {**GOAL1, "outcome_note": UNMET}, "--override", "why", "--pre-pass")
    assert _silent(pre) == (0, "", "")
    assert not (tmp_path / "closure-evidence-overrides.jsonl").exists(), "the run after logs it"
    gj = tmp_path / "unreadable.json"
    gj.write_text("{not json", encoding="utf-8")
    fault = subprocess.run([sys.executable, str(CEG), "--goal", "g-1-1", "--goal-json", str(gj),
                            "--pre-pass"], cwd=str(PROJECT_ROOT), env=_env(tmp_path),
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert (fault.returncode, fault.stdout) == (0, "")
    assert _firings(tmp_path, CEG_ID) == []


_B_ON = {"CLOSE_REVIEW_NOTE_MARKER_ENABLED": "1", "MIND_AGENT": "nobody"}


def test_close_review_pre_pass_refuses_a_not_done_note_exactly_as_after_the_suite(tmp_path):
    pre = _run_gate(_goal(outcome_note=_NOT_DONE), tmp_path, _B_ON, extra_args=("--pre-pass",))
    assert pre.returncode == 1, pre.stdout + pre.stderr
    assert "REFUSED" in pre.stderr and "--override-note-marker" in pre.stderr
    assert ("note-marker", "block") in _decisions(pre.stdout)
    full = _run_gate(_goal(outcome_note=_NOT_DONE), tmp_path, _B_ON)
    assert full.returncode == 1 and full.stderr == pre.stderr


def test_close_review_pre_pass_is_silent_on_a_clean_note_and_under_its_override(tmp_path):
    clean = _goal(outcome_note="All three outcomes MET; sources below.")
    pre = _run_gate(clean, tmp_path, _B_ON, extra_args=("--pre-pass",))
    assert _silent(pre) == (0, "", "")
    assert ("note-marker", "pass") in _decisions(_run_gate(clean, tmp_path, _B_ON).stdout)
    ov = _run_gate(_goal(outcome_note=_NOT_DONE), tmp_path, _B_ON,
                   extra_args=("--override-note-marker", "why", "--pre-pass"))
    assert _silent(ov) == (0, "", "")


def test_close_review_pre_pass_never_runs_check_A(tmp_path):
    """A check-A refusal requests a review and can write the goal's note, so the pre-pass
    leaves it to the run after the suite. The control is the same goal refused there."""
    a_on = {"CLOSE_REVIEW_GATE_ENABLED": "1", "MIND_AGENT": "nobody"}
    pre = _run_gate(_goal(priority="HIGH"), tmp_path, a_on, extra_args=("--pre-pass",))
    assert pre.returncode == 0, pre.stdout + pre.stderr
    assert not [d for d in _decisions(pre.stdout) if d[0] == "tier"]
    full = _run_gate(_goal(priority="HIGH"), tmp_path, a_on)
    assert full.returncode == 1 and ("tier", "block") in _decisions(full.stdout)


UWG = CORE_SCRIPTS / "uncommitted-work-gate.py"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _repo(tmp_path: Path) -> Path:
    """A clone whose framework file is committed and pushed, so the tree starts clean."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    (work / "core" / "scripts").mkdir(parents=True)
    (work / "core" / "scripts" / "base.py").write_text("x = 1\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "base")
    _git(work, "push", "-q", "origin", "HEAD")
    return work


def _uwg(tmp_path: Path, repo: Path, *args: str):
    env = _env(tmp_path, MIND_AGENT="nobody-test-agent")
    return subprocess.run([sys.executable, str(UWG), "--goal-id", "g-999-01", "--repo-path",
                           str(repo), "--body-role", "reducer", *args], cwd=str(PROJECT_ROOT),
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)


def test_uncommitted_work_pre_pass_refuses_a_dirty_framework_file_and_passes_a_clean_tree(tmp_path):
    repo = _repo(tmp_path)
    clean = _uwg(tmp_path, repo, "--pre-pass")
    assert _silent(clean) == (0, "", "")
    (repo / "core" / "scripts" / "base.py").write_text("x = 2\n", encoding="utf-8")
    pre = _uwg(tmp_path, repo, "--pre-pass")
    assert pre.returncode == 3, pre.stdout + pre.stderr
    assert _silent(pre)[2].startswith("uncommitted-work-gate: ") and "core/scripts/base.py" in pre.stderr
    assert pre.stdout == ""
    # Control: the same tree blocks the default call too (rc 1 there, which a crash also
    # returns, so the pre-pass refuses on 3 instead: guard-5430).
    full = _uwg(tmp_path, repo)
    assert full.returncode == 1 and json.loads(full.stdout)["would_block"] is True


# ─── 3. do_verify's wiring, run for real against stand-in gates ───────────

STUB = r'''import json, os, sys
name = os.path.basename(sys.argv[0])
stdin = sys.stdin.read() if "--summary-stdin" in sys.argv else None
with open(os.environ["T_CALLS"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"gate": name, "argv": sys.argv[1:], "stdin": stdin}) + "\n")
if name == "domain-suite-gate.py":
    key = "T_RC_DSG_PRE" if "--pre-suite-exit" in sys.argv else "T_RC_DSG_FULL"
else:
    key = {"closure-evidence-gate.py": "T_RC_CEG", "close-review-gate.py": "T_RC_CRG",
           "uncommitted-work-gate.py": "T_RC_UWG"}[name]
sys.exit(int(os.environ.get(key, "0")))
'''
# The real uncommitted-work gate behind the stand-in's name: do_verify's own argv, plus the
# fixture repo and role a test cannot pass through do_verify.
REAL_UWG = r'''import json, os, subprocess, sys
with open(os.environ["T_CALLS"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"gate": "uncommitted-work-gate.py", "argv": sys.argv[1:], "stdin": None}) + "\n")
p = subprocess.run([sys.executable, os.environ["T_REAL_UWG"], *sys.argv[1:],
                    "--repo-path", os.environ["T_REPO"], "--body-role", "reducer"])
sys.exit(p.returncode)
'''
GATES = ("domain-suite-gate.py", "closure-evidence-gate.py", "close-review-gate.py",
         "uncommitted-work-gate.py")
DSG_IF = 'if [[ "$GOAL_STATUS" == "completed" && -f "$SCRIPT_DIR/domain-suite-gate.py" ]]; then'


def _dsg_block() -> str:
    """The real domain-suite block of do_verify, up to its own closing fi."""
    lines = _do_verify_body().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == DSG_IF)
    indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == f"{indent}fi")
    block = "\n".join(lines[start:end + 1])
    assert "--pre-suite-exit" in block and "_prepass_cheap_gates" in block, block
    return block


def _wire(tmp_path: Path, *, pre=4, full=0, ceg=0, crg=0, uwg=0, recurring="false",
          narrative="", note_file="", ov_ce="", ov_nm="", ov_unc="", auto_unc="",
          summary="the close's summary", real_uwg_repo: Path | None = None, stored_note=""):
    scripts, core = tmp_path / "scripts", tmp_path / "core"
    scripts.mkdir(exist_ok=True)
    (core / "logs").mkdir(parents=True, exist_ok=True)
    for g in GATES:
        real = real_uwg_repo is not None and g == "uncommitted-work-gate.py"
        (scripts / g).write_text(REAL_UWG if real else STUB, encoding="utf-8")
    calls = tmp_path / "calls.jsonl"
    calls.unlink(missing_ok=True)
    harness = f"""
set -uo pipefail
SCRIPT_DIR="$T_SCRIPTS"; CORE_ROOT="$T_CORE"
GOAL_ID="g-999-01"; SOURCE="world"; GOAL_STATUS="completed"; DRAIN=""
SUMMARY="$T_SUMMARY"; NARRATIVE_FILE="$T_NARRATIVE"; OUTCOME_NOTE_FILE="$T_NOTE_FILE"
OVERRIDE_CLOSURE_EVIDENCE="$T_OV_CE"; OVERRIDE_NOTE_MARKER="$T_OV_NM"
OVERRIDE_UNCOMMITTED="$T_OV_UNC"; OVERRIDE_DOMAIN_SUITE=""
python3() {{ "$T_PY" "$@"; }}
_probe_is_recurring() {{ printf '%s' "$T_RECURRING"; }}
_probe_goal_outcome_note() {{ printf '%s' "$T_STORED_NOTE"; }}
{_extract("_winpath")}
{_extract("_prepass_cheap_gates")}
{_extract("_narrative_blocked_by_stored_note")}
{_extract("_narrative_blocked_line")}
_verify_slice() {{
    local AUTO_OVERRIDE_UNCOMMITTED="$T_AUTO_UNC"
{_dsg_block()}
    return 0
}}
rc=0; _verify_slice || rc=$?
echo "VERIFY_RC=$rc"
"""
    env = {**os.environ, "T_SCRIPTS": scripts.as_posix(), "T_CORE": core.as_posix(),
           "T_CALLS": str(calls), "T_PY": Path(sys.executable).as_posix(),
           "T_RC_DSG_PRE": str(pre), "T_RC_DSG_FULL": str(full), "T_RC_CEG": str(ceg),
           "T_RC_CRG": str(crg), "T_RC_UWG": str(uwg), "T_RECURRING": recurring,
           "T_NARRATIVE": narrative, "T_NOTE_FILE": note_file, "T_OV_CE": ov_ce,
           "T_OV_NM": ov_nm, "T_OV_UNC": ov_unc, "T_AUTO_UNC": auto_unc, "T_SUMMARY": summary,
           "T_REAL_UWG": str(UWG), "T_REPO": str(real_uwg_repo or ""), "T_STORED_NOTE": stored_note,
           "MIND_AGENT": "nobody-test-agent", "STORAGE_BACKEND": "local"}
    p = subprocess.run([BASH, "-c", harness], capture_output=True, text=True, timeout=120, env=env)
    assert "VERIFY_RC=" in p.stdout, p.stdout + p.stderr
    rc = int(p.stdout.rsplit("VERIFY_RC=", 1)[1].split()[0])
    rows = ([json.loads(ln) for ln in calls.read_text(encoding="utf-8").splitlines()]
            if calls.exists() else [])
    return rc, rows, p.stderr


def _names(rows) -> list[str]:
    return [r["gate"] + (" pre" if "--pre-suite-exit" in r["argv"] else "") for r in rows]


CHEAP = ["closure-evidence-gate.py", "close-review-gate.py", "uncommitted-work-gate.py"]


def test_outcome_1_a_real_uncommitted_refusal_lands_before_the_suite(tmp_path):
    """ outcome 1 on a fixture goal: the real uncommitted-work gate, called with
    do_verify's own argv against a repo holding a dirty framework file, refuses the close,
    and the domain-suite call that would run the suite never happens. The control is the
    same close on the clean tree, which goes on to the suite."""
    repo = _repo(tmp_path)
    (repo / "core" / "scripts" / "base.py").write_text("x = 2\n", encoding="utf-8")
    rc, rows, err = _wire(tmp_path, real_uwg_repo=repo)
    assert rc == 1, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP]
    assert "uncommitted-work-gate: " in err and "core/scripts/base.py" in err
    assert "REFUSED before the domain suite (g-115-13103)" in err
    _git(repo, "checkout", "--", "core/scripts/base.py")
    rc, rows, err = _wire(tmp_path, real_uwg_repo=repo)
    assert rc == 0, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP, "domain-suite-gate.py"]


def test_a_cheap_refusal_stops_the_close_before_the_suite(tmp_path):
    rc, rows, err = _wire(tmp_path, ceg=3)
    assert rc == 1, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP], "the suite call must not run"
    assert "REFUSED before the domain suite (g-115-13103)" in err
    assert all("--pre-pass" in r["argv"] for r in rows[1:])


@pytest.mark.parametrize("gate,kw", [("close-review-gate.py", {"crg": 1}),
                                     ("uncommitted-work-gate.py", {"uwg": 3})],
                         ids=["close-review", "uncommitted-work"])
def test_each_cheap_gate_refuses_alone_and_every_gate_still_runs(tmp_path, gate, kw):
    rc, rows, err = _wire(tmp_path, **kw)
    assert rc == 1, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP]


def test_when_every_cheap_gate_passes_the_suite_runs_as_before(tmp_path):
    rc, rows, err = _wire(tmp_path)
    assert rc == 0, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP, "domain-suite-gate.py"]
    assert "REFUSED" not in err
    # The suite's own verdict still decides after them.
    rc, rows, err = _wire(tmp_path, full=1)
    assert rc == 1 and "DOMAIN SUITE RED (g-353-75)" in err


def test_a_suite_that_will_not_run_costs_one_call_and_no_cheap_gate(tmp_path):
    rc, rows, err = _wire(tmp_path, pre=0, ceg=3)
    assert rc == 0, err
    assert _names(rows) == ["domain-suite-gate.py pre"]


def test_a_fault_in_the_early_call_falls_back_to_the_call_it_always_made(tmp_path):
    rc, rows, err = _wire(tmp_path, pre=2, ceg=3)
    assert rc == 0, err
    assert _names(rows) == ["domain-suite-gate.py pre", "domain-suite-gate.py"]


@pytest.mark.parametrize("kw", [{"ceg": 1}, {"ceg": 2}, {"crg": 3}, {"crg": 2}, {"uwg": 1},
                                {"uwg": 2}],
                         ids=["ceg-crash", "ceg-usage", "crg-3", "crg-usage", "uwg-crash",
                              "uwg-usage"])
def test_only_a_gates_own_refusal_code_refuses(tmp_path, kw):
    rc, rows, err = _wire(tmp_path, **kw)
    assert rc == 0, err
    assert _names(rows)[-1] == "domain-suite-gate.py"


@pytest.mark.parametrize("kw,skipped", [
    ({"narrative": "narrative.md"}, ["closure-evidence-gate.py", "close-review-gate.py"]),
    ({"ov_ce": "why"}, ["closure-evidence-gate.py"]),
    ({"ov_nm": "why"}, ["close-review-gate.py"]),
    ({"ov_unc": "why"}, ["uncommitted-work-gate.py"]),
    ({"auto_unc": "auto: a reason"}, ["uncommitted-work-gate.py"]),
    ({"recurring": "true"}, ["uncommitted-work-gate.py"]),
], ids=["narrative-file", "closure-override", "note-marker-override", "uncommitted-override",
        "auto-override", "recurring"])
def test_a_gate_the_close_would_skip_is_skipped_before_the_suite(tmp_path, kw, skipped):
    if "narrative" in kw:   # a file the close can read: its note is staged after the suite
        written = tmp_path / kw["narrative"]
        written.write_text(MET, encoding="utf-8")
        kw = {**kw, "narrative": written.as_posix()}
    rc, rows, err = _wire(tmp_path, ceg=3, crg=1, uwg=3, **kw)
    ran = [r["gate"] for r in rows if "--pre-pass" in r["argv"]]
    assert ran == [g for g in CHEAP if g not in skipped]
    assert rc == (1 if ran else 0), err
    assert "Your --narrative-file was not read" not in err


@pytest.mark.parametrize("make", ["missing", "empty"])
def test_a_narrative_file_that_stages_nothing_skips_no_note_check_before_the_suite(tmp_path, make):
    """A missing or empty --narrative-file stages nothing after the suite, so both note checks
    read here what they read there: they run before it, and the refusal names the unread file.
    Measured 2026-11-25 on 11 worker Bodies over 3 days: 26 of 70 narrative-file closes named a
    file no earlier call had written, and 6 were refused for a missing table, the wrong cause."""
    narrative = tmp_path / "narrative.md"
    if make == "empty":
        narrative.write_text("", encoding="utf-8")
    rc, rows, err = _wire(tmp_path, ceg=3, narrative=narrative.as_posix())
    assert rc == 1, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP], "the suite call must not run"
    assert "REFUSED before the domain suite (g-115-13103)" in err
    assert f"Your --narrative-file was not read: {narrative.as_posix()} is missing or empty" in err


def test_an_unread_narrative_is_named_only_when_a_note_check_refused(tmp_path):
    """The uncommitted-work gate reads no note, so its refusal alone gets no narrative line."""
    narrative = (tmp_path / "narrative.md").as_posix()
    rc, rows, err = _wire(tmp_path, uwg=3, narrative=narrative)
    assert rc == 1 and _names(rows) == ["domain-suite-gate.py pre", *CHEAP], err
    assert "Your --narrative-file was not read" not in err
    rc, rows, err = _wire(tmp_path, crg=1, narrative=narrative)
    assert rc == 1 and f"Your --narrative-file was not read: {narrative}" in err, err


def test_a_readable_narrative_a_stored_note_blocks_is_judged_before_the_suite(tmp_path):
    """A one-time goal's stored note is never overwritten, so a readable --narrative-file is
    not staged and both note checks read the stored note after the suite. They read it before
    the suite instead, and a refusal says the file was not used. Measured 2026-11-26: one worker
    Body re-ran such a close 6 times over 7 h, 4 of them paying the domain suite first."""
    narrative = tmp_path / "narrative.md"
    narrative.write_text(MET, encoding="utf-8")
    rc, rows, err = _wire(tmp_path, ceg=3, narrative=narrative.as_posix(), stored_note=UNMET)
    assert rc == 1, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP], "the suite call must not run"
    assert "REFUSED before the domain suite (g-115-13103)" in err
    assert "Your --narrative-file was not used: g-999-01 already holds an outcome_note" in err, err
    assert f"--outcome-note-file {narrative.as_posix()} in place of --narrative-file" in err, err
    assert "Your --narrative-file was not read" not in err
    # A stored note that passes costs nothing more: the suite runs and no line is printed.
    rc, rows, err = _wire(tmp_path, narrative=narrative.as_posix(), stored_note=MET)
    assert rc == 0, err
    assert _names(rows) == ["domain-suite-gate.py pre", *CHEAP, "domain-suite-gate.py"]
    assert "was not used" not in err


@pytest.mark.parametrize("stored,recurring", [("", "false"), (UNMET, "true")],
                         ids=["no-stored-note", "recurring"])
def test_a_readable_narrative_nothing_blocks_still_waits_for_the_suite(tmp_path, stored, recurring):
    """The control: with no stored note, or on a recurring goal (its note is superseded, not
    kept), the file is staged after the suite, so both note checks still wait for it."""
    narrative = tmp_path / "narrative.md"
    narrative.write_text(MET, encoding="utf-8")
    rc, rows, err = _wire(tmp_path, ceg=3, crg=1, narrative=narrative.as_posix(),
                          stored_note=stored, recurring=recurring)
    ran = [r["gate"] for r in rows if "--pre-pass" in r["argv"]]
    assert "closure-evidence-gate.py" not in ran and "close-review-gate.py" not in ran, ran
    assert rc == 0 and _names(rows)[-1] == "domain-suite-gate.py", err
    assert "was not used" not in err


def test_closure_evidence_gets_the_summary_and_the_note_that_will_land(tmp_path):
    rc, rows, _ = _wire(tmp_path, note_file=(tmp_path / "note.md").as_posix(), summary="S1")
    ceg = next(r for r in rows if r["gate"] == "closure-evidence-gate.py")
    assert ceg["stdin"] == "S1" and "--summary-stdin" in ceg["argv"]
    assert ceg["argv"][ceg["argv"].index("--outcome-note-file") + 1].endswith("note.md")


# ─── 4. the auto uncommitted-work override, decided early, applied late ───

def test_the_auto_override_is_decided_before_the_domain_suite_gate():
    lines = _do_verify_body().splitlines()
    dsg = next(i for i, ln in enumerate(lines) if ln.strip() == DSG_IF)
    for reason in ("auto: drained close", "auto: worker Body", "auto: iteration-commit.sh"):
        i = next(i for i, ln in enumerate(lines) if f'AUTO_OVERRIDE_UNCOMMITTED="{reason}' in ln)
        assert i < dsg, reason
    assert any(ln.strip() == 'local AUTO_OVERRIDE_UNCOMMITTED=""' for ln in lines[:dsg])


def test_override_uncommitted_takes_the_auto_value_only_at_the_status_write():
    """The EXIT trap's retry line repeats OVERRIDE_UNCOMMITTED, so a refusal before the
    status write must leave it as the caller passed it."""
    lines = _do_verify_body().splitlines()
    sets = [i for i, ln in enumerate(lines)
            if ln.lstrip().startswith("OVERRIDE_UNCOMMITTED=") and not ln.lstrip().startswith("#")]
    assert len(sets) == 1, [lines[i] for i in sets]
    assert lines[sets[0]].strip() == 'OVERRIDE_UNCOMMITTED="$AUTO_OVERRIDE_UNCOMMITTED"'
    close_review = next(i for i, ln in enumerate(lines) if "close-review-gate.py\")\"" in ln)
    status = next(i for i, ln in enumerate(lines) if STATUS_WRITE in ln)
    assert close_review < sets[0] < status
