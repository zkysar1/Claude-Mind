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

@pytest.mark.parametrize("roles", [{"ci": {"identity": "status"}}, {"ci": {"windowed": [1]}}, {"ci": {"windowed_signal": "runs_total"}},
                                  {"ci": "identity"}, ["ci"]])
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
    out = json.loads(p.stdout)
    timing = out.pop("timing")  # the CLI adds the interval it took from the prior file's mtime
    assert timing["interval_hours"] is not None and timing["baseline_age_note"] is None
    assert out == json.loads(json.dumps(delta(prior, now)))
    assert out["any_outcome_moved"] is False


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


# --- interval vs window: comparability of windowed sources (, guard-3461) -------------------------------

def test_a_windowed_source_is_not_comparable_when_interval_exceeds_window():
    """interval_hours > window_hours marks a windowed source comparable=false with a note naming both numbers."""
    r = osd.compute_outcome_delta(doc(), doc(), interval_hours=27.0)
    ci = r["sources"]["ci"]
    assert ci["comparable"] is False
    assert any("interval 27.0h exceeds window_hours 24h" in n for n in r["notes"])


def test_a_windowed_source_is_comparable_when_interval_is_within_window():
    """interval_hours <= window_hours marks a windowed source comparable=true."""
    r = osd.compute_outcome_delta(doc(), doc(), interval_hours=23.0)
    ci = r["sources"]["ci"]
    assert ci["comparable"] is True
    assert not any("exceeds window_hours" in n for n in r["notes"])


def test_a_source_without_windowed_fields_is_always_comparable():
    """git and operator have no windowed fields, so they stay comparable regardless of interval."""
    r = osd.compute_outcome_delta(doc(), doc(), interval_hours=50.0)
    assert r["sources"]["git"]["comparable"] is True
    assert r["sources"]["operator"]["comparable"] is True


def test_no_interval_means_all_sources_comparable():
    """Without --interval-hours, every source is comparable=true (preserving prior behaviour)."""
    r = osd.compute_outcome_delta(doc(), doc())
    for src in r["sources"].values():
        assert src["comparable"] is True


def test_the_boundary_is_inclusive_at_exactly_window_hours():
    """interval_hours == window_hours is still comparable (the two samples share the last member)."""
    r = osd.compute_outcome_delta(doc(), doc(), interval_hours=24.0)
    assert r["sources"]["ci"]["comparable"] is True


def test_a_missing_window_hours_in_the_live_file_means_no_comparability_test():
    """If the live file omits window_hours, no source is marked non-comparable even with an interval."""
    now = doc()
    del now["window_hours"]
    r = osd.compute_outcome_delta(doc(), now, interval_hours=50.0)
    for src in r["sources"].values():
        assert src["comparable"] is True


def test_a_malformed_window_hours_is_treated_as_missing():
    """A non-numeric or negative window_hours is ignored, not crashed on."""
    for bad in ["24", -1, 0, None, []]:
        now = doc()
        now["window_hours"] = bad
        r = osd.compute_outcome_delta(doc(), now, interval_hours=50.0)
        for src in r["sources"].values():
            assert src["comparable"] is True


def test_the_cli_accepts_interval_hours_and_prints_comparable(tmp_path):
    """The CLI flag --interval-hours flows through to the output."""
    prior = _yaml(tmp_path / "prior.yaml", doc())
    now = _yaml(tmp_path / "now.yaml", doc())
    p = _cli("--prior", prior, "--now", now, "--interval-hours", "27.0")
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["sources"]["ci"]["comparable"] is False
    assert out["sources"]["git"]["comparable"] is True


# --- a window count that is its source's only signal () -----------------------------------------------

def forge_doc(count):
    """The live file with one more source, whose only signal is a count over the window (here: merged PRs)."""
    d = doc(roles={**ROLES, "forge": {"identity": ["status"], "windowed_signal": ["pr_merged"]}})
    d["sources"]["forge"] = {"status": "ok", "pr_merged": count}
    return d


def test_a_window_signal_is_not_substantive_when_the_interval_exceeds_the_window():
    """The measured case: 32 -> 8 merged over 89h on a 24h window read as movement and silenced the warning."""
    r = osd.compute_outcome_delta(forge_doc(32), forge_doc(8), interval_hours=89.0, goals_completed=7)
    forge = r["sources"]["forge"]
    assert forge["moved"] is True and forge["comparable"] is False and forge["substantive"] is False
    assert r["any_substantive_move"] is False and r["divergence"] is True
    assert "now: pr_merged 8 over the last 24h" in forge["delta_summary"]


