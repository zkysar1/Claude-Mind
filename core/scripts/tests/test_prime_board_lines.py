"""prime-board-lines: /prime Phase 2 step 6's five reads and their rendered lines, by script.

Pins the five reads (order and exact arguments), each coordination template, the
musings render (last 10, [HH:MM], tags), the insights block (count, newest lines,
the curation suffix at 50), empty sections omitted, and that a read that fails,
times out or prints unparseable output shows "not read (<reason>)" for its own
section only, never an empty block or a zero. No daemon: every read is injected.
"""

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("pbl", SCRIPTS / "prime-board-lines.py")
pbl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pbl)

SKILL = REPO / ".claude" / "skills" / "prime" / "SKILL.md"


def _ok(stdout):
    return SimpleNamespace(returncode=0, stdout=stdout, stderr="")


def _jl(*recs):
    return "".join(json.dumps(r) + "\n" for r in recs)


def _forge(*lines):
    body = "".join(f"[2026-12-22T09:0{i}:00] {ln}\n  id: m{i}\n\n" for i, ln in enumerate(lines))
    if lines:
        return body + f"-- {len(lines)} message(s); window covered x .. y; filters: channel=general"
    return "-- 0 messages matched; filters: channel=general\n   (empty is scoped to these filters)"


def _runner(replies):
    calls = []

    def run(*call):
        calls.append(call)
        r = replies.get(call, _ok(_forge() if call == pbl.FORGE else ""))
        if isinstance(r, BaseException):
            raise r
        return r
    return run, calls


def test_five_reads_in_order_with_the_skills_arguments():
    run, calls = _runner({pbl.INSIGHT_COUNT: _ok("0\n")})
    assert pbl.render(run, True) == []
    assert calls == [
        ("board-read.sh", "--channel", "coordination", "--since", "2h", "--json", "--mark-read"),
        ("board-read.sh", "--channel", "general", "--since", "24h", "--tag", "forge", "--mark-read"),
        ("board-read.sh", "--channel", "reasoning", "--since", "24h", "--json", "--mark-read"),
        ("insights-read.sh", "--count"),
        ("insights-read.sh", "--newest", "5", "--brief"),
    ]


def test_each_coordination_template():
    posts = [
        {"author": "a", "type": "claim", "tags": ["claim", "g-001-02", "a"]},
        {"author": "b", "type": "complete", "tags": ["g-115-12345"]},
        {"author": "c", "type": "handoff", "text": "did  it\nall", "tags": ["g-002-01", "infra"]},
        {"author": "d", "type": "blocked", "text": "no creds", "tags": ["g-003-01"]},
        {"author": "e", "type": "encoding", "text": "Encoding: sys/node", "tags": ["sys/node", "x"]},
        {"author": "f", "type": "release", "text": "failed: rc 1", "tags": ["affects:g-004-07", "f"]},
        {"author": "g", "text": "plain"},
        {"author": "h", "type": "status", "text": "also plain"},
        {"author": "i", "type": "directive", "text": "do x"},
        {"author": "j", "type": "claim", "tags": ["claim"]},
    ]
    assert [pbl.coord_line(p) for p in posts] == [
        "a is working on g-001-02", "b completed g-115-12345", "c completed g-002-01: did it all",
        "d is blocked: no creds", "e encoding sys/node", "f released g-004-07: failed: rc 1",
        "g: plain", "h: also plain", "i (directive): do x", "j is working on ?"]
    run, _ = _runner({pbl.COORD: _ok(_jl(*posts[:2]))})
    assert pbl.render(run, False)[:3] == ["Coordination (2h):", "  a is working on g-001-02",
                                          "  b completed g-115-12345"]


def test_musings_last_ten_with_time_and_tags():
    recs = [{"author": "z", "text": f"m{i}", "timestamp": f"2026-12-22T08:{i:02d}:30"} for i in range(12)]
    recs[-1]["tags"] = ["idea", "memory"]
    recs[-2]["timestamp"] = "2026-12-22T09:15:00+00:00"
    recs[-3]["timestamp"] = None
    run, _ = _runner({pbl.REASONING: _ok(_jl(*recs))})
    out = pbl.render(run, False)
    i = out.index("Recent musings (cross-agent, 24h):")
    assert out[i + 1:i + 11] == [f"  [08:{n:02d}] z: m{n}" for n in range(2, 9)] + [
        "  [??:??] z: m9", "  [09:15] z: m10", "  [08:11] z: m11   [idea, memory]"]


