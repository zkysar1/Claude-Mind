"""tree-sync-check.sh hands Layer A's refusals to the model (, outcome 3).

Layer A (tree-front-matter-sync.py) REFUSES without mutating when a node's
last_update_trigger is a scalar or its front matter is malformed, and says so on
stderr. The wrapper sent stderr to /dev/null, and an exit-0 hook's stderr never
reaches the model (guard-1680, guard-6752), so on a production tree the refusal
was silent for weeks: every body edit to such a node left its last_updated and
the _tree.yaml index stale, and nothing said so at the edit.

Four families, each against the REAL wrapper running the REAL Layer A over a
sandbox world, never a re-implementation:

  A. REFUSALS REACH THE MODEL -- both refusal shapes put exactly one PostToolUse
     additionalContext payload on stdout that names the refused path. The node
     and the index are left byte-identical (the refusal is before any mutation).
  B. A HEALTHY SYNC STAYS QUIET -- no stdout at all. The control: Layer A really
     did print its "last_updated->" confirmation, so the silence is the filter
     dropping a real line and not Layer A printing nothing (guard-1587).
  C. AN UNRECOGNISED MESSAGE IS SURFACED -- the filter names the healthy shape,
     not the failures, so a Layer A crash (a traceback, which matches nothing)
     reaches the model too.
  D. THE HOOK STILL NEVER BLOCKS -- rc 0 on every path (guard-141).

Whether Claude Code DELIVERS the payload cannot be tested here. It is measured
by a live probe and recorded on g-115-7867.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
LAYER_A = SCRIPTS / "tree-front-matter-sync.py"
SYNC_SH = SCRIPTS / "tree-sync-check.sh"

SID = "11111111-2222-3333-4444-555555555555"
NODE_REL = "knowledge/tree/system/demo-node.md"
VIRTUAL = "world/" + NODE_REL
STALE = "2020-01-01"

HEALTHY = """---
topic: demo
last_updated: '2020-01-01'
last_update_trigger:
  type: knowledge_reconciliation
  session: 00000000-old-session
---

# Demo Node
original content
"""
SCALAR_TRIGGER = """---
topic: demo
last_updated: '2020-01-01'
last_update_trigger: knowledge_reconciliation
---

