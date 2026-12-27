"""iteration-open contract pins ().

WHAT THESE PIN, AND WHY EACH ONE EXISTS

iteration-open is a loop-ENTRY battery: it composes other batteries and reports.
Its failure mode is not crashing -- it is reporting a clean entry when it did not
actually look. Every pin below targets that class, not happy-path plumbing:

  * the lane count is DERIVED from the tier table, so a lane added there is a
    loud diff here rather than a silent omission (the goal's own check);
  * a zero-row parse RAISES instead of rendering as "0 lanes, all clean";
  * a stage rc != 0 is PRINTED, never swallowed (the goal's other check);
  * `status` and `completeness` stay ORTHOGONAL -- a blind stage can never render
    as an all-clear (guard-4093, the same aggregation the always-run battery pins);
  * a worker Body does NOT write the agent-wide meter stamps, because `end`
    unlinks a syncable file the reducer is using.

The runner is injected everywhere, so no test shells out: these are contract pins
on the aggregation, not an integration test of the composed batteries (each of
those owns its own suite).
"""
import ast          # : the self-audit pin at the end of this file
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import importlib.util

import finding_ledger as fl  # : the unchanged-since ledger pins at the end

_spec = importlib.util.spec_from_file_location(
    "iteration_open", SCRIPTS / "iteration-open.py"
)
io_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(io_mod)


TABLE = """
Some preamble prose that must not be parsed as a row.

| Phase | Sweep name (for `meter check`) | Tier | Invocation (exact) |
|---|---|---|---|
| 0-pre | tree-debt-gate | always-run | dispatched by battery |
| 0-pre2 | experience-archival-gate | always-run | same battery |
| 0-pre2.5 | evolution-finalize-gate | always-run | same battery |
| 0-pre3 | fresh-eyes-code-gate | always-run | same battery |
| 0.5b.1b | inbox-alert-age-check | always-run | `bash x.sh --apply` |
| 0.5b.1c | user-blocker-escalation-check | always-run | `bash y.sh --apply` |
| 0.5b.2 | dependency-timeout-check | always-run | `bash z.sh --apply` |
| 0.5b.2b | handoff-aging-check | always-run | `bash w.sh --apply` |
| 0.5g.7 | completed-not-closed-drain | always-run | `bash v.sh --json` |
| 0.5.0 | precheck-eval | medium | `bash e.sh run-all` |
| 0.5b.6 | parent-supersession-sweep | deferrable | `bash q.sh sweep --apply` |

Trailing prose.
"""


@pytest.fixture()
def table(tmp_path):
    p = tmp_path / "SKILL.md"
    p.write_text(TABLE, encoding="utf-8")
    return str(p)


@pytest.fixture(autouse=True)
def _no_ambient_precheck_policy(monkeypatch):
    """An UNSET ambient switch is not hermetic (rb-5428): a box whose environment
    already carries the skip policy would turn every verdict pin below into `skip`.
    A pin that wants the policy sets it itself."""
    monkeypatch.delenv(io_mod._PRECHECK_SKILL_POLICY_ENV, raising=False)


def make_runner(responses, record=None):
    """(argv, timeout) -> (rc, stdout, elapsed_ms, err). `responses` is keyed on
    the script name (argv[0]); the default is a clean empty battery report.

    THE SELECTOR GETS ITS OWN DEFAULT, and it is not cosmetic (g-115-9528).
    goal-selector.sh emits a ranked LIST, not a battery {findings, blind}
    dict, so under the single shared default every test that did not
    override it ran with _selection() erroring "expected a list, got dict".
    That was INVISIBLE while a failed selection could not reach
    report["blind"] -- the very defect this goal fixes -- so the fixture
    named "a clean run" was never one. Fixing the fixture is what makes the
    completeness assertions mean what their names say.
    """
    def runner(argv, timeout):
        if record is not None:
            record.append(list(argv))
        if argv[0] == "goal-selector.sh":
            r = responses.get(argv[0], (0, "[]", None))
        else:
            r = responses.get(argv[0], (0, json.dumps({"findings": [], "blind": []}), None))
        rc, out, err = r
        return rc, out, 5, err
    return runner


# --- the lane registry is DERIVED, never copied ------------------------------

def test_lane_count_comes_from_the_table_not_a_copy(table):
    rows = io_mod.parse_tier_table(table)
    assert len(rows) == 11, "one row per tier-tagged table line, prose excluded"
    assert {r["tier"] for r in rows} == {"always-run", "medium", "deferrable"}


def test_a_lane_added_to_the_table_appears_without_editing_this_script(table, tmp_path):
    """The loud-diff property. If this ever fails, someone has copied the registry
    into Python and the goal's `count == table row count` check is now vacuous."""
    before = len(io_mod.parse_tier_table(table))
    p = Path(table)
    p.write_text(
        p.read_text(encoding="utf-8").replace(
            "Trailing prose.",
            "| 0.5z | brand-new-sweep | deferrable | `bash new.sh` |\nTrailing prose.",
        ),
        encoding="utf-8",
    )
    assert len(io_mod.parse_tier_table(table)) == before + 1


def test_zero_row_parse_raises_instead_of_reading_as_an_empty_registry(tmp_path):
    """guard-1641/2421: an empty registry that renders as 'all clean' is the
    unreachable-vs-empty collapse this whole battery exists to avoid."""
    p = tmp_path / "SKILL.md"
    p.write_text("# no table here at all\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ZERO rows"):
        io_mod.parse_tier_table(str(p))


def test_dry_run_exits_nonzero_when_the_registry_is_unreadable(tmp_path, capsys):
    """--dry-run is a VERIFICATION mode, so it must be able to FAIL. A check that
    always exits 0 proves nothing (the g-335-1282 `grep -qv` defect)."""
    p = tmp_path / "SKILL.md"
    p.write_text("nothing\n", encoding="utf-8")
    assert io_mod.dry_run(as_json=True, md_path=str(p)) == 1


