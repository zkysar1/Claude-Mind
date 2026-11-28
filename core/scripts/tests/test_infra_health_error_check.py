"""test_infra_health_error_check.py -- the error-response rule's action is one command.

The error-response rule told a session to run "the error_check script in
agents/<agent>/infra-health.yaml", and nothing ran that section. Measured 2026-11-27 on
worker sessions: one asked for the rule 64 times in ten hours and never ran the check; another
ran `infra-health.sh check error_check` and its spellings 19 times, and each spelling
auto-created a component no probe can answer in the shared health file (nine such entries).

Pinned here:
  1. `error-check` runs the configured script with its check_args and returns its exit code,
     and writes nothing to the health file;
  2. with no error_check script configured it runs nothing and exits 0;
  3. `check <name>` for a name that folds to "error..." runs the error check and adds no
     component, unless a probe script answers that name (a real component keeps its probe);
  4. any other name still gets no_probe and its auto-created entry, now with the command;
  5. the wrapper reaches the subcommand through the real parser and path resolution.

Placeholder names only (domain-free-examples.md): widget, gadget.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402

# infra-health.py has a hyphen -> load it by file path.
_spec = importlib.util.spec_from_file_location(
    "infra_health_error_check_mod", CORE_SCRIPTS / "infra-health.py"
)
ih = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ih)

ALERTS = '#!/usr/bin/env bash\necho "ALERTS-RAN args=$*"\nexit "${WIDGET_ALERTS_RC:-0}"\n'
CONFIG = {"error_check": {"script": "world/scripts/widget-alerts.sh",
                          "check_args": "check-alerts --max 5", "read_args": "read"}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A throwaway world holding the alert script, and an agent dir holding its config."""
    world_dir, agent = tmp_path / "world", tmp_path / "agent"
    (world_dir / "scripts").mkdir(parents=True)
    agent.mkdir()
    (world_dir / "scripts" / "widget-alerts.sh").write_text(ALERTS)
    (agent / "infra-health.yaml").write_text(yaml.safe_dump(CONFIG))
    monkeypatch.setattr(ih, "WORLD_DIR", world_dir)
    monkeypatch.setattr(ih, "HEALTH_FILE", world_dir / "infra-health.yaml")
    monkeypatch.setattr(ih, "AGENT_DIR", agent)
    monkeypatch.setattr(sys.modules["_paths"], "WORLD_DIR", world_dir)  # resolve_file_path's root
    monkeypatch.setattr(ih, "_load_probe_excludes", lambda: set())
    monkeypatch.delenv("WIDGET_ALERTS_RC", raising=False)
    assert str(ih.AGENT_DIR).startswith(str(tmp_path)), "the test must not read a live agent dir"
    return SimpleNamespace(dir=world_dir, agent=agent, health=world_dir / "infra-health.yaml")


def _components(w):
    if not w.health.exists():
        return {}
    return (yaml.safe_load(w.health.read_text()) or {}).get("components") or {}


# --- 1. the configured check runs ---------------------------------------------

def test_error_check_runs_the_configured_script_with_its_check_args(world, capfd):
    assert ih.run_error_check() == 0
    out = capfd.readouterr().out.strip().splitlines()
    assert "ALERTS-RAN args=check-alerts --max 5" in out
    assert out[-1] == "error check: world/scripts/widget-alerts.sh exited 0"
    assert not world.health.exists(), "the error check records nothing in the health file"


def test_error_check_returns_the_scripts_exit_code(world, capfd, monkeypatch):
    monkeypatch.setenv("WIDGET_ALERTS_RC", "2")
    assert ih.run_error_check() == 2
    assert capfd.readouterr().out.strip().splitlines()[-1].endswith("exited 2")


# --- 2. nothing configured, nothing run -----------------------------------------

@pytest.mark.parametrize("config", [None, {"error_check": None}, {"error_check": {"script": " "}},
                                    {"components": {}}], ids=["no-file", "null", "blank-script", "no-section"])
def test_with_no_error_check_configured_nothing_runs(world, capfd, config):
    path = world.agent / "infra-health.yaml"
    if config is None:
        path.unlink()
    else:
        path.write_text(yaml.safe_dump(config))
    assert ih.run_error_check() == 0
    out = capfd.readouterr().out
    assert "error check: none configured" in out and "ALERTS-RAN" not in out


# --- 3. `check <error name>` is the error check ---------------------------------

@pytest.mark.parametrize("name", ["error_check", "error-response", "Error_Alerts", "errorcheck"])
def test_check_with_an_error_name_runs_the_error_check_and_adds_no_component(world, capfd, name):
    with pytest.raises(SystemExit) as stop:
        ih.cmd_check(SimpleNamespace(component=name))
    assert stop.value.code == 0
    cap = capfd.readouterr()
    assert "ALERTS-RAN args=check-alerts --max 5" in cap.out
    assert "bash core/scripts/infra-health.sh error-check" in cap.err
    assert name not in _components(world)


def test_a_component_named_error_with_a_probe_keeps_its_probe(world, capfd):
    (world.dir / "scripts" / "probe-error-budget.sh").write_text(
        '#!/usr/bin/env bash\necho \'{"status": "ok"}\'\n')
    ih.cmd_check(SimpleNamespace(component="error-budget"))
    out = capfd.readouterr().out
    assert json.loads(out.strip().splitlines()[-1])["status"] == "ok"
    assert "ALERTS-RAN" not in out
    assert _components(world)["error-budget"]["last_success"] is not None


# --- 4. other names: unchanged, plus the command --------------------------------

def test_an_unknown_component_still_gets_no_probe_and_now_the_error_check_command(world, capfd):
    ih.cmd_check(SimpleNamespace(component="gadget"))
    res = json.loads(capfd.readouterr().out.strip().splitlines()[-1])
    assert res["status"] == "no_probe"
    assert "bash core/scripts/infra-health.sh error-check" in res["error"]
    assert "gadget" in _components(world), "probing an unknown name still records it (cmd_check)"


# --- 5. the wrapper, end to end -------------------------------------------------

def test_the_wrapper_runs_the_error_check(tmp_path):
    world_dir, agent = tmp_path / "world", tmp_path / "agent"
    (world_dir / "scripts").mkdir(parents=True)
    agent.mkdir()
    (world_dir / "scripts" / "widget-alerts.sh").write_text(ALERTS)
    (agent / "infra-health.yaml").write_text(yaml.safe_dump(CONFIG))
    env = dict(os.environ, MIND_WORLD=world_dir.as_posix(), MIND_AGENT_DIR=agent.as_posix(),
               STORAGE_BACKEND="local")
    r = subprocess.run([BASH, (CORE_SCRIPTS / "infra-health.sh").as_posix(), "error-check"],
                       capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, r.stderr[-400:]
    lines = r.stdout.strip().splitlines()
    assert "ALERTS-RAN args=check-alerts --max 5" in lines
    assert lines[-1] == "error check: world/scripts/widget-alerts.sh exited 0"
    assert not (world_dir / "infra-health.yaml").exists()
