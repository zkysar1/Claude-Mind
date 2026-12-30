#!/usr/bin/env python3
"""PostCompact restore — inject context after compaction.

Called by the SessionStart(compact) hook (via postcompact-restore.sh).
Reads the pre-compact checkpoint and prints a structured restoration message
to stdout. Claude Code injects this stdout into the agent's fresh context.

Full-fidelity restore: includes all WM slots, loop state, execution diary,
and reasoning snapshot. No aggressive truncation — fresh context has full budget.

That banner is the reducer's. A worker Body gets its own shorter one: its
binding, the goal it holds, and the worker-loop re-entry (g-375-04). A
game-character Mind gets three lines that send it back to its own loop
(g-384-14), and the lines it kept, and so does a Mind that runs v2. A resident (the Zak-Code harness: ZAKCODE_SESSION set, CLAUDECODE unset)
keeps the reducer's banner, but its IDENTITY and ACTION lines name the loop's entry
scripts in place of "Re-enter /aspirations loop": a compaction has just discarded
the loop skill, and re-entering it reloads the whole body (g-374-3030).
"""
import importlib.util
import json
import os
import socket
import sys
from datetime import datetime

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import yaml

from _paths import AGENT_DIR, WORLD_DIR, agent_state_dir, assert_agent_dir, body_state_path

# : fail loud at import time if MIND_AGENT unset; replaces the
# opaque `None / "session"` TypeError class the next line would otherwise raise.
assert_agent_dir("postcompact-restore")

# Body-keyed through the same resolver as the writers (). Live since
# : postcompact-restore.sh admits a worker Body as well as the runner,
# so a worker resolves its own sessions/<SID>/ files here (and gets the worker
# banner, see BODY_DIR below) while the runner takes the agent-wide fallback.
# This comment called the routing a no-op until 2026-09-23, from before
#  relaxed the runner-only guard it described.
CHECKPOINT_PATH = body_state_path(AGENT_DIR.name, "compact-checkpoint.yaml")
DIARY_PATH = AGENT_DIR / "session" / "execution-diary.jsonl"
SNAPSHOT_PATH = AGENT_DIR / "session" / "reasoning-snapshot.yaml"
# iteration-checkpoint.json is the skill-level breadcrumb written by
# aspirations-select Phase 2.95. Small (~80B JSON) and durable across
# autocompact — if present, it names the goal the loop picked pre-compact.
# Surfaced prominently so the model resumes the correct goal instead of
# reconstructing a different one from the compact summary (bug traced
# 2026-04-22 alpha session-56).
ITERATION_CKPT_PATH = body_state_path(AGENT_DIR.name, "iteration-checkpoint.json")

# This session's per-Body dir when it is a worker Body, else None ().
# Read off body_state_path()'s own answer rather than re-deriving its predicate:
# it routes to sessions/<SID>/ exactly when this session forked a per-Body
# working-memory.yaml, the rail postcompact-restore.sh admitted it on. Only a
# worker forks one; the reducer and observers never do.
_STATE_DIR = body_state_path(AGENT_DIR.name, "binding.yaml").parent
BODY_DIR = None if _STATE_DIR == agent_state_dir(AGENT_DIR.name) else _STATE_DIR


# --- the delegate check () -------------------------------------------------
#
# A subagent that compacts runs the whole SessionStart(compact) chain under the
# PARENT's session id (measured 2026-11-14: the payload's session_id does NOT
# tell a fork from its parent), so until this fix the parent's loop banner --
# the worker ACTION, or on the reducer branch the deadman re-arm and the goal
# anchor -- was injected into the delegate's fresh context. ~10 recurrences in
# six weeks (the goal record); benign only because the spawn brief overrode the
# hook, and once the banner outranked the brief.
#
# The discriminator is the payload's transcript_path (postcompact-restore.sh
# transports it as MIND_TRANSCRIPT_PATH): the delegate's OWN transcript, whose
# entries are marked isSidechain (landing-decompose.py skips exactly those
# entries when parsing a parent transcript; a 2026-12-08 sighting read the mark
# on a SessionStart:compact attachment inside a reviewer subagent's transcript)
# and whose entries carry the DELEGATE's own sessionId while the payload
# carries the parent's.
#
# TAIL rule, not whole-file: a parent transcript HOLDS sidechain entries from
# its Task children mid-file, so "any isSidechain entry" misfires on the Body;
# the LAST parseable entry is the compaction's own witness. Bounded read
# (64 KiB tail), and fail-open on every axis -- no path, no file, no parseable
# entry: this session is treated as the Body and the banner prints as before.
# The limitation is recorded: a payload without transcript_path cannot be
# classified at all (outcome 1 of  measured the field set).
DELEGATE_TAIL_BYTES = 64 * 1024


def _delegate_transcript_evidence(path_str, own_sid):
    """True when the transcript's tail proves THIS compaction is a delegate's.

    path_str: the payload's transcript_path (possibly empty). own_sid: the
    session_id the hook payload carried (the parent's, when a delegate
    compacts). Any missing or unreadable input returns False -- fail open.
    """
    if not path_str:
        return False
    try:
        size = os.path.getsize(path_str)
        with open(path_str, "rb") as fh:
            if size > DELEGATE_TAIL_BYTES:
                fh.seek(size - DELEGATE_TAIL_BYTES)
            tail = fh.read()
    except OSError as e:
        log(f"delegate check: transcript unreadable ({e}) -- treating as the Body")
        return False
    try:
        text = tail.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 -- decode of a bounded tail cannot be fatal
        return False
    lines = text.splitlines()
    # A tail slice that started mid-file has one partial line at its front.
    if size > DELEGATE_TAIL_BYTES and lines:
        lines = lines[1:]
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # not the last witness; keep walking back
        if not isinstance(entry, dict):
            continue
        if entry.get("isSidechain") is True:
            return True
        entry_sid = entry.get("sessionId")
        if own_sid and entry_sid and entry_sid != own_sid:
            return True
        return False
    return False


def _is_delegated_compaction():
    """This compaction belongs to a subagent, not to this session itself."""
    try:
        return _delegate_transcript_evidence(
            (os.environ.get("MIND_TRANSCRIPT_PATH") or "").strip(),
            (os.environ.get("MIND_SID") or "").strip())
    except Exception as e:  # noqa: BLE001 -- a hook must fail open, not crash
        log(f"delegate check failed ({e}) -- treating as the Body")
        return False


def _delegate_banner():
    """What a DELEGATE (subagent) gets instead of the loop banner ().

    Names what happened and forbids the loop action, so a delegate that reads
    it has the hook's voice on its side instead of fighting the banner with its
    brief. Never an ACTION the delegate could read as work: no loop re-entry,
    no deadman re-arm, no goal resume -- it returns to the task its brief gave
    it, which is all its context still holds.
    """
    return [
        "=== CONTEXT RESTORED (post-compaction, DELEGATED session) ===",
        "",
        "This compaction belongs to a subagent (delegate) running under this",
        "session's identity -- the SessionStart hook fired for YOUR transcript,",
        "not for the session itself. The loop banners this hook prints for the",
        "session do not apply to you, and none was printed above.",
        "",
        "ACTION: none from the loop. Do NOT load Skill(worker-loop) or",
        "Skill(aspirations), do NOT re-arm any deadman net, do NOT claim or",
        "close goals, and do NOT resume any in-flight goal named by any banner",
        "or summary in this context. Return to the task your spawn brief gave",
        "you; that is your whole contract. The session itself resumes its loop",
        "through its own compaction or session start, in its own context.",
        "===========================================",
    ]


# Slots to skip in the "additional slots" section (already shown in dedicated sections)
#  / zeta allowlist audit 8d: DEDICATED_SECTION_SLOTS + SCALAR_SLOTS_FULL
# are a curated DISPLAY-FORMATTING subset of WM state, NOT a mirror of wm.py
# DEFAULT_SLOT_TYPES. They intentionally include blocked_sleep_until -- a
# compact-checkpoint field that is NOT a wm slot -- so a wm-slot parity test would
# false-fail. A new wm slot simply falls through to the generic "additional slots"
# display (graceful, not broken). => document, no test.
DEDICATED_SECTION_SLOTS = {
    "active_context", "micro_hypotheses", "knowledge_debt",
    "known_blockers", "blocked_sleep_until",
}

# Scalar slots whose value is worth showing in full
SCALAR_SLOTS_FULL = {
    "active_strategy", "session_goal", "active_hypothesis",
    "active_constraints", "cross_domain_transfer", "pending_resolutions",
}


def log(msg):
    # stderr only — stdout is the agent context injection channel
    print(f"[postcompact] {msg}", file=sys.stderr)


def _truncate(s, maxlen=500):
    """Truncate a string with ellipsis marker if needed."""
    s = str(s)
    return s[:maxlen] + "..." if len(s) > maxlen else s