def test_dry_run_marks_unwired_lanes_rather_than_hiding_them(table, capsys):
    io_mod.dry_run(as_json=True, md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert d["lane_count"] == 11
    # 11 of 11 since  (strangler step 3): the fixture's one deferrable row is
    # parent-supersession-sweep, which the deferrable-battery stage now covers. (It was
    # 10 after  wired the medium tier -- precheck-eval -- and the same change
    # added world-script-crlf-check to the always-run `covers`, a lane this fixture
    # table does not contain. Attribute counts to the lane that actually moved them.)
    assert d["wired_count"] == 11, "always-run + medium + deferrable are dispatched"
    assert [l["sweep"] for l in d["lanes"] if not l["wired"]] == []


# --- a non-zero rc is PRINTED, never swallowed (the goal's explicit check) ----

def test_stage_rc_nonzero_is_printed_in_the_table(table, capsys):
    runner = make_runner({
        "precheck-sentinel-battery.sh": (1, json.dumps({"findings": [], "blind": []}), None),
    })
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    line = [l for l in out.splitlines() if l.startswith("sentinel-battery")]
    assert line and " 1 " in line[0], f"rc=1 must appear in the stage table: {line}"


def test_timeout_renders_as_rc_124_and_a_blind_stage(table, capsys):
    runner = make_runner({
        "precheck-always-run-battery.sh": (124, "", "always-run: timeout after 180s"),
    })
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    assert "124" in out, "the shell timeout convention must be visible in the table"
    assert "BLIND" in out


def test_unparseable_stage_output_is_blind_not_clean(table, capsys):
    """A battery that broke or changed shape did not report 'nothing'; it reported
    nothing WE COULD READ. Folding that into a zero is the defect."""
    runner = make_runner({"precheck-sentinel-battery.sh": (0, "not json", None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert d["completeness"] == "partial"
    assert any(b["stage"] == "sentinel-battery" for b in d["blind"])


# --- guard-4093: status and completeness are ORTHOGONAL ----------------------

def test_blind_stage_with_no_findings_never_renders_as_an_all_clear(table, capsys):
    runner = make_runner({"precheck-sentinel-battery.sh": (0, "", "spawn failed")})
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    assert "NO FINDINGS REACHED" in out
    assert "UNREACHABLE, not clean" in out
    assert "all dispatched lanes clean" not in out


def test_clean_run_says_clean_only_when_completeness_is_complete(table, capsys):
    io_mod.run(runner=make_runner({}), md_path=table)
    out = capsys.readouterr().out
    assert "no findings; all dispatched lanes clean" in out
    assert "UNREACHABLE" not in out


def test_findings_and_blindness_are_reported_together_not_collapsed(table, capsys):
    runner = make_runner({
        "precheck-always-run-battery.sh": (0, json.dumps(
            {"findings": [{"name": "handoff-aging-check", "detail": ["candidate_count=11"]}],
             "blind": []}), None),
        "precheck-sentinel-battery.sh": (0, "", "spawn failed"),
    })
    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert d["status"] == "findings" and d["completeness"] == "partial", (
        "status answers 'found anything', completeness answers 'saw everything' — "
        "they are independent and must never be folded into one verdict"
    )


# --- the worker/reducer meter split ------------------------------------------

def test_worker_body_does_not_write_the_agent_wide_meter(table, monkeypatch, capsys):
    """`meter end` UNLINKS a syncable agent-wide file. A worker Body calling it
    would destroy the reducer's in-flight meter session cross-box."""
    monkeypatch.setenv("BODY_ROLE", "worker")
    calls = []
    io_mod.run(runner=make_runner({}, record=calls), md_path=table)
    assert not any(a[0] == "aspirations-precheck-budget-meter.sh" for a in calls), \
        "a worker Body must never invoke the agent-wide budget meter"
    assert "METER: stamps SKIPPED" in capsys.readouterr().out, \
        "the skip must be visible, not silent (guard-1760)"


def test_reducer_writes_both_meter_stamps(table, monkeypatch):
    """The complement (guard-2783: a role-conditional behaviour states both sides).
    precheck-gap-check reads exactly these two stamps."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    calls = []
    io_mod.run(runner=make_runner({}, record=calls), md_path=table)
    meter = [a for a in calls if a[0] == "aspirations-precheck-budget-meter.sh"]
    assert [a[1] for a in meter] == ["start", "end"]


def test_reducer_end_keeps_the_metering_window_open(table, monkeypatch):
    """: the `end` MUST carry --keep-state.

    A BARE `end` unlinks the agent-wide state file. The 23 deferrable
    `meter check` calls that consult it live in aspirations-precheck-digest*.md
    and execute in the LLM's own turns, AFTER run() has returned -- so a bare
    end closes the window before any of them can read the zone, and every one
    fails open to `run`. That is the defect this goal names: the meter's only
    remaining drop path, inert. guard-2832 measured the signature independently
    (92 precheck-end records, zone `fresh` on all 92).

    Pinned as the FLAG rather than the op because the op alone was ALREADY
    correct while the behaviour was broken -- the sibling test above passes in
    both regimes, so it cannot catch this (rb-8963: once the shape is callable,
    pin the behaviour). Deleting the `end` call instead would fix the window and
    regress the stamp precheck-gap-check reads from ~100% back to 82%.
    """
    monkeypatch.setenv("BODY_ROLE", "reducer")
    calls = []
    io_mod.run(runner=make_runner({}, record=calls), md_path=table)
    ends = [a for a in calls
            if a[0] == "aspirations-precheck-budget-meter.sh" and a[1] == "end"]
    assert len(ends) == 1, "exactly one meter end per run, got %d" % len(ends)
    assert "--keep-state" in ends[0], (
        "iteration-open must close with `end --keep-state`; a bare end unlinks "
        "the state file before precheck's deferrable checks run (g-115-9009). "
        "argv was: %r" % (ends[0],)
    )


# --- apply pass-through ------------------------------------------------------

def test_apply_reaches_only_the_stage_that_declares_it(table, monkeypatch):
    """orchestrator-entry-battery is READ-ONLY by contract; handing it --apply
    would silently break that contract."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    calls = []
    io_mod.run(apply=True, runner=make_runner({}, record=calls), md_path=table)
    by_script = {a[0]: a for a in calls}
    assert "--apply" in by_script["precheck-always-run-battery.sh"]
    assert "--apply" not in by_script["orchestrator-entry-battery.sh"]
    assert "--apply" not in by_script["precheck-sentinel-battery.sh"]


# --- the terminal imperative -------------------------------------------------

def test_terminal_line_is_the_next_action_imperative(table, capsys):
    """Mirrors iteration-close's `═══ ITERATION COMPLETE ═══` imperative — the
    line that has to survive summarization for the entry to be re-derivable."""
    io_mod.run(runner=make_runner({}), md_path=table)
    lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
    assert lines[-1].startswith("[iteration-open] NEXT ACTION REQUIRED:")


def test_imperative_routes_through_select_before_execute(table, capsys):
    """The imperative is the chain the reducer actually follows, and until
    2026-09-03 it read "claim from SELECTION and enter execution —
    Skill(aspirations-execute)". A reducer read SELECTION as the candidates this
    battery prints and never invoked aspirations-select (measured downstream: 6
    consecutive precheck-led iterations, 0 select invocations, 5 tagged insight
    triggers unread). Directive ack/honor, the insight-trigger scan,
    self-abstention and the deviation check live only in that Skill, so the
    chain must name it, between the precheck tail and execute."""
    io_mod.run(runner=make_runner({}), md_path=table)
    last = [l for l in capsys.readouterr().out.splitlines() if l.strip()][-1]
    sel = last.find("Skill(aspirations-select)")
    exe = last.find("Skill(aspirations-execute)")
    assert sel != -1 and exe != -1, last
    assert sel < exe, last
    assert "claim from SELECTION" not in last


# --- the precheck SKILL load is a verdict, not a habit () --------------
#
# Every table lane runs in the entry, so Skill(aspirations-precheck) (~34k tokens a
# load) is due only for the residue the table does not hold. `skip` must be EARNED:
# a clean complete entry AND a recent stamp left by the skill itself. Every other
# state, every doubt included, is `required` -- the digest's old unconditional
# behaviour -- so these pins are mostly the many ways to be wrong toward `skip`.

def _wired_table(tmp_path, extra=()):
    """A tier table whose every row some stage covers, so not_yet_wired_count is 0.
    The shared `table` fixture carries rows no stage dispatches, which is itself a
    reason for `required`."""
    names = sorted({n for s in io_mod.STAGES for n in s["covers"]}) + list(extra)
    rows = "\n".join("| 0-t | %s | always-run | via battery |" % n for n in names)
    p = tmp_path / "SKILL-wired.md"
    p.write_text("| Phase | Sweep | Tier | Invocation |\n|---|---|---|---|\n" + rows + "\n",
                 encoding="utf-8")
    return str(p)


def _stamp(minutes_ago):
    """wm-read.sh's answer for a consolidation_health slot whose SKILL stamp is `minutes_ago` old.
    The snapshot's own `computed_at` is deliberately fresh: the stage refreshes it every entry
    (g-115-9270), so it must never be what the verdict reads."""
    t = io_mod._dt.datetime.now() - io_mod._dt.timedelta(minutes=minutes_ago)
    now = io_mod._dt.datetime.now().isoformat(timespec="seconds")
    return {"wm-read.sh": (0, json.dumps({"computed_at": now,
                                          "skill_stamp_at": t.isoformat(timespec="seconds")}), None)}


def _precheck_verdict(tmp_path, responses, capsys, extra_lanes=()):
    io_mod.run(as_json=True, runner=make_runner(responses),
               md_path=_wired_table(tmp_path, extra_lanes))
    return json.loads(capsys.readouterr().out)["precheck_skill"]


def test_a_clean_complete_entry_with_a_fresh_stamp_skips_the_precheck_skill(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _precheck_verdict(tmp_path, _stamp(5), capsys)
    assert v["verdict"] == "skip", v
    assert set(v) == {"verdict", "reasons", "stamp_age_min", "max_age_min"}
    assert v["stamp_age_min"] == pytest.approx(5, abs=1)
    assert v["max_age_min"] == io_mod._PRECHECK_SKILL_MAX_AGE_MIN
    assert v["reasons"] and "entry clean and complete" in v["reasons"][0]


@pytest.mark.parametrize("responses, fragment", [
    (_stamp(io_mod._PRECHECK_SKILL_MAX_AGE_MIN + 15), "the skill last ran"),
    ({"wm-read.sh": (0, "null\n", None)}, "empty or carries no skill_stamp_at"),
    ({"wm-read.sh": (0, json.dumps({"active_count": 3}), None)}, "no skill_stamp_at"),
    # A day ahead: these values are built at COLLECTION, which can run many
    # minutes before the test does, so a small offset is already past by then.
    (_stamp(-24 * 60), "in the future"),
    ({"wm-read.sh": (3, "", None)}, "rc=3"),
    ({"wm-read.sh": (124, "", "wm-read.sh: timeout after 30s")}, "stamp unreadable"),
    ({"wm-read.sh": (0, "no daemon\n", None)}, "not JSON"),
    ({"wm-read.sh": (0, json.dumps({"skill_stamp_at": "yesterday"}), None)}, "unparseable"),
], ids=["stale", "absent-slot", "no-timestamp-key", "future", "reader-rc",
        "reader-timeout", "reader-prose", "garbled-timestamp"])
def test_every_doubt_about_the_stamp_falls_toward_loading_the_skill(
        tmp_path, capsys, monkeypatch, responses, fragment):
    """The stamp is the ONLY evidence the residue ran lately. An absent, stale,
    future-dated or unreadable one is a skill that may never have run -- the entry
    must then say `required`, and say which doubt it was."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _precheck_verdict(tmp_path, responses, capsys)
    assert v["verdict"] == "required", v
    assert any(fragment in r for r in v["reasons"]), (fragment, v)
    assert v["stamp_age_min"] is None or v["stamp_age_min"] > 0


def test_a_finding_makes_the_precheck_skill_required_despite_a_fresh_stamp(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    found = {"findings": [{"name": "x-gate", "detail": "sentinel set"}], "blind": []}
    v = _precheck_verdict(
        tmp_path, {**_stamp(1), "precheck-sentinel-battery.sh": (0, json.dumps(found), None)},
        capsys)
    assert v["verdict"] == "required" and any("finding" in r for r in v["reasons"]), v


def _verdict_of(findings, minutes_ago=1):
    """_precheck_skill_verdict over a synthetic, complete report whose only reason could be findings."""
    report = {"coverage": {"not_yet_wired_count": 0}, "findings": findings, "blind": [],
              "completeness": "complete", "candidates": {}}
    return io_mod._precheck_skill_verdict(report, make_runner(_stamp(minutes_ago)), env={})


def test_findings_the_ledger_collapses_leave_the_findings_reason_out(monkeypatch):
    """ matched pair, half one: a report whose only findings are collapsed UNCHANGED
    rows does not make the precheck skill due while the stamp is fresh."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _verdict_of([{"name": "a", "ledger": {"state": "unchanged"}},
                     {"name": "b", "ledger": {"state": "unchanged"}}])
    assert v["verdict"] == "skip", v


@pytest.mark.parametrize("extra", [
    {"name": "moved", "ledger": {"state": "changed"}},      # fingerprint moved: prints in full
    {"name": "aged", "ledger": {"state": "expired"}},       # past its bound: prints in full
    {"name": "cadence-entry"},                              # no ledger state: always prints in full
])
def test_a_finding_printed_in_full_puts_the_findings_reason_back(extra, monkeypatch):
    """Half two: one finding printed in full (or a cadence entry finding) keeps the verdict at required."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _verdict_of([{"name": "a", "ledger": {"state": "unchanged"}}, extra])
    assert v["verdict"] == "required", v
    assert any("1 finding(s) to dispose" in r and "1 more collapsed UNCHANGED" in r
               for r in v["reasons"]), v


def test_without_a_ledger_every_finding_still_counts(monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _verdict_of([{"name": "a"}, {"name": "b"}])
    assert v["verdict"] == "required" and "2 finding(s) to dispose" in v["reasons"][0], v


def test_a_blind_stage_makes_the_precheck_skill_required_despite_a_fresh_stamp(
        tmp_path, capsys, monkeypatch):
    """completeness, not status: a stage that could not be read is not a clean one
    (guard-4093), and the skill is the only reader left for what it would have shown."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _precheck_verdict(
        tmp_path, {**_stamp(1), "precheck-medium-battery.sh": (2, "", None)}, capsys)
    assert v["verdict"] == "required" and any("not read" in r for r in v["reasons"]), v


def test_an_undispatched_tier_table_lane_makes_the_precheck_skill_required(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _precheck_verdict(tmp_path, _stamp(1), capsys, extra_lanes=("a-lane-no-stage-runs",))
    assert v["verdict"] == "required" and any("not dispatched" in r for r in v["reasons"]), v


def test_an_all_blocked_queue_makes_the_precheck_skill_required(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    v = _precheck_verdict(
        tmp_path,
        {**_stamp(1), "goal-selector.sh": (0, json.dumps(ALL_BLOCKED_PAYLOAD), None)}, capsys)
    assert v["verdict"] == "required" and any("blocked" in r for r in v["reasons"]), v


# --- configuration can decline the load, and says what it overrode () -----
#
# The policy is DATA that every tree reads alike. A first version keyed the skip on an
# identity variable (MIND_AGENT) and would have fired on every promoted Mind: the seed
# export renames MIND_ to MIND_ and the staging hook stamps the result on every Bash
# call (rb-11257, guard-5584). The pins below hold that mistake out as well as the
# policy in.

def test_the_skip_policy_declines_the_load_over_every_doubt(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv(io_mod._PRECHECK_SKILL_POLICY_ENV, "skip")
    found = {"findings": [{"name": "x-gate", "detail": "sentinel set"}], "blind": []}
    v = _precheck_verdict(
        tmp_path, {**_stamp(io_mod._PRECHECK_SKILL_MAX_AGE_MIN + 40),
                   "precheck-sentinel-battery.sh": (0, json.dumps(found), None)}, capsys)
    assert v["verdict"] == "skip" and v["policy"] == "skip", v
    assert io_mod._PRECHECK_SKILL_POLICY_ENV in v["reasons"][0], v
    assert "finding" in v["reasons"][1] and "the skill last ran" in v["reasons"][1], v


def test_a_clean_entry_under_the_skip_policy_names_the_policy_and_no_doubts(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv(io_mod._PRECHECK_SKILL_POLICY_ENV, "skip")
    v = _precheck_verdict(tmp_path, _stamp(5), capsys)
    assert v["verdict"] == "skip" and v["policy"] == "skip", v
    assert len(v["reasons"]) == 1 and "declined by configuration" in v["reasons"][0], v


@pytest.mark.parametrize("value", ["SKIP", "  skip  ", "Skip"])
def test_the_skip_policy_ignores_case_and_padding(tmp_path, capsys, monkeypatch, value):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv(io_mod._PRECHECK_SKILL_POLICY_ENV, value)
    v = _precheck_verdict(tmp_path, _stamp(io_mod._PRECHECK_SKILL_MAX_AGE_MIN + 15), capsys)
    assert v["verdict"] == "skip" and v["policy"] == "skip", v


@pytest.mark.parametrize("value", ["true", "1", "never", "skip-it"])
def test_a_value_that_is_not_the_defined_policy_is_named_and_loads_the_skill(
        tmp_path, capsys, monkeypatch, value):
    """A typo must be visible, not a quiet fallback: this entry is clean with a fresh
    stamp, the one state that would otherwise skip."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv(io_mod._PRECHECK_SKILL_POLICY_ENV, value)
    v = _precheck_verdict(tmp_path, _stamp(1), capsys)
    assert v["verdict"] == "required" and "policy" not in v, v
    assert any(io_mod._PRECHECK_SKILL_POLICY_ENV in r and repr(value) in r
               for r in v["reasons"]), v


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_or_blank_policy_leaves_the_earned_verdict_exactly_as_it_was(
        tmp_path, capsys, monkeypatch, value):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    if value is not None:
        monkeypatch.setenv(io_mod._PRECHECK_SKILL_POLICY_ENV, value)
    fresh = _precheck_verdict(tmp_path, _stamp(5), capsys)
    assert fresh["verdict"] == "skip", fresh
    assert set(fresh) == {"verdict", "reasons", "stamp_age_min", "max_age_min"}, fresh
    assert "entry clean and complete" in fresh["reasons"][0], fresh
    stale = _precheck_verdict(
        tmp_path, _stamp(io_mod._PRECHECK_SKILL_MAX_AGE_MIN + 15), capsys)
    assert stale["verdict"] == "required" and "policy" not in stale, stale


def test_no_identity_variable_can_stand_in_for_the_policy(tmp_path, capsys, monkeypatch):
    """The mistake this policy replaced. MIND_AGENT is every promoted Mind's agent
    name, so nothing about an agent, session, harness or deployment name may change
    the verdict (rb-11257: the framework does not detect which one runs it)."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    for name in ("MIND_AGENT", "MIND_AGENT", "MIND_SID", "MIND_SID",
                 "ZAKCODE_SESSION", "CLAUDECODE"):
        monkeypatch.setenv(name, "x")
    stale = _precheck_verdict(
        tmp_path, _stamp(io_mod._PRECHECK_SKILL_MAX_AGE_MIN + 15), capsys)
    assert stale["verdict"] == "required" and "policy" not in stale, stale
    fresh = _precheck_verdict(tmp_path, _stamp(5), capsys)
    assert fresh["verdict"] == "skip" and "policy" not in fresh, fresh


def test_the_policy_name_survives_the_seed_rename_unchanged():
    """Dev, staging and production must spell the knob alike. The seed export renames
    MIND_ identifiers to MIND_ (rule G2), so a name carrying either prefix would be
    two names, and a recipe written against one would set nothing on the other."""
    name = io_mod._PRECHECK_SKILL_POLICY_ENV
    assert "AYOAI" not in name and "MIND_" not in name, name


def test_a_policy_skip_is_printed_above_an_imperative_that_forbids_the_load(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv(io_mod._PRECHECK_SKILL_POLICY_ENV, "skip")
    io_mod.run(runner=make_runner(_stamp(120)), md_path=_wired_table(tmp_path))
    lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
    printed = [l for l in lines if l.startswith("[iteration-open] PRECHECK-SKILL: skip")]
    assert printed and io_mod._PRECHECK_SKILL_POLICY_ENV in printed[0], lines
    assert "do NOT load Skill(aspirations-precheck)" in lines[-1], lines[-1]


def test_a_verdict_that_raises_is_required_and_names_the_exception(
        tmp_path, capsys, monkeypatch):
    """Fail-open AND loud (guard-1977). A silent pass here would be a skip by default."""
    monkeypatch.setenv("BODY_ROLE", "reducer")

    def boom(report, runner, now=None):
        raise RuntimeError("stamp reader exploded")

    monkeypatch.setattr(io_mod, "_precheck_skill_verdict", boom)
    v = _precheck_verdict(tmp_path, _stamp(1), capsys)
    assert v["verdict"] == "required"
    assert any("RuntimeError" in r and "stamp reader exploded" in r for r in v["reasons"]), v


def test_a_skip_verdict_is_printed_above_an_imperative_that_forbids_the_load(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    io_mod.run(runner=make_runner(_stamp(5)), md_path=_wired_table(tmp_path))
    lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
    last = lines[-1]
    assert last.startswith("[iteration-open] NEXT ACTION REQUIRED:"), last
    verdict_at = [i for i, l in enumerate(lines)
                  if l.startswith("[iteration-open] PRECHECK-SKILL: skip")]
    assert verdict_at and verdict_at[0] < len(lines) - 1, "the verdict sits ABOVE the imperative"
    assert "do NOT load Skill(aspirations-precheck)" in last, last
    assert last.find("Skill(aspirations-select)") < last.find("Skill(aspirations-execute)"), last


def test_a_required_verdict_puts_the_precheck_skill_before_select_before_execute(
        tmp_path, capsys, monkeypatch):
    """The chain the reducer follows is the printed one (rb-10068): when the skill is
    due, the imperative must name it, and in order."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    io_mod.run(runner=make_runner(_stamp(120)), md_path=_wired_table(tmp_path))
    out = capsys.readouterr().out
    last = [l for l in out.splitlines() if l.strip()][-1]
    pre = last.find("Skill(aspirations-precheck)")
    sel = last.find("Skill(aspirations-select)")
    exe = last.find("Skill(aspirations-execute)")
    assert -1 not in (pre, sel, exe) and pre < sel < exe, last
    assert "do NOT load" not in last, last
    assert "[iteration-open] PRECHECK-SKILL: required" in out


def test_a_worker_body_gets_no_verdict_and_makes_no_stamp_read(tmp_path, capsys, monkeypatch):
    """A worker runs no precheck (its imperative already says so). A verdict would
    be an instruction to a Body that has no precheck leg."""
    monkeypatch.setenv("BODY_ROLE", "worker")
    calls = []
    io_mod.run(as_json=True, runner=make_runner(_stamp(1), record=calls),
               md_path=_wired_table(tmp_path))
    assert "precheck_skill" not in json.loads(capsys.readouterr().out)
    assert not any(a[0] == "wm-read.sh" for a in calls), calls


def test_the_digest_defers_the_precheck_skill_to_the_printed_verdict():
    """Two surfaces naming one chain must name the SAME chain (rb-10068): the script
    now decides whether the skill is in it, so the digest may not say `always`."""
    digest = (SCRIPTS.parent / "config" / "aspirations-loop-digest.md").read_text(encoding="utf-8")
    line = next(l for l in digest.splitlines() if "Skill(aspirations-precheck)" in l)
    assert "NEXT ACTION" in line, line


def test_the_skill_stamp_has_exactly_one_setter_and_it_is_the_skill():
    """The whole verdict rests on `consolidation_health.skill_stamp_at` meaning "the skill
    reached Phase 0.5". A second setter (a battery, a hook, a cadence script) would
    keep the stamp fresh while the residue never ran -- `skip` forever, silently. So
    the setter set is pinned: the precheck SKILL.md's `--write` call and nothing else.
    The snapshot REFRESH is a second dispatch site (the stage, g-115-9270), and it must
    reach the script through `--stage`, which never sets the stamp."""
    root = SCRIPTS.parent.parent
    needle = ("consolidation-health.sh --write", "consolidation-health.py --write")
    hits = set()
    for pattern in ("core/scripts/*.sh", "core/scripts/*.py", "core/config/*.md",
                    "core/config/conventions/*.md", ".claude/skills/*/SKILL.md"):
        for f in root.glob(pattern):
            if f.name.startswith("consolidation-health."):
                continue
            if any(n in f.read_text(encoding="utf-8", errors="replace") for n in needle):
                hits.add(str(f.relative_to(root)).replace("\\", "/"))
    assert hits == {".claude/skills/aspirations-precheck/SKILL.md"}, hits
    stage = next(s for s in io_mod.STAGES if s["script"] == "consolidation-health.sh")
    assert "--stage" in stage["args"] and "--write" not in stage["args"], stage["args"]


def test_a_fresh_snapshot_without_a_skill_stamp_still_requires_the_skill(tmp_path, capsys):
    """The stage keeps `computed_at` fresh on every entry. A verdict that read it would
    say `skip` on a box whose skill never ran; the missing stamp must read as a doubt."""
    now = io_mod._dt.datetime.now().isoformat(timespec="seconds")
    v = _precheck_verdict(
        tmp_path, {"wm-read.sh": (0, json.dumps({"computed_at": now}), None)}, capsys)
    assert v["verdict"] == "required", v
    assert any("skill_stamp_at" in r for r in v["reasons"]), v["reasons"]


def test_the_consolidation_health_stage_is_registered_and_covers_no_tier_table_lane():
    """Phase 0.5 is not a tier-table row, so the stage must not claim one: a `covers` entry
    here would count a lane as dispatched that the table never listed."""
    stage = next(s for s in io_mod.STAGES if s["key"] == "consolidation-health")
    assert stage["covers"] == () and stage["apply_flag"] is True


def test_the_stamp_is_read_from_the_slot_the_skill_writes(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    calls = []
    io_mod.run(as_json=True, runner=make_runner(_stamp(1), record=calls),
               md_path=_wired_table(tmp_path))
    capsys.readouterr()
    reads = [a for a in calls if a[0] == "wm-read.sh"]
    assert reads == [["wm-read.sh", "consolidation_health", "--json"]], reads


def test_selector_error_surfaces_rather_than_reading_as_zero_candidates(table, capsys):
    """goal-selector.sh's wrapper already fails loud on the  silent-empty
    signature; this battery must not paper over it with a comfortable 0."""
    runner = make_runner({"goal-selector.sh": (0, "not json", None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert d["candidates"]["count"] is None
    assert "unparseable" in d["candidates"]["error"]
    assert "selector" in d.get("error", "")


# --- fail-open: entry must never be blocked ----------------------------------

def test_every_stage_failing_still_exits_zero(table):
    """An entry gate that can refuse entry is worse than the drift it corrects."""
    runner = make_runner({
        "orchestrator-entry-battery.sh": (2, "", "boom"),
        "precheck-sentinel-battery.sh": (2, "", "boom"),
        "precheck-always-run-battery.sh": (2, "", "boom"),
        "goal-selector.sh": (2, "", "boom"),
    })
    assert io_mod.run(runner=runner, md_path=table) == 0


def test_unreadable_registry_still_runs_the_stages(table, tmp_path, capsys):
    """Losing the lane INVENTORY must not lose the lane EXECUTION -- the stages
    are what actually protect the loop; coverage reporting is commentary."""
    calls = []
    bad = tmp_path / "gone.md"
    io_mod.run(as_json=True, runner=make_runner({}, record=calls), md_path=str(bad))
    d = json.loads(capsys.readouterr().out)
    assert d["coverage"] is None
    assert any(b["name"] == "lane-registry" for b in d["blind"])
    assert {a[0] for a in calls} >= {
        "orchestrator-entry-battery.sh",
        "precheck-sentinel-battery.sh",
        "precheck-always-run-battery.sh",
    }


# --- the wrapper's mode-dependent exit code ----------------------------------

def test_wrapper_preserves_dry_run_rc_but_fails_open_in_run_mode(tmp_path):
    """The wrapper forces exit 0 for loop entry and PRESERVES it for --dry-run.
    Collapsing the two would make the verification check unable to fail."""
    from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

    bad = tmp_path / "nope.md"
    # .as_posix() throughout, never str(Path) — bash silently strips the
    # backslashes of a str(WindowsPath) (guard-581).
    # : the report path MUST be redirected here too. The wrapper's
    # persisted copy runs BEFORE the --dry-run branch returns, so this site was
    # truncating the live /tmp/iteration-open-report-<agent>.log of whatever agent
    # the suite ran under. Re-deriving the invocation list by grep (this goal's
    # outcome 1) is what surfaced this site: the filing description named only
    # three, and this is the fourth.
    dry = subprocess.run(
        [BASH, (SCRIPTS / "iteration-open.sh").as_posix(), "--dry-run",
         "--tier-table", bad.as_posix()],
        capture_output=True, text=True, timeout=120,
        env=dict(os.environ,
                 ITERATION_OPEN_REPORT_PATH=(tmp_path / "report.log").as_posix()),
    )
    assert dry.returncode == 1, "an unreadable registry must FAIL the dry-run check"
    assert "unreadable" in (dry.stderr or "")


def test_wrapper_calls_a_silent_run_blind_instead_of_passing_it_off_as_clean(tmp_path):
    """rc=0 with ZERO stdout is the one failure this wrapper cannot otherwise see.

    _emit() prints the STAGE table unconditionally, so zero stdout PROVES the
    report was never emitted -- yet run mode forces exit 0, which makes silence
    indistinguishable from "ran clean" to a caller whose SKILL.md says to dispose
    what it prints. Measured on foxtrot (laptop-host, WSL2 6.18.33.2)
    2026-08-21: `--apply` returned rc=0 / 0 bytes / ~370s while the standalone
    fallback returned two real findings minutes later, and the run was read as an
    all-clear. Not reproducible on cc-07 (Linux 6.8.0-137-generic); root cause is
    NOT established, so what is pinned here is that the failure is LOUD, not that
    it is cured (guard-4093 / guard-1715).

    The stub-sibling shape is required, not incidental: the wrapper resolves
    iteration-open.py from its OWN dirname, so copying it beside a stub is the
    only way to force a silent run without touching the real script.
    """
    from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

    wrapper = tmp_path / "iteration-open.sh"
    wrapper.write_bytes((SCRIPTS / "iteration-open.sh").read_bytes())
    stub = tmp_path / "iteration-open.py"

    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    # : redirect the report path — see _stub_wrapper's docstring below.
    _env = dict(os.environ,
                ITERATION_OPEN_REPORT_PATH=(tmp_path / "report.log").as_posix())
    silent = subprocess.run(
        [BASH, wrapper.as_posix(), "--apply"],
        capture_output=True, text=True, timeout=120, env=_env,
    )
    assert silent.returncode == 0, "run mode must stay fail-open"
    assert "SILENT RUN" in silent.stdout
    assert "BLIND" in silent.stdout, "the warning must route the reader to the fallbacks"

    # NEGATIVE CONTROL. Without this half the assertion above would pass just as
    # happily against a wrapper that printed the warning unconditionally, which is
    # a detector that can never be wrong and therefore never useful (guard-3534).
    stub.write_text('print("STAGE  rc  elapsed  note")\n', encoding="utf-8")
    noisy = subprocess.run(
        [BASH, wrapper.as_posix(), "--apply"],
        capture_output=True, text=True, timeout=120, env=_env,
    )
    assert noisy.returncode == 0
    assert "SILENT RUN" not in noisy.stdout, "output present must never be called silent"


def _stub_wrapper(tmp_path):
    """Wrapper copied beside a stub .py, plus a private report path.

    The report path MUST be redirected: its default is keyed only by agent
    name, so a test running under a live agent's name would overwrite that
    agent's real iteration-open report.
    """
    from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

    wrapper = tmp_path / "iteration-open.sh"
    wrapper.write_bytes((SCRIPTS / "iteration-open.sh").read_bytes())
    report = tmp_path / "report.log"
    env = dict(os.environ, ITERATION_OPEN_REPORT_PATH=report.as_posix())
    return BASH, wrapper, tmp_path / "iteration-open.py", report, env


def test_truncated_but_nonempty_report_is_not_an_all_clear(tmp_path):
    """The zero-byte guard fires only at exactly 0, so a report that stopped
    part-way sails past it: a non-empty prefix at rc=0 is byte-indistinguishable
    from a short clean run, and run mode forces exit 0. g-115-10295 measured the
    consequence -- two consecutive iterations on cc-04 ran a healthy precheck and
    read a 213-byte stub as clean, twice, because 213 != 0.

    iteration-open.py ends every non-dry-run report with the NEXT ACTION
    imperative (pinned by test_terminal_line_is_the_next_action_imperative just
    above), so its ABSENCE is the discriminator the byte count cannot provide.
    """
    BASH, wrapper, stub, _report, env = _stub_wrapper(tmp_path)

    # A plausible-looking PREFIX: real stage lines, no terminal imperative.
    stub.write_text(
        'print("STAGE  rc  elapsed  note")\n'
        'print("entry-checks  0  132ms  read-only by contract")\n',
        encoding="utf-8",
    )
    cut = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                         capture_output=True, text=True, timeout=120, env=env)
    assert cut.returncode == 0, "run mode must stay fail-open"
    assert "SILENT RUN" not in cut.stdout, "non-empty output is not silence"
    assert "REPORT INCOMPLETE" in cut.stdout, (
        "a report missing its terminal imperative must be called PARTIAL — "
        "this is the exact 213-byte shape that read as clean twice on cc-04"
    )

    # NEGATIVE CONTROL (guard-3534): a detector that fires on every run is one
    # that can never be wrong, and therefore never useful. The ONLY difference
    # here is the terminal imperative.
    stub.write_text(
        'print("STAGE  rc  elapsed  note")\n'
        'print("entry-checks  0  132ms  read-only by contract")\n'
        'print("[iteration-open] NEXT ACTION REQUIRED: dispose the findings")\n',
        encoding="utf-8",
    )
    whole = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                           capture_output=True, text=True, timeout=120, env=env)
    assert whole.returncode == 0
    assert "REPORT INCOMPLETE" not in whole.stdout, (
        "a report that reached its terminal imperative is complete"
    )


def test_report_is_persisted_off_the_synced_tree_for_the_caller_to_read(tmp_path):
    """outcome 2 of . The wrapper already captured stdout to a
    non-synced mktemp file and then DELETED it, so the only copy any agent ever
    read was the one flowing through the CALLER's redirect -- and that redirect
    is what the own-cloud sync layer truncates (guard-3789/guard-4045).

    Measured with a one-variable control on two boxes: the same busy 130s
    command cut at t=54s into agents/<agent>/temp/ on cc-03 (40-50s on cc-04)
    while its /tmp twin completed. Keeping the copy makes the report readable
    whatever the caller redirected to, which REMOVES the exposure rather than
    detecting it -- nothing inside this process can observe a truncation that
    happens downstream of it, after it exits.
    """
    BASH, wrapper, stub, report, env = _stub_wrapper(tmp_path)
    stub.write_text(
        'print("STAGE  rc  elapsed  note")\n'
        'print("[iteration-open] NEXT ACTION REQUIRED: dispose the findings")\n',
        encoding="utf-8",
    )
    run = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                         capture_output=True, text=True, timeout=120, env=env)
    assert run.returncode == 0
    assert report.exists(), "the report must survive the run, not be deleted with the tempfile"
    saved = report.read_text(encoding="utf-8")
    assert "NEXT ACTION REQUIRED" in saved, "the persisted copy must carry the TAIL — the part that goes missing"
    assert "STAGE" in saved
    assert report.as_posix() in run.stdout, "the caller must be told where the surviving copy is"


def test_report_pointer_and_completeness_check_stay_off_the_failure_and_json_paths(tmp_path):
    """Two false positives the first cut of  actually shipped, both
    found by re-reading rather than by a failing test — which is why they are
    pinned here.

    1. `cp` of an EMPTY file succeeds, so a bare "did the copy work" test
       announced a saved report of zero bytes immediately after SILENT RUN had
       correctly said there was nothing to read. A pointer to an empty artifact
       is worse than no pointer: it reads as a recovery path.
    2. --json emits ONE machine-parsed object, and a JSON object legitimately
       contains no terminal imperative — so the completeness check fired on
       EVERY --json run and the pointer line corrupted the object. A detector
       whose false-positive rate on a whole mode is 100% gets ignored, taking
       its true positives with it.
    """
    BASH, wrapper, stub, _report, env = _stub_wrapper(tmp_path)

    # (1) zero-byte run: SILENT RUN is right, the pointer is not.
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    empty = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                           capture_output=True, text=True, timeout=120, env=env)
    assert "SILENT RUN" in empty.stdout, "zero bytes must still be called silent"
    assert "full report also saved" not in empty.stdout, (
        "never point the reader at a zero-byte report — cp of an empty file succeeds"
    )
    assert "REPORT INCOMPLETE" not in empty.stdout, (
        "zero bytes is SILENT RUN's case; two warnings for one fault is noise"
    )

    # (2) --json must stay machine-parseable, and must not be called incomplete.
    stub.write_text('import json\nprint(json.dumps({"ok": True}))\n', encoding="utf-8")
    js = subprocess.run([BASH, wrapper.as_posix(), "--json"],
                        capture_output=True, text=True, timeout=120, env=env)
    assert js.returncode == 0
    assert "REPORT INCOMPLETE" not in js.stdout, (
        "a JSON object carries no terminal imperative BY DESIGN — flagging it "
        "makes the check fire on 100% of --json runs"
    )
    assert "full report also saved" not in js.stdout, "the pointer must not be appended to JSON"
    json.loads(js.stdout)  # raises if anything was appended to the object


def test_dry_run_does_not_replace_the_report_a_preceding_apply_wrote(tmp_path):
    """outcome 3 of . The persisted copy is written ABOVE the
    `if [ "$_DRY" = "1" ]` return, so --dry-run reached it too and overwrote the
    report at the SAME agent-keyed path with its lane table -- silently, because
    the dry-run branch returns before both the pointer line and the completeness
    check, so nothing on stdout said the report had been replaced.

    The cost is not the lost bytes, it is WHERE the clobber sits: --dry-run is
    the natural next command after a confusing --apply, so the one action a
    reader takes to recover destroyed the artifact the persisted copy exists to
    give them (g-115-10295 outcome 2).
    """
    BASH, wrapper, stub, report, env = _stub_wrapper(tmp_path)

    def _stub_printing(marker):
        stub.write_text(
            'print("STAGE  rc  elapsed  note")\n'
            f'print("entry-checks  0  132ms  {marker}")\n'
            'print("[iteration-open] NEXT ACTION REQUIRED: dispose the findings")\n',
            encoding="utf-8",
        )

    _stub_printing("APPLY-PAYLOAD")
    applied = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                             capture_output=True, text=True, timeout=120, env=env)
    assert applied.returncode == 0
    assert report.exists(), "the --apply run must persist its report"
    before = report.read_text(encoding="utf-8")
    assert "APPLY-PAYLOAD" in before

    # The recovery command. Distinguishable payload so a clobber is visible
    # rather than merely suspected.
    _stub_printing("DRY-RUN-PAYLOAD")
    dry = subprocess.run([BASH, wrapper.as_posix(), "--dry-run"],
                         capture_output=True, text=True, timeout=120, env=env)
    assert dry.returncode == 0
    after = report.read_text(encoding="utf-8")
    assert after == before, "--dry-run must not touch the report an --apply wrote"
    assert "DRY-RUN-PAYLOAD" not in after, (
        "the dry-run lane table is NOT the report — writing it here destroys the "
        "artifact the reader ran --dry-run to go and read"
    )

    # NEGATIVE CONTROL (guard-3534). Everything above holds just as happily if
    # persistence were broken outright, or if this test were watching a path
    # nothing writes. Same wrapper, same report path, same payload — only the
    # MODE differs — and now the report MUST change.
    live = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                          capture_output=True, text=True, timeout=120, env=env)
    assert live.returncode == 0
    replaced = report.read_text(encoding="utf-8")
    assert "DRY-RUN-PAYLOAD" in replaced, (
        "control failed: --apply did not rewrite the report, so the invariance "
        "above proved nothing about the --dry-run gate"
    )
    assert "APPLY-PAYLOAD" not in replaced


def test_report_persist_writes_aside_and_renames_leaving_no_residue(tmp_path):
    """outcome 4 of . _REPORT is keyed by agent name ALONE, and this
    script's own header documents the overlap case: at the 120s Bash bound the
    harness backgrounds the run and the stated remedy is to re-run at a higher
    bound, i.e. two same-agent runs by design. Measured: 8 trials of two
    concurrent `cp -f` of two distinguishable 2,040,000 B sources to one
    destination produced 1 INTERLEAVED file — a report that is neither run's.

    Writing aside and renaming makes the reader see one whole report or the
    previous one, never a splice. What is observable from outside the process is
    the contract pinned here: the temp never survives the run, and a persist that
    FAILS announces nothing and still exits 0 (a broken report copy must never
    fail loop entry).
    """
    BASH, wrapper, stub, report, env = _stub_wrapper(tmp_path)
    stub.write_text(
        'print("STAGE  rc  elapsed  note")\n'
        'print("[iteration-open] NEXT ACTION REQUIRED: dispose the findings")\n',
        encoding="utf-8",
    )
    ok = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                        capture_output=True, text=True, timeout=120, env=env)
    assert ok.returncode == 0
    assert report.exists()
    residue = sorted(p.name for p in report.parent.iterdir()
                     if p.name.startswith(report.name) and p.name != report.name)
    assert residue == [], f"the write-aside temp must not survive the run: {residue}"

    # A persist that cannot succeed: the destination directory does not exist,
    # so the copy fails before the rename. Nothing may be announced, nothing may
    # be left behind, and loop entry must still be fail-open.
    missing = tmp_path / "no-such-dir"
    failed = subprocess.run(
        [BASH, wrapper.as_posix(), "--apply"],
        capture_output=True, text=True, timeout=120,
        env=dict(env, ITERATION_OPEN_REPORT_PATH=(missing / "report.log").as_posix()),
    )
    assert failed.returncode == 0, "a failed report copy must never fail loop entry"
    assert "full report also saved" not in failed.stdout, (
        "never point the reader at a report the copy did not make"
    )
    assert not missing.exists(), "a failed persist must leave no residue behind"



# --- a stage that dies mid-run cannot exit 0 () --------------------

def test_wrapper_exits_4_naming_a_stage_that_was_dispatched_and_never_returned(tmp_path):
    """rc=0 over a stage that never returned is how a half-run reads as success.

    The check is evaluated from the program's OWN stage returns (a marker it
    writes at dispatch and clears after the `done` crumb), never from captured
    output: measured on cc-04 2026-09-13, six runs of `--apply > LOG` all showed a
    log cut mid-stage while the meter proved every one COMPLETED, so an
    output-side check would have refused six healthy runs (guard-6058).

    The stub drives the REAL `_mark_in_flight`, so a renamed env var or a changed
    marker format breaks this test instead of letting the wrapper and the .py
    silently disagree about what "in flight" means.
    """
    from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

    wrapper = tmp_path / "iteration-open.sh"
    wrapper.write_bytes((SCRIPTS / "iteration-open.sh").read_bytes())
    stub = tmp_path / "iteration-open.py"
    stage = io_mod.STAGES[-1]["key"]
    prelude = (
        "import importlib.util, os, sys\n"
        f"spec = importlib.util.spec_from_file_location('io', {(SCRIPTS / 'iteration-open.py').as_posix()!r})\n"
        "io = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(io)\n"
        "print('STAGE  rc  elapsed  note')\n"
        "sys.stdout.flush()\n"
    )

    def run_stub(body):
        stub.write_text(body, encoding="utf-8")
        return subprocess.run(
            [BASH, wrapper.as_posix(), "--apply"],
            capture_output=True, text=True, timeout=120,
            # : redirect the report path — see _stub_wrapper's docstring.
            env=dict(os.environ,
                     ITERATION_OPEN_REPORT_PATH=(tmp_path / "report.log").as_posix()),
        )

    # os._exit: an abrupt death with no cleanup, as a kill would leave it.
    died = run_stub(prelude + f"io._mark_in_flight({stage!r})\nos._exit(137)\n")
    assert died.returncode == 4, died.stdout + died.stderr
    assert "STAGE UNFINISHED" in died.stdout
    assert f"'{stage}'" in died.stdout, "the refusal must NAME the stage that never returned"
    assert "BLIND" in died.stdout, "must reach the fallback wording the precheck SKILL disposes"

    # NEGATIVE CONTROL 1 -- the same stage dispatched AND returned is the normal
    # fail-open 0. Without it the half above would pass against a wrapper that
    # exited 4 unconditionally (guard-3534).
    ok = run_stub(prelude + f"io._mark_in_flight({stage!r})\nio._mark_in_flight('')\n")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "STAGE UNFINISHED" not in ok.stdout

    # NEGATIVE CONTROL 2 -- a death before ANY stage was dispatched keeps the
    # existing wrapper_failed contract; this change widens only the case it names.
    early = run_stub("import sys\nsys.exit(1)\n")
    assert early.returncode == 0
    assert "wrapper_failed" in early.stdout
    assert "STAGE UNFINISHED" not in early.stdout


def test_the_marker_names_each_stage_only_while_it_is_in_flight(table, monkeypatch, tmp_path):
    """Pins the .py half against the REAL stage registry, selection included."""
    marker = tmp_path / "in-flight"
    marker.write_text("", encoding="utf-8")
    monkeypatch.setenv(io_mod._STAGE_MARKER_ENV, str(marker))
    expected = {s["script"]: s["key"] for s in io_mod.STAGES}
    expected["goal-selector.sh"] = "selection"
    seen = {}
    base = make_runner({})

    def runner(argv, timeout):
        if argv[0] in expected:
            seen[argv[0]] = marker.read_text(encoding="utf-8")
        return base(argv, timeout)

    io_mod.run(as_json=True, runner=runner, md_path=table)
    for script, key in expected.items():
        assert seen.get(script) == key, (
            f"{script} ran while the marker read {seen.get(script)!r}, not {key!r}")
    assert marker.read_text(encoding="utf-8") == "", "a finished run must leave nothing in flight"


class _Killed(BaseException):
    """Not an Exception, so main()'s fail-open handler cannot absorb it -- like a signal."""


@pytest.mark.parametrize("death", [_Killed, RuntimeError])
def test_a_death_mid_stage_leaves_that_stage_in_the_marker(table, monkeypatch, tmp_path, death):
    """RuntimeError is the case main() used to turn into rc=0: it catches the
    exception, prints a report and returns 0, so only the marker still says which
    stage never came back."""
    marker = tmp_path / "in-flight"
    monkeypatch.setenv(io_mod._STAGE_MARKER_ENV, str(marker))
    dying = io_mod.STAGES[-1]
    base = make_runner({})

    def runner(argv, timeout):
        if argv[0] == dying["script"]:
            raise death("stage died mid-run")
        return base(argv, timeout)

    with pytest.raises(death):
        io_mod.run(runner=runner, md_path=table)
    assert marker.read_text(encoding="utf-8") == dying["key"]


def test_an_unwritable_marker_says_the_check_is_blind(table, monkeypatch, tmp_path, capsys):
    """A marker that cannot be written must not read as "nothing was in flight"."""
    monkeypatch.setenv(io_mod._STAGE_MARKER_ENV, str(tmp_path / "no-such-dir" / "in-flight"))
    assert io_mod.run(runner=make_runner({}), md_path=table) == 0, "still fail-open"
    assert "unfinished-stage check is BLIND" in capsys.readouterr().err

# ── stage-registry parity () ───────────────────────────────────────

def _battery_lane_names(filename):
    spec = importlib.util.spec_from_file_location(
        filename.replace("-", "_").replace(".py", ""), SCRIPTS / filename
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # A battery whose one lane stands for several tier-table rows (the deferrable
    # battery's cadence lane covers seven) exposes covered_names(); the rest are 1:1.
    covered = getattr(mod, "covered_names", None)
    return set(covered()) if covered else {lane["name"] for lane in mod.LANES}


def test_iteration_open_stage_registry_parity():
    """A stage's `covers` must equal what its battery actually runs.

    The STAGES header promises that keeping `covers` declarative means "a newly-
    wired battery is a data edit here and a registry edit there, with the coverage
    arithmetic catching any disagreement between the two". Nothing compared them,
    so the arithmetic caught nothing: `world-script-crlf-check` was registered in
    precheck-always-run-battery.LANES by g-115-7288 and never added to `covers`,
    so it RAN every iteration while `--dry-run` printed it unwired and
    not_yet_wired_count was inflated by one (found 2026-08-26, g-115-7847).

    The direction that matters most is RUNS-BUT-UNCLAIMED: an under-report makes
    the entry battery look less complete than it is, which invites someone to
    "wire" a lane that is already wired and run it twice. CLAIMED-BUT-NOT-RUN is
    worse in consequence -- a lane reported as covered that never executes is the
    silent-absence class this whole goal exists to close -- so both are asserted.
    """
    registries = {
        "always-run-battery": "precheck-always-run-battery.py",
        "medium-battery": "precheck-medium-battery.py",
        "deferrable-battery": "precheck-deferrable-battery.py",
    }
    checked = 0
    for stage in io_mod.STAGES:
        filename = registries.get(stage["key"])
        if filename is None:
            continue          # sentinel/entry stages hold no LANES tuple
        checked += 1
        actual = _battery_lane_names(filename)
        claimed = set(stage["covers"])
        assert actual - claimed == set(), (
            f'{stage["key"]}: runs but does not claim {sorted(actual - claimed)} — '
            f"coverage under-reports and `--dry-run` will print these unwired"
        )
        assert claimed - actual == set(), (
            f'{stage["key"]}: claims but does not run {sorted(claimed - actual)} — '
            f"coverage over-reports; these lanes are silently absent"
        )
    assert checked == len(registries), (
        f"expected to check {len(registries)} registries, checked {checked} — a "
        f"stage key was renamed and this test silently stopped covering it"
    )


def test_the_medium_tier_is_dispatched_by_a_stage():
    """The regression pin for the 208h/94.3h dark window.

    Between 2026-08-17 (iteration-open landing) and 2026-08-26 no medium lane ran
    from loop entry on either measured box. If a future refactor drops this stage,
    the tail goes dark again in exactly the same silent way -- no error, no signal,
    `sweeps_dropped: 0` still reading healthy. Assert the dispatch exists.
    """
    wired = {c for s in io_mod.STAGES for c in s["covers"]}
    for lane in ("defer-recheck", "precondition-defer-recheck", "blocker-recheck",
                 "precheck-eval", "recurring-starvation-check"):
        assert lane in wired, f"{lane} is no longer dispatched from loop entry"


def test_the_deferrable_tier_is_dispatched_by_a_stage():
    """The regression pin for : the deferrable tier ran in 4 of 14 iterations
    that reached it on one box, because it ran only when a model remembered to."""
    wired = {c for s in io_mod.STAGES for c in s["covers"]}
    for lane in ("parent-supersession-sweep", "reclaim-user-participant-audit",
                 "credential-defer-recheck", "dropped-field-audit", "felt-sense-cadence"):
        assert lane in wired, f"{lane} is no longer dispatched from loop entry"
    keys = [s["key"] for s in io_mod.STAGES]
    assert keys.index("deferrable-battery") > keys.index("medium-battery"), \
        "protocol order: always-run, then medium, then deferrable"


def test_the_deferrable_stage_runs_inside_the_meter_window(table, monkeypatch):
    """The second half of : the stage must sit BEFORE `end --keep-state`, or
    every deferrable `meter check` it makes would hit the no-state-file fail-open."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    calls = []
    io_mod.run(apply=True, runner=make_runner({}, record=calls), md_path=table)
    names = [c[0] for c in calls]
    i_stage = names.index("precheck-deferrable-battery.sh")
    i_end = max(i for i, c in enumerate(calls) if c[0] == io_mod._METER and c[1] == "end")
    assert i_stage < i_end
    assert "--apply" in calls[i_stage], "the loop-entry path applies"


def test_a_skipped_stage_is_noted_in_its_row_and_is_not_a_clean_report(table, capsys):
    """A worker Body's battery REFUSES to run. Its row must say SKIPPED, not look like a
    stage that ran and found nothing."""
    skipped = {"findings": [], "blind": [], "skipped": "worker Body - reducer-side tier"}
    io_mod.run(runner=make_runner({"precheck-deferrable-battery.sh": (0, json.dumps(skipped), None)}),
               md_path=table)
    line = [l for l in capsys.readouterr().out.splitlines() if l.startswith("deferrable-battery")]
    assert line and "SKIPPED" in line[0], line


def test_held_lanes_are_printed_but_a_standing_hold_does_not_degrade_completeness(table, capsys):
    payload = {"findings": [], "blind": [], "held": [
        {"name": "repo-hygiene-sweep", "reason": "held until g-115-8556", "standing": True}]}
    runner = make_runner({"precheck-deferrable-battery.sh": (0, json.dumps(payload), None)})
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    assert "HELD BY DECISION" in out and "repo-hygiene-sweep" in out
    io_mod.run(as_json=True, runner=runner, md_path=table)
    rep = json.loads(capsys.readouterr().out)
    assert rep["completeness"] == "complete" and rep["blind"] == []


def test_a_dead_deferrable_stage_is_a_blind_row_with_its_rc_in_the_table(table, capsys):
    """Outcome 3 of : a deferrable stage that could not run is BLIND and its rc
    is printed, never folded into a clean zero."""
    runner = make_runner({"precheck-deferrable-battery.sh":
                          (124, "", "precheck-deferrable-battery.sh: timeout after 180s")})
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    line = [l for l in out.splitlines() if l.startswith("deferrable-battery")]
    assert line and " 124 " in line[0], line
    assert "BLIND deferrable-battery/precheck-deferrable-battery.sh" in out
    assert "NOT clean" in out or "UNREACHABLE" in out


def test_a_mode_held_or_uninterpreted_lane_makes_the_run_partial(table, capsys):
    """Neither a lane that ran but was never READ (no finding spec) nor one held by a run
    mode may read as clean (guard-4093)."""
    payload = {"findings": [], "blind": [],
               "held": [{"name": "domain-term-ratchet", "reason": "apply-only", "standing": False}],
               "uninterpreted": [{"name": "new-lane", "sig": "x=1"}]}
    io_mod.run(as_json=True, md_path=table, runner=make_runner(
        {"precheck-deferrable-battery.sh": (0, json.dumps(payload), None)}))
    rep = json.loads(capsys.readouterr().out)
    assert rep["completeness"] == "partial"
    reasons = " | ".join(b["reason"] for b in rep["blind"])
    assert "no finding spec" in reasons and "held: apply-only" in reasons


# --- both legitimate selector shapes () -----------------------------
#
# goal-selector cmd_select emits a bare LIST normally and a DICT carrying
# all_blocked in the every-goal-blocked branch. Only the list was ever exercised
# here, so the dict rendered as `expected a list, got dict` -- an ERROR in exactly
# the state whose signal the iteration most needs. These pin BOTH shapes, which is
# the whole point: the defect was that one of two real branches was untested.

ALL_BLOCKED_PAYLOAD = {
    "candidates": [],
    "all_blocked": True,
    "blocked_count": 7,
    "by_reason": {
        "defer_reason": {"count": 4, "goal_ids": []},
        "blocked_by": {"count": 3, "goal_ids": []},
    },
    "blocked_goals": [{"goal_id": "g-1-1", "title": "t", "reason": "defer_reason",
                       "detail": ""}],
}


def test_all_blocked_dict_is_not_an_error(table, capsys):
    """The ALL-BLOCKED branch is a legitimate producer shape, not drift."""
    runner = make_runner(
        {"goal-selector.sh": (0, json.dumps(ALL_BLOCKED_PAYLOAD), None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    c = json.loads(capsys.readouterr().out)["candidates"]
    assert "error" not in c, c
    assert c["all_blocked"] is True
    assert c["blocked_count"] == 7


def test_all_blocked_zero_is_a_measured_zero_not_a_failed_measurement(table, capsys):
    """guard-1091: count 0 here means the selector RAN and found nothing eligible.
    It must stay distinguishable from the count None every error path returns --
    otherwise a wedged queue and a broken selector read identically."""
    runner = make_runner(
        {"goal-selector.sh": (0, json.dumps(ALL_BLOCKED_PAYLOAD), None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    c = json.loads(capsys.readouterr().out)["candidates"]
    assert c["count"] == 0
    assert c["count"] is not None


def test_all_blocked_routing_signal_reaches_the_operator(table, capsys):
    """blocked_count/by_reason are what the all-blocked handler needs. Printing
    '0 candidate(s); top: (none)' would read as a quiet nothing-to-do."""
    runner = make_runner(
        {"goal-selector.sh": (0, json.dumps(ALL_BLOCKED_PAYLOAD), None)})
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    assert "ALL BLOCKED" in out
    assert "7 blocked goal(s)" in out
    assert "defer_reason=4" in out
    assert "all-blocked handler" in out


def test_normal_list_shape_still_works(table, capsys):
    """The positive control for the three pins above (guard-2421): if this
    regressed, they would pass while the common path was broken."""
    runner = make_runner({"goal-selector.sh": (0, json.dumps(
        [{"goal_id": "g-9-9", "score": 12.5, "title": "a real candidate"}]), None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    c = json.loads(capsys.readouterr().out)["candidates"]
    assert c["count"] == 1
    assert "g-9-9" in c["top"]
    assert not c.get("all_blocked")


def test_a_dict_without_all_blocked_still_errors(table, capsys):
    """Widening the guard must not blanket-accept dicts -- a dict that is neither
    producer branch is still a genuinely unexpected shape."""
    runner = make_runner(
        {"goal-selector.sh": (0, json.dumps({"unexpected": "shape"}), None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    c = json.loads(capsys.readouterr().out)["candidates"]
    assert c["count"] is None
    assert "expected a list, got dict" in c["error"]


def test_by_reason_shows_the_largest_reasons_and_discloses_truncation(table, capsys):
    """Fresh-eyes finding on 's own diff: the first cut sliced
    by_reason at 5 in DICT ORDER and said nothing about the rest. A silently
    truncated list reads as the complete picture -- wrong exactly when the
    operator is working out how the queue got wedged (no-silent-caps)."""
    payload = dict(ALL_BLOCKED_PAYLOAD)
    payload["by_reason"] = {
        "small_a": {"count": 1}, "small_b": {"count": 2}, "small_c": {"count": 3},
        "mid": {"count": 40}, "big": {"count": 500}, "small_d": {"count": 4},
        "small_e": {"count": 5},
    }
    payload["blocked_count"] = 555
    runner = make_runner({"goal-selector.sh": (0, json.dumps(payload), None)})
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    assert "big=500" in out and "mid=40" in out          # largest are shown
    assert "small_a=1" not in out                         # smallest elided
    assert "+2 more reason(s) not shown" in out           # elision disclosed


# --- the premise-supersession advisory on the top candidate () -----

def _emit_with_premise(monkeypatch, capsys, payload, rc=0, boom=None, stderr=""):
    """Drive _emit's SELECTION branch with a stubbed premise-check subprocess."""
    class _R:
        def __init__(self): self.stdout = payload; self.stderr = stderr; self.returncode = rc

    def fake_run(*a, **k):
        if boom:
            raise boom
        return _R()

    monkeypatch.setattr(io_mod.subprocess, "run", fake_run)
    io_mod._emit({"candidates": {"count": 3, "top": "g-115-7935 (12.60) Some title"}},
                 as_json=False)
    return capsys.readouterr().out


def test_premise_advisory_speaks_even_when_it_has_nothing_to_flag(monkeypatch, capsys):
    """The QUIET branch must print.

    This is the pin that matters. A clean premise-check emits no warning, which is
    byte-identical to the block never executing -- and the handler is fail-open, so
    a dead call site raises nothing either. Measured on the first live --apply entry
    after the block was wired: the top candidate was 0d old with no outcome_note,
    both loud branches were correctly silent, and working was indistinguishable from
    dead. An advisory whose whole purpose is to fight "green is the only observable
    state" must not itself have one observable state.
    """
    out = _emit_with_premise(monkeypatch, capsys, json.dumps({
        "goal_id": "g-115-7935", "verdict": "NO-CITED-MEASUREMENT",
        "age_days": 0, "cited_measurement_count": 0,
        "own_record_fields_present": [], "cited_measurements": [],
        "commits_touching_named_paths_since_filing": [],
    }))
    assert "[premise-supersession]" in out, (
        "the clean case printed nothing — silence here cannot be distinguished "
        "from the call site never running"
    )


def test_premise_advisory_flags_an_aged_cited_measurement(monkeypatch, capsys):
    out = _emit_with_premise(monkeypatch, capsys, json.dumps({
        "goal_id": "g-115-3206", "verdict": "RE-MEASURE-BEFORE-EXECUTING",
        "age_days": 31, "cited_measurement_count": 23,
        "own_record_fields_present": ["outcome_note"],
        "cited_measurements": ["113%", "97.5%"],
        "commits_touching_named_paths_since_filing": ["abc123\t2026-08-01\tfix"],
    }))
    assert "RE-MEASURE BEFORE EXECUTING" in out and "31d ago" in out
    assert "cites: 113%" in out, "the citations themselves must reach the reader"
    # Two-way discrimination: the aged verdict must not render like the quiet one.
    assert "nothing to re-measure" not in out


def test_premise_advisory_failure_is_loud_not_swallowed(monkeypatch, capsys):
    """Fail-open must not mean fail-silent.

    A bare `except: pass` here already hid a real defect during authoring: the block
    referenced a module name that was never imported, raised NameError at runtime,
    and the check simply never fired.
    """
    out = _emit_with_premise(monkeypatch, capsys, "", boom=RuntimeError("boom"))
    assert "did not run" in out and "UNVERIFIED" in out, (
        "a check that declines to run must say so — reporting success by default "
        "is the failure mode this whole advisory exists to catch"
    )


def test_a_failing_child_is_voiced_not_swallowed(monkeypatch, capsys):
    """rc!=0 with EMPTY stdout must print — the F-001 regression.

    The premise-check script is LOUD BY CONTRACT: on any load failure it writes
    its diagnostic to stderr and exits 2 with stdout empty. The first version of
    this call site gated only on `stdout.strip()`, so that path printed NOTHING,
    and the surrounding `except` never fired because subprocess.run itself had
    succeeded. Byte-identical to a dead call site -- the exact failure the whole
    advisory exists to prevent, reproduced in its own caller.

    Not hypothetical: the child invoked a bare `.sh` as argv[0], which Windows
    CreateProcess cannot exec, so rc=2 was the PERMANENT state on every Windows
    box in the fleet.
    """
    out = _emit_with_premise(
        monkeypatch, capsys, "", rc=2,
        stderr="[premise-supersession] CANNOT CHECK: no goal record returned\n"
               "[premise-supersession] This is NOT a clean result.\n")
    assert "[premise-supersession]" in out, "a failing child printed nothing at all"
    assert "UNVERIFIED" in out and "rc=2" in out, (
        "the failure must name itself and its exit code, not degrade to silence"
    )
    # Must not be mistaken for the quiet (healthy) branch.
    assert "nothing to re-measure" not in out


def test_the_stale_verdict_exit_code_is_not_treated_as_failure(monkeypatch, capsys):
    """rc=1 is the script's STALE verdict, not an error.

    premise_supersession_check.main() returns 1 when the verdict is
    RE-MEASURE-BEFORE-EXECUTING. Treating every non-zero rc as failure would
    swallow the single most important verdict the check produces.
    """
    out = _emit_with_premise(monkeypatch, capsys, json.dumps({
        "goal_id": "g-115-3206", "verdict": "RE-MEASURE-BEFORE-EXECUTING",
        "age_days": 31, "cited_measurement_count": 2,
        "own_record_fields_present": [], "cited_measurements": ["113%"],
        "commits_touching_named_paths_since_filing": [],
    }), rc=1)
    assert "RE-MEASURE BEFORE EXECUTING" in out
    assert "check FAILED" not in out, "rc=1 is a verdict, not a failure"


# --- : a killed run must not look like a clean one -----------------

def test_selection_is_in_the_stage_table_with_its_own_timing(table, capsys):
    """The stage table must account for the selector, which is the biggest stage.

    It runs outside the STAGES loop and _selection() discarded the runner's
    elapsed_ms, so the table a reader consults to size a timeout omitted the single
    most expensive thing the run does. Measured on cc-08 2026-08-31 BEFORE the fix:
    68,205 ms wall against a 42,190 ms table sum — 26,015 ms (38%) invisible, with
    goal-selector.sh alone timing 23,442 ms as the positive control. Sizing a bound
    off that table under-shoots by more than a third, which is how a 110s bound got
    chosen for a run that cannot fit in it on a slower box.
    """
    runner = make_runner({"goal-selector.sh": (0, json.dumps([]), None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    report = json.loads(capsys.readouterr().out)
    keys = [s["key"] for s in report["stages"]]
    assert "selection" in keys, f"selector missing from the stage table: {keys}"
    row = next(s for s in report["stages"] if s["key"] == "selection")
    assert isinstance(row["elapsed_ms"], int)
    assert report["candidates"]["elapsed_ms"] == row["elapsed_ms"]


def test_every_stage_announces_itself_on_stderr_BEFORE_it_runs(table, capsys):
    """The breadcrumb must precede the stage, or a kill leaves no name behind.

    THE ORDERING IS THE WHOLE POINT. A breadcrumb emitted after a stage completes
    tells you only about stages that already finished — the one that was in flight
    when the process died, which is the one you need, is exactly the one it omits.
    """
    seen = []
    base = make_runner({"goal-selector.sh": (0, json.dumps([]), None)})

    def runner(argv, timeout):
        seen.append(("RAN", argv[0]))
        return base(argv, timeout)

    io_mod.run(as_json=True, runner=runner, md_path=table)
    err = capsys.readouterr().err
    assert err, "a run that emits nothing on stderr is indistinguishable from a kill"
    for stage in io_mod.STAGES:
        arrow = f"-> {stage['key']}"
        done = f"{stage['key']} done"
        assert arrow in err, f"no pre-run breadcrumb for {stage['key']}"
        assert err.index(arrow) < err.index(done), (
            f"{stage['key']} announced itself only AFTER running — a kill during "
            "that stage would leave no trace of which stage it was"
        )


def test_breadcrumbs_go_to_stderr_so_the_wrappers_stdout_capture_cannot_eat_them(table, capsys):
    """iteration-open.sh redirects ONLY stdout (`> "$_OUT"`), so stderr reaches the
    caller live. Moving these to stdout would put them inside the captured file
    that a killed run never writes — reintroducing the defect invisibly, since a
    completed run would still look perfectly correct."""
    runner = make_runner({"goal-selector.sh": (0, json.dumps([]), None)})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    cap = capsys.readouterr()
    assert "[iteration-open] ->" in cap.err
    assert "[iteration-open] ->" not in cap.out, "breadcrumbs must never touch stdout"
    json.loads(cap.out)  # stdout stays a single parseable JSON object


# --- : a BLIND selection is not an empty one -----------------------
#
# The selector runs OUTSIDE the STAGES loop, so nothing routed a failed
# selection into report["blind"], and `_selection()`'s deliberate `count: None`
# (guard-1091 -- a failed measurement is not a measurement of zero) was rendered
# by "%s candidate(s)" as the literal word None. MEASURED 2026-09-09 (foxtrot,
# laptop-host) BEFORE the fix, on a real 180s rc=124:
#     SELECTION: None candidate(s); top: (none)
#     completeness = complete   status = clean   blind = []
# The stage row's rc=1 and the stderr line were the only signals, and no caller
# parses either. Two pins below and they are a PAIR: the second is the positive
# control guard-4166 requires, because the fix's effect is that something STOPS
# being printed -- a mutation that reverts the fix must flip the first WITHOUT
# flipping the second, or the pin is just asserting that selection prints.

def test_a_timed_out_selector_reads_as_blind_not_as_zero_candidates(table, capsys):
    runner = make_runner({"goal-selector.sh": (124, "", "goal-selector.sh: timeout after 110s")})
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    assert "SELECTION: BLIND" in out, out
    assert "timeout after 110s" in out, "the blind line must name WHY it is blind"
    assert "None candidate(s)" not in out, (
        "the exact measured regression: a stage that never returned rendered as "
        "a candidate COUNT"
    )
    assert "UNMEASURED, not " in out, "the reader must be told not to act on it"


def test_a_blind_selector_makes_the_whole_entry_partial(table, capsys):
    """guard-4093 in the file's own words: ANY blind -> partial. The selector is
    the most decisive stage of the run, so a run that could not read it is the
    LAST one that may report completeness=complete."""
    runner = make_runner({"goal-selector.sh": (124, "", "goal-selector.sh: timeout after 110s")})
    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert d["completeness"] == "partial", d["completeness"]
    assert any(b["stage"] == "selection" for b in d["blind"]), d["blind"]
    assert d["candidates"]["count"] is None, "a failed read is not a measured zero"


def test_a_measured_zero_still_prints_its_count(table, capsys):
    """POSITIVE CONTROL for the two pins above (guard-4166).

    The selector RAN and legitimately found nothing. That is a measurement, and
    it must keep rendering as `0 candidate(s)` on a COMPLETE run -- folding it
    into the blind branch would trade one unreadable verdict for another.
    """
    runner = make_runner({"goal-selector.sh": (0, "[]", None)})
    io_mod.run(runner=runner, md_path=table)
    out = capsys.readouterr().out
    assert "SELECTION: 0 candidate(s)" in out, out
    assert "SELECTION: BLIND" not in out, "a measured zero is not blindness"

    io_mod.run(as_json=True, runner=make_runner({"goal-selector.sh": (0, "[]", None)}),
               md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert d["completeness"] == "complete"
    assert not any(b["stage"] == "selection" for b in d["blind"])


# --- a selector that RAN AND FAILED must say why (2026-09-20) -----------------
#
# _run_bash captured stderr and threw it away, and _selection never looked at rc.
# So a selector that exited non-zero -- stdout empty by the wrapper's contract --
# fell through to json.loads and reached the model as "unparseable selector
# output: Expecting value: line 1 column 1 (char 0)": true of the bytes, silent on
# the cause. Measured 2026-09-19 on a served loop in a never-initialized world:
# the selector failed 9 of 9 and its reason never crossed this boundary. Same
# defect, same fix shape as precheck-medium-battery._run_bash (guard-2586).

_META_NOT_READY = (
    "[goal-selector] FATAL (rc=10): meta tier NOT READY -- NEVER INITIALIZED.\n"
    "  REMEDY: run boot Phase -2 -- `bash core/scripts/init-mind.sh testagent`."
)


def test_a_failed_selector_reports_its_rc_and_its_own_reason(table, capsys):
    def runner(argv, timeout):
        if argv[0] == "goal-selector.sh":
            return 10, "", 5, None, _META_NOT_READY      # the 5-slot production shape
        return 0, json.dumps({"findings": [], "blind": []}), 5, None, ""

    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    err = d["candidates"]["error"]
    assert d["candidates"]["count"] is None, "a failed read is not a measured zero"
    assert "rc=10" in err
    assert "NEVER INITIALIZED" in err and "init-mind.sh" in err, (
        "the selector's state AND its remedy must both cross the boundary")
    assert "unparseable" not in err, (
        "naming the JSON parser instead of the cause is the defect being fixed")


def test_a_historical_4_slot_runner_still_works_when_the_selector_fails(table, capsys):
    """Every injected runner in this file returns 4 slots. The 5th must be
    OPTIONAL or the fix breaks the doubles it shares a contract with."""
    runner = make_runner({"goal-selector.sh": (3, "", None)})   # ran, failed, no stderr slot
    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert "rc=3" in d["candidates"]["error"]
    assert d["candidates"]["count"] is None


def test_a_selector_that_succeeds_is_untouched_by_the_rc_branch(table, capsys):
    """POSITIVE CONTROL (guard-4166): the new branch keys on rc != 0 only. A
    ranking on rc=0 must still be read as a ranking."""
    rows = [{"goal_id": "g-001-01", "score": 4.2, "title": "t"}]

    def runner(argv, timeout):
        if argv[0] == "goal-selector.sh":
            return 0, json.dumps(rows), 5, None, "a banner on stderr is not a failure"
        return 0, json.dumps({"findings": [], "blind": []}), 5, None, ""

    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    assert d["candidates"]["count"] == 1
    assert "error" not in d["candidates"] or not d["candidates"]["error"]


def test_the_selection_stage_cap_is_pinned_and_named_in_its_error(table, capsys):
    """: the selector is 10-25x the always-run battery's slowest lane.

    The old 180 s cap was sized off a comment calling the selector 'comparable' to
    a 7.9 s lane. Measured 2026-10-02 on foxtrot: 201.8 s at 2,971 candidates.
    The cap is now 360 s and the error line names it, so a cap miss reads as a
    timeout against a known bound rather than a hang with no context.
    """
    assert io_mod._STAGE_TIMEOUT_S == 360, (
        "the selection cap must stay at 360 s; changing it without re-measuring "
        "the selector on a 3,000-candidate queue re-opens g-115-11877")

    def runner(argv, timeout):
        if argv[0] == "goal-selector.sh":
            assert timeout == 360, f"selection stage must use the 360 s cap, got {timeout}"
            return 124, "", 360000, None, ""
        return 0, json.dumps({"findings": [], "blind": []}), 5, None, ""

    io_mod.run(as_json=True, runner=runner, md_path=table)
    d = json.loads(capsys.readouterr().out)
    err = d["candidates"]["error"]
    assert "stage cap 360s" in err, (
        "the error line must name the cap so a timeout reads differently from a hang")
    assert "rc=124" in err


def test_the_real_runner_carries_the_real_selectors_remedy(tmp_path, monkeypatch):
    """THE SEAM ITSELF, no doubles: the real _run_bash, the real wrapper, the real
    selector, pointed at a meta dir that was never initialized. This is the path
    that was measured broken, so it is the one worth pinning end to end."""
    meta = tmp_path / "meta"
    meta.mkdir()
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setenv("MIND_META", str(meta))
    # guard-708: the selector joins WORLD_DIR at import, so a checkout with no configured
    # world (a fresh clone, the scoped CI clone) died on a TypeError before it could reach
    # the meta check this test pins. The test owns a world instead of borrowing the ambient one.
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("MIND_AGENT", "testagent")
    monkeypatch.setenv("STORAGE_BACKEND", "local")   # guard-955

    res = io_mod._run_bash(["goal-selector.sh"], 120)
    assert len(res) == 5, "the runner contract is 5 slots; the 5th is stage stderr"
    assert res[0] == 10 and res[3] is None, res[:4]
    assert "REMEDY" in res[4]

    sel = io_mod._selection(io_mod._run_bash)
    assert "rc=10" in sel["error"] and "init-mind.sh testagent" in sel["error"]


# --- the gap cannot silently reopen () ----------------------------

# Names whose value is a dict BUILT with the override, forwarded as `env=<name>`.
# Keep this list SHORT: every entry is a promise the pin stops verifying and
# starts trusting, so add one only when the builder itself is pinned elsewhere.
# `env` is _stub_wrapper's return (its body sets ITERATION_OPEN_REPORT_PATH, and
# test_report_is_persisted_off_the_synced_tree_for_the_caller_to_read fails if it
# ever stops); `_env` is the local built inline two tests above.
_ENV_HELPERS = {"env", "_env"}


def test_every_wrapper_invocation_in_this_file_redirects_the_report_path():
    """THE PIN. Fixing the four unguarded call sites fixed the instances; this
    fixes the CLASS, for this file.

    `_stub_wrapper` already existed when the defect shipped, and its docstring
    already stated the hazard verbatim — it had simply been applied to the five
    tests written beside it and to none of the four older ones. A helper that
    documents a hazard reads as coverage, so the next author to add a
    `subprocess.run` here will copy whichever neighbour they happen to see and
    the file silently regresses (rb-11398). A helper cannot enforce its own use;
    an assertion over the file can.

    Measured pre-fix: a run of this file took the live
    /tmp/iteration-open-report-<agent>.log from 3,271 B to 0 B, at pytest exit 0
    with every test PASSING, because the tests assert on stdout and never on the
    report file.
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))

    def invokes_the_wrapper(call):
        """First positional arg is an argv list whose argv[0] is BASH."""
        if not call.args or not isinstance(call.args[0], (ast.List, ast.Tuple)):
            return False
        head = call.args[0].elts[0] if call.args[0].elts else None
        return isinstance(head, ast.Name) and head.id == "BASH"

    checked, offenders = [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
        if name not in ("run", "Popen", "check_output", "check_call"):
            continue
        if not invokes_the_wrapper(node):
            continue          # in-process io_mod.run() never reaches the shell copy
        checked.append(node.lineno)
        # The KEYWORD is not the contract — the OVERRIDE is. `env=os.environ`
        # satisfies "passes env=" and still destroys the live report, so assert
        # the variable name appears in the argument that is actually passed
        # (directly, or via a helper-built dict the call forwards by name).
        env_src = " ".join(ast.unparse(kw.value) for kw in node.keywords
                           if kw.arg == "env")
        if "ITERATION_OPEN_REPORT_PATH" not in env_src and env_src.strip() not in _ENV_HELPERS:
            offenders.append(node.lineno)

    # POSITIVE CONTROL (guard-3130/guard-3534): a predicate that matches NOTHING
    # passes this test forever while covering nothing. State the population.
    assert len(checked) >= 10, (
        f"the predicate found only {len(checked)} wrapper invocation(s) — it has "
        "drifted away from the call shape it is supposed to audit, so its silence "
        "proves nothing"
    )
    assert offenders == [], (
        f"{len(offenders)} of {len(checked)} wrapper invocations pass no env= at "
        f"lines {offenders}. Every one MUST set ITERATION_OPEN_REPORT_PATH: the "
        "wrapper's default is keyed by agent name alone, so an unredirected call "
        "destroys the live report of whatever agent runs this suite. Route through "
        "_stub_wrapper, or pass env=dict(os.environ, "
        "ITERATION_OPEN_REPORT_PATH=(tmp_path / 'report.log').as_posix())."
    )


def test_selection_line_labels_a_hoist_and_leaves_a_true_argmax_unmarked():
    """index 0 may be a deliberate HOIST, and the SELECTION line must say so.

    goal-selector.py promotes ONE goal to index 0 from three lanes, each stamping its
    own marker key (guard-5135; rationale/selector-index-0-is-a-hoist.md). This line
    rendered only goal_id/score, so a hoist and a true argmax came out BYTE-IDENTICAL
    -- and the only apparent way to tell them apart was to run the selector repeatedly,
    which is invalid: goal-selector.sh is NOT a pure read (guard-2331), so each sample
    mutates the very drain-lane counter (invocations_since_pick vs k) that rate-limits
    the hoist. Measured 2026-09-21 (zeta, cc-02): six iterations of sampling produced
    two confident false signals -- a strict alternation and a caller correlation --
    before the marker, present on the FIRST draw all along, settled it (g-115-10466).

    BOTH directions are asserted on purpose. A renderer that appended the label
    unconditionally would satisfy the hoist case alone, so the unmarked case is what
    gives this test discriminating power (rb-5828).
    """
    def runner_for(cands):
        return lambda argv, timeout: (0, json.dumps(cands), 5, None, "")

    hoisted = io_mod._selection(runner_for([
        {"goal_id": "g-001-10", "score": 9.56, "title": "Generate hypotheses",
         "drain_lane_pick": True},
        {"goal_id": "g-326-188", "score": 19.38, "title": "Load test"},
    ]))["top"]
    assert "[HOIST: drain_lane_pick]" in hoisted, hoisted
    assert hoisted.startswith("g-001-10 (9.56)"), hoisted

    argmax = io_mod._selection(runner_for([
        {"goal_id": "g-326-188", "score": 20.03, "title": "Load test"},
        {"goal_id": "g-115-817", "score": 18.88, "title": "Sweep inbox"},
    ]))["top"]
    assert "HOIST" not in argmax, argmax
    assert argmax == "g-326-188 (20.03) Load test", argmax

    for marker in ("strategic_focus_pick", "reducer_only_pick"):
        line = io_mod._selection(runner_for([
            {"goal_id": "g-373-45", "score": 15.31, "title": "x", marker: True},
            {"goal_id": "g-326-899", "score": 17.15, "title": "y"},
        ]))["top"]
        assert "[HOIST: %s]" % marker in line, (marker, line)


# --- the unchanged-since ledger () --------------------------------
#
# iteration-open reprinted every standing finding as if it were new, and each entry
# re-derived the same no-ops (about 50,000 tokens at one entry). The ledger prints a
# finding that still matches a recorded disposition as ONE line carrying the stored
# reason. Each pin below targets the way that goes wrong: a CHANGED finding rendered as
# unchanged, a collapse with no fingerprint behind it, a worker or a test touching the
# live ledger, and a broken ledger failing silently.

@pytest.fixture(autouse=True)
def _hermetic_ledger_env(monkeypatch):
    """The ledger is off under pytest unless a test opts in with a path, and an ambient
    override must not leak a live ledger into any test in this file."""
    monkeypatch.delenv(fl.LEDGER_ENV, raising=False)
    monkeypatch.delenv(fl.MAX_AGE_ENV, raising=False)
    monkeypatch.delenv(fl.MAX_RUNS_ENV, raising=False)


@pytest.fixture()
def ledger(tmp_path, monkeypatch):
    """A reducer-side run with a private ledger file."""
    path = tmp_path / "ledger" / fl.LEDGER_FILENAME
    path.parent.mkdir()
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv(fl.LEDGER_ENV, path.as_posix())
    return path


_HANDOFF = ("handoff-aging-check", "candidate_count=9")
_BOARD = ("board-ask-age-check", "own_aging_count=2")
_K_HANDOFF = "always-run-battery/handoff-aging-check"
_K_BOARD = "always-run-battery/board-ask-age-check"
_FP_A, _FP_B, _FP_C = "aaaa1111aaaa1111", "bbbb2222bbbb2222", "cccc3333cccc3333"


def _battery(*findings):
    """The always-run battery's reply carrying `findings`, each (name, detail, fp|None)."""
    items = []
    for name, detail, fp in findings:
        item = {"name": name, "phase": "0.5b", "detail": [detail]}
        if fp is not None:
            item["fp"] = fp
        items.append(item)
    return {"precheck-always-run-battery.sh":
            (0, json.dumps({"findings": items, "blind": []}), None)}


def _run_entry(table, capsys, responses, as_json=False):
    io_mod.run(as_json=as_json, runner=make_runner(responses), md_path=table)
    out = capsys.readouterr().out
    return json.loads(out) if as_json else out


def _entry(table, capsys, findings, extra=None, as_json=False):
    responses = _battery(*findings)
    responses.update(extra or {})
    return _run_entry(table, capsys, responses, as_json=as_json)


def _dispose(capsys, *specs):
    """(rc, stdout, stderr) of `--dispose`, flushed so the next entry's capture is clean."""
    rc = io_mod.dispose_cli(list(specs))
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def test_an_unchanged_lane_collapses_to_one_row_carrying_the_stored_reason(
        table, ledger, capsys):
    """HALF ONE of the matched pair (the other is the next test). A second entry on
    unchanged lane state prints each previously dispositioned finding as one row."""
    both = [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)]
    first = _entry(table, capsys, both)
    assert "▸ UNCHANGED" not in first, "nothing was ever dispositioned"
    assert "▸ %s: candidate_count=9" % _K_HANDOFF in first
    rc, out, _ = _dispose(capsys, _K_HANDOFF + "=owned by g-374-720; members re-read")
    assert rc == 0 and "disposed %s (fp %s, entry 20" % (_K_HANDOFF, _FP_A) in out, \
        "the line names the entry the fingerprint came from"

    second = _entry(table, capsys, both)
    assert "▸ UNCHANGED %s: candidate_count=9 -- since" % _K_HANDOFF in second
    assert "dispositioned: owned by g-374-720; members re-read" in second
    assert "UNCHANGED %s" % _K_BOARD not in second, "never dispositioned: prints in full"
    assert "▸ %s: own_aging_count=2" % _K_BOARD in second
    assert ("1 finding(s) need disposition; 1 more unchanged since a recorded "
            "disposition") in second
    assert "ledger: 2 of 2 finding(s) carry a fingerprint; 1 unchanged" in second


def test_a_lane_whose_content_moved_prints_in_full_while_its_neighbour_stays_collapsed(
        table, ledger, capsys):
    """HALF TWO. The lane's members changed behind the SAME count, so the detail text
    is byte-identical to the one that was dispositioned -- only the fingerprint can tell."""
    _entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)])
    rc, _, _ = _dispose(capsys, _K_HANDOFF + "=owned by g-1-1", _K_BOARD + "=owned by g-2-2")
    assert rc == 0

    third = _entry(table, capsys, [(*_HANDOFF, _FP_C), (*_BOARD, _FP_B)])
    assert "UNCHANGED %s" % _K_BOARD in third
    assert "UNCHANGED %s" % _K_HANDOFF not in third
    row = [l for l in third.splitlines() if _K_HANDOFF in l][0]
    assert "candidate_count=9" in row and "its content changed" in row
    assert "owned by g-1-1" in row, "what it was last dispositioned as is the best starting point"
    assert "1 finding(s) need disposition; 1 more unchanged" in third


def test_a_finding_without_a_fingerprint_always_prints_in_full_and_cannot_be_dispositioned(
        table, ledger, capsys):
    bare = [(*_HANDOFF, None)]
    out = _entry(table, capsys, bare)
    assert "▸ %s: candidate_count=9" % _K_HANDOFF in out
    assert "ledger: 0 of 1 finding(s) carry a fingerprint" in out, \
        "a dead fingerprint path must be visible, not read as 'no dispositions'"
    rc, said, err = _dispose(capsys, _K_HANDOFF + "=nope")
    assert rc == 0 and err == "" and "nothing to record for %s: " % _K_HANDOFF in said
    assert "disposed" not in said and fl.load(ledger)[0]["dispositions"] == {}
    assert "▸ UNCHANGED" not in _entry(table, capsys, bare)


def _ask(entry):
    """The NEXT ACTION line of an entry."""
    return [l for l in entry.splitlines() if "NEXT ACTION REQUIRED" in l][0]


def test_an_entry_whose_open_findings_take_no_record_does_not_offer_the_command(table, ledger, capsys):
    """Typed as offered, the command was refused with 2 for every finding a small world has."""
    ask = _ask(_entry(table, capsys, [(*_HANDOFF, None), (*_BOARD, None)]))
    assert "--dispose" not in ask
    assert "None of the open ones takes a record" in ask


def test_the_offer_names_exactly_the_findings_that_take_no_record(table, ledger, capsys):
    ask = _ask(_entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, None)]))
    assert "--dispose '<stage>/<name>=<reason>'" in ask
    assert "take no record (no fingerprint), so a no-op on one needs no command: %s. " % _K_BOARD in ask
    _dispose(capsys, _K_BOARD + "=nope", _K_HANDOFF + "=owned")
    assert list(fl.load(ledger)[0]["dispositions"]) == [_K_HANDOFF], "the named one took none, the other did"

    # The one that took a record is no longer open; the only open one takes none.
    ask = _ask(_entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, None)]))
    assert "--dispose" not in ask and "None of the open ones takes a record" in ask


def test_an_entry_check_is_never_offered_as_one_that_a_no_op_settles(table, ledger, capsys):
    """Its row asks for a step (a run's first aspire, an owed close). It takes no record, and "a no-op on one needs no
    command" told a Mind that it may go on."""
    due = {"orchestrator-entry-battery.sh": (0, json.dumps({"findings": [
        {"name": "body_manners", "detail": ["ACTIONABLE -> dispatch body manners"]}]}), None)}
    for others, offer in [([(*_HANDOFF, _FP_A), (*_BOARD, None)], True), ([(*_BOARD, None)], False)]:
        out = _entry(table, capsys, others, extra=due)
        assert "▸ entry-checks/body_manners: ACTIONABLE" in out
        assert "so a no-op on one needs no command: %s. This entry" % _K_BOARD in _ask(out)
        assert ("--dispose" in _ask(out)) == offer
    ask = _ask(_run_entry(table, capsys, due))
    assert "no-op). This entry ran" in ask, "nothing but the step is open"
    rc, said, err = _dispose(capsys, "entry-checks/body_manners=read")
    assert (rc, err) == (0, "") and "does not settle an entry check. Do what its row asks." in said and "go on" not in said


def test_the_offer_reads_as_before_where_every_finding_takes_a_record(table, ledger, capsys):
    ask = _ask(_entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)]))
    assert "for at most 3 entries or 24 h. This entry ran " in ask


