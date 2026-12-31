"""test_candidate_transition_gate.py — B1c: the §2 candidate transition table,
enforced in BOTH status-update paths (g-353-136).

THE HOLE. goal-intake-management.md §2's transition table names five
candidate rows and says, for the last one, "validation error". Until this
goal, NOTHING in either write path enforced it: a direct
`update-goal <id> status in-progress` on an admitted candidate (g-353-82
made candidates selectable — the "candidate is invisible" premise is stale)
landed, and an intake row became an ordinary work item with no grooming
verdict and no ledger row.

WHAT THIS SUITE PINS:

  1. ALL FIVE §2 ROWS, on BOTH entry points (guard-742 twin):
       candidate -> pending     ALLOWED, ledgered (verdict "promote")
       candidate -> superseded  ALLOWED, ledgered (verdict "merge")
       candidate -> skipped     ALLOWED, ledgered (verdict "close-moot")
       candidate -> in-progress FORBIDDEN, refusal names the rule
       candidate -> completed   FORBIDDEN, refusal names the rule
  2. The §5 LEDGER: one row per allowed candidate transition, shaped
     {ts, agent, goal_id, verdict, evidence}, in a day segment under
     world/telemetry/ (g-374-17228), appended ONLY after the store write
     commits (a refusal leaves the file absent — no row for a write that
     never happened).
  3. THE CARVE-OUT, NOT A LOOSENING: the pre-existing blanket
     "no direct status=superseded" refusal (g-353-62) is narrowed for
     candidate prev-status ONLY. pending -> superseded and blocked ->
     superseded are still refused with the ORIGINAL direct-set message —
     not the table message — and still leave no ledger row.
  4. TWIN PARITY, STRUCTURAL (guard-742, the g-306-230 shape): the gate
     import, the in-lock evaluate call, the candidate carve-out condition,
     and the commit-site ledger append must all exist on BOTH sides —
     a file-wide grep passes on a deleted guard, so each assertion is
     scoped to the function span.
  5. THE PRODUCTION DOOR (guard-920): aspirations-update-goal.sh is
     daemon-only (2026-05-14 cutover), so one allowed transition is driven
     through the WRAPPER against a fixture daemon, not a bare HTTP call.
  6. PURE-MODULE ROWS: the five-row table, the fail-closed UNDEFINED row
     (candidate -> blocked is not in the table; the spec table is closed,
     and an undefined row silently passing is the same class of hole),
     the non-candidate abstention, and the §5 row shape from a direct
     append_ledger call.

Test-hygiene seams (why this file looks the way it does; guard-955, g-115-5753):

  * GATE_LOG_ALLOW_PYTEST=1 is set per test by an autouse fixture (it was set
    at module import until g-115-13537, which left it on for every later test
    in the process, guard-1167): without it the
    gate's own pytest suppression (g-115-5753, the guard-1041 pattern)
    correctly WAIVES ledger writes for this very test process — and the
    waiver would read as "no ledger row" on a transition that did commit.
    The suppression itself gets its own test (test_pytest_suppression)
    that runs with the flag UNSET via monkeypatch.
  * STORAGE_BACKEND=local is MANDATORY, not hygiene (guard-955): under
    own-cloud the S3 key ignores the tmp-world override and a fixture
    write lands on the PRODUCTION key.
  * The fixture repo (DaemonFixture) is not a git repository, so the
    pre-completion uncommitted-work gate (status=completed only) fail-opens
    on `git status` rc!=0 — the candidate -> completed refusal we assert
    is the TABLE refusal, which fires earlier anyway.
  * The fixture goals are UNCLAIMED and unrouted so the cross-lane
    takeover guard (CLI pre-lock, daemon in-lock) abstains and the table
    gate — not a stranger — owns every refusal asserted here.

Run: py -3 -m pytest core/scripts/tests/test_candidate_transition_gate.py -q
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
CLI_PATH = CORE_SCRIPTS / "aspirations.py"
DAEMON_PATH = (PROJECT_ROOT / "mind_api" / "src" / "endpoints"
               / "aspirations_write.py")
UPDATE_WRAPPER = CORE_SCRIPTS / "aspirations-update-goal.sh"

sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash")
from _daemon_fixture import DaemonFixture  # noqa: E402
from gates import candidate_transition as ct  # noqa: E402

@pytest.fixture(autouse=True)
def _allow_ledger_writes(monkeypatch):
    """This suite ASSERTS on ledger rows, so it opts in to the gate's writer
    under pytest (see module docstring), per test. Tests that need the
    suppression ACTIVE remove the flag via monkeypatch."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


AGENT = "alpha"
MY_SID = "99999999-0000-4000-8000-999999999999"

# The refusal must NAME the rule — the goal's explicit requirement. One
# substring that appears in BOTH forbidden messages and in the
# fail-closed undefined-row message (they share the RULE text).
RULE_MARKER = "goal-intake-management.md"
# The carve-out's NEGATIVE control: the pre-existing direct-set refusal,
# which must NOT be replaced by the table message when it still applies.
DIRECT_SET_MARKER = "Cannot set status=superseded directly"


# ---------------------------------------------------------------------------
# Shared fixture shape
# ---------------------------------------------------------------------------

def _goal(goal_id: str, status: str = "candidate", **extra) -> dict:
    g = {
        "id": goal_id,
        "title": f"candidate-table fixture {goal_id}",
        "description": "seeded by test_candidate_transition_gate (g-353-136)",
        "status": status,
        "priority": "MEDIUM",
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "spark",
        "participants": ["agent"],
    }
    g.update(extra)
    return g


def _make_world(tmp: Path, goal) -> Path:
    """`goal` is one goal dict, or a list of them (a test that drives several
    transitions through one daemon)."""
    world = tmp / "world"
    world.mkdir(parents=True, exist_ok=True)
    asp = {
        "id": "asp-995",
        "title": "candidate transition table fixtures",
        "motivation": "g-353-136 B1c regression",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-09-24T00:00:00",
        "goals": goal if isinstance(goal, list) else [goal],
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _goal_in(world: Path, goal_id: str) -> dict | None:
    for line in (world / "aspirations.jsonl").read_text(
            encoding="utf-8").splitlines():
        if not line.strip():
            continue
        for g in json.loads(line).get("goals", []):
            if g.get("id") == goal_id:
                return g
    return None


def _ledger_rows(world: Path, goal_id: str) -> list:
    return [json.loads(x) for path in ct.ledger_paths(world)
            for x in path.read_text(encoding="utf-8").splitlines()
            if x.strip() and goal_id in x]


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------

def _cli_update(world: Path, goal_id: str, value: str,
                extra_args: list | None = None,
                agent: str | None = AGENT) -> subprocess.CompletedProcess:
    """Drive the CLI twin directly — real argparse, real guard, same shape
    as test_update_goal_takeover_guard's Part B (not a transliteration,
    guard-1220)."""
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(world.parent / "meta")
    if agent is None:   # the owner's own context: no agent behind the write
        env.pop("MIND_AGENT", None)
    else:
        env["MIND_AGENT"] = agent
    env["MIND_SID"] = MY_SID
    cmd = [sys.executable, str(CLI_PATH), "update-goal", goal_id, "status",
           value]
    cmd += extra_args or []
    return subprocess.run(
        cmd,
        capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT),
        timeout=120)


def _daemon_update(port: int, goal_id: str, value: str,
                   headers: dict | None = None,
                   agent: str | None = AGENT) -> tuple:
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update-goal"
           f"?id={urllib.parse.quote(goal_id)}"
           f"&field={urllib.parse.quote('status')}"
           f"&source=world")
    data = json.dumps(value).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent is not None:   # None: the owner's own context, no agent header
        req.add_header("X-Mind-Agent", agent)
    req.add_header("X-Mind-Override-All", "test-fixture")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {"raw": body}


def _bind_session(project_root: Path, sid: str, mode: str, agent: str = AGENT) -> None:
    """A session binding, so the daemon reads the caller's session mode (P7, P5)."""
    d = project_root / "agents" / agent / "sessions" / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "binding.yaml").write_text(
        f"session_id: {sid}\nagent: {agent}\nmode: {mode}\nstarted_at: 2026-12-01T00:00:00\n",
        encoding="utf-8")


# ---------------------------------------------------------------------------
# 1 + 2. THE FIVE ROWS — CLI path
# ---------------------------------------------------------------------------

ALLOWED_ROWS = [
    ("pending", "promote"),
    ("superseded", "merge"),
    ("skipped", "close-moot"),
]
FORBIDDEN_ROWS = ["in-progress", "completed"]

