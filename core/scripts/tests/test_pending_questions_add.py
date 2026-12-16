"""test_pending_questions_add.py — pending-questions-add.sh files a GOAL ( u1).

The script used to append to agents/<agent>/session/pending-questions.yaml, a
per-box, per-agent store: a question filed on box A was invisible on box B, and
every question lived on a second track beside the goal queue. The owner's
ruling (2026-10-23): "all pending questions should be goals ... there should
only be one way of doing things, and that should be through the goal route."
The CLI is unchanged; the target is now the shared world goal store.

Pinned here:
  1. The goal is a user-participant goal: participants include user, a valid
     user_leg_scope, a structured human_blocked defer (so the selector skips
     it), and origin_signal pending_question:<id> -- a REGISTERED prefix, and
     the identity key the duplicate refusal and the per-box migration rely on.
  2. Every key the writer emits is already a KNOWN goal field, so no allowlist
     edit is needed (rb-7780: an unknown-field allowlist wedges writes).
  3. The old flags map into the goal. The aspiration comes from --aspiration,
     then the goal in flight, then a goal named in --context, else exit 2.
  4. A duplicate id is refused before anything is filed; a refused filing is
     exit 3 (duplicate-shaped refusals: exit 2); a failed duplicate READ is
     fail-open.
  5. Nothing is written to pending-questions.yaml.
  6. The REAL add-goal endpoint accepts the body with NO gate override. (The
     sibling test_add_goal_filed_by_agent_stamp.py sends override-all, which
     proves nothing about the gates.)
  7. A decision already acted on is refused with exit 4 and nothing is filed:
     it belongs on the decisions board (owner, 2026-11-17: "a user should not
     be in the loop unless absolutely necessary"). The legacy migration is exempt.

The script resolves its siblings from its own directory, so groups 1-5 copy it
beside stub aspirations-add-goal.sh / aspirations-query.sh (no daemon, no
store). Group 6 posts the body the writer produced to an in-process daemon.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, CORE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

ADD_SCRIPT = CORE_SCRIPTS / "pending-questions-add.sh"
BASH = shutil.which("bash") or "bash"

_STUB_ADD = r"""#!/usr/bin/env bash
d="$(dirname "$0")"
printf '%s\n' "$@" > "$d/add-goal.argv"
cat > "$d/add-goal.stdin"
if [ -n "${STUB_ADD_FAIL:-}" ]; then echo "${STUB_ADD_FAIL}" >&2; exit 1; fi
if [ -n "${STUB_ADD_NOID:-}" ]; then exit 0; fi
printf '{"id": "g-100-77", "goal_id": "g-100-77"}\n'
"""

_STUB_QUERY = r"""#!/usr/bin/env bash
d="$(dirname "$0")"
printf '%s\n' "$@" > "$d/query.argv"
if [ -n "${STUB_QUERY_FAIL:-}" ]; then echo "daemon down" >&2; exit 1; fi
if [ -n "${STUB_QUERY_HIT:-}" ]; then
    printf '[{"goal_id": "g-100-05", "status": "completed"}]\n'
else
    printf '[]\n'
