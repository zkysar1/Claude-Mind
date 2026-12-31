"""Skill-ledger carrier (): route skill-invocation telemetry written by
sessions on OTHER machines to the agent's home machine's store copy.

THE DEFECT. The two hook writers (user-prompt-skill-record.sh,
context-reads-skill-gate.sh) bare-append one row per skill fire to
`agents/<agent>/skill-invocations.jsonl`. Off the home machine that append is
SILENTLY LOCAL: the agent tree is claim-fenced (NoClaimError, guard-1579), so
the row never reaches the store through the normal route. Its only path home
today is git (merge=union + the registered merge handler) — and the owner's
2026-12-19 directive is to stop letting git carry agent files. Measured 2026-12-19
from git HEAD on the reducer box: up to 144 of alpha's 819 rows since 2026-12-05 came from
sessions other than its main loop, read from a box whose store copy never saw them.

THE ROUTE. Reuse the body-diary/body-capture carrier pattern (g-306-555,
g-306-420): a per-writer shard under `world/` — the ONE location both syncable
and worker-writable — that the daemon's periodic sweep mirrors to the store,
then a home-machine fold that merges the shards into the agent-wide ledger
exactly once. No new channel; the transport is `body_capture_carrier.push`
verbatim (whole-file PUT, re-fenced lost-race retry, once-per-process failure
report, never raises) so the two carriers cannot drift.

SHARD KEYING IS PER-(AGENT, SID, BOX), NOT PER-SID. The diary carrier can key
per-Body sid because a Body is single-owner. A skill session is NOT: the same
sid can fire on two boxes (session resume after a box failure, or two sessions
sharing an id), and a whole-file PUT of `[r1]` then `[r2]` is last-writer-wins
— one row silently lost, and dedup cannot recover a lost row. Keying the shard
by the writing MACHINE makes each writer own its own object, so whole-file PUT
is safe by construction. The box id is `MACHINE_ID` (the framework's own
per-box identifier, _session_telemetry.machine_id's first source) or
`socket.gethostname()`, sanitized for a path segment.

VERBATIM ROWS, DEDUP BY FULL LINE. A shard row is the agent-wide row serialized
EXACTLY as the hook writes it, so a reader (or the fold) that unions shard rows
with the agent-wide file can dedup by full line and never double-count. No
envelope metadata inside the row — adding a `carried_at` would change the bytes
and break the dedup the consumer relies on. Attribution is already in the row
(`agent`, `sid`).

BEST-EFFORT BY CONTRACT. Every public function swallows its own failures and
returns a falsy/neutral value. The hook stays IRREDUCIBLY LOCAL (g-306-118-e /
g-115-4675): the hook path does `record_local` only — a bare local append,
~0.09 ms, no remote hop. Delivery is the daemon's world/ sweep (skill-ledgers
is NOT in _EXCLUDE_DIRS, so the sweep mirrors it) plus any explicit `push`/
`fold` call. A carrier problem must never fail the skill fire that produced it.

WORKER RAIL IS UNCHANGED. g-306-125's rail (skip the agent-wide append when the
bound Body is a worker) stays exactly where it is. The carrier serves the
rail-PASSING sessions on other machines — the 144-row case this goal names.
Suppressing worker rows at the hook is a shipped product decision; moving it to
the fold would change what the agent-wide ledger means and is out of this goal's
scope (implementation-discipline).
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _bcc():
    """body_capture_carrier — the owner of the conflict-classification,
    re-fenced-PUT and once-per-process-report machinery. Loaded lazily and
    cached (the body_diary_carrier `_bcc()` shape) so this module can be
    imported by the hook append path without pulling the capture stack at
    import time, and reused rather than re-declared: the carriers must not
    drift on the one logic that has already been wrong once (g-115-9852).
    """
    cached = sys.modules.get("body_capture_carrier")
    if cached is not None:
        return cached
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "body_capture_carrier", SCRIPT_DIR / "body_capture_carrier.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["body_capture_carrier"] = mod
    spec.loader.exec_module(mod)
    return mod


# Deliberate basename (see module docstring): not a sync-excluded name, so the
# daemon's periodic world/ sweep mirrors it to the store.
_LEDGERS_DIRNAME = "skill-ledgers"
_SAFE_SEGMENT = re.compile(r"[^A-Za-z0-9._-]")


def machine_id() -> str:
    """This box's stable identifier, sanitized for a path segment.

    `MACHINE_ID` first (the framework's per-box id — _session_telemetry's own
    first source, set per-box in .env.local and required DISTINCT by the
    transplant guard), then the hostname. Empty/unknown degrades to "unknown"
    so a shard still gets a key rather than collapsing onto another box's.
    """
    mid = (os.environ.get("MACHINE_ID", "").strip()
           or socket.gethostname().strip() or "unknown")
    return _SAFE_SEGMENT.sub("-", mid)[:64] or "unknown"


def _world_ledger_dir(agent_name: str, world_dir=None) -> Path:
    """`world/skill-ledgers/<agent>` — the ONE resolver both sides call.

    `world_dir` is injectable and defaults to the lazy `_paths` lookup (the
    diary carrier's shape). The parameter is a correctness fence, not a test
    convenience: without it a hermetic test would write into the live `world/`
    (the guard-955 production-key collision class).
    """
    if world_dir is None:
        from _paths import WORLD_DIR
        world_dir = WORLD_DIR
    return Path(world_dir) / _LEDGERS_DIRNAME / agent_name


def carrier_dir(agent_name: str, world_dir=None) -> Path:
    return _world_ledger_dir(agent_name, world_dir)


def carrier_path(agent_name: str, sid: str, world_dir=None,
                 box: str | None = None) -> Path:
    """`world/skill-ledgers/<agent>/<sid>/<box>.jsonl` — one file per
    (session, machine) writer pair. The `<box>` segment is what makes the
    whole-file PUT safe when one sid fires on two machines (see docstring)."""
    if box is None:
        box = machine_id()
    box = _SAFE_SEGMENT.sub("-", str(box))[:64] or "unknown"
    return _world_ledger_dir(agent_name, world_dir) / str(sid) / f"{box}.jsonl"


def record_local(agent_name: str, sid: str, line: str,
                 world_dir=None, box: str | None = None) -> Path | None:
    """Append one VERBATIM row to this writer's local shard. Returns the shard
    path when a line was written, else None.

    `line` is the agent-wide row already serialized by the hook (the exact
    string appended to the local ledger), so the shard row is byte-identical to
    the row a reader dedups against. Caller-gated: the caller decides the row is
    worth carrying. This is the HOOK-PATH function — local append only, no
    remote hop, safe on the IRREDUCIBLY LOCAL budget.
    """
    if not agent_name or not sid or not line:
        return None
    try:
        path = carrier_path(agent_name, sid, world_dir, box=box)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return path
    except (OSError, TypeError, ValueError):
        # TypeError/ValueError: a non-str line. Dropping the carrier line is
        # correct — the hook's own ledger write already succeeded and is the
        # durable record.
        return None


def push(path) -> bool:
    """Push the WHOLE shard to the authoritative store. Never raises.

    Reuses `body_capture_carrier.push` verbatim (same shape, same key
    semantics: writer-owned object, whole-file rewrite, re-fenced lost-race
    retry, once-per-process failure report). The hook path does NOT call this —
    delivery there is the daemon's world/ sweep; this is for explicit flushes
    (tests, a future deferred-flush rail).
    """
    if path is None:
        return False
    return _bcc().push(path)


def append_row(agent_name: str, sid: str, line: str, world_dir=None,
               box: str | None = None) -> bool:
    """Deliver ONE row: write it to the local shard, then push the shard.
    Never raises. Returns True when the store write returned without raising
    (an attempt, not a delivery). The one-line call a non-hook caller (or a
    test) makes; the hook path uses `record_local` alone.
    """
    path = record_local(agent_name, sid, line, world_dir, box=box)
    if path is None:
        return False
    return push(path)


def _valid_lines(raw: bytes) -> list[str]:
    """The stripped lines of `raw` that parse as JSON. A torn or partial line
    is skipped so it cannot strand the rest of the file."""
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


def _read_authoritative_first(backend, p: Path) -> bytes | None:
    """Store bytes if the backend answered, else the local mirror. Never raises.
    A stale local mirror must never shadow the store copy; a store miss falls
    back to the local copy (the only place an undelivered row can live)."""
    if backend is not None:
        try:
            return backend.read_authoritative_bytes(p)
        except FileNotFoundError:
            pass  # store has no such object: try the local copy
        except Exception:  # noqa: BLE001 — store did not answer: local copy
            pass
    try:
        if p.is_file():
            return p.read_bytes()
    except OSError:
        pass
    return None


def read_shard_lines(agent_name: str, world_dir=None, backend=None) -> list[str]:
    """All of an agent's shard rows, authoritative-first per file.

    Returns a flat list of VERBATIM rows (one string each) across every
    `<sid>/<box>.jsonl` under `world/skill-ledgers/<agent>/`. The name listing
    is a UNION of the local dir and the store listing: on a remote writer's box
    the shard exists ONLY in the store, and that is the case this module is
    built for. A file the store hides AND has no local copy for is skipped
    (not an error). A malformed line is skipped rather than failing the file.

    Never raises. `backend` is injectable for hermetic tests; the default is
    the live storage backend (LocalBackend under a pinned `STORAGE_BACKEND=
    local`).
    """
    out: list[str] = []
    if not agent_name:
        return out
    root = _world_ledger_dir(agent_name, world_dir)
    names: set = set()
    try:
        if root.is_dir():
            for sid_dir in root.iterdir():
                if not sid_dir.is_dir():
                    continue
                for p in sid_dir.iterdir():
                    if p.is_file() and p.name.endswith(".jsonl"):
                        names.add(f"{sid_dir.name}/{p.name}")
    except OSError:
        pass
    if backend is not None:
        try:
            for sid in backend.list_dir(root):
                if not isinstance(sid, str):
                    continue
                try:
                    for n in backend.list_dir(root / sid):
                        if isinstance(n, str) and n.endswith(".jsonl"):
                            names.add(f"{sid}/{n}")
                except Exception:  # noqa: BLE001 — a bad sid dir is skipped
                    continue
        except Exception:  # noqa: BLE001 — store listing is additive, never fatal
            pass
    if not names:
        return out
    for rel in sorted(names):
        raw = _read_authoritative_first(backend, root / rel)
        if raw is None:
            continue
        out.extend(_valid_lines(raw))
    return out


def fold(agent_name: str, world_dir=None, agent_dir=None,
         backend="unset") -> dict:
    """Merge this agent's shard rows into its agent-wide skill ledger, exactly
    once. Returns a summary dict {added, skipped, ledger, shards}.

    THE HOME-MACHINE FOLD the owner's directive names. It writes
    `agents/<agent>/skill-invocations.jsonl`, which is claim-fenced — so it must
    run on the box holding the runner claim (the reducer / home machine), where
    the write is allowed. Idempotent by construction: rows are deduped by FULL
    LINE via `body-merge._content_hash`, so re-running the fold never re-adds a
    row already in the ledger (a shard replayed after a failed push, or a row
    the hook already wrote locally on this box, counts once).

    `backend` defaults to the live storage backend; injectable for hermetic
    tests. Never raises — a fold failure leaves the shards intact for the next
    fold (the shard is the durable carrier; the ledger is the consumer view).
    """
    summary = {"added": 0, "skipped": 0, "ledger": None, "shards": 0}
    if not agent_name:
        return summary
    if backend == "unset":
        try:
            from storage_backend import get_backend
            backend = get_backend()
        except Exception:  # noqa: BLE001 — fold without a backend reads local only
            backend = None

    shard_rows = read_shard_lines(agent_name, world_dir=world_dir,
                                  backend=backend)
    summary["shards"] = len(shard_rows)
    if not shard_rows:
        return summary

    if agent_dir is None:
        try:
            from _paths import agent_dir as _agent_dir
            agent_dir = _agent_dir(agent_name)
        except Exception:  # noqa: BLE001
            return summary
    ledger = Path(agent_dir) / "skill-invocations.jsonl"

    # Read the current ledger (store-first) AND the local file, then
    # dedup-append. The hooks on this box bare-append to the local file, so it
    # can hold rows the sweep has not pushed yet; a write built from the store
    # copy alone would drop them.
    ledger_raw = _read_authoritative_first(backend, ledger) if backend else None
    try:
        local_raw = ledger.read_bytes() if ledger.is_file() else None
    except OSError:
        local_raw = None
    if ledger_raw is None:
        ledger_raw = local_raw
    existing = _valid_lines(ledger_raw) if ledger_raw else []

    try:
        import body_merge as bm
    except Exception:  # noqa: BLE001 — fall back to a local hash dedup
        bm = None
    if bm is not None:
        seen = {bm._content_hash(json.loads(ln)) for ln in existing}
    else:
        seen = {ln.strip() for ln in existing}
    for ln in _valid_lines(local_raw) if local_raw else []:  # local-only rows
        h = bm._content_hash(json.loads(ln)) if bm is not None else ln
        if h not in seen:
            seen.add(h)
            existing.append(ln)

    new_rows: list[str] = []
    for ln in shard_rows:
        if bm is not None:
            try:
                h = bm._content_hash(json.loads(ln))
            except Exception:  # noqa: BLE001 — unparseable: treat as new-bytes
                h = ln
        else:
            h = ln
        if h in seen:
            summary["skipped"] += 1
            continue
        seen.add(h)
        new_rows.append(ln)

    if not new_rows:
        return summary

    merged = existing + new_rows
    text = "".join(ln + "\n" for ln in merged)
    try:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        if backend is not None:
            try:
                backend.write_bytes(ledger, text.encode("utf-8"))
            except Exception:  # noqa: BLE001 — store refused: local write
                backend = None
        if backend is None:
            ledger.write_text(text, encoding="utf-8")
        summary["added"] = len(new_rows)
        summary["ledger"] = str(ledger)
    except OSError:
        # The shards are intact; the next fold retries. Never raise.
        pass
    return summary