#: A promote names its promoter and its reason (P5, 2026-11-29), so the pending
#: row is driven as an owner-directed promote; the other two rows owe neither.
#: From a loop, promoted_by owner is proven by a cite naming a goal the owner filed
#: that names the promoted goal (_owner_cite.names_goal): _owner_ask() seeds it.
OWNER_ASK_ID = "g-995-90"
OWNER_RELAY = {"promoted_by": "owner", "cites": OWNER_ASK_ID}


def _owner_ask(*goal_ids: str) -> dict:
    """The owner's ask, filed from their interactive session, naming `goal_ids`."""
    return _goal(OWNER_ASK_ID, status="completed", origin_signal="user_directive",
                 title="owner ask: promote " + " ".join(goal_ids),
                 owner_ask_provenance={"kind": "interactive", "session_mode": "assistant"})


def _row_value(new_status: str):
    """The write each allowed row is driven with, as the daemon's JSON body."""
    if new_status != "pending":
        return new_status
    return {"value": new_status, "ledger_evidence": OWNER_RELAY}


def _cli_value(new_status: str) -> str:
    """The same write, as the CLI's value argument."""
    value = _row_value(new_status)
    return value if isinstance(value, str) else json.dumps(value)


@pytest.mark.parametrize("new_status,verdict", ALLOWED_ROWS)
def test_cli_allowed_candidate_transitions_ledgered(new_status, verdict):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-995-01"), _owner_ask("g-995-01")])
        res = _cli_update(world, "g-995-01", _cli_value(new_status))
        assert res.returncode == 0, (
            f"candidate -> {new_status} is ALLOWED by the §2 table; "
            f"rc={res.returncode} stderr={res.stderr!r}")
        g = _goal_in(world, "g-995-01")
        assert g is not None and g["status"] == new_status, (
            f"the write committed but the store does not agree: {g!r}")
        rows = _ledger_rows(world, "g-995-01")
        assert len(rows) == 1, (
            f"exactly ONE §5 row is due for a committed candidate "
            f"transition; got {len(rows)}: {rows!r}")
        row = rows[0]
        assert row["goal_id"] == "g-995-01"
        assert row["verdict"] == verdict, (
            f"§5 maps {new_status} -> {verdict!r}; got {row['verdict']!r}")
        assert row["evidence"]["from"] == "candidate"
        assert row["evidence"]["to"] == new_status
        assert "ts" in row and "agent" in row


@pytest.mark.parametrize("new_status", FORBIDDEN_ROWS)
def test_cli_forbidden_candidate_transitions_refused_and_name_the_rule(
        new_status):
    # candidate -> completed passes through the CLI's pre-completion
    # uncommitted-work gate before reaching the table: this repo is dirty
    # while this goal is in flight, so the gate's refusal would mask the
    # table's. The gate is BYPASSED for this one row with the canonical
    # --override-uncommitted (audited to the TMP world, never the live
    # one) so the TABLE refusal — the one under test — is the message we
    # see. The daemon half of this row needs no override: the fixture repo
    # is not a git repository, so its gate fail-opens.
    extra = (["--override-uncommitted",
              "g-353-136 test: unblock the table refusal under test"]
             if new_status == "completed" else None)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-02"))
        res = _cli_update(world, "g-995-02", new_status, extra_args=extra)
        assert res.returncode != 0, (
            f"candidate -> {new_status} is FORBIDDEN by the §2 table and "
            f"must be refused; stderr={res.stderr!r}")
        assert RULE_MARKER in res.stderr, (
            f"the refusal must NAME the rule; stderr={res.stderr!r}")
        assert "BLOCKED" in res.stderr
        g = _goal_in(world, "g-995-02")
        assert g is not None and g["status"] == "candidate", (
            f"a refused transition must not mutate the store: {g!r}")
        assert _ledger_rows(world, "g-995-02") == [], (
            "no store write committed, so no ledger row may exist")


# ---------------------------------------------------------------------------
# 1 + 2. THE FIVE ROWS — daemon path (the live one)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("new_status,verdict", ALLOWED_ROWS)
def test_daemon_allowed_candidate_transitions_ledgered(new_status, verdict):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-995-03"), _owner_ask("g-995-03")])
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-03", _row_value(new_status))
            assert code == 200, (
                f"candidate -> {new_status} is ALLOWED by the §2 table; "
                f"code={code} body={body!r}")
            g = _goal_in(world, "g-995-03")
            assert g is not None and g["status"] == new_status, (
                f"the write committed but the store does not agree: {g!r}")
            rows = _ledger_rows(world, "g-995-03")
            assert len(rows) == 1, (
                f"exactly ONE §5 row is due; got {len(rows)}: {rows!r}")
            row = rows[0]
            assert row["verdict"] == verdict
            assert row["evidence"]["from"] == "candidate"
            assert row["evidence"]["to"] == new_status
            # attribution travels as a header on this path
            assert row["agent"] == AGENT


@pytest.mark.parametrize("new_status", FORBIDDEN_ROWS)
def test_daemon_forbidden_candidate_transitions_refused_and_name_the_rule(
        new_status):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-04"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-04", new_status)
            assert code == 400, (
                f"candidate -> {new_status} is FORBIDDEN by the §2 table; "
                f"code={code} body={body!r}")
            detail = str(body.get("detail", ""))
            assert RULE_MARKER in detail, (
                f"the refusal must NAME the rule; body={body!r}")
            g = _goal_in(world, "g-995-04")
            assert g is not None and g["status"] == "candidate", (
                f"a refused transition must not mutate the store: {g!r}")
            assert _ledger_rows(world, "g-995-04") == [], (
                "no store write committed, so no ledger row may exist")


# ---------------------------------------------------------------------------
# 3. THE CARVE-OUT — non-candidate prev-status keeps the ORIGINAL refusal
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("prev_status", ["pending", "blocked"])
def test_cli_non_candidate_superseded_keeps_the_original_refusal(prev_status):
    """The carve-out narrows the  guard for candidate prev-status
    ONLY. A regression that replaced the guard with the table (or deleted
    it) would let this write land — or refuse it with the WRONG message,
    which would misroute the caller to grooming."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-05", status=prev_status))
        res = _cli_update(world, "g-995-05", "superseded")
        assert res.returncode != 0, (
            f"{prev_status} -> superseded is still refused by the "
            f"pre-existing direct-set guard; stderr={res.stderr!r}")
        assert DIRECT_SET_MARKER in res.stderr, (
            f"the ORIGINAL direct-set refusal must fire, not the table "
            f"message; stderr={res.stderr!r}")
        assert RULE_MARKER not in res.stderr, (
            f"the table owns the candidate row ONLY; a table message here "
            f"means the carve-out over-reached: {res.stderr!r}")
        g = _goal_in(world, "g-995-05")
        assert g["status"] == prev_status
        assert _ledger_rows(world, "g-995-05") == []


@pytest.mark.parametrize("prev_status", ["pending", "blocked"])
def test_daemon_non_candidate_superseded_keeps_the_original_refusal(prev_status):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-06", status=prev_status))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-06", "superseded")
            assert code == 400, (
                f"{prev_status} -> superseded is still refused; "
                f"code={code} body={body!r}")
            assert body.get("error") == "invalid_status_transition", (
                f"the ORIGINAL guard's error code must survive the "
                f"carve-out; body={body!r}")
            detail = str(body.get("detail", ""))
            assert DIRECT_SET_MARKER in detail, detail
            assert RULE_MARKER not in detail, (
                f"a table message here means the carve-out over-reached: "
                f"{detail!r}")
            g = _goal_in(world, "g-995-06")
            assert g["status"] == prev_status
            assert _ledger_rows(world, "g-995-06") == []


def test_daemon_non_candidate_status_flips_pass_without_ledger():
    """Negative control that the table abstains for non-candidate rows:
    blocked -> pending is an ordinary status write. It must succeed AND
    leave no §5 row — a row for a non-candidate write would pollute the
    grooming census B2 reads."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-07", status="blocked"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-07", "pending")
            assert code == 200, (
                f"blocked -> pending is not a table row and must pass; "
                f"code={code} body={body!r}")
            g = _goal_in(world, "g-995-07")
            assert g["status"] == "pending"
            assert _ledger_rows(world, "g-995-07") == [], (
                "the table owns the candidate row ONLY — a non-candidate "
                "transition must not ledger")


# ---------------------------------------------------------------------------
# 5. THE PRODUCTION DOOR — the daemon-only wrapper (guard-920)
# ---------------------------------------------------------------------------

