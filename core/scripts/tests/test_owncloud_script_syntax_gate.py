"""Tests for the publish-time bash -n gate in OwnCloudBackend._put ().

On 2026-12-10 a world script that shuts billed machines down was written to the store with
a bash syntax error (g-374-17143). It was live on a peer box for 12 minutes, and every
teardown and verify call it served returned rc 2, the status bash gives a script it cannot
parse. The next version of the file worked. Nothing between the writer and the store looked
at the script, so a box pulled it the way it pulls any file.

_put is where every writer meets the store (the Write/Edit hook push, the sync sweep, flush,
mirror_put, write_text), so a script that does not parse is refused there. These tests
replay that incident and pin the edges: what is refused, what is NOT refused (a gate that
blocks everything proves nothing), that a refusal leaves the stored copy untouched, and that
the gate is a net rather than a second outage.

Hermetic and dependency-free like test_owncloud_store_shrink_guard.py: the backend takes
injected clients and a small in-memory fake stands in for S3. The one real dependency is
bash, which the gate runs on the outgoing bytes; a box with no bash skips this file.
"""
import hashlib
import io
import logging
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# core/scripts on sys.path so owncloud_backend imports (the convention of the sibling
# owncloud test modules).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

botocore_exc = pytest.importorskip("botocore.exceptions")
ClientError = botocore_exc.ClientError

from _runtime_bash import BASH  # noqa: E402

pytestmark = pytest.mark.skipif(
    shutil.which(BASH) is None, reason="no bash on this box: the gate has nothing to run")

BUCKET = "zds-data"
ENV_ID = "ayoai-mind"

# A teardown-shaped script that parses, and the same script with one fi too many, which
# bash -n refuses at line 6 (rc 2): the shape of the 2026-12-10 file.
CLEAN = (b"#!/usr/bin/env bash\n"
         b"set -euo pipefail\n"
         b'if [ -n "${1:-}" ]; then\n'
         b'  echo "tearing down $1"\n'
         b"fi\n")
BROKEN = CLEAN + b"fi\n"
# The same stray fi, to be given a chosen first line in the shebang table.
STRAY_FI = b"if true; then\n  echo hi\nfi\nfi\n"


class FakeS3:
    """The few S3 calls _put makes on a whole-object write, with If-Match / If-None-Match
    semantics. Records every head_object and put_object call so a test can count them."""

    def __init__(self):
        self.objects = {}        # key -> (body, etag)
        self.head_calls = []
        self.put_calls = []

    @staticmethod
    def _etag(body):
        return '"' + hashlib.md5(body).hexdigest() + '"'

    @staticmethod
    def _err(code, op):
        return ClientError({"Error": {"Code": code, "Message": code}}, op)

    def seed(self, key, body):
        self.objects[key] = (body, self._etag(body))
        return self.objects[key][1]

    def head_object(self, **kw):
        self.head_calls.append(kw["Key"])
        if kw["Key"] not in self.objects:
            raise self._err("404", "HeadObject")
        body, etag = self.objects[kw["Key"]]
        return {"ETag": etag, "ContentLength": len(body)}

    def get_object(self, **kw):
        if kw["Key"] not in self.objects:
            raise self._err("NoSuchKey", "GetObject")
        body, etag = self.objects[kw["Key"]]
        return {"Body": io.BytesIO(body), "ETag": etag, "ContentLength": len(body)}

    def put_object(self, **kw):
        key, body = kw["Key"], kw["Body"]
        self.put_calls.append(key)
        if "IfNoneMatch" in kw and key in self.objects:
            raise self._err("PreconditionFailed", "PutObject")
        if "IfMatch" in kw and (key not in self.objects
                                or self.objects[key][1] != kw["IfMatch"]):
            raise self._err("PreconditionFailed", "PutObject")
        etag = self._etag(body)
        self.objects[key] = (body, etag)
        return {"ETag": etag}


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch, tmp_path):
    import owncloud_backend
    # _put stamps the persistent sync-manifest baseline (located via RUNTIME_DIR).
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    # The tempdir tripwire would refuse every PUT from a tmp path; the sibling tests get
    # this from the suite conftest, set here so the file also runs on its own.
    monkeypatch.setenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", "1")
    # The override must come only from the test that sets it.
    monkeypatch.delenv("MIND_ALLOW_SCRIPT_SYNTAX_PUT", raising=False)
    # One log line per refused content is process state; start every test clean.
    monkeypatch.setattr(owncloud_backend, "_script_syntax_logged", {})


