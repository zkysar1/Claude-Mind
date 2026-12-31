"""work-discovery-file.py: one call files an sq-013 discovery and logs it (LLM-reduction item 416).

The sq-013 handler had the model type the goal's fixed fields, look its origin_signal kind up in
a table, file it through aspirations-add-goal.sh, read the id back and type the evolution-log
row. These tests pin the script that replaces that: the table lookup, a priority that is the
caller's and never the type's, every gap named before any call, aspirations-add-goal.sh's refusals and exit code
passed through word for word, and no log row unless the reply names the new goal. The wrappers
are an injected recording fake, so nothing here reaches a daemon or a governed store.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
from datetime import date
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("work_discovery_file",
                                               CORE_SCRIPTS / "work-discovery-file.py")
wdf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wdf)

TODAY = date(2026, 12, 22)
BASE = ["--asp", "asp-042", "--source", "world", "--from-goal", "g-042-07"]


def judged(**over):
    j = {"title": "Add a retry budget to the deploy probe",
         "description": "The probe gives up after one timeout; flaky deploys read as failures.",
         "skill": None,
         "verification": {"outcomes": ["probe retries twice"], "checks": [], "preconditions": []},
         "category": "infrastructure"}
    j.update(over)
    return {k: v for k, v in j.items() if v is not ...}


class Fake:
    """The wrappers: records every call and answers as told.

    Handles aspirations-add-goal.sh, evolution-log-append.sh (the two the script
    always calls), plus the three the premise_carry path calls:
    aspirations-query.sh, aspirations-update-goal.sh, goal-field-append.sh."""

    def __init__(self, add=None, log=None, query=None, update=None, append=None):
        self.calls = []
        self.add = add or (0, json.dumps({"id": "g-042-11", "status": "pending"}), "")
        self.log = log or (0, "", "")
        self.query = query or (0, json.dumps([{"id": "g-042-07", "blocked_by": []}]), "")
        self.update = update or (0, "", "")
        self.append = append or (0, "", "")

    def names(self):
        return [c[0] for c in self.calls]

    def __call__(self, script, args, stdin):
        self.calls.append((script, list(args), stdin))
        if script == "aspirations-add-goal.sh":
            return self.add
        if script == "evolution-log-append.sh":
            return self.log
        if script == "aspirations-query.sh":
            return self.query
        if script == "aspirations-update-goal.sh":
            return self.update
        if script == "goal-field-append.sh":
            return self.append
        raise AssertionError(f"unexpected wrapper {script}")


def run(fake, body, extra, capsys):
    err = io.StringIO()
    stdin = body if isinstance(body, str) else json.dumps(body)
    rc = wdf.main(BASE + list(extra), stdin=stdin, runner=fake, today=TODAY, err=err)
    return rc, json.loads(capsys.readouterr().out), err.getvalue()


@pytest.mark.parametrize("dtype,kind", [
    ("dependency", "maintain"), ("requirement", "maintain"), ("fix", "maintain"),
    ("follow-up", "investigate"), ("capability_gap", "investigate"), ("opportunity", "idea"),
])
def test_every_type_files_medium_with_its_default_origin_kind_then_logs(capsys, dtype, kind):
    """No type stands for HIGH: 64 of 139 fixes in 72 h were filed HIGH only because the old table
    said so, and HIGH is the word that skips the intake check (measured 2026-12-26)."""
    fake = Fake()
    rc, out, err = run(fake, judged(), ["--type", dtype, "--tag", "g-042-07-retry"], capsys)
    assert rc == 0 and out["result"] == "filed" and out["goal_id"] == "g-042-11"
    assert out["status"] == "pending" and out["log"] == "ok" and err == ""
    assert fake.names() == ["aspirations-add-goal.sh", "evolution-log-append.sh"]
    script, args, stdin = fake.calls[0]
    assert args == ["--source", "world", "asp-042"]
    sent = json.loads(stdin)
    assert sent == dict(judged(), status="pending", priority="MEDIUM", discovered_by="g-042-07",
                        discovery_type=dtype, origin_signal=f"{kind}:g-042-07-retry")
    row = json.loads(fake.calls[1][2])
    assert row == {"event": "spark", "date": "2026-12-22",
                   "details": f"sq-013: Goal g-042-07 discovered {dtype}: "
                              "Add a retry budget to the deploy probe \u2192 asp-042"}


@pytest.mark.parametrize("dtype,kind", [("follow-up", "idea"), ("capability_gap", "idea")])
def test_origin_kind_takes_the_tables_second_choice(capsys, dtype, kind):
    fake = Fake()
    rc, out, _ = run(fake, judged(), ["--type", dtype, "--tag", "t", "--origin-kind", kind], capsys)
    assert rc == 0 and json.loads(fake.calls[0][2])["origin_signal"] == f"{kind}:t"


@pytest.mark.parametrize("dtype,kind", [("dependency", "investigate"), ("opportunity", "investigate"),
                                        ("fix", "idea"), ("follow-up", "maintain")])
def test_a_kind_the_table_does_not_allow_is_refused_with_no_call(capsys, dtype, kind):
    fake = Fake()
    rc, out, _ = run(fake, judged(), ["--type", dtype, "--tag", "t", "--origin-kind", kind], capsys)
    assert rc == 2 and out["result"] == "refused" and fake.calls == []
    assert any(e.startswith("--origin-kind:") and dtype in e for e in out["errors"])


def test_unblock_is_not_a_kind_a_caller_can_ask_for(capsys):
    """An unblock: head commits a goal at any priority, so it cannot be had for the asking."""
    assert not any("unblock" in kinds for kinds in wdf.TABLE.values())
    with pytest.raises(SystemExit):
        wdf.main(BASE + ["--type", "fix", "--tag", "t", "--origin-kind", "unblock"],
                 stdin=json.dumps(judged()), runner=Fake(), today=TODAY, err=io.StringIO())
    capsys.readouterr()


@pytest.mark.parametrize("dtype,priority", [("fix", "HIGH"), ("fix", "LOW"), ("opportunity", "HIGH"),
                                            ("follow-up", "HIGH"), ("requirement", "MEDIUM")])
def test_the_priority_is_the_callers_whatever_the_type(capsys, dtype, priority):
    fake = Fake()
    rc, out, _ = run(fake, judged(), ["--type", dtype, "--tag", "t", "--priority", priority], capsys)
    assert rc == 0 and out["priority"] == priority
    assert json.loads(fake.calls[0][2])["priority"] == priority


@pytest.mark.parametrize("extra,status", [([], "candidate"), (["--priority", "LOW"], "candidate"),
                                          (["--priority", "HIGH"], "pending")])
def test_a_fix_is_kept_as_an_idea_unless_the_caller_says_it_is_needed_now(capsys, extra, status):
    """Through the real door: only the caller's own HIGH puts a discovery into the queue."""
    from gates.intake_route import load_config, route_intake
    config = load_config(PROJECT_ROOT)
    assert config["enabled"]
    _, out, _ = run(Fake(), judged(), ["--type", "fix", "--tag", "t", "--dry-run", *extra], capsys)
    assert route_intake(out["goal"], config=config, user_context=False) == status