# Demo Node
original content
"""
MALFORMED = """---
topic: [unclosed
last_updated: '2020-01-01'
---

# Demo Node
original content
"""


def _world(tmp_path, node_bytes):
    """A sandbox world with one registered node; returns (node, tree_yaml, env)."""
    world = tmp_path / "world"
    (world / "knowledge" / "tree" / "system").mkdir(parents=True)
    (tmp_path / "meta").mkdir()
    (tmp_path / "agent" / "session").mkdir(parents=True)
    tree_yaml = world / "knowledge" / "tree" / "_tree.yaml"
    tree_yaml.write_text(
        "last_updated: '%s'\nnodes:\n  demo-node:\n    file: %s\n"
        "    last_updated: '%s'\n" % (STALE, VIRTUAL, STALE), encoding="utf-8")
    node = world / NODE_REL
    node.write_bytes(node_bytes)
    env = dict(os.environ)
    env.update(MIND_WORLD=str(world), MIND_META=str(tmp_path / "meta"),
               MIND_AGENT_DIR=str(tmp_path / "agent"),
               STORAGE_BACKEND="local")          # guard-955: never the real store
    env.pop("MIND_AGENT", None)
    env.pop("MIND_SID", None)
    return node, tree_yaml, env


def _hook(node, env):
    """The real wrapper, fed the hook JSON Claude Code sends on stdin."""
    payload = json.dumps({"session_id": SID, "tool_name": "Edit",
                          "tool_input": {"file_path": str(node)}})
    r = subprocess.run([BASH, str(SYNC_SH)], input=payload, capture_output=True,
                       encoding="utf-8", errors="replace", env=env, timeout=120)
    assert r.returncode == 0, r.stderr               # advisory: never blocks
    return r.stdout.strip()


def _context(out):
    """additionalContext of the ONE PostToolUse payload on stdout, else None."""
    if not out:
        return None
    assert len(out.splitlines()) == 1, "stdout must be ONE payload: %r" % out
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "PostToolUse"
    assert "permissionDecision" not in spec          # not a PreToolUse decision
    return spec["additionalContext"]


def _quiet_apart_from_resolver_notice(out):
    """What the hook told the model, minus the [_paths] resolver notice.

    The sandbox session has no binding, so the hook hands Layer A an empty MIND_AGENT, and
    _paths.py prints "MIND_AGENT unset, falling through to first agent" on a box with two or
    more agents/*/local-paths.conf (g-115-13268). The hook surfaces every line it does not
    recognise, by design, so on such a box the notice rides in additionalContext. Whether it
    appears is a fact about the box and not about the sync, so only the resolver's own prefix
    is dropped here: any other line still counts.
    """
    ctx = _context(out)
    if ctx is None:
        return ""
    return "\n".join(ln for ln in ctx.splitlines() if not ln.startswith("[_paths] WARN:"))


# --------------------------------------------- A. refusals reach the model


def _assert_refused(tmp_path, text, reason):
    node, tree_yaml, env = _world(tmp_path, text.encode("utf-8"))
    node_before, index_before = node.read_bytes(), tree_yaml.read_bytes()
    ctx = _context(_hook(node, env))
    assert ctx is not None, "a REFUSED sync reached nobody -- the silent defect"
    assert "REFUSED" in ctx and VIRTUAL in ctx and reason in ctx, ctx
    # The refusal is before any mutation, so the sandbox is byte-identical.
    assert node.read_bytes() == node_before
    assert tree_yaml.read_bytes() == index_before


def test_scalar_trigger_refusal_reaches_the_model(tmp_path):
    _assert_refused(tmp_path, SCALAR_TRIGGER, "last_update_trigger")


def test_malformed_front_matter_refusal_reaches_the_model(tmp_path):
    _assert_refused(tmp_path, MALFORMED, "malformed")


# ------------------------------------------------ B. a healthy sync is quiet


def test_healthy_sync_stays_quiet(tmp_path):
    # The control, in a sandbox of its own: Layer A prints a confirmation on
    # stderr for this very node. Without it, "no stdout" would prove only that
    # Layer A said nothing.
    c_node, _, c_env = _world(tmp_path / "control", HEALTHY.encode("utf-8"))
    control = subprocess.run(
        [sys.executable, str(LAYER_A), "--file", str(c_node),
         "--virtual-path", VIRTUAL],
        capture_output=True, encoding="utf-8", errors="replace",
        env=dict(c_env, MIND_SID=SID, MIND_AGENT=""), timeout=60)
    assert control.returncode == 0, control.stderr
    assert "last_updated" + chr(0x2192) in control.stderr, control.stderr

    node, tree_yaml, env = _world(tmp_path / "run", HEALTHY.encode("utf-8"))
    out = _hook(node, env)
    assert _quiet_apart_from_resolver_notice(out) == "", \
        "a routine confirmation reached the model: %s" % out
    # Layer A really ran inside the wrapper: the node and the index both moved.
    assert STALE not in node.read_text(encoding="utf-8")
    assert STALE not in tree_yaml.read_text(encoding="utf-8")


# ----------------------------------- C. an unrecognised message is surfaced


def test_layer_a_crash_traceback_is_surfaced(tmp_path):
    """Invalid UTF-8 makes Layer A raise UnicodeDecodeError, which its
    `except OSError` does not catch: a traceback on stderr, exit 1. It matches
    no healthy shape, so it must reach the model."""
    node, _, env = _world(tmp_path, b"---\ntopic: demo\n---\n\nbad \xff\xfe bytes\n")
    ctx = _context(_hook(node, env))
    assert ctx is not None, "a crashed Layer A reached nobody"
    assert "UnicodeDecodeError" in ctx, ctx
