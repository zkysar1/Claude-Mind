"""Tests for grant_use.py - receipts of actions taken under a standing grant ().

The owner's story: when the fleet acts on a permission given once, a one-line
receipt names the grant and the action. These tests pin the ledger, its report,
and each code path that writes it, and they drive every writer with a positive
control (a citation that must land) AND a negative control (a look-alike that
must not), because a writer that fires on everything certifies nothing (guard-1943).

Writers under test:
  manual                    grant_use.main(["record", ...])  (what grant-use.sh runs)
  capability-gate           gates.capability.evaluate(): an override naming a grant
  audit-user-to-agent-drop  audit-user-to-agent.py --record-drop

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_grant_use.py -q
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import grant_use  # noqa: E402
from gates import capability  # noqa: E402

GRANTS_MD = """\
# Capability Routing

## Agent-Provisionable Services (NEVER route to user)

| capability | provenance |
|---|---|
| Restart widget-service | restart-widget.sh |

## Standing User Grants

| id | scope | granted | source | verbatim quote | expires |
|----|-------|---------|--------|---------------|---------|
| grant-001 | commit, push (all repos, all branches) | 2026-04-20 | user | "go ahead" | never |
| grant-014 | **Merge approval.** Agent may merge a ready change. | 2026-09-01 | user | "ok" | never |
"""


@pytest.fixture
def world(tmp_path):
    (tmp_path / "conventions").mkdir()
    (tmp_path / "conventions" / "capability-routing.md").write_text(GRANTS_MD, encoding="utf-8")
    return tmp_path


@pytest.fixture(autouse=True)
def _never_the_production_world(monkeypatch):
    # A call that forgets world_dir falls back to the process-global world, and a record()
    # there appends to the production ledger (a mutation run did exactly that once). Make
    # the fallback resolve to "no world", so the slip raises instead of writing (guard-1039).
    monkeypatch.setattr(grant_use, "_default_world_dir", lambda: None)


def _rows(world):
    return grant_use.read_uses(world)


# ------------------------------------------------------------------ ledger --

def test_record_writes_one_row_with_every_required_field(world):
    row = grant_use.record("grant-014", "merged a ready change", "repo-x PR 12",
                           goal_id="g-1-1", writer="manual", agent="tester", world_dir=world)
    on_disk = _rows(world)
    assert on_disk == [row]
    for key in ("ts", "grant_id", "action", "target", "goal_id", "writer", "agent",
                "session_id", "grant_resolved"):
        assert key in row, key
    assert row["grant_id"] == "grant-014" and row["goal_id"] == "g-1-1"
    assert row["grant_resolved"] is True


def test_unknown_grant_is_recorded_but_flagged_unresolved(world):
    row = grant_use.record("grant-099", "did a thing", "somewhere", world_dir=world)
    assert row["grant_resolved"] is False, "a dangling citation must be flagged, not dropped"
    assert len(_rows(world)) == 1


def test_a_scope_cell_keeps_the_pipes_it_escapes_or_quotes(tmp_path):
    """A cell cut at a pipe in its own command lost the rest of what the grant says."""
    (tmp_path / "conventions").mkdir()
    (tmp_path / "conventions" / "capability-routing.md").write_text(
        "## Standing User Grants\n\n| ID | Scope | Quote |\n|---|---|---|\n"
        "| grant-001 | Run `a | b` or c \\| d freely. | \"their words\" |\n"
        "| grant-002 | Plain scope. | \"q | r\" |\n", encoding="utf-8")
    rows = {k: v.strip() for k, v in grant_use.grant_rows(tmp_path).items()}
    assert rows == {"grant-001": "Run `a | b` or c | d freely.", "grant-002": "Plain scope."}


def test_unreadable_table_yields_null_not_false(tmp_path):
    row = grant_use.record("grant-014", "did a thing", "somewhere", world_dir=tmp_path)
    assert row["grant_resolved"] is None, "no table is no verdict, never 'dangling'"


@pytest.mark.parametrize("grant,action,target,writer", [
    ("grant-x", "a", "t", "manual"),
    ("014", "a", "t", "manual"),
    ("grant-014", "", "t", "manual"),
    ("grant-014", "a", "  ", "manual"),
    ("grant-014", "a", "t", "somebody-else"),
])
def test_record_refuses_malformed_requests_and_writes_nothing(world, grant, action, target, writer):
    with pytest.raises(ValueError):
        grant_use.record(grant, action, target, writer=writer, world_dir=world)
    assert _rows(world) == []


def test_record_citations_dedupes_ids_and_ignores_lookalikes(world):
    rows = grant_use.record_citations(
        "grant-014 and again grant-014, plus grant-001; not grant-abc or regrant-002",
        action="a", target="t", writer="capability-gate", world_dir=world)
    assert sorted(r["grant_id"] for r in rows) == ["grant-001", "grant-014"]


def test_record_citations_fails_open_when_the_ledger_cannot_be_written(tmp_path, capsys):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    rows = grant_use.record_citations("grant-014", action="a", target="t",
                                      writer="manual", world_dir=blocker)
    assert rows == [], "a ledger error must not raise into the action it receipts"
    assert "not written" in capsys.readouterr().err


# ------------------------------------------------------------------ report --

def test_report_groups_rows_by_grant_and_names_the_scope(world):
    grant_use.record("grant-014", "merged A", "repo-x", goal_id="g-1-1", world_dir=world)
    grant_use.record("grant-001", "pushed B", "repo-y", world_dir=world)
    grant_use.record("grant-014", "merged C", "repo-z", world_dir=world)
    text = grant_use.format_report(_rows(world), heads=grant_use.grant_heads(world))
    assert text.startswith("## Grant uses since last report")
    assert "3 use(s) across 2 grant(s)" in text
    assert "grant-014 - Merge approval. Agent may merge a ready change. (2)" in text
    assert "grant-001 - commit, push (all repos, all branches) (1)" in text
    assert text.index("grant-001") < text.index("grant-014"), "groups are ordered by grant id"
    assert "merged A  ->  repo-x [g-1-1]" in text


def test_report_prints_none_and_the_coverage_floor_when_empty(world):
    text = grant_use.format_report([], since="2026-10-01T00:00:00")
    assert "none recorded (since 2026-10-01T00:00:00)." in text
    assert "floor and never a census" in text


def test_report_flags_a_citation_that_is_not_in_the_table(world):
    grant_use.record("grant-099", "did a thing", "somewhere", world_dir=world)
    text = grant_use.format_report(_rows(world), heads=grant_use.grant_heads(world))
    assert "grant-099 - NOT IN THE STANDING-GRANT TABLE" in text


def test_read_uses_filters_by_since_and_survives_a_torn_line(world):
    ledger = grant_use.ledger_path(world)
    ledger.write_text(
        json.dumps({"ts": "2026-10-01T00:00:00", "grant_id": "grant-001", "action": "old", "target": "t"}) + "\n"
        + "{torn line\n"
        + json.dumps({"ts": "2026-10-20T00:00:00", "grant_id": "grant-001", "action": "new", "target": "t"}) + "\n",
        encoding="utf-8")
    assert [r["action"] for r in grant_use.read_uses(world, "2026-10-10")] == ["new"]
    assert [r["action"] for r in grant_use.read_uses(world)] == ["old", "new"]


def test_cli_record_then_report_round_trip(world, capsys):
    rc = grant_use.main(["--world-dir", str(world), "record", "--grant", "grant-014",
                         "--action", "merged it", "--target", "repo-x", "--goal", "g-2-2"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["writer"] == "manual"
    assert grant_use.main(["--world-dir", str(world), "report", "--since", "2000-01-01"]) == 0
    out = capsys.readouterr().out
    assert "merged it  ->  repo-x [g-2-2]  (manual," in out


# ------------------------------------------------------------------ retire --

ROW_A = {"ts": "2026-10-31T19:11:50", "grant_id": "grant-014", "action": "x", "target": "y"}
ROW_B = {"ts": "2026-10-31T19:20:00", "grant_id": "grant-001", "action": "pushed", "target": "repo-y"}


def _write_ledger(world, *rows):
    grant_use.ledger_path(world).write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_retire_hides_the_row_keeps_it_in_the_file_and_leaves_the_others(world):
    _write_ledger(world, ROW_A, ROW_B)
    marker = grant_use.retire("grant-014", ROW_A["ts"], "test row", agent="tester", world_dir=world)
    assert marker["op"] == "retire" and marker["retired_rows"] == 1 and marker["reason"] == "test row"
    assert [r["grant_id"] for r in _rows(world)] == ["grant-001"]
    lines = grant_use.ledger_path(world).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3 and json.loads(lines[0]) == ROW_A, "the retired row stays as the audit trail"
    assert "grant-014" not in grant_use.format_report(_rows(world), heads=grant_use.grant_heads(world))


def test_retire_is_honoured_wherever_the_marker_sits_in_the_file(world):
    # A line-union merge does not promise the marker lands after the row it names.
    marker = {"ts": "2026-10-31T19:30:00", "op": "retire", "retires_grant": "grant-014",
              "retires_ts": ROW_A["ts"], "reason": "r"}
    _write_ledger(world, marker, ROW_A, ROW_B)
    assert [r["grant_id"] for r in _rows(world)] == ["grant-001"]


@pytest.mark.parametrize("grant,ts,reason", [
    ("grant-014", "2026-10-31T19:11:51", "wrong second"),
    ("grant-001", "2026-10-31T19:11:50", "wrong grant"),
    ("grant-x", "2026-10-31T19:11:50", "malformed grant"),
    ("grant-014", "2026-10-31", "date only"),
    ("grant-014", "2026-10-31T19:11:50", "  "),
])
def test_retire_refuses_and_writes_nothing(world, grant, ts, reason):
    _write_ledger(world, ROW_A)
    before = grant_use.ledger_path(world).read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        grant_use.retire(grant, ts, reason, world_dir=world)
    assert grant_use.ledger_path(world).read_text(encoding="utf-8") == before


def test_retiring_the_same_row_twice_refuses_the_second(world):
    _write_ledger(world, ROW_A)
    grant_use.retire("grant-014", ROW_A["ts"], "first", world_dir=world)
    with pytest.raises(ValueError):
        grant_use.retire("grant-014", ROW_A["ts"], "second", world_dir=world)


def test_cli_retire_round_trip(world, capsys):
    _write_ledger(world, ROW_A)
    base = ["--world-dir", str(world), "retire", "--grant", "grant-014", "--ts", ROW_A["ts"]]
    assert grant_use.main(base + ["--reason", "test row"]) == 0
    assert json.loads(capsys.readouterr().out)["retired_rows"] == 1
    assert grant_use.main(["--world-dir", str(world), "report"]) == 0
    assert "none recorded" in capsys.readouterr().out
    assert grant_use.main(base + ["--reason", "again"]) == 2
    assert "refused" in capsys.readouterr().err


def test_a_call_that_forgets_world_dir_raises_instead_of_writing_the_production_ledger():
    with pytest.raises(OSError):
        grant_use.record("grant-014", "x", "y", writer="capability-gate")


def test_cli_refuses_a_malformed_grant_with_rc2_and_writes_nothing(world, capsys):
    rc = grant_use.main(["--world-dir", str(world), "record", "--grant", "grant-x",
                         "--action", "a", "--target", "t"])
    assert rc == 2 and _rows(world) == []
    assert "refused" in capsys.readouterr().err


# ------------------------------------------------------------ test sandbox --

_NO_WORLD = ["record", "--grant", "grant-007", "--action", "a", "--target", "t"]


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """A real ledger outside the temp roots and a cwd inside them. Both roots are
    patched to sit under tmp_path, so nothing here can reach a real world."""
    real, temp = tmp_path / "real-world", tmp_path / "temp-root"
    real.mkdir()
    (temp / "fakeroot").mkdir(parents=True)
    monkeypatch.setattr(grant_use, "_default_world_dir", lambda: real)
    monkeypatch.setattr(grant_use, "_temp_roots", lambda: (str(temp),))
    monkeypatch.chdir(temp / "fakeroot")
    return real, temp


def test_a_sandbox_run_that_names_no_world_is_refused_and_writes_nothing(sandbox, capsys):
    real, _ = sandbox
    assert grant_use.main(_NO_WORLD) == 2
    assert not grant_use.ledger_path(real).exists()
    assert "temp directory" in capsys.readouterr().err


def test_the_same_call_from_outside_a_temp_directory_is_written(sandbox, tmp_path, monkeypatch):
    real, _ = sandbox
    monkeypatch.chdir(tmp_path)
    assert grant_use.main(_NO_WORLD) == 0
    assert [r["grant_id"] for r in _rows(real)] == ["grant-007"]


def test_a_sandbox_run_may_write_a_named_world_or_a_temp_ledger(sandbox, monkeypatch):
    real, temp = sandbox
    grant_use.record("grant-014", "a", "t", world_dir=real)
    fixture_world = temp / "fixture-world"
    fixture_world.mkdir()
    monkeypatch.setattr(grant_use, "_default_world_dir", lambda: fixture_world)
    grant_use.record("grant-014", "a", "t")
    assert len(_rows(real)) == 1 and len(_rows(fixture_world)) == 1


def test_the_real_temp_roots_hold_a_tmp_path_and_not_the_filesystem_root(tmp_path):
    assert grant_use._in_temp(tmp_path)
    assert not grant_use._in_temp(Path(tmp_path).anchor)


# ------------------------------------------------------- writer: gate ------

def _evaluate(world, tmp_path, *, justification, intended="user", reason="need user to restart widget-service"):
    skills = tmp_path / "skills-empty"
    skills.mkdir(exist_ok=True)
    return capability.evaluate(
        reason, intended_participants=intended, override_agent_match=justification,
        for_goal_id="g-3-3", agent_name="tester", caller_context="create-blocker",
        world_dir=world, skills_dir=skills)


def test_gate_override_naming_a_grant_writes_a_receipt(world, tmp_path):
    result = _evaluate(world, tmp_path, justification="grant-014 licenses restarting it")
    assert result["override_applied"], "fixture must reach the override branch"
    rows = _rows(world)
    assert [r["grant_id"] for r in rows] == ["grant-014"]
    assert rows[0]["writer"] == "capability-gate" and rows[0]["goal_id"] == "g-3-3"
    assert "need user to restart widget-service" in rows[0]["target"]


def test_gate_override_without_a_grant_writes_nothing(world, tmp_path):
    _evaluate(world, tmp_path, justification="the capability match is a false positive")
    assert _rows(world) == []


def test_gate_helper_writes_nothing_without_a_world_dir(monkeypatch, tmp_path):
    # evaluate() defines world_dir=None as "no world-backed effects". Without the guard
    # grant_use falls back to the process-global world, so an offline or test caller
    # naming a grant would write a receipt into the production ledger.
    calls = []
    monkeypatch.setattr(grant_use, "record_citations", lambda *a, **k: calls.append(k) or [])
    args = ("grant-014 licenses it", "need user to restart widget-service", "g-3-3",
            "tester", "create-blocker")
    capability._receipt_grant_citations(*args, None)
    assert calls == []
    capability._receipt_grant_citations(*args, tmp_path)
    assert len(calls) == 1 and calls[0]["world_dir"] == tmp_path


def test_gate_block_that_merely_mentions_a_grant_writes_nothing(world, tmp_path):
    # No override flag: the gate blocks. A grant id in the failure reason is prose,
    # not a justification that took effect.
    result = _evaluate(world, tmp_path, justification=None,
                       reason="need user to restart widget-service per grant-014")
    assert result["would_block"] is True
    assert _rows(world) == []


def test_gate_override_with_no_capability_match_writes_nothing(world, tmp_path):
    result = _evaluate(world, tmp_path, justification="grant-014 applies",
                       reason="something else entirely")
    assert not result["matches"]
    assert _rows(world) == []


# ------------------------------------- writer: audit-user-to-agent-drop ----

def _audit_module():
    path = SCRIPTS / "audit-user-to-agent.py"
    spec = importlib.util.spec_from_file_location("audit_user_to_agent_grant_use", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _queue(world, participants, scope="commit", gid="g-9-9"):
    goal = {"id": gid, "title": "Ask the owner to approve the push", "status": "pending",
            "participants": participants}
    if scope:
        goal["user_leg_scope"] = scope
    (world / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-9", "status": "active", "goals": [goal]}) + "\n", encoding="utf-8")


def _drop(monkeypatch, world, goal_id="g-9-9"):
    mod = _audit_module()
    monkeypatch.setattr(mod, "_world_dir_for", lambda a: world)
    monkeypatch.setattr(mod, "_discover_agents", lambda: [])
    monkeypatch.setenv("MIND_AGENT", "tester")
    return mod.main(["--record-drop", goal_id])


def test_record_drop_after_the_leg_is_gone_receipts_the_covering_grant(world, monkeypatch, capsys):
    _queue(world, ["agent"])
    assert _drop(monkeypatch, world) == 0
    rows = _rows(world)
    assert [r["grant_id"] for r in rows] == ["grant-001"]
    assert rows[0]["writer"] == "audit-user-to-agent-drop" and rows[0]["goal_id"] == "g-9-9"
    assert "user_leg_scope=commit" in rows[0]["action"]
    assert json.loads(capsys.readouterr().out.splitlines()[0])["grant_id"] == "grant-001"


def test_record_drop_refuses_while_the_user_is_still_a_participant(world, monkeypatch, capsys):
    _queue(world, ["agent", "user"])
    assert _drop(monkeypatch, world) == 2
    assert _rows(world) == [], "a receipt may only describe a drop that happened"
    assert "still lists 'user'" in capsys.readouterr().err


def test_record_drop_refuses_when_no_grant_keys_to_the_goal(world, monkeypatch):
    _queue(world, ["agent"], scope=None)
    assert _drop(monkeypatch, world) == 2
    assert _rows(world) == []


def test_record_drop_refuses_an_unknown_goal(world, monkeypatch):
    _queue(world, ["agent"])
    assert _drop(monkeypatch, world, goal_id="g-0-0") == 2
    assert _rows(world) == []


# ------------------------------------------------ digest line, end to end --

def test_one_citation_through_each_writer_lands_in_the_report(world, tmp_path, monkeypatch):
    grant_use.main(["--world-dir", str(world), "record", "--grant", "grant-014",
                    "--action", "manual use", "--target", "t1"])
    _evaluate(world, tmp_path, justification="grant-014 licenses restarting it")
    _queue(world, ["agent"])
    assert _drop(monkeypatch, world) == 0
    rows = _rows(world)
    assert sorted(r["writer"] for r in rows) == [
        "audit-user-to-agent-drop", "capability-gate", "manual"]
    text = grant_use.format_report(rows, heads=grant_use.grant_heads(world))
    assert "3 use(s) across 2 grant(s)" in text
    assert "grant-014 - Merge approval." in text and "grant-001 - commit, push" in text


# ------------------------------------------------------ wiring pins --------

def test_completion_report_skill_calls_the_report_script_and_prints_its_section():
    skill = (SCRIPTS.parent.parent / ".claude" / "skills" / "agent-completion-report" / "SKILL.md"
             ).read_text(encoding="utf-8")
    assert "bash core/scripts/grant-use.sh report" in skill
    assert "## Grant uses since last report" in skill


def _ship_product_pr_skill():
    path = SCRIPTS.parent.parent / ".claude" / "skills" / "ship-product-pr" / "SKILL.md"
    if not path.is_file():
        pytest.skip("ship-product-pr is a forged domain skill; a seed plant does not ship it")
    return path.read_text(encoding="utf-8")


def test_ship_product_pr_receipt_command_is_accepted_by_the_cli_and_lands_a_row(world):
    """The one wired actor (): the command the skill prescribes after a merge must be
    one the CLI accepts, and it must land the row the digest lists. The test runs the skill's
    OWN text, so a renamed flag or a dropped placeholder fails here and not in a live merge."""
    import shlex
    skill = _ship_product_pr_skill()
    block = skill.split("## Receipt: a merge made on the standing grant is recorded", 1)[1].split("\n## ", 1)[0]
    cmd = block.split("bash core/scripts/grant-use.sh ", 1)[1].split("\n\n", 1)[0].replace("\\\n", " ")
    cmd = cmd.replace("<repo>#<pr_number>", "acme/widget#14").replace("<goal-id>", "g-1-1")
    assert grant_use.main(["--world-dir", str(world)] + shlex.split(cmd)) == 0
    (row,) = _rows(world)
    assert (row["grant_id"], row["action"], row["target"], row["goal_id"], row["writer"]) == (
        "grant-007", "merge product PR", "acme/widget#14", "g-1-1", "manual")
    assert row["grant_resolved"] is False, "the fixture table has no grant-007: flagged, not refused"


def test_the_skill_records_only_after_the_merge_and_not_at_intent():
    skill = _ship_product_pr_skill()
    assert "`ok=true` AND `merged=true`" in skill and "Never at intent" in skill


def test_ledger_is_registered_for_cross_box_merge():
    import coordination_merge
    assert coordination_merge._HANDLERS.get("grant-use.jsonl") is coordination_merge.merge_append_only_jsonl


def test_grant_rows_returns_whole_scope_cells_and_heads_read_through_it(world, tmp_path):
    # felt-sense-ownership.py --grants matches against the unclipped cell (item 374).
    rows = grant_use.grant_rows(world)
    assert set(rows) == {"grant-001", "grant-014"}
    assert rows["grant-014"].strip() == "**Merge approval.** Agent may merge a ready change."
    assert grant_use.grant_heads(world)["grant-014"] == "Merge approval. Agent may merge a ready change."
    assert grant_use.grant_rows(tmp_path / "absent") is None
