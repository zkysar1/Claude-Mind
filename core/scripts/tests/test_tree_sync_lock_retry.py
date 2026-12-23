"""The tree index bump survives a busy index lock ().

The PostToolUse hook made ONE attempt at _tree.yaml and gave up, leaving the node's
front matter and the index disagreeing until someone re-ran it by hand (rb-100807,
rb-101526). It now retries, and notes a bump that loses every attempt so the next
one applies it. Runs the real Layer A over a sandbox world with STORAGE_BACKEND=local.
"""
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

LAYER_A = Path(__file__).resolve().parent.parent / "tree-front-matter-sync.py"
STALE = "2020-01-01"
NODE = "---\ntopic: demo\nlast_updated: '2020-01-01'\n---\n\n# Demo\n"


def _world(tmp_path):
    world = tmp_path / "world"
    tree = world / "knowledge" / "tree"
    (tree / "system").mkdir(parents=True)
    (tmp_path / "meta").mkdir()
    rows = []
    for name in ("first", "second"):
        (tree / "system" / f"{name}.md").write_text(NODE, encoding="utf-8")
        rows.append(f"  {name}:\n    file: world/knowledge/tree/system/{name}.md\n"
                    f"    last_updated: '{STALE}'\n")
    (tree / "_tree.yaml").write_text(
        f"last_updated: '{STALE}'\nnodes:\n" + "".join(rows), encoding="utf-8")
    env = dict(os.environ)
    env.update(MIND_WORLD=str(world), MIND_META=str(tmp_path / "meta"),
               TREE_SYNC_PENDING_DIR=str(tmp_path / "pending"),
               STORAGE_BACKEND="local")          # guard-955: never the real store
    env.pop("MIND_AGENT", None)
    env.pop("MIND_SID", None)
    return world, env


def _start(world, env, name):
    return subprocess.Popen(
        [sys.executable, str(LAYER_A),
         "--file", str(world / "knowledge" / "tree" / "system" / f"{name}.md"),
         "--virtual-path", f"world/knowledge/tree/system/{name}.md"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        encoding="utf-8", errors="replace")


def _rows(world):
    import yaml
    data = yaml.safe_load((world / "knowledge" / "tree" / "_tree.yaml").read_text(encoding="utf-8"))
    return {k: str(v["last_updated"]) for k, v in data["nodes"].items()}


def _hold(world):
    lock = world / "knowledge" / "tree" / "_tree.lock"
    lock.write_text("held by the test", encoding="utf-8")
    return lock


def test_retry_succeeds_once_the_lock_frees(tmp_path):
    world, env = _world(tmp_path)
    lock = _hold(world)
    proc = _start(world, env, "first")
    seen = []
    for line in proc.stderr:
        seen.append(line)
        if "index lock busy" in line:       # the first attempt has lost
            lock.unlink()
            break
    _, rest = proc.communicate(timeout=90)
    assert proc.returncode == 0
    assert _rows(world)["first"] == date.today().isoformat(), "".join(seen) + rest
    node = (world / "knowledge" / "tree" / "system" / "first.md").read_text(encoding="utf-8")
    assert f"last_updated: '{date.today().isoformat()}'" in node or \
        f"last_updated: {date.today().isoformat()}" in node, node
    assert not (tmp_path / "pending").exists()


def test_held_lock_is_noted_and_the_next_bump_applies_it(tmp_path):
    world, env = _world(tmp_path)
    lock = _hold(world)
    proc = _start(world, env, "first")
    _, err = proc.communicate(timeout=90)
    assert proc.returncode == 0, err
    assert "failed after 3 attempts" in err and "noted as pending" in err, err
    assert _rows(world)["first"] == STALE
    assert (tmp_path / "pending" / "first").read_text(encoding="utf-8") == date.today().isoformat()

    lock.unlink()
    proc = _start(world, env, "second")
    _, err = proc.communicate(timeout=90)
    assert proc.returncode == 0, err
    today = date.today().isoformat()
    assert _rows(world) == {"first": today, "second": today}, err
    assert not (tmp_path / "pending" / "first").exists()
