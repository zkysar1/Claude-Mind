"""Tests for the capability router's lane-rule veto ().

Tier 2 of `capability_route._classify` hands a goal to the owner of its
category: either outright (no title-prefix agent) or by the vertical-ownership
override (a high-confidence category beats a generic title prefix). Both used to
decide on ownership alone. The owner's standing lane rule (the registry the
claim gate reads, `gates/lane_pin.py`) was never consulted, so a code goal in a
vertical category was stamped to an owner whose lane rule forbids code, and the
owner then refused it at claim time.

`_classify` now takes an optional `lane_veto(agent) -> bool` callback. The
caller owns the registry read (the classifier stays free of file I/O); the
daemon's add-goal pipeline passes one built on `lane_pin.evaluate`. Pinned here:

  1. A veto on the category owner makes the category not apply: the goal keeps
     Tier 1's pick, or "either" when Tier 1 found nothing.
  2. The veto is asked only about the agent the category would hand the goal to,
     and only when a category branch would actually do that (not for a
     reinforcing category, a sub-threshold override, an unknown category, or a
     category owner who is not active).
  3. Composed with the REAL lane registry: a code goal is vetoed, a live-session
     goal in the same category still routes to the owner, and an ambiguous goal
     (both lanes match) keeps the owner, the gate's own fail-open posture.
  4. An explicit `route_to` is a deliberate assignment and bypasses the veto.

Routing tables and the roster are monkeypatched to controlled, domain-free
fixtures so the cases are independent of the live world overlay.
"""
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
for _p in (_SCRIPTS, _SCRIPTS / "gates"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import capability_route as cr  # noqa: E402
import lane_pin as lp  # noqa: E402

OWNER = "pinnedagent"
CATEGORY = "vertical-lane"
CODE_TITLE = "Fix: retry logic in the client scripts"

# Synthetic, domain-free lane cells with the structure of a live pin (an
# enumerated lane list plus commentary sentences), as in test_lane_pin_gate.py.
_IN_CELL = (
    "RUN WIDGET SESSIONS: agent-initiated headless sessions on staging "
    "(standing item, recurring 1h); in-session verification (clean boot, "
    "autonomous steps); trace capture to storage; RELAY/BOX-LOCAL fixes only "
    "(relay, portproxy, host plugin, host config, box infra); host-only "
    "provisioning; own agent hygiene (temp drain, own experience-store "
    "maintenance)."
)
_OUT_CELL = (
    "ALL CODE work: gadget scripts, client scripts, workflows, analyzers, "
    "env-server, framework scripts, trace log analysis/measurement, web-API "
    "probes runnable from any box, doc trims. Pinnedagent FILES code defects "
    "with evidence (error text, session id, storage path) and never "
    "root-causes or fixes them inline. Selector score is NOT a justification "
    "for an out-of-lane claim."
)
_REGISTRY = (
    "# Capability Routing\n\nPreamble prose.\n\n"
    "## Standing Lane Pins\n\n"
    "| id | agent | in-lane | out-of-lane | pinned | provenance | expires |\n"
    "|----|-------|---------|-------------|--------|------------|---------|\n"
    f"| pin-t01 | {OWNER} | {_IN_CELL} | {_OUT_CELL} | 2026-08-06 | "
    "user directive | user directive only (revoke by deleting this row) |\n"
    "\n## Some Later Section\n\nUnrelated content.\n"
)


def _setup(monkeypatch, *, cat_conf=0.80, roster=("alpha", "zeta", OWNER),
           prefixes=None):
    """Controlled tables: 'investigate:' -> zeta, CATEGORY -> OWNER."""
    monkeypatch.setattr(cr, "_active_agents", lambda: roster)
    monkeypatch.setattr(cr, "TITLE_PREFIX_ROUTES", prefixes if prefixes is not None else {
        "investigate:": ("zeta", 0.88, "investigate prefix -> zeta"),
    })
    monkeypatch.setattr(cr, "CATEGORY_ROUTES", {
        CATEGORY: (OWNER, cat_conf, "vertical category -> owner"),
    })
    monkeypatch.setattr(cr, "DESCRIPTION_HEURISTICS", [])


def _recording_veto(answer):
    """A veto that records which agents it was asked about."""
    asked = []

    def veto(agent):
        asked.append(agent)
        return answer

    return veto, asked


def test_category_assign_is_vetoed_and_the_goal_stays_either(monkeypatch):
    """No title prefix: the category would assign OWNER outright. A veto on
    OWNER leaves the goal 'either'; no veto, and a veto that says no, assign."""
    _setup(monkeypatch)
    veto, asked = _recording_veto(True)
    r = cr._classify(CODE_TITLE, CATEGORY, "", lane_veto=veto)
    assert r["intended_agent"] == "either", r
    assert f"VETO {OWNER}" in r["rationale"], r
    assert asked == [OWNER], asked

    control = cr._classify(CODE_TITLE, CATEGORY, "", lane_veto=None)
    assert control["intended_agent"] == OWNER, control
    assert "VETO" not in control["rationale"], control

    no_veto, _ = _recording_veto(False)
    allowed = cr._classify(CODE_TITLE, CATEGORY, "", lane_veto=no_veto)
    assert allowed["intended_agent"] == OWNER, allowed


def test_vertical_override_is_vetoed_and_the_title_prefix_agent_keeps_it(monkeypatch):
    """'investigate:' -> zeta (0.88); the vertical category (0.80 >= 0.75) would
    override to OWNER. A veto on OWNER keeps zeta and records no OVERRIDE."""
    _setup(monkeypatch)
    veto, asked = _recording_veto(True)
    r = cr._classify("Investigate: client scripts drift", CATEGORY, "", lane_veto=veto)
    assert r["intended_agent"] == "zeta", r
    assert f"VETO {OWNER}" in r["rationale"], r
    assert "OVERRIDE" not in r["rationale"], r
    assert asked == [OWNER], asked

    control = cr._classify("Investigate: client scripts drift", CATEGORY, "",
                           lane_veto=None)
    assert control["intended_agent"] == OWNER, control
    assert "OVERRIDE" in control["rationale"], control


def test_veto_is_not_asked_when_no_category_branch_would_hand_over(monkeypatch):
    """The veto guards the two branches that give the goal to the category
    owner. It is never consulted for a reinforcing category (Tier 1 already
    chose the owner), a sub-threshold category under a title prefix, an unknown
    category, or an owner who is not on the active roster."""
    veto, asked = _recording_veto(True)

    _setup(monkeypatch, prefixes={"run:": (OWNER, 0.80, "run prefix -> owner")})
    r = cr._classify("Run: sweep", CATEGORY, "", lane_veto=veto)
    assert r["intended_agent"] == OWNER, r  # reinforce, not vetoed
    assert asked == [], asked

    _setup(monkeypatch, cat_conf=0.55)
    r = cr._classify("Investigate: drift", CATEGORY, "", lane_veto=veto)
    assert r["intended_agent"] == "zeta", r  # below the override threshold
    assert asked == [], asked

    _setup(monkeypatch)
    r = cr._classify(CODE_TITLE, "some-other-category", "", lane_veto=veto)
    assert r["intended_agent"] == "either", r  # unknown category
    assert asked == [], asked

    _setup(monkeypatch, roster=("alpha", "zeta"))
    r = cr._classify(CODE_TITLE, CATEGORY, "", lane_veto=veto)
    assert r["intended_agent"] == "either", r  # owner not active
    assert asked == [], asked


def test_real_lane_registry_vetoes_code_and_keeps_a_live_session_goal(monkeypatch, tmp_path):
    """The veto composed with lane_pin.evaluate over a real registry: a code
    goal in the vertical category is not stamped to the owner, a live-session
    goal in the same category still is, and a goal matching BOTH lanes keeps the
    owner (the gate allows what it cannot settle)."""
    _setup(monkeypatch)
    monkeypatch.setattr(lp, "_roster", lambda: {"alpha", "zeta", OWNER})

    def route(title, description=""):
        goal = {"title": title, "description": description, "category": CATEGORY}

        def veto(agent):
            return lp.evaluate(agent, goal, registry_text=_REGISTRY,
                               meta_dir=tmp_path)["would_block"]

        return cr._classify(title, CATEGORY, description, lane_veto=veto)

    code = route(CODE_TITLE)
    assert code["intended_agent"] != OWNER, code
    assert f"VETO {OWNER}" in code["rationale"], code

    code_investigate = route("Investigate: drift in the framework scripts")
    assert code_investigate["intended_agent"] == "zeta", code_investigate

    live = route("Run widget sessions on staging")
    assert live["intended_agent"] == OWNER, live
    assert "VETO" not in live["rationale"], live

    both = route("Fix the client scripts used for trace capture to storage")
    assert both["intended_agent"] == OWNER, both


def test_evaluate_passes_the_veto_through_and_route_to_bypasses_it(monkeypatch):
    """The public entry point forwards `lane_veto`; an explicit `route_to` is a
    deliberate assignment and is never vetoed."""
    _setup(monkeypatch)
    veto, asked = _recording_veto(True)

    r = cr.evaluate(CODE_TITLE, category=CATEGORY, lane_veto=veto)
    assert r["intended_agent"] == "either", r
    assert asked == [OWNER], asked

    veto2, asked2 = _recording_veto(True)
    forced = cr.evaluate(CODE_TITLE, category=CATEGORY, route_to=OWNER,
                         lane_veto=veto2)
    assert forced["intended_agent"] == OWNER, forced
    assert forced["confidence"] == 1.0, forced
    assert asked2 == [], asked2


def test_lane_pin_labels_its_firings_with_the_caller_and_defaults_to_claim(monkeypatch, tmp_path):
    """The filing-time veto must not be counted as a claim attempt: every gate
    firing lane_pin writes (block, ambiguous noop, override) carries the
    caller's label, and an unlabelled call keeps the claim-site label."""
    monkeypatch.setattr(lp, "_roster", lambda: {"alpha", "zeta", OWNER})
    logged = []
    monkeypatch.setattr(
        lp, "_gate_log",
        lambda gate_id, decision, **kw: logged.append((decision, kw.get("caller"))))
    code = {"title": CODE_TITLE, "description": "", "category": CATEGORY}
    both = {"title": "Fix the client scripts used for trace capture to storage",
            "description": "", "category": CATEGORY}

    for decision, goal, override in (("block", code, None),
                                     ("noop", both, None),
                                     ("override", code, "justified in test")):
        for kw, want in (({}, "aspirations-claim"),
                         ({"caller": "aspirations-add-goal"}, "aspirations-add-goal")):
            logged.clear()
            lp.evaluate(OWNER, goal, registry_text=_REGISTRY, meta_dir=tmp_path,
                        override_lane_pin=override, **kw)
            assert logged == [(decision, want)], (decision, kw, logged)
