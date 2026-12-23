"""Tests for tree-growth-check.py (one node's growth triggers after a tree write)."""

import importlib.util
import json
import os
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
_spec = importlib.util.spec_from_file_location("tree_growth_check", SCRIPTS / "tree-growth-check.py")
tgc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tgc)

SKILL_SITES = [
    ".claude/skills/aspirations-state-update/SKILL.md",
    ".claude/skills/reflect-tree-update/SKILL.md",
    ".claude/skills/research-topic/SKILL.md",
    ".claude/skills/aspirations-consolidate/SKILL.md",
]


class FakeTree:
    """Answers tree-read.sh / tree-update.sh calls; records every command."""

    def __init__(self, candidates=(), node=None, fail=None):
        self.candidates = list(candidates)
        self.node = node
        self.fail = fail or {}
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd)
        joined = " ".join(str(c) for c in cmd)
        for key, result in self.fail.items():
            if key in joined:
                if isinstance(result, Exception):
                    raise result
                return result
        if "--decompose-candidates" in joined:
            return 0, json.dumps([{"key": k} for k in self.candidates]), ""
        if "--node" in joined:
            return (0, json.dumps(self.node), "") if self.node is not None else (1, "", "not found")
        if "tree-update.sh" in joined:
            return 0, "{}", ""
        raise AssertionError("unexpected call " + joined)

    def wrote(self):
        return [c for c in self.calls if "tree-update.sh" in " ".join(str(x) for x in c)]


def test_split_threshold_reads_the_real_config():
    value, err = tgc.split_threshold()
    assert err is None
    import yaml
    cfg = yaml.safe_load((ROOT / "core/config/tree.yaml").read_text(encoding="utf-8"))
    assert value == int(cfg["config"]["split_threshold"])


def test_unreadable_config_uses_the_default(tmp_path):
    value, err = tgc.split_threshold(tmp_path / "missing.yaml")
    assert value == tgc.DEFAULT_SPLIT_THRESHOLD and "unreadable" in err


def test_below_threshold_is_none_and_writes_nothing():
    t = FakeTree(node={"article_count": 2})
    out = tgc.check("a.b", apply=True, run=t)
    assert out["action"] == "none" and not out["split"] and not out["set"]
    assert t.wrote() == [] and "error" not in out


def test_over_threshold_marks_ready_to_split_with_apply():
    t = FakeTree(node={"article_count": 9, "growth_state": "stable"})
    out = tgc.check("a.b", apply=True, run=t)
    assert out["action"] == "maintain" and out["split"] and out["set"]
    (cmd,) = t.wrote()
    assert [str(c) for c in cmd[-5:]] == [
        "core/scripts/tree-update.sh", "--set", "a.b", "growth_state", "ready_to_split"]


def test_over_threshold_without_apply_reports_but_writes_nothing():
    t = FakeTree(node={"article_count": 9})
    out = tgc.check("a.b", run=t)
    assert out["action"] == "maintain" and out["split"] and not out["set"]
    assert t.wrote() == []


def test_already_ready_to_split_is_not_rewritten():
    t = FakeTree(node={"article_count": 9, "growth_state": "ready_to_split"})
    out = tgc.check("a.b", apply=True, run=t)
    assert out["action"] == "maintain" and not out["set"] and t.wrote() == []


def test_decompose_candidate_wins_and_split_is_not_set():
    t = FakeTree(candidates=["x", "a.b"], node={"article_count": 9})
    out = tgc.check("a.b", apply=True, run=t)
    assert out["action"] == "maintain" and out["decompose_candidate"]
    assert not out["split"] and t.wrote() == []


def test_candidates_in_include_skipped_shape_are_read():
    t = FakeTree(node={"article_count": 0},
                 fail={"--decompose-candidates": (0, json.dumps({"candidates": [{"key": "a.b"}], "skipped": []}), "")})
    assert tgc.check("a.b", run=t)["decompose_candidate"]


def test_other_nodes_candidacy_does_not_count():
    t = FakeTree(candidates=["a.c"], node={"article_count": 1})
    out = tgc.check("a.b", run=t)
    assert out["action"] == "none" and not out["decompose_candidate"]


def test_unreadable_node_never_invents_work():
    t = FakeTree(node=None)
    out = tgc.check("a.b", apply=True, run=t)
    assert out["action"] == "none" and t.wrote() == [] and "tree-read.sh --node" in out["error"]


