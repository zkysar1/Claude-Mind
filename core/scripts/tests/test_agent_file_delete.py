"""test_agent_file_delete.py -- .

The agents-side deletion writer: `world-delete.sh --agents` (agent-delete.sh) records
one agents-root-relative delete row per file in the agents root's own deletions.jsonl
-- the record the scheduled agent-file pull reads through _deletion_record.agent_rows
-- after the file was archived offsite and read back, in the same order as the world's
world delete (archive, record, delete, read back).

The goal's ONE outcome is proven end to end here: a deliberate delete writes an
agents-root-relative row, and a test shows the scheduled pull does not restore the
file. The pull-side test drives the REAL pull_agent_scheduled over a store that still
holds the deleted object, so the skip is the deletion record's, not the absence of an
object (a delete that failed to land must not read as honoured).

What this file does NOT cover, stated rather than left implicit: the cold target's
real bytes (the Archive stub models put_verified's md5 check) and the daemon wiring
(the switch goal owns turning the tick on)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
HERE = Path(__file__).resolve().parent
for _p in (str(SCRIPTS), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import world_delete as wd  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (bare "bash" can hit the WSL launcher outside pytest)

WRAPPER = Path(__file__).resolve().parents[1] / "agent-delete.sh"  # core/scripts/agent-delete.sh
pytest.importorskip("boto3")
import owncloud_sync as _mod  # noqa: E402
import _deletion_record as _dr  # noqa: E402
from test_owncloud_sync import FakeBackend, _IsolatedFakeBackend, _md5  # noqa: E402

SWITCH = _mod._SCHEDULED_AGENT_PULL_ENV
REL = "alpha/journal/x.md"          # the agents-root-relative path under test


# --- normalize_agent: the agents-root-relative key space -------------------

def test_normalize_agent_accepts_the_agents_forms_and_refuses_escapes(tmp_path):
    root = tmp_path / "agents"
    assert wd.normalize_agent("alpha/journal/x.md", root) == "alpha/journal/x.md"
    assert wd.normalize_agent(str(root / "alpha" / "self.md"), root) == "alpha/self.md"
    for bad in ("", "alpha/../world/x.md", "alpha//x.md", "/etc/passwd",
                str(tmp_path / "elsewhere" / "x.md")):
        with pytest.raises(ValueError):
            wd.normalize_agent(bad, root)


# --- refusal_agents: what the agents side never deletes -------------------

def test_refusal_agents_names_every_file_never_deleted_as_a_file():
    assert wd.refusal_agents(wd.RECORD) == "the agents deletion record itself"
    assert "JSONL store" in wd.refusal_agents("alpha/journal/x.jsonl")
    assert "history" in wd.refusal_agents("alpha/.history/x.md")
    assert "agents root itself" in wd.refusal_agents("alpha")
    assert "session/scratch temp" in wd.refusal_agents("alpha/session/handoff.yaml")
    assert "session/scratch temp" in wd.refusal_agents("alpha/sessions/a/b.yaml")
    assert "session/scratch temp" in wd.refusal_agents("alpha/temp/scratch/x.md")
    # the pull-side predicates: what the pull never lists is refused by NAME
    assert wd.refusal_agents("alpha/.history/x.md", pull_lists=lambda s: s == ".history")
    assert "excluded directory" in wd.refusal_agents(
        "alpha/.hidden/x.md", pull_lists=lambda s: s.startswith("."))
    assert "machine-local" in wd.refusal_agents(
        "alpha/local-paths.conf", pull_lists=lambda s: False,
        machine_local=lambda n: n == "local-paths.conf")
    # a plain file the pull lists: deletable
    assert wd.refusal_agents("alpha/journal/x.md") is None
    assert wd.refusal_agents("alpha/journal/x.md", pull_lists=lambda s: False,
                             machine_local=lambda n: False) is None


# --- the writer: a deliberate delete writes the agents-root row ------------

class Store:
    """The live store (objs) plus this box's copies (files under root), as the
    world-delete tests model it: head/read/delete/gone/append_rows."""

    def __init__(self, root, events):
        self.root, self.events, self.objs = root, events, {}

    def head(self, rel):
        self.events.append(f"head:{rel}")
        if rel not in self.objs:
            return None
        return {"LastModified": "2026-10-22 00:00:00+00:00",
                "ETag": f'"{_md5(self.objs[rel])}"'}

    def describe(self):
        return "[live] fake"

    def put(self, rel, data, local=True):
        self.objs[rel] = data
        if local:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    def read(self, rel):
        return (self.objs[rel], "v1") if rel in self.objs else None

    def delete(self, rel):
        self.events.append(f"delete:{rel}")
        self.objs.pop(rel, None)
        (self.root / rel).unlink(missing_ok=True)

    def gone(self, rel):
        return rel not in self.objs and not (self.root / rel).exists()

    def read_record(self):
        raw = self.objs.get(wd.RECORD, b"")
        return [json.loads(line) for line in raw.decode().splitlines() if line.strip()]

    def append_rows(self, rows):
        self.events.append("record")
        add = b"".join(json.dumps(r).encode() + b"\n" for r in rows)
        self.objs[wd.RECORD] = self.objs.get(wd.RECORD, b"") + add


class Archive:
    def __init__(self, events):
        self.events, self.objs = events, {}

    def put_verified(self, rel, data):
        self.events.append(f"archive:{rel}")
        self.objs[rel] = data
        return {"locator": f"mem://{rel}", "md5": _md5(data), "bytes": len(data)}

    def put_receipt(self, receipt):
        self.events.append("receipt")
        return "mem://RECEIPT.json"


def _apply(items, store, archive, append_rows=None):
    return wd.apply_plan(items, store=store, archive=archive,
                         append_rows=append_rows or store.append_rows,
                         stamp="20261024T000000Z", reason="test", goal="g-399-12",
                         successors={}, by="t@box", sid="s", allow_cited=None,
                         log=lambda m: None)


def test_a_deliberate_delete_archives_records_then_deletes_both_lanes(tmp_path):
    """The writer's order, on an agents-root-relative path: archived (read back),
    recorded (read back from the store copy), deleted from BOTH lanes. The row's
    `path` is the agents-root-relative key the pull reads."""
    events = []
    root = tmp_path / "agents"
    store, archive = Store(root, events), Archive(events)
    store.put(REL, b"the archived bytes\n")
    item = {"path": REL, "action": "delete", "md5": _md5(b"the archived bytes\n"),
            "bytes": 19, "store_version": "v1", "local_copy": True,
            "data": b"the archived bytes\n"}
    receipt = _apply([item], store, archive)
    assert receipt["failures"] == []
    assert events == [f"archive:{REL}", "record", f"head:{REL}", "delete:" + REL, "receipt"]
    assert store.gone(REL)
    rows = store.read_record()
    assert len(rows) == 1 and rows[0]["path"] == REL and rows[0]["op"] == "delete"
    assert rows[0]["md5"] == _md5(b"the archived bytes\n") and rows[0]["goal"] == "g-399-12"
    assert rows[0]["archive"]["locator"] == f"mem://{REL}"


# --- main(): the --agents command shape -----------------------------------

def _stub_backends(monkeypatch, tmp_path, be, store=None, world_root=None):
    """storage_backend + cold_snapshot stubs for run_agents: the backend carries the
    agents root; the cold target is pinned; the live store is the test's Store.
    _fileops is stubbed too when a store is given: run_agents appends through the
    real locked_append_jsonl_many, which writes the ACTIVE backend's file, and the
    fake's append must land where store.read_record() looks."""
    monkeypatch.setitem(sys.modules, "storage_backend", types.SimpleNamespace(
        _bootstrap_env_defaults=lambda: None, get_backend=lambda: be))
    monkeypatch.setitem(sys.modules, "cold_snapshot", types.SimpleNamespace(
        resolve_cold_target=lambda env: {"mode": "pinned"},
        target_line=lambda t: "[target] mode=pinned", build_cold_backend=lambda t: be))
    if store is not None:
        monkeypatch.setattr(wd, "LiveStore", lambda b, r: store)

        def _append(path, rows):
            add = b"".join(json.dumps(r).encode() + b"\n" for r in rows)
            store.objs[wd.RECORD] = store.objs.get(wd.RECORD, b"") + add

        monkeypatch.setitem(sys.modules, "_fileops",
                            types.SimpleNamespace(locked_append_jsonl_many=_append))


