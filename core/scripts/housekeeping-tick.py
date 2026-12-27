#!/usr/bin/env python3
"""housekeeping-tick.py — per-box cadence tick for the temp-store purge +
harness-scratchpad GC (P1 of the 2026-08-21 cleanup plan; user directive:
"we need to add clean up of both temp and scratch pad").

WHAT MOVED, AND WHAT DID NOT (cold-snapshot-tick precedent, g-115-5279): this
moves the mechanical purge's TRIGGER off the goal scorer — which ranks
janitorial work last BY DESIGN, the measured root cause of the whole backlog
(g-115-3319: the open drain goal ranked #120 of 151 for weeks while pressure
grew 18x; 14 drains completed Jun-Jul, then the lane starved). Nothing about
WHAT deletes changed: `temp-drain-purge.sh` and its guards and lanes are
untouched — only the thing that decides WHEN it runs. Since 2026-10-05 the
purge deletes only what a review decided (temp_decisions.py), so an armed tick
executes reviewed discards and never decides one. The LLM drain (/drain-temp)
stays goal-driven: deciding needs a mind; executing a recorded decision does not.

PER-BOX + PER-BOUND-AGENT, deliberately. Read the cadence comment on the
iteration-close siblings before copying either pattern: cold-snapshot's stamp
is fleet-shared because N snapshots waste N-1 uploads; a temp store is the
OPPOSITE — it lives on the box that runs its agent, so a world-scoped
recurring goal (claimed once fleet-wide per firing) can never keep every box
clean. Same reasoning as agent-watchdog / monitor-tick.

SHADOW MODE (the arming gate). `housekeeping_tick.shadow: true` in
core/config/aspirations.yaml ships ON: Lane A runs `--dry-run`, Lane B only
reports, and every tick logs a full would-delete record. Flipping shadow to
false is a deliberate operator action taken AFTER reviewing
core/logs/housekeeping-<agent>.jsonl — never a default.

LANES
  A  `temp-drain-purge.sh` for the BOUND agent (--dry-run under shadow).
     `citation_lookup` or `decisions_lookup` != "ok", or `deletion_log` ==
     "failed" ⇒ verdict DEGRADED — recorded, WARNed, and in
     armed mode ONE deduped Investigate filed. A degraded run NEVER records as
     clean: the purge's own header says a low would_purge under a failed
     lookup is "unmeasured, not clean" (guard-2298 silent-zero class), and a
     tick that logged it as ok would be exactly that class with a cadence.
  B  harness scratchpad GC (<system-temp>/claude-<uid>, else the older
     <system-temp>/claude — the surface measured
     2026-08-21 at 2,192 project dirs, oldest 2025-12-17, no cleaner at any
     horizon). Three sub-passes, risk-graded:
       (1) recursively-EMPTY project dirs idle past
           scratch_empty_project_age_days → remove (zero content, zero loss);
       (2) THIS project's session dirs whose entire tree is idle past
           scratch_session_age_days → remove, UNLESS a top-level RECEIPT.*
           (temp-drain-purge Lane 3's preservation idiom) or the SID appears
           in a durable store (the temp-citation-ratchet protection extended
           to the one deletion surface it never covered — without this, Lane B
           would be a deletion lane with no citation guard). A LIVE session
           can never match: its tree always carries fresh mtimes.
       (3) other projects' NON-empty dirs: REPORT-ONLY — their layout is not
           this framework's to judge.
     Citation blob unreadable ⇒ sub-pass (2) SKIPS entirely (fail-closed,
     mirroring Lane 2's cited-set-unknown policy in the purge).
  C  report-only recursive census of every agents/*/temp present locally —
     the telemetry the depth-1 pressure metric cannot see (g-115-3773: the
     signal saw 6.6% of alpha's store), gathered BEFORE that metric is
     redesigned (P3) so the redesign starts from measured shapes. Census only:
     Lane A purges ONLY the bound agent; another agent's local tree may be a
     stale mirror of a store whose real home is another box (guard-980).
  D  harness transcript archive — copies BOTH harness transcript trees to the
     storage backend (core/scripts/transcript_archive.py). NOT gated by
     `shadow`: shadow arms DELETERS, and this lane only copies (see the
     docstring on run_lane_d). Self-throttled on its own sub-stamp at
     transcript_archive_interval_hours (default 12 — the owner's 1-2x/day);
     set that key to 0 to turn the archiver off. Gated by TWO stamps: that
     per-binding one (primary) and a MACHINE stamp in core/logs/, because the
     archive's effect is per machine (g-374-79).
  F  this machine's stale-process report, and one reap: the scanner's
     `reap-orphans` subcommand, never `scan --auto-kill`. It stops only console
     helpers that nothing live uses (owner approval 2026-12-15) and has its own
     switch, stale_reap_confident_orphans; with that off it runs `report` and
     kills nothing. NOT gated by `shadow`. Gated by the MACHINE stamp alone at
     stale_scan_interval_hours (default 6; 0 turns it off), because a process
     table belongs to the box. Its consumer is `--stale-notice`, which
     sessionstart-orchestrator prints when the box's latest report lists
     candidates (see the docstring on run_lane_f).
  G  this machine's machine-local stores: `jsonl-hygiene.sh sweep --machine-local
     --apply`, the registry's own policy over the stores only this box holds.
     It WRITES, and it is NOT gated by `shadow` (the docstring on run_lane_g says
     why). Gated by the MACHINE stamp alone at local_store_sweep_interval_hours
     (default 24; 0 turns it off).
  R  stale temp items of EVERY agent whose main session runs on ANOTHER machine
     (`temp-stale-archive.py --apply`; owner approval 2026-12-13, g-353-13724).
     The temp review runs only where an agent's main session runs, so nothing else
     ever reviews them. Items no review has decided, untouched for 7 days, held by
     no running process, cited by no durable record and holding no git work are
     renamed into core/logs/temp-archive/<agent>/<run>/ behind a RECEIPT.md,
     verified file by file, and logged as "moved" in the agent's decision log. It
     deletes nothing and nothing expires the archive: the items were already this
     machine's only copy (guard-8022). NOT gated by `shadow`, which holds back
     deleters: the MACHINE stamp alone at temp_stale_archive_interval_hours
     (default 24; 0 turns it off).
  S  session scratch for EVERY agent on this machine (`session-scratch-sweep.py
     --all-agents --apply`; user directives 2026-11-09 "one temp home" and
     2026-12-12 "no scratch files left behind"). Entries in temp/scratch/<SID>/
     and in the two retired homes, untouched for 14 days (a read counts as a
     touch, a .pin-<name> file keeps one: g-378-18312), move to a graveyard and
     are deleted 7 days later; cited ones are copied into a box-local archive
     first, which is deleted after 30 days. Age alone left 350 GiB on 24 boxes
     (g-378-19263): a marked rebuildable copy goes after 1 idle day, and an agent
     over its 10 GiB budget loses its largest entries idle 3 days. It deletes and
     is NOT gated by
     `shadow`: it has its own switch, the MACHINE stamp at
     scratch_sweep_interval_hours (default 12; 0 turns it off), because shadow
     ships true on every box, and a lane gated by it never applied on 27 of the
     32 machines probed (the docstring on run_lane_s says why that is safe). Lane X's scratch-retire-* tombs are
     deleted by the same sweep after scratch_retire_tomb_keep_days (default 0: left alone, guard-1301).
  X  temp/scratch-archive-* folders of EVERY agent on this machine, past the
     retention age (`scratch-archive-retire.py --apply --older-than-days
     <scratch_archive_retire_age_days>`, default 30; g-378-18297, owner
     directive 2026-12-12 "no scratch files left behind unswept"). Each folder
     older than the age moves into the scratch graveyard behind a tombstone
     receipt OUTSIDE temp/, cited or unverifiable ones refused (fail closed);
     younger ones are refused-young and retried on a later run. It is a
     move-aside, never a hard delete, and is NOT gated by `shadow` (lane S's
     reason); the MACHINE stamp at scratch_archive_retire_interval_hours
     (default 24; 0 turns it off) is its only switch.
  T  throwaway agent dirs that tests left under the agents root (g-115-9955): a
     dir there with no self.md whose name marks a test throwaway (a leading "_",
     the convention every live creator follows, or a legacy name), untouched for
     throwaway_agent_dir_age_days (default 3; 0 turns it off) and holding no file
     git tracks. Each is copied into core/logs/graveyard/agents/<stamp>-.../ with
     a RECEIPT.json beside the copies, and is removed only after
     destructive_op_gate.verify_archive, the proof the Bash gate demands, passes
     for it. It deletes and is NOT gated by `shadow`, for lane W's reason. Any
     other dir without a self.md is reported and never touched.
  O  temp orphan archive (temp-orphan-archive.py --all-agents --apply): the temp review
     runs only where an agent's MAIN session runs; a box with no runner claim never uploads
     temp/ (owncloud_sync sweep owned-prune), so the local copy is the only one. Week-old
     pending items are copied to a box-local archive, verified (sha256/count/bytes), and
     only then removed from temp/ -- a MOVE, never a hard delete; the archive has NO EXPIRY.
     The claim guard inside the script decides whether THIS box may act at all (live-claims
     provenance; this box holds no claim; another machine runs it; backend not local). It
     deletes (as a move) and is NOT gated by `shadow`, for lane S's reason: it has its own
     switch, temp_orphan_archive_interval_hours (default 24; 0 turns it off). (g-353-13724.)
  W  working-memory temps for the BOUND agent (wm_temp_hygiene.py sweep --apply): the
     per-writer temps (working-memory.yaml.<8 chars>.tmp) that a writer killed mid-dump
     (SIGTERM, SIGKILL) leaves in its session dirs, at least wm_temp_sweep_age_minutes
     (default 120) old, each archived behind a RECEIPT.json, verified, then removed. It
     deletes and is NOT gated by `shadow`, for lane G's reason: shadow ships true on every
     box, so a gated lane would leave the orphan where it is, and the sweep archives first
     and removes a temp only while it still matches its archive (g-115-15985). Runs on every
     executed tick; the age key set to 0 turns it off.
  L  report-only leak census: files written recently where session scratch may
     no longer land (any agent's sessions/<SID>/scratch/ and session/scratch/ on
     this box, and this project's harness scratchpads). A count files ONE
     deduped Investigate, in shadow too. scratch_leak_window_hours (default 24;
     0 turns it off).
  M  future-clock scan (future-clock-scan.py): the bound agent's execution diary
     and the grooming ledger's evidence notes written in the last
     future_clock_window_hours (default 24; 0 turns it off) are scanned for a
     clock time typed shortly after the row's own timestamp. A flag files ONE
     deduped Investigate PER FEED carrying that feed's rows, in shadow too, because
     filing deletes nothing: the diary's under a key naming the box, the ledger's
     (one store every box scans) under one key naming none (g-115-16837); the
     record's lane_m block carries rows scanned and flagged per feed.

One JSONL record per EXECUTED tick → core/logs/housekeeping-<agent>.jsonl
(not-due ticks write nothing). Self-gating via
<agent>/session/housekeeping-tick-state.json (monitor-tick's sibling file)
when bound, and via core/logs/housekeeping-tick-state-unbound.json — one
BOX-LOCAL stamp, per machine — when AGENT_DIR is unset. The unbound branch
is not a nicety: until 2026-09-17 it was `return None`, which made every
interval gate in this file disengage on the unbound path (g-358-179).
Two callers, one interval: iteration-close productivity-check (autonomous
boxes) and sessionstart-orchestrator (assistant boxes — this box's whole
backlog accrued because it never reaches iteration-close). A lost stamp race
between simultaneous session starts double-runs an idempotent dry-run/find —
harmless, accepted, documented. The MACHINE stamp of lanes D, F and G,
core/logs/housekeeping-tick-machine-state.json, is a third file: box-local,
gitignored, read by bound and unbound callers alike (see _machine_state_path).

FAIL-OPEN at every layer; the CLI always exits 0. Guards honored: guard-580
(bash via _runtime_bash.bash_cmd), guard-420 (tolerant timestamp parse),
guard-487/read_any (dedup fails CLOSED when queues unreadable), guard-1039
(tests inject every path/runner — see test_housekeeping_tick.py).

Usage:
  --tick [--source X]   decide; if due: stamp state, spawn --run DETACHED,
                        exit immediately (hook/loop callers — never waits)
  --run  [--source X]   execute lanes synchronously + append the record
  --force               with --tick: bypass the interval gate (manual)
  --dry-run             with --tick: report the decision only; no stamp, no spawn
  --stale-notice        print this machine's stale-process notice when its
                        latest report lists candidates; print nothing otherwise
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
# NOT dead, despite no call site since  routed Lane B's base to
# _node_tmpdir(): test_housekeeping_tick.py patches `HK.tempfile` (the
# gettempdir tripwire in _default_root_env) and loads a mutated copy of this
# file whose pre-fix form calls tempfile.gettempdir(). Dropping this import
# fails those tests with AttributeError/NameError, not with a clean signal.
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

PROJECT_ROOT = SCRIPT_DIR.parent.parent

try:
    from _paths import AGENT_DIR, CORE_ROOT, SESSION_DIRNAME, SESSIONS_DIRNAME, WORLD_DIR, agents_root
    from _escalation_target import resolve as _resolve_asp, source_flag as _asp_source
    ASP_ID, _ASP_VIA = _resolve_asp(CORE_ROOT, WORLD_DIR, AGENT_DIR)
    ASP_SOURCE = _asp_source(ASP_ID, WORLD_DIR, AGENT_DIR)
except Exception:                                    # satellite / test boxes
    AGENT_DIR = WORLD_DIR = None
    SESSION_DIRNAME = SESSIONS_DIRNAME = None
    agents_root = None
    ASP_ID, _ASP_VIA, ASP_SOURCE = "asp-115", "fallback:import-failed", "world"

from _dt import parse_naive_iso  # shared tolerant naive-ISO parse ()
from _fresh_read import read_text_for_membership
import temp_decisions  # is_receipted_dir: the one receipt predicate ()

ORIGIN_SIGNAL = "investigate:housekeeping-tick"
SKIP_STREAK_ORIGIN_SIGNAL = "investigate:housekeeping-tick-skip-streak"
MIND_SEED_STALE_ORIGIN_SIGNAL = "investigate:housekeeping-tick-mind-seed-stale"
SCRATCH_LEAK_ORIGIN_SIGNAL = "investigate:housekeeping-tick-scratch-leak"
FUTURE_CLOCK_ORIGIN_SIGNAL = "investigate:housekeeping-tick-future-clock"
FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL = "investigate:housekeeping-tick-future-clock-ledger"
# Four of the six keys are about ONE BOX (its purge, its ledger, its dirs, its diary), so those file under
# a box-qualified key (_box_signal, ). The mind-seed key and the lane M ledger key are facts about
# the fleet and stay bare: the grooming ledger is one store every box scans, so a row seen by N boxes is ONE
# finding ().
# The string-valued keys a lane uses to say it did NOT do its work, and why.
SKIP_REASON_KEYS = ("skipped", "sessions_skipped")
DEDUP_HOURS = 48
# An allow-list, so an unknown status files rather than suppresses (rb-4350).
OPEN_STATUSES = ("pending", "in-progress", "blocked")
LANE_A_TIMEOUT = int(os.environ.get("HK_LANE_A_TIMEOUT") or 300)
LANE_D_TIMEOUT = int(os.environ.get("HK_LANE_D_TIMEOUT") or 1800)
LANE_E_TIMEOUT = int(os.environ.get("HK_LANE_E_TIMEOUT") or 120)
# The scanner's report ran 50.8 s over 283 processes on a Windows box (2026-11-05).
LANE_F_TIMEOUT = int(os.environ.get("HK_LANE_F_TIMEOUT") or 300)
LANE_F_LOCK_NAME = "stale-scan.lock"
LANE_G_TIMEOUT = int(os.environ.get("HK_LANE_G_TIMEOUT") or 600)
# Lane S reads the whole citation corpus and walks every scratch root on the box; the
# sweep itself starts no new entry after LANE_S_TIMEOUT - 300 s (its --time-budget-s).
LANE_S_TIMEOUT = int(os.environ.get("HK_LANE_S_TIMEOUT") or 1800)
# Lane O (temp orphan archive). The scan reads the claim table once and walks every
# agent temp/; the apply phase gets at least MIN_APPLY_S (60 s) after the scan.
LANE_O_TIMEOUT = int(os.environ.get("HK_LANE_O_TIMEOUT") or 900)
# The tick's own lane lock. It must NOT be temp-archive.lock: temp-orphan-archive.py
# --apply takes that file itself (core/logs/temp-archive.lock, beside the machine
# stamps), so holding it here made every run refuse "lock-held" (rc 3).
LANE_O_LOCK_NAME = "temp-orphan-archive-lane.lock"
# Lane R reads the citation corpus once and walks every agent's temp/; the script starts no new
# item after LANE_R_TIMEOUT - 300 s (its --time-budget-s), or up to 120 s later when its census ran long.
LANE_R_TIMEOUT = int(os.environ.get("HK_LANE_R_TIMEOUT") or 1800)
LANE_W_TIMEOUT = int(os.environ.get("HK_LANE_W_TIMEOUT") or 600)
# Lane X reads the citation corpus once per agent (scratch-archive-retire.py); each
# agent's archives are small relative to the sweep's, so the timeout stays moderate.
LANE_X_TIMEOUT = int(os.environ.get("HK_LANE_X_TIMEOUT") or 900)
# Lane S's lock, beside the machine stamps: one sweep of a machine at a time.
LANE_S_LOCK_NAME = "scratch-sweep.lock"
# Lane R's lock, beside it: one temp archive run of a machine at a time.
LANE_R_LOCK_NAME = "temp-stale-archive.lock"
# Lane X's lock, beside it: one scratch-archive retirement run of a machine at a time.
LANE_X_LOCK_NAME = "scratch-archive-retire.lock"
# The MACHINE-scoped last-fire stamps of lanes D, F, G, R and S (); see
# _machine_state_path.
MACHINE_STATE_NAME = "housekeeping-tick-machine-state.json"
# Lane F's evidence: the scanner appends one record per run here, box-local.
STALE_REPORT_NAME = "stale-scanner-report.jsonl"
# Lane T. A test names its throwaway agent dir with a leading "_" (every live
# creator does, and the daemon's root resolver skips the prefix the same way,
# mind_api/src/__main__.py, ).
# The two bare names are residue from tests that no longer create them.
THROWAWAY_PREFIX = "_"
LEGACY_THROWAWAY_NAMES = ("test-agent", "dbg-attr-agent")
# Outside the agents root and every synced tree, gitignored, purged by nothing:
# the archive cannot die with the delete (archive-before-delete step 3).
THROWAWAY_GRAVEYARD_REL = ("core", "logs", "graveyard", "agents")
# A fixture dir holds a handful of files; anything bigger is not left to a tick.
LANE_T_MAX_DIRS = 50
LANE_T_MAX_FILES = 2000
LANE_T_MAX_BYTES = 50 * 1024 * 1024
# The notice ignores an older report: the scanner's own freshness window.
STALE_NOTICE_MAX_AGE_HOURS = 24

DEFAULTS = {
    "interval_hours": 6,
    "shadow": True,
    "scratch_session_age_days": 14,
    "scratch_empty_project_age_days": 30,
    "transcript_archive_interval_hours": 12,
    # Lane E. 24h against the detector's own 72h staleness threshold, so a
    # freeze is caught inside one window rather than at its edge ().
    # 0 disables the lane, the same off-switch shape lane D uses.
    "mind_seed_freshness_interval_hours": 24,
    # Lane F. This machine's stale-process report, once per window per BOX.
    # 0 disables, the same off-switch shape lanes D and E use.
    "stale_scan_interval_hours": 6,
    # Lane F's one reap: console helpers a dead parent left, on a console no live
    # process uses, stopped gracefully after a second reading of the process table
    # (owner approval 2026-12-15). It has THIS switch, not `shadow`, as lane S has
    # its own. False: the lane reports and stops nothing.
    "stale_reap_confident_orphans": True,
    # Lane G. This machine's machine-local stores, once per window per BOX.
    # 0 disables, the same off-switch shape lanes D, E and F use.
    "local_store_sweep_interval_hours": 24,
    # Lane S. This machine's session scratch, every agent on it, once per window per BOX. It moves
    # entries idle for 14 days aside, and it has THIS switch, not `shadow` (owner directive
    # 2026-12-12). 0 disables, the same off-switch shape lanes D-G and W use.
    "scratch_sweep_interval_hours": 12,
    # Lane R. This machine's stale temp items of agents whose main session runs on another machine,
    # once per window per BOX: moved into a box-local archive, never deleted ().
    # 0 disables, the same off-switch shape lanes D-G and S use.
    "temp_stale_archive_interval_hours": 24,
    # Lane X. This machine's temp/scratch-archive-* folders of EVERY agent, once per window per BOX:
    # those older than scratch_archive_retire_age_days move into the graveyard behind a tombstone
    # receipt (, owner directive 2026-12-12). 0 disables, the same off-switch shape
    # lanes D-G, S and R use.
    "scratch_archive_retire_interval_hours": 24,
    "scratch_archive_retire_age_days": 30,
    # Lane S. A scratch-retire-* tomb (lane X's) is deleted from the graveyard this many days after the time in its
    # name, by the sweep that deletes scratch-sweep-* runs (passed as --retire-tomb-days). 0 leaves tombs alone: it
    # ships OFF because the deletion lands with a restore positive control still owed on a real tomb (guard-1301,
    # ).
    "scratch_retire_tomb_keep_days": 0,
    # Lane W. Working-memory temps this many minutes old or older, in the bound agent's dirs, are
    # archived and removed on every executed tick. 0 disables, the same off-switch shape lanes D-G use.
    "wm_temp_sweep_age_minutes": 120,
    # Lane O. This machine's week-old orphan temp items, every agent on it, once per window per BOX.
    # It copies, verifies, then removes, so it deletes (as a MOVE, never a hard delete) and is NOT gated
    # by `shadow`: it has its own switch, the MACHINE stamp at temp_orphan_archive_interval_hours
    # (default 24; 0 turns it off). The claim guard inside the script decides whether this box may act
    # at all: a box with no claim for an agent while another machine runs it.
    "temp_orphan_archive_interval_hours": 24,
    # Lane T. Throwaway agent dirs untouched this many days are archived and removed on every
    # executed tick. 0 disables, the same off-switch shape lanes D-G and W use.
    "throwaway_agent_dir_age_days": 3,
    # A lane whose skip reason is identical on this many consecutive records
    # is flagged (). 0 disables.
    "skip_streak_ticks": 20,
    # Lane L. Files written to a retired scratch home within this many hours
    # count as a leak. 0 disables.
    "scratch_leak_window_hours": 24,
    # Lane M. Diary rows and grooming-ledger notes written within this many hours are scanned for a
    # clock time typed shortly after the row's own timestamp. A flag files ONE deduped Investigate.
    # 0 disables.
    "future_clock_window_hours": 24,
}


# ── config / state ──────────────────────────────────────────────────────────

def load_config(config_path: Path | None = None) -> dict | None:
    """The housekeeping_tick block from aspirations.yaml, or None ⇒ inert.

    Inert-if-missing is the natural-gate idiom (monitor-probes precedent,
    guard-348): a promoted box whose config lags its scripts must do nothing
    rather than guess at intervals — and must say so once on stderr.
    """
    p = config_path or (SCRIPT_DIR.parent / "config" / "aspirations.yaml")
    try:
        from _yaml_load import safe_load as _safe_load
        cfg = (_safe_load(p.read_text(encoding="utf-8")) or {}).get(
            "housekeeping_tick")
    except Exception as exc:
        print(f"[housekeeping-tick] config unreadable ({exc}) — inert", file=sys.stderr)
        return None
    if not isinstance(cfg, dict):
        print("[housekeeping-tick] aspirations.yaml has no housekeeping_tick "
              "block — inert (natural gate)", file=sys.stderr)
        return None
    merged = dict(DEFAULTS)
    merged.update({k: v for k, v in cfg.items() if v is not None})
    return merged


def _state_path() -> Path:
    env = os.environ.get("HK_STATE_PATH")
    if env:
        return Path(env)
    if AGENT_DIR:
        return Path(AGENT_DIR) / "session" / "housekeeping-tick-state.json"
    # UNBOUND TICK — a BOX-LOCAL stamp, never None. Returning None here made
    # load_state() answer {} and save_state() a silent no-op, so EVERY interval
    # gate this file owns disengaged on the unbound path at once — THREE, not
    # the two the filing goal named: do_tick's `interval_hours`, Lane D's
    # `transcript_archive_interval_hours`, and Lane E's
    # `mind_seed_freshness_interval_hours` (measured on a fleet box closing
    #  — the post-fix stamp carries all three keys). Nothing errored:
    # an ungated tick is byte-identical to a due one, which is why a
    # gate-by-gate audit would have missed it and a stamp-file read finds it
    # in one look. Measured on another fleet box over 2026-09-16T11:42..09-17T11:42:
    # 57 executed unbound ticks, lane_d on all 57, re-PUTting the one growing
    # transcript for 8,109,400,693 bytes; the BOUND path on the SAME box ran
    # lane_d twice and returned not-due twice. sessionstart-orchestrator.sh
    # Step 2.7 spawns exactly this shape and its own comment claims the 6h
    # self-gating that this line withheld.
    #
    # PER-MACHINE, and that is the correct scope rather than a convenience:
    # Lane D archives transcripts/<machine>/, so its effect is a property of
    # the BOX, while even the bound stamp above is per-AGENT — an N-agent box
    # still archives up to N times per interval (guard-2585, guard-6523). The
    # unbound lane is the one place the stamp can match the effect exactly.
    # core/logs/ is gitignored and outside every governed root, so this stays
    # box-local and is never synced (guard-599 — persistent state does not
    # belong under an ephemeral agent dir either).
    #
    # Deliberately NOT resolved through the agent fall-through: on a
    # multi-agent box that would bind an unbound tick to whichever agent dir
    # sorts first, silently (guard-4048). Absolute by construction via
    # SCRIPT_DIR (guard-552); the filename names the fallback so it can never
    # be misread as the bound file (guard-2586). Mirrors _log_path()'s
    # `housekeeping-unbound.jsonl` so the stamp sits beside the log it gates.
    return SCRIPT_DIR.parent / "logs" / "housekeeping-tick-state-unbound.json"


def _machine_state_path(state_path: Path | None = None) -> Path:
    """The MACHINE-scoped last-fire stamps of lanes D, F, G, R and S. Never None, never synced.

    Lane D archives transcripts/<machine>/, so its effect is a property of the
    BOX. `_state_path()` cannot gate it alone: it is per AGENT when bound and
    per box only when unbound, so the several clocks of one box (each agent's
    bound clock plus the unbound one) each archived once per interval
    (g-374-79). That stamp stays the PRIMARY gate; this is the additional layer
    at the effect's own scope, read by every caller shape (guard-718, guard-6523).

    core/logs/ is gitignored and outside every governed root, so the stamp is
    box-local: a SHARED stamp gating a BOX-LOCAL effect is satisfied by any one
    box and never fires on the rest (guard-2585). Absolute via SCRIPT_DIR
    (guard-552).

    An overridden per-binding stamp (explicit `state_path`, else HK_STATE_PATH)
    pins this one beside it, so a test or operator that redirects the one can
    never write the real other. Lane E deliberately does not use it: its
    docstring makes that lane per-box and redundant on purpose. Lane F keeps
    its own key here, `last_stale_scan`, as its ONLY gate: a process table
    belongs to the machine (rb-11211: the shared file lists every gate on it).
    Lane G does the same with `last_local_store_sweep`, lane S with `last_scratch_sweep`, and
    lane R with `last_temp_stale_archive`.
    """
    pinned = state_path
    if pinned is None and os.environ.get("HK_STATE_PATH"):
        pinned = Path(os.environ["HK_STATE_PATH"])
    if pinned is not None:
        return pinned.with_name(MACHINE_STATE_NAME)
    return SCRIPT_DIR.parent / "logs" / MACHINE_STATE_NAME


def load_state(p: Path | None) -> dict:
    try:
        if p and p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def save_state(p: Path | None, state: dict) -> None:
    """Atomic tmp+replace, the monitor-tick save_state idiom."""
    if not p:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(p)
    except Exception as exc:
        print(f"[housekeeping-tick] state save failed: {exc}", file=sys.stderr)


def is_due(state: dict, interval_hours: float, now: _dt.datetime | None = None) -> bool:
    now = now or _dt.datetime.now()
    last = state.get("last_run")
    if not last:
        return True
    try:
        parsed = parse_naive_iso(str(last))
        if parsed is None:
            return True
        return (now - parsed).total_seconds() >= interval_hours * 3600
    except Exception:
        return True     # unreadable stamp — run rather than wedge forever


# ── Lane A: bound-agent temp purge ──────────────────────────────────────────

def run_lane_a(shadow: bool, purge_cmd: list[str] | None = None) -> dict:
    """Invoke temp-drain-purge.sh; classify its JSON. Never raises."""
    try:
        if purge_cmd is None:
            from _runtime_bash import bash_cmd          # guard-580
            script = (SCRIPT_DIR / "temp-drain-purge.sh").as_posix()
            purge_cmd = bash_cmd(script, *(("--dry-run",) if shadow else ()))
        proc = subprocess.run(purge_cmd, capture_output=True, text=True,
                              timeout=LANE_A_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return {"verdict": "timeout", "timeout_s": LANE_A_TIMEOUT}
    except Exception as exc:
        return {"verdict": "spawn-error", "error": str(exc)[:200]}
    if proc.returncode != 0:
        return {"verdict": "purge-error", "rc": proc.returncode,
                "stderr": (proc.stderr or "").strip()[-400:]}
    try:
        data = json.loads((proc.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return {"verdict": "purge-error", "rc": 0,
                "note": "unparseable stdout", "head": (proc.stdout or "")[:200]}
    keep = {k: data.get(k) for k in (
        "purged", "would_purge", "drained_gc_purged", "drained_gc_would_purge",
        "stray_purged", "stray_would_purge", "stray_preserved_git",
        "unmanaged_dotfiles", "decisions_lookup", "citation_lookup",
        "deletions_logged", "deletion_log", "dry_run", "temp_dir")}
    keep["files"] = (data.get("files") or [])[:50]
    keep["stray_dirs"] = (data.get("stray_dirs") or [])[:50]
    keep["stray_preserved_git_dirs"] = data.get("stray_preserved_git_dirs") or []
    # THE LOAD-BEARING CLASSIFICATION: a failed citation or decision lookup
    # means Lanes 1 and 3 deleted nothing (and a failed citation lookup skips
    # Lane 2) — the numbers above are UNMEASURED, not clean. A failed deletion
    # log means files went with no record of why. This verdict is what stops
    # either being logged as ok.
    keep["verdict"] = ("ok" if keep.get("citation_lookup") == "ok"
                       and keep.get("decisions_lookup") == "ok"
                       and keep.get("deletion_log") != "failed" else "degraded")
    return keep


# ── Lane B: harness scratchpad GC ───────────────────────────────────────────

def _tree_stats(d: Path) -> tuple[int, int, float]:
    """(file_count, total_bytes, max_mtime) over d's whole tree, incl. d."""
    files = 0
    total = 0
    try:
        newest = d.stat().st_mtime
    except OSError:
        newest = 0.0
    for root, dirs, names in os.walk(d, onerror=lambda e: None):
        for n in names:
            fp = os.path.join(root, n)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            files += 1
            total += st.st_size
            newest = max(newest, st.st_mtime)
        for sub in dirs:
            try:
                newest = max(newest, os.stat(os.path.join(root, sub)).st_mtime)
            except OSError:
                continue
    return files, total, newest


