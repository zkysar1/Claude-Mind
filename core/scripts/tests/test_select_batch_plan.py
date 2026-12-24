"""select-batch-plan: /aspirations-select's zone batching and self-alignment trigger.

Every test passes its own context-budget.json, so none reads the live session.
"""
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "select-batch-plan.py"
CMD_SH = SCRIPTS / "select-batch-plan.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-select" / "SKILL.md"

spec = importlib.util.spec_from_file_location("select_batch_plan", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def g(gid, cat="infra", asp="asp-1", skill="/tree", rec=False):
    return {"goal_id": gid, "category": cat, "aspiration_id": asp, "skill": skill, "recurring": rec}


RANKED = [g("g-1"), g("g-2", asp="asp-2"), g("g-3"), g("g-4", cat="docs"), g("g-5"), g("g-6", skill="/x")]


def test_fresh_takes_up_to_three_of_the_same_category():
    r = m.plan(RANKED, "fresh", 0, 3)
    assert r["batch"] == ["g-1", "g-2", "g-3"] and r["batch_mode"] is True


def test_normal_needs_the_same_aspiration_and_caps_at_two():
    r = m.plan(RANKED, "normal", 0, 3)
    assert r["batch"] == ["g-1", "g-3"]


def test_tight_lists_candidates_and_batches_only_the_top():
    r = m.plan(RANKED, "tight", 0, 3)
    assert r["batch"] == ["g-1"] and r["batch_mode"] is False and r["tight_candidates"] == ["g-3", "g-5"]


def test_alignment_trigger_reasons():
    assert m.plan([g("a", rec=True), g("b", rec=True)], "fresh", 0, 3)["alignment_reasons"] == ["all_recurring"]
    heavy = [g(str(i), rec=True) for i in range(10)] + [g("x")]
    r = m.plan(heavy, "fresh", 0, 3)
    assert r["recurring_heavy"] and not r["all_recurring"] and r["fire_alignment"]
    four = [g(str(i), rec=True) for i in range(3)] + [g("x")]
    assert m.plan(four, "fresh", 0, 3)["fire_alignment"] is False  # under 5 goals: not heavy
    assert m.plan(RANKED, "fresh", 3, 3)["alignment_reasons"] == ["cadence"]
    assert m.plan(RANKED, "fresh", None, 3)["fire_alignment"] is False


def test_the_trigger_judges_the_whole_ranking_when_given_its_counts():
    """The skill pipes only the first rows of the ranking. Recurring goals filling those rows are
    not an all-recurring queue."""
    first = [g(str(i), rec=True) for i in range(15)]
    assert m.plan(first, "fresh", 0, 3)["all_recurring"] is True, "control: counted from the rows"
    r = m.plan(first, "fresh", 0, 3, counts=(20, 300))
    assert (r["all_recurring"], r["recurring_heavy"], r["fire_alignment"]) == (False, False, False)
    assert r["batch"] == m.plan(first, "fresh", 0, 3)["batch"], "the counts never touch the batch"
    r = m.plan(first, "fresh", 0, 3, counts=(290, 300))
    assert (r["all_recurring"], r["recurring_heavy"]) == (False, True)


def test_empty_ranking():
    r = m.plan([], "fresh", 0, 3)
    assert r["batch"] == [] and r["all_recurring"] is False


def test_main_reads_the_budget_file_and_fails_loud_without_it(tmp_path, monkeypatch):
    b = tmp_path / "context-budget.json"
    b.write_text(json.dumps({"zone": "normal", "pct_to_autocompact": 60}))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(RANKED)))
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert m.main(["--budget", str(b), "--goals-since-alignment", "1"]) == 0
    out = json.loads(buf.getvalue())
    assert out["zone"] == "normal" and out["pct_to_autocompact"] == 60 and out["check_interval_goals"] == 3
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([g("a", rec=True)])))
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert m.main(["--budget", str(b), "--recurring", "1/300"]) == 0
    assert json.loads(buf.getvalue())["all_recurring"] is False
    for bad in ("3", "4/3", "x/3", "-1/3"):
        with pytest.raises(SystemExit) as exc:
            m.main(["--budget", str(b), "--recurring=" + bad])
        assert exc.value.code == 2, bad
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert m.main(["--budget", str(tmp_path / "missing.json")]) == 3
    b.write_text(json.dumps({"zone": "huge"}))
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))
    with redirect_stdout(io.StringIO()):
        assert m.main(["--budget", str(b)]) == 3
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    assert m.main(["--budget", str(b)]) == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--goals-since-alignment" in proc.stdout


