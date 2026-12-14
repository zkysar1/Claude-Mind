"""Pin the claim-time execution-diary breadcrumb ().

THE DEFECT. stranded-claim-sweep's liveness predicate is "an execution-diary
entry exists after claimed_at". Every diary-append point in aspirations-execute
Phase 4 is CONDITIONAL, and the unconditional phase_start/phase_end markers are
written by iteration-close -- at CLOSE, after the window has already elapsed. So
the uncovered window is claim -> first close phase, which for a deep goal is the
entire execution. Measured 2026-08-18 (zeta, cc-02): the sweep released
g-326-214 as "stranded" 26 minutes into an execution that had already opened and
merged a PR, against a 5-minute stale threshold.

The remedy is a write, not a threshold change, and not a second KEEP branch in
the sweep -- guard-4000 warns that a fail-safe KEEP which returns before reading
the record's age cannot collect its oldest cases. Writing the breadcrumb makes
the EXISTING predicate true by construction and adds no branch.

WHAT THIS FILE PROTECTS, and why each half is here:

1. ORDERING (the invariant with no other protection). The breadcrumb must sit
   ABOVE `[ -z "${claimed_by:-}" ] && return 0` in _post_claim_effects. Below it,
   the breadcrumb silently stops firing for any claim whose response carries no
   claimed_by -- a whole queue loses the fix, with nothing failing. Nothing else
   in the tree checks this, and it is a one-line move away at all times.

2. BEHAVIOUR through the PRODUCTION predicate. The emitted JSON is fed to
   stranded-claim-sweep._scan_diary_text -- the real function, not a regex
   rewritten here (guard-4323: validate a predicate through the production
   predicate, never an equivalent you write in the probe). Both negative
   directions are asserted too, so the file cannot pass against a predicate that
   simply returns True.

3. ENUM COUPLING. The entry_type must be in execution-diary.VALID_ENTRY_TYPES.
   cmd_append rejects an unknown type, and the breadcrumb is fail-open by design
   (`|| echo WARN`), so a rename of that enum would make the breadcrumb silently
   stop landing while the claim still succeeded -- exactly the silent-failure
   shape this whole goal is about.

4. THE CLAIMANT'S SESSION ID (g-115-14273). domain-suite-gate.own_writes reads
   these breadcrumbs as each session's claim timeline (g-115-14319) and keys
   them on body_sid. execution-diary.py stamps body_sid only on a worker Body's
   rows, so until the payload carried it a reducer or assistant session had no
   timeline, and the gate charged that session's edits for OTHER goals to the
   next goal it closed (measured 2026-12-13, cc-14: 0 of 261 breadcrumbs in one
   agent's diary named a session; g-378-17401's close was charged three world
   scripts written under three other goals). Tested end to end: the wrapper's
   own printf, the real diary writer for a session with no forked working
   memory, then the gate.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

CLAIM_SH = SCRIPTS / "aspirations-claim.sh"
SWEEP_PY = SCRIPTS / "stranded-claim-sweep.py"
DIARY_PY = SCRIPTS / "execution-diary.py"

# The literal the breadcrumb emits. Kept as one constant so a content reword has
# to come through here and re-run the behavioural assertions below.
BREADCRUMB_MARKER = "claim-time liveness breadcrumb"
EARLY_RETURN = '[ -z "${claimed_by:-}" ] && return 0'


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def claim_src():
    return CLAIM_SH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def sweep():
    return _load(SWEEP_PY, "stranded_claim_sweep")


@pytest.fixture(scope="module")
def diary():
    return _load(DIARY_PY, "execution_diary")


def test_breadcrumb_exists_in_the_claim_wrapper(claim_src):
    """Positive control for every other assertion in this file.

    Without this, a deleted breadcrumb would make the ordering test below pass
    vacuously (nothing to be out of order).
    """
    assert BREADCRUMB_MARKER in claim_src
    assert "execution-diary.sh" in claim_src


def test_breadcrumb_precedes_the_claimed_by_early_return(claim_src):
    """THE LOAD-BEARING ORDERING INVARIANT.

    _post_claim_effects returns early when the claim response carried no
    claimed_by. A breadcrumb below that return fires for world-queue claims and
    silently never fires for the other path -- no error, no warning, just a
    queue that quietly keeps the original defect.
    """
    assert EARLY_RETURN in claim_src, (
        "the early-return guard this ordering is defined against has moved or "
        "been reworded -- re-derive the invariant before editing this test"
    )
    assert claim_src.index(BREADCRUMB_MARKER) < claim_src.index(EARLY_RETURN)


def test_breadcrumb_is_fail_open(claim_src):
    """A breadcrumb failure must never fail a claim that already committed."""
    tail = claim_src[claim_src.index(BREADCRUMB_MARKER):]
    block = tail[: tail.index(EARLY_RETURN)]
    assert "|| echo" in block, "breadcrumb must degrade to a WARN, never fail the claim"


def test_emitted_entry_is_claim_evidence_not_execution_activity(sweep):
    """guard-4323: exercise the REAL predicate, not a regex rewritten here.

    REVERSED 2026-08-30. This test used to assert the breadcrumb SATISFIES the
    sweep's diary predicate — that was the g-115-6677 remedy ("make the existing
    predicate true by construction"). Measured on a live fleet (coach, zc-03):
    the breadcrumb lands the same second as claimed_at, so the inclusive
    ">= claimed_at" test was true for every claim from the instant it existed;
    6 of 6 in-progress claims read `possible-displacement (do NOT auto-act)`,
    one held by a session dead for 18 h, and the sweep had released nothing
    since the breadcrumb shipped. The sweep now RECOGNISES the breadcrumb and
    skips it; the 26-minute live execution the breadcrumb was written to
    protect is kept by the in_flight / holder-transcript guards instead.
    Both ends of the literal are pinned: the writer (claim_src) and the
    reader's constant.
    """
    assert sweep.CLAIM_BREADCRUMB_MARKER == BREADCRUMB_MARKER
    entry = {
        "entry_type": "observation",
        "goal_id": "g-115-6677",
        "content": f"{BREADCRUMB_MARKER} for g-115-6677 (source=world) - g-115-6677",
        "timestamp": "2026-08-18T22:47:10",
    }
    raw = json.dumps(entry)
    assert sweep._is_claim_breadcrumb(entry) is True
    assert sweep._scan_diary_text(raw, "g-115-6677", "2026-08-18T22:37:10") is False
    # positive control: a real execution row at the SAME instant still counts
    real = dict(entry, content="probe surprise: fixture shape differed", entry_type="observation")
    assert sweep._is_claim_breadcrumb(real) is False
    assert sweep._scan_diary_text(json.dumps(real), "g-115-6677", "2026-08-18T22:37:10") is True


def test_predicate_still_discriminates(sweep):
    """Both negative directions -- otherwise the test above passes against a
    predicate that returns True unconditionally."""
    entry = {
        "entry_type": "observation",
        "goal_id": "g-115-6677",
        "content": f"{BREADCRUMB_MARKER} for g-115-6677 (source=world) - g-115-6677",
        "timestamp": "2026-08-18T22:47:10",
    }
    raw = json.dumps(entry)
    # an entry BEFORE the window start does not prove liveness in the window
    assert sweep._scan_diary_text(raw, "g-115-6677", "2026-08-18T23:59:00") is False
    # and it is never credited to a different goal
    assert sweep._scan_diary_text(raw, "g-999-99", "2026-08-18T22:37:10") is False


def test_entry_type_is_accepted_by_the_diary_writer(diary, claim_src):
    """The breadcrumb is fail-open, so an unknown entry_type would make it stop
    landing SILENTLY while the claim kept succeeding. Pin the coupling."""
    m = re.search(r'"entry_type"\s*:\s*"([a-z_]+)"[^\n]*' + re.escape(BREADCRUMB_MARKER),
                  claim_src)
    if m is None:
        # the printf puts entry_type first on the same line as the marker; if the
        # emitter is reformatted, fail loudly rather than silently skipping
        pytest.fail("could not locate the breadcrumb's entry_type in the emitter")
    assert m.group(1) in diary.VALID_ENTRY_TYPES


# ─── 4. the claimant's session id, end to end () ─────────────────

GATE_PY = SCRIPTS / "domain-suite-gate.py"
SESSION = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"


def _render_breadcrumb(claim_src, goal, sid, source="world"):
    """The breadcrumb exactly as the wrapper renders it: its own printf line and
    argument line, run through bash with the wrapper's variable names bound."""
    lines = claim_src.splitlines()
    at = next(n for n, line in enumerate(lines)
              if line.lstrip().startswith("printf") and BREADCRUMB_MARKER in line)
    command = " ".join(line.rstrip().rstrip("\\") for line in lines[at:at + 2])
    script = f"goal_id={goal}; SOURCE={source}; MIND_SID={sid}; {command}"
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_the_breadcrumb_names_the_claiming_session(claim_src):
    crumb = _render_breadcrumb(claim_src, "g-999-01", SESSION)
    # positive control: the render is the wrapper's real line, not an empty match
    assert crumb["goal_id"] == "g-999-01" and BREADCRUMB_MARKER in crumb["content"]
    assert crumb.get("body_sid") == SESSION


