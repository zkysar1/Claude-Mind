#!/usr/bin/env python3
"""Check C of the close-review gate: a close by an agent the goal excludes ().

THE INCIDENT. g-391-254, a use-proof reader goal, named an independent read in its own
outcomes and was closed on a reading that was not one: the closer counted a stored run's
reading as that read. The gate reviewed tier-2 closes only, so a goal below tier 2 met no
check at all, and a reviewer's REJECT reopened it.

THE SHAPE, AND WHY IT IS THE ONE THAT SHIPS (guard-5051). The filing proposed refusing any
close of a goal that carries not_by or the independent-read tag unless a releasing verdict
by an outside reader is on file. Measured on the live queue on 2026-12-17: 12 completed
goals carry an exclusion, and 11 of them have no verdict at that path because the
independent read lives on a PR or the board, so that shape refuses 11 of 12 legitimate
closes. The shape pinned here refuses a close BY an excluded agent only, and refuses 0 of
those 12. Every refusal case below is paired with an allow case that flips ONE variable, so
a refusal that fires for the wrong reason, or a pass that never read the exclusion, turns
a case red (guard-1451, guard-6327).

NOT REFUSED, ON PURPOSE. The prose trigger (outcomes that ask for an independent read, on a
goal that excludes nobody) only ADVISES: 3.2% of non-read goals match, 14.9% of those are
narration, and 28 of the 32 completed goals it rightly fires on keep their read on a PR or
the board. A close where team-state lists no eligible reader passes with a warning, because
nobody could write the verdict (guard-1532).

FIXTURE IDS ARE NAMESPACED, NOT NUMERIC (guard-2282): the goal id is the verdict artifact's
file name, a real write path. Every run pins CLOSE_REVIEW_LEDGER_DIR to tmp_path and
STORAGE_BACKEND=local (guard-955).
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
GATE = SCRIPTS / "close-review-gate.py"
PRODUCER = SCRIPTS / "close-review-verdict.py"
sys.path.insert(0, str(SCRIPTS))

from gates import independent_read as ir  # noqa: E402
from goal_close_risk_tier import classify  # noqa: E402

CLOSER = "fixture-author"   # the excluded closer in the not_by cases
READER = "fixture-reader"   # an eligible reader
OTHER = "fixture-other"     # a second eligible reader, or a second excluded name
ROSTER = [CLOSER, READER, OTHER]
AUTHOR = ir.AUTHOR          # the lane the legacy tag excludes

# Two tiers below 2, so check A never reads either: tier 0 is a recurring routine sweep,
# tier 1 is a plain goal with no tier-2 trigger.
TIERS = {"tier0": {"recurring": True, "outcome_class": "routine"}, "tier1": {}}
WANT_TIER = {"tier0": 0, "tier1": 1}

# kind -> (goal fields, the excluded closer, the roster)
EXCLUSIONS = {
    "not_by": ({"not_by": [CLOSER]}, CLOSER, ROSTER),
    "tag": ({"tags": ["independent-read"]}, AUTHOR, [AUTHOR, READER, OTHER]),
    "suffix-tag": ({"tags": ["use-reader-independent-read"]}, AUTHOR, [AUTHOR, READER, OTHER]),
}

PROSE = "Merged after an independent non-alpha read of the diff"

ALL_OFF = {"enabled": False, "note_marker_enabled": False,
           "independent_read_enabled": False, "post_hoc_roles": frozenset()}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_goal(gid, **fields):
    goal = {"id": gid, "goal_id": gid, "title": "Check the fixture queue",
            "description": "A plain fixture goal with nothing to enumerate.",
            "priority": "MEDIUM", "participants": ["agent"],
            "verification": {"outcomes": ["the fixture queue is checked"]}}
    goal.update(fields)
    return goal


_AS_REVIEWER = object()


def v(verdict, reviewer=None, written_by=_AS_REVIEWER):
    """A verdict entry. `written_by` is the producer's stamp of the session that wrote it,
    read from that session's binding; by default the reviewer wrote it themselves, and
    None leaves the stamp off, as an entry written before the stamp existed has it."""
    entry = {"verdict": verdict, "checks": ["fixture check"], "findings": []}
    if reviewer is not None:
        entry["reviewer"] = reviewer
    if written_by is _AS_REVIEWER:
        written_by = reviewer
    if written_by is not None:
        entry["written_by"] = written_by
    return entry


def bind(monkeypatch, tmp_path, *modules, agent, sid="fixture-sid-0001"):
    """Bind this test's session to `agent` the way /start does, under a tmp project root,
    and point each module's PROJECT_ROOT at it."""
    root = tmp_path / "project"
    adir = root / "agents" / agent
    sdir = adir / "sessions" / sid
    sdir.mkdir(parents=True, exist_ok=True)
    (adir / "local-paths.conf").write_text("WORLD_PATH=unused\n", encoding="utf-8")
    (sdir / "binding.yaml").write_text(
        f"session_id: {sid}\nagent: {agent}\n", encoding="utf-8")
    for mod in modules:
        monkeypatch.setattr(mod, "PROJECT_ROOT", root)
    monkeypatch.setenv("MIND_SID", sid)
    return root


@pytest.fixture()
def gate(monkeypatch, tmp_path):
    """The gate module with check C on, telemetry captured (decision, check) and the
    ledger pinned to tmp_path."""
    mod = _load("crg_check_c_under_test", GATE)
    mod.logged = []
    monkeypatch.setattr(
        mod, "_gate_log",
        lambda *a, **k: mod.logged.append((a[1], (k.get("payload") or {}).get("check"))))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    # The session running the tests is bound to a real agent, and the Bash hook exports its
    # name as MIND_AGENT, which main() reads for a blank --agent; a test binds one itself.
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(mod, "_flags", lambda: dict(ALL_OFF, independent_read_enabled=True))
    return mod