def test_a_disposition_past_the_bound_prints_in_full_again(table, ledger, capsys, monkeypatch):
    f = [(*_HANDOFF, _FP_A)]
    _entry(table, capsys, f)
    assert _dispose(capsys, _K_HANDOFF + "=owned")[0] == 0
    doc, _ = fl.load(ledger)
    old = datetime.now() - timedelta(hours=fl.DEFAULT_MAX_AGE_H + 6)
    doc["dispositions"][_K_HANDOFF]["disposed_at"] = old.strftime("%Y-%m-%dT%H:%M:%S")
    fl.save(ledger, doc)

    out = _entry(table, capsys, f)
    assert "▸ UNCHANGED" not in out and "the record is past its bound" in out

    monkeypatch.setenv(fl.MAX_AGE_ENV, "48")                  # the control: same record, wider bound
    assert "UNCHANGED %s" % _K_HANDOFF in _entry(table, capsys, f)


def test_a_disposition_collapses_for_a_bounded_number_of_entries_then_prints_in_full(
        table, ledger, capsys):
    """guard-6142's cadence: a finding skipped for more than ~3 consecutive iterations is
    opened again even when its content has not moved, because a no-op disposed every
    iteration decays from 'already owned' into 'never read'. The hour bound alone would let
    a busy loop collapse the same row all day."""
    f = [(*_HANDOFF, _FP_A)]
    _entry(table, capsys, f)
    assert _dispose(capsys, _K_HANDOFF + "=owned by g-1-1")[0] == 0
    for n in (1, 2, 3):
        out = _entry(table, capsys, f)
        assert "UNCHANGED %s" % _K_HANDOFF in out and "collapsed entry %d of 3)" % n in out, (n, out)

    spent = _entry(table, capsys, f)
    assert "▸ UNCHANGED" not in spent
    row = [l for l in spent.splitlines() if _K_HANDOFF in l][0]
    assert "candidate_count=9" in row and "owned by g-1-1" in row, "what it was disposed as stays visible"
    assert "collapsed for 3 entries running" in row and "past its bound" not in row
    assert "1 finding(s) need disposition" in spent
    assert fl.load(ledger)[0]["dispositions"][_K_HANDOFF]["collapsed"] == 3, \
        "printing a spent row in full is not another collapsed run"

    assert _dispose(capsys, _K_HANDOFF + "=re-read; still owned by g-1-1")[0] == 0
    assert "collapsed entry 1 of 3)" in _entry(table, capsys, f), "a fresh disposition restarts the count"


