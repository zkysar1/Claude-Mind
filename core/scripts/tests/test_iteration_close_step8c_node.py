"""test_iteration_close_step8c_node.py - state-update prints Step 8c's node on a deep close.

iteration-close-digest.md § STATE-UPDATE step 2 (Key Insights, Step 8c) had the model run
`category-resolve.sh --label "<goal.category>"` on every deep close, on the category that
`iteration-close.sh --phase state-update` had just read, and copy the node's file by eye into
the curator gate and the decision-rules append. do_state_update now runs that resolver itself,
after its goal lookup and before the commit tail, and prints one `NODE (Step 8c...)` line.

These tests run that block of the script in a bash harness. The resolver is a stub (or the real
one against a fixture world), so nothing touches a live store. What they pin:
  - a node answer prints the node and its file; no-node / no-category print the reason;
  - a resolver failure, a timeout, an unreadable reply or a failed goal lookup prints
    "not resolved" and the fallback call, never a node and never no-node;
  - a routine close prints nothing;
  - the block never fails the phase (the harness's next line still runs, rc 0).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from _bash_helpers import BASH  # noqa: E402

TEXT = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
_START = '    if [[ "$OUTCOME" == "deep" ]]; then\n        if [[ -z "$asp_id" ]]; then\n'
_END = '\n        fi\n    fi\n'


def _block() -> str:
    start = TEXT.index(_START)
    return TEXT[start:TEXT.index(_END, start) + len(_END)]


def _run(tmp_path, *, outcome="deep", asp_id="asp-7", category="outage-log",
         reply="", rc=0, script_dir=None, timeout_fn=False, env_extra=None):
    """Run the block inside a function under the script's own posture; return (rc, stdout)."""
    if script_dir is None:
        script_dir = tmp_path / "stub"
        script_dir.mkdir(exist_ok=True)
        (tmp_path / "reply.txt").write_text(reply, encoding="utf-8")
        (script_dir / "category-resolve.sh").write_text(
            '#!/usr/bin/env bash\necho "$*" > "%s"\ncat "%s"\nexit %d\n'
            % ((tmp_path / "argv.txt").as_posix(), (tmp_path / "reply.txt").as_posix(), rc),
            encoding="utf-8")
    harness = "\n".join([
        "set -euo pipefail",
        'SCRIPT_DIR="%s"' % Path(script_dir).as_posix(),
        'OUTCOME="%s"' % outcome,
        # stands in for `timeout` killing a resolver that hangs
        "timeout() { return 124; }" if timeout_fn else "",
        "step8c() {",
        '    local asp_id="%s" category="%s"' % (asp_id, category),
        _block(),
        "}",
        "step8c",
        'echo "after:ok"',
    ])
    env = {**os.environ, **(env_extra or {})}
    cp = subprocess.run([BASH, "-c", harness], env=env, capture_output=True, text=True,
                        encoding="utf-8", timeout=120)
    assert cp.stdout.endswith("after:ok\n"), (cp.stdout, cp.stderr)
    return cp.returncode, cp.stdout[:-len("after:ok\n")]


def test_the_block_sits_after_the_goal_lookup_and_before_the_commit_tail():
    state_update = TEXT[TEXT.index("do_state_update() {"):TEXT.index("do_learning_gate() {")]
    at = state_update.index(_START)
    assert state_update.index('read -r asp_id recurring category coherence_cat work_class') < at
    assert at < state_update.index('bash "$SCRIPT_DIR/iteration-commit.sh"')
    assert 'timeout 30 bash "$SCRIPT_DIR/category-resolve.sh" --label "$category"' in _block()


def test_a_node_answer_prints_the_node_and_its_file(tmp_path):
    reply = ('{"answer": "node", "tree_node": "network-rules", "file": "world/knowledge/tree/network-rules.md",'
             ' "node_type": "leaf", "registry": "present"}\n')
    rc, out = _run(tmp_path, reply=reply)
    assert rc == 0
    assert out == ('[iteration-close] NODE (Step 8c, category "outage-log"): node network-rules '
                   'world/knowledge/tree/network-rules.md (node_type leaf)\n')
    assert (tmp_path / "argv.txt").read_text(encoding="utf-8").strip() == "--label outage-log"


