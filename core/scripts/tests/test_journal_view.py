"""test_journal_view.py: the plain journal view file ().

A host names a file in JOURNAL_VIEW_FILE; journal-append.sh rewrites it after
each entry. The helper is tested directly, and the wiring through a sandbox copy
of journal-append.sh with stubbed index scripts.
"""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))
from _bash_helpers import BASH  # noqa: E402
import _journal_view as view  # noqa: E402

COPIED = ["journal-append.sh", "_paths.sh", "_platform.sh", "_value_framing.py", "_journal_view.py"]
TARGET = "journal/journal.md"


def _day_file(journal: Path, day: str, *entries: str) -> Path:
    path = journal / day[:4] / day[5:7] / f"{day}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"\n## {e}\nOutcome: routine\n" for e in entries), encoding="utf-8")
    return path


def test_view_starts_with_the_marker_and_lists_newest_first(tmp_path):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-01-30", "09:00 oldest", "10:00 older")
    _day_file(journal, "2026-02-02", "08:00 newer", "11:00 newest")
    text = view.render(journal)
    assert text.splitlines()[0] == view.MARKER
    order = [text.index(w) for w in ("# 2026-02-02", "newest", "newer", "# 2026-01-30", "older", "oldest")]
    assert order == sorted(order)
    assert text.count("# 2026-02-02") == 1


def test_only_dated_files_are_read(tmp_path):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 real")
    (journal / "2026" / "02" / "README.md").write_text("## not an entry\n", encoding="utf-8")
    text = view.render(journal)
    assert "real" in text and "not an entry" not in text