def test_a_non_worker_session_is_not_charged_for_its_edits_on_another_goal(claim_src, tmp_path, monkeypatch):
    """Wrapper payload -> the real diary writer -> domain-suite-gate.own_writes.

    The session has no forked working memory (a reducer or an assistant seat),
    so the writer adds no body_sid of its own: only the payload can carry it.
    """
    agent = tmp_path / "agent"
    (agent / "session").mkdir(parents=True)
    for d in ("world", "meta"):
        (tmp_path / d).mkdir()
    env = dict(os.environ, MIND_AGENT="alpha-test", MIND_AGENT_DIR=str(agent), MIND_SID=SESSION,
               MIND_WORLD=str(tmp_path / "world"), MIND_META=str(tmp_path / "meta"), STORAGE_BACKEND="local")
    env.pop("MIND_DIARY_SEAT_CARRY_TEST", None)
    other_claim, goal_claim = datetime(2026, 12, 13, 1, 0, 0), datetime(2026, 12, 13, 3, 0, 0)
    for goal, when in (("g-999-02", other_claim), ("g-999-01", goal_claim)):
        crumb = _render_breadcrumb(claim_src, goal, SESSION)
        crumb["timestamp"] = when.strftime("%Y-%m-%dT%H:%M:%S")   # the writer would stamp now
        r = subprocess.run([sys.executable, str(DIARY_PY), "append"], input=json.dumps(crumb),
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
    diary = agent / "session" / "execution-diary.jsonl"
    assert len(diary.read_text(encoding="utf-8").splitlines()) == 2   # both claims landed

    root = tmp_path / "root"
    scripts = root / ".mind-data" / "world" / "scripts"
    scripts.mkdir(parents=True)
    ledger = tmp_path / "uncommitted-edits.jsonl"
    rows = [("other_unit.py", other_claim + timedelta(hours=1)), ("since_claim.py", goal_claim + timedelta(minutes=5))]
    ledger.write_text("".join(json.dumps({"file": ".mind-data/world/scripts/" + f, "mtime": int(t.timestamp()),
                                          "goal_id": "", "sid": SESSION}) + "\n" for f, t in rows), encoding="utf-8")
    monkeypatch.setenv("DOMAIN_SUITE_LOG_DIR", str(tmp_path / "retained"))
    gate = _load(GATE_PY, "domain_suite_gate_breadcrumb_seam")
    since = other_claim - timedelta(hours=1)
    mine, why = gate.own_writes(scripts, since, {SESSION}, ledger, root,
                                goal_id="g-999-01", claim_start=goal_claim, diary=diary)
    assert why == "" and mine == {"since_claim.py"}
    # control: without the claim timeline both rows count, so the breadcrumbs alone removed the other goal's edit
    wide, _ = gate.own_writes(scripts, since, {SESSION}, ledger, root)
    assert wide == {"other_unit.py", "since_claim.py"}