def build_cited_blob(world_dir=None, agents_root_fn=None) -> str | None:
    """Concatenated text of the durable stores Lane B checks SIDs against.

    None ⇒ NOTHING was readable ⇒ the caller must SKIP session-dir deletion
    (fail-closed — 'unknown' and 'nothing cited' must not render identically
    when the consumer deletes on the answer; the purge's Lane 2 policy).
    """
    wd = world_dir if world_dir is not None else WORLD_DIR
    chunks: list[str] = []
    read_any = False
    if wd:
        for name in ("aspirations.jsonl", "reasoning-bank.jsonl", "guardrails.jsonl"):
            try:
                chunks.append((Path(wd) / name).read_text(encoding="utf-8", errors="replace"))
                read_any = True
            except OSError:
                continue
    ar = agents_root_fn if agents_root_fn is not None else agents_root
    if ar is not None:
        try:
            for conf in sorted(Path(ar()).glob("*/experience.jsonl")):
                # BOTH copies when they diverge (), not the store alone
                # (). A peer's mirror can lag the store with no refresh
                # able to move it, so a SID cited only in the missing tail reads
                # as uncited and the dir is deleted. But experience.jsonl is
                # REWRITTEN by the store, not only appended, so the mirror can
                # equally hold lines the store lacks — store-wins dropped those.
                # This blob is consumed by `x in blob`, where duplicate text is
                # inert and a missing line is destructive, so the union is the
                # safe read here. Counting readers must NOT use it; see
                # _fresh_read.read_text_for_membership.
                try:
                    chunks.append(read_text_for_membership(conf, label="housekeeping-tick"))
                    read_any = True
                except OSError:
                    continue
        except Exception:
            pass
    return "".join(chunks) if read_any else None


def project_slug(root: Path | None = None) -> str:
    """This project's scratchpad dir name: each [:\\/] char → '-'.

    Verified against the live layout (a Windows drive path C:\\a\\b maps to
    C--a-b, the observed scratchpad dir shape; POSIX /home/x/repo maps to
    -home-x-repo). Existence is still checked before use — a slug-scheme
    drift makes Lane B report project-dir-not-found, never guess.
    """
    return re.sub(r"[:\\/]+", lambda m: "-" * len(m.group()), str(root or PROJECT_ROOT))


def _node_tmpdir() -> str:
    """The OS temp dir the way Node's `os.tmpdir()` resolves it ().

    NOT `tempfile.gettempdir()`, and the difference is not cosmetic. Lane B
    sweeps a root the HARNESS created, and the harness is Node -- so the only
    correct base is the one Node would have picked. Python's resolver differs
    from Node's on BOTH axes that matter here (probed on a fleet box, bravo, fresh-eyes
    msg-20260917-062455-bravo-5481):

      ORDER    -- with TMPDIR unset and TEMP and TMP both set, Python takes TEMP
                  and Node takes TMP. Python's list is TMPDIR, TEMP, TMP; Node's
                  is TMPDIR, TMP, TEMP. The middle two are SWAPPED.
      WRITABILITY -- `gettempdir()` probes each candidate and silently falls
                  through to /tmp when it cannot write there. Node performs NO
                  such check and keeps an unwritable TMPDIR. So on a box with an
                  unwritable TMPDIR the two resolvers disagree even though the
                  env is unambiguous.

    On such a box Lane B looked under a root the harness never created and
    returned `skipped: no-scratch-root` -- the silent-skip class g-358-143
    closed, reopened one layer down. It fails SAFE (a wrong root is missing, not
    mistakenly deleted), which is exactly why nothing surfaced it.

    Deliberately NO writability check, NO `os.path.isdir` filter: the goal is to
    agree with Node, not to pick a usable directory. An "improvement" here that
    skips an unwritable candidate silently restores the bug.

    Order per Node's documented `os.tmpdir()`:
      POSIX   -- TMPDIR, TMP, TEMP, else "/tmp"
      Windows -- TEMP, TMP, else %SystemRoot%\\temp (falling back to %windir%)
    Node strips trailing separators unless the path IS a root, which is why the
    strip below is guarded rather than a bare rstrip.
    """
    if os.name == "nt":
        names = ("TEMP", "TMP")
        fallback = os.path.join(
            os.environ.get("SystemRoot") or os.environ.get("windir") or "C:\\Windows",
            "temp")
    else:
        names = ("TMPDIR", "TMP", "TEMP")
        fallback = "/tmp"
    for name in names:
        val = os.environ.get(name)
        if val:
            return _strip_trailing_sep(val)
    return fallback


