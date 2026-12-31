"""Tests for completion-report.py: tmp session dirs and an injected runner; no digest or mail is sent."""
import importlib.util
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "completion-report.py"
spec = importlib.util.spec_from_file_location("completion_report", SCRIPT)
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)

NOW = datetime(2026, 12, 19, 16, 40, 0)


@pytest.fixture(autouse=True)
def _not_a_home(monkeypatch):
    """The close asks whether this Mind has a body: pinned, so the answer is not the box's."""
    monkeypatch.setattr(cr.body_manners, "body_present", lambda root=None: False)


def test_window_chain_order(tmp_path):
    (tmp_path / "handoff.yaml").write_text("session_start: '2026-12-17T08:00:00'\n")
    out = cr.window("a", now=NOW, session=tmp_path)
    assert out["since"] == "2026-12-17T08:00:00" and out["since_source"] == "handoff.session_start"
    (tmp_path / "last-report-timestamp").write_text("2026-12-18T09:00:00\n")
    out = cr.window("a", now=NOW, session=tmp_path)
    assert out["since_source"] == "last-report-timestamp" and out["hours"] == 31.7
    out = cr.window("a", "2026-12-19T00:00:00", now=NOW, session=tmp_path)
    assert out["since_source"] == "arg" and out["read_start"] == "2026-12-19T16:40:00"


def test_window_with_nothing_is_lifetime(tmp_path):
    out = cr.window("a", now=NOW, session=tmp_path)
    assert out == {"since": None, "since_source": "none", "label": "Lifetime",
                   "read_start": "2026-12-19T16:40:00", "hours": None}


class Runner:
    def __init__(self, session, digest_rc=0, notify_rc=0, html=True, goals=""):
        self.session, self.digest_rc, self.notify_rc, self.html = session, digest_rc, notify_rc, html
        self.goals = goals
        self.calls, self.stamp_at_build = [], None

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "completion-digest.sh":
            stamp = self.session / "last-report-timestamp"
            self.stamp_at_build = stamp.read_text() if stamp.exists() else None
            if self.digest_rc == 0:
                (self.session / "fleet-digest.md").write_text("# Fleet digest\n" * 20)
                (self.session / "fleet-digest.html").write_text("<html><body>x</body></html>" if self.html else "# md")
            return subprocess.CompletedProcess([], self.digest_rc, "", "boom" if self.digest_rc else "")
        if script == "aspirations-query.sh":
            return subprocess.CompletedProcess([], 0, self.goals, "")
        return subprocess.CompletedProcess([], self.notify_rc, "", "")


def test_close_builds_with_explicit_since_then_stamps_then_sends(tmp_path):
    (tmp_path / "last-report-timestamp").write_text("2026-12-18T09:00:00\n")
    r = Runner(tmp_path)
    out = cr.close("a", "2026-12-18T09:00:00", "2026-12-19T16:40:00", run=r, session=tmp_path, today="2026-12-19")
    assert r.stamp_at_build == "2026-12-18T09:00:00\n"  # stamp not yet rewritten when the digest builds
    assert (tmp_path / "last-report-timestamp").read_text() == "2026-12-19T16:40:00\n"
    d_args = r.calls[0][1]
    assert d_args[d_args.index("--since") + 1] == "2026-12-18T09:00:00"
    script, n_args = r.calls[1]
    assert script == "notify-user.sh"
    assert n_args[n_args.index("--category") + 1] == "user-digest"
    assert "--category" in n_args and "completion" not in n_args
    assert n_args[n_args.index("--subject") + 1] == "Fleet digest — 2026-12-19"
    assert "--builder-arg=--html-file" in n_args and "--builder-arg=--disproof-waived" in n_args
    assert f"--builder-arg={cr.WAIVER}" in n_args and "--allow-duplicate" not in n_args
    assert out["notify_rc"] == 0 and out["digest"]["html_ok"] and out["stamp_written"]


def test_lifetime_passes_read_start_minus_48h_never_the_fresh_stamp(tmp_path):
    r = Runner(tmp_path)
    cr.close("a", "lifetime", "2026-12-19T16:40:00", run=r, session=tmp_path)
    d_args = r.calls[0][1]
    assert d_args[d_args.index("--since") + 1] == "2026-12-17T16:40:00"