@pytest.fixture()
def gate_check_a(monkeypatch, tmp_path):
    """The gate module with check A on (the tier-2 close-review path), ledger pinned to tmp_path."""
    mod = _load("crg_check_a_under_test", GATE)
    mod.logged = []
    monkeypatch.setattr(
        mod, "_gate_log",
        lambda *a, **k: mod.logged.append((a[1], (k.get("payload") or {}).get("check"))))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("CLOSE_REVIEW_GATE_ENABLED", "true")
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(mod, "_flags", lambda: dict(ALL_OFF, enabled=True))
    return mod


class Ran:
    def __init__(self, rc, out, err):
        self.rc, self.err = rc, err
        self.docs = [json.loads(line) for line in out.splitlines()
                     if line.strip().startswith("{")]

    @property
    def doc(self):
        return self.docs[-1] if self.docs else {}


def drive(gate, capsys, tmp_path, goal, closer, roster=ROSTER, roster_path=None, extra=()):
    """Run the gate's main() the way do_verify does, on a fixture goal and roster."""
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps(goal), encoding="utf-8")
    argv = ["--goal", goal["id"], "--goal-json", str(gj), "--agent", closer]
    if roster_path is not None:
        argv += ["--roster-json", str(roster_path)]
    else:
        rj = tmp_path / "roster.json"
        rj.write_text(json.dumps({name: {} for name in roster}), encoding="utf-8")
        argv += ["--roster-json", str(rj)]
    argv += list(extra)
    capsys.readouterr()
    rc = gate.main(argv)
    cap = capsys.readouterr()
    return Ran(rc, cap.out, cap.err)


def put_verdicts(gate, gid, *entries, legacy_dict=False):
    path = gate.verdict_path(gid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries[0] if legacy_dict else list(entries)), encoding="utf-8")
    return path


# ─── 1. a close by an excluded agent is refused, at every tier below 2 ────────

@pytest.mark.parametrize("tier", sorted(TIERS))
@pytest.mark.parametrize("kind", sorted(EXCLUSIONS))
def test_excluded_closer_is_refused_at_every_tier_below_two(gate, capsys, tmp_path, tier, kind):
    fields, closer, roster = EXCLUSIONS[kind]
    gid = f"ir-fixture-refuse-{kind}-{tier}"
    goal = make_goal(gid, **fields, **TIERS[tier])
    assert classify(goal)["tier"] == WANT_TIER[tier]
    r = drive(gate, capsys, tmp_path, goal, closer, roster)
    assert r.rc == 1, r.err
    assert r.doc["decision"] == "block" and r.doc["check"] == "independent-read"
    assert r.doc["excluded"] == [closer]
    assert "Expected verdict artifact" in r.err
    assert str(gate.verdict_path(gid)) in r.err
    assert ("block", "independent-read") in gate.logged


@pytest.mark.parametrize("tier", sorted(TIERS))
@pytest.mark.parametrize("kind", sorted(EXCLUSIONS))
def test_same_goal_closed_by_an_eligible_reader_passes(gate, capsys, tmp_path, monkeypatch,
                                                      tier, kind):
    fields, excluded_closer, roster = EXCLUSIONS[kind]
    gid = f"ir-fixture-allow-{kind}-{tier}"
    goal = make_goal(gid, **fields, **TIERS[tier])
    bind(monkeypatch, tmp_path, gate, agent=READER)      # only a bound closer is eligible
    r = drive(gate, capsys, tmp_path, goal, READER, roster)
    assert r.rc == 0, r.err
    assert r.doc["decision"] == "pass" and r.doc["check"] == "independent-read-closer-eligible"
    # The pass READ the exclusion: a goal that excluded nobody would not name it here.
    assert r.doc["excluded"] == [excluded_closer]
    assert "REFUSED" not in r.err
    assert not gate.verdict_path(gid).exists()


def test_refusal_names_the_artifact_the_eligible_readers_and_both_remedies(gate, capsys, tmp_path):
    gid = "ir-fixture-remedies"
    r = drive(gate, capsys, tmp_path, make_goal(gid, not_by=[CLOSER]), CLOSER)
    assert r.rc == 1
    assert r.doc["eligible"] == sorted([OTHER, READER])
    assert "aspirations-release.sh " + gid in r.err
    assert "/fresh-eyes-close" in r.err
    assert OTHER in r.err and READER in r.err
    assert CLOSER not in r.doc["eligible"]


def test_closer_is_compared_case_insensitively(gate, capsys, tmp_path):
    goal = make_goal("ir-fixture-case", not_by=[CLOSER])
    r = drive(gate, capsys, tmp_path, goal, "Fixture-AUTHOR")
    assert r.rc == 1 and r.doc["check"] == "independent-read"


# ─── 2. the verdict that releases an excluded close ───────────────────────────

@pytest.mark.parametrize("verdict", ["APPROVE", "APPROVE_WITH_NOTES"])
def test_releasing_verdict_by_an_outside_reader_releases_the_close(gate, capsys, tmp_path, verdict):
    gid = "ir-fixture-release-" + verdict.lower()
    goal = make_goal(gid, not_by=[CLOSER])
    assert drive(gate, capsys, tmp_path, goal, CLOSER).rc == 1
    put_verdicts(gate, gid, v(verdict, READER))
    after = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert after.rc == 0, after.err
    assert after.doc["check"] == "independent-read-verdict"
    assert after.doc["reviewer"] == READER


