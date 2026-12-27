"""provenance-check.sh with several queries in one call (LLM-reduction item 505).

fresh-eyes-close Check 1 asks for every cited source plus a positive and a
negative control, all with the same --session-id: N+2 calls a review. The
wrapper's argument loop also kept only the LAST positional (`*) query="$1"`), so
two sources in one call answered for the second alone, with no warning.

Now: one query answers exactly as before (same stdout, same exit). Several
queries answer one verdict line each, in order, each naming its query:
`RETRIEVED this session: <q>` (hit lines indented below it), `NOT RETRIEVED this
session: <q>`, or `unknown (<reason>): <q>` when the query could not be checked
(no manifest to read, a store that will not read, a runner that raised). The
exit is 0 only when every query was retrieved, so a query that was not, or could
not be checked, is never hidden behind the others.

Engine tests build a Scope on a temp dir and inject runners; wrapper tests use a
throwaway agent under PROJECT_ROOT/agents, removed afterwards, the same pattern
as test_provenance_manifest.py.
"""
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = TESTS_DIR.parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent

for p in (str(TESTS_DIR), str(SCRIPT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)
import context_reads as engine                   # noqa: E402
from _bash_helpers import BASH                   # noqa: E402

SID = "prov-multi-sid-001"
WRAPPER = SCRIPT_DIR / "provenance-check.sh"
SKILL = PROJECT_ROOT / ".claude" / "skills" / "fresh-eyes-close" / "SKILL.md"
THROWAWAY_AGENT = "_provenance_check_multi_test_throwaway_agent_"


# ── engine: run_provenance_checks over a temp-dir Scope ─────────────────────

def _scope(tmp_path, bound=True):
    root = tmp_path / "root"
    agent = root / "agents" / "a1"
    (agent / "session").mkdir(parents=True)
    return engine.Scope(root, root / "world", agent if bound else None, "a1" if bound else None, ())


def _tracker(scope):
    return engine.tracker_path(scope, SID)


def _record_url(scope, url):
    engine.append_provenance(scope, "url", url, session_id=SID, when="2026-12-25T10:00:00")


def test_one_query_is_the_single_check_unchanged(tmp_path):
    scope = _scope(tmp_path)
    _record_url(scope, "https://example.test/a")
    for q in ("https://example.test/a", "https://example.test/never", "  https://example.test/a "):
        for quiet in (False, True):
            want = engine.run_provenance_check(scope, q, session_id=SID, quiet=quiet)
            got = engine.run_provenance_checks(scope, [q], session_id=SID, quiet=quiet)
            assert got == want, (q, quiet)


def test_two_retrieved_queries_answer_one_verdict_line_each_and_exit_0(tmp_path):
    scope = _scope(tmp_path)
    _record_url(scope, "https://example.test/a")
    _record_url(scope, "https://example.test/b")
    rc, out, err = engine.run_provenance_checks(
        scope, ["https://example.test/a", "https://example.test/b"], session_id=SID)
    assert rc == 0 and err == ""
    assert out == ("RETRIEVED this session: https://example.test/a\n"
                   "  url\t2026-12-25T10:00:00\thttps://example.test/a\n"
                   "RETRIEVED this session: https://example.test/b\n"
                   "  url\t2026-12-25T10:00:00\thttps://example.test/b\n"), out


def test_a_miss_among_hits_prints_every_line_in_order_and_exits_1(tmp_path):
    scope = _scope(tmp_path)
    _record_url(scope, "https://example.test/a")
    rc, out, _ = engine.run_provenance_checks(
        scope, ["https://example.test/nope", "https://example.test/a"], session_id=SID)
    assert rc == 1
    verdicts = [ln for ln in out.splitlines() if not ln.startswith("  ")]
    assert verdicts == ["NOT RETRIEVED this session: https://example.test/nope",
                        "RETRIEVED this session: https://example.test/a"], out


def test_quiet_with_a_miss_prints_nothing_and_exits_1(tmp_path):
    scope = _scope(tmp_path)
    _record_url(scope, "https://example.test/a")
    assert engine.run_provenance_checks(
        scope, ["https://example.test/a", "https://example.test/nope"], session_id=SID, quiet=True) == (1, "", "")
    assert engine.run_provenance_checks(
        scope, ["https://example.test/a", "https://example.test/a"], session_id=SID, quiet=True) == (0, "", "")


def test_an_unreadable_store_is_unknown_for_every_query_never_not_retrieved(tmp_path):
    scope = _scope(tmp_path)
    _tracker(scope).write_bytes(b"\xff\xfe not utf-8 \x80\n")
    rc, out, _ = engine.run_provenance_checks(scope, ["q-one", "q-two"], session_id=SID)
    assert rc == 1
    lines = out.splitlines()
    assert len(lines) == 2 and "NOT RETRIEVED" not in out, out
    assert lines[0].startswith("unknown (UnicodeDecodeError") and lines[0].endswith("): q-one"), lines
    assert lines[1].startswith("unknown (UnicodeDecodeError") and lines[1].endswith("): q-two"), lines


def test_no_agent_bound_is_unknown_not_a_clean_negative(tmp_path):
    scope = _scope(tmp_path, bound=False)
    rc, out, _ = engine.run_provenance_checks(scope, ["q-one", "q-two"], session_id=SID)
    assert rc == 1
    assert out == ("unknown (no agent bound: no manifest to read): q-one\n"
                   "unknown (no agent bound: no manifest to read): q-two\n"), out


def test_a_runner_that_raises_on_one_query_leaves_the_others_answered(tmp_path):
    scope = _scope(tmp_path)

    def runner(scope_, q, session_id=None, quiet=False):
        if q == "boom":
            raise TimeoutError("took too long")
        return engine.run_provenance_check(scope_, q, session_id=session_id, quiet=quiet)

    _record_url(scope, "https://example.test/a")
    rc, out, _ = engine.run_provenance_checks(
        scope, ["https://example.test/a", "boom", "https://example.test/z"], session_id=SID, runner=runner)
    assert rc == 1
    verdicts = [ln for ln in out.splitlines() if not ln.startswith("  ")]
    assert verdicts == ["RETRIEVED this session: https://example.test/a",
                        "unknown (TimeoutError: took too long): boom",
                        "NOT RETRIEVED this session: https://example.test/z"], out


def test_a_runner_with_an_unexpected_exit_is_unknown(tmp_path):
    scope = _scope(tmp_path)
    rc, out, _ = engine.run_provenance_checks(
        scope, ["x", "y"], session_id=SID, runner=lambda *a, **k: (3, "", "odd\n"))
    assert rc == 1 and out == "unknown (exit 3): x\nunknown (exit 3): y\n", out


def test_quiet_puts_an_unknown_on_stderr_so_a_blind_read_is_not_silent(tmp_path):
    scope = _scope(tmp_path, bound=False)
    rc, out, err = engine.run_provenance_checks(scope, ["q-one", "q-two"], session_id=SID, quiet=True)
    assert (rc, out) == (1, "") and err.count("unknown (no agent bound") == 2, err


# ── wrapper end to end, through a throwaway agent ───────────────────────────

@contextmanager
def _throwaway_agent():
    agent_dir = PROJECT_ROOT / "agents" / THROWAWAY_AGENT
    try:
        (agent_dir / "session").mkdir(parents=True, exist_ok=True)
        (agent_dir / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8", newline="")
        env = dict(os.environ)
        env["MIND_AGENT"] = THROWAWAY_AGENT
        env.pop("MIND_SID", None)
        yield env
    finally:
        if agent_dir.name == THROWAWAY_AGENT and agent_dir.is_dir():
            shutil.rmtree(agent_dir, ignore_errors=True)


def _record(env, url):
    subprocess.run([sys.executable, "core/scripts/context-reads.py", "record-prov",
                    "--session-id", SID, "--kind", "url", url],
                   capture_output=True, text=True, env=env, timeout=60, cwd=str(PROJECT_ROOT), check=True)


def _wrap(env, *args):
    r = subprocess.run([BASH, "core/scripts/provenance-check.sh", "--session-id", SID, *args],
                       capture_output=True, text=True, env=env, timeout=60, cwd=str(PROJECT_ROOT))
    return r.returncode, r.stdout, r.stderr


def test_the_wrapper_answers_every_positional_not_only_the_last():
    """The bug: `*) query="$1"` kept the last positional, so the first went unchecked.

    On main, (unfetched, fetched) answered exit 0 with one RETRIEVED line: a clean pass
    over a source nobody checked."""
    with _throwaway_agent() as env:
        _record(env, "https://example.test/first")
        rc, out, _ = _wrap(env, "https://example.test/second", "https://example.test/first")
        assert rc == 1
        lines = out.splitlines()
        assert len(lines) == 3, out
        assert lines[0] == "NOT RETRIEVED this session: https://example.test/second"
        assert lines[1] == "RETRIEVED this session: https://example.test/first"
        assert lines[2].startswith("  url\t") and lines[2].endswith("\thttps://example.test/first"), out


def test_the_wrapper_takes_every_word_after_double_dash():
    with _throwaway_agent() as env:
        rc, out, _ = _wrap(env, "--", "q-one", "q-two")
        assert rc == 1
        assert out == "NOT RETRIEVED this session: q-one\nNOT RETRIEVED this session: q-two\n", out


def test_the_wrapper_with_one_query_answers_exactly_as_before():
    with _throwaway_agent() as env:
        _record(env, "https://example.test/one")
        assert _wrap(env, "https://example.test/never") == (1, "NOT RETRIEVED this session: https://example.test/never\n", "")
        rc, out, err = _wrap(env, "https://example.test/one")
        assert rc == 0 and err == "" and out.startswith("RETRIEVED\turl\t") and out.endswith("\thttps://example.test/one\n")
        assert _wrap(env, "--quiet", "https://example.test/never") == (1, "", "")


def test_the_wrapper_refuses_an_empty_query_with_usage():
    with _throwaway_agent() as env:
        for args in ((), ("",), ("q-one", "")):
            rc, out, err = _wrap(env, *args)
            assert rc == 2 and out == "" and "usage: provenance-check.sh" in err, (args, err)


# ── the skill makes the one call and reads it right ─────────────────────────

def test_fresh_eyes_close_makes_one_call_reads_the_lines_and_keeps_the_fallback():
    text = SKILL.read_text(encoding="utf-8")
    assert 'provenance-check.sh --session-id "$MIND_SID" <source>... <positive> <negative>' in text
    assert "Read its per-query lines, never the exit code" in text
    assert "the positive is RETRIEVED and the negative NOT RETRIEVED, the run proves nothing" in text
    # the per-query call stays, as the fallback when a control line is missing, wrong or unknown
    assert "(a line missing, wrong or unknown): run it once per query instead" in text
    assert "Keep `--session-id`" in text