def test_skill_calls_the_command_and_keeps_the_banner():
    """The banner is still required and quoted; the plan call prints it (--banner) instead of a
    second Bash line."""
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("### Context-Aware Batching"):text.index("work-alignment.sh check")]
    assert "select-batch-plan.sh --ranked-ids <ranked_goals ids, in order> --banner" in s
    assert "quote that line" in s
    assert "Bash: bash core/scripts/context-budget-banner.sh" not in s
    assert "bash core/scripts/select-batch-plan.sh" in s
    assert "recurring_heavy" in s and "loop-state-bump-counters.py --reset-alignment" in s
    assert "Bash: cat agents/<agent>/session/context-budget.json" not in s


# --- --ranked-ids: the rows come from the last walk's save, never from an echo -------------------

def _saved_walk(tmp_path, monkeypatch, rows, top=2):
    """Save `rows` as this session's last walk --top `top` through the walk's own writer, in a
    temp session dir, and return a budget file for the fresh zone."""
    import _paths
    import pace_forecast as pf
    (tmp_path / "sessions" / "sid-b").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", "sid-b")
    pf._save_kept(rows, top)
    b = tmp_path / "context-budget.json"
    b.write_text(json.dumps({"zone": "fresh", "pct_to_autocompact": 20}))
    return b


class _NoStdin(io.StringIO):
    def read(self, *a):
        raise AssertionError("--ranked-ids must not read stdin")


def _main(argv, stdin=None):
    out, err = io.StringIO(), io.StringIO()
    from contextlib import redirect_stderr
    with redirect_stdout(out), redirect_stderr(err):
        rc = m.main(argv, stdin=stdin if stdin is not None else _NoStdin())
    return rc, out.getvalue(), err.getvalue()


def test_ranked_ids_plan_in_the_order_given_from_the_saved_walk(tmp_path, monkeypatch):
    """The select phases can pin a row past the cut to the top (2.03) or re-sort (2.05): the plan
    follows the ids' order, not the walk's, and finds a row the walk kept but did not show."""
    b = _saved_walk(tmp_path, monkeypatch, RANKED[:4], top=2)
    rc, out, _ = _main(["--budget", str(b), "--ranked-ids", "g-3, g-1,g-2", "--recurring", "0/40"])
    r = json.loads(out)
    assert rc == 0 and r["batch"] == ["g-3", "g-1", "g-2"] and r["zone"] == "fresh"
    rc, out, _ = _main(["--budget", str(b), "--ranked-ids", "g-4,g-1"])
    assert (rc, json.loads(out)["batch"]) == (0, ["g-4"]), "g-4 is docs: no same-category batch"


def test_a_repeated_goal_id_takes_the_higher_ranked_row(tmp_path, monkeypatch):
    """Agent goal ids repeat across queues, so one ranking can hold the same id twice: the plan
    must read the higher-ranked row's category, not the last one's."""
    top = dict(RANKED[0], goal_id="g-7", category="code")
    mate = dict(RANKED[1], goal_id="g-8", category="code")
    twin = dict(RANKED[1], goal_id="g-7", category="docs", source="cross-agent:echo")
    b = _saved_walk(tmp_path, monkeypatch, [top, mate, twin])
    rc, out, _ = _main(["--budget", str(b), "--ranked-ids", "g-7,g-8"])
    assert rc == 0 and json.loads(out)["batch"] == ["g-7", "g-8"]


def test_ranked_ids_never_plan_a_shorter_ranking(tmp_path, monkeypatch):
    """An id the walk did not keep, no ids, an old walk, or none at all: exit 3 naming why,
    nothing on stdout, so the caller pipes the rows in instead."""
    import pace_forecast as pf
    b = _saved_walk(tmp_path, monkeypatch, RANKED[:2])
    rc, out, err = _main(["--budget", str(b), "--ranked-ids", "g-1,g-9,g-8"])
    assert (rc, out) == (3, "") and "not kept by the last walk: g-9, g-8" in err
    assert "pipe the ranked_goals JSON instead" in err
    rc, out, err = _main(["--budget", str(b), "--ranked-ids", " , "])
    assert (rc, out) == (3, "") and "names no goal" in err
    kept = tmp_path / "sessions" / "sid-b" / pf.KEPT_ROWS_FILENAME
    doc = json.loads(kept.read_text(encoding="utf-8"))
    kept.write_text(json.dumps(dict(doc, ts=doc["ts"] - pf.KEPT_ROWS_MAX_AGE_S - 1)))
    rc, out, err = _main(["--budget", str(b), "--ranked-ids", "g-1"])
    assert (rc, out) == (3, "") and "s ago" in err
    kept.unlink()
    rc, out, err = _main(["--budget", str(b), "--ranked-ids", "g-1"])
    assert (rc, out) == (3, "") and "no ranking from the saved walk" in err


