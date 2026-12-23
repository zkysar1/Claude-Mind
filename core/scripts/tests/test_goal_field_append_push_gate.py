# : archive-before-delete on own-cloud — the rotation must not cut
# the oldest blocks from the record before the archive sink has been PUSHED to
# the store and its store head read back.
#
# The measured incident (2026-11-13..29, five boxes): a local archive append is
# only half a write on own-cloud. The cut landed while the store's copy of the
# sink was still behind (rc 3 LOCAL-AHEAD) or absent (`exists: false`), gap
# 49 s to 8 min 17 s. On a box loss in that window the cut blocks exist ONLY
# on the box that cut them — the archive they were promised in the field's
# notice was never in the store every box reads.
#
# These tests pin the two properties that FAIL against the pre-fix rotation:
#   1. when the push cannot be verified, the record keeps its blocks whole;
#   2. when the push lands AND the store head agrees, the cut proceeds.

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths as _paths_for_sink  # noqa: E402  (WORLD_DIR the sink path resolves through)


def _load_gfa():
    # goal-field-append.py is hyphenated — load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "goal_field_append", CORE_SCRIPTS / "goal-field-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GFA = _load_gfa()


def _blocks(n, size=90):
    """n sentinel-terminated blocks, oldest first, joined the way compose() joins."""
    return "\n\n".join(("block-%d " % i) + ("x" * size) + "\n" + GFA.sentinel_for("m%d" % i)
                       for i in range(n))