def test_a_window_signal_is_movement_while_the_two_samples_share_the_window():
    forge = osd.compute_outcome_delta(forge_doc(5), forge_doc(9), interval_hours=4.0)["sources"]["forge"]
    assert forge["comparable"] is True and forge["substantive"] is True


def test_a_window_signal_shows_its_level_when_flat_and_on_a_first_reading():
    flat = osd.compute_outcome_delta(forge_doc(8), forge_doc(8), interval_hours=89.0)["sources"]["forge"]
    assert flat["delta_summary"] == "flat [now: pr_merged 8 over the last 24h]"
    first = osd.compute_outcome_delta({}, forge_doc(8))["sources"]["forge"]["delta_summary"]
    assert "initial reading" in first and first.endswith("[now: pr_merged 8 over the last 24h]")


# --- substantive, the baseline check and divergence (2026-12-18: moved out of the skill's step 12) ---------------

def test_window_turnover_moves_but_is_not_substantive():
    """The 2026-09-11 case: interval 51.1h on a 24h window, runs 23 -> 1, pass_rate 0.957 -> 1.0."""
    prior = doc(ci={"runs_total": 23, "runs_passed": 22, "pass_rate": 0.957})
    now = doc(ci={"runs_total": 1, "runs_passed": 1, "pass_rate": 1.0})
    r = osd.compute_outcome_delta(prior, now, interval_hours=51.1, goals_completed=7)
    ci = r["sources"]["ci"]
    assert ci["moved"] is True and ci["comparable"] is False and ci["substantive"] is False
    assert "not comparable" in ci["artifact_reasons"][0] and "not substantive" in ci["delta_summary"]
    assert "pass_rate 0.957 -> 1.0" in ci["delta_summary"], "a suppressed move still says what changed"
    assert r["any_substantive_move"] is False and r["divergence"] is True


@pytest.mark.parametrize("before,after", [(2, 0), (0, 6)])
def test_a_window_count_crossing_zero_either_way_is_not_substantive(before, after):
    prior = doc(ci={"runs_total": before, "pass_rate": 1.0})
    now = doc(ci={"runs_total": after, "pass_rate": 0.5})
    ci = osd.compute_outcome_delta(prior, now, interval_hours=1.0)["sources"]["ci"]
    assert ci["moved"] is True and ci["substantive"] is False
    assert any("crossed zero" in reason for reason in ci["artifact_reasons"])


def test_a_shape_change_is_not_substantive():
    now = doc(ci={"flaky_rate": 0.1})
    ci = osd.compute_outcome_delta(doc(), now, interval_hours=1.0)["sources"]["ci"]
    assert ci["moved"] is True and ci["substantive"] is False
    assert any("shape changed" in reason and "flaky_rate" in reason for reason in ci["artifact_reasons"])


def test_every_field_changing_with_one_landing_on_zero_is_not_substantive():
    prior, now = with_source(doc(), "queue", {"depth": 3, "age_s": 50}), with_source(doc(), "queue", {"depth": 0, "age_s": 1})
    q = osd.compute_outcome_delta(prior, now)["sources"]["queue"]
    assert q["moved"] is True and q["substantive"] is False


def test_one_field_falling_to_zero_alone_is_substantive():
    """The two-field floor: a rate that really fell to 0.0 with the run count held is the product talking."""
    prior, now = doc(ci={"runs_total": 6, "pass_rate": 1.0}), doc(ci={"runs_total": 6, "pass_rate": 0.0})
    ci = osd.compute_outcome_delta(prior, now, interval_hours=2.0)["sources"]["ci"]
    assert ci["substantive"] is True and ci["artifact_reasons"] == []


def test_a_real_move_is_substantive_and_clears_divergence():
    """The 2026-08-31 case: the rate itself 1.0 -> 0.875 inside the window."""
    prior, now = doc(ci={"runs_total": 8, "pass_rate": 1.0}), doc(ci={"runs_total": 8, "pass_rate": 0.875})
    r = osd.compute_outcome_delta(prior, now, interval_hours=6.0, goals_completed=9)
    assert r["sources"]["ci"]["substantive"] is True and r["any_substantive_move"] is True
    assert r["divergence"] is False and "not substantive" not in r["sources"]["ci"]["delta_summary"]