def test_insights_block_count_lines_and_curation_suffix():
    brief = "2026-12-22 10:00  newest\n2026-12-21 09:00  older\n"
    for count, header in (("49", "Recent insights (self, 49 unprocessed):"),
                          ("50", "Recent insights (self, 50 unprocessed — consider /felt-sense-checkin to curate):")):
        run, _ = _runner({pbl.INSIGHT_COUNT: _ok(count + "\n"), pbl.INSIGHT_BRIEF: _ok(brief)})
        assert pbl.render(run, True) == [header, "  2026-12-22 10:00  newest", "  2026-12-21 09:00  older"]
    for count, lines in (("0", brief), ("3", "")):
        run, _ = _runner({pbl.INSIGHT_COUNT: _ok(count), pbl.INSIGHT_BRIEF: _ok(lines)})
        assert pbl.render(run, True) == []


def test_empty_channels_print_nothing():
    run, _ = _runner({
        pbl.COORD: _ok("Channel 'coordination' is empty or does not exist."),
        pbl.FORGE: _ok(_forge()),
        pbl.REASONING: _ok(""),
        pbl.INSIGHT_COUNT: _ok("0"),
    })
    assert pbl.render(run, True) == []
    run, _ = _runner({pbl.FORGE: _ok(_forge("beta: forged x [forge]", "gamma (status): y"))})
    assert pbl.render(run, False)[:3] == ["Forge (24h):", "  [2026-12-22T09:00:00] beta: forged x [forge]",
                                          "  [2026-12-22T09:01:00] gamma (status): y"]


def test_a_failed_read_says_not_read_and_the_others_still_run():
    import subprocess as sp
    good_coord = _ok(_jl({"author": "a", "type": "claim", "tags": ["g-001-02"]}))
    cases = {
        pbl.FORGE: (SimpleNamespace(returncode=1, stdout="", stderr="[_paths] WARN x\nno daemon\n"),
                    "Forge (24h): not read (board-read.sh exit 1: no daemon)"),
        pbl.REASONING: (sp.TimeoutExpired("bash", 60),
                        "Recent musings (cross-agent, 24h): not read (board-read.sh timed out after 60s)"),
        pbl.COORD: (_ok('{"author": "a"}\nnot json\n'), "Coordination (2h): not read (unparseable output)"),
    }
    for call, (reply, line) in cases.items():
        replies = {pbl.COORD: good_coord, pbl.INSIGHT_COUNT: _ok("2"), pbl.INSIGHT_BRIEF: _ok("t  one\n"), call: reply}
        run, calls = _runner(replies)
        out = pbl.render(run, True)
        assert line in out, out
        assert calls == list(pbl.READS)
        assert out[-2:] == ["Recent insights (self, 2 unprocessed):", "  t  one"]
        if call is not pbl.COORD:
            assert "  a is working on g-001-02" in out
    run, _ = _runner({pbl.FORGE: _ok("[ts] a: x\n  id: m1\n\n-- 2 message(s); filters: channel=general")})
    assert pbl.render(run, False) == ["Forge (24h): not read (unparseable output (message count differs from footer))",
                                      "Recent insights (self): not read (no agent dir)"]
    run, _ = _runner({pbl.FORGE: _ok("something else\n"), pbl.REASONING: _ok("[1, 2]\n")})
    out = pbl.render(run, False)
    assert "Forge (24h): not read (unparseable output (no footer))" in out
    assert "Recent musings (cross-agent, 24h): not read (unparseable output)" in out


def test_insights_never_report_a_confident_zero():
    run, calls = _runner({pbl.INSIGHT_COUNT: _ok("0")})
    assert pbl.render(run, False) == ["Recent insights (self): not read (no agent dir)"]
    assert pbl.INSIGHT_COUNT not in calls and pbl.INSIGHT_BRIEF not in calls
    for reply, why in ((_ok("lots\n"), "unparseable count"), (_ok(""), "unparseable count"),
                       (SimpleNamespace(returncode=1, stdout="", stderr="Traceback\nValueError: bad\n"),
                        "insights-read.sh exit 1: ValueError: bad")):
        run, _ = _runner({pbl.INSIGHT_COUNT: reply})
        assert pbl.render(run, True) == [f"Recent insights (self): not read ({why})"]
    run, _ = _runner({pbl.INSIGHT_COUNT: _ok("4"), pbl.INSIGHT_BRIEF: SimpleNamespace(returncode=2, stdout="", stderr="")})
    assert pbl.render(run, True) == ["Recent insights (self): not read (insights-read.sh exit 2)"]


