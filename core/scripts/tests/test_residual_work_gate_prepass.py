"""Pins residual-work-gate.py, the residual-work gate's read-only twin ().

THE DEFECT: do_verify ran the residual-work gate only inside the status write, after the domain suite
(up to 25 min), and that write files a carrier goal when it refuses (Layer D), so the gate could not simply
be called early: a pre-check that filed one would mint a twin on every attempt. A refusal therefore cost the
whole suite, and the retry paid it again (measured: 1261 s on one close, 1500 s twice on another, 13 m 45 s
on the retry of a third).

THE CONTRACT PINNED HERE:
  1. It refuses exactly when the write-time gate would: the same gates.residual_work.evaluate, the same
     arguments the daemon and its CLI twin pass it (an AST test pins the keyword set at all three call
     sites), the queues parsed in file order, the goal found the way the write finds it, and the note the
     write will carry (--outcome-note-file replaces the record's note; otherwise the record's).
  2. It is read-only: both queue files are byte-identical after a refusal, and no carrier goal or override
     row is written. That is outcome 2 of the goal, and the reason the twin exists.
  3. --pre-pass refuses on rc 3 with the text on stderr and one JSON line on stdout, logs the refusal, and
     prints and logs nothing otherwise; the dry run (no flag) prints its verdict whatever it is and is not a
     firing. A fault says so on stderr in both modes and never refuses.
  4. A carrier id with two stored rows (a re-homed goal leaves a superseded stub) is judged exactly as the
     write judges it, in either file order.

HOW: each test runs the real script as a subprocess against tmp queue files (--world-queue, --agent-queue)
with STORAGE_BACKEND=local (guard-955), gate firings logged into a tmp meta.
"""
from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from gates.residual_work import evaluate  # noqa: E402
from test_iteration_close_prepass import PROJECT_ROOT, _env, _firings, _json_lines, _silent  # noqa: E402

GATE = CORE_SCRIPTS / "residual-work-gate.py"
GATE_ID = "residual-work-gate"
NOTE_BAD = "Done. A follow-up is needed for the retry path."
NOTE_CITES = "Done. The follow-up is carried by g-9-2."
# The same claim inside an OUTCOME row: only a live carrier answers it ( item 2).
NOTE_CITES_IN_ROW = "OUTCOME 1: NOT MET \u2014 The follow-up is carried by g-9-2.\n\nDone."


def _goal(gid: str = "g-9-1", note: str = "", status: str = "in-progress", **extra) -> dict:
    return {"id": gid, "title": "t", "status": status, "priority": "MEDIUM", "category": "c",
            "outcome_note": note, **extra}


def _asp(asp_id: str, *goals: dict) -> dict:
    return {"id": asp_id, "status": "active", "goals": list(goals)}


def _write_queue(path: Path, asps: list) -> None:
    path.write_text("".join(json.dumps(a) + "\n" for a in asps), encoding="utf-8")


def _sha(*paths: Path) -> list:
    return [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]


def _gate(tmp_path: Path, world: list, agent: list, *args: str, goal: str = "g-9-1",
          source: str = "world") -> subprocess.CompletedProcess:
    wq, aq = tmp_path / "world.jsonl", tmp_path / "agent.jsonl"
    _write_queue(wq, world)
    _write_queue(aq, agent)
    return subprocess.run(
        [sys.executable, str(GATE), "--goal", goal, "--source", source, "--world-queue", str(wq),
         "--agent-queue", str(aq), *args],
        cwd=str(PROJECT_ROOT), env=_env(tmp_path), capture_output=True, text=True, encoding="utf-8",
        timeout=120)


def _write_time(world: list, agent: list, note: str) -> dict:
    """What the status write's gate decides on these queues: the daemon's own call."""
    return evaluate(goal_id="g-9-1", outcome_note=note, override=None,
                    items=json.loads(json.dumps(world)), other_items=json.loads(json.dumps(agent)),
                    world_dir=None, agent_name="", goal_priority="MEDIUM", goal_category="c")


# ─── 1. refusal, and nothing written ──────────────────────────────────────