def test_failed_build_still_stamps_and_sends_nothing(tmp_path):
    r = Runner(tmp_path, digest_rc=1)
    out = cr.close("a", "lifetime", "2026-12-19T16:40:00", run=r, session=tmp_path)
    assert [c[0] for c in r.calls] == ["completion-digest.sh"]
    assert out["stamp_written"] and out["notify_rc"] is None and "boom" in out["digest"]["error"]


def test_rc_meanings_duplicate_override_and_no_html(tmp_path):
    out = cr.close("a", "lifetime", "2026-12-19T16:40:00", run=Runner(tmp_path, notify_rc=4), session=tmp_path)
    assert out["meaning"].startswith("duplicate") and not out["fallback_needed"]
    r = Runner(tmp_path, notify_rc=5, html=False)
    out = cr.close("a", "lifetime", "2026-12-19T16:40:00", allow_duplicate="a finding measured after it",
                   run=r, session=tmp_path)
    n_args = r.calls[1][1]
    assert out["fallback_needed"] and "--builder-arg=--html-file" not in n_args
    assert n_args[n_args.index("--allow-duplicate") + 1] == "a finding measured after it"


def test_an_open_notice_from_an_earlier_report_is_not_filed_twice(tmp_path):
    """A world without a transport files one notice goal per report, and the duplicate gate refuses a
    second one with the title of an open goal: the close says which goal holds it."""
    def close(goals):
        r = Runner(tmp_path, notify_rc=5, goals=goals)
        return cr.close("a", "lifetime", "2026-12-19T16:40:00", run=r, session=tmp_path), r

    done = {"goal_id": "g-001-11", "title": cr.NOTICE_TITLE, "status": "completed"}
    out, r = close(json.dumps([done, {**done, "goal_id": "g-001-13", "status": "pending"}]))
    assert r.calls[-1] == ("aspirations-query.sh", ("--title-contains", cr.NOTICE_TITLE))
    assert out["notify_rc"] == 5 and not out["fallback_needed"] and "g-001-13 is still open" in out["meaning"]
    for goals in (json.dumps([done]), "[]", "", "not json"):
        assert close(goals)[0]["fallback_needed"], goals
    skill = (SCRIPT.parents[2] / ".claude/skills/agent-completion-report/SKILL.md").read_text()
    assert cr.NOTICE_TITLE in skill and "`fallback_needed: true`" in skill


def test_in_a_home_no_goal_stands_in_for_the_mail(tmp_path, monkeypatch):
    """A home has no transport and nobody there reads a goal as a notice: 17 were filed in eight days ()."""
    monkeypatch.setattr(cr.body_manners, "body_present", lambda root=None: True)
    r = Runner(tmp_path, notify_rc=5)
    out = cr.close("a", "lifetime", "2026-12-19T16:40:00", run=r, session=tmp_path)
    assert out["notify_rc"] == 5 and not out["fallback_needed"]
    assert "in a home" in out["meaning"] and "file none" in out["meaning"] and out["digest"]["md"] in out["meaning"]
    assert [c[0] for c in r.calls] == ["completion-digest.sh", "notify-user.sh"]  # no look for an open notice
    for rc in (0, 4):  # only the missing transport is answered differently there
        out = cr.close("a", "lifetime", "2026-12-19T16:40:00", run=Runner(tmp_path, notify_rc=rc), session=tmp_path)
        assert out["meaning"] == cr.MEANING[rc] and not out["fallback_needed"]


def test_bad_args(tmp_path):
    assert cr.main(["close", "--agent", "a", "--since", "nope", "--read-start", "2026-12-19T16:40:00"]) == 2
    assert cr.main(["window", "--agent", "a", "--since", "nope"]) == 2
    assert cr.main([]) == 2


def test_the_skill_names_the_script():
    skill = (SCRIPT.parents[2] / ".claude/skills/agent-completion-report/SKILL.md").read_text()
    assert "completion-report.sh window" in skill and "completion-report.sh close" in skill


# ---- gather (Phase 2): an injected runner, tmp dirs, a fake clock; no wrapper runs except the
# process-group test, which runs a throwaway script under tmp_path ----

SINCE = "2026-12-18T09:00:00"
PACKET = {"goals_completed": ["g-1", "g-2", "g-3", "g-9"], "by_aspiration": [
    {"asp_id": "asp-1", "goals": [{"id": "g-1", "recurring": True}, {"id": "g-2", "recurring": False}]},
    {"asp_id": "asp-2", "goals": [{"id": "g-3", "recurring": True}, {"id": "g-1", "recurring": True}]}]}