NOT_RELEASING = [
    pytest.param(v("APPROVE", CLOSER), "self-review", id="self-review"),
    pytest.param(v("APPROVE", OTHER), "excluded-reviewer", id="excluded-reviewer"),
    pytest.param(v("APPROVE"), "unattributed", id="unattributed"),
    pytest.param(v("REJECT", READER), None, id="reject"),
]


@pytest.mark.parametrize("entry, defect", NOT_RELEASING)
def test_a_verdict_that_is_not_an_independent_approval_does_not_release(
        gate, capsys, tmp_path, entry, defect):
    gid = "ir-fixture-nonreleasing-" + (defect or "reject")
    goal = make_goal(gid, not_by=[CLOSER, OTHER])
    put_verdicts(gate, gid, entry)
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 1, r.err
    assert r.doc["check"] == "independent-read"
    assert r.doc["defect"] == defect
    assert r.doc["verdict"] == entry["verdict"]
    if defect:
        assert "does not count: " + defect in r.err
    else:
        assert "does not release a close" in r.err
    # The one variable that releases it: an independent approval recorded after it.
    put_verdicts(gate, gid, entry, v("APPROVE", READER))
    ok = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert ok.rc == 0 and ok.doc["check"] == "independent-read-verdict"


def test_the_newest_verdict_wins_in_both_directions(gate, capsys, tmp_path):
    gid = "ir-fixture-newest"
    goal = make_goal(gid, not_by=[CLOSER])
    put_verdicts(gate, gid, v("REJECT", READER), v("APPROVE", READER))
    assert drive(gate, capsys, tmp_path, goal, CLOSER).rc == 0
    put_verdicts(gate, gid, v("APPROVE", READER), v("REJECT", READER))
    again = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert again.rc == 1 and again.doc["verdict"] == "REJECT"


def test_the_single_object_verdict_shape_still_releases(gate, capsys, tmp_path):
    gid = "ir-fixture-legacy-shape"
    goal = make_goal(gid, not_by=[CLOSER])
    put_verdicts(gate, gid, v("APPROVE", READER), legacy_dict=True)
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 0 and r.doc["check"] == "independent-read-verdict"


# ─── 3. the roster: no eligible reader, and an unreadable roster ──────────────

def test_no_eligible_reader_passes_with_a_warning_where_an_eligible_one_refuses(
        gate, capsys, tmp_path):
    gid = "ir-fixture-degenerate"
    goal = make_goal(gid, not_by=[CLOSER, READER, OTHER])   # names every mind on the roster
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 0, r.err
    assert r.doc["decision"] == "pass" and r.doc["check"] == "independent-read-no-eligible-reader"
    assert "WARN" in r.err and "REFUSED" not in r.err
    # One variable flipped: a fourth mind that the goal does not exclude.
    wider = drive(gate, capsys, tmp_path, goal, CLOSER, roster=ROSTER + ["fixture-fourth"])
    assert wider.rc == 1 and wider.doc["eligible"] == ["fixture-fourth"]


def test_a_solo_roster_passes_with_a_warning(gate, capsys, tmp_path):
    gid = "ir-fixture-solo"
    goal = make_goal(gid, not_by=[CLOSER])
    r = drive(gate, capsys, tmp_path, goal, CLOSER, roster=[CLOSER])
    assert r.rc == 0
    assert r.doc["check"] == "independent-read-no-eligible-reader" and "WARN" in r.err


def test_an_unreadable_roster_fails_open(gate, capsys, tmp_path):
    gid = "ir-fixture-roster-unreadable"
    goal = make_goal(gid, not_by=[CLOSER])
    r = drive(gate, capsys, tmp_path, goal, CLOSER, roster_path=tmp_path / "no-such-roster.json")
    assert r.rc == 0
    assert r.doc["decision"] == "error" and r.doc["check"] == "independent-read-roster-unreadable"
    assert ("fail_open", "independent-read-roster-unreadable") in gate.logged
    # One variable flipped: a readable roster refuses the same close.
    assert drive(gate, capsys, tmp_path, goal, CLOSER).rc == 1


# ─── 4. the flag, our own faults, and the pre-pass ───────────────────────────

def test_a_dormant_flag_is_a_noop_and_flipping_it_restores_the_refusal(
        gate, capsys, tmp_path, monkeypatch):
    goal = make_goal("ir-fixture-dormant", not_by=[CLOSER])
    monkeypatch.setattr(gate, "_flags", lambda: dict(ALL_OFF))
    off = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert off.rc == 0 and off.err == ""
    assert off.doc["decision"] == "noop" and off.doc["check"] == "all"
    monkeypatch.setattr(gate, "_flags", lambda: dict(ALL_OFF, independent_read_enabled=True))
    assert drive(gate, capsys, tmp_path, goal, CLOSER).rc == 1


def _config(root, text):
    cfg = root / "core" / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "aspirations.yaml").write_text(text, encoding="utf-8")