def test_a_note_naming_a_follow_up_with_no_carrier_is_refused_and_files_nothing(tmp_path):
    world = [_asp("asp-9", _goal(note=NOTE_BAD), _goal("g-9-2", status="pending"))]
    pre = _gate(tmp_path, world, [], "--pre-pass")
    assert pre.returncode == 3, pre.stdout + pre.stderr
    assert "REFUSED. g-9-1: the status write would refuse this close" in pre.stderr
    assert "follow_up" in pre.stderr and "A follow-up is needed for the retry path." in pre.stderr
    assert [d["decision"] for d in _json_lines(pre.stdout)] == ["block"]
    assert _firings(tmp_path, GATE_ID) == ["block"]
    assert _write_time(world, [], NOTE_BAD)["would_block"] is True, "the write refuses the same note"
    # Outcome 2: the twin writes nothing. Both queues are byte-identical, no carrier goal was filed
    # (the write's Layer D would have added one), and the override ledger was never opened.
    before = _sha(tmp_path / "world.jsonl", tmp_path / "agent.jsonl")
    again = _gate(tmp_path, world, [], "--pre-pass")
    assert again.returncode == 3
    assert _sha(tmp_path / "world.jsonl", tmp_path / "agent.jsonl") == before
    assert len(json.loads((tmp_path / "world.jsonl").read_text().splitlines()[0])["goals"]) == 2
    assert not (tmp_path / "world" / "residual-work-overrides.jsonl").exists()


def test_pre_pass_is_silent_on_a_pass_and_the_dry_run_prints_its_verdict(tmp_path):
    clean = [_asp("asp-9", _goal(note="All outcomes MET; sources below."))]
    assert _silent(_gate(tmp_path, clean, [], "--pre-pass")) == (0, "", "")
    assert _firings(tmp_path, GATE_ID) == []
    dry = _gate(tmp_path, clean, [])
    assert dry.returncode == 0 and [d["decision"] for d in _json_lines(dry.stdout)] == ["pass"]
    # The dry run of a refusal refuses and prints, and is not a firing: it is not a close attempt.
    dry = _gate(tmp_path, [_asp("asp-9", _goal(note=NOTE_BAD))], [])
    assert dry.returncode == 3 and [d["decision"] for d in _json_lines(dry.stdout)] == ["block"]
    assert _firings(tmp_path, GATE_ID) == []


# ─── 2. the carriers, in both queues ──────────────────────────────────────

@pytest.mark.parametrize("status,blocks", [("pending", False), ("in-progress", False),
                                           ("completed", True), ("candidate", False),
                                           ("skipped", True)])
def test_only_a_live_or_candidate_cited_carrier_lifts_a_free_text_refusal(tmp_path, status, blocks):
    world = [_asp("asp-9", _goal(note=NOTE_CITES), _goal("g-9-2", status=status))]
    pre = _gate(tmp_path, world, [], "--pre-pass")
    assert (pre.returncode == 3) == blocks, pre.stdout + pre.stderr
    assert (pre.returncode == 3) == _write_time(world, [], NOTE_CITES)["would_block"]


@pytest.mark.parametrize("status,blocks", [("pending", False), ("in-progress", False),
                                           ("completed", True), ("candidate", True),
                                           ("skipped", True)])
def test_only_a_live_cited_carrier_lifts_an_outcome_row_refusal(tmp_path, status, blocks):
    world = [_asp("asp-9", _goal(note=NOTE_CITES_IN_ROW), _goal("g-9-2", status=status))]
    pre = _gate(tmp_path, world, [], "--pre-pass")
    assert (pre.returncode == 3) == blocks, pre.stdout + pre.stderr
    assert (pre.returncode == 3) == _write_time(world, [], NOTE_CITES_IN_ROW)["would_block"]
    if status == "candidate":
        assert "Cited carrier(s) in status candidate: g-9-2" in pre.stderr
        assert "groom-verdict.sh --goal g-9-2 --verdict promote --source world" in pre.stderr


def test_a_carrier_nothing_holds_is_not_live(tmp_path):
    pre = _gate(tmp_path, [_asp("asp-9", _goal(note=NOTE_CITES))], [], "--pre-pass")
    assert pre.returncode == 3 and "g-9-2 (not found, not live)" in pre.stderr


