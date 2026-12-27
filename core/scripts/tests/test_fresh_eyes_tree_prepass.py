"""fresh-eyes-tree-prepass.py: `no_change` only when every check is quiet."""
import importlib.util
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "fresh-eyes-tree-prepass.py"
_spec = importlib.util.spec_from_file_location("fetp", _P)
fetp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetp)


def test_selftest_cases():
    assert fetp.selftest() == 0


def test_empty_inputs_are_review_not_no_change():
    r = fetp.decide({})
    assert r["verdict"] == "review"
    assert "entry" not in r
    assert len(r["reasons"]) >= 5


def test_balanced_s7_and_same_day_l1_op():
    quiet = {"skew": {"any_flagged": False},
             "emergence": {"s4_new_l1_candidates": [], "s6_cross_domain_leaks": [],
                           "s7_reparent_signals": {"status": "balanced", "findings": []}},
             "stamp": {"timestamp": "2026-12-10T23:00:00",
                       "world_goals_count_at_last_fire": 100},
             "growth_log": [], "entry_count": 100, "cadence": 200, "cap_pct": 10.0,
             "today": "2026-12-18", "world_count": 310}
    assert fetp.decide(quiet)["verdict"] == "no_change"
    # an L1 op on the stamp's own day counts as new (conservative)
    quiet["growth_log"] = [{"op": "L1_ADD", "date": "2026-12-10"}]
    assert fetp.decide(quiet)["verdict"] == "review"


# ---------------------------------------------------------------- --briefing
# Every instrument runs through an injected runner and every file is a fixture:
# no live tree, pick log, git history or wrapper call.
import json
import re
import subprocess
from types import SimpleNamespace

import pytest

NOW = 1_800_000_000
DAY = 86400
SKILL = Path(__file__).resolve().parents[3] / ".claude" / "skills" / "fresh-eyes-tree" / "SKILL.md"


def _ok(out):
    return SimpleNamespace(returncode=0, stdout=out, stderr="")


def _git(*rows):
    return "\n".join("{} {} 2026-12-01 {}".format(ct, h, subj) for ct, h, subj in rows) + "\n"


class Runner:
    def __init__(self, **over):
        self.calls = []
        self.out = {"skew": _ok("| L1 | nodes |\n|---|---|\n| a | 3 |\n"),
                    "stats": _ok('{"by_l1": {"a": {"total_nodes": 3}}}\n'),
                    "git": _ok(_git((NOW - DAY, "aaa111", "tree maintain decompose x"),
                                    (NOW - 2 * DAY, "bbb222", "fix a typo"))),
                    "em_md": _ok("### S4\nnone\n"),
                    "em_json": _ok('{"s4_new_l1_candidates": [], "s7_reparent_signals": {}}\n')}
        self.out.update(over)

    def __call__(self, cmd, timeout):
        self.calls.append(list(cmd))
        j = " ".join(str(c) for c in cmd)
        key = ("skew" if "l1-skew-check.sh" in j else "stats" if "tree.py" in j
               else "git" if cmd[0] == "git" else "em_md" if "--markdown" in j else "em_json")
        r = self.out[key]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def dirs(tmp_path):
    meta, world = tmp_path / "meta", tmp_path / "world"
    meta.mkdir()
    rows = [{"l1": "a", "decision_type": "add-child", "source": "tree-add"},
            {"l1": "a", "decision_type": "add-child"},
            {"l1": "b", "decision_type": "batch-add-child", "source": "tree-maintain-decompose"}]
    (meta / "l1-pick-log.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")
    tdir = world / "knowledge" / "tree"
    tdir.mkdir(parents=True)
    log = [{"op": "L1_ADD", "node": "n%d" % i, "date": "2026-04-04"} for i in range(40)]
    (tdir / "_tree.yaml").write_text(
        __import__("yaml").safe_dump({"nodes": {}, "tree_growth_log": log}), encoding="utf-8")
    return meta, world


def _brief(dirs, runner=None, **kw):
    meta, world = dirs
    kw.setdefault("meta_dir", meta)
    kw.setdefault("world_dir", world)
    return fetp.briefing(runner=runner or Runner(), now=NOW, **kw)