class Reads:
    """Answers each read like its script; `fail` maps a step's script+first arg to (rc, out, err)."""

    def __init__(self, fail=None, big=""):
        self.calls, self.fail, self.big = [], fail or {}, big

    def __call__(self, script, args, timeout, env):
        self.calls.append((script, tuple(args), timeout, env.get("MIND_AGENT")))
        tag = f"{script} {args[0]}" if args else script
        if tag in self.fail:
            return self.fail[tag]
        if script == "recent-completions-packet.sh" and args[0] == "--journal":
            return 0, json.dumps(PACKET), ""
        if script == "goal-selector.sh":
            return 0, json.dumps({"bottlenecks": [], "pad": self.big}), ""
        if script in ("grant-use.sh", "aspirations-read.sh"):
            return 0, "plain text report\n", ""
        return 0, json.dumps({"count": 3}), ""


def _gather(tmp_path, since=SINCE, reads=None, outcome=True, snapshot=True, **kw):
    world, session = tmp_path / "world", tmp_path / "session"
    world.mkdir(exist_ok=True)
    session.mkdir(exist_ok=True)
    if outcome:
        (world / "outcome-metrics.yaml").write_text("version: 1\n")
    if snapshot:
        (session / "last-outcome-snapshot.yaml").write_text("version: 1\n")
    reads = reads or Reads()
    out = cr.gather("a", since, out_dir=tmp_path / "scratch", run=reads, session=session, world_dir=world, **kw)
    return out, reads


def test_gather_runs_the_eighteen_reads_in_the_skills_order_with_its_arguments(tmp_path):
    out, reads = _gather(tmp_path)
    assert list(out["steps"]) == [
        "1_completions", "2_aspirations", "3_active_aspirations", "4_hypotheses", "5_accuracy", "6_tree",
        "7_guardrails", "7_reasoning_bank", "7_pattern_signatures", "8_pending_questions", "8_user_goals",
        "9_blocked", "10_board", "11_health", "12_outcome_metrics", "12_outcome_delta", "13_recurring_hits",
        "14_grant_uses"]
    called = [(s, a) for s, a, _t, _e in reads.calls]
    assert called[:14] == [
        ("recent-completions-packet.sh", ("--journal", "--include-recurring", "--since", SINCE)),
        ("aspiration-window.sh", ("--since", SINCE)), ("aspirations-read.sh", ("--summary",)),
        ("pipeline-read.sh", ("--resolved-since", SINCE)), ("pipeline-read.sh", ("--accuracy",)),
        ("tree-read.sh", ("--stats",)), ("guardrails-read.sh", ("--count",)),
        ("reasoning-bank-read.sh", ("--count",)), ("pattern-signatures-read.sh", ("--count",)),
        ("pending-questions-read.sh", ("--status", "pending")),
        ("recent-completions-packet.sh", ("--user-goals", "--since", SINCE)), ("goal-selector.sh", ("blocked",)),
        ("board-window.sh", ("--since", SINCE)), ("system-health-metrics.sh", ())]
    script, args = called[14]
    assert script == "outcome_source_delta.py" and args[0] == "--now" and args[1].endswith("outcome-metrics.yaml")
    assert args[args.index("--prior") + 1].endswith("last-outcome-snapshot.yaml")
    assert args[args.index("--since") + 1] == SINCE and args[args.index("--goals-completed") + 1] == "4"
    # step 13 gets the window's recurring ids from step 1, once each, in order
    assert called[15] == ("recurring-hit-rates.sh", ("g-1", "g-3"))
    assert called[16] == ("grant-use.sh", ("report", "--since", SINCE))
    assert all(agent == "a" for *_x, agent in reads.calls)
    assert out["failed"] == [] and out["skipped"] == []
    assert out["steps"]["7_guardrails"]["out"] == {"count": 3}
    assert out["steps"]["14_grant_uses"] == {**out["steps"]["14_grant_uses"], "status": "ok",
                                             "out": "plain text report\n"}


def test_gather_lifetime_skips_1_4_and_13_and_passes_no_since(tmp_path):
    out, reads = _gather(tmp_path, since="lifetime", snapshot=False)
    assert out["skipped"] == ["1_completions", "4_hypotheses", "13_recurring_hits"]
    called = {s: a for s, a, _t, _e in reads.calls}
    assert called["aspiration-window.sh"] == () and called["board-window.sh"] == ()
    assert called["grant-use.sh"] == ("report",)
    assert called["recent-completions-packet.sh"] == ("--user-goals",)
    delta = called["outcome_source_delta.py"]
    assert "--prior" not in delta and "--since" not in delta and "--goals-completed" not in delta
    assert "divergence is null" in out["steps"]["12_outcome_delta"]["note"]