def test_every_gap_is_named_at_once_and_nothing_is_called(capsys):
    fake = Fake()
    body = judged(title="  ", description=..., skill=..., verification="done",
                  priority="HIGH", status="pending", origin_signal="idea:x", id="g-1-1")
    rc, out, _ = run(fake, body, ["--type", "chore", "--tag", "two words"], capsys)
    assert rc == 2 and fake.calls == []
    heads = sorted(e.split(":")[0] for e in out["errors"])
    assert heads == sorted(["id", "status", "priority", "origin_signal", "title", "description",
                            "skill", "verification", "--type", "--tag"])


def test_a_judged_field_beyond_the_fixed_ones_passes_through_and_null_skill_is_kept(capsys):
    fake = Fake()
    run(fake, judged(skill="/forge-skill", category="framework-hygiene", note="x"),
        ["--type", "opportunity", "--tag", "t"], capsys)
    sent = json.loads(fake.calls[0][2])
    assert sent["skill"] == "/forge-skill" and sent["category"] == "framework-hygiene"
    assert sent["note"] == "x"


def test_stdin_that_is_not_json_is_refused(capsys):
    fake = Fake()
    rc, out, _ = run(fake, "{not json", ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 2 and out["result"] == "refused" and fake.calls == []


@pytest.mark.parametrize("add_rc", [1, 2, 3])
def test_an_add_goal_refusal_passes_through_word_for_word_with_its_exit_code(capsys, add_rc):
    words = ('[aspirations-add-goal] HTTP 409: {"error": "duplicate", "detail": "origin_signal '
             'maintain:t matches g-042-03"}\nRun: bash core/scripts/aspirations-add-goal.sh --help\n')
    fake = Fake(add=(add_rc, "", words))
    rc, out, err = run(fake, judged(), ["--type", "fix", "--tag", "t"], capsys)
    assert rc == add_rc and err == words
    assert out["result"] == "add-goal-refused" and out["add_goal_rc"] == add_rc
    assert out["log"] == "not written" and "goal_id" not in out
    assert fake.names() == ["aspirations-add-goal.sh"]


def test_add_goal_warnings_on_a_landed_filing_reach_stderr_unchanged(capsys):
    warn = "goal-title: warn rule long_title: 92 characters (limit 80)\n"
    fake = Fake(add=(0, json.dumps({"id": "g-042-12", "status": "candidate"}), warn))
    rc, out, err = run(fake, judged(), ["--type", "follow-up", "--tag", "t"], capsys)
    assert rc == 0 and err == warn and out["status"] == "candidate" and out["log"] == "ok"


@pytest.mark.parametrize("reply", ["", "not json", json.dumps({"ok": True}), json.dumps([1]),
                                   json.dumps({"id": ""})])
def test_a_reply_naming_no_goal_id_is_unconfirmed_and_writes_no_row(capsys, reply):
    fake = Fake(add=(0, reply, ""))
    rc, out, _ = run(fake, judged(), ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 4 and out["result"] == "unconfirmed" and out["goal_id"] == "unknown"
    assert out["log"] == "not written" and out["add_goal_stdout"] == reply
    assert fake.names() == ["aspirations-add-goal.sh"]


def test_an_older_daemons_ack_shape_names_the_goal(capsys):
    fake = Fake(add=(0, json.dumps({"ok": True, "goal_id": "g-042-13", "aspiration_id": "asp-042"}), ""))
    rc, out, _ = run(fake, judged(), ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 0 and out["goal_id"] == "g-042-13" and out["status"] is None and out["log"] == "ok"


def test_a_failed_log_after_a_landed_filing_keeps_rc_0_and_hands_back_the_row(capsys):
    fake = Fake(log=(1, "", "[evolution-log-append] daemon unreachable\n"))
    rc, out, err = run(fake, judged(), ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 0 and out["result"] == "filed" and out["goal_id"] == "g-042-11"
    assert out["log"] == "failed" and out["log_rc"] == 1
    assert out["log_row"]["details"].startswith("sq-013: Goal g-042-07 discovered fix: ")
    assert err == "[evolution-log-append] daemon unreachable\n"


def test_override_flags_pass_to_add_goal_unchanged_before_the_aspiration(capsys):
    fake = Fake()
    run(fake, judged(), ["--type", "fix", "--tag", "t", "--override-title", "names a PR on purpose",
                         "--override-duplication", "distinct from g-042-03: other probe"], capsys)
    assert fake.calls[0][1] == ["--source", "world",
                                "--override-duplication", "distinct from g-042-03: other probe",
                                "--override-title", "names a PR on purpose", "asp-042"]


def test_dry_run_prints_the_goal_and_row_and_calls_nothing(capsys):
    fake = Fake()
    rc, out, _ = run(fake, judged(), ["--type", "capability_gap", "--tag", "t", "--dry-run"], capsys)
    assert rc == 0 and out["result"] == "dry-run" and fake.calls == []
    assert out["goal"]["priority"] == "MEDIUM" and out["goal"]["origin_signal"] == "investigate:t"
    assert out["log_row"]["event"] == "spark"


def test_the_wrapper_follows_the_repo_pattern():
    sh = CORE_SCRIPTS / "work-discovery-file.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ("set -euo pipefail", 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/work-discovery-file.py" "$@"'):
        assert line in text, line
    if os.name != "nt":
        assert os.access(sh, os.X_OK)


def test_the_handler_files_through_the_script_and_keeps_its_judgement_steps():
    text = (PROJECT_ROOT / "core" / "config" / "spark-handlers" / "sq-013.md").read_text(encoding="utf-8")
    assert "bash core/scripts/work-discovery-file.sh" in text
    assert "aspirations-add-goal.sh" in text           # checklist Q2 item 9 names the gated writer
    assert "`candidate`" in text and "never re-file" in text
    assert "5.5. **Quality gate" in text and "blocked_by" in text
    assert "--priority HIGH" in text                   # the only way a reader learns of the option
    assert "needed now" in text                        # and of what HIGH means
    # The tables and the fixed fields moved into the script.
    assert "`opportunity` → `LOW`" not in text and "`status`: `pending`" not in text
    assert "`discovered_by`: the completed goal ID" not in text


UNKNOWN = ("[runtime] WRITE OUTCOME UNKNOWN: POST /v1/aspirations/add-goal got no reply within "
           "RT_CURL_TIMEOUT=90s (curl exit 28).\n")


def test_a_filing_with_no_reply_is_unconfirmed_never_refused(capsys):
    fake = Fake(add=(1, "", UNKNOWN))
    rc, out, err = run(fake, judged(), ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 4 and out["result"] == "unconfirmed" and out["goal_id"] == "unknown"
    assert err == UNKNOWN and fake.names() == ["aspirations-add-goal.sh"]


def test_a_wrapper_that_hangs_comes_back_as_an_unknown_write(monkeypatch):
    def hang(*args, **kwargs):
        raise wdf.subprocess.TimeoutExpired(args[0], kwargs["timeout"])
    monkeypatch.setattr(wdf.subprocess, "run", hang)
    rc, out, err = wdf.run_wrapper("evolution-log-append.sh", [], "{}")
    assert rc == 124 and out == "" and "WRITE OUTCOME UNKNOWN" in err


# --- premise_carry tests () ---


def test_premise_carry_wires_blocked_by_edge_on_origin(capsys):
    """A judged goal carrying premise_carry files AND adds the new goal to the
    origin's blocked_by, then appends a progress note. The origin's chain can
    then see and boost the dependent."""
    fake = Fake(query=(0, json.dumps([{"id": "g-042-07", "blocked_by": []}]), ""))
    rc, out, err = run(fake, judged(premise_carry="g-042-07"),
                       ["--type", "fix", "--tag", "g-042-07-retry"], capsys)
    assert rc == 0 and out["result"] == "filed" and out["goal_id"] == "g-042-11"
    assert out.get("premise_edge") == "ok" and err == ""
    # Verify the call sequence: add-goal, then query origin, update origin blocked_by,
    # append progress note, then log row.
    assert fake.names() == ["aspirations-add-goal.sh", "aspirations-query.sh",
                            "aspirations-update-goal.sh", "goal-field-append.sh",
                            "evolution-log-append.sh"]
    # The update-goal call carries the merged blocked_by with the new goal id.
    update_call = fake.calls[2]
    assert update_call[0] == "aspirations-update-goal.sh"
    assert update_call[1] == ["g-042-07", "blocked_by", json.dumps(["g-042-11"])]
    # The progress note names the filed goal.
    append_call = fake.calls[3]
    assert append_call[0] == "goal-field-append.sh"
    assert "g-042-11" in append_call[1][-1]  # the note text is the last arg


def test_a_goal_that_an_open_goal_waits_for_is_committed_at_any_priority(capsys):
    """The wired origin cannot go on while the new goal is parked, so the edge and the head that
    intake commits come together. Read through the real door."""
    from gates.intake_route import load_config, route_intake
    config = load_config(PROJECT_ROOT)
    for extra, kind, status in (({"premise_carry": "g-042-07"}, "unblock", "pending"),
                                ({}, "maintain", "candidate")):
        _, out, _ = run(Fake(), judged(**extra), ["--type", "dependency", "--tag", "t", "--dry-run"], capsys)
        assert (out["goal"]["priority"], out["goal"]["origin_signal"]) == ("MEDIUM", f"{kind}:t")
        assert route_intake(out["goal"], config=config, user_context=False) == status


def test_premise_carry_appends_to_existing_blocked_by(capsys):
    """When the origin already has blocked_by entries, the new goal is appended,
    not replacing the existing list."""
    fake = Fake(query=(0, json.dumps([{"id": "g-042-07", "blocked_by": ["g-001-01"]}]), ""))
    rc, out, _ = run(fake, judged(premise_carry="g-042-07"),
                     ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 0 and out["result"] == "filed"
    update_call = fake.calls[2]
    # The merged blocked_by is the third positional arg (args[2]), not stdin.
    sent_bb = json.loads(update_call[1][2])
    assert "g-001-01" in sent_bb and "g-042-11" in sent_bb


def test_premise_carry_dedup_skips_update_when_already_present(capsys):
    """When the new goal id is already in the origin's blocked_by, no update call
    is made (dedup), but the progress note still lands."""
    fake = Fake(query=(0, json.dumps([{"id": "g-042-07", "blocked_by": ["g-042-11"]}]), ""))
    rc, out, _ = run(fake, judged(premise_carry="g-042-07"),
                     ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 0 and out["result"] == "filed"
    # No aspirations-update-goal.sh call (dedup), but goal-field-append.sh still fires.
    assert "aspirations-update-goal.sh" not in fake.names()
    assert "goal-field-append.sh" in fake.names()


def test_no_premise_carry_means_no_edge_wiring(capsys):
    """Negative control: a judged goal WITHOUT premise_carry files normally and
    makes no query/update/append calls for edge wiring."""
    fake = Fake()
    rc, out, _ = run(fake, judged(), ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 0 and out["result"] == "filed"
    # Only the two standard calls: add-goal and log.
    assert fake.names() == ["aspirations-add-goal.sh", "evolution-log-append.sh"]
    assert "premise_edge" not in out


def test_premise_carry_null_is_accepted(capsys):
    """premise_carry: null is the same as omitting it — no edge wiring."""
    fake = Fake()
    rc, out, _ = run(fake, judged(premise_carry=None),
                     ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 0 and out["result"] == "filed"
    assert fake.names() == ["aspirations-add-goal.sh", "evolution-log-append.sh"]


def test_premise_carry_not_sent_to_add_goal(capsys):
    """premise_carry is popped from the goal before sending to add-goal.sh,
    so the gated writer never sees an unknown field."""
    fake = Fake()
    run(fake, judged(premise_carry="g-042-07"), ["--type", "fix", "--tag", "t"], capsys)
    sent = json.loads(fake.calls[0][2])
    assert "premise_carry" not in sent


def test_premise_carry_edge_failure_is_advisory(capsys):
    """When the blocked_by update fails, the filing still succeeds (rc=0) and
    the failure is reported in the output but does not change the exit code."""
    fake = Fake(update=(1, "", "[update-goal] daemon unreachable\n"))
    rc, out, err = run(fake, judged(premise_carry="g-042-07"),
                       ["--type", "fix", "--tag", "t"], capsys)
    assert rc == 0 and out["result"] == "filed"  # filing succeeded
    assert "premise_edge" in out and "failed" in out["premise_edge"]
    assert "daemon unreachable" in err  # stderr passed through
