"""outcome_source_delta.py -- the per-source delta behind the completion report's Outcome Delta ().

The goal's three outcomes each have a test: a box's own path never sets "moved", a window counter that rises or falls
while its rate holds never sets it, and an observable field that changes still does. That last one is the control the
other two cannot do without: a comparator that ignored every field would pass both. The pairs are the measured ones:
the 2026-08-09 report (a path flip beside counters 6 -> 2 at a held rate), the 2026-08-30 one (counters 4 -> 6) and
the 2026-08-31 one (the rate itself 1.0 -> 0.875). Hermetic: pure functions over dicts, and the CLI over tmp files.
"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import outcome_source_delta as osd  # noqa: E402

SKILL = Path(__file__).resolve().parents[3] / ".claude" / "skills" / "agent-completion-report" / "SKILL.md"

ROLES = {
    "git": {"identity": ["status", "prod_repo_present", "prod_repo_layout", "mind_repo", "prod_repo"]},
    "ci": {"identity": ["status", "repo_queried"], "windowed": ["runs_total", "runs_passed"]},
    "operator": {"identity": ["status", "sessions_endpoint"]},
}
BASE = {
    "git": {"status": "ok", "prod_repo_present": True, "prod_repo_layout": "multi-repo-root",
            "mind_repo": "/srv/box-b/checkout", "prod_repo": "/srv/estate"},
    "ci": {"status": "ok", "repo_queried": "acme/widget-service", "runs_total": 6, "runs_passed": 6, "pass_rate": 1.0},
    "operator": {"status": "responded", "reachable": True, "sessions_endpoint": "not_integrated"},
}
IDENTITY_FLIPS = [
    ("git", "status", "unavailable"), ("git", "prod_repo_present", False), ("git", "prod_repo_layout", "absent"),
    ("git", "mind_repo", "/srv/box-a/checkout"), ("git", "prod_repo", "/srv/other-estate"),
    ("ci", "status", "no_gh_cli"), ("ci", "repo_queried", "acme/other-service"),
    ("operator", "status", "unreachable"), ("operator", "sessions_endpoint", "wired"),
]


def doc(roles=ROLES, **fields):
    """A live-file document: the base sources, a source's fields overridden per keyword, field_roles unless None."""
    sources = copy.deepcopy(BASE)
    for name, over in fields.items():
        sources[name].update(over)
    out = {"updated_at": "2026-12-01T00:00:00", "window_hours": 24, "sources": sources}
    if roles is not None:
        out["field_roles"] = copy.deepcopy(roles)
    return out


def delta(prior, now):
    return osd.compute_outcome_delta(prior, now)


def with_source(d, name, value):
    """A copy of a live-file document with one source's value replaced wholesale."""
    out = copy.deepcopy(d)
    out["sources"][name] = value
    return out


# --- outcome 1: a box relocation alone does not set moved -------------------------------------------------------

def test_a_box_path_flipping_alone_is_not_movement():
    r = delta(doc(git={"mind_repo": "/srv/box-a/checkout"}), doc())
    git = r["sources"]["git"]
    assert git["moved"] is False and git["changed"] == []
    assert git["ignored"] == [{"field": "mind_repo", "prior": "/srv/box-a/checkout", "now": "/srv/box-b/checkout",
                               "role": "identity"}]
    assert git["delta_summary"] == ("flat (ignored, not movement: identity mind_repo "
                                    "/srv/box-a/checkout -> /srv/box-b/checkout)")
    assert r["any_outcome_moved"] is False


def test_the_identity_cases_below_cover_every_identity_field_the_fixture_declares():
    declared = {(s, f) for s, roles in ROLES.items() for f in roles.get("identity", [])}
    assert {(s, f) for s, f, _ in IDENTITY_FLIPS} == declared


@pytest.mark.parametrize("source,field,value", IDENTITY_FLIPS)
def test_every_declared_identity_field_is_left_out_of_moved(source, field, value):
    r = delta(doc(**{source: {field: value}}), doc())
    assert r["sources"][source]["moved"] is False
    assert [i["field"] for i in r["sources"][source]["ignored"]] == [field]
    assert r["any_outcome_moved"] is False


# --- outcome 2: a window counter that moves with its rate held does not set moved -------------------------------