def test_a_failed_read_keeps_its_rc_and_stderr_and_the_others_still_run(tmp_path):
    reads = Reads(fail={"pipeline-read.sh --accuracy": (1, "", "daemon said 500"),
                        "goal-selector.sh blocked": ("timeout", "partial", "[gather] killed after its 240 s timeout")})
    out, reads = _gather(tmp_path, reads=reads)
    acc, blocked = out["steps"]["5_accuracy"], out["steps"]["9_blocked"]
    assert acc["status"] == "failed" and acc["rc"] == 1 and acc["err"] == "daemon said 500" and acc["out"] == ""
    assert blocked["status"] == "failed" and blocked["rc"] == "timeout" and blocked["out"] == "partial"
    assert blocked["timeout_s"] == cr.SLOW_TIMEOUT_S
    assert out["failed"] == ["5_accuracy", "9_blocked"] and out["stderr"] == ["5_accuracy", "9_blocked"]
    assert len(reads.calls) == 17 and out["steps"]["14_grant_uses"]["status"] == "ok"


def test_non_json_where_a_step_reads_json_is_failed_never_an_empty_value(tmp_path):
    reads = Reads(fail={"guardrails-read.sh --count": (0, "", ""),
                        "board-window.sh --since": (0, "Traceback: half a line", ""),
                        "tree-read.sh --stats": (0, "nodes: 12", "")})
    out, _ = _gather(tmp_path, reads=reads)
    g, b, t = out["steps"]["7_guardrails"], out["steps"]["10_board"], out["steps"]["6_tree"]
    assert g["status"] == "failed" and "not JSON" in g["parse_error"] and g["out"] == ""
    assert b["status"] == "failed" and b["out"] == "Traceback: half a line"
    assert t["status"] == "ok" and t["out"] == "nodes: 12"  # step 6 is read as given, JSON or not
    assert out["failed"] == ["7_guardrails", "10_board"]


def test_a_failed_step_1_skips_13_and_leaves_12s_goal_count_out(tmp_path):
    reads = Reads(fail={"recent-completions-packet.sh --journal": (2, "", "journal reader failed")})
    out, reads = _gather(tmp_path, reads=reads)
    assert out["steps"]["1_completions"]["rc"] == 2 and "1_completions" in out["failed"]
    s13 = out["steps"]["13_recurring_hits"]
    assert s13["status"] == "skipped" and "step 1 is failed (rc 2)" in s13["reason"]
    delta = [a for s, a, _t, _e in reads.calls if s == "outcome_source_delta.py"][0]
    assert "--goals-completed" not in delta
    assert "recurring-hit-rates.sh" not in [s for s, *_x in reads.calls]


def test_no_outcome_file_skips_the_delta(tmp_path):
    out, reads = _gather(tmp_path, outcome=False)
    assert out["steps"]["12_outcome_metrics"]["out"] == "absent"
    assert out["steps"]["12_outcome_delta"]["status"] == "skipped"
    assert "outcome_source_delta.py" not in [s for s, *_x in reads.calls]
    out = cr.gather("a", SINCE, out_dir=tmp_path / "s2", run=Reads(), session=tmp_path, world_dir="")
    assert out["steps"]["12_outcome_metrics"]["out"] == "absent" and "WORLD_DIR" in out["steps"]["12_outcome_metrics"]["err"]


def test_a_large_output_is_kept_whole_in_a_file_and_small_ones_inline(tmp_path):
    big = "x" * (cr.INLINE_MAX * 3)
    out, _ = _gather(tmp_path, reads=Reads(big=big))
    s9 = out["steps"]["9_blocked"]
    assert "out" not in s9 and s9["out_bytes"] > cr.INLINE_MAX
    kept = (Path(cr.PROJECT_ROOT) / s9["out_file"]) if not Path(s9["out_file"]).is_absolute() else Path(s9["out_file"])
    assert json.loads(kept.read_text())["pad"] == big
    assert kept.parent.name.startswith("completion-gather-") and kept.parent.parent == tmp_path / "scratch"
    again, _ = _gather(tmp_path)  # a second run never reuses the first run's folder
    assert again["dir"] != out["dir"]


