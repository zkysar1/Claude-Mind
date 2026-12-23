"""Tests for domain-health.py (the boot report's Step 6c domain health table)."""

import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "domain-health.py"
WRAPPER = ROOT / "core" / "scripts" / "domain-health.sh"
BOOT = ROOT / ".claude" / "skills" / "boot" / "SKILL.md"

spec = importlib.util.spec_from_file_location("domain_health", SCRIPT)
dh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dh)

CFG = {"weights": {"capability": 0.5, "coverage": 0.25, "confidence": 0.25},
       "min_data": 2,
       "competence": {"EXPLORE": 0.25, "CALIBRATE": 0.5, "EXPLOIT": 0.75, "MASTER": 1.0}}


def leaf(key, articles=1, confidence=0.6, level="CALIBRATE"):
    out = {"key": key, "article_count": articles}
    if confidence is not None:
        out["confidence"] = confidence
    if level is not None:
        out["capability_level"] = level
    return out


def fake_run(l1, leaves_by_key, stats_reply=None):
    calls = []

    def run(cmd):
        calls.append(cmd)
        if "--stats" in cmd:
            if stats_reply is not None:
                return stats_reply
            return 0, json.dumps({"by_l1": {k: {} for k in l1}}), ""
        key = cmd[cmd.index("--leaves-under") + 1]
        val = leaves_by_key.get(key, [])
        if isinstance(val, tuple):
            return val
        return 0, json.dumps(val), ""
    run.calls = calls
    return run


def test_health_formula_and_columns():
    leaves = [leaf("a", confidence=0.8, level="EXPLOIT"), leaf("b", confidence=0.6, level="CALIBRATE"),
              leaf("c", articles=0, confidence=None, level=None), leaf("d", articles=0)]
    out = dh.build(fake_run(["perf"], {"perf": leaves}), CFG)
    row = out["domains"][0]
    # capability (0.75+0.5)/2=0.625, coverage 2/4=0.5, confidence 0.7
    # health = 0.5*0.625 + 0.25*0.5 + 0.25*0.7 = 0.6125 -> 61
    assert row["status"] == "ok"
    assert row["health_pct"] == 61
    assert (row["populated"], row["leaves"]) == (2, 4)
    assert row["confidence"] == 0.7
    assert row["dominant"] == "EXPLOIT" and row["dominant_tie"] is True


def test_below_min_data_reads_no_data():
    out = dh.build(fake_run(["x"], {"x": [leaf("a"), leaf("b", articles=0)]}), CFG)
    assert out["domains"][0] == {"domain": "x", "leaves": 2, "populated": 1, "status": "no_data"}
    text = dh.render(out)
    assert dh.INSUFFICIENT in text


def test_dominant_is_most_common_level():
    leaves = [leaf("a", level="EXPLORE"), leaf("b", level="EXPLORE"), leaf("c", level="MASTER")]
    row = dh.build(fake_run(["k"], {"k": leaves}), CFG)["domains"][0]
    assert row["dominant"] == "EXPLORE" and row["dominant_tie"] is False


def test_missing_confidence_and_unknown_level_are_counted_not_zeroed():
    leaves = [leaf("a", confidence=0.9, level="EXPLOIT"), leaf("b", confidence=None, level="WEIRD")]
    row = dh.build(fake_run(["k"], {"k": leaves}), CFG)["domains"][0]
    assert row["confidence"] == 0.9          # b is left out, not averaged in as 0
    assert row["capability"] == 0.75
    assert row["missing_confidence"] == 1 and row["unknown_level"] == 1
    assert "Left out of the means: k: 1" in dh.render({"domains": [row], "errors": []})


def test_unreadable_domain_is_named_and_others_still_scored():
    run = fake_run(["bad", "good"], {"bad": (1, "", "Node not found: bad"),
                                     "good": [leaf("a"), leaf("b")]})
    out = dh.build(run, CFG)
    by = {r["domain"]: r for r in out["domains"]}
    assert by["bad"]["status"] == "unreadable"
    assert by["good"]["status"] == "ok"
    assert any("Node not found" in e for e in out["errors"])
    text = dh.render(out)
    assert "| bad | — | unreadable |" in text and "Errors:" in text


def test_non_json_leaves_reply_reports_byte_count():
    out = dh.build(fake_run(["k"], {"k": (0, "garbage!", "")}), CFG)
    assert out["domains"][0]["status"] == "unreadable"
    assert "8 bytes" in out["errors"][0]


def test_stats_failure_reads_nothing():
    out = dh.build(fake_run([], {}, stats_reply=(2, "", "boom")), CFG)
    assert out["domains"] == []
    assert out["errors"] and "boom" in out["errors"][0]
    assert dh.INSUFFICIENT in dh.render(out)


def test_orphan_bucket_is_not_a_domain():
    run = fake_run(["_orphan", "a"], {"a": [leaf("x"), leaf("y")]})
    out = dh.build(run, CFG)
    assert [r["domain"] for r in out["domains"]] == ["a"]
    assert not any("_orphan" in c for c in run.calls if "--leaves-under" in c)


def test_config_read_from_tree_yaml(tmp_path):
    cfg, err = dh.load_config()
    assert err is None
    assert set(cfg["weights"]) == {"capability", "coverage", "confidence"}
    assert cfg["competence"]["EXPLORE"] < cfg["competence"]["MASTER"]
    bad = tmp_path / "t.yaml"
    bad.write_text("domain_health:\n  weights: {capability: 0.5}\n", encoding="utf-8")
    cfg, err = dh.load_config(bad)
    assert cfg is None and "incomplete" in err


def test_table_matches_the_skill_shape():
    leaves = [leaf("a", confidence=0.5), leaf("b", confidence=0.5)]
    text = dh.render(dh.build(fake_run(["d"], {"d": leaves}), CFG))
    assert text.splitlines()[0] == "### Domain Health"
    assert "| Domain | Health | Capability | Coverage | Confidence |" in text
    assert "| d | " in text and "| 2/2 | 0.50 |" in text


def test_wrapper_shape_and_skill_points_at_it():
    w = WRAPPER.read_text(encoding="utf-8")
    assert "_paths.sh" in w and 'cd "$PROJECT_ROOT"' in w and "domain-health.py" in w
    assert WRAPPER.stat().st_mode & 0o111
    boot = BOOT.read_text(encoding="utf-8")
    assert "bash core/scripts/domain-health.sh" in boot
    assert "competence_mapping = {" not in boot


def test_cli_help_runs():
    p = subprocess.run(["python3", str(SCRIPT), "--help"], capture_output=True, text=True)
    assert p.returncode == 0 and "--json" in p.stdout
