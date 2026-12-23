"""Tests for light-precheck-checkpoint.py (blocked-sleep light-precheck decision)."""

import importlib.util
import json
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "light-precheck-checkpoint.py"
_spec = importlib.util.spec_from_file_location("light_precheck_checkpoint", SCRIPT)
lpc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lpc)

NOW = datetime(2026, 12, 18, 12, 0, 0)


class FakeRuntime:
    """Stands in for wm-read / wm-set / wm-append; never touches live working memory."""

    def __init__(self, blockers=None, cooldown=None, log=None, read_fail=(), set_rc=0, append_rc=0):
        self.slots = {"known_blockers": blockers, "cooldown_active": cooldown, "proactive_escalation_log": log}
        self.read_fail, self.set_rc, self.append_rc = set(read_fail), set_rc, append_rc
        self.sets, self.appends, self.reads = [], [], []

    def __call__(self, cmd, stdin=None):
        j = " ".join(cmd)
        if "wm-read.sh" in j:
            slot = cmd[cmd.index("--json") - 1]
            self.reads.append(slot)
            if slot in self.read_fail:
                return 1, "", "daemon down"
            return 0, json.dumps(self.slots[slot]) + "\n", ""
        if "wm-set.sh" in j:
            self.sets.append((cmd[-1], stdin))
            return self.set_rc, "", "refused" if self.set_rc else ""
        if "wm-append.sh" in j:
            self.appends.append((cmd[-1], json.loads(stdin)))
            return self.append_rc, "", "refused" if self.append_rc else ""
        raise AssertionError(j)


def blocker(bid="infra-x", resolution=None, **kw):
    d = {"blocker_id": bid, "reason": "service down", "detected_at": "2026-12-18T09:00:00",
         "unblocking_goal": "g-1-02", "resolution": resolution}
    d.update(kw)
    return d


def decide(fake, config=(True, 2.0), **kw):
    return lpc.decide(run=fake, now=NOW, config=config, **kw)


def test_all_resolved_resumes_and_clears_three_slots():
    fake = FakeRuntime(blockers=[blocker(resolution="cleared")])
    out = decide(fake)
    assert out["verdict"] == "resume"
    assert [s for s, _ in fake.sets] == ["blocked_sleep_until", "last_checkpoint_sleep", "cooldown_active"]
    assert all(v == "null" for _, v in fake.sets)


def test_no_blockers_resumes():
    assert decide(FakeRuntime(blockers=None))["verdict"] == "resume"


def test_cooldown_wake_stays_quiet_and_reads_no_log():
    fake = FakeRuntime(blockers=[blocker()], cooldown=True)
    out = decide(fake)
    assert out["verdict"] == "quiet_cooldown" and "proactive_escalation_log" not in fake.reads
    assert fake.sets == [("last_checkpoint_sleep", "null")]


def test_first_notification_is_due():
    out = decide(FakeRuntime(blockers=[blocker(), blocker("b2", resolution="x")]))
    assert out["verdict"] == "notify" and out["unresolved_count"] == 1
    assert out["unresolved"] == [{"id": "infra-x", "reason": "service down", "age_hours": 3.0, "unblocking_goal": "g-1-02"}]
    assert out["subject"] == "Still blocked — 1 active blocker(s), agent waiting"


def test_recent_notification_waits():
    log = [{"blocker_id": "_all_blocked", "sent_at": "2026-12-18T11:00:00"}]
    out = decide(FakeRuntime(blockers=[blocker()], log=log))
    assert out["verdict"] == "wait" and out["last_notified_at"] == "2026-12-18T11:00:00"


def test_latest_entry_counts_not_the_first():
    log = [{"blocker_id": "_all_blocked", "sent_at": "2026-12-18T11:30:00"},
           {"blocker_id": "_all_blocked", "sent_at": "2026-12-18T06:00:00"},
           {"blocker_id": "infra-x", "sent_at": "2026-12-18T01:00:00"}]
    assert decide(FakeRuntime(blockers=[blocker()], log=log))["verdict"] == "wait"


def test_old_notification_is_due_again_at_the_threshold():
    log = [{"blocker_id": "_all_blocked", "sent_at": "2026-12-18T10:00:00"}]
    assert decide(FakeRuntime(blockers=[blocker()], log=log))["verdict"] == "notify"


def test_b7_notify_off_waits():
    assert decide(FakeRuntime(blockers=[blocker()]), config=(False, 2.0))["verdict"] == "wait"


def test_legacy_blocker_names_are_read():
    b = {"id": "old-1", "failure_reason": "legacy", "created_at": "2026-12-18T11:00:00", "resolution": None}
    row = decide(FakeRuntime(blockers=[b]))["unresolved"][0]
    assert (row["id"], row["reason"], row["age_hours"]) == ("old-1", "legacy", 1.0)


