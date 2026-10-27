"""test_agent_watchdog_work_surface_stamp.py — the declared-surface stamp on
auto-filed box-local goals (g-115-10627).

The DEFECT. MirrorWedgeProbe and GitDriftProbe file box-local Investigate
goals with `intended_agent` set to the filing agent — the only agent whose
BOX can run the remedy. But the goal body carried no `work_surface`. When the
intended agent is lane-PINNED, the claim gate (gates/lane_pin.py) reads the
goal's title+category against the pin's columns: the category
`framework-infrastructure` trips the out-of-lane column, nothing supplies
in-lane evidence, and the claim REFUSES. Measured 2026-10-22 on the live
registry (pin-001, foxtrot): an unstamped filing of this shape returns
`would_block: True` with evidence ['framework'] — the one agent whose box
can perform the repair cannot claim the goal only its box can close, and the
work proceeds (when at all) only via an audited override of a USER-directed
pin (g-115-10505 / g-115-12285 class: 12 days unclaimed at HIGH).

The FIX, tested here. The gate's own remedy (g-115-10225) is a declared
`work_surface` tag joined EXACTLY against the registry's own vocabulary.
`agent-watchdog._lane_pin_box_local_surface` therefore draws the tag from the
pin's IN-lane column rather than inventing vocabulary: parse the live
registry with the gate's own parser (`lane_pin.parse_pins` — the SSOT the
claim-time join uses), and stamp an in-lane phrase that names a box-local
surface. The registry may carry several (the live pin carries two:
"bridge/box-local fixes only" AND "wsl/oom box infra"); a phrase containing
`box-local` wins — these filers file box-local goals — and within a tier the
shortest phrase, a stable most-specific pick. No pin, no readable registry,
or no such phrase -> NO stamp, and the goal files byte-identical to
pre-g-115-10627: g-115-10225 deliberately keeps an unstamped goal exactly as
today, which is what keeps the widening delta measurable (guard-2201).

The registry fixture below is SYNTHETIC and domain-free (agent name and lane
vocabulary are invented), but it reproduces the STRUCTURE of the live pin it
was tuned against: an in-lane enumeration carrying TWO box-named items in
different tiers. A fixture that dropped the second item would stop testing
the tier preference that the live registry actually exercises.

Nothing here writes production state: the filers' subprocess calls are
stubbed at `subprocess.run` (the level the existing git-drift tests stub one
layer above — they stub `_file_drift_goal` wholesale, which is exactly the
code under test here) and the gate telemetry is routed at a tmp meta dir.
"""
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
for _p in (SCRIPTS, SCRIPTS / "gates"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pointer_freshness as pf  # noqa: E402
import lane_pin as lp  # noqa: E402
import gates.lane_pin as glp  # noqa: E402


def _load_watchdog():
    spec = importlib.util.spec_from_file_location(
        "watchdog_surface_under_test", SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def wd():
    return _load_watchdog()


PIN_AGENT = "foxtrot"
OTHER_AGENT = "bravo"

# Synthetic twin of the live pin-001 structure: an in-lane enumeration with
# TWO box-named items in different tiers ("relay/box-local fixes only" is the
# specific item; "wsl/oom box infra" is the generic box-infra item), plus a
# short single-word item that the tier filter must NOT reach.
_IN_CELL = (
    "run headless sessions; relay/box-local fixes only (relay, portproxy, "
    "host plugin, host config); wsl/oom box infra; host-only provisioning; "
    "own agent hygiene (temp drain, own experience-store maintenance); "
    "clean boot")
_OUT_CELL = (
    "ALL CODE work: gadget scripts, client scripts, workflows, analyzers, "
    "framework scripts, env-server, web-API probes runnable from any box, "
    "doc trims. Pinnedagent FILES code defects with evidence (error text, "
    "session id, storage path) and never root-causes or fixes them inline. "
    "Selector score is NOT a justification for an out-of-lane claim.")

_HEADER = (
    "| id | agent | in-lane | out-of-lane | pinned | provenance | expires |\n"
    "|----|-------|---------|-------------|--------|------------|---------|\n"
)


def _registry(agent=PIN_AGENT, in_cell=_IN_CELL, out_cell=_OUT_CELL,
              row_id="pin-t01") -> str:
    rows = (f"| {row_id} | {agent} | {in_cell} | {out_cell} | "
            f"2026-08-06 | user directive | user directive only "
            f"(revoke by deleting this row) |\n")
    return ("# Capability Routing\n\nPreamble prose.\n\n"
            "## Standing Lane Pins\n\n" + _HEADER + rows +
            "\n## Some Later Section\n\nUnrelated content.\n")


def _write_registry(world: Path, text: str) -> Path:
    """Write the registry under `world` and return the WORLD ROOT (the
    argument, not the file) — every consumer here passes the root to
    `_lane_pin_box_local_surface` and `lp.evaluate(world_dir=...)`."""
    conv = world / "conventions"
    conv.mkdir(parents=True, exist_ok=True)
    (conv / "capability-routing.md").write_text(text, encoding="utf-8")
    return world


def _pinned_registry(world: Path, **kw):
    return _write_registry(world, _registry(**kw))


@pytest.fixture(autouse=True)
def _fixed_roster(monkeypatch):
    """Pin the roster so the parser's token exclusion does not depend on the
    live fleet (same independence test_lane_pin_gate.py pins)."""
    monkeypatch.setattr(lp, "_roster",
                        lambda: {"alpha", "bravo", PIN_AGENT})


# ---------------------------------------------------------------------------
# _lane_pin_box_local_surface — the tag chooser
# ---------------------------------------------------------------------------

def test_pinned_agent_gets_the_box_local_tier(wd, tmp_path):
    """The live pin carries TWO box-named items; a box-local goal must be
    stamped with the box-local one, not the generic box-infra item."""
    world = _pinned_registry(tmp_path / "world")
    assert wd._lane_pin_box_local_surface(PIN_AGENT, world) == \
        "relay/box-local fixes only"


def test_fallback_when_no_box_local_item_exists(wd, tmp_path):
    """The tier preference must not be the whole story: a pin whose
    in-lane column names box work without the `box-local` item still gets
    stamped with that item (a stamped goal is a claimable goal). The item is
    multi-word on purpose — a one-word item is not a joinable stamp (see the
    candidate filter in the helper), and the fallback must fall through to a
    phrase the gate can actually land."""
    world = _pinned_registry(tmp_path / "world", in_cell=(
        "run headless sessions; wsl oom box infra; host-only provisioning"))
    assert wd._lane_pin_box_local_surface(PIN_AGENT, world) == \
        "wsl oom box infra"


def test_unpinned_agent_gets_no_stamp(wd, tmp_path):
    """An agent without a pin row is not lane-restricted — a stamp on its
    goals would be dead weight that only exists for a gate that never fires."""
    world = _pinned_registry(tmp_path / "world")
    assert wd._lane_pin_box_local_surface(OTHER_AGENT, world) is None


def test_agent_name_match_is_case_insensitive(wd, tmp_path):
    world = _pinned_registry(tmp_path / "world")
    assert wd._lane_pin_box_local_surface(PIN_AGENT.upper(), world) == \
        "relay/box-local fixes only"


def test_no_registry_at_all_means_no_stamp(wd, tmp_path):
    assert wd._lane_pin_box_local_surface(PIN_AGENT, tmp_path / "world") is None


def test_registry_heading_without_rows_means_no_stamp(wd, tmp_path):
    world = tmp_path / "world"
    _write_registry(world, "# Capability Routing\n\n## Standing Lane Pins\n\n"
                           "none currently.\n")
    assert wd._lane_pin_box_local_surface(PIN_AGENT, world) is None


def test_agent_with_no_box_named_item_gets_no_stamp(wd, tmp_path):
    world = _pinned_registry(tmp_path / "world", in_cell=(
        "run headless sessions; host-only provisioning; own agent hygiene"))
    assert wd._lane_pin_box_local_surface(PIN_AGENT, world) is None


def test_malformed_registry_means_no_stamp_and_no_raise(wd, tmp_path):
    world = tmp_path / "world"
    _write_registry(world, "## Standing Lane Pins\n\n| a | b |\n")
    assert wd._lane_pin_box_local_surface(PIN_AGENT, world) is None


def test_parser_explosion_is_swallowed(wd, tmp_path, monkeypatch):
    """The stamp must never kill the filing: an exception inside the gate's
    own parser degrades to unstamped, byte-identical to pre-g-115-10627.

    Patched on the `gates.lane_pin` instance on purpose: the helper imports
    it that way (`from gates import lane_pin`), and a bare-path import yields
    a SECOND module object — patching the wrong instance would make this test
    pass against a parser that never raised (a vacuous fail-open pin)."""
    world = _pinned_registry(tmp_path / "world")
    monkeypatch.setattr(glp, "parse_pins",
                        lambda t: (_ for _ in ()).throw(RuntimeError("boom")))
    assert wd._lane_pin_box_local_surface(PIN_AGENT, world) is None


# ---------------------------------------------------------------------------
# The filers: body dict + the gate's verdict on that exact body
# ---------------------------------------------------------------------------

class _Ctx:
    def __init__(self, tmp_path, agent=PIN_AGENT):
        self.agent_name = agent
        self.agent_dir = tmp_path / "agent"
        self.project_root_path = tmp_path


def _stub_filing_env(tmp_path, monkeypatch):
    """The module-level `_paths` import in both filers must resolve to the
    tmp world — the same stub idiom test_mirror_wedge_goal_close.py uses."""
    monkeypatch.setitem(sys.modules, "_paths",
                        types.SimpleNamespace(WORLD_DIR=str(tmp_path / "world")))
    monkeypatch.setitem(sys.modules, "_runtime_bash",
                        types.SimpleNamespace(BASH="bash"))


def _capture_runner(sent):
    def runner(argv, **k):
        sent["body"] = json.loads(k["input"])
        sent["argv"] = argv
        return types.SimpleNamespace(returncode=0,
                                     stdout='{"id": "g-new"}', stderr="")
    return runner


_WEDGE_PAYLOAD = {"wedged_count": 2, "files": {"a.md": 3, "b.md": 3}}
_DRIFT_PAYLOAD = {
    "breaches": ["disk_used=91 > 85"],
    "consecutive_breach": 3,
    "branch": "main",
    "ahead": 0,
    "behind": 0,
    "disk_used_pct": 91,
    "fetched_this_tick": True,
    "carrier_refs": [],
}


def _file_wedge(wd, tmp_path, monkeypatch, **reg_kw):
    world = _pinned_registry(tmp_path / "world", **reg_kw)
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a: False)
    _stub_filing_env(tmp_path, monkeypatch)
    sent = {}
    monkeypatch.setattr(wd.subprocess, "run", _capture_runner(sent))
    p = wd.MirrorWedgeProbe(_Ctx(tmp_path))
    p.consecutive_wedged = 2
    out = p._file_wedge_goal(_WEDGE_PAYLOAD)
    return out, sent["body"], world


def _file_drift(wd, tmp_path, monkeypatch, **reg_kw):
    world = _pinned_registry(tmp_path / "world", **reg_kw)
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a: False)
    _stub_filing_env(tmp_path, monkeypatch)
    sent = {}
    monkeypatch.setattr(wd.subprocess, "run", _capture_runner(sent))
    p = wd.GitDriftProbe(_Ctx(tmp_path))
    out = p._file_drift_goal(_DRIFT_PAYLOAD)
    return out, sent["body"], world