def _sync_stub(monkeypatch, *, honored=True):
    # The sync module itself is NOT stubbed: HONORS_DELETION_RECORD is a module-level
    # constant the import sees, so the refusal path is exercised by monkeypatching
    # that constant and the fleet verdict, and the pull-side predicates stay real.
    monkeypatch.setattr(_mod, "HONORS_DELETION_RECORD", honored)
    monkeypatch.setattr(wd, "fleet_verdict",
                        lambda: (True, "SAFE") if honored else (False, "UNSAFE: alpha unattested"))


def test_agents_apply_refuses_until_the_sync_honors_the_record(tmp_path, monkeypatch, capsys):
    agents = tmp_path / "agents"
    agents.mkdir()
    be = types.SimpleNamespace(s3=object(), bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e",
                               _roots=[(agents, "agents")])
    _stub_backends(monkeypatch, tmp_path, be)
    _sync_stub(monkeypatch, honored=False)
    assert wd.main([REL, "--reason", "t", "--apply", "--agents"]) == wd.EXIT_ENV
    assert "HONORS_DELETION_RECORD" in capsys.readouterr().err
    _sync_stub(monkeypatch, honored=True)
    monkeypatch.setattr(wd, "fleet_verdict", lambda: (False, "UNSAFE: alpha unattested"))
    assert wd.main([REL, "--reason", "t", "--apply", "--agents"]) == wd.EXIT_ENV
    assert "UNSAFE: alpha unattested" in capsys.readouterr().err


