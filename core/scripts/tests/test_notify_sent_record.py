"""notify-sent-record: /notify-user's post-send WM records, by script.

Pins the notification_log row, the verbatim blocker_id match over subject and
body (each blocker once; no id, no match), the escalation row shape, the
fail-open blocker part (unreadable slot or failed append never errors), the
required notification_log write (its failure exits 2), --dry-run writing
nothing, and that the skill calls the script. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("nsr", SCRIPTS / "notify-sent-record.py")
nsr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nsr)

BLOCKERS = [{"blocker_id": "blk-gpu-quota"}, {"blocker_id": "blk-dns"}, {"reason": "no id"},
            {"blocker_id": "blk-gpu-quota"}, "junk"]


def test_named_blockers():
    assert nsr.named_blockers(BLOCKERS, "Re: blk-dns", "still blocked on blk-gpu-quota") == \
        ["blk-gpu-quota", "blk-dns"]
    assert nsr.named_blockers(BLOCKERS, "hello", "nothing here") == []
    assert nsr.named_blockers(None, "blk-dns", "") == []


def _run_with(monkeypatch, blockers_rc=0, blockers=BLOCKERS, append_rc=None):
    writes = []

    def run(script, *args, stdin=None):
        if script == "wm-read.sh":
            return SimpleNamespace(returncode=blockers_rc, stdout=json.dumps(blockers), stderr="")
        writes.append((args[0], json.loads(stdin)))
        rc = (append_rc or {}).get(args[0], 0)
        return SimpleNamespace(returncode=rc, stdout="", stderr="refused" if rc else "")
    monkeypatch.setattr(nsr, "_run", run)
    return writes


def test_send_records(monkeypatch, capsys):
    writes = _run_with(monkeypatch)
    rc = nsr.main(["--category", "blocker", "--subject", "blk-dns down", "--message", "x",
                   "--sent-at", "2026-12-19T07:00:00"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["blockers_named"] == ["blk-dns"]
    assert writes[0] == ("notification_log", {"subject": "blk-dns down", "category": "blocker",
                                              "sent_at": "2026-12-19T07:00:00"})
    assert writes[1] == ("proactive_escalation_log", {
        "blocker_id": "blk-dns", "sent_at": "2026-12-19T07:00:00", "channel": "notify-user:blocker",
        "coverage": "named-in-outbound-notification"})


def test_fail_open_and_required_write(monkeypatch, capsys, tmp_path):
    _run_with(monkeypatch, blockers_rc=1)
    assert nsr.main(["--category", "c", "--subject", "blk-dns", "--message", "m"]) == 0
    assert json.loads(capsys.readouterr().out)["blockers_unreadable"] is True
    _run_with(monkeypatch, append_rc={"proactive_escalation_log": 1})
    assert nsr.main(["--category", "c", "--subject", "blk-dns", "--message", "m"]) == 0
    assert json.loads(capsys.readouterr().out)["escalation_failed"] == ["blk-dns"]
    _run_with(monkeypatch, append_rc={"notification_log": 1})
    assert nsr.main(["--category", "c", "--subject", "s", "--message", "m"]) == 2
    assert "notification_log append failed" in json.loads(capsys.readouterr().out)["error"]
    body = tmp_path / "body.md"
    body.write_text("about blk-gpu-quota")
    writes = _run_with(monkeypatch)
    assert nsr.main(["--category", "c", "--subject", "s", "--message-file", str(body), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["blockers_named"] == ["blk-gpu-quota"]
    assert writes == []


def test_skill_calls_the_script():
    skill = (REPO / ".claude/skills/notify-user/SKILL.md").read_text(encoding="utf-8")
    assert "bash core/scripts/notify-sent-record.sh --category" in skill
    assert "wm-append.sh proactive_escalation_log" not in skill