@pytest.fixture
def s3():
    return FakeS3()


@pytest.fixture
def backend(s3, tmp_path):
    from owncloud_backend import OwnCloudBackend
    world = tmp_path / "world"
    world.mkdir()
    return OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table="locks", sessions_table="sessions",
        root_map=[(world, "world")], machine_id="m1", region="us-east-2",
        s3=s3, ddb=object())


def _at(tmp_path, rel):
    """The local path of a store-relative name, parent dir made."""
    p = tmp_path / "world" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _stored(s3, backend, path):
    return s3.objects[backend._s3_key(path)]


# --- the replay of the 2026-12-10 incident -------------------------------------
def test_a_script_that_does_not_parse_is_refused_and_never_reaches_the_store(
        backend, s3, tmp_path):
    from owncloud_backend import ScriptSyntaxRefused
    script = _at(tmp_path, "scripts/env-teardown.sh")
    with pytest.raises(ScriptSyntaxRefused) as ei:
        backend.write_bytes(script, BROKEN)
    msg = str(ei.value)
    assert "world/scripts/env-teardown.sh" in msg          # names the file ...
    assert "line 6:" in msg                                 # ... and where bash stopped,
    assert "syntax error near unexpected token" in msg      # ... in bash's own words
    assert "MIND_ALLOW_SCRIPT_SYNTAX_PUT" in msg           # the way out is named
    # a sweep's error record keeps only the first 200 characters of the message:
    assert "world/scripts/env-teardown.sh" in msg[:200]
    assert "syntax error near unexpected token" in msg[:200]
    assert backend._s3_key(script) not in s3.objects        # nothing stored
    assert s3.put_calls == [] and s3.head_calls == []       # and no remote round trip made
    assert not script.exists()                              # nor a local copy written


def test_a_clean_script_still_publishes_and_reads_back_byte_for_byte(backend, s3, tmp_path):
    script = _at(tmp_path, "scripts/env-teardown.sh")
    backend.write_bytes(script, CLEAN)
    assert _stored(s3, backend, script)[0] == CLEAN         # the store holds the bytes
    assert script.read_bytes() == CLEAN                     # and so does the local copy
    assert s3.put_calls == [backend._s3_key(script)]


def test_the_stored_good_version_survives_a_refused_push_of_a_broken_one(
        backend, s3, tmp_path):
    """The hook / sweep shape: the writer's local file is already broken, the store holds
    the last good version, and the push is a fenced mirror_put of the local bytes. The
    store keeps the good version (no box ever pulls the broken one), the local file is not
    rewritten, and saving a fixed script afterwards lands normally."""
    from owncloud_backend import ScriptSyntaxRefused
    script = _at(tmp_path, "scripts/env-teardown.sh")
    etag = s3.seed(backend._s3_key(script), CLEAN)
    script.write_bytes(BROKEN)                              # the raw local write
    with pytest.raises(ScriptSyntaxRefused):
        backend.mirror_put(script, script.read_bytes(), expected_version=etag,
                           local_is_source=True)
    assert _stored(s3, backend, script) == (CLEAN, etag)    # same bytes AND same version
    assert s3.put_calls == []
    assert script.read_bytes() == BROKEN                    # local never rewritten
    fixed = CLEAN + b"echo done\n"
    script.write_bytes(fixed)
    backend.mirror_put(script, fixed, expected_version=etag, local_is_source=True)
    assert _stored(s3, backend, script)[0] == fixed


def test_the_gate_judges_the_outgoing_bytes_not_the_local_file(backend, s3, tmp_path):
    from owncloud_backend import ScriptSyntaxRefused
    script = _at(tmp_path, "scripts/env-teardown.sh")
    script.write_bytes(CLEAN)
    with pytest.raises(ScriptSyntaxRefused):                # clean on disk, broken outgoing
        backend.mirror_put(script, BROKEN, expected_version=None, local_is_source=False)
    script.write_bytes(BROKEN)
    backend.mirror_put(script, CLEAN, expected_version=None, local_is_source=False)
    assert _stored(s3, backend, script)[0] == CLEAN         # broken on disk, clean outgoing


def test_the_refusal_is_a_runtime_error_so_an_unaware_caller_still_fails_loud():
    from owncloud_backend import ScriptSyntaxRefused
    assert issubclass(ScriptSyntaxRefused, RuntimeError)