def test_wrapper_path_candidate_promote_is_ledgered():
    """aspirations-update-goal.sh is daemon-only (2026-05-14), so every
    real status write lands on the daemon. Driving the WRAPPER proves the
    gate on the road, not beside it (guard-920: the literal production
    call shape)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-995-08"), _owner_ask("g-995-08")])
        with DaemonFixture(world, agent=AGENT) as df:
            env = dict(os.environ)
            env["STORAGE_BACKEND"] = "local"
            env["MIND_WORLD"] = str(world)
            env["MIND_META"] = str(world.parent / "meta")
            env["MIND_AGENT"] = AGENT
            env["MIND_SID"] = MY_SID
            env["RT_DIR"] = str(df.runtime_dir)   # the seam that holds
            res = subprocess.run(
                [BASH, UPDATE_WRAPPER.as_posix(), "g-995-08", "status",
                 "pending", "--ledger-evidence", json.dumps(OWNER_RELAY)],
                capture_output=True, text=True, env=env,
                cwd=str(PROJECT_ROOT), timeout=120)
            assert res.returncode == 0, (
                f"the wrapper's candidate -> pending must land; "
                f"rc={res.returncode} "
                f"out={(res.stderr or '') + (res.stdout or '')!r}")
            g = _goal_in(world, "g-995-08")
            assert g is not None and g["status"] == "pending", (
                f"the wrapper reported success but the store disagrees: "
                f"{g!r}")
            rows = _ledger_rows(world, "g-995-08")
            assert len(rows) == 1, (
                f"the promotion committed, so its §5 row must exist: "
                f"{rows!r}")
            assert rows[0]["verdict"] == "promote"


# ---------------------------------------------------------------------------
# 4. TWIN PARITY — structural (guard-742, the  shape)
# ---------------------------------------------------------------------------

def _func_span(path: Path, pattern: str) -> str:
    """Source text of the first top-level def matching `pattern`, terminated
    by the NEXT top-level def. Anchored to `def ` — a file-wide grep is
    the check a reader would naturally reach for, and it is exactly the
    check that cannot see a guard deleted from one function and left in
    another (the g-306-230 defect, this file's Part A pattern)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(pattern, line):
            start = i
            break
    assert start is not None, f"no def matching {pattern!r} in {path.name}"
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if re.match(r"^(async )?def ", lines[j]):
            end = j
            break
    return "\n".join(lines[start:end])


# Markers present on BOTH sides (the shared contract), plus one side-only
# marker per entry point: the daemon's 400 error CODE and the CLI's
# BLOCKED-to-stderr shape. A shared marker that only one side could carry
# would make the parity test pass on a deleted guard.
GATE_MARKERS = {
    "gate import": "gates.candidate_transition",
    "table evaluation": '_ct_eval(goal.get("status"), value)',
    "refusal on forbidden": 'if not _ct["allowed"]:',
    "candidate carve-out": 'goal.get("status") != "candidate"',
    "commit-site ledger": "_ct_row_due is not None",
}
CLI_EXTRA = "BLOCKED"          # CLI refusal shape: message to stderr
DAEMON_EXTRA = "candidate_transition_forbidden"  # daemon error code


def test_both_status_update_paths_carry_the_candidate_table_gate():
    """guard-742 parity. Either side drifting alone is the whole failure
    mode: the daemon is the live path, the CLI is the twin — a guard on
    one side only is a guard that does not exist for half the callers."""
    for path, pattern, extra in (
            (CLI_PATH, r"^def cmd_update_goal\(", CLI_EXTRA),
            (DAEMON_PATH, r"^(async )?def update_goal\(", DAEMON_EXTRA)):
        body = _func_span(path, pattern)
        missing = [label for label, marker in GATE_MARKERS.items()
                   if marker not in body]
        assert not missing, (
            f"{path.name}::{pattern} is missing candidate-table wiring "
            f"{missing} — the gate is half-applied.")
        assert extra in body, (
            f"{path.name} lost its side-specific refusal marker {extra!r}")


def test_cli_ledger_append_sits_after_the_store_write():
    """Ordering half of parity: the §5 row appends ONLY after the store
    write committed. In cmd_update_goal the commit is
    _write_live_under_lock; the _ct_row_due consumption must follow it,
    not precede it."""
    body = _func_span(CLI_PATH, r"^def cmd_update_goal\(")
    commit = body.index("_write_live_under_lock")
    ledger = body.index("_ct_row_due is not None")
    assert ledger > commit, (
        "the ledger append precedes the store write — a refused or failed "
        "write would still leave a row. Commit first, then audit.")


def test_daemon_ledger_append_sits_after_the_store_write():
    body = _func_span(DAEMON_PATH, r"^(async )?def update_goal\(")
    commit = body.index("_atomic_write_jsonl(live_path, items)")
    ledger = body.index("_ct_row_due is not None")
    assert ledger > commit, (
        "the ledger append precedes the store write — a refused or failed "
        "write would still leave a row. Commit first, then audit.")


# ---------------------------------------------------------------------------
# 6. PURE-MODULE ROWS
# ---------------------------------------------------------------------------

def test_pure_table_allows_the_three_grooming_rows():
    assert ct.evaluate("candidate", "pending")["allowed"]
    assert ct.evaluate("candidate", "pending")["verdict"] == "promote"
    assert ct.evaluate("candidate", "superseded")["verdict"] == "merge"
    assert ct.evaluate("candidate", "skipped")["verdict"] == "close-moot"
    assert ct.evaluate("candidate", "skipped")["ledger"]


def test_pure_table_forbids_the_two_work_rows():
    for new_status in ("in-progress", "completed"):
        out = ct.evaluate("candidate", new_status)
        assert out["allowed"] is False
        assert "BLOCKED" in out["message"]
        assert RULE_MARKER in out["message"], (
            "the refusal must name the rule")
        assert out["ledger"] is False


def test_pure_table_fails_closed_on_an_undefined_row():
    """candidate -> blocked is NOT in the §2 table. The table is closed:
    an undefined row silently passing is the same class of hole g-353-136
    closes, so undefined refuses."""
    out = ct.evaluate("candidate", "blocked")
    assert out["allowed"] is False
    assert out["ledger"] is False
    assert RULE_MARKER in out["message"]


def test_pure_table_abstains_for_non_candidate_prev_status():
    """The carve-out's module-level half: for any non-candidate prev the
    table must not vote — the other guards own that write."""
    for prev in ("pending", "blocked", "in-progress", "superseded"):
        out = ct.evaluate(prev, "superseded")
        assert out["allowed"] is True, f"{prev} -> superseded abstained?"
        assert out["ledger"] is False
        assert out["candidate"] is False


def test_pure_ledger_row_shape_and_fail_open(tmp_path):
    ok = ct.append_ledger(tmp_path, goal_id="g-995-09", new_status="pending",
                          agent=AGENT)
    assert ok is True
    (path,) = ct.ledger_paths(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    # §5: {ts, agent, goal_id, verdict, evidence} — the exact key set.
    assert set(row) == {"ts", "agent", "goal_id", "verdict", "evidence"}
    assert row["verdict"] == "promote"
    assert row["evidence"]["from"] == "candidate"
    assert row["evidence"]["to"] == "pending"
    assert row["evidence"]["rule"]

    # fail-open half: an unwritable world_dir must not raise. The parent
    # path is an existing FILE, so the ledger's directory cannot exist —
    # (a merely-absent dir is NOT a failure: locked_append_jsonl creates
    # missing parents, and the world dir is supposed to exist anyway.)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    assert ct.append_ledger(blocker / "deeper", goal_id="g-995-09",
                            new_status="pending") is False


def test_pytest_suppression_waives_ledger_writes(tmp_path, monkeypatch):
    """ (the guard-1041 writer-side pattern): under pytest, with
    the opt-in flag UNSET, an allowed transition's ledger write is WAIVED
    so incidental code paths cannot append live rows — and the waiver
    reads as success, not failure (the transition stands either way)."""
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert "PYTEST_CURRENT_TEST" in os.environ, (
        "this test only makes sense under pytest")
    assert ct.append_ledger(tmp_path, goal_id="g-995-10",
                            new_status="pending") is True
    assert ct.ledger_paths(tmp_path) == [], (
        "suppression must waive the write, not merely fail it")


# ---------------------------------------------------------------------------
# 7. THE CALLER CHANNEL () — the writer's half of the §5 row
# ---------------------------------------------------------------------------
#
# A status write may carry `ledger_evidence` / `ledger_verdict` beside its value
# (the way outcome_note rides). The starvation fail-safe stamps promoted_by on
# its promote row through it, and groom's rb-route names its verdict through it.

STARVATION = {"promoted_by": "starvation-failsafe"}
#: the companion the fail-safe writes on a non-HIGH promote (precheck-eval.py
#: _promote_candidate): its lane line, then the reason it measured ()
STARVE_NOTE = "STARVATION fleet-wide: 0 executable < 3\nNECESSITY blocker cites g-995-99"


def _body(new_status: str, evidence=None, verdict=None) -> dict:
    body = {"value": new_status}
    if evidence is not None:
        body["ledger_evidence"] = evidence
    if verdict is not None:
        body["ledger_verdict"] = verdict
    return body


def _starve(note=STARVE_NOTE) -> dict:
    """The fail-safe's own status write: the stamp and its reason companion."""
    return dict(_body("pending", STARVATION), progress_note=note)


def test_pure_channel_accepts_the_stamp_and_the_named_verdict():
    assert ct.caller_channel("pending") == (None, {}, None)
    assert ct.caller_channel("pending", STARVATION) == (None, STARVATION, None)
    assert ct.caller_channel("skipped", None, "rb-route") == ("rb-route", {}, None)
    assert ct.caller_channel("skipped", None, "close-moot") == ("close-moot", {}, None)
    assert ct.caller_channel("superseded", None, "merge") == ("merge", {}, None)


@pytest.mark.parametrize("status,evidence,verdict,fragment", [
    ("pending", ["promoted_by"], None, "must be an object"),
    ("pending", "promoted_by", None, "must be an object"),
    ("pending", {"promoted_by": "starvation-failsafe", "verdict": "merge"}, None, "not allowed"),
    ("pending", {"agent": "alpha"}, None, "not allowed"),
    ("pending", {"promoted_by": "Starvation Failsafe"}, None, "kebab-case"),
    ("pending", {"promoted_by": ""}, None, "kebab-case"),
    ("pending", {"promoted_by": 7}, None, "kebab-case"),
    ("pending", {"promoted_by": "x" * 65}, None, "kebab-case"),
    # a `$`-anchored .match() passes these (guard-1283): the stamp is compared by equality
    ("pending", {"promoted_by": "starvation-failsafe\n"}, None, "kebab-case"),
    ("pending", {"promoted_by": "x" * 64 + "\n"}, None, "kebab-case"),
    ("pending", None, "rb-route", "does not fit"),
    ("skipped", None, "promote", "does not fit"),
    ("superseded", None, "close-moot", "does not fit"),
    ("in-progress", None, "promote", "does not fit"),
])
def test_pure_channel_refuses_a_malformed_channel(status, evidence, verdict, fragment):
    got_verdict, got_evidence, err = ct.caller_channel(status, evidence, verdict)
    assert err and err.startswith("BLOCKED") and fragment in err, err
    assert (got_verdict, got_evidence) == (None, {})
    # one wording for both transports (guard-1189): no flag, header or HTTP talk
    assert not any(w in err for w in ("--", "header", "HTTP", "flag")), err


def test_pure_channel_evidence_cannot_displace_the_tables_own_keys():
    """The closed key list is what keeps from/to/rule the table's."""
    assert ct.CALLER_EVIDENCE_KEYS == ("promoted_by", "cites")
    for key in ("from", "to", "rule", "outcome_note"):
        _v, _e, err = ct.caller_channel("pending", {key: "x"})
        assert err and "not allowed" in err, (key, err)


def test_cli_starvation_stamp_lands_on_the_one_promote_row():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-20"))
        res = _cli_update(world, "g-995-20", json.dumps(_starve()))
        assert res.returncode == 0, res.stderr
        assert _goal_in(world, "g-995-20")["status"] == "pending"
        rows = _ledger_rows(world, "g-995-20")
        assert len(rows) == 1, f"exactly ONE row for the transition: {rows!r}"
        row = rows[0]
        assert row["verdict"] == "promote"
        assert row["evidence"]["promoted_by"] == "starvation-failsafe"
        assert row["evidence"]["progress_note"] == STARVE_NOTE, "the reason rides the row"
        assert (row["evidence"]["from"], row["evidence"]["to"]) == ("candidate", "pending")
        assert row["evidence"]["rule"], "the stamp must not displace the table's keys"


def test_cli_a_starvation_promote_that_names_no_reason_is_refused_and_writes_nothing():
    """: the 301 fail-safe promotes of 2026-12-18 carried the stamp and
    no reason. A non-HIGH one is refused now, at the store's own write path."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-34"))
        res = _cli_update(world, "g-995-34", json.dumps(_body("pending", STARVATION)))
        assert res.returncode != 0 and "g-353-13767" in res.stderr, (res.returncode, res.stderr)
        assert _goal_in(world, "g-995-34")["status"] == "candidate"
        assert _ledger_rows(world, "g-995-34") == []


@pytest.mark.parametrize("priority", ["MEDIUM", "HIGH"])
def test_cli_grooming_promote_without_the_channel_carries_no_promoted_by(priority):
    """The groomer is recognised by its GROOM block, never by a stamp (P5): a
    non-HIGH promote's block names its NECESSITY class, a HIGH one may name none."""
    block = BLOCK if priority == "MEDIUM" else HIGH_BLOCK
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-21", priority=priority))
        res = _cli_update(world, "g-995-21", json.dumps(_pbody(block)))
        assert res.returncode == 0, res.stderr
        rows = _ledger_rows(world, "g-995-21")
        assert len(rows) == 1 and rows[0]["verdict"] == "promote", rows
        assert "promoted_by" not in rows[0]["evidence"], (
            "a grooming promote must not read as a fail-safe promote")


def test_cli_rb_route_verdict_is_named_on_its_row():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-22"))
        res = _cli_update(world, "g-995-22",
                          json.dumps(_body("skipped", None, "rb-route")))
        assert res.returncode == 0, res.stderr
        rows = _ledger_rows(world, "g-995-22")
        assert len(rows) == 1 and rows[0]["verdict"] == "rb-route", rows


@pytest.mark.parametrize("evidence,verdict", [
    (["x"], None),
    ({"agent": "someone-else"}, None),
    ({"promoted_by": "NOT KEBAB"}, None),
    (None, "merge"),
])
def test_cli_a_malformed_channel_refuses_and_writes_nothing(evidence, verdict):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-23"))
        res = _cli_update(world, "g-995-23",
                          json.dumps(_body("pending", evidence, verdict)))
        assert res.returncode != 0 and "BLOCKED" in res.stderr, (
            res.returncode, res.stderr)
        assert _goal_in(world, "g-995-23")["status"] == "candidate", (
            "a refused write must not mutate the store")
        assert _ledger_rows(world, "g-995-23") == []


def test_daemon_starvation_stamp_and_rb_route_verdict_land_on_their_rows():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-995-24"), _goal("g-995-25")])
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-24", _starve())
            assert code == 200, (code, body)
            code, body = _daemon_update(df.port, "g-995-25",
                                        _body("skipped", None, "rb-route"))
            assert code == 200, (code, body)
            (stamped,) = _ledger_rows(world, "g-995-24")
            assert stamped["verdict"] == "promote"
            assert stamped["evidence"]["promoted_by"] == "starvation-failsafe"
            assert stamped["evidence"]["from"] == "candidate"
            (routed,) = _ledger_rows(world, "g-995-25")
            assert routed["verdict"] == "rb-route"
            assert "promoted_by" not in routed["evidence"]


def test_daemon_a_malformed_channel_is_a_400_that_writes_nothing():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-26"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-26",
                                        _body("pending", {"agent": "someone-else"}))
            assert code == 400 and body.get("error") == "invalid_ledger_channel", (code, body)
            assert "not allowed" in str(body.get("detail", "")), body
            assert _goal_in(world, "g-995-26")["status"] == "candidate"
            assert _ledger_rows(world, "g-995-26") == []