def test_reads_not_reached_inside_the_budget_are_failed_not_run(tmp_path):
    ticks = iter(range(0, 10000, 100))
    out, reads = _gather(tmp_path, clock=lambda: next(ticks), budget=450)
    not_run = [k for k, v in out["steps"].items() if v.get("rc") == "not run"]
    assert not_run and not_run == out["failed"] and len(reads.calls) < 17
    assert all("budget was spent" in out["steps"][k]["err"] for k in not_run)
    assert all(c[2] <= cr.STEP_TIMEOUT_S for c in reads.calls if c[0] != "goal-selector.sh")


def test_the_real_runner_kills_the_whole_process_group_on_timeout(tmp_path):
    child = tmp_path / "slow.py"
    child.write_text("import subprocess, sys\nprint('started', flush=True)\n"
                     "subprocess.Popen(['sleep', '30']).wait()\n")
    import time as _t
    t0 = _t.monotonic()
    rc, out, err = cr._run_step(str(child), [], 1, dict(cr.os.environ))
    assert rc == "timeout" and "started" in out and "1 s timeout" in err
    assert _t.monotonic() - t0 < 15


def test_gather_cli_exit_codes(tmp_path, monkeypatch):
    monkeypatch.setattr(cr, "_run_step", Reads(fail={"tree-read.sh --stats": (1, "", "boom")}))
    assert cr.main(["gather", "--agent", "a", "--since", SINCE, "--out-dir", str(tmp_path)]) == 1
    monkeypatch.setattr(cr, "_run_step", Reads())
    assert cr.main(["gather", "--agent", "a", "--since", "lifetime", "--out-dir", str(tmp_path)]) == 0
    assert cr.main(["gather", "--agent", "a", "--since", "nope", "--out-dir", str(tmp_path)]) == 2
    monkeypatch.delenv("MIND_SID", raising=False)
    assert cr.main(["gather", "--agent", "a", "--since", SINCE]) == 2


def test_the_skill_makes_one_gather_call_and_keeps_each_steps_line():
    skill = (SCRIPT.parents[2] / ".claude/skills/agent-completion-report/SKILL.md").read_text()
    phase = skill[skill.index("## Phase 2: Gather Delta Data"):skill.index("## Phase 3")]
    head = phase[:phase.index("1. Goals completed since last report")]
    assert "Bash: bash core/scripts/completion-report.sh gather --since" in head and "600000" in head
    for line in ("recent-completions-packet.sh --journal", "aspiration-window.sh", "aspirations-read.sh --summary",
                 "pipeline-read.sh --resolved-since", "pipeline-read.sh --accuracy", "tree-read.sh --stats",
                 "guardrails-read.sh --count", "reasoning-bank-read.sh --count", "pattern-signatures-read.sh --count",
                 "pending-questions-read.sh --status pending", "recent-completions-packet.sh --user-goals",
                 "goal-selector.sh blocked", "board-window.sh", "system-health-metrics.sh", "outcome-metrics.yaml",
                 "outcome_source_delta.py", "recurring-hit-rates.sh", "grant-use.sh report"):
        assert f"core/scripts/{line}" in phase or line in phase, line
        assert line.split(" ")[0].split(".")[0] in SCRIPT.read_text(), line
    assert "2,106,400 bytes" not in skill and "2,106,400 bytes" in SCRIPT.read_text()  # step 7's why moved
    assert "Do NOT reintroduce a line count" in phase
    assert "## Return Protocol" in skill


def test_gather_writes_its_index_to_the_run_folder(tmp_path):
    out, _ = _gather(tmp_path)
    run_dir = Path(out["dir"]) if Path(out["dir"]).is_absolute() else Path(cr.PROJECT_ROOT) / out["dir"]
    assert json.loads((run_dir / "index.json").read_text(encoding="utf-8")) == out and "index_error" not in out


def test_a_failed_index_write_is_named_and_changes_nothing_else(tmp_path, monkeypatch):
    real = Path.write_text

    def refuse(self, text, *a, **kw):
        if self.name == "index.json":
            raise OSError("disk full")
        return real(self, text, *a, **kw)

    monkeypatch.setattr(Path, "write_text", refuse)
    out, _ = _gather(tmp_path)
    assert out["index_error"] == "index.json not written: disk full"
    assert out["failed"] == [] and len(out["steps"]) == 18