REFUSED_CALLS_MAX = 8
# A long session's transcript can run to gigabytes (rb-101653), so only its tail is read.
REFUSED_SCAN_BYTES = 256 * 1024 * 1024


def _refused_calls_block(path_str, scan_bytes=REFUSED_SCAN_BYTES):
    """Calls the harness refused on permission grounds, read from this session's transcript.

    A compaction drops the memory of a refusal, and the call can then be run again
    in another path form and land (g-378-19629). Claude Code records a refusal on
    the tool result as ``permissionDecision.decision == "reject"``, and a deny rule
    on a file write fires no hook at all (measured on 2.1.354, g-378-19629), so the
    transcript is read instead of a hook feed. Hook refusals (``source == "hook"``)
    ask for a corrected retry and are left out. Empty string when there is nothing
    to say, and when the transcript cannot be read.
    """
    if not path_str:
        return ""
    calls, refused = {}, {}
    try:
        with open(path_str, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            if size > scan_bytes:
                fh.seek(size - scan_bytes)
                fh.readline()  # drop the partial first line
            for raw in fh:
                if b'"tool_use"' not in raw and b'"permissionDecision"' not in raw:
                    continue
                try:
                    rec = json.loads(raw)
                    decision = rec.get("permissionDecision") or {}
                    for block in rec["message"]["content"]:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "tool_use":
                            args = block.get("input") or {}
                            shape = args.get("command") or args.get("file_path") or args.get("url") or ""
                            calls[block.get("id")] = (block.get("name"), " ".join(str(shape).split())[:160])
                        elif (block.get("type") == "tool_result" and decision.get("decision") == "reject"
                              and decision.get("source") != "hook"):
                            name, shape = calls.get(block.get("tool_use_id"), ("?", ""))
                            why = decision.get("reasonCode") or decision.get("reasonType")
                            entry = f"  - {name}: {shape}  [{why}]"
                            refused.pop(entry, None)  # a repeat moves to the newest end
                            refused[entry] = True
                except Exception:
                    continue  # one unreadable record costs that record, not the list
    except OSError as e:
        log(f"refused calls: transcript unreadable ({e})")
        return ""
    if not refused:
        return ""
    entries = list(refused)
    lines = [
        "═══ REFUSED CALLS earlier in this session (read from its transcript) ═══",
        "The harness refused these on permission grounds. Do not run one again, and do not",
        "reach the same target with another command, path form or tool (guard-100008).",
    ]
    if len(entries) > REFUSED_CALLS_MAX:
        lines.append(f"  ({len(entries) - REFUSED_CALLS_MAX} older ones not shown)")
    lines += entries[-REFUSED_CALLS_MAX:]
    lines.append("═" * 47)
    return "\n".join(lines)


def _format_slot_value(value):
    """Format a single slot value for the restore message."""
    if value is None:
        return None
    if isinstance(value, list):
        if not value:
            return None
        return f"{len(value)} items"
    if isinstance(value, dict):
        if not any(v is not None for v in value.values()):
            return None
        # Show dict keys with non-null values
        keys = [k for k, v in value.items() if v is not None]
        return f"{{{', '.join(keys[:5])}{'...' if len(keys) > 5 else ''}}}"
    return _truncate(str(value), 300)


def _read_diary_entries(limit=10):
    """Read the last N entries from the execution diary (every entry when limit is None).

    Undecodable bytes are replaced, so one damaged line costs that line and not the read.
    """
    if not DIARY_PATH.exists():
        return []
    entries = []
    try:
        with open(DIARY_PATH, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    except Exception:
        return []
    return entries if limit is None else entries[-limit:]


def _read_reasoning_snapshot():
    """Read the reasoning snapshot if present."""
    if not SNAPSHOT_PATH.exists():
        return None
    try:
        return yaml.safe_load(SNAPSHOT_PATH.read_text(encoding="utf-8")) or None
    except Exception:
        return None


def _read_iteration_checkpoint():
    """Read the in-flight goal anchor from aspirations-select Phase 2.95.

    Returns dict or None. Robust to missing file and parse errors —
    postcompact-restore must never crash on a broken checkpoint.
    """
    if not ITERATION_CKPT_PATH.exists():
        return None
    try:
        doc = json.loads(ITERATION_CKPT_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"iteration-checkpoint read failed: {e}")
        return None
    return doc if isinstance(doc, dict) else None


# Statuses that make an anchored goal impossible to "resume". SSOT is
# coordination_merge._TERMINAL_STATUSES; mirrored here rather than imported
# because this module runs inside a SessionStart hook, where an import failure
# would take out the ENTIRE context restore, not just this check. Pinned equal
# by test_postcompact_restore_terminal_anchor.py.
_TERMINAL_STATUSES = ("completed", "skipped", "expired", "decomposed", "superseded")


def _goal_live_status(goal_id, source):
    """Resolve an anchored goal's LIVE status. Returns a dict; NEVER raises.

    Keys: `status` (str|None), `checked` (bool), `ambiguous` (bool), `note`,
    `defer_reason` (str|None), and the record's own `last_modified`,
    `claimed_by_sid` and `claimed_at` (str|None) and its `content_fp` (str|None,
    held_progress.fingerprint), which the held-progress check reads,
    and `last_achieved_at` (str|None), which the recorded-occurrence check reads.

    `checked` is the load-bearing field, and it is why this returns a dict
    rather than a bare status string. "I read the queue and the goal is live"
    and "I could not read the queue at all" are both a falsy status, and they
    license opposite wordings — the first says resume, the second must admit
    it does not know. Reporting an unreadable queue as a passed check is the
    guard-1760 class (a completeness tool must never report what it declined
    to look at as coverage), so the caller degrades to the original imperative
    ONLY on checked=False and says so.

    `ambiguous` exists because a goal id is NOT unique across queues, which is
    exactly the condition behind this function (g-115-5029). Measured
    2026-08-05: `g-001-01` names "Identify learning domain" in the WORLD queue
    (skipped 2026-07-22, under the RETIRED asp-001 "Explore and Learn") AND
    "Reflect and journal" in EVERY agent queue (pending, under the active
    asp-001 "Maintain Agent Health"). The claim-side anchor in
    aspirations-claim.sh hardcodes source="world" (correctly — claims only ever
    resolve against the world queue), so a checkpoint's `source` cannot be used
    to prove which goal was meant when the id lives in both. When it does, say
    so instead of silently picking one: a reader told "terminal" about the
    wrong copy is worse off than one told the id is ambiguous.

    Reads the JSONL directly rather than via a wrapper: hooks run outside
    bash-agent-inject's PATH shim and outside the daemon's env (guard-1097),
    so shelling out is the fragile path here, not the robust one.
    """
    result = {"status": None, "checked": False, "ambiguous": False, "note": "",
              "defer_reason": None, "last_modified": None, "claimed_by_sid": None,
              "claimed_at": None, "content_fp": None, "last_achieved_at": None,
              "executed_by_sid": None}
    if not goal_id or goal_id == "?":
        result["note"] = "no goal_id on the checkpoint"
        return result

    def _goal_in(path):
        """The goal dict for goal_id in one aspirations.jsonl.

        {} = queue read cleanly, id absent. None = unreadable (distinct, and the
        distinction is the whole reason `checked` exists).

        A same-id rehome leaves a `superseded` pointer under the id in the source
        aspiration (asp-115, first in the file) beside the live copy. The store's
        rule decides (aspirations_write._find_goal): the first copy that is not
        superseded wins, and a lone pointer is still returned. First-match read
        the pointer, so the held-progress check never saw a claim on a rehomed
        goal (2026-11-24: four such claims live, held 1.7 h to 18.5 h).
        """
        try:
            if path is None or not path.exists():
                return None
            pointer = None
            for line in path.read_text(encoding="utf-8",
                                       errors="replace").splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    asp = json.loads(line)
                except Exception:
                    continue
                for goal in (asp.get("goals") or []):
                    if goal.get("id") == goal_id:
                        if goal.get("status") != "superseded":
                            return goal
                        if pointer is None:
                            pointer = goal
            if pointer is not None:
                return pointer
            return {}          # queue read cleanly, id absent
        except Exception:
            return None        # unreadable — distinct from absent

    def _status_of(goal):
        if goal is None:
            return None
        return str(goal.get("status") or "").strip().lower()

    world_path = (WORLD_DIR / "aspirations.jsonl") if WORLD_DIR else None
    agent_path = AGENT_DIR / "aspirations.jsonl"
    world_goal = _goal_in(world_path)
    agent_goal = _goal_in(agent_path)
    world_status = _status_of(world_goal)
    agent_status = _status_of(agent_goal)

    source = str(source or "world").strip().lower()
    primary = world_status if source == "world" else agent_status
    primary_goal = world_goal if source == "world" else agent_goal
    if primary is None:
        result["note"] = f"{source} queue unreadable — status not checked"
        return result

    result["checked"] = True
    result["status"] = primary or None
    # : the field that distinguishes "in flight" from "deliberately
    # parked" WITHOUT the status changing. A deferred goal stays `pending`, so a
    # status-only check reports it resumable — and that is the path that produced
    # this defect's first incident (defer on a fleet box, ). The second
    # incident's release-then-skip half was terminal and already caught.
    if primary_goal:
        # str(): beside a blocker reference the store takes a map or a list here too ().
        result["defer_reason"] = str(primary_goal.get("defer_reason") or "").strip() or None
        result["last_modified"] = primary_goal.get("last_modified")
        result["claimed_by_sid"] = primary_goal.get("claimed_by_sid")
        result["claimed_at"] = primary_goal.get("claimed_at")
        try:
            import held_progress
            result["content_fp"] = held_progress.fingerprint(primary_goal)
        except Exception:
            result["content_fp"] = None
        result["last_achieved_at"] = primary_goal.get("lastAchievedAt")
        result["executed_by_sid"] = primary_goal.get("executed_by_sid")
    if world_status and agent_status:
        result["ambiguous"] = True
        result["note"] = (f"id exists in BOTH queues "
                          f"(world={world_status}, agent={agent_status})")
    elif not primary:
        result["note"] = f"id not found in the {source} queue"
    return result


# The close phases iteration-close.sh brackets with diary markers, in run order, as
# (step, diary phase name). Its PHASE_NAME map is the SSOT for the names. Verify,
# state-update and learning-gate run with --goal, so their markers carry the goal id.
# The productivity-check runs without it: its marker is goal-less, and its phase_end is
# the close-finished signal precheck-gap-check.py and skill-attribution.py already read.
_VERIFY_PHASE = "phase-5-verify"
_PRODUCTIVITY_PHASE = "phase-12-productivity"
_CLOSE_TAIL = (
    ("state-update", "phase-8-state-update"),
    ("learning-gate", "phase-12-learning-gate"),
    ("productivity-check", _PRODUCTIVITY_PHASE),
)


def _close_tail_owed(goal_id):
    """Close steps still owed for a goal whose verify phase already ran. NEVER raises.

    Returns the owed step names in run order, or [] when the close finished or the
    diary holds no verify for this goal. iteration-close --phase verify marks the goal
    completed BEFORE state-update, learning-gate and productivity-check run, and the
    checkpoint's `phase` is written at selection and never advanced, so a compaction in
    that window leaves a terminal goal that is not a leftover anchor (guard-7366,
    guard-4245; the recurrence is recorded on g-115-5048).

    Evidence is the diary in FILE order, not by timestamp: the goal's LAST verify
    phase_end, then which tail phases ended after it. The close is finished once the
    productivity-check has ended after that verify, whichever goal id it carries. A
    phase_end row proves a phase ran, not that it passed (iteration-close's EXIT trap
    writes it on a failure too), so the banner built on this says "no phase_end".
    """
    try:
        rows = [r for r in _read_diary_entries(limit=None) if isinstance(r, dict)]
        verified = None
        for i, row in enumerate(rows):
            if (row.get("entry_type") == "phase_end"
                    and row.get("phase") == _VERIFY_PHASE
                    and row.get("goal_id") == goal_id):
                verified = i
        if verified is None:
            return []
        ended = [(r.get("phase"), r.get("goal_id")) for r in rows[verified + 1:]
                 if r.get("entry_type") == "phase_end"]
        if any(phase == _PRODUCTIVITY_PHASE for phase, _gid in ended):
            return []
        return [step for step, phase in _CLOSE_TAIL if (phase, goal_id) not in ended]
    except Exception as e:
        log(f"close-tail read failed: {e}")
        return []


#: Trial switch for the recorded-occurrence check in the block below.
RECORDED_TRIAL_FILENAME = "recorded-occurrence-trial"


def _format_iteration_ckpt_block(iter_ckpt, reselect="/aspirations precheck + select"):
    """Format the in-flight goal block for the restore output.

    `reselect` names what picks fresh work when the anchor is stale. It is the
    reducer's loop by default; a worker Body's is worker-loop's SELECT
    (g-375-04), and sending a worker to /aspirations is the reducer-only
    re-entry guard-517/guard-463 forbid.
    """
    goal_id = iter_ckpt.get("goal_id", "?")
    phase = iter_ckpt.get("phase", "?")
    selected_at = iter_ckpt.get("selected_at", "?")
    aspiration_id = iter_ckpt.get("aspiration_id", "?")
    score = iter_ckpt.get("selector_score", "?")
    skill = iter_ckpt.get("skill", "")
    cross_owner = iter_ckpt.get("cross_agent_owner", "") or ""
    out = [
        "═══ IN-FLIGHT GOAL (autocompact boundary) ═══",
        f"goal_id:       {goal_id}",
        f"aspiration:    {aspiration_id}",
        f"phase:         {phase}",
        f"selected_at:   {selected_at}",
        f"selector_score: {score}",
    ]
    if skill:
        out.append(f"skill:         {skill}")
    if cross_owner:
        out.append(f"cross_agent_owner: {cross_owner}")
    # Cross-check the anchor against the goal's LIVE status before emitting an
    # imperative about it (). The block is still printed in FULL on
    # every branch — this SURFACES a stale anchor, it never swallows one. A
    # read-side check that quietly dropped the block would leave the writer
    # free to keep producing stale anchors with nothing left to notice them.
    live = _goal_live_status(goal_id, iter_ckpt.get("source"))
    is_terminal = live["checked"] and live["status"] in _TERMINAL_STATUSES
    # : terminal is not always leftover. Verify sets the status first, so a
    # compaction before the close tail ran leaves a goal whose close is still owed.
    # Reducer only: a worker Body runs no iteration-close, and sending it to one is the
    # reducer-only re-entry guard-517/guard-463 forbid.
    close_owed = _close_tail_owed(goal_id) if is_terminal and BODY_DIR is None else []

    # : NOT-IN-FLIGHT WITHOUT BEING TERMINAL. The terminal branch below
    # () covers completed/skipped/expired, which caught zeta's
    # release-then-SKIP but missed both of the paths this goal was filed about:
    # a DEFER leaves status `pending` with a defer_reason, and a bare RELEASE
    # leaves status `pending` with claimed_by cleared. A status-only check calls
    # both resumable and emits the full CRITICAL imperative on them.
    #
    # Requires `checked` — an unreadable queue must never manufacture this — and
    # `not ambiguous`, because when the id lives in both queues the fields read
    # here may belong to the other copy, and a confident "not in flight" about
    # the wrong goal is worse than the ambiguity note the reader already gets.
    #
    # FAIL-SAFE DIRECTION: claimed_by is written BY the claim that writes this
    # very checkpoint, so `checked and claimed_by is None` means the claim was
    # given back. The risk of wrongly suppressing a live resume is bounded by
    # that ordering; the risk of NOT suppressing is a confident instruction to
    # redo work that was deliberately routed away.
    #
    # SCOPED TO defer_reason ON PURPOSE. The obvious sibling predicate — "status
    # is live but claimed_by is empty, so the claim was released" — was written,
    # measured against this module's own axis-2 contract test, and REMOVED. It
    # fires on every pending/in-progress/blocked goal whose record simply has no
    # claim field, which is not a stale anchor at all: a worker hands its goal to
    # the reducer at in-progress with the claim released (worker-loop Phase 4),
    # and stranded-claim-sweep strips claim fields by design. An absent field is
    # not evidence of an event. defer_reason IS positive evidence, and the
    # released case does not need a read-side predicate anyway — release is a
    # chokepoint and now clears the anchor itself.
    # : a live own claim with a leftover defer_reason is NOT stale.
    # The claim does not clear defer_reason (aspirations-claim.sh does not touch
    # it), so a record can carry both a live own claim and the old predicate
    # defer. Following the banner literally sends the Body to SELECT, which does
    # not offer a deferred goal with no rank, stranding the claim and the unit.
    # The stale_reason predicate must exclude the case where the claim belongs
    # to the resuming session (executed_by_sid == own sid).
    own_sid = None
    if BODY_DIR is not None:
        own_sid = BODY_DIR.name  # a per-session dir is named by its SID
    elif (os.environ.get("MIND_SID") or "").strip():
        own_sid = os.environ.get("MIND_SID").strip()
    is_own_live_claim = (own_sid and live.get("executed_by_sid") == own_sid
                         and live["status"] in ("pending", "in-progress", "blocked"))

    stale_reason = None
    if (live["checked"] and not is_terminal and not live["ambiguous"]
            and live["defer_reason"] and not is_own_live_claim):
        stale_reason = (f"it is DEFERRED (status '{live['status']}', "
                        f"defer_reason: {live['defer_reason']})")

    # A recurring close sets the goal back to `pending`, so every check above read a
    # worker's just-closed occurrence as in flight and told it to resume it. Measured
    # 2026-11-25 on 11 worker Bodies over 3 days: 17 banners named a recurring goal
    # right after its close ran; the worst was followed by 81 calls and 74 min before
    # the next claim. Positive evidence only: lastAchievedAt later than this anchor's
    # selection, on a record back at `pending` (a claim flips it to in-progress, and the
    # precondition sweep never stamps an in-progress goal, guard-2197). Worker only:
    # the reducer closes a recurring goal in phases that still need the anchor
    # (guard-7366). On trial: without RECORDED_TRIAL_FILENAME in the agent state dir
    # the banner is unchanged.
    recorded_at = None
    if (BODY_DIR is not None and live["checked"] and not live["ambiguous"]
            and live["status"] == "pending"
            and (agent_state_dir(AGENT_DIR.name) / RECORDED_TRIAL_FILENAME).exists()):
        try:
            achieved = datetime.strptime(str(live["last_achieved_at"])[:19], "%Y-%m-%dT%H:%M:%S")
            selected = datetime.strptime(str(selected_at)[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            achieved = selected = None
        if achieved and selected and achieved > selected:
            recorded_at = achieved.isoformat()

    if close_owed:
        # Terminal, but the diary shows verify ran and the productivity-check did not
        # follow it. Same protection as the branch below (never execute the goal again,
        # never hand-write an outcome_note), and the opposite order on re-selecting: the
        # owed close comes FIRST, because "pick fresh work" abandons it with no error
        # anywhere (guard-7366, guard-4245). The ban is on a HAND-written note only: the
        # close phases are scripts and write the fields they own. Process state comes
        # before any phase: each one is its own, often backgrounded, process and the diary
        # cannot say whether one is still running (rb-1906, guard-2638).
        out.extend([
            "",
            f"CLOSE OWED — DO NOT RE-SELECT YET. This checkpoint names {goal_id}, "
            f"whose live status is '{live['status']}' because iteration-close "
            "--phase verify already ran for it, but the execution diary shows its "
            f"close unfinished: no phase_end after that verify for {', '.join(close_owed)}. "
            "(A phase_end row proves a phase ran, not that it passed.)",
            "This is not a leftover anchor: the checkpoint 'phase' above is the "
            "selection stamp and the close phases never advance it, so it says "
            "nothing about how far the close got (guard-7366, guard-4245).",
            "ACTION: first run bash core/scripts/proc-match.sh iteration-close and "
            "bash core/scripts/proc-match.sh recurring-close, each as its own command. "
            "rc 0 means a close is still running: wait for it to exit and start no "
            "phase it will run, because re-running one that already finished sweeps a "
            "partner's uncommitted edit into your commit (rb-1906, guard-2638). rc 1 "
            "means none is alive and the owed phases are yours. Then run "
            "bash core/scripts/orchestrator-entry-battery.sh. A "
            "'pending_phase_6_spark' ENTRY line carries its decision (fire means the "
            "spark is owed), and a missing "
            "line does NOT mean it is not (guard-4245: read spark_fired_session for "
            f"{goal_id}). Then finish the owed close in order (the spark when the "
            "outcome was deep, then state-update, learning-gate, productivity-check), "
            f"and only then re-run {reselect} to pick fresh work. Do NOT execute "
            f"{goal_id} again and do NOT hand-write an outcome_note onto that "
            "record; the close phases write what they own.",
        ])
    elif is_terminal:
        # The one branch that must NOT tell the model to resume. An in-flight
        # assertion about a closed goal is self-falsifying, and the previous
        # wording forbade the two actions that would have caught it (re-running
        # the selector, and reasoning from context) — so obeying it was the
        # only path left open. guard-2666 is the behavioral rule; this is it
        # enforced at the layer that already has the goal id in hand.
        out.extend([
            "",
            f"STALE ANCHOR — DO NOT RESUME. This checkpoint names {goal_id}, "
            f"whose live status is '{live['status']}'.",
            "A terminal goal cannot be in flight, so this anchor is left over: "
            "no defer, skip, or release path clears iteration-checkpoint.json "
            "(guard-2666), and loop-state-save performs no status validation at "
            "write time.",
            "ACTION: ignore the goal named above, and re-run "
            f"{reselect} to pick fresh work. Do NOT execute "
            f"{goal_id} and do NOT write an outcome_note onto that record.",
        ])
    elif stale_reason:
        # Deliberately worded differently from the terminal branch. That goal is
        # CLOSED and must not be touched; this one is live work that simply is
        # not in flight here — it may be selected again on its merits, and
        # telling you never to execute it would be its own wrong instruction.
        out.extend([
            "",
            f"STALE ANCHOR — DO NOT RESUME FROM IT. This checkpoint names "
            f"{goal_id}, but {stale_reason}.",
            "No exit path cleared the anchor at the time this one was written "
            "(g-115-4990); aspirations-release.sh now clears it via "
            "`loop-state-save.sh clear --if-goal`, so an anchor still standing "
            "here came from a path that does not route through release — the "
            "skip path is the known one.",
            f"ACTION: re-run {reselect} to pick fresh work. "
            f"Do NOT resume {goal_id} from this anchor. If the selector offers "
            "it again on its own merits, that is a normal selection and fine — "
            "what is not fine is treating this anchor as evidence it was "
            "in flight.",
        ])
    elif recorded_at:
        out.extend([
            "",
            f"OCCURRENCE ALREADY RECORDED — DO NOT RESUME. This checkpoint names "
            f"{goal_id}, whose lastAchievedAt ({recorded_at}) is after this anchor's "
            f"selected_at ({selected_at}) and whose status is 'pending' again: the "
            "occurrence you selected was recorded after you selected it. A recurring "
            "goal reads pending by design until its next occurrence is due, so this "
            "is not an open unit.",
            f"ACTION: do NOT run or close {goal_id} again. If you closed it and have "
            "not written its worker-loop Phase 4b hand-off row, write that row; then "
            f"re-run {reselect} to pick fresh work.",
        ])
    else:
        out.extend([
            "",
            f"CRITICAL: Your in-flight goal is {goal_id} at phase '{phase}'.",
            "Resume execution on THIS goal. Do NOT re-run goal-selector.sh to",
            "pick a different one. Do NOT substitute a different goal based on",
            "narrative context from the compact summary. If this checkpoint",
            f"looks wrong, {reselect} will surface the mismatch.",
        ])
        if not live["checked"]:
            # Say that the check did not run rather than letting the imperative
            # above imply it passed (guard-1760 — never report what you declined
            # to look at as coverage).
            out.append(
                f"NOTE: the live-status cross-check did NOT run ({live['note']}), "
                f"so the anchor above is UNVERIFIED — apply guard-2666 by hand "
                f"and read {goal_id}'s record before resuming."
            )

    if live["ambiguous"]:
        # Emitted on BOTH branches: an ambiguous id makes the terminal verdict
        # and the resume imperative equally unsafe to act on unexamined.
        out.append(
            f"AMBIGUOUS ID: {live['note']}. A goal id is not unique across "
            f"queues, and the claim-side anchor hardcodes source=world, so the "
            f"checkpoint cannot say which copy was meant. Read BOTH records "
            f"before acting."
        )
    if cross_owner:
        out.append(
            f"CROSS-AGENT: Goal pulled from sibling '{cross_owner}'. Phase 4 must "
            f"prefix MIND_AGENT={cross_owner} on owner-state writes "
            f"(aspirations-update-goal/release/complete-by, iteration-close, "
            f"recurring-close). See aspirations-execute Phase 4 Setup."
        )
    out.extend([
        "═══════════════════════════════════════════════",
        "",
    ])
    return out


#: What picks fresh work for a worker Body when its anchor is stale ().
WORKER_RESELECT = "worker-loop's Phase 1 SELECT"


def _held_progress_lines(iter_ckpt, sid):
    """Log this compaction for the held-goal progress check, and while its trial is on,
    name the goals this box handed back inside the cooldown as no longer this session's
    work (held_progress.not_yours has the measurement), and warn when the in-flight goal's
    record has stood still through compaction after compaction (held_progress.py has the
    measurement and the thresholds). The record is read from the local queue, as the
    anchor check reads it; the hand-back itself is worker_execute.py's, after a fresh read
    from the store. Never raises: a hook that throws takes out the whole restore.
    """
    try:
        import held_progress
        now = held_progress.now_iso()
        held_progress.record_compaction(BODY_DIR, now)
        state_dir = agent_state_dir(AGENT_DIR.name)
        if not (state_dir / held_progress.TRIAL_FILENAME).exists():
            return []
        goal_id = (iter_ckpt or {}).get("goal_id")
        source = (iter_ckpt or {}).get("source") or "world"
        live = _goal_live_status(goal_id, source) if goal_id else None
        holds = bool(live and live["checked"] and live["status"] == "in-progress"
                     and live["claimed_by_sid"] == sid)
        try:
            box = socket.gethostname()
        except OSError:
            box = ""
        handed = held_progress.handed_back_times(state_dir, box, now)
        if holds:
            handed.pop(goal_id, None)  # claimed again since the hand-back: it is this session's
        out = [held_progress.not_yours(handed), ""] if handed else []
        if not holds:
            return out
        freezing = held_progress.freeze_on(state_dir)
        # A write that left the record saying what it said does not restart the count.
        base = held_progress.content_base(BODY_DIR, "banner", goal_id, live["claimed_at"],
                                          live.get("content_fp"), live["last_modified"], now)
        word, n, hours, since = held_progress.check(
            BODY_DIR, goal_id, live["claimed_at"], base, now, freezing)
        if word == "ok":
            return out
        out.append(held_progress.warning(goal_id, source, n, hours, since, frozen=freezing))
        if word == "handback" and freezing:
            # The end-unit call first, so the hand-back carries the Body's note (2026-12-01).
            out.append(f"Your next call, before resuming it: the end-unit call above, with your "
                       f"note. Then py -3 core/scripts/worker_execute.py claim-top --top 10 "
                       f"(foreground, timeout 600000) gives you your next unit; if end-unit did "
                       f"not release {goal_id}, claim-top hands it back without your note.")
        elif word == "handback":
            out.append("Your next call, before resuming it: py -3 core/scripts/worker_execute.py "
                       "claim-top --top 10 (foreground, timeout 600000). It hands this goal back "
                       "and gives you your next unit.")
        return out + [""]
    except Exception as e:
        log(f"held-progress check skipped: {e}")
        return []


def _worker_banner(iter_ckpt):
    """The post-compaction banner for a worker Body (). Returns its lines.

    The banner in main() is the reducer's, line for line: its deadman sentinel,
    which a worker must never arm (worker-loop arms its own net through
    deadman-directive.sh --role worker); the Phase -0.5c/-0.5d steps and the
    /aspirations re-entry of the reducer's loop; and the agent-wide execution
    diary and reasoning snapshot, which belong to the reducer or to another
    session on the box. Measured 2026-09-23 on a fleet box: seven compactions of a
    worker Body got that banner, its first call after six of them was the
    sentinel re-arm, and after a stale-anchor one it called Skill(aspirations).

    What a compaction removes is the context that said who the Body is and
    what it holds, so that is what this gives back. Its working memory is on
    disk and survives, and worker-loop re-reads what it needs. The binding
    comes from this session's own files, never the summary. The same Body
    drifted onto other agents twice that morning, each time some minutes after
    a compaction: it light-primed on bravo's self.md, and wrote its closure
    evidence under charlie's session dir. That link is inferred, not verified;
    the binding is a cheap guard either way. The banner does not lean on
    compact-checkpoint.yaml, which precompact-checkpoint.sh fails to refresh
    when it overruns its hook timeout (g-375-03).

    It also says when the session has stopped being a worker, read from the
    same files. Three states replace the worker ACTION: the session's /stop
    LANDED it in reader or assistant mode, the Body CLOSED without landing, or
    a /stop is still in progress. None of them prints the iteration anchor,
    which a stop leaves behind naming a goal the stop released. Measured
    2026-10-07: a Body its /stop had closed (closed-pending-merge) got the
    worker ACTION here, under an anchor telling it to resume that goal.
    """
    agent = AGENT_DIR.name  # the hook resolved it from this SID's binding.yaml
    sid = BODY_DIR.name  # a per-session dir is named by its SID
    try:
        manifest = yaml.safe_load(
            (BODY_DIR / "body-manifest.yaml").read_text(encoding="utf-8")) or {}
    except Exception as e:
        log(f"body-manifest.yaml read failed: {e}")
        manifest = {}
    state = ", ".join(f"{key} {manifest[key]}"
                      for key in ("body_state", "env_id", "reducer_sid")
                      if manifest.get(key))
    role = str(manifest.get("role") or "?") + (f" ({state})" if state else "")
    body_state = str(manifest.get("body_state") or "")
    try:
        from _session_binding import landed_mode_in
        landed = landed_mode_in(BODY_DIR)
        stopping = (BODY_DIR / "stop-requested").exists()
    except Exception as e:
        log(f"stop-state read failed: {e}")
        landed, stopping = None, False
    try:
        from worker_stall import CLOSED_BODY_STATES  # drift-pinned to body-manifest
        closed = body_state in CLOSED_BODY_STATES
    except Exception as e:
        log(f"closed-state set unavailable: {e}")
        closed = False
    if landed:
        # The Bash hook no longer exports BODY_WM_PATH, so wm-*.sh is agent-wide.
        title = f"stopped worker Body, now {landed} mode"
        wm = (f"{(AGENT_DIR / 'session' / 'working-memory.yaml').as_posix()}"
              f" (agent-wide, as in any {landed} session)")
    else:
        title = "worker Body"
        wm = (BODY_DIR / "working-memory.yaml").as_posix()
    lines = [
        f"=== CONTEXT RESTORED (post-compaction, {title}) ===",
        "",
        "BINDING: who you are, read from this session's own binding and body",
        "manifest, not from the summary above. If the summary says otherwise,",
        "this is right.",
        f"  agent:          {agent}",
        f"  session:        {sid}",
        f"  role:           {role}",
        f"  session dir:    {BODY_DIR.as_posix()}/",
        f"  working memory: {wm}",
        f"  your Self:      {(AGENT_DIR / 'self.md').as_posix()}",
        f"You are agent '{agent}'. Your own Self, working memory, scratch and",
        f"evidence are under {AGENT_DIR.as_posix()}/. Never take another agent's",
        "self.md as yours, and never put your notes or evidence in another agent's",
        "directory.",
        "",
    ]
    if landed:
        lines.extend([
            f"ACTION: serve the user in {landed} mode. This session's /stop closed its",
            "worker Body and landed the session, so it is no longer a worker: never",
            "Skill(worker-loop) and never Skill(aspirations). If the mode's rules are",
            f"no longer in your context, Read core/config/modes/{landed}.md. Worker or",
            "loop work needs /start in a fresh terminal.",
        ])
    elif closed:
        lines.extend([
            f"ACTION: this worker Body is CLOSED (body_state {body_state}) and runs no",
            "more work units: never Skill(worker-loop) and never Skill(aspirations).",
            "The session did not land in assistant mode. Take no worker action,",
            f"answer the user, and tell them that /stop {agent} lands this session.",
        ])
    elif stopping:
        lines.extend([
            "ACTION: a /stop of this worker Body is in progress (stop-requested is",
            "armed in the session dir) and the Body has not closed. Never",
            "Skill(worker-loop) and never Skill(aspirations). If you were running the",
            "user's /stop, finish its worker branch (.claude/skills/stop/SKILL.md",
            "Step 0.6) from the first step not yet done. Every step but the relay",
            "(step 3) is safe to re-run, and the relay already ran if this Body's",
            "spark_capture holds goal_id worker-stop entries. Its last call lands",
            f"the session. Otherwise run nothing and tell the user /stop {agent}",
            "finishes the stop.",
        ])
    else:
        if iter_ckpt is not None:
            lines.extend(_format_iteration_ckpt_block(iter_ckpt, reselect=WORKER_RESELECT))
        lines.extend(_held_progress_lines(iter_ckpt, sid))
        lines.extend([
            "ACTION: continue the worker loop. If worker-loop's instructions are no",
            "longer in your context, load them with Skill(worker-loop). Never",
            "Skill(aspirations): that is the reducer's loop (guard-517/guard-463). Do",
            "not re-arm the reducer's deadman net either; a worker's net is armed by",
            "worker-loop's own terminal pair.",
        ])
    lines.append("===========================================")
    return lines


def _resident_action(checkpoint):
    """The IDENTITY and ACTION lines a resident reads in place of "Re-enter /aspirations loop" ().

    A resident is a Mind under the Zak-Code harness, which hands this banner to the model at every
    compaction (rb-11496) and whose compaction replays no skill text at all. The old ACTION sent it back
    through Skill('aspirations'), so the first skill load after every compaction was the whole body: 17 of
    17 measured on one tag, 46,702 to 135,878 chars each. What the loop does next is already enumerated by
    scripts, and what a script enumerates survives a compaction where a skill the model must remember to
    read does not (rb-8106), so the banner names the scripts. The restore comes first, as Phase -0.5c runs
    it: a restore that runs after later WM writes is skipped as stale and drops the encoding queue
    (guard-4020). iteration-open.sh is the loop digest's own Phase 0-1 call, and its NEXT ACTION says which
    skill, if any, to load next. Phase -0.5d's two reads are named here because no skill body will run them.
    """
    lines = [
        f"IDENTITY: identity context was lost during compaction. Read {AGENT_DIR.as_posix()}/self.md, then run",
        "`bash core/scripts/world-cat.sh program.md` (skip it when it prints nothing).",
        "",
    ]
    if checkpoint:
        lines += [
            "ACTION: your next calls are scripts, not Skill('aspirations'): that call reloads the whole loop skill,",
            "which a compaction discards, and these re-derive the entry from disk.",
            "  1. `bash core/scripts/compact-restore-slots.sh` restores all WM slots from compact-checkpoint.yaml",
            "     (it exists); then process the encoding queue in this fresh context.",
            "  2. `bash core/scripts/iteration-open.sh --apply` (Bash timeout 480000 ms) is the loop's own entry:",
            "     it runs the entry checks and its lanes from disk and prints a NEXT ACTION. Do exactly that.",
        ]
    else:
        lines += [
            "ACTION: your next call is a script, not Skill('aspirations'): that call reloads the whole loop skill,",
            "which a compaction discards, and there is no checkpoint to restore. Run",
            "`bash core/scripts/iteration-open.sh --apply` (Bash timeout 480000 ms), the loop's own entry: it runs",
            "the entry checks and its lanes from disk and prints a NEXT ACTION. Do exactly that.",
            "Phase 2 select still runs.",
        ]
    lines.append("Load Skill('aspirations') or a phase skill only where a script's output names it.")
    return lines


def _action(resident, checkpoint):
    """The way back into the loop, for the harness that reads the banner and with or without a checkpoint to restore."""
    if resident:
        return _resident_action(checkpoint)
    if checkpoint:
        return [
            "IDENTITY: Phase -0.5d will re-read self.md and program.md — identity context lost during compaction.",
            "",
            "ACTION: The stop hook will fire next. Re-enter /aspirations loop.",
            "Phase -0.5c will detect compact-checkpoint.yaml, run compact-restore-slots.sh to",
            "restore all WM slots, and process encoding queue in this fresh context.",
        ]
    return [
        "ACTION: Re-enter /aspirations loop. Phase -0.5c will skip",
        "(no checkpoint). Phase 0 precheck + Phase 2 select still run.",
    ]


def _stop_under_way():
    """What the text says instead of any way back into a loop while this session's stop is asked for or unfinished."""
    try:
        import stop_in_progress
        return stop_in_progress.restore_text_for(AGENT_DIR / "session", os.environ.get("MIND_SID", ""))
    except Exception as exc:  # the loop's text goes out as before
        log(f"stop state not read: {type(exc).__name__}: {exc}")
        return None


def _kept_lines():
    """The newest lines a Mind with a body kept, which the compaction took out of its context (); [] for every
    other Mind. Contract: core/config/conventions/body-manners.md."""
    try:
        import body_manners
        # The home-files line rides with them: a compaction takes it out of the context as it takes the kept lines ().
        return body_manners.home_files_for() + body_manners.kept_for(AGENT_DIR, WORLD_DIR)
    except Exception as exc:  # the banner goes on without them
        log(f"kept lines not read: {type(exc).__name__}: {exc}")
        return []


def _small_loop_kept_lines():
    """The same lines for a game-character Mind: the block its own loop prints in a run's first context, by that loop's
    reader and under its switch (profile.yaml `recall_push`), because no later call of that loop prints it."""
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "character-loop.py")
        spec = importlib.util.spec_from_file_location("character_loop", path)
        loop = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loop)
        return loop._kept_lines() if loop._recall_pushed()[0] else []
    except Exception as exc:  # the banner goes on without them
        log(f"kept lines not read: {type(exc).__name__}: {exc}")
        return []


def main():
    # Ahead of every branch: what was refused holds whatever banner follows, and it
    # names no loop, so it is safe in a delegate's context too ().
    refused = _refused_calls_block(os.environ.get("MIND_TRANSCRIPT_PATH", ""))
    if refused:
        print(refused)

    # The delegate check comes FIRST (): a subagent's compaction
    # runs this whole chain under the parent's session id, so EVERY branch
    # below -- the worker banner, the game-character banner, the resident and
    # reducer banners, the degraded minimal anchor -- would otherwise inject a
    # loop imperative into a context that holds no loop. Measured recurrences:
    # the worker variant ~10 times in six weeks, the reducer variant from
    # 2026-11-09 (a fork that became a shadow orchestrator and wrote to the
    # shared store). Fail-open: without affirmative delegate evidence the
    # code below runs exactly as before.
    if _is_delegated_compaction():
        log("delegate restore: a subagent's compaction -- no loop banner")
        print("\n".join(_delegate_banner()))
        return

    # Read iteration-checkpoint FIRST — surface in-flight goal anchor even
    # when compact-checkpoint.yaml is missing (PreCompact hook failed, or
    # first-iteration session). Separate code path from the full restore.
    iter_ckpt = _read_iteration_checkpoint()

    if BODY_DIR is not None:
        # Ahead of the checkpoint test: a worker's banner does not need one.
        log(f"worker Body restore for session {BODY_DIR.name}")
        print("\n".join(_worker_banner(iter_ckpt)))
        return

    small_loop = os.environ.get("LOOP_PROFILE") == "game-character"
    stop = _stop_under_way()
    if stop:
        # : the texts below open a round in the middle of the stop, and their first call, the
        # wake-up, is refused there. The kept lines still come first in every new context.
        log("a stop is under way: the text names the stop, not the loop")
        print("\n".join([
            "=== CONTEXT RESTORED (post-compaction, stop under way) ===",
            stop,
            "",
            *(_small_loop_kept_lines() if small_loop else _kept_lines()),
            "===========================================",
        ]))
        return

    if small_loop:
        # : this Mind runs Skill(character-loop), never the fleet loop. zakcode
        # hands this banner to the model at every compaction (rb-11496), so the fleet
        # banner here would pull it off its loop each time. No deadman re-arm: the stop
        # hook arms the wakeup on every turn end. A goal left unrecorded just comes due
        # again. Contract: core/config/conventions/character-loop.md.
        log("game-character restore")
        print("\n".join([
            "=== CONTEXT RESTORED (post-compaction, game-character loop) ===",
            "This Mind runs the game-character loop, not the aspirations loop.",
            *_small_loop_kept_lines(),
            "Your FIRST action: Skill('character-loop'), then run its loop: bash core/scripts/character-next.sh"
            " (Bash timeout 600000 ms)",
            "===========================================",
        ]))
        return

    if os.environ.get("LOOP_PROFILE") == "v2":
        # The same for a Mind that runs v2: its round goes on in the background while its context is cut.
        log("v2 restore")
        print("\n".join([
            "=== CONTEXT RESTORED (post-compaction, v2) ===",
            "This Mind runs v2, not the aspirations loop.",
            *_kept_lines(),
            "Your FIRST action: Skill('v2-run'), then do what it says; a round that still runs gives way to the new one",
            "===========================================",
        ]))
        return

    # : a resident is a Mind under the Zak-Code harness, the same two markers
    # hook_dispatch.detect_semantics and _idle_sleep_research_predicate read. An unknown
    # harness, Claude Code, and both markers at once keep the text below as it was.
    resident = bool((os.environ.get("ZAKCODE_SESSION") or "").strip()) and not (os.environ.get("CLAUDECODE") or "").strip()
    if resident:
        log("resident restore: the ACTION names the loop's entry scripts, not the loop skill")

    saved = CHECKPOINT_PATH.exists()
    if saved:
        # What the long text cannot read costs the long text, never the goal, the kept lines and the way back
        # in: a queue stored in words ended this script before its first line ().
        try:
            print("\n".join(_checkpoint_banner(iter_ckpt, resident)))
            return
        except Exception as exc:  # noqa: BLE001
            head = f"compact-checkpoint.yaml is there, but its long text failed ({type(exc).__name__}: {exc})."
            log(f"checkpoint not shown -- degraded restore ({type(exc).__name__}: {exc})")
    else:
        log("no compact-checkpoint.yaml -- degraded restore")
        head = ("compact-checkpoint.yaml missing — only iteration anchor available." if iter_ckpt is not None
                else "compact-checkpoint.yaml missing, and no goal is recorded as in flight.")
    kept = _kept_lines()
    if iter_ckpt is not None or resident or saved:
        # Emit a minimal restore, with the iteration anchor when there is one, so the
        # model still knows which goal to resume.
        minimal = [
            "=== CONTEXT RESTORED (post-compaction, degraded) ===",
            head,
            "",
        ]
        # Above the anchor, not below it (2026-09-13). The anchor is the
        # first ACTIONABLE line in this banner, so an imperative printed
        # after it is read after the model has already reached for the goal
        # — the same ordering defect the full path carried, found here only
        # because the pin covers both emit paths (guard-4392).
        minimal.append("MANDATORY FIRST CALL: emit ScheduleWakeup(prompt=\"<<autonomous-loop-dynamic>>\",")
        minimal.append("  delaySeconds=600, noop=false, reason=\"deadman resurrection net\") BEFORE any other tool call — a compaction resume reaches no")
        minimal.append("  terminal pair, so the deadman net must be restored first (rb-4345/g-115-5834).")
        minimal.append("")
        if iter_ckpt is not None:
            minimal.extend(_format_iteration_ckpt_block(iter_ckpt))
        minimal.extend(kept)
        minimal.extend(_action(resident, saved))
        minimal.append("===========================================")
        print("\n".join(minimal))
    elif kept:
        print("\n".join(kept))


def _checkpoint_banner(iter_ckpt, resident):
    """The long text: everything compact-checkpoint.yaml, the diary and the snapshot have to say."""
    checkpoint = yaml.safe_load(CHECKPOINT_PATH.read_text(encoding="utf-8")) or {}

    encoding_queue = checkpoint.get("encoding_queue") or []
    prior_items = checkpoint.get("prior_encoding_items") or []
    all_encoding = encoding_queue + prior_items
    active = checkpoint.get("active_context")
    micro = checkpoint.get("micro_hypotheses") or []
    debt = checkpoint.get("knowledge_debt") or []
    blockers = checkpoint.get("known_blockers") or []
    compact_count = checkpoint.get("compact_count", 1)
    all_slots = checkpoint.get("all_slots") or {}

    lines = []
    lines.append("=== CONTEXT RESTORED (post-compaction) ===")
    lines.append(f"Compaction #{compact_count} this session. "
                 f"Session: {checkpoint.get('session_id', 'unknown')}")
    lines.append("")

    # --- Deadman re-arm imperative (LEADS the banner) ---
    # rb-9750: when several messages are joined, the first clause IS the reason
    # to a reader — its fix inserted the blocking message at index 0 for exactly
    # this cause. Until 2026-09-13 this block sat ~85% down the banner, below the
    # goal anchor, loop state, completed-goal list, execution diary and reasoning
    # snapshot. That satisfied the old pin (it preceded the ACTION line) and the
    # failure kept happening anyway: FOUR consecutive compaction resumes on
    # alpha opened on a batched Bash entry-protocol call instead of the
    # re-arm (2026-09-11 x2, 2026-09-12, 2026-09-13, the last one first-person).
    # "Before ACTION" is not the contract that matters; "before anything the
    # reader can act on" is — so it goes above the goal anchor too, which is the
    # first line in this banner a resuming model can reach for.
    lines.append("MANDATORY FIRST CALL: before ANY other tool call this turn, emit")
    lines.append('  ScheduleWakeup(prompt="<<autonomous-loop-dynamic>>", delaySeconds=600, noop=false, reason="deadman resurrection net")')
    lines.append("  — the deadman net. A compaction resume re-enters the loop MID-iteration and")
    lines.append("  reaches no terminal pair, so the whole iteration runs on whatever net already")
    lines.append("  existed — none, if the compaction landed before a close. Re-arm FIRST, then")
    lines.append("  read the rest of this banner. Double-arming is a harmless no-op; skipping it")
    lines.append("  has produced 7h and 7h47m silent loop deaths (rb-4345 / g-115-5834).")
    lines.append("  This is ONE tool call, and it is NOT batchable with the entry protocol.")
    lines.append("")

    # --- In-flight goal anchor (from aspirations-select Phase 2.95) ---
    # Printed before every narrative section (loop state, diary, snapshot) so the
    # model sees the pre-compact goal selection before anything that could drift
    # it. It is SECOND overall since 2026-09-13 — only the re-arm imperative above
    # outranks it, because a missed net costs hours and a drifted anchor costs one
    # iteration.
    # iter_ckpt was already read at top of main() for degraded-path handling.
    if iter_ckpt is not None:
        lines.extend(_format_iteration_ckpt_block(iter_ckpt))

    lines.extend(_kept_lines())

    # --- Active context (NO truncation — full summary) ---
    if active:
        summary = active.get("summary", "") if isinstance(active, dict) else active
        if summary:
            lines.append(f"LAST CONTEXT: {summary}")
            lines.append("")

    # --- Loop state (critical for loop continuity) ---
    loop_state = all_slots.get("loop_state")
    if loop_state and isinstance(loop_state, dict):
        signals = loop_state.get("signals") or {}
        parts = []
        # goals_completed / productive_goals / evolutions live at the top level
        # of loop_state; the three streak/drift counters are nested under
        # loop_state["signals"]. Reading the nested keys at top-level returned
        # None and silently dropped the boredom/streak signal from the
        # post-autocompact display ( / zeta-1385).
        for key in ["goals_completed", "productive_goals", "evolutions"]:
            val = loop_state.get(key)
            if val is not None and val != 0:
                parts.append(f"{key}={val}")
        for key in ["routine_streak_global", "goals_since_last_tree_update",
                     "consecutive_blocked_sleeps"]:
            val = signals.get(key)
            if val is not None and val != 0:
                parts.append(f"{key}={val}")
        if parts:
            lines.append(f"LOOP STATE: {', '.join(parts)}")
            # Show touched aspirations if present. The canonical loop_state key
            # is "touched" (written by the bash loop-state gates); the prior
            # "touched_aspirations" lookup never matched and silently omitted
            # the line (same display-vs-shape defect class, ).
            touched = loop_state.get("touched")
            if touched and isinstance(touched, list):
                lines.append(f"  Touched aspirations: {', '.join(str(a) for a in touched[:10])}")
            lines.append("")

    # --- Goals completed this session ---
    goals_done = checkpoint.get("goals_completed_this_session") or []
    if goals_done:
        lines.append(f"GOALS COMPLETED THIS SESSION: {len(goals_done)} — {', '.join(str(g) for g in goals_done[-10:])}")
        asp_last = checkpoint.get("aspiration_touched_last", "")
        if asp_last:
            lines.append(f"  Last aspiration: {asp_last}")
        lines.append("")

    # --- Encoding queue (expanded to 10 items) ---
    if all_encoding:
        lines.append(f"ENCODING QUEUE: {len(all_encoding)} items pending")
        for i, item in enumerate(all_encoding[:10]):
            if isinstance(item, dict):
                obs = str(item.get("observation", ""))[:150]
                target = item.get("target_article", "?")
                score = item.get("encoding_score", 0)
                score = f"{score:.1f}" if isinstance(score, (int, float)) else score
                lines.append(f"  {i+1}. [{score}] {obs} -> {target}")
            else:
                lines.append(f"  {i+1}. {str(item)[:150]}")
        if len(all_encoding) > 10:
            lines.append(f"  ... and {len(all_encoding) - 10} more")
        lines.append("")

    # --- State: micro-hypotheses, knowledge debt, blockers (ALL shown) ---
    counts = []
    if micro and isinstance(micro, list) and len(micro):
        counts.append(f"micro-hypotheses: {len(micro)}")
    if debt and isinstance(debt, list) and len(debt):
        counts.append(f"knowledge debt: {len(debt)}")
    if counts:
        lines.append(f"STATE: {', '.join(counts)}")
        lines.append("")

    # --- Blockers (ALL unresolved, not just first 3) ---
    # One in words, or one that is no list, is a blocker too: the store takes both ().
    unresolved = [b for b in (blockers if isinstance(blockers, list) else [blockers])
                  if b and not (isinstance(b, dict) and b.get("resolution"))]
    if unresolved:
        lines.append(f"BLOCKERS: {len(unresolved)} unresolved")
        for b in unresolved:
            if not isinstance(b, dict):
                lines.append(f"  {str(b)[:120]}")
                continue
            bid = b.get("blocker_id", "?")
            reason = str(b.get("reason", ""))[:120]
            affected = b.get("affected_skills") or b.get("affected_categories") or []
            lines.append(f"  {bid}: {reason}")
            if affected:
                lines.append(f"    affects: {', '.join(str(a) for a in affected[:5])}")
        lines.append("")

    # --- Additional slots from full snapshot ---
    if all_slots:
        additional_lines = []
        for slot_name in SCALAR_SLOTS_FULL:
            if slot_name in all_slots and slot_name not in DEDICATED_SECTION_SLOTS:
                val = all_slots[slot_name]
                formatted = _format_slot_value(val)
                if formatted:
                    additional_lines.append(f"  {slot_name}: {formatted}")

        # Conclusions (high-value — judgment calls with evidence)
        conclusions = all_slots.get("conclusions") or []
        if conclusions and isinstance(conclusions, list) and len(conclusions):
            pending = [c for c in conclusions if isinstance(c, dict) and c.get("status") != "verified"]
            additional_lines.append(f"  conclusions: {len(conclusions)} total, {len(pending)} pending verification")

        # Sensory buffer
        sensory = all_slots.get("sensory_buffer") or []
        if sensory and isinstance(sensory, list) and len(sensory):
            additional_lines.append(f"  sensory_buffer: {len(sensory)} observations pending encoding")

        # Episode chain
        episode = all_slots.get("episode_chain")
        if episode and isinstance(episode, dict):
            goal_id = episode.get("goal_id", "?")
            episodes = episode.get("episodes") or []
            additional_lines.append(f"  episode_chain: {goal_id}, {len(episodes)} episodes")
            if episodes:
                last = episodes[-1] if isinstance(episodes[-1], dict) else {}
                approach = str(last.get("approach", ""))[:100]
                outcome = str(last.get("outcome", ""))[:100]
                if approach:
                    additional_lines.append(f"    last approach: {approach}")
                if outcome:
                    additional_lines.append(f"    last outcome: {outcome}")

        # Domain data
        domain = all_slots.get("domain_data")
        if domain and isinstance(domain, dict):
            cat = domain.get("category", "?")
            additional_lines.append(f"  domain_data: loaded for {cat}")

        # Recent violations
        violations = all_slots.get("recent_violations") or []
        if violations and isinstance(violations, list) and len(violations):
            additional_lines.append(f"  recent_violations: {len(violations)} tracked")

        if additional_lines:
            lines.append("ADDITIONAL STATE:")
            lines.extend(additional_lines)
            lines.append("")

    # --- Retrieval manifest ---
    manifest = checkpoint.get("retrieval_manifest")
    if manifest and isinstance(manifest, dict):
        goal_id = manifest.get("goal_id", "?")
        goal_title = manifest.get("goal_title", "?")
        nodes = manifest.get("tree_nodes_loaded") or []
        delib = manifest.get("deliberation") or {}
        active_items = delib.get("active_items") or []
        skipped_items = delib.get("skipped_items") or []
        pending = manifest.get("utilization_pending", False)

        lines.append(f"RETRIEVAL STATE: {goal_id} ({goal_title})")
        node_str = ", ".join(str(n) for n in nodes[:8])
        if len(nodes) > 8:
            node_str += f" +{len(nodes) - 8} more"
        lines.append(f"  Nodes: {node_str}")
        lines.append(f"  Deliberation: {len(active_items)} active, {len(skipped_items)} skipped")
        if pending:
            lines.append("  *** UTILIZATION FEEDBACK PENDING — Phase 4.26 did not complete before compaction ***")
            for item in active_items[:10]:
                if isinstance(item, dict):
                    lines.append(f"    ACTIVE: {item.get('id', '?')} ({item.get('type', '?')})")
        lines.append("")

    # --- Execution diary (last 10 entries) ---
    diary_entries = _read_diary_entries(limit=10)
    if diary_entries:
        lines.append(f"EXECUTION DIARY (last {len(diary_entries)} entries):")
        for entry in diary_entries:
            ts = str(entry.get("timestamp", ""))
            # Extract just HH:MM from ISO timestamp
            time_part = ts[11:16] if len(ts) >= 16 else ts
            goal = entry.get("goal_id", "")
            etype = entry.get("entry_type", "")
            content = str(entry.get("content", ""))[:200]
            lines.append(f"  [{time_part}] {goal} {etype}: {content}")
        lines.append("")

    # --- Reasoning snapshot ---
    # : accept both nested (current_reasoning: {...}) and flat
    # (goal, approach, next_step at top level) shapes. The graceful-stop
    # payload writes flat; older code wrote nested. Coerce strings to
    # one-item lists for key_decisions_this_session and emerging_patterns.
    # Label stale snapshots (older than this session's start) so a 30h-old
    # stop-time synthesis is not presented as fresh pre-compaction state.
    snapshot = _read_reasoning_snapshot()
    if snapshot and isinstance(snapshot, dict):
        # Age check: compare snapshot_at to this session's start, read from its binding.
        snapshot_at_str = snapshot.get("snapshot_at")
        # The SID is the one the hook was handed (the wrapper exports MIND_SID). The
        # checkpoint copy comes from working memory and can be null ().
        sid = (os.environ.get("MIND_SID") or "").strip() or str(checkpoint.get("session_id") or "")
        binding_start = None
        try:
            binding_path = AGENT_DIR / "sessions" / sid / "binding.yaml"
            if sid and binding_path.exists():
                binding_data = yaml.safe_load(binding_path.read_text(encoding="utf-8")) or {}
                binding_start = binding_data.get("started_at")
        except Exception:
            pass
        
        is_stale = False
        age_label = ""
        if snapshot_at_str and binding_start:
            try:
                # Parse both as naive UTC (framework convention)
                snap_dt = datetime.strptime(str(snapshot_at_str), "%Y-%m-%dT%H:%M:%S")
                start_dt = datetime.strptime(str(binding_start), "%Y-%m-%dT%H:%M:%S")
                if snap_dt < start_dt:
                    age_hours = (start_dt - snap_dt).total_seconds() / 3600
                    is_stale = True
                    age_label = f" [STALE: written {age_hours:.0f}h before this session started]"
            except Exception:
                pass  # unparseable timestamps: no age claim
        
        lines.append(f"REASONING SNAPSHOT (pre-compaction synthesis){age_label}:")
        
        # Read goal block: prefer nested, fall back to flat
        current = snapshot.get("current_reasoning") or {}
        if not current:
            # Flat shape: goal, approach, current_theory, next_step at top level
            # Map flat keys to the nested structure for rendering
            current = {
                "goal": snapshot.get("current_goal") or snapshot.get("goal"),
                "approach": snapshot.get("approach"),
                "current_theory": snapshot.get("current_theory"),
                "next_step": snapshot.get("next_step"),
                "tried_and_failed": snapshot.get("tried_and_failed"),
            }
            # Only use flat if at least one field is present
            if not any(v is not None for v in current.values()):
                current = {}
        
        if current:
            if current.get("goal"):
                lines.append(f"  Goal: {current['goal']}")
            if current.get("approach"):
                lines.append(f"  Approach: {_truncate(str(current['approach']), 200)}")
            tried = current.get("tried_and_failed") or []
            if isinstance(tried, str):
                tried = [tried]  # coerce string to one-item list
            for t in tried[:5]:
                lines.append(f"  TRIED & FAILED: {_truncate(str(t), 150)}")
            if current.get("current_theory"):
                lines.append(f"  Theory: {_truncate(str(current['current_theory']), 200)}")
            if current.get("next_step"):
                lines.append(f"  Next step: {_truncate(str(current['next_step']), 200)}")
        
        decisions = snapshot.get("key_decisions_this_session") or []
        if isinstance(decisions, str):
            decisions = [decisions]  # coerce string to one-item list
        if decisions:
            lines.append("  Key decisions:")
            for d in decisions[:5]:
                lines.append(f"    - {_truncate(str(d), 150)}")
        
        patterns = snapshot.get("emerging_patterns") or []
        if isinstance(patterns, str):
            patterns = [patterns]  # coerce string to one-item list
        if patterns:
            lines.append("  Emerging patterns:")
            for p in patterns[:5]:
                lines.append(f"    - {_truncate(str(p), 150)}")
        lines.append("")

    # --- Pending background agents ---
    pending_count = checkpoint.get("pending_agents_count", 0)
    if pending_count:
        lines.append(f"PENDING AGENTS: {pending_count} background agent(s) were running before compaction.")
        lines.append("  Their completion notifications will re-engage you. Collect results in Phase -0.5a.")
        lines.append("")

    # --- Blocked-sleep state ---
    blocked_sleep = checkpoint.get("blocked_sleep_until")
    if blocked_sleep:
        lines.append(f"BLOCKED-SLEEP ACTIVE: Agent was sleeping until {blocked_sleep}.")
        lines.append("  Phase -0.5e will resume or expire this — do NOT re-run B1-B7.")
        lines.append("")

    lines.extend(_action(resident, checkpoint=True))
    lines.append("")
    lines.append("MANDATORY: Phase 2 requires `goal-selector.sh` — do NOT assume goal availability from memory."
                 " The one exception: iteration-open.sh's NEXT ACTION says RESUME.")
    lines.append("===========================================")

    # --- stderr summary ---
    parts = []
    if all_encoding:
        parts.append(f"{len(all_encoding)} encoding")
    total_slots = len(all_slots)
    non_null = sum(1 for v in all_slots.values() if v is not None and v != [] and v != {})
    if non_null:
        parts.append(f"{non_null}/{total_slots} slots")
    if diary_entries:
        parts.append(f"{len(diary_entries)} diary")
    if snapshot:
        parts.append("snapshot")
    if manifest and isinstance(manifest, dict):
        parts.append("retrieval-manifest")
    summary = ", ".join(parts) if parts else "minimal state"
    log(f"restored checkpoint #{compact_count}: {summary}")
    return lines


if __name__ == "__main__":
    main()
