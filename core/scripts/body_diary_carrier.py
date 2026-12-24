#!/usr/bin/env python3
"""world/-rooted carrier for worker-Body execution-diary rows ().

WHY THIS EXISTS. `execution-diary.py` appends box-locally to
`agents/<agent>/session/execution-diary.jsonl` and has NO store delivery in the
append path. That file is under the agent tree, which the own-cloud claim fence
(`owncloud_sync._owned_agents`) refuses to push from any box that does not hold
the live runner claim — and a worker Body by definition never holds it (the
reducer holds it). So a worker's diary rows are stranded on its box and never
enter the store of record, and `read_fleet_diaries` (authoritative read,
g-115-4154) is blind to them. Measured 2026-09-28 (alpha worker Body,
SID 9c5cc235): the local diary held 28 scorer_override rows in the audit window
while the authoritative alpha diary held 0, and the Layer-C audit printed clean
while the Body was over the >3 threshold and held the window's only
force-override.

THE LOCATION REUSES THE CAPTURE CARRIER'S RESOLUTION (g-306-420). Under
`agents/<agent>/` the two in-tree candidates deadlock — `session/` (singular)
is syncable but claim-fenced, `sessions/` (plural) is claim-exempt but
sync-excluded — and only `world/` is BOTH syncable and worker-writable. The
capture carrier moved there for exactly this reason and its push succeeds from
a non-claim box; this carrier does the same at `world/body-diaries/<agent>/`.
The basename `body-diaries` is deliberate: `owncloud_sync._EXCLUDE_DIRS`
walk-prunes `sessions`/`.history`/`presence` et al., so a dir named for one of
those would be silently unsyncable (the same trap init-world.sh records for
`telemetry/session-records`).

THE KEY IS PER-BODY, SO WHOLE-FILE PUSH IS SAFE. The carrier key is
`world/body-diaries/<agent>/<sid>.jsonl` — one file per Body session, and the
store copy of that key holds ONLY this Body's rows. (If the carrier shared the
agent-wide diary key, a whole-file PUT would clobber the reducer's rows; it
does not — the per-sid key is the whole reason the proven whole-file shape is
reused instead of inventing a fenced line-append.) Each append therefore
rewrites the WHOLE carrier to the store: a failed push (transport blip, absent
credentials) is repaired by the next successful append — no retry queue, no
reconciliation state. The residual is the LAST line before a Body goes quiet:
if its push failed, that line reaches the store only via the daemon's world/
sync sweep (the same self-healing backstop the capture carrier relies on).

THE KEY HAS TWO WRITERS, SO A LOST RACE IS RETRIED IN PLACE (g-115-9852). The
daemon's own sync sweep mirrors `world/` and `body-diaries` is not excluded, so
this push races the sweep for the same key. The capture carrier measured both
race shapes in the field (412 `ConflictError`, 409
`ConditionalRequestConflict`); `push` retries a lost race — and ONLY a lost
race — on a fresh fence, reusing `body_capture_carrier`'s `_lost_race` and
`_put_whole_carrier` verbatim so the two carriers cannot drift on the one bit
of logic that has already been wrong once.

VERBATIM ROWS, DEDUP BY FULL LINE. A carrier row is the agent-wide diary row
serialized EXACTLY as `execution-diary.py` writes it (the same `json.dumps`
string), so a reader that unions carrier rows with the agent-wide diary can
dedup by full line and never double-count. No envelope metadata inside the row:
adding a `carried_at` or `source_body` would change the bytes and break the
dedup the consumer relies on. Attribution is already carried inside the row by
`execution-diary.py`'s `body_sid` (a worker Body's entry names its session).

BEST-EFFORT BY CONTRACT. Every public function here swallows its own failures
and returns a falsy/neutral value. It sits on the `execution-diary append` hot
path and a carrier problem must never fail the diary write that produced it —
the local diary IS the durable record; this is a delivery accelerator in front
of it.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _bcc():
    """body_capture_carrier — the owner of the conflict-classification,
    re-fenced-PUT and once-per-process-report machinery. Loaded lazily and
    cached (its own `_bm()` shape) so this module can be imported by the diary
    append path without pulling the capture stack at import time, and reused
    rather than re-declared: the two carriers must not drift on the one logic
    that has already been wrong once (g-115-9852).
    """
    cached = sys.modules.get("body_capture_carrier")
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        "body_capture_carrier", SCRIPT_DIR / "body_capture_carrier.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["body_capture_carrier"] = mod
    spec.loader.exec_module(mod)
    return mod


# Deliberate basename (see module docstring): not a sync-excluded name.
_BODY_DIARIES_DIRNAME = "body-diaries"

# : the carrier's whole-file push is COALESCED. Measured churn: one
# Body session key wrote 718 versions and 549 MB in 24 h for 171 KB of net
# growth — one whole-object PUT per appended row, each from a short-lived
# process. A coalescing timer cannot live inside the push call (one process per
# PUT), so the cadence is a MARKER FILE: the push runs at most once per
# _COALESCE_INTERVAL_S, decided by the marker's mtime, and every append inside
# the window leaves its row in the local carrier only. The daemon's world/ sync
# sweep (OWNCLOUD_SYNC_INTERVAL, default 120 s) is the backstop for a Body that
# goes quiet: it mirrors the local carrier on its own cadence, so the residual —
# the LAST row before a Body goes quiet — reaches the store via the sweep or the
# close-time full merge, the SAME residual the whole-file shape already had.
# The repair contract survives: a FAILED push does not write the marker, so the
# next append past the window retries it (repair-by-next-append, now
# repair-by-next-cadence-eligible-append).
_COALESCE_INTERVAL_S = 900.0
_COALESCE_INTERVAL_ENV = "MIND_DIARY_CARRIER_COALESCE_S"


def _coalesce_interval_s() -> float:
    """The push cadence, env-overridable (tests use a small value). Fail-open:
    an unreadable value falls back to the default rather than raising on the
    diary append hot path."""
    try:
        v = float(os.environ.get(_COALESCE_INTERVAL_ENV, "") or "")
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    return _COALESCE_INTERVAL_S


def _push_marker_path(agent_name: str, sid: str, agent_dir=None) -> Path | None:
    """`agents/<agent>/session/.diary-carrier-<sid>.pushed` — the per-Body push
    marker, OUTSIDE `world/` so the daemon sweep never mirrors it (the marker is
    box-local state, not store data). `agent_dir` is injectable for hermetic
    tests; the default is the lazy `_paths` AGENT_DIR, which honours the
    MIND_AGENT_DIR test override. Returns None when the agent dir cannot be
    resolved (fail-open: the caller then pushes unconditionally, the old shape).
    """
    if not agent_name or not sid:
        return None
    try:
        if agent_dir is None:
            from _paths import AGENT_DIR
            agent_dir = AGENT_DIR
        return Path(agent_dir) / "session" / f".diary-carrier-{sid}.pushed"
    except Exception:  # noqa: BLE001 — resolution must never fail a diary append
        return None


def _world_carrier_dir(agent_name: str, world_dir=None) -> Path:
    """`world/body-diaries/<agent>` — the ONE resolver both sides call.

    `world_dir` is injectable and defaults to the lazy `_paths` lookup (the
    capture carrier's own shape). The parameter is a correctness fence, not a
    test convenience: without it a hermetic test would write into the live
    `world/` (the guard-955 production-key collision class). Callers that own a
    resolved world path pass it. The lazy re-import re-reads the `_paths`
    module attribute at call time, which is what lets a test monkeypatch
    `_paths.WORLD_DIR` to a tmp root.
    """
    if world_dir is None:
        from _paths import WORLD_DIR
        world_dir = WORLD_DIR
    return Path(world_dir) / _BODY_DIARIES_DIRNAME / agent_name


def carrier_dir(agent_name: str, world_dir=None) -> Path:
    """The per-agent carrier dir, derived from the agent NAME (not path)."""
    return _world_carrier_dir(agent_name, world_dir)


def carrier_path(agent_name: str, sid: str, world_dir=None) -> Path:
    """`world/body-diaries/<agent>/<sid>.jsonl` — one file per Body session."""
    return _world_carrier_dir(agent_name, world_dir) / f"{sid}.jsonl"


def record_local(agent_name: str, sid: str, line: str,
                 world_dir=None) -> Path | None:
    """Append one VERBATIM row to this Body's local carrier. Returns the
    carrier path when a line was written, else None.

    `line` is the agent-wide diary row already serialized by
    `execution-diary.py` (the exact string appended to the local diary), so
    the carrier row is byte-identical to the row a reader dedups against.
    Caller-gated: the caller decides this is a worker Body and that the row is
    worth carrying.
    """
    if not agent_name or not sid or not line:
        return None
    try:
        path = carrier_path(agent_name, sid, world_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return path
    except (OSError, TypeError, ValueError):
        # TypeError/ValueError: a non-str/serialisable line. Dropping the
        # carrier line is correct — the diary write already succeeded and is
        # the durable record.
        return None


def push(path) -> bool:
    """Push the WHOLE carrier to the authoritative store. Never raises.

    Reuses `body_capture_carrier`'s `push` verbatim (same shape, same key
    semantics: Body-owned object, whole-file rewrite, re-fenced lost-race
    retry, once-per-process failure report). See that docstring for why each
    property is load-bearing; the two carriers deliberately share the
    transport so they cannot drift.
    """
    if path is None:
        return False
    return _bcc().push(path)


def push_gated(agent_name: str, sid: str, path, world_dir=None,
               agent_dir=None) -> bool:
    """Coalesced push (): push at most once per cadence window.

    Returns True when a store push ran (and succeeded, or was attempted), False
    when the window is still open (row stays in the local carrier; the daemon
    sweep backstops delivery). Never raises.

    The marker is the cadence state: its mtime is the last successful push. A
    FAILED push does NOT write the marker, so the next append past the window
    retries it — the repair-by-next-append contract, now repair-by-next-
    cadence-eligible-append. An unresolvable marker path (fail-open) pushes
    unconditionally, the pre-coalescing shape.
    """
    if path is None:
        return False
    marker = _push_marker_path(agent_name, sid, agent_dir)
    if marker is not None:
        try:
            if marker.is_file():
                age = time.time() - marker.stat().st_mtime
                if age < _coalesce_interval_s():
                    return False  # window still open: local carrier + sweep backstop
        except OSError:
            pass  # unreadable marker: push, the old shape
    ok = push(path)
    if ok and marker is not None:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass  # a marker write failure never fails the push that already ran
    return ok


def append_row(agent_name: str, sid: str, line: str, world_dir=None,
               agent_dir=None) -> bool:
    """Deliver ONE row: write it to the local carrier, then push the carrier to
    the authoritative store (COALESCED, g-374-2541). Never raises. Returns True
    when a store push ran without raising (an attempt, not a delivery); False
    when the coalescing window is open (the row is in the local carrier and the
    daemon sweep backstops it) or the write failed.

    This is the one-line call `execution-diary.py` makes from its worker append
    path. The local write happens first (it is the durable record and the base
    for the mirror); a failed local write skips the push rather than pushing a
    stale carrier.
    """
    path = record_local(agent_name, sid, line, world_dir)
    if path is None:
        return False
    return push_gated(agent_name, sid, path, world_dir, agent_dir=agent_dir)


def _valid_lines(raw: bytes) -> list[str]:
    """The stripped lines of `raw` that parse as JSON. A torn or partial line is
    skipped so it cannot strand the rest of the file."""
    out: list[str] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        out.append(line)
    return out


def read_carrier_lines(agent_name: str, world_dir=None, backend=None) -> list[str]:
    """All of an agent's worker-Body carrier rows, authoritative-first per file.

    Returns a flat list of VERBATIM diary rows (one string each) across every
    `<sid>.jsonl` under `world/body-diaries/<agent>/`. This is the READ side
    `_fleet_diary.read_fleet_diaries` unions into the agent-wide diary so every
    content consumer (scorer-override-audit, skill-discovery) sees
    worker-Body rows.

    The name listing is a UNION of the local dir and the store listing (the
    capture carrier's `_iter_carrier_names` shape): on the reducer's own box
    the local dir is authoritative-ish, but a REMOTE Body's carrier exists ONLY
    in the store, and that is the case this module is built for.

    Authoritative-first per file (`body-merge._read_staged_bytes`): a stale
    local mirror must never shadow the store copy. A file the store hides AND
    has no local copy for is skipped (not an error) — one unread carrier must
    not strand every other Body's rows. A malformed line is skipped rather than
    failing the file (a torn append must not hide the rest).

    Never raises. `backend` is injectable for hermetic tests; the default is
    the live storage backend (LocalBackend under a pinned `STORAGE_BACKEND=
    local`, so the read is a plain read of the local tree).
    """
    out: list[str] = []
    if not agent_name:
        return out
    cdir = carrier_dir(agent_name, world_dir)
    names: set = set()
    try:
        if cdir.is_dir():
            names.update(p.name for p in cdir.iterdir()
                         if p.is_file() and p.name.endswith(".jsonl"))
    except OSError:
        pass
    if backend is not None:
        try:
            names.update(n for n in backend.list_dir(cdir)
                         if isinstance(n, str) and n.endswith(".jsonl"))
        except Exception:  # noqa: BLE001 — store listing is additive, never fatal
            pass
    if not names:
        return out
    try:
        bmg = _bcc()._body_merge()
    except Exception:  # noqa: BLE001 — no staged-bytes helper: local reads only
        bmg = None
    for name in sorted(names):
        p = cdir / name
        raw = None
        if bmg is not None:
            try:
                raw, transient = bmg._read_staged_bytes(backend, p)
                if transient:
                    continue
            except Exception:  # noqa: BLE001 — degrade to the local copy
                raw = None
        if raw is None:
            try:
                if p.is_file():
                    raw = p.read_bytes()
            except OSError:
                continue
        if raw is None:
            continue
        out.extend(_valid_lines(raw))
    return out


def read_body_lines(agent_name: str, sid: str, world_dir=None,
                    backend: object = "unset") -> tuple[list[str], str]:
    """ONE Body's carrier rows, with where they were read from ().

    Returns `(rows, provenance)`. Provenance is `authoritative` (read from the
    store of record), `absent` (the store has no such object), `local-mirror`
    (the store did not answer, so these are this box's bytes) or `error`.
    Read a MISS under the last two as unmeasured, never as the store saying
    "no rows". Never raises. A `sid` that is not a plain file name is refused.
    """
    if not agent_name or not sid or "/" in sid or "\\" in sid or sid.startswith("."):
        return [], "error"
    try:
        path = carrier_path(agent_name, sid, world_dir).resolve()
    except (ImportError, OSError, TypeError, ValueError):
        return [], "error"
    if backend == "unset":
        try:
            from storage_backend import get_backend

            backend = get_backend()
        except Exception:  # noqa: BLE001 — degrade to the local copy
            backend = None
    if backend is not None:
        try:
            return _valid_lines(backend.read_authoritative_bytes(path)), "authoritative"
        except FileNotFoundError:
            return [], "absent"
        except Exception:  # noqa: BLE001 — store did not answer: local copy
            pass
    try:
        return _valid_lines(path.read_bytes()), "local-mirror"
    except OSError:
        return [], "error"