# --- scope: refused where the gate applies, NOT refused anywhere else -----------
@pytest.mark.parametrize("rel", [
    "scripts/x.sh",
    "scripts/tests/deep/y.sh",
    "scripts/fleet/z.sh",
])
def test_a_broken_script_is_refused_anywhere_under_world_scripts(backend, s3, tmp_path, rel):
    from owncloud_backend import ScriptSyntaxRefused
    script = _at(tmp_path, rel)
    with pytest.raises(ScriptSyntaxRefused):
        backend.write_bytes(script, BROKEN)
    assert backend._s3_key(script) not in s3.objects


@pytest.mark.parametrize("rel", [
    "audit-reports/g-374-1/fragment.sh",   # evidence fragments: 396 fail bash -n by design
    "other.sh",                            # not under scripts/
    "scripts-old/x.sh",                    # a sibling dir sharing the prefix characters
    "scripts.sh",                          # a file, not the directory
    "scripts/note.txt",                    # not a shell script
    "scripts/tool.py",                     # not a shell script
])
def test_everything_outside_the_gate_publishes_even_when_it_does_not_parse(
        backend, s3, tmp_path, rel):
    path = _at(tmp_path, rel)
    backend.write_bytes(path, BROKEN)
    assert _stored(s3, backend, path)[0] == BROKEN


@pytest.mark.parametrize("first_line", [
    b"",                                   # no shebang: a .sh by convention is bash
    b"#!/bin/bash",
    b"#!/bin/bash -e",
    b"#!/usr/bin/env bash",
    b"#!/usr/bin/env -S bash -e",
    b"#!/bin/sh",
])
def test_a_bash_or_sh_script_that_does_not_parse_is_refused(backend, tmp_path, first_line):
    from owncloud_backend import ScriptSyntaxRefused
    body = (first_line + b"\n" if first_line else b"") + STRAY_FI
    with pytest.raises(ScriptSyntaxRefused):
        backend.write_bytes(_at(tmp_path, "scripts/s.sh"), body)


@pytest.mark.parametrize("first_line", [
    b"#!/usr/bin/env python3",
    b"#!/usr/bin/env zsh",
    b"#!/usr/bin/perl -w",
])
def test_another_interpreters_script_is_not_judged_by_bash(backend, s3, tmp_path, first_line):
    """bash -n is no verdict on a script another interpreter runs, so a .sh with such a
    shebang is stored whatever bash makes of it."""
    path = _at(tmp_path, "scripts/s.sh")
    body = first_line + b"\n" + STRAY_FI
    backend.write_bytes(path, body)
    assert _stored(s3, backend, path)[0] == body


def test_a_script_with_windows_line_endings_is_refused(backend, tmp_path):
    """bash reads the CR as part of every word, so a CRLF script does not parse and would
    not run on the box that pulls it either."""
    from owncloud_backend import ScriptSyntaxRefused
    with pytest.raises(ScriptSyntaxRefused):
        backend.write_bytes(_at(tmp_path, "scripts/crlf.sh"), CLEAN.replace(b"\n", b"\r\n"))


def test_the_override_env_publishes_a_script_that_does_not_parse(
        backend, s3, tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_ALLOW_SCRIPT_SYNTAX_PUT", "1")
    path = _at(tmp_path, "scripts/env-teardown.sh")
    backend.write_bytes(path, BROKEN)
    assert _stored(s3, backend, path)[0] == BROKEN


# --- how the check is run ------------------------------------------------------
class _Run:
    """A stand-in for subprocess.run that records its call and answers as told."""

    def __init__(self, rc=0, err=b"", raises=None):
        self.rc, self.err, self.raises, self.calls = rc, err, raises, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.rc, b"", self.err)


def test_bash_is_run_over_the_outgoing_bytes_with_a_timeout_and_a_clean_env(
        backend, tmp_path, monkeypatch):
    import owncloud_backend
    monkeypatch.setenv("BASH_ENV", "/nonexistent/startup-file")
    fake = _Run(rc=0)
    monkeypatch.setattr(owncloud_backend.subprocess, "run", fake)
    backend.write_bytes(_at(tmp_path, "scripts/s.sh"), CLEAN)
    (argv, kw), = fake.calls
    assert argv == [BASH, "-n"]
    assert kw["input"] == CLEAN                             # the bytes that would be stored
    assert kw["timeout"] == owncloud_backend._SCRIPT_SYNTAX_TIMEOUT_S
    assert "BASH_ENV" not in kw["env"]                      # no startup file can change the verdict
    assert kw["env"]["LC_ALL"] == "C"                       # one wording, whatever the locale