def test_the_collapsed_runs_bound_is_tunable_and_a_mistyped_value_does_not_remove_it(
        table, ledger, capsys, monkeypatch):
    f = [(*_HANDOFF, _FP_A)]
    monkeypatch.setenv(fl.MAX_RUNS_ENV, "1")
    _entry(table, capsys, f)
    assert _dispose(capsys, _K_HANDOFF + "=owned")[0] == 0
    assert "collapsed entry 1 of 1)" in _entry(table, capsys, f)
    spent = _entry(table, capsys, f)
    assert "▸ UNCHANGED" not in spent and "entries running" in spent

    monkeypatch.setenv(fl.MAX_RUNS_ENV, "not-a-number")        # falls back to the default, never to 'no bound'
    assert _dispose(capsys, _K_HANDOFF + "=owned again")[0] == 0
    assert "collapsed entry 1 of 3)" in _entry(table, capsys, f)


def test_only_a_run_that_printed_the_collapsed_row_spends_a_collapsed_run(table, ledger, capsys):
    """A --json run is a read for a script; a dry run never reaches the ledger; an entry in
    which the row's content moved printed it in full. None of them may use up the bound."""
    f = [(*_HANDOFF, _FP_A)]
    _entry(table, capsys, f)
    assert _dispose(capsys, _K_HANDOFF + "=owned")[0] == 0
    for _ in range(5):
        rep = _entry(table, capsys, f, as_json=True)
        assert rep["findings"][0]["ledger"]["state"] == "unchanged"
    io_mod.dry_run(md_path=table)
    assert fl.load(ledger)[0]["dispositions"][_K_HANDOFF]["collapsed"] == 0

    _entry(table, capsys, [(*_HANDOFF, _FP_C)])                  # moved: printed in full, not charged
    assert fl.load(ledger)[0]["dispositions"][_K_HANDOFF]["collapsed"] == 0
    assert "collapsed entry 1 of 3)" in _entry(table, capsys, f), "the same content again: still the first collapsed entry"