@pytest.mark.parametrize("before,after", [(6, 2), (4, 6), (21, 19)])
def test_a_window_counter_moving_with_its_rate_held_is_not_movement(before, after):
    r = delta(doc(ci={"runs_total": before, "runs_passed": before}), doc(ci={"runs_total": after, "runs_passed": after}))
    ci = r["sources"]["ci"]
    assert ci["moved"] is False and ci["changed"] == []
    assert {(i["field"], i["role"]) for i in ci["ignored"]} == {("runs_total", "windowed"), ("runs_passed", "windowed")}
    assert r["any_outcome_moved"] is False


def test_the_2026_08_09_report_pair_reads_flat_on_every_source():
    r = delta(doc(git={"mind_repo": "/srv/box-a/checkout"}, ci={"runs_total": 6, "runs_passed": 6}),
              doc(ci={"runs_total": 2, "runs_passed": 2}))
    assert [s["moved"] for s in r["sources"].values()] == [False, False, False]
    assert r["any_outcome_moved"] is False and r["any_source_available"] is True


# --- outcome 3: the non-vacuity control -- an observable field that changes still sets moved ----------------------

def test_a_pass_rate_that_moves_is_movement_and_is_named():
    r = delta(doc(), doc(ci={"runs_total": 8, "runs_passed": 7, "pass_rate": 0.875}))
    ci = r["sources"]["ci"]
    assert ci["moved"] is True and r["any_outcome_moved"] is True
    assert [c["field"] for c in ci["changed"]] == ["pass_rate"]
    assert ci["delta_summary"] == ("pass_rate 1.0 -> 0.875 (ignored, not movement: windowed runs_total 6 -> 8; "
                                   "windowed runs_passed 6 -> 7)")


def test_the_operator_going_unreachable_is_movement():
    r = delta(doc(), doc(operator={"reachable": False}))
    assert r["sources"]["operator"]["moved"] is True and r["any_outcome_moved"] is True
    assert r["sources"]["operator"]["delta_summary"] == "reachable true -> false"


def test_an_identity_flip_does_not_hide_an_observable_move_in_the_same_source():
    r = delta(doc(ci={"repo_queried": "acme/other-service"}), doc(ci={"pass_rate": 0.5}))
    ci = r["sources"]["ci"]
    assert ci["moved"] is True
    assert [c["field"] for c in ci["changed"]] == ["pass_rate"]
    assert [i["field"] for i in ci["ignored"]] == ["repo_queried"]


def test_an_observable_move_in_one_source_is_not_masked_by_an_identity_flip_in_another():
    r = delta(doc(git={"mind_repo": "/srv/box-a/checkout"}), doc(operator={"reachable": False}))
    assert (r["sources"]["git"]["moved"], r["sources"]["operator"]["moved"]) == (False, True)
    assert r["any_outcome_moved"] is True


# --- what the producer did not say -------------------------------------------------------------------------------

def test_with_no_field_roles_every_field_is_compared_and_the_output_says_so():
    r = delta(doc(roles=None, git={"mind_repo": "/srv/box-a/checkout"}), doc(roles=None))
    assert r["roles_declared"] is False and r["sources"]["git"]["moved"] is True
    assert any("field_roles" in n for n in r["notes"])


def test_roles_are_read_from_the_live_file_only():
    r = delta(doc(git={"mind_repo": "/srv/box-a/checkout"}), doc(roles=None))  # the prior declares them, the live file does not
    assert r["roles_declared"] is False and r["sources"]["git"]["moved"] is True


def test_a_field_the_producer_never_classified_is_observable():
    r = delta(doc(ci={"runs_failed": 0}), doc(ci={"runs_failed": 1}))
    assert r["sources"]["ci"]["moved"] is True
    assert [c["field"] for c in r["sources"]["ci"]["changed"]] == ["runs_failed"]


def test_a_field_that_appears_or_disappears_is_a_change():
    gone = doc()
    del gone["sources"]["ci"]["pass_rate"]
    lost = delta(doc(), gone)["sources"]["ci"]
    assert lost["moved"] is True and lost["changed"] == [{"field": "pass_rate", "prior": 1.0, "now": "(absent)"}]
    gained = delta(gone, doc())["sources"]["ci"]
    assert gained["moved"] is True and gained["changed"] == [{"field": "pass_rate", "prior": "(absent)", "now": 1.0}]


def test_a_bool_never_equals_a_number():
    assert osd.compute_source_delta({"reachable": True}, {"reachable": 1})["moved"] is True
    assert osd.compute_source_delta({"rate": 1}, {"rate": 1.0})["moved"] is False