def _small_rotation_bounds(monkeypatch, tmp_path):
    monkeypatch.setattr(_paths_for_sink, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(GFA, "ROTATE_DISABLED", False)
    monkeypatch.setattr(GFA, "ROTATE_AT_BYTES", 200)
    monkeypatch.setattr(GFA, "ROTATE_KEEP_BYTES", 150)


def _rotation_store(monkeypatch, *, pre):
    """Fake store + daemon for rotate_oversize called directly (CAS fixture).

    Uncontended variant: query #1 is the rotation's CAS re-read, the update
    lands unconditionally, and the write is echoed the way the real wrapper
    re-emits the confirmed precondition.
    """
    store = {"value": pre}
    state = {"queries": 0, "writes": [], "refused": 0}

    def fake_run(argv, input=None, **kw):
        args = [str(a) for a in argv]
        joined = " ".join(args)
        if "aspirations-query.sh" in joined:
            state["queries"] += 1
            snapshot = json.dumps([{"goal_id": "g-1", "priority": "MEDIUM",
                                    "outcome_note": store["value"]}])
            return _Res(stdout=snapshot)
        if "aspirations-update-goal.sh" in joined:
            state["writes"].append(input)
            store["value"] = input
            return _Res(stdout=json.dumps({"goal_id": "g-1", "outcome_note": input}),
                        stderr="[update-goal] precondition_checked\n")
        raise AssertionError("unexpected call: %s" % joined)

    monkeypatch.setattr(GFA, "_run", fake_run)
    return store, state


class _Res:
    """Stand-in for subprocess.CompletedProcess (attribute-style text fields)."""

    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _install_push(monkeypatch, *, result):
    """Stub GFA._push_sink_to_store with a recording callable; returns its log."""
    log = []

    def fake_push(sink):
        log.append(str(sink))
        return result

    monkeypatch.setattr(GFA, "_push_sink_to_store", fake_push)
    return log


def test_rotation_refuses_the_cut_when_the_sink_push_is_unverified(monkeypatch, tmp_path, capsys):
    """THE regression. A push that cannot be confirmed (daemon down, route
    missing, push landed but store head refuses -- helper returns False for
    every one of those) must leave the record WHOLE.

    Fails against the pre-fix rotation, which cut after the local archive
    verify alone and returned the reduced value.
    """
    _small_rotation_bounds(monkeypatch, tmp_path)
    pre = _blocks(6)
    store, state = _rotation_store(monkeypatch, pre=pre)
    _install_push(monkeypatch, result=False)
    out = GFA.rotate_oversize("g-1", "outcome_note", "world", pre)
    assert out == pre, (
        "the cut landed while the store's copy of the sink was unverified -- "
        "the g-115-15006 archive-before-delete gap")
    assert state["writes"] == [], "an unverified push must write NOTHING to the store"
    err = capsys.readouterr().err
    assert "did NOT cut" in err and "g-115-15006" in err, err


def test_rotation_cuts_when_the_sink_push_landed_and_verified(monkeypatch, tmp_path):
    """No false positive: push True = landed AND store head agrees, so the
    rotation proceeds exactly as before -- one store write, reduced value."""
    _small_rotation_bounds(monkeypatch, tmp_path)
    pre = _blocks(6)
    store, state = _rotation_store(monkeypatch, pre=pre)
    log = _install_push(monkeypatch, result=True)
    out = GFA.rotate_oversize("g-1", "outcome_note", "world", pre)
    assert len(log) == 1, "the push must be attempted exactly once per rotation"
    assert len(state["writes"]) == 1
    assert out == store["value"] and out != pre
    assert out.startswith(GFA.ROTATE_NOTICE_HEAD)
    assert "block-5 " in out and "block-0 " not in out


def test_push_helper_fails_open_without_a_daemon(monkeypatch, tmp_path):
    """The helper itself, un-stubbed: with no port file and no reachable daemon
    it must answer False (fail open), never raise and never claim a push."""
    import pathlib
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")  # off own-cloud no push is needed
    missing_port = tmp_path / "daemon.port"
    monkeypatch.setenv("OWNCLOUD_PUSH_HOOK_PORT_FILE", str(missing_port))
    # backend-cat must not be reached either: no port -> no push attempt -> no verify.
    monkeypatch.setattr(GFA.Path, "_run", None, raising=False)
    sink = pathlib.Path(tmp_path) / "sink.jsonl"
    sink.write_text("x\n", encoding="utf-8")
    assert GFA._push_sink_to_store(sink) is False


def test_push_helper_accepts_landed_counters(monkeypatch, tmp_path, capsys):
    """The helper's landing check: a response whose ONLY positive signal is
    `ok` is NOT a landed push (guard-5663). A response carrying a landing
    counter is accepted when the store head agrees."""
    import io
    import pathlib

    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")  # off own-cloud no push is needed
    port_file = tmp_path / "daemon.port"
    port_file.write_text("9\n", encoding="utf-8")
    monkeypatch.setenv("OWNCLOUD_PUSH_HOOK_PORT_FILE", str(port_file))
    sink = pathlib.Path(tmp_path) / "sink.jsonl"
    sink.write_text("payload\n", encoding="utf-8")

    calls = {"urlopen": 0, "backend": 0}

    def fake_urlopen(req, timeout=None):
        calls["urlopen"] += 1
        body = json.dumps({"ok": True, "pushed": 1}).encode("utf-8")
        return io.BytesIO(body)

    def fake_backend(*argv, **kw):
        calls["backend"] += 1
        return _Res(returncode=0)

    monkeypatch.setattr(GFA, "urllib", GFA.urllib)  # touch attr to bind below
    monkeypatch.setattr(GFA.urllib.request, "urlopen", fake_urlopen, raising=True)
    monkeypatch.setattr(GFA, "_run", lambda *a, **kw: fake_backend(*a, **kw), raising=False)
    assert GFA._push_sink_to_store(sink) is True
    assert calls["urlopen"] == 1 and calls["backend"] == 1


# The backend, the path and the reply (the second fix, after ). Three
# defects in the first version, each pinned below:
#   - off own-cloud the helper asked the daemon instead of deciding the backend
#     itself, so a local box, a clone and CI never cut;
#   - it sent the virtual 'world/...' path, which the route resolves against
#     PROJECT_ROOT and answers not_governed (guard-5478, rb-6978);
#   - it read not_governed as success, so an own-cloud cut went ahead unpushed.

import pytest  # noqa: E402


def _own_cloud_daemon(monkeypatch, tmp_path, reply):
    """Force own-cloud, point the helper at a fake daemon, answer every POST with
    `reply`. Returns the request URLs and the backend-cat calls."""
    import io

    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    port_file = tmp_path / "daemon.port"
    port_file.write_text("9\n", encoding="utf-8")
    monkeypatch.setenv("OWNCLOUD_PUSH_HOOK_PORT_FILE", str(port_file))
    urls, heads = [], []

    def fake_urlopen(req, timeout=None):
        urls.append(req.full_url)
        return io.BytesIO(json.dumps(reply).encode("utf-8"))

    monkeypatch.setattr(GFA.urllib.request, "urlopen", fake_urlopen, raising=True)
    monkeypatch.setattr(GFA, "_run", lambda *a, **kw: heads.append(a) or _Res(returncode=0))
    return urls, heads


def _sink(tmp_path):
    sink = tmp_path / "sink.md"
    sink.write_text("x\n", encoding="utf-8")
    return sink


def _absent_port(monkeypatch, tmp_path):
    monkeypatch.setenv("OWNCLOUD_PUSH_HOOK_PORT_FILE", str(tmp_path / "absent.port"))


def test_push_helper_needs_no_daemon_off_own_cloud(monkeypatch, tmp_path):
    """A local backend needs no push: the local write IS the store's copy. The
    helper answers True without a port file, the daemon or backend-cat, so a
    local box, a clone and CI keep rotating."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    _absent_port(monkeypatch, tmp_path)

    def no_call(*a, **kw):
        raise AssertionError("the daemon or backend-cat was reached off own-cloud")

    monkeypatch.setattr(GFA.urllib.request, "urlopen", no_call, raising=True)
    monkeypatch.setattr(GFA, "_run", no_call)
    assert GFA._push_sink_to_store(_sink(tmp_path)) is True


def test_push_helper_sends_the_absolute_sink_path(monkeypatch, tmp_path):
    """guard-5478 / rb-6978: the route resolves a relative path against
    PROJECT_ROOT, so 'world/...' answers not_governed and verifies nothing.
    WORLD_DIR points at the sink's parent tree so a virtual-path builder WOULD
    produce the 'world/...' form here; the helper must send the absolute path."""
    from urllib.parse import parse_qs, urlparse

    monkeypatch.setattr(_paths_for_sink, "WORLD_DIR", str(tmp_path))
    urls, heads = _own_cloud_daemon(monkeypatch, tmp_path, {"ok": True, "pushed": 1})
    sink = tmp_path / "audit-reports" / "goal-note-archive" / "g-1.outcome_note.md"
    sink.parent.mkdir(parents=True)
    sink.write_text("x\n", encoding="utf-8")
    assert GFA._push_sink_to_store(sink) is True
    assert len(urls) == 1 and len(heads) == 1
    sent = parse_qs(urlparse(urls[0]).query)["path"][0]
    assert sent == str(sink.resolve()), sent


@pytest.mark.parametrize("reason", ["not_governed", "machine_local"])
def test_push_helper_refuses_the_cut_on_a_skip_reply(monkeypatch, tmp_path, reason):
    """With the absolute path sent, not_governed / machine_local mean the sink
    will never reach the store: refuse the cut, never verify a head."""
    urls, heads = _own_cloud_daemon(monkeypatch, tmp_path,
                                    {"ok": True, "pushed": 0, "reason": reason})
    assert GFA._push_sink_to_store(_sink(tmp_path)) is False
    assert len(urls) == 1 and heads == []


def test_push_helper_accepts_a_local_backend_daemon(monkeypatch, tmp_path):
    """A daemon serving a non-own-cloud backend answers that its local files ARE
    the store: delivered, the reading carrier_push_retry.publish_via_daemon uses."""
    urls, heads = _own_cloud_daemon(monkeypatch, tmp_path, {
        "ok": True, "pushed": 0, "backend": "local",
        "reason": "non-own-cloud backend — local files are the store"})
    assert GFA._push_sink_to_store(_sink(tmp_path)) is True
    assert len(urls) == 1


def test_push_helper_resolves_an_unset_backend_through_the_bootstrap(monkeypatch, tmp_path):
    """rb-8262: a bare CLI process starts with STORAGE_BACKEND unset on a box whose
    .env.local or registry declares own-cloud. Resolved through the bootstrap, it
    reads own-cloud; with no daemon to push to, the cut is refused."""
    import storage_backend

    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.setattr(storage_backend, "_bootstrap_env_defaults",
                        lambda root=None: monkeypatch.setenv("STORAGE_BACKEND", "own-cloud"))
    _absent_port(monkeypatch, tmp_path)
    assert GFA._push_sink_to_store(_sink(tmp_path)) is False


def test_push_helper_reads_an_unresolved_backend_as_local(monkeypatch, tmp_path):
    """The twin: a bootstrap that declares nothing leaves get_backend()'s default,
    local, so no push is needed."""
    import storage_backend

    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.setattr(storage_backend, "_bootstrap_env_defaults", lambda root=None: None)
    _absent_port(monkeypatch, tmp_path)
    assert GFA._push_sink_to_store(_sink(tmp_path)) is True


def test_push_helper_pushes_when_the_bootstrap_fails(monkeypatch, tmp_path):
    """A bootstrap that raises leaves the backend unknown, never local: the helper
    takes the push path, and with no daemon the cut is refused."""
    import storage_backend

    def boom(root=None):
        raise RuntimeError("registry unreadable")

    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.setattr(storage_backend, "_bootstrap_env_defaults", boom)
    _absent_port(monkeypatch, tmp_path)
    assert GFA._push_sink_to_store(_sink(tmp_path)) is False