def test_dispose_refuses_what_the_last_entry_did_not_print_and_says_what_it_did(
        table, ledger, capsys):
    _entry(table, capsys, [(*_HANDOFF, _FP_A)])
    rc, _, err = _dispose(capsys, "always-run-battery/typed-from-memory=because")
    assert rc == 2 and "printed no finding of that name" in err and "These do: %s." % _K_HANDOFF in err
    doc, problem = fl.load(ledger)
    assert problem is None and doc["dispositions"] == {}


def _printed_command(err):
    """The specs of the command a refusal prints, as the shell hands them over."""
    words = shlex.split(err.split("The command: ", 1)[1])
    assert " ".join(words[:3]) == "bash core/scripts/iteration-open.sh --dispose", words
    return words[3:]


@pytest.mark.parametrize("typed, reason", [
    ("handoff-aging-check=it's owned; $5 & `x`", "it's owned; $5 & `x`"),
    ("medium-battery/handoff-aging-check=owned", "owned"),
    ("▸ %s: candidate_count=9" % _K_HANDOFF, None),        # that is the row's own detail, not a reason
    ("%s (9 candidates)=owned" % _K_HANDOFF, "owned"),
    (_K_HANDOFF, None),
    (_K_HANDOFF + "=  ", None),
], ids=["without the stage", "under another stage", "a row pasted whole", "a note behind the name", "no reason", "an empty reason"])
def test_the_command_that_a_refusal_prints_is_taken(table, ledger, capsys, typed, reason):
    """A Mind met this refusal three times or more in one run; it named no command that works ()."""
    _entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)])
    rc, out, err = _dispose(capsys, typed)
    assert rc == 2 and out == "" and err.count("\n") == 1, "refused, in one line"
    assert ("it needs your reason" in err) == (reason is None) == ("no finding of that name" not in err)
    [spec] = _printed_command(err)
    assert spec == "%s=%s" % (_K_HANDOFF, reason or "<why nothing is to be done>")
    assert _dispose(capsys, spec.replace("<why nothing is to be done>", "read, owned"))[0] == 0
    row = fl.load(ledger)[0]["dispositions"][_K_HANDOFF]
    assert row["fp"] == _FP_A and row["reason"] == (reason or "read, owned")


