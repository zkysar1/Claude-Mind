"""The evolution and backpressure scripts reach their Python children on a box without `py`.

They started board.py, history.py and the metric sampler as `py -3 <script>`. `py` is the
Windows launcher. On a Linux box that has none, the child never ran, each caller caught
FileNotFoundError and went on: the decisions-board note about a self, skill or rule edit was
lost behind one WARN, and a rollback did not restore its file.

These tests run the real children with a PATH that holds no launcher at all, and read the
board, the stream and the file afterwards. On Windows the system still finds an installed
`py`, so there they only show that the change works, not that the old form failed.
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
AGENT = "alpha"
WHY = "A probe edit with a reason that is long enough for a material change to be accepted by the validator."


@pytest.fixture
def stage(tmp_path):
    """A throwaway world, meta and agent, and an environment whose PATH has no interpreter."""
    root, world, meta, empty = (tmp_path / n for n in ("root", "world", "meta", "empty-path"))
    agent = root / "agents" / AGENT
    (agent / "session").mkdir(parents=True)
    (agent / "local-paths.conf").write_text(
        f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n", encoding="utf-8", newline="\n")
    for d in (world, meta, empty):
        d.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.update(PROJECT_ROOT=str(root), STORAGE_BACKEND="local", PYTHONIOENCODING="utf-8",
               MIND_WORLD=str(world), MIND_META=str(meta), MIND_AGENT=AGENT,
               MIND_EVOLUTION_NOTIFY_DRYRUN="1", PATH=str(empty))
    return world, env


def _run(env, *argv):
    return subprocess.run([sys.executable, *argv], env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=90)


def _rows(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_a_material_edit_reaches_the_decisions_board(stage):
    world, env = stage
    stream = world / "skill-evolution.jsonl"
    stream.write_text(json.dumps({
        "revision_id": "skill-1", "agent": AGENT, "status": "awaiting_completion",
        "file_kind": "skill_edit", "file_path": ".claude/skills/acme/SKILL.md",
        "change_class": "material", "section_changed": "Steps", "history_snapshot": "x.v1",
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")}) + "\n", encoding="utf-8")
    proc = _run(env, str(SCRIPTS / "evolution-complete.py"), "--revision-id", "skill-1",
                "--reasoning", WHY, "--signal-source", "user-directive",
                "--signal-evidence", '[{"type":"goal","id":"g-1-1"}]')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    row = _rows(stream)[0]
    assert (row["status"], str(row["board_post_id"])[:4]) == ("final", "msg-"), proc.stderr
    post = _rows(world / "board" / "decisions.jsonl")[0]
    assert (post["id"], post["type"]) == (row["board_post_id"], "skill-change")
    # The metric sampler ran too: the caller got its placeholder answer, not a missing file.
    assert "monitor not registered" in proc.stderr and "subprocess failed" not in proc.stderr


# A driver, because the metric sampler is a placeholder: no command line reaches a rollback.
DRIVER = '''
import importlib.util, json, sys
from pathlib import Path
from types import SimpleNamespace
repo, which, target, version = sys.argv[1:]
sys.path[:0] = [repo, repo + "/core/scripts"]
from _paths import WORLD_DIR, META_DIR
monitor = {"history_snapshot": version, "file_path": target, "monitor_kind": "rule_evolution",
           "revision_id": "rule-1", "agent": "alpha", "consecutive_below_baseline": 6}
if which == "script":
    spec = importlib.util.spec_from_file_location("bp", repo + "/core/scripts/meta-backpressure.py")
    bp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bp)
    out = bp._evolution_rollback(monitor, {}, {}, {})
else:
    from mind_api.src.meta import meta_backpressure as bp
    ctx = SimpleNamespace(headers={"x-mind-agent": "alpha"},
                          paths=SimpleNamespace(project_root=Path(repo), world=WORLD_DIR, meta=META_DIR))
    out = bp._evolution_rollback(ctx, monitor, {}, {}, {})
print(json.dumps(out))
'''


@pytest.mark.parametrize("which", ["script", "daemon"])
def test_a_rollback_restores_the_file_and_says_so_on_the_board(stage, which):
    world, env = stage
    target = world / "conventions" / "acme.md"
    target.parent.mkdir()
    target.write_text("the good text\n", encoding="utf-8")
    saved = _run(env, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; "
                 "from _fileops import save_history; "
                 "print(save_history(Path(sys.argv[2]), Path(sys.argv[3]), 'alpha', summary='before'))",
                 str(SCRIPTS), str(target), str(world))
    assert saved.returncode == 0, saved.stderr
    target.write_text("the bad text\n", encoding="utf-8")
    listed = _run(env, str(SCRIPTS / "history.py"), "list", str(target))
    version = listed.stdout.partition("[new] ")[2].split()
    assert version, listed.stdout + listed.stderr
    proc = _run(env, "-c", DRIVER, REPO.as_posix(), which, str(target), version[0])
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    assert (out["rolled_back"], out["rollback_error"]) == (True, None), out
    assert target.read_text(encoding="utf-8") == "the good text\n"
    assert _rows(world / "board" / "decisions.jsonl")[0]["id"] == out["board_post_id"], out
