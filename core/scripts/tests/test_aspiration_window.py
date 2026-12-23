"""Tests for aspiration-window.py (the completion report's aspiration window)."""

import importlib.util
import json
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "aspiration-window.py"
WRAPPER = ROOT / "core" / "scripts" / "aspiration-window.sh"
SKILL = ROOT / ".claude" / "skills" / "agent-completion-report" / "SKILL.md"

spec = importlib.util.spec_from_file_location("aspiration_window", SCRIPT)
aw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aw)


def asp(i, status="completed", completed_at=None, claimed=None, title=None):
    r = {"id": i, "title": title or "t " + i, "status": status}
    if completed_at is not None:
        r["completed_at"] = completed_at
    if claimed is not None:
        r["intent_satisfaction"] = {"claimed_at": claimed}
    return r


def summary_line(r):
    return "%s: %s [%s] (0 pending, 3 done of 3)" % (r["id"], r["title"], r["status"].upper())


def fake_run(stores, calls=None):
    """stores: {source: {"archive": [...] or (rc,out,err), "live": [...]}}."""
    def run(cmd):
        if calls is not None:
            calls.append(cmd)
        src = cmd[cmd.index("--source") + 1]
        st = stores.get(src, {})
        if "--archive" in cmd:
            val = st.get("archive", [])
            return val if isinstance(val, tuple) else (0, json.dumps(val, indent=2), "")
        if "--summary" in cmd:
            val = st.get("live", [])
            return val if isinstance(val, tuple) else (0, "\n".join(summary_line(r) for r in val), "")
        aid = cmd[cmd.index("--id") + 1]
        for r in st.get("live", []) if isinstance(st.get("live"), list) else []:
            if r["id"] == aid:
                return 0, json.dumps(r, indent=2), ""
        return 1, "", "not found"
    return run


SINCE = "2026-12-10T18:00:00"


def test_place_rules():
    s = aw._stamp(SINCE)
    assert aw.place(asp("a", completed_at="2026-12-11"), s) == ("in", "completed_at")
    assert aw.place(asp("a", completed_at="2026-12-09"), s) == ("out", "completed_at")
    assert aw.place(asp("a", completed_at="2026-12-10T19:00:00"), s) == ("in", "completed_at")
    assert aw.place(asp("a", completed_at="2026-12-10T17:59:59"), s) == ("out", "completed_at")
    assert aw.place(asp("a", completed_at="2026-12-10"), s) == ("boundary", None)
    assert aw.place(asp("a", completed_at="2026-12-10", claimed="2026-12-10T20:09:48"), s) == \
        ("in", "intent_satisfaction.claimed_at")
    assert aw.place(asp("a", completed_at="2026-12-10", claimed="2026-12-10T10:00:00"), s)[0] == "out"
    assert aw.place(asp("a", completed_at="2026-12-10", claimed="2026-12-10"), s)[0] == "boundary"
    assert aw.place(asp("a"), s) == ("unplaceable", None)
    assert aw.place(asp("a", completed_at=""), s) == ("unplaceable", None)


def test_date_only_since_has_no_boundary():
    s = aw._stamp("2026-12-10")
    assert aw.place(asp("a", completed_at="2026-12-10"), s)[0] == "in"
    assert aw.place(asp("a", completed_at="2026-12-10T00:00:01"), s)[0] == "in"
    assert aw.place(asp("a", completed_at="2026-12-09T23:59:59"), s)[0] == "out"


def test_zoned_timestamp_converted_to_utc():
    s = aw._stamp(SINCE)
    assert aw.place(asp("a", completed_at="2026-12-10T19:30:00+02:00"), s)[0] == "out"
    assert aw.place(asp("a", completed_at="2026-12-10T18:30:00Z"), s)[0] == "in"


def test_four_stores_archive_wins_and_live_lag_read_by_id():
    calls = []
    stores = {
        "world": {"archive": [asp("asp-1", completed_at="2026-12-11", title="from archive"),
                              asp("asp-2", status="retired")],
                  "live": [asp("asp-1", completed_at="2026-12-11", title="from live"),
                           asp("asp-3", completed_at="2026-12-12"),
                           asp("asp-4", status="active")]},
        "agent": {"archive": [], "live": [asp("asp-9", completed_at="2026-12-13")]},
    }
    out = aw.window(SINCE, run=fake_run(stores, calls))
    ids = [(r["source"], r["id"], r["store"]) for r in out["in_window"]]
    assert ids == [("agent", "asp-9", "live"), ("world", "asp-1", "archive"), ("world", "asp-3", "live")]
    assert out["in_window"][1]["title"] == "from archive"
    id_reads = [c[c.index("--id") + 1] for c in calls if "--id" in c]
    assert sorted(id_reads) == ["asp-3", "asp-9"]   # asp-1 is archived, asp-4 not completed
    assert out["errors"] == []


def test_selects_on_status_not_completed_at():
    stores = {"world": {"archive": [asp("asp-1", status="retired", completed_at="2026-12-11"),
                                    asp("asp-2")]}}
    out = aw.window(SINCE, run=fake_run(stores))
    assert out["counts"] == {"in": 0, "out": 0, "boundary": 0, "unplaceable": 1}


def test_counts_and_boundary_listed():
    stores = {"world": {"archive": [asp("asp-1", completed_at="2026-12-10"),
                                    asp("asp-2", completed_at="2026-12-01"),
                                    asp("asp-3", completed_at="2026-12-15"),
                                    asp("asp-4")]}}
    out = aw.window(SINCE, run=fake_run(stores))
    assert out["counts"] == {"in": 1, "out": 1, "boundary": 1, "unplaceable": 1}
    assert [r["id"] for r in out["boundary"]] == ["asp-1"]
    assert out["lifetime"] is False


def test_lifetime_places_every_dated_row_in():
    stores = {"world": {"archive": [asp("asp-1", completed_at="2020-01-01"), asp("asp-2")]}}
    out = aw.window(None, run=fake_run(stores))
    assert out["since"] is None and out["lifetime"] is True
    assert out["counts"]["in"] == 1 and out["counts"]["unplaceable"] == 1


def test_unparseable_since_places_nothing():
    calls = []
    out = aw.window("last tuesday", run=fake_run({}, calls))
    assert calls == [] and "unparseable" in out["errors"][0]


def test_unreadable_store_named_others_counted():
    stores = {"world": {"archive": (1, "", "daemon down"), "live": (1, "", "x")},
              "agent": {"archive": [asp("asp-5", completed_at="2026-12-11")]}}
    out = aw.window(SINCE, run=fake_run(stores))
    assert out["counts"]["in"] == 1
    assert any("world archive" in e for e in out["errors"])
    assert any("world summary" in e for e in out["errors"])


def test_non_json_archive_reported_with_bytes():
    stores = {"world": {"archive": (0, "not json", "")}}
    out = aw.window(SINCE, run=fake_run(stores))
    assert "not JSON (8 bytes)" in out["errors"][0]


def test_main_prints_one_json_line(capsys, monkeypatch):
    monkeypatch.setattr(aw, "default_run", fake_run({}))
    assert aw.main(["--since", SINCE]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["counts"]["in"] == 0


def test_wrapper_and_skill_call():
    assert WRAPPER.stat().st_mode & 0o111
    assert subprocess.run([BASH, "-n", WRAPPER.as_posix()]).returncode == 0
    text = SKILL.read_text(encoding="utf-8")
    step = text[text.index("2. Aspirations completed since last report"):
                text.index("3. Active aspirations progress")]
    assert "aspiration-window.sh" in step
    assert "completion-report-aspiration-window.md" in step