def test_an_unmoved_source_is_never_substantive():
    r = osd.compute_outcome_delta(doc(), doc(), interval_hours=1.0)
    assert all(s["substantive"] is False and s["artifact_reasons"] == [] for s in r["sources"].values())


def test_divergence_needs_five_goals_a_read_source_and_a_count():
    assert osd.compute_outcome_delta(doc(), doc(), goals_completed=4)["divergence"] is False
    assert osd.compute_outcome_delta(doc(), doc(), goals_completed=5)["divergence"] is True
    assert osd.compute_outcome_delta(doc(), doc())["divergence"] is None
    nothing = {"window_hours": 24, "sources": {"ci": None}}
    assert osd.compute_outcome_delta(nothing, nothing, goals_completed=9)["divergence"] is False, "g-115-2394"


def test_divergence_is_unmeasurable_when_no_source_is_comparable():
    only_ci = {"window_hours": 24, "field_roles": copy.deepcopy(ROLES), "sources": {"ci": copy.deepcopy(BASE["ci"])}}
    r = osd.compute_outcome_delta(only_ci, only_ci, interval_hours=30.0, goals_completed=9)
    assert r["any_comparable_source"] is False and r["divergence"] == "UNMEASURABLE"


def test_the_baseline_check_catches_a_skipped_snapshot_and_passes_a_healthy_tail():
    t = osd._parse_time
    foxtrot = osd.baseline_timing(t("2026-08-21T03:53:00", "x"), t("2026-08-22T16:53:06", "x"), t("2026-08-23T04:00:00", "x"))
    assert "OVER-STATES" in foxtrot["baseline_age_note"] and "37.0 extra hours" in foxtrot["baseline_age_note"]
    assert foxtrot["interval_hours"] == 48.12
    healthy = osd.baseline_timing(t("2026-09-16T18:59:41", "x"), t("2026-09-16T19:01:52", "x"), t("2026-09-16T23:00:00", "x"))
    assert healthy["baseline_age_note"] is None, "131s is a report's own tail, not a skipped snapshot"
    edge = osd.baseline_timing(t("2026-09-16T18:00:00", "x"), t("2026-09-16T18:30:00", "x"), t("2026-09-16T19:00:00", "x"))
    assert edge["baseline_age_note"] is None, "exactly 30 minutes passes"
    assert osd.baseline_timing(t("2026-08-21T03:53:00", "x"), None, t("2026-08-23T04:00:00", "x"))["baseline_age_note"] is None
    assert osd.baseline_timing(None, None, t("2026-08-23T04:00:00", "x"), 3.0)["interval_hours"] == 3.0


def test_the_cli_runs_the_baseline_check_and_the_divergence_flag(tmp_path):
    prior = _yaml(tmp_path / "prior.yaml", doc())
    now = _yaml(tmp_path / "now.yaml", doc())
    p = _cli("--prior", prior, "--now", now, "--prior-mtime", "2026-08-21T03:53:00", "--since", "2026-08-22T16:53:06Z",
             "--now-time", "2026-08-23T04:00:00", "--goals-completed", "7")
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["timing"]["interval_hours"] == 48.12 and out["notes"][0] == out["timing"]["baseline_age_note"]
    assert out["sources"]["ci"]["comparable"] is False and out["divergence"] is True


def test_the_cli_refuses_an_unreadable_timestamp(tmp_path):
    now = _yaml(tmp_path / "now.yaml", doc())
    p = _cli("--now", now, "--since", "yesterday")
    assert p.returncode == 2 and p.stdout == "" and "--since" in p.stderr


# --- the seam with the skill: the helper the skill calls must exist (rb-1976) -------------------------------------

def test_the_skill_calls_this_script_and_no_phantom_helper_remains():
    text = SKILL.read_text(encoding="utf-8")
    calls = [ln for ln in text.splitlines() if "core/scripts/outcome_source_delta.py" in ln and "py -3" in ln]
    assert calls, "the skill must call the script"
    help_text, joined = _cli("--help").stdout, "\n".join(calls)
    for flag in ("--now", "--prior"):
        assert flag in help_text and flag in joined, flag
    assert "compute_source_delta(" not in text