def _strip_trailing_sep(path: str) -> str:
    """Drop trailing separators the way Node does -- but never reduce a ROOT to
    the empty string ("/" must stay "/", "C:\\" must stay "C:\\").

    TWO root shapes, and an emptiness test catches only ONE of them. "/" strips
    to "" and the falsy branch restores it; "C:\\" strips to "C:", which is
    TRUTHY, so that branch never fires for the Windows drive root. "C:" is not
    a root -- it is DRIVE-RELATIVE: PureWindowsPath("C:") / "claude-0" is
    "C:claude-0" with is_absolute() False, resolving against the process's
    per-drive working directory instead of the drive root, so Lane B would
    sweep somewhere other than the root it reports. Measured against the
    pre-fix form 2026-09-17 (alpha, uname -r 6.8.0-139-generic).

    DELIBERATELY WIDER than Node's win32 rule (`!path.endsWith(':\\')`), which
    matches the BACKSLASH spelling only. Both drive-root spellings normalise
    back to an absolute drive root here -- measured 2026-09-17 (alpha,
    uname -r 6.8.0-139-generic), impl vs. a literal transcription of that rule:

        'C:\\'  -> 'C:\\'  (Node agrees)      'C:/'  -> 'C:\\'  (Node: 'C:')
        'C:'    -> 'C:'    (Node agrees)      'C:\\\\' -> 'C:\\'  (Node: 'C:')

    The widening is the POINT, not an oversight: `TEMP=C:/...` is ordinary under
    Git-Bash/MSYS, so the forward-slash drive root reaches _node_tmpdir in
    practice, and the narrower rule would hand back the drive-RELATIVE "C:" --
    the exact defect the paragraph above describes. Do not "fix" this to match
    Node literally; that re-introduces it.

    What IS Node's rule is the untouched bare "C:": a drive letter that carried
    no trailing separator is returned as-is, because Node strips nothing there
    either. That is what the `stripped != path` conjunct buys.
    """
    stripped = path.rstrip("/\\")
    if not stripped:
        return path[:1] or path
    if stripped != path and len(stripped) == 2 and stripped[1] == ":":
        return stripped + "\\"
    return stripped


def run_lane_b(shadow: bool, cfg: dict, scratch_root: Path | None = None,
               cited_blob: str | None = "UNSET",
               now: float | None = None) -> dict:
    """Sweep the harness scratchpad. Never raises."""
    out: dict = {"root": None, "empty_projects_removed": [], "sessions_removed": [],
                 "sessions_kept_cited": [], "sessions_kept_receipt": [],
                 "other_projects_nonempty": 0, "other_projects_bytes": 0,
                 "cited_blob": "ok", "shadow": shadow}
    try:
        if scratch_root or os.environ.get("HK_SCRATCH_ROOT"):
            root = Path(scratch_root or os.environ["HK_SCRATCH_ROOT"])
        else:
            # The harness root is PER-UID: `claude-${process.getuid?.()??0}`
            # under CLAUDE_CODE_TMPDIR, else the OS temp dir, read from the CLI
            # source (); a platform with no getuid gets 0. A bare
            # `claude` root skipped every run on a fleet box (762 of 762) while the
            # per-uid root existed. The old bare name stays as the fallback.
            # Never a `claude-*` glob: another uid's root is not this
            # process's to delete.
            base = os.environ.get("CLAUDE_CODE_TMPDIR") or _node_tmpdir()
            tmp = Path(base)
            uid = os.getuid() if hasattr(os, "getuid") else 0
            candidates = [tmp / f"claude-{uid}", tmp / "claude"]
            existing = [c for c in candidates if c.is_dir()]
            root = existing[0] if existing else candidates[0]
            out["root_candidates"] = [str(c) for c in candidates]
            if len(existing) > 1:
                out["unswept_roots"] = [str(c) for c in existing[1:]]
        out["root"] = str(root)
        if not root.is_dir():
            out["skipped"] = "no-scratch-root"
            return out
        now = now or time.time()
        empty_cutoff = now - float(cfg["scratch_empty_project_age_days"]) * 86400
        sess_cutoff = now - float(cfg["scratch_session_age_days"]) * 86400
        my_dir = root / project_slug()

        # (1) recursively-empty project dirs — zero content, zero loss.
        # The record caps the NAME list (measured 2,192 project dirs on the
        # authoring box, most empty) but the count is always exact and the
        # armed rmtree covers the full set, not the capped slice.
        _empty_names: list[str] = []
        for proj in sorted(root.iterdir()):
            if not proj.is_dir() or proj == my_dir:
                continue
            files, nbytes, newest = _tree_stats(proj)
            if files == 0 and newest < empty_cutoff:
                _empty_names.append(proj.name)
                if not shadow:
                    shutil.rmtree(proj, ignore_errors=True)
            elif files > 0:
                out["other_projects_nonempty"] += 1     # (3) report-only
                out["other_projects_bytes"] += nbytes
        out["empty_projects_removed_count"] = len(_empty_names)
        out["empty_projects_removed"] = _empty_names[:25]

        # (2) this project's session dirs.
        if cited_blob == "UNSET":
            cited_blob = build_cited_blob()
        if my_dir.is_dir():
            if cited_blob is None:
                out["cited_blob"] = "unreadable"
                out["sessions_skipped"] = "cited-blob-unreadable (fail-closed)"
            else:
                # Cap the recorded list (first live shadow run produced ~460
                # entries in one JSONL line); count + bytes stay exact and the
                # armed rmtree fires per-dir here, never off the capped slice.
                _sess_removed: list[dict] = []
                _sess_bytes = 0
                for sd in sorted(my_dir.iterdir()):
                    if not sd.is_dir():
                        continue          # loose top-level files: report-only
                    files, nbytes, newest = _tree_stats(sd)
                    if newest >= sess_cutoff:
                        continue          # fresh tree — live or recent session
                    if temp_decisions.is_receipted_dir(sd):
                        out["sessions_kept_receipt"].append(sd.name)
                        continue
                    if sd.name in cited_blob:
                        out["sessions_kept_cited"].append(sd.name)
                        continue
                    _sess_removed.append(
                        {"sid": sd.name, "files": files, "bytes": nbytes})
                    _sess_bytes += nbytes
                    if not shadow:
                        shutil.rmtree(sd, ignore_errors=True)
                out["sessions_removed_count"] = len(_sess_removed)
                out["sessions_removed_bytes"] = _sess_bytes
                out["sessions_removed"] = _sess_removed[:25]
        else:
            out["sessions_skipped"] = "project-dir-not-found"
    except Exception as exc:
        out["error"] = str(exc)[:200]
    return out


# ── Lane C: recursive temp census (report-only) ─────────────────────────────

def _is_junction(entry: os.DirEntry) -> bool:
    """A Windows directory junction: a link, which Python reports as a plain
    folder, so that os.walk goes into its target (guard-7887). Never true on a
    system whose stat result has no reparse tag."""
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", None)
    return tag is not None and tag == stat.IO_REPARSE_TAG_MOUNT_POINT


