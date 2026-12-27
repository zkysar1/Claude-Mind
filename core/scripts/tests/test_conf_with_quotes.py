"""bash reads nothing from the line WORLD_PATH=/Users/jo/My Projects/world in a local-paths.conf. With quotes around
the path it does, and then everything that takes the line apart by itself has to leave them out."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"
sys.path[:0] = [str(Path(__file__).resolve().parent), str(SCRIPTS), str(ROOT)]
from _bash_helpers import BASH  # noqa: E402


@pytest.fixture(params=["with quotes", "a path without a space, as it was written until now"])
def home(tmp_path, request):
    """An agent ann whose world is not where a script would look for it by itself."""
    quote, folder = ('"', "My Projects") if request.param == "with quotes" else ("", "projects")
    if not quote and " " in str(tmp_path):
        pytest.skip("the folder for temporary files has a space in its path")
    root = tmp_path / folder / "mind"
    (root / "core" / "scripts").mkdir(parents=True)
    ann = root / "agents" / "ann"
    ann.mkdir(parents=True)
    (ann / ".initialized").write_text("", encoding="utf-8")
    (tmp_path / folder / "known").mkdir()
    (tmp_path / folder / "known" / "aspirations.jsonl").write_text('{"id": "asp-1", "status": "active"}\n', encoding="utf-8")
    (ann / "local-paths.conf").write_text(f"WORLD_PATH={quote}{world(root)}{quote}\nMETA_PATH={quote}{world(root)}-meta{quote}\n", encoding="utf-8")
    return root


def world(home):
    return (home.parent / "known").as_posix()


def bash(home, *command):
    for name in ("_paths.sh", "_platform.sh", "agent-resume-scaffold.sh"):
        shutil.copy(SCRIPTS / name, home / "core" / "scripts" / name)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "WORLD_", "META_"))}
    return subprocess.run([BASH, *command], capture_output=True, text=True, timeout=60, cwd=str(home), env={**env, "MIND_AGENT": "ann"}).stdout


def load(name):
    spec = importlib.util.spec_from_file_location("quotes_" + name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_readers_that_all_others_go_through(home):
    import _paths
    from mind_api.src import agent_paths
    conf = home / "agents" / "ann" / "local-paths.conf"
    assert bash(home, "-c", '. core/scripts/_paths.sh; printf "%s|%s" "$WORLD_DIR" "$META_DIR"') == f"{world(home)}|{world(home)}-meta"
    for read in (_paths._parse_conf, agent_paths._parse_conf):
        assert read(conf) == {"WORLD_PATH": world(home), "META_PATH": world(home) + "-meta"}


def test_the_scripts_that_read_it_by_themselves(home, monkeypatch):
    ann = home / "agents" / "ann"
    assert load("post-recovery-edit-gate")._world_dir(ann) == Path(world(home))
    gate = load("self-drift-gate")
    monkeypatch.setattr(gate, "_resolve_agent_dir", lambda agent: ann)
    assert gate._detect_aspiration_source("asp-1", "ann") == "world"
    audit = load("learning-routing-audit")
    monkeypatch.setattr(audit, "enumerate_agent_confs", lambda: [ann / "local-paths.conf"])
    assert Path(world(home)).resolve() in audit._canonical_world_dirs()
    pack = subprocess.run([sys.executable, str(SCRIPTS / "_transplant_pack.py"), "verify", "--project-root", str(home), "--dest", str(home)],
                          capture_output=True, text=True, timeout=120)
    assert f"ann: world path reachable ({world(home)})" in pack.stdout + pack.stderr, pack.stdout + pack.stderr


def test_the_permission_rules_that_are_made_from_it(home):
    """With the quotes in it, a rule lets no agent write anywhere, and --apply puts it in the place of one that does."""
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.local.json").write_text("{}", encoding="utf-8")
    for name in ("audit-paths.sh", "permissions-add.py"):
        shutil.copy(SCRIPTS / name, home / "core" / "scripts" / name)
    rules = [rule for rule in json.loads(bash(home, "core/scripts/audit-paths.sh", "--json"))["canonical"] if "known" in rule]
    assert sorted(rule.rsplit("/", 2)[1] for rule in rules) == ["known", "known-meta"] and '"' not in "".join(rules), rules


def test_an_agent_that_moves_to_another_machine(home):
    conf = home / "agents" / "ann" / "local-paths.conf"
    said = json.loads(bash(home, "core/scripts/agent-resume-scaffold.sh", "ann"))
    assert (said["world_path"], said["meta_path"], said["wrote_conf"]) == (world(home), world(home) + "-meta", False), said
    conf.unlink()
    env = f'RUNTIME_CACHE_ROOT="{home.parent.as_posix()}/cache" bash core/scripts/agent-resume-scaffold.sh ann'
    said = json.loads(bash(home, "-c", env))
    assert said["wrote_conf"] and Path(said["world_path"]).is_dir(), said
    assert bash(home, "-c", '. core/scripts/_paths.sh; printf "%s|%s" "$WORLD_DIR" "$META_DIR"') == f"{said['world_path']}|{said['meta_path']}"
