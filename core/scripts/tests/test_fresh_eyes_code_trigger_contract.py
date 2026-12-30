"""Contract pin: fresh-eyes-code's documented tag shape must reach the agent it
names through insight-trigger-scan.py, the scan every main loop runs.

g-115-5265. The two ends drifted silently for as long as both existed:
`.claude/skills/fresh-eyes-code/SKILL.md` Phase 5 named a consumer while
emitting no `requires_action_by:` tag, and the consumer skips exactly that case
by documented policy. Measured 2026-08-07 (alpha, hostname cc-04, uname -r
6.8.0-136-generic) over the live findings channel: 1139 fresh-eyes-code posts,
496 carrying invalidates|constrains, 15 carrying requires_action_by: — so 481
actionable findings were dropped in silence. Nothing errored, because a
finding that routes nowhere is indistinguishable from a finding with no
affected work.

Until 2026-12-26 this file pinned the shape against insight-trigger-gate.py, a
script no caller ran any more (0 goals in the store, two board acks ever), so it
stayed green about a reader that did not exist. It now drives the scan itself.

Design notes:

* The tag shape comes from the EMISSION form, not from prose describing it
  (guard-2224). Prose can claim a tag the skill never emits; the emission is
  what actually ships. Since Phase 5's `publish` call, that emission is
  `fresh-eyes-code-io.py` `tags_for`, the one function every post's --tags
  comes from, so the pin calls it on an addressed and an unaddressed finding.
* `test_prefix_shape_is_dropped` is the POSITIVE CONTROL. It asserts the
  PRE-FIX tag shape is not listed. Without it this pin could pass on a scan
  that lists everything, which is the failure mode guard-2224 and guard-385
  both name: a guard that returns "clean" on a broken input proves nothing.
"""
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
IO = REPO / "core" / "scripts" / "fresh-eyes-code-io.py"
SCAN = REPO / "core" / "scripts" / "insight-trigger-scan.py"
FILE = "app/account/(authed)/agents/AgentManager.tsx"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def scan():
    return _load(SCAN, "insight_trigger_scan").scan


def _render(*, addressed):
    """The tag list Phase 5 posts for a constrains finding, from tags_for itself."""
    fec = _load(IO, "fresh_eyes_code_io")
    finding = {"finding_id": "echo-fec-pin-202608072100", "severity": "constrains",
               "file": FILE, "body": "synthetic"}
    return fec.tags_for(finding, "g-248-07", "echo" if addressed else None).split(",")


def _finding(tags, msg_id):
    return {
        "id": msg_id,
        "author": "alpha",
        "type": "finding",
        "tags": tags,
        "text": "synthetic finding body",
        "timestamp": "2026-08-07T21:00:00",
    }


def _unplaced(_goal_id):
    """What the live lookup answers for a value that names no goal."""
    return "unknown"


def test_emission_form_carries_the_route_tag():
    """The tag shape must be able to carry requires_action_by: at all."""
    tags = _render(addressed=True)
    assert "requires_action_by:echo" in tags and "insight_trigger" in tags, (
        "fresh-eyes-code Phase 5 emits no requires_action_by: slot. "
        "insight-trigger-scan skips a trigger that names no agent, so every "
        "invalidates/constrains finding this skill publishes would reach "
        "nobody (g-115-5265)."
    )


def test_addressed_shape_is_listed_for_the_named_agent(scan):
    """The documented shape, addressed to a partner, reaches that partner."""
    tags = _render(addressed=True)
    out = scan([_finding(tags, "pin-addressed-1")], "echo", _unplaced)
    assert [a["id"] for a in out["actionable"]] == ["pin-addressed-1"], (
        f"the scan dropped fresh-eyes-code's own documented tag shape: {tags}"
    )
    assert out["actionable"][0]["severity"] == "constrains"
    # A file-path affects: value names no goal, so the scan keeps the finding
    # among those it cannot place; it is never acked as stale.
    assert out["actionable"][0]["affected_unknown"] == [FILE]
    assert out["stale"] == []


def test_the_addressed_shape_reaches_no_other_agent(scan):
    out = scan([_finding(_render(addressed=True), "pin-other-1")], "zeta", _unplaced)
    assert out["actionable"] == [] and out["skipped_other_agent"] == 1


def test_prefix_shape_is_dropped(scan):
    """POSITIVE CONTROL — the pre-fix shape must still be skipped.

    If this ever fails, the scan stopped requiring requires_action_by: and the
    pin above became vacuous.
    """
    tags = _render(addressed=False)
    assert not any(t.startswith("requires_action_by:") for t in tags)
    out = scan([_finding(tags, "pin-unaddressed-1")], "echo", _unplaced)
    assert out["actionable"] == [], (
        "the unaddressed shape is listed now — the scan's requires_action_by policy "
        "changed, so test_addressed_shape_is_listed_for_the_named_agent no longer "
        "proves anything. Re-derive the contract before deleting this control."
    )