def test_a_carrier_is_searched_in_the_other_queue_by_source(tmp_path):
    held_by_world = [_asp("asp-8", _goal("g-9-2", status="pending"))]
    mine = [_asp("asp-9", _goal(note=NOTE_CITES))]
    # a world close finds a carrier held in the agent queue
    assert _gate(tmp_path, mine, held_by_world, "--pre-pass").returncode == 0
    # an agent close finds one held in the world queue: the roles swap ()
    assert _gate(tmp_path, held_by_world, mine, "--pre-pass", source="agent").returncode == 0
    # the control: a carrier in neither queue lifts nothing
    assert _gate(tmp_path, mine, [], "--pre-pass").returncode == 3
    assert _gate(tmp_path, [], mine, "--pre-pass", source="agent").returncode == 3


@pytest.mark.parametrize("stub_first", [True, False], ids=["stub-first", "live-first"])
def test_a_carrier_id_with_two_stored_rows_is_judged_as_the_status_write_judges_it(tmp_path, stub_first):
    """A re-homed goal leaves a superseded stub under its old aspiration, so its id has two rows. The
    write's lookup is first-match over the queue in file order, so the verdict can depend on which row
    comes first. The twin feeds evaluate the same rows in the same order, so whatever the lookup does
    now, or after g-353-167 changes it, the two cannot disagree. (A query that sorts superseded rows
    last, as aspirations-query does, would disagree on the stub-first file.)"""
    stub = _asp("asp-1", _goal("g-9-3", status="superseded", rehomed_to="asp-2"))
    live = _asp("asp-2", _goal("g-9-3", status="pending"))
    note = "Done. The follow-up is carried by g-9-3."
    world = [*([stub, live] if stub_first else [live, stub]), _asp("asp-3", _goal(note=note))]
    expected = _write_time(world, [], note)
    pre = _gate(tmp_path, world, [], "--pre-pass")
    assert (pre.returncode == 3) == expected["would_block"], pre.stdout + pre.stderr
    dry = _gate(tmp_path, world, [])
    assert _json_lines(dry.stdout)[0]["carrier_refs_found"] == expected["carrier_refs_found"]


# ─── 3. which note, which goal ────────────────────────────────────────────

def test_the_incoming_note_file_is_judged_instead_of_the_stored_one(tmp_path):
    bad, ok = tmp_path / "bad.txt", tmp_path / "ok.txt"
    bad.write_text(NOTE_BAD, encoding="utf-8")
    ok.write_text(NOTE_CITES, encoding="utf-8")
    carrier = _goal("g-9-2", status="pending")
    # stored clean, incoming refused: the write evaluates the incoming note, so the twin refuses
    pre = _gate(tmp_path, [_asp("asp-9", _goal(note="All MET."), carrier)], [], "--pre-pass",
                "--outcome-note-file", str(bad))
    assert pre.returncode == 3 and f"--outcome-note-file {bad} (it replaces the record's note" in pre.stderr
    # stored refused, incoming clean: the stored note never reaches the gate
    stored_bad = [_asp("asp-9", _goal(note=NOTE_BAD), carrier)]
    assert _silent(_gate(tmp_path, stored_bad, [], "--pre-pass", "--outcome-note-file", str(ok))) == (0, "", "")
    assert _gate(tmp_path, stored_bad, [], "--pre-pass").returncode == 3, "the control: that note alone"
    pre = _gate(tmp_path, stored_bad, [], "--pre-pass", "--note-source", "the staged narrative")
    assert "Note judged: the staged narrative" in pre.stderr


def test_a_rehomed_goal_is_judged_by_its_live_copy(tmp_path):
    """The write updates the first copy that is not superseded, and the twin judges that one."""
    stale = _goal(note=NOTE_BAD, status="superseded")
    assert _silent(_gate(tmp_path, [_asp("asp-1", stale), _asp("asp-2", _goal(note="All MET."))], [],
                         "--pre-pass")) == (0, "", "")
    clean_stub = _goal(note="All MET.", status="superseded")
    pre = _gate(tmp_path, [_asp("asp-1", clean_stub), _asp("asp-2", _goal(note=NOTE_BAD))], [], "--pre-pass")
    assert pre.returncode == 3, pre.stdout + pre.stderr


