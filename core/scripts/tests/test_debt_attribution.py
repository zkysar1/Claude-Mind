"""Knowledge-debt auto-resolve needs an update that traces to the debt ().

The old sweep rule resolved a keyed debt whenever the target node was dated on or
after the debt, so any unrelated edit discarded it. The predicate in
debt-attribution.py is the replacement; the drift test keeps the three sweep
texts pointing at it.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from _bash_helpers import BASH

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "core" / "scripts"
PY = SCRIPTS / "debt-attribution.py"

_spec = importlib.util.spec_from_file_location("debt_attribution", PY)
da = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(da)

NODE_KEY = "widget-service-retry-policy"
BODY = """# Widget Service Retry Policy

The widget service retries a failed request.
"""


def _node(updated="2026-03-10", trigger_type="tree_growth",
          source="g-200-1: added the cache warm-up section", body=BODY):
    return (
        "---\n"
        "title: Widget Service Retry Policy\n"
        "last_updated: '%s'\n"
        "last_update_trigger:\n"
        "  type: %s\n"
        "  source: %s\n"
        "  session: 1\n"
        "---\n\n%s" % (updated, trigger_type, json.dumps(source), body))


def _debt(**overrides):
    debt = {"node_key": NODE_KEY, "priority": "MEDIUM", "source_goal": "g-100-5",
            "reason": "retry ceiling for failed widget requests is not documented",
            "created": "2026-03-08"}
    debt.update(overrides)
    return debt


def _judge(debt=None, node=None, terms=()):
    return da.judge(debt or _debt(), node or _node(), NODE_KEY, terms)


def test_unrelated_edit_after_the_debt_does_not_resolve():
    verdict = _judge()
    assert verdict["resolve"] is False
    assert verdict["debt_date"] == "2026-03-08"
    assert verdict["node_last_updated"] == "2026-03-10"


def test_debt_reconciliation_edit_resolves():
    node = _node(trigger_type="debt-reconciliation", source="g-300-2: paid the retry note")
    assert _judge(node=node)["resolve"] is True


def test_same_day_peer_edit_does_not_resolve():
    node = _node(updated="2026-03-08", source="g-400-9: peer added an unrelated table")
    assert _judge(node=node)["resolve"] is False


def test_older_node_never_resolves_even_after_a_reconciliation():
    node = _node(updated="2026-03-07", trigger_type="debt-reconciliation")
    assert _judge(node=node)["resolve"] is False


def test_filer_named_in_the_source_is_not_payment():
    node = _node(source="g-100-5: unrelated follow-up on the cache")
    assert _judge(node=node)["resolve"] is False


def test_routed_goal_named_in_the_source_resolves():
    node = _node(source="g-300-2: wrote the retry ceiling")
    assert _judge(_debt(routed_goal="g-300-2"), node)["resolve"] is True


def test_routed_goal_is_not_matched_inside_a_longer_goal_id():
    node = _node(source="g-300-21: a different unit")
    assert _judge(_debt(routed_goal="g-300-2"), node)["resolve"] is False


def test_source_repeating_the_reason_resolves():
    node = _node(source="Retry ceiling for failed widget  requests is not documented: added")
    assert _judge(node=node)["resolve"] is True


def test_term_in_the_body_resolves():
    node = _node(body=BODY + "\nAfter 5 attempts the backoff ceiling is reached.\n")
    assert _judge(node=node, terms=["Backoff Ceiling"])["resolve"] is True


def test_term_only_in_front_matter_does_not_resolve():
    node = _node(source="g-200-1: backoff ceiling work is for another node")
    assert _judge(node=node, terms=["backoff ceiling"])["resolve"] is False


@pytest.mark.parametrize("term", ["widget", "retry-policy", "Widget Service", "re"])
def test_term_that_only_names_the_node_or_is_too_short_is_ignored(term):
    verdict = _judge(terms=[term])
    assert verdict["resolve"] is False
    assert "ignored term" in verdict["why"]


@pytest.mark.parametrize("updated,expected", [("2026-03-08", True), ("2026-03-07", False)])
def test_stale_high_retrieval_keeps_the_date_test(updated, expected):
    debt = _debt(reason="stale-high-retrieval")
    assert _judge(debt, _node(updated=updated))["resolve"] is expected


def test_item_ts_dates_a_debt_without_created():
    debt = _debt(created=None, _item_ts="2026-03-11T09:00:00", reason="stale-high-retrieval")
    verdict = _judge(debt, _node(updated="2026-03-10"))
    assert (verdict["resolve"], verdict["debt_date"]) == (False, "2026-03-11")


@pytest.mark.parametrize("debt,node", [
    (_debt(created=None, reason="stale-high-retrieval"), _node()),
    (_debt(node_key=None, reason="stale-high-retrieval"), _node()),
    (_debt(reason="stale-high-retrieval"), _node(updated="PENDING")),
    (_debt(reason="stale-high-retrieval"), "# no front matter\n"),
])
def test_missing_date_or_key_never_resolves(debt, node):
    assert _judge(debt, node)["resolve"] is False


def test_string_trigger_is_read_as_the_source():
    node = ("---\nlast_updated: 2026-03-10\n"
            "last_update_trigger: g-300-2 wrote the ceiling\n---\n" + BODY)
    assert _judge(_debt(routed_goal="g-300-2"), node)["resolve"] is True


def _run(argv, stdin):
    env = dict(os.environ, PYTHONUTF8="1")
    return subprocess.run(argv, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=str(REPO), timeout=60)


def test_wrapper_judges_a_node_file(tmp_path):
    node = tmp_path / (NODE_KEY + ".md")
    node.write_text(_node(trigger_type="debt-reconciliation"), encoding="utf-8")
    result = _run([BASH, (SCRIPTS / "debt-attribution.sh").as_posix(),
                   "--node-file", node.as_posix()], json.dumps(_debt()))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["resolve"] is True


@pytest.mark.parametrize("stdin,node_name", [
    ("not json", "node.md"),
    ('["a list"]', "node.md"),
    (json.dumps(_debt()), "missing.md"),
])
def test_cli_exits_2_without_a_verdict(tmp_path, stdin, node_name):
    (tmp_path / "node.md").write_text(_node(), encoding="utf-8")
    result = _run([sys.executable, str(PY), "--node-file", str(tmp_path / node_name)], stdin)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "cannot judge" in result.stderr


def test_sweep_texts_use_the_predicate_and_drop_the_date_only_rule():
    digest = (REPO / "core" / "config" / "encoding-protocol-digest.md").read_text(encoding="utf-8")
    consolidate = (REPO / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md").read_text(encoding="utf-8")
    # encode-session's Lane 1.6 moved to its maintenance lanes file (LLM-reduction item 63).
    encode = (REPO / "core" / "config" / "encode-session-lanes" / "maintenance.md").read_text(encoding="utf-8")
    step1 = digest[digest.index("1. AUTO-RESOLVE"):digest.index("2. NULL-KEY LANE")]
    assert "debt-attribution.sh" in step1 and "debt-reconciliation" in step1
    assert "IF node was updated AFTER debt was created" not in consolidate
    assert "auto-resolve on node update (date-only" not in encode
    for text in (consolidate, encode):
        assert "Section E" in text and "attribut" in text
