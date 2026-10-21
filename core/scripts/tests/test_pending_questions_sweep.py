"""test_pending_questions_sweep.py — regression test for .

Asserts that pending-questions-sweep.py's `_h_source_goal_completed` heuristic
EXEMPTS self.md Decision-Authority decision-logs from source-goal-completion
auto-resolve, while non-decision-log pending-questions still auto-resolve when
their source goal completes (regression guard).

Background (g-115-1369): decision-logs are the self.md retroactive-review
mechanism — filed AT goal completion with the decision already executed
(default_action prefixed "Already executed:"), MEANT to outlive the source goal
so the user can review and override. The pre-fix heuristic auto-resolved
pq-ollama-numparallel-2026-06-08 at 0.95 confidence the same iteration its
source goal g-321-06 completed, silently defeating the oversight.

Cases covered:
  1. _is_decision_log recognizes the "Already executed:" marker (case/space tolerant)
  2. _is_decision_log recognizes "*-decision" / explicit decision-log types
  3. _is_decision_log rejects non-decision-log entries
  4. Canonical incident shape (marker + completed source goal) → exempt (None)
  5. Type-only decision-log + completed source goal → exempt (None)
  6. Non-decision-log + completed source goal → still auto_resolve (regression guard)
  7. Full chain (_evaluate) on a fresh decision-log with completed source goal
     → verdict is NOT auto_resolve

Pattern: same importlib + sys.path shape as test_parent_supersession_sweep.py /
test_defer_recheck_patterns.py. pending-questions-sweep.py uses a hyphenated
filename so we load it via spec_from_file_location with a hyphen-free name.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _import_sweep():
    """Load pending-questions-sweep.py via importlib."""
    spec = importlib.util.spec_from_file_location(
        "pending_questions_sweep_mod",
        CORE_SCRIPTS / "pending-questions-sweep.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load spec for pending-questions-sweep.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- Case 1-3: _is_decision_log predicate --------------------------------

def test_is_decision_log_marker_prefix():
    mod = _import_sweep()
    assert mod._is_decision_log(
        {"default_action": "Already executed: tested NUM_PARALLEL=2, reverted"}
    )
    # case-insensitive + leading-whitespace tolerant
    assert mod._is_decision_log({"default_action": "  already executed: foo"})


def test_is_decision_log_type():
    mod = _import_sweep()
    # observed real-data types both end "-decision"
    assert mod._is_decision_log({"type": "infrastructure-decision"})
    assert mod._is_decision_log({"type": "architecture-decision"})
    # explicit set members
    assert mod._is_decision_log({"type": "decision-log"})
    assert mod._is_decision_log({"type": "decision"})


def test_is_decision_log_negatives():
    mod = _import_sweep()
    assert not mod._is_decision_log({"default_action": "no change", "type": "infrastructure"})
    assert not mod._is_decision_log({})
    assert not mod._is_decision_log({"default_action": "kill the orphan process", "type": "general"})
    # "decision" must be a type-token boundary, not a substring of unrelated prose
    assert not mod._is_decision_log({"default_action": "make a decision later", "type": "general"})


# --- Case 4-6: _h_source_goal_completed exemption + regression guard ------

def test_canonical_incident_exempt_via_marker():
    """pq-ollama-numparallel-2026-06-08 shape: marker + completed source goal → exempt."""
    mod = _import_sweep()
    entry = {
        "id": "pq-ollama-numparallel-2026-06-08",
        "status": "pending",
        "source_goal": "g-321-06",
        "default_action": "Already executed: tested NUM_PARALLEL=2, found no benefit, reverted",
        "type": "infrastructure-decision",
    }
    ctx = {"completed_goal_ids": {"g-321-06"}}
    # EXEMPT — must NOT auto_resolve on source-goal completion
    assert mod._h_source_goal_completed(entry, datetime.now(), ctx) is None


def test_decision_log_type_only_exempt():
    """Type-only decision-log (default_action lacks the marker) is still exempt."""
    mod = _import_sweep()
    entry = {
        "id": "pq-arch",
        "status": "pending",
        "source_goal": "g-1",
        "type": "architecture-decision",
        "default_action": "chose option C — committed e023e99",
    }
    ctx = {"completed_goal_ids": {"g-1"}}
    assert mod._h_source_goal_completed(entry, datetime.now(), ctx) is None


def test_non_decision_log_still_auto_resolves():
    """Regression guard: a BLOCKING pending-question still auto-resolves when its
    source goal completes (the heuristic's legitimate original behavior)."""
    mod = _import_sweep()
    entry = {
        "id": "pq-blocking",
        "status": "pending",
        "source_goal": "g-2",
        "default_action": "kill the orphan process",
        "type": "general",
    }
    ctx = {"completed_goal_ids": {"g-2"}}
    result = mod._h_source_goal_completed(entry, datetime.now(), ctx)
    assert result is not None
    assert result[0] == "auto_resolve"


# --- Case 7: full-chain end-to-end ---------------------------------------

def test_decision_log_full_chain_not_auto_resolve():
    """A fresh decision-log whose source goal completed must NOT land
    auto_resolve through the full HEURISTIC_CHAIN (it should be no_action while
    fresh, reaching flag_for_review only after the 30d staleness threshold)."""
    mod = _import_sweep()
    now = datetime.now()
    entry = {
        "id": "pq-decision-fresh",
        "status": "pending",
        "source_goal": "g-3",
        "default_action": "Already executed: chose classpath transport, committed",
        "type": "architecture-decision",
        "created": now.strftime("%Y-%m-%dT%H:%M:%S"),  # fresh
    }
    ctx = {"all_entries": [entry], "completed_goal_ids": {"g-3"}}
    verdict = mod._evaluate(entry, now, ctx)
    assert verdict["verdict"] != "auto_resolve"


# --- Case 8-17: the cleanup_only verdict SPLIT ( / ) ---
#
# `cleanup_only` was ONE verdict covering TWO heuristics with OPPOSITE meanings:
# _h_already_terminal (conf 1.00, INERT — nothing to do, persists by design) and
# _h_answered_not_cleaned (conf 0.95, ACTIONABLE). Because the inert half can
# never reach zero, the combined count was a steady state that always read as
# debt, and `cleanup_available` fired permanently. Measured on cc-07 2026-08-10:
# 38 cleanup_only = 24 actionable + 14 inert.
#
# NOTE the verdict had ZERO test coverage before this block — which is part of
# why it survived eight separate filings by five agents.

def _sweep(tmp_path, entries, **flags):
    """Run the real cmd_sweep over a fixture file and return its result dict."""
    import yaml

    mod = _import_sweep()
    p = tmp_path / "pending-questions.yaml"
    p.write_text(yaml.safe_dump(entries, sort_keys=False), encoding="utf-8")

    class _Args:
        pq_path = str(p)
        apply = flags.get("apply", False)
        apply_cleanup = flags.get("apply_cleanup", False)

    return mod.cmd_sweep(_Args()), p


_INERT = {"id": "pq-inert", "question": "q", "status": "resolved",
          "resolution": "done long ago"}
_ACTIONABLE = {"id": "pq-act", "question": "q", "status": "answered",
               "answer": "the user's real answer"}


def test_inert_and_actionable_get_DIFFERENT_verdicts(tmp_path):
    res, _ = _sweep(tmp_path, [_INERT, _ACTIONABLE])
    by_id = {e["id"]: e["verdict"] for e in res["entries"]}
    assert by_id["pq-inert"] == "already_terminal"
    assert by_id["pq-act"] == "needs_transition"
    # the whole point: they are no longer the same string
    assert by_id["pq-inert"] != by_id["pq-act"]


def test_cleanup_available_does_NOT_fire_on_inert_alone(tmp_path):
    """THE defect. Under the old code this fired forever."""
    res, _ = _sweep(tmp_path, [_INERT, dict(_INERT, id="pq-inert-2")])
    assert res["counts"]["already_terminal"] == 2
    assert res["counts"]["needs_transition"] == 0
    assert "cleanup_available" not in res["flags"]


def test_cleanup_available_DOES_fire_when_work_is_outstanding(tmp_path):
    """Two-way control — without this the test above passes on a dead flag."""
    res, _ = _sweep(tmp_path, [_INERT, _ACTIONABLE])
    assert res["counts"]["needs_transition"] == 1
    assert "cleanup_available" in res["flags"]


def test_flag_clears_once_the_actionable_entry_is_discharged(tmp_path):
    """End-to-end: the count REACHES ZERO, which it previously could not."""
    res, p = _sweep(tmp_path, [_INERT, _ACTIONABLE], apply_cleanup=True)
    assert res["applied"] == 1
    res2, _ = _sweep(tmp_path, __import__("yaml").safe_load(p.read_text()))
    # the discharged entry re-classifies as inert — omni's measured prediction
    assert res2["counts"]["already_terminal"] == 2
    assert res2["counts"]["needs_transition"] == 0
    assert "cleanup_available" not in res2["flags"]


def test_plain_apply_does_NOT_discharge_needs_transition(tmp_path):
    """--apply runs unattended from precheck; these carry a real user answer."""
    import yaml

    res, p = _sweep(tmp_path, [_INERT, _ACTIONABLE], apply=True)
    assert res["applied"] == 0
    raw = yaml.safe_load(p.read_text())
    assert next(e for e in raw if e["id"] == "pq-act")["status"] == "answered"


def test_apply_cleanup_preserves_the_user_answer_verbatim(tmp_path):
    """The recorded objection to building this writer was that it would
    overwrite a user's answer. Measured: it writes status/resolved_at/resolution
    and never touches `answer`."""
    import yaml

    _sweep(tmp_path, [_ACTIONABLE], apply_cleanup=True)
    raw = yaml.safe_load((tmp_path / "pending-questions.yaml").read_text())
    e = next(x for x in raw if x["id"] == "pq-act")
    assert e["status"] == "resolved"
    assert e["answer"] == "the user's real answer"
    assert e.get("resolution")


def test_apply_cleanup_never_touches_already_terminal(tmp_path):
    """The inert class is inert under BOTH flags."""
    res, _ = _sweep(tmp_path, [_INERT, dict(_INERT, id="pq-inert-2")],
                    apply=True, apply_cleanup=True)
    assert res["applied"] == 0


def test_cleanup_only_survives_in_counts_as_the_SUM(tmp_path):
    """Back-compat: an older consumer reading counts['cleanup_only'] sees the
    same number it always did rather than a KeyError."""
    res, _ = _sweep(tmp_path, [_INERT, _ACTIONABLE, dict(_ACTIONABLE, id="pq-act-2")])
    c = res["counts"]
    assert c["cleanup_only"] == c["already_terminal"] + c["needs_transition"] == 3


def test_split_is_a_PARTITION_not_a_reclassification(tmp_path):
    """Every entry that used to be cleanup_only lands in exactly one half —
    none escapes to no_action and none is double-counted."""
    entries = [_INERT, dict(_INERT, id="i2"), _ACTIONABLE, dict(_ACTIONABLE, id="a2")]
    res, _ = _sweep(tmp_path, entries)
    c = res["counts"]
    assert c["already_terminal"] == 2 and c["needs_transition"] == 2
    assert c["no_action"] == 0
    assert c["cleanup_only"] == 4 == c["total"]


def test_summary_reports_the_two_halves_separately(tmp_path):
    """Reporting their sum is the defect; the summary line must not re-merge."""
    res, _ = _sweep(tmp_path, [_INERT, _ACTIONABLE])
    assert "1 needs-transition" in res["summary"]
    assert "1 already-terminal (inert)" in res["summary"]


def test_inert_half_is_protected_by_TWO_independent_mechanisms(tmp_path):
    """Pins WHY a mutation that adds already_terminal to the apply id-set does
    not change behaviour — measured, not assumed.

    Discovered by mutation M5 during g-115-3753: widening the `--apply-cleanup`
    id-set to include `already_terminal` killed ZERO tests. That is not a gap in
    the outcome test above; it is a genuine double defence, and the two halves
    are logically coupled:

      1. `_h_already_terminal` can only fire when `status in TERMINAL_STATUSES`.
      2. `_apply_auto_resolve` skips any entry whose `status in TERMINAL_STATUSES`.

    So an `already_terminal` entry is unreachable by the writer BY CONSTRUCTION,
    whatever the verdict filter says. That is worth pinning rather than leaving
    as a coincidence: widening either predicate without the other would expose
    the already-done half to the writer, which is exactly the error the whole
    eight-goal cluster warned an applier would make.
    """
    mod = _import_sweep()
    terminal = mod.TERMINAL_STATUSES
    assert terminal, "TERMINAL_STATUSES must be non-empty or both defences vanish"

    # (1) every status that can yield `already_terminal` is a terminal status
    now = datetime.now()
    for status in terminal:
        got = mod._h_already_terminal(
            {"status": status, "resolution": "r"}, now, {})
        assert got is not None and got[0] == "already_terminal", status
    # and a NON-terminal status never yields it
    assert mod._h_already_terminal(
        {"status": "answered", "resolution": "r"}, now, {}) is None

    # (2) the writer refuses that same status set, even when handed the ids
    import yaml
    p = tmp_path / "pending-questions.yaml"
    rows = [{"id": f"pq-{s}", "question": "q", "status": s, "resolution": "r"}
            for s in sorted(terminal)]
    p.write_text(yaml.safe_dump(rows, sort_keys=False), encoding="utf-8")
    applied = mod._apply_auto_resolve(
        p, {r["id"] for r in rows}, {r["id"]: {"reason": "x"} for r in rows})
    assert applied == 0, "writer must refuse terminal-status entries outright"


# --- Carrier-presence axis () ----------------------------------
#
# The forward direction: given an OPEN question, is there a goal that will ever
# ACT on it? Both pre-existing checks point the other way (_h_source_goal_completed
# maps a question BACK to its origin goal; the verify-learning check is
# goal-to-question), so nothing asked this until now.

def _carrier_ctx(carriers, goals_scanned=100):
    return {"carriers": carriers, "goals_scanned": goals_scanned}


def _goal(gid, status="pending", user_leg=False, via=("description",), link=False):
    return {
        "id": gid, "status": status, "has_user_leg": user_leg,
        "via": list(via), "link_evidence": link,
    }


def test_carrier_skips_closed_questions():
    mod = _import_sweep()
    for status in ("resolved", "superseded", "retired", "closed", "done"):
        entry = {"id": "pq-x", "status": status}
        assert mod._carrier_verdict(entry, _carrier_ctx({})) is None, status


def test_carrier_skips_ANSWERED_via_is_closed_not_is_settled():
    """`answered` is closed for the ASKER and must not read as an orphan.

    The module aliases SWEEP_SETTLED as TERMINAL_STATUSES, which EXCLUDES
    {answered, agent_answered}. Using that alias here would report an answered
    question as an uncarried orphan and manufacture work. _pending_question_status
    names this exact substitution as the bug that made a blocked signal citing an
    answered question undischargeable, so it gets its own test.
    """
    mod = _import_sweep()
    assert "answered" not in mod.TERMINAL_STATUSES  # the trap is real
    for status in ("answered", "agent_answered"):
        entry = {"id": "pq-x", "status": status}
        assert mod._carrier_verdict(entry, _carrier_ctx({})) is None, status


def test_carrier_uncarried_when_no_goal_references_it():
    mod = _import_sweep()
    entry = {"id": "pq-orphan", "status": "pending"}
    verdict, reason = mod._carrier_verdict(entry, _carrier_ctx({}))
    assert verdict == "uncarried"
    assert "no goal" in reason


def test_carrier_terminal_is_NOT_folded_into_uncarried():
    """guard-2526: a non-terminal-only filter cannot distinguish 'never filed'
    from 'already finished'. Terminal carriers get their own verdict."""
    mod = _import_sweep()
    entry = {"id": "pq-done", "status": "pending"}
    ctx = _carrier_ctx({"pq-done": [_goal("g-1", status="completed")]})
    verdict, reason = mod._carrier_verdict(entry, ctx)
    assert verdict == "carrier_terminal"
    assert verdict != "uncarried"
    assert "g-1" in reason


def test_carrier_no_user_leg_is_its_own_verdict():
    """The 2026-08-24 shape: a carrier exists but the question cannot reach the
    user, because the digest keys on `user` in participants, not on the carrier
    link. A carrier-presence-only check scores this clean."""
    mod = _import_sweep()
    entry = {"id": "pq-unreachable", "status": "pending"}
    ctx = _carrier_ctx({"pq-unreachable": [_goal("g-2", user_leg=False)]})
    verdict, reason = mod._carrier_verdict(entry, ctx)
    assert verdict == "carrier_no_user_leg"
    assert "user" in reason


def test_carrier_requires_the_CONJUNCTION_live_and_user_leg():
    mod = _import_sweep()
    entry = {"id": "pq-ok", "status": "pending"}
    ctx = _carrier_ctx({"pq-ok": [_goal("g-3", user_leg=True)]})
    verdict, _ = mod._carrier_verdict(entry, ctx)
    assert verdict == "carried"
    # A terminal goal WITH a user leg is not a live carrier.
    ctx2 = _carrier_ctx({"pq-ok": [_goal("g-3", status="completed", user_leg=True)]})
    assert mod._carrier_verdict(entry, ctx2)[0] == "carrier_terminal"


def test_carrier_empty_goal_index_yields_unknown_NOT_uncarried():
    """Fail-safe: with no goal index there is no evidence of absence. Emitting
    `uncarried` for every open question would be a fleet-wide false positive
    built out of a failed read."""
    mod = _import_sweep()
    entry = {"id": "pq-x", "status": "pending"}
    verdict, reason = mod._carrier_verdict(entry, _carrier_ctx({}, goals_scanned=0))
    assert verdict == "unknown"
    assert "not determined" in reason


def test_describe_carriers_names_the_matched_field():
    """The `via` clause is what lets a reader separate a structural link from a
    passing prose mention without opening the goal."""
    mod = _import_sweep()
    out = mod._describe_carriers([_goal("g-9", via=("description", "progress_note"))])
    assert "g-9" in out and "description" in out and "progress_note" in out


def test_describe_carriers_sorts_link_evidence_first():
    mod = _import_sweep()
    rows = [
        _goal("g-prose", via=("description",), link=False),
        _goal("g-link", via=("origin_signal",), link=True),
    ]
    assert mod._describe_carriers(rows).index("g-link") < \
        mod._describe_carriers(rows).index("g-prose")


def test_goal_and_question_vocabularies_are_DECOUPLED_not_disjoint():
    """guard-1127: a constant serving two subsystems is decoupled at the
    consumer, never widened into one shared value.

    Decoupled, NOT disjoint — `superseded` is legitimately a member of both, and
    an earlier version of this test asserted disjointness and failed on exactly
    that. The invariant that matters is that neither set is usable as the other:
    a goal is never `answered`/`resolved`, a question is never `completed`.
    """
    mod = _import_sweep()
    assert mod.GOAL_TERMINAL_STATUSES != mod.TERMINAL_STATUSES
    # Question-only states must not leak into the goal vocabulary.
    assert not ({"answered", "resolved", "retired"} & mod.GOAL_TERMINAL_STATUSES)
    # Goal-only states must not leak into the question vocabulary.
    assert not ({"completed", "expired", "decomposed"} & mod.TERMINAL_STATUSES)
    # The overlap is real and intentional; pin it so a future widening is loud.
    assert mod.GOAL_TERMINAL_STATUSES & mod.TERMINAL_STATUSES == {"superseded"}


# --- : the fleet form reads the STORE OF RECORD ------------------
# The stale-peer-mirror defect: pending-questions-sweep --all-agents computed
# every peer's classification from this box's local mirrors (a read-through
# cache), so a peer file this box never refreshed was served as current —
# measured on cc-04 (bound mirror 60 of 99 rows), cc-05 (alpha 39% short,
# zeta 31% short, fires 38-46), and two other boxes (33 of 40; a 37-day-old
# mirror). The fix routes the fleet read through read_authoritative_bytes on
# the absolute path, with the local mirror unioned BENEATH ('s
# pattern), and a store that cannot be read names the agent INCOMPLETE rather
# than serving a clean zero. These pins are hermetic: a fake backend + a
# tmp agents_root, so they exercise the read seam without touching the real
# store (guard-955: no live-backend write or read from the test path).

class _FakeBackend:
    """In-memory stand-in for the storage backend's fleet-read surface."""

    def __init__(self, store_agents, store_files, store_failures=()):
        self.store_agents = sorted(store_agents)
        self.store_files = dict(store_files)
        self.store_failures = set(store_failures)

    def list_dir(self, path):
        return list(self.store_agents)

    def read_authoritative_bytes(self, path):
        agent = Path(path).parent.parent.name
        if agent in self.store_failures:
            raise RuntimeError("simulated transport failure")
        if agent in self.store_files:
            return self.store_files[agent]
        raise FileNotFoundError(str(path))


def _pq(id, status="pending", **kw):
    """A fresh, minimal question. A pending row reads `no_action` (nothing
    fires). A terminal row carries a non-empty `resolution`, which is what
    `_h_already_terminal` requires — terminal-without-resolution is a
    different, actionable class, and the fixture must not conflate them."""
    e = {
        "id": id,
        "question": f"question {id}",
        "status": status,
        "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if status in _import_sweep().TERMINAL_STATUSES:
        e.setdefault("resolution", "test fixture resolution")
    e.update(kw)
    return e


def _run_fleet(tmp_path, monkeypatch, local, store_agents, store_files,
               store_failures=()):
    """cmd_sweep --all-agents over a tmp agents_root with a fake backend.

    `local`/`store_files` map agent -> entries list (wrapped in the
    `questions:` shape); `store_agents` is the store's dir listing;
    `store_failures` names agents whose authoritative read raises.
    """
    import yaml

    mod = _import_sweep()
    monkeypatch.setattr(mod, "agents_root", lambda: tmp_path)
    monkeypatch.setattr(mod, "AGENT_DIR", str(tmp_path / "alpha"))

    def _dump(entries):
        return yaml.safe_dump({"questions": entries},
                              sort_keys=False).encode("utf-8")

    for agent, entries in local.items():
        d = tmp_path / agent / "session"
        d.mkdir(parents=True, exist_ok=True)
        (d / "pending-questions.yaml").write_bytes(_dump(entries))

    fake = _FakeBackend(
        store_agents,
        {a: _dump(e) for a, e in store_files.items()},
        store_failures,
    )
    monkeypatch.setattr(mod, "_get_store_backend", lambda problems: (fake, []))

    class _Args:
        pq_path = None
        all_agents = True
        apply = False
        apply_cleanup = False

    return mod.cmd_sweep(_Args())


def test_pin1_store_only_peer_row_is_classified(tmp_path, monkeypatch):
    """VERIFY pin 1: a peer row present ONLY in the store (no local mirror
    for the agent at all) is swept and classified, not skipped by the local
    glob — the defect's exact class (a peer this box never materialised)."""
    a = [_pq("pq-a1")]
    b = [_pq("pq-b1"), _pq("pq-b2", status="resolved"), _pq("pq-b3")]
    res = _run_fleet(
        tmp_path, monkeypatch,
        local={"alpha": a},
        store_agents=["alpha", "beta"],   # beta exists only in the store listing
        store_files={"alpha": a, "beta": b},
    )
    by_agent = {x["agent"]: x for x in res["per_agent"]}
    assert "beta" in by_agent, "store-only agent must be in the roster"
    assert by_agent["beta"]["counts"]["total"] == 3
    verdicts = {e["id"]: e["verdict"] for e in by_agent["beta"]["entries"]}
    assert verdicts["pq-b3"] == "no_action"        # classified, not merely counted
    assert verdicts["pq-b2"] == "already_terminal"
    assert "store_incomplete" not in res["flags"]
    assert res["fleet_control"]["fleet_total"] == 4
    assert "no_agent_files_found" not in res["flags"]


def test_pin2_store_read_failure_marks_incomplete_not_empty(tmp_path, monkeypatch):
    """VERIFY pin 2: when the store read FAILS (the file is there but cannot
    be read), the agent's row is flagged INCOMPLETE with the problem named —
    it must never read as a clean zero, and the local mirror's rows still
    classify underneath the flag."""
    res = _run_fleet(
        tmp_path, monkeypatch,
        local={"alpha": [_pq("pq-a1")]},
        store_agents=["alpha"],
        store_files={},
        store_failures=("alpha",),
    )
    row = {x["agent"]: x for x in res["per_agent"]}["alpha"]
    assert row.get("incomplete") is True
    assert any("store" in p for p in row["problems"])
    assert "store_incomplete" in res["flags"]
    assert res["fleet_control"]["incomplete_agents"] == ["alpha"]
    assert row["counts"]["total"] == 1  # local mirror still classifies beneath the flag


def test_union_store_wins_on_shared_id_and_local_only_survives(tmp_path, monkeypatch):
    """The union rule (): on a shared id the STORE copy wins; a
    local-only (not-yet-pushed) row is still seen; no double count."""
    local = [_pq("pq-shared"), _pq("pq-local")]
    store = [_pq("pq-shared", status="resolved")]
    res = _run_fleet(
        tmp_path, monkeypatch,
        local={"alpha": local},
        store_agents=["alpha"],
        store_files={"alpha": store},
    )
    row = {x["agent"]: x for x in res["per_agent"]}["alpha"]
    ids = [e["id"] for e in row["entries"]]
    assert sorted(ids) == ["pq-local", "pq-shared"]
    verdicts = {e["id"]: e["verdict"] for e in row["entries"]}
    # the shared id was classified from the STORE copy (resolved), not the
    # local mirror (pending) — store wins
    assert verdicts["pq-shared"] == "already_terminal"
    assert verdicts["pq-local"] == "no_action"
    assert row["counts"]["total"] == 2
    assert "store_incomplete" not in res["flags"]


def test_store_file_absent_is_absence_not_a_problem(tmp_path, monkeypatch):
    """Negative control for pin 2: a file absent from the store (but present
    in the local mirror) is legitimate absence — the agent classifies from
    the mirror with NO incomplete flag. Only a FAILED read flags."""
    res = _run_fleet(
        tmp_path, monkeypatch,
        local={"alpha": [_pq("pq-a1")]},
        store_agents=["alpha"],
        store_files={},
    )
    row = {x["agent"]: x for x in res["per_agent"]}["alpha"]
    assert row["counts"]["total"] == 1
    assert not row.get("incomplete")
    assert "store_incomplete" not in res["flags"]