def test_empty_stdin_is_a_failed_upstream_not_an_empty_ranking(tmp_path):
    b = tmp_path / "context-budget.json"
    b.write_text(json.dumps({"zone": "fresh", "pct_to_autocompact": 20}))
    for empty in ("", "  \n"):
        rc, out, err = _main(["--budget", str(b)], stdin=io.StringIO(empty))
        assert (rc, out) == (3, "") and "an empty ranking is '[]'" in err
    rc, out, _ = _main(["--budget", str(b)], stdin=io.StringIO("[]"))
    assert rc == 0 and json.loads(out)["batch"] == [], "control: '[]' is an empty ranking"


def test_a_rejected_id_does_not_come_back_with_the_walks_rows():
    s = (REPO / ".claude" / "skills" / "aspirations-select" / "SKILL.md").read_text(encoding="utf-8")
    filt = s[s.index("partner-held-goals.sh filter --from-walk"):]
    assert filt.splitlines()[1].startswith("ranked_goals = kept less rejected ids ")
    # With --partner-filter the model sees only the walk's line; the printed ranking keeps those rows.
    assert "partner-held:` line: drop the ids it names." in s


def test_skill_passes_ids_not_rows():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("### Context-Aware Batching"):text.index("work-alignment.sh check")]
    assert "select-batch-plan.sh --ranked-ids <ranked_goals ids, in order>" in s
    assert "echo '<ranked_goals JSON>'" not in s


# --- --banner: the plan call prints the CTX banner the skill quotes ------------------------------



def _stub_banner(tmp_path, monkeypatch, body):
    """Point --banner at a stub banner script whose body is `body`."""
    stub = tmp_path / "banner-stub.sh"
    stub.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
    monkeypatch.setattr(m, "BANNER", stub)
    return stub


def _budget(tmp_path, zone="normal", pct=60):
    b = tmp_path / "context-budget.json"
    b.write_text(json.dumps({"zone": zone, "pct_to_autocompact": pct}))
    return b


LINE = "CTX: raw 40% | of-autocompact 60% | zone normal | to-compact 1 tokens | env defaults | updated x (3 s ago)"