def test_wedge_filing_is_stamped_and_the_pinned_agent_can_claim_it(wd,
                                                                   tmp_path,
                                                                   monkeypatch):
    out, body, world = _file_wedge(wd, tmp_path, monkeypatch)
    assert out["filed"] is True
    # The stamp is the fix: an in-lane phrase drawn from the pin's own column.
    assert body["work_surface"] == "relay/box-local fixes only"
    assert body["intended_agent"] == PIN_AGENT
    # And it does what the goal exists to do: the gate — run on the EXACT
    # filed body, the same way the claim path runs it — no longer refuses the
    # pinned agent. (Unstamped, the same body is would_block=True, evidence
    # ['framework'] — the defect this goal fixes.)
    res = lp.evaluate(PIN_AGENT, body, world_dir=world, meta_dir=tmp_path)
    assert res["would_block"] is False
    assert "work_surface:relay/box-local fixes only" in res["evidence"]


def test_drift_filing_is_stamped_and_the_pinned_agent_can_claim_it(wd,
                                                                  tmp_path,
                                                                  monkeypatch):
    out, body, world = _file_drift(wd, tmp_path, monkeypatch)
    assert out["filed"] is True
    assert body["work_surface"] == "relay/box-local fixes only"
    assert body["intended_agent"] == PIN_AGENT
    res = lp.evaluate(PIN_AGENT, body, world_dir=world, meta_dir=tmp_path)
    assert res["would_block"] is False
    assert "work_surface:relay/box-local fixes only" in res["evidence"]


