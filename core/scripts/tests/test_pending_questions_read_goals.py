"""test_pending_questions_read_goals.py — the reader returns question GOALS ( u2a).

pending-questions-add.sh now files a goal instead of writing the YAML, so a
question lives in the shared goal store. pending-questions-read.sh is the one
read entry point its consumers route through; it must hand back the question
goals in the legacy entry shape, merged with whatever YAML entries are still
unconverted. The YAML flatten itself stays covered by test_pending_questions_read.py.

Every goal fixture here is built by running the REAL pending-questions-add.sh
(stub add-goal, so no daemon) and wrapping the body it emitted in a goal record.
The reader parses the writer's description labels, and those two files are a
lock-step pair: a label edited on one side fails this suite instead of silently
turning every question into an empty string.

The reader is copied beside a stub _paths.sh (agents root in the sandbox) and a
stub aspirations-query.sh that serves goals.json, so nothing touches the live
agents root or the live goal store. PQ_READ_UNDER_TEST points the suite at a
scratch copy of the reader; mutation controls run that way so the shipped
script is never edited.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import subprocess
import yaml

from _bash_helpers import BASH  # : bare "bash" hits the System32 WSL launcher outside pytest
from test_pending_questions_add import Sandbox as AddSandbox

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
READ_SCRIPT = Path(os.environ.get("PQ_READ_UNDER_TEST")
                   or CORE_SCRIPTS / "pending-questions-read.sh")

GOAL_MODULE = Path(os.environ.get("PQ_GOAL_UNDER_TEST")
                   or CORE_SCRIPTS / "_pending_question_goal.py")

_STUB_PATHS = r"""
agents_root() { printf '%s' "$STUB_AGENTS_ROOT"; }
agent_dir() { printf '%s/%s' "$STUB_AGENTS_ROOT" "$1"; }
"""

_STUB_QUERY = r"""#!/usr/bin/env bash
d="$(dirname "$0")"
printf '%s\n' "$@" > "$d/query.argv"
echo x >> "$d/query.calls"
if [ -n "${STUB_QUERY_FAIL:-}" ]; then echo "daemon down" >&2; exit 1; fi
cat "$d/goals.json"
"""

MARKER = "filed through pending-questions-add.sh"


class Reader:
    """The reader copied beside stub _paths.sh / aspirations-query.sh."""

    def __init__(self, root: Path):
        self.dir = root / "scripts"
        self.dir.mkdir(parents=True)
        self.agents = root / "agents"
        self.agents.mkdir(parents=True)
        shutil.copy(READ_SCRIPT, self.dir / "pending-questions-read.sh")
        shutil.copy(GOAL_MODULE, self.dir / "_pending_question_goal.py")
        (self.dir / "_paths.sh").write_text(_STUB_PATHS, encoding="utf-8", newline="\n")
        (self.dir / "aspirations-query.sh").write_text(_STUB_QUERY, encoding="utf-8", newline="\n")
        self.set_goals([])

    def set_goals(self, rows) -> None:
        self.set_goals_raw(json.dumps(rows))

    def set_goals_raw(self, text: str) -> None:
        (self.dir / "goals.json").write_text(text, encoding="utf-8", newline="\n")

    def legacy(self, agent: str, entries) -> Path:
        p = self.agents / agent / "session" / "pending-questions.yaml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(entries, sort_keys=False), encoding="utf-8")
        return p

    def run(self, *args, agent="echo", env=None):
        # PYTHONPATH is dropped too: the sandbox copy of a module must be the only one
        # the script can import, or a shell that puts core/scripts on the path hides a
        # missing one (test_a_missing_goal_module_...).
        e = {k: v for k, v in os.environ.items()
             if not k.startswith("MIND_") and not k.startswith("STUB_") and k != "PYTHONPATH"}
        e.update({"PY_CMD": Path(sys.executable).as_posix(),
                  "STUB_AGENTS_ROOT": self.agents.as_posix()})
        if agent:
            e["MIND_AGENT"] = agent
        e.update(env or {})
        r = subprocess.run(
            [BASH, (self.dir / "pending-questions-read.sh").as_posix(), *args],
            env=e, capture_output=True, text=True, timeout=60,
            stdin=subprocess.DEVNULL)
        parsed = None
        if r.stdout.strip():
            parsed = json.loads(r.stdout.strip().splitlines()[-1])
        return r.returncode, parsed, r.stderr

    def queried(self) -> bool:
        return (self.dir / "query.calls").exists()

    def query_argv(self) -> list:
        return (self.dir / "query.argv").read_text(encoding="utf-8").splitlines()


@pytest.fixture()
def rd(tmp_path):
    return Reader(tmp_path / "reader")


@pytest.fixture(scope="module")
def writer(tmp_path_factory):
    return AddSandbox(tmp_path_factory.mktemp("writer"))


def filed_body(writer, qid, question="Rename L1 'system' to 'infrastructure'?",
               default="no-change", context=None, in_flight=True):
    """Run the REAL add script and return the goal body it emitted."""
    args = ["--id", qid, "--question", question, "--default-action", default]
    if context:
        args += ["--context", context]
    if not in_flight:
        args += ["--aspiration", "asp-100"]
    r = writer.run(*args, drop=() if in_flight else ("MIND_GOAL_ID",))
    assert r.returncode == 0, r.stderr
    return writer.body()


def record(body, gid, status="pending", agent="echo", created="2026-10-24T10:00:00", **extra):
    g = dict(body)
    g.update({"goal_id": gid, "status": status, "created_at": created,
              "filed_by_agent": agent})
    g.update(extra)
    return g


def ids(entries):
    return [e["id"] for e in entries]


# --- 1. the round trip: writer -> reader -------------------------------------

def test_writer_body_round_trips_into_the_legacy_shape(rd, writer):
    body = filed_body(writer, "pq-rt", question="Rename L1 'system'?",
                      default="keep the old name", context="seen in g-100-09 review")
    rd.set_goals([record(body, "g-100-42")])
    rc, out, err = rd.run()
    assert rc == 0, err
    assert len(out) == 1
    e = out[0]
    assert e["id"] == "pq-rt"
    assert e["question"] == "Rename L1 'system'?"
    assert e["default_action"] == "keep the old name"
    assert e["context"] == "seen in g-100-09 review"
    assert e["source_goal"] == "g-100-01"          # the goal in flight when it was raised
    assert e["status"] == "pending"
    assert e["carrier_goal"] == "g-100-42"
    assert e["priority"] == "MEDIUM"
    assert e["type"] == "coordination"
    assert e["created"] == "2026-10-24T10:00:00"
    assert e["agent"] == "echo"


def test_optional_keys_are_absent_not_empty(rd, writer):
    body = filed_body(writer, "pq-bare", in_flight=False)
    rd.set_goals([record(body, "g-100-43")])
    _, out, _ = rd.run()
    assert "context" not in out[0] and "source_goal" not in out[0]
    assert "answer" not in out[0] and "resolved_at" not in out[0]


def test_multi_paragraph_question_stays_whole(rd, writer):
    q = "First paragraph of the ask.\n\nSecond paragraph with the options."
    body = filed_body(writer, "pq-long", question=q, context="ctx")
    rd.set_goals([record(body, "g-100-44")])
    _, out, _ = rd.run()
    assert out[0]["question"] == q
    assert out[0]["context"] == "ctx"


def test_question_falls_back_to_the_title_when_the_description_has_no_label(rd, writer):
    body = filed_body(writer, "pq-nodesc")
    g = record(body, "g-100-45", description="hand-edited description with no labels")
    rd.set_goals([g])
    _, out, _ = rd.run()
    assert out[0]["question"] == body["title"][len("Question: "):]
    assert out[0]["default_action"] == ""


# --- 2. status translation ---------------------------------------------------

@pytest.mark.parametrize("goal_status,expected", [
    ("pending", "pending"), ("in-progress", "pending"), ("blocked", "pending"),
    ("candidate", "pending"), ("some-new-state", "pending"), (None, "pending"),
    ("completed", "resolved"),
    ("skipped", "retired"), ("expired", "retired"), ("superseded", "retired"),
    ("decomposed", "retired"), ("archived", "retired"),
])
def test_goal_status_is_translated_not_copied(rd, writer, goal_status, expected):
    body = filed_body(writer, "pq-st")
    rd.set_goals([record(body, "g-100-46", status=goal_status)])
    _, out, _ = rd.run()
    assert out[0]["status"] == expected


def test_completed_goal_exposes_the_answer(rd, writer):
    body = filed_body(writer, "pq-ans")
    rd.set_goals([record(body, "g-100-47", status="completed",
                         outcome_note="Owner: keep it.", completed_by="omni",
                         completed_at="2026-10-24T12:00:00")])
    _, out, _ = rd.run()
    e = out[0]
    assert (e["status"], e["answer"], e["answered_by"], e["resolved_at"]) == (
        "resolved", "Owner: keep it.", "omni", "2026-10-24T12:00:00")


def test_withdrawn_goal_note_is_not_presented_as_an_answer(rd, writer):
    body = filed_body(writer, "pq-wd")
    rd.set_goals([record(body, "g-100-48", status="skipped",
                         outcome_note="moot: the plan changed")])
    _, out, _ = rd.run()
    assert out[0]["status"] == "retired"
    assert "answer" not in out[0]
    assert out[0]["resolved_note"] == "moot: the plan changed"


def test_the_closer_line_names_the_answerer_not_the_closing_agent(rd, writer):
    note = "CLOSED by omni at 2026-10-24T16:40:00: keep the old name\n[appended:pq-close-pq-ca]"
    rd.set_goals([record(filed_body(writer, "pq-ca"), "g-100-53", status="completed",
                         outcome_note=note, completed_by="echo",
                         completed_at="2026-10-24T16:40:05")])
    _, out, _ = rd.run()
    e = out[0]
    assert (e["answered_by"], e["answer"]) == ("omni", "keep the old name")
    assert e["resolved_at"] == "2026-10-24T16:40:05"


def test_a_closer_line_without_a_rationale_has_no_answer(rd, writer):
    note = "CLOSED by sweep at 2026-10-24T16:40:00\n[appended:pq-close-pq-cb]"
    rd.set_goals([record(filed_body(writer, "pq-cb"), "g-100-54", status="completed",
                         outcome_note=note, completed_by="echo")])
    _, out, _ = rd.run()
    assert out[0]["answered_by"] == "sweep"
    assert "answer" not in out[0]


def test_the_closer_line_is_found_below_older_note_text(rd, writer):
    note = ("earlier remark from someone\nCLOSED by omni at 2026-10-24T16:40:00: yes: do it\n"
            "[appended:pq-close-pq-cc]")
    rd.set_goals([record(filed_body(writer, "pq-cc"), "g-100-55", status="completed",
                         outcome_note=note, completed_by="echo")])
    _, out, _ = rd.run()
    assert (out[0]["answered_by"], out[0]["answer"]) == ("omni", "yes: do it")


def test_a_closer_line_on_a_withdrawn_goal_is_not_an_answer(rd, writer):
    note = "CLOSED by omni at 2026-10-24T16:40:00: moot\n[appended:pq-close-pq-cd]"
    rd.set_goals([record(filed_body(writer, "pq-cd"), "g-100-56", status="skipped",
                         outcome_note=note)])
    _, out, _ = rd.run()
    assert out[0]["status"] == "retired"
    assert "answer" not in out[0] and "answered_by" not in out[0]
    assert out[0]["resolved_note"] == note


def test_the_shell_marker_is_the_module_marker():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pqg_parity", GOAL_MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert '--description-contains "%s"' % mod.DESCRIPTION_MARKER in READ_SCRIPT.read_text(encoding="utf-8")


def test_a_missing_goal_module_fails_loudly_instead_of_reading_as_no_goals(rd, writer):
    # guard-391: a same-directory sibling that is gone is a broken deployment. A reader
    # that carried on without it would show the owner a short list that looks complete.
    (rd.dir / "_pending_question_goal.py").unlink()
    rd.legacy("echo", [{"id": "pq-y", "question": "q", "default_action": "d", "status": "pending"}])
    rd.set_goals([record(filed_body(writer, "pq-g", question="goal only"), "g-100-81")])
    rc, out, err = rd.run()
    assert rc != 0
    assert out is None                       # no partial result to mistake for a clean read
    assert "_pending_question_goal" in err


# --- 3. which goals count ----------------------------------------------------

def test_a_goal_that_only_quotes_the_marker_is_dropped(rd, writer):
    body = filed_body(writer, "pq-real")
    quoted = {"goal_id": "g-100-50", "status": "pending", "title": "Investigate: a thing",
              "origin_signal": "board:msg-1", "filed_by_agent": "echo",
              "description": "mentions it was " + MARKER + " in passing"}
    noorigin = {"goal_id": "g-100-51", "status": "pending", "title": "Question: x",
                "filed_by_agent": "echo", "description": MARKER}
    emptyid = record(body, "g-100-52", origin_signal="pending_question:")
    rd.set_goals([quoted, noorigin, emptyid, record(body, "g-100-49")])
    _, out, _ = rd.run()
    assert ids(out) == ["pq-real"]
    assert out[0]["carrier_goal"] == "g-100-49"


def test_the_query_asks_for_the_marker_with_full_rows(rd):
    rd.run()
    argv = rd.query_argv()
    assert "--description-contains" in argv
    assert argv[argv.index("--description-contains") + 1] == MARKER
    assert "--full" in argv


# --- 4. filters apply to the merged result -----------------------------------

def test_status_type_and_prefix_filters_cover_goal_entries(rd, writer):
    a = record(filed_body(writer, "l1-taxonomy-a"), "g-100-60")
    b = record(filed_body(writer, "other-b"), "g-100-61", status="completed")
    c = record(filed_body(writer, "l1-taxonomy-c"), "g-100-62", category="decision")
    rd.set_goals([a, b, c])
    assert ids(rd.run("--status", "pending")[1]) == ["l1-taxonomy-a", "l1-taxonomy-c"]
    assert ids(rd.run("--status", "resolved")[1]) == ["other-b"]
    assert ids(rd.run("--type", "decision")[1]) == ["l1-taxonomy-c"]
    assert ids(rd.run("--prefix", "l1-taxonomy-", "--status", "pending")[1]) == [
        "l1-taxonomy-a", "l1-taxonomy-c"]


def test_goal_entries_are_ordered_by_creation_then_goal_id(rd, writer):
    late = record(filed_body(writer, "pq-late"), "g-100-70", created="2026-10-24T12:00:00")
    early_b = record(filed_body(writer, "pq-eb"), "g-100-72", created="2026-10-24T08:00:00")
    early_a = record(filed_body(writer, "pq-ea"), "g-100-71", created="2026-10-24T08:00:00")
    rd.set_goals([late, early_b, early_a])
    assert ids(rd.run()[1]) == ["pq-ea", "pq-eb", "pq-late"]


# --- 5. the merge with the legacy YAML ---------------------------------------

def test_a_goal_wins_over_a_yaml_entry_on_a_shared_id(rd, writer):
    rd.legacy("echo", [{"id": "pq-dup", "question": "old text", "default_action": "x",
                        "status": "pending"},
                       {"id": "pq-only-yaml", "question": "y", "default_action": "z",
                        "status": "pending"}])
    rd.set_goals([record(filed_body(writer, "pq-dup", question="new text"), "g-100-80",
                         status="completed", outcome_note="done")])
    rc, out, err = rd.run()
    assert rc == 0, err
    by_id = {e["id"]: e for e in out}
    assert sorted(by_id) == ["pq-dup", "pq-only-yaml"]
    assert by_id["pq-dup"]["question"] == "new text"
    assert by_id["pq-dup"]["status"] == "resolved"
    assert by_id["pq-only-yaml"]["question"] == "y"
    assert ids(out) == ["pq-only-yaml", "pq-dup"]        # legacy entries first, then goals


def test_the_same_id_for_a_different_agent_is_a_different_question(rd, writer):
    rd.legacy("bravo", [{"id": "pq-same", "question": "bravo's", "default_action": "x",
                         "status": "pending"}])
    # No lone single quote in argv: MSYS bash re-parses its Windows command line and merges the args after one
    # (rb-12556), so "echo's" would swallow --default-action.
    rd.set_goals([record(filed_body(writer, "pq-same", question="from echo"), "g-100-81",
                         agent="echo")])
    rc, out, err = rd.run("--all-agents")
    assert rc == 0, err
    assert sorted((e["agent"], e["question"]) for e in out) == [
        ("bravo", "bravo's"), ("echo", "from echo")]


# --- 6. scope: single agent vs the fleet -------------------------------------

def test_single_agent_mode_returns_only_goals_that_agent_filed(rd, writer):
    rd.set_goals([record(filed_body(writer, "pq-e"), "g-100-90", agent="echo"),
                  record(filed_body(writer, "pq-b"), "g-100-91", agent="bravo")])
    assert ids(rd.run(agent="echo")[1]) == ["pq-e"]
    assert ids(rd.run(agent="bravo")[1]) == ["pq-b"]


def test_all_agents_returns_every_agents_goals_tagged_with_the_filer(rd, writer):
    rd.set_goals([record(filed_body(writer, "pq-e"), "g-100-90", agent="echo"),
                  record(filed_body(writer, "pq-b"), "g-100-91", agent="bravo")])
    rc, out, err = rd.run("--all-agents", agent=None)
    assert rc == 0, err
    assert sorted((e["id"], e["agent"]) for e in out) == [("pq-b", "bravo"), ("pq-e", "echo")]


# --- 7. when the goal leg must NOT run ---------------------------------------

def test_an_explicit_pq_path_reads_the_file_alone(rd, writer, tmp_path):
    rd.set_goals([record(filed_body(writer, "pq-g"), "g-100-92")])
    f = tmp_path / "one.yaml"
    f.write_text(yaml.safe_dump([{"id": "pq-f", "status": "pending"}]), encoding="utf-8")
    rc, out, err = rd.run("--pq-path", str(f))
    assert rc == 0, err
    assert ids(out) == ["pq-f"]
    assert not rd.queried()


def test_no_goals_reads_the_yaml_alone(rd, writer):
    rd.legacy("echo", [{"id": "pq-y", "question": "q", "default_action": "d", "status": "pending"}])
    rd.set_goals([record(filed_body(writer, "pq-g"), "g-100-93")])
    for args in (("--no-goals",), ("--all-agents", "--no-goals")):
        rc, out, err = rd.run(*args)
        assert rc == 0, err
        assert ids(out) == ["pq-y"]
    assert not rd.queried()


# --- 8. fail-open ------------------------------------------------------------

def test_an_unreadable_goal_store_warns_and_keeps_the_yaml_entries(rd):
    rd.legacy("echo", [{"id": "pq-y", "question": "q", "default_action": "d", "status": "pending"}])
    rc, out, err = rd.run(env={"STUB_QUERY_FAIL": "1"})
    assert rc == 0
    assert ids(out) == ["pq-y"]
    assert "goal store unreadable" in err and "daemon down" in err
    assert "NOT in this result" in err


@pytest.mark.parametrize("raw,needle", [
    ("this is not json", "non-JSON"),
    ('{"error": "unknown_goal_field"}', "did not return a list"),
])
def test_a_malformed_goal_result_warns_and_is_ignored(rd, raw, needle):
    rd.legacy("echo", [{"id": "pq-y", "question": "q", "default_action": "d", "status": "pending"}])
    rd.set_goals_raw(raw)
    rc, out, err = rd.run()
    assert rc == 0
    assert ids(out) == ["pq-y"]
    assert needle in err


def test_zero_goals_is_silent(rd):
    rd.legacy("echo", [{"id": "pq-y", "question": "q", "default_action": "d", "status": "pending"}])
    rc, out, err = rd.run()
    assert (rc, ids(out), err.strip()) == (0, ["pq-y"], "")


# --- 9. size -----------------------------------------------------------------

def test_a_result_larger_than_one_env_string_still_arrives(rd, writer):
    body = filed_body(writer, "pq-big")
    rows = []
    for i in range(160):
        b = dict(body)
        b["origin_signal"] = f"pending_question:pq-big-{i:03d}"
        b["description"] = body["description"] + "\n\nCONTEXT: " + ("x" * 1500)
        rows.append(record(b, f"g-100-{200 + i}", created=f"2026-10-24T09:{i // 60:02d}:{i % 60:02d}"))
    assert len(json.dumps(rows)) > 131072
    rd.set_goals(rows)
    rc, out, err = rd.run()
    assert rc == 0, err
    assert len(out) == 160