def test_the_flag_reads_the_config_and_the_env_can_only_switch_it_on(monkeypatch, tmp_path):
    mod = _load("crg_flags_under_test", GATE)
    for var in ("CLOSE_REVIEW_GATE_ENABLED", "CLOSE_REVIEW_NOTE_MARKER_ENABLED",
                "CLOSE_REVIEW_INDEPENDENT_READ_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(mod, "PROJECT_ROOT", str(tmp_path))
    _config(tmp_path, "close_review_gate:\n  independent_read_enabled: true\n")
    assert mod._flags()["independent_read_enabled"] is True
    _config(tmp_path, "close_review_gate:\n  independent_read_enabled: false\n")
    assert mod._flags()["independent_read_enabled"] is False
    _config(tmp_path, "close_review_gate:\n  enabled: false\n")          # a missing key reads false
    assert mod._flags()["independent_read_enabled"] is False
    _config(tmp_path, 'close_review_gate:\n  independent_read_enabled: "true"\n')   # not a boolean
    assert mod._flags()["independent_read_enabled"] is False
    monkeypatch.setenv("CLOSE_REVIEW_INDEPENDENT_READ_ENABLED", "1")     # env switches it ON
    assert mod._flags()["independent_read_enabled"] is True
    _config(tmp_path, "close_review_gate:\n  independent_read_enabled: true\n")
    monkeypatch.setenv("CLOSE_REVIEW_INDEPENDENT_READ_ENABLED", "0")     # and never OFF
    assert mod._flags()["independent_read_enabled"] is True
    # The other two flags are read on their own keys.
    _config(tmp_path, "close_review_gate:\n  enabled: true\n  note_marker_enabled: true\n")
    monkeypatch.delenv("CLOSE_REVIEW_INDEPENDENT_READ_ENABLED", raising=False)
    flags = mod._flags()
    assert flags["enabled"] and flags["note_marker_enabled"] and not flags["independent_read_enabled"]


def test_a_fault_inside_check_c_fails_open(gate, capsys, tmp_path, monkeypatch):
    goal = make_goal("ir-fixture-fault", not_by=[CLOSER])

    def boom():
        raise RuntimeError("fixture fault")

    real = gate._independent_read
    monkeypatch.setattr(gate, "_independent_read", boom)
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 0
    assert r.doc["decision"] == "error" and r.doc["check"] == "independent-read-fault"
    assert "RuntimeError" in r.doc["reason"]
    assert ("fail_open", "independent-read-fault") in gate.logged
    monkeypatch.setattr(gate, "_independent_read", real)
    assert drive(gate, capsys, tmp_path, goal, CLOSER).rc == 1


def test_the_pre_pass_never_runs_check_c(gate, capsys, tmp_path, monkeypatch):
    goal = make_goal("ir-fixture-prepass", not_by=[CLOSER])
    monkeypatch.setattr(gate, "_flags", lambda: dict(
        ALL_OFF, note_marker_enabled=True, independent_read_enabled=True))
    pre = drive(gate, capsys, tmp_path, goal, CLOSER, extra=["--pre-pass"])
    assert pre.rc == 0
    assert not [d for d in pre.docs if str(d.get("check", "")).startswith("independent-read")]
    full = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert full.rc == 1 and full.doc["check"] == "independent-read"


# ─── 5. the prose trigger only advises ───────────────────────────────────────

def test_outcome_text_advises_and_never_refuses(gate, capsys, tmp_path):
    gid = "ir-fixture-advisory"
    goal = make_goal(gid, verification={"outcomes": [PROSE]})
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 0
    assert r.doc["decision"] == "pass" and r.doc["check"] == "independent-read-outcome-text"
    assert r.doc["advisory"] is True and "independent non-alpha read" in r.doc["phrase"].lower()
    assert "ADVISORY" in r.err and str(gate.verdict_path(gid)) in r.err
    assert "REFUSED" not in r.err


def test_the_advisory_is_silenced_by_an_outside_verdict_and_not_by_the_closers_own(
        gate, capsys, tmp_path):
    gid = "ir-fixture-advisory-verdicts"
    goal = make_goal(gid, verification={"outcomes": [PROSE]})
    put_verdicts(gate, gid, v("APPROVE", CLOSER))
    own = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert own.doc["check"] == "independent-read-outcome-text"
    put_verdicts(gate, gid, v("APPROVE", READER))
    outside = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert outside.doc["decision"] == "noop" and outside.doc["check"] == "independent-read-not-triggered"
    assert outside.err == ""


@pytest.mark.parametrize("title, outcomes", [
    pytest.param("Independent read of the fixture diff", [PROSE], id="read-goal-title"),
    pytest.param("Delta read of the fixture", [PROSE], id="delta-read-title"),
    pytest.param("Check the fixture queue", ["the fixture queue is checked"], id="no-phrase"),
    pytest.param("Check the fixture queue", ["a non-PASS verdict is recorded"], id="non-pass-verdict"),
])
def test_read_goals_and_goals_with_no_phrase_get_no_advisory(
        gate, capsys, tmp_path, title, outcomes):
    goal = make_goal("ir-fixture-quiet", title=title, verification={"outcomes": outcomes})
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 0 and r.err == ""
    assert r.doc["decision"] == "noop" and r.doc["check"] == "independent-read-not-triggered"


def test_an_exclusion_outranks_the_prose_trigger(gate, capsys, tmp_path, monkeypatch):
    goal = make_goal("ir-fixture-exclusion-first", not_by=[CLOSER],
                     verification={"outcomes": [PROSE]})
    refused = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert refused.rc == 1 and refused.doc["check"] == "independent-read"
    bind(monkeypatch, tmp_path, gate, agent=READER)
    eligible = drive(gate, capsys, tmp_path, goal, READER)
    assert eligible.rc == 0 and eligible.doc["check"] == "independent-read-closer-eligible"
    assert "ADVISORY" not in eligible.err


# ─── 6. the exclusion set is the claim gate's, and the phrase test is bounded ─

CONSISTENCY_GOALS = {
    "not_by": make_goal("c-not-by", not_by=[CLOSER]),
    "not_by-mixed-case": make_goal("c-mixed", not_by=["Fixture-Author", " fixture-reader "]),
    "tag": make_goal("c-tag", tags=["independent-read"]),
    "suffix-tag": make_goal("c-suffix", tags=["use-reader-independent-read"]),
    "both": make_goal("c-both", not_by=[CLOSER], tags=["independent-read"]),
    "neither": make_goal("c-neither"),
    "empty-not_by": make_goal("c-empty", not_by=[]),
}
AGENTS = [AUTHOR, CLOSER, READER, OTHER, "Fixture-Author"]


@pytest.mark.parametrize("name", sorted(CONSISTENCY_GOALS))
def test_the_exclusion_set_is_what_the_claim_gate_refuses(name):
    goal = CONSISTENCY_GOALS[name]
    excluded = ir.excluded_readers(goal)
    for agent in AGENTS:
        refused = ir.evaluate(agent, goal, telemetry=False)["would_block"]
        assert (agent.strip().lower() in excluded) == refused, (name, agent)


def test_exclusion_set_halves_are_each_pinned():
    assert ir.excluded_readers(make_goal("h1", not_by=["x-one"])) == frozenset({"x-one"})
    assert ir.excluded_readers(make_goal("h2", tags=["independent-read"])) == frozenset({AUTHOR})
    assert ir.excluded_readers(make_goal("h3", not_by=["x-one"], tags=["independent-read"])) \
        == frozenset({"x-one", AUTHOR})
    assert ir.excluded_readers({}) == frozenset()


@pytest.mark.parametrize("text, phrase", [
    ("Merged after an independent non-alpha read", "independent non-alpha read"),
    ("the reader wrote neither the code nor the test", "wrote neither"),
    ("reviewed by a seat other than the author", "seat other than"),
    ("closed by someone other than the author", "other than the author"),
])
def test_the_phrase_test_fires_on_prose_that_asks_for_an_independent_read(text, phrase):
    goal = make_goal("p1", verification={"outcomes": [text]})
    assert phrase in ir.outcome_names_independent_read(goal).lower()


@pytest.mark.parametrize("text", [
    "a non-PASS verdict is recorded",
    "the independent-read gate is documented",
    "the queue is checked",
])
def test_the_phrase_test_stays_quiet_on_names_and_plain_outcomes(text):
    goal = make_goal("p2", verification={"outcomes": [text]})
    assert ir.outcome_names_independent_read(goal) is None


# ─── 7. independence_defect, the shared predicate ────────────────────────────

def test_independence_defect_is_unchanged_without_an_excluded_set(gate):
    assert gate.independence_defect(v("APPROVE", READER), CLOSER) is None
    assert gate.independence_defect(v("APPROVE", CLOSER), CLOSER) == "self-review"
    assert gate.independence_defect(v("APPROVE"), CLOSER) == "unattributed"
    assert gate.independence_defect(None, CLOSER) == "unattributed"
    assert gate.independence_defect(v("APPROVE", READER), CLOSER, {OTHER}) is None


def test_independence_defect_names_an_excluded_reviewer(gate):
    for excluded in ({OTHER}, [OTHER], (OTHER,), frozenset({OTHER})):
        assert gate.independence_defect(v("APPROVE", OTHER), CLOSER, excluded) == "excluded-reviewer"
    assert gate.independence_defect(v("APPROVE", "  Fixture-OTHER "), CLOSER, {OTHER}) \
        == "excluded-reviewer"


def test_independence_defect_precedence(gate):
    assert gate.independence_defect(v("APPROVE"), CLOSER, {CLOSER}) == "unattributed"
    assert gate.independence_defect(v("APPROVE", CLOSER), CLOSER, {CLOSER}) == "self-review"


# ─── 8. the producer never writes an approval the gate would demote ──────────

SOURCE_TEXT = "Catalogue g-012-02, g-012-03 and g-012-04 and record each disposition."
ARTIFACT_TEXT = "- g-012-02: done\n- g-012-03: done\n- g-012-04: done\n"


def _producer(monkeypatch, tmp_path, goal):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.delenv("MIND_SID", raising=False)
    prod = _load("crv_check_c_under_test", PRODUCER)
    gate_mod = prod._gate()
    monkeypatch.setattr(gate_mod, "load_goal", lambda goal_id, source="world": goal)
    src, art = tmp_path / "source.txt", tmp_path / "artifact.txt"
    src.write_text(SOURCE_TEXT, encoding="utf-8")
    art.write_text(ARTIFACT_TEXT, encoding="utf-8")
    return prod, gate_mod, src, art


def _approve(prod, gid, reviewer, src, art, flag="--approve"):
    return prod.main(["--goal", gid, "--reviewer", reviewer, "--closer", CLOSER,
                      "--source-file", str(src), "--artifact-file", str(art),
                      flag, "--check", "traceability: fixture", "--write"])


def test_the_producer_refuses_an_approval_by_an_excluded_reviewer(
        gate, capsys, tmp_path, monkeypatch):
    gid = "ir-fixture-producer-refuse"
    goal = make_goal(gid, not_by=[CLOSER, OTHER])
    prod, gate_mod, src, art = _producer(monkeypatch, tmp_path, goal)
    capsys.readouterr()
    assert _approve(prod, gid, OTHER, src, art) == 1
    assert "excluded-reviewer" in capsys.readouterr().err
    assert not gate_mod.verdict_path(gid).exists()


def test_a_producer_approval_by_an_eligible_reader_releases_the_excluded_close(
        gate, capsys, tmp_path, monkeypatch):
    gid = "ir-fixture-producer-release"
    goal = make_goal(gid, not_by=[CLOSER, OTHER])
    prod, gate_mod, src, art = _producer(monkeypatch, tmp_path, goal)
    assert drive(gate, capsys, tmp_path, goal, CLOSER).rc == 1
    bind(monkeypatch, tmp_path, gate_mod, agent=READER)    # the reader's own session writes it
    assert _approve(prod, gid, READER, src, art) == 0
    assert gate_mod.verdict_path(gid).is_file()
    released = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert released.rc == 0, released.err
    assert released.doc["check"] == "independent-read-verdict" and released.doc["reviewer"] == READER


def test_the_producer_still_writes_a_reject_by_an_excluded_reviewer(
        capsys, tmp_path, monkeypatch):
    gid = "ir-fixture-producer-reject"
    goal = make_goal(gid, not_by=[CLOSER, OTHER])
    prod, gate_mod, src, art = _producer(monkeypatch, tmp_path, goal)
    rc = prod.main(["--goal", gid, "--reviewer", OTHER, "--closer", CLOSER,
                    "--source-file", str(src), "--artifact-file", str(art),
                    "--reject", "--finding", "fixture finding", "--write"])
    assert rc == 3
    assert gate_mod.verdict_path(gid).is_file()


def test_the_producer_fails_open_when_the_goal_or_the_exclusion_read_is_unavailable(
        capsys, tmp_path, monkeypatch):
    prod, gate_mod, src, art = _producer(monkeypatch, tmp_path, {})
    assert _approve(prod, "ir-fixture-producer-no-record", OTHER, src, art) == 0
    goal = make_goal("ir-fixture-producer-fault", not_by=[CLOSER, OTHER])
    monkeypatch.setattr(gate_mod, "load_goal", lambda goal_id, source="world": goal)

    def boom(_goal):
        raise RuntimeError("fixture fault")

    monkeypatch.setattr(ir, "excluded_readers", boom)
    assert _approve(prod, "ir-fixture-producer-fault", OTHER, src, art) == 0


# ─── 9. the command line, as iteration-close.sh calls it ─────────────────────

def _cli(tmp_path, goal, closer):
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps(goal), encoding="utf-8")
    rj = tmp_path / "roster.json"
    rj.write_text(json.dumps({name: {} for name in ROSTER}), encoding="utf-8")
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"                              # guard-955
    env["CLOSE_REVIEW_LEDGER_DIR"] = str(tmp_path)                # never the real ledger
    env["CLOSE_REVIEW_INDEPENDENT_READ_ENABLED"] = "1"
    env["MIND_AGENT"] = closer
    env.pop("MIND_SID", None)                                    # no real binding
    return subprocess.run(
        [sys.executable, str(GATE), "--goal", goal["id"], "--goal-json", str(gj),
         "--roster-json", str(rj)],
        capture_output=True, text=True, env=env, timeout=120)