def test_stripping_the_stamp_restores_the_refusal(wd, tmp_path, monkeypatch):
    """THE control that proves the stamp is what changed the verdict.

    Part 1: a pinned agent's filing body WITHOUT `work_surface` is exactly
    the pre-g-115-10627 body, and the gate refuses it — this is the defect
    the goal fixes (evidence is the out-of-lane `framework` token the
    category alone supplies).
    Part 2: the SAME body with the stamp the filer now adds is claimable.
    Two bodies, one field between them, opposite verdicts — the delta the
    widening measurement (guard-2201) relies on is exactly this one.
    """
    world = _pinned_registry(tmp_path / "world")  # full synthetic pin-001
    unstamped = {
        "title": "Investigate: mirror-wedge on foxtrot's box — 2 file(s)",
        "priority": "HIGH",
        "participants": ["agent"],
        "description": "files both-diverged; repair must run ON BOX zc-05",
        "category": "framework-infrastructure",
        "origin_signal": "investigate:mirror-wedge-detected-foxtrot-on-zc05",
        "intended_agent": PIN_AGENT,
    }
    res = lp.evaluate(PIN_AGENT, unstamped, world_dir=world, meta_dir=tmp_path)
    assert res["would_block"] is True
    assert res["verdict"] == "out-of-lane"
    assert "framework" in res["evidence"]

    stamped = dict(unstamped, work_surface=
                   wd._lane_pin_box_local_surface(PIN_AGENT, world))
    assert stamped["work_surface"] == "relay/box-local fixes only"
    res2 = lp.evaluate(PIN_AGENT, stamped, world_dir=world, meta_dir=tmp_path)
    assert res2["would_block"] is False
    assert "work_surface:relay/box-local fixes only" in res2["evidence"]


