"""iteration-artifacts-count: reasoning-bank entries a goal wrote since the anchor.

Pins the counting rule (goal stamp AND time bound), the window_full flag, the
read-failure exit, and that iteration-close.sh derives --artifacts-count only
when the caller passed none and only from a count above zero.
"""

import importlib.util
import json
import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "iteration_artifacts_count", SCRIPTS / "iteration-artifacts-count.py")
iac = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(iac)

SINCE = "2026-12-19T03:00:00"


def rb(i, created, origin=None, source=None):
    r = {"id": f"rb-{i}", "created": created}
    if origin is not None:
        r["origin_goal_id"] = origin
    if source is not None:
        r["source_goal"] = source
    return r


def test_counts_only_entries_stamped_with_the_goal_after_the_anchor():
    rows = [
        rb(1, "2026-12-19T03:10:00", origin="g-1-01"),
        rb(2, "2026-12-19T03:05:00", source="g-1-01"),
        rb(3, "2026-12-19T03:06:00", origin="g-2-01"),        # another goal
        rb(4, "2026-12-19T02:59:59", origin="g-1-01"),        # before the anchor
    ]
    out = iac.count(rows, "g-1-01", SINCE)
    assert out["count"] == 2
    assert out["ids"] == ["rb-1", "rb-2"]
    assert out["scanned"] == 4
    assert out["window_full"] is False


def test_an_earlier_run_of_a_recurring_goal_is_not_credited():
    rows = [rb(1, "2026-12-18T09:00:00", origin="g-1-01")]
    assert iac.count(rows, "g-1-01", SINCE)["count"] == 0


def test_space_separated_created_compares_as_iso():
    rows = [rb(1, "2026-12-19 03:30:00", origin="g-1-01")]
    assert iac.count(rows, "g-1-01", SINCE)["count"] == 1


def test_window_full_when_every_scanned_entry_is_after_the_anchor():
    rows = [rb(1, "2026-12-19T03:30:00", origin="g-2-01"),
            rb(2, "2026-12-19T03:20:00", origin="g-1-01")]
    out = iac.count(rows, "g-1-01", SINCE)
    assert out["window_full"] is True
    assert iac.count([], "g-1-01", SINCE)["window_full"] is False


def test_read_failure_exits_2_with_an_error(monkeypatch, capsys):
    def boom(n):
        raise RuntimeError("reasoning-bank-read exit 1: down")
    monkeypatch.setattr(iac, "read_recent", boom)
    assert iac.main(["--goal", "g-1-01", "--since", SINCE]) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["goal_id"] == "g-1-01" and "down" in out["error"]


def test_main_prints_the_count(monkeypatch, capsys):
    monkeypatch.setattr(iac, "read_recent",
                        lambda n: [rb(1, "2026-12-19T03:10:00", origin="g-1-01")])
    assert iac.main(["--goal", "g-1-01", "--since", SINCE]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1


def test_iteration_close_derives_only_when_absent_and_positive():
    text = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    m = re.search(r'if \[\[ -z "\$ARTIFACTS_COUNT" \]\].*?\n    fi\n', text, re.S)
    assert m, "the --artifacts-count derive block is missing"
    block = m.group(0)
    assert "iteration-artifacts-count.py" in block
    assert '[[ "$AC_DERIVED" -gt 0 ]]' in block
    assert "|| true" in block
    # the derive runs before the audit args are assembled
    assert text.index(block) < text.index("local audit_args=(")