def test_the_command_line_refuses_and_a_verdict_by_an_outside_reader_releases(tmp_path):
    gid = "ir-fixture-cli"
    goal = make_goal(gid, not_by=[CLOSER])
    refused = _cli(tmp_path, goal, CLOSER)
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert "REFUSED" in refused.stderr
    verdict = tmp_path / "audit-reports" / "close-reviews" / f"{gid}.json"
    assert str(verdict) in refused.stderr
    verdict.parent.mkdir(parents=True, exist_ok=True)
    verdict.write_text(json.dumps([v("APPROVE", READER)]), encoding="utf-8")
    released = _cli(tmp_path, goal, CLOSER)
    assert released.returncode == 0, released.stdout + released.stderr
    assert '"independent-read-verdict"' in released.stdout


# ─── 10. who WROTE the verdict, and who is closing, come from the session binding ─
#
# Research finding (mind-code-findings, 2026-12-17): check C compared only the reviewer
# NAME a verdict carries, which the writer types, and an empty closer passed as eligible.
# The excluded agent could pass by typing an eligible reader's name, or by closing with no
# name. The writer is now stamped from the writing session's binding, the closer is read
# from the closing session's binding, and an unknown closer is treated as excluded.

def test_a_verdict_the_excluded_closer_wrote_under_a_typed_reader_name_does_not_release(
        gate, capsys, tmp_path):
    gid = "ir-fixture-typed-name"
    goal = make_goal(gid, not_by=[CLOSER])
    put_verdicts(gate, gid, v("APPROVE", READER, written_by=CLOSER))
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 1, r.err
    assert r.doc["check"] == "independent-read" and r.doc["defect"] == "written-by-closer"
    assert "does not count: written-by-closer" in r.err
    # One variable flipped: the reader's own session wrote it.
    put_verdicts(gate, gid, v("APPROVE", READER, written_by=READER))
    ok = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert ok.rc == 0 and ok.doc["check"] == "independent-read-verdict"
    assert ok.doc["written_by"] == READER