def test_a_channel_on_a_write_owing_no_row_is_ignored_not_refused():
    """The channel is validated only when a §5 row is due. blocked -> pending is
    no candidate transition, so a bad channel there changes nothing."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-27", status="blocked"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-27",
                                        _body("pending", {"agent": "someone-else"}))
            assert code == 200, (code, body)
            assert _goal_in(world, "g-995-27")["status"] == "pending"
            assert _ledger_rows(world, "g-995-27") == []


def _wrapper(df, world, *argv):
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(world.parent / "meta")
    env["MIND_AGENT"] = AGENT
    env["MIND_SID"] = MY_SID
    env["RT_DIR"] = str(df.runtime_dir)
    return subprocess.run(
        [BASH, UPDATE_WRAPPER.as_posix(), *argv],
        capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=120)


def test_wrapper_flags_reach_the_ledger_row_through_the_daemon():
    """The production door (guard-920): the flags ride the wrapper's body to the
    live daemon, which stamps the row."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-995-28", priority="HIGH"), _goal("g-995-29"),
                                         _goal("g-995-30"), _owner_ask("g-995-30"),
                                         _goal("g-995-32"), _goal("g-995-33")])
        with DaemonFixture(world, agent=AGENT) as df:
            # a HIGH candidate needs no reason (), so the bare flag lands
            res = _wrapper(df, world, "--source", "world", "g-995-28", "status", "pending",
                           "--ledger-evidence", json.dumps(STARVATION))
            assert res.returncode == 0, (res.stderr, res.stdout[-300:])
            # a non-HIGH one is refused without its reason, and lands with it in the
            # exact call shape precheck-eval.py sends (a JSON body as the value)
            res = _wrapper(df, world, "--source", "world", "g-995-32", "status", "pending",
                           "--ledger-evidence", json.dumps(STARVATION))
            assert res.returncode == 1 and "candidate_promote_refused" in res.stderr, (
                res.returncode, res.stderr)
            assert _goal_in(world, "g-995-32")["status"] == "candidate"
            assert _ledger_rows(world, "g-995-32") == []
            res = _wrapper(df, world, "--source", "world", "g-995-33", "status",
                           json.dumps(_starve()))
            assert res.returncode == 0, (res.stderr, res.stdout[-300:])
            (reasoned,) = _ledger_rows(world, "g-995-33")
            assert reasoned["evidence"]["promoted_by"] == "starvation-failsafe"
            assert reasoned["evidence"]["progress_note"] == STARVE_NOTE
            res = _wrapper(df, world, "g-995-29", "status", "skipped",
                           "--ledger-verdict", "rb-route")
            assert res.returncode == 0, (res.stderr, res.stdout[-300:])
            (stamped,) = _ledger_rows(world, "g-995-28")
            assert stamped["verdict"] == "promote"
            assert stamped["evidence"]["promoted_by"] == "starvation-failsafe"
            (routed,) = _ledger_rows(world, "g-995-29")
            assert routed["verdict"] == "rb-route"
            # a value that is not JSON is sent as-is and the daemon refuses it
            res = _wrapper(df, world, "g-995-30", "status", "pending",
                           "--ledger-evidence", "not json")
            assert res.returncode == 1 and "invalid_ledger_channel" in res.stderr, (
                res.returncode, res.stderr)
            assert _goal_in(world, "g-995-30")["status"] == "candidate"
            assert _ledger_rows(world, "g-995-30") == []
            # a write that names no promoter is refused (P5), and the owner-directed
            # form the refusal names lands
            res = _wrapper(df, world, "g-995-30", "status", "pending")
            assert res.returncode == 1 and "candidate_promote_refused" in res.stderr, (
                res.returncode, res.stderr)
            assert _goal_in(world, "g-995-30")["status"] == "candidate"
            assert _ledger_rows(world, "g-995-30") == []
            res = _wrapper(df, world, "g-995-30", "status", "pending",
                           "--ledger-evidence", json.dumps(OWNER_RELAY))
            assert res.returncode == 0, res.stderr
            (relayed,) = _ledger_rows(world, "g-995-30")
            assert relayed["verdict"] == "promote"
            assert relayed["evidence"]["promoted_by"] == "owner"
            assert relayed["evidence"]["cites"] == OWNER_RELAY["cites"]