def _tree_census(d: Path) -> tuple[int, int]:
    """(file_count, total_bytes) under d, for a REPORT. On Windows the listing
    of a folder already holds every entry's size; _tree_stats asks the system
    about each file and folder again, at 8 to 10 times the processor time
    (measured over 10,355 files, 2026-12-15: a tick held one core for 8 to 47
    minutes on a box with 2.8 million temp files). A listing can lag behind a
    file that is still being written, so a lane that deletes uses _tree_stats.
    A folder that is a link or a junction is neither entered nor counted."""
    files = total = 0
    stack = [str(d)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if not e.is_dir():
                            size = e.stat().st_size
                            files += 1
                            total += size
                        elif not (e.is_symlink() or _is_junction(e)):
                            stack.append(e.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return files, total


def run_lane_c(agents_root_fn=None) -> list[dict]:
    rows: list[dict] = []
    ar = agents_root_fn if agents_root_fn is not None else agents_root
    if ar is None:
        return rows
    try:
        for adir in sorted(Path(ar()).iterdir()):
            tdir = adir / "temp"
            if not tdir.is_dir():
                continue
            files, nbytes = _tree_census(tdir)
            try:
                depth1 = sum(1 for c in tdir.iterdir() if c.is_file())
                subdirs = sum(1 for c in tdir.iterdir() if c.is_dir())
            except OSError:
                depth1 = subdirs = -1
            rows.append({"agent": adir.name, "files": files, "bytes": nbytes,
                         "depth1_files": depth1, "subdirs": subdirs})
    except Exception as exc:
        rows.append({"error": str(exc)[:200]})
    return rows


# ── Lane T: throwaway agent dirs tests left under the agents root ───────────

def _git_tracked_count(d: Path) -> int | None:
    """How many files git tracks under d; None when git cannot answer, which the
    caller reads as "keep" (an unanswered question never authorizes a delete)."""
    try:
        proc = subprocess.run(["git", "-C", str(d), "ls-files", "-z"],
                              capture_output=True, timeout=60)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    return len([p for p in proc.stdout.split(b"\0") if p])


def _file_rows(d: Path) -> list[dict]:
    """Every regular file and symlink under d, with its size and sha256 (a link's
    sha256 is of its target string, the way verify_archive compares links)."""
    rows = []
    for dp, _dn, fn in os.walk(d, followlinks=False):
        for f in fn:
            ap = Path(dp) / f
            rel = ap.relative_to(d).as_posix()
            if ap.is_symlink():
                text = os.readlink(ap).encode("utf-8", "surrogateescape")
                rows.append({"path": rel, "symlink": True,
                             "sha256": hashlib.sha256(text).hexdigest()})
                continue
            h = hashlib.sha256()
            with open(ap, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            rows.append({"path": rel, "bytes": ap.stat().st_size, "sha256": h.hexdigest()})
    return rows


def run_lane_t(cfg: dict, agents_root_fn=None, graveyard: Path | None = None,
               tracked_fn=None, now: float | None = None) -> dict:
    """Lane T; never raises: a filesystem fault anywhere reads as verdict error
    and leaves every dir the body had not yet removed in place."""
    try:
        return _lane_t(cfg, agents_root_fn, graveyard, tracked_fn, now)
    except Exception as exc:
        return {"verdict": "error", "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


def _lane_t(cfg: dict, agents_root_fn, graveyard: Path | None, tracked_fn,
            now: float | None) -> dict:
    """Archive and remove the throwaway agent dirs tests left behind.

    WHY (g-115-9955). Tests that run real scripts against the live agents root
    leave agents/<throwaway>/ behind when they are killed mid-case; before their
    cleanups landed they left them on every run. Each one is a peer to every
    cross-agent glob (agents_root().glob("*/...")), a row in the fleet liveness
    sweep and a 'pruned -- NOT pushed' line in every own-cloud flush, and nothing
    removed them.

    WHAT QUALIFIES, every condition required: a real dir (never a symlink) with
    no self.md (init-agent.sh writes one for every agent), a throwaway name, a
    whole tree untouched for throwaway_agent_dir_age_days (a running test's dir is
    always fresh), within the size caps, and no file that git tracks (git unable
    to answer counts as tracked). Any other dir without a self.md is reported in
    `kept` and never touched: testagent is a sanctioned fixture the suite
    rebuilds (g-115-4887), and a dir like agents/unknown can hold real writes
    made under a name the writer failed to resolve.

    THE DELETE HOLDS THE BASH GATE'S PROOF. A script that deletes internally is a
    stated blind spot of the destructive-op gate (destructive-op-gate.md, Known
    limits: "its own protocol must hold"). So each dir is copied into a fresh
    event dir under core/logs/graveyard/agents/, a top-level RECEIPT.json naming
    every dir is written, and a dir is removed only when
    destructive_op_gate.verify_archive(target, event dir) passes: every file
    under the target, re-read at that moment, present in the archive with the
    same size and sha256. A file that appeared after the copy fails it, so the
    delete is scoped by what was archived, never by the directory (guard-6946).

    NOT GATED BY `shadow`, for lane W's reason: shadow ships true on every box, so
    a gated lane would leave the residue everywhere, and nothing is removed that
    the verified archive does not hold. Off-switch: throwaway_agent_dir_age_days 0.
    """
    age_days = float(cfg.get("throwaway_agent_dir_age_days") or 0)
    if age_days <= 0:
        return {"verdict": "disabled"}
    if agents_root_fn is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # The chokepoint lanes D-G use (): a test that did not hand this
        # lane its own root must never touch the real agents root.
        return {"verdict": "skipped-under-pytest"}
    ar = agents_root_fn if agents_root_fn is not None else agents_root
    tracked = tracked_fn if tracked_fn is not None else _git_tracked_count
    out: dict = {"removed": [], "kept": [], "failed": [], "archive": None}
    try:
        if ar is None:
            raise RuntimeError("agents root unresolvable (_paths import failed)")
        root = Path(ar())
        children = sorted(root.iterdir())
    except Exception as exc:
        return {"verdict": "error", "error": str(exc)[:200]}
    cutoff = (now or time.time()) - age_days * 86400
    due: list[tuple[Path, int, int]] = []
    for d in children:
        name = d.name
        if d.is_symlink():
            if d.is_dir():
                out["kept"].append({"name": name, "reason": "a symlink: never followed or removed"})
            continue
        if not d.is_dir() or (d / "self.md").exists():
            continue
        if not (name.startswith(THROWAWAY_PREFIX) or name in LEGACY_THROWAWAY_NAMES):
            out["kept"].append({"name": name, "reason": "no self.md, but not a throwaway name"})
            continue
        files, nbytes, newest = _tree_stats(d)
        if newest >= cutoff:
            out["kept"].append({"name": name, "reason": f"touched within {age_days:g} days"})
            continue
        if files > LANE_T_MAX_FILES or nbytes > LANE_T_MAX_BYTES:
            out["kept"].append({"name": name, "reason": f"too large for a tick ({files} files, {nbytes} bytes)"})
            continue
        n_tracked = tracked(d)
        if n_tracked is None or n_tracked > 0:
            out["kept"].append({"name": name, "reason": (
                "git could not say whether it tracks files here" if n_tracked is None
                else f"git tracks {n_tracked} file(s) here")})
            continue
        due.append((d, files, nbytes))
    if len(due) > LANE_T_MAX_DIRS:
        out["deferred"] = len(due) - LANE_T_MAX_DIRS
        due = due[:LANE_T_MAX_DIRS]
    out["kept_count"] = len(out["kept"])
    out["kept"] = out["kept"][:25]
    if not due:
        out["verdict"] = "ok"
        return out
    try:
        import destructive_op_gate               # the Bash gate's own proof check
        verify = destructive_op_gate.verify_archive
        base = Path(graveyard) if graveyard is not None else PROJECT_ROOT.joinpath(*THROWAWAY_GRAVEYARD_REL)
        stamp = _dt.datetime.now().strftime("%Y%m%dT%H%M%S")
        event = base / f"{stamp}-{os.getpid()}-housekeeping-throwaway-agent-dirs"
        event.mkdir(parents=True, exist_ok=False)
    except Exception as exc:
        out.update(verdict="error", error=f"no archive could be started: {str(exc)[:200]}")
        return out
    out["archive"] = str(event)
    entries = []
    for d, files, nbytes in due:
        try:
            rows = _file_rows(d)
            shutil.copytree(d, event / d.name, symlinks=True)
            entries.append({"name": d.name, "path": str(d), "files": files,
                            "bytes": nbytes, "contents": rows, "result": "archived"})
        except Exception as exc:
            out["failed"].append({"name": d.name, "stage": "archive", "error": str(exc)[:200]})
    receipt = {
        "what": "throwaway agent dirs a test left under the agents root",
        "why": ("housekeeping-tick lane T (g-115-9955): each dir had no self.md, a "
                "throwaway name, no file git tracks, and no change for "
                f"{age_days:g} days"),
        "when": _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "by": f"housekeeping-tick lane T, agent {os.environ.get('MIND_AGENT') or 'unbound'}, "
              f"host {socket.gethostname()}",
        "agents_root": str(root),
        "dirs": entries,
        "restore": ("Copy <this dir>/<name> back to <agents_root>/<name> (cp -a). These are "
                    "test fixtures: a restored one is a stray again, and the next tick past "
                    "the age threshold archives it again."),
        "status": "archived, removal pending",
    }
    receipt_path = event / "RECEIPT.json"
    try:
        receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    except Exception as exc:
        out.update(verdict="error", error=f"RECEIPT not written, nothing removed: {str(exc)[:200]}")
        return out
    for e in entries:
        target = Path(e["path"])
        ok, why = verify(str(target), str(event))
        if not ok:
            e["result"] = f"kept: archive not verified ({why})"
            out["failed"].append({"name": e["name"], "stage": "verify", "error": why[:200]})
            continue
        shutil.rmtree(target, ignore_errors=True)
        if target.exists():
            e["result"] = "kept: removal left the dir in place"
            out["failed"].append({"name": e["name"], "stage": "remove", "error": "dir still present"})
        else:
            e["result"] = "removed after a verified archive"
            out["removed"].append(e["name"])
    receipt["status"] = f"{len(out['removed'])} of {len(due)} removed"
    try:
        receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    except Exception as exc:
        out["receipt_final"] = f"unwritten: {str(exc)[:200]}"
    out["removed_count"] = len(out["removed"])
    out["verdict"] = "ok" if not out["failed"] else "partial"
    return out


# ── Lane D: harness transcript archive ──────────────────────────────────────

def run_lane_d(cfg: dict, state_path: Path | None = None,
               archive_cmd: list[str] | None = None,
               now: _dt.datetime | None = None) -> dict:
    """Copy both harnesses' transcript trees to the storage backend. Never raises.

    NOT GATED BY `shadow`, AND THAT ASYMMETRY IS DELIBERATE — do not "restore
    lane parity" here. `shadow` is the DELETION arming gate: it makes Lane A
    dry-run a purge and Lane B report instead of removing. Lane D removes
    nothing; it COPIES, and its worst failure mode is an extra object in the
    archive. It ships `true` on every box, so a Lane D behind it would be
    inert everywhere — an archiver that never runs against a harness that
    deletes on a 30-day clock. The off-switch is its own interval key set to
    0, which says "operator turned the archiver off" instead of overloading
    the word that means "the deleters are not armed yet".

    Self-throttled on its OWN sub-stamp in the tick's state file, because the
    tick's 6h cadence is the purge's, not this one's (owner: 1-2x/day).
    Re-reads state immediately before stamping so the window in which it could
    clobber a concurrent tick stamp is milliseconds wide; the worst outcome of
    losing that race is one extra interval, which is why it is not locked.

    A timeout or a failed spawn deliberately does NOT stamp: an unreachable
    backend should retry at the next tick, not wait out the full interval.

    TWO STAMPS (g-374-79). The archive's effect is per MACHINE, but the
    per-binding stamp above is per agent when bound and per box when unbound,
    so one box's several clocks each ran it once per interval. That stamp
    stays the PRIMARY gate and keeps its answer shape; a MACHINE stamp
    (`_machine_state_path`, core/logs/, box-local) is an additional noop layer
    behind it, answered as {"verdict": "not-due", "scope": "machine", ...}.
    This function is the sole writer of both, and a failed attempt writes
    neither. RESIDUAL RACE, stated rather than claimed away: ticks that all
    pass both gates before the first one stamps still each archive — one extra
    run per overlapping tick, never a loop, and not locked (the same accepted
    exposure as the per-binding stamp). A machine-stamp save that fails leaves
    the per-binding gate in force and reports `machine_stamp: "unwritten"`.
    """
    interval = float(cfg.get("transcript_archive_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    sp = state_path if state_path is not None else _state_path()
    st = load_state(sp)
    now = now or _dt.datetime.now()
    last = st.get("last_transcript_archive")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "last": last,
                    "interval_hours": interval}
    # The MACHINE layer, behind the per-binding gate above: same predicate,
    # the stamp at the effect's own scope. Read-only here; the writer is below.
    msp = _machine_state_path(state_path)
    mlast = load_state(msp).get("last_transcript_archive")
    if mlast:
        parsed = parse_naive_iso(str(mlast))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "scope": "machine", "last": mlast,
                    "interval_hours": interval}
    if archive_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint idiom the daemon-spawn paths use (): a
        # test that did not ASK for this lane must never shell out to the
        # real archiver, which writes to the PRODUCTION bucket. A test that
        # wants it passes archive_cmd explicitly.
        return {"verdict": "skipped-under-pytest"}
    if archive_cmd is None:
        archive_cmd = [sys.executable, str(SCRIPT_DIR / "transcript_archive.py"),
                       "archive", "--json"]
    try:
        proc = subprocess.run(archive_cmd, capture_output=True, text=True,
                              timeout=LANE_D_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return {"verdict": "timeout", "timeout_s": LANE_D_TIMEOUT}
    except Exception as exc:
        return {"verdict": "spawn-error", "error": str(exc)[:200]}
    try:
        r = json.loads((proc.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        # rc is NOT the discriminator: the archiver exits 1 on partial failure
        # and still prints a receipt, so an unparseable stdout is the only
        # shape that leaves us with no measurement at all.
        return {"verdict": "unparseable", "rc": proc.returncode,
                "stderr": (proc.stderr or "").strip()[-400:],
                "head": (proc.stdout or "")[:200]}
    out = {k: r.get(k) for k in (
        "destination", "machine", "live_files", "live_bytes", "archived_count",
        "archived_bytes", "unchanged_skipped", "failed_count",
        "newly_deleted_detected", "index_total_entries", "by_harness")}
    out["failures"] = (r.get("failures") or [])[:10]
    out["newly_deleted_sample"] = (r.get("newly_deleted_sample") or [])[:10]
    out["verdict"] = "partial" if (r.get("failed_count") or 0) else "ok"
    # A receipt exists ⇒ the attempt was MEASURED, so stamp even on partial.
    if sp is None:
        out["stamp"] = "unavailable"        # same exposure the tick itself has
    else:
        fresh = load_state(sp)
        fresh["last_transcript_archive"] = now.strftime("%Y-%m-%dT%H:%M:%S")
        save_state(sp, fresh)
    # The MACHINE stamp: same moment, same re-read idiom. save_state swallows a
    # failed write, so read it back — a throttle that cannot persist degrades to
    # "run", and that must show in the record rather than stay silent (rb-11208).
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S")
    mfresh = load_state(msp)
    mfresh["last_transcript_archive"] = stamp
    save_state(msp, mfresh)
    if load_state(msp).get("last_transcript_archive") != stamp:
        out["machine_stamp"] = "unwritten"
    return out

def run_lane_e(cfg: dict, state_path: Path | None = None,
               check_cmd: list[str] | None = None,
               now: _dt.datetime | None = None) -> dict:
    """Mind-seed publish-key freshness — a SILENCE detector. Never raises.

    WHY IT LIVES HERE (g-357-104). The Claude-Mind publish lane alerts only on
    a FAILED run, so it cannot fire when NO RUN HAPPENS — and that is the
    failure that occurred: the lane was deleted 2026-08-23, main took 100
    commits with zero publishes, and every live customer environment froze on
    the 2026-08-22 artifact for ~12 days with no alert at any point. A human
    reading a code comment found it. The orphan-sweep CAUSE is fixed; the
    DETECTION gap was not, and a disabled workflow, revoked OIDC trust, a
    stale paths: filter or a branch rename all reproduce it identically.

    The detector itself already existed as a verified script with an exit-code
    contract and had no caller — which is exactly what guard-3570 / rb-4335
    mean when they say authoring knowledge does not install it. This is the
    caller.

    NOT A NEW RECURRING GOAL, deliberately: operator-offload-gate (gh-005)
    refuses one for work that is deterministic + clocked + checkable, and this
    is all three. A lane on an existing interval-gated sweep costs no
    per-cycle LLM iteration, so the gate never fires and nothing is overridden
    to get past it. The goal's own wording allows it: "a recurring goal OR AN
    EXISTING SWEEP". An Ayoai-Operator scheduled job stays the better END
    state (token cost scales with EVENTS, not frequency); this is the smallest
    thing that closes the detection gap now.

    PER-BOX AND REDUNDANT ON PURPOSE. The publish key is one GLOBAL artifact,
    so N boxes checking it is N times the work for one fact — but the work is
    a single object-head per box per day, and the redundancy is a FEATURE for
    a detector: if one box's credentials break, the others still see the
    freeze. A fleet-wide-once design would put the detector behind the same
    single point of failure it is watching.

    NOT GATED BY `shadow` — same reasoning as lane D. `shadow` arms DELETERS;
    this lane reads one object's timestamp and removes nothing, so a lane E
    behind it would be inert on every box, which is a detector that never
    runs. Its off-switch is its own interval key set to 0.

    rc=3 (unreachable) IS NOT rc=1 (STALE) and must never be folded into it:
    an unreadable probe is ZERO signals, not one (verify-before-assuming rule
    4), so collapsing them would report a customer-facing freeze on every
    credentials or network blip. Only rc=1 is an alert; rc=3 is recorded and
    warned, and deliberately does NOT stamp so the next tick retries instead
    of waiting out the full interval.
    """
    interval = float(cfg.get("mind_seed_freshness_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    sp = state_path if state_path is not None else _state_path()
    st = load_state(sp)
    now = now or _dt.datetime.now()
    last = st.get("last_mind_seed_freshness")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "last": last,
                    "interval_hours": interval}
    if check_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint idiom as lane D (): a test that did not ASK
        # for this lane must never shell out to the real check, which makes a
        # live AWS call. A test that wants it passes check_cmd explicitly.
        return {"verdict": "skipped-under-pytest"}
    if check_cmd is None:
        # WORLD_DIR from _paths, NEVER os.environ["WORLD_PATH"]: that var is set
        # by _paths.sh for SHELL callers and is absent in a Python child, so
        # reading it returned "no-world-path" on a healthy box (measured before
        # this line existed — the unit tests never caught it because they inject
        # check_cmd and skip this branch entirely). Re-implementing the
        # env/conf/fallback chain inline is also what path-resolution.md
        # forbids; _paths owns it, and this module already imports it.
        if not WORLD_DIR:
            # world/ is an EXTERNAL path; a bare relative "world/scripts/..."
            # dies rc=127 in a way that reads exactly like a dead backend
            # (probe-with-canonical-code-path.md), so refuse to guess.
            return {"verdict": "no-world-path"}
        script = Path(WORLD_DIR) / "scripts" / "mind-seed-freshness-check.sh"
        if not script.exists():
            return {"verdict": "detector-absent", "expected": str(script)}
        from _runtime_bash import bash_cmd                  # guard-580
        check_cmd = bash_cmd(str(script), "--json")
    try:
        proc = subprocess.run(check_cmd, capture_output=True, text=True,
                              timeout=LANE_E_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return {"verdict": "timeout", "timeout_s": LANE_E_TIMEOUT}
    except Exception as exc:
        return {"verdict": "spawn-error", "error": str(exc)[:200]}
    try:
        r = json.loads((proc.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return {"verdict": "unparseable", "rc": proc.returncode,
                "stderr": (proc.stderr or "").strip()[-400:],
                "head": (proc.stdout or "")[:200]}
    # The content_* keys are carried through DELIBERATELY ( F5). The
    # detector gained a content assertion beside its age assertion, and this
    # tuple is a fixed allow-list: a key the script emits and this line does not
    # name is dropped in silence, so the new verdict would never reach the lane
    # record and nothing would be able to see it (the F6 lesson from that same
    # goal — the consumer edit is part of the fix, not a follow-up).
    # content_sha is included because a sha frozen across many ticks is exactly
    # the F5 defect made visible; content_note carries the reason an unverified
    # verdict was reached, which is the difference between "content is fine" and
    # "nothing was compared".
    out = {k: r.get(k) for k in (
        "age_hours", "threshold_hours", "last_modified", "bucket", "key",
        "content_verdict", "content_sha", "content_entries", "content_note",
        # : why an aged key is or is not stale (no = the source has not
        # moved since the served sha; yes = a publish was due and did not land).
        "publish_due", "source_head")}
    out["rc"] = proc.returncode
    # The SCRIPT's exit code is the contract, not its verdict string — the
    # string is for humans and the code is what this lane branches on.
    if proc.returncode == 0:
        out["verdict"] = "ok"
    elif proc.returncode == 1:
        out["verdict"] = "stale"
    elif proc.returncode == 3:
        out["verdict"] = "unreachable"
    else:
        out["verdict"] = "unknown-rc"
    # NO content branch here, deliberately: the script folds a content mismatch
    # into rc=1 rather than inventing a fourth code (its header explains why), so
    # the mapping above already covers it. And an `unverified` content probe on an
    # rc=0 run still STAMPS — the age question was measured and answered; the
    # content probe merely declined to guess.
    if sp is not None and out["verdict"] in ("ok", "stale"):
        # Stamp only on a MEASURED answer. unreachable/timeout/spawn-error left
        # unstamped so the next tick retries rather than waiting the interval.
        fresh = load_state(sp)
        fresh["last_mind_seed_freshness"] = now.strftime("%Y-%m-%dT%H:%M:%S")
        save_state(sp, fresh)
    elif sp is None:
        out["stamp"] = "unavailable"        # same exposure the tick itself has
    return out


def run_lane_f(cfg: dict, state_path: Path | None = None,
               scan_cmd: list[str] | None = None,
               report_path: Path | None = None,
               now: _dt.datetime | None = None) -> dict:
    """This machine's stale-process report, and its one reap. Never raises.

    WHY IT LIVES HERE (owner, 2026-11-05: recurring work belongs in the
    framework, not in an OS scheduler on one machine). The scanner's other
    caller is a recurring goal, and a recurring goal is claimed once fleet-wide
    per firing, so it scans whichever box its claimer runs on: a shared clock
    gating a box-local effect (guard-2585). A box that runs only assistant
    sessions was never scanned at all. This tick already runs on every box, at
    session start and at iteration close.

    ONE REAP, and no other (owner approval 2026-12-15, after five by-hand reaps
    of the class on a box where no autonomous runner lives, so nothing reaped).
    With stale_reap_confident_orphans on, the lane runs the scanner's
    `reap-orphans`: the report, then a graceful stop of console helpers whose
    parent is gone and whose console no live process uses, each read again on a
    second process table first. Every other label stays with `scan --auto-kill`
    under its own caps, or with a person on the box (guard-725). With the switch
    off or absent the lane runs `report`, which kills nothing. NOT gated by
    `shadow`: the reap has its own switch, as lane S has. Off-switch for the
    whole lane: stale_scan_interval_hours set to 0.

    ONE STAMP, at the effect's scope. A process table belongs to the machine,
    so the gate is the MACHINE stamp alone; a per-binding gate would scan one
    box once per bound agent per interval. `state_path` only pins where the
    machine stamp lives, exactly as it does for lane D.

    The verdict comes from the record THIS RUN APPENDED, never from stdout or
    the exit code: the scanner prints prose and exits 0 either way. A run that
    left the report file no larger measured nothing (`no-new-record`). Only a
    measured answer (ok / candidates) stamps; every other verdict retries at
    the next tick.
    """
    interval = float(cfg.get("stale_scan_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    now = now or _dt.datetime.now()
    msp = _machine_state_path(state_path)
    last = load_state(msp).get("last_stale_scan")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "scope": "machine", "last": last,
                    "interval_hours": interval}
    if scan_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint as lanes D and E (): a test that did not ASK
        # for this lane must never enumerate the real process table. A test that
        # wants it passes scan_cmd explicitly.
        return {"verdict": "skipped-under-pytest"}
    if scan_cmd is None:
        from _runtime_bash import bash_cmd                  # guard-580
        scan_cmd = bash_cmd(str(SCRIPT_DIR / "stale-jobs-scan.sh"),
                            "reap-orphans" if cfg.get("stale_reap_confident_orphans") is True
                            else "report")
    rp = report_path or (SCRIPT_DIR.parent / "logs" / STALE_REPORT_NAME)
    # One scan of a machine at a time, as lanes S, R, X and O hold: two sessions
    # that start together would both send stops, and the second would log stops
    # it did not make. The lock is held through the stamp.
    lock = msp.parent / LANE_F_LOCK_NAME
    try:
        holder = _take_lane_s_lock(lock, LANE_F_TIMEOUT)
    except OSError as exc:
        return {"verdict": "lock-error", "error": str(exc)[:200]}
    if holder is not None:
        return {"verdict": "running", "scope": "machine", **holder}
    try:
        if load_state(msp).get("last_stale_scan") != last:
            # Another run stamped between this run's gate and its lock.
            return {"verdict": "not-due", "scope": "machine", "interval_hours": interval}
        try:
            before = rp.stat().st_size
        except OSError:
            before = 0
        try:
            proc = subprocess.run(scan_cmd, capture_output=True, text=True,
                                  timeout=LANE_F_TIMEOUT, cwd=str(PROJECT_ROOT))
        except subprocess.TimeoutExpired:
            return {"verdict": "timeout", "timeout_s": LANE_F_TIMEOUT}
        except Exception as exc:
            return {"verdict": "spawn-error", "error": str(exc)[:200]}
        try:
            grew = rp.stat().st_size > before
        except OSError:
            grew = False
        recs = _tail_records(rp, 1) if grew else []
        if not recs:
            return {"verdict": "no-new-record", "rc": proc.returncode,
                    "stderr": (proc.stderr or "").strip()[-400:]}
        entry = recs[-1]
        cands = [c for c in (entry.get("candidates") or []) if isinstance(c, dict)]
        count = entry.get("candidate_count")
        if not isinstance(count, int):
            count = len(cands)
        out = {
            "verdict": "candidates" if count else "ok",
            "rc": proc.returncode,
            "report_ts": entry.get("timestamp"),
            "total_processes_scanned": entry.get("total_processes_scanned"),
            "do_not_kill_size": entry.get("do_not_kill_size"),
            "candidate_count": count,
            "candidates": [
                dict({k: c.get(k) for k in ("tier", "type", "pid", "elapsed_hours",
                                             "threshold_hours")},
                     cmdline=str(c.get("cmdline") or "")[:120])
                for c in cands[:10]],
        }
        if isinstance(entry.get("reaped"), int):
            out["reaped"] = entry["reaped"]
        # Same re-read idiom as lane D's machine stamp: save_state swallows a failed
        # write, so read it back and say so rather than retry silently every tick.
        stamp = now.strftime("%Y-%m-%dT%H:%M:%S")
        fresh = load_state(msp)
        fresh["last_stale_scan"] = stamp
        save_state(msp, fresh)
        if load_state(msp).get("last_stale_scan") != stamp:
            out["machine_stamp"] = "unwritten"
        return out
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def stale_notice(report_path: Path | None = None,
                 now: _dt.datetime | None = None) -> str | None:
    """Lane F's consumer: one line for the session, or None. Never raises.

    sessionstart-orchestrator prints what this returns, so a session hears about
    stale processes on the machine it runs on; before it, nothing read the
    report at all (rb-7129). It speaks only when the LATEST record is under
    STALE_NOTICE_MAX_AGE_HOURS old and lists candidates: a line on every start
    would be a caveat rather than a filter (guard-4649), and an old report says
    nothing about now.
    """
    rp = report_path or (SCRIPT_DIR.parent / "logs" / STALE_REPORT_NAME)
    recs = _tail_records(rp, 1)
    if not recs:
        return None
    entry = recs[-1]
    count = entry.get("candidate_count")
    if not isinstance(count, int) or count <= 0:
        return None
    ts = parse_naive_iso(str(entry.get("timestamp") or ""))
    now = now or _dt.datetime.now()
    if ts is None or (now - ts).total_seconds() > STALE_NOTICE_MAX_AGE_HOURS * 3600:
        return None
    kinds = sorted({str(c.get("type")) for c in entry.get("candidates") or []
                    if isinstance(c, dict)})
    return (f"[stale-processes] This machine's last process scan "
            f"({entry.get('timestamp')}) listed {count} stale candidate(s): "
            f"{', '.join(kinds) or 'unlabelled'}. Review: "
            f"bash core/scripts/stale-jobs-scan.sh report. "
            f"Stop none without the user's go-ahead. Unattended, two reaps "
            f"exist and no other: the scan-stale-jobs skill's capped "
            f"--auto-kill of this repo's own orphans (guard-725), and this "
            f"pass's stop of console helpers that nothing live uses.")


def _lane_g_unmeasured(verdict: str, **detail) -> dict:
    """A lane G run that cannot vouch for this box's stores. `skipped` feeds
    skip_streaks: --tick sends the WARN to DEVNULL, so a lane that fails on every
    tick would otherwise look like one that never ran."""
    return {"verdict": verdict, "skipped": verdict, **detail}


def run_lane_g(cfg: dict, state_path: Path | None = None,
               sweep_cmd: list[str] | None = None,
               now: _dt.datetime | None = None) -> dict:
    """Bound this machine's machine-local stores, on this machine's own clock.

    WHY IT LIVES HERE (g-115-11025). A machine-local store exists only on the box
    that holds it, and the recurring store-hygiene sweep (g-115-1651) is claimed
    once fleet-wide per firing, so each firing bounds one box's copies: the same
    shared clock over a box-local effect that lane F fixes for the process table
    (guard-2585). Measured on one Windows box on 2026-11-06: all 8 stores over
    their cap were machine-local, world/changelog.jsonl at 141,915 lines against
    its 20,000.

    THIS LANE WRITES, and unlike lanes A and B it is NOT gated by `shadow`. shadow
    holds back a deleter that has not soaked. These operations are the registry's
    own policy through the code the recurring goal already runs on the fleet:
    archive-FIRST for a rotate, behind the recovery-layer gate for a cap
    (g-115-8978). shadow ships true, so gating this lane would keep the defect on
    every box. Off-switch: local_store_sweep_interval_hours set to 0.

    A SAWTOOTH, NOT A CEILING (guard-7447). The sweep trims TO the cap, so between
    runs a store peaks at cap + write rate x interval: about 28,000 lines for that
    box's changelog on its busiest recent day (8,163 rows) at the default 24 h.

    ONE STAMP, at the effect's scope: the MACHINE stamp alone, as in lane F.

    The verdict comes from the JSON the sweep prints, never from its exit code,
    which is 0 whatever happened to a store. Only a clean sweep stamps. A store that
    errored, or that the classifier could not place, retries at the next tick. A
    store the recovery-layer gate refused is reported and does not hold the stamp
    back: no retry can change that answer, and g-115-13537 owns it.
    """
    interval = float(cfg.get("local_store_sweep_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    now = now or _dt.datetime.now()
    msp = _machine_state_path(state_path)
    last = load_state(msp).get("last_local_store_sweep")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "scope": "machine", "last": last,
                    "interval_hours": interval}
    if sweep_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint as lanes D, E and F (): a test that did not ASK
        # for this lane must never rewrite the real stores.
        return {"verdict": "skipped-under-pytest"}
    if sweep_cmd is None:
        from _runtime_bash import bash_cmd                  # guard-580
        sweep_cmd = bash_cmd(str(SCRIPT_DIR / "jsonl-hygiene.sh"), "sweep",
                             "--machine-local", "--apply")
    try:
        proc = subprocess.run(sweep_cmd, capture_output=True, text=True,
                              timeout=LANE_G_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return _lane_g_unmeasured("timeout", timeout_s=LANE_G_TIMEOUT)
    except Exception as exc:
        return _lane_g_unmeasured("spawn-error", error=str(exc)[:200])
    try:
        swept = json.loads(proc.stdout)
        reports = swept["reports"]
    except (ValueError, KeyError, TypeError):
        return _lane_g_unmeasured("unparseable", rc=proc.returncode,
                                  stderr=(proc.stderr or "").strip()[-400:])
    actions: dict[str, int] = {}
    for rep in reports:
        action = str(rep.get("action"))
        actions[action] = actions.get(action, 0) + 1
    out = {
        "swept": len(reports),
        "shared_skipped": swept.get("shared_skipped"),
        "actions": actions,
        "records_moved": sum(int(rep.get("dropped") or 0) for rep in reports
                             if rep.get("applied")),
    }
    unclassified = swept.get("unclassified") or []
    if actions.get("error") or unclassified:
        return _lane_g_unmeasured(
            "store-errors", **out, unclassified=unclassified[:5],
            errors=[{"path": rep.get("path"), "error": str(rep.get("error"))[:200]}
                    for rep in reports if rep.get("action") == "error"][:5])
    out["verdict"] = "ok"
    # Same re-read idiom as lanes D and F: save_state swallows a failed write.
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S")
    fresh = load_state(msp)
    fresh["last_local_store_sweep"] = stamp
    save_state(msp, fresh)
    if load_state(msp).get("last_local_store_sweep") != stamp:
        out["machine_stamp"] = "unwritten"
    return out


# ── Lane S: session scratch sweep (one temp home, 2026-11-09) ───────────────

def _take_lane_s_lock(lock: Path, ttl_s: float) -> dict | None:
    """Create `lock` atomically. None: this run holds it. Else another sweep of this box is still
    at work and its age comes back, {"held_for_s": N}. A lock older than ttl_s belongs to a run that
    was killed, and is replaced. Raises OSError when no lock can be made at all."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue                        # it went between the two calls: take it
            if age < ttl_s:
                return {"held_for_s": int(age)}
            try:
                lock.unlink()                   # a killed run's lock: replace it
            except OSError:
                return {"held_for_s": int(age), "stale_lock_removable": False}
            continue
        try:
            os.write(fd, ("%d %s\n" % (os.getpid(), _dt.datetime.now().isoformat(timespec="seconds"))).encode())
        except OSError:
            pass                                # the file's existence is the lock; its text is for a reader
        finally:
            os.close(fd)
        return None
    return {"held_for_s": None}


def run_lane_s(cfg: dict, state_path: Path | None = None,
               sweep_cmd: list[str] | None = None,
               now: _dt.datetime | None = None) -> dict:
    """Sweep this machine's session scratch for EVERY agent on it, on this machine's own clock.

    WHY THE MACHINE (owner directive 2026-12-12: "there should be no scratch files left behind
    (not swept)"). Scratch sits on the box that wrote it, so the sweep's effect is per machine: the
    shared-clock-over-a-box-local-effect mistake that lanes F and G fix (guard-2585). Until then this
    lane swept ONE bound agent per tick, only where an operator had put a file in core/logs, and not
    at all on a tick with no bound agent. Probed over the fleet on 2026-12-12: 5 of 32 machines
    applied anything, each for one agent, and the dry runs on the others listed about 80 GiB of
    cited scratch as kept with no archive possible (the old cap was 2 GiB per run). One run now
    covers every agent dir of the box and reads the citation corpus once.

    THIS LANE DELETES, and unlike lanes A and B it is NOT gated by `shadow` (guard-5895: an arming
    gate is typed by the risk it gates). `shadow` holds back a deleter that has not soaked. This one
    has: it dry-ran on 27 machines and applied on the ones armed, and it moves before it deletes. A swept
    entry sits in core/logs/scratch-graveyard for 7 days (an entry it could not archive, 30) and can
    be restored until then; a cited one is copied into a box-local archive and verified before it
    moves. `shadow` ships true on every box, so gating this lane kept 27 machines from ever sweeping.
    Off-switch: scratch_sweep_interval_hours set to 0.

    WHAT AGE ALONE DOES NOT REACH (g-378-19263). 24 machines held 350 GiB of scratch, 337 GiB of it
    younger than the idle window, so the sweep has three more rules: a rebuildable copy (a directory
    holding .scratch-rebuildable) goes after one idle day wherever it sits; an agent over its 10 GiB
    budget loses its largest entries idle 3 days or more, archived first when cited; and a listing of
    scratch (a corpus file naming 100 or more entries) cites none. `over_budget` names each agent a
    run left over its budget (what stays was touched inside the window, is held or is pinned) and
    `budget_agents` says how many agents were measured against one: {} beside a count above 0 reads
    "none over", {} beside 0 reads "no budget measured".

    ONE STAMP, at the effect's scope: the MACHINE stamp alone, as in lanes F and G. Only a run that
    did the whole job stamps. A refused or failed run, and a run that left entries unstarted because
    its time budget ran out, retries at the next tick. `partial` stamps: what it left (in use, or
    not movable) would be left again by an immediate retry.

    ONE RUN AT A TIME per machine, by a lock file beside the stamps. The stamp is written when a run
    ENDS, so a second agent's session start a few minutes into a long run would otherwise start a
    second sweep over the same entries. A lock older than LANE_S_TIMEOUT belongs to a killed run.

    The verdict comes from the exit code and the JSON the sweep prints (0 done, 4 some entry stayed,
    3 refused). A refused --apply (citation or live scan unverified) and every run that measured
    nothing record under `skipped`, so the skip-streak detector files when it never clears (the lane
    G idiom). Never raises."""
    interval = float(cfg.get("scratch_sweep_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    now = now or _dt.datetime.now()
    msp = _machine_state_path(state_path)
    last = load_state(msp).get("last_scratch_sweep")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "scope": "machine", "last": last,
                    "interval_hours": interval}
    if sweep_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint as lanes D-G (): a test that did not ASK for
        # this lane must never sweep the real scratch.
        return {"verdict": "skipped-under-pytest"}
    if sweep_cmd is None:
        sweep_cmd = [sys.executable, str(SCRIPT_DIR / "session-scratch-sweep.py"),
                     "--all-agents", "--apply", "--format", "json",
                     "--time-budget-s", str(max(60, LANE_S_TIMEOUT - 300))]
        keep = float(cfg.get("scratch_retire_tomb_keep_days") or 0)
        if keep > 0:                            # lane X's tombs: deleted only once this is armed (guard-1301)
            sweep_cmd += ["--retire-tomb-days", str(keep)]
    lock = msp.parent / LANE_S_LOCK_NAME
    try:
        holder = _take_lane_s_lock(lock, LANE_S_TIMEOUT)
    except OSError as exc:                      # a deleter that cannot show it runs alone does not run
        return _lane_g_unmeasured("lock-error", error=str(exc)[:200])
    if holder is not None:
        return {"verdict": "running", "scope": "machine", **holder}
    try:
        proc = subprocess.run(sweep_cmd, capture_output=True, text=True,
                              timeout=LANE_S_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return _lane_g_unmeasured("timeout", timeout_s=LANE_S_TIMEOUT)
    except Exception as exc:
        return _lane_g_unmeasured("spawn-error", error=str(exc)[:200])
    finally:
        try:
            lock.unlink()
        except OSError:
            pass
    try:
        doc = json.loads((proc.stdout or "").strip() or "{}")
        meta = doc["meta"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return _lane_g_unmeasured("sweep-error", rc=proc.returncode,
                                  stderr=(proc.stderr or "").strip()[-400:])
    ap = doc.get("apply") or {}
    out = {"rc": proc.returncode,
           "totals": {v: {"entries": t.get("entries"), "disk_bytes": t.get("disk_bytes")}
                      for v, t in (doc.get("totals") or {}).items()},
           "agents": {a: {k: (d.get("apply") or {}).get(k, 0) for k in ("moved", "archived", "not_moved", "deferred")}
                      for a, d in (doc.get("agents") or {}).items()
                      if any((d.get("apply") or {}).get(k) for k in ("moved", "not_moved", "deferred"))},
           "citation_control_ok": meta.get("corpus", {}).get("control_ok"),
           "live_scan": meta.get("live", {}).get("available"),
           "archive_ok": meta.get("archive", {}).get("ok"),
           "graveyard": meta.get("graveyard"), "archive_gc": meta.get("archive_gc"),
           "budget_agents": sum(1 for b in (meta.get("budget") or {}).values() if b.get("budget_bytes")),
           "over_budget": {a: {"after_gib": round(b["after_bytes"] / 2 ** 30, 2),
                               "budget_gib": round(b["budget_bytes"] / 2 ** 30, 2)}
                           for a, b in (meta.get("budget") or {}).items()
                           if b.get("budget_bytes") and b.get("after_bytes", 0) > b["budget_bytes"]},
           "apply": {**{k: ap.get(k) for k in ("planned", "moved", "archived", "moved_files",
                                              "moved_disk_bytes", "unlogged", "deferred")},
                     "empty_roots_removed": len(ap.get("empty_roots_removed") or []),
                     "not_moved": (ap.get("not_moved") or [])[:5],
                     "not_moved_total": len(ap.get("not_moved") or [])} if ap else None}
    if doc.get("refused"):
        out["verdict"], out["skipped"] = "refused", doc["refused"]
    elif proc.returncode == 4:
        out["verdict"] = "partial"          # some entries were in use; they stay, and wait for the next tick
    elif proc.returncode == 0:
        out["verdict"] = "ok"
    else:
        out["verdict"] = out["skipped"] = "sweep-error"
    if out["verdict"] in ("ok", "partial") and not ap.get("deferred"):
        # Same re-read idiom as lanes D, F and G: save_state swallows a failed write.
        stamp = now.strftime("%Y-%m-%dT%H:%M:%S")
        fresh = load_state(msp)
        fresh["last_scratch_sweep"] = stamp
        save_state(msp, fresh)
        if load_state(msp).get("last_scratch_sweep") != stamp:
            out["machine_stamp"] = "unwritten"
    return out


# ── Lane R: stale temp items where the agent's main session does not run () ─────

def run_lane_r(cfg: dict, state_path: Path | None = None,
               archive_cmd: list[str] | None = None,
               now: _dt.datetime | None = None) -> dict:
    """Move this machine's stale, unreviewed temp items of every agent whose main session runs on
    ANOTHER machine into this machine's local archive (temp-stale-archive.py --apply).

    WHY. The temp review (/drain-temp) runs only where an agent's main session runs, so on every
    other machine the agent's temp items wait for a review that never comes. Measured 2026-12-13 on
    one desktop: 92 such items over four agents, 68 to 171 days old. The owner's ruling that day:
    keep the review where it is, and on those machines move week-old items into a local archive,
    deleting nothing. The effect is per machine, so the lane runs on the MACHINE stamp alone, as
    lanes F, G and S do.

    IT DELETES NOTHING, and it is NOT gated by `shadow`, which holds back deleters (guard-5895: an
    arming gate is typed by the risk it gates). Each item is renamed into
    core/logs/temp-archive/<agent>/<run>/ behind a RECEIPT.md, verified file by file (paths, sizes,
    sha256) and recorded in the agent's decision log as event "moved"; the receipt says how to put
    an item back. The archive is box-local and nothing expires it: those items were already this
    machine's only copy, and they stay that (guard-8022). Off-switch:
    temp_stale_archive_interval_hours set to 0.

    The verdict comes from the exit code and the JSON the script prints (0 done, 4 an item stayed
    or waits for the next run, 3 refused). "not-applicable" (the local backend, where one machine
    runs every agent and its own review covers its temp/) is routine: no skip key, and it stamps.
    A refusal records a stable `skipped` reason naming its cause (the runner claims, the cited set
    or the process scan unreadable), as does every run that measured nothing, a run that could not
    take an agent's census ("census-unmeasured") and a run that moved nothing while an item stayed
    or its run folder failed ("no-progress"). None of those stamps, so the next tick runs the lane
    again and the skip-streak detector files when the cause never clears: a stamped lane is not-due
    on the ticks between, and a not-due tick records no skip. A run that moved something stamps,
    even when an item stayed. Locks as lane S does. Never raises."""
    interval = float(cfg.get("temp_stale_archive_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    now = now or _dt.datetime.now()
    msp = _machine_state_path(state_path)
    last = load_state(msp).get("last_temp_stale_archive")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "scope": "machine", "last": last,
                    "interval_hours": interval}
    if archive_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint as lanes D-G and S (): a test that did not ASK for
        # this lane must never move the real temp items.
        return {"verdict": "skipped-under-pytest"}
    if archive_cmd is None:
        archive_cmd = [sys.executable, str(SCRIPT_DIR / "temp-stale-archive.py"),
                       "--apply", "--format", "json",
                       "--time-budget-s", str(max(60, LANE_R_TIMEOUT - 300))]
    lock = msp.parent / LANE_R_LOCK_NAME
    try:
        holder = _take_lane_s_lock(lock, LANE_R_TIMEOUT)
    except OSError as exc:                      # a mover that cannot show it runs alone does not run
        return _lane_g_unmeasured("lock-error", error=str(exc)[:200])
    if holder is not None:
        return {"verdict": "running", "scope": "machine", **holder}
    try:
        proc = subprocess.run(archive_cmd, capture_output=True, text=True,
                              timeout=LANE_R_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return _lane_g_unmeasured("timeout", timeout_s=LANE_R_TIMEOUT)
    except Exception as exc:
        return _lane_g_unmeasured("spawn-error", error=str(exc)[:200])
    finally:
        try:
            lock.unlink()
        except OSError:
            pass
    try:
        doc = json.loads((proc.stdout or "").strip() or "{}")
        meta = doc["meta"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return _lane_g_unmeasured("archive-error", rc=proc.returncode,
                                  stderr=(proc.stderr or "").strip()[-400:])
    ap = doc.get("apply") or {}
    out = {"rc": proc.returncode,
           "claims": (meta.get("claims") or {}).get("provenance"),
           "agents": {a: d.get("status") for a, d in (doc.get("agents") or {}).items()},
           "totals": {v: t.get("items") for v, t in (doc.get("totals") or {}).items()},
           "apply": {**{k: ap.get(k) for k in ("planned", "moved", "moved_files", "moved_bytes",
                                              "unlogged", "deferred")},
                     "run_dirs": ap.get("run_dirs") or [],
                     "not_moved": (ap.get("not_moved") or [])[:5],
                     "not_moved_total": len(ap.get("not_moved") or []),
                     "errors": (ap.get("errors") or [])[:5]} if ap else None}
    if doc.get("not_applicable"):
        out["verdict"] = "not-applicable"
    elif doc.get("refused"):
        out["verdict"], out["refused"] = "refused", doc["refused"]
        out["skipped"] = "refused: %s" % (doc.get("refused_code") or "unknown")
    elif proc.returncode == 4:
        out["verdict"] = "partial"          # an item stayed (in use, or it did not verify); the next run retries
    elif proc.returncode == 0:
        out["verdict"] = "ok"
    else:
        out["verdict"] = out["skipped"] = "archive-error"
    if doc.get("unmeasured") and out["verdict"] in ("ok", "partial"):
        out["unmeasured"] = doc["unmeasured"]
        out["skipped"] = "census-unmeasured"        # an agent's items went unjudged this run
    elif out["verdict"] == "partial" and not ap.get("moved"):
        out["skipped"] = "no-progress"              # a cause that never clears must reach the streak
    if (out["verdict"] in ("ok", "partial", "not-applicable") and not ap.get("deferred")
            and not out.get("skipped")):
        # Same re-read idiom as lanes D, F, G and S: save_state swallows a failed write.
        stamp = now.strftime("%Y-%m-%dT%H:%M:%S")
        fresh = load_state(msp)
        fresh["last_temp_stale_archive"] = stamp
        save_state(msp, fresh)
        if load_state(msp).get("last_temp_stale_archive") != stamp:
            out["machine_stamp"] = "unwritten"
    return out


def run_lane_x(cfg: dict, state_path: Path | None = None,
               retire_cmd_fn=None, now: _dt.datetime | None = None) -> dict:
    """Retire this machine's temp/scratch-archive-* folders of every agent that are past the
    retention age (scratch-archive-retire.py --apply, one agent at a time).

    WHY. session-scratch-sweep.py writes temp/scratch-archive-<run>/ folders and nothing else
    ever retired them (g-378-18201 landed the retiring step, g-378-18297 wires it here). The
    owner's directive of 2026-12-12: "no scratch files left behind unswept". A folder older
    than scratch_archive_retire_age_days (default 30) moves into
    core/logs/scratch-graveyard/scratch-retire-<agent>-<folder>-<stamp>/ behind a tombstone receipt
    OUTSIDE temp/, verified by SHA256SUMS first, cited folders refused (fail closed). A
    move-aside, never a hard delete.

    The effect is per machine (the folders are machine-local: temp/scratch is never synced,
    owncloud_sync.py _is_machine_local), so the lane runs on the MACHINE stamp alone, as
    lanes F, G, R and S do. It is NOT gated by `shadow`, which holds back deleters: the
    folders are already swept-aside archives, the move is a move-aside with a receipt, and
    shadow ships true on every box so a gated lane never applies. Off-switch:
    scratch_archive_retire_interval_hours set to 0.

    The verdict comes from each agent's exit code and JSON (0 ok, 4 an agent had a refusal —
    cited or young folders stay for a later run, 3 refused). A run retires what it can and
    stamps when it measured something; a refusal-only run still stamps (the refusals are the
    script's own verdicts, not a lane failure) unless the script could not be parsed. A run
    that measured nothing (no agent on the box, or every agent empty) is "not-applicable"
    and stamps. Never raises."""
    interval = float(cfg.get("scratch_archive_retire_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    age_days = float(cfg.get("scratch_archive_retire_age_days") or 30)
    now = now or _dt.datetime.now()
    msp = _machine_state_path(state_path)
    last = load_state(msp).get("last_scratch_archive_retire")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "scope": "machine", "last": last,
                    "interval_hours": interval}
    if retire_cmd_fn is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint as lanes D-G, R and S (): a test that did not ASK
        # for this lane must never move the real archives.
        return {"verdict": "skipped-under-pytest"}
    agents = _lane_x_agents()
    if not agents:
        return {"verdict": "not-applicable", "scope": "machine",
                "note": "no agent dirs under the agents root"}
    per_agent: dict[str, dict] = {}
    retired_total = refused_total = 0
    worst_rc = 0
    for agent in agents:
        if retire_cmd_fn is not None:
            cmd = retire_cmd_fn(agent, age_days)
        else:
            cmd = [sys.executable, str(SCRIPT_DIR / "scratch-archive-retire.py"),
                   "--agent", agent, "--apply", "--format", "json",
                   "--older-than-days", str(age_days)]
        lock = msp.parent / LANE_X_LOCK_NAME
        try:
            holder = _take_lane_s_lock(lock, LANE_X_TIMEOUT)
        except OSError as exc:                      # a mover that cannot show it runs alone does not run
            return _lane_g_unmeasured("lock-error", error=str(exc)[:200])
        if holder is not None:
            return {"verdict": "running", "scope": "machine", **holder}
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=LANE_X_TIMEOUT, cwd=str(PROJECT_ROOT))
        except subprocess.TimeoutExpired:
            return _lane_g_unmeasured("timeout", timeout_s=LANE_X_TIMEOUT)
        except Exception as exc:
            return _lane_g_unmeasured("spawn-error", error=str(exc)[:200])
        finally:
            try:
                lock.unlink()
            except OSError:
                pass
        try:
            doc = json.loads((proc.stdout or "").strip() or "{}")
        except (json.JSONDecodeError, TypeError):
            per_agent[agent] = {"verdict": "retire-error",
                                "rc": proc.returncode,
                                "stderr": (proc.stderr or "").strip()[-200:]}
            worst_rc = max(worst_rc, 1)
            continue
        retired_total += int(doc.get("retired") or 0)
        refused_total += int(doc.get("refused") or 0)
        if proc.returncode not in (0, 4):
            worst_rc = max(worst_rc, 1)
        per_agent[agent] = {"rc": proc.returncode,
                            "retired": doc.get("retired", 0),
                            "refused": doc.get("refused", 0),
                            "folders": [r.get("verdict") for r in (doc.get("results") or [])][:10]}
    out = {"scope": "machine", "agents": per_agent,
           "retired": retired_total, "refused": refused_total, "age_days": age_days}
    if worst_rc:
        out["verdict"] = "partial"          # an agent's folders stayed (cited or young); the next run retries
    elif retired_total:
        out["verdict"] = "ok"
    else:
        out["verdict"] = "not-applicable"   # nothing on this box was past the age this run
    if out["verdict"] == "partial" and not retired_total:
        out["skipped"] = "no-progress"      # refusals that never clear must reach the streak
    if out["verdict"] in ("ok", "not-applicable") and not out.get("skipped"):
        stamp = now.strftime("%Y-%m-%dT%H:%M:%S")
        fresh = load_state(msp)
        fresh["last_scratch_archive_retire"] = stamp
        save_state(msp, fresh)
        if load_state(msp).get("last_scratch_archive_retire") != stamp:
            out["machine_stamp"] = "unwritten"
    return out


def _lane_x_agents() -> list[str]:
    """Agent names with a dir under the agents root, sorted. Never raises.
    Enumeration is enumerate_agent_confs() (the repo's agent-discovery idiom,
    _paths.py:54) narrowed to agents that actually hold a temp/ dir."""
    try:
        from _paths import enumerate_agent_confs
        names = set()
        for conf in enumerate_agent_confs():
            agent_dir = conf.parent                  # agents/<name>/local-paths.conf
            if (agent_dir / "temp").is_dir():
                names.add(agent_dir.name)
        return sorted(names)
    except Exception:
        return []


# ── Lane W: working-memory temps () ──────────────────────────────

def run_lane_w(cfg: dict, agent: str, sweep_cmd: list[str] | None = None) -> dict:
    """wm_temp_hygiene.py sweep --apply for the BOUND agent: the per-writer temps
    (working-memory.yaml.<8 chars>.tmp) that a writer killed mid-dump leaves in its
    session dirs, at least wm_temp_sweep_age_minutes old, each archived behind a
    RECEIPT.json, verified and removed. One measured 10,559,611 bytes and five days old
    on the reducer box, because nothing swept it (g-115-13517).

    THIS LANE WRITES, and like lane G it is NOT gated by shadow: shadow ships true on
    every box, so a gated lane would leave the orphan where it is. The sweep archives
    first and removes a temp only while it still matches its archive.

    NO STAMP: the sweep is a directory scan, so it runs on every executed tick and a temp
    is gone within one tick interval of passing the age gate. A run that cannot archive
    (archive-failed) or leaves a temp behind (partial) records under 'skipped', so the
    skip-streak detector files when it never clears (the lane G idiom). Never raises."""
    age = float(cfg.get("wm_temp_sweep_age_minutes") or 0)
    if age <= 0:
        return {"verdict": "disabled"}
    if sweep_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint as lanes D-G and S (): a test that did not ASK for this
        # lane must never sweep a real agent's session dirs.
        return {"verdict": "skipped-under-pytest"}
    try:
        if sweep_cmd is None:
            sweep_cmd = [sys.executable, str(SCRIPT_DIR / "wm_temp_hygiene.py"), "sweep",
                         "--agent", agent, "--age-minutes", str(age), "--apply",
                         "--caller", "housekeeping-tick lane W"]
        proc = subprocess.run(sweep_cmd, capture_output=True, text=True,
                              timeout=LANE_W_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return _lane_g_unmeasured("timeout", timeout_s=LANE_W_TIMEOUT)
    except Exception as exc:
        return _lane_g_unmeasured("spawn-error", error=str(exc)[:200])
    try:
        doc = json.loads((proc.stdout or "").strip() or "{}")
        status = doc["status"]
    except (ValueError, KeyError, TypeError):
        return _lane_g_unmeasured("unparseable", rc=proc.returncode,
                                  stderr=(proc.stderr or "").strip()[-400:])
    out = {"status": status, "found": doc.get("found"), "eligible": doc.get("eligible"),
           "younger_than_gate": doc.get("younger_than_gate"), "removed": doc.get("removed"),
           "archive": doc.get("archive"), "receipt": doc.get("receipt")}
    if status in ("nothing-to-sweep", "swept"):
        out["verdict"] = "ok"
    else:
        out["verdict"] = out["skipped"] = status
    return out


# ── Lane O: temp orphan archive (copy-verify-move, no hard delete) ──────────

def run_lane_o(cfg: dict, state_path: Path | None = None,
               sweep_cmd: list[str] | None = None,
               now: _dt.datetime | None = None) -> dict:
    """Move week-old pending temp items into a box-local archive on boxes that do NOT
    run that agent's main session (g-353-13724).

    The temp review runs only where an agent's MAIN session runs; a box with no runner
    claim never uploads temp/ (owncloud_sync sweep owned-prune), so nobody else sees
    those files and the local copy is the only one. This lane archives them — it deletes
    NOTHING. Every file is copied to core/logs/temp-archive/<agent>/temp-archive-<stamp>/,
    read back and verified (sha256, count, bytes), and only then is the original removed
    from temp/ (a MOVE, never a hard delete: archive-before-delete). The archive has NO
    EXPIRY (owner directive): nothing in this repo prunes it.

    The LOAD-BEARING GUARD lives inside temp-orphan-archive.py, not here: all four
    conditions must hold before ANYTHING moves — (1) the claim read succeeded with
    provenance 'live-claims'; (2) this machine holds no claim for the agent; (3) another
    machine holds a fresh RUNNING claim for it; (4) the storage backend is not local.
    'transient-error' and 'unknown-machine' return an EMPTY owned set, so reading empty
    as "not mine" would move the main box's own files — the lane never acts on any other
    provenance. An agent running nowhere (no row, or no fresh RUNNING row elsewhere)
    moves nothing. The claim guard is PURE and unit-tested; this lane only wires it to a
    cadence.

    THIS LANE DELETES (as a move), and unlike lanes A and B it is NOT gated by `shadow`:
    it has its own switch, the MACHINE stamp at temp_orphan_archive_interval_hours
    (default 24; 0 turns it off), because shadow ships true on every box and a gated
    deleter never applied. One run of the machine at a time, by a lock file
    (core/logs/temp-orphan-archive-lane.lock; the script takes its own
    core/logs/temp-archive.lock, so the two must differ); a lock older than
    LANE_O_TIMEOUT belongs to a killed run and is replaced. NEVER raises."""
    interval = float(cfg.get("temp_orphan_archive_interval_hours") or 0)
    if interval <= 0:
        return {"verdict": "disabled"}
    now = now or _dt.datetime.now()
    msp = _machine_state_path(state_path)
    last = load_state(msp).get("last_temp_orphan_archive")
    if last:
        parsed = parse_naive_iso(str(last))
        if parsed is not None and (now - parsed).total_seconds() < interval * 3600:
            return {"verdict": "not-due", "scope": "machine", "last": last,
                    "interval_hours": interval}
    if sweep_cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        # Same chokepoint as lanes D-G (): a test that did not ASK for
        # this lane must never move the real temp items.
        return {"verdict": "skipped-under-pytest"}
    if sweep_cmd is None:
        sweep_cmd = [sys.executable, str(SCRIPT_DIR / "temp-orphan-archive.py"),
                     "--all-agents", "--apply", "--format", "json",
                     "--time-budget-s", str(max(60, LANE_O_TIMEOUT - 300))]
    lock = msp.parent / LANE_O_LOCK_NAME
    try:
        holder = _take_lane_s_lock(lock, LANE_O_TIMEOUT)
    except OSError as exc:                      # a deleter that cannot show it runs alone does not run
        return _lane_g_unmeasured("lock-error", error=str(exc)[:200])
    if holder is not None:
        return {"verdict": "running", "scope": "machine", **holder}
    try:
        proc = subprocess.run(sweep_cmd, capture_output=True, text=True,
                              timeout=LANE_O_TIMEOUT, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return _lane_g_unmeasured("timeout", timeout_s=LANE_O_TIMEOUT)
    except Exception as exc:
        return _lane_g_unmeasured("spawn-error", error=str(exc)[:200])
    finally:
        try:
            lock.unlink()
        except OSError:
            pass
    try:
        doc = json.loads((proc.stdout or "").strip() or "{}")
    except (json.JSONDecodeError, TypeError):
        return _lane_g_unmeasured("sweep-error", rc=proc.returncode,
                                  stderr=(proc.stderr or "").strip()[-400:])
    summary = doc.get("summary") or {}
    agents = doc.get("agents") or {}
    out = {"rc": proc.returncode,
           "summary": {k: summary.get(k) for k in ("moved", "left", "deferred")},
           "agents": {a: {"acted": (r.get("claim") or {}).get("may_act"),
                          "moved": len(r.get("moved") or []),
                          "left": len(r.get("left") or []),
                          "deferred": r.get("deferred", 0)}
                      for a, r in agents.items()},
           "mode": doc.get("mode")}
    # The script's own error surface: a claim read that failed names itself here.
    err_agents = {a: r.get("error") for a, r in agents.items() if r.get("error")}
    if err_agents:
        out["claim_errors"] = err_agents
    if doc.get("error"):
        # lock-error / lock-held: the script refused to run at all.
        out["verdict"] = out["skipped"] = "refused"
        out["refused"] = doc["error"]
    elif proc.returncode == 4:
        out["verdict"] = "partial"          # deferred items stay and wait for the next tick
    elif proc.returncode == 0:
        out["verdict"] = "ok"
    else:
        out["verdict"] = out["skipped"] = "sweep-error"
    if out["verdict"] in ("ok", "partial") and not summary.get("deferred"):
        # Same re-read idiom as lanes D, F, G and S: save_state swallows a failed write.
        stamp = now.strftime("%Y-%m-%dT%H:%M:%S")
        fresh = load_state(msp)
        fresh["last_temp_orphan_archive"] = stamp
        save_state(msp, fresh)
        if load_state(msp).get("last_temp_orphan_archive") != stamp:
            out["machine_stamp"] = "unwritten"
    return out


# ── Lane L: scratch leak census (report-only) ───────────────────────────────

def _new_files(root: Path, cutoff: float, now: float) -> tuple[int, float, str | None]:
    """(files written after `cutoff`, the newest such write time, its path) under root.
    Uses scandir's cached stat, so a big tree costs one listing per directory.
    A symlink or a junction is ONE entry, judged by its own times and never walked:
    is_dir(follow_symlinks=False) is True for a junction (guard-7887), so walking it
    counted its target's writes as leaks and missed a new link whose target held only
    old files. An mtime later than `now` is forged or skewed and would read as new
    until that date (fixture trees stamped 2027 and 2030, g-115-15230 and
    g-115-15407), so its ctime, which utime() cannot set, stands in as the write
    time."""
    count, newest, sample = 0, 0.0, None
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        link = e.is_symlink() or _is_junction(e)
                        if e.is_dir(follow_symlinks=False) and not link:
                            stack.append(Path(e.path))
                        elif link or e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            m = st.st_mtime
                            if m > now:
                                m = min(m, st.st_ctime)
                            if m > cutoff:
                                count += 1
                                if m > newest:
                                    newest, sample = m, e.path
                    except OSError:
                        continue
        except OSError:
            continue
    return count, newest, sample


def run_lane_l(cfg: dict, scratchpad_root: str | None, agents_root_fn=None,
               state_path: Path | None = None, now: float | None = None) -> dict:
    """Where session scratch must no longer land, count the files written since this
    box first ran the lane and inside scratch_leak_window_hours: every agent's
    sessions/<SID>/scratch/ and session/scratch/ on this box, and this project's
    harness scratchpads. Any count is a write path the hooks did not stop.

    REPORT-ONLY and NOT gated by `shadow`: it deletes nothing (lane S drains these
    homes). The first-run stamp keeps a box's pre-rollout writes out of the
    count. System temp is not counted: a file there cannot be traced to an
    agent. Never raises."""
    window = float(cfg.get("scratch_leak_window_hours") or 0)
    if window <= 0:
        return {"verdict": "disabled"}
    if os.environ.get("PYTEST_CURRENT_TEST") and (agents_root_fn is None or state_path is None):
        # Same chokepoint as lanes D-G (): a test must name both the
        # tree this lane walks and the stamp it writes, or the lane stays off.
        return {"verdict": "skipped-under-pytest"}
    out: dict = {"verdict": "clean", "new_files": 0, "where": []}
    try:
        now_dt = _dt.datetime.fromtimestamp(now) if now is not None else _dt.datetime.now()
        msp = _machine_state_path(state_path)
        state = load_state(msp)
        since = parse_naive_iso(str(state.get("scratch_leak_since") or ""))
        if since is None:                       # first run on this box: count from now on
            since = now_dt
            state["scratch_leak_since"] = since.strftime("%Y-%m-%dT%H:%M:%S")
            save_state(msp, state)
        cutoff = max(since, now_dt - _dt.timedelta(hours=window))
        out["cutoff"] = cutoff.strftime("%Y-%m-%dT%H:%M:%S")
        roots: list[Path] = []
        ar = agents_root_fn if agents_root_fn is not None else agents_root
        if ar is not None:
            for adir in sorted(Path(ar()).iterdir()):
                if adir.is_dir():
                    roots += sorted((adir / SESSIONS_DIRNAME).glob("*/scratch"))
                    roots.append(adir / SESSION_DIRNAME / "scratch")
        if scratchpad_root:
            roots += sorted((Path(scratchpad_root) / project_slug()).glob("*/scratchpad"))
        for r in roots:
            if not r.is_dir() or r.is_symlink():
                continue
            n, newest, sample = _new_files(r, cutoff.timestamp(), now_dt.timestamp())
            if n:
                out["new_files"] += n
                out["where"].append({"dir": str(r), "files": n, "sample": sample,
                                     "newest": _dt.datetime.fromtimestamp(newest).strftime(
                                         "%Y-%m-%dT%H:%M:%S")})
        out["where"] = out["where"][:10]
        if out["new_files"]:
            out["verdict"] = "leak"
    except Exception as exc:
        out["verdict"] = out["skipped"] = "error"       # skip_streaks reads `skipped`
        out["error"] = str(exc)[:200]
    return out


# ── Lane M: future-clock scan of the bound agent's execution diary (report-only) ──

def _diary_rows_via_wrapper() -> list:
    """The bound agent's diary through its own wrapper, never the raw file ()."""
    from _runtime_bash import bash_cmd                      # guard-580
    cp = subprocess.run(bash_cmd(str(SCRIPT_DIR / "execution-diary.sh"), "read",
                                 "--limit", "200000", "--json"),
                        capture_output=True, text=True, timeout=120)
    if cp.returncode != 0:
        raise RuntimeError("execution-diary.sh read rc=%d: %s" % (cp.returncode, cp.stderr[-120:]))
    data = json.loads(cp.stdout)
    return [r for r in data if isinstance(r, dict)]


def _ledger_rows_via_wrapper(since: str) -> list:
    """The grooming ledger's evidence notes since `since`, through its own wrapper, never the raw file
    (g-115-15432). Only `evidence.note` is typed when the row is written: outcome_note and progress_note
    are copied from goal records written earlier, so a clock time in them says nothing about the row's
    timestamp. A page the wrapper cut short is an error, not a clean window."""
    from _runtime_bash import bash_cmd                      # guard-580
    cp = subprocess.run(bash_cmd(str(SCRIPT_DIR / "groom-ledger.sh"), "--since", since, "--limit", "200000"),
                        capture_output=True, text=True, timeout=120)
    if cp.returncode != 0:
        raise RuntimeError("groom-ledger.sh rc=%d: %s" % (cp.returncode, cp.stderr[-120:]))
    data = json.loads(cp.stdout)
    if data.get("truncated") is not False:
        raise RuntimeError("groom-ledger.sh page cut short: %d of %s row(s)"
                           % (len(data.get("rows") or []), data.get("matched")))
    return [{"timestamp": r.get("ts"), "content": r["evidence"]["note"], "goal_id": r.get("goal_id")}
            for r in data["rows"] if isinstance(r.get("evidence"), dict) and r["evidence"].get("note")]


def run_lane_m(cfg: dict, rows_fn=None, now=None, ledger_rows_fn=None) -> dict:
    """Scan the last `future_clock_window_hours` of the bound agent's execution diary and of the grooming
    ledger's evidence notes for a clock time typed shortly after its own row's timestamp
    (future-clock-scan.py, g-115-14214). Gives that detective a cadence call site (g-115-15432).

    Not gated by `shadow`: the lane deletes nothing, and do_run files one deduped Investigate on a flag.
    A flag is a hypothesis (guard-2028): the weeks measured so far flagged only false positives (last
    night's time cited after midnight, an event on an earlier day cited without its date), so the record
    carries rows scanned and flagged per feed plus a sample for a reader to classify. A feed that fails
    names itself in `error` and never reads as clean. Never raises."""
    window = float(cfg.get("future_clock_window_hours") or 0)
    if window <= 0:
        return {"verdict": "disabled"}
    now = now or _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    since = (now - _dt.timedelta(hours=window)).strftime("%Y-%m-%dT%H:%M:%S")
    injected = {"diary": rows_fn, "groom_ledger": ledger_rows_fn}
    live = {"diary": _diary_rows_via_wrapper, "groom_ledger": lambda: _ledger_rows_via_wrapper(since)}
    under_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    feeds = [(name, injected[name] or live[name]) for name in live if injected[name] or not under_pytest]
    if not feeds:
        return {"verdict": "skipped-under-pytest"}      # same chokepoint as lanes D-G and L
    out: dict = {"verdict": "clean", "rows_scanned": 0, "rows_flagged": 0, "sample": [], "feeds": {}}
    try:
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location("future_clock_scan", SCRIPT_DIR / "future-clock-scan.py")
        fcs = _ilu.module_from_spec(spec)
        spec.loader.exec_module(fcs)
    except Exception as exc:
        return {"verdict": "error", "skipped": "error", "error": ("scan: " + str(exc))[:200]}
    errors = []
    for name, rows_of in feeds:
        try:
            total, flagged, hits = fcs.scan_rows(rows_of(), window / 24.0, "timestamp", "content", now=now)
        except Exception as exc:                        # one feed down must not hide the other
            out["feeds"][name] = {"error": str(exc)[:200]}
            errors.append("%s: %s" % (name, str(exc)[:120]))
            continue
        out["feeds"][name] = {"rows_scanned": total, "rows_flagged": flagged}
        out["rows_scanned"] += total
        out["rows_flagged"] += flagged
        out["sample"] += [dict(h, feed=name) for h in hits[:3]]
    if out["rows_flagged"]:
        out["verdict"] = "flagged"
    if errors:
        out["skipped"] = "error"                        # skip_streaks reads `skipped`
        out["error"] = "; ".join(errors)[:200]
        if not out["rows_flagged"]:
            out["verdict"] = "error"
    return out


# ── record + Investigate ────────────────────────────────────────────────────

def _log_path() -> Path:
    env = os.environ.get("HK_LOG_PATH")
    if env:
        return Path(env)
    agent = os.environ.get("MIND_AGENT") or "unbound"
    return SCRIPT_DIR.parent / "logs" / f"housekeeping-{agent}.jsonl"


def _filer_id() -> str:
    """Who filed this goal, and from WHICH BOX — resolved, never a placeholder.

    An unbound tick (MIND_AGENT unset) is the ordinary case for the cadence
    runner, not an edge case, and it used to render as a self-referential
    placeholder telling the reader to consult the very description that was
    asking them to identify the box. (The retired placeholder token is
    deliberately NOT quoted here: this file is inside the scan surface of the
    test that asserts the token is gone, so quoting it would make this
    docstring a standing violation and force a self-exclusion — guard-1855.)
    On a multi-box fleet the reader then cannot
    tell which machine's ledger to open, and the triage step that says to read
    the ledger "on the filing box" has no referent (g-358-150; first live
    instance g-115-10153, filed by the unbound tick 2026-09-17).
    """
    agent = os.environ.get("MIND_AGENT") or "unbound"
    return f"{agent}@{socket.gethostname()}"


def _box_signal(base: str) -> str:
    """The dedup key of a finding about THIS box. Under one fleet-wide key, one box's open or
    fresh goal hid every other box's distinct finding (g-115-16567)."""
    return f"{base}@{socket.gethostname()}"


def append_record(record: dict, log_path: Path | None = None) -> None:
    p = log_path or _log_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, separators=(",", ":")) + "\n")
    except Exception as exc:
        print(f"[housekeeping-tick] record append failed: {exc}", file=sys.stderr)


def _recent_investigate_exists(origin_signal: str) -> bool:
    """Deduped-filing gate — cold-snapshot-tick's read_any idiom verbatim:
    fails CLOSED (True = suppress) when the queues cannot actually be READ,
    guard-487; an absent file counts as unread, not as no-duplicate.

    Suppresses while a goal with the origin_signal is still OPEN, or was created
    in the last DEDUP_HOURS (g-358-153). The window alone let a persistent
    condition re-file every 48h beside its open twin; the add-goal duplication
    gate refused that attempt (measured rc=1), so every later tick paid a daemon
    round trip to record a failure. Closing the goal releases the suppression
    (guard-3419), so a condition that outlives its goal can still re-file.
    Lane E rides the same predicate (g-358-151): a frozen seed stays stale on
    every tick, so its open goal must suppress at any age. One predicate, not a
    per-caller flag (reconciled g-358-156).

    Under a box-qualified key (_box_signal) a `candidate` goal is open too: the
    filers' own goals wait in that tier, so each box re-filed an identical twin
    every 48 h (g-115-16567). The lane M ledger key is bare and counts a candidate as
    open for the same reason (g-115-16837); every other bare key keeps the three statuses."""
    open_statuses = OPEN_STATUSES + (
        ("candidate",) if "@" in origin_signal or origin_signal == FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL else ())
    cutoff = _dt.datetime.now() - _dt.timedelta(hours=DEDUP_HOURS)
    if WORLD_DIR is None and AGENT_DIR is None:
        return True
    paths = [Path(p) / "aspirations.jsonl" for p in (WORLD_DIR, AGENT_DIR) if p]
    read_any = False
    for qp in paths:
        try:
            text = qp.read_text(encoding="utf-8", errors="replace")
            read_any = True
        except OSError:
            continue
        for line in text.splitlines():
            if origin_signal not in line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            for g in (rec.get("goals") or []):
                if (g.get("origin_signal") or "") != origin_signal:
                    continue
                if g.get("status") in open_statuses:
                    return True
                created = g.get("created_at") or ""
                try:
                    if _dt.datetime.fromisoformat(str(created)) > cutoff:
                        return True
                except (ValueError, TypeError):
                    continue
    return False if read_any else True


def file_investigate(reason: str, detail: str) -> dict:
    """ONE deduped Investigate for a degraded/failed armed run."""
    signal = _box_signal(ORIGIN_SIGNAL)
    if _recent_investigate_exists(signal):
        return {"filed": False, "suppressed": "recent-duplicate"}
    filer = _filer_id()
    payload = {
        "title": f"Investigate: housekeeping tick reported {reason} — the "
                 f"cadence purge ran unmeasured or not at all",
        "description": (
            f"housekeeping-tick.py ({filer}) executed an ARMED run whose Lane A "
            f"did not report verdict=ok. Detail: {detail}\n\n"
            f"A degraded run means temp-drain-purge.sh could not determine the "
            f"cited set (citation_lookup!=ok): Lane 1 degraded to the legacy "
            f"allow-list and Lane 2 was skipped — its numbers are UNMEASURED, "
            f"not clean, per the purge's own header. Triage: (1) read the last "
            f"record in {_log_path()} on {socket.gethostname()}; (2) run "
            f"`python3 core/scripts/temp-citation-ratchet.py --cited-paths` by "
            f"hand and read its stderr; (3) re-run "
            f"`bash core/scripts/temp-drain-purge.sh --dry-run` and check "
            f"citation_lookup in the JSON."
        ),
        "priority": "MEDIUM",
        "participants": ["agent"],
        "category": "infrastructure",
        "origin_signal": signal,
        "work_class": "framework",
        "intended_agent": "either",
        "tags": ["housekeeping-tick", "temp-store", "citation-integrity"],
    }
    return _add_goal(payload)


def file_mind_seed_stale_investigate(reason: str, detail: str) -> dict:
    """ONE deduped Investigate for a MEASURED lane E stale verdict ().

    On its OWN origin signal: the shared ORIGIN_SIGNAL let a lane A Investigate
    suppress this one for 48h (and the reverse). Dedups on an open goal at any
    age too (the shared OPEN_STATUSES predicate), because a frozen seed stays stale on every tick."""
    if _recent_investigate_exists(MIND_SEED_STALE_ORIGIN_SIGNAL):
        return {"filed": False, "suppressed": "recent-or-open-duplicate"}
    filer = _filer_id()
    payload = {
        "title": "Investigate: mind-seed publish key measured STALE with a "
                 "publish due — live environments may be frozen on an old seed",
        "description": (
            f"housekeeping-tick.py lane E ({filer}) measured the published "
            f"mind-seed key STALE ({reason}). Since g-358-151 the detector "
            f"returns stale only when the key is past its age threshold AND the "
            f"source repo's main HEAD is not the served source_sha "
            f"(publish_due=yes) or could not be read (publish_due=unknown), so "
            f"this is not an idle staging branch. Lane E record: {detail}\n\n"
            f"Triage: (1) run the detector by hand and read its PUBLISH-DUE "
            f"line; (2) check that the publish workflow is enabled, its paths: "
            f"filter still matches, its OIDC trust is intact and its branch was "
            f"not renamed (world convention mind-seed-rollout.md); (3) a publish "
            f"that is due and did not run is the silent-freeze class — the "
            f"workflow's own failure alert cannot fire on it."
        ),
        "priority": "HIGH",
        "participants": ["agent"],
        "category": "infrastructure",
        "origin_signal": MIND_SEED_STALE_ORIGIN_SIGNAL,
        "work_class": "framework",
        "intended_agent": "either",
        "tags": ["housekeeping-tick", "mind-seed", "silence-detector"],
    }
    return _add_goal(payload)


def file_scratch_leak_investigate(reason: str, detail: str) -> dict:
    """ONE deduped Investigate for a lane L leak, on its own origin signal. It files
    in shadow too: filing deletes nothing, and every box runs shadow."""
    signal = _box_signal(SCRATCH_LEAK_ORIGIN_SIGNAL)
    if _recent_investigate_exists(signal):
        return {"filed": False, "suppressed": "recent-or-open-duplicate"}
    filer = _filer_id()
    return _add_goal({
        "title": f"Investigate: session scratch written outside its one home "
                 f"({reason}) — a write path the hooks did not stop",
        "description": (
            f"housekeeping-tick.py lane L ({filer}) found files written recently "
            f"where session scratch must no longer land. Detail: {detail}\n\n"
            f"Since 2026-11-09 session scratch has one home, "
            f"agents/<agent>/temp/scratch/<SID>/ (temp-store.md), and the hooks "
            f"deny Write/Edit and Bash writes to sessions/<SID>/scratch/, "
            f"session/scratch/ and the harness scratchpad. A new file there is a "
            f"writer the hooks cannot see: a script that builds the path itself, a "
            f"Bash write the hook cannot parse, or a job started before the hooks "
            f"shipped. Triage on {socket.gethostname()}: (1) list the newest files "
            f"in each named dir; (2) find the writer (grep the framework for the "
            f"path shape, check running jobs); (3) route it to temp/scratch/<SID>/ "
            f"or extend the shared predicate in _path_roots.py. Lane S moves what "
            f"sits in the retired homes aside after 7 idle days, on every box and "
            f"for every agent, unless scratch_sweep_interval_hours is 0."
        ),
        "priority": "MEDIUM",
        "participants": ["agent"],
        "category": "infrastructure",
        "origin_signal": signal,
        "work_class": "framework",
        "intended_agent": "either",
        "tags": ["housekeeping-tick", "scratch", "leak"],
    })


def _file_future_clock(signal: str, rows_in: str, reader_note: str, reason: str, detail: str) -> dict:
    """ONE deduped Investigate for a lane M flag under `signal`. It files in shadow too: filing deletes
    nothing, and the goal is what puts the rows in front of a Body (g-115-15432). `rows_in` names the feed
    in the title; `reader_note` says who can read those rows."""
    if _recent_investigate_exists(signal):
        return {"filed": False, "suppressed": "recent-or-open-duplicate"}
    filer = _filer_id()
    return _add_goal({
        "title": f"Investigate: a clock time typed shortly after its own row's timestamp in {rows_in} ({reason}) — "
                 f"typed from estimate, or a false positive to classify",
        "description": (
            f"housekeeping-tick.py lane M ({filer}) found rows whose text carries a clock time shortly "
            f"after the row's own timestamp (future-clock-scan.py: more than SLACK_S and at most "
            f"MAX_AHEAD_S ahead, no deadline or schedule word before it). The rows, as the lane saw "
            f"them:\n{detail}\n\n"
            f"A flag is a hypothesis, not a finding (guard-2028). Triage: (1) for each row, compare the "
            f"clock time with the moment the row was written, which is its timestamp: a time typed from "
            f"estimate instead of `date -u` is a true positive; a time cited from an earlier day without "
            f"its date, a stated schedule or a copied log time is a false positive; (2) a true positive: "
            f"name the authoring path that typed it and put the corrected time where a reader of that row "
            f"will see it; (3) all false positives: close with each class named, and change DEADLINE_WORDS, "
            f"SCHEDULE_WORDS or MAX_AHEAD_S in future-clock-scan.py only against a replay over a week or "
            f"more of rows, never on the row in hand. "
            f"{reader_note} Closing this goal releases the dedup for the next window."
        ),
        "priority": "MEDIUM",
        "participants": ["agent"],
        "category": "framework",
        "origin_signal": signal,
        "work_class": "framework",
        "intended_agent": "either",
        "tags": ["housekeeping-tick", "future-clock", "typed-from-estimate"],
    })


def file_future_clock_investigate(reason: str, detail: str) -> dict:
    """Lane M, DIARY feed: the rows are this box's own, so the key names the box ()."""
    return _file_future_clock(
        _box_signal(FUTURE_CLOCK_ORIGIN_SIGNAL), "an execution diary",
        "The scan reads the filing box's diary, so the rows are quoted above: a Body on another box "
        "cannot read that diary.", reason, detail)


def file_future_clock_ledger_investigate(reason: str, detail: str) -> dict:
    """Lane M, GROOMING-LEDGER feed: one store every box scans, so a row seen by N boxes files ONE goal
    under a key that names no box (g-115-16837)."""
    return _file_future_clock(
        FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL, "the shared grooming ledger",
        "The scan reads the shared grooming ledger, which every box scans, so one flagged row reaches "
        "every box and files under this one key: this goal covers the fleet, and the rows are quoted above.",
        reason, detail)


def _fold_detector_repeat(refusal_text: str):
    """The duplication gate refused this filing because an open goal already carries every subject it names
    (its detector_repeat check, g-353-13709): the finding HAS an owner, so append the occurrence note to
    that goal and report the filing as suppressed, not failed (guard-4986). None for any other refusal."""
    try:
        from gates import detector_repeat as _dr
        rep = _dr.extract_repeat(refusal_text)
        if rep is None:
            return None
        ok, detail = _dr.fold(rep)
    except Exception:  # noqa: BLE001 - a fold problem must leave the original failure shape intact
        return None
    out = {"filed": False, "suppressed": "detector-repeat", "survivor": rep["survivor"], "folded": ok}
    if not ok:
        out["fold_error"] = detail[:200]
    return out


def _add_goal(payload: dict) -> dict:
    try:
        from _runtime_bash import bash_cmd               # guard-580
        script_path = (SCRIPT_DIR / "aspirations-add-goal.sh").as_posix()
        # The session-start hook carries CLAUDECODE but never MIND_SID, so the subagent
        # write guard would refuse this filing as an unmarked harness writer. The hook
        # hands its own session id down as HK_FILER_SID; only THIS call gets MIND_SID,
        # never the whole run (; subagent-write-census.md).
        env = dict(os.environ)
        if not env.get("MIND_SID") and env.get("HK_FILER_SID"):
            env["MIND_SID"] = env["HK_FILER_SID"]
        result = subprocess.run(
            bash_cmd(script_path, "--source", ASP_SOURCE, ASP_ID), env=env,
            input=json.dumps(payload), capture_output=True, text=True, timeout=30,
        )
    except Exception as exc:
        return {"filed": False, "error": str(exc)[:200]}
    if result.returncode != 0:
        folded = _fold_detector_repeat((result.stderr or "") + "\n" + (result.stdout or ""))
        if folded is not None:
            return folded
        return {"filed": False, "rc": result.returncode,
                "stderr": (result.stderr or "").strip()[:300]}
    return {"filed": True}


def _tail_records(path: Path, n: int) -> list[dict]:
    """The parseable records among the ledger's last `n` lines, oldest first. A
    malformed line is dropped, not back-filled from older lines, so a torn record
    shortens the window and a streak check fails quiet. Reads from the end, so
    the cost stays flat as the unrotated ledger grows."""
    if n <= 0:
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            pos, buf = fh.tell(), b""
            while pos > 0 and buf.count(b"\n") <= n:
                step = min(65536, pos)
                pos -= step
                fh.seek(pos)
                buf = fh.read(step) + buf
    except OSError:
        return []
    records = []
    for line in buf.decode("utf-8", errors="replace").splitlines()[-(n + 1):]:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue                    # also drops a partial first line
        if isinstance(rec, dict):
            records.append(rec)
    return records[-n:]


def _skip_reasons(record: dict) -> dict:
    return {(lane, key): val
            for lane, body in record.items()
            if lane.startswith("lane_") and isinstance(body, dict)
            for key in SKIP_REASON_KEYS
            if isinstance((val := body.get(key)), str) and val}


def skip_streaks(record: dict, history: list[dict], ticks: int) -> list[dict]:
    """Lanes whose skip reason in `record` is identical on the `ticks - 1`
    records before it (g-358-148).

    Every skipped tick writes a correct record, so the ledger alone cannot tell
    a lane that never runs from a quiet one: Lane B skipped on 762 of 762 runs
    over 27 days and nothing noticed (g-358-143). Only lane-body skip keys are
    read, so this detector's own fields in the record can never count as a skip
    (guard-2316)."""
    if ticks <= 0 or len(history) < ticks - 1:
        return []
    window = history[len(history) - (ticks - 1):]
    return [{"lane": lane, "field": key, "reason": reason, "ticks": ticks}
            for (lane, key), reason in sorted(_skip_reasons(record).items())
            if all(_skip_reasons(r).get((lane, key)) == reason for r in window)]


def file_skip_streak_investigate(reason: str, detail: str) -> dict:
    """ONE deduped Investigate for a lane that skips for the same reason every tick."""
    signal = _box_signal(SKIP_STREAK_ORIGIN_SIGNAL)
    if _recent_investigate_exists(signal):
        return {"filed": False, "suppressed": "recent-duplicate"}
    filer = _filer_id()
    return _add_goal({
        "title": f"Investigate: housekeeping tick lane skipped for the same "
                 f"reason on every recent tick ({reason}) — the lane is not running",
        "description": (
            f"housekeeping-tick.py ({filer}) found a lane whose skip reason was "
            f"identical on consecutive ledger records. Detail: {detail}\n\n"
            f"A skipped tick records correctly, so this reads like a quiet lane "
            f"while the lane does no work at all (g-358-143: Lane B skipped 762 "
            f"of 762 runs over 27 days). Triage: (1) read the last records in "
            f"{_log_path()} on the filing box {socket.gethostname()}; (2) find "
            f"where the named lane sets that reason in housekeeping-tick.py and "
            f"re-check its precondition by hand on that box."
        ),
        "priority": "MEDIUM",
        "participants": ["agent"],
        "category": "infrastructure",
        "origin_signal": signal,
        "work_class": "framework",
        "intended_agent": "either",
        "tags": ["housekeeping-tick", "skip-streak"],
    })


# ── entry points ────────────────────────────────────────────────────────────

def do_run(cfg: dict, source: str, investigate_fn=None,
           purge_cmd: list[str] | None = None,
           scratch_root: Path | None = None,
           log_path: Path | None = None,
           archive_cmd: list[str] | None = None,
           sweep_cmd: list[str] | None = None,
           temp_archive_cmd: list[str] | None = None) -> dict:
    """Execute the lanes synchronously and append one record."""
    shadow = bool(cfg.get("shadow", True))
    started = time.time()
    agent = os.environ.get("MIND_AGENT")
    if purge_cmd is None and not agent:
        # temp-drain-purge.sh purges ONE agent's temp/ and refuses with no
        # AGENT_DIR, so an unbound tick can never run it: 819 of 819 unbound
        # records were purge-error (). Not a skip key on purpose — the
        # lane is inapplicable here by design, and the skip-streak detector
        # must not flag it.
        lane_a = {"verdict": "not-applicable-unbound",
                  "note": "no bound agent, so no temp/ to purge"}
    else:
        lane_a = run_lane_a(shadow, purge_cmd=purge_cmd)
    lane_b = run_lane_b(shadow, cfg, scratch_root=scratch_root)
    lane_c = run_lane_c()
    lane_t = run_lane_t(cfg)
    lane_d = run_lane_d(cfg, archive_cmd=archive_cmd)
    lane_e = run_lane_e(cfg)
    lane_f = run_lane_f(cfg)
    lane_g = run_lane_g(cfg)
    lane_s = run_lane_s(cfg, sweep_cmd=sweep_cmd)       # the whole machine: bound agent or not
    lane_o = run_lane_o(cfg)                            # every agent on this machine: bound or not
    lane_r = run_lane_r(cfg, archive_cmd=temp_archive_cmd)   # the whole machine too
    lane_x = run_lane_x(cfg)                            # scratch-archive retirement, every agent
    if not agent:
        # Same reason as lane A: the sweep covers ONE agent's dirs.
        lane_w = {"verdict": "not-applicable-unbound",
                  "note": "no bound agent, so no working-memory temps to sweep"}
    else:
        lane_w = run_lane_w(cfg, agent)
    lane_l = run_lane_l(cfg, lane_b.get("root"))
    if not agent:
        # Lane M reads the BOUND agent's execution diary through execution-diary.sh, which exits 1
        # with no MIND_AGENT: an unbound tick skipped it 20 of 20 ticks as skipped=error
        # (). Not a skip key on purpose, same as lanes A and W.
        lane_m = {"verdict": "not-applicable-unbound",
                  "note": "no bound agent, so no execution diary to scan"}
    else:
        lane_m = run_lane_m(cfg)
    verdict = lane_a.get("verdict") or "ok"
    record = {
        "ts": _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": os.environ.get("MIND_AGENT") or "unbound",
        "source": source,
        "mode": "shadow" if shadow else "armed",
        "verdict": verdict,
        "lane_a": lane_a,
        "lane_b": lane_b,
        "lane_c": lane_c,
        "lane_t": lane_t,
        "lane_d": lane_d,
        "lane_e": lane_e,
        "lane_f": lane_f,
        "lane_g": lane_g,
        "lane_s": lane_s,
        "lane_o": lane_o,
        "lane_r": lane_r,
        "lane_x": lane_x,
        "lane_w": lane_w,
        "lane_l": lane_l,
        "lane_m": lane_m,
        "duration_s": round(time.time() - started, 2),
    }
    if lane_d.get("verdict") in ("spawn-error", "timeout", "unparseable"):
        # Reported on its own channel, NOT folded into the top-level verdict:
        # that field drives lane A's WARN + Investigate path, whose message
        # names lane A specifically.
        #
        # The verdict tuple is EXHAUSTIVE against run_lane_d's failure returns
        # and must be re-derived, never guessed, if that function grows a new
        # one: this hunk arrived from a carrier ref testing ("error", "failed",
        # "partial") — none of which run_lane_d emits — so it merged clean,
        # compiled clean, passed tests, and was INERT (, sig-29).
        print(f"[housekeeping-tick] lane D verdict={lane_d.get('verdict')} — "
              f"transcripts NOT fully archived this tick "
              f"({lane_d.get('error') or lane_d.get('failed_count')})",
              file=sys.stderr)
    if verdict not in ("ok", "not-applicable-unbound"):
        print(f"[housekeeping-tick] WARN — lane A verdict={verdict}; this run "
              f"is UNMEASURED, not clean", file=sys.stderr)
        if not shadow:
            fi = investigate_fn if investigate_fn is not None else file_investigate
            record["investigate"] = fi(verdict, json.dumps(lane_a)[:400])
    if lane_d.get("verdict") not in ("ok", "not-due", "disabled",
                                    "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane D verdict="
              f"{lane_d.get('verdict')}; transcripts NOT archived this run",
              file=sys.stderr)
    # Lane E, on its OWN channel and NOT folded into the top-level verdict —
    # that field drives lane A's WARN + Investigate path, whose message names
    # lane A specifically. Two branches, because the whole point of the lane is
    # that they are different findings:
    #   stale  = a MEASURED customer-facing freeze -> Investigate, shadow or not
    #   others = the probe could not answer -> WARN, no Investigate. Filing on
    #            an unreadable probe would file on every creds/network blip.
    lane_e_verdict = lane_e.get("verdict")
    if lane_e_verdict == "stale":
        print(f"[housekeeping-tick] WARN — lane E: mind-seed publish key is "
              f"STALE (age_hours={lane_e.get('age_hours')}, threshold="
              f"{lane_e.get('threshold_hours')}, publish_due="
              f"{lane_e.get('publish_due')}). Live customer environments may be "
              f"frozen on an old artifact and the publish lane's own failure "
              f"alert CANNOT fire on silence.", file=sys.stderr)
        # FILES IN SHADOW TOO (), like skip streaks (): shadow
        # arms DELETERS and filing deletes nothing. Under the old `if not shadow`
        # this alarm could file nowhere, because every box runs shadow, and the
        # WARN above is invisible when --tick spawns this run with stderr sent to
        # DEVNULL. It measured stale on 24 of 30 ticks on a fleet box and filed nothing.
        # Its own origin signal, so lane A's 48h dedup no longer swallows it.
        fi = (investigate_fn if investigate_fn is not None
              else file_mind_seed_stale_investigate)
        record["investigate_lane_e"] = fi(
            "mind-seed-publish-stale", json.dumps(lane_e)[:400])
    elif lane_e_verdict not in ("ok", "not-due", "disabled",
                                "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane E verdict={lane_e_verdict}; "
              f"mind-seed freshness UNMEASURED this run (not a clean result)",
              file=sys.stderr)
    # Lane F, on its own channel too. `candidates` is a MEASURED finding whose
    # consumer is --stale-notice at the next session start, so nothing is filed
    # here; any verdict outside this tuple means the box went unmeasured.
    if lane_f.get("verdict") not in ("ok", "candidates", "not-due", "disabled",
                                      "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane F verdict={lane_f.get('verdict')}; "
              f"this machine's stale-process report NOT measured this run",
              file=sys.stderr)
    # Lane G, on its own channel too. Any verdict outside this tuple left a store
    # unbounded or unplaced; its `skipped` key is what skip_streaks reads.
    if lane_g.get("verdict") not in ("ok", "not-due", "disabled",
                                      "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane G verdict={lane_g.get('verdict')}; "
              f"this machine's stores NOT all bounded this run", file=sys.stderr)
    # Lane S, on its own channel too. `partial` is normal (an entry in use stays
    # for the next tick); `refused` is carried by its `skipped` key into the
    # skip-streak detector below; `running` is another sweep of this box still at
    # work; anything else means scratch went unswept.
    if lane_s.get("verdict") not in ("ok", "partial", "refused", "disabled", "not-due", "running",
                                     "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane S verdict={lane_s.get('verdict')}; "
              f"session scratch NOT swept this run", file=sys.stderr)
    # Lane O, on its own channel too. `partial` is normal (deferred items stay for the
    # next tick); `refused` is carried by its `skipped` key into the skip-streak
    # detector; `running` is another run of this box still at work; anything else means
    # temp orphan items went unmeasured.
    if lane_o.get("verdict") not in ("ok", "partial", "refused", "disabled", "not-due", "running",
                                     "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane O verdict={lane_o.get('verdict')}; "
              f"temp orphan items NOT archived this run", file=sys.stderr)
    # Lane R, on its own channel too. `partial` is normal (an item in use stays for the next run);
    # `refused`, and a run that moved nothing or could not take an agent's census, are carried by
    # their `skipped` key into the skip-streak detector below; `running` is another run on this box;
    # anything else means stale temp items went unmoved.
    if lane_r.get("verdict") not in ("ok", "partial", "refused", "not-applicable", "disabled", "not-due",
                                     "running", "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane R verdict={lane_r.get('verdict')}; "
              f"stale temp items NOT moved this run", file=sys.stderr)
    # Lane T, on its own channel too. `partial` and `error` left a throwaway dir in place (its
    # archive, when one was started, is named in the record); the next tick tries again.
    if lane_t.get("verdict") not in ("ok", "disabled", "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane T verdict={lane_t.get('verdict')}; "
              f"throwaway agent dirs NOT all swept this run "
              f"({lane_t.get('error') or lane_t.get('failed')})", file=sys.stderr)
    # Lane W, on its own channel too. Any verdict outside this tuple left a temp in place or
    # went unmeasured; its `skipped` key is what skip_streaks reads.
    if lane_w.get("verdict") not in ("ok", "disabled", "not-applicable-unbound",
                                     "skipped-under-pytest"):
        print(f"[housekeeping-tick] WARN — lane W verdict={lane_w.get('verdict')}; "
              f"working-memory temps NOT all swept this run", file=sys.stderr)
    # Lane L files in shadow too: filing deletes nothing, and every box runs shadow.
    if lane_l.get("verdict") == "leak":
        fi = investigate_fn if investigate_fn is not None else file_scratch_leak_investigate
        record["investigate_lane_l"] = fi(
            "%d new file(s)" % lane_l["new_files"], json.dumps(lane_l["where"])[:400])
    elif lane_l.get("verdict") == "error":
        print(f"[housekeeping-tick] WARN — lane L error={lane_l.get('error')}; "
              f"scratch leaks UNMEASURED this run", file=sys.stderr)
    # Lane M files in shadow too: filing deletes nothing. The Investigate is the surface a Body reads
    # and it quotes the rows: the record's lane_m block sits in a per-box log and this run's stderr
    # is discarded when --tick spawns it.
    if lane_m.get("verdict") == "flagged":
        reason = f"{lane_m['rows_flagged']} of {lane_m['rows_scanned']} row(s)"
        print(f"[housekeeping-tick] lane M: {reason} carry a clock time shortly after their own "
              f"timestamp; the Investigate carries the sample to classify (guard-2028)", file=sys.stderr)
        # One Investigate per feed, each under its own key (): the diary is this box's, the
        # grooming ledger is one store every box scans, so a ledger row seen by N boxes is ONE finding.
        # `investigate_lane_m` keeps the first filing; a second feed's result lands beside it.
        for feed, filer in (("diary", file_future_clock_investigate),
                            ("groom_ledger", file_future_clock_ledger_investigate)):
            rows = [s for s in lane_m["sample"] if s["feed"] == feed]
            if not rows:
                continue
            counts = lane_m["feeds"][feed]
            detail = "\n".join(
                f"- {s['feed']} row {s['ts']}" + (f" ({s['goal_id']})" if s.get("goal_id") else "")
                + f": {', '.join(s['tokens'])} in \"...{s['context']}...\"" for s in rows)
            fi = investigate_fn if investigate_fn is not None else filer
            key = "investigate_lane_m" if "investigate_lane_m" not in record else f"investigate_lane_m_{feed}"
            record[key] = fi(f"{counts['rows_flagged']} of {counts['rows_scanned']} row(s)", detail)
    if lane_m.get("error"):
        print(f"[housekeeping-tick] WARN — lane M error={lane_m['error']}; "
              f"future clock times UNMEASURED for a feed this run", file=sys.stderr)
    # Skip streaks (). Files in SHADOW mode too, unlike lanes A and E:
    # shadow gates DELETERS and filing deletes nothing, and a lane that skips
    # every shadow tick leaves the soak with no evidence to arm from. The WARN
    # is invisible when --tick spawns this run (stdout/stderr to DEVNULL), so the
    # record field and the filed goal are what surface it.
    ticks = int(cfg.get("skip_streak_ticks") or 0)
    streaks = skip_streaks(record, _tail_records(log_path or _log_path(), ticks - 1),
                           ticks)
    if streaks:
        record["skip_streaks"] = streaks
        summary = ", ".join(f"{s['lane']}.{s['field']}={s['reason']}" for s in streaks)
        print(f"[housekeeping-tick] WARN — skipped for the same reason on "
              f"{ticks} consecutive ticks: {summary}", file=sys.stderr)
        fi = investigate_fn if investigate_fn is not None else file_skip_streak_investigate
        record["investigate_skip_streak"] = fi(summary, json.dumps(streaks)[:400])
    append_record(record, log_path=log_path)
    return record


def do_tick(args, cfg: dict) -> int:
    sp = _state_path()
    state = load_state(sp)
    if not args.force and not is_due(state, float(cfg["interval_hours"])):
        return 0                                        # quiet not-due exit
    if args.dry_run:
        print(json.dumps({"op": "housekeeping-tick", "due": True,
                          "would_spawn": True, "mode":
                          "shadow" if cfg.get("shadow", True) else "armed"}))
        return 0
    # Claim FIRST (stamp), then spawn: a lost race between two simultaneous
    # session starts double-runs an idempotent sweep — harmless; a crash after
    # the stamp just waits one interval. Same trade cold-snapshot made.
    state["last_run"] = _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    state["last_source"] = args.source
    save_state(sp, state)
    kwargs: dict = {
        "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL, "cwd": str(PROJECT_ROOT),
    }
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200   # DETACHED | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(
        [sys.executable, str(SCRIPT_DIR / "housekeeping-tick.py"),
         "--run", "--source", args.source], **kwargs)
    print(json.dumps({"op": "housekeeping-tick", "spawned": True,
                      "mode": "shadow" if cfg.get("shadow", True) else "armed"}))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tick", action="store_true",
                    help="decide + stamp + spawn the run detached")
    ap.add_argument("--run", action="store_true",
                    help="execute the lanes synchronously (spawned by --tick)")
    ap.add_argument("--force", action="store_true",
                    help="with --tick: bypass the interval gate")
    ap.add_argument("--dry-run", action="store_true",
                    help="with --tick: report the decision; stamp/spawn nothing")
    ap.add_argument("--source", default="manual",
                    help="caller tag recorded in state + record")
    ap.add_argument("--stale-notice", action="store_true",
                    help="print this machine's stale-process notice, if any")
    args = ap.parse_args()
    try:
        if args.stale_notice:           # reads the report only; needs no config
            line = stale_notice()
            if line:
                print(line)
            return 0
        cfg = load_config()
        if cfg is None:
            return 0                                    # inert (natural gate)
        if args.run:
            do_run(cfg, args.source)
            return 0
        return do_tick(args, cfg)
    except Exception as exc:      # fail-open — never abort a hook or the loop
        print(f"[housekeeping-tick] {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