@pytest.mark.parametrize("typed", ["always-run-battery/handoff-aging", "handoff-aging-checks",
                                   "%s and %s" % (_K_HANDOFF, _K_BOARD), "<stage>/<name>", ""])
def test_a_refusal_puts_no_name_in_the_command_that_the_reader_did_not_type(table, ledger, capsys, typed):
    """Copied as printed, it would record a no-op for a finding nobody read."""
    _entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)])
    rc, _, err = _dispose(capsys, typed + "=because")
    assert rc == 2 and _printed_command(err) == ["<one of these>=because"]
    assert "These do: %s, %s." % (_K_BOARD, _K_HANDOFF) in err


def test_a_row_that_is_no_open_finding_needs_no_command_either(table, ledger, capsys):
    """Blind, held and holding rows are printed in the same shape, so a Mind that works through the
    list may type one for each. Nothing is recorded, and the call that also records one says both."""
    responses = _holding_battery(("handoff-aging-check", "candidate_count=7", _WHY),
                                 ("board-ask-age-check", "own_aging_count=2", None))
    rc, body, err = responses["precheck-always-run-battery.sh"]
    responses["precheck-always-run-battery.sh"] = (rc, json.dumps(dict(
        json.loads(body), blind=[{"name": "lane-b", "reason": "rc=2"}],
        held=[{"name": "lane-h", "reason": "a decision", "standing": True}])), err)
    out = _run_entry(table, capsys, responses)
    rows = [_K_HANDOFF, "always-run-battery/lane-b", "always-run-battery/lane-h"]
    assert "▸ BLIND %s" % rows[1] in out and "▸ %s: a decision" % rows[2] in out
    rc, said, err = _dispose(capsys, *[r + "=read" for r in rows], _K_BOARD + "=owned")
    assert rc == 0 and err == "", (rc, err)
    assert [r for r in rows if "nothing to record for %s: " % r in said] == rows
    assert "disposed %s " % _K_BOARD in said and list(fl.load(ledger)[0]["dispositions"]) == [_K_BOARD]


def test_a_wrong_name_where_nothing_takes_a_record_is_told_to_go_on(table, ledger, capsys):
    _entry(table, capsys, [(*_HANDOFF, None)])
    rc, _, err = _dispose(capsys, "always-run-battery/typed-from-memory=because")
    assert rc == 2 and "needs no command: go on." in err and "The command:" not in err


@pytest.mark.parametrize("between", [[], ["--dispose"]], ids=["one option", "one option each"])
def test_one_call_takes_several_specs(table, ledger, capsys, monkeypatch, between):
    """Both as a Mind typed them (); behind one option they were "unrecognized arguments"."""
    _entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)])
    monkeypatch.setattr(sys, "argv", ["iteration-open.py", "--dispose", _K_HANDOFF + "=owned", *between, _K_BOARD + "=read"])
    assert io_mod.main() == 0
    assert {k: r["reason"] for k, r in fl.load(ledger)[0]["dispositions"].items()} == {_K_HANDOFF: "owned", _K_BOARD: "read"}


def test_a_reason_typed_without_quotes_is_taken_whole(table, ledger, capsys):
    """The shell hands it over word by word. Its first word alone was recorded as the reason, and each of the others was
    refused as a name with the whole list behind it."""
    _entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)])
    rc, out, err = _dispose(capsys, _K_HANDOFF + "=not", "mine,", "the", "owner", "has", "it", _K_BOARD.split("/")[1])
    assert rc == 2 and out.count("disposed") == 1 and err.count("refused") == 1
    assert "--dispose '%s=<why" % _K_BOARD in err, "a row's own short name is no part of the reason before it"
    assert {k: r["reason"] for k, r in fl.load(ledger)[0]["dispositions"].items()} == {_K_HANDOFF: "not mine, the owner has it"}


@pytest.mark.parametrize("wrong", ["typed-from-memory=because", "medium-battery/typed-from-memory"])
def test_a_spec_behind_a_refused_one_is_still_taken(table, ledger, capsys, wrong):
    """And a wrong name behind a good one is refused, never read as a part of the reason before it."""
    _entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, _FP_B)])
    rc, _, err = _dispose(capsys, _K_HANDOFF + "=owned", wrong, _K_BOARD + "=read")
    assert rc == 2 and err.count("refused") == 1 and "refused %s: " % wrong.partition("=")[0] in err
    assert {k: r["reason"] for k, r in fl.load(ledger)[0]["dispositions"].items()} == {_K_HANDOFF: "owned", _K_BOARD: "read"}


def test_a_ledger_that_does_not_name_the_rows_without_a_record_yet(table, ledger, capsys):
    """The one an older version wrote: such a row is a wrong name until the next entry, and the rest is as ever."""
    _entry(table, capsys, [(*_HANDOFF, _FP_A), (*_BOARD, None)])
    doc = fl.load(ledger)[0]
    del doc["last_run"]["no_record"]
    fl.save(ledger, doc)
    rc, out, err = _dispose(capsys, _K_BOARD + "=read", _K_HANDOFF + "=owned")
    assert rc == 2 and "printed no finding of that name" in err and "disposed %s " % _K_HANDOFF in out


def test_dispose_needs_a_reason_and_an_equals_sign(table, ledger, capsys):
    _entry(table, capsys, [(*_HANDOFF, _FP_A)])
    for spec in (_K_HANDOFF + "=", _K_HANDOFF + "=   ", _K_HANDOFF):
        assert _dispose(capsys, spec)[0] == 2, spec
    assert fl.load(ledger)[0]["dispositions"] == {}


def test_a_mixed_dispose_call_records_what_attaches_and_still_fails(table, ledger, capsys):
    _entry(table, capsys, [(*_HANDOFF, _FP_A)])
    rc, out, err = _dispose(capsys, _K_HANDOFF + "=owned", "always-run-battery/nope=x")
    assert rc == 2, "a refused spec must never read as a recorded one"
    assert "disposed %s" % _K_HANDOFF in out and "refused always-run-battery/nope" in err
    assert list(fl.load(ledger)[0]["dispositions"]) == [_K_HANDOFF]


def test_a_worker_body_gets_no_ledger_and_cannot_dispose(table, tmp_path, monkeypatch, capsys):
    """The file is agent-wide state: a worker neither reads nor writes it (the meter makes
    the same split). Its entry prints every finding in full and never offers --dispose."""
    path = tmp_path / fl.LEDGER_FILENAME
    monkeypatch.setenv("BODY_ROLE", "worker")
    monkeypatch.setenv(fl.LEDGER_ENV, path.as_posix())
    out = _entry(table, capsys, [(*_HANDOFF, _FP_A)])
    assert "▸ %s: candidate_count=9" % _K_HANDOFF in out
    assert "▸ UNCHANGED" not in out and "ledger:" not in out and "--dispose" not in out
    assert not path.exists(), "a worker Body must not write agent-wide state"
    rc, _, err = _dispose(capsys, _K_HANDOFF + "=x")
    assert rc == 2 and "reducer-side" in err and not path.exists()


def test_the_ledger_stays_off_under_pytest_without_an_explicit_path(table, monkeypatch, capsys):
    """A bound agent would normally switch the ledger on. Under pytest it must not, or a
    test run rewrites the live agent's dispositions."""
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    live = fl.ledger_path({"MIND_AGENT": "alpha"})
    before = live.stat().st_mtime_ns if live.exists() else None
    rep = _entry(table, capsys, [(*_HANDOFF, _FP_A)], as_json=True)
    assert rep["ledger"]["enabled"] is False and "test run" in rep["ledger"]["off_reason"]
    assert "ledger" not in rep["findings"][0]
    assert (live.stat().st_mtime_ns if live.exists() else None) == before


def test_a_corrupt_ledger_fails_open_says_so_and_is_repaired_by_the_run(table, ledger, capsys):
    ledger.write_text("{not json", encoding="utf-8")
    io_mod.run(runner=make_runner(_battery((*_HANDOFF, _FP_A))), md_path=table)
    cap = capsys.readouterr()
    assert "▸ %s: candidate_count=9" % _K_HANDOFF in cap.out and "▸ UNCHANGED" not in cap.out
    assert "ledger unparseable" in cap.err, "a broken ledger is named, never read as empty"
    assert fl.load(ledger)[1] is None, "the run wrote a valid document over the broken one"


def test_an_unwritable_ledger_still_classifies_and_says_the_write_failed(
        table, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    monkeypatch.setenv(fl.LEDGER_ENV, (tmp_path / "no-such-dir" / "l.json").as_posix())
    io_mod.run(runner=make_runner(_battery((*_HANDOFF, _FP_A))), md_path=table)
    cap = capsys.readouterr()
    assert "▸ %s: candidate_count=9" % _K_HANDOFF in cap.out
    assert "ledger not written" in cap.err and "--dispose has nothing" in cap.err


def test_a_json_run_annotates_but_never_writes(table, ledger, capsys):
    f = [(*_HANDOFF, _FP_A)]
    _entry(table, capsys, f)
    _dispose(capsys, _K_HANDOFF + "=owned")
    before = ledger.read_bytes()
    rep = _entry(table, capsys, f, as_json=True)
    assert ledger.read_bytes() == before, "a --json run is a read for a script"
    assert rep["findings"][0]["ledger"]["state"] == "unchanged"
    assert rep["findings"][0]["ledger"]["reason"] == "owned"
    assert rep["ledger"]["enabled"] is True and rep["ledger"]["unchanged"] == 1
    assert rep["status"] == "findings", "status stays orthogonal: an unchanged finding is a finding"


def test_dry_run_neither_reads_nor_writes_the_ledger(table, ledger):
    io_mod.dry_run(md_path=table)
    assert not ledger.exists()


def test_the_imperative_stays_last_and_offers_dispose_only_while_something_is_open(
        table, ledger, capsys):
    f = [(*_HANDOFF, _FP_A)]
    first = _entry(table, capsys, f)
    last = [l for l in first.splitlines() if l.strip()][-1]
    assert last.startswith("[iteration-open] NEXT ACTION REQUIRED:")
    assert "--dispose '<stage>/<name>=<reason>'" in last and "for at most 3 entries or 24 h" in last
    _dispose(capsys, _K_HANDOFF + "=owned")
    second = _entry(table, capsys, f)
    last = [l for l in second.splitlines() if l.strip()][-1]
    assert last.startswith("[iteration-open] NEXT ACTION REQUIRED:")
    assert "--dispose" not in last, "nothing is open, so there is nothing to offer"
    assert "no new findings; 1 unchanged since a recorded disposition" in second


def test_all_unchanged_beside_a_blind_stage_is_not_read_as_an_all_clear(table, ledger, capsys):
    """guard-4093 applied to the new verdict: 'no new findings' must not outvote a blind lane."""
    f = [(*_HANDOFF, _FP_A)]
    blind = {"precheck-sentinel-battery.sh": (0, "", "spawn failed")}
    _entry(table, capsys, f, extra=blind)
    _dispose(capsys, _K_HANDOFF + "=owned")
    out = _entry(table, capsys, f, extra=blind)
    assert ("no new findings; 1 unchanged since a recorded disposition; 1 stage(s)/lane(s) "
            "blind, so the rest is UNREACHABLE, not clean") in out


def test_a_batterys_fingerprint_is_carried_through_untouched_and_absence_stays_absent():
    got = io_mod._findings_from("s", {"findings": [
        {"name": "a", "detail": ["x=1"], "fp": "abc123"},
        {"name": "b", "detail": ["y=2"]},
        {"name": "c", "detail": ["z=3"], "fp": ""},
    ]})
    assert got[0]["fp"] == "abc123"
    assert "fp" not in got[1] and "fp" not in got[2], "no fingerprint, no collapse"


def _real_battery_reply(capsys, handoff_payload):
    """The REAL always-run battery with its lanes stubbed, as iteration-open's stage reply.
    The `fp` key is a contract between two scripts; this is the test that crosses it."""
    spec = importlib.util.spec_from_file_location(
        "always_run_battery_for_ledger", SCRIPTS / "precheck-always-run-battery.py")
    bat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bat)

    def lane_runner(argv, timeout):
        if argv[0].endswith("budget-meter.sh"):
            return 0, "run\n", None
        if argv[0] == "handoff-aging-check.sh":
            return 0, json.dumps(handoff_payload), None
        return 0, "{}", None

    capsys.readouterr()
    bat.run(as_json=True, lane_runner=lane_runner)
    return {"precheck-always-run-battery.sh":
            (0, capsys.readouterr().out.strip().splitlines()[-1], None)}