def test_a_verdict_written_by_another_excluded_agent_does_not_release(gate, capsys, tmp_path):
    gid = "ir-fixture-written-by-excluded"
    goal = make_goal(gid, not_by=[CLOSER, OTHER])
    put_verdicts(gate, gid, v("APPROVE", READER, written_by=OTHER))
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 1 and r.doc["defect"] == "written-by-excluded"


def test_an_unstamped_verdict_does_not_release_an_excluded_close(gate, capsys, tmp_path):
    gid = "ir-fixture-unstamped"
    goal = make_goal(gid, not_by=[CLOSER])
    put_verdicts(gate, gid, v("APPROVE", READER, written_by=None))
    r = drive(gate, capsys, tmp_path, goal, CLOSER)
    assert r.rc == 1, r.err
    assert r.doc["defect"] == "unstamped"
    assert "does not count: unstamped" in r.err


def test_a_blank_closer_is_treated_as_excluded(gate, capsys, tmp_path):
    gid = "ir-fixture-blank-closer"
    goal = make_goal(gid, not_by=[CLOSER])
    for closer in ("", "   "):
        r = drive(gate, capsys, tmp_path, goal, closer)
        assert r.rc == 1, r.err
        assert r.doc["check"] == "independent-read"
        assert "closer is unknown" in r.err
    # One variable flipped: an independent verdict on file releases it.
    put_verdicts(gate, gid, v("APPROVE", READER))
    assert drive(gate, capsys, tmp_path, goal, "").rc == 0


