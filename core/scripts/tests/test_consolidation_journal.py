"""Tests for consolidation-journal.py (aspirations-consolidate Steps 3-4: journal entry + WM archive)."""

import importlib.util
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SCRIPTS.parents[1]
SCRIPT = SCRIPTS / "consolidation-journal.py"
_spec = importlib.util.spec_from_file_location("consolidation_journal", SCRIPT)
cj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cj)

NOW = datetime(2026, 12, 18, 21, 5, 0)
SECRET = "BODY-TEXT-THAT-MUST-NOT-BE-ARCHIVED"


class FakeRuntime:
    """Stands in for wm-read.sh --json; never touches live working memory."""

    def __init__(self, wm=None, raw=None, rc=0):
        self.raw = raw if raw is not None else json.dumps(wm)
        self.rc = rc
        self.calls = []

    def __call__(self, cmd, stdin=None):
        self.calls.append(" ".join(str(c) for c in cmd))
        assert "wm-read.sh" in self.calls[-1], self.calls[-1]
        return self.rc, self.raw + "\n", "daemon down" if self.rc else ""


def wm(**slots):
    base = {
        "sensory_buffer": [{"obs": SECRET}, {"obs": "two"}, {"obs": "three"}],
        "conclusions": [{"id": "c1", "outcome": "wrong", "conclusion": SECRET},
                        {"id": "c2", "outcome": "correct"}, {"id": "c3", "outcome": None}],
        "known_blockers": [{"blocker_id": "b1", "reason": "store down"}],
        "loop_state": {"counted_goals_this_session": ["g-1-01", "g-1-02"], "goals_completed": 2},
        "active_context": {"summary": SECRET, "experience_refs": []},
        "session_goal": "ship   the\nthing",
        "active_hypothesis": None,
    }
    base.update(slots)
    return {"session_id": "session-7", "session_start": "2026-12-18T09:00:00",
            "encoding_queue": [{"x": SECRET}], "slots": base,
            "slot_meta": {"active_context": {"update_count": 3}}}


def run(tmp_path, fake, *argv, capsys):
    rc = cj.main(list(argv), run=fake, now=NOW, agent_dir=tmp_path)
    cap = capsys.readouterr()
    return rc, (json.loads(cap.out) if cap.out.strip() else None), cap.err


def day_file(tmp_path):
    return tmp_path / "journal" / "2026" / "12" / "2026-12-18.md"


def test_lean_run_writes_pinned_labels_with_sourced_counts(tmp_path, capsys):
    rc, out, _ = run(tmp_path, FakeRuntime(wm()), "--tier", "lean", "--reason", "fast path",
                     "--articles", "node-a, node-b", capsys=capsys)
    text = day_file(tmp_path).read_text(encoding="utf-8")
    assert rc == 0 and out["journal_file"] == str(day_file(tmp_path))
    # verify-learning rows 3681-3682 pin these labels.
    assert "## Consolidation — 2026-12-18 21:05" in text
    for line in ("Observations processed: 3", "Encoded to long-term: 0", "Discarded: 0",
                 "Flagged for review: 0", "Judgment quality: 3 conclusions, 1 wrong",
                 "Articles updated: [node-a, node-b]", "Triage: lean — fast path"):
        assert line in text, line
    assert "Context gaps detected" not in text


def test_full_run_without_counts_prints_na_not_zero(tmp_path, capsys):
    rc, out, _ = run(tmp_path, FakeRuntime(wm()), "--tier", "full", "--encoded", "4", capsys=capsys)
    text = day_file(tmp_path).read_text(encoding="utf-8")
    assert rc == 0
    assert "Encoded to long-term: 4" in text
    assert "Discarded: n/a" in text and "Flagged for review: n/a" in text
    assert "Articles updated: n/a" in text and "\nTriage: full\n" in text
    assert out["fields"]["discarded"] == "n/a"


def test_empty_articles_is_an_empty_list(tmp_path, capsys):
    run(tmp_path, FakeRuntime(wm()), "--tier", "full", "--articles", "", capsys=capsys)
    assert "Articles updated: []" in day_file(tmp_path).read_text(encoding="utf-8")


def test_archive_lists_keys_with_counts_and_no_slot_bodies(tmp_path, capsys):
    rc, out, _ = run(tmp_path, FakeRuntime(wm()), "--tier", "lean", capsys=capsys)
    text = day_file(tmp_path).read_text(encoding="utf-8")
    archive = text[text.index("## Working Memory Archive — 2026-12-18 21:05"):]
    assert rc == 0 and SECRET not in text
    for line in ("- encoding_queue: 1 item", "- session_id: session-7",
                 "- slots.sensory_buffer: 3 items", "- slots.active_context: 2 keys",
                 "- slots.active_hypothesis: null", "- slots.session_goal: ship the thing"):
        assert line in archive, line
    assert "slot_meta" not in archive
    assert out["archived_keys"] == len(re.findall(r"(?m)^- ", archive))