def test_without_banner_the_output_is_unchanged_and_the_banner_never_runs(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    _stub_banner(tmp_path, monkeypatch, "touch '%s'; echo '%s'" % (marker.as_posix(), LINE))
    b = _budget(tmp_path)
    plain = _main(["--budget", str(b), "--goals-since-alignment", "1"], stdin=io.StringIO(json.dumps(RANKED)))
    assert not marker.exists(), "no --banner, no banner call"
    banner = _main(["--budget", str(b), "--goals-since-alignment", "1", "--banner"],
                   stdin=io.StringIO(json.dumps(RANKED)))
    assert marker.exists()
    assert banner[0] == plain[0] == 0
    first, rest = banner[1].split("\n", 1)
    assert first == LINE and rest == plain[1], "the banner's line, then the very same plan JSON"
    assert json.loads(plain[1])["batch"] == ["g-1", "g-3"]


def test_the_banner_never_reads_the_ranking_on_stdin(tmp_path, monkeypatch):
    """The banner runs before the plan reads stdin: a banner that read it would take the ranking.
    Run in a child process so stdin is a real pipe, as under the wrapper."""
    stub = _stub_banner(tmp_path, monkeypatch, 'x="$(cat)"; echo "CTX: stub read [$x]"')
    code = ("import importlib.util, sys; from pathlib import Path; sys.path.insert(0, %r); "
            "s = importlib.util.spec_from_file_location('sbp', %r); mod = importlib.util.module_from_spec(s); "
            "s.loader.exec_module(mod); mod.BANNER = Path(%r); sys.exit(mod.main(sys.argv[1:]))"
            % (str(SCRIPTS), str(CMD_PY), str(stub)))
    proc = subprocess.run([sys.executable, "-c", code, "--budget", str(_budget(tmp_path)), "--banner"],
                          input=json.dumps(RANKED), capture_output=True, text=True, timeout=60)
    first, rest = proc.stdout.split("\n", 1)
    assert proc.returncode == 0 and first == "CTX: stub read []", proc.stderr
    assert json.loads(rest)["batch"] == ["g-1", "g-3"]


def test_the_banner_prints_whatever_the_plans_outcome_and_the_exit_stands(tmp_path, monkeypatch):
    _stub_banner(tmp_path, monkeypatch, "echo 'CTX: unavailable (no budget file: stub)'")
    rc, out, _ = _main(["--budget", str(tmp_path / "missing.json"), "--banner"], stdin=io.StringIO("[]"))
    first, rest = out.split("\n", 1)
    assert rc == 3 and first == "CTX: unavailable (no budget file: stub)" and "error" in json.loads(rest)
    b = _saved_walk(tmp_path, monkeypatch, RANKED[:2])
    rc, out, err = _main(["--budget", str(b), "--ranked-ids", "g-9", "--banner"])
    assert (rc, out) == (3, "CTX: unavailable (no budget file: stub)\n") and "g-9" in err
    rc, out, _ = _main(["--budget", str(b), "--banner"], stdin=io.StringIO("{}"))
    assert (rc, out) == (2, "CTX: unavailable (no budget file: stub)\n")


def test_a_failed_banner_says_so_and_never_a_zone(tmp_path, monkeypatch):
    b = _budget(tmp_path)
    cases = [
        ("echo 'Traceback (most recent call last):' >&2; echo \"KeyError: 'used_pct'\" >&2; exit 1",
         "CTX: banner failed (rc 1: KeyError: 'used_pct')"),
        ("exit 0", "CTX: banner failed (rc 0: no output)"),
        ("echo '  ' ; exit 0", "CTX: banner failed (rc 0: no output)"),
    ]
    for body, want in cases:
        _stub_banner(tmp_path, monkeypatch, body)
        rc, out, _ = _main(["--budget", str(b), "--banner"], stdin=io.StringIO(json.dumps(RANKED)))
        first, rest = out.split("\n", 1)
        assert (rc, first) == (0, want), body
        assert json.loads(rest)["zone"] == "normal", "the plan's own read and exit are untouched"
    monkeypatch.setattr(m, "BANNER", tmp_path / "no-such-banner.sh")
    rc, out, _ = _main(["--budget", str(b), "--banner"], stdin=io.StringIO("[]"))
    assert rc == 0 and re.match(r"CTX: banner failed \(rc 127: .*no-such-banner", out.split("\n")[0])

    def boom(*a, **k):
        raise OSError("cannot spawn")
    monkeypatch.setattr(m.subprocess, "run", boom)
    rc, out, _ = _main(["--budget", str(b), "--banner"], stdin=io.StringIO("[]"))
    assert rc == 0 and out.split("\n")[0] == "CTX: banner failed (OSError: cannot spawn)"


REAL_BUDGET = {
    "autocompact_pct": 80, "autocompact_token_limit": 480000, "effective_window": 600000,
    "env_seen": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "600000", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80"},
    "headroom_tokens": 300000, "input_tokens": 180000, "pct_to_autocompact": 62.5,
    "remaining_pct": 70, "updated_at": "2026-12-22T10:00:00", "used_pct": 30, "window_size": 600000,
    "zone": "normal",
}


def _real_env(tmp_path):
    agent = tmp_path / "agents" / "testagent"
    (agent / "session").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.pop("MIND_SID", None)
    env.update(MIND_AGENT="testagent", MIND_AGENT_DIR=str(agent), STORAGE_BACKEND="local")
    return agent, env


def _run(argv, env, stdin=""):
    return subprocess.run([BASH, *argv], input=stdin, capture_output=True, text=True, env=env, timeout=60)


def _ageless(line):
    return re.sub(r"\(\d+ s ago", "(N s ago", line)


def test_wrapper_prints_the_real_banners_own_line_before_the_plan(tmp_path):
    """End to end through both real scripts, against a temp agent dir (never live state): the
    first line is byte for byte what context-budget-banner.sh prints on its own."""
    agent, env = _real_env(tmp_path)
    (agent / "session" / "context-budget.json").write_text(json.dumps(REAL_BUDGET), encoding="utf-8")
    alone = _run([str(SCRIPTS / "context-budget-banner.sh")], env)
    assert alone.returncode == 0 and alone.stdout.startswith("CTX: raw 30% | of-autocompact 62% | zone normal |")
    proc = _run([str(CMD_SH), "--banner", "--goals-since-alignment", "0"], env, json.dumps(RANKED))
    first, rest = proc.stdout.split("\n", 1)
    assert proc.returncode == 0 and _ageless(first) == _ageless(alone.stdout.rstrip("\n"))
    assert json.loads(rest)["zone"] == "normal" and json.loads(rest)["batch"] == ["g-1", "g-3"]
    plain = _run([str(CMD_SH), "--goals-since-alignment", "0"], env, json.dumps(RANKED))
    assert plain.returncode == 0 and plain.stdout == rest, "without --banner: the plan's output alone"


def test_wrapper_an_unread_budget_file_shows_as_unread_never_a_zone(tmp_path):
    agent, env = _real_env(tmp_path)
    proc = _run([str(CMD_SH), "--banner"], env, "[]")
    first, rest = proc.stdout.split("\n", 1)
    assert proc.returncode == 3 and first.startswith("CTX: unavailable (no budget file")
    assert "error" in json.loads(rest)
    (agent / "session" / "context-budget.json").write_text(json.dumps({"zone": "fresh"}), encoding="utf-8")
    proc = _run([str(CMD_SH), "--banner"], env, "[]")
    first = proc.stdout.split("\n", 1)[0]
    assert first == "CTX: banner failed (rc 1: KeyError: 'used_pct')" and "| zone" not in first
    assert proc.returncode == 0, "the plan read its zone; the banner's failure leaves the exit alone"


# --- a Mind with a body: no status line runs there, so there is no budget file --------------------

def _with_body(tmp_path):
    """A workspace that is a real copy of this command beside a vessel's body verb, and its agent dir."""
    import shutil
    ws = tmp_path / "home" / "workspace"
    (ws / "core" / "scripts").mkdir(parents=True)
    for f in SCRIPTS.iterdir():
        if f.is_file():
            shutil.copy(f, ws / "core" / "scripts" / f.name)
    shutil.copytree(SCRIPTS.parent / "config", ws / "core" / "config")
    (tmp_path / "home" / "bin").mkdir()
    (tmp_path / "home" / "bin" / "body.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    return ws


def test_a_mind_with_a_body_plans_without_a_zone_and_says_so(tmp_path):
    """End to end through the real wrapper, both ways: where a Mind has a body nothing writes the file, so the
    plan states that it has no zone, takes the top goal alone and still answers the trigger. The same call without
    the body verb beside the workspace still fails loud (guard-160)."""
    agent, env = _real_env(tmp_path)
    ws = _with_body(tmp_path)
    argv = [str(ws / "core" / "scripts" / "select-batch-plan.sh"), "--banner", "--goals-since-alignment", "3"]
    proc = _run(argv, env, json.dumps(RANKED))
    first, rest = proc.stdout.split("\n", 1)
    r = json.loads(rest)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert first.startswith("CTX: unavailable (no budget file")
    assert r["zone"] is None and r["pct_to_autocompact"] is None and "no budget file" in r["zone_unread"]
    assert (r["batch"], r["batch_mode"], r["tight_candidates"]) == (["g-1"], False, [])
    assert r["fire_alignment"] is True and r["alignment_reasons"] == ["cadence"]
    (tmp_path / "home" / "bin" / "body.sh").unlink()
    proc = _run(argv, env, json.dumps(RANKED))
    assert proc.returncode == 3 and "error" in json.loads(proc.stdout.split("\n", 1)[1])


def test_only_a_missing_file_is_excused_and_only_beside_a_body(tmp_path, monkeypatch):
    """A file that is there and unreadable, or holds no zone, is a fault wherever the Mind lives; and a
    zone that is there is used as ever, body or not."""
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)
    missing, b = tmp_path / "none.json", tmp_path / "context-budget.json"
    rows = json.dumps(RANKED)
    rc, out, _ = _main(["--budget", str(missing)], stdin=io.StringIO(rows))
    assert rc == 0 and json.loads(out)["zone"] is None
    rc, out, _ = _main(["--budget", str(missing)], stdin=io.StringIO("[]"))
    assert rc == 0 and json.loads(out)["batch"] == [], "no goal is made up either"
    for bad in ("", "{", json.dumps({"zone": "huge"}), json.dumps({})):
        b.write_text(bad)
        rc, out, _ = _main(["--budget", str(b)], stdin=io.StringIO(rows))
        assert rc == 3 and "error" in json.loads(out), bad
    b.write_text(json.dumps({"zone": "normal", "pct_to_autocompact": 60}))
    rc, out, _ = _main(["--budget", str(b)], stdin=io.StringIO(rows))
    r = json.loads(out)
    assert (rc, r["zone"], r["batch"]) == (0, "normal", ["g-1", "g-3"]) and "zone_unread" not in r
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    rc, out, _ = _main(["--budget", str(missing)], stdin=io.StringIO(rows))
    assert rc == 3 and "no fallback" in json.loads(out)["error"]


def test_the_skill_says_what_a_mind_with_a_body_gets():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("### Context-Aware Batching"):text.index("work-alignment.sh check")]
    assert "a Mind with a body: exit 0, `zone` null" in s