fi
"""

BASE = ["--id", "pq-x", "--question", "Rename L1 'system' to 'infrastructure'?",
        "--default-action", "no-change"]


class Sandbox:
    """The script copied beside stub add-goal / query scripts, run from a temp cwd."""

    def __init__(self, root: Path):
        self.dir = root / "scripts"
        self.dir.mkdir()
        self.project = root / "project"
        self.project.mkdir()
        shutil.copy(ADD_SCRIPT, self.dir / "pending-questions-add.sh")
        (self.dir / "aspirations-add-goal.sh").write_text(
            _STUB_ADD, encoding="utf-8", newline="\n")
        (self.dir / "aspirations-query.sh").write_text(
            _STUB_QUERY, encoding="utf-8", newline="\n")

    def run(self, *args, env=None, drop=()):
        e = {k: v for k, v in os.environ.items()
             if k not in ("MIND_AGENT", "MIND_GOAL_ID", "PY_CMD", "PENDING_QUESTIONS_ADD_MIGRATION")
             and not k.startswith("STUB_")}
        e.update({"MIND_AGENT": "echo", "MIND_GOAL_ID": "g-100-01",
                  "PY_CMD": Path(sys.executable).as_posix()})
        e.update(env or {})
        for k in drop:
            e.pop(k, None)
        return subprocess.run(
            [BASH, (self.dir / "pending-questions-add.sh").as_posix(), *args],
            env=e, cwd=str(self.project), capture_output=True, text=True,
            timeout=60, stdin=subprocess.DEVNULL)

    def filed(self) -> bool:
        return (self.dir / "add-goal.stdin").exists()

    def body(self) -> dict:
        return json.loads((self.dir / "add-goal.stdin").read_text(encoding="utf-8"))

    def add_argv(self) -> list[str]:
        return (self.dir / "add-goal.argv").read_text(encoding="utf-8").split()


@pytest.fixture
def sb(tmp_path):
    return Sandbox(tmp_path)


# --- 1. The goal that is filed ------------------------------------------------

def test_files_a_user_participant_goal_under_the_in_flight_aspiration(sb):
    from aspirations import VALID_USER_LEG_SCOPES
    from gates.defer_classifier import STRUCTURED_DEFER_PREFIXES
    from gates.origin_signal import ALLOWED_PREFIXES

    r = sb.run(*BASE)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "pending-questions-add: filed g-100-77 (asp-100) for pq-x"
    assert sb.add_argv() == ["--source", "world", "asp-100"]

    g = sb.body()
    assert "user" in g["participants"] and "agent" in g["participants"]
    assert g["user_leg_scope"] in VALID_USER_LEG_SCOPES
    assert g["origin_signal"] == "pending_question:pq-x"
    assert "pending_question:" in ALLOWED_PREFIXES, "the writer's origin prefix must stay registered"
    assert g["defer_reason"].lower().startswith(
        tuple(p.lower() for p in STRUCTURED_DEFER_PREFIXES))
    assert g["defer_reason"].startswith("human_blocked:")
    assert g["priority"] == "MEDIUM" and g["category"] == "coordination"
    assert g["title"].startswith("Question: ")
    # The goal must stand alone for an executor who never saw the conversation.
    assert "Rename L1 'system' to 'infrastructure'?" in g["description"]
    assert "no-change" in g["description"]
    assert "pq-x" in g["description"]
    assert g["verification"]["outcomes"] and g["verification"]["checks"] == []


def test_every_emitted_key_is_already_a_known_goal_field(sb):
    from _goal_fields import is_known

    assert sb.run(*BASE).returncode == 0
    unknown = [k for k in sb.body() if not is_known(k)]
    assert unknown == [], f"new goal fields need a registry entry first (rb-7780): {unknown}"


# --- 2. The old flags map into the goal ----------------------------------------

def test_old_flags_map_into_the_goal(sb):
    r = sb.run(*BASE, "--priority", "high", "--type", "taxonomy",
               "--context", "raised by the fresh-eyes ritual")
    assert r.returncode == 0, r.stderr
    g = sb.body()
    assert g["priority"] == "HIGH"
    assert g["category"] == "taxonomy"
    assert "raised by the fresh-eyes ritual" in g["description"]


def test_long_question_is_truncated_in_the_title_only(sb):
    q = "Should the fleet " + "really " * 40 + "do this?"
    r = sb.run("--id", "pq-long", "--question", q, "--default-action", "no-change")
    assert r.returncode == 0, r.stderr
    g = sb.body()
    assert len(g["title"]) <= len("Question: ") + 110
    assert q in g["description"]


# --- 3. Where the goal is filed -------------------------------------------------

def test_aspiration_flag_beats_the_goal_in_flight(sb):
    assert sb.run(*BASE, "--aspiration", "asp-7").returncode == 0
    assert sb.add_argv()[-1] == "asp-7"


def test_aspiration_falls_back_to_a_goal_named_in_context(sb):
    r = sb.run(*BASE, "--context", "see g-376-275 for the evidence", drop=("MIND_GOAL_ID",))
    assert r.returncode == 0, r.stderr
    assert sb.add_argv()[-1] == "asp-376"


def test_no_aspiration_is_refused_and_nothing_is_filed(sb):
    r = sb.run(*BASE, drop=("MIND_GOAL_ID",))
    assert r.returncode == 2
    assert "--aspiration" in r.stderr
    assert not sb.filed()


def test_malformed_aspiration_is_refused(sb):
    r = sb.run(*BASE, "--aspiration", "115")
    assert r.returncode == 2 and not sb.filed()


# --- 4. Refusals and exit codes --------------------------------------------------

@pytest.mark.parametrize("args,drop", [
    (["--id", "pq-x", "--default-action", "d"], ()),                          # no --question
    (["--question", "q", "--default-action", "d"], ()),                       # no --id
    (["--id", "pq-x", "--question", "q"], ()),                                # no --default-action
    (BASE + ["--priority", "urgent"], ()),                                    # bad priority
    (["--id", "has space", "--question", "q", "--default-action", "d"], ()),  # bad id
    (BASE + ["--no-such-flag", "x"], ()),                                     # unknown flag
    (BASE, ("MIND_AGENT",)),                                                 # no agent binding
])
def test_input_errors_exit_2_and_file_nothing(sb, args, drop):
    r = sb.run(*args, drop=drop)
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert not sb.filed()


def test_duplicate_origin_is_refused_before_filing(sb):
    r = sb.run(*BASE, env={"STUB_QUERY_HIT": "1"})
    assert r.returncode == 2
    assert "duplicate" in r.stderr.lower() and "g-100-05" in r.stderr
    assert not sb.filed()
    q = (sb.dir / "query.argv").read_text(encoding="utf-8").split()
    assert q == ["--goal-field", "origin_signal", "pending_question:pq-x"]


def test_failed_duplicate_read_is_fail_open(sb):
    r = sb.run(*BASE, env={"STUB_QUERY_FAIL": "1"})
    assert r.returncode == 0, r.stderr
    assert sb.filed()


def test_a_refused_filing_is_exit_3_with_the_reason_on_stderr(sb):
    r = sb.run(*BASE, env={"STUB_ADD_FAIL": "origin-signal gate: refused"})
    assert r.returncode == 3
    assert "origin-signal gate: refused" in r.stderr


def test_a_duplicate_shaped_refusal_is_exit_2(sb):
    r = sb.run(*BASE, env={"STUB_ADD_FAIL": "goal_duplication_blocked: exact-title duplicate"})
    assert r.returncode == 2
    assert "duplicate" in r.stderr.lower()


def test_exit_0_without_a_goal_id_is_not_reported_as_filed(sb):
    r = sb.run(*BASE, env={"STUB_ADD_NOID": "1"})
    assert r.returncode == 3
    assert "filed" not in r.stdout


# --- 4b. A decision already acted on is refused --------------------------------------

@pytest.mark.parametrize("question,default", [
    ("Rename L1 'system'?", "Already executed: renamed it"),
    ("Rename L1 'system'?", "  EXECUTED: renamed it"),
    ("I renamed L1 'system' because X; override if you disagree", "no-change"),
])
def test_a_decision_already_acted_on_is_refused_with_exit_4(sb, question, default):
    r = sb.run("--id", "pq-x", "--question", question, "--default-action", default)
    assert r.returncode == 4, (r.returncode, r.stderr)
    assert "--channel decisions" in r.stderr
    assert not sb.filed()


def test_a_near_miss_default_is_still_filed(sb):
    # "Executes" is not "Executed": the refusal matches the two prescribed phrasings, not a stem.
    r = sb.run("--id", "pq-x", "--question", "Run the sweep nightly?",
               "--default-action", "Executes nightly unless the owner objects")
    assert r.returncode == 0, r.stderr
    assert sb.filed()


def test_the_legacy_migration_is_exempt_from_the_refusal(sb):
    r = sb.run("--id", "pq-x", "--question", "q", "--default-action", "Already executed: x",
               env={"PENDING_QUESTIONS_ADD_MIGRATION": "1"})
    assert r.returncode == 0, r.stderr
    assert sb.filed()


# --- 5. Nothing is written to pending-questions.yaml ------------------------------

def test_never_touches_pending_questions_yaml(sb):
    yaml_path = sb.project / "agents" / "echo" / "session" / "pending-questions.yaml"
    yaml_path.parent.mkdir(parents=True)
    yaml_path.write_bytes(b"- id: pq-old\n  question: q\n  status: pending\n")
    before = hashlib.sha256(yaml_path.read_bytes()).hexdigest()
    assert sb.run(*BASE).returncode == 0
    assert hashlib.sha256(yaml_path.read_bytes()).hexdigest() == before
    src = ADD_SCRIPT.read_text(encoding="utf-8")
    for needle in ("import yaml", "safe_dump", "PQ_FILE", "agent_dir"):
        assert needle not in src, f"the writer must not know the YAML store: {needle!r}"


# --- 6. The real endpoint accepts the body, with no override ----------------------

def _make_world(tmp: Path) -> Path:
    """Temp world with asp-100 holding one seed goal (mirrors the sibling add-goal tests)."""
    world = tmp / "world"
    world.mkdir()
    seed = {
        "id": "g-100-01", "title": "Seed goal", "description": "Pre-existing goal",
        "status": "pending", "priority": "MEDIUM", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
    }
    asp = {
        "id": "asp-100", "title": "pending-questions-add endpoint acceptance",
        "motivation": "Prove the real add-goal gates accept the writer's body",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-05-01T00:00:00", "goals": [seed],
    }
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    agent_dir = tmp / "alpha"
    agent_dir.mkdir()
    (agent_dir / "session").mkdir()
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _post(port: int, body: dict, agent: str = "alpha") -> tuple[int, str]:
    """POST the body the way aspirations-add-goal.sh does -- and send NO override header."""
    url = f"http://127.0.0.1:{port}/v1/aspirations/add-goal?asp_id=asp-100&source=world"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _find_goal(world: Path, goal_id: str) -> dict | None:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == goal_id:
                    return g
    return None


def test_real_endpoint_accepts_the_body_without_any_override(sb, tmp_path, monkeypatch):
    from _daemon_fixture import DaemonFixture

    monkeypatch.setenv("MIND_API_TOKEN", "")  # the in-process daemon reads this per request
    assert sb.run(*BASE, "--priority", "HIGH", "--type", "taxonomy",
                  "--context", "evidence in g-100-09").returncode == 0
    body = sb.body()

    tmp = tmp_path / "ep"
    tmp.mkdir()
    world = _make_world(tmp)
    # The duplication gate reads every agent queue under the agents root. Unset, that root is the
    # checkout's own tracked agents/, and a goal there can overlap this body:  did on
    # 2026-12-16, and the gate refused the filing with 400.
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(tmp / "no-agent-queues"))
    with DaemonFixture(world) as df:
        status, out = _post(df.port, body)
        assert status == 200, f"the real add-goal gates refused the writer's body: {status} {out[:600]}"
        resp = json.loads(out)
        stored = _find_goal(world, resp["goal_id"])
        assert stored is not None, f"filed goal not on disk: {out[:300]}"
        assert stored["status"] == "pending"
        assert stored["participants"] == ["agent", "user"]
        assert stored["origin_signal"] == "pending_question:pq-x"
        assert stored["user_leg_scope"] == "architecture-decision"
        assert stored["defer_reason"].startswith("human_blocked:")
        assert stored["priority"] == "HIGH" and stored["category"] == "taxonomy"

        # An identical re-send inside the replay window gets the first goal back and files nothing
        # (test_add_goal_idempotent_replay.py), so the duplicate gate is only reached once that memory
        # is gone: forget it, as that test's own fixture does.
        from mind_api.src.endpoints import aspirations_write as aw
        aw._add_goal_replay.clear()

        # The same question filed again is refused by the duplicate gate.
        status2, out2 = _post(df.port, body)
        assert status2 == 400 and "goal_duplication_blocked" in out2, (status2, out2[:300])


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))
