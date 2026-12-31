"""A failed push that is NOT a lease rejection is a store failure, never a held claim.

Measured 2026-08-27 on client-mind (a client box): the repo's origin is the staging repo over
anonymous HTTPS — readable, never writable — so every ``git push`` died with
``could not read Username``. ``_write_ref`` returned False for ANY non-zero push,
``acquire_runner`` read False as "lost the CAS race", the daemon answered
``{"held": true}`` and ``runner-claim.sh`` told the operator "another machine owns a
live claim for this agent" while the claim namespace was empty. The operator's agent
spent 103 minutes and destroyed the repo's object store chasing that phantom holder.

These tests pin: an unwritable remote raises ``GitRefClaimError`` (with the remote's
own words), a genuine lease rejection still returns False, a race that is lost on
the remote itself is HELD in whatever words git refuses it, a claim that only this
checkout still has is nobody's, the classifier's three answers, ``default_remote``'s
precedence, and a ``claims`` remote arbitrating when origin is read-only.
"""

import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from git_ref_claim import (  # noqa: E402
    GitRefClaimError,
    GitRefClaimStore,
    _is_lease_rejection,
    claim_ref,
    runner_held,
)

RunnerHeld = runner_held()  # the class the store raises, with or without the cloud library

ENV = "test-env"


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True, check=False,
    )


def _mk_fleet(tmp):
    """Bare origin + two independent clones. Returns (origin, boxA, boxB)."""
    origin = os.path.join(tmp, "origin.git")
    subprocess.run(["git", "init", "--bare", "-q", origin], check=True)
    a = os.path.join(tmp, "boxA")
    b = os.path.join(tmp, "boxB")
    for path in (a, b):
        subprocess.run(["git", "clone", "-q", origin, path], check=True)
        _git(path, "config", "user.email", "test@example.invalid")
        _git(path, "config", "user.name", "test")
    return origin, a, b


def _store(repo, machine, remote="origin"):
    return GitRefClaimStore(
        repo_root=repo, env_id=ENV, machine_id=machine,
        runner_stale_seconds=3900, remote=remote,
    )


class PushFailureTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.origin, self.a, self.b = _mk_fleet(self.tmp)
        self.sa = _store(self.a, "boxA")
        self.sb = _store(self.b, "boxB")
        self._env = os.environ.get("RUNNER_CLAIM_REMOTE")
        os.environ.pop("RUNNER_CLAIM_REMOTE", None)

    def tearDown(self):
        if self._env is None:
            os.environ.pop("RUNNER_CLAIM_REMOTE", None)
        else:
            os.environ["RUNNER_CLAIM_REMOTE"] = self._env
        self._tmp.cleanup()

    def test_unwritable_remote_raises_a_store_error_not_held(self):
        # The remote exists as a URL but is not a repository — the same shape as
        # "no credential": git refuses the push and it is nobody's claim.
        _git(self.a, "remote", "set-url", "origin", os.path.join(self.tmp, "missing.git"))
        with self.assertRaises(GitRefClaimError) as cm:
            self.sa.acquire_runner("client-agent", "tok-a")
        self.assertNotIsInstance(cm.exception, RunnerHeld)
        self.assertIn("unwritable", str(cm.exception))
        self.assertIn("origin", str(cm.exception))
        # The failed fetch is remembered for the listing endpoint to surface.
        self.assertIsNotNone(self.sa.last_fetch_error)
        self.assertIn("origin", self.sa.last_fetch_error)

    def test_a_genuine_lease_rejection_is_still_a_lost_race(self):
        self.assertTrue(self.sb.acquire_runner("client-agent", "tok-b"))
        # boxA pushes with an expect-absent lease WITHOUT fetching first: git
        # rejects the CAS ("stale info") — the ordinary lost-race outcome.
        ref = claim_ref("client-agent", ENV)
        payload = self.sa._payload("client-agent", "tok-a", "RUNNING")
        self.assertFalse(self.sa._write_ref(ref, payload, None))
        # …and through the public API a live holder is reported as HELD, with no
        # fetch error recorded (the store was perfectly readable).
        with self.assertRaises(RunnerHeld):
            self.sa.acquire_runner("client-agent", "tok-a")
        self.assertIsNone(self.sa.last_fetch_error)

    def test_lease_rejection_classifier(self):
        self.assertTrue(_is_lease_rejection(
            " ! [rejected]  abc -> refs/mind/claim/x/y (stale info)\n"))
        self.assertTrue(_is_lease_rejection("! [rejected] (fetch first)"))
        self.assertFalse(_is_lease_rejection(
            " ! [remote rejected] abc -> refs/x (pre-receive hook declined)"))
        self.assertFalse(_is_lease_rejection(
            "fatal: could not read Username for 'https://github.com': "
            "No such device or address"))
        self.assertFalse(_is_lease_rejection("fatal: Could not resolve host: github.com"))
        self.assertFalse(_is_lease_rejection(""))

    def _remote_hook(self, name, body):
        hook = os.path.join(self.origin, "hooks", name)
        with open(hook, "w", encoding="utf-8", newline="\n") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(hook, 0o755)

    def test_a_race_lost_on_the_remote_is_held_in_whatever_words(self):
        # Both boxes have looked and seen nobody, and both pushes reach the remote. The hook plays the faster box: it
        # takes the ref once A's push has passed its own check. Measured 2026-12-24 with two real pushes at the same
        # moment: 44 of 45 losers read "store unwritable", and /start proceeds on that.
        self.assertTrue(self.sb._write_ref(
            "refs/spare/claim", self.sb._payload("any", "tok-b", "RUNNING"), None))
        take = 'git update-ref "$1" refs/spare/claim'
        for name, hook in (("gits-own-words", take), ("a-refusal", take + "; exit 1"),
                           ("still-at-it", f"(sleep 1; {take}) >/dev/null 2>&1 & exit 1")):
            with self.subTest(name):
                self._remote_hook("update", hook)
                with self.assertRaises(RunnerHeld):
                    self.sa.acquire_runner(name, "tok-a")
                self.assertEqual(self.sa.get_runner_state(name)["machine_id"], "boxB")

    def test_a_push_whose_answer_got_lost_is_ours(self):
        self._remote_hook("post-receive", "kill -9 $PPID")
        self.assertTrue(self.sa.acquire_runner("client-agent", "tok-a"))
        self.assertEqual(self.sb.get_runner_state("client-agent")["machine_id"], "boxA")

    def test_a_refusal_while_nobody_holds_the_claim_is_a_store_error(self):
        self._remote_hook("update", "exit 1")
        self.assertEqual(self._unwritable(self.sa), [0, 1, 2])
        self.assertIsNone(self.sa.get_runner_state("client-agent"))

    def test_a_remote_that_gives_no_answer_changes_no_verdict(self):
        # Silence doesn't mean that nobody holds it, and there is no point in asking on.
        ref, run = claim_ref("client-agent", ENV), subprocess.run
        self.sa.acquire_runner("client-agent", "tok-old")
        self.sa.release_runner("client-agent", "tok-old")
        old, _payload = self.sa._read_ref(ref)
        self.assertTrue(self.sb.acquire_runner("client-agent", "tok-b"))

        def silent(cmd, *args, **kwargs):
            if "ls-remote" in cmd:
                raise subprocess.TimeoutExpired(cmd, 30)
            return run(cmd, *args, **kwargs)

        with mock.patch("git_ref_claim.subprocess.run", silent):
            self.assertFalse(self.sa._write_ref(ref, self.sa._payload("client-agent", "tok-a", "RUNNING"), old))
            self.sb.release_runner("client-agent", "tok-b")
            self._remote_hook("update", "echo not here >&2; exit 1")
            self.assertEqual(self._unwritable(self.sa), [0])

    def _unwritable(self, store):
        """The acquire is a store error; returns how long it waited between its looks at the remote."""
        pauses = []
        clock = types.SimpleNamespace(time=time.time, sleep=pauses.append)
        with mock.patch("git_ref_claim.time", clock), self.assertRaises(GitRefClaimError) as cm:
            store.acquire_runner("client-agent", "tok-a")
        self.assertIn("unwritable", str(cm.exception))
        return pauses

    def _claims_remote(self, released=True):
        """The remote `claims`, new and empty, for both boxes; box A still has its old claim from origin."""
        self.sa.acquire_runner("client-agent", "tok-old")
        if released:
            self.sa.release_runner("client-agent", "tok-old")
        claims = os.path.join(self.tmp, "claims.git")
        subprocess.run(["git", "init", "--bare", "-q", claims], check=True)
        for repo in (self.a, self.b):
            _git(repo, "remote", "add", "claims", claims)
        return claims, *(_store(repo, box, "claims") for repo, box in ((self.a, "boxA"), (self.b, "boxB")))

    def test_a_claim_that_only_this_checkout_still_has_is_nobodys(self):
        # Every start was told HELD for good, with this very box named as the holder.
        _claims, sa, sb = self._claims_remote()
        self.assertTrue(sa.acquire_runner("client-agent", "tok-a"))
        self.assertTrue(sa.heartbeat("client-agent", "tok-a"))
        with self.assertRaises(RunnerHeld):
            sb.acquire_runner("client-agent", "tok-b")

    def test_a_running_claim_that_only_this_checkout_still_has_is_nobodys_either(self):
        # The old copy was refused before any push had asked the remote, until its heartbeat went stale (65 minutes).
        _claims, sa, sb = self._claims_remote(released=False)
        self.assertTrue(sa.acquire_runner("client-agent", "tok-a"))
        with self.assertRaises(RunnerHeld):
            sb.acquire_runner("client-agent", "tok-b")

    def test_a_running_old_copy_is_held_while_the_remote_gives_no_answer(self):
        claims, sa, _sb = self._claims_remote(released=False)
        os.rename(claims, claims + ".away")
        with self.assertRaises(RunnerHeld):
            sa.acquire_runner("client-agent", "tok-a")

    def test_a_live_claim_is_held_where_it_is_pushed_to_another_address(self):
        # The address that is read shows no claim, and the copy here is the live one: a push over it would land.
        claims, _sa, _sb = self._claims_remote()
        _git(self.a, "config", "remote.origin.pushurl", claims)
        _git(self.origin, "update-ref", "-d", claim_ref("client-agent", ENV))
        self.assertTrue(self.sa.acquire_runner("client-agent", "tok-a"))
        with self.assertRaises(RunnerHeld):
            self.sa.acquire_runner("client-agent", "tok-a2")
        self.assertTrue(self.sa.heartbeat("client-agent", "tok-a"))

    def test_an_old_copy_and_an_unwritable_remote_are_a_store_error(self):
        _claims, sa, _sb = self._claims_remote()
        _git(self.a, "config", "remote.claims.pushurl", os.path.join(self.tmp, "nowhere.git"))
        self.assertEqual(self._unwritable(sa), [0])

    def test_a_claim_is_held_where_the_remote_is_read_from_another_address(self):
        # A home whose origin is read-only pushed its claims to a repository of its own: a look at origin shows no claim.
        claims, sa, sb = self._claims_remote()
        for repo in (self.a, self.b):
            _git(repo, "config", "remote.origin.pushurl", claims)
        _git(self.origin, "update-ref", "-d", claim_ref("client-agent", ENV))
        self.assertTrue(sb.acquire_runner("client-agent", "tok-b"))
        with self.assertRaises(RunnerHeld):
            self.sa.acquire_runner("client-agent", "tok-a")

    def test_default_remote_precedence(self):
        self.assertEqual(GitRefClaimStore.default_remote(self.a), "origin")
        claims = os.path.join(self.tmp, "claims.git")
        subprocess.run(["git", "init", "--bare", "-q", claims], check=True)
        _git(self.a, "remote", "add", "claims", claims)
        self.assertEqual(GitRefClaimStore.default_remote(self.a), "claims")
        os.environ["RUNNER_CLAIM_REMOTE"] = "elsewhere"
        self.assertEqual(GitRefClaimStore.default_remote(self.a), "elsewhere")

    def test_claims_remote_arbitrates_when_origin_is_read_only(self):
        claims = os.path.join(self.tmp, "claims.git")
        subprocess.run(["git", "init", "--bare", "-q", claims], check=True)
        _git(self.a, "remote", "add", "claims", claims)
        _git(self.a, "remote", "set-url", "origin", os.path.join(self.tmp, "missing.git"))
        store = _store(self.a, "boxA", remote=GitRefClaimStore.default_remote(self.a))
        self.assertEqual(store.remote, "claims")
        self.assertTrue(store.acquire_runner("client-agent", "tok-a"))
        self.assertIsNone(store.last_fetch_error)
        # The claim landed on the claims arbiter, not on origin.
        listing = subprocess.run(
            ["git", "ls-remote", claims, "refs/mind/claim/*"],
            capture_output=True, text=True, check=False,
        ).stdout
        self.assertIn(claim_ref("client-agent", ENV), listing)


if __name__ == "__main__":
    unittest.main()
