#!/usr/bin/env python3
"""Generalize-down body-WM merge (Phase 1C, Mind/Body — ).

The JOIN half of the Body lifecycle `fork -> diverge -> generalize-down`. When a
non-reducer worker Body's session closes, the stop-hook producer marks its
`body-manifest.yaml` `body_state: closed-pending-merge`. The next time the
reducer (the worker holding `running-session-id`) runs `aspirations-consolidate`,
its NEW Step -1 calls `generalize_down(agent)` here, which:

  1. enumerates `agents/<mindKey>/sessions/*/body-manifest.yaml` whose
     `body_state == closed-pending-merge`,
  2. for each, delta-merges the Body's forked WM into the reducer's
     (agent-wide) WM under per-slot policies,
  3. copies the merged WM back to the reducer,
  4. re-scans once for late arrivals,
  5. marks each merged manifest `body_state: merged`.

This is the engine's session-termination memory-persistence merge (the
shutdown-time persistence step of a multi-instance runtime). Design SSOT: tree
node `mind-engine-identity-bridge`. Schema/lifecycle: `session-state.md`
"Phase 1B/1C".

PER-SLOT MERGE POLICIES (driven by the WM schema in `wm.py`; recursive for
`loop_state` and nested `signals`):
  - arrays (ARRAY_SLOTS, `encoding_queue`, `goals_completed_this_session`):
        append + content-hash dedup (reducer items first, then new body items)
  - `active_context` / `archived_context` (MAP_SLOTS), `session_id`,
    `session_start`:                          reducer-wins (canonical session ctx)
  - numeric counters (int/float, incl. nested loop_state counters):  SUM
  - ISO-timestamp strings (cadence trackers `last_*`):               latest-wins
  - dicts (`loop_state`, `signals`):                                 recurse
  - other scalars / type mismatch:                                   reducer-wins

THE forked_wm_hash BASELINE acts as the no-op short-circuit: if a Body's current
WM still hashes to the `forked_wm_hash` recorded at fork time, the Body never
diverged -> no merge needed, just mark `merged`. (The hash detects WHETHER a
delta exists; the per-slot policies above define HOW reducer+body combine.)

3-WAY DELTA (Phase 2B, g-306-70): when the Body's fork-time WM is preserved
alongside the manifest as `forked-wm-baseline.yaml` (written byte-faithfully at
fork by body-manifest.write_manifest), `generalize_down` loads it and passes it
to `merge_wm(reducer, body, baseline)`. NUMERIC counters then merge as
`reducer + (body - baseline)` — the body's NET divergence from the common
ancestor — instead of the 2-way `reducer + body`, which double-counts the
baseline each side inherited at fork. When no baseline file exists (the
dormant single-runner case, or a staged orphan that carries only the hash),
`baseline` is None and the merge degrades to the original 2-way union+SUM, so
behavior is unchanged where 3-way content is unavailable.

BACKWARD-COMPATIBLE / DORMANT: in single-runner there are no non-reducer worker
Bodies, so no `closed-pending-merge` manifest ever exists; `generalize_down`
returns an empty summary (the 1-body / 0-body no-op) and never touches the
reducer WM. It activates only once a 2nd worker Body forks (Phase 2, g-306-65).

CLI:
  py -3 core/scripts/body-merge.py generalize-down --agent <mindKey> [--output json]
      [--budget-seconds N]

Prints a JSON summary {agent, scanned, merged[], noop[], skipped[], passes,
staged_remaining}. `--budget-seconds N` stops the staged drain from taking new units
once N seconds have passed (g-115-15707): the batch in hand is still finalized, and
`staged_remaining` counts the untombstoned staged units left for the next run.
Exit 0 on success (incl. nothing-to-merge); non-zero + stderr on a hard error.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import yaml  # noqa: E402
# : every YAML READ in this module goes through libyaml, retrying the pure
# scanner on a refusal, never through `yaml.safe_load`: a staged ~10 MB Body WM parsed
# in 5.8-6.9 s pure and 0.62-0.72 s this way, to identical objects (, 2026-11-23).
from _yaml_load import safe_load as _safe_load  # noqa: E402

# wm.py is importable by name (no hyphen) and four sibling CLI scripts already
# import it this way — goal-selector.py, compact-restore-slots.py,
# precompact-checkpoint.py, infra-health.py. Import rather than re-implement:
# `enforce_slot_limit` is the eviction POLICY, and a second copy here is exactly
# the drift this goal () exists to close. wm.py guards its CLI behind
# `if __name__ == "__main__"`, so importing it has no side effects, and it never
# imports body-merge back (verified — the only mentions there are comments).
import wm  # noqa: E402


def _load_body_manifest():
    """Load the hyphen-named body-manifest.py (not importable by name).

    body-manifest.py is the SOLE manifest writer/reader — we reuse its path
    helpers (_agent_dir, _STATE_DIRNAME, _SESSIONS_DIRNAME, _WM_FILENAME) and
    its set_state/read_manifest. Cached in sys.modules so a repeat load no-ops.
    """
    cached = sys.modules.get("body_manifest")
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        "body_manifest", SCRIPT_DIR / "body-manifest.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["body_manifest"] = mod
    spec.loader.exec_module(mod)
    return mod


bm = _load_body_manifest()  # noqa: E402

# Slot/field names that take reducer-wins (never merged from the Body). The two
# MAP_SLOTS hold the reducer's authoritative session context; session identity
# fields describe the reducer's session, not the Body's.
REDUCER_WINS_KEYS = frozenset(
    {"active_context", "archived_context", "session_id", "session_start"}
)

# Slots only the REDUCER ever writes or clears (). _merge_value's absence
# rule returns the Body's value whenever the reducer's is None, so a Body that forked
# while such a slot was set would re-deliver it after the reducer cleared it, and the
# slot is reset- and prune-protected, so that copy would never go away. merge_wm's
# slot loop skips these names: the reducer's value stands, None included.
# Why: core/config/rationale/owed-close-sentinel.md
REDUCER_AUTHORITATIVE_SLOTS = frozenset({"pending_close_owed"})

_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_PENDING_STATE = "closed-pending-merge"
_MERGED_STATE = "merged"
_STAGED_DIRNAME = "pending-body-merges"  # : orphan-WM staging dir (cleanup-stale-bindings.sh)
_STAGED_HASH_SUFFIX = "-wm.hash"  # : forked_wm_hash sidecar staged with an orphan WM
# -c: the fork-time BASELINE staged alongside an orphan WM, so a staged
# orphan can do the same 3-way delta the sessions-pass does. Deliberately NOT
# matched by the `*-wm.yaml` drain glob (it ends `-wm-baseline.yaml`), so it can
# never be mistaken for a staged WM. Mirrored by hand in cleanup-stale-bindings.sh
# (the producer) — the same bash/python boundary _STAGED_HASH_SUFFIX carries.
_STAGED_BASELINE_SUFFIX = "-wm-baseline.yaml"
#  outcome 3: the CONSUMED TOMBSTONE this module WRITES and
# body-manifest.unit_already_consumed READS. Mirrors the suffix constant there
# (the same hand-mirroring the three above already carry across this boundary).
_STAGED_CONSUMED_SUFFIX = "-wm.consumed"
# : a staged drain finalizes (persists the reducer WM, tombstones, deletes) its
# merged units in batches of this many. It used to hold EVERY merged unit until its whole
# loop ended, so a run killed partway kept none of them and only the no-op / dedup /
# skipped units it had passed. A held (WM + baseline) pair is ~50 MB resident (peak RSS
# 404 MB at 10 held pairs, 508 MB at 12), so a batch also bounds memory. A batch holds the
# WM lock for one reducer read, its merges and the pure-Python dump in
# `_write_yaml_atomic`: 10 real ~10 MB units held it 7.6 s (read 0.5, merges 2.6, dump 4.5)
# and 11.4 s on a busier run, 2 units 5.0-6.2 s (, 2026-11-23). wm_lock breaks
# at 10 s: do not raise this number. It is 5 (), from those holds: the dump is
# the fixed cost (read 2 s + dump 4.5 s), each merged unit adds 0.15-0.26 s. Timed run on a
# ~9.4 MB WM at loadavg 11-12 (): 5 units held it 7.6 s, 10 units 8.3 s; where 10
# broke the lock at 11.4 s. The batch size is the small lever; the dumper is the big one
# ().
_STAGED_FLUSH_EVERY = 5
# Module-level clock seam, like `_get_backend`: the budget tests drive a fake clock.
_monotonic = time.monotonic
# The fork-time WM snapshot (the 3-way-delta common ancestor) filename is owned
# by body-manifest.py (the fork writer); read here as bm._BASELINE_FILENAME.


def _project_root() -> Path:
    return SCRIPT_DIR.parent.parent


def _is_iso_ts(s: str) -> bool:
    return isinstance(s, str) and bool(_ISO_TS_RE.match(s))


def _content_hash(item) -> str:
    """Stable content hash for array dedup (order-insensitive on dict keys)."""
    try:
        blob = json.dumps(item, sort_keys=True, default=str, ensure_ascii=True)
    except (TypeError, ValueError):
        blob = repr(item)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def _dedup_append(reducer_list: list, body_list: list, extra_seen=None) -> list:
    """Union: keep all reducer items (in order), append body items not already
    present by content hash. Reducer order is preserved; new body items follow.

    `extra_seen` is an OPTIONAL iterable of content hashes to treat as already
    present even though they are not in `reducer_list`. It exists because the
    live-slot dedup basis is destroyed by the one operation the protocol
    mandates: CONSUMPTION.

    THE BUG IT CLOSES (g-306-310 measured it, g-306-311 fixes it): dedup keys on
    the reducer's CURRENT slot contents, so a consumed-and-cleared slot has an
    EMPTY basis, and source Bodies retain their entries indefinitely and re-offer
    the full set on the next close. Suppression held only while the entries were
    still sitting in the slot -- so clearing the slot is precisely what
    re-delivers it. That is why four closed drain trackers never found it: the
    CRASH case (reducer still holds the items) dedups correctly and is the case
    everyone tested.

    Callers that can supply a durable consumed-watermark pass it here; callers
    that cannot pass nothing and get the previous behaviour byte-for-byte. It is
    opt-in specifically so the semantics of every OTHER array slot in the WM
    merge do not move (guard-2485 -- a shared helper must not average away the
    context one call site carries and the others do not).
    """
    out = list(reducer_list)
    seen = {_content_hash(x) for x in reducer_list}
    if extra_seen:
        seen.update(extra_seen)
    for x in body_list:
        h = _content_hash(x)
        if h not in seen:
            out.append(x)
            seen.add(h)
    return out


def _merge_value(key: str, r_val, b_val, base_val=None, extra_seen=None):
    """Merge one reducer value with the corresponding body value per policy.

    `base_val` is the fork-time BASELINE value (the common ancestor) when a
    `forked-wm-baseline` is available — it enables a true 3-way delta on numeric
    counters. `None` (no baseline content) falls back to the 2-way policy, so
    callers without a baseline behave exactly as before (backward-compatible).

    `extra_seen` is threaded to `_dedup_append` for the ARRAY branch only, and
    only `merge_wm`'s per-slot loop passes it (for `wm.CAPTURE_SLOTS`). Default
    `None` keeps every other caller — notably `_merge_dict`'s recursion — on the
    previous behaviour byte-for-byte, which is the opt-in property `_dedup_append`
    documents and guard-2485 requires of a shared helper.
    """
    # Absence rules first: a side that has nothing contributes nothing.
    if r_val is None:
        return b_val
    if b_val is None:
        return r_val
    # Name-based override: reducer-wins keys are never merged from the Body.
    if key in REDUCER_WINS_KEYS:
        return r_val
    # Arrays: append + content-hash dedup. The union policy is baseline-immune —
    # dedup already drops body copies of baseline-shared items, so 2-way == 3-way.
    if isinstance(r_val, list) and isinstance(b_val, list):
        return _dedup_append(r_val, b_val, extra_seen=extra_seen)
    # Bools are NOT counters — never SUM them (True+True == 2). Reducer-wins.
    if isinstance(r_val, bool) or isinstance(b_val, bool):
        return r_val
    # Numeric counters: 3-way DELTA when the baseline value is known
    # (reducer + the body's divergence from the common ancestor), else 2-way SUM.
    # WHY 3-way fixes a real bug: both sides forked from baseline B, so 2-way
    # `r + b` counts B twice (each side carries it); `r + (b - B)` counts B once
    # (the reducer already holds it) and adds only the body's net work. A Body
    # that never advanced the counter (b == B) contributes 0 -> merged == r.
    if isinstance(r_val, (int, float)) and isinstance(b_val, (int, float)):
        if isinstance(base_val, (int, float)) and not isinstance(base_val, bool):
            return r_val + (b_val - base_val)
        return r_val + b_val
    # Dicts (loop_state, signals): recurse per key (thread the baseline down so
    # nested counters like loop_state.signals.* get the same 3-way treatment).
    if isinstance(r_val, dict) and isinstance(b_val, dict):
        return _merge_dict(r_val, b_val, base_val if isinstance(base_val, dict) else None)
    # ISO timestamp strings: latest-wins (ISO-8601 sorts lexically).
    if isinstance(r_val, str) and isinstance(b_val, str) and _is_iso_ts(r_val) and _is_iso_ts(b_val):
        return max(r_val, b_val)
    # Other scalars / type mismatch: reducer-wins (canonical).
    return r_val


def _merge_dict(reducer: dict, body: dict, baseline: dict | None = None) -> dict:
    """Recursively merge two dicts (union of keys, per-key policy).

    `baseline` (the fork-time common ancestor dict, or None) is threaded into
    `_merge_value` so nested numeric counters get the 3-way delta treatment.
    """
    merged = dict(reducer)
    base = baseline or {}
    for k, b_val in body.items():
        if k in reducer:
            merged[k] = _merge_value(k, reducer[k], b_val, base.get(k))
        else:
            merged[k] = b_val
    return merged


def merge_wm(reducer: dict, body: dict, baseline: dict | None = None,
             *, archive_victim=None) -> dict:
    """Merge a Body's WM dict into the reducer's WM dict under per-slot policies.

    Preserves the reducer's structure (`slots`, `slot_meta`, top-level keys).
    `slots` merge per-policy; `slot_meta` is reducer-wins (Body-only metas added).
    `baseline` is the Body's fork-time WM (the common ancestor). When provided,
    numeric counters use a 3-way delta (no baseline double-count); when None the
    merge is the original 2-way union+SUM (backward-compatible / dormant case).

    `archive_victim(slot_name, victim) -> bool` is an OPT-IN emitter consulted
    before a capture-slot entry is evicted by the cap enforcement below; it must
    return True only once a durable copy of that entry exists. Default `None`
    leaves this function byte-for-byte as it was -- the same opt-in property
    `extra_seen` documents below. The emitter is INJECTED rather than resolved
    here because this function takes dicts and no paths, and because only the
    caller knows which lock it is holding and for how long (g-115-9876).
    """
    merged = dict(reducer)
    base = baseline or {}
    base_slots = base.get("slots") or {}

    # Top-level keys (everything except the two structural maps).
    for k, b_val in body.items():
        if k in ("slots", "slot_meta"):
            continue
        if k in reducer:
            merged[k] = _merge_value(k, reducer[k], b_val, base.get(k))
        else:
            merged[k] = b_val

    # slots: per-policy merge (baseline value per-slot threads the 3-way delta).
    r_slots = reducer.get("slots") or {}
    b_slots = body.get("slots") or {}
    m_slots = dict(r_slots)

    # CONSUMED-WATERMARK (, wired into THIS path by ). The
    # watermark was wired into capture_fast_lane.py only; generalize-down —
    # the path aspirations-spark names as how a worker's captures reach the
    # reducer — referenced it ZERO times, so a consumed-and-cleared capture slot
    # had an EMPTY dedup basis and every source Body re-offered its full set.
    # Measured 2026-09-08: spark_capture held 399 live entries against 2000
    # recorded consumed hashes.
    #
    # The slot name is spelled here rather than imported because the dependency
    # runs the OTHER way: capture_fast_lane.py imports this module as `bmg`, so
    # importing it back would be circular. Its twin literal is
    # capture_fast_lane.py:108 (`CONSUMED_HASHES_SLOT`); the two must agree, and
    # test_body_merge_consumed_watermark.py pins that agreement rather than
    # trusting the comment.
    _consumed = r_slots.get("capture_consumed_hashes")
    if not isinstance(_consumed, dict):
        _consumed = {}

    def _watermark_for(slot_name):
        """Consumed hashes for a CAPTURE slot, else None (the opt-in default)."""
        if slot_name not in wm.CAPTURE_SLOTS:
            return None
        prior = _consumed.get(slot_name)
        return prior if isinstance(prior, list) else None

    for sk, b_val in b_slots.items():
        if sk in REDUCER_AUTHORITATIVE_SLOTS:
            continue
        if sk in r_slots:
            m_slots[sk] = _merge_value(sk, r_slots[sk], b_val, base_slots.get(sk),
                                       extra_seen=_watermark_for(sk))
        else:
            # ABSENT-KEY BRANCH, and it is a SECOND re-delivery path, not a
            # harmless default: assigning b_val wholesale applies no dedup at
            # all. A slot cleared to `[]` reaches the branch above and is
            # filtered; a slot whose KEY was removed lands here unfiltered, so
            # the watermark must be applied against an empty reducer list too or
            # the fix holds for one clear-shape and silently misses the other.
            _extra = _watermark_for(sk)
            if _extra and isinstance(b_val, list):
                m_slots[sk] = _dedup_append([], b_val, extra_seen=_extra)
            else:
                m_slots[sk] = b_val
    merged["slots"] = m_slots

    # Enforce array_limits on the MERGED slots (). Cap enforcement used
    # to exist only on the APPEND path (wm.py cmd_append + its daemon mirror
    # wm_write.py::append_slot), but generalize-down is how a worker Body's
    # capture entries actually reach a reducer's WM, and that path is THIS merge,
    # not append. So every cap declared in memory-pipeline.yaml was unapplied to
    # the traffic that fills these lanes: measured 2026-08-17 on the reducer,
    # spark_capture 69 against cap 50 and exp_capture 40 against cap 20, two
    # independent lanes over by the same mechanism. `git log -S array_limits --
    # body-merge.py` returns nothing, so this was never a regression — the merge
    # path simply never enforced. The caps exist per  because these
    # slots SURVIVE wm-reset and would otherwise grow without bound.
    #
    # Policy comes from wm.enforce_slot_limit, never a local copy of the sort —
    # a second implementation of "which entry dies" is the drift this fixes.
    # Config is read once for the whole merge rather than per slot.
    _limits = wm.get_pruning_config(wm.read_config()).get("array_limits", {}) or {}
    _evicted: dict[str, int] = {}
    for sk, lim in _limits.items():
        val = m_slots.get(sk)
        if not isinstance(val, list):
            continue
        # ARCHIVE BEFORE DELETE on this path (, extended to
        # knowledge_debt by ). The test that pins the enforcement
        # above states the harm it fixed as unbounded growth, "NOT data loss
        # ... precisely because nothing evicted". That stopped being true the
        # moment it evicted: enforce_slot_limit's `may_evict` seam -- the SSOT's
        # own opt-in hook, which the append path passes -- was left unpassed
        # here, so a victim was popped with no copy anywhere, on the one path
        # that concentrates EVERY Body's captures onto the reducer. False KEEPS
        # the victim (enforce_slot_limit breaks), leaving the lane over cap:
        # recoverable, and visible in the next prune report. Destroying it is
        # neither. The emitter is the generic archive_evicted_capture_local
        # WAL (row schema is slot-generic: slot, eviction_reason, summary,
        # entry), so knowledge_debt victims archive to the same sink without
        # schema change; the scope pin that once excluded them is relaxed by
        #  because an over-cap debt row carries unresolved work.
        _hook = None
        if archive_victim is not None and (sk in wm.CAPTURE_SLOTS
                                           or sk == "knowledge_debt"):
            def _hook(victim, _sk=sk):
                return bool(archive_victim(_sk, victim))
        n = wm.enforce_slot_limit(val, lim, may_evict=_hook)
        if n:
            _evicted[sk] = n
    if _evicted:
        # TOP-LEVEL `capture_evictions`, matching cmd_append. It is deliberately
        # not slot_meta: slot_meta is reducer-wins just below, so a counter there
        # would be dropped at exactly this step. Merge into whatever the merged
        # dict already carries (either side may have appended) instead of
        # overwriting, or a Body's write-path tally is lost the moment it lands.
        ev = merged.get("capture_evictions")
        if not isinstance(ev, dict):
            ev = {}
        else:
            ev = dict(ev)
        for sk, n in _evicted.items():
            prev = ev.get(sk)
            ev[sk] = (prev if isinstance(prev, int) else 0) + n
        merged["capture_evictions"] = ev

    # slot_meta: reducer-wins; add Body-only slot metadata so a new Body slot
    # carries its meta forward (else wm.py would synthesize a default on access).
    r_meta = reducer.get("slot_meta") or {}
    b_meta = body.get("slot_meta") or {}
    m_meta = dict(r_meta)
    for sk, mv in b_meta.items():
        if sk not in r_meta:
            m_meta[sk] = mv
    if r_meta or b_meta:
        merged["slot_meta"] = m_meta

    return merged


def _read_yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = _safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _write_yaml_atomic(path: Path, data: dict) -> None:
    """Atomic YAML write: wm.write_yaml itself, not a copy ().

    The copy that lived here derived its temp name from the target, so two writers of one
    reducer WM shared a temp file (the g-115-9983 D3 splice), and it renamed with no fsync
    (g-001-44). wm.write_yaml has a per-writer temp name, an fsync before the rename and the
    Windows replace retry.
    """
    wm.write_yaml(path, data)


# Machine-local write-ahead journal for capture victims evicted during
# generalize-down (). Same row schema as the durable sink, so one
# reader serves both -- see wm.archive_evicted_capture_local's contract.
_CAPTURE_EVICTION_JOURNAL = "capture-evictions-journal.jsonl"


def _capture_eviction_journal(state_dir: Path) -> Path:
    """Path of the WAL a capture victim is written to BEFORE merge_wm pops it.

    Under `agents/<agent>/sessions/`, NOT beside the reducer WM. Two measured
    reasons, both load-bearing:

    * merge_wm runs INSIDE `wm.wm_lock_for(reducer_wm_path)`, which breaks at
      stale_seconds=10, and both call sites already state that store I/O stays
      outside that lock (guard-1965). ONE append to the durable sink measured
      0.968s against an 18,185,861-byte archive on own-cloud (alpha,
      uname -r 6.8.0-139-generic, 2026-09-15) -- ten victims would break
      the lock and a real drain evicts thousands. A local fsync'd append costs
      no round trip at all.
    * `sessions/` is machine-local and gitignored (`.gitignore` `**/sessions/`);
      a journal beside the agent-wide WM would sit in the synced tree, whose
      post-PUT rewrite of the local copy can erase a row appended mid-push --
      the reason wm.py puts the agent-wide WM out of scope for its own local
      archive.

    The WAL is transient by construction: `_drain_capture_eviction_journal`
    moves every row to the durable sink in ONE backend round trip once the lock
    is released, and unlinks it only after that write returns.
    """
    return state_dir.parent / bm._SESSIONS_DIRNAME / _CAPTURE_EVICTION_JOURNAL


def _drain_capture_eviction_journal(journal: Path, agent_dir: Path) -> dict:
    """Move every journalled victim to the durable sink. Call OUTSIDE the lock.

    ONE `locked_modify_jsonl` cycle for the whole batch rather than one
    `locked_append_jsonl` per row: the sink is append-only and grows without
    bound, so per-row appends are O(N) each and quadratic over a drain.

    The journal is unlinked only after the sink write returns. A crash before
    that leaves the rows in BOTH files, and the sink rows are content-identical,
    so a re-drain DUPLICATES a row rather than losing one -- the correct
    direction for an archive (archive-before-delete.md). An unparseable row is
    kept too: leaving it is recoverable, parsing past it is not.
    """
    result = {"journalled": 0, "archived": 0, "drain_error": None}
    if not journal.is_file():
        return result
    rows = []
    try:
        lines = journal.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        result["drain_error"] = f"{type(exc).__name__}: {exc}"
        return result
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            result["drain_error"] = "unparseable_row_kept"
    result["journalled"] = len(rows)
    if not rows:
        return result
    try:
        from _fileops import locked_modify_jsonl
        locked_modify_jsonl(Path(agent_dir) / wm.CAPTURE_EVICTION_ARCHIVE,
                            lambda items: (items or []) + rows)
    except Exception as exc:  # noqa: BLE001 -- any failure must KEEP the journal
        result["drain_error"] = f"{type(exc).__name__}: {exc}"
        return result
    result["archived"] = len(rows)
    if result["drain_error"] is None:
        journal.unlink(missing_ok=True)
    return result


def _enumerate_pending(sessions_root: Path, already: set, backend=None) -> list:
    """Return [(unitKey, manifest_dict), ...] for closed-pending-merge Bodies
    not already processed this run. Sorted by unitKey for determinism.

    CROSS-BOX (g-115-6240): the local dir is only half the truth. A worker Body
    that SHIPPED from another box has its sessions/<unitKey>/ files in the STORE
    and nothing on this filesystem, so a local-glob-only enumeration returned
    zero for every cross-box leg — the NORMAL ship path's half of exactly the
    defect g-306-187 fixed for the ORPHAN path in this same file, left behind on
    the sibling call path. UNION the authoritative listing with the local glob
    (never REPLACE: a local-only fork on THIS box must still drain when the
    store errors or lags), then read each manifest authoritative-first.

    `.resolve()` is load-bearing — a relative path makes _s3_key raise inside
    the backend and the listing degrades silently (the _fleet_diary.py lesson).
    """
    out = []
    unit_keys: set = set()
    if sessions_root.is_dir():
        unit_keys.update(
            p.parent.name for p in sessions_root.glob(f"*/{bm._MANIFEST_FILENAME}"))
    if backend is not None:
        try:
            unit_keys.update(backend.list_dir(sessions_root.resolve()))
        except Exception:  # noqa: BLE001 — store listing is additive, never fatal
            pass
    for unit_key in sorted(unit_keys):
        if unit_key in already:
            continue
        manifest_path = sessions_root / unit_key / bm._MANIFEST_FILENAME
        raw, _transient = _read_staged_bytes(backend, manifest_path)
        if raw is None:
            # Absent locally AND in the store (or a transport hiccup with no
            # local copy). A store listing names unit-key dirs that may hold no
            # manifest at all — skip rather than invent one.
            continue
        try:
            manifest = _safe_load(raw) or {}
        except yaml.YAMLError:
            continue
        if isinstance(manifest, dict) and manifest.get("body_state") == _PENDING_STATE:
            out.append((unit_key, manifest))
    return out


def _unlink_quiet(p: Path) -> None:
    """Best-effort unlink; a missing/locked file is not an error here."""
    try:
        p.unlink()
    except OSError:
        pass


def _read_text_strip(p: Path) -> str:
    """Read + strip a small sidecar file; '' when absent/unreadable."""
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _get_backend():
    """Storage backend for authoritative staged-file access, or None.

    Module-level seam so the hermetic tests can stub a backend whose store
    diverges from the local dir — the exact state own-cloud read-through
    caching produces (g-306-187). Never raises: no backend means local-only
    operation, which is complete on a local-backend box and the best
    available degradation elsewhere.
    """
    try:
        from storage_backend import get_backend
        return get_backend()
    except Exception:  # noqa: BLE001 — fail-open to local-only
        return None


def _store_has_unit_dirs(backend, sessions_root: Path) -> bool:
    """True iff the STORE lists any entry under sessions/ ().

    Sole purpose: keep generalize_down's sessions-pass reachable on a reducer
    whose LOCAL sessions/ dir does not exist because every Body that shipped
    did so from another box. Deliberately cheap and deliberately loose — it
    answers "is it worth enumerating?", not "is there a pending Body?"; the
    real predicate stays in _enumerate_pending, which reads each manifest.
    Fail-closed to False so a store hiccup degrades to the previous
    local-only behaviour rather than raising inside the gate.
    """
    if backend is None:
        return False
    try:
        return bool(list(backend.list_dir(sessions_root.resolve())))
    except Exception:  # noqa: BLE001 — absent/erroring store: nothing to add
        return False


def _mark_merged(unit_key: str, agent: str, pr: Path, manifest: dict) -> None:
    """Set body_state on a Body we just processed, cross-box-safe ().

    bm.set_state reads the LOCAL manifest first, so a Body whose manifest
    exists ONLY in the store raises FileNotFoundError — which, before this
    helper, would have escaped generalize_down and aborted the whole merge on
    precisely the cross-box case the sessions-pass fix exists to serve. We
    already hold the parsed manifest, so materialize the local mirror from it
    and retry. Best-effort by contract: a Body whose state cannot be stamped
    is re-enumerated next run and de-duplicated by content hash, which is far
    cheaper than losing the merge that already succeeded.
    """
    try:
        bm.set_state(unit_key, agent, _MERGED_STATE, pr)
        return
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 — never abort a completed merge on a stamp
        return
    try:
        _, session_dir, _ = bm._agent_paths(agent, unit_key, pr)
        session_dir.mkdir(parents=True, exist_ok=True)
        local = dict(manifest)
        local["body_state"] = _MERGED_STATE
        (session_dir / bm._MANIFEST_FILENAME).write_text(
            bm._render_manifest(local), encoding="utf-8")
    except Exception:  # noqa: BLE001 — best-effort; re-enumeration is the fallback
        pass


def _read_staged_bytes(backend, path: Path):
    """(bytes|None, transient) — authoritative-first read of one staged WM.

    Reads the STORE copy first (read_authoritative_bytes never touches the
    possibly-stale local mirror — the staleness half of the g-115-4154
    class); store-absent falls back to the local file so a never-pushed
    local-only staging still drains. `transient=True` means a transport
    error hid the store copy AND no local copy exists — the caller must
    leave the unit staged rather than consume bytes it never saw.
    """
    if backend is not None:
        try:
            return backend.read_authoritative_bytes(path.resolve()), False
        except FileNotFoundError:
            pass  # not in the store: local-only staging (or a consume race)
        except Exception:  # noqa: BLE001 — transport hiccup
            if not path.is_file():
                return None, True
    try:
        return path.read_bytes(), False
    except OSError:
        return None, False


def _read_staged_text(backend, path: Path) -> str:
    """Hash-sidecar read, authoritative-first; '' when absent everywhere."""
    if backend is not None:
        try:
            return backend.read_authoritative_bytes(
                path.resolve()).decode("utf-8", errors="replace").strip()
        except Exception:  # noqa: BLE001 — absent or hiccup: try local
            pass
    return _read_text_strip(path)


def _read_staged_yaml(backend, path: Path):
    """Baseline-sidecar read, authoritative-first; None when absent/invalid.

    None (not {}) so the caller's 3-way merge degrades to the retained 2-way
    fallback exactly as the local-only path always has (see Guard 3 comment).
    """
    if backend is not None:
        try:
            data = _safe_load(backend.read_authoritative_bytes(path.resolve()))
            return data if isinstance(data, dict) and data else None
        except Exception:  # noqa: BLE001
            pass
    try:
        return _read_yaml(path) or None
    except (OSError, yaml.YAMLError):
        return None


def _mark_consumed(backend, world_staged: Path, unit_key: str) -> None:
    """Record `unit_key` as CONSUMED so the ORIGIN box never re-stages it.

    g-115-9750 outcome 3. `_delete_staged` removes the store object and a local
    file, but that unlink lands on the REDUCER's filesystem — the origin box's
    legacy copy survives, so its next `push-staged` would relocate and re-push
    the same triple and this reducer would merge the same divergence twice.

    IT GATES THE PRODUCER, AND (since g-115-10744) THE CONSUMER: the next drain
    leaves a tombstoned triple exactly where it is (`_consume_staged` Guard 0).
    So a crash between this write and the delete leaves inert residue — until
    g-115-10744 that residue was re-merged, applying its counter delta twice —
    while writing it AFTER the delete would leave the real gap: triple gone,
    no tombstone, origin free to resurrect it. So: always tombstone, then delete.

    IT DOES NOT MAKE IT SAFE TO WRITE BEFORE THE PERSIST, and this docstring
    said the opposite until g-115-9876 (2026-09-13). The asymmetry argument
    reasons about the CONSUMER re-reading a surviving triple; the PRODUCER's
    gate (`body-manifest.unit_already_consumed`) is unconditional, so an early
    tombstone ACKs a delivery that has not happened yet. The reducer-WM persist
    is a SEPARATE durable write that can fail while the drain keeps going.
    Measured 2026-09-12T11:19: one reducer drain tombstoned 10 cross-box
    units whose persist did not land — triples still in the store, WOULD-MERGE
    10 of 10 on a read-only replay of this module's guards, and 10 producers
    permanently gated from re-pushing them. Callers on the MERGED path
    therefore call this only after `_write_yaml_atomic` has returned
    (guard-953: an ACK may only follow the synchronous durable write). The
    three immediate-disposition paths (dedup / noop / skipped) delete in the
    same breath with no deferred persist, so they still call it inline.

    Best-effort and silent on failure: no tombstone simply restores the previous
    behaviour, which is the status quo this guard improves on — never a reason
    to abort a drain that has already merged real content.
    """
    # Local imports: this module keeps its import surface small for the hot
    # read paths, and this helper runs only on a rare disposition.
    import datetime
    import socket
    marker = world_staged / f"{unit_key}{_STAGED_CONSUMED_SUFFIX}"
    try:
        host = socket.gethostname()
    except Exception:  # noqa: BLE001 — provenance is nice-to-have, never fatal
        host = "unknown"
    payload = json.dumps({
        "unit_key": unit_key,
        "consumed_at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "consumed_by": host,
    }).encode("utf-8") + b"\n"
    try:
        world_staged.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(payload)
    except OSError:
        pass
    if backend is None:
        return
    try:
        backend.write_bytes(marker, payload)
    except Exception:  # noqa: BLE001 — the local marker still helps same-box
        pass


def _delete_staged(backend, *paths: Path) -> None:
    """Consume staged files exactly once: local unlink + authoritative delete.

    A local-only unlink is the third layer of the g-306-187 defect: on an
    own-cloud reducer the authoritative copy lives in the store, so deleting
    only the mirror leaves an object that re-materializes and RE-MERGES on
    the next consolidation (a 3-way delta applied twice double-counts
    counters). Best-effort per file but LOUD on failure — a surviving
    authoritative object is a future double-merge, not cosmetic residue.
    LocalBackend has no delete_object: there the local unlink IS the
    authoritative delete (getattr guard, correct by construction). The
    content being deleted was merged into the reducer WM (or proven
    baseline-identical / already-merged), so nothing unrecoverable is
    destroyed; the bucket is additionally versioned (delete marker only).
    """
    deleter = getattr(backend, "delete_object", None)
    for p in paths:
        _unlink_quiet(p)
        if deleter is None:
            continue
        try:
            deleter(p.resolve())
        except Exception as e:  # noqa: BLE001 — never abort the drain
            print(
                f"[body-merge] WARN: authoritative delete failed for {p.name}: "
                f"{e} — this unit may re-merge at the next consolidation",
                file=sys.stderr)


def _flush_staged_merges(state_dir: Path, reducer_wm_path: Path, summary: dict,
                         backend, world_staged: Path,
                         pending_merges: list, merged_files: list) -> None:
    """Persist one batch of merged staged units, THEN tombstone and delete them.

    What `_consume_staged` used to run once, after its whole loop. It now runs once
    per `_STAGED_FLUSH_EVERY` merged units and once more for the remainder
    (g-115-15707). It empties both lists in place, so the caller starts the next batch
    from nothing: no unit is persisted twice, and a run killed after this returns
    keeps everything this batch did.

    The order is the g-115-9876 invariant, unchanged: PERSIST the merged reducer WM,
    then TOMBSTONE (the ACK the origin box reads), then DELETE. A persist that
    raises does so before any tombstone, so the batch stays staged and a later drain
    delivers it.
    """
    # : flush-phase timing (merge + persist).
    t_flush_start = _monotonic()
    t_merge = 0.0
    if pending_merges:
        # : the read AND the write happen inside ONE lock hold, and
        # the read is taken fresh HERE rather than before the loop -- the loop
        # does authoritative-store I/O per unit, so a WM read taken before it
        # is arbitrarily stale by the time the write lands, and a concurrent
        # daemon /v1/wm/set is silently reverted (guard-5818: a lock cannot
        # protect a read-modify-write it does not span).
        # The store I/O stays deliberately OUTSIDE the lock: wm_lock breaks at
        # stale_seconds=10 and an S3 drain can exceed that, which would make
        # this a stale-break GENERATOR rather than a mutex (guard-1965 -- audit
        # the whole cycle body, not just the read and the persist).
        # : a capture victim gets a durable copy BEFORE it is popped.
        # The journal append is local and fsync'd, so it adds no store round
        # trip to the lock hold below; the drain that follows is the store I/O
        # and is deliberately outside it, for the reason the block above gives.
        _journal = _capture_eviction_journal(state_dir)
        _journal.parent.mkdir(parents=True, exist_ok=True)

        def _archive_victim(slot_name, victim):
            return wm.archive_evicted_capture_local(
                _journal, slot_name, victim, "generalize_down_array_limit")

        with wm.wm_lock_for(reducer_wm_path):
            reducer_wm = _read_yaml(reducer_wm_path)
            t_merge_start = _monotonic()
            for _body_wm, _baseline_wm in pending_merges:
                reducer_wm = merge_wm(reducer_wm, _body_wm, _baseline_wm,
                                      archive_victim=_archive_victim)
            t_merge = _monotonic() - t_merge_start
            _write_yaml_atomic(reducer_wm_path, reducer_wm)
        _archived = _drain_capture_eviction_journal(_journal, state_dir.parent)
        summary.setdefault("capture_eviction_archive", []).append(_archived)
    # Consume merged units only now — after their content is durably in the
    # reducer WM (see the CROSS-BOX docstring paragraph for the crash trade).
    # TOMBSTONE FIRST, THEN DELETE, and both only after the persist above
    # (). The tombstone now means "durably merged", never "decided to
    # merge". A crash between the persist and this loop leaves a triple with no
    # tombstone: the next drain re-merges it idempotently (content-hash dedup)
    # and the origin may re-push it, both harmless. A crash BEFORE the persist
    # now also leaves no tombstone, which is the whole repair — previously it
    # left one, gating the producer against a delivery that never happened.
    for unit_key, files in merged_files:
        _mark_consumed(backend, world_staged, unit_key)
        _delete_staged(backend, *files)
    # : accumulate this batch's merge and flush seconds.
    _timing = summary.setdefault("timing", {"read": 0.0, "parse": 0.0, "merge": 0.0,
                                            "flush": 0.0, "consume": 0.0})
    _timing["merge"] += t_merge
    _timing["flush"] += _monotonic() - t_flush_start
    pending_merges.clear()
    merged_files.clear()


def _consume_staged(state_dir: Path, reducer_wm_path: Path, summary: dict,
                    already: set, *, deadline: float | None = None) -> None:
    """Drain orphan Body WMs staged by cleanup-stale-bindings.sh ().

    When cleanup-stale-bindings.sh reaps a stale Body dir before the Body's
    closed-pending-merge WM was consolidated, it copies the WM to
    session/pending-body-merges/<unitKey>-wm.yaml and (g-306-70) the Body's
    `forked_wm_hash` to <unitKey>-wm.hash. The staging dir lives under session/
    (independent of sessions/), so this runs whether or not a sessions/ dir
    exists.

    Guards before merging a staged orphan (g-306-70 hardening over the
    earlier "merge unconditionally" behavior):
      0. TOMBSTONED (g-115-10744) — a <unitKey>-wm.consumed tombstone means an
         earlier drain already merged this unit: durably, for every tombstone
         written since g-115-9876, or as a pre-g-115-9876 false ACK that
         g-115-9876 then kept ON PURPOSE (the ten Class-A units consumed on
         2026-09-14 — a retained copy with no other recovery layer). Either way
         the unit is left exactly where it is, NEITHER merged NOR deleted:
         re-merging applies its counter delta a second time and re-adds capture
         entries drained since, and deleting destroys the retained copy
         (archive-before-delete.md). Listed in summary["staged_tombstoned_retained"].
      1. DEDUP — if this unitKey was ALREADY merged in the sessions-pass this
         run (`already`), the cleanup raced generalize-down (the staged copy AND
         the sessions/<unitKey>/ dir were both visible): consume the staged copy
         WITHOUT merging, closing the concurrent-double-merge window the 1D
         scaffolding left open (a Body merging from sessions/ AND re-merging from
         staging).
      2. NO-OP SHORT-CIRCUIT — if the staged hash sidecar is present and the
         staged WM still hashes to it, the Body never diverged from its fork
         baseline: consume without merging (mirrors the sessions-pass hash
         short-circuit, which staged orphans previously lacked, so a
         never-diverged orphan used to be merged as if divergent).
      3. otherwise merge. 3-WAY when the producer staged the fork-time baseline
         CONTENT as <unitKey>-wm-baseline.yaml (g-306-119-c), matching what the
         sessions-pass does from sessions/<unitKey>/forked-wm-baseline.yaml;
         2-way union+SUM otherwise. The 2-way path is a RETAINED FALLBACK, not
         dead code: stagings written before the baseline producer shipped, and
         any crash-preserve path that could not capture a baseline, still land
         here and must still merge correctly.

    WHY THE 3-WAY MATTERS (the defect, not the plumbing): under 2-way union+SUM
    a counter the worker NEVER TOUCHED is summed into the reducer's value a
    second time, because both sides carry the shared baseline. `r + (b - B)`
    counts B once. So the observable symptom is a counter DRIFTING UPWARD on
    every orphan drain — including for slots the orphan never wrote.

    CROSS-BOX (g-306-187): a REMOTE worker's staged files arrive via
    body-manifest.py push-staged -> the authoritative store, and NOTHING on
    the reducer box reads those exact names — so under own-cloud read-through
    caching the local staging dir stays empty and a local-only glob drains
    nothing, silently (the g-115-4154 enumerate-by-what-this-box-holds class;
    live specimen: 3 staged files for one unitKey survived a full reducer
    stop/start cycle un-consumed, 2026-08-04). All three surfaces now route
    through the backend: ENUMERATE (list_dir union'd with the local glob),
    READ (read_authoritative_bytes first, local fallback), DELETE
    (delete_object beside each unlink). Merged units are TOMBSTONED AND
    DELETED only AFTER the merged reducer WM is durably written (g-115-9876
    moved the tombstone here from the disposition decision): array slots
    (spark_capture — the learning payload) re-merge idempotently via
    content-hash dedup, so a crash between write and delete costs at worst a
    bounded counter re-add, while delete-first would let a crash destroy the
    divergence outright and tombstone-first gates the producer against a
    delivery that never landed.

    Each staged WM (+ its hash and baseline sidecars) is deleted after
    processing so it is consumed exactly once (malformed/empty ones dropped,
    never retried). Exception: a unit whose authoritative read failed on a
    TRANSPORT error with no local copy is left staged (`staged_deferred`) —
    consuming bytes never seen would destroy the worker's divergence on an
    S3 hiccup.

    BATCHED (g-115-15707): merged units are NOT held for the whole loop. Every
    `_STAGED_FLUSH_EVERY` merged units the batch goes through `_flush_staged_merges`:
    one lock hold (fresh reducer-WM read, merge, write), the capture-eviction journal
    drained, and only then each unit tombstoned and deleted. A run killed partway
    keeps every finished batch, where before it kept none of its merges. A crash
    INSIDE a batch re-merges at most that batch, idempotently by content-hash dedup
    (the counter re-add the paragraph above already accepts).
    `deadline` (a `_monotonic()` value, None = unlimited) is the BUDGET: once it has
    passed, no new untombstoned unit is taken, the batch in hand is finalized as above
    and `summary["staged_remaining"]` counts the untombstoned units left staged. The
    budget bounds when new units are TAKEN: finishing the batch in hand is not cut
    short, so a run can overrun it by one batch's persist and finalize.
    Mutates `summary` (staged_merged / staged_dedup / staged_deferred / noop
    / skipped / scanned / staged_remaining).
    In single-runner no Body forks -> the staging dir is absent locally and
    empty in the store -> no-op (dormant).
    """
    # : TWO destinations are scanned, and the union IS the migration.
    # WORLD is where the producer writes now (claim-EXEMPT, so a worker's push
    # actually lands); LEGACY is the claim-fenced agent-tree path every
    # pre- box wrote to, which still holds real unmerged payload
    # (measured first-person: box A 13 files / 26,975,224 B / 4 Bodies, box B
    # 21 / 14,336,845 / 6, box C 10 / 1,230,605 / 3). Scanning both means no box
    # migrates in lockstep and nothing already staged is stranded.
    legacy_staged_dir = state_dir / _STAGED_DIRNAME
    world_staged = bm.world_staged_dir(state_dir.parent)
    backend = _get_backend()

    def _staged_names_in(d: Path, suffix: str = "-wm.yaml") -> set:
        """Local glob UNION the authoritative listing, never replace: a
        local-only staging (cleanup-stale-bindings on THIS box, never pushed)
        must still drain when the store errors or lags. `.resolve()` is
        load-bearing — a relative path makes _s3_key raise inside the backend
        and the listing silently degrades (the _fleet_diary.py lesson). The
        baseline sidecar ends "-wm-baseline.yaml", which does NOT match
        endswith("-wm.yaml") — same disjointness the local glob relies on (see
        _STAGED_BASELINE_SUFFIX comment above).
        """
        found: set = set()
        if d.is_dir():
            found.update(p.name for p in d.glob(f"*{suffix}"))
        if backend is not None:
            try:
                found.update(
                    n for n in backend.list_dir(d.resolve())
                    if n.endswith(suffix))
            except Exception:  # noqa: BLE001 — store listing is additive, never fatal
                pass
        return found

    world_names = _staged_names_in(world_staged)
    legacy_names = _staged_names_in(legacy_staged_dir)
    staged_names: set = world_names | legacy_names
    if not staged_names:
        return
    # Guard 0's input (). Tombstones are only ever written beside the
    # WORLD copy (_mark_consumed), so one listing covers both lanes.
    tombstoned = {
        n[: -len(_STAGED_CONSUMED_SUFFIX)]
        for n in _staged_names_in(world_staged, _STAGED_CONSUMED_SUFFIX)}
    pending_merges: list = []  # (body_wm, baseline_wm) -- applied under the lock
    # (unit_key, paths) — the TOMBSTONE and the authoritative delete are both
    # deferred past the WM write (); unit_key rides along so the
    # batch flush can tombstone what it is about to delete.
    merged_files: list = []
    names = sorted(staged_names)
    remaining = 0
    for idx, name in enumerate(names):
        # A unitKey in BOTH means this box staged it under the old code and
        # again under the new. Prefer WORLD (written later, and the only copy a
        # worker's push can have delivered); the legacy triple is SHADOWED and
        # is deleted only on the SAME disposition as the copy that was actually
        # read — never as a standalone delete, which is what
        # archive-before-delete.md forbids here: box B established the staged
        # triple is some Bodies' SOLE SURVIVING TRACE (none of its six staged
        # SIDs still has a session dir).
        in_world = name in world_names
        staged_dir = world_staged if in_world else legacy_staged_dir
        staged_path = staged_dir / name
        unit_key = name[: -len("-wm.yaml")]
        #  BUDGET. Once the clock has run out, this unit and every unit after
        # it stay staged, with no tombstone, for the next run. A tombstoned unit costs
        # nothing and is left for no one, so it is not counted as remaining.
        if deadline is not None and _monotonic() >= deadline:
            remaining = sum(
                1 for n in names[idx:] if n[: -len("-wm.yaml")] not in tombstoned)
            break
        # : per-unit timing for this iteration.
        t_unit_start = _monotonic()
        t_read = 0.0
        t_parse = 0.0
        summary["scanned"] += 1
        # Guard 0: a tombstoned unit is left exactly where it is (docstring).
        if unit_key in tombstoned:
            summary.setdefault("staged_tombstoned_retained", []).append(unit_key)
            continue
        hash_path = staged_dir / f"{unit_key}{_STAGED_HASH_SUFFIX}"
        baseline_path = staged_dir / f"{unit_key}{_STAGED_BASELINE_SUFFIX}"
        shadowed_triple = None
        if in_world and name in legacy_names:
            shadowed_triple = (
                legacy_staged_dir / name,
                legacy_staged_dir / f"{unit_key}{_STAGED_HASH_SUFFIX}",
                legacy_staged_dir / f"{unit_key}{_STAGED_BASELINE_SUFFIX}",
            )
            summary.setdefault("staged_shadowed", []).append(unit_key)
        # Guard 1: already merged from sessions/ this run -> consume, don't merge.
        if unit_key in already:
            summary["staged_dedup"].append(unit_key)
            _mark_consumed(backend, world_staged, unit_key)
            _delete_staged(backend, staged_path, hash_path, baseline_path)
            if shadowed_triple is not None:
                _delete_staged(backend, *shadowed_triple)
            continue
        t_read_start = _monotonic()
        body_bytes, transient = _read_staged_bytes(backend, staged_path)
        t_read = _monotonic() - t_read_start
        if transient:
            summary["staged_deferred"].append(unit_key)
            continue
        body_wm = None
        if body_bytes is not None:
            t_parse_start = _monotonic()
            try:
                body_wm = _safe_load(body_bytes) or {}
            except yaml.YAMLError:
                body_wm = None
            t_parse = _monotonic() - t_parse_start
        if isinstance(body_wm, dict) and body_wm:
            # Guard 2: staged WM unchanged from the fork baseline -> no-op.
            baseline_hash = _read_staged_text(backend, hash_path)
            if baseline_hash and hashlib.sha256(body_bytes).hexdigest() == baseline_hash:
                summary["noop"].append(unit_key)
                _mark_consumed(backend, world_staged, unit_key)
                _delete_staged(backend, staged_path, hash_path, baseline_path)
                if shadowed_triple is not None:
                    _delete_staged(backend, *shadowed_triple)
            else:
                # Guard 3: 3-way when the baseline CONTENT was staged, else the
                # retained 2-way fallback. None (not {}) collapses an empty or
                # unreadable baseline to the 2-way path rather than merging
                # against {} — against {} every counter's base_val is absent,
                # which silently degrades to 2-way anyway but would read as a
                # 3-way merge. This input comes from the CRASH-preserve path,
                # so a truncated or half-copied baseline is a real shape here
                # in a way it is not in the sessions-pass. Falling back to
                # 2-way merges the orphan with a stale-but-correct policy;
                # raising would abort the whole drain and strand every later
                # staged unit in the loop.
                baseline_wm = _read_staged_yaml(backend, baseline_path)
                pending_merges.append((body_wm, baseline_wm))
                summary["staged_merged"].append(unit_key)
                # : deliberately NOT tombstoned here. The tombstone is
                # the ACK the ORIGIN box reads, and the persist below is a
                # SEPARATE durable write that can fail while this drain keeps
                # going — so a disposition-time tombstone ACKs a delivery that
                # has not happened. It moves to the batch flush
                # (_flush_staged_merges) after the persist, still BEFORE the
                # delete, preserving _mark_consumed's tombstone-then-delete
                # invariant. See that docstring.
                merged_files.append(
                    (unit_key, (staged_path, hash_path, baseline_path)))
            if shadowed_triple is not None:
                merged_files.append((unit_key, shadowed_triple))
        else:
            summary["skipped"].append(unit_key)
            _mark_consumed(backend, world_staged, unit_key)
            _delete_staged(backend, staged_path, hash_path, baseline_path)
            if shadowed_triple is not None:
                _delete_staged(backend, *shadowed_triple)
        # : accumulate per-unit timing (read, parse, consume).
        t_unit_elapsed = _monotonic() - t_unit_start
        _timing = summary.setdefault("timing", {"read": 0.0, "parse": 0.0, "merge": 0.0,
                                                "flush": 0.0, "consume": 0.0})
        _timing["read"] += t_read
        _timing["parse"] += t_parse
        _timing["consume"] += t_unit_elapsed
        # : a full batch is finalized NOW (persist -> tombstone -> delete),
        # not after the whole loop, so a run killed partway keeps every finished batch.
        if len(pending_merges) >= _STAGED_FLUSH_EVERY:
            _flush_staged_merges(state_dir, reducer_wm_path, summary, backend,
                                 world_staged, pending_merges, merged_files)
    # The remainder: the last (short) batch, or the one in hand when the budget ran out.
    _flush_staged_merges(state_dir, reducer_wm_path, summary, backend, world_staged,
                         pending_merges, merged_files)
    summary["staged_remaining"] = remaining


def _completed_goal_ids(wm: dict) -> list:
    """goal_id values from a WM's `goals_completed_this_session` slot.

    Tolerates BOTH live row shapes, which is not defensive padding — the two
    coexist in the fleet today. The top-level WM slot holds dict rows
    (`{goal_id, aspiration_id, recurring, work_class, _item_ts}`, measured 372
    rows on a fleet box 2026-08-07), while the identically-named key INSIDE
    `loop_state` is an int counter and never reaches here. A bare-string row is
    accepted too because `counted_goals_this_session` — the sibling slot an
    author reaching for "the list of completed goals" is equally likely to hand
    this function — is a list of bare ids. Any other shape yields nothing rather
    than a guess.
    """
    rows = wm.get("goals_completed_this_session")
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        gid = r.get("goal_id") if isinstance(r, dict) else (r if isinstance(r, str) else None)
        if gid:
            out.append(gid)
    return out


def _stamp_merged_goal_ids(reducer_wm_path: Path, pre_ids: set, summary: dict) -> None:
    """Name the completed goals that arrived from a Body during this merge.

    THIS IS THE ONLY PLACE THE FLEET RECORDS WORKER-COMPLETION, and it exists
    because measurement showed nothing else does (g-306-198, 2026-08-07):

      * The WM rows carry no session id — union of keys over all 372 live rows
        is {goal_id, aspiration_id, recurring, work_class, _item_ts}.
      * `claimed_by` and `claimed_by_sid` are ERASED at close: 0 of 4015
        completed goals carry either, against 24 of 24 in-progress. That
        erasure is deliberate (g-115-3176 — "the stamp must not survive the
        claim it describes") and must NOT be reverted to make this easier; a
        stamp outliving its claim is how the NEXT claimer inherits a stale SID.
      * `body-manifest.yaml` records {unitKey, mindKey, env_id, role,
        reducer_sid, body_state, started_at, forked_wm_hash} — no goal list.

    So a reducer asking "which of my completed goals did a Body close?" had no
    field to read, and any downstream audit of the worker-learning lanes was
    undecidable by construction (the same shape as g-306-197's A1). The answer
    is only derivable HERE, where both sides of the merge are in hand: an id
    present in the reducer's slot AFTER the merge and absent BEFORE it came
    from a Body. Deriving it anywhere else would mean re-deriving provenance
    from an effect (e.g. "this goal has no journal entry"), which is a
    broadened criterion, not a measurement (guard-2950).

    Fail-safe direction is NO ATTRIBUTION: an unreadable reducer WM yields an
    empty list, so a plumbing fault produces zero retrospective work rather
    than a false claim that some goal was worker-completed.
    """
    seen = set(pre_ids)
    out = []
    for gid in _completed_goal_ids(_read_yaml(reducer_wm_path)):
        if gid not in seen:
            seen.add(gid)
            out.append(gid)
    summary["merged_goal_ids"] = out


def generalize_down(agent: str, project_root: Path | None = None,
                    max_passes: int = 2, budget_seconds: float | None = None) -> dict:
    """Merge every closed-pending-merge Body's WM into the reducer's WM.

    Returns a summary dict. No-op (empty merged/noop/skipped) when no
    closed-pending-merge Body exists — the dormant single-runner case.

    `merged_goal_ids` names the completed goals that arrived from a Body this
    run — see `_stamp_merged_goal_ids` for why this is the only place that can
    answer that question. It is the input to the consolidate retrospective
    sub-step (worker_retrospective.py), which runs the reducer-only lanes a
    worker Body structurally skipped.

    `budget_seconds` (g-115-15707) is a wall-clock budget for the STAGED drain: once
    it has run out no new untombstoned staged unit is taken, the batch in hand is
    still persisted and finalized, and `staged_remaining` counts the units left
    staged for the next run. The clock starts here, so the sessions-pass counts
    against it but is never cut short. A drain KILLED after it persisted a batch
    keeps that batch but never reaches `_stamp_merged_goal_ids`, and the next run's
    snapshot already holds those goals, so their ids are never reported as
    `merged_goal_ids`; a run that returns, budgeted or not, reports every batch.
    """
    deadline = None if budget_seconds is None else _monotonic() + budget_seconds
    pr = project_root or _project_root()
    adir = bm._agent_dir(pr, agent)  # validates agent name; raises on bad input
    state_dir = adir / bm._STATE_DIRNAME
    sessions_root = adir / bm._SESSIONS_DIRNAME
    reducer_wm_path = state_dir / bm._WM_FILENAME
    # Snapshot BEFORE any merge — both the sessions-pass and _consume_staged
    # write this file, so taking the "before" once here (rather than inside
    # either path) keeps the set-difference correct for both without touching
    # either one. .
    pre_goal_ids = set(_completed_goal_ids(_read_yaml(reducer_wm_path)))

    summary = {
        "agent": agent,
        "scanned": 0,
        "merged": [],
        "noop": [],
        "skipped": [],
        "staged_merged": [],
        "staged_dedup": [],  # : staged orphans skipped (already merged this run)
        "staged_deferred": [],  # : authoritative read failed transiently — retry next run
        "staged_remaining": 0,  # : untombstoned staged units a budget stop left for the next run
        "merged_goal_ids": [],  # : completed goals that arrived from a Body
        "passes": 0,
        # : per-phase seconds for the staged drain (read, parse, merge, flush, consume).
        "timing": {"read": 0.0, "parse": 0.0, "merge": 0.0, "flush": 0.0, "consume": 0.0},
    }
    # : this gate used to read `if not sessions_root.is_dir()` — a
    # purely LOCAL probe that short-circuited the entire sessions-pass on any
    # box whose local sessions/ dir is absent, which is EVERY reducer receiving
    # a worker that shipped from another box. Backend-routing _enumerate_pending
    # alone would have left it unreachable behind this line, so the two changes
    # are one fix and neither works without the other.
    backend = _get_backend()
    if not sessions_root.is_dir() and not _store_has_unit_dirs(backend, sessions_root):
        # No Body ever forked a sessions/<unitKey>/ dir HERE OR IN THE STORE ->
        # skip the sessions-pass, but still drain staged orphans: their staging
        # dir lives under session/ (not sessions/), so cleanup-stale-bindings
        # can leave staged WMs even when no sessions/ dir exists. . No
        # sessions-pass ran -> the already-merged set is empty.
        _consume_staged(state_dir, reducer_wm_path, summary, set(), deadline=deadline)
        _stamp_merged_goal_ids(reducer_wm_path, pre_goal_ids, summary)
        return summary  # nothing else to merge

    already: set = set()
    for _pass in range(max_passes):
        pending = _enumerate_pending(sessions_root, already, backend)
        if not pending:
            break
        summary["passes"] = _pass + 1
        pass_merges: list = []  # (body_wm, baseline) -- applied under the lock
        for unit_key, manifest in pending:
            summary["scanned"] += 1
            already.add(unit_key)
            body_wm_path = sessions_root / unit_key / bm._WM_FILENAME
            # : authoritative-first, matching the manifest read above.
            # A cross-box Body's WM exists ONLY in the store, so a local
            # is_file() guard here would classify every shipped leg as "never
            # forked a WM" and MARK IT MERGED — silently destroying exactly the
            # divergence this pass exists to collect.
            body_bytes, _bw_transient = _read_staged_bytes(backend, body_wm_path)
            if _bw_transient:
                # Transport error hid the store copy and no local copy exists.
                # Leave the Body PENDING (no set_state) so it retries next run —
                # consuming bytes we never saw is the one unrecoverable move.
                if unit_key not in summary["staged_deferred"]:
                    summary["staged_deferred"].append(unit_key)
                # MUST drop it from `already`: _consume_staged's Guard 1 DELETES
                # the staged copy of any unit_key in that set (correct when we
                # merged it, data loss when we did not). Dropping it also lets
                # the orphan path deliver the same divergence if it is staged.
                already.discard(unit_key)
                continue
            if body_bytes is None:
                # Manifest says pending but the Body never forked a WM file
                # (or it was reaped). Nothing to merge — close it out.
                _mark_merged(unit_key, agent, pr, manifest)
                summary["skipped"].append(unit_key)
                continue
            baseline_hash = manifest.get("forked_wm_hash")
            if baseline_hash and hashlib.sha256(body_bytes).hexdigest() == baseline_hash:
                # Body never diverged from its fork baseline -> no-op merge.
                _mark_merged(unit_key, agent, pr, manifest)
                summary["noop"].append(unit_key)
                continue
            body_wm = _safe_load(body_bytes) or {}
            if not isinstance(body_wm, dict):
                _mark_merged(unit_key, agent, pr, manifest)
                summary["skipped"].append(unit_key)
                continue
            # 3-way delta (): load the fork-time baseline if preserved
            # so numeric counters merge by their net divergence from the common
            # ancestor, not a 2-way SUM that double-counts the shared baseline.
            # Absent baseline -> None -> 2-way fallback (backward-compatible).
            # : authoritative-first like the manifest and WM reads.
            # Absent everywhere -> None -> the retained 2-way fallback, so a
            # cross-box leg degrades exactly as a local one always has.
            baseline = _read_staged_yaml(
                backend, sessions_root / unit_key / bm._BASELINE_FILENAME)
            pass_merges.append((body_wm, baseline))
            # NOTE: _mark_merged still precedes the WM write, exactly as before
            # . That ordering is PRE-EXISTING (a failed write would
            # leave units marked merged with their content unwritten) and is
            # deliberately not altered here -- a different defect from the lost
            # update this remedy closes, and folding it in would put an untested
            # state-machine change inside a locking fix.
            _mark_merged(unit_key, agent, pr, manifest)
            summary["merged"].append(unit_key)
        if pass_merges:
            # : same one-lock read->merge->write as _consume_staged,
            # for the same reason -- the loop above does per-unit store I/O, so
            # a pre-loop WM read is stale at write time and reverts a concurrent
            # daemon set. Store I/O stays outside the lock (see _consume_staged
            # for the stale_seconds argument).
            # : same archive-before-delete wiring as _consume_staged,
            # for the same reason -- this is the lane the 10 cross-box staged
            # units actually arrive through.
            _journal = _capture_eviction_journal(state_dir)
            _journal.parent.mkdir(parents=True, exist_ok=True)

            def _archive_victim(slot_name, victim):
                return wm.archive_evicted_capture_local(
                    _journal, slot_name, victim, "generalize_down_array_limit")

            with wm.wm_lock_for(reducer_wm_path):
                reducer_wm = _read_yaml(reducer_wm_path)
                for _body_wm, _baseline in pass_merges:
                    reducer_wm = merge_wm(reducer_wm, _body_wm, _baseline,
                                          archive_victim=_archive_victim)
                _write_yaml_atomic(reducer_wm_path, reducer_wm)  # copy-back
            _archived = _drain_capture_eviction_journal(_journal, state_dir.parent)
            summary.setdefault("capture_eviction_archive", []).append(_archived)

    # /: drain staged orphans, skipping any unit_key already
    # merged in the sessions-pass above (the concurrent-double-merge guard).
    _consume_staged(state_dir, reducer_wm_path, summary, already, deadline=deadline)
    _stamp_merged_goal_ids(reducer_wm_path, pre_goal_ids, summary)
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    gd = sub.add_parser("generalize-down")
    gd.add_argument("--agent", required=True)
    gd.add_argument("--output", default="json", choices=["json", "text"])
    gd.add_argument("--budget-seconds", type=float, default=None,
                    help="stop taking new staged units after this many seconds; the batch in "
                         "hand is still finalized, so a run can overrun by one batch")
    args = parser.parse_args(argv)

    try:
        if args.cmd == "generalize-down":
            summary = generalize_down(args.agent, budget_seconds=args.budget_seconds)
            if args.output == "json":
                print(json.dumps(summary))
            else:
                timing = summary.get("timing", {})
                print(
                    f"generalize-down {args.agent}: "
                    f"{len(summary['merged'])} merged, {len(summary['noop'])} noop, "
                    f"{len(summary['skipped'])} skipped (scanned {summary['scanned']})"
                    + (f", {summary['staged_remaining']} staged remaining"
                       if summary["staged_remaining"] else "")
                    + (f" | timing: read {timing.get('read', 0.0):.2f}s, "
                       f"parse {timing.get('parse', 0.0):.2f}s, "
                       f"merge {timing.get('merge', 0.0):.2f}s, "
                       f"flush {timing.get('flush', 0.0):.2f}s, "
                       f"consume {timing.get('consume', 0.0):.2f}s"
                       if timing.get("read", 0) or timing.get("parse", 0)
                       or timing.get("merge", 0) or timing.get("flush", 0)
                       or timing.get("consume", 0) else "")
                )
    except (ValueError, FileNotFoundError) as e:
        print(f"body-merge: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"body-merge: io failed: {e}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