def test_carry_returns_what_later_steps_read_after_reset(tmp_path, capsys):
    _, out, _ = run(tmp_path, FakeRuntime(wm()), "--tier", "lean", capsys=capsys)
    assert out["carry"]["counted_goals_this_session"] == ["g-1-01", "g-1-02"]
    assert out["carry"]["known_blockers"] == [{"blocker_id": "b1", "reason": "store down"}]


def test_null_slots_count_as_empty(tmp_path, capsys):
    rc, out, _ = run(tmp_path, FakeRuntime(wm(sensory_buffer=None, conclusions=None, loop_state=None,
                                              known_blockers=None)), "--tier", "lean", capsys=capsys)
    text = day_file(tmp_path).read_text(encoding="utf-8")
    assert rc == 0 and "Observations processed: 0" in text and "0 conclusions, 0 wrong" in text
    assert out["carry"] == {"counted_goals_this_session": [], "known_blockers": []}


def test_long_scalar_is_truncated(tmp_path, capsys):
    run(tmp_path, FakeRuntime(wm(session_goal="x" * 500)), "--tier", "lean", capsys=capsys)
    line = [l for l in day_file(tmp_path).read_text(encoding="utf-8").splitlines()
            if l.startswith("- slots.session_goal:")][0]
    assert line.endswith("…") and len(line) < 150


def test_unreadable_wm_exits_2_and_writes_nothing(tmp_path, capsys):
    cases = [FakeRuntime(raw="", rc=1), FakeRuntime(raw="not json"), FakeRuntime(raw="{}"),
             FakeRuntime(wm(sensory_buffer={"oops": 1})), FakeRuntime(raw="[]")]
    for fake in cases:
        rc, out, err = run(tmp_path, fake, "--tier", "lean", capsys=capsys)
        assert rc == 2 and out is None and "nothing written" in err
    assert not (tmp_path / "journal").exists()


def test_second_run_same_day_appends_a_second_block(tmp_path, capsys):
    run(tmp_path, FakeRuntime(wm()), "--tier", "full", capsys=capsys)
    cj.main(["--tier", "lean"], run=FakeRuntime(wm()), now=datetime(2026, 12, 18, 23, 40), agent_dir=tmp_path)
    capsys.readouterr()
    text = day_file(tmp_path).read_text(encoding="utf-8")
    assert text.count("## Consolidation — 2026-12-18") == 2
    assert text.count("## Working Memory Archive — 2026-12-18") == 2
    assert "21:05" in text and "23:40" in text


def test_existing_day_file_is_appended_not_rewritten(tmp_path, capsys):
    f = day_file(tmp_path)
    f.parent.mkdir(parents=True)
    f.write_text("## 09:00 — Goal: earlier (g-1-01)\nOutcome: deep\n", encoding="utf-8")
    run(tmp_path, FakeRuntime(wm()), "--tier", "lean", capsys=capsys)
    assert f.read_text(encoding="utf-8").startswith("## 09:00 — Goal: earlier (g-1-01)\nOutcome: deep\n")


def test_read_back_miss_exits_3(tmp_path, capsys, monkeypatch):
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: "" if self.suffix == ".md" else real(self, *a, **k))
    rc, out, err = run(tmp_path, FakeRuntime(wm()), "--tier", "lean", capsys=capsys)
    assert rc == 3 and len(out["missing_on_read_back"]) == 2 and "read-back missed" in err


def test_reads_whole_wm_once(tmp_path, capsys):
    fake = FakeRuntime(wm())
    run(tmp_path, fake, "--tier", "lean", capsys=capsys)
    assert len(fake.calls) == 1 and fake.calls[0].endswith("wm-read.sh --json")


def test_wrapper_follows_repo_pattern():
    sh = SCRIPTS / "consolidation-journal.sh"
    lines = sh.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert lines[-5:] == [
        "set -euo pipefail",
        'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
        'cd "$PROJECT_ROOT"',
        'source "$CORE_ROOT/scripts/_platform.sh"',
        'exec python3 "$CORE_ROOT/scripts/consolidation-journal.py" "$@"',
    ]
    assert os.stat(sh).st_mode & stat.S_IXUSR


def test_both_copies_make_the_call():
    skill = (PROJECT_ROOT / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md").read_text(encoding="utf-8")
    steps = skill[skill.index("3. **MANDATORY**"):skill.index("5. Bash: wm-reset.sh")]
    assert "consolidation-journal.sh --tier {consolidation_tier}" in steps
    assert "4. **MANDATORY**" in steps and "Bash: wm-read.sh" not in steps
    hk = (PROJECT_ROOT / "core" / "config" / "consolidation-housekeeping.md").read_text(encoding="utf-8")
    hk_steps = hk[hk.index("## Step 3 [MANDATORY]"):hk.index("## Step 5: WM Reset")]
    assert "consolidation-journal.sh --tier lean" in hk_steps and "Bash: wm-read.sh" not in hk_steps
