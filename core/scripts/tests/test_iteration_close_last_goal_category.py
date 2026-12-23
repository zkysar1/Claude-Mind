"""test_iteration_close_last_goal_category.py - iteration-close writes last_goal_category.

goal-selector.py criterion 11 (context_coherence, weight 1.0) gives +2.0 when a
candidate's category equals the working-memory slot last_goal_category. The only
writer was aspirations-state-update Step 3, which the loop's normal path does not
run (it runs iteration-close.sh --phase state-update), so the slot stayed "" and
the criterion scored 0 on every close.

do_state_update's aspiration lookup now also returns the category the selector
scores on (_resolve_category: the goal field, else the first aspiration tag, else
"uncategorized"), and the step writes it beside aspiration_touched_last. These
tests run the lookup's embedded python against fixture stores (nothing touches a
live agent) and pin the write.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS / "iteration-close.sh"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

TEXT = SCRIPT.read_text(encoding="utf-8")
_ANCHOR = 'lookup="$(COMPACT="$compact_file"'
_OPEN = "python3 -c '"
_CLOSE = "' || { echo \"[iteration-close] WARN: aspiration lookup for"


def _probe_source() -> str:
    start = TEXT.index(_OPEN, TEXT.index(_ANCHOR)) + len(_OPEN)
    return TEXT[start:TEXT.index(_CLOSE, start)]


def _run_probe(tmp_path, asps, *, tier="compact", gid="g-1-01", src="world"):
    path = tmp_path / ("compact.json" if tier == "compact" else "asp.jsonl")
    if tier == "compact":
        path.write_text(json.dumps(asps), encoding="utf-8")
    else:
        path.write_text("\n".join(json.dumps(a) for a in asps) + "\n", encoding="utf-8")
    env = {**os.environ, "GID": gid, "SRC": src, "CORE_SCRIPTS": str(SCRIPTS),
           "COMPACT": str(path) if tier == "compact" else "",
           "WORLD_J": str(path) if tier == "jsonl" else "", "AGENT_J": ""}
    cp = subprocess.run([sys.executable, "-c", _probe_source()], env=env,
                        capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0, cp.stderr
    return cp.stdout.rstrip("\n").split("\t")


def _asp(goal, tags=None):
    return {"id": "asp-7", "tags": tags if tags is not None else ["research"], "goals": [goal]}


@pytest.mark.parametrize("tier", ["compact", "jsonl"])
def test_goal_category_wins(tmp_path, tier):
    fields = _run_probe(tmp_path, [_asp({"id": "g-1-01", "category": "infra-health"})], tier=tier)
    assert fields[:4] == ["asp-7", "false", "infra-health", "infra-health"]
    assert len(fields) == 5


@pytest.mark.parametrize("tier", ["compact", "jsonl"])
def test_no_goal_category_falls_back_to_first_tag_like_the_selector(tmp_path, tier):
    # cat (field 3) stays as later steps used it; only the coherence field takes the tag.
    fields = _run_probe(tmp_path, [_asp({"id": "g-1-01"}, tags=["research", "x"])], tier=tier)
    assert fields[2:4] == ["uncategorized", "research"]
    fields = _run_probe(tmp_path, [_asp({"id": "g-1-01", "category": "uncategorized"}, tags="solo")], tier=tier)
    assert fields[2:4] == ["uncategorized", "solo"]


def test_no_category_and_no_tags_is_uncategorized(tmp_path):
    fields = _run_probe(tmp_path, [_asp({"id": "g-1-01"}, tags=[])])
    assert fields[2:4] == ["uncategorized", "uncategorized"]


def test_the_probe_matches_goal_selector_resolve_category(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("goal_selector", SCRIPTS / "goal-selector.py")
    gs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gs)
    cases = [({"id": "g-1-01", "category": "a"}, ["t"]), ({"id": "g-1-01"}, ["t", "u"]),
             ({"id": "g-1-01", "category": "uncategorized"}, []), ({"id": "g-1-01", "category": ""}, ["t"])]
    for goal, tags in cases:
        asp = _asp(goal, tags)
        assert _run_probe(tmp_path, [asp])[3] == gs._resolve_category(goal, asp), goal


def test_a_miss_is_five_empty_fields(tmp_path):
    assert _run_probe(tmp_path, [_asp({"id": "g-9-99", "category": "a"})]) == ["", "", "", "", ""]


def test_state_update_writes_the_slot_and_skips_uncategorized():
    i = TEXT.index("wm-set.sh\" aspiration_touched_last")
    block = TEXT[i:i + 900]
    assert 'read -r asp_id recurring category coherence_cat work_class' in TEXT
    assert '"$coherence_cat" != "uncategorized"' in block
    assert 'wm-set.sh" last_goal_category' in block
    # Both fallbacks keep five fields, so a miss never shifts work_class into a middle slot.
    assert TEXT.count("echo $'\\t\\t\\t\\t'") == 1 and 'print("\\t\\t\\t\\t")' in TEXT