def test_a_recurring_goal_passes_untouched(tmp_path):
    world = [_asp("asp-9", _goal(note=NOTE_BAD, recurring=True))]
    assert _silent(_gate(tmp_path, world, [], "--pre-pass")) == (0, "", "")
    verdict = _json_lines(_gate(tmp_path, world, []).stdout)[0]
    assert verdict["decision"] == "noop" and "recurring" in verdict["reason"]


def test_without_queue_flags_the_gate_reads_the_worlds_queue_file(tmp_path):
    """do_verify passes no queue path, so the default is the live path: the world's aspirations file,
    found through the world directory the environment names."""
    env = _env(tmp_path)  # creates tmp_path/world
    _write_queue(tmp_path / "world" / "aspirations.jsonl", [_asp("asp-9", _goal(note=NOTE_BAD))])
    p = subprocess.run([sys.executable, str(GATE), "--goal", "g-9-1", "--pre-pass"], cwd=str(PROJECT_ROOT),
                       env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert p.returncode == 3, p.stdout + p.stderr
    assert [d["decision"] for d in _json_lines(p.stdout)] == ["block"]


def test_the_verdict_line_is_ascii_whatever_the_note_says(tmp_path):
    """A cp1252 stdout cannot encode every character a clause carries."""
    note = "Done \u2014 a follow-up is needed for the r\u00e9try path."
    pre = _gate(tmp_path, [_asp("asp-9", _goal(note=note))], [], "--pre-pass")
    assert pre.returncode == 3, pre.stdout + pre.stderr
    assert pre.stdout.isascii() and "\\u2014" in pre.stdout


# ─── 4. faults never refuse, and are never silent ─────────────────────────

def test_an_absent_goal_or_queue_is_a_silent_noop(tmp_path):
    world = [_asp("asp-9", _goal("g-9-7", note=NOTE_BAD))]
    assert _silent(_gate(tmp_path, world, [], "--pre-pass")) == (0, "", ""), "g-9-1 is not in the queue"
    p = subprocess.run([sys.executable, str(GATE), "--goal", "g-9-1", "--pre-pass", "--world-queue",
                        str(tmp_path / "absent.jsonl"), "--agent-queue", str(tmp_path / "absent2.jsonl")],
                       cwd=str(PROJECT_ROOT), env=_env(tmp_path), capture_output=True, text=True,
                       encoding="utf-8", timeout=120)
    assert _silent(p) == (0, "", "")
    assert _firings(tmp_path, GATE_ID) == []


def test_a_fault_says_so_on_stderr_even_in_the_pre_pass_and_never_refuses(tmp_path):
    world = [_asp("asp-9", _goal(note=NOTE_BAD))]
    pre = _gate(tmp_path, world, [], "--pre-pass", "--outcome-note-file", str(tmp_path / "absent.txt"))
    assert (pre.returncode, pre.stdout) == (0, "")
    assert "g-9-1 NOT checked, fail-open" in pre.stderr
    assert _firings(tmp_path, GATE_ID) == []


# ─── 5. the twin is the same call as the write's ──────────────────────────

def _call_keywords(path: Path, func: str) -> set:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == func:
            return {kw.arg for kw in node.keywords}
    raise AssertionError(f"no call to {func} in {path}")


def test_the_twin_passes_evaluate_the_arguments_both_write_sites_pass(tmp_path):
    """guard-742 / guard-2323: the daemon is the live path and aspirations.py its CLI twin. A new
    argument added at both would leave this script calling the gate with less than the write gives
    it, so the three keyword sets must stay equal."""
    daemon = _call_keywords(PROJECT_ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py",
                            "_residual_work_eval")
    cli = _call_keywords(CORE_SCRIPTS / "aspirations.py", "_residual_work_eval")
    assert _call_keywords(GATE, "evaluate") == daemon == cli