def test_unreadable_blockers_is_error_and_writes_nothing():
    fake = FakeRuntime(read_fail={"known_blockers"})
    out = decide(fake)
    assert out["verdict"] == "error" and fake.sets == []


def test_unreadable_log_counts_as_never_notified():
    out = decide(FakeRuntime(blockers=[blocker()], read_fail={"proactive_escalation_log"}))
    assert out["verdict"] == "notify" and out["errors"]


def test_dry_run_writes_nothing():
    fake = FakeRuntime(blockers=[])
    out = decide(fake, dry_run=True)
    assert out["verdict"] == "resume" and out["dry_run"] and fake.sets == []


def test_failed_clear_is_reported():
    out = decide(FakeRuntime(blockers=[], set_rc=1))
    assert len(out["errors"]) == 3


def test_sent_appends_the_all_blocked_row():
    fake = FakeRuntime()
    out = lpc.sent(run=fake, now=NOW)
    assert out["recorded"] and fake.appends == [("proactive_escalation_log",
                                                 {"blocker_id": "_all_blocked", "sent_at": "2026-12-18T12:00:00"})]


def test_sent_dry_run_and_failure():
    fake = FakeRuntime(append_rc=1)
    assert lpc.sent(run=fake, now=NOW, dry_run=True)["recorded"] is False and fake.appends == []
    assert lpc.sent(run=fake, now=NOW)["error"] == "refused"


def test_config_is_read_from_aspirations_yaml(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("proactive_escalation:\n  blocker_age_hours: 4\n  b7_notify: false\n", encoding="utf-8")
    assert lpc.load_config(p) == (False, 4.0)
    assert lpc.load_config(tmp_path / "missing.yaml") == (True, 2.0)
    notify, age = lpc.load_config()  # the shipped config parses
    assert isinstance(notify, bool) and age > 0


# wake / clear: Branch B's entry (blocked-sleep-recovery-digest.md)

NOW_EPOCH = NOW.timestamp()
SLOTS = ["blocked_sleep_until", "last_checkpoint_sleep", "cooldown_active"]


def wake(until, flag, **kw):
    fake = FakeRuntime(**kw)
    fake.slots["last_checkpoint_sleep"] = flag
    return fake, lpc.wake(until, run=fake, now_epoch=NOW_EPOCH)


def test_midway_checkpoint_caps_the_resleep_and_writes_nothing():
    fake, out = wake("2026-12-18T12:15:00", "1")
    assert (out["case"], out["remaining_seconds"], out["sleep_seconds"]) == ("midway", 900, 600)
    assert fake.sets == []
    _, out = wake("2026-12-18T12:05:00Z", "1")
    assert (out["case"], out["sleep_seconds"]) == ("midway", 300)


def test_residual_when_not_a_checkpoint_or_little_time_left():
    fake, out = wake("2026-12-18T12:00:30", "0")
    assert (out["case"], out["remaining_seconds"]) == ("residual", 30) and fake.sets == []
    assert wake("2026-12-18T12:00:45", "1")[1]["case"] == "residual"
    assert wake("2026-12-18T12:00:45", None)[1]["checkpoint_flag"] == "0"


def test_expired_and_corrupt_clear_the_three_slots_once():
    for until, case in (("2026-12-18T11:00:00", "expired"), ("not-a-time", "corrupt"), ('"2026-12-18T12:00:00"', "expired")):
        fake, out = wake(until, "1")
        assert out["case"] == case and [s for s, _ in fake.sets] == SLOTS, until
    assert wake("garbage", "0")[1]["value"] == "garbage"


def test_wake_never_reads_the_timer_slot():
    fake, _ = wake("2026-12-18T12:15:00", "1")
    assert fake.reads == ["last_checkpoint_sleep"]


def test_unreadable_flag_counts_as_zero():
    fake, out = wake("2026-12-18T12:15:00", "1", read_fail={"last_checkpoint_sleep"})
    assert out["case"] == "residual" and out["errors"]


def test_clear_writes_each_slot_once_and_reports_failures():
    fake = FakeRuntime()
    assert lpc.clear(run=fake)["cleared"] == SLOTS and [s for s, _ in fake.sets] == SLOTS
    assert all(v == "null" for _, v in fake.sets)
    assert len(lpc.clear(run=FakeRuntime(set_rc=1))["errors"]) == 3
    fake = FakeRuntime()
    assert lpc.clear(run=fake, dry_run=True)["dry_run"] and fake.sets == []


def test_wake_needs_until():
    import pytest
    with pytest.raises(SystemExit):
        lpc.main(["wake"])