def test_wrapper_refuses_the_flags_on_a_non_status_field_and_on_an_empty_value():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-31"))
        with DaemonFixture(world, agent=AGENT) as df:
            res = _wrapper(df, world, "g-995-31", "title", "renamed",
                           "--ledger-evidence", json.dumps(STARVATION))
            assert res.returncode == 1 and "ride only a status write" in res.stderr, (
                res.returncode, res.stderr)
            res = _wrapper(df, world, "g-995-31", "status", "pending", "--ledger-evidence", "")
            assert res.returncode == 2 and "needs a value" in res.stderr, (
                res.returncode, res.stderr)
            g = _goal_in(world, "g-995-31")
            assert g["status"] == "candidate" and g["title"].startswith("candidate-table"), g
            assert _ledger_rows(world, "g-995-31") == []


def test_wrapper_help_lists_the_two_flags():
    res = subprocess.run([BASH, UPDATE_WRAPPER.as_posix(), "--help"],
                         capture_output=True, text=True, cwd=str(PROJECT_ROOT), timeout=60)
    text = (res.stdout or "") + (res.stderr or "")
    assert res.returncode == 0
    assert "--ledger-evidence" in text and "--ledger-verdict" in text, text


CHANNEL_MARKERS = {
    "evidence companion unwrap": 'companion_ledger_evidence = value.get("ledger_evidence")',
    "verdict companion unwrap": 'companion_ledger_verdict = value.get("ledger_verdict")',
    "shared validator import": "caller_channel as _ct_channel",
    "validator call": "_ct_channel(",
    "verdict falls back to the table": '_cc_verdict or _ct["verdict"]',
    "evidence merge": "**_cc_evidence",
}


def test_both_status_update_paths_wire_the_channel_through_one_validator():
    """guard-742 parity for the channel. The policy lives ONCE, in
    gates/candidate_transition.py; each write path only calls it, and only when
    a row is due."""
    for path, pattern in ((CLI_PATH, r"^def cmd_update_goal\("),
                          (DAEMON_PATH, r"^(async )?def update_goal\(")):
        body = _func_span(path, pattern)
        missing = [k for k, m in CHANNEL_MARKERS.items() if m not in body]
        assert not missing, f"{path.name} is missing channel wiring {missing}"
        assert body.index('if _ct["ledger"]:') < body.index("_ct_channel("), (
            f"{path.name} validates the channel before it knows a row is due")
    for path in (CLI_PATH, DAEMON_PATH):
        text = path.read_text(encoding="utf-8")
        assert "CALLER_EVIDENCE_KEYS" not in text and "VERDICTS_FOR_STATUS" not in text, (
            f"{path.name} carries its own copy of the channel policy")


# ---------------------------------------------------------------------------
# 8. THE PROGRESS_NOTE COMPANION () — an APPEND for a write that
#    leaves the goal open
# ---------------------------------------------------------------------------
#
# A promote's audit block used to ride the outcome_note companion, and the
# completed-not-closed slate admits any open goal with a non-empty outcome_note,
# so every promotion was an arrival by construction. The block now rides
# {"value": "pending", "progress_note": "<text>"}: APPENDED to progress_note in
# the same locked write, recorded on the §5 row as evidence.progress_note, and
# outcome_note is left alone. These tests drive the REAL CLI and the REAL daemon.

BLOCK = ("GROOM promote (2026-10-27T09:00:00, alpha): NECESSITY blocker cites "
         "g-995-99. premise re-measured\n[appended:groom-promote-g-995-40]")
#: a HIGH goal's block, which names no class (groom.py check_necessity; P5)
HIGH_BLOCK = ("GROOM promote (2026-10-27T09:00:00, alpha): premise re-measured\n"
              "[appended:groom-promote-g-995-21]")


def _pbody(text=BLOCK, status="pending") -> dict:
    return {"value": status, "progress_note": text}


def test_pure_progress_companion_accepts_text_and_refuses_everything_else():
    assert ct.progress_companion(None) == (None, None)
    assert ct.progress_companion(BLOCK) == (BLOCK, None)
    for bad in ("", "  \n", 7, ["x"], {"a": 1}, True):
        text, err = ct.progress_companion(bad)
        assert text is None and err and err.startswith("BLOCKED"), (bad, err)
        assert "non-empty string" in err, (bad, err)
        # one wording for both transports (guard-1189)
        assert not any(w in err for w in ("--", "header", "HTTP", "flag")), err


def test_pure_append_progress_keeps_the_prior_and_refuses_a_structured_one():
    assert ct.append_progress(None, "T") == ("T", None)
    assert ct.append_progress("", "T") == ("T", None)
    assert ct.append_progress("P", "T") == ("P\n\nT", None)
    for structured in ({"k": "v"}, ["a"], 7):
        value, err = ct.append_progress(structured, "T")
        assert value is None and err and err.startswith("BLOCKED"), (structured, err)


@pytest.mark.parametrize("prior,expected", [
    (None, BLOCK),
    ("earlier progress", "earlier progress\n\n" + BLOCK),
])
def test_cli_progress_companion_appends_and_lands_on_the_one_row(prior, expected):
    extra = {"outcome_note": "earlier finding"}
    if prior is not None:
        extra["progress_note"] = prior
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-40", **extra))
        res = _cli_update(world, "g-995-40", json.dumps(_pbody()))
        assert res.returncode == 0, res.stderr
        g = _goal_in(world, "g-995-40")
        assert g["status"] == "pending" and g["outcome_note"] == "earlier finding"
        assert g["progress_note"] == expected
        (row,) = _ledger_rows(world, "g-995-40")
        assert row["verdict"] == "promote"
        assert row["evidence"]["progress_note"] == BLOCK
        assert row["evidence"]["outcome_note"] == "earlier finding"
        assert (row["evidence"]["from"], row["evidence"]["to"]) == ("candidate", "pending")


