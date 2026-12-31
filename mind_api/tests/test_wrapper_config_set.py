"""config-set.sh end to end: wrapper -> daemon -> file -> config-get.sh.

core/scripts/tests/test_config_set.py covers the rules; this one shows that the
shell command, the HTTP route and a separate reader process agree on one meta dir.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run(project_root, name, *args):
    meta = project_root / "meta"
    env = dict(os.environ, MSYS_NO_PATHCONV="1", MIND_AGENT="alpha", MIND_META=str(meta),
               RT_DIR=str(project_root / "mind_api" / "state"), MIND_RUNTIME_DISABLE_SPAWN="1")
    env.pop("RT_PORT_FILE", None)
    r = subprocess.run([shutil.which("bash") or "bash", (REPO_ROOT / "core/scripts" / name).as_posix(), *args],
                       capture_output=True, text=True, timeout=60, env=env, cwd=str(REPO_ROOT))
    assert r.stdout, r.stderr
    return r.returncode, json.loads(r.stdout)


def test_a_tuned_setting_reaches_another_process(running_daemon):
    project_root, _ = running_daemon
    rc, before = _run(project_root, "config-get.sh", "tree", "config.K_max")
    assert rc == 0 and before["values"]["config.K_max"] == 40

    rc, out = _run(project_root, "config-set.sh", "tree", "config.K_max", "12", "--reason", "w'hy \"now\"",
                   "--triggered-by", "a signal", "--session", "3")
    assert (rc, out["status"]) == (0, "set"), out

    rc, after = _run(project_root, "config-get.sh", "tree", "config.K_max")
    assert rc == 0 and after["values"]["config.K_max"] == 12
    changes = yaml.safe_load((project_root / "meta/config-changes.yaml").read_text("utf-8"))["changes"]
    assert changes[0]["reason"] == "w'hy \"now\"" and changes[0]["session"] == 3

    rc, out = _run(project_root, "config-set.sh", "tree", "K_max", "99", "--reason", "r", "--triggered-by", "t")
    assert (rc, out["status"]) == (2, "refused")