def test_failed_candidate_read_still_checks_split():
    t = FakeTree(node={"article_count": 9}, fail={"--decompose-candidates": (1, "", "boom")})
    out = tgc.check("a.b", apply=True, run=t)
    assert out["split"] and out["set"] and "decompose-candidates" in out["error"]


def test_failed_write_is_reported_and_not_claimed():
    t = FakeTree(node={"article_count": 9}, fail={"tree-update.sh": (1, "", "refused")})
    out = tgc.check("a.b", apply=True, run=t)
    assert out["action"] == "maintain" and not out["set"] and "tree-update.sh rc=1" in out["error"]


def test_raising_runner_fails_open():
    t = FakeTree(fail={"tree-read.sh": OSError("no bash")})
    out = tgc.check("a.b", apply=True, run=t)
    assert out["action"] == "none" and "could not run" in out["error"]


def test_main_prints_one_json_line_and_exits_zero(monkeypatch, capsys):
    monkeypatch.setattr(tgc, "check", lambda node, apply=False: (_ for _ in ()).throw(RuntimeError("x")))
    assert tgc.main(["a.b"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "none" and "check failed" in out["error"]


def test_wrapper_shape():
    sh = SCRIPTS / "tree-growth-check.sh"
    assert os.access(sh, os.X_OK)
    text = sh.read_text()
    assert 'cd "$PROJECT_ROOT"' in text
    assert 'exec python3 "$CORE_ROOT/scripts/tree-growth-check.py" "$@"' in text


def test_every_site_calls_the_script_and_no_longer_reads_tree_yaml():
    for site in SKILL_SITES:
        text = (ROOT / site).read_text(encoding="utf-8")
        assert "Bash: tree-growth-check.sh <node" in text and "--apply" in text, site
        assert 'IF action == "maintain"' in text, site
        assert "Read core/config/tree.yaml for split_threshold" not in text, site


# --- end to end: the real wrapper against the real daemon over a temp world ---

def _daemon_env(df):
    env = os.environ.copy()
    for key in ("MIND_SID", "BODY_ROLE", "BODY_WM_PATH"):
        env.pop(key, None)
    env.update(RT_DIR=str(df.runtime_dir), MIND_AGENT=df.agent, STORAGE_BACKEND="local",
               MIND_WORLD=str(df.world), MIND_META=str(df.project_root / "meta"))
    return env


def test_end_to_end_marks_only_the_node_over_threshold(tmp_path):
    import subprocess
    import sys
    import yaml
    sys.path.insert(0, str(SCRIPTS / "tests"))
    from _bash_helpers import BASH
    from _daemon_fixture import DaemonFixture

    world = tmp_path / "world"
    world.mkdir()
    tree = world / "knowledge" / "tree"
    tree.mkdir(parents=True)
    idx = tree / "_tree.yaml"
    leaf = "    parent: root\n    depth: 1\n    children: []\n    child_count: 0\n    growth_state: stable\n"
    idx.write_text(
        "last_updated: '2026-12-18'\ntree_growth_log: []\nnodes:\n"
        "  root:\n    file: null\n    depth: 0\n    parent: null\n    children: [busy, quiet]\n"
        "    child_count: 2\n    summary: root\n"
        "  busy:\n    file: busy.md\n    summary: busy\n    article_count: 9\n" + leaf +
        "  quiet:\n    file: quiet.md\n    summary: quiet\n    article_count: 1\n" + leaf,
        encoding="utf-8")
    with DaemonFixture(world) as df:
        def run(*args):
            p = subprocess.run([BASH, str(SCRIPTS / "tree-growth-check.sh"), *args],
                               capture_output=True, text=True, cwd=str(ROOT),
                               env=_daemon_env(df), timeout=120, stdin=subprocess.DEVNULL)
            assert p.returncode == 0, p.stderr
            return json.loads(p.stdout.strip().splitlines()[-1])

        dry = run("busy")
        assert dry["action"] == "maintain" and dry["split"] and not dry["set"], dry
        assert "error" not in dry, dry
        assert yaml.safe_load(idx.read_text())["nodes"]["busy"]["growth_state"] == "stable"

        quiet = run("quiet", "--apply")
        assert quiet["action"] == "none" and quiet["article_count"] == 1 and "error" not in quiet

        busy = run("busy", "--apply")
        assert busy["set"] and busy["article_count"] == 9, busy
        nodes = yaml.safe_load(idx.read_text())["nodes"]
        assert nodes["busy"]["growth_state"] == "ready_to_split"
        assert nodes["quiet"]["growth_state"] == "stable"

        again = run("busy", "--apply")
        assert again["action"] == "maintain" and not again["set"], again
