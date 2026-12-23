"""outcome-snapshot-save: /agent-completion-report Phase 4 step 3 as one command.

Every test uses temp files passed by --live and --snapshot; no agent or world
dir is read.
"""
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "outcome-snapshot-save.py"
CMD_SH = SCRIPTS / "outcome-snapshot-save.sh"
SKILL = REPO / ".claude" / "skills" / "agent-completion-report" / "SKILL.md"

spec = importlib.util.spec_from_file_location("outcome_snapshot_save", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def live_file(tmp_path, stamp="2026-12-19T09:00:00", age_s=7200):
    p = tmp_path / "outcome-metrics.yaml"
    p.write_text("version: 1\nupdated_at: '%s'\nmetrics: {}\n" % stamp, encoding="utf-8")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def test_saves_a_plain_copy_with_a_fresh_mtime(tmp_path):
    live = live_file(tmp_path)
    snap = tmp_path / "session" / "last-outcome-snapshot.yaml"
    rc, lines = m.save(live, snap)
    assert rc == 0 and lines[-1] == "OK: baseline saved"
    assert lines[0] == lines[1].replace("saved:", "live: ")
    assert snap.read_bytes() == live.read_bytes()
    assert snap.stat().st_mtime > live.stat().st_mtime + 3600


def test_missing_live_file_is_a_skip(tmp_path):
    rc, lines = m.save(tmp_path / "none.yaml", tmp_path / "snap.yaml")
    assert rc == 0 and lines[0].startswith("SKIP")
    assert not (tmp_path / "snap.yaml").exists()


def test_no_updated_at_is_a_mismatch(tmp_path):
    live = tmp_path / "outcome-metrics.yaml"
    live.write_text("version: 1\n", encoding="utf-8")
    rc, lines = m.save(live, tmp_path / "snap.yaml")
    assert rc == 1 and lines[-1].startswith("MISMATCH")


def test_an_old_mtime_on_the_copy_is_a_mismatch(tmp_path, monkeypatch):
    live = live_file(tmp_path)
    snap = tmp_path / "snap.yaml"

    def copy_keeping_mtime(src, dst):
        Path(dst).write_bytes(Path(src).read_bytes())
        st = os.stat(src)
        os.utime(dst, (st.st_atime, st.st_mtime))
    monkeypatch.setattr(m.shutil, "copyfile", copy_keeping_mtime)
    rc, lines = m.save(live, snap)
    assert rc == 1 and "old mtime" in lines[-1]


def test_a_copy_failure_is_a_mismatch(tmp_path, monkeypatch):
    live = live_file(tmp_path)

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(m.shutil, "copyfile", boom)
    rc, lines = m.save(live, tmp_path / "snap.yaml")
    assert rc == 1 and "disk full" in lines[0]


def test_main_with_explicit_paths(tmp_path, capsys):
    live = live_file(tmp_path)
    assert m.main(["--live", str(live), "--snapshot", str(tmp_path / "s.yaml")]) == 0
    assert capsys.readouterr().out.strip().endswith("OK: baseline saved")


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--snapshot" in proc.stdout


def test_skill_phase4_calls_the_command():
    text = SKILL.read_text(encoding="utf-8")
    step = text[text.index("3. Save outcome-metrics snapshot"):text.index("## Phase 5")]
    assert "bash core/scripts/outcome-snapshot-save.sh" in step
    assert "cp \"$WORLD_DIR/outcome-metrics.yaml\"" not in step
