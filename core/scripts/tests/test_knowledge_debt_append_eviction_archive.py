""" (the cap-eviction half) — a knowledge_debt row popped at the cap is archived first.

THE DEFECT. knowledge_debt is capped (array_limits.knowledge_debt in
core/config/memory-pipeline.yaml), and an append over the cap popped the OLDEST row
with no copy anywhere. The capture lanes already archive their append victims
(test_capture_append_eviction_archive.py, g-115-9852); a debt row is the same loss
shape: the row is the only record that a tree node is owed an update, and nothing
re-derives it once it is gone.

WHAT THIS PINS, on both working memories:
  * a Body WM archives BESIDE the WM, exactly as the capture lanes do;
  * the AGENT-WIDE WM archives under agents/<agent>/sessions/ and never beside the
    WM. A file beside the agent-wide WM is swept and rewritten by the own-cloud sync,
    which is why the capture archive stays off that WM; sessions/ is machine-local and
    never rewritten, so a plain local append is safe there. The reducer, the main
    writer of debt rows, appends to the agent-wide WM WITH a session id and no forked
    WM, so that case is pinned separately and must not fabricate a session dir;
  * a failed archive KEEPS the victim, bounded by EVICTION_ARCHIVE_CEILING x the cap,
    and past the bound the pop is reported unarchived (evicted_archived == 0, never
    null: null means no archive applies);
  * every other slot is untouched: evicted_archived stays null and nothing is written.

TWIN-COPY TRAP (guard-742/547): wm-append.sh is daemon-only, so the daemon copy in
mind_api/src/endpoints/wm_write.py is the LIVE path and is tested end to end here; the
wm.py twin is tested directly, and one test runs the same scenario through both and
compares the archived rows.
"""
from __future__ import annotations

