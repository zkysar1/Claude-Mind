"""reflect-triggers.py: what /reflect Steps 0.3, 0.35 and 0.36 decide.

Every test writes its own strategy file under tmp_path and passes --path, so
no live meta store is read or written.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "reflect-triggers.py"
SKILL = ROOT / ".claude" / "skills" / "reflect" / "SKILL.md"

_spec = importlib.util.spec_from_file_location("reflect_triggers", SCRIPT)
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)


def seed_strategy():
    """The shipped seed: core/config/meta.yaml initial_state.reflection_strategy."""
    meta = yaml.safe_load((ROOT / "core" / "config" / "meta.yaml").read_text(encoding="utf-8"))
    return meta["initial_state"]["reflection_strategy"]


def write(tmp_path, data):
    p = tmp_path / "reflection-strategy.yaml"
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return p


def run(path, *flags):
    out = subprocess.run([sys.executable, str(SCRIPT), "--path", str(path), "--json", *flags],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_seed_without_goal_context_skips_reviews_and_depth(tmp_path):
    rep = run(write(tmp_path, seed_strategy()))
    assert rep["status"] == "ok"
    assert rep["depth"]["status"] == "no_goal_context"
    assert rep["reviews"]["adversarial_review"]["status"] == "no_goal_context"
    assert rep["reviews"]["two_pass_review"]["status"] == "no_goal_context"
    assert rep["types_with_data"] == {}  # the seed's totals are all 0
    assert rep["advisory"]["depth_allocation"] == {"episode": 0.6, "pattern": 0.3, "strategic": 0.1}


def test_adversarial_fires_on_substring_and_file_count(tmp_path):
    data = seed_strategy()
    data["adversarial_review"]["times_fired"] = 4
    rep = run(write(tmp_path, data), "--category", "framework", "--text",
              "Fix the Session-Binding release path", "--files-touched", "3")
    adv = rep["reviews"]["adversarial_review"]
    assert adv["fired"] is True and adv["matched"] == "session-binding"
    assert adv["times_fired_next"] == 5
    assert adv["protocol"] == data["adversarial_review"]["protocol"]
    # The same goal touches no two-pass substring.
    assert rep["reviews"]["two_pass_review"]["fired"] is False


def test_review_needs_min_files(tmp_path):
    rep = run(write(tmp_path, seed_strategy()), "--text", "drain the temp queue", "--files-touched", "1")
    tp = rep["reviews"]["two_pass_review"]
    assert tp["matched"] == "drain" and tp["fired"] is False and "protocol" not in tp


def test_first_matching_substring_wins_in_list_order(tmp_path):
    data = seed_strategy()
    data["two_pass_review"]["triggers"]["category_substrings"] = ["purge", "cleanup"]
    rep = run(write(tmp_path, data), "--text", "cleanup then purge", "--files-touched", "2")
    assert rep["reviews"]["two_pass_review"]["matched"] == "purge"


def test_depth_multiplier_rules_and_cap(tmp_path):
    p = write(tmp_path, seed_strategy())
    assert run(p, "--files-touched", "0")["depth"]["multiplier"] == 1.0
    assert run(p, "--surprise", "8", "--files-touched", "0")["depth"]["multiplier"] == 1.5
    assert run(p, "--surprise", "7", "--files-touched", "0")["depth"]["multiplier"] == 1.0
    # 1.5 * 1.25 = 1.875, then * 1.25 = 2.34 -> capped at 2.0
    d = run(p, "--surprise", "9", "--episodes", "2", "--priority", "high", "--files-touched", "0")["depth"]
    assert d["multiplier"] == 2.0 and d["cap"] == 2.0 and len(d["reasons"]) == 3


def test_disabled_scale_rule_is_ignored(tmp_path):
    data = seed_strategy()
    data["adaptive_depth"]["scale_on_surprise"] = False
    assert run(write(tmp_path, data), "--surprise", "9", "--files-touched", "0")["depth"]["multiplier"] == 1.0


def test_types_with_data_and_roi_tail(tmp_path):
    data = seed_strategy()
    data["reflection_effectiveness_by_type"]["spark"] = {"total": 3, "effective": 2, "rate": 0.67}
    data["reflection_effectiveness_by_type"]["execution"] = {"total": 2, "effective": 2, "rate": 1.0}
    data["roi_history"] = [{"date": "2026-12-0%d" % i, "roi": i, "note": "n%d" % i} for i in range(1, 6)]
    rep = run(write(tmp_path, data))
    assert rep["types_with_data"] == {"spark": {"total": 3, "effective": 2, "rate": 0.67}}
    assert rep["roi_history_total"] == 5
    assert [e["note"] for e in rep["roi_recent"]] == ["n3", "n4", "n5"]


def test_absent_file_and_corrupt_file(tmp_path):
    rep = run(tmp_path / "missing.yaml")
    assert rep["status"] == "absent" and rep["reviews"]["adversarial_review"]["status"] == "absent"
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [unclosed\n", encoding="utf-8")
    out = subprocess.run([sys.executable, str(SCRIPT), "--path", str(bad)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 2 and "cannot parse" in out.stderr


def test_text_report_names_fired_review_and_next_counter(tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), "--path", str(write(tmp_path, seed_strategy())),
                          "--text", "hook ordering", "--files-touched", "2"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0
    assert "adversarial_review (Step 0.35): FIRED (matched hook, files 2 of min 2" in out.stdout
    assert "times_fired next value: 1" in out.stdout


def test_skill_steps_use_the_script():
    text = SKILL.read_text(encoding="utf-8")
    head = text[text.index("## Step 0.3:"):text.index("## Mode Routing")]
    assert "Bash: reflect-triggers.sh" in head
    assert "meta-read.sh reflection-strategy.yaml" not in head
    assert "files_changed OR" not in head and "$OLD_VALUE" not in head
    # Item 382: --record writes the counters, so the two hand-written
    # `meta-set.sh ... times_fired <times_fired next value>` lines are gone.
    assert head.count("<times_fired next value>") == 0
    assert "times_fired <" not in head and "last_triggered \"$(date" not in head
    assert "--goal G" in head and "--record" in head
    # The roi-note guidance stays with the step.
    assert "guard-2095" in head and "guard-1868" in head


# --- item 382: --goal reads the goal record, --record writes the counters ---

def goal_row(**over):
    row = {"goal_id": "g-001-07", "source": "world", "title": "Fix hook ordering",
           "description": "The session-binding release path drops a lock.",
           "category": "framework", "priority": "HIGH",
           "episode_history": [{"e": 1}, {"e": 2}]}
    row.update(over)
    return row


class Runner:
    """Stands in for the wrappers: answers aspirations-query.sh with fixture rows
    and meta-set.sh with an ack (or a failure for the dotpaths in fail)."""

    def __init__(self, rows=None, query_rc=0, fail=(), no_ack=()):
        self.rows, self.query_rc, self.fail, self.no_ack = rows, query_rc, set(fail), set(no_ack)
        self.calls = []

    def __call__(self, script, *args):
        self.calls.append((script,) + args)
        if script == "aspirations-query.sh":
            return self.query_rc, json.dumps(self.rows if self.rows is not None else []), "boom"
        if script == "meta-set.sh":
            if args[1] in self.fail:
                return 1, "", "daemon said no"
            if args[1] in self.no_ack:
                return 0, "", ""
            return 0, '{"status": "set", "meta_change_id": "mc-1"}\n', ""
        raise AssertionError("unexpected call %r" % (script,))


def call(tmp_path, capsys, runner, *flags, data=None):
    path = write(tmp_path, data if data is not None else seed_strategy())
    rc = rt.main(["--path", str(path), "--json", *flags], run=runner)
    cap = capsys.readouterr()
    return rc, (json.loads(cap.out) if cap.out.strip() else None), cap.err


def test_goal_fills_category_text_priority_and_episodes(tmp_path, capsys):
    r = Runner(rows=[goal_row()])
    rc, rep, _ = call(tmp_path, capsys, r, "--goal", "g-001-07", "--files-touched", "3", "--surprise", "8")
    assert rc == 0 and rep["goal"] == "g-001-07"
    assert r.calls == [("aspirations-query.sh", "--goal-field", "id", "g-001-07", "--full")]
    adv = rep["reviews"]["adversarial_review"]
    # "hook" is in the title, so title and description both reach the matcher.
    assert adv["fired"] is True and adv["matched"] == "hook"
    # surprise 8, two episodes, HIGH: every rule fires, capped at 2.0.
    assert rep["depth"]["multiplier"] == 2.0 and len(rep["depth"]["reasons"]) == 3
    assert "recorded" not in rep  # no --record, no write
    assert not any(c[0] == "meta-set.sh" for c in r.calls)


def test_explicit_flags_win_over_the_record(tmp_path, capsys):
    r = Runner(rows=[goal_row(title="nothing", description="nothing")])
    rc, rep, _ = call(tmp_path, capsys, r, "--goal", "g-001-07", "--text", "drain the queue",
                      "--priority", "LOW", "--episodes", "0", "--files-touched", "2")
    assert rc == 0
    assert rep["reviews"]["two_pass_review"]["matched"] == "drain"
    assert rep["depth"]["multiplier"] == 1.0  # LOW and 0 episodes override the record


def test_goal_alone_is_goal_context(tmp_path, capsys):
    rc, rep, _ = call(tmp_path, capsys, Runner(rows=[goal_row(title="x", description="", category="")]),
                      "--goal", "g-001-07")
    assert rc == 0 and rep["depth"]["status"] == "ok"
    assert rep["reviews"]["adversarial_review"]["status"] == "ok"


def test_unreadable_goal_exits_2_never_no_goal_context(tmp_path, capsys):
    for runner in (Runner(rows=[], query_rc=0), Runner(rows=[goal_row()], query_rc=1),
                   Runner(rows=[goal_row(), goal_row(source="agent")])):
        rc, rep, err = call(tmp_path, capsys, runner, "--goal", "g-001-07", "--record")
        assert rc == 2 and rep is None and "goal unreadable" in err
        assert not any(c[0] == "meta-set.sh" for c in runner.calls)


def test_source_picks_one_queue(tmp_path, capsys):
    r = Runner(rows=[goal_row(source="agent", title="drain"), goal_row(title="hook")])
    rc, rep, _ = call(tmp_path, capsys, r, "--goal", "g-001-07", "--source", "agent", "--files-touched", "2")
    assert rc == 0 and rep["reviews"]["two_pass_review"]["matched"] == "drain"
    rc, _, err = call(tmp_path, capsys, Runner(rows=[goal_row()]), "--goal", "g-001-07", "--source", "agent")
    assert rc == 2 and "no agent record" in err


def test_an_evicted_goal_exits_2_and_names_the_way_out(tmp_path, capsys):
    """The query answers an evicted id with a bare tombstone: no title, category or text. Read as a
    goal it reported both reviews "not fired"."""
    gone = {"disposition": "evicted", "goal_id": "g-001-07", "asp_id": "asp-001",
            "terminal_status": "completed", "source": "world:archived_census"}
    rc, rep, err = call(tmp_path, capsys, Runner(rows=[gone]), "--goal", "g-001-07", "--record")
    assert rc == 2 and rep is None
    assert "goal unreadable" in err and "evicted" in err and "--category and --text" in err
    # Control: a live row beside the tombstone is the goal.
    rc, rep, _ = call(tmp_path, capsys, Runner(rows=[gone, goal_row()]), "--goal", "g-001-07",
                      "--files-touched", "3")
    assert rc == 0 and rep["reviews"]["adversarial_review"]["fired"] is True


def test_an_evicted_goal_does_not_hand_its_id_to_the_other_queue(tmp_path, capsys):
    """Ids repeat across queues: with the world's  evicted, the agent's live one is another
    goal, and its category and priority must not be used, or its counters written, unasked."""
    gone = {"disposition": "evicted", "goal_id": "g-001-07", "source": "world:archived_census"}
    run = Runner(rows=[gone, goal_row(source="agent")])
    rc, rep, err = call(tmp_path, capsys, run, "--goal", "g-001-07", "--record")
    assert rc == 2 and rep is None
    assert "is in agent, world" in err and "pass --source" in err
    rc, rep, _ = call(tmp_path, capsys, run, "--goal", "g-001-07", "--source", "agent",
                      "--files-touched", "3")
    assert rc == 0 and rep["reviews"]["adversarial_review"]["fired"] is True
    rc, rep, err = call(tmp_path, capsys, run, "--goal", "g-001-07", "--source", "world")
    assert rc == 2 and "is evicted" in err and "--category and --text" in err


def test_a_call_that_times_out_is_a_failed_call_not_a_traceback(tmp_path, capsys, monkeypatch):
    """meta-set.sh times out on the second counter: the report still prints, exit 4 names that
    counter alone, and the first one, already written, is not offered for a second write."""
    done = subprocess.CompletedProcess
    seen = []

    def fake(cmd, **kw):
        line = " ".join(str(c) for c in cmd)
        seen.append(line)
        if "aspirations-query.sh" in line:
            return done(cmd, 0, json.dumps([goal_row()]), "")
        if "times_fired" in line:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return done(cmd, 0, '{"status": "set"}', "")

    monkeypatch.setattr(rt.subprocess, "run", fake)
    path = write(tmp_path, seed_strategy())
    argv = ["--path", str(path), "--goal", "g-001-07", "--files-touched", "3", "--record"]
    assert rt.main(argv) == 4
    cap = capsys.readouterr()
    assert "recorded adversarial_review: last_triggered=" in cap.out
    assert "NOT recorded adversarial_review: times_fired=1" in cap.out
    assert "adversarial_review.times_fired=1" in cap.err and "timed out after 180 s" in cap.err
    assert "NOT confirmed: adversarial_review.last_triggered" not in cap.err
    assert len(seen) == 3, seen

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(rt.subprocess, "run", slow)
    assert rt.main(argv) == 2
    assert "goal unreadable: aspirations-query.sh exit 124: timed out" in capsys.readouterr().err


def test_the_skill_says_what_to_pass_without_a_readable_goal():
    step = SKILL.read_text(encoding="utf-8")
    step = step[step.index("Bash: reflect-triggers.sh [--goal G"):]
    line = step.splitlines()[1]
    assert "No goal id, or exit 2" in line and "--category" in line and "--text" in line


def test_record_writes_both_leaves_for_a_fired_review_only(tmp_path, capsys):
    data = seed_strategy()
    data["adversarial_review"]["times_fired"] = 4
    r = Runner(rows=[goal_row()])
    rc, rep, err = call(tmp_path, capsys, r, "--goal", "g-001-07", "--files-touched", "3", "--record", data=data)
    assert rc == 0 and err == ""
    sets = [c for c in r.calls if c[0] == "meta-set.sh"]
    assert [c[2] for c in sets] == ["adversarial_review.last_triggered", "adversarial_review.times_fired"]
    assert all(c[1] == "reflection-strategy.yaml" for c in sets)
    assert sets[1][3] == "5"  # the next value, written once
    assert [(w["leaf"], w["ok"]) for w in rep["recorded"]] == [("last_triggered", True), ("times_fired", True)]


def test_record_with_nothing_fired_writes_nothing(tmp_path, capsys):
    r = Runner(rows=[goal_row(title="plain", description="plain", category="misc")])
    rc, rep, _ = call(tmp_path, capsys, r, "--goal", "g-001-07", "--files-touched", "3", "--record")
    assert rc == 0 and rep["recorded"] == []
    assert not any(c[0] == "meta-set.sh" for c in r.calls)


def test_failed_or_unacked_write_exits_4_and_names_the_counter(tmp_path, capsys):
    r = Runner(rows=[goal_row()], fail={"adversarial_review.times_fired"},
               no_ack={"adversarial_review.last_triggered"})
    path = write(tmp_path, seed_strategy())
    rc = rt.main(["--path", str(path), "--goal", "g-001-07", "--files-touched", "3", "--record"], run=r)
    cap = capsys.readouterr()
    assert rc == 4
    # The review lines are still printed.
    assert "adversarial_review (Step 0.35): FIRED" in cap.out
    assert "NOT recorded adversarial_review: times_fired=1" in cap.out
    assert "NOT confirmed: adversarial_review.times_fired=1" in cap.err
    assert "NOT confirmed: adversarial_review.last_triggered=" in cap.err
    assert "do not write it again" in cap.err and "Do not re-run --record" in cap.err
    # Each counter is attempted exactly once: no retry inside the script.
    assert len([c for c in r.calls if c[0] == "meta-set.sh"]) == 2


def test_source_without_goal_is_refused(tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), "--path", str(write(tmp_path, seed_strategy())),
                          "--source", "world"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 2 and "--source needs --goal" in out.stderr


# --- item 473: --stamp writes Step 0.1's cadence stamp ---

STAMP = ROOT / "core" / "scripts" / "reflection-cadence-stamp.sh"
ACK = '{"status": "stamped", "mode": "on-execution", "ts": "2026-12-22T10:00:00", "goal_id": null, "wm_rc": %s}\n'


class StampRunner(Runner):
    """Runner plus reflection-cadence-stamp.sh, answered with `stamp` = (rc, out, err)."""

    def __init__(self, stamp=(0, ACK % 0, ""), **kw):
        super().__init__(**kw)
        self.stamp = stamp

    def __call__(self, script, *args):
        if script == "reflection-cadence-stamp.sh":
            self.calls.append((script,) + args)
            return self.stamp
        return super().__call__(script, *args)


def text_call(tmp_path, capsys, runner, *flags):
    path = write(tmp_path, seed_strategy())
    rc = rt.main(["--path", str(path), *flags], run=runner)
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def stamps(runner):
    return [c for c in runner.calls if c[0] == "reflection-cadence-stamp.sh"]


def test_stamp_runs_once_with_the_mode_and_says_written(tmp_path, capsys):
    r = StampRunner(rows=[goal_row()])
    rc, out, err = text_call(tmp_path, capsys, r, "--goal", "g-001-07", "--files-touched", "3",
                             "--record", "--stamp", "on-execution")
    assert rc == 0 and err == ""
    assert stamps(r) == [("reflection-cadence-stamp.sh", "on-execution")]
    assert "stamp: written (on-execution): reflection-history.jsonl row and wm.last_reflection_at" in out
    rc, rep, _ = call(tmp_path, capsys, StampRunner(), "--stamp", "full-cycle")
    assert rc == 0 and rep["stamp"]["written"] is True and rep["stamp"]["mode"] == "full-cycle"


def test_a_stamp_with_no_ack_is_not_stamped_and_keeps_the_exit_code(tmp_path, capsys):
    """The stamp script exits 0 on every path, so rc alone proves nothing: no ack, no claim."""
    for stub, why in (((0, "", ""), "exit 0, no ack: no output"),
                      ((127, "", "No such file"), "exit 127, no ack: No such file"),
                      ((0, '{"status": "skipped"}\n', ""), "exit 0, no ack")):
        r = StampRunner(stamp=stub)
        rc, out, _ = text_call(tmp_path, capsys, r, "--stamp", "batch-micro")
        assert rc == 0 and len(stamps(r)) == 1
        line = next(x for x in out.splitlines() if x.startswith("stamp:"))
        assert line.startswith("stamp: NOT STAMPED (reflection-cadence-stamp.sh " + why)
        assert line.endswith("Run it once: reflection-cadence-stamp.sh batch-micro")
    r = StampRunner(stamp=(124, "", "timed out after 180 s"))
    rc, out, _ = text_call(tmp_path, capsys, r, "--stamp", "batch-micro")
    assert rc == 0 and "NOT STAMPED" in out and "a row may have landed" in out


def test_a_stamp_failure_never_turns_exit_4_into_another_code(tmp_path, capsys):
    r = StampRunner(stamp=(1, "", "boom"), rows=[goal_row()], fail={"adversarial_review.times_fired"})
    rc, out, _ = text_call(tmp_path, capsys, r, "--goal", "g-001-07", "--files-touched", "3",
                           "--record", "--stamp", "on-execution")
    assert rc == 4 and "stamp: NOT STAMPED" in out


def test_a_row_without_the_wm_marker_says_so_and_forbids_a_second_stamp(tmp_path, capsys):
    for wm_rc, why in (("1", "wm.py set exit 1"), ("null", "wm.py set did not run")):
        rc, out, _ = text_call(tmp_path, capsys, StampRunner(stamp=(0, ACK % wm_rc, "")),
                               "--stamp", "on-execution")
        assert rc == 0
        assert ("stamp: written (on-execution) to reflection-history.jsonl; wm.last_reflection_at "
                "NOT set (%s). Do not re-run the stamp" % why) in out
        assert "NOT STAMPED" not in out


def test_exit_2_runs_no_stamp_so_the_retry_stamps_once(tmp_path, capsys):
    for runner in (StampRunner(rows=[]), StampRunner(rows=[goal_row()], query_rc=1)):
        rc, rep, err = call(tmp_path, capsys, runner, "--goal", "g-001-07", "--stamp", "on-execution")
        assert rc == 2 and rep is None and stamps(runner) == []
        assert "stamp not run (exit 2). Keep --stamp on-execution on the retry" in err
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [unclosed\n", encoding="utf-8")
    r = StampRunner()
    assert rt.main(["--path", str(bad), "--stamp", "full-cycle"], run=r) == 2
    assert stamps(r) == [] and "run reflection-cadence-stamp.sh full-cycle once" in capsys.readouterr().err


def test_without_stamp_nothing_is_stamped_or_printed(tmp_path, capsys):
    r = StampRunner(rows=[goal_row()])
    rc, out, err = text_call(tmp_path, capsys, r, "--goal", "g-001-07", "--files-touched", "3")
    assert rc == 0 and stamps(r) == [] and "stamp:" not in out and err == ""
    rc, rep, _ = call(tmp_path, capsys, StampRunner(rows=[goal_row()]), "--goal", "g-001-07")
    assert "stamp" not in rep


def test_skill_stamps_through_step_0_3_before_the_retrieve():
    text = SKILL.read_text(encoding="utf-8")
    step01 = text[text.index("## Step 0.1:"):text.index("## Step 0.3:")]
    assert "Bash: reflection-cadence-stamp.sh" not in step01 and "NOT STAMPED" in step01
    assert "No stamp line at all (it died first): `reflection-cadence-stamp.sh <mode>`" in step01
    assert "--stamp <mode>" in text[text.index("Bash: reflect-triggers.sh [--goal G"):].splitlines()[0]
    assert text.index("## Step 0.1:") < text.index("## Step 0.3:") < text.index("## Step 0.5:")


def _stamp_body():
    s = STAMP.read_text(encoding="utf-8")
    return s[s.index("<<'PYEOF'\n") + len("<<'PYEOF'\n"):s.index("\nPYEOF")]


def _run_stamp_body(tmp_path, world, wm_rc="0"):
    """The stamp's Python body against fixture paths: a stub _paths and wm.py, no live store."""
    stub = tmp_path / "stub"
    (stub / "scripts").mkdir(parents=True, exist_ok=True)
    (stub / "_paths.py").write_text(
        "from pathlib import Path\nWORLD_DIR = Path(%r)\nAGENT_DIR = Path(%r)\nCORE_ROOT = Path(%r)\n"
        % (str(world), str(tmp_path), str(stub)), encoding="utf-8")
    (stub / "scripts" / "wm.py").write_text(
        "import sys\nif sys.argv[1] == 'read':\n    print('\"g-001-07\"')\n    sys.exit(0)\n"
        "sys.stdin.read()\nsys.exit(%s)\n" % wm_rc, encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "MIND_AGENT": "tester", "REFLECTION_MODE": "on-execution",
           "REFLECTION_SCRIPT_DIR": str(stub)}
    return subprocess.run([sys.executable, "-c", _stamp_body()], capture_output=True, text=True,
                          timeout=60, env=env, cwd=str(tmp_path))


def test_stamp_script_acks_only_after_the_row_lands_and_keeps_the_row_shape(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    out = _run_stamp_body(tmp_path, world)
    assert out.returncode == 0
    row = json.loads((world / "reflection-history.jsonl").read_text(encoding="utf-8"))
    assert list(row) == ["ts", "agent", "mode", "goal_id"]
    assert (row["agent"], row["mode"], row["goal_id"]) == ("tester", "on-execution", "g-001-07")
    ack = json.loads(out.stdout)
    assert ack == {"status": "stamped", "mode": "on-execution", "ts": row["ts"], "goal_id": "g-001-07",
                   "wm_rc": 0}
    assert json.loads(_run_stamp_body(tmp_path, world, wm_rc="1").stdout)["wm_rc"] == 1
    # No row (the world dir is missing): no ack, still exit 0.
    out = _run_stamp_body(tmp_path, tmp_path / "absent")
    assert out.returncode == 0 and out.stdout == ""