@pytest.mark.parametrize("answer", ["no-node", "no-category"])
def test_no_node_and_no_category_print_the_reason(tmp_path, answer):
    reply = '{"answer": "%s", "tree_node": null, "reason": "why not", "registry": "present"}' % answer
    rc, out = _run(tmp_path, reply=reply)
    assert rc == 0
    assert out == '[iteration-close] NODE (Step 8c, category "outage-log"): %s \u2014 why not\n' % answer


def test_an_absent_registry_is_named_in_the_reason(tmp_path):
    reply = '{"answer": "no-category", "reason": "no category has this id, label or alias", "registry": "absent"}'
    _, out = _run(tmp_path, reply=reply)
    assert out.endswith("no-category \u2014 no category has this id, label or alias; registry absent\n")


@pytest.mark.parametrize("rc_, reply, why", [
    (2, "", "rc 2"),
    (2, '{"answer": "node", "tree_node": "network-rules", "file": "x.md"}', "rc 2"),
    (0, "", "no answer in the reply"),
    (0, "not json at all", "no answer in the reply"),
    (0, '{"answer": "node"}', "no answer in the reply"),
    (0, '{"answer": "maybe"}', "no answer in the reply"),
    (0, '{"answer": "no-node"}\n{"answer": "node", "tree_node": "a"}', "no answer in the reply"),
])
def test_a_failed_or_unreadable_resolve_prints_not_resolved_and_the_fallback(tmp_path, rc_, reply, why):
    rc, out = _run(tmp_path, reply=reply, rc=rc_)
    assert rc == 0
    assert out == ('[iteration-close] NODE (Step 8c): not resolved (%s); '
                   'run category-resolve.sh --label "outage-log"\n' % why)


def test_a_timeout_prints_not_resolved(tmp_path):
    rc, out = _run(tmp_path, reply='{"answer": "node", "tree_node": "a", "file": "a.md"}', timeout_fn=True)
    assert rc == 0
    assert "not resolved (timed out after 30s)" in out and "node a" not in out


def test_a_failed_goal_lookup_never_asks_the_registry(tmp_path):
    rc, out = _run(tmp_path, asp_id="", category="uncategorized", reply='{"answer": "no-category"}')
    assert rc == 0
    assert out == ('[iteration-close] NODE (Step 8c): not resolved (goal lookup failed); '
                   'run category-resolve.sh --label "<goal.category>"\n')
    assert not (tmp_path / "argv.txt").exists()


def test_a_routine_close_prints_nothing_and_asks_nothing(tmp_path):
    rc, out = _run(tmp_path, outcome="routine", reply='{"answer": "node", "tree_node": "a", "file": "a.md"}')
    assert (rc, out) == (0, "")
    assert not (tmp_path / "argv.txt").exists()


def test_the_real_resolver_answers_from_a_fixture_world(tmp_path):
    world = tmp_path / "world"
    (world / "knowledge" / "tree").mkdir(parents=True)
    (world / "config").mkdir()
    index = {"network-rules": {"file": "world/knowledge/tree/network-rules.md", "node_type": "leaf"}}
    (world / "knowledge" / "tree" / "_tree.yaml").write_bytes(yaml.safe_dump({"nodes": index}).encode())
    rows = [{"id": "cat-00000001", "label": "outage-log", "definition": "Every outage and its cause",
             "tree_node": "network-rules"}]
    (world / "config" / "categories.yaml").write_bytes(
        yaml.safe_dump({"schema_version": 1, "categories": rows}, sort_keys=False).encode())
    env = {"MIND_WORLD": world.as_posix(), "MIND_META": (world / "meta").as_posix(), "STORAGE_BACKEND": "local"}
    _, out = _run(tmp_path, script_dir=SCRIPTS, env_extra=env)
    assert out == ('[iteration-close] NODE (Step 8c, category "outage-log"): node network-rules '
                   'world/knowledge/tree/network-rules.md (node_type leaf)\n')
    _, out = _run(tmp_path, script_dir=SCRIPTS, env_extra=env, category="nothing-like-it")
    assert out == ('[iteration-close] NODE (Step 8c, category "nothing-like-it"): no-category \u2014 '
                   'no category has this id, label or alias\n')
