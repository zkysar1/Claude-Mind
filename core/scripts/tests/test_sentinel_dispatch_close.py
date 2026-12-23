"""Tests for sentinel-dispatch-close.py (precheck sentinel stamp, observe, clear).

Every test injects a fake `run` holding working memory in a dict, so no live slot is touched.
"""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "sentinel-dispatch-close.py"
_spec = importlib.util.spec_from_file_location("sentinel_dispatch_close", SCRIPT)
sdc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sdc)

NOW = datetime(2026, 12, 19, 12, 0, 0)


class WM:
    def __init__(self, slots=None, fail=()):
        self.slots = dict(slots or {})
        self.fail = set(fail)
        self.calls = []
        self.logged = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append(script)
        if script in self.fail:
            return 1, "", "boom"
        if script in ("wm-set.sh", "verified-wm-set.sh"):
            self.slots[args[0]] = json.loads(stdin)
            return 0, "", ""
        if script == "wm-read.sh":
            return 0, json.dumps(self.slots.get(args[0])), ""
        if script == "gate-log.sh":
            self.logged.append(args)
            return 0, "", ""
        raise AssertionError(script)


def test_every_registry_pair_is_reachable():
    for slot, ds in {"force_tree_maintain": "force_tree_maintain_last_dispatch",
                     "force_evolution_finalize": "force_evolution_finalize_last_dispatch",
                     "fresh_eyes_dispatch_pending": "fresh_eyes_last_dispatch",
                     "force_metric_encoding_pending": "force_metric_encoding_last_dispatch"}.items():
        assert sdc.dispatch_slot_for(slot) == ds


def test_stamp_comes_before_the_verified_clear():
    wm = WM({"force_tree_maintain": True})
    r = sdc.close("force_tree_maintain", "force_tree_maintain_last_dispatch", wm, now=NOW)
    assert r["stamped"] and r["cleared"] and not r["observed"] and r["errors"] == []
    assert wm.calls == ["wm-set.sh", "verified-wm-set.sh"]
    assert wm.slots == {"force_tree_maintain": None,
                        "force_tree_maintain_last_dispatch": "2026-12-19T12:00:00"}


def test_observation_row_is_built_from_the_payload_before_the_clear():
    payload = {"fired": True, "reason": "core_files>=3", "core_count": 4, "loc_changed": 210}
    wm = WM({"fresh_eyes_dispatch_pending": payload})
    r = sdc.close("fresh_eyes_dispatch_pending", "fresh_eyes_last_dispatch", wm,
                  observe="fresh-eyes-dispatch-observation",
                  caller="aspirations-precheck/SKILL.md:Phase 0-pre3",
                  extra_keys=["merged_payloads", "core_count", "loc_changed"], now=NOW)
    assert r["observed"] and r["cleared"]
    assert wm.calls == ["wm-set.sh", "wm-read.sh", "gate-log.sh", "verified-wm-set.sh"]
    (args,) = wm.logged
    assert args[:6] == ("fresh-eyes-dispatch-observation", "pass", "--caller",
                        "aspirations-precheck/SKILL.md:Phase 0-pre3", "--trigger", "core_files>=3")
    assert json.loads(args[7]) == {"merged_payloads": None, "core_count": 4, "loc_changed": 210}


def test_a_failed_stamp_still_clears_and_is_reported():
    wm = WM({"force_metric_encoding_pending": True}, fail={"wm-set.sh"})
    r = sdc.close("force_metric_encoding_pending", "force_metric_encoding_last_dispatch", wm, now=NOW)
    assert not r["stamped"] and r["cleared"] and "wm-set.sh" in r["errors"][0]


def test_a_failed_clear_is_reported():
    wm = WM({"force_evolution_finalize": True}, fail={"verified-wm-set.sh"})
    r = sdc.close("force_evolution_finalize", "force_evolution_finalize_last_dispatch", wm, now=NOW)
    assert r["stamped"] and not r["cleared"] and "verified-wm-set.sh" in r["errors"][0]


def test_unpaired_slot_is_refused(capsys):
    assert sdc.main(["--slot", "not_a_sentinel"], run=WM()) == 2
    assert "no consumption-aware dispatch slot" in json.loads(capsys.readouterr().out)["errors"][0]


def test_main_closes_a_paired_slot(capsys):
    wm = WM({"force_tree_maintain": True})
    assert sdc.main(["--slot", "force_tree_maintain"], run=wm) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dispatch_slot"] == "force_tree_maintain_last_dispatch" and out["cleared"]
