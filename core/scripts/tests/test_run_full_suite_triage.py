"""Regression pins for run-full-suite.py --triage ( / gap-053).

The run half of run-full-suite has always printed a verdict; nothing covered
what to do when that verdict is not CLEAN, so the triage chain was re-derived
by hand every time it was needed (gap-053: twice in two days, a full iteration
each). `--triage` mechanises it: position bucket -> solo discriminate ->
ownership -> file only what survives.

THE LOAD-BEARING PIN IS `_stem_forms`. Measured 2026-07-31 (echo, cc-03)
against a known-answer case:

    aspirations-query.sh --title-contains "test_fleet_config_parity"  -> 0 hits
    aspirations-query.sh --title-contains "fleet_config_parity"       -> 3 hits
                                            (incl. g-115-3803, status=pending)

`--title-contains` is a substring match on the TITLE ONLY, and goal titles
routinely drop the `test_` prefix. So an ownership check keyed on the failing
file's stem alone reports UNOWNED for a test that two open goals track, and the
caller files a duplicate -- the exact inversion of what the step exists to
prevent, arrived at silently. `--goal-field description <name>` is not a
substitute: it is an EXACT field match (it returns 0 on g-115-3803, whose
description provably contains the string, while `--goal-field status pending`
returns 915 -- so the flag works, it just does not mean "contains").

The solo/ownership tests stub `_solo` and `_owning_goals`. That is deliberate:
the real versions spawn pytest and query the live aspirations queues, so a
behavioural test of them would be slow, non-hermetic, and would change its
answer as the queue changes. What must not regress is the ROUTING between their
results and the four outcome buckets, which is pure logic and is what these pin.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
TARGET = SCRIPT_DIR.parent / "run-full-suite.py"
WRAPPER = SCRIPT_DIR.parent / "run-full-suite.sh"


def _load():
    spec = importlib.util.spec_from_file_location("run_full_suite_triage", TARGET)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_full_suite_triage"] = mod
    spec.loader.exec_module(mod)
    return mod


RFS = _load()


# ── _stem_forms: the measured defect ────────────────────────────────────────

def test_stem_forms_yields_both_prefixed_and_stripped():
    """A test_-prefixed file must be looked up BOTH ways.

    Stripping is what finds the owner: the live case that motivated this
    (test_fleet_config_parity -> g-115-3803) is reachable only via the
    stripped form.
    """
    forms = RFS._stem_forms("core/scripts/tests/test_fleet_config_parity.py")
    assert "test_fleet_config_parity" in forms
    assert "fleet_config_parity" in forms


def test_stem_forms_strips_only_the_leading_prefix():
    """Only the LEADING `test_` comes off, and only once."""
    forms = RFS._stem_forms("x/test_test_thing.py")
    assert forms == ["test_test_thing", "test_thing"]


def test_stem_forms_leaves_unprefixed_names_alone():
    """A file with no `test_` prefix yields exactly one form -- no empty string.

    An empty query form would substring-match EVERY goal title, turning the
    ownership check into "everything is owned" and suppressing all filing.
    """
    forms = RFS._stem_forms("core/scripts/tests/check_thing.py")
    assert forms == ["check_thing"]
    assert "" not in forms


# ── triage: log-level outcomes ──────────────────────────────────────────────

def test_triage_with_no_logs_is_setup_error(tmp_path):
    """rc=3, not 0. No logs means the measurement is absent, not clean."""
    assert RFS.triage(tmp_path, tmp_path, {}) == 3


def test_triage_contended_with_zero_failures_returns_invalid(tmp_path):
    """The most deceptive shape: every chunk line reads 0 failed, TOTAL looks
    like a pass, and only completeness is wrong. Must return 2 (re-measure),
    never 0, and must not present an empty candidate table as all-clear."""
    (tmp_path / "chunk-00.log").write_text("...... [ 45%]\n", encoding="utf-8")
    (tmp_path / "chunk-01.log").write_text(
        "...... [100%]\n6 passed in 1.0s\n", encoding="utf-8")
    assert RFS.triage(tmp_path, tmp_path, {}) == 2


def test_triage_clean_logs_with_no_failures_returns_zero(tmp_path):
    (tmp_path / "chunk-00.log").write_text(
        "...... [100%]\n6 passed in 1.0s\n", encoding="utf-8")
    assert RFS.triage(tmp_path, tmp_path, {}) == 0


# ── triage: the four candidate buckets ──────────────────────────────────────

def _log_with_failure(tmp_path, target="core/scripts/tests/test_thing.py"):
    (tmp_path / "chunk-00.log").write_text(
        ".....F [100%]\nFAILED " + target + "::test_x\n5 passed, 1 failed in 1.0s\n",
        encoding="utf-8")
    return target


def test_green_solo_is_environmental_and_files_nothing(tmp_path, monkeypatch, capsys):
    """Green solo falsifies contention in one measurement -> do not file."""
    _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (32, 0, None))
    monkeypatch.setattr(RFS, "_owning_goals", lambda p, r, tests=(): ([], 915))
    rc = RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert rc == 0
    assert "ENVIRONMENTAL" in out
    assert "FILE THESE" not in out


def test_all_environmental_does_not_claim_reds_are_owned(tmp_path, monkeypatch, capsys):
    """A fully-environmental run must NOT report 'every genuine red already has
    an owning goal' -- there were no genuine reds. Those are different findings
    and collapsing them reports a non-regression as a managed regression."""
    _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (32, 0, None))
    monkeypatch.setattr(RFS, "_owning_goals", lambda p, r, tests=(): ([], 915))
    RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert "no candidate reproduced solo" in out
    assert "already has an owning goal" not in out


def test_red_solo_unowned_is_filed(tmp_path, monkeypatch, capsys):
    """Reproduces solo AND no goal names it -> the one actionable bucket."""
    target = _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (10, 2, None))
    monkeypatch.setattr(RFS, "_owning_goals", lambda p, r, tests=(): ([], 915))
    rc = RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert rc == 1
    assert "FILE THESE" in out
    assert target in out
    assert "owner: NONE" in out


def test_red_solo_owned_is_not_filed(tmp_path, monkeypatch, capsys):
    """Genuine but already tracked -> report the owner, file nothing.

    This is the bucket the whole `_stem_forms` fix serves: without the stripped
    form this case would be mis-sorted into FILE THESE.
    """
    _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (10, 2, None))
    monkeypatch.setattr(
        RFS, "_owning_goals",
        lambda p, r, tests=(): ([("g-115-3803", "pending",
                                  "Investigate: fleet_config_parity", "exact")], 915))
    rc = RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert rc == 0
    assert "FILE THESE" not in out
    assert "g-115-3803" in out


def test_partial_owner_routes_to_verify_not_owned_and_not_filed(
        tmp_path, monkeypatch, capsys):
    """: a goal that names the FILE (or the subsystem) but not the
    failing test is a CANDIDATE, not an owner. Before this pin any non-empty
    owner list suppressed filing exactly like an exact owner -- the 2026-09-10
    cc-13 run counted 79 WEAK hits as ownership of test_release.py while five
    fixture-defect reds sat unfiled. The candidate gets its own bucket: not
    filed on the instrument's say-so, not suppressed either, and the exit code
    stays non-zero so nobody reads the run as settled.
    """
    target = _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (10, 2, None))
    monkeypatch.setattr(
        RFS, "_owning_goals",
        lambda p, r, tests=(): ([("g-115-10069", "pending",
                                  "Investigate: cc-03 had NO moto", "partial")], 915))
    rc = RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert rc == 1
    assert "VERIFY OWNERSHIP" in out and target in out and "g-115-10069" in out
    assert "genuine-VERIFY" in out
    assert "FILE THESE" not in out, "a candidate is not authority to file"
    assert "already has an owning goal" not in out, "a candidate is not ownership"
    assert "owner: g-115-10069" not in out and "candidate: g-115-10069" in out


def test_triage_passes_the_failing_test_names_to_the_ownership_join(
        tmp_path, monkeypatch):
    """The node-id bar needs the NAMES, so triage must hand them over."""
    _log_with_failure(tmp_path)
    seen = {}
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (10, 2, None))

    def _capture(p, r, tests=()):
        seen[p] = tuple(tests)
        return ([], 915)
    monkeypatch.setattr(RFS, "_owning_goals", _capture)
    RFS.triage(tmp_path, tmp_path, {})
    assert seen == {"core/scripts/tests/test_thing.py": ("test_x",)}


def test_solo_that_cannot_run_is_unclassified_not_clean(tmp_path, monkeypatch, capsys):
    """A candidate whose solo re-run errored must not be silently dropped into
    'environmental'. Unmeasured is not clean -- it exits non-zero and says so."""
    _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (None, None, "boom"))
    rc = RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert rc == 1
    assert "could not be re-run" in out
    assert "ENVIRONMENTAL" not in out


# ── wrapper: --triage must not fire the other two halves ────────────────────

def test_wrapper_short_circuits_triage_before_other_suites():
    """--triage re-reads logs; it runs no tests. The wrapper must exit before
    the invisible-suite and domain halves, which are full test runs whose exit
    codes would otherwise be folded into a chunk-log verdict.

    STATIC pin: a behavioural test would have to execute the real suites, which
    is precisely what this asserts does not happen.
    """
    text = WRAPPER.read_text(encoding="utf-8")
    i_triage = text.index('"--triage" ]')
    # Anchor on the CALL SITES, not the first mention. Both scripts are named in
    # explanatory comments ABOVE the python3 invocation, so a bare
    # .index("run-invisible-suites.sh") matches a comment at char 2972 and the
    # assertion inverts -- which is how this pin failed on its first run.
    i_invisible = text.index('bash "$SCRIPT_DIR/tests/run-invisible-suites.sh"')
    i_domain = text.index('bash "$WORLD_PATH/scripts/run-domain-tests.sh"')
    assert i_triage < i_invisible, "--triage guard must precede the invisible half"
    assert i_triage < i_domain, "--triage guard must precede the domain half"


# ── ownership must search DESCRIPTIONS, not titles alone ────────────────────

def _stub_query(monkeypatch, rows):
    """Stand in for `aspirations-query.sh --goal-status <s> --full`."""
    class _R:
        returncode = 0
        stdout = json.dumps(rows)
    monkeypatch.setattr(RFS.subprocess, "run", lambda *a, **k: _R())


def test_ownership_finds_a_goal_that_names_the_test_only_in_its_description():
    """The near-duplicate this feature caused on its first live use.

    g-115-4310 is pending and its DESCRIPTION names both failing test files; its
    TITLE names the DEFECT ("merge_backpressure breaks two pins ..."). A
    title-only search returned "owner: NONE" for two genuinely-owned reds, and
    the tool built to prevent duplicate filings was one step from causing one.

    A good goal title describes the defect, so this is the COMMON case: the
    better the title, the less likely it contains a test filename.
    """
    mp = pytest.MonkeyPatch()
    try:
        _stub_query(mp, [{
            "goal_id": "g-115-4310",
            "status": "pending",
            "title": "Fix: merge_backpressure breaks two pins -- not byte-commutative",
            "description": ("both pins red: "
                            "core/scripts/tests/test_merge_handlers_commutativity_property.py "
                            "and test_meta_write_class_conflict_retry.py"),
        }])
        owners, scanned = RFS._owning_goals(
            "core/scripts/tests/test_merge_handlers_commutativity_property.py", ".")
    finally:
        mp.undo()
    assert [o[0] for o in owners] == ["g-115-4310"]


def test_ownership_ignores_goals_that_do_not_name_the_test():
    """Substring scan must not match everything -- an over-broad owner check
    suppresses ALL filing, which fails in the silent direction."""
    mp = pytest.MonkeyPatch()
    try:
        _stub_query(mp, [{
            "goal_id": "g-999-99", "status": "pending",
            "title": "Unrelated work", "description": "nothing to do with tests",
        }])
        owners, scanned = RFS._owning_goals("core/scripts/tests/test_thing.py", ".")
    finally:
        mp.undo()
    assert owners == []


def test_ownership_queries_only_open_statuses():
    """A COMPLETED goal naming the test is not an owner -- it means the test was
    fixed and has REGRESSED, which is a thing to file, not to suppress. Every
    NON-terminal status is read (g-115-14163): a candidate or blocked goal that
    names the test owns it, and nobody may file a duplicate of it. Pinned against
    the store's own vocabulary at runtime, not a literal (rb-9405): a status
    added there and forgotten here turns this red."""
    import aspirations
    assert set(RFS.OPEN_STATUSES) == (set(aspirations.VALID_GOAL_STATUSES)
                                      - set(aspirations.TERMINAL_GOAL_STATUSES))
    assert len(RFS.OPEN_STATUSES) == len(set(RFS.OPEN_STATUSES))
    assert "completed" not in RFS.OPEN_STATUSES


# ── a run must leave exactly ONE run's logs behind ──────────────────────────

def test_run_clears_stale_chunk_logs_from_a_prior_run(tmp_path, monkeypatch):
    """A run at a lower --chunks count must not leave a higher-numbered chunk
    behind for --triage to read.

    MEASURED on this feature's first live use (2026-07-31, echo, cc-03): a
    16-chunk run left chunk-16..19 from a 20-chunk run 7.5h earlier, and
    --triage then read 20 logs for a 16-chunk run. Those four were clean so the
    verdict held by luck; a stale FAILED line injects a phantom candidate, and a
    stale INCOMPLETE chunk makes classify() call a healthy run contended.
    """
    fake_tests = tmp_path / "tests"
    fake_tests.mkdir()
    (fake_tests / "test_x.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    stale = out / "chunk-19.log"
    stale.write_text("FAILED some/old_test.py::test_gone\n", encoding="utf-8")

    monkeypatch.setattr(RFS, "TESTS_DIR", fake_tests)
    # _testpaths(), not TESTS_DIR, is the collection resolver () --
    # TESTS_DIR is only its last-resort fallback, so patching it alone left
    # main() collecting the REAL tree. Harmless until the argv-budget refusal
    # landed (), which then returned 2 BEFORE any chunk log was
    # written and reddened this test. PROJECT_ROOT follows because main()
    # narrates its roots as `d.relative_to(PROJECT_ROOT)` and tmp_path is
    # outside the repo. Same repair as test_run_full_suite_fleet_layout.py
    # ().
    monkeypatch.setattr(RFS, "_testpaths", lambda: [fake_tests])
    monkeypatch.setattr(RFS, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(RFS.subprocess, "run", lambda *a, **k: None)

    RFS.main(["--out", str(out), "--chunks", "1"])

    assert not stale.exists(), "stale chunk-19.log from a prior run was not cleared"
    assert (out / "chunk-00.log").exists(), "this run's chunk-00.log should exist"


# ── F1: a solo run that executed NOTHING is not a green ─────────────────────
#
# Found by /fresh-eyes-code on the code  shipped (echo, cc-03), each
# defect below re-measured independently 2026-08-01 (zeta, hostname cc-02,
# uname -r 6.8.0-136-generic) before any fix was written.

class _FakeRun:
    def __init__(self, returncode, stdout=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


def _stub_pytest(monkeypatch, returncode, stdout=""):
    monkeypatch.setattr(RFS.subprocess, "run",
                        lambda *a, **k: _FakeRun(returncode, stdout))


@pytest.mark.parametrize("rc,stdout,label", [
    (5, "no tests ran in 0.01s\n", "collected nothing (pytest rc=5)"),
    (4, "ERROR: file or directory not found\n", "usage error (rc=4)"),
    (2, "", "interrupted (rc=2)"),
    (127, "bash: pytest: command not found\n", "interpreter never started"),
    (0, "", "rc=0 but the log accounts for no tests at all"),
])
def test_solo_that_executed_no_tests_is_not_a_green(monkeypatch, rc, stdout, label):
    """`_parse_counts` maps EVERY one of these to (0, 0, 0).

    That is byte-identical to a clean pass, so before this pin `_solo` returned
    f == 0 and the caller printed "-> ENVIRONMENTAL (do not file)" -- silently
    discarding a real red. Measured: `_parse_counts("")`,
    `_parse_counts("bash: pytest: command not found")` and
    `_parse_counts("no tests ran in 0.01s")` all return (0, 0, 0).

    guard-2166 in the small: the empty population must return the UNSAFE
    verdict. Remove the completeness branch in `_solo` and every case here
    reverts to (0, 0, None), which reads as green.
    """
    _stub_pytest(monkeypatch, rc, stdout)
    p, f, err = RFS._solo("core/scripts/tests/test_thing.py", ".", {})
    assert err is not None, "%s was reported as a measurement" % label
    assert (p, f) == (None, None)


@pytest.mark.parametrize("rc,stdout", [
    (0, "32 passed in 4.0s\n"),
    (1, "10 passed, 2 failed in 4.0s\n"),
])
def test_solo_still_measures_when_tests_actually_ran(monkeypatch, rc, stdout):
    """The other half of the fix: a real run must NOT be refused.

    Without this, tightening `_solo` could pass the pin above by rejecting
    everything -- which would route every candidate to unclassified and make the
    whole triage useless.
    """
    _stub_pytest(monkeypatch, rc, stdout)
    p, f, err = RFS._solo("core/scripts/tests/test_thing.py", ".", {})
    assert err is None
    assert p is not None and f is not None


def test_zero_test_solo_routes_to_unclassified_not_environmental(
        tmp_path, monkeypatch, capsys):
    """End-to-end: the non-measurement must not exit 0 claiming nothing to file."""
    _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS.subprocess, "run",
                        lambda *a, **k: _FakeRun(5, "no tests ran in 0.01s\n"))
    rc = RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert rc == 1
    assert "ENVIRONMENTAL" not in out
    assert "COULD NOT RUN" in out


# ── F2: an unanswered ownership query is UNKNOWN, never UNOWNED ─────────────

def test_ownership_query_failure_is_not_a_true_negative(monkeypatch, capsys):
    """Both failure paths in `_owning_goals` fall through to an empty list.

    Measured: with `subprocess.run` stubbed to rc=1 -- the routine
    daemon-unreachable shape, and no-python-cli-fallback.md means there is NO
    CLI fallback beneath it -- `_owning_goals` returns []. Rendered as
    "owner: NONE", that is byte-identical to a true negative and authorises a
    duplicate filing. rb-245: verify the instrument answered before believing
    its zero.
    """
    monkeypatch.setattr(RFS.subprocess, "run", lambda *a, **k: _FakeRun(1, ""))
    owners, scanned = RFS._owning_goals("core/scripts/tests/test_thing.py", ".")
    assert (owners, scanned) == ([], 0)

    result = RFS._print_ownership("core/scripts/tests/test_thing.py", ".")
    out = capsys.readouterr().out
    assert result is None, "instrument failure must not present as 'no owner'"
    assert "UNKNOWN" in out and "instrument failure" in out
    assert "owner: NONE" not in out


def test_unanswered_ownership_keeps_the_exit_code_nonzero(
        tmp_path, monkeypatch, capsys):
    """A genuine red whose ownership is UNKNOWN is unclassified, not clean.

    It must not land in genuine_unowned either -- that would file a goal on the
    strength of a query that never ran.
    """
    _log_with_failure(tmp_path)
    monkeypatch.setattr(RFS, "_solo", lambda p, r, e: (10, 2, None))
    monkeypatch.setattr(RFS, "_owning_goals", lambda p, r, tests=(): ([], 0))
    rc = RFS.triage(tmp_path, tmp_path, {})
    out = capsys.readouterr().out
    assert rc == 1
    assert "UNANSWERED ownership query" in out
    assert "FILE THESE" not in out


def test_true_negative_still_reports_unowned_and_files(monkeypatch, capsys):
    """The instrument ANSWERED and found nothing -- that is real evidence.

    Pins that the F2 fix keys on 'did the query return rows', not on 'is the
    owner list empty'. Without this, a fix could call every empty result UNKNOWN
    and nothing would ever be filed again.
    """
    monkeypatch.setattr(
        RFS.subprocess, "run",
        lambda *a, **k: _FakeRun(0, json.dumps(
            [{"goal_id": "g-999-99", "status": "pending",
              "title": "Unrelated", "description": "nothing to do with it"}])))
    result = RFS._print_ownership("core/scripts/tests/test_thing.py", ".")
    out = capsys.readouterr().out
    assert result == []
    assert "owner: NONE" in out and "goal(s) scanned" in out


def test_unowned_message_declares_what_it_searched(monkeypatch, capsys):
    """The NONE branch must say what was SEARCHED, not only what was concluded.

    g-115-6139 / guard-4432. The message used to read "no goal in either queue
    names this test (N open goal(s) scanned)", and N is what made the gap
    invisible: it counts goals SCANNED, not fields or statuses SEARCHED, so a
    four-digit N reads as exhaustive and the reader stops there. Two exclusions
    were hidden behind it -- the scan is title+description (an outcome_note
    citation is not found), and it is OPEN-statuses only by design, so the
    single most likely explanation for a surprising NONE was the one the
    message did not mention.

    Measured on the live queue 2026-08-22 (alpha, cc-07), 2105 open goals /
    12.4 MB: across the 12 files that failed a real suite run, TITLE-only
    matching finds 7 of 29 owners (24.1%) and 5 of the 12 files have ZERO title
    hits. So the description half of the scan is load-bearing and worth naming
    -- a reader who assumes title-only would distrust a correct answer, and one
    who assumes "everything" would over-trust a NONE.
    """
    monkeypatch.setattr(
        RFS.subprocess, "run",
        lambda *a, **k: _FakeRun(0, json.dumps(
            [{"goal_id": "g-999-99", "status": "pending",
              "title": "Unrelated", "description": "nothing to do with it"}])))
    RFS._print_ownership("core/scripts/tests/test_thing.py", ".")
    out = capsys.readouterr().out

    for field in ("title", "description", "progress_note", "outcome_note"):
        assert field in out, (
            "must name the FIELDS searched (%s) -- otherwise the reader cannot "
            "tell a title-only scan from the four-field one (g-115-10242 "
            "widened the scan from title+description)" % field)
    assert "completed goals NOT searched" in out, (
        "must name what it did NOT search; an unqualified NONE reads as total")
    for status in RFS.OPEN_STATUSES:
        assert status in out, (
            f"must name the status scope ({status}) -- a COMPLETED goal naming "
            "this test is deliberately excluded, and that exclusion is the most "
            "likely explanation for a surprising NONE")
    assert "no goal in either queue" not in out, (
        "the old unqualified phrasing asserts a positive conclusion the scan "
        "cannot support (guard-4432)")


# ── : ONE unread open queue is UNKNOWN too, never NONE ───────────
#
# Measured 2026-10-22 (alpha, desktop-host): the pending read took 160 s
# (29.7 MB, 3,940 goals) against the old 120 s bound, so it raised and was
# skipped, and the 14 in-progress goals alone printed "owner: NONE ... (14
# goal(s) scanned)" for files that pending goals name. F2 above pins EVERY
# status failing; these pin ONE.

def _per_status_run(by_status, seen=None):
    """One answer per open status: a list is returned as rows, an exception is
    raised, a _FakeRun is returned as is (a bad rc or unparseable output). A
    status with no entry answers as an empty queue, so a test about two queues
    still means the same when OPEN_STATUSES grows (g-115-14163)."""
    def _run(cmd, *a, **k):
        status = cmd[cmd.index("--goal-status") + 1]
        if seen is not None:
            seen.append((status, k.get("timeout")))
        got = by_status.get(status, [])
        if isinstance(got, BaseException):
            raise got
        if isinstance(got, _FakeRun):
            return got
        return _FakeRun(0, json.dumps(got))
    return _run


_UNRELATED = [{"goal_id": "g-999-99", "status": "in-progress",
               "title": "Unrelated", "description": "nothing to do with it"}]


@pytest.mark.parametrize("failure, label", [
    (RFS.subprocess.TimeoutExpired("aspirations-query.sh", 300), "TimeoutExpired"),
    (_FakeRun(1, ""), "rc=1"),
    (_FakeRun(0, "not json"), "unparseable output"),
    #  (probe B5): the query answers an EMPTY status with "[]" (measured
    # 2026-10-28, `--goal-status expired`: rc=0, 2 bytes), so rc=0 with nothing on
    # stdout is a read that returned nothing, not a queue that holds nothing. The
    # other three are the same value reaching the caller by routes that never raise
    # (guard-2521): JSON that is not a goal list parsed fine and became [].
    (_FakeRun(0, ""), "empty output"),
    (_FakeRun(0, "null"), "unexpected output shape"),
    (_FakeRun(0, '{"error": "daemon down"}'), "unexpected output shape"),
])
def test_one_unread_open_queue_is_unknown_not_none(monkeypatch, capsys, failure, label):
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": failure, "in-progress": _UNRELATED}))
    assert RFS._owning_goals("core/scripts/tests/test_thing.py", ".") == ([], 0)
    result = RFS._print_ownership("core/scripts/tests/test_thing.py", ".")
    out = capsys.readouterr().out
    assert result is None, "a negative over an unread queue is not evidence"
    assert "owner: NONE" not in out
    assert "UNKNOWN" in out and "NOT searched" in out
    assert "pending (%s)" % label in out, "must name WHICH queue went unread"

    # Positive control: the same stub with pending ANSWERING is a true negative,
    # so the UNKNOWN above comes from the failed read and from nothing else.
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": [], "in-progress": _UNRELATED}))
    assert RFS._print_ownership("core/scripts/tests/test_thing.py", ".") == []
    assert "owner: NONE" in capsys.readouterr().out


def test_an_exact_owner_in_an_answered_queue_stands_when_another_fails(
        monkeypatch, capsys):
    """Positive evidence survives a failed read: a goal naming the file AND the
    failing test owns it, whichever queue went unread."""
    owner = {"goal_id": "g-999-01", "status": "in-progress",
             "title": "Fix: the pipe-close reds",
             "description": "test_thing.py::test_alpha fails on Windows"}
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": RFS.subprocess.TimeoutExpired("q", 300), "in-progress": [owner]}))
    owners, scanned = RFS._owning_goals(
        "core/scripts/tests/test_thing.py", ".", tests=["test_alpha"])
    assert [(o[0], o[3]) for o in owners] == [("g-999-01", "exact")]
    assert scanned == 1
    RFS._print_ownership("core/scripts/tests/test_thing.py", ".", tests=["test_alpha"])
    out = capsys.readouterr().out
    assert "owner: g-999-01" in out and "UNKNOWN" not in out


def test_a_partial_hit_does_not_stand_in_for_an_unread_queue(monkeypatch):
    """A file-only citation is a candidate (guard-1801), and an exact owner in the
    unread queue would outrank it, so with a queue unread it settles nothing."""
    cand = {"goal_id": "g-999-02", "status": "in-progress",
            "title": "Investigate: thing", "description": "reds live in test_thing.py"}
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": RFS.subprocess.TimeoutExpired("q", 300), "in-progress": [cand]}))
    assert RFS._owning_goals(
        "core/scripts/tests/test_thing.py", ".", tests=["test_alpha"]) == ([], 0)

    # Positive control: with both queues answering, the same goal is a candidate.
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": [], "in-progress": [cand]}))
    owners, _ = RFS._owning_goals(
        "core/scripts/tests/test_thing.py", ".", tests=["test_alpha"])
    assert [(o[0], o[3]) for o in owners] == [("g-999-02", "partial")]


def test_each_queue_read_gets_the_measured_timeout(monkeypatch):
    """Pin the wiring as well as the number: every open-status read carries
    OWNERSHIP_QUERY_TIMEOUT_S, and it sits above the measured 160 s read."""
    seen = []
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": [], "in-progress": []}, seen))
    RFS._owning_goals("core/scripts/tests/test_thing.py", ".")
    assert seen == [(s, RFS.OWNERSHIP_QUERY_TIMEOUT_S) for s in RFS.OPEN_STATUSES]
    assert RFS.OWNERSHIP_QUERY_TIMEOUT_S > 160, "below the measured pending read"


# ── : one read of the open queues answers every red ──────────────
#
# run-scoped-suite --triage asks the ownership join about EVERY red of a FAIL,
# and the pending read above takes minutes on a Windows box. `_read_open_queues`
# reads once; `_owning_goals(queues=...)` scans that read instead of its own.

_OWNER = {"goal_id": "g-999-01", "status": "in-progress",
          "title": "Fix: the pipe-close reds",
          "description": "test_thing.py::test_alpha fails on Windows"}


def test_one_queue_read_answers_every_red_as_a_fresh_read_would(monkeypatch):
    seen = []
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": _UNRELATED, "in-progress": [_OWNER]}, seen))
    queues = RFS._read_open_queues(".")
    assert [s for s, _ in seen] == list(RFS.OPEN_STATUSES)
    fresh = {t: RFS._owning_goals("core/scripts/tests/test_thing.py", ".", tests=[t])
             for t in ("test_alpha", "test_beta")}

    monkeypatch.setattr(RFS.subprocess, "run",
                        lambda *a, **k: pytest.fail("queues= must not read again"))
    for test, want in (("test_alpha", "exact"), ("test_beta", "partial")):
        owners, scanned = RFS._owning_goals(
            "core/scripts/tests/test_thing.py", ".", tests=[test], queues=queues)
        assert [(o[0], o[3]) for o in owners] == [("g-999-01", want)]
        assert scanned == 2
        assert (owners, scanned) == fresh[test]


def test_an_unread_queue_in_a_shared_read_is_unknown_for_every_red(monkeypatch):
    monkeypatch.setattr(RFS.subprocess, "run", _per_status_run(
        {"pending": RFS.subprocess.TimeoutExpired("q", 300), "in-progress": [_OWNER]}))
    rows, unsearched = RFS._read_open_queues(".")
    # pending went unread; in-progress holds the owner; every later status answered empty
    assert rows == [[_OWNER]] + [[] for _ in RFS.OPEN_STATUSES[2:]]
    assert unsearched == ["pending (TimeoutExpired)"]
    for test in ("test_beta", "test_gamma"):
        assert RFS._owning_goals("core/scripts/tests/test_thing.py", ".",
                                 tests=[test], queues=(rows, unsearched)) == ([], 0)
        assert RFS._UNSEARCHED_STATUSES == ["pending (TimeoutExpired)"]
    assert unsearched == ["pending (TimeoutExpired)"], "the shared read was mutated"


# ── : a goal no Body selects yet still owns the red it names ─────
#
# Measured 2026-11-07 (alpha, desktop-host) on the live queue with this
# module's own join: test_stop_hook_gate_integration's red was named in the
# TITLE of candidate , and the join offered only a partial match on
# an unrelated pending goal, because it read pending and in-progress alone.

_NAMES_ALPHA = {"goal_id": "g-999-03", "title": "Fix: test_thing.py::test_alpha takes 350 s",
                "description": "filed from a triage"}
_DONE_ALPHA = {"goal_id": "g-999-04", "status": "completed",
               "title": "Fix: test_thing.py::test_alpha", "description": "fixed once"}


def _store_by_status(*goals):
    """The query as the store answers it: each status returns its OWN goals, so
    a status the join never asks about is never seen."""
    by = {}
    for g in goals:
        by.setdefault(g["status"], []).append(g)
    return lambda cmd, *a, **k: _FakeRun(
        0, json.dumps(by.get(cmd[cmd.index("--goal-status") + 1], [])))


@pytest.mark.parametrize("status", ["candidate", "blocked"])
def test_a_goal_no_body_selects_yet_owns_the_red_it_names(monkeypatch, capsys, status):
    monkeypatch.setattr(RFS.subprocess, "run",
                        _store_by_status(dict(_NAMES_ALPHA, status=status), _DONE_ALPHA))
    owners, scanned = RFS._owning_goals(
        "core/scripts/tests/test_thing.py", ".", tests=["test_alpha"])
    assert [(o[0], o[1], o[3]) for o in owners] == [("g-999-03", status, "exact")]
    RFS._print_ownership("core/scripts/tests/test_thing.py", ".", tests=["test_alpha"])
    out = capsys.readouterr().out
    assert "owner: g-999-03 [%s]" % status in out
    assert RFS.OWNER_NOT_SELECTABLE[status] in out, (
        "an owner nobody can pick up yet must say so, or 'owner:' reads as work in hand")


def test_a_completed_goal_that_names_the_red_is_not_its_owner(monkeypatch, capsys):
    """The negative control, from the same store: only a COMPLETED record names
    the test, and the in-progress goal beside it proves the read answered."""
    monkeypatch.setattr(RFS.subprocess, "run", _store_by_status(_DONE_ALPHA, *_UNRELATED))
    assert RFS._owning_goals(
        "core/scripts/tests/test_thing.py", ".", tests=["test_alpha"]) == ([], 1)
    assert RFS._print_ownership(
        "core/scripts/tests/test_thing.py", ".", tests=["test_alpha"]) == []
    assert "owner: NONE" in capsys.readouterr().out


# ── F3: a shared subsystem name is not ownership (guard-1801) ───────────────

_PARITY = "core/scripts/tests/test_fleet_config_parity.py"


def test_exact_test_file_match_wins_over_subsystem_name_matches(monkeypatch):
    """Measured live 2026-08-01: `_owning_goals` on this file matched TEN open
    goals; exactly one (g-115-3803) owns the failing tests. The rest merely
    discuss `fleet_config_parity` as a subsystem.

    `_stem_forms` widens the QUERY by stripping `test_` and `_owning_goals`
    widens the FIELD to the whole description; together they turn a filename
    lookup into a topic search. Over-match is the SILENT direction -- a spurious
    owner suppresses all filing and exits 0 printing "every genuine red already
    has an owning goal" (guard-1801: a shared file path is not ownership).
    """
    _stub_query(monkeypatch, [
        {"goal_id": "g-115-3803", "status": "pending",
         "title": "Investigate: fleet_config_parity CLI-lane collector exits 1",
         "description": ("the failing pins live in test_fleet_config_parity.py::"
                         "test_env_key_set_parity")},
        {"goal_id": "g-115-3221", "status": "pending",
         "title": "Investigate: which config values resolve through >1 lane",
         "description": "context: fleet_config_parity covers the env key set"},
        {"goal_id": "g-115-3344", "status": "pending",
         "title": "Idea: fleet_config_parity checks KEY SET but not VALUE SHAPE",
         "description": "no test file named here"},
    ])
    owners, scanned = RFS._owning_goals(_PARITY, ".", tests=["test_env_key_set_parity"])
    assert [o[0] for o in owners] == ["g-115-3803"]
    assert {o[3] for o in owners} == {"exact"}
    assert scanned > 0


def test_a_file_only_citation_is_partial_and_names_no_owner(monkeypatch, capsys):
    """ shape (c): the bar guard-1801 sets is the failing TEST, so a
    goal that names only the file is a candidate to open, never settled
    ownership. Before this pin the full test_<stem> form scored `exact`.
    """
    _stub_query(monkeypatch, [
        {"goal_id": "g-115-3803", "status": "pending",
         "title": "Investigate: fleet_config_parity CLI-lane collector exits 1",
         "description": "the failing pins live in test_fleet_config_parity.py"},
    ])
    owners, _ = RFS._owning_goals(_PARITY, ".", tests=["test_env_key_set_parity"])
    assert [(o[0], o[3]) for o in owners] == [("g-115-3803", "partial")]
    RFS._print_ownership(_PARITY, ".", tests=["test_env_key_set_parity"])
    out = capsys.readouterr().out
    assert "candidate: g-115-3803" in out and "owner: g-115-3803" not in out


def test_stripped_form_is_a_fallback_and_is_labelled_weak(monkeypatch, capsys):
    """When NOTHING names the test file, the subsystem hits are still shown --
    losing g-115-4310 (owner only via its description) is the opposite failure
    and is pinned above. But they are labelled, because they are not ownership.
    """
    _stub_query(monkeypatch, [
        {"goal_id": "g-115-3221", "status": "pending",
         "title": "Investigate: config lanes",
         "description": "context: fleet_config_parity covers the env key set"},
    ])
    owners, _ = RFS._owning_goals(_PARITY, ".")
    assert [o[0] for o in owners] == ["g-115-3221"]
    assert {o[3] for o in owners} == {"weak"}

    RFS._print_ownership(_PARITY, ".")
    assert "WEAK match" in capsys.readouterr().out


# ── : the join scores the failing TEST, in every narrative field ──
#
# Measured 2026-09-18 (zeta, cc-02) on the 59 GENUINE reds of a 4-chunk run,
# and re-measured 2026-09-22 (alpha worker Body, cc-07) against a 3,067-goal
# open-queue snapshot with the OLD and NEW predicates side by side. Each pin
# below is one live shape from those measurements; the goal ids are the real
# records, the text is the minimal replica of what they carry.

_NOISE = "core/scripts/tests/test_capability_gate_table_token_noise.py"
_NOISE_TEST = "test_table_defer_does_not_falsely_block"


def test_failing_tests_keeps_the_node_id_half_of_each_failed_line():
    """The names are what the ownership bar scores on; the parse must keep them
    and drop everything pytest adds around them."""
    blob = "\n".join([
        "FAILED a/test_one.py::test_alpha - AssertionError: x",
        "FAILED a/test_one.py::TestKlass::test_beta[param-1] - boom",
        "FAILED b/test_two.py::test_gamma",
        "FAILED c/test_three.py",
        "not a failed line :: FAILED nope",
    ])
    assert RFS.failing_tests(blob) == {
        "a/test_one.py": ["test_alpha", "test_beta"],
        "b/test_two.py": ["test_gamma"],
        "c/test_three.py": [],
    }
    # and it agrees with failing_files on the file set
    assert set(RFS.failing_tests(blob)) == set(RFS.failing_files(blob))


def test_owner_that_names_the_node_id_only_in_its_progress_note_is_exact(monkeypatch):
    """DIRECTION A.  carried three confirmed failures of the node id in
    its progress_note and nothing in title/description; it never printed, and a
    reader following guard-1801 would have filed a duplicate of a goal that had
    tracked the red for weeks.
    """
    _stub_query(monkeypatch, [
        {"goal_id": "g-115-7335", "status": "pending",
         "title": "Investigate: capability-gate matches the bare token 'land'",
         "description": "g-115-3656's disqualifier covers skill-NAME tokens only",
         "progress_note": ("NEW TOKEN: 'ledger'. " + _NOISE.split("/")[-1] + "::"
                           + _NOISE_TEST + " FAILED. Gate payload: matches=[...]")},
    ])
    owners, _ = RFS._owning_goals(_NOISE, ".", tests=[_NOISE_TEST])
    assert [(o[0], o[3]) for o in owners] == [("g-115-7335", "exact")]


def test_owner_that_names_the_node_id_only_in_its_outcome_note_is_exact(monkeypatch):
    """ named test_reducer_promotion.py::test_shipped_config_is_default_off
    only in its outcome_note; the 2026-09-11 cc-13 run had to add it BY HAND
    ("the probe missed it because that goal never names the test file").
    """
    _stub_query(monkeypatch, [
        {"goal_id": "g-306-294", "status": "pending",
         "title": "Kill-test lane for reducer self-promotion",
         "description": "GATE G2 of reducer_promotion refuses every input",
         "outcome_note": ("4. test_shipped_config_is_default_off updated DONE "
                          "(66/66 green in test_reducer_promotion.py)")},
    ])
    owners, _ = RFS._owning_goals(
        "core/scripts/tests/test_reducer_promotion.py", ".",
        tests=["test_shipped_config_is_default_off"])
    assert [(o[0], o[3]) for o in owners] == [("g-306-294", "exact")]


def test_disclaimer_that_quotes_the_file_is_partial_and_loses_to_a_real_owner(monkeypatch):
    """DIRECTION B, with its positive control (guard-4166).

    g-115-10069 quoted test_raw_append_ensure_local_sweep.py in the act of
    disowning it ("... already red on this box before anything I did"). The
    old full-form rule scored it `exact` and it suppressed filing across several
    runs while the defect underneath was real (g-115-10241, which names the
    node id). Two runs: alone, the disclaimer is `partial`; beside the real
    owner, the real owner is the only row.
    """
    sweep = "core/scripts/tests/test_raw_append_ensure_local_sweep.py"
    test = "test_no_unguarded_raw_append_in_daemon_source"
    disclaimer = {
        "goal_id": "g-115-10069", "status": "pending",
        "title": "Investigate: cc-03 had NO moto, so ~113 own-cloud tests were dark",
        "description": ("22 of the 28 sit in files with NO moto reference (... "
                        "core/scripts/tests/test_raw_append_ensure_local_sweep.py 1) "
                        "and so were already red on this box before the moto install"),
    }
    owner = {
        "goal_id": "g-115-10241", "status": "pending",
        "title": "Fix: wm_write.py archive_evicted_capture_local() raw-appends",
        "description": ("THE RED: " + sweep + "::" + test + " FAILS on exactly ONE "
                        "offender: mind_api/src/endpoints/wm_write.py:310"),
    }
    _stub_query(monkeypatch, [disclaimer])
    owners, _ = RFS._owning_goals(sweep, ".", tests=[test])
    assert [(o[0], o[3]) for o in owners] == [("g-115-10069", "partial")]

    _stub_query(monkeypatch, [disclaimer, owner])
    owners, _ = RFS._owning_goals(sweep, ".", tests=[test])
    assert [(o[0], o[3]) for o in owners] == [("g-115-10241", "exact")]


def test_node_id_cited_in_a_not_mine_sentence_is_demoted_with_positive_control(monkeypatch):
    """The demotion aid, and the control that proves it is the phrase that
    demotes (guard-4166 / guard-2903: an absence needs a control that flips).
    Same node id, same goal, one sentence differs.
    """
    node = _NOISE.split("/")[-1] + "::" + _NOISE_TEST
    demoted = {"goal_id": "g-115-4434", "status": "pending", "title": "Fix: x",
               "description": node + " FAILED here too, but it is not mine -- "
                                     "already red before this change"}
    owning = {"goal_id": "g-115-4434", "status": "pending", "title": "Fix: x",
              "description": node + " FAILED here; root cause is in this goal"}
    _stub_query(monkeypatch, [demoted])
    owners, _ = RFS._owning_goals(_NOISE, ".", tests=[_NOISE_TEST])
    assert [(o[0], o[3]) for o in owners] == [("g-115-4434", "partial")]
    _stub_query(monkeypatch, [owning])
    owners, _ = RFS._owning_goals(_NOISE, ".", tests=[_NOISE_TEST])
    assert [(o[0], o[3]) for o in owners] == [("g-115-4434", "exact")]


# A not-mine phrase disowns the test its own list item or paragraph cites
# (). The names are placeholders; the shape is the measured record's.
_PARSER = "core/scripts/tests/test_widget_parser.py"
_PARSER_TEST = "test_refresh_window"
_OTHER_ITEM = ("test_widget_cache.py::test_evicts_oldest is red on this box; that test "
               "is owned by g-1-7, so do not duplicate it.")
_OUR_ITEM = ("test_widget_parser.py::test_refresh_window: the window is read before "
             "the cache warms, and this goal moves the read after it.")


def _owner_strength(monkeypatch, description):
    _stub_query(monkeypatch, [{"goal_id": "g-1-1", "status": "pending",
                               "title": "Fix: refresh window order",
                               "description": description}])
    owners, _ = RFS._owning_goals(_PARSER, ".", tests=[_PARSER_TEST])
    return [(o[0], o[3]) for o in owners]


@pytest.mark.parametrize("first, second", [
    ("1. ", "\n2. "), ("- ", "\n- "), ("(a) ", "\n(b) "), ("", "\n\n"),
], ids=["numbered", "bullet", "lettered", "paragraph"])
def test_a_disclaimer_in_the_previous_list_item_stays_with_that_items_test(
        monkeypatch, first, second):
    """: item 1 disowned ANOTHER red ("that test is owned by g-..."), item 2
    named this goal's own red beside its file, and the 220-character window lent item
    1's phrase to item 2, so triage read the real owner as partial. Positive control:
    the same text with the disclaimer inside item 2 still demotes (guard-4166)."""
    owning = first + _OTHER_ITEM + second + _OUR_ITEM
    assert _owner_strength(monkeypatch, owning) == [("g-1-1", "exact")]
    assert _owner_strength(monkeypatch, owning + " It is pre-existing, not mine.") == [
        ("g-1-1", "partial")]


@pytest.mark.parametrize("header", [
    "Reds on this box, pre-existing and not mine (test_widget_cache.py fails too):",
    "Pre-existing, not mine: test_widget_parser fails here since the base image moved:",
], ids=["names-another-file", "names-its-own-file"])
def test_a_header_that_cites_no_test_still_disowns_the_list_under_it(monkeypatch, header):
    """A unit that cites no test, such as a header over a list, disowns what follows it.
    A file is not a test: "test_widget_cache.py" ends in ".py", and the bare
    "test_widget_parser" is this goal's own file, so neither may hand the header to
    another test and promote the goal back to exact."""
    assert _owner_strength(monkeypatch, header + "\n1. " + _OUR_ITEM) == [
        ("g-1-1", "partial")]


def test_a_previous_item_that_names_this_test_still_disowns_it(monkeypatch):
    """The other direction: a neighbouring item that names THIS goal's red beside
    another one still disowns it, so the goal stays a candidate, not an owner."""
    desc = ("1. test_widget_cache.py::test_evicts_oldest and test_refresh_window are "
            "pre-existing, not mine.\n2. " + _OUR_ITEM)
    assert _owner_strength(monkeypatch, desc) == [("g-1-1", "partial")]


def test_a_test_name_without_its_file_is_partial_not_exact(monkeypatch):
    """The bar is the node id, not either half of it: a bare function name is an
    ambiguous citation (which file's test_roundtrip?), so it is a candidate."""
    _stub_query(monkeypatch, [
        {"goal_id": "g-1-1", "status": "pending", "title": "Fix: something",
         "description": _NOISE_TEST + " fails since yesterday"},
    ])
    owners, _ = RFS._owning_goals(_NOISE, ".", tests=[_NOISE_TEST])
    assert [(o[0], o[3]) for o in owners] == [("g-1-1", "partial")]


_FAR_APART = ("Fix the fixture ordering in core/scripts/tests/test_thing.py so setup is "
              "deterministic. The reducer path also needs its lock handling, retry budget and "
              "journal flush cadence reviewed before the next promotion goes out to the fleet, "
              "and the release notes need a paragraph on the new defaults for operators. "
              "Separately, test_alpha in another module is flaky on Windows.")


@pytest.mark.parametrize("fields, want", [
    #  (probe B3): the file in one sentence and a same-named test in an
    # unrelated one is two citations, not the failing node id.
    ({"description": _FAR_APART}, "partial"),
    ({"title": "Fix: test_thing.py ordering", "progress_note": "test_alpha reproduces"}, "partial"),
    ({"description": "see core/scripts/tests/test_thing.py\n\ntest_alpha is flaky"}, "partial"),
    # Positive controls (guard-4166): the same goals citing the pair together still own it.
    ({"description": "core/scripts/tests/test_thing.py::test_alpha fails on Windows"}, "exact"),
    ({"description": "Fix the order in test_thing.py, where test_alpha asserts the wrong thing"}, "exact"),
    ({"progress_note": "4. test_alpha updated DONE (66/66 green in test_thing.py)"}, "exact"),
])
def test_exact_needs_the_test_cited_beside_its_file(monkeypatch, fields, want):
    gap = _FAR_APART.index("test_alpha") - (_FAR_APART.index("test_thing") + len("test_thing"))
    assert gap > 240, "the fixture must stay far apart whatever the window is tuned to"
    _stub_query(monkeypatch, [{"goal_id": "g-1-1", "status": "pending", "title": "Fix: x",
                               "description": "", **fields}])
    owners, _ = RFS._owning_goals("core/scripts/tests/test_thing.py", ".", tests=["test_alpha"])
    assert [(o[0], o[3]) for o in owners] == [("g-1-1", want)]


def test_separator_normalization_finds_a_title_that_spells_the_stem_with_spaces(monkeypatch):
    """THIRD VARIANT (, cc-09, 2026-09-03): triage printed FILE THESE for
    test_reducer_selection_policy.py while g-306-419 "Reducer selection policy:
    ..." was pending and owned it -- the stem spells its words with underscores,
    the title with spaces. Surfaced as a subsystem candidate (weak), which is
    the honest strength for a title match.
    """
    _stub_query(monkeypatch, [
        {"goal_id": "g-306-419", "status": "pending",
         "title": ("Reducer selection policy: with three or more live worker "
                   "Bodies the reducer stops competing for ordinary goals"),
         "description": "spec only, no test file named here"},
    ])
    owners, _ = RFS._owning_goals(
        "core/scripts/tests/test_reducer_selection_policy.py", ".",
        tests=["test_worker_is_decided_by_BODY_ROLE_alone_and_first"])
    assert [(o[0], o[3]) for o in owners] == [("g-306-419", "weak")]


def test_form_pattern_is_still_boundary_guarded_after_separator_flex():
    """Flexible separators must not re-open the substring hole the boundary
    guard closed: `thing` still must not match `nothing`, and a spaced form
    must not match across an unrelated word."""
    p = RFS._form_pattern("thing")
    assert not p.search("nothing to do with it") and p.search("the thing broke")
    p = RFS._form_pattern("reducer_selection_policy")
    assert p.search("reducer selection policy:") and p.search("test_reducer_selection_policy.py")
    assert not p.search("reducer selection policyx") and not p.search("reducer selectionpolicy")


def test_narrative_hay_flattens_every_field_shape():
    """outcome_notes (plural) exists on some records and may be a list."""
    hay = RFS._narrative_hay({"title": "T", "description": None,
                              "progress_note": "P", "outcome_note": "O",
                              "outcome_notes": ["N1", {"k": "N2"}]})
    for tok in ("t", "p", "o", "n1", "n2"):
        assert tok in hay


# ── F4: never hand bash a str(WindowsPath) — repo-wide (guard-581) ──────────

PRODUCTION_SCRIPTS = sorted(p for p in SCRIPT_DIR.parent.glob("*.py"))


def test_no_production_script_passes_a_str_path_to_bash():
    """Repo-wide source pin. File-scoped copies of this cannot hold the class.

    `str(WindowsPath)` reaches bash with backslashes, which it treats as escape
    introducers and strips -- so the script path silently becomes nonexistent,
    the wrapper "fails", and the caller reports a confident wrong answer. It is
    invisible on Linux, where `str()` and `.as_posix()` are identical by
    definition, so a green suite on one OS is not evidence (guard-581).

    Measured 2026-08-01: 8 live sites across 7 files -- and the enforcer's own
    `check-no-bare-bash.py` fix hint prescribed exactly this shape as its
    `tests:` remedy, so an author fixing guard-580 was shown the guard-581
    defect by the gate, at the one moment they were looking for something to
    copy. That hint now prescribes `.as_posix()` on both lines.

    Comment lines are excluded so a file may still NAME the forbidden shape in
    prose -- this file and that hint both do.

    THE PREDICATE IS THE LITERAL `[BASH, str(`, not "`[BASH,` and `str(` on one
    line". The looser form is what the file-scoped ancestor of this pin used, and
    it was correct THERE only because that file's population was one file. Widened
    repo-wide it produced two false positives on the first run, both measured:
    `_runtime_bash.py:94` is `bash_cmd` ITSELF (`[BASH, Path(script).as_posix(),
    *(str(a) for a in args)]` -- the `str()` stringifies ARGUMENTS, which is the
    correct implementation), and `product-repo-freshness.py:213` is
    `[BASH, *argv] if str(argv[0]).endswith(".sh")` -- a type-safe suffix check
    whose single caller passes a forward-slash string literal, verified by reading
    it. A predicate that is right on a narrow population can be wrong once the
    population widens (guard-1802's shape, inverted).

    SO BE CLEAR WHAT THIS DOES NOT COVER: only the LITERAL idiom. A variable
    path -- `[BASH, some_path]`, `[BASH, *argv]` -- is invisible to it, and that
    shape is a real guard-581 exposure whenever the variable holds a Path. Do
    not read a green here as full guard-581 coverage. Probed 2026-08-01 (zeta):
    all 3 remaining bare-BASH production sites are safe by construction -- two
    are `[BASH, "-s"]` with the script on stdin (no path argument at all) and
    one is `[BASH, gh_bin()]`, where gh_bin() returns os.environ["GH_BIN"] or
    the literal "gh", never a Path. Zero live instances today; the gap is about
    tomorrow. Tightening the predicate to catch them would reintroduce the false
    positives above, so the honest boundary is a narrow pin plus this note.
    """
    offenders = []
    for path in PRODUCTION_SCRIPTS:
        for i, ln in enumerate(
                path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "[BASH, str(" in ln and not ln.lstrip().startswith("#"):
                offenders.append("%s:%d %s" % (path.name, i, ln.strip()[:80]))
    assert not offenders, (
        "guard-581: pass wrapper paths through bash_cmd(...) or Path(...).as_posix(), "
        "never [BASH, str(path)]. Offending line(s): %r" % offenders)


def test_the_str_path_pin_is_not_vacuous():
    """guard-2166: an all()-shaped pin passes on an empty population.

    If the glob stops finding scripts, or every bash callsite is deleted, the
    pin above goes green having verified nothing. Assert the population exists
    and that the safe shape is actually in use.
    """
    assert len(PRODUCTION_SCRIPTS) > 100, (
        "production script glob returned %d files -- the pin above is scanning "
        "almost nothing" % len(PRODUCTION_SCRIPTS))
    users = [p.name for p in PRODUCTION_SCRIPTS
             if "bash_cmd(" in p.read_text(encoding="utf-8", errors="replace")]
    assert len(users) >= 5, (
        "only %d script(s) call bash_cmd() -- if wrapper invocation moved to a "
        "new idiom this pin is measuring a dead pattern: %r" % (len(users), users))


def test_the_enforcer_hint_does_not_prescribe_the_defect():
    """The root, not a symptom. `check-no-bare-bash.py` is read at the exact
    moment an author wants a shape to copy; a remedy there that satisfies
    guard-580 while violating guard-581 propagates the second defect under the
    authority of the first gate. That is the mechanism behind the 8 sites.
    """
    src = (SCRIPT_DIR.parent / "check-no-bare-bash.py").read_text(encoding="utf-8")
    hint = src[src.index("def _fix_hint"):]
    hint = hint[:hint.index("def main")]
    # Only the lines that SHOW a call shape. The hint also WARNS about str(Path)
    # in prose, and matching that too would forbid it from naming what to avoid.
    prescriptions = [ln for ln in hint.splitlines()
                     if not ln.lstrip().startswith("#")
                     and "subprocess.run(" in ln and "str(" in ln]
    assert not prescriptions, (
        "the fix hint prescribes a str(path) bash invocation: %r" % prescriptions)
    assert "as_posix" in hint, "the hint must show the safe script-path shape"