def test_agent_dir_resolution_mirrors_paths_sh(monkeypatch):
    for k in ("MIND_AGENT_DIR", "MIND_AGENT"):
        monkeypatch.delenv(k, raising=False)
    assert pbl._agent_resolvable() is False
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert pbl._agent_resolvable() is True
    monkeypatch.delenv("MIND_AGENT")
    monkeypatch.setenv("MIND_AGENT_DIR", "/x/agents/alpha")
    assert pbl._agent_resolvable() is True


def test_main_exits_zero_even_when_a_section_breaks(monkeypatch, capsys):
    def run(*call):
        if call == pbl.COORD:
            return _ok(_jl({"author": "a", "type": "claim", "tags": ["g-001-02"]}))
        raise OSError("boom")
    monkeypatch.setattr(pbl, "_run", run)
    monkeypatch.setattr(pbl, "coord_line", lambda p: 1 / 0)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert pbl.main([]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["Coordination (2h): not read (ZeroDivisionError: division by zero)",
                   "Forge (24h): not read (board-read.sh: boom)",
                   "Recent musings (cross-agent, 24h): not read (board-read.sh: boom)",
                   "Recent insights (self): not read (insights-read.sh: boom)"]


def test_a_child_does_not_inherit_the_wrappers_path_flag(tmp_path, monkeypatch):
    """prime-board-lines.sh sources _platform.sh, which exports MSYS_NO_PATHCONV=1; insights-read.sh
    does not source it, so on Windows the inherited flag made it read 0 insights with exit 0."""
    (tmp_path / "probe.sh").write_bytes(
        b'#!/usr/bin/env bash\necho "flag=${MSYS_NO_PATHCONV-unset} kept=$PBL_PROBE"\n')
    monkeypatch.setattr(pbl, "SCRIPT_DIR", tmp_path)
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    monkeypatch.setenv("PBL_PROBE", "x")
    r = pbl._run("probe.sh")
    assert (r.returncode, r.stdout) == (0, "flag=unset kept=x\n"), r


def test_a_forge_window_the_board_did_not_cover_is_not_a_clean_empty_block():
    clean = "-- 0 messages matched; filters: channel=general since=24h tag=forge"
    assert pbl.forge_lines(clean) == []
    failed = clean + " segment refresh FAILED (x) — local segment(s) may be stale, window NOT verified covered"
    assert pbl.forge_lines(failed) == [failed]
    one = ("[2026-12-22T09:00:00] beta: forged x [forge]\n  id: m1\n\n"
           "-- 1 message(s); extent a .. b NOT verified covered (segment refresh failed); filters: channel=general")
    assert pbl.forge_lines(one) == [one.splitlines()[0], one.splitlines()[-1]]


def test_wrapper_follows_the_repo_pattern_and_selftest_passes(tmp_path):
    sh = SCRIPTS / "prime-board-lines.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for needle in ("set -euo pipefail", 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"', 'cd "$PROJECT_ROOT"',
                   'source "$CORE_ROOT/scripts/_platform.sh"',
                   'exec python3 "$CORE_ROOT/scripts/prime-board-lines.py" "$@"'):
        assert needle in text
    if os.name != "nt":
        assert sh.stat().st_mode & stat.S_IXUSR
        assert not (SCRIPTS / "prime-board-lines.py").stat().st_mode & stat.S_IXUSR
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([BASH, str(sh), "--selftest"], capture_output=True, text=True, timeout=60,
                       cwd=str(tmp_path), env=env)
    assert r.returncode == 0 and "selftest: ok" in r.stdout, r.stderr


def test_skill_step_6_calls_the_script_and_names_the_five_reads():
    text = SKILL.read_text(encoding="utf-8")
    step = text.split("\n6. Bash:", 1)[1].split("\n9. ", 1)[0]
    assert step.startswith(" bash core/scripts/prime-board-lines.sh")
    for call in pbl.READS:
        assert " ".join(call) in step, call
    assert "type=claim" not in text and "insights_latest" not in text
    assert "\n7. Bash:" not in text and "\n8. Bash:" not in text and "\n10. Bash:" not in text
    phase4 = text.split("## Phase 4", 1)[1]
    assert "Recent musings (cross-agent" in phase4 and "[HH:MM] {author}" not in phase4
