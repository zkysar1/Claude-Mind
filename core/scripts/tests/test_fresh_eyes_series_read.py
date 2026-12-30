"""fresh-eyes-series-read.py: the Phase 2.0 prior-series read of /fresh-eyes-program
and /fresh-eyes-tree, over fixture world trees (no live world, team state or daemon)."""
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH

ROOT = Path(__file__).resolve().parents[3]
_P = ROOT / "core" / "scripts" / "fresh-eyes-series-read.py"
_spec = importlib.util.spec_from_file_location("fesr", _P)
fesr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fesr)

SYS = Path("knowledge") / "tree" / "system"
PAH = SYS / "program-alignment-health"
L1 = SYS / "tree-taxonomy-review-mechanism" / "l1-taxonomy-health"
FM = "---\nsummary: x\n---\n"


def _w(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _program_world(root):
    _w(root, PAH.with_suffix(".md"), FM + "# program-alignment-health\n\n## Decision Rules\n\n"
       "Rules moved to the decision-rules children.\n")
    # part b is NOT date-ordered: 09-04 then 09-17
    _w(root, PAH / "program-alignment-health-assessment-history-b.md", FM +
       "### 2026-09-04 -- pass 40\nold body. Corrected: an old caveat.\n\n"
       "### 2026-09-17 -- pass 41\nlater body\n")
    # part c is newest-first, with a fenced `# comment` inside a pass
    _w(root, PAH / "program-alignment-health-assessment-history-c.md", FM +
       "### 2026-11-10 -- pass 84\nbody 84\n\n```\n# not a heading\n## nor this\n```\n"
       "tail of 84\n\nThe 08-22 figure was RETRACTED here.\n\n"
       "### 2026-11-01 -- pass 83\nbody 83\n")
    # the 85th pass filed as a child note of part c
    _w(root, PAH / "program-alignment-health-assessment-history-c" / "pass-85.md", FM +
       "### 2026-11-21 -- pass 85\nbody 85, already filed as g-1.\n")
    _w(root, PAH / "program-alignment-health-decision-rules-1-17.md", FM +
       "- **DR1** no_change is the base rate.\n- **DR2** second.\n")
    _w(root, PAH / "program-alignment-health-decision-rules-18-30.md", FM +
       "- **DR18** eighteen.\n")
    _w(root, PAH / "program-alignment-health-decision-rules-31-40.md", FM +
       "- **DR31** the newest rule.\n")


def _tree_world(root, newest_heading="### 2026-12-01 -- world-count 9000"):
    _w(root, L1.with_suffix(".md"), FM + "# l1-taxonomy-health\n\nSummary paragraph.\n\n"
       "The dead-writer finding was RETRACTED; recorded so the next reviewer does not re-run it.\n\n"
       "## Decision Rules\n\n- Decision Rule 1: no_change is the base rate.\n"
       "- Decision Rule 18: run the lost-window join.\n\n## Verified Values\n\nnone\n")
    _w(root, L1 / "l1-taxonomy-health-assessments.md", FM +
       "### 2026-07-20 -- counter 4100\nold agent-relative entry\n\n"
       "### 2026-11-01 -- world-count 8600\nentry\n\n"
       "### 2026-11-15 -- world-count 8800\nentry\n\n" + newest_heading + "\nnewest entry\n")


def _run(root, ritual, *extra, ctx=(None, None, None, 200), monkeypatch=None, capsys=None):
    monkeypatch.setattr(fesr, "gather_context", lambda r: ctx)
    rc = fesr.main(["--ritual", ritual, "--world-dir", str(root), *extra])
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_program_passes_are_date_sorted_across_parts_and_child_notes(tmp_path):
    _program_world(tmp_path)
    res = fesr.build(tmp_path, "program", 3, None, None, None, None)
    assert [p["date"] for p in res["passes"]] == ["2026-11-21", "2026-11-10", "2026-11-01"]
    assert res["passes"][0]["source"].endswith("history-c/pass-85.md")
    res = fesr.build(tmp_path, "program", 5, None, None, None, None)
    assert [p["date"] for p in res["passes"]] == [
        "2026-11-21", "2026-11-10", "2026-11-01", "2026-09-17", "2026-09-04"]
    assert res["files_read"] == 3 and res["dated_sections"] == 5


def test_fenced_lines_do_not_end_a_pass(tmp_path):
    _program_world(tmp_path)
    p84 = [p for p in fesr.build(tmp_path, "program", 3, None, None, None, None)["passes"]
           if p["date"] == "2026-11-10"][0]
    assert "# not a heading" in p84["text"] and "tail of 84" in p84["text"]


def test_every_rules_child_is_read_and_highest_dr_counts_the_newest(tmp_path):
    _program_world(tmp_path)
    dr = fesr.build(tmp_path, "program", 3, None, None, None, None)["decision_rules"]
    assert [s["source"].rsplit("/", 1)[-1] for s in dr["sources"]] == [
        "program-alignment-health.md ## Decision Rules",
        "program-alignment-health-decision-rules-1-17.md",
        "program-alignment-health-decision-rules-18-30.md",
        "program-alignment-health-decision-rules-31-40.md"]
    assert dr["highest_dr"] == 31 and "the newest rule" in dr["text"]
    assert dr["text"].index("DR1**") < dr["text"].index("DR18") < dr["text"].index("DR31")
    assert dr["count"] == 4 and 3 in dr["missing"] and 31 not in dr["missing"]


def test_rules_children_sort_by_number_not_by_text(tmp_path):
    _program_world(tmp_path)
    _w(tmp_path, PAH / "program-alignment-health-decision-rules-100-110.md", FM + "- **DR100** late.\n")
    dr = fesr.build(tmp_path, "program", 3, None, None, None, None)["decision_rules"]
    assert dr["sources"][-1]["source"].endswith("decision-rules-100-110.md")
    assert dr["highest_dr"] == 100


def test_program_retractions_come_from_the_printed_passes_and_rules(tmp_path):
    _program_world(tmp_path)
    texts = [r["text"] for r in fesr.build(tmp_path, "program", 3, None, None, None, None)["retractions"]]
    assert any("RETRACTED here" in t for t in texts)
    assert any("already filed as g-1" in t for t in texts)
    assert not any("an old caveat" in t for t in texts)  # 09-04 is not one of the last three


def test_a_pass_tied_with_the_nth_is_kept(tmp_path):
    _program_world(tmp_path)
    _w(tmp_path, PAH / "program-alignment-health-assessment-history-b.md", FM +
       "### 2026-11-01 -- same-day pass\nx\n")
    dates = [p["date"] for p in fesr.build(tmp_path, "program", 3, None, None, None, None)["passes"]]
    assert dates == ["2026-11-21", "2026-11-10", "2026-11-01", "2026-11-01"]


def test_tree_reads_entries_rules_and_parent_retractions(tmp_path):
    _tree_world(tmp_path)
    res = fesr.build(tmp_path, "tree", 3, None, None, None, 200)
    assert [p["date"] for p in res["passes"]] == ["2026-12-01", "2026-11-15", "2026-11-01"]
    assert res["decision_rules"]["highest_dr"] == 18
    assert "Verified Values" not in res["decision_rules"]["text"]
    assert [r["text"][:24] for r in res["retractions"]] == ["The dead-writer finding "]


@pytest.mark.parametrize("stamp_count,flag", [(9203, True), (9150, False), (9200, True)])
def test_lost_window_join_against_cadence(tmp_path, stamp_count, flag):
    _tree_world(tmp_path)
    stamp = {"world_goals_count_at_last_fire": stamp_count, "fired_by": "agent-b",
             "timestamp": "2026-12-05T01:00:00"}
    lw = fesr.build(tmp_path, "tree", 3, stamp, stamp_count + 10, "agent-a", 200)["lost_window"]
    assert lw["entry_count"] == 9000 and lw["gap"] == stamp_count - 9000
    assert lw["fired_and_left_no_entry"] is flag and lw["stamp_by"] == "agent-b"


def test_a_counter_heading_is_unusable_for_the_join(tmp_path):
    _tree_world(tmp_path, newest_heading="### 2026-12-01 -- counter 4400")
    res = fesr.build(tmp_path, "tree", 3, {"world_goals_count_at_last_fire": 9300}, 9300, "a", 200)
    assert res["passes"][0]["counter_heading"] is True
    lw = res["lost_window"]
    assert lw["fired_and_left_no_entry"] is None and lw["gap"] is None
    assert "counter" in lw["reason"]


def test_no_stamp_leaves_the_join_unknown_not_continuous(tmp_path):
    _tree_world(tmp_path)
    lw = fesr.build(tmp_path, "tree", 3, None, None, None, 200)["lost_window"]
    assert lw["fired_and_left_no_entry"] is None and lw["reason"]


@pytest.mark.parametrize("by,stamp_count,world,dup", [
    ("agent-b", 9150, 9170, True),    # a sibling 20 goals ago
    ("agent-a", 9150, 9170, False),   # this agent's own fire
    ("agent-b", 9100, 9150, False),   # 50 goals ago is outside the window
])
def test_duplicate_cadence_is_a_sibling_within_50_goals(by, stamp_count, world, dup):
    lf = fesr.last_fire({"world_goals_count_at_last_fire": stamp_count, "fired_by": by,
                         "timestamp": "t"}, world, "agent-a")
    assert lf["duplicate_cadence"] is dup and lf["goals_since"] == world - stamp_count
    assert fesr.last_fire(None, 1, "a")["duplicate_cadence"] is None


def test_a_level_1_program_review_note_is_a_pass_and_sorts_by_number(tmp_path):
    """The per-pass practice since pass 110: a note whose title is a level-1
    `# Program-review pass N (agent, YYYY-MM-DD, ...)` heading. Before g-378-19501
    the reader kept only level-3 dated headings, so every such note was invisible
    and the last-three list went stale (passes 110-125 filed, 107-109 printed)."""
    _program_world(tmp_path)
    # newest note, filed as a level-1 title note under part c's directory
    _w(tmp_path, PAH / "program-alignment-health-assessment-history-c" / "pass-86.md", FM +
       "# Program-review pass 86 (gamma, 2026-11-22, no_change)\n\n"
       "## Findings\n\nbody 86, already filed as g-2.\n\n## HANDOFF for pass 87\n")
    res = fesr.build(tmp_path, "program", 3, None, None, None, None)
    # the level-1 note is the newest and prints first, ahead of the level-3 85
    assert [p["date"] for p in res["passes"]] == ["2026-11-22", "2026-11-21", "2026-11-10"]
    assert res["passes"][0]["pass_number"] == 86
    assert "body 86, already filed as g-2." in res["passes"][0]["text"]
    # the section runs to the end of the note: Findings and HANDOFF are body, not boundaries
    assert "## Findings" in res["passes"][0]["text"] and "HANDOFF for pass 87" in res["passes"][0]["text"]
    assert res["dated_sections"] == 6
    # retraction scan sees the level-1 note's paragraph now
    texts = [r["text"] for r in fesr.build(tmp_path, "program", 3, None, None, None, None)["retractions"]]
    assert any("already filed as g-2" in t for t in texts)


def test_pass_number_breaks_date_ties_for_level_1_notes(tmp_path):
    """Two notes numbered 121 on the same date (the real 121-echo/121-zeta shape):
    the cut never drops one of two same-number passes, and their order is stable
    by source name rather than by file position."""
    _program_world(tmp_path)
    _w(tmp_path, PAH / "program-alignment-health-assessment-history-c" / "pass-121-echo.md", FM +
       "# Program-review pass 121 (echo, 2026-12-19, act_later carried)\nbody 121 echo\n")
    _w(tmp_path, PAH / "program-alignment-health-assessment-history-c" / "pass-121-zeta.md", FM +
       "# Program-review pass 121 (zeta, 2026-12-19, act_later carried)\nbody 121 zeta\n")
    _w(tmp_path, PAH / "program-alignment-health-assessment-history-c" / "pass-122.md", FM +
       "# Program-review pass 122 (alpha, 2026-12-19, act_later carried)\nbody 122\n")
    res = fesr.build(tmp_path, "program", 3, None, None, None, None)
    # 122 first; both 121s kept (neither dropped by the cut)
    assert [p["date"] for p in res["passes"]] == ["2026-12-19", "2026-12-19", "2026-12-19"]
    assert [p["pass_number"] for p in res["passes"][:2]] == [122, 121]
    # stable order by source name within the tie (echo before zeta, newest-first)
    assert [p["source"].rsplit("/", 1)[-1] for p in res["passes"][1:3]] == \
        ["pass-121-zeta.md", "pass-121-echo.md"]


def test_a_level_3_pass_and_a_level_1_note_on_one_date_order_by_number(tmp_path):
    """A `### ` pass and a level-1 note can share a date (passes 137 and 136 on
    2026-12-26). The read used to crash, comparing an int with a str."""
    _program_world(tmp_path)
    # _program_world files pass 85 as a `### ` child note dated 2026-11-21
    notes = PAH / "program-alignment-health-assessment-history-c"
    _w(tmp_path, notes / "pass-86.md", FM +
       "# Program-review pass 86 (gamma, 2026-11-21, no_change)\nbody 86\n")
    _w(tmp_path, notes / "followup.md", FM + "### 2026-11-21 -- follow-up\nbody f\n")
    res = fesr.build(tmp_path, "program", 3, None, None, None, None)
    assert [p["date"] for p in res["passes"]] == ["2026-11-21"] * 3
    assert [p["text"].split("\n")[1] for p in res["passes"]] == \
        ["body 86", "body 85, already filed as g-1.", "body f"]


def test_a_level_1_note_without_a_date_or_wrong_prefix_is_not_a_pass(tmp_path):
    """Only `# Program-review pass` headings qualify: a level-1 heading without
    a date, and a level-1 heading with a different title, stay invisible."""
    _program_world(tmp_path)
    _w(tmp_path, PAH / "program-alignment-health-assessment-history-c" / "no-date.md", FM +
       "# Program-review pass (gamma, no date here)\nbody\n")
    _w(tmp_path, PAH / "program-alignment-health-assessment-history-c" / "other.md", FM +
       "# Some other heading 2026-11-25\nbody\n")
    res = fesr.build(tmp_path, "program", 3, None, None, None, None)
    assert [p["date"] for p in res["passes"]] == ["2026-11-21", "2026-11-10", "2026-11-01"]
    assert res["dated_sections"] == 5


def test_tree_ritual_ignores_level_1_headings(tmp_path):
    """The tree ritual's parsing is untouched: a level-1 heading in the tree
    assessments file is not a section, even if it says Program-review pass."""
    _tree_world(tmp_path)
    _w(tmp_path, L1 / "l1-taxonomy-health-assessments.md", FM +
       "# Program-review pass 999 (bogus, 2026-12-02)\n\n"
       "### 2026-12-01 -- world-count 9000\nnewest entry\n")
    res = fesr.build(tmp_path, "tree", 3, None, None, None, 200)
    assert [p["date"] for p in res["passes"]] == ["2026-12-01"]


def test_unreadable_part_exits_2_with_nothing_on_stdout(tmp_path, monkeypatch, capsys):
    _program_world(tmp_path)
    (tmp_path / PAH / "program-alignment-health-assessment-history-d.md").write_bytes(b"\xff\xfe### \x80")
    rc, out, err = _run(tmp_path, "program", monkeypatch=monkeypatch, capsys=capsys)
    assert rc == 2 and out == "" and "unreadable" in err


@pytest.mark.parametrize("ritual,breaker", [
    ("program", lambda r: [p.unlink() for p in (r / PAH).glob("*decision-rules-*")]
     + [(r / PAH.with_suffix(".md")).write_text("no rules\n")]),
    ("program", lambda r: [p.unlink() for p in (r / PAH).glob("*assessment-history-*.md")]),
    ("tree", lambda r: (r / L1 / "l1-taxonomy-health-assessments.md").write_text("no passes\n")),
    ("tree", lambda r: (r / L1 / "l1-taxonomy-health-assessments.md").unlink()),
])
def test_an_empty_or_missing_input_exits_2(tmp_path, monkeypatch, capsys, ritual, breaker):
    (_program_world if ritual == "program" else _tree_world)(tmp_path)
    breaker(tmp_path)
    rc, out, err = _run(tmp_path, ritual, monkeypatch=monkeypatch, capsys=capsys)
    assert rc == 2 and out == "" and "FAIL" in err


def test_pages_join_back_to_the_whole_read(tmp_path, monkeypatch, capsys):
    _program_world(tmp_path)
    full = fesr.render(fesr.build(tmp_path, "program", 3, None, None, None, None))
    pages, k = [], 1
    while True:
        rc, out, _ = _run(tmp_path, "program", "--max-bytes", "300", "--page", str(k),
                          monkeypatch=monkeypatch, capsys=capsys)
        assert rc == 0
        body, footer = out.rsplit("-- page ", 1)
        pages.append(body)
        if "Series complete." in footer:
            break
        assert "--max-bytes 300 " in footer and footer.endswith("--page {}\n".format(k + 1))
        k += 1
    assert k > 2 and "".join(pages) == full
    rc, out, err = _run(tmp_path, "program", "--max-bytes", "300", "--page", str(k + 1),
                        monkeypatch=monkeypatch, capsys=capsys)
    assert rc == 2 and out == "" and "out of range" in err


def test_json_output_carries_every_field(tmp_path, monkeypatch, capsys):
    _tree_world(tmp_path)
    rc, out, _ = _run(tmp_path, "tree", "--json", monkeypatch=monkeypatch, capsys=capsys,
                      ctx=({"world_goals_count_at_last_fire": 9203, "fired_by": "b"}, 9210, "a", 200))
    res = json.loads(out)
    assert rc == 0 and set(res) >= {"passes", "decision_rules", "retractions", "last_fire", "lost_window"}
    assert res["lost_window"]["fired_and_left_no_entry"] is True
    assert res["last_fire"]["duplicate_cadence"] is True


def test_wrapper_follows_the_repo_pattern():
    sh = (ROOT / "core" / "scripts" / "fresh-eyes-series-read.sh").read_text(encoding="utf-8")
    lines = sh.splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    for want in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/fresh-eyes-series-read.py" "$@"'):
        assert want in lines, want


@pytest.mark.parametrize("ritual", ["program", "tree"])
def test_each_phase_2_0_makes_the_call(ritual):
    text = (ROOT / ".claude" / "skills" / ("fresh-eyes-" + ritual) / "SKILL.md").read_text(encoding="utf-8")
    sec = text[text.index("# 2.0 PRIOR SERIES"):]
    sec = sec[:re.search(r"^# 2\.(?!0 PRIOR)", sec, re.M).start()]
    assert "Bash: bash core/scripts/fresh-eyes-series-read.sh --ritual " + ritual in sec


def test_the_prior_series_check_accepts_the_call_and_passes():
    """Run vlc `fresh-eyes-phase-2-0-prior-series-read` from the registry, as written
    (py -3 swapped for this interpreter), against the live skills."""
    spec = importlib.util.spec_from_file_location(
        "vcr", ROOT / "core" / "scripts" / "verify-check-registry.py")
    vcr = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "core" / "scripts"))
    spec.loader.exec_module(vcr)
    blocks = vcr.load_registry(ROOT / vcr.REGISTRY)
    head = [b for b in blocks if b["id"] == "fresh-eyes-phase-2-0-prior-series-read"]
    assert len(head) == 1
    # the command runs on past the indent-0 body lines (its indented Python lines
    # parse as prose), so take every line up to the blank that ends the row
    tail = []
    for b in blocks[head[0]["seq"] + 1:]:
        if not b["raw"].strip():
            break
        tail.append(b["raw"])
    cmd = (head[0]["raw"].split("):", 1)[1] + "".join(tail)).strip()
    assert "'fresh-eyes-series-read.sh'" in cmd
    cmd = cmd.replace("py -3 -c", '"{}" -c'.format(sys.executable), 1)
    p = subprocess.run([BASH, "-c", cmd], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert p.stdout.startswith("PASS"), p.stdout + p.stderr


def test_rules_without_numbers_render_without_a_highest(tmp_path):
    _tree_world(tmp_path)
    (tmp_path / L1.with_suffix(".md")).write_text(
        FM + "## Decision Rules\n\n- IF a THEN b — source: g-1\n", encoding="utf-8")
    res = fesr.build(tmp_path, "tree", 3, None, None, None, 200)
    assert res["decision_rules"]["highest_dr"] is None
    assert "no DR number found" in fesr.render(res).splitlines()[0]
    assert "- IF a THEN b" in fesr.render(res)