def test_text_before_the_first_entry_is_the_days_oldest(tmp_path):
    journal = tmp_path / "journal-src"
    path = _day_file(journal, "2026-02-02", "08:00 later")
    path.write_text("Opening note.\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    text = view.render(journal)
    assert text.index("later") < text.index("Opening note.")


def test_view_is_capped_and_cuts_the_entry_that_crosses_the_cap(tmp_path):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-02-02", *[f"{i:02d}:00 entry-{i} " + "x" * 400 for i in range(30)])
    text = view.render(journal)
    assert view.MAX_CHARS - view._MIN_CUT <= len(text) <= view.MAX_CHARS
    assert "entry-29 " in text and "entry-0 " not in text
    assert text.endswith("\u2026\n")


def test_one_oversized_newest_entry_still_shows(tmp_path):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 huge " + "y" * 20000)
    text = view.render(journal)
    assert len(text) == view.MAX_CHARS and "huge" in text


def test_no_entry_writes_nothing(tmp_path):
    journal = tmp_path / "journal-src"
    journal.mkdir()
    assert view.write_view(tmp_path, journal, TARGET)
    assert not (tmp_path / TARGET).exists()


def test_a_generated_view_is_rewritten(tmp_path):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 first")
    assert view.write_view(tmp_path, journal, TARGET) == ""
    _day_file(journal, "2026-02-03", "09:00 second")
    assert view.write_view(tmp_path, journal, TARGET) == ""
    text = (tmp_path / TARGET).read_text(encoding="utf-8")
    assert text.index("second") < text.index("first")
    assert sorted(p.name for p in (tmp_path / "journal").iterdir()) == ["journal.md"]


@pytest.mark.parametrize("existing", [b"# My journal\n\nHand written.\n", b"", b"\xef\xbb\xbf# bom\n"])
def test_an_unmarked_file_is_left_byte_identical(tmp_path, existing):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 generated")
    target = tmp_path / TARGET
    target.parent.mkdir()
    target.write_bytes(existing)
    assert "marker" in view.write_view(tmp_path, journal, TARGET)
    assert target.read_bytes() == existing


@pytest.mark.parametrize("target", [
    "research/journal.md", "Research/Journal.md", "./research/journal.md",
    "../outside.md", "journal/../../outside.md", "", "  ",
])
def test_refused_targets_write_nothing(tmp_path, target):
    root = tmp_path / "root"
    journal = root / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 generated")
    assert "refused" in view.write_view(root, journal, target)
    assert not (root / "research").exists() and not (tmp_path / "outside.md").exists()


def test_an_absolute_target_is_refused(tmp_path):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 generated")
    outside = tmp_path / "elsewhere.md"
    assert "refused" in view.write_view(tmp_path / "root", journal, str(outside))
    assert not outside.exists()


def test_a_directory_target_is_refused(tmp_path):
    journal = tmp_path / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 generated")
    (tmp_path / "journal").mkdir()
    assert "refused" in view.write_view(tmp_path, journal, "journal")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_parent_cannot_reach_research_journal_or_leave_the_root(tmp_path):
    root = tmp_path / "root"
    journal = root / "journal-src"
    _day_file(journal, "2026-02-02", "08:00 generated")
    (root / "research").mkdir()
    (root / "alias").symlink_to(root / "research", target_is_directory=True)
    (root / "away").symlink_to(tmp_path, target_is_directory=True)
    assert "refused" in view.write_view(root, journal, "alias/journal.md")
    assert "refused" in view.write_view(root, journal, "away/escaped.md")
    assert not (root / "research" / "journal.md").exists()
    assert not (tmp_path / "escaped.md").exists()


# -- the wiring in journal-append.sh -----------------------------------------

def _sandbox(tmp_path: Path) -> Path:
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in COPIED:
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    for name in ("journal-read.sh", "journal-merge.sh", "journal-add.sh"):
        body = "#!/usr/bin/env bash\necho '[]'\n" if name == "journal-read.sh" else "#!/usr/bin/env bash\ncat >/dev/null\n"
        (scripts / name).write_text(body, encoding="utf-8", newline="\n")
    return scripts


def _append(scripts: Path, tmp_path: Path, summary: str, target: str | None) -> subprocess.CompletedProcess:
    env = dict(os.environ, STORAGE_BACKEND="local", MIND_AGENT="testagent",
               MIND_WORLD=str(tmp_path / "world"), MIND_META=str(tmp_path / "meta"))
    env.pop("JOURNAL_VIEW_FILE", None)
    env.pop("MIND_SID", None)
    if target is not None:
        env["JOURNAL_VIEW_FILE"] = target
    result = subprocess.run(
        [BASH, scripts.joinpath("journal-append.sh").as_posix(), "--goal", "g-test-1",
         "--outcome-class", "routine", "--summary", summary],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert result.returncode == 0 and "[journal-append] ok" in result.stdout, result.stdout + result.stderr
    return result


def _day_files_written(tmp_path: Path) -> list[Path]:
    return list(tmp_path.glob(f"**/journal/*/*/{datetime.date.today().year}-*.md"))


def test_append_writes_the_named_view_newest_first(tmp_path):
    scripts = _sandbox(tmp_path)
    _append(scripts, tmp_path, "the first entry", TARGET)
    _append(scripts, tmp_path, "the second entry", TARGET)
    text = (tmp_path / TARGET).read_text(encoding="utf-8")
    assert text.splitlines()[0] == view.MARKER
    assert text.index("the second entry") < text.index("the first entry")
    assert len(text) <= view.MAX_CHARS and _day_files_written(tmp_path)


def test_append_without_the_variable_writes_no_view(tmp_path):
    scripts = _sandbox(tmp_path)
    _append(scripts, tmp_path, "an entry", None)
    assert _day_files_written(tmp_path)
    assert not (tmp_path / TARGET).exists() and not (tmp_path / "research").exists()


def test_append_never_overwrites_an_unmarked_file_or_writes_research_journal(tmp_path):
    scripts = _sandbox(tmp_path)
    target = tmp_path / TARGET
    target.parent.mkdir()
    target.write_bytes(b"# Hand written\n")
    result = _append(scripts, tmp_path, "an entry", TARGET)
    assert target.read_bytes() == b"# Hand written\n"
    assert "[journal-view] left" in result.stderr
    _append(scripts, tmp_path, "another entry", "research/journal.md")
    assert not (tmp_path / "research" / "journal.md").exists()
