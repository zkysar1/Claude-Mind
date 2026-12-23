#!/usr/bin/env python3
"""tree-maintain-cadence.py: the loop digest's Phase 8.8 tree-maintenance arm."""

import importlib.util
import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("tmc", SCRIPTS / "tree-maintain-cadence.py")
tmc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tmc)

NOW = datetime(2026, 12, 19, 12, 0, 0)
CFG = {"hours_cadence": 8.0, "debt_floor": 50, "tight_zone_skip": False}


def _debt(unowned=0, total=0):
    return {"unowned_actionable": unowned, "total": total}


def test_quiet_when_fresh_and_under_floor():
    out = tmc.decide({"last_maintain_at": "2026-12-19T06:00:00"}, _debt(49, 100), CFG, NOW)
    assert out["fire"] is False and out["reasons"] == [] and out["age_hours"] == 6.0


@pytest.mark.parametrize("stamp", [None, "", "0000-00-00T00:00:00", "soon", "2026-12-19T03:59:59"])
def test_missing_bad_or_stale_stamp_is_due(stamp):
    out = tmc.decide({"last_maintain_at": stamp}, _debt(), CFG, NOW)
    assert out["reasons"] == ["cadence"]


def test_both_arms_and_backlog():
    out = tmc.decide({}, _debt(60, 160), CFG, NOW)
    assert out["reasons"] == ["cadence", "debt_floor"] and out["args"] == "--backlog"


def test_backlog_needs_a_firing_arm():
    out = tmc.decide({"last_maintain_at": "2026-12-19T11:00:00"}, _debt(0, 500), CFG, NOW)
    assert out["fire"] is False and out["backlog"] is True and out["args"] == ""


def test_debt_without_integer_fields_is_an_input_error():
    with pytest.raises(tmc.InputError):
        tmc.decide({}, {"total": "many"}, CFG, NOW)


def test_main_exit_codes(capsys):
    def read(flag):
        return {"--maintenance": {"last_maintain_at": "2026-12-19T11:00:00"},
                "--debt": _debt(0, 1)}[flag]
    assert tmc.main(read=read, config=lambda: CFG, now=NOW) == 1
    assert json.loads(capsys.readouterr().out)["fire"] is False

    def bad(flag):
        raise tmc.InputError("tree-read.sh %s rc=3" % flag)
    assert tmc.main(read=bad, config=lambda: CFG, now=NOW) == 2
    assert "rc=3" in json.loads(capsys.readouterr().out)["error"]


def test_config_path_is_the_real_one():
    cfg = yaml.safe_load((REPO / "core" / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
    block = cfg["maintenance_cadence"]["tree_maintain"]
    got = tmc._config()
    assert got == {"hours_cadence": float(block["hours_cadence"]),
                   "debt_floor": int(block["debt_floor"]),
                   "tight_zone_skip": bool(block.get("tight_zone_skip", False))}


def test_digest_calls_both_gates():
    # The digest reaches both gates through one loop-tail.sh call (inventory item 402).
    text = (REPO / "core" / "config" / "aspirations-loop-digest.md").read_text(encoding="utf-8")
    assert "Bash: loop-tail.sh" in text
    tail = (SCRIPTS / "loop-tail.py").read_text(encoding="utf-8")
    assert '"tree-maintain-cadence.sh"' in tail and '"evolution-cadence-check.sh"' in tail
    assert "tree_debt_check.debt_floor" not in text
