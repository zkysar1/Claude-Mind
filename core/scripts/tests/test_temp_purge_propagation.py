""" — purge delete-propagation unit tests.

propagate_temp_deletes removes the remote key for every path a purge deleted
locally, scoped to <agents_root>/<agent>/temp/** — anything else is refused
before touching the backend. These tests pin the scope guard, the counting
contract, dry-run inertness, per-key error isolation, and the no-delete_object
skip with a fake backend; no daemon, no S3. The CLI's own input contract
(g-374-44) closes the file: an absent stdin feed and an unloaded env are
refusals, never silent no-ops.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_sync():
    spec = importlib.util.spec_from_file_location(
        "owncloud_sync_purge_prop_under_test",
        REPO_ROOT / "core" / "scripts" / "owncloud_sync.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


SYNC = _load_sync()


class FakeBackend:
    """Remote store = set of posix-rel-under-agents-root keys."""

    def __init__(self, agents_root: Path, remote: set,
                 raise_on: set | None = None):
        self._roots = [(str(agents_root), "agents")]
        self._agents_root = agents_root
        self.remote = set(remote)
        self.raise_on = set(raise_on or ())
        self.deleted = []
        self.calls = 0

    def _rel(self, path: Path) -> str:
        return Path(path).relative_to(self._agents_root).as_posix()

    def delete_object(self, path: Path) -> bool:
        self.calls += 1
        rel = self._rel(path)
        if rel in self.raise_on:
            raise RuntimeError(f"injected failure for {rel}")
        if rel in self.remote:
            self.remote.discard(rel)
            self.deleted.append(rel)
            return True
        return False

    def iter_paths_under(self, path: Path):
        prefix = self._rel(path) + "/"
        for k in sorted(self.remote):
            if k.startswith(prefix):
                yield self._agents_root / k


class NoDeleteBackend:
    def __init__(self, agents_root: Path):
        self._roots = [(str(agents_root), "agents")]


def _mk_agents(tmp_path: Path) -> Path:
    root = tmp_path / "agents"
    (root / "alpha" / "temp" / "drained").mkdir(parents=True)
    return root


def test_deletes_in_scope_keys(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json", "alpha/temp/b.md",
                            "alpha/temp/drained/old.md"})
    paths = [str(root / "alpha" / "temp" / "a.json"),
             str(root / "alpha" / "temp" / "b.md"),
             str(root / "alpha" / "temp" / "drained" / "old.md")]
    stats = SYNC.propagate_temp_deletes(be, paths)
    assert stats["requested"] == 3
    assert stats["deleted"] == 3
    assert stats["errors"] == 0
    assert stats["refused_out_of_scope"] == 0
    assert sorted(be.deleted) == ["alpha/temp/a.json",
                                  "alpha/temp/b.md",
                                  "alpha/temp/drained/old.md"]
    assert stats["deleted_keys"] == ["agents/alpha/temp/a.json",
                                     "agents/alpha/temp/b.md",
                                     "agents/alpha/temp/drained/old.md"]


def test_already_absent_counted_not_error(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json"})
    paths = [str(root / "alpha" / "temp" / "a.json"),
             str(root / "alpha" / "temp" / "never-pushed.json")]
    stats = SYNC.propagate_temp_deletes(be, paths)
    assert stats["deleted"] == 1
    assert stats["already_absent"] == 1
    assert stats["errors"] == 0


def test_out_of_scope_paths_refused_before_backend(tmp_path):
    root = _mk_agents(tmp_path)
    (root / "alpha" / "journal").mkdir()
    be = FakeBackend(root, {"alpha/journal.jsonl"})
    outside = tmp_path / "elsewhere" / "x.json"
    paths = [
        str(outside),                                # not under agents_root
        str(root / "alpha" / "journal.jsonl"),       # under agent, NOT temp/
        str(root / "alpha"),                         # too shallow
    ]
    stats = SYNC.propagate_temp_deletes(be, paths)
    assert stats["refused_out_of_scope"] == 3
    assert stats["deleted"] == 0
    assert be.calls == 0, "refused paths must never reach the backend"


def test_dry_run_counts_without_backend_calls(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json"})
    paths = [str(root / "alpha" / "temp" / "a.json"),
             str(tmp_path / "outside.json")]
    stats = SYNC.propagate_temp_deletes(be, paths, dry_run=True)
    assert stats["would_delete"] == 1
    assert stats["refused_out_of_scope"] == 1
    assert stats["deleted"] == 0
    assert be.calls == 0


def test_error_isolated_per_key(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json", "alpha/temp/b.json"},
                     raise_on={"alpha/temp/a.json"})
    paths = [str(root / "alpha" / "temp" / "a.json"),
             str(root / "alpha" / "temp" / "b.json")]
    stats = SYNC.propagate_temp_deletes(be, paths)
    assert stats["errors"] == 1
    assert stats["deleted"] == 1, "an error on one key must not stop the rest"
    # Identity travels in error_paths via _record_error — the module-wide
    # counter-vs-identity invariant (guard-1623), never a parallel list.
    assert len(stats["error_paths"]) == 1
    entry = stats["error_paths"][0]
    assert Path(entry["path"]).as_posix().endswith("alpha/temp/a.json")   # the native path: backslashes on Windows
    assert entry["phase"] == "purge-delete"
    assert entry["exc"] == "RuntimeError"


def test_not_owned_agent_refused_before_backend(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json"})
    paths = [str(root / "alpha" / "temp" / "a.json")]
    stats = SYNC.propagate_temp_deletes(be, paths, owned={"bravo"})
    assert stats["refused_not_owned"] == 1
    assert stats["deleted"] == 0
    assert be.calls == 0, "a peer-owned agent's keys must never reach the backend"


def test_empty_owned_set_refuses_everything(tmp_path):
    # The claim-less WORKER box posture: owned resolves to an empty set, so
    # the S3 half of a purge is a structural no-op there.
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json"})
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp" / "a.json")], owned=set())
    assert stats["refused_not_owned"] == 1
    assert be.calls == 0


def test_owned_gate_applies_in_dry_run_too(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json"})
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp" / "a.json")],
        dry_run=True, owned={"bravo"})
    assert stats["refused_not_owned"] == 1
    assert stats["would_delete"] == 0, "dry-run must preview the refusal, not the delete"


def test_backend_without_delete_object_skips(tmp_path):
    root = _mk_agents(tmp_path)
    be = NoDeleteBackend(root)
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp" / "a.json")])
    assert stats["skipped"] == "backend has no delete_object"
    assert stats["deleted"] == 0 and stats["requested"] == 0


def test_blank_lines_ignored(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json"})
    stats = SYNC.propagate_temp_deletes(
        be, ["", "   ", str(root / "alpha" / "temp" / "a.json")])
    assert stats["requested"] == 1
    assert stats["deleted"] == 1


def test_dir_entry_propagates_by_prefix_listing(tmp_path):
    # A trailing-slash line is a purged Lane-3 dir: only the keys the STORE
    # holds under that prefix are deleted — a local-only dir (nothing pushed)
    # costs one empty listing, never a local walk.
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/probe/a.json",
                            "alpha/temp/probe/sub/b.json",
                            "alpha/temp/keep.json"})
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp" / "probe") + "/"])
    assert stats["dirs"] == 1
    assert stats["deleted"] == 2
    assert sorted(be.deleted) == ["alpha/temp/probe/a.json",
                                  "alpha/temp/probe/sub/b.json"]
    assert "alpha/temp/keep.json" in be.remote, "siblings outside the prefix survive"


def test_dir_entry_local_only_dir_deletes_nothing(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/keep.json"})
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp" / "npm-junk") + "/"])
    assert stats["dirs"] == 1
    assert stats["deleted"] == 0 and stats["errors"] == 0
    assert be.calls == 0, "an unpushed dir must cost zero delete calls"


def test_dir_entry_dry_run_counts_store_side(tmp_path):
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/probe/a.json",
                            "alpha/temp/probe/b.json"})
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp" / "probe") + "/"], dry_run=True)
    assert stats["would_delete"] == 2
    assert be.calls == 0


def test_dir_prefix_listing_failure_is_recorded_and_isolated(tmp_path):
    # A failing prefix LIST (not a failing delete) must be counted with an
    # identity and must not abort the remaining entries.
    root = _mk_agents(tmp_path)

    class ListFailBackend(FakeBackend):
        def iter_paths_under(self, path: Path):
            raise RuntimeError("injected list failure")
            yield  # pragma: no cover — keeps this a generator

    be = ListFailBackend(root, {"alpha/temp/after.json"})
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp" / "probe") + "/",
             str(root / "alpha" / "temp" / "after.json")])
    assert stats["errors"] == 1
    assert stats["error_paths"][0]["phase"] == "purge-prefix-list"
    assert stats["deleted"] == 1, "a failed dir listing must not stop later entries"


def test_temp_root_itself_as_dir_is_refused(tmp_path):
    # agents/<agent>/temp/ fed as a dir line must NOT prefix-delete the whole
    # temp store — the scope check requires a component BELOW temp/.
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json"})
    stats = SYNC.propagate_temp_deletes(
        be, [str(root / "alpha" / "temp") + "/"])
    assert stats["refused_out_of_scope"] == 1
    assert be.calls == 0


def test_key_cap_bounds_reported_lists(tmp_path):
    root = _mk_agents(tmp_path)
    n = SYNC._PURGE_PROPAGATE_KEY_CAP + 25
    keys = {f"alpha/temp/f{i}.json" for i in range(n)}
    be = FakeBackend(root, keys)
    paths = [str(root / "alpha" / "temp" / f"f{i}.json") for i in range(n)]
    stats = SYNC.propagate_temp_deletes(be, paths)
    assert stats["deleted"] == n, "the CAP bounds the reported list, not the deletes"
    assert len(stats["deleted_keys"]) == SYNC._PURGE_PROPAGATE_KEY_CAP


# --- CLI front door (): the stdin contract and the unset-env refusal --

class _Stdin(io.StringIO):
    def __init__(self, text="", tty=False):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


class _UnreadableStdin(_Stdin):
    def read(self, *a):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")


class _TripwireStdin(_Stdin):
    def read(self, *a):
        raise AssertionError("stdin must not be read on this path")


def _run_cli(monkeypatch, argv, stdin, backend):
    """main() with a fake standing in for the own-cloud backend wiring."""
    monkeypatch.setattr(sys, "argv", ["owncloud_sync.py", *argv])
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(SYNC, "_require_owncloud_backend", lambda: backend)
    return SYNC.main()


@pytest.mark.parametrize("stdin, why", [
    (_Stdin("/a\n", tty=True), "stdin is a terminal"),
    (_Stdin(""), "stdin held no path"),
    (_Stdin("\n  \n"), "stdin held no path"),
    (_UnreadableStdin(), "stdin could not be read"),
])
def test_cli_absent_stdin_feed_is_a_usage_error(tmp_path, monkeypatch, capsys,
                                                stdin, why):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    be = FakeBackend(_mk_agents(tmp_path), {"alpha/temp/a.json"})
    rc = _run_cli(monkeypatch, ["--purge-propagate"], stdin, be)
    cap = capsys.readouterr()
    assert rc == 2
    assert "REFUSING --purge-propagate" in cap.err and why in cap.err
    assert "takes no path arguments" in cap.err, "the refusal must carry the usage"
    assert cap.out == "", "a refusal prints no stats line"
    assert be.calls == 0


def test_cli_silent_stdin_is_refused_not_waited_on(tmp_path, monkeypatch, capsys):
    # The measured wedge: stdin open, not a terminal, never written, never
    # closed. isatty() is False for it, so only a bounded read can see it.
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("PURGE_PROPAGATE_STDIN_TIMEOUT_S", "0.5")
    be = FakeBackend(_mk_agents(tmp_path), {"alpha/temp/a.json"})
    r, w = os.pipe()
    stdin = os.fdopen(r, "r")
    try:
        t0 = time.monotonic()
        rc = _run_cli(monkeypatch, ["--purge-propagate"], stdin, be)
        waited = time.monotonic() - t0
    finally:
        os.close(w)  # EOF lets the abandoned reader thread finish
        stdin.close()
    cap = capsys.readouterr()
    assert rc == 2 and be.calls == 0
    assert "no EOF within 0.5s" in cap.err
    assert "PURGE_PROPAGATE_STDIN_TIMEOUT_S" in cap.err, "the refusal must name its knob"
    assert waited < 5, f"refusal took {waited:.1f}s — the read was not bounded"


def test_cli_piped_paths_reach_the_backend(tmp_path, monkeypatch, capsys):
    # Positive control for the refusals above: a real feed still works.
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    root = _mk_agents(tmp_path)
    be = FakeBackend(root, {"alpha/temp/a.json", "alpha/temp/keep.json"})
    feed = _Stdin(f"{root / 'alpha' / 'temp' / 'a.json'}\n\n")
    rc = _run_cli(monkeypatch, ["--purge-propagate"], feed, be)
    stats = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert stats["requested"] == 1 and stats["deleted"] == 1
    assert be.remote == {"alpha/temp/keep.json"}


def test_cli_local_backend_noop_never_reads_stdin(monkeypatch, capsys):
    rc = _run_cli(monkeypatch, ["--purge-propagate"], _TripwireStdin(), None)
    assert rc == 0
    assert capsys.readouterr().out == ""


def _declare_unloaded_env(monkeypatch):
    """STORAGE_BACKEND unset + .env.local declaring own-cloud, minus pytest's
    hermetic exemption (the signal the --file refusal also honours)."""
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(SYNC, "_env_local_declares_owncloud", lambda: True)


def test_cli_unset_env_on_an_own_cloud_box_refuses_with_a_skip_line(
        tmp_path, monkeypatch, capsys):
    _declare_unloaded_env(monkeypatch)
    be = FakeBackend(_mk_agents(tmp_path), {"alpha/temp/a.json"})
    feed = _Stdin("/x\n")
    rc = _run_cli(monkeypatch, ["--purge-propagate"], feed, be)
    cap = capsys.readouterr()
    assert rc == 2 and be.calls == 0
    assert json.loads(cap.out) == {
        "skipped": "storage-backend-unset-env-local-declares-own-cloud"}
    assert "REFUSING --purge-propagate" in cap.err
    assert feed.tell() == 0, "the env refusal must come before any stdin read"


def test_cli_unset_env_still_refuses_file(tmp_path, monkeypatch, capsys):
    # The refusal predicate is shared with --purge-propagate; pin that the
    # original --file door is unchanged.
    _declare_unloaded_env(monkeypatch)
    rc = _run_cli(monkeypatch, ["--file", str(tmp_path / "x.md")], _Stdin(), None)
    assert rc == 2
    assert "REFUSING --file" in capsys.readouterr().err


@pytest.mark.parametrize("backend_env, declares", [("local", True), (None, False)])
def test_cli_only_the_unset_and_declared_case_is_refused(
        monkeypatch, capsys, backend_env, declares):
    # An explicit STORAGE_BACKEND=local (the test-runner form) and a box that
    # genuinely runs local both stay silent no-ops.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    if backend_env is None:
        monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    else:
        monkeypatch.setenv("STORAGE_BACKEND", backend_env)
    monkeypatch.setattr(SYNC, "_env_local_declares_owncloud", lambda: declares)
    rc = _run_cli(monkeypatch, ["--purge-propagate"], _TripwireStdin(), None)
    assert rc == 0
    assert capsys.readouterr().out == ""
