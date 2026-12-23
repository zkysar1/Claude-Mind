"""The orchestrator's loop top no longer reads the aspirations compact (LLM-reduction item 353).

`/aspirations loop` opened every iteration with
`Bash: load-aspirations-compact.sh → IF path returned: Read it`. The summary it
prints is budgeted at 0.75 of the 262,144 B Read cap and its path comes back
whenever aspirations.jsonl changed, while no later step of the loop used it. The
line was deleted, not swapped for a quiet refresh, because the full compact is
already rebuilt early in every iteration: iteration-open.sh runs the medium
battery, whose precheck-eval lane refreshes the compact through the loader when it
is stale (pinned by test_precheck_compact_staleness.py), and medium lanes are
never dropped. These tests pin that premise, so a change that makes the refresh
droppable fails here instead of leaving iteration-close.sh's lookup on an old
compact.

The same change fixed a print-nothing assignment: the `cross_agent_owner=$(...)`
line in aspirations-execute and in its cross-agent branch printed nothing, so the
model could not see the value it was told to branch on.

Static reads of the repo only: no subprocess, no daemon, no agent state.
"""

import importlib.util
import re
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(stem, filename):
    spec = importlib.util.spec_from_file_location(stem, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _loop_block():
    text = (REPO / ".claude" / "skills" / "aspirations" / "SKILL.md").read_text(encoding="utf-8")
    start = text.index("## `loop`")
    return text[start:text.index("\n## ", start + 1)]


def test_the_loop_block_does_not_read_the_compact():
    block = _loop_block()
    assert "load-aspirations-compact" not in block, (
        "the loop top reads the aspirations compact again; nothing in the loop "
        "uses it, and iteration-open's precheck-eval lane already refreshes it"
    )
    # Positive control: the block was found, and its entry-gate call is still there
    # (its old first line, the per-iteration meta read, moved into loop-state-restore).
    assert "bash core/scripts/loop-entry-gates.sh" in block


def test_iteration_open_runs_the_medium_battery_with_precheck_eval():
    io_mod = _load("iteration_open_item353", "iteration-open.py")
    stages = [s for s in io_mod.STAGES if "precheck-eval" in s.get("covers", ())]
    assert [s["script"] for s in stages] == ["precheck-medium-battery.sh"]

    mb = _load("precheck_medium_battery_item353", "precheck-medium-battery.py")
    lanes = [lane for lane in mb.LANES if lane["name"] == "precheck-eval"]
    assert len(lanes) == 1
    # run-all is the call that refreshes the compact before reading it.
    assert lanes[0]["script"] == "precheck-eval.sh"
    assert lanes[0]["extra_args"] == ("run-all",)


def _sweep_tier(sweep):
    text = (SCRIPTS / "aspirations-precheck-budget-meter.sh").read_text(encoding="utf-8")
    body = text[text.index("sweep_tier() {"):]
    body = body[:body.index("\n}\n")]
    for names, tier in re.findall(r"^\s+([a-z0-9|-]+)\)\n\s+echo \"([a-z-]+)\" ;;", body, re.M):
        if sweep in names.split("|"):
            return tier
    return None


def test_the_precheck_eval_lane_is_never_dropped():
    tier = _sweep_tier("precheck-eval")
    assert tier == "medium"
    # Positive control: the parser reads the other arms too.
    assert _sweep_tier("tree-debt-gate") == "always-run"
    assert _sweep_tier("fresh-eyes-cadence") == "deferrable"

    cfg = yaml.safe_load((REPO / "core" / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
    rules = cfg["precheck"]["zone_drop_rules"]
    assert rules, "zone_drop_rules missing: the drop path moved, re-check this premise"
    droppable = {t for tiers in rules.values() for t in (tiers or [])}
    assert tier not in droppable, (
        f"a zone now drops the {tier} tier, so precheck-eval can skip its compact "
        "refresh; restore a quiet refresh at the loop top or keep medium undroppable"
    )


def test_the_cross_agent_owner_read_prints_its_value():
    # LLM-reduction item 435: the typed json.load pipeline became
    # `loop-state-save.sh read --field cross_agent_owner`, which prints
    # `cross_agent_owner=<value>` itself (test_loop_state_save_read_field.py).
    files = [
        REPO / ".claude" / "skills" / "aspirations-execute" / "SKILL.md",
        REPO / "core" / "config" / "execute-branches" / "cross-agent.md",
    ]
    lines = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        found = [ln for ln in text.splitlines() if "cross_agent_owner" in ln
                 and ln.startswith("Bash:")]
        assert len(found) == 1, f"{f.name}: expected one cross_agent_owner read, got {len(found)}"
        assert found[0] == "Bash: bash core/scripts/loop-state-save.sh read --field cross_agent_owner", (
            f"{f.name}: the owner is not read with read --field, so the model may not see it"
        )
        assert "json.load(sys.stdin)" not in text, f"{f.name}: the hand-typed parse is back"
        lines.append(found[0])
    assert lines[0] == lines[1], "the skill and its cross-agent branch read the owner differently"