# --- availability -------------------------------------------------------------------------------------------------

def test_a_first_report_has_no_prior_so_nothing_moved():
    r = delta({}, doc())
    for s in r["sources"].values():
        assert s["available"] is True and s["moved"] is False and "initial reading" in s["delta_summary"]
    assert r["any_outcome_moved"] is False and r["any_source_available"] is True


def test_a_source_missing_from_the_live_file_was_not_measured():
    now = doc()
    del now["sources"]["operator"]
    r = delta(doc(), now)
    op = r["sources"]["operator"]
    assert op["available"] is False and op["moved"] is False and "not measured" in op["delta_summary"]
    assert r["sources"]["ci"]["available"] is True and r["any_source_available"] is True


def test_a_live_file_with_no_sources_measured_nothing():
    r = delta(doc(), {"updated_at": "2026-12-01T00:00:00", "field_roles": copy.deepcopy(ROLES)})
    assert r["any_source_available"] is False and r["any_outcome_moved"] is False
    assert any("no sources mapping" in n for n in r["notes"])


# --- a declaration that cannot be read fails, it does not ignore nothing -----------------------------------------

@pytest.mark.parametrize("roles", [{"ci": {"identity": "status"}}, {"ci": {"windowed": [1]}}, {"ci": "identity"}, ["ci"]])
def test_a_malformed_field_roles_fails_loudly(roles):
    with pytest.raises(ValueError):
        delta(doc(), doc(roles=roles))
    with pytest.raises(ValueError):
        delta({}, doc(roles=roles))  # a first report is no excuse


# --- a source that is not a mapping of fields fails the same way () -----------------------------------

@pytest.mark.parametrize("bad", [5, 0, "ok", ["a", "b"], True])
def test_a_non_mapping_source_value_fails_loudly_on_either_side(bad):
    """`sources: {git: 5}` died with a TypeError (rc 1) at dict.fromkeys([*now, *prior]) once both files held the
    source, and read as an "initial reading" when only the live file did: neither is the documented exit 2."""
    with pytest.raises(ValueError, match="sources.git"):
        delta(doc(), with_source(doc(), "git", bad))
    with pytest.raises(ValueError, match="sources.git"):
        delta(with_source(doc(), "git", bad), doc())
    with pytest.raises(ValueError, match="sources.git"):
        delta({}, with_source(doc(), "git", bad))  # a first report is no excuse


@pytest.mark.parametrize("empty", [None, {}])
def test_an_empty_source_is_absence_not_an_error(empty):
    """The control for the check above: it must not turn a source the producer left empty into a failure."""
    live = delta(doc(), with_source(doc(), "git", empty))["sources"]["git"]
    assert live["available"] is False and live["moved"] is False and "not measured" in live["delta_summary"]
    prior = delta(with_source(doc(), "git", empty), doc())["sources"]["git"]
    assert prior["available"] is True and prior["moved"] is False and "initial reading" in prior["delta_summary"]


# --- the CLI the skill calls -------------------------------------------------------------------------------------

def _cli(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "outcome_source_delta.py"), *args], capture_output=True,
                          text=True, timeout=60)


def _yaml(path, data):
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return str(path)


def test_the_cli_prints_the_delta_of_two_files(tmp_path):
    prior, now = doc(git={"mind_repo": "/srv/box-a/checkout"}, ci={"runs_total": 2}), doc()
    p = _cli("--prior", _yaml(tmp_path / "prior.yaml", prior), "--now", _yaml(tmp_path / "now.yaml", now))
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == json.loads(json.dumps(delta(prior, now)))
    assert json.loads(p.stdout)["any_outcome_moved"] is False


def test_the_cli_without_a_prior_is_a_first_report(tmp_path):
    p = _cli("--now", _yaml(tmp_path / "now.yaml", doc()))
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert all("initial reading" in s["delta_summary"] for s in out["sources"].values())


@pytest.mark.parametrize("make", ["missing", "list", "bad_roles"])
def test_the_cli_fails_visibly_instead_of_printing_a_flat_delta(tmp_path, make):
    now = tmp_path / "now.yaml"
    if make == "list":
        now.write_text("- a\n- b\n", encoding="utf-8")
    elif make == "bad_roles":
        _yaml(now, doc(roles={"ci": {"identity": "status"}}))
    p = _cli("--now", str(now))
    assert p.returncode == 2 and p.stdout == "" and p.stderr.startswith("outcome_source_delta:")


