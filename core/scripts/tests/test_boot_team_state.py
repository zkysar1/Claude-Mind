"""Tests for boot-team-state.py (boot Step 1.7). Injected runner, no live team state."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("bts", HERE.parent / "boot-team-state.py")
bts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bts)

TS = {"strategic_focus": {"primary": "ship v2", "set_by": "bravo", "acknowledged_by": ["bravo"]},
      "recent_completions": [{"goal_id": "g-%d" % i, "title": "t%d" % i, "completed_by": "a"} for i in range(5)],
      "active_blockers": [{"id": "b1"}, {"id": "b2"}]}
HO = {"count": 7, "ids": ["g-1", "g-2", "g-3", "g-4", "g-5"], "oldest_age_hours": 30.4,
      "top": [{"id": "g-1", "title": "first"}]}


class Fleet:
    def __init__(self, ts=TS, ts_rc=0, ho=HO, ho_rc=0, fail=()):
        self.ts, self.ts_rc, self.ho, self.ho_rc, self.fail = ts, ts_rc, ho, ho_rc, set(fail)
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script == "team-state-read.sh":
            return self.ts_rc, ("" if self.ts is None else json.dumps(self.ts)), "down" if self.ts_rc else ""
        if script == "status.sh":
            return self.ho_rc, ("" if self.ho_rc else json.dumps(self.ho)), ""
        return (1, "", "refused") if script in self.fail else (0, "", "")


def test_summary_lines_and_handoffs():
    r = bts.boot_team_state("alpha", Fleet())
    assert r["lines"][:4] == ["### Team State", "**Strategic Focus**: ship v2 (bravo)",
                              "**Recent**: g-2: t2 (a); g-3: t3 (a); g-4: t4 (a)", "**Blockers**: 2 active"]
    assert r["lines"][4] == "▸ 7 pending handoff(s) for you: g-1, g-2, g-3, g-4, g-5 (+2 more) (oldest: 30h)"
    assert r["lines"][5] == "    g-1: first" and r["handoffs_known"]


def test_acknowledges_focus_once():
    f = Fleet()
    assert bts.boot_team_state("alpha", f)["acknowledged"]
    assert ("team-state-update.sh", "--field", "strategic_focus.acknowledged_by", "--operation",
            "append", "--value", '"alpha"') in f.calls
    f = Fleet()
    assert not bts.boot_team_state("bravo", f)["acknowledged"]
    assert not any(c[0] == "team-state-update.sh" for c in f.calls)


def test_absent_team_state_initialises():
    f = Fleet(ts=None)
    r = bts.boot_team_state("alpha", f)
    assert r["initialised"] and "Team state: not initialized" in r["lines"]


def test_a_failed_read_does_not_initialise():
    f = Fleet(ts=None, ts_rc=3)
    r = bts.boot_team_state("alpha", f)
    assert not r["initialised"] and r["errors"] and not any(c[0] == "team-state-init.sh" for c in f.calls)


def test_failed_handoff_read_is_unknown_not_zero():
    r = bts.boot_team_state("alpha", Fleet(ho_rc=1))
    assert r["handoffs_known"] is False
    assert r["lines"][-1].startswith("▸ WARN: status.sh --field handoffs_inbound failed (rc=1)")


def test_zero_handoffs_print_nothing():
    r = bts.boot_team_state("alpha", Fleet(ho={"count": 0}))
    assert r["handoffs_known"] and not any("handoff" in l for l in r["lines"])


def test_row_without_title_names_the_goal_by_its_key_finding():
    """: the daemon writer (iteration-close.sh _append_recent_completion)
    carries key_finding and NO title; the boot's Recent line must name the goal by
    its finding instead of printing "None". Title rows keep the title (shape above).
    """
    ts = {"strategic_focus": {"primary": "p", "set_by": "bravo", "acknowledged_by": ["bravo"]},
          "recent_completions": [
              {"goal_id": "g-1-01", "completed_by": "alpha", "completed_at": "2026-12-25T09:00:00",
               "key_finding": "OUTCOME 1: MET — three clusters consolidated"},
              {"goal_id": "g-2-02", "completed_by": "bravo", "completed_at": "2026-12-25T10:00:00",
               "key_finding": "a finding with  messy   whitespace"},
              {"goal_id": "g-3-03", "completed_by": "charlie", "completed_at": "2026-12-25T11:00:00"}],
          "active_blockers": []}
    lines = bts.team_state_lines(ts)
    assert lines[2] == ("**Recent**: g-1-01: OUTCOME 1: MET — three clusters consolidated (alpha); "
                        "g-2-02: a finding with messy whitespace (bravo); "
                        "g-3-03: g-3-03 (charlie)")
    assert "None" not in lines[2]


def test_main_text_and_json(capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "bravo")
    assert bts.main([], run=Fleet()) == 0
    assert capsys.readouterr().out.startswith("### Team State\n")
    assert bts.main(["--json"], run=Fleet()) == 0
    assert json.loads(capsys.readouterr().out)["team_state"] is True