def test_the_bound_closer_outranks_a_typed_one(gate, capsys, tmp_path, monkeypatch):
    gid = "ir-fixture-bound-closer"
    goal = make_goal(gid, not_by=[CLOSER])
    bind(monkeypatch, tmp_path, gate, agent=CLOSER)
    r = drive(gate, capsys, tmp_path, goal, READER)      # the excluded agent types a reader
    assert r.rc == 1, r.err
    assert r.doc["check"] == "independent-read"
    # One variable flipped: the session really is the reader's.
    bind(monkeypatch, tmp_path, gate, agent=READER, sid="fixture-sid-0002")
    ok = drive(gate, capsys, tmp_path, goal, READER)
    assert ok.rc == 0 and ok.doc["check"] == "independent-read-closer-eligible"


def test_the_bound_closer_fills_an_empty_agent(gate, capsys, tmp_path, monkeypatch):
    goal = make_goal("ir-fixture-bound-fills", not_by=[CLOSER])
    bind(monkeypatch, tmp_path, gate, agent=READER)
    r = drive(gate, capsys, tmp_path, goal, "")
    assert r.rc == 0 and r.doc["check"] == "independent-read-closer-eligible"


def test_the_producer_stamps_the_writing_session_and_refuses_a_typed_reader_name(
        gate, capsys, tmp_path, monkeypatch):
    gid = "ir-fixture-producer-typed-name"
    goal = make_goal(gid, not_by=[CLOSER])
    prod, gate_mod, src, art = _producer(monkeypatch, tmp_path, goal)
    bind(monkeypatch, tmp_path, gate_mod, agent=CLOSER)   # the excluded closer's own session
    capsys.readouterr()
    assert _approve(prod, gid, READER, src, art) == 1
    assert "written-by-closer" in capsys.readouterr().err
    assert not gate_mod.verdict_path(gid).exists()
    # One variable flipped: the reader's own session writes the same approval.
    bind(monkeypatch, tmp_path, gate_mod, agent=READER, sid="fixture-sid-0002")
    assert _approve(prod, gid, READER, src, art) == 0
    written = json.loads(gate_mod.verdict_path(gid).read_text(encoding="utf-8"))[-1]
    assert written["written_by"] == READER


def test_the_producer_refuses_an_unstamped_approval_that_check_c_would_not_count(
        capsys, tmp_path, monkeypatch):
    gid = "ir-fixture-producer-unbound"
    goal = make_goal(gid, not_by=[CLOSER])
    prod, gate_mod, src, art = _producer(monkeypatch, tmp_path, goal)   # no binding
    capsys.readouterr()
    assert _approve(prod, gid, READER, src, art) == 1
    assert "unstamped" in capsys.readouterr().err
    assert not gate_mod.verdict_path(gid).exists()
    # A goal that excludes nobody is check A's business, and the stamp is not required there.
    plain = make_goal("ir-fixture-producer-unbound-plain")
    monkeypatch.setattr(gate_mod, "load_goal", lambda goal_id, source="world": plain)
    assert _approve(prod, "ir-fixture-producer-unbound-plain", READER, src, art) == 0


def test_independence_defect_checks_the_writer_only_when_asked(gate):
    stamped_by_closer = v("APPROVE", READER, written_by=CLOSER)
    assert gate.independence_defect(stamped_by_closer, CLOSER) is None          # check A
    assert gate.independence_defect(stamped_by_closer, CLOSER,
                                    require_writer=True) == "written-by-closer"
    assert gate.independence_defect(v("APPROVE", READER, written_by=None), CLOSER,
                                    require_writer=True) == "unstamped"
    assert gate.independence_defect(v("APPROVE", READER, written_by=" Fixture-OTHER "),
                                    CLOSER, {OTHER}, require_writer=True) == "written-by-excluded"
    assert gate.independence_defect(v("APPROVE", READER), CLOSER, {OTHER},
                                    require_writer=True) is None
    # The reviewer defects still come first.
    assert gate.independence_defect(v("APPROVE", CLOSER, written_by=None), CLOSER,
                                    require_writer=True) == "self-review"


# ─── 11. with no session ID, a typed closer name is not trusted ──────────────
#
# Review of PR 173 (research desk, 2026-12-18): with MIND_SID unset, bound_agent()
# returns "" and check C fell back to the typed --agent / MIND_AGENT, so an excluded
# agent could still pass as "closer-eligible" by typing a reader's name. An unbound
# close is now an unknown closer: it needs a stamped independent verdict like any
# excluded close.

def test_an_unbound_session_typing_a_readers_name_is_not_eligible(gate, capsys, tmp_path):
    gid = "ir-fixture-unbound-typed"
    goal = make_goal(gid, not_by=[CLOSER])
    r = drive(gate, capsys, tmp_path, goal, READER)      # no MIND_SID, typed reader
    assert r.rc == 1, r.err
    assert r.doc["check"] == "independent-read"
    assert r.doc["closer_from"] == "argument"
    assert "not bound to a session" in r.err
    # One variable flipped: a verdict a reader's own session stamped releases it.
    put_verdicts(gate, gid, v("APPROVE", OTHER, written_by=OTHER))
    ok = drive(gate, capsys, tmp_path, goal, READER)
    assert ok.rc == 0 and ok.doc["check"] == "independent-read-verdict"