import datetime
import io
import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
for _p in (str(CORE_SCRIPTS), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import wm  # noqa: E402
from _bash_script import run_bash_text  # noqa: E402

ARCHIVE = "capture-evictions-archive.jsonl"
REASON = "append_array_limit"
SID = "5a5a5a5a-5034-4c02-8a00-000000000001"
SLOT = "knowledge_debt"
OTHER = "micro_hypotheses"  # a real capped lane that is neither a capture lane nor knowledge_debt


def _rows(path: Path) -> list:
    if not path.is_file():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _debt(n: int) -> dict:
    """A debt row of form C (node_key null + reason): valid without a tree to resolve against."""
    return {"node_key": None, "reason": f"debt row {n}",
            "_item_ts": f"2026-09-14T01:{n // 60:02d}:{n % 60:02d}"}


def _hyp(n: int) -> dict:
    return {"claim": f"hypothesis {n}", "_item_ts": f"2026-09-14T01:{n // 60:02d}:{n % 60:02d}"}


def _real_cap(slot: str) -> int:
    cap = wm.get_pruning_config(wm.read_config()).get("array_limits", {}).get(slot)
    assert isinstance(cap, int) and cap >= 2, f"{slot} has no usable cap: {cap!r}"
    return cap


BODY_AND_AGENT_WIDE = [pytest.param(True, id="body-wm"), pytest.param(False, id="agent-wide-wm")]


# ─────────────────────────── CLI twin, end to end (cmd_append) ───────────────────────────

class _WM:
    """Redirect the CLI WM through BODY_WM_PATH (guard-862: patching wm.WM_PATH is a no-op
    for I/O and would target the live WM). body_shaped=True gives agents/alpha/sessions/<SID>/,
    False gives the agent-wide agents/alpha/session/."""

    def __init__(self, body_shaped: bool):
        self.body_shaped = body_shaped

    def __enter__(self):
        self._orig = os.environ.get("BODY_WM_PATH")
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        agent = self.root / "agents" / "alpha"
        d = agent / "sessions" / SID if self.body_shaped else agent / "session"
        d.mkdir(parents=True)
        self.path = d / "working-memory.yaml"
        os.environ["BODY_WM_PATH"] = str(self.path)
        wm.cmd_init(SimpleNamespace())
        return self

    @property
    def sink(self) -> Path:
        """Where the archive MUST be: beside a Body WM, in sessions/ for the agent-wide WM."""
        agent = self.root / "agents" / "alpha"
        return (self.path.parent if self.body_shaped else agent / "sessions") / ARCHIVE

    def archive_files(self) -> list:
        return sorted(p.relative_to(self.root).as_posix()
                      for p in self.root.rglob(ARCHIVE) if p.is_file())

    def seed(self, slot: str, items: list) -> None:
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        data.setdefault("slots", {})[slot] = items
        self.path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    def lane(self, slot: str) -> list:
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        return (data.get("slots") or {}).get(slot) or []

    def __exit__(self, *exc):
        if self._orig is None:
            os.environ.pop("BODY_WM_PATH", None)
        else:
            os.environ["BODY_WM_PATH"] = self._orig
        self._tmp.cleanup()
        return False


def _cli_append(slot: str, item: dict, capsys) -> dict:
    """The evicted-report line the CLI prints to stderr, or {} when it printed none (it
    prints only when something was evicted or deferred)."""
    saved = sys.stdin
    sys.stdin = io.StringIO(json.dumps(item))
    try:
        capsys.readouterr()
        wm.cmd_append(SimpleNamespace(slot=slot))
    finally:
        sys.stdin = saved
    err = capsys.readouterr().err
    for line in err.splitlines():
        if line.startswith("{") and '"evicted"' in line:
            return json.loads(line)
    return {}


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_cli_append_archives_the_oldest_debt_row_before_removing_it(body, capsys):
    cap = _real_cap(SLOT)
    with _WM(body) as w:
        w.seed(SLOT, [_debt(i) for i in range(cap)])
        out = _cli_append(SLOT, _debt(900), capsys)
        rows = _rows(w.sink)
        assert out.get("evicted") == 1 and out.get("evicted_archived") == 1, out
        assert out.get("eviction_deferred") == 0, out
        assert len(w.lane(SLOT)) == cap
        assert [r["entry"] for r in rows] == [_debt(0)], (
            "the row must carry the whole ENTRY, not a note that one existed")
        assert rows[0]["slot"] == SLOT and rows[0]["eviction_reason"] == REASON
        assert rows[0]["summary"] == "debt row 0" and rows[0]["archived_at"]
        assert w.archive_files() == [w.sink.relative_to(w.root).as_posix()], (
            f"the archive must sit in exactly one place: {w.archive_files()}")
        assert "debt row 0" not in [e["reason"] for e in w.lane(SLOT)], "the victim left the lane"


def test_cli_agent_wide_archive_is_in_sessions_and_not_beside_the_wm(capsys):
    """The placement is the point: beside the agent-wide WM the own-cloud sync can rewrite it."""
    cap = _real_cap(SLOT)
    with _WM(body_shaped=False) as w:
        w.seed(SLOT, [_debt(i) for i in range(cap)])
        _cli_append(SLOT, _debt(900), capsys)
        assert not (w.path.parent / ARCHIVE).exists()
        assert (w.root / "agents" / "alpha" / "sessions" / ARCHIVE).is_file()


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_cli_failed_archive_keeps_the_debt_row_over_cap(body, capsys):
    cap = _real_cap(SLOT)
    with _WM(body) as w:
        w.seed(SLOT, [_debt(i) for i in range(cap)])
        w.sink.mkdir(parents=True)  # a DIRECTORY where the file belongs: the append must fail
        out = _cli_append(SLOT, _debt(900), capsys)
        assert out.get("evicted") == 0 and out.get("eviction_deferred") == 1, out
        assert out.get("eviction_deferred_reason") == "archive_failed", out
        assert len(w.lane(SLOT)) == cap + 1, "an unarchivable victim must be KEPT"
        assert "debt row 0" in [e["reason"] for e in w.lane(SLOT)]


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_cli_ceiling_bounds_debt_growth_when_the_archive_keeps_failing(body, capsys):
    cap = _real_cap(SLOT)
    ceiling = cap * wm.EVICTION_ARCHIVE_CEILING
    with _WM(body) as w:
        w.seed(SLOT, [_debt(i) for i in range(ceiling)])
        w.sink.mkdir(parents=True)
        out = _cli_append(SLOT, _debt(900), capsys)
        assert len(w.lane(SLOT)) == ceiling, "keep-on-failure must stop at the ceiling"
        assert out.get("evicted") == 1 and out.get("evicted_archived") == 0, out
        assert out.get("eviction_deferred") == ceiling - cap, out


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_cli_under_cap_append_attempts_no_archive(body, capsys):
    cap = _real_cap(SLOT)
    with _WM(body) as w:
        w.seed(SLOT, [_debt(i) for i in range(cap - 1)])
        out = _cli_append(SLOT, _debt(900), capsys)
        assert out == {}, f"nothing was evicted or deferred, so nothing is reported: {out}"
        assert len(w.lane(SLOT)) == cap
        assert w.archive_files() == []


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_cli_other_capped_slot_is_not_archived(body, capsys):
    """Negative control: the branch is knowledge_debt's alone. A slot that is neither a capture
    lane nor knowledge_debt evicts exactly as before, reports null (no archive applies), and
    writes no archive anywhere."""
    cap = _real_cap(OTHER)
    with _WM(body) as w:
        w.seed(OTHER, [_hyp(i) for i in range(cap)])
        out = _cli_append(OTHER, _hyp(900), capsys)
        assert out.get("evicted") == 1, out
        assert out.get("evicted_archived") is None, out
        assert w.archive_files() == []


# ─────────────────────────── DAEMON (the LIVE path), end to end ───────────────────────────

SEEDED_CAP = 5
PRUNING = {"working_memory_pruning": {
    "stale_threshold_minutes": 30, "evict_threshold_minutes": 120,
    "array_limits": {SLOT: SEEDED_CAP, OTHER: SEEDED_CAP}, "item_stale_minutes": {},
    "protected_slots": ["known_blockers", "knowledge_debt"]}}


def _post_append(port: int, slot: str, item: dict, sid: str | None) -> dict:
    url = f"http://127.0.0.1:{port}/v1/wm/append?" + urllib.parse.urlencode({"slot": slot})
    req = urllib.request.Request(url, data=json.dumps(item).encode("utf-8"), method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    if sid:
        req.add_header("X-Mind-Sid", sid)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _daemon_append(seed: list, item: dict, *, slot: str = SLOT, body: bool = True,
                   send_sid: bool | None = None, sabotage: bool = False):
    """Fresh in-process daemon over a fresh tmp world (rb-659): seed one lane, append once,
    return (response, lane after, archived rows at the expected sink, every archive file
    under agents/, every directory directly under agents/alpha/sessions/).

    body=True forks a Body WM under sessions/<SID>/ and sends the sid header; body=False uses
    the agent-wide WM, and send_sid (default: no header) says whether the request still
    carries a session id, as the reducer's does."""
    from _daemon_fixture import DaemonFixture

    send_sid = body if send_sid is None else send_sid
    with tempfile.TemporaryDirectory() as tmpd:
        world = Path(tmpd) / "world"
        world.mkdir()
        with DaemonFixture(world, agent="alpha") as df:
            cfg = df.project_root / "core" / "config"
            cfg.mkdir(parents=True, exist_ok=True)
            (cfg / "memory-pipeline.yaml").write_text(yaml.safe_dump(PRUNING), encoding="utf-8")
            agent_dir = df.project_root / "agents" / "alpha"
            wm_file = (agent_dir / "sessions" / SID if body else agent_dir / "session") / "working-memory.yaml"
            wm_file.parent.mkdir(parents=True, exist_ok=True)
            now = datetime.datetime.now().isoformat()
            wm_file.write_text(yaml.safe_dump({
                "session_start": now, "slots": {slot: seed},
                "slot_meta": {slot: {"updated_at": now, "accessed_at": now, "update_count": 1}},
            }), encoding="utf-8")
            sink = (agent_dir / "sessions" / SID if body else agent_dir / "sessions") / ARCHIVE
            if sabotage:
                sink.mkdir(parents=True)
            resp = _post_append(df.port, slot, item, SID if send_sid else None)
            lane = (yaml.safe_load(wm_file.read_text(encoding="utf-8"))["slots"] or {}).get(slot) or []
            rows = _rows(sink)
            files = sorted(p.relative_to(df.project_root).as_posix()
                           for p in (df.project_root / "agents").rglob(ARCHIVE) if p.is_file())
            session_dirs = sorted(p.name for p in (agent_dir / "sessions").glob("*") if p.is_dir()) \
                if (agent_dir / "sessions").is_dir() else []
            return resp, lane, rows, files, session_dirs


def test_daemon_body_append_archives_the_debt_row_beside_the_wm():
    resp, lane, rows, files, _ = _daemon_append([_debt(i) for i in range(SEEDED_CAP)], _debt(900))
    assert resp["evicted"] == 1 and resp["evicted_archived"] == 1, resp
    assert resp["eviction_deferred"] == 0, resp
    assert len(lane) == SEEDED_CAP
    assert [r["entry"] for r in rows] == [_debt(0)], rows
    assert rows[0]["slot"] == SLOT and rows[0]["eviction_reason"] == REASON
    assert rows[0]["summary"] == "debt row 0"
    assert files == [f"agents/alpha/sessions/{SID}/{ARCHIVE}"], (
        f"the archive must sit beside the Body WM and nowhere else: {files}")


def test_daemon_agent_wide_append_archives_under_sessions_and_not_beside_the_wm():
    resp, lane, rows, files, _ = _daemon_append([_debt(i) for i in range(SEEDED_CAP)], _debt(900),
                                                body=False)
    assert resp["evicted"] == 1 and resp["evicted_archived"] == 1, resp
    assert resp["eviction_deferred"] == 0, resp
    assert [r["entry"] for r in rows] == [_debt(0)], rows
    assert files == [f"agents/alpha/sessions/{ARCHIVE}"], (
        f"the agent-wide archive belongs in sessions/, never beside the WM: {files}")


def test_daemon_reducer_session_with_no_forked_wm_archives_under_sessions_and_makes_no_session_dir():
    """The reducer is the main writer of debt rows. Its request carries a session id, yet it has
    no forked WM, so the append lands on the agent-wide WM. The sink must follow the WM that was
    actually written, and the session id must not conjure a sessions/<sid>/ directory that the
    reaper and the merge would then treat as a Body."""
    resp, lane, rows, files, session_dirs = _daemon_append(
        [_debt(i) for i in range(SEEDED_CAP)], _debt(900), body=False, send_sid=True)
    assert resp["evicted"] == 1 and resp["evicted_archived"] == 1, resp
    assert files == [f"agents/alpha/sessions/{ARCHIVE}"], files
    assert [r["entry"] for r in rows] == [_debt(0)], rows
    assert session_dirs == [], f"no session dir may be created for a non-Body session: {session_dirs}"


def test_daemon_bare_string_debt_row_is_archived_with_its_text():
    """Old rows can be bare strings; they sort first and must be archived like any other."""
    seed = ["a bare debt string"] + [_debt(i) for i in range(1, SEEDED_CAP)]
    resp, lane, rows, _, _ = _daemon_append(seed, _debt(900), body=False)
    assert resp["evicted"] == 1 and resp["evicted_archived"] == 1, resp
    assert [r["entry"] for r in rows] == ["a bare debt string"], rows
    assert rows[0]["summary"] == "a bare debt string"


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_daemon_failed_archive_keeps_the_debt_row_and_says_so(body):
    resp, lane, rows, _, _ = _daemon_append([_debt(i) for i in range(SEEDED_CAP)], _debt(900),
                                            body=body, sabotage=True)
    assert rows == []
    assert resp["evicted"] == 0 and resp["eviction_deferred"] == 1, resp
    assert resp["eviction_deferred_reason"] == "archive_failed", resp
    assert resp["evicted_archived"] == 0, (
        "an archive that APPLIED and failed reports 0, which is a different fact "
        f"from null (no archive applies): {resp}")
    assert len(lane) == SEEDED_CAP + 1, "a victim that cannot be archived must be KEPT"
    assert "debt row 0" in [e["reason"] for e in lane]


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_daemon_ceiling_bounds_debt_growth_and_reports_the_unarchived_drop(body):
    ceiling = SEEDED_CAP * 2
    resp, lane, rows, _, _ = _daemon_append([_debt(i) for i in range(ceiling)], _debt(900),
                                            body=body, sabotage=True)
    assert len(lane) == ceiling, f"keep-on-failure must stop at the ceiling, got {len(lane)}"
    assert resp["evicted"] == 1 and resp["evicted_archived"] == 0, resp
    assert resp["eviction_deferred"] == ceiling - SEEDED_CAP, resp


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_daemon_under_cap_append_attempts_no_archive(body):
    resp, lane, rows, files, _ = _daemon_append([_debt(i) for i in range(SEEDED_CAP - 1)], _debt(900),
                                                body=body)
    assert resp["evicted"] == 0 and resp["evicted_archived"] is None, resp
    assert resp["eviction_deferred"] == 0 and files == [], (resp, files)


@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_daemon_other_capped_slot_is_not_archived(body):
    """Negative control: the branch is knowledge_debt's alone."""
    resp, lane, rows, files, _ = _daemon_append([_hyp(i) for i in range(SEEDED_CAP)], _hyp(900),
                                                slot=OTHER, body=body)
    assert resp["evicted"] == 1 and resp["evicted_archived"] is None, resp
    assert resp["eviction_deferred"] == 0, resp
    assert files == [], f"no archive may be written for a slot outside the archived set: {files}"


# ─────────────────────────── the twins write the same row ───────────────────────────

@pytest.mark.parametrize("body", BODY_AND_AGENT_WIDE)
def test_twins_archive_the_same_row_for_the_same_victim(body, capsys):
    """The daemon is the live path and the CLI is its parity twin; a row that differs between
    them is drift the end-to-end tests above would each pass on their own."""
    cap = _real_cap(SLOT)
    with _WM(body) as w:
        w.seed(SLOT, [_debt(i) for i in range(cap)])
        _cli_append(SLOT, _debt(900), capsys)
        cli_rows = _rows(w.sink)
    _, _, daemon_rows, _, _ = _daemon_append([_debt(i) for i in range(SEEDED_CAP)], _debt(900),
                                             body=body)
    keys = ("slot", "eviction_reason", "summary", "entry")
    assert len(cli_rows) == len(daemon_rows) == 1, (cli_rows, daemon_rows)
    assert {k: cli_rows[0][k] for k in keys} == {k: daemon_rows[0][k] for k in keys}


# ─────────────────────────── the wrapper's notice ───────────────────────────

def _emit_notice(slot: str, resp: dict):
    """Run wm-append.sh's _emit_notice the way the wrapper does: under set -euo pipefail, with
    SLOT and RESP set (RESP is the daemon's response body)."""
    src = (CORE_SCRIPTS / "wm-append.sh").read_text(encoding="utf-8")
    start = src.index("_emit_notice() {")
    end = src.index("\n}\n", start) + 3
    code = ("set -euo pipefail\n" + src[start:end]
            + 'SLOT="$1"; RESP="$2"\n_emit_notice\necho NOTICE-RETURNED\n')
    # From a file: the function alone is about 11 KB, over the 8,186 characters a Windows
    # bash -c argument can carry ().
    return run_bash_text(code, slot, json.dumps(resp), capture_output=True, text=True, timeout=60)


def _resp(slot: str, evicted, archived, deferred) -> dict:
    return {"ok": True, "slot": slot, "evicted": evicted, "evicted_archived": archived,
            "eviction_deferred": deferred, "placement": "slots", "carrier_pushed": None}


KD_ARCHIVED = ("[wm-append] archived: 1 of the 1 evicted knowledge_debt rows copied to "
               "capture-evictions-archive.jsonl before removal")
KD_WHERE = "under the agent's sessions/ directory on the agent-wide WM"
CAPTURE_ARCHIVED = ("[wm-append] archived: 1 of the 1 evicted copied to "
                    "capture-evictions-archive.jsonl beside this Body's working-memory.yaml")
UNARCHIVED = "[wm-append] UNARCHIVED: 1 of the 1 evicted"
FAILED = "[wm-append] ARCHIVE WRITE FAILED: 5 entries"


@pytest.mark.parametrize("slot, resp, present, absent", [
    # An archived debt row: the line names the debt rows and BOTH locations, and gives none of
    # the capture advice (beside the Body WM, deliver with load_bearing) that does not apply.
    ("knowledge_debt", _resp("knowledge_debt", 1, 1, 0), [KD_ARCHIVED, KD_WHERE],
     [CAPTURE_ARCHIVED, "RECORD, not a delivery", "load_bearing", UNARCHIVED, FAILED]),
    # Control: the same response on a capture lane keeps the capture line, unchanged.
    ("spark_capture", _resp("spark_capture", 1, 1, 0), [CAPTURE_ARCHIVED],
     ["knowledge_debt rows", KD_WHERE, UNARCHIVED, FAILED]),
    # Ceiling reached with a broken sink: the drop and the deferral are both loud.
    ("knowledge_debt", _resp("knowledge_debt", 1, 0, 5), [UNARCHIVED, FAILED],
     ["[wm-append] archived:"]),
    # A daemon not yet recycled onto this change reports null for a debt row: the wrapper
    # must not claim an archive it was not told about.
    ("knowledge_debt", _resp("knowledge_debt", 1, None, 0), ["is at its cap"],
     ["[wm-append] archived:", UNARCHIVED, FAILED]),
])
def test_wrapper_reports_where_a_debt_row_was_archived(slot, resp, present, absent):
    """A producer nobody displays is not shipped ()."""
    r = _emit_notice(slot, resp)
    assert r.returncode == 0 and "NOTICE-RETURNED" in r.stdout, r.stderr
    for text in present:
        assert text in r.stderr, (text, r.stderr)
    for text in absent:
        assert text not in r.stderr, (text, r.stderr)
