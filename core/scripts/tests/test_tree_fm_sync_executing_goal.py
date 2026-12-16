"""Layer A fills a tree node's trigger.source from the goal the EDITING session runs.

tree-front-matter-sync.py fills last_update_trigger.source when the node has none.
It read the agent-keyed team-state in_flight row for that, and only the reducer
(the agent's loop session) writes that row. So an edit from an assistant session,
an observer, or a worker Body of the same agent was stamped with the LOOP's goal:
well-formed, and wrong. The same defect in reasoning-bank stamps was fixed by
g-378-18813; both now use _executing_goal.py (g-306-544): a Body gets its own
in_flight_bodies.<sid> goal, the reducer gets the agent-keyed goal, and any other
session gets nothing, so the field stays unset.

Each case runs the real script the way tree-sync-check.sh runs it (MIND_SID and
MIND_AGENT in the environment) on a throwaway world and agent dir.
"""
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "tree-front-matter-sync.py"

AGENT = "attrprobe"
LOOP_GOAL = "g-901-01"
BODY_GOAL = "g-902-02"
REDUCER_SID = "aaaaaaaa-0000-0000-0000-000000000001"
BODY_SID = "bbbbbbbb-0000-0000-0000-000000000002"
OTHER_SID = "cccccccc-0000-0000-0000-000000000003"
NODE_REL = "knowledge/tree/system/attr-node.md"
VIRTUAL = "world/" + NODE_REL

NODE = """---
topic: demo
last_updated: '2020-01-01'
last_update_trigger:
  type: knowledge_reconciliation
  session: 00000000-old-session
---

# Demo Node
body
"""


def _world(tmp_path, reducer_sid=REDUCER_SID, bodies=None):
    """World with the agent's row (the loop's in_flight goal, plus any Body rows)
    and an agent dir whose session/running-session-id names the reducer."""
    world = tmp_path / "world"
    (world / "knowledge" / "tree" / "system").mkdir(parents=True)
    (world / "knowledge" / "tree" / "_tree.yaml").write_text(
        "nodes:\n  attr-node:\n    file: %s\n    last_updated: '2020-01-01'\n"
        % VIRTUAL, encoding="utf-8")
    row = "in_flight:\n  goal_id: %s\n" % LOOP_GOAL
    if bodies:
        row += "in_flight_bodies:\n" + "".join(
            "  %s:\n    goal_id: %s\n" % (sid, goal) for sid, goal in bodies.items())
    rows = world / "team-state" / "agents"
    rows.mkdir(parents=True)
    (rows / (AGENT + ".yaml")).write_text(row, encoding="utf-8")
    state = tmp_path / "agent" / "session"
    state.mkdir(parents=True)
    if reducer_sid is not None:
        (state / "running-session-id").write_text(reducer_sid + "\n", encoding="utf-8")
    (tmp_path / "meta").mkdir()
    node = world / NODE_REL
    node.write_text(NODE, encoding="utf-8")
    return world, node


def _sync(tmp_path, world, node, sid):
    env = dict(os.environ)
    env.update(MIND_WORLD=str(world), MIND_META=str(tmp_path / "meta"),
               MIND_AGENT_DIR=str(tmp_path / "agent"), STORAGE_BACKEND="local",
               MIND_AGENT=AGENT, MIND_SID=sid)
    r = subprocess.run([sys.executable, str(SCRIPT), "--file", str(node),
                        "--virtual-path", VIRTUAL],
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    return node.read_text(encoding="utf-8")


def _front_matter(text):
    return text.split("\n---", 1)[0]


def test_reducer_edit_takes_the_loop_goal(tmp_path):
    """Positive control: the row is read, and the loop's own edit keeps its goal."""
    world, node = _world(tmp_path)
    fm = _front_matter(_sync(tmp_path, world, node, REDUCER_SID))
    assert "source: %s" % LOOP_GOAL in fm
    assert "session: %s" % REDUCER_SID in fm


def test_body_edit_takes_its_own_goal_not_the_loops(tmp_path):
    world, node = _world(tmp_path, bodies={BODY_SID: BODY_GOAL})
    fm = _front_matter(_sync(tmp_path, world, node, BODY_SID))
    assert "source: %s" % BODY_GOAL in fm
    assert LOOP_GOAL not in fm


def test_assistant_edit_gets_no_source(tmp_path):
    """The defect: a session that is neither the reducer nor a Body was stamped
    with the loop's goal. The other Layer A writes must still happen."""
    world, node = _world(tmp_path, bodies={BODY_SID: BODY_GOAL})
    fm = _front_matter(_sync(tmp_path, world, node, OTHER_SID))
    assert "source:" not in fm
    assert "session: %s" % OTHER_SID in fm
    assert "last_updated: '2020-01-01'" not in fm


def test_box_without_a_reducer_gives_no_source(tmp_path):
    """A box with no running-session-id (every worker box) has no reducer, so the
    agent-keyed goal is nobody's here."""
    world, node = _world(tmp_path, reducer_sid=None)
    fm = _front_matter(_sync(tmp_path, world, node, OTHER_SID))
    assert "source:" not in fm


def test_edit_with_no_session_id_gives_no_source(tmp_path):
    """No session id in the hook payload: the writer cannot be told from the loop."""
    world, node = _world(tmp_path)
    fm = _front_matter(_sync(tmp_path, world, node, ""))
    assert "source:" not in fm
