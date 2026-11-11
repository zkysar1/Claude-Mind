"""test_infra_health_probe_exclude.py -- .

A PRECONDITION probe and an INFRA-HEALTH probe obey incompatible contracts while
sharing the `probe-*.sh` filename namespace:

  infra-health : exit 0 AND a JSON object on stdout, else status=failed.
  precondition : the exit code is the verdict and stdout is prose; a
                 `command_succeeds` check cites the script by its command form.

Discovery enrolled by FILENAME, so a precondition probe printing its prose OK
line was recorded FAILED ("invalid JSON") on every healthy run: last_success
could never leave null while the streak walked to the consecutive_failures=3
owner alert about a check that worked. g-249-48 fixed the class for MONITOR
probes by registration; this file pins the sibling fix. The world overlay's
`probe_exclude` key declares which contract a script obeys, and it has to be
honored in THREE places:

  1. the loader (_load_probe_excludes),
  2. discovery (_discover_probe_components), and
  3. probe_component, the funnel behind both `check` and `check-all`. check-all
     probes every component already STORED in the health file as well as every
     discovered one, so excluding discovery alone leaves a stored record failing.

Placeholder names only (domain-free-examples.md): widget, gadget.

infra-health.py is hyphenated (not import-able as a module name), so it is loaded
by file path via importlib -- the same indirection test_infra_health_retire and
test_infra_health_monitor_probe_exclusion use.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# infra-health.py has a hyphen -> load it by file path.
_spec = importlib.util.spec_from_file_location(
    "infra_health_probe_exclude_mod", CORE_SCRIPTS / "infra-health.py"
)
ih = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ih)

# A precondition probe on a healthy run: exit 0, prose on stdout.
PROSE_OK = "#!/usr/bin/env bash\necho 'widget: OK - login worked (uid=1000)'\nexit 0\n"
# An infra-health probe on a healthy run: exit 0, a JSON object on stdout.
JSON_OK = "#!/usr/bin/env bash\necho '{\"status\": \"ok\"}'\nexit 0\n"
# The stored shape of a component the old behavior walked to the alert threshold.
STORED_STREAK = {
    "last_success": None,
    "last_failure": "2026-11-07T06:00:00",
    "last_failure_reason": "Probe script returned invalid JSON: widget: OK - login worked",
    "consecutive_failures": 4,
    "streak_started_at": "2026-10-31T13:44:51",
    "session_last_checked": None,
}


def _seed(world_dir, name, body):
    scripts = world_dir / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / f"probe-{name}.sh").write_text(body)


def _serve_overlay(monkeypatch, **keys):
    """Serve `keys` as the probe overlay (the seam test_infra_health_retire uses)."""
    monkeypatch.setattr(ih, "_load_world_config", lambda name, default=None: dict(keys))


def _isolate(monkeypatch, world_dir, excluded):
    """Point the module at a throwaway world with one fixed exclusion set."""
    monkeypatch.setattr(ih, "WORLD_DIR", world_dir)
    monkeypatch.setattr(ih, "HEALTH_FILE", world_dir / "infra-health.yaml")
    monkeypatch.setattr(ih, "_load_probe_aliases", lambda: {})
    monkeypatch.setattr(ih, "_load_monitor_probe_stems", lambda: set())
    monkeypatch.setattr(ih, "_load_probe_excludes", lambda: set(excluded))


def _store(world_dir, components):
    (world_dir / "infra-health.yaml").write_text(yaml.safe_dump({"components": components}))


def _stored(world_dir):
    return yaml.safe_load((world_dir / "infra-health.yaml").read_text())["components"]


# --- 1. _load_probe_excludes -------------------------------------------------

def test_mapping_form_yields_the_names(monkeypatch):
    _serve_overlay(monkeypatch, probe_exclude={"widget": "prints prose", "gadget": "rc is the verdict"})
    assert ih._load_probe_excludes() == {"widget", "gadget"}


def test_plain_list_form_is_accepted(monkeypatch):
    _serve_overlay(monkeypatch, probe_exclude=["widget", "gadget"])
    assert ih._load_probe_excludes() == {"widget", "gadget"}


def test_non_string_and_empty_names_are_ignored(monkeypatch):
    _serve_overlay(monkeypatch, probe_exclude=["widget", "", None, 3, ["nested"]])
    assert ih._load_probe_excludes() == {"widget"}
    _serve_overlay(monkeypatch, probe_exclude={"widget": "r", 5: "r", "": "r"})
    assert ih._load_probe_excludes() == {"widget"}


@pytest.mark.parametrize("overlay", [
    {},                                          # key absent
    {"probe_exclude": None},                     # key present, empty
    {"probe_exclude": "widget"},                 # a scalar, not a collection
    {"probe_exclude": 7},
    {"probe_aliases": {"widget": "gadget"}},     # only the sibling key
])
def test_missing_or_malformed_key_yields_empty_set(monkeypatch, overlay):
    # Fail-open: discovery must stay exactly as it was wherever nothing is excluded.
    _serve_overlay(monkeypatch, **overlay)
    assert ih._load_probe_excludes() == set()


def test_overlay_file_present_is_read_through_the_real_loader(tmp_path, monkeypatch):
    # Positive control for the next test, on the real loader (no mock): the key
    # really is read from world/config/infra-health-probe-aliases.yaml.
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "infra-health-probe-aliases.yaml").write_text(
        yaml.safe_dump({"probe_exclude": {"widget": "reason"}}))
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    assert ih._load_probe_excludes() == {"widget"}


def test_overlay_file_absent_yields_empty_set(tmp_path, monkeypatch):
    # The ENVIRONMENT axis (run-full-suite-after-deep-code.md, guard-1515): this
    # reads a file outside the repo. A green run on a box whose world carries the
    # key is no evidence until the file is ABSENT, which is what a fresh
    # deployment looks like.
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    assert not (tmp_path / "config" / "infra-health-probe-aliases.yaml").exists()
    assert ih._load_probe_excludes() == set()


# --- 2. _discover_probe_components -------------------------------------------

def test_excluded_script_is_not_discovered(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path, {"widget"})
    _seed(tmp_path, "widget", PROSE_OK)
    _seed(tmp_path, "gadget", JSON_OK)
    assert ih._discover_probe_components() == {"gadget"}


def test_empty_exclusion_leaves_discovery_unchanged(tmp_path, monkeypatch):
    # Positive control: the exclusion is not a blanket suppression.
    _isolate(monkeypatch, tmp_path, set())
    _seed(tmp_path, "widget", PROSE_OK)
    _seed(tmp_path, "gadget", JSON_OK)
    assert ih._discover_probe_components() == {"widget", "gadget"}


def test_exclusion_names_the_script_not_its_alias_target(tmp_path, monkeypatch):
    # Excluded names are the part after `probe-`, BEFORE alias normalization.
    monkeypatch.setattr(ih, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(ih, "_load_probe_aliases", lambda: {"gadget-prod": "gadget"})
    monkeypatch.setattr(ih, "_load_monitor_probe_stems", lambda: set())
    _seed(tmp_path, "widget", PROSE_OK)
    _seed(tmp_path, "gadget-prod", JSON_OK)

    monkeypatch.setattr(ih, "_load_probe_excludes", lambda: {"gadget-prod"})
    assert ih._discover_probe_components() == {"widget"}   # the aliased script itself is excluded

    monkeypatch.setattr(ih, "_load_probe_excludes", lambda: {"gadget"})
    # `gadget` names a file (probe-gadget.sh) that does not exist; the aliased
    # script is a different file and stays enrolled under its canonical name.
    assert ih._discover_probe_components() == {"widget", "gadget"}


# --- 3. probe_component ------------------------------------------------------

def test_excluded_component_reports_no_probe_and_the_script_never_runs(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    _isolate(monkeypatch, tmp_path, {"widget"})
    _seed(tmp_path, "widget", f"#!/usr/bin/env bash\necho ran > '{marker.as_posix()}'\necho 'widget: OK'\nexit 0\n")
    result = ih.probe_component("widget")
    assert result["status"] == "no_probe"
    assert "probe_exclude" in result["error"]
    assert not marker.exists(), "an excluded probe must not be executed"


def test_without_the_exclusion_the_prose_probe_records_failed(tmp_path, monkeypatch):
    # Positive control: the fixture reproduces the defect this fix removes, so the
    # test above passes BECAUSE of the exclusion and not because the script is benign.
    marker = tmp_path / "ran"
    _isolate(monkeypatch, tmp_path, set())
    _seed(tmp_path, "widget", f"#!/usr/bin/env bash\necho ran > '{marker.as_posix()}'\necho 'widget: OK'\nexit 0\n")
    result = ih.probe_component("widget")
    assert result["status"] == "failed"
    assert "invalid JSON" in result["error"]
    assert marker.exists()


def test_json_contract_probe_still_probes_when_another_script_is_excluded(tmp_path, monkeypatch):
    # The control that must keep working ( outcome 3): a probe obeying the
    # infra-health JSON contract is enrolled and records ok.
    _isolate(monkeypatch, tmp_path, {"widget"})
    _seed(tmp_path, "widget", PROSE_OK)
    _seed(tmp_path, "gadget", JSON_OK)
    assert "gadget" in ih._discover_probe_components()
    assert ih.probe_component("gadget")["status"] == "ok"


# --- 4. check-all and check against a STORED record --------------------------

def test_check_all_does_not_advance_a_stored_excluded_probes_streak(tmp_path, monkeypatch, capsys):
    # The path the real record takes: the component is already in the health file,
    # so check-all probes it whether or not discovery would find it.
    _isolate(monkeypatch, tmp_path, {"widget"})
    _seed(tmp_path, "widget", PROSE_OK)
    _seed(tmp_path, "gadget", JSON_OK)
    _store(tmp_path, {"widget": dict(STORED_STREAK)})
    ih.cmd_check_all(SimpleNamespace())
    rows = {r["component"]: r["status"] for r in json.loads(capsys.readouterr().out)}
    after = _stored(tmp_path)
    assert rows["widget"] == "no_probe"
    assert after["widget"]["consecutive_failures"] == 4          # not 5
    assert after["widget"]["last_failure"] == STORED_STREAK["last_failure"]
    assert after["gadget"]["last_success"] is not None            # the control still records ok
    assert after["gadget"]["consecutive_failures"] == 0


def test_check_all_advances_the_same_streak_without_the_exclusion(tmp_path, monkeypatch, capsys):
    # Positive control for the test above: with no exclusion the stored streak walks.
    _isolate(monkeypatch, tmp_path, set())
    _seed(tmp_path, "widget", PROSE_OK)
    _store(tmp_path, {"widget": dict(STORED_STREAK)})
    ih.cmd_check_all(SimpleNamespace())
    capsys.readouterr()
    after = _stored(tmp_path)
    assert after["widget"]["consecutive_failures"] == 5
    assert "invalid JSON" in after["widget"]["last_failure_reason"]


def test_check_all_never_creates_a_record_for_an_excluded_probe(tmp_path, monkeypatch, capsys):
    _isolate(monkeypatch, tmp_path, {"widget"})
    _seed(tmp_path, "widget", PROSE_OK)
    _seed(tmp_path, "gadget", JSON_OK)
    ih.cmd_check_all(SimpleNamespace())
    capsys.readouterr()
    assert set(_stored(tmp_path)) == {"gadget"}


def test_direct_check_does_not_advance_a_stored_excluded_probes_streak(tmp_path, monkeypatch, capsys):
    # `infra-health.sh check <component>`, the command the goal's verification names.
    _isolate(monkeypatch, tmp_path, {"widget"})
    _seed(tmp_path, "widget", PROSE_OK)
    _store(tmp_path, {"widget": dict(STORED_STREAK)})
    ih.cmd_check(SimpleNamespace(component="widget"))
    printed = json.loads(capsys.readouterr().out)
    after = _stored(tmp_path)
    assert printed["status"] == "no_probe"
    assert after["widget"]["consecutive_failures"] == 4
    assert after["widget"]["last_failure"] == STORED_STREAK["last_failure"]
