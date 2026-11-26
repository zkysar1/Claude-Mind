"""Pins for , outcomes 1-3: a backpressure sweep must not revert the
USAGE COUNTERS of a heuristic, nor an owner-approved weight.

DEFECT (measured on a downstream deployment 2026-09-28, mc ids are its ids).
  - mc-254 set generation_heuristics[0].times_applied 0 -> 1 (a real application of
    gh-lane-by-who-commits); mc-318 rolled it back to 0 on "5 consecutive goals
    below baseline". reflect-on-self Step 5.3 treats times_applied == 0 past a
    staleness window as a retirement candidate, so the revert manufactured one.
  - mc-250 set weights.recurring_urgency 0.8 -> 2.0 on explicit owner approval;
    mc-317 rolled it back to 0.8 in the same sweep.
  A usage counter cannot move imp@k (guard-4339: a rollback must revert CAUSES,
  never RECORDS), and an owner-approved value is admitted by provenance, not
  inertness (g-115-8149).

WHAT IS PINNED, and through which function (guard-4323: the production predicate,
never an equivalent written in the test):
  1. The REAL allowlists in core/config/meta.yaml, composed exactly as cmd_check
     composes them (_audit_allowlist_for -> _is_audit_only_field), in BOTH copies
     of the predicate (the CLI file and the daemon, the LIVE path).
  2. The `[*]` index wildcard that makes one entry cover every heuristic.
  3. End to end: registrar (set_field) -> sweep (check) -> applier
     (cmd_backpressure) -> the strategy file on disk, so "the counter survives"
     is read from the file and not inferred from a skip record.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys

import pytest
import yaml

from _inprocess_meta import REPO_ROOT, SCRIPTS_DIR, InProcessMeta

_CFG = yaml.safe_load(
    (REPO_ROOT / "core" / "config" / "meta.yaml").read_text(encoding="utf-8")
)["strategy_schemas"]["backpressure"]
AUDIT = _CFG["audit_only_fields"]
OWNER = _CFG["owner_mandated_fields"]

SEL = "goal-selection-strategy.yaml"
GEN = "aspiration-generation-strategy.yaml"
ENC = "encoding-strategy.yaml"


def _load_cli():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location(
        "meta_backpressure_heuristic_counters", SCRIPTS_DIR / "meta-backpressure.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["meta_backpressure_heuristic_counters"] = mod
    spec.loader.exec_module(mod)
    return mod


CLI = _load_cli()


def _load_daemon():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    try:
        from mind_api.src.meta import meta_backpressure
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"daemon module not importable here: {type(exc).__name__}: {exc}")
    return meta_backpressure


@pytest.fixture(params=["cli", "daemon"])
def mod(request):
    """Both copies of the predicate; the daemon is the LIVE one (guard-130)."""
    return CLI if request.param == "cli" else _load_daemon()


def _in(mod, table, strategy_file, field):
    """The exact composition cmd_check uses, so the lookup is part of what is pinned."""
    return mod._is_audit_only_field(field, mod._audit_allowlist_for(strategy_file, table))


# ── outcome 1: counters are exempt, definitions are not ──────────────────────

COUNTERS = [
    (strategy_file, f"{lst}[{i}].{leaf}")
    for strategy_file, lst in ((SEL, "selection_heuristics"), (GEN, "generation_heuristics"))
    for i in (0, 1, 3, 12, 105)
    for leaf in ("times_applied", "last_applied")
]


@pytest.mark.parametrize("strategy_file,field", COUNTERS)
def test_heuristic_counters_are_audit_only(mod, strategy_file, field):
    assert _in(mod, AUDIT, strategy_file, field) is True, f"{field} would be reverted again"


@pytest.mark.parametrize("strategy_file,field", COUNTERS)
def test_counter_exemption_survives_a_path_prefixed_registration(mod, strategy_file, field):
    """meta-set.sh forwards the path the caller typed (), so `meta/...` is real."""
    assert _in(mod, AUDIT, "meta/" + strategy_file, field) is True


@pytest.mark.parametrize("strategy_file,field", [
    (SEL, "selection_heuristics[3].description"),
    (SEL, "selection_heuristics[3].source"),
    (SEL, "selection_heuristics[3].id"),
    (SEL, "selection_heuristics[3]"),
    (SEL, "selection_heuristics[12]"),
    (SEL, "selection_heuristics"),
    (GEN, "generation_heuristics[1].description"),
    (GEN, "generation_heuristics[0]"),
    (GEN, "generation_heuristics"),
])
def test_heuristic_definitions_stay_rollback_eligible(mod, strategy_file, field):
    """The definitions are real tunables (guard-4339: allowlist LEAVES, not base keys)."""
    assert _in(mod, AUDIT, strategy_file, field) is False, (
        f"{field} became un-revertable: the exemption swallowed a tunable")


@pytest.mark.parametrize("strategy_file,field", [
    (SEL, "selection_heuristics.times_applied"),            # no index at all
    (SEL, "selection_heuristics[x].times_applied"),         # not an index
    (SEL, "selection_heuristics[].times_applied"),          # empty index
    (SEL, "selection_heuristics[-1].times_applied"),        # meta-set cannot write it
    (SEL, "selection_heuristics[1.5].times_applied"),
    (SEL, "selection_heuristics[3][4].times_applied"),      # two indexes
    (SEL, "selection_heuristicsX[3].times_applied"),        # diverges mid-token
    (SEL, "xselection_heuristics[3].times_applied"),        # wildcard keys anchor at the start
    (SEL, "selection_heuristics[3].times_appliedX"),        # prefix does not end on a boundary
    (SEL, "generation_heuristics[0].times_applied"),        # other file's list
    (GEN, "selection_heuristics[0].times_applied"),
    (ENC, "selection_heuristics[0].times_applied"),
])
def test_wildcard_exemption_does_not_over_match(mod, strategy_file, field):
    assert _in(mod, AUDIT, strategy_file, field) is False


def test_suffixed_sibling_note_of_a_counter_is_exempt_like_any_boundary_prefix(mod):
    assert _in(mod, AUDIT, SEL, "selection_heuristics[3].times_applied_note") is True
    assert _in(mod, AUDIT, SEL, "selection_heuristics[3].times_applied.note") is True


def test_config_names_leaves_never_the_bare_list_key():
    """A bare `selection_heuristics` would exempt every definition as well."""
    for strategy_file, base in ((SEL, "selection_heuristics"), (GEN, "generation_heuristics")):
        entries = AUDIT[strategy_file]
        assert f"{base}[*].times_applied" in entries
        assert f"{base}[*].last_applied" in entries
        assert base not in entries
        assert not any(e.startswith(base) and e.endswith(".description") for e in entries)


# ── the wildcard itself ─────────────────────────────────────────────────────

def test_wildcard_key_is_otherwise_literal(mod):
    """Every character but `[*]` is escaped: `.` and `+` are not regex operators here."""
    assert mod._is_audit_only_field("a.b[1].c", ["a.b[*].c"]) is True
    assert mod._is_audit_only_field("aXb[1].c", ["a.b[*].c"]) is False
    assert mod._is_audit_only_field("a+b[2]", ["a+b[*]"]) is True
    assert mod._is_audit_only_field("aab[2]", ["a+b[*]"]) is False


def test_wildcard_follows_the_exact_or_boundary_prefix_rule(mod):
    assert mod._is_audit_only_field("m[4]", ["m[*]"]) is True
    assert mod._is_audit_only_field("m[4].z", ["m[*]"]) is True
    assert mod._is_audit_only_field("m[4]_z", ["m[*]"]) is True
    assert mod._is_audit_only_field("m[4]z", ["m[*]"]) is False


def test_two_wildcards_in_one_key(mod):
    assert mod._is_audit_only_field("x[1][22].y", ["x[*][*].y"]) is True
    assert mod._is_audit_only_field("x[1].y", ["x[*][*].y"]) is False


@pytest.mark.parametrize("field", [None, 5, ["selection_heuristics[1].times_applied"], {"a": 1}])
def test_wildcard_predicate_never_raises_on_a_malformed_field(mod, field):
    """One malformed monitor must not abort the whole cycle ( fresh-eyes)."""
    assert mod._is_audit_only_field(field, AUDIT[SEL]) is False


@pytest.mark.parametrize("allowlist", [[None], [3], [None, "x[*]"], [""], ["[*]"], ["x[*"], ["*]"]])
def test_wildcard_predicate_never_raises_on_a_malformed_allowlist(mod, allowlist):
    assert mod._is_audit_only_field("x[1]", allowlist) in (True, False)


def test_a_none_entry_beside_a_wildcard_entry_does_not_hide_the_wildcard(mod):
    assert mod._is_audit_only_field("x[1]", [None, "x[*]"]) is True


# ── both copies must agree (the daemon is the live one) ───────────────────────

_PARITY_ALLOWLISTS = [
    AUDIT.get(SEL, []), AUDIT.get(GEN, []), AUDIT.get(ENC, []),
    ["a.b[*].c"], ["[*]"], ["x[*][*].y"], ["roi_history", "m[*]"], ["a+b[*]"],
]
_PARITY_FIELDS = sorted({f for _, f in COUNTERS} | {
    "selection_heuristics[3].description", "selection_heuristics[3]", "selection_heuristics",
    "selection_heuristics[x].times_applied", "selection_heuristics[-1].times_applied",
    "selection_heuristics[3][4].times_applied", "selection_heuristics[3].times_applied_note",
    "generation_heuristics[0].times_applied", "last_updated", "last_updated_note",
    "correction_sweeps", "weights.recurring_urgency", "a.b[7].c", "aXb[7].c", "x[1][2].y",
    "x[1].y", "m[4]", "m[4].z", "m[x]", "a+b[2]", "aab[2]", "[3]", "[3].x", "", "roi_history[81]",
})


@pytest.mark.parametrize("allowlist", _PARITY_ALLOWLISTS, ids=lambda a: "|".join(a)[:48])
def test_cli_and_daemon_predicates_agree_on_wildcards(allowlist):
    dmod = _load_daemon()
    for field in _PARITY_FIELDS:
        assert CLI._is_audit_only_field(field, allowlist) == dmod._is_audit_only_field(
            field, allowlist), f"CLI/daemon divergence on {field!r} under {allowlist}"


@pytest.mark.parametrize("key", ["a.b[*].c", "[*]", "x[*][*].y", "selection_heuristics[*].times_applied"])
def test_cli_and_daemon_build_the_same_wildcard_regex(key):
    assert CLI._audit_wildcard_regex(key) == _load_daemon()._audit_wildcard_regex(key)


# ── the encoding-strategy stamp and its sibling rule block ───────────────────

def test_encoding_last_updated_is_a_record_and_correction_sweeps_is_not(mod):
    assert _in(mod, AUDIT, ENC, "last_updated") is True
    assert _in(mod, AUDIT, "meta/" + ENC, "last_updated") is True
    # the rule block changes behavior, so a revert is a legitimate rollback target
    assert _in(mod, AUDIT, ENC, "correction_sweeps") is False
    assert _in(mod, AUDIT, ENC, "correction_sweeps.applies_when") is False
    assert _in(mod, AUDIT, ENC, "lane_placement") is False


# ── outcome 2: recurring_urgency is owner-mandated ───────────────────────────

def test_recurring_urgency_is_owner_mandated_not_audit_only(mod):
    assert _in(mod, OWNER, SEL, "weights.recurring_urgency") is True
    assert _in(mod, OWNER, "meta/" + SEL, "weights.recurring_urgency") is True
    # admitted by PROVENANCE, never by inertness: it must not sit in the audit list
    assert _in(mod, AUDIT, SEL, "weights.recurring_urgency") is False


def test_existing_owner_entries_are_intact_and_ordinary_weights_stay_eligible(mod):
    assert _in(mod, OWNER, SEL, "weights.directive_boost") is True
    assert _in(mod, OWNER, GEN, "generation_heuristics[1].description") is True
    for ordinary in ("weights.novelty_bonus", "weights.recurring_saturation", "weights.priority"):
        assert _in(mod, OWNER, SEL, ordinary) is False


# ── end to end, CLI copy: cmd_check with the production allowlists ───────────

def _check_cli(monkeypatch, capsys, strategy_file, field, old, new):
    monitor = {
        "meta_change_id": "mc-test", "strategy_file": strategy_file, "field": field,
        "old_value": old, "new_value": new, "baseline_imp_k": 0.5,
        "goals_since_change": 0, "imp_k_samples": [],
        "consecutive_below_baseline": 4, "consecutive_above_baseline": 0,
        "status": "monitoring", "created": "2026-09-28T00:00:00",
    }
    state = {"version": 1, "active_monitors": [monitor], "rollback_history": [],
             "audit_only_skips": []}
    monkeypatch.setattr(CLI, "ensure_state", lambda: state)
    monkeypatch.setattr(CLI, "write_yaml", lambda p, d: None)
    monkeypatch.setattr(CLI, "read_yaml", lambda p: {"entries": []})
    monkeypatch.setattr(CLI, "load_config", lambda: {
        "regression_window": 5, "graduation_window": 15, "baseline_tolerance": -0.10,
        "audit_only_fields": AUDIT, "owner_mandated_fields": OWNER})
    CLI.cmd_check(argparse.Namespace(learning_value=0.0))
    return json.loads(capsys.readouterr().out), monitor, state


@pytest.mark.parametrize("strategy_file,field,old,new", [
    (GEN, "generation_heuristics[0].times_applied", 0, 1),
    (SEL, "selection_heuristics[4].times_applied", 6, 7),
    (GEN, "generation_heuristics[0].last_applied", None, "2026-09-28"),
    (ENC, "last_updated", "2026-08-11", "2026-10-30"),
])
def test_cli_check_skips_a_counter_or_stamp(monkeypatch, capsys, strategy_file, field, old, new):
    result, monitor, state = _check_cli(monkeypatch, capsys, strategy_file, field, old, new)
    assert monitor["status"] == "audit_only_skipped"
    assert result["rollback_actions"] == []
    assert state["rollback_history"] == []
    skip = result["audit_only_skipped"][0]
    assert (skip["field"], skip["would_have_rolled_back_to"], skip["failed_value"]) == (field, old, new)


def test_cli_check_still_rolls_back_a_heuristic_definition(monkeypatch, capsys):
    """Negative control: without it a predicate that returned True always would pass."""
    result, monitor, state = _check_cli(
        monkeypatch, capsys, GEN, "generation_heuristics[0].description", "old text", "new text")
    assert monitor["status"] == "rolled_back"
    assert result["rollback_actions"][0]["rollback_to"] == "old text"
    assert len(state["rollback_history"]) == 1


def test_cli_check_refuses_and_records_an_owner_approved_weight(monkeypatch, capsys):
    result, monitor, state = _check_cli(
        monkeypatch, capsys, SEL, "weights.recurring_urgency", 0.8, 2.0)
    assert monitor["status"] == "owner_mandated_skipped"
    assert result["rollback_actions"] == []
    assert result["owner_mandated_skipped"][0]["field"] == "weights.recurring_urgency"
    assert len(state["owner_mandated_skips"]) == 1
    assert state["rollback_history"] == []


def test_cli_check_still_rolls_back_an_ordinary_weight(monkeypatch, capsys):
    result, monitor, _ = _check_cli(monkeypatch, capsys, SEL, "weights.novelty_bonus", 0.6, 0.9)
    assert monitor["status"] == "rolled_back"
    assert result["rollback_actions"][0]["rollback_to"] == 0.6


# ── end to end, the LIVE path: registrar -> sweep -> applier -> file ─────────

def _world(h):
    h.seed(SEL, {
        "version": 5,
        "weights": {"recurring_urgency": 0.8, "novelty_bonus": 0.6},
        "selection_heuristics": [
            {"id": "sh-001", "description": "prefer unblockers", "times_applied": 0}],
    })
    h.seed(GEN, {
        "version": 3,
        "generation_heuristics": [
            {"id": "gh-001", "description": "lane by who commits", "times_applied": 0,
             "last_applied": None}],
    })
    h.seed_velocity(0.5)


def test_counter_increment_survives_a_regression_sweep(tmp_path, monkeypatch):
    """OUTCOME 3: a heuristic whose ONLY change was a times_applied increment keeps it."""
    h = InProcessMeta(tmp_path)
    _world(h)
    status, _ = h.set_field(GEN, "generation_heuristics[0].times_applied", "1",
                            reason="applied gh-001")
    assert status == 200
    assert len(h.backpressure()["active_monitors"]) == 1, "the registrar must still register"

    last, _all = h.sweep(monkeypatch, n=5, learning_value=0.0)

    assert last["rollbacks_applied"] == []
    assert h.load(GEN)["generation_heuristics"][0]["times_applied"] == 1
    bp = h.backpressure()
    assert [s["field"] for s in bp["audit_only_skips"]] == ["generation_heuristics[0].times_applied"]
    assert not bp.get("rollback_history")
    assert h.meta_set_calls() == [], "the applier must not have written anything back"


def test_last_applied_stamp_survives_a_regression_sweep(tmp_path, monkeypatch):
    """A PRIOR stamp is seeded on purpose: an add-from-absent string is already skipped
    by the applier's null-prior guard (g-115-10697), so only a non-null prior can
    tell the exemption from that guard."""
    h = InProcessMeta(tmp_path)
    _world(h)
    sel = h.load(SEL)
    sel["selection_heuristics"][0]["last_applied"] = "2026-09-20"
    h.seed(SEL, sel)
    h.set_field(SEL, "selection_heuristics[0].last_applied", "2026-09-28", reason="applied sh-001")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == []
    assert h.load(SEL)["selection_heuristics"][0]["last_applied"] == "2026-09-28"
    assert h.meta_set_calls() == []


def test_heuristic_definition_is_still_rolled_back_end_to_end(tmp_path, monkeypatch):
    """The exemption must not turn backpressure off for the thing it exists to guard."""
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(GEN, "generation_heuristics[0].description", "new wording", reason="tune")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["generation_heuristics[0].description"]
    assert h.load(GEN)["generation_heuristics"][0]["description"] == "lane by who commits"


def test_owner_approved_recurring_urgency_survives_a_regression_sweep(tmp_path, monkeypatch):
    """OUTCOME 2, read from the file: 2.0 is still there, and the refusal is on record."""
    h = InProcessMeta(tmp_path)
    _world(h)
    status, _ = h.set_field(SEL, "weights.recurring_urgency", "2.0",
                            reason="owner approved: recurring upkeep goals are starved")
    assert status == 200

    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)

    assert last["rollbacks_applied"] == []
    assert h.load(SEL)["weights"]["recurring_urgency"] == 2.0
    bp = h.backpressure()
    skips = bp["owner_mandated_skips"]
    assert [s["field"] for s in skips] == ["weights.recurring_urgency"]
    assert (skips[0]["would_have_rolled_back_to"], skips[0]["failed_value"]) == (0.8, 2.0)
    assert not bp.get("rollback_history")
    assert h.meta_set_calls() == []


def test_an_ordinary_weight_is_still_rolled_back_end_to_end(tmp_path, monkeypatch):
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(SEL, "weights.novelty_bonus", "0.9", reason="tune")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert last["rollbacks_applied"] == ["weights.novelty_bonus"]
    assert h.load(SEL)["weights"]["novelty_bonus"] == 0.6


def test_mixed_sweep_reverts_only_the_tunables(tmp_path, monkeypatch):
    """All four monitors live at once; exactly the two causes roll back."""
    h = InProcessMeta(tmp_path)
    _world(h)
    h.set_field(GEN, "generation_heuristics[0].times_applied", "1", reason="applied")
    h.set_field(GEN, "generation_heuristics[0].description", "new wording", reason="tune")
    h.set_field(SEL, "weights.recurring_urgency", "2.0", reason="owner approved")
    h.set_field(SEL, "weights.novelty_bonus", "0.9", reason="tune")
    last, _ = h.sweep(monkeypatch, n=5, learning_value=0.0)
    assert sorted(last["rollbacks_applied"]) == [
        "generation_heuristics[0].description", "weights.novelty_bonus"]
    gen, sel = h.load(GEN)["generation_heuristics"][0], h.load(SEL)["weights"]
    assert (gen["times_applied"], gen["description"]) == (1, "lane by who commits")
    assert (sel["recurring_urgency"], sel["novelty_bonus"]) == (2.0, 0.6)