def test_a_real_battery_fingerprint_collapses_across_clock_drift_and_not_across_a_new_member(
        table, ledger, capsys):
    """End to end through the real battery. Between entry 1 and 2 only the clock moved:
    the candidate aged, and the scan grew by one goal. Between 2 and 3 a DIFFERENT handoff
    became the candidate, behind the same count."""
    def payload(handoff, age, scanned):
        return {"candidate_count": 1, "candidates": [{"handoff_id": handoff, "age_hours": age}],
                "scanned": scanned, "inbound": {"scanned_pending": scanned // 100,
                                                "matched_count": 3, "reported": []},
                "failed": []}

    first = _run_entry(table, capsys, _real_battery_reply(capsys, payload("h-1", 80.1, 4270)))
    assert "▸ %s: candidate_count=1" % _K_HANDOFF in first and "▸ UNCHANGED" not in first
    assert "ledger: 1 of 1 finding(s) carry a fingerprint" in first
    assert _dispose(capsys, _K_HANDOFF + "=owned by g-374-720")[0] == 0

    drifted = _run_entry(table, capsys, _real_battery_reply(capsys, payload("h-1", 80.9, 4271)))
    assert "UNCHANGED %s" % _K_HANDOFF in drifted, "an age and a scan counter are not a change"

    swapped = _run_entry(table, capsys, _real_battery_reply(capsys, payload("h-2", 80.9, 4271)))
    assert "▸ UNCHANGED" not in swapped and "its content changed" in swapped, \
        "a different member behind the same count is exactly what the ledger must not hide"


_K_CLAIMS = "deferrable-battery/abandoned-claim-check"
_K_DRIFT = "deferrable-battery/defer-drift-check"


def _real_deferrable_reply(capsys, tmp_path, claims, drift):
    """The REAL deferrable battery, restricted to two lanes whose output is stubbed, as the
    deferrable stage's reply (g-115-14266). `claims` and `drift` are those lanes' stdout. As
    with the always-run battery, `fp` is a contract between two scripts and this crosses it."""
    spec = importlib.util.spec_from_file_location(
        "deferrable_battery_for_ledger", SCRIPTS / "precheck-deferrable-battery.py")
    bat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bat)
    outputs = {"abandoned-claim-check.sh": claims, "defer-drift-check.sh": drift}

    def lane_runner(argv, timeout):
        if argv[0] == bat._METER:
            return 0, ("run\n" if argv[1] == "check" else ""), None, ""
        return 0, outputs[argv[0]], None, ""

    agent_dir = tmp_path / "deferrable-agent"
    (agent_dir / "session").mkdir(parents=True, exist_ok=True)
    capsys.readouterr()
    bat.run(as_json=True, runner=lane_runner, only={"abandoned-claim-check", "defer-drift-check"},
            env={"MIND_AGENT_DIR": str(agent_dir)})
    return {"precheck-deferrable-battery.sh": (0, capsys.readouterr().out.strip(), None)}


def _claims_text(releasable, scanned, age):
    return ("[abandoned-claim] scanned=%d claimed_open=26 in_flight_rows=20 abandoned=2 "
            "releasable=1 carrier_held=5 threshold=180m authoritative=True dead_holder=0 "
            "dead_holder_examined=6 dead_holder_unread=0\n"
            "  hold       g-9-9 claimed_by=bravo age=%dm | held\n"
            "             held because: holder session is live: carrier is %dm old\n"
            "  RELEASABLE %s claimed_by=alpha age=%dm | a title\n"
            "             holder carrier: %dm old on host-a\n"
            % (scanned, age + 5000, age // 60, releasable, age, age // 60))


def _drift_json(goal, hours, scanned):
    return json.dumps({"scanned": scanned, "drift_count": 1, "uncovered_ids": [],
                       "drifted": [{"goal_id": goal, "hours_past": hours}],
                       "on_schedule_expiry_count": 0, "on_schedule_expiry": [],
                       "now": "2026-11-16T16:00:35"})


def test_a_real_deferrable_finding_is_disposed_by_name_and_collapses_while_its_content_holds(
        table, ledger, capsys, tmp_path):
    """, end to end through the real deferrable battery. Entry 1 prints two findings
    in full, each carrying a fingerprint, and `--dispose` accepts one by its stage/lane name. Between
    entries 1 and 2 only clocks and population counters moved (the claim aged, the hold rows and
    header counters shifted, the drift scan grew by two goals), so entry 2 prints the disposed
    finding as ONE unchanged line and the other, never disposed, in full. At entry 3 a DIFFERENT
    goal became releasable behind the same count: it prints in full again."""
    def reply(claims, drift):
        return _real_deferrable_reply(capsys, tmp_path, claims, drift)

    first = _run_entry(table, capsys, reply(_claims_text("g-1-1", 2026, 300),
                                            _drift_json("g-5-5", 12.5, 5153)))
    assert "▸ %s" % _K_CLAIMS in first and "▸ %s" % _K_DRIFT in first
    assert "▸ UNCHANGED" not in first
    assert "ledger: 2 of 2 finding(s) carry a fingerprint" in first
    rc, out, err = _dispose(capsys, _K_CLAIMS + "=owned by g-374-720; release is the holder's")
    assert rc == 0 and "disposed %s (fp " % _K_CLAIMS in out, (rc, out, err)

    second = _run_entry(table, capsys, reply(_claims_text("g-1-1", 2024, 412),
                                             _drift_json("g-5-5", 13.9, 5155)))
    assert "▸ UNCHANGED %s" % _K_CLAIMS in second
    assert "dispositioned: owned by g-374-720; release is the holder's" in second
    assert "UNCHANGED %s" % _K_DRIFT not in second, "never disposed: it prints in full"
    assert "▸ %s" % _K_DRIFT in second
    assert "ledger: 2 of 2 finding(s) carry a fingerprint; 1 unchanged" in second

    third = _run_entry(table, capsys, reply(_claims_text("g-2-2", 2024, 412),
                                            _drift_json("g-5-5", 13.9, 5155)))
    assert "▸ UNCHANGED" not in third and "its content changed" in third, \
        "a different member behind the same count is exactly what the ledger must not hide"
    assert "owned by g-374-720" in [l for l in third.splitlines() if _K_CLAIMS in l][0]


def test_the_wrapper_keeps_the_saved_report_and_the_rc_for_a_dispose_call(tmp_path):
    """--dispose is a ledger write, not a loop entry. The wrapper must not replace the
    entry's saved report with its one line (the clobber --dry-run already guards against),
    and must keep its rc: run mode forces 0, which would read a refused disposition as a
    recorded one."""
    BASH, wrapper, stub, report, env = _stub_wrapper(tmp_path)
    stub.write_text(
        'import sys\n'
        'if any(a == "--dispose" or a.startswith("--dispose=") for a in sys.argv):\n'
        '    print("disposed stub")\n'
        '    sys.exit(2)\n'
        'print("STAGE  rc  elapsed  note")\n'
        'print("[iteration-open] NEXT ACTION REQUIRED: dispose the findings")\n',
        encoding="utf-8",
    )
    entry = subprocess.run([BASH, wrapper.as_posix(), "--apply"],
                           capture_output=True, text=True, timeout=120, env=env)
    assert entry.returncode == 0
    saved = report.read_text(encoding="utf-8")
    assert "NEXT ACTION REQUIRED" in saved

    for args in (["--dispose", "k=v"], ["--dispose=k=v"]):
        run = subprocess.run([BASH, wrapper.as_posix(), *args],
                             capture_output=True, text=True, timeout=120, env=env)
        assert run.returncode == 2, "a refused disposition must not exit 0 (%s)" % args
        assert "disposed stub" in run.stdout
        assert "full report also saved" not in run.stdout, "no report was produced to point at"
        assert "wrapper_failed" not in run.stdout and "SILENT RUN" not in run.stdout
        assert report.read_text(encoding="utf-8") == saved, \
            "--dispose replaced the entry's saved report (%s)" % args


# --- the HOLDING class () ------------------------------------------
# A finding its battery marks `holding` is a mechanism working as designed. It prints under its
# own heading, stays out of the ledger and out of every count of what needs a decision, and a
# verdict that has nothing but such rows must not read as an all-clear (guard-4093).

def _holding_battery(*items):
    """The always-run battery's reply for (name, detail, holding-reason-or-None) rows."""
    rows = []
    for name, detail, why in items:
        row = {"name": name, "phase": "0.5b", "detail": [detail], "fp": _FP_A}
        if why:
            row["holding"] = why
        rows.append(row)
    return {"precheck-always-run-battery.sh":
            (0, json.dumps({"findings": rows, "blind": []}), None)}


_WHY = "7 aged handoff(s), every one already escalated and in its cooldown"


def test_a_batterys_holding_reason_is_carried_through_untouched_and_absence_stays_absent():
    got = io_mod._findings_from("s", {"findings": [
        {"name": "a", "detail": ["x=1"], "holding": "no digest is due"},
        {"name": "b", "detail": ["y=2"]},
        {"name": "c", "detail": ["z=3"], "holding": ""},
    ]})
    assert got[0]["holding"] == "no digest is due"
    assert "holding" not in got[1] and "holding" not in got[2], "no reason, no holding"


def test_a_holding_finding_prints_under_its_own_heading_and_the_verdict_says_so(table, capsys):
    out = _run_entry(table, capsys,
                     _holding_battery(("handoff-aging-check", "candidate_count=7", _WHY)))
    assert "\nFINDINGS\n" not in out, "nothing needs disposition, so there is no FINDINGS block"
    assert ("\nHOLDING (a mechanism working as designed: no action is available on these now;"
            in out)
    assert "  ▸ %s: candidate_count=7 -- holding: %s" % (_K_HANDOFF, _WHY) in out
    assert "(no finding needs disposition; 1 holding (no action available now))" in out
    assert "all dispatched lanes clean" not in out, "a holding row is not a clean lane"
    last = [l for l in out.splitlines() if l.strip()][-1]
    assert last.startswith("[iteration-open] NEXT ACTION REQUIRED:")
    assert "HOLDING rows above need no disposition" in last


def test_a_holding_row_beside_an_open_one_is_counted_out_of_what_needs_disposition(table, capsys):
    out = _run_entry(table, capsys, _holding_battery(
        ("handoff-aging-check", "candidate_count=7", _WHY),
        ("board-ask-age-check", "own_aging_count=2", None)))
    findings = out.split("\nFINDINGS\n")[1].split("\nHOLDING")[0]
    assert "▸ %s: own_aging_count=2" % _K_BOARD in findings
    assert "handoff-aging-check" not in findings, "a holding row never prints as a finding"
    assert "(1 finding(s) need disposition; 1 holding (no action available now))" in out


def test_an_entry_without_a_holding_row_prints_no_holding_heading_and_no_holding_clause(
        table, capsys):
    out = _entry(table, capsys, [_HANDOFF[:2] + (None,)])
    assert "HOLDING" not in out and " holding " not in out
    assert "(1 finding(s) need disposition)" in out


def test_holding_rows_beside_a_blind_stage_are_not_read_as_an_all_clear(table, capsys):
    responses = _holding_battery(("handoff-aging-check", "candidate_count=7", _WHY))
    responses["precheck-sentinel-battery.sh"] = (0, "", "spawn failed")
    out = _run_entry(table, capsys, responses)
    assert ("no finding needs disposition; 1 holding (no action available now); 1 stage(s)/lane(s) "
            "blind, so the rest is UNREACHABLE, not clean") in out


def test_a_holding_finding_stays_out_of_the_ledger_and_the_ledger_line_counts_what_it_prints(
        table, ledger, capsys):
    responses = _holding_battery(("handoff-aging-check", "candidate_count=7", _WHY),
                                 ("board-ask-age-check", "own_aging_count=2", None))
    out = _run_entry(table, capsys, responses)
    assert "ledger: 1 of 1 finding(s) carry a fingerprint; 0 unchanged" in out
    assert "nothing to record" in _dispose(capsys, _K_HANDOFF + "=owned")[1], \
        "a holding row has nothing to disposition and is not in the ledger"
    assert _dispose(capsys, _K_BOARD + "=owned by g-374-720")[0] == 0
    assert list(fl.load(ledger)[0]["dispositions"]) == [_K_BOARD]


def test_holding_findings_do_not_make_the_precheck_skill_due(monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "reducer")
    only_holding = _verdict_of([{"name": "a", "holding": "no digest is due"},
                                {"name": "b", "holding": _WHY}])
    assert only_holding["verdict"] == "skip", only_holding
    beside_one = _verdict_of([{"name": "a", "holding": "no digest is due"}, {"name": "b"}])
    assert beside_one["verdict"] == "required", beside_one
    assert any("1 finding(s) to dispose" in r and "UNCHANGED" not in r
               for r in beside_one["reasons"]), beside_one


def test_a_real_battery_holds_a_cooldown_backed_handoff_list_and_counts_the_first_one_that_is_not(
        table, capsys):
    """End to end through the real always-run battery, and the induced true positive the
    narrowing owes (guard-3351): one handoff off its cooldown turns the same lane back into
    a finding that needs a disposition."""
    def payload(*cooldowns):
        cands = [{"goal_id": "g-1-%d" % i, "age_hours": 90.0, "on_cooldown": c}
                 for i, c in enumerate(cooldowns)]
        return {"candidate_count": len(cands), "candidates": cands, "scanned": 4270,
                "failed": [], "fired": [], "rerouted": []}

    held = _run_entry(table, capsys, _real_battery_reply(capsys, payload(True, True, True)))
    assert "-- holding: 3 aged handoff(s), every one already escalated and in its cooldown" in held
    assert "\nFINDINGS\n" not in held
    assert "no finding needs disposition; 1 holding (no action available now)" in held

    live = _run_entry(table, capsys, _real_battery_reply(capsys, payload(True, False, True)))
    assert "\nHOLDING" not in live, "one handoff off its cooldown is an action: the finding counts"
    assert "▸ %s: candidate_count=3" % _K_HANDOFF in live
    assert "(1 finding(s) need disposition)" in live


# --- : what the body is owed rides the SELECTION line, in each of its forms ------------------------------

OWED_WORDS = "body owes: keep (run bash core/scripts/body-manners.sh act)"


def _selection_lines(capsys):
    return [l for l in capsys.readouterr().out.splitlines() if l.startswith("SELECTION:")]


@pytest.mark.parametrize("selector", [
    (0, "[]", None),
    (0, json.dumps(ALL_BLOCKED_PAYLOAD), None),
    (0, "not json", None),
])
def test_the_selection_line_carries_what_the_body_is_owed(table, capsys, monkeypatch, selector):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)
    monkeypatch.setattr(body_manners, "owes", lambda *a, **k: OWED_WORDS, raising=False)
    io_mod.run(runner=make_runner({"goal-selector.sh": selector}), md_path=table)
    lines = _selection_lines(capsys)
    assert len(lines) == 1 and OWED_WORDS in lines[0]  # a report cut down to this one line still asks


def test_a_mind_without_a_body_gets_the_selection_line_it_always_got(table, capsys, monkeypatch):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    monkeypatch.setattr(body_manners, "owes", lambda *a, **k: pytest.fail("no body, so nothing is read"), raising=False)
    io_mod.run(runner=make_runner({}), md_path=table)
    assert _selection_lines(capsys) == ["SELECTION: 0 candidate(s); top: (none)"]


# --- : two entries without a close between them run the checks once ------------------------------------

CHECKS = ["precheck-always-run-battery.sh", "precheck-medium-battery.sh"]
FRESH = ["orchestrator-entry-battery.sh", "precheck-sentinel-battery.sh", "goal-selector.sh"]


class _HomeEntries:
    """Loop entries of a Mind with a body, through run(); the queue is a file, the clock is moved by ageing what was saved."""

    def __init__(self, root, table, capsys):
        self.root, self.table, self.capsys = root, table, capsys
        self.goals = [{"id": "g-101-02", "recurring": True, "status": "pending", "lastAchievedAt": "2026-12-24T20:16:40"},
                      {"id": "g-101-03", "status": "pending"}]

    @property
    def saved(self):
        return self.root / "agent" / "session" / io_mod._SAVED_CHECKS

    def write_queue(self):
        (self.root / "world" / "aspirations.jsonl").write_text(
            json.dumps({"id": "asp-101", "status": "active", "goals": self.goals}) + "\n", encoding="utf-8")

    def enter(self, apply=True, checks=(0, json.dumps({"findings": [{"name": "lane-x", "detail": ["found once"]}], "blind": []}), None)):
        """(the scripts this entry ran, its report)."""
        self.write_queue()
        ran = []
        io_mod.run(apply=apply, runner=make_runner({CHECKS[0]: checks}, record=ran), md_path=self.table)
        return [argv[0] for argv in ran], self.capsys.readouterr().out

    def age(self, minutes):
        doc = json.loads(self.saved.read_text(encoding="utf-8"))
        doc["at"] = (datetime.fromisoformat(doc["at"]) - timedelta(minutes=minutes)).isoformat()
        self.saved.write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture()
def entries(tmp_path, monkeypatch, table, capsys):
    import _paths
    import body_manners
    for name in ("agent", "world"):
        (tmp_path / name / "session").mkdir(parents=True)
        monkeypatch.setattr(_paths, "%s_DIR" % name.upper(), tmp_path / name)
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path / "agent"))
    monkeypatch.delenv("BODY_ROLE", raising=False)
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)
    monkeypatch.setattr(body_manners, "owes", lambda *a, **k: "")
    return _HomeEntries(tmp_path, table, capsys)