def test_an_unreadable_prior_is_an_error_not_a_first_report(tmp_path):
    p = _cli("--prior", str(tmp_path / "gone.yaml"), "--now", _yaml(tmp_path / "now.yaml", doc()))
    assert p.returncode == 2 and p.stdout == ""


@pytest.mark.parametrize("with_prior", [True, False])
def test_the_cli_exits_2_on_a_non_mapping_source_value_and_never_a_traceback(tmp_path, with_prior):
    args = ["--now", _yaml(tmp_path / "now.yaml", with_source(doc(), "git", 5))]
    if with_prior:
        args += ["--prior", _yaml(tmp_path / "prior.yaml", doc())]
    p = _cli(*args)
    assert p.returncode == 2 and p.stdout == "" and p.stderr.startswith("outcome_source_delta:")
    assert "Traceback" not in p.stderr and "sources.git" in p.stderr


# --- a source's coverage block: what a flat reading is NOT () -----------------------------------------

COV = {"counts": "repo presence and layout only; NO refs, commits, PRs or merge counts",
       "excludes": "merge volume into product sub-repos",
       "flat_means": "no change in repo presence or layout on the box that last ran this collector",
       "flat_does_not_mean": "nothing merged",
       "merge_authority": "none in this file"}


def test_a_flat_source_with_coverage_carries_its_scope_clause():
    now = doc(git={**BASE["git"], "coverage": COV})
    r = delta(doc(git={"mind_repo": "/srv/box-a/checkout"}), now)
    git = r["sources"]["git"]
    assert git["moved"] is False and git["changed"] == []
    assert "NOT 'nothing merged'" in git["delta_summary"]
    assert "Merge authority: none in this file" in git["delta_summary"]
    assert r["any_outcome_moved"] is False


def test_coverage_is_never_a_measured_field_even_when_it_changes():
    """coverage is stripped before the walk: a leg that starts or stops declaring it cannot read as movement."""
    prior = doc(git=BASE["git"])
    now = doc(git={**BASE["git"], "coverage": COV})
    r = delta(prior, now)
    git = r["sources"]["git"]
    assert git["moved"] is False and git["changed"] == [] and git["ignored"] == []
    assert "NOT 'nothing merged'" in git["delta_summary"]


def test_a_source_that_moves_is_not_given_a_scope_clause():
    """The clause is for flat readings; a moved source's summary keeps its evidence and gains no caveat.

    (The positive case — a flat source WITH coverage carries the clause — is proven by
    test_a_flat_source_with_coverage_carries_its_scope_clause; this test asserts only the negative.)"""
    r = delta(doc(git={**BASE["git"], "coverage": COV}), doc(ci={"pass_rate": 0.5}))
    ci = r["sources"]["ci"]
    assert ci["moved"] is True
    assert "Scope:" not in ci["delta_summary"]
    assert "NOT 'nothing merged'" not in ci["delta_summary"]


def test_coverage_without_a_counts_key_renders_nothing():
    now = doc(git={**BASE["git"], "coverage": {"excludes": "merge volume"}})
    r = delta(doc(git=BASE["git"]), now)
    assert "Scope:" not in r["sources"]["git"]["delta_summary"]
    assert r["sources"]["git"]["moved"] is False


@pytest.mark.parametrize("bad", ["presence-only", 5, ["a"], True])
def test_a_malformed_coverage_block_is_ignored_not_fatal(bad):
    now = doc(git={**BASE["git"], "coverage": bad})
    r = delta(doc(git=BASE["git"]), now)
    assert r["sources"]["git"]["moved"] is False and "Scope:" not in r["sources"]["git"]["delta_summary"]


# --- the seam with the skill: the helper the skill calls must exist (rb-1976) -------------------------------------

def test_the_skill_calls_this_script_and_no_phantom_helper_remains():
    text = SKILL.read_text(encoding="utf-8")
    calls = [ln for ln in text.splitlines() if "core/scripts/outcome_source_delta.py" in ln and "py -3" in ln]
    assert calls, "the skill must call the script"
    help_text, joined = _cli("--help").stdout, "\n".join(calls)
    for flag in ("--now", "--prior"):
        assert flag in help_text and flag in joined, flag
    assert "compute_source_delta(" not in text