class FakeS3:
    """The two s3 calls ColdArchive makes (put_object, get_object), over a dict."""

    def __init__(self):
        self.objs = {}

    def put_object(self, Bucket, Key, Body, ContentMD5=None, **kw):
        self.objs[(Bucket, Key)] = Body
        return {"VersionId": "null"}

    def get_object(self, Bucket, Key, **kw):
        return {"Body": types.SimpleNamespace(read=lambda: self.objs[(Bucket, Key)])}


def test_agents_apply_writes_the_agents_root_record_and_deletes(tmp_path, monkeypatch):
    """End to end through main(): the row lands in the AGENTS root's deletions.jsonl
    (not the world's), keyed agents-root-relative, and both lanes are gone. The cold
    target is a dict-backed fake S3, so the archive really round-trips its bytes."""
    events = []
    agents = tmp_path / "agents"
    agents.mkdir()
    store = Store(agents, events)
    s3 = FakeS3()
    be = types.SimpleNamespace(s3=s3, bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e",
                               _roots=[(agents, "agents")])
    _stub_backends(monkeypatch, tmp_path, be, store=store)
    _sync_stub(monkeypatch, honored=True)
    store.put(REL, b"the archived bytes\n")
    assert wd.main([REL, "--reason", "t", "--goal", "g-399-12", "--apply", "--agents"]) == wd.EXIT_OK
    assert store.gone(REL)
    rows = store.read_record()
    assert len(rows) == 1 and rows[0]["path"] == REL and rows[0]["op"] == "delete"
    assert rows[0]["goal"] == "g-399-12" and rows[0]["reason"] == "t"
    keys = [k for k in s3.objs if "graveyard/agent-deletions" in k[1]]
    assert keys and s3.objs[keys[0]] == b"the archived bytes\n"  # archived under the agents root


def test_agents_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    agents = tmp_path / "agents"
    agents.mkdir()
    store = Store(agents, [])
    be = types.SimpleNamespace(s3=object(), bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e",
                               _roots=[(agents, "agents")])
    _stub_backends(monkeypatch, tmp_path, be, store=store)
    store.put(REL, b"the archived bytes\n")
    assert wd.main([REL, "--reason", "t", "--agents"]) == wd.EXIT_OK
    out = capsys.readouterr().out
    assert "dry run" in out and store.read_record() == [] and not store.gone(REL)