def test_two_entries_without_a_close_run_the_checks_once(entries):
    first, _ = entries.enter()
    assert set(CHECKS) <= set(first)
    again, report = entries.enter()
    assert not set(CHECKS) & set(again)
    assert set(FRESH) <= set(again)                     # what can stop the Mind or choose its next step is read every time
    assert report.count("NOT RUN AGAIN") == 2 and "found once" in report


@pytest.mark.parametrize("change", [
    {"goals": lambda g: g[0].update(lastAchievedAt="2026-12-24T20:30:00")},
    {"goals": lambda g: g[1].update(status="completed")},
    {"goals": lambda g: g[1].update(status="skipped")},
    {"age": 10}, {"age": -5},
], ids=["a repeating goal closed", "a goal completed", "a goal skipped", "10 minutes old", "from the future"])
def test_a_close_or_ten_minutes_run_the_checks_again(entries, change):
    entries.enter()
    if "goals" in change:
        change["goals"](entries.goals)
    else:
        entries.age(change["age"])
    assert set(CHECKS) <= set(entries.enter()[0])


def test_a_waiting_word_of_the_member_runs_the_checks_again(entries, monkeypatch, tmp_path):
    """A goal the member gives or takes back waits in the spool until the first of the two stages applies it."""
    inbound = tmp_path / "spool" / "owner+home" / "inbound"
    inbound.mkdir(parents=True)
    monkeypatch.setenv("INBOUND_SPOOL_ROOT", str(tmp_path / "spool"))
    monkeypatch.setenv("INBOUND_ENVIRONMENT_KEY", "owner+home")
    entries.enter()
    (inbound / ".tmp-1.json").write_text("{}", encoding="utf-8")      # still being written: the drain skips it too
    assert not set(CHECKS) & set(entries.enter()[0])
    word = inbound / "1788847706970-a.json"
    word.write_text("{}", encoding="utf-8")
    assert set(CHECKS) <= set(entries.enter()[0])
    word.unlink()                                                     # applied: the checks rest again
    assert not set(CHECKS) & set(entries.enter()[0])


def test_a_goal_that_closed_while_the_checks_ran_runs_them_again(entries, monkeypatch):
    save = io_mod._save_checks

    def close_then_save(*args):
        entries.goals[1].update(status="skipped")
        entries.write_queue()
        save(*args)

    monkeypatch.setattr(io_mod, "_save_checks", close_then_save)
    entries.enter()
    assert set(CHECKS) <= set(entries.enter()[0])


def test_a_claim_and_a_new_goal_are_no_close(entries):
    entries.enter()
    entries.goals[1].update(status="in-progress", claimed_by="resident")
    entries.goals.append({"id": "g-101-04", "status": "pending"})
    assert not set(CHECKS) & set(entries.enter()[0])


@pytest.mark.parametrize("checks", [(124, "", "timed out"), (0, "not json", None),
                                    (0, json.dumps({"findings": [], "blind": [{"name": "x", "reason": "unread"}]}), None)],
                         ids=["killed", "unreadable", "blind"])
def test_a_check_that_was_not_read_is_never_kept(entries, checks):
    entries.enter(checks=checks)
    assert not entries.saved.exists()
    assert set(CHECKS) <= set(entries.enter()[0])


@pytest.mark.parametrize("text", ["", "[]", '{"at": "x"}', '{"at": null, "stages": 3}'])
def test_a_broken_file_runs_the_checks(entries, text):
    entries.saved.write_text(text, encoding="utf-8")
    assert set(CHECKS) <= set(entries.enter()[0])


@pytest.mark.parametrize("who", ["no body", "worker", "dry"])
def test_every_other_entry_runs_them_and_keeps_nothing(entries, monkeypatch, who):
    import body_manners
    if who == "no body":
        monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    elif who == "worker":
        monkeypatch.setenv("BODY_ROLE", "worker")
    for _ in range(2):
        assert set(CHECKS) <= set(entries.enter(apply=who != "dry")[0])
    assert not entries.saved.exists()


# --- : while nothing is offered, a character's Mind is told to rest ----------------------------------------

REST_CALL = 'Bash("bash core/scripts/body-manners.sh rest 500", timeout=600000)'


@pytest.fixture()
def resting(tmp_path, monkeypatch):
    """A character's Mind that owes nothing, and one goal of its own that comes due in 2099. Returns the module it is read by."""
    import _paths
    import body_manners
    goal = {"id": "g-101-02", "title": "sweep", "status": "pending", "participants": ["agent"], "deferred_until": "2099-01-01T00:00:00"}
    for name in ("agent", "world"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(_paths, "%s_DIR" % name.upper(), tmp_path / name)
    (tmp_path / "agent" / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-101", "title": "a", "status": "active", "goals": [goal]}) + "\n", encoding="utf-8")
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)
    monkeypatch.setattr(body_manners, "_own_key", lambda root: "rowan-1")
    monkeypatch.setattr(body_manners, "owes", lambda *a, **k: "")
    return body_manners


def _report(capsys, selector=(0, "[]", None), md_path=None):
    """(the SELECTION line, the report's last line, the whole report)."""
    io_mod.run(runner=make_runner({"goal-selector.sh": selector}), md_path=md_path)
    out = capsys.readouterr().out
    [line] = [l for l in out.splitlines() if l.startswith("SELECTION:")]
    return line, out.rstrip().splitlines()[-1], out


def test_a_characters_mind_is_told_to_rest_while_nothing_is_offered(table, capsys, resting):
    line, last, _ = _report(capsys, md_path=table)
    assert line == ("SELECTION: 0 candidate(s); top: (none); REST: " + REST_CALL
                    + ", then the next round; next due: g-101-02 (agent) sweep at 2099-01-01T00:00:00Z")
    assert last.startswith("[iteration-open] NEXT ACTION REQUIRED:") and last.count(REST_CALL) == 1
    assert last.index("Run " + REST_CALL) < last.index("go into the next round: Skill('aspirations') with args='loop'")
    # the digest's branch for an empty queue files new goals and buys research, so the step that leads there is not named
    assert "Phase 2: Skill(aspirations-select)" not in last and "enter execution" not in last and "body-manners.sh act" not in last


@pytest.mark.parametrize("due", [("keep",), ("first", "keep"), ("first", "record", "keep")], ids="-".join)
def test_the_rests_command_stands_whole_in_what_run_5s_mind_read(table, capsys, monkeypatch, resting, due):
    """It cut the report down to `grep SELECTION | cut -c1-250`, 29 times in ten minutes: that much has to hold the command, also
    behind the longest words for what the body is owed. They come first."""
    owed = "body owes: %s (run bash core/scripts/body-manners.sh act)" % ", ".join(dict(resting.OWED)[name] for name in due)
    monkeypatch.setattr(resting, "owes", lambda *a, **k: owed)
    line, last, _ = _report(capsys, md_path=table)
    assert line.startswith("SELECTION: 0 candidate(s); top: (none) | " + owed + "; then REST: " + REST_CALL)
    assert REST_CALL in line[:250]
    assert last.index("First run `bash core/scripts/body-manners.sh act`") < last.index("Then run " + REST_CALL)


@pytest.mark.parametrize("due", [(), ("record", "keep")], ids=["owed nothing", "owed most"])
def test_a_mind_whose_only_offer_is_the_goal_that_waits_is_told_to_rest(table, capsys, monkeypatch, resting, due):
    """HOLD has it pass over that goal, so nothing is left to take. The call stands within the 250 characters run 5's Mind read,
    however long the goal's title is, and the report's last line sends it to no claim. With another goal on offer it names no rest."""
    import _paths
    from datetime import datetime, timedelta, timezone
    sent = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
    waiting = {"id": "g-200-103", "title": "w" * 90, "status": "pending", "participants": ["agent"],
               "body_aspire": {"phrase": "look at the well", "sent_at": sent}}
    (_paths.WORLD_DIR / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-200", "title": "a", "status": "active", "goals": [waiting]}) + "\n", encoding="utf-8")
    owed = "body owes: %s (run bash core/scripts/body-manners.sh act)" % ", ".join(dict(resting.OWED)[name] for name in due) if due else ""
    asked = []
    monkeypatch.setattr(resting, "owes", lambda *a, **k: asked.append(k["resting"]) or owed)
    row = {"goal_id": "g-200-103", "source": "world", "score": 7.18, "title": "w" * 90}
    line, last, _ = _report(capsys, (0, json.dumps([row]), None), table)
    assert line.startswith("SELECTION: 1 candidate(s); top: g-200-103 (its aspire waits)" + (" | " + owed + "; then" if owed else ";")
                           + " REST: " + REST_CALL)
    assert REST_CALL in line[:250]
    assert "the selector offers nothing but the goal whose aspire waits" in last and "Phase 2: Skill(aspirations-select)" not in last
    beside = dict(row, goal_id="g-200-104")
    line, last, _ = _report(capsys, (0, json.dumps([row, beside]), None), table)
    assert "REST" not in line and "next due" not in line and "Phase 2: Skill(aspirations-select)" in last
    monkeypatch.setattr(resting, "_own_key", lambda root: "")  # the resident of a whole environment
    line, last, _ = _report(capsys, (0, json.dumps([row]), None), table)
    assert "REST" not in line and "Phase 2: Skill(aspirations-select)" in last
    assert asked == [True, False, False]


def test_goals_that_are_all_blocked_are_a_rest_too_and_the_line_says_what_blocks_them(table, capsys, resting):
    """The all-blocked handler files new goals and buys research, in each wait. A goal recorded as failed is blocked for 30
    minutes, so with the others done the one loop would have come there."""
    reasons = dict(ALL_BLOCKED_PAYLOAD["by_reason"], infrastructure={"count": 0, "goal_ids": []})
    line, last, out = _report(capsys, (0, json.dumps(dict(ALL_BLOCKED_PAYLOAD, by_reason=reasons)), None), table)
    assert REST_CALL in line and line.endswith("; blocked: 7 (defer_reason=4, blocked_by=3)") and REST_CALL in last
    assert "ALL BLOCKED" not in out and "all-blocked handler" not in out


def test_a_wait_that_ended_since_the_selector_ran_is_no_rest(table, capsys, monkeypatch, resting):
    """The selector runs some seconds before the line is printed. The goal is on offer again then, and nothing would end the rest
    before its 500 s."""
    monkeypatch.setattr(resting, "only_the_wait", lambda *a, **k: True)  # so it stood then; the queue holds no wait any more
    row = {"goal_id": "g-200-103", "source": "world", "score": 7.18, "title": "sweep"}
    line, last, _ = _report(capsys, (0, json.dumps([row]), None), table)
    assert line == "SELECTION: 1 candidate(s); top: g-200-103 (7.18) sweep" and "Phase 2: Skill(aspirations-select)" in last


@pytest.mark.parametrize("selector", [(0, "not json", None), (3, "", None),
                                      (0, json.dumps([{"goal_id": "g-9-9", "score": 1.0, "title": "sweep the yard"}]), None)],
                         ids=["an answer that does not read", "a selector that failed", "a goal on offer"])
def test_a_failed_read_and_a_goal_on_offer_are_no_rest(table, capsys, resting, selector):
    line, last, _ = _report(capsys, selector, table)
    assert "REST" not in line and "body-manners.sh rest" not in last and "Phase 2: Skill(aspirations-select)" in last


def test_a_worker_body_is_not_sent_into_the_reducers_loop(table, capsys, monkeypatch, resting):
    monkeypatch.setenv("BODY_ROLE", "worker")
    line, last, _ = _report(capsys, md_path=table)
    assert "REST" not in line and "dispose, then worker-loop Phase 2 CLAIM" in last and "args='loop'" not in last


def test_a_rest_that_cannot_be_worked_out_leaves_the_line_as_it_was(table, capsys, monkeypatch, resting):
    def broken(*a, **k):
        raise OSError("the queue does not read")
    monkeypatch.setattr(resting, "rest", broken)
    line, last, _ = _report(capsys, md_path=table)
    assert line == "SELECTION: 0 candidate(s); top: (none); next due: g-101-02 (agent) sweep at 2099-01-01T00:00:00Z"
    assert "Phase 2: Skill(aspirations-select)" in last
    monkeypatch.setattr(resting, "next_due", broken)
    assert _report(capsys, md_path=table)[0] == "SELECTION: 0 candidate(s); top: (none)"


@pytest.mark.parametrize("payload", [[], ALL_BLOCKED_PAYLOAD], ids=["nothing", "all blocked"])
@pytest.mark.parametrize("who", [("body_present", False), ("_own_key", "")], ids=["no body", "a whole environment's resident"])
def test_only_a_characters_mind_is_told_to_rest(table, capsys, monkeypatch, resting, who, payload):
    """A resident that speaks for a whole environment has a body verb too. With nothing offered it goes on to new goals from its
    own purpose, or to research, and a rest here would have ended that."""
    monkeypatch.setattr(resting, who[0], lambda root=None: who[1])
    monkeypatch.setattr(resting, "rest", lambda *a, **k: pytest.fail("no rest for it, so nothing is read"))
    line, last, _ = _report(capsys, (0, json.dumps(payload), None), table)
    assert "REST" not in line and "Phase 2: Skill(aspirations-select)" in last
    due = "; next due: g-101-02 (agent) sweep at 2099-01-01T00:00:00Z" if who[0] == "_own_key" else ""  # it has a body
    assert ("ALL BLOCKED" in line) if payload else line == "SELECTION: 0 candidate(s); top: (none)" + due


# --- a claimed goal whose aspire is over without a proof goes back to the selector ---------------------------------

def _lost_aspire(minutes=31, **fields):
    """The world queue's goal  as the Mind left it: claimed, with an aspire that no body log entry ever proved."""
    import _paths
    from datetime import datetime, timedelta, timezone
    sent = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    lost = {"id": "g-200-03", "title": "see the lamp", "status": "in-progress", "participants": ["agent"], "claimed_by": "agent",
            "claimed_at": sent, "body_aspire": {"phrase": "walk to the lamp", "sent_at": sent}, **fields}
    (_paths.WORLD_DIR / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-200", "title": "a", "status": "active", "goals": [lost]}) + "\n", encoding="utf-8")


def _round(capsys, table, apply=True, released=(0, "{}", None)):
    """(the scripts the round ran from the release on, its report)."""
    ran = []
    io_mod.run(runner=make_runner({"goal-selector.sh": (0, "[]", None), "aspirations-release.sh": released}, ran), md_path=table, apply=apply)
    names = [argv[0] for argv in ran]
    return ran[names.index("aspirations-release.sh" if "aspirations-release.sh" in names else "goal-selector.sh"):], capsys.readouterr().out


RELEASED = ["aspirations-release.sh", "--source", "world", "g-200-03", "--no-announce"]


def test_a_goal_whose_aspire_is_over_without_a_proof_is_given_back_before_the_selector_is_asked(table, capsys, resting):
    """The selector offers no claimed goal, so without this the goal was gone for the rest of the run."""
    _lost_aspire()
    ran, out = _round(capsys, table)
    assert ran[:2] == [RELEASED, ["goal-selector.sh"]] and [argv[0] for argv in ran].count("aspirations-release.sh") == 1
    assert "g-200-03 (world): its aspire is over without a proof, so its claim was given back and the selector offers it again." in out


def test_the_line_says_what_ended_the_try_how_many_there_were_and_when_the_goal_is_offered_again(table, capsys, monkeypatch, resting):
    """"Its aspire is over without a proof" was said of a goal the Mind had recorded failed too, and "offers it again" of one held back."""
    from datetime import datetime, timedelta, timezone
    held = (datetime.now(timezone.utc) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S")
    _lost_aspire(15, deferred_until=held)
    monkeypatch.setattr(resting, "_tries", lambda agent_dir, goal_id: (3, "2026-12-19T11:00:00"))
    assert (f"g-200-03 (world): it was recorded failed (try 3 since 2026-12-19T11:00:00Z), so its claim was given back and the selector "
            f"offers it again from {held}Z.") in _round(capsys, table)[1]


def test_a_goal_whose_act_the_body_log_shows_done_keeps_its_claim(table, capsys, monkeypatch, resting):
    """Given back, it was offered again, and the body did the act twice. The body's own row and the SELECTION line ask for the record."""
    _lost_aspire()
    monkeypatch.setattr(resting, "late_proofs", lambda queues, root, now, look: [{"source": "world", "goal": "g-200-03"}])
    ran, out = _round(capsys, table)
    assert ran[0] == ["goal-selector.sh"] and "given back" not in out


@pytest.mark.parametrize("released, why", [((3, "", None), "rc=3"), ((None, "", "timeout after 360s"), "timeout after 360s")],
                         ids=["refused", "not run"])
def test_a_claim_that_cannot_be_given_back_is_said_and_the_round_goes_on(table, capsys, resting, released, why):
    _lost_aspire()
    ran, out = _round(capsys, table, released=released)
    assert [argv[0] for argv in ran][:2] == ["aspirations-release.sh", "goal-selector.sh"] and "SELECTION: 0 candidate(s)" in out
    assert "g-200-03 (world): its aspire is over without a proof, and its claim could not be given back (%s)." % why in out


@pytest.mark.parametrize("case", ["the wait runs", "read only", "a worker Body", "no body", "a whole environment's resident",
                                  "a queue that cannot be read"])
def test_no_other_round_gives_a_claim_back(table, capsys, monkeypatch, resting, case):
    _lost_aspire(29 if case == "the wait runs" else 31)
    if case == "a worker Body":
        monkeypatch.setenv("BODY_ROLE", "worker")
    if case == "no body":
        monkeypatch.setattr(resting, "body_present", lambda root=None: False)
    if case == "a whole environment's resident":
        monkeypatch.setattr(resting, "_own_key", lambda root: "")
    if case == "a queue that cannot be read":
        monkeypatch.setattr(resting, "left_claims", lambda *a, **k: 1 / 0)
    ran, out = _round(capsys, table, apply=case != "read only")
    assert ran[0] == ["goal-selector.sh"] and "given back" not in out and "SELECTION:" in out