def test_an_unbound_typed_name_cannot_launder_a_verdict_its_own_session_wrote(
        gate, capsys, tmp_path):
    gid = "ir-fixture-unbound-written-by-excluded"
    goal = make_goal(gid, not_by=[CLOSER])
    put_verdicts(gate, gid, v("APPROVE", OTHER, written_by=CLOSER))
    r = drive(gate, capsys, tmp_path, goal, READER)
    assert r.rc == 1, r.err
    assert r.doc["defect"] == "written-by-excluded"


def test_the_command_line_with_no_session_id_does_not_trust_ayoai_agent(tmp_path):
    goal = make_goal("ir-fixture-cli-unbound", not_by=[CLOSER])
    r = _cli(tmp_path, goal, READER)                     # MIND_AGENT=reader, no SID
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stderr


def test_an_unbound_typed_name_cannot_empty_a_two_mind_roster(gate, capsys, tmp_path):
    # Second review of PR 173 (2026-12-18): on a two-mind team, an unbound session that
    # typed the other mind's name dropped that mind from the roster, so only the excluded
    # mind was left and the close passed as "no eligible reader". The typed name must not
    # shape the roster when nothing binds it.
    gid = "ir-fixture-unbound-two-minds"
    goal = make_goal(gid, not_by=[CLOSER])
    r = drive(gate, capsys, tmp_path, goal, READER, roster=[CLOSER, READER])
    assert r.rc == 1, r.err
    assert r.doc.get("check") != "independent-read-no-eligible-reader"
    put_verdicts(gate, gid, v("APPROVE", READER, written_by=CLOSER))   # self-review laundering
    r2 = drive(gate, capsys, tmp_path, goal, READER, roster=[CLOSER, READER])
    assert r2.rc == 1, r2.err


def test_a_bound_reader_on_a_two_mind_roster_still_passes(gate, capsys, tmp_path, monkeypatch):
    gid = "ir-fixture-bound-two-minds"
    goal = make_goal(gid, not_by=[CLOSER])
    bind(monkeypatch, tmp_path, gate, agent=READER)
    r = drive(gate, capsys, tmp_path, goal, READER, roster=[CLOSER, READER])
    assert r.rc == 0 and r.doc["check"] == "independent-read-closer-eligible", r.err


# ─── 12. the reviewer leg on EVERY leg of the record () ──────────────
#
# The incident: the queue tested only `completed_by` against the reviewer, so a goal
# `completed_by=bravo, executed_by=alpha` was offered to alpha — the reviewer could review
# its OWN executed work. The gate compared the reviewer to ONE closer string, so check A
# could not see the other legs either. Every non-empty leg (completed_by, executed_by,
# claimed_by) must be tested, in code and in the doc. A goal with no legs at all is the
# existing `no_closer` case, not a self-review.

def test_independence_defect_defects_on_a_reviewer_who_is_any_non_empty_leg(gate):
    verdict = v("APPROVE", READER)
    # No legs: the unchanged contract, and the existing single-closer behaviour.
    assert gate.independence_defect(verdict, "bravo") is None
    assert gate.independence_defect(verdict, "bravo", legs=("bravo", "charlie")) is None
    # One variable flipped: the reviewer IS a non-first leg (the  shape:
    # closed by bravo, executed by the reviewer).
    assert gate.independence_defect(verdict, "bravo", legs=(READER,)) == "self-review"
    # A leg matching case-insensitively and trimmed, as every other name comparison does.
    assert gate.independence_defect(v("APPROVE", " Alpha "), "bravo",
                                    legs=(" alpha ",)) == "self-review"
    # A leg the reviewer is NOT: clean.
    assert gate.independence_defect(verdict, "bravo", legs=("charlie", "delta")) is None
    # Precedence: unattributed still comes first, and the closer itself still defects.
    assert gate.independence_defect(v("APPROVE"), "bravo", legs=(READER,)) == "unattributed"
    assert gate.independence_defect(v("APPROVE", READER), READER,
                                    legs=("bravo",)) == "self-review"


def test_independence_defect_treats_blank_legs_as_no_leg(gate):
    # None, "" and whitespace are not a leg: an unset leg cannot match any reviewer.
    assert gate.independence_defect(v("APPROVE", READER), "bravo",
                                    legs=(None, "", "   ")) is None
    # The closer itself is still the closer, with or without legs.
    assert gate.independence_defect(v("APPROVE", READER), READER,
                                    legs=("bravo", None)) == "self-review"


def test_check_a_refuses_a_tier2_close_by_a_reviewer_who_is_a_non_first_leg(
        gate_check_a, capsys, tmp_path):
    # The  shape: closed by bravo, executed by alpha, alpha's APPROVE on file.
    # The gate's agent argument is the CLOSER (bravo); alpha must not pass as an
    # independent reviewer of the record it executed.
    gid = "ir-fixture-check-a-legs"
    goal = make_goal(gid, priority="HIGH", completed_by="bravo", executed_by=READER)
    assert classify(goal)["tier"] == 2
    put_verdicts(gate_check_a, gid, v("APPROVE", READER))
    r = drive(gate_check_a, capsys, tmp_path, goal, "bravo")
    assert r.rc == 1, r.err
    assert r.doc["decision"] == "block" and r.doc["check"] == "tier"
    assert r.doc["defect"] == "self-review"
    # One variable flipped: the reviewer is nobody on the record.
    put_verdicts(gate_check_a, gid, v("APPROVE", OTHER))
    ok = drive(gate_check_a, capsys, tmp_path, goal, "bravo")
    assert ok.rc == 0 and ok.doc["decision"] == "pass", ok.err