def test_unpinned_agents_file_without_a_stamp(wd, tmp_path, monkeypatch):
    """No pin row for the filing agent -> no stamp from EITHER filer. An
    unpinned agent is not lane-restricted, and the stamp must not become a
    habit: a stamp with no gate to read it is dead weight that later
    misleads an audit."""
    world = _pinned_registry(tmp_path / "world")
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a: False)
    _stub_filing_env(tmp_path, monkeypatch)
    sent = {}
    monkeypatch.setattr(wd.subprocess, "run", _capture_runner(sent))
    bodies = []
    wedge = wd.MirrorWedgeProbe(_Ctx(tmp_path, agent=OTHER_AGENT))
    wedge.consecutive_wedged = 2
    assert wedge._file_wedge_goal(_WEDGE_PAYLOAD)["filed"] is True
    bodies.append(sent["body"])
    sent.clear()
    assert wd.GitDriftProbe(_Ctx(tmp_path, agent=OTHER_AGENT)) \
        ._file_drift_goal(_DRIFT_PAYLOAD)["filed"] is True
    bodies.append(sent["body"])
    for body in bodies:
        assert "work_surface" not in body
        assert body["intended_agent"] == OTHER_AGENT
        # The no-stamp behavior is the gate's own: with no pin there is no
        # refusal and no pin id either.
        res = lp.evaluate(OTHER_AGENT, body, world_dir=world,
                          meta_dir=tmp_path)
        assert res["would_block"] is False
        assert res["verdict"] == "no-pin"