def test_the_stub_is_in_use_a_syntax_status_from_it_is_a_refusal(
        backend, tmp_path, monkeypatch):
    """Positive control for the fail-open tests below: the same stub, answering with bash's
    syntax-error status and a message, refuses, so those tests prove the net fails open and
    not that the stub never reached the gate."""
    import owncloud_backend
    from owncloud_backend import ScriptSyntaxRefused
    monkeypatch.setattr(owncloud_backend.subprocess, "run", _Run(
        rc=2, err=b"/opt/some/bash: line 3: syntax error near unexpected token `" b"done'\n"
                  b"/opt/some/bash: line 3: `" b"done'\n"))
    with pytest.raises(ScriptSyntaxRefused) as ei:
        backend.write_bytes(_at(tmp_path, "scripts/s.sh"), CLEAN)
    msg = str(ei.value)
    # bash's own program-name prefix is dropped: the file named first is the one refused
    assert "world/scripts/s.sh: line 3: syntax error near unexpected token" in msg
    assert "/opt/some/bash" not in msg


@pytest.mark.parametrize("make_stub", [
    lambda: _Run(raises=FileNotFoundError("no bash")),
    lambda: _Run(raises=subprocess.TimeoutExpired("bash", 10)),
    lambda: _Run(rc=1, err=b"bash: something else went wrong\n"),
    lambda: _Run(rc=-9, err=b""),
    lambda: _Run(rc=2, err=b""),    # the syntax status with no message is no verdict
], ids=["no-bash", "timeout", "other-status", "killed", "status-2-no-message"])
def test_a_failure_of_the_net_fails_open_and_loud(backend, s3, tmp_path, monkeypatch,
                                                  caplog, make_stub):
    import owncloud_backend
    stub = make_stub()
    monkeypatch.setattr(owncloud_backend.subprocess, "run", stub)
    path = _at(tmp_path, "scripts/s.sh")
    with caplog.at_level(logging.WARNING, logger="owncloud_backend"):
        backend.write_bytes(path, BROKEN)
    assert _stored(s3, backend, path)[0] == BROKEN          # published: the net is not a verdict
    assert len(stub.calls) == 1
    assert any("script-syntax-gate] skipped" in r.getMessage() for r in caplog.records)


def test_a_sweep_presenting_the_same_broken_file_logs_one_error_line(
        backend, tmp_path, caplog):
    from owncloud_backend import ScriptSyntaxRefused
    script = _at(tmp_path, "scripts/env-teardown.sh")

    def attempt(body):
        with pytest.raises(ScriptSyntaxRefused):
            backend.write_bytes(script, body)

    def errors():
        return [r for r in caplog.records
                if r.levelno == logging.ERROR and "script-syntax-gate]" in r.getMessage()]

    with caplog.at_level(logging.ERROR, logger="owncloud_backend"):
        attempt(BROKEN)
        attempt(BROKEN)
        attempt(BROKEN)
        assert len(errors()) == 1                           # three sweeps, one line
        attempt(BROKEN + b"fi\n")                           # different content: new line
        assert len(errors()) == 2


# --- the route the Write/Edit hook takes ---------------------------------------
def test_the_hook_route_reports_the_file_and_bash_message_and_lands_the_fix(
        backend, s3, tmp_path):
    """sync_file is what POST /v1/admin/owncloud-sync-file runs for the PostToolUse hook.
    A refused script is counted as one error that names its exception class, its file and
    bash's message (the three things the hook needs to tell the writer), and the same call
    after the writer fixes the file lands it."""
    import owncloud_sync
    script = _at(tmp_path, "scripts/env-teardown.sh")
    script.write_bytes(BROKEN)
    stats = {}
    rc = owncloud_sync.sync_file(backend, script, dry_run=False, stats_out=stats)
    assert rc == 1
    assert stats["errors"] == 1 and stats["pushed"] == 0
    (rec,) = stats["error_paths"]
    assert rec["exc"] == "ScriptSyntaxRefused" and rec["phase"] == "put"
    assert rec["path"].endswith("world/scripts/env-teardown.sh")
    assert "world/scripts/env-teardown.sh" in rec["msg"]
    assert "syntax error near unexpected token" in rec["msg"]
    assert backend._s3_key(script) not in s3.objects
    assert script.read_bytes() == BROKEN                    # the writer's file is untouched

    script.write_bytes(CLEAN)                               # the writer fixes it and saves again
    stats = {}
    rc = owncloud_sync.sync_file(backend, script, dry_run=False, stats_out=stats)
    assert rc == 0 and stats["pushed"] == 1 and stats["errors"] == 0
    assert _stored(s3, backend, script)[0] == CLEAN