def test_agents_refuses_a_session_temp_path(tmp_path, monkeypatch, capsys):
    agents = tmp_path / "agents"
    agents.mkdir()
    be = types.SimpleNamespace(s3=object(), bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e",
                               _roots=[(agents, "agents")])
    _stub_backends(monkeypatch, tmp_path, be)
    assert wd.main(["alpha/session/handoff.yaml", "--reason", "t", "--agents"]) == wd.EXIT_REFUSED
    assert "session/scratch temp" in capsys.readouterr().out


def test_the_wrapper_reaches_the_module_with_agents():
    env = dict(__import__("os").environ, STORAGE_BACKEND="local")
    r = subprocess.run([BASH, str(WRAPPER), "--help"], capture_output=True, text=True, env=env,
                       timeout=120)
    assert r.returncode == 0, r.stderr
    assert "--agents" in r.stdout and "--apply" in r.stdout


# --- the goal's outcome: the scheduled pull does not restore the file ------

@pytest.fixture
def pull_env(tmp_path, monkeypatch):
    """One agents root under tmp_path, private RUNTIME_DIR, the switch ON, the
    deletion record at the agents root (the file the writer writes)."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv(SWITCH, "1")
    for k in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "MACHINE_MULTI",
              "OWNERSHIP_STALE_SECONDS", "STORAGE_BACKEND"):
        monkeypatch.delenv(k, raising=False)
    _dr._CACHE.update(key=None, rows={})
    agents = tmp_path / "agents"
    agents.mkdir()
    return types.SimpleNamespace(root=tmp_path, agents=agents, agent=agents / "alpha")


def _writer_row(rel, md5, ts="2026-10-24T00:00:00", goal="g-399-12"):
    """The row shape the writer's make_row produces, as it lands in the record."""
    return {"id": f"del-{ts.replace(':', '')}-{hashlib.sha1(rel.encode()).hexdigest()[:10]}",
            "ts": ts, "op": "delete", "path": rel, "md5": md5, "bytes": len(b"the archived bytes\n"),
            "store_version": "v1", "reason": "test", "goal": goal, "successor": None,
            "by": "t@box", "sid": "s",
            "archive": {"locator": f"mem://{rel}", "md5": md5, "bytes": len(b"the archived bytes\n")}}


def test_the_scheduled_pull_does_not_restore_a_recorded_agent_delete(pull_env):
    """THE OUTCOME. The store still holds the deleted object; the record (written by
    the writer's shape at the agents root) says the delete. The pull skips it
    (deletion_skip) and never writes it back."""
    be = _IsolatedFakeBackend([(pull_env.agents, "agents")])
    rel = "alpha/journal/x.md"
    be.s3[str(pull_env.agents / rel)] = b"the archived bytes\n"
    _record(pull_env, _writer_row(rel, _md5(b"the archived bytes\n")))
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["deletion_skip"] == 1
    assert stats["pulled"] == 0 and stats["would_pull"] == 0
    assert not (pull_env.agent / "journal" / "x.md").exists()
    assert _dr._agents_root(be) == pull_env.agents  # the record read IS the agents root


def _record(env, *rows):
    """Agents-root deletion-record rows, exactly as the writer's append lands them."""
    (env.agents / _dr.RECORD).write_text(
        "".join(r if isinstance(r, str) else json.dumps(r) + "\n" for r in rows),
        encoding="utf-8")
    _dr._CACHE.update(key=None, rows={})


def test_a_world_keyed_row_does_not_govern_an_agent_path(pull_env):
    """The key spaces stay separate: a row keyed world-relative (the world record's
    shape) must NOT skip an agents-root-relative path."""
    be = _IsolatedFakeBackend([(pull_env.agents, "agents")])
    rel = "alpha/journal/x.md"
    be.s3[str(pull_env.agents / rel)] = b"the archived bytes\n"
    _record(pull_env, {"id": "del-x", "ts": "2026-10-24T00:00:00", "op": "delete",
                       "path": "world/alpha/journal/x.md", "md5": _md5(b"the archived bytes\n")})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["deletion_skip"] == 0 and stats["pulled"] == 1
    assert (pull_env.agent / "journal" / "x.md").read_bytes() == b"the archived bytes\n"