def test_daemon_progress_companion_appends_echoes_the_stored_goal_and_lands_on_the_row():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [
            _goal("g-995-41", outcome_note="earlier finding", progress_note="earlier progress"),
            _goal("g-995-42")])
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-41", _pbody())
            assert code == 200, (code, body)
            # the answer carries the stored goal: this is the read-back a writer
            # uses to tell this daemon from an older one that ignores the key
            assert body["goal"]["progress_note"] == "earlier progress\n\n" + BLOCK
            code, body = _daemon_update(df.port, "g-995-42", _pbody())
            assert code == 200, (code, body)
            assert body["goal"]["progress_note"] == BLOCK
        g1, g2 = _goal_in(world, "g-995-41"), _goal_in(world, "g-995-42")
        assert g1["status"] == g2["status"] == "pending"
        assert g1["outcome_note"] == "earlier finding" and "outcome_note" not in g2
        assert g1["progress_note"] == "earlier progress\n\n" + BLOCK
        (row1,) = _ledger_rows(world, "g-995-41")
        (row2,) = _ledger_rows(world, "g-995-42")
        assert row1["evidence"]["progress_note"] == row2["evidence"]["progress_note"] == BLOCK
        assert row1["evidence"]["outcome_note"] == "earlier finding"
        assert row2["evidence"]["outcome_note"] is None
        assert row1["verdict"] == row2["verdict"] == "promote"


@pytest.mark.parametrize("bad", ["", "   ", 7, ["x"]])
def test_cli_a_malformed_progress_companion_refuses_and_writes_nothing(bad):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-43"))
        res = _cli_update(world, "g-995-43", json.dumps(_pbody(bad)))
        assert res.returncode != 0 and "BLOCKED" in res.stderr, (res.returncode, res.stderr)
        g = _goal_in(world, "g-995-43")
        assert g["status"] == "candidate" and "progress_note" not in g
        assert _ledger_rows(world, "g-995-43") == []


@pytest.mark.parametrize("bad", ["", "   ", 7, ["x"]])
def test_daemon_a_malformed_progress_companion_is_a_400_that_writes_nothing(bad):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-44"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-44", _pbody(bad))
            assert code == 400 and body.get("error") == "invalid_companion", (code, body)
        g = _goal_in(world, "g-995-44")
        assert g["status"] == "candidate" and "progress_note" not in g
        assert _ledger_rows(world, "g-995-44") == []


def test_both_paths_refuse_to_append_onto_a_structured_progress_note():
    """A dict or list in progress_note is a data defect the append will not paper
    over by replacing it (guard-2444). The refusal comes after every gate and
    before the commit, so the status, the field and the ledger are all unchanged."""
    structured = {"k": "v"}
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-45", progress_note=structured))
        res = _cli_update(world, "g-995-45", json.dumps(_pbody()))
        assert res.returncode != 0 and "BLOCKED" in res.stderr, (res.returncode, res.stderr)
        g = _goal_in(world, "g-995-45")
        assert g["status"] == "candidate" and g["progress_note"] == structured
        assert _ledger_rows(world, "g-995-45") == []
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-46", progress_note=structured))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-46", _pbody())
            assert code == 400 and body.get("error") == "invalid_companion", (code, body)
        g = _goal_in(world, "g-995-46")
        assert g["status"] == "candidate" and g["progress_note"] == structured
        assert _ledger_rows(world, "g-995-46") == []


def test_a_progress_companion_on_a_write_owing_no_row_appends_and_writes_no_row():
    """blocked -> pending is no candidate transition: nothing is due on the ledger,
    but the text the writer sent is still appended, not dropped."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-47", status="blocked",
                                              progress_note="earlier progress"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-47", _pbody())
            assert code == 200, (code, body)
        g = _goal_in(world, "g-995-47")
        assert g["status"] == "pending" and g["progress_note"] == "earlier progress\n\n" + BLOCK
        assert _ledger_rows(world, "g-995-47") == []


PROGRESS_MARKERS = {
    "shared validator import": "progress_companion as _ct_progress_companion",
    "validator call": "_ct_progress_companion(",
    "shared append import": "append_progress as _ct_append_progress",
    "append call": "_ct_append_progress(",
    "row evidence": '"progress_note": companion_progress',
}


def test_both_status_update_paths_wire_the_progress_companion_through_the_shared_helpers():
    """guard-742 parity. The policy lives ONCE in gates/candidate_transition.py. The
    append must come after the row evidence is built and before progress is recomputed
    for the commit, so a refusal above it leaves the field as it was."""
    for path, pattern, recompute in (
            (CLI_PATH, r"^def cmd_update_goal\(", "recompute_progress(asp)"),
            (DAEMON_PATH, r"^(async )?def update_goal\(", "_recompute_progress(asp)")):
        body = _func_span(path, pattern)
        missing = [k for k, m in PROGRESS_MARKERS.items() if m not in body]
        assert not missing, f"{path.name} is missing progress-companion wiring {missing}"
        applied = body.index("_ct_append_progress(")
        assert body.index('"progress_note": companion_progress') < applied < body.index(
            recompute, applied), f"{path.name} applies the companion out of order"
    for path in (CLI_PATH, DAEMON_PATH):
        text = path.read_text(encoding="utf-8")
        assert "def progress_companion" not in text and "def append_progress" not in text, (
            f"{path.name} carries its own copy of the companion policy")


# ---------------------------------------------------------------------------
# 9. THE PROMOTER RULE (P5, owner-approved 2026-11-29): a promote names its
#    promoter and its reason
# ---------------------------------------------------------------------------
#
# promote_check() runs inside the lock of both write paths, after the caller
# channel, on a candidate -> pending status write only. Recognised: the groomer
# (its GROOM block, carrying the NECESSITY line unless the goal is HIGH), the
# starvation-failsafe stamp (with a blocker or closing NECESSITY line, a supply
# line citing a parked worker's own park post (), or the intake lane's
# opener, unless the goal is HIGH: ), the
# kill-switch-drain stamp, and the owner (its own context, stamped by the gate,
# or an agent's stamp it proves: an interactive session, or a cite naming an
# owner goal that names the promoted goal).

MEDIUM_GOAL = {"id": "g-995-60", "priority": "MEDIUM"}
HIGH_GOAL = {"id": "g-995-60", "priority": "HIGH"}
PROVEN = lambda goal, cites: True  # noqa: E731 - the caller's owner_proof, satisfied


@pytest.mark.parametrize("goal,evidence,progress,owner,stamped", [
    (MEDIUM_GOAL, {}, BLOCK, False, None),                     # the groomer
    (HIGH_GOAL, {}, HIGH_BLOCK, False, None),                  # a HIGH groom names no class
    (MEDIUM_GOAL, STARVATION, STARVE_NOTE, False, "starvation-failsafe"),
    (MEDIUM_GOAL, STARVATION, "STARVATION worker-census: worker-census, agent: alpha\n"
                              "NECESSITY closing cites asp-995", False, "starvation-failsafe"),
    (MEDIUM_GOAL, STARVATION, "INTAKE candidate-intake: grooming declined, batch 5", False,
     "starvation-failsafe"),                                   # the intake lane's opener
    (HIGH_GOAL, STARVATION, None, False, "starvation-failsafe"),   # a HIGH one names no reason
    (MEDIUM_GOAL, {"promoted_by": "kill-switch-drain"}, None, False, "kill-switch-drain"),
    (MEDIUM_GOAL, OWNER_RELAY, None, False, "owner"),          # an agent proves the owner's ask
    (MEDIUM_GOAL, {}, None, True, "owner"),                    # the owner's own context
    (MEDIUM_GOAL, {"promoted_by": "owner"}, None, True, "owner"),
])
def test_pure_promote_check_admits_each_recognised_promoter(goal, evidence, progress, owner,
                                                            stamped):
    got, err = ct.promote_check(goal, dict(evidence), progress, owner, owner_proof=PROVEN)
    assert err is None, err
    assert got.get("promoted_by") == stamped, got
    rest = {k: v for k, v in got.items() if k != "promoted_by"}
    assert rest == {k: v for k, v in evidence.items() if k != "promoted_by"}, (
        "the rule stamps promoted_by in the owner's own context and nothing else")


@pytest.mark.parametrize("goal,evidence,progress,fragment", [
    (MEDIUM_GOAL, {}, None, "names no recognised promoter"),             # the bare write
    (MEDIUM_GOAL, {}, "a note, not a GROOM block", "names no recognised promoter"),
    (HIGH_GOAL, {}, None, "names no recognised promoter"),               # HIGH names one too
    (MEDIUM_GOAL, {"promoted_by": "product-first"}, None, "not a recognised promoter"),
    (MEDIUM_GOAL, {"promoted_by": "priority-raise"}, None, "priority door"),
    (MEDIUM_GOAL, {}, HIGH_BLOCK, "names no NECESSITY class"),
    (MEDIUM_GOAL, {}, BLOCK.replace("blocker", "nice"), "is not one of"),
    (MEDIUM_GOAL, {}, BLOCK.replace("g-995-99", "g-995-60"), "cites the goal it promotes"),
    (MEDIUM_GOAL, {}, BLOCK.replace("g-995-99", "PR-12"), "not goal, aspiration"),
    (MEDIUM_GOAL, {"promoted_by": "owner"}, None, "proves the owner asked for this goal"),
    (MEDIUM_GOAL, {"promoted_by": "owner", "cites": "g-995-60"}, None,
     "cites the goal it promotes"),
    (MEDIUM_GOAL, {"promoted_by": "owner", "cites": "the chat"}, None, "not goal, aspiration"),
    # : the fail-safe's stamp is not its reason
    (MEDIUM_GOAL, STARVATION, None, "carries no progress_note companion"),
    (MEDIUM_GOAL, STARVATION, "STARVATION fleet-wide: 0 executable < 3",     # the 301 rows
     "names no NECESSITY class"),
    (MEDIUM_GOAL, STARVATION, STARVE_NOTE.replace("blocker", "defect"),     # the groomer's call
     "the fail-safe measures only blocker, closing and supply"),
    (MEDIUM_GOAL, STARVATION, STARVE_NOTE.replace("g-995-99", "g-995-60"),
     "cites the goal it promotes"),
    (MEDIUM_GOAL, STARVATION, STARVE_NOTE.replace("g-995-99", "PR-12"), "not goal, aspiration"),
    (MEDIUM_GOAL, STARVATION, "STARVATION fleet-wide: 0 executable < 3\n"   # opener, not a mention
                              "INTAKE candidate-intake: grooming declined", "names no NECESSITY"),
])
def test_pure_promote_check_refuses_every_other_promote(goal, evidence, progress, fragment):
    got, err = ct.promote_check(goal, dict(evidence), progress, False)
    assert got is None and err and err.startswith("BLOCKED") and fragment in err, err
    assert ct.PROMOTE_RULE in err, "a refusal names the rule"


def test_a_refused_promote_prints_both_sanctioned_promotes():
    _got, err = ct.promote_check(MEDIUM_GOAL, {}, None, False)
    assert ("bash core/scripts/groom-verdict.sh --goal g-995-60 --verdict promote "
            "--necessity") in err, err
    assert all(cls in err for cls in ct.NECESSITY_CLASSES), err
    assert '"promoted_by": "owner"' in err and '"cites"' in err, err


@pytest.mark.parametrize("proof", [None, lambda goal, cites: False, lambda goal, cites: 1 / 0])
def test_pure_an_agents_owner_stamp_without_a_proof_is_refused(proof):
    got, err = ct.promote_check(MEDIUM_GOAL, dict(OWNER_RELAY), None, False, owner_proof=proof)
    assert got is None and err.startswith("BLOCKED") and "proves the owner asked" in err, err
    assert "A board post proves nothing" in err and ct.PROMOTE_RULE in err, err


def test_pure_the_owner_proof_sees_the_goal_and_its_cites_and_the_owners_context_needs_none():
    seen = []
    got, err = ct.promote_check(MEDIUM_GOAL, dict(OWNER_RELAY), None, False,
                                owner_proof=lambda goal, cites: seen.append((goal["id"], cites)) or True)
    assert err is None and got["promoted_by"] == "owner", err
    assert seen == [("g-995-60", OWNER_RELAY["cites"])], seen
    got, err = ct.promote_check(MEDIUM_GOAL, {"promoted_by": "owner"}, None, True,
                                owner_proof=lambda goal, cites: 1 / 0)
    assert err is None and got["promoted_by"] == "owner", err


@pytest.mark.parametrize("status,evidence,fragment", [
    ("skipped", {"cites": "g-1-2"}, "rides only a promote"),
    ("superseded", {"cites": "g-1-2"}, "rides only a promote"),
    ("pending", {"cites": ["g-1-2"]}, "comma-separated string"),
    ("pending", {"cites": "  "}, "comma-separated string"),
    ("pending", {"cites": 7}, "comma-separated string"),
])
def test_pure_channel_takes_cites_on_a_promote_only_and_as_one_string(status, evidence,
                                                                      fragment):
    got_verdict, got_evidence, err = ct.caller_channel(status, evidence)
    assert err and err.startswith("BLOCKED") and fragment in err, err
    assert (got_verdict, got_evidence) == (None, {})
    # one wording for both transports (guard-1189)
    assert not any(w in err for w in ("--", "header", "HTTP", "flag")), err


def test_pure_channel_carries_a_promotes_cites():
    assert ct.caller_channel("pending", OWNER_RELAY) == (None, OWNER_RELAY, None)
    assert ct.caller_channel("pending", {"cites": " g-1-2 "}) == (None, {"cites": "g-1-2"}, None)


def test_the_gates_vocabulary_is_the_groomers():
    """The gate carries COPIES of groom.py's NECESSITY_CLASSES and CITE_RE (the
    daemon imports the gate and must not import the groomer's script), and it reads
    the block groom.py writes. A drift on either side would refuse every grooming
    promote, so the copies are pinned and the block is built by groom.py's own
    functions."""
    import groom
    assert groom.NECESSITY_CLASSES == ct.NECESSITY_CLASSES
    assert groom.CITE_RE.pattern == ct.CITE_RE.pattern
    goal = {"id": "g-995-61", "priority": "MEDIUM", "status": "candidate"}
    asps = [{"id": "asp-995", "status": "active",
             "goals": [{"id": "g-995-62", "status": "pending", "priority": "HIGH",
                        "blocked_by": ["g-995-61"]}, goal]}]
    line = groom.check_necessity(goal, "blocker", "g-995-62", asps)
    block = groom.note_block("promote", "alpha", "2026-11-29T18:00:00", f"{line}. why now")
    assert ct.promote_check(goal, {}, block, False) == ({}, None), block
    high = dict(goal, priority="HIGH")
    assert groom.check_necessity(high, None, None, asps) is None
    block = groom.note_block("promote", "alpha", "2026-11-29T18:00:00", "why now")
    assert ct.promote_check(high, {}, block, False) == ({}, None), block


def test_every_necessity_class_the_groomer_names_passes_the_gate():
    """alpha-1435 (2026-12-09): groom.py gained the supply class (b512b5f95e) and the gate's copy did
    not, so the daemon refused every supply promote. Every class the groomer can write must pass."""
    import groom
    goal = {"id": "g-995-61", "priority": "MEDIUM", "status": "candidate"}
    for name in groom.NECESSITY_CLASSES:
        block = groom.note_block("promote", "alpha", "2026-12-09T21:00:00",
                                 f"NECESSITY {name} cites g-995-62. why now")
        assert ct.promote_check(goal, {}, block, False) == ({}, None), (name, block)


def test_every_production_promoter_stamp_is_recognised():
    """A stamp outside STATUS_PROMOTERS is refused, so a renamed stamp would stop
    the fail-safe and the kill switch. Each writer's own constant is read."""
    import groom
    assert groom.STARVATION_PROMOTER in ct.STATUS_PROMOTERS
    assert groom.DRAIN_PROMOTER in ct.STATUS_PROMOTERS
    text = (CORE_SCRIPTS / "precheck-eval.py").read_text(encoding="utf-8")
    found = re.search(r'^STARVATION_PROMOTED_BY = "([^"]+)"', text, re.M)
    assert found and found.group(1) in ct.STATUS_PROMOTERS, found
    assert ct.PRIORITY_PROMOTER not in ct.STATUS_PROMOTERS


def test_the_fail_safes_reason_classes_are_the_ones_the_gate_admits():
    """: precheck-eval.py writes the reason line and promote_check reads
    it. Every class the writer can name must pass, and the gate admits no class the
    writer cannot measure (a starvation promote skips the groomer's cap)."""
    text = (CORE_SCRIPTS / "precheck-eval.py").read_text(encoding="utf-8")
    written = set(re.findall(r'"NECESSITY ([a-z]+) cites', text)) | set(
        re.findall(r'f"NECESSITY ([a-z]+) cites', text))
    assert written == set(ct.STARVATION_CLASSES), written
    assert set(ct.STARVATION_CLASSES) <= set(ct.NECESSITY_CLASSES)


def _park_post_id(agent="alpha", hours_ago=1.0):
    """A board message id stamped `hours_ago` before now (naive UTC), as a park post's is."""
    import datetime as _dt
    at = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) - _dt.timedelta(hours=hours_ago)
    return f"msg-{at:%Y%m%d-%H%M%S}-{agent}-001"


SUPPLY_LEAD = "STARVATION worker-census: worker-census, agent: alpha\n"
TAKEABLE = {"id": "g-995-60", "priority": "MEDIUM", "intended_agent": "either",
            "executable_by_role": "worker"}


@pytest.mark.parametrize("goal", [
    TAKEABLE,
    dict(TAKEABLE, intended_agent="alpha"),      # routed to the parked agent itself
    dict(TAKEABLE, intended_agent=""),
    MEDIUM_GOAL,                                  # no routing fields at all
])
def test_pure_a_parked_workers_supply_promote_citing_its_own_park_post_is_admitted(goal):
    """ (owner 2026-12-18): a parked worker with no reasoned candidate
    pulls one, citing its own park post."""
    note = f"{SUPPLY_LEAD}NECESSITY supply cites {_park_post_id()}"
    got, err = ct.promote_check(goal, dict(STARVATION), note, False)
    assert err is None, err
    assert got == {"promoted_by": "starvation-failsafe"}, got


@pytest.mark.parametrize("goal,cites,fragment", [
    (TAKEABLE, _park_post_id(hours_ago=7), "cites no board message from the last 6 h"),
    (TAKEABLE, _park_post_id(hours_ago=-1), "cites no board message from the last 6 h"),
    (TAKEABLE, "g-995-99", "cites no board message from the last 6 h"),   # no park post
    (dict(TAKEABLE, executable_by_role="reducer"), _park_post_id(), "only the reducer may"),
    (dict(TAKEABLE, intended_agent="bravo"), _park_post_id(), "routed to bravo, and no cited"),
])
def test_pure_a_supply_promote_without_its_workers_fresh_park_post_is_refused(goal, cites,
                                                                             fragment):
    note = f"{SUPPLY_LEAD}NECESSITY supply cites {cites}"
    got, err = ct.promote_check(goal, dict(STARVATION), note, False)
    assert got is None and err and err.startswith("BLOCKED") and fragment in err, err
    assert "NECESSITY supply cites <its park post from the last 6 h>" in err, err


def test_the_gates_supply_window_is_the_groomers():
    """The gate's supply test is a COPY of groom.py check_necessity's (the daemon does
    not import the groomer's script): the window and the id shape are pinned equal."""
    import groom
    assert groom.SUPPLY_PARK_MAX_AGE_HOURS == ct.SUPPLY_PARK_MAX_AGE_HOURS
    assert groom._MSG_AT_RE.pattern == ct._MSG_AT_RE.pattern


def test_cli_a_promote_that_names_no_promoter_is_refused_and_writes_nothing():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-63"))
        res = _cli_update(world, "g-995-63", "pending")
        assert res.returncode != 0 and "names no recognised promoter" in res.stderr, (
            res.returncode, res.stderr)
        assert "groom-verdict.sh --goal g-995-63" in res.stderr, res.stderr
        assert _goal_in(world, "g-995-63")["status"] == "candidate"
        assert _ledger_rows(world, "g-995-63") == []


def test_cli_the_owners_own_context_is_stamped_owner():
    """A world write with no agent behind it is the owner's (the predicate intake
    reads, origin_signal.world_user_context): it lands, and its row names the owner."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-64"))
        res = _cli_update(world, "g-995-64", "pending", agent=None)
        assert res.returncode == 0, res.stderr
        (row,) = _ledger_rows(world, "g-995-64")
        assert row["verdict"] == "promote" and row["evidence"]["promoted_by"] == "owner", row


def test_daemon_a_promote_that_names_no_promoter_is_a_400_that_writes_nothing():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-995-65"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-65", "pending")
            assert code == 400 and body.get("error") == "candidate_promote_refused", (code, body)
            assert "groom-verdict.sh --goal g-995-65" in str(body.get("detail", "")), body
        assert _goal_in(world, "g-995-65")["status"] == "candidate"
        assert _ledger_rows(world, "g-995-65") == []


def test_daemon_the_owners_context_is_stamped_and_an_agents_owner_stamp_is_proven():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-995-66"), _goal("g-995-67"),
                                         _goal("g-995-68"), _goal("g-995-69"),
                                         _goal("g-995-70"), _owner_ask("g-995-68")])
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, "g-995-66", "pending", agent=None)
            assert code == 200, (code, body)
            code, body = _daemon_update(df.port, "g-995-67",
                                        _body("pending", {"promoted_by": "owner"}))
            assert code == 400 and body.get("error") == "candidate_promote_refused", (code, body)
            assert "proves the owner asked" in str(body.get("detail", "")), body
            code, body = _daemon_update(df.port, "g-995-68", _body("pending", OWNER_RELAY))
            assert code == 200, (code, body)
            # the owner's ask names , so it proves nothing about 
            code, body = _daemon_update(df.port, "g-995-69", _body("pending", OWNER_RELAY))
            assert code == 400 and body.get("error") == "candidate_promote_refused", (code, body)
            # from the owner's interactive session the stamp needs no cite
            _bind_session(df.project_root, MY_SID, "assistant")
            code, body = _daemon_update(df.port, "g-995-70",
                                        _body("pending", {"promoted_by": "owner"}),
                                        headers={"X-Mind-Sid": MY_SID})
            assert code == 200, (code, body)
        (own,) = _ledger_rows(world, "g-995-66")
        assert own["evidence"]["promoted_by"] == "owner", own
        for refused in ("g-995-67", "g-995-69"):
            assert _goal_in(world, refused)["status"] == "candidate", refused
            assert _ledger_rows(world, refused) == [], refused
        (relay,) = _ledger_rows(world, "g-995-68")
        assert relay["evidence"]["promoted_by"] == "owner"
        assert relay["evidence"]["cites"] == OWNER_RELAY["cites"]
        (chat,) = _ledger_rows(world, "g-995-70")
        assert chat["evidence"]["promoted_by"] == "owner", chat


PROMOTE_MARKERS = {
    "rule import": "promote_check as _ct_promote_check",
    "rule call": "_ct_promote_check(",
    "owner predicate import": "world_user_context as _ct_owner_context",
    "promote-only guard": 'if value == "pending":',
    "owner proof": "owner_proof=",
}


def test_both_status_update_paths_run_the_promoter_rule_after_the_channel():
    """guard-742 parity for P5: the rule lives once, in gates/candidate_transition.py,
    and each write path calls it in its ledger branch, after the channel validator
    and before the row is due."""
    for path, pattern in ((CLI_PATH, r"^def cmd_update_goal\("),
                          (DAEMON_PATH, r"^(async )?def update_goal\(")):
        body = _func_span(path, pattern)
        missing = [k for k, m in PROMOTE_MARKERS.items() if m not in body]
        assert not missing, f"{path.name} is missing promoter-rule wiring {missing}"
        assert (body.index("_ct_channel(") < body.index("_ct_promote_check(")
                < body.index("_ct_row_due = {")), (
            f"{path.name} runs the promoter rule outside its ledger branch")
    for path in (CLI_PATH, DAEMON_PATH):
        text = path.read_text(encoding="utf-8")
        assert "STATUS_PROMOTERS" not in text and "NECESSITY_CLASSES" not in text, (
            f"{path.name} carries its own copy of the promoter rule")


# ---------------------------------------------------------------------------
# The untouched-parity pin (the goal names it explicitly)
# ---------------------------------------------------------------------------

def test_terminal_goal_states_parity_untouched():
    """The goal requires test_terminal_goal_states_parity.py to remain
    UNTOUCHED: B1c is a status-UPDATE-path gate and must not re-shape the
    terminal-set SSOT parity tests. This pin fails (loudly, here) if that
    file starts importing the candidate gate — i.e. if someone widens B1c
    into the terminal-set machinery instead of filing a new goal for it."""
    parity = (SCRIPT_DIR / "test_terminal_goal_states_parity.py")
    text = parity.read_text(encoding="utf-8")
    assert "candidate_transition" not in text, (
        "test_terminal_goal_states_parity.py now references the candidate "
        "gate — B1c is the status-update path, not the terminal-set SSOT; "
        "if that coupling is deliberate, it is a new goal, not this one.")
    assert "candidate-grooming" not in text