def test_briefing_prints_every_reading_under_its_own_heading(dirs):
    r = Runner()
    out = _brief(dirs, r)
    heads = [ln for ln in out.splitlines() if ln.startswith("## ")]
    assert [h.split()[1] for h in heads] == ["2.1", "2.1", "2.2", "2.2b", "2.3", "2.4"]
    assert "not read" not in out
    assert "| a | 3 |" in out and '"total_nodes": 3' in out
    pick = json.loads(next(ln for ln in out.splitlines() if ln.startswith('{"entries"')))
    assert pick == {"entries": 3, "pick_rate": {"a": 2, "b": 1},
                    "decision_types": {"add-child": 2, "batch-add-child": 1},
                    "sources": {"tree-add": 1, "unknown": 1, "tree-maintain-decompose": 1}}
    assert "14 days: 1 row\naaa111 2026-12-01 tree maintain decompose x" in out
    assert "60 days:" not in out and "typo" not in out
    assert "30 of 40 rows" in out and "node: n39" in out and "node: n9\n" not in out
    assert "### S4" in out and '"s4_new_l1_candidates"' in out
    # the same commands and arguments as the skill's per-step calls
    joined = [" ".join(str(c) for c in cmd) for cmd in r.calls]
    assert any(j.endswith("l1-skew-check.sh --markdown") for j in joined)
    assert any(j.endswith("tree.py read --stats --by-l1") for j in joined)
    assert any(j.endswith("l1-emergence-detector.sh --markdown") for j in joined)
    assert any(j.endswith("l1-emergence-detector.sh") for j in joined)


def test_git_probe_has_no_since_and_no_count_bound(dirs):
    r = Runner()
    _brief(dirs, r)
    git = [c for c in r.calls if c[0] == "git"]
    assert git == [["git", "log", "--all", "--date=short", "--format=%ct %h %ad %s"]]
    assert not any(a.startswith(("--since", "--after", "--max-count", "-n")) for a in git[0])
    doc = fetp.restructure.__doc__
    for want in ("`git log --since` is a TRAVERSAL CUTOFF, not a filter",
                 "Filter on the committer timestamp instead.",
                 "--max-count=5000 draft DROPPED a real row here on its first run",
                 "buys nothing and can only reintroduce a silent miss"):
        assert want in doc


def test_an_instrument_failure_prints_not_read_never_an_empty_reading(dirs):
    r = Runner(skew=SimpleNamespace(returncode=2, stdout="| (stats read failed) |", stderr="boom\n"),
               stats=subprocess.TimeoutExpired("tree.py", 300),
               em_md=_ok("   \n"),
               em_json=_ok("not json\n"),
               git=SimpleNamespace(returncode=128, stdout="", stderr="fatal: not a git repository\n"))
    out = _brief(dirs, r)
    assert "skew: not read (exit 2: boom)" in out and "stats read failed" not in out
    assert "stats: not read (timed out after 300s)" in out
    assert "emergence markdown: not read (exit 0 with no output)" in out
    assert "emergence json: not read (output is not JSON" in out
    assert "restructure: not read (exit 128: fatal: not a git repository)" in out
    assert "days: 0 rows" not in out
    # the readings that did work still print
    assert '"entries": 3' in out and "30 of 40 rows" in out


def test_absent_pick_log_prints_entries_0_and_a_bad_row_is_not_read(dirs):
    meta, world = dirs
    (meta / "l1-pick-log.jsonl").unlink()
    out = _brief(dirs)
    assert '{"entries": 0, "pick_rate": {}, "decision_types": {}}\n(no log at ' in out
    (meta / "l1-pick-log.jsonl").write_text('{"l1": "a", "decision_type": "x"}\n{oops\n',
                                            encoding="utf-8")
    out = _brief(dirs)
    assert "pick-rate: not read (row 2 of the last 500: JSONDecodeError" in out
    assert '"entries"' not in out
    (meta / "l1-pick-log.jsonl").write_text('{"decision_type": "x"}\n', encoding="utf-8")
    assert "pick-rate: not read (row 1 of the last 500: KeyError" in _brief(dirs)


