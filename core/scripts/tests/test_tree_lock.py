"""Advisory working-tree lock ().

The subject sits in front of iteration-push.sh, which EVERY Body runs EVERY
cycle. That asymmetry drives the whole test file: a lock that wrongly ALLOWS
costs one bad merge, while a lock that wrongly REFUSES silently freezes
framework sync for a box and turns "resume on local code" into permanent
staleness. So most of these tests pin the PROCEED branches, and exactly one
pins the refusal.

The bug this file exists to keep dead: `acquire` originally recorded
`os.getpid()` as the holder. It runs as a short-lived CLI invocation, so that
pid was always gone by the time anyone called `check` — every lock read as
`dead-holder`, the single blocking branch was unreachable, and the gate was
inert while looking entirely correct. It was caught by an end-to-end smoke run,
not by any unit test, which is why the pid-provenance tests below are here.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tree_lock as tl  # noqa: E402
from _bash_helpers import BASH  # noqa: E402


MINE = "sid-mine-0001"
THEIRS = "sid-theirs-0002"


def _rec(**over):
    base = {"holder_sid": THEIRS, "holder_agent": "alpha", "holder_pid": os.getpid(),
            "reason": "suite run", "acquired_at": time.time(), "ttl_seconds": 600}
    base.update(over)
    return base


# ── the ONE refusal ─────────────────────────────────────────────────────────


def test_fresh_lock_from_a_live_foreign_holder_BLOCKS():
    # The only condition that may ever block. os.getpid() is this test process,
    # which is by definition alive.
    v = tl.evaluate(_rec(), MINE)
    assert v["blocked"] is True
    assert v["state"] == "held"


def test_the_blocking_message_names_the_holder_and_the_reason():
    # A gate that refuses without saying who holds the tree sends the reader to
    # debug their own box. Both facts must be in the one line they will see.
    v = tl.evaluate(_rec(reason="full-suite run"), MINE)
    assert THEIRS[:8] in v["reason"]
    assert "full-suite run" in v["reason"]


# ── everything else PROCEEDS (the fail-safe direction) ──────────────────────


class TestFailsOpen:
    def test_absent_lock_proceeds(self):
        assert tl.evaluate(None, MINE)["blocked"] is False

    def test_my_own_lock_proceeds(self):
        # A Body must never deadlock against itself — this is the branch that
        # makes the lock re-entrant across the many scripts one unit runs.
        assert tl.evaluate(_rec(holder_sid=MINE), MINE)["blocked"] is False

    def test_expired_lock_proceeds(self):
        v = tl.evaluate(_rec(acquired_at=time.time() - 5000, ttl_seconds=600), MINE)
        assert v["blocked"] is False
        assert v["state"] == "expired"

    def test_dead_holder_proceeds_before_the_ttl_expires(self):
        # Self-healing: a killed suite frees the tree at once rather than after
        # 90 minutes. 999999 is not a live pid on any box this runs on.
        v = tl.evaluate(_rec(holder_pid=999999), MINE)
        assert v["blocked"] is False
        assert v["state"] == "dead-holder"

    def test_missing_holder_sid_proceeds(self):
        assert tl.evaluate({"acquired_at": time.time(), "ttl_seconds": 600}, MINE)["blocked"] is False

    def test_missing_timestamps_proceed(self):
        assert tl.evaluate({"holder_sid": THEIRS}, MINE)["blocked"] is False

    def test_garbage_timestamps_proceed(self):
        v = tl.evaluate(_rec(acquired_at="not-a-number", ttl_seconds=None), MINE)
        assert v["blocked"] is False

    def test_unreadable_file_reads_as_absent(self, tmp_path):
        d = tmp_path / "mind_api" / "state"
        d.mkdir(parents=True)
        (d / tl.LOCK_FILENAME).write_text("{not json", encoding="utf-8")
        assert tl.read_lock(tmp_path) is None
        assert tl.evaluate(tl.read_lock(tmp_path), MINE)["blocked"] is False

    def test_a_json_list_instead_of_an_object_reads_as_absent(self, tmp_path):
        d = tmp_path / "mind_api" / "state"
        d.mkdir(parents=True)
        (d / tl.LOCK_FILENAME).write_text("[]", encoding="utf-8")
        assert tl.read_lock(tmp_path) is None


# ── pid provenance: the inert-gate bug ──────────────────────────────────────


class TestHolderPidProvenance:
    def test_acquire_does_NOT_record_its_own_pid(self, tmp_path):
        # THE REGRESSION GUARD. Recording os.getpid() here is what made the gate
        # inert: the CLI process is gone microseconds later, so every subsequent
        # check saw a dead holder and proceeded. If this assertion ever fails,
        # the blocking branch has become unreachable again.
        rc, _ = tl.acquire(tmp_path, MINE, "alpha", "unit work")
        assert rc == tl.RC_OK
        rec = tl.read_lock(tmp_path)
        assert "holder_pid" not in rec, (
            "acquire must not stamp its own short-lived pid — with it, every "
            f"lock reads dead-holder and nothing is ever blocked: {rec}")

    def test_no_pid_still_blocks_a_foreign_body(self, tmp_path):
        # The consequence that matters: absent liveness info must NOT be read as
        # "free". Unknown falls back to the TTL, which is unexpired here.
        tl.acquire(tmp_path, THEIRS, "alpha", "suite run")
        assert tl.evaluate(tl.read_lock(tmp_path), MINE)["blocked"] is True

    def test_an_explicit_live_pid_is_recorded_and_blocks(self, tmp_path):
        tl.acquire(tmp_path, THEIRS, "alpha", "suite", holder_pid=os.getpid())
        rec = tl.read_lock(tmp_path)
        assert rec["holder_pid"] == os.getpid()
        assert tl.evaluate(rec, MINE)["blocked"] is True

    @pytest.mark.parametrize("bad", [0, -1, "1234", None])
    def test_a_nonsense_pid_is_not_recorded_rather_than_stored_wrong(self, tmp_path, bad):
        tl.acquire(tmp_path, THEIRS, "alpha", "suite", holder_pid=bad)
        assert "holder_pid" not in tl.read_lock(tmp_path)

    def test_pid_alive_returns_None_not_False_for_a_missing_pid(self):
        # None and False are NOT interchangeable here: False means "provably
        # gone, steal the lock", None means "cannot tell, respect the TTL".
        # Collapsing them would let any pid-less lock be stolen instantly.
        assert tl._pid_alive(None) is None
        assert tl._pid_alive("abc") is None
        assert tl._pid_alive(os.getpid()) is True

    def test_pid_alive_reads_a_gone_process_as_False_not_None(self):
        # : on Windows os.kill(pid, 0) raises a bare OSError for a pid
        # that no longer exists, so this read None and a dead holder kept the
        # tree for the whole TTL. A pid can be gone two ways: never allocated
        # (999999), or a child that has exited while we still hold its handle.
        assert tl._pid_alive(999999) is False
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        assert tl._pid_alive(child.pid) is False


# ── acquire / release ───────────────────────────────────────────────────────


class TestAcquireRelease:
    def test_acquire_refuses_when_a_live_foreign_holder_exists(self, tmp_path):
        tl.acquire(tmp_path, THEIRS, "alpha", "theirs", holder_pid=os.getpid())
        rc, info = tl.acquire(tmp_path, MINE, "alpha", "mine")
        assert rc == tl.RC_REFUSED
        assert info["blocked"] is True

    def test_force_takes_the_lock_and_records_what_it_displaced(self, tmp_path):
        # An override with no audit trail is indistinguishable from a bug the
        # next time someone asks why a suite was invalidated.
        tl.acquire(tmp_path, THEIRS, "alpha", "theirs", holder_pid=os.getpid())
        rc, _ = tl.acquire(tmp_path, MINE, "alpha", "mine", force="operator override")
        assert rc == tl.RC_OK
        rec = tl.read_lock(tmp_path)
        assert rec["holder_sid"] == MINE
        assert rec["forced_over"]["holder_sid"] == THEIRS
        assert rec["forced_over"]["why"] == "operator override"

    def test_reacquire_by_the_same_body_is_allowed(self, tmp_path):
        tl.acquire(tmp_path, MINE, "alpha", "first", holder_pid=os.getpid())
        rc, _ = tl.acquire(tmp_path, MINE, "alpha", "second", holder_pid=os.getpid())
        assert rc == tl.RC_OK
        assert tl.read_lock(tmp_path)["reason"] == "second"

    def test_release_only_removes_MY_lock(self, tmp_path):
        # Releasing a sibling's lock is the exact failure this module prevents;
        # it must be a reported no-op, not an error and not a removal.
        tl.acquire(tmp_path, THEIRS, "alpha", "theirs", holder_pid=os.getpid())
        rc, info = tl.release(tmp_path, MINE)
        assert rc == tl.RC_OK
        assert info["state"] == "not-mine"
        assert tl.read_lock(tmp_path) is not None

    def test_release_is_idempotent_on_an_absent_lock(self, tmp_path):
        rc, info = tl.release(tmp_path, MINE)
        assert rc == tl.RC_OK
        assert info["state"] == "absent"

    def test_acquire_refuses_an_empty_sid_rather_than_writing_an_inert_lock(self, tmp_path):
        # `holder_sid: ""` reads back as MALFORMED and is treated as free, so the
        # acquirer would be unprotected while believing otherwise -- the same
        # silent-inertness shape as the holder_pid bug. Refuse instead, and write
        # NOTHING: a half-written lock file would be worse than none.
        rc, info = tl.acquire(tmp_path, "", "alpha", "suite", holder_pid=os.getpid())
        assert rc == tl.RC_PLUMBING
        assert info["state"] == "no-sid"
        assert tl.read_lock(tmp_path) is None

    def test_acquire_reports_plumbing_failure_rather_than_a_false_success(self, tmp_path):
        # A caller that believes it holds a lock it does not is worse off than
        # one told the write failed. Simulated by making state/ a FILE.
        (tmp_path / "mind_api").mkdir()
        (tmp_path / "mind_api" / "state").write_text("blocker", encoding="utf-8")
        rc, info = tl.acquire(tmp_path, MINE, "alpha", "x")
        assert rc == tl.RC_PLUMBING
        assert info["state"] == "write-failed"


# ── the CLI contract iteration-push depends on ──────────────────────────────


class TestCliContract:
    def _run(self, capsys, argv, sid):
        # Put MIND_SID back afterwards: a bare set left this fixture sid in the
        # environment of every later test in the process (measured 2026-12-16).
        before = os.environ.get("MIND_SID")
        os.environ["MIND_SID"] = sid
        try:
            rc = tl.main(argv)
        finally:
            if before is None:
                os.environ.pop("MIND_SID", None)
            else:
                os.environ["MIND_SID"] = before
        capsys.readouterr()
        return rc

    def test_check_returns_1_when_blocked_but_status_returns_0(self, tmp_path, capsys):
        # `status` is a diagnostic read and must never be mistakable for a
        # decision — a human running it should not get a refusal exit code.
        tl.acquire(tmp_path, THEIRS, "alpha", "suite", holder_pid=os.getpid())
        root = ["--project-root", str(tmp_path)]
        assert self._run(capsys, ["check", *root], MINE) == tl.RC_REFUSED
        assert self._run(capsys, ["status", *root], MINE) == tl.RC_OK

    def test_check_never_returns_2(self, tmp_path, capsys):
        # For the GATE specifically, an indeterminate state must still mean
        # proceed. rc=2 from check would be read by iteration-push as neither
        # go nor refuse, and its fail-soft contract would have to guess.
        (tmp_path / "mind_api" / "state").mkdir(parents=True)
        (tmp_path / "mind_api" / "state" / tl.LOCK_FILENAME).write_text("~~", encoding="utf-8")
        assert self._run(capsys, ["check", "--project-root", str(tmp_path)], MINE) == tl.RC_OK

    def test_check_on_a_free_tree_returns_0(self, tmp_path, capsys):
        assert self._run(capsys, ["check", "--project-root", str(tmp_path)], MINE) == tl.RC_OK

    def test_refresh_answers_0_on_my_live_lock_and_1_on_a_foreign_one(self, tmp_path, capsys):
        # rc 1 is the suite runner's renewer's signal to stop; rc 2 it retries.
        tl.acquire(tmp_path, THEIRS, "alpha", "suite", holder_pid=os.getpid())
        root = ["--project-root", str(tmp_path)]
        assert self._run(capsys, ["refresh", *root], MINE) == tl.RC_REFUSED
        assert self._run(capsys, ["refresh", *root], THEIRS) == tl.RC_OK

    def test_acquire_writes_valid_json_a_second_process_can_read(self, tmp_path, capsys):
        self._run(capsys, ["acquire", "--reason", "x", "--project-root", str(tmp_path)], MINE)
        raw = (tmp_path / "mind_api" / "state" / tl.LOCK_FILENAME).read_text(encoding="utf-8")
        assert json.loads(raw)["holder_sid"] == MINE

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlink support")
    def test_two_spellings_of_one_root_reach_the_SAME_lock(self, tmp_path, capsys):
        # The lock's two halves arrive by different routes: the suite runner takes
        # the __file__ default (symlink-resolved), iteration-push passes its own
        # $REPO (a logical `cd .. && pwd`, which is NOT). Without the .resolve() in
        # main() those are two different lock FILES -- the writer locks one, the
        # reader finds the other absent, and the gate is inert while every
        # hand-test passes. Same shape as the holder-pid bug, different door.
        real = tmp_path / "real"
        real.mkdir()
        alias = tmp_path / "alias"
        try:
            os.symlink(real, alias, target_is_directory=True)
        except (OSError, NotImplementedError):  # pragma: no cover - platform gate
            pytest.skip("symlink creation not permitted here")
        assert self._run(capsys, ["acquire", "--reason", "s",
                                  "--project-root", str(real)], THEIRS) == tl.RC_OK
        # Read it back through the OTHER spelling; the foreign sid must be refused,
        # which can only happen if both spellings resolved to one file.
        assert self._run(capsys, ["check", "--project-root", str(alias)], MINE) == tl.RC_REFUSED
        assert not (alias / "mind_api").is_symlink()  # sanity: alias is the dir link
        assert len(list(real.glob("mind_api/state/*.json"))) == 1

    @pytest.mark.skipif(os.name != "nt", reason="the /c/ spelling only exists under Git Bash")
    def test_a_git_bash_spelling_of_the_root_reaches_the_SAME_lock(self, tmp_path, capsys):
        #  / guard-2251: in the loop's shape (MSYS_NO_PATHCONV=1) MSYS
        # no longer rewrites argv, so a pwd-derived --project-root arrives as
        # /c/.... Windows python read that as drive C: plus a literal c/ subdir,
        # a lock file nobody holds, and `check` let a merge through a held tree.
        tl.acquire(tmp_path, THEIRS, "alpha", "suite", holder_pid=os.getpid())
        native = tmp_path.as_posix()  # C:/Users/...
        git_bash = "/" + native[0].lower() + native[2:]
        assert self._run(capsys, ["check", "--project-root", git_bash], MINE) == tl.RC_REFUSED


# ── the shell wrapper, in the env shape the loop runs it in ─────────────────


class TestShellWrapper:
    LOCK_SH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tree-lock.sh")

    def test_wrapper_runs_with_msys_path_conversion_off(self, tmp_path):
        # : iteration-close.sh sources _platform.sh, which exports
        # MSYS_NO_PATHCONV=1, and iteration-push.sh inherits it. With conversion
        # off, the wrapper handed python3 its pwd path /c/... verbatim, Windows
        # read it as drive C: plus a literal c/ subdir, and every loop-side call
        # died rc=2 before any lock logic ran. The variable means nothing off
        # Windows, so there this passes trivially.
        env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
        r = subprocess.run([BASH, self.LOCK_SH, "status", "--project-root", str(tmp_path)],
                           capture_output=True, text=True, env=env, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "[tree-lock]" in r.stdout + r.stderr


# ── the gate wiring in iteration-push.sh ────────────────────────────────────


class TestIterationPushWiring:
    """Static pins on the two properties of the call site that are invisible here.

    A behavioural test would need a live co-resident Body, so these pin the shape
    instead. Both pinned properties are ones a later 'tidy-up' would plausibly
    undo, and both fail in the expensive direction: a wrongly-REFUSING gate
    freezes a box's framework sync indefinitely, where a wrongly-allowing one
    costs a single bad merge.
    """

    @property
    def _src(self):
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "iteration-push.sh")
        with open(p, encoding="utf-8") as fh:
            return fh.read()

    def test_only_rc_1_skips_never_bare_if_not(self):
        # `if ! tree-lock.sh check` treats EVERY non-zero as "held", including a
        # missing interpreter (127) or a broken _paths.sh -- plumbing faults that
        # would then freeze this box's sync forever (guard-1562).
        src = self._src
        assert 'tree-lock.sh" check' in src, "the gate call site is gone"
        assert 'if ! _TL_OUT="$(bash "$SCRIPT_DIR/tree-lock.sh" check' not in src, (
            "the gate reverted to a bare `if !`, which reads a plumbing fault as a "
            "held tree and fails CLOSED")
        assert '_TL_RC" -eq 1 ' in src or '_TL_RC" -eq 1;' in src, (
            "the skip branch must test rc == 1 explicitly")

    def test_the_gate_is_scoped_to_the_repo_being_merged(self):
        # Without --project-root "$REPO", a hermetic --repo run consults THIS
        # machine's real lock, so test_iteration_push.py would pass or fail on
        # whether a co-resident Body happened to be running a suite.
        assert 'check --project-root "$REPO"' in self._src

    def test_the_self_held_branch_runs_only_after_check_said_proceed(self):
        # . `held-by-me` is consulted only on rc 0: on a FOREIGN rc 1 the
        # foreign branch has already exited, and on a plumbing rc it would degrade
        # on a lock `check` could not even read. Scoped to $REPO for the same reason
        # as the gate above.
        assert ('if [ "$_TL_RC" -eq 0 ] && _TL_SELF="$(bash "$SCRIPT_DIR/tree-lock.sh" '
                'held-by-me --project-root "$REPO"') in self._src

    def test_the_self_held_branch_sits_after_the_foreign_one_and_before_any_fetch_or_merge(self):
        # Exiting ABOVE every merge site is what keeps all of them gated by
        # construction. Moved below the fetch, the degrade would still say
        # PUBLISH-ONLY while the tree had already been touched.
        src = self._src
        foreign = src.index('if [ "$_TL_RC" -eq 1 ]; then')
        selfheld = src.index('held-by-me --project-root "$REPO"')
        assert foreign < selfheld
        assert selfheld < src.index('fetch origin "$BRANCH"')
        # : the merge site consumes the once-resolved id, not the
        # raw name — the literal moved, the position it must sit below did not.
        assert selfheld < src.index('merge --no-edit "$_up_id"')


# ── self-held liveness: the predicate iteration-push degrades on () ──


class TestSelfHeldLiveness:
    """`live` on a lock THIS sid holds. `blocked` stays False on every row -- a
    Body must never deadlock against itself -- so nothing `check` decides moves.
    """

    def test_a_fresh_self_lock_with_a_live_holder_is_live(self):
        v = tl.evaluate(_rec(holder_sid=MINE), MINE)
        assert v["state"] == "mine" and v["blocked"] is False
        assert v["live"] is True

    def test_an_expired_self_lock_is_not_live(self):
        v = tl.evaluate(_rec(holder_sid=MINE, acquired_at=time.time() - 5000,
                             ttl_seconds=600), MINE)
        assert v["live"] is False and v["blocked"] is False
        assert "STALE" in v["reason"]

    def test_a_self_lock_whose_holder_died_is_not_live(self):
        # The suite was killed: its own session gets its merges back at once,
        # not after the 90-minute TTL.
        assert tl.evaluate(_rec(holder_sid=MINE, holder_pid=999999), MINE)["live"] is False

    def test_a_self_lock_with_no_pid_is_live_until_its_ttl(self):
        # Unknown liveness is not death -- the same rule the foreign branch keeps.
        rec = _rec(holder_sid=MINE)
        del rec["holder_pid"]
        assert tl.evaluate(rec, MINE)["live"] is True

    @pytest.mark.parametrize("over", [{"acquired_at": "x"}, {"ttl_seconds": None}])
    def test_a_self_lock_with_unusable_timestamps_is_not_live(self, over):
        assert tl.evaluate(_rec(holder_sid=MINE, **over), MINE)["live"] is False

    @pytest.mark.parametrize("over", [
        {}, {"acquired_at": time.time() - 5000}, {"holder_pid": 999999},
        {"holder_pid": None}, {"acquired_at": "x"}, {"ttl_seconds": None},
    ])
    def test_live_is_exactly_the_blocking_test_with_the_sid_inverted(self, over):
        # THE PARITY PIN. The degrade must not invent its own notion of "held": a
        # lock that would BLOCK a foreign Body is exactly a lock that is LIVE for
        # its holder, row for row. If they diverge, the two iteration-push branches
        # act on locks the other one ignores.
        rec = _rec(holder_sid=MINE, **over)
        assert tl.evaluate(rec, MINE)["live"] is tl.evaluate(rec, THEIRS)["blocked"]


class TestHeldByMeCli:
    """The predicate verb iteration-push calls: rc 0 ONLY for a live self-lock."""

    def _rc(self, monkeypatch, capsys, root, sid):
        monkeypatch.setenv("MIND_SID", sid)
        rc = tl.main(["held-by-me", "--project-root", str(root)])
        capsys.readouterr()
        return rc

    def test_a_live_self_lock_answers_0(self, tmp_path, monkeypatch, capsys):
        tl.acquire(tmp_path, MINE, "alpha", "full-suite run", holder_pid=os.getpid())
        assert self._rc(monkeypatch, capsys, tmp_path, MINE) == 0

    def test_a_foreign_live_lock_answers_1(self, tmp_path, monkeypatch, capsys):
        # A foreign lock belongs to `check`. It must never ALSO read as self-held,
        # or two branches would claim one invocation.
        tl.acquire(tmp_path, THEIRS, "alpha", "full-suite run", holder_pid=os.getpid())
        assert self._rc(monkeypatch, capsys, tmp_path, MINE) == 1

    def test_a_free_tree_answers_1(self, tmp_path, monkeypatch, capsys):
        assert self._rc(monkeypatch, capsys, tmp_path, MINE) == 1

    def test_a_dead_self_lock_answers_1(self, tmp_path, monkeypatch, capsys):
        tl.acquire(tmp_path, MINE, "alpha", "full-suite run", holder_pid=999999)
        assert self._rc(monkeypatch, capsys, tmp_path, MINE) == 1

    def test_an_unbound_session_answers_1(self, tmp_path, monkeypatch, capsys):
        tl.acquire(tmp_path, THEIRS, "alpha", "full-suite run", holder_pid=os.getpid())
        assert self._rc(monkeypatch, capsys, tmp_path, "") == 1

    def test_a_garbage_lock_answers_1_never_2(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "mind_api" / "state").mkdir(parents=True)
        (tmp_path / "mind_api" / "state" / tl.LOCK_FILENAME).write_text("~~", encoding="utf-8")
        assert self._rc(monkeypatch, capsys, tmp_path, MINE) == 1


# ── refresh: a live holder renews its own lock, and nothing else () ─


class TestRefresh:
    """`refresh` restarts the TTL on a LIVE lock this sid holds. Every refusal must
    leave the file byte for byte as it was."""

    @staticmethod
    def _write(root, rec):
        d = root / "mind_api" / "state"
        d.mkdir(parents=True, exist_ok=True)
        p = d / tl.LOCK_FILENAME
        p.write_text(json.dumps(rec), encoding="utf-8")
        return p

    def test_my_live_lock_near_expiry_is_renewed_and_otherwise_unchanged(self, tmp_path):
        rec = _rec(holder_sid=MINE, acquired_at=time.time() - 8, ttl_seconds=10)
        self._write(tmp_path, rec)
        rc, info = tl.refresh(tmp_path, MINE)
        assert rc == tl.RC_OK and info["state"] == "refreshed"
        after = tl.read_lock(tmp_path)
        assert after["acquired_at"] > rec["acquired_at"] + 7
        assert {**after, "acquired_at": None} == {**rec, "acquired_at": None}
        assert tl.evaluate(after, MINE)["live"] is True

    @pytest.mark.parametrize("over", [
        {"acquired_at": time.time() - 5, "ttl_seconds": 1},  # expired
        {"holder_pid": 999999},                              # holder gone
        {"acquired_at": "x"},                                # malformed
    ])
    def test_my_stale_lock_is_refused_not_revived(self, tmp_path, over):
        # Once it lapsed, another sid may have taken the tree between refresh's read
        # and its write, and a revival would overwrite that sid's lock.
        p = self._write(tmp_path, _rec(holder_sid=MINE, **over))
        raw = p.read_bytes()
        rc, info = tl.refresh(tmp_path, MINE)
        assert rc == tl.RC_REFUSED and info["state"] == "stale"
        assert p.read_bytes() == raw

    def test_a_foreign_lock_is_refused_and_untouched(self, tmp_path):
        p = self._write(tmp_path, _rec())
        raw = p.read_bytes()
        rc, info = tl.refresh(tmp_path, MINE)
        assert rc == tl.RC_REFUSED and info["state"] == "not-mine"
        assert p.read_bytes() == raw

    def test_an_absent_lock_is_refused_and_nothing_is_created(self, tmp_path):
        rc, info = tl.refresh(tmp_path, MINE)
        assert rc == tl.RC_REFUSED and info["state"] == "absent"
        assert not (tmp_path / "mind_api").exists()

    def test_an_unbound_session_is_plumbing(self, tmp_path):
        self._write(tmp_path, _rec(holder_sid=MINE))
        rc, info = tl.refresh(tmp_path, "")
        assert rc == tl.RC_PLUMBING and info["state"] == "no-sid"


# ── the suite runner's lock, end to end (, ) ───────────


class TestSuiteRunnerLockWiring:
    """run-full-suite.sh run for real, with its framework half stubbed out.

    The runner is copied into a tmp dir, so its SCRIPT_DIR is that dir, beside
    three stubs: _paths.sh defines python3 and sets no WORLD_PATH (no offload, no
    domain half), run-full-suite.py sleeps TL_SLEEP seconds, and tree-lock.sh logs
    each call and forwards it to the REAL tree_lock.py under a tmp project root.
    Every lock verdict asserted below is the real module's.
    """

    SCRIPTS = Path(__file__).resolve().parent.parent
    STUB_SUITE = (
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "PROJECT_ROOT = Path(__file__).resolve().parent\n"
        "DEFERRED_TESTPATHS = ()\n"
        "if __name__ == '__main__':\n"
        "    if '--print-out-dir' in sys.argv:\n"
        "        (PROJECT_ROOT / 'out').mkdir(exist_ok=True)\n"
        "        print(PROJECT_ROOT / 'out')\n"
        "    else:\n"
        "        (PROJECT_ROOT / 'framework.pid').write_text(str(os.getpid()))\n"
        "        time.sleep(float(os.environ['TL_SLEEP']))\n"
        "        (Path(os.environ['TL_ROOT']) / 'framework-done').touch()\n"
        "        with open(os.environ['TL_LOG'], 'a') as f:\n"
        "            f.write('framework done\\n')\n"
    )
    STUB_LOCK = r'''#!/usr/bin/env bash
# Test stub: log the call, then forward it to the REAL tree_lock.py.
printf 'call %s\n' "$*" >> "$TL_LOG"
if [ "$1" = refresh ] && [ -e "$TL_ROOT/stop-renewer" ]; then
    # Dropped by _stop: refuse, so a renewer that outlived its runner stops.
    echo "stub: refresh refused by the test's cleanup" >> "$TL_LOG"
    exit 1
fi
if [ "$1" = release ] && [ -e "$TL_ROOT/refreshing" ]; then
    echo "stub: release while a refresh was in flight" >> "$TL_LOG"
fi
if [ "$1" = refresh ]; then
    : > "$TL_ROOT/refreshing"
    if [ -n "${TL_FAIL_FIRST_REFRESH:-}" ] && [ ! -e "$TL_ROOT/failed-once" ]; then
        : > "$TL_ROOT/failed-once"
        rm -f "$TL_ROOT/refreshing"
        echo "stub: refresh plumbing failure, rc 2" >> "$TL_LOG"
        exit 2
    fi
    if [ -n "${TL_HOLD_REFRESH:-}" ]; then
        # Keep it in flight across the runner's exit: until 50 ticks after the
        # framework half ends, or until a release is called under it.
        n=0
        while [ ! -e "$TL_ROOT/release-called" ] && [ "$n" -lt 50 ]; do
            [ -e "$TL_ROOT/framework-done" ] && n=$((n + 1))
            sleep 0.1
        done
    fi
fi
if [ "$1" = release ] && [ -n "${TL_TTL:-}" ]; then
    # Asked as the runner releases: does a lock taken with a short TTL still hold?
    "$TL_PY" "$TL_SCRIPTS/tree_lock.py" held-by-me --project-root "$TL_ROOT" >/dev/null 2>&1
    echo "at-release held-by-me rc=$?" >> "$TL_LOG"
fi
[ "$1" = acquire ] && [ -n "${TL_TTL:-}" ] && set -- "$@" --ttl "$TL_TTL"
[ "$1" = release ] && : > "$TL_ROOT/release-called"
"$TL_PY" "$TL_SCRIPTS/tree_lock.py" "$@" --project-root "$TL_ROOT" >> "$TL_LOG" 2>&1
rc=$?
[ "$1" = refresh ] && rm -f "$TL_ROOT/refreshing"
if [ "$1" = acquire ] && [ -n "${TL_DROP_PID:-}" ]; then
    # Liveness unknown: the TTL alone governs, so refresh cannot see a dead holder.
    "$TL_PY" -c 'import json, sys; from pathlib import Path; p = Path(sys.argv[1]); r = json.loads(p.read_text()); r.pop("holder_pid"); p.write_text(json.dumps(r))' \
        "$TL_ROOT/mind_api/state/tree-lock.json"
fi
if [ "$1" = acquire ]; then
    # Asked while the runner is still alive: does the stamped pid hold the tree?
    "$TL_PY" "$TL_SCRIPTS/tree_lock.py" held-by-me --project-root "$TL_ROOT" >/dev/null 2>&1
    echo "held-by-me rc=$?" >> "$TL_LOG"
    MIND_SID=sid-foreign-0003 "$TL_PY" "$TL_SCRIPTS/tree_lock.py" check \
        --project-root "$TL_ROOT" >/dev/null 2>&1
    echo "foreign check rc=$?" >> "$TL_LOG"
fi
exit $rc
'''

    def _harness(self, tmp_path, *, sleep=0.0, every=1, **extra):
        shutil.copy(self.SCRIPTS / "run-full-suite.sh", tmp_path / "run-full-suite.sh")
        (tmp_path / "run-full-suite.py").write_text(self.STUB_SUITE, encoding="utf-8")
        (tmp_path / "tree-lock.sh").write_text(self.STUB_LOCK, encoding="utf-8", newline="\n")
        # A function, not a PATH entry: a Windows path in PATH splits at its drive
        # colon. Every python3 call in the runner is made in its own shell or in a
        # $(...) of it, and both see the function.
        (tmp_path / "_paths.sh").write_text('python3() { "$TL_PY" "$@"; }\n',
                                            encoding="utf-8", newline="\n")
        (tmp_path / "root").mkdir()
        env = {k: v for k, v in os.environ.items()
               if k not in ("WORLD_PATH", "WORLD_DIR", "MIND_WORLD", "MSYS_NO_PATHCONV")}
        env.update(MIND_SID=MINE, MIND_AGENT="alpha", STORAGE_BACKEND="local",
                   TL_PY=Path(sys.executable).as_posix(), TL_SCRIPTS=self.SCRIPTS.as_posix(),
                   TL_LOG=(tmp_path / "tl.log").as_posix(),
                   TL_ROOT=(tmp_path / "root").as_posix(), TL_SLEEP=str(sleep),
                   TREE_LOCK_REFRESH_SECONDS=str(every), **extra)
        return env

    @staticmethod
    def _run(tmp_path, env):
        return subprocess.run([BASH, str(tmp_path / "run-full-suite.sh")], capture_output=True,
                              text=True, env=env, cwd=str(tmp_path), timeout=180)

    @staticmethod
    def _start(tmp_path, env):
        with open(tmp_path / "runner.out", "w") as out:
            return subprocess.Popen([BASH, str(tmp_path / "run-full-suite.sh")], stdout=out,
                                    stderr=subprocess.STDOUT, env=env, cwd=str(tmp_path))

    @staticmethod
    def _log(tmp_path):
        p = tmp_path / "tl.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def _wait_for(self, tmp_path, p, needle, timeout=60):
        deadline = time.monotonic() + timeout
        while needle not in self._log(tmp_path):
            assert p.poll() is None and time.monotonic() < deadline, (
                f"never saw {needle!r}:\n{self._log(tmp_path)}")
            time.sleep(0.1)

    @staticmethod
    def _kill(pid):
        # On Windows, taskkill without /T: this process alone, never its children.
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=60)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _stop(self, tmp_path, p):
        # First make the stub refuse every refresh: a renewer stops on a refused
        # refresh, and that is the only way to reach one whose runner was killed.
        # Without it, a failing runner-killed test leaves its renewer refreshing
        # for ever after pytest exits ().
        (tmp_path / "root" / "stop-renewer").touch()
        # End the framework stub, so a live runner exits by itself and its EXIT
        # trap releases; kill it only if it does not.
        f = tmp_path / "framework.pid"
        if f.exists():
            self._kill(int(f.read_text()))
        try:
            p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=60)

    @staticmethod
    def _stamped_pid(text):
        acquires = [l for l in text.splitlines() if l.startswith("call acquire")]
        assert len(acquires) == 1, text
        pid = acquires[0].split("--holder-pid", 1)[1].split()[0]
        # guard-5779: a value captured through $(...) on Windows can carry a CR.
        assert pid.isdigit(), f"the stamped pid is not a bare integer: {pid!r}"
        return int(pid)

    @pytest.mark.parametrize("pathconv", [None, "1"])  # rb-12359: both MSYS shapes
    def test_the_runner_stamps_a_pid_that_names_itself(self, tmp_path, pathconv):
        # . Under Git Bash `$$` is the MSYS pid, which no Windows probe
        # can find, so a live run read as dead-holder (measured 2026-10-28: MSYS pid
        # 51639 while Windows pid 55604 was alive). A foreign Body's check went
        # through the held tree, and the runner's own held-by-me read its lock as
        # stale. Off Windows `$$` already is the OS pid, so there this passes on the
        # old code too: the defect, and this test's teeth, are Windows-only.
        env = self._harness(tmp_path, every=60)
        if pathconv:
            env["MSYS_NO_PATHCONV"] = pathconv
        t0 = time.monotonic()
        r = self._run(tmp_path, env)
        elapsed = time.monotonic() - t0
        text = self._log(tmp_path)
        assert r.returncode == 0, r.stdout + r.stderr + text
        pid = self._stamped_pid(text)
        assert "held-by-me rc=0" in text, f"the runner's own lock read as stale:\n{text}"
        assert "foreign check rc=1" in text, f"a foreign Body went through the held tree:\n{text}"
        # ...and the pid was this runner's, not a bystander's that shares the number.
        assert tl._pid_alive(pid) is False, f"stamped pid {pid} outlived the runner"
        assert "call release" in text and tl.read_lock(tmp_path / "root") is None
        # The renewer was mid-sleep (60 s) when the run ended. Its stdio is
        # /dev/null, so it cannot hold the pipe this run's output came through.
        assert elapsed < 45, f"the run took {elapsed:.0f} s: something held its output pipe"

    def test_a_live_run_keeps_renewing_and_stops_before_its_release(self, tmp_path):
        r = self._run(tmp_path, self._harness(tmp_path, sleep=5, every=1))
        lines = self._log(tmp_path).splitlines()
        assert r.returncode == 0, r.stdout + r.stderr
        release = lines.index("call release")
        assert sum("[tree-lock] refreshed" in l for l in lines) >= 2, "\n".join(lines)
        assert not any(l.startswith("call refresh") for l in lines[release:]), "\n".join(lines)
        assert tl.read_lock(tmp_path / "root") is None

    def test_a_run_longer_than_its_ttl_still_holds_the_lock_when_it_ends(self, tmp_path):
        #  outcome 2, scaled down: the lock is taken with an 8 s TTL and the
        # run lasts 20 s, so without the renewer it lapses long before the release.
        r = self._run(tmp_path, self._harness(tmp_path, sleep=20, every=1, TL_TTL="8"))
        text = self._log(tmp_path)
        assert r.returncode == 0, r.stdout + r.stderr + text
        assert "refreshed (ttl 8s from now)" in text, f"the lock did not carry the 8 s TTL:\n{text}"
        assert "at-release held-by-me rc=0" in text, f"the lock lapsed before the run ended:\n{text}"
        assert tl.read_lock(tmp_path / "root") is None

    def test_a_refresh_in_flight_at_the_release_finishes_before_it(self, tmp_path):
        # The stub holds the renewer's refresh open across the runner's exit. The
        # release must stop the renewer and WAIT: a refresh that lands after the
        # release re-creates the lock (here, with the lock gone, it reports absent).
        r = self._run(tmp_path, self._harness(tmp_path, sleep=3, every=1, TL_HOLD_REFRESH="1"))
        lines = self._log(tmp_path).splitlines()
        assert r.returncode == 0, r.stdout + r.stderr
        done = lines.index("framework done")
        release = lines.index("call release")
        # Precondition, or this proves nothing: a refresh began before the framework
        # half ended and was still running after it.
        assert any(l.startswith("call refresh") for l in lines[:done]), "\n".join(lines)
        assert any("[tree-lock] refreshed" in l for l in lines[done:release]), "\n".join(lines)
        assert "stub: release while a refresh was in flight" not in lines, "\n".join(lines)
        assert [l for l in lines[release:] if l.startswith("[tree-lock]")] == [
            "[tree-lock] released: released"], "\n".join(lines)
        assert tl.read_lock(tmp_path / "root") is None

    def test_a_refused_refresh_stops_the_renewer_and_a_plumbing_one_does_not(self, tmp_path):
        # rc 2 (a write that failed, say) is retried at the next tick. rc 1 means the
        # lock is no longer this session's live lock, and renewing stops.
        p = self._start(tmp_path, self._harness(tmp_path, sleep=10, every=1,
                                                TL_FAIL_FIRST_REFRESH="1"))
        try:
            self._wait_for(tmp_path, p, "[tree-lock] refreshed")
            lock = tmp_path / "root" / "mind_api" / "state" / tl.LOCK_FILENAME
            for _ in range(50):  # Windows: a reader may hold it open for a moment
                try:
                    lock.unlink()
                    break
                except PermissionError:
                    time.sleep(0.1)
            self._wait_for(tmp_path, p, "[tree-lock] absent")
            n = self._log(tmp_path).count("call refresh")
            time.sleep(3)
            assert p.poll() is None, "the run ended early, so the renewer was not watched live"
            assert self._log(tmp_path).count("call refresh") == n, self._log(tmp_path)
            assert "stub: refresh plumbing failure, rc 2" in self._log(tmp_path)
        finally:
            self._stop(tmp_path, p)

    def test_the_renewer_stops_when_the_runner_is_killed(self, tmp_path):
        # The runner alone is killed (on Windows by taskkill without /T, the
        # wrapper-only stop of guard-7801), so the renewer outlives it. The lock
        # carries no holder pid here, so liveness is unknown and the TTL alone
        # governs: refresh cannot tell that the holder died, and only the renewer's
        # own parent check stops it. Without that check it would keep a dead run's
        # tree held for ever.
        p = self._start(tmp_path, self._harness(tmp_path, sleep=30, every=1, TL_DROP_PID="1"))
        try:
            self._wait_for(tmp_path, p, "[tree-lock] refreshed")
            self._kill(self._stamped_pid(self._log(tmp_path)))
            p.wait(timeout=60)
            time.sleep(2)  # let a refresh already in flight land
            stamp = tl.read_lock(tmp_path / "root")["acquired_at"]
            n = self._log(tmp_path).count("call refresh")
            time.sleep(4)
            assert self._log(tmp_path).count("call refresh") == n, (
                "the renewer outlived its runner:\n" + self._log(tmp_path))
            assert tl.read_lock(tmp_path / "root")["acquired_at"] == stamp
        finally:
            self._stop(tmp_path, p)
