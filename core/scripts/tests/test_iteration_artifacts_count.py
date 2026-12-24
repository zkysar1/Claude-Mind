"""iteration-artifacts-count: reasoning-bank entries a goal wrote since the anchor.

Pins the counting rule (goal stamp AND time bound), the window_full flag, the
read-failure exit, and that iteration-close.sh derives --artifacts-count only
when the caller passed none, only from a count above zero, and only from an
anchor that names the goal being closed.
"""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402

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


def _derive(tmp_path, checkpoint):
    """Run iteration-close.sh's two derive blocks, with stub counters that always answer 1."""
    text = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    start = text.index('    if [[ -z "$FINDINGS_COUNT" ]] && [[ -f')
    block = text[start:text.index("    local audit_args=(", start)]
    helper = re.search(r"^_own_goal_anchor\(\) \{.*?^\}\n", text, re.S | re.M)
    session, stubs = tmp_path / "agent" / "session", tmp_path / "stubs"
    session.mkdir(parents=True)
    stubs.mkdir()
    (session / "iteration-checkpoint.json").write_text(json.dumps(checkpoint), encoding="utf-8")
    (stubs / "iteration-artifacts-count.py").write_text("print('{\"count\": 1}')\n", encoding="utf-8")
    (stubs / "execution-diary.py").write_text(
        "print('[{\"entry_type\": \"finding\"}]')\n", encoding="utf-8")
    runner = tmp_path / "run.sh"
    runner.write_text("\n".join([
        "set -euo pipefail", '_winpath() { echo "$1"; }', helper.group(0) if helper else "",
        f'AGENT_DIR="{(tmp_path / "agent").as_posix()}"', f'SCRIPT_DIR="{stubs.as_posix()}"',
        "GOAL_ID=g-115-0099 FINDINGS_COUNT= ARTIFACTS_COUNT=", block,
        'echo "RESULT findings=$FINDINGS_COUNT artifacts=$ARTIFACTS_COUNT"', ""]),
        encoding="utf-8", newline="\n")
    out = subprocess.run(bash_cmd(runner), capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip().splitlines()[-1]


def test_the_derives_count_from_this_goals_anchor(tmp_path):
    cp = {"goal_id": "g-115-0099", "selected_at": SINCE}
    assert _derive(tmp_path, cp) == "RESULT findings=1 artifacts=1"


def test_the_derives_ignore_another_goals_anchor(tmp_path):
    # A worker closes a recurring goal while the agent-wide checkpoint still names the
    # reducer's goal: that time can predate the recurring goal's earlier runs.
    cp = {"goal_id": "g-200-01", "selected_at": SINCE}
    assert _derive(tmp_path, cp) == "RESULT findings= artifacts="