def test_pick_rate_reads_only_the_last_500_lines(dirs):
    meta, _ = dirs
    rows = ['{"l1": "old", "decision_type": "x"}'] * 10 + ['{"l1": "new", "decision_type": "x"}'] * 500
    (meta / "l1-pick-log.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert '"pick_rate": {"new": 500}' in _brief(dirs)


def test_zero_14_day_rows_add_the_60_day_count(dirs):
    r = Runner(git=_ok(_git((NOW - 30 * DAY, "ccc333", "distill big-node"),
                            (NOW - 90 * DAY, "ddd444", "prune stale"))))
    out = _brief(dirs, r)
    assert "14 days: 0 rows\n60 days: 1 row\nccc333 2026-12-01 distill big-node" in out
    assert "ddd444" not in out
    r = Runner(git=_ok(_git((NOW - 90 * DAY, "ddd444", "prune stale"))))
    assert "14 days: 0 rows\n60 days: 0 rows" in _brief(dirs, r)
    assert [c[0] for c in r.calls].count("git") == 1, "one walk serves both windows"


def test_more_than_15_rows_shows_the_count_and_the_first_15(dirs):
    rows = [(NOW - i, "h%02d" % i, "Reparent node %d" % i) for i in range(20)]
    out = _brief(dirs, Runner(git=_ok(_git(*rows))))
    assert "14 days: 20 rows (first 15 shown)" in out
    assert "h14 " in out and "h15 " not in out


def test_unreadable_tree_or_unresolved_dirs_are_not_read(dirs, tmp_path):
    out = _brief(dirs, world_dir=tmp_path / "nowhere")
    assert "growth-log: not read (FileNotFoundError" in out
    out = _brief(dirs, meta_dir=None, world_dir=None)
    assert "pick-rate: not read (META_DIR unresolved)" in out
    assert "growth-log: not read (WORLD_DIR unresolved)" in out


def test_default_and_json_output_are_unchanged_and_briefing_skips_the_verdict(monkeypatch, capsys):
    quiet = {"skew": {"any_flagged": True}}
    monkeypatch.setattr(fetp, "gather", lambda: dict(quiet))
    monkeypatch.setattr(fetp, "briefing", lambda: "BRIEFING")
    monkeypatch.setattr(fetp.sys, "argv", ["x"])
    assert fetp.main() == 0
    assert capsys.readouterr().out.startswith("PREPASS: review -- L1 skew flagged")
    monkeypatch.setattr(fetp.sys, "argv", ["x", "--json"])
    fetp.main()
    assert json.loads(capsys.readouterr().out)["verdict"] == "review"
    monkeypatch.setattr(fetp, "gather", lambda: pytest.fail("--briefing runs no verdict"))
    monkeypatch.setattr(fetp.sys, "argv", ["x", "--briefing"])
    assert fetp.main() == 0
    assert capsys.readouterr().out == "BRIEFING\n"


def test_skill_phase_2_makes_the_call_and_keeps_the_fallbacks():
    text = SKILL.read_text(encoding="utf-8")
    sec = text[text.index("# 2.1-2.4 INSTRUMENT READINGS"):text.index("JSON shape (consume")]
    assert sec.count("Bash: bash core/scripts/fresh-eyes-tree-prepass.sh --briefing") == 1
    for fallback in ("Bash: bash core/scripts/l1-skew-check.sh --markdown",
                     "Bash: py -3 core/scripts/tree.py read --stats --by-l1",
                     "recent = [json.loads(l) for l in lines[-500:] if l.strip()]",
                     '| grep -iE "decompose|distill|reparent|prune|split.*node|tree maintain" | head -15',
                     "log = (tree.get('tree_growth_log') or [])[-30:]",
                     "Bash: bash core/scripts/l1-emergence-detector.sh --markdown",
                     "Bash: bash core/scripts/l1-emergence-detector.sh\n"):
        assert fallback in sec, fallback
    assert "no restructure commit in 60 days" in sec and "BEFORE writing ANY sentence" in sec
    assert "TRAVERSAL CUTOFF" not in sec, "the rationale lives in the script's docstring"
    assert re.search(r"^# 2\.0b LOST-WINDOW JOIN", text, re.M), "2.0b is untouched"
