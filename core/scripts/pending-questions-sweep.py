#!/usr/bin/env python3
# domain-leak-exempt: INFRA_PATTERN regex literally enumerates infra terms
# (PID, port, VRAM, GPU, SSH host-key, .exe, Lambda) to detect infrastructure-
# specific prose in pending questions. The blocklist tokens are the data, not
# accidental leakage.
"""Pending-questions sweep — fast self-resolution scan.

Replaces consolidation-housekeeping.md Step 2.8's per-question LLM probe loop
with a single Python pass over pure string/date heuristics.

Subcommands (individually testable):
  sweep             — full scan; emits JSON with per-entry verdicts and flags
  stats             — status / type histogram only
  stale             — read-only: OPEN (status=pending) questions older than
                      --max-age-days, aged by _age_days's fallback chain

Output contract:
  JSON to stdout with at least `{"subcommand","summary","flags":[],...}`.
  Exit 0 = clean (no flags raised). Exit 1 = flags raised (LLM should review
  the flagged entries). Exit 2 = input error (missing file, bad YAML).
  READ-ONLY BY DEFAULT. With NO apply flag the script never writes
  pending-questions.yaml; the LLM consumes the verdicts and applies them in
  consolidation-housekeeping Step 2.8. TWO flags opt into writing, and nothing
  else in this script mutates the file:
    --apply          → discharges verdict=auto_resolve
    --apply-cleanup  → discharges verdict=needs_transition
  Both go through `_apply_auto_resolve`, which sets status / resolved_at /
  resolution ONLY (never `answer`) and is atomic via tempfile + os.replace.
  This paragraph read "No side effects — script never writes
  pending-questions.yaml" until 2026-08-10, which had been false since --apply
  shipped — and `core/config/conventions/coordination.md` cites THIS docstring
  as the source of truth for a concurrency-safety argument about observer vs
  runner writes, so the stale claim was load-bearing somewhere else.
  Fail-open at every layer: a malformed entry yields verdict=no_action with a
  reason, never a crash.

Verdicts assigned per entry (priority order — see HEURISTIC_CHAIN below):
  already_terminal  — INERT. Terminal status + non-empty resolution. NOTHING TO DO.
                      Reported, never flagged, never applied. This class persists by
                      DESIGN and re-classifies on every sweep forever.
  needs_transition  — ACTIONABLE. status=answered with a non-empty answer; the only
                      thing missing is the status flip to `resolved`. Discharged by
                      `--apply-cleanup`; reaches zero when the work is done.
  auto_resolve      — high-confidence: no-op default_action + age > 14d
  likely_resolved   — agent_self_answered + 7d grace
  likely_stale      — infra question + 14d, OR superseded ritual
  flag_for_review   — pending > 30d (catch-all to bound growth)
  no_action         — entry is fresh / pending / no signal yet

Carrier axis (g-115-3714) — a SECOND, ORTHOGONAL field on each OPEN entry,
`carrier` + `carrier_reason`, tallied separately in `carrier_counts`. The
verdicts above all answer "should this question be CLOSED?"; this answers "will
any goal ever ACT on it?", the forward direction neither pre-existing check
covers (_h_source_goal_completed maps a question BACK to its origin goal; the
verify-learning check is goal-to-question). It is deliberately NOT a member of
HEURISTIC_CHAIN, which is first-match-wins and would let the two axes suppress
each other. Closed questions carry no `carrier` field at all — absence means not
applicable, which is why carrier_counts are taken over `open_total` rather than
`counts["total"]`.
  carried             — a live carrier goal that also lists `user` in participants
  carrier_no_user_leg — live carrier, no user leg: present in the queue and still
                        absent from the user digest, which keys on participants
  carrier_terminal    — every referencing goal is terminal (guard-2526: this must
                        not be folded into `uncarried`, or "never filed" and
                        "already finished" become indistinguishable)
  uncarried           — no goal in either queue references the question id
  unknown             — the goal index did not load; NOT evidence of absence
READ-ONLY: this axis never writes. Nothing auto-files a carrier, because ~11 of
the 24 questions in the originating audit correctly need none, so auto-filing
would manufacture queue noise at roughly a 2:1 wrong-to-right ratio.

Usage:
  pending-questions-sweep.sh sweep [--pq-path PATH]
  pending-questions-sweep.sh stats [--pq-path PATH]
  pending-questions-sweep.sh stale [--pq-path PATH] [--max-age-days N]
    (read-only; default N=1.0d — the aspirations-all-blocked B2.5 S1 signal)
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from _paths import AGENT_DIR, WORLD_DIR, agents_root  # type: ignore
from _fileops import log_script_decision  # type: ignore

try:
    import yaml  # type: ignore
except ImportError:
    print(json.dumps({"error": "PyYAML not installed", "exit": 2}))
    sys.exit(2)


# ---------------------------------------------------------------------------
# Heuristic constants — change here, not inline
# ---------------------------------------------------------------------------

# g-115-3746: sourced from the shared vocabulary module, NOT re-inlined here.
#
# This is the SWEEP's set: "needs no further transition". It deliberately EXCLUDES
# `answered`/`agent_answered`, which are the transition backlog `_h_answered_not_
# cleaned` classifies as needs_transition and `--apply-cleanup` discharges. Adding
# them here would make that heuristic unreachable (heuristic 1 fires first) and
# make the writer skip those entries, deleting the executor g-115-3753/g-115-5025
# built. Measured: doing so turns three tests in test_pending_questions_sweep.py
# red. If you came here from a goal saying "answered should be terminal", read the
# module docstring first -- that reading is five weeks stale.
#
# Widened by this goal from {"resolved", "superseded"} to also cover `retired`,
# `closed` and `done` -- states that are settled but were in NEITHER script's set,
# so a retired question stayed eligible for staleness flagging forever (g-115-4276).
from _pending_question_status import SWEEP_SETTLED as TERMINAL_STATUSES  # noqa: F401
# `is_closed` is CLOSED_STATUSES, which is TERMINAL_STATUSES *plus* the
# TRANSITION_PENDING pair {answered, agent_answered}. The carrier check below
# needs "is anyone still owed an answer?", which is the CLOSER's notion, NOT the
# sweep's — an `answered` question is finished for the asker and only owes a
# canonicalisation pass, so counting it as an orphan would manufacture work. The
# SSOT names this exact confusion as the bug that made a blocked signal citing an
# answered question undischargeable; do not substitute TERMINAL_STATUSES here.
from _pending_question_status import is_closed  # noqa: F401
from _pending_question_status import normalize as _pq_normalize  # noqa: F401

# Goal statuses meaning "this goal will never act again." Deliberately NOT the
# pending-question vocabulary (guard-1127: a constant serving two subsystems is
# decoupled at the consumer, never widened into one shared value) — a goal is
# never "answered" and a question is never "completed".
GOAL_TERMINAL_STATUSES = frozenset({
    "completed", "skipped", "expired", "archived", "superseded", "decomposed",
})

# Matches a pending-question id wherever it appears in a serialized goal record.
# Ids in live data range from `pq-034` through `pq-027-01` to
# `pq-g-326-591-upstream-filing`, so the tail is permissive.
PQ_ID_RE = re.compile(r"\bpq-[A-Za-z0-9][A-Za-z0-9_-]*")

# Fields where a question id expresses a STRUCTURAL link rather than prose that
# merely mentions it. A match here is strong carrier evidence; a match only in
# description/progress_note/outcome_note is weak, because audit and measurement
# narratives routinely enumerate question ids they will never act on. The sweep
# reports both and does not silently drop either — narrowing the match to these
# fields alone would have scored the live "Apply: close-pending-questions" chore
# as a non-carrier, turning a real carrier into a false orphan, which is the
# more expensive direction of the two.
LINK_FIELDS = frozenset({
    "origin_signal", "blocker_ref", "blocked_by", "defer_reason",
    "source_goal", "title", "pending_question", "pending_questions",
})

INFRA_PATTERN = re.compile(
    r"PID \d+|port \d+|VRAM|GPU|SSH.*host.?key|\.exe|Lambda",
    re.IGNORECASE,
)
DEFAULT_ACTION_NOOP = re.compile(
    r"no change|keep current|left .* unchanged|not killing|do nothing",
    re.IGNORECASE,
)
STALENESS_DAYS = 30
INFRA_STALENESS_DAYS = 14
AGENT_ANSWER_GRACE_DAYS = 7
NOOP_AUTO_RESOLVE_DAYS = 14

RITUAL_TYPES = {"fresh-eyes-review", "fresh-eyes-program"}

# Decision-log markers (g-115-1369): self.md Decision-Authority pending-questions
# are filed with the decision ALREADY executed (default_action prefixed
# "Already executed:") and framed for retroactive user review. They MUST outlive
# their source goal so the user can override. _is_decision_log + the
# _h_source_goal_completed exemption keep them out of source-goal-completion
# auto-resolve. Observed types in real data: "infrastructure-decision",
# "architecture-decision" (both end "-decision").
DECISION_LOG_MARKER = "already executed:"
DECISION_LOG_TYPES = {"decision-log", "decision_log", "decision"}


# ---------------------------------------------------------------------------
# YAML loading — handles both `questions: [...]` wrapper AND bare list shape
# (alpha's pending-questions.yaml mixes both; precedent: fresh-eyes-cadence-
# check.py::_scan_pending_questions_file)
# ---------------------------------------------------------------------------

def _load_questions(path):
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        # Fail-open: surface to stderr, return empty list
        print(f"[pending-questions-sweep] YAML parse error: {e}", file=sys.stderr)
        return []
    if data is None:
        return []
    # Container-shape tolerance:
    #   shape A: top-level dict with "questions" key
    #   shape B: top-level list of {questions: [...]} dicts (alpha's mixed shape)
    #   shape C: top-level list of bare entry dicts
    entries = []
    if isinstance(data, dict):
        entries = data.get("questions", []) or []
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                if "questions" in item and isinstance(item["questions"], list):
                    entries.extend(item["questions"])
                elif "id" in item:
                    entries.append(item)
    return [e for e in entries if isinstance(e, dict)]


def _get_store_backend(problems):
    """The process storage backend, or None with a named problem.

    g-115-12001: the fleet form must read peers from the STORE OF RECORD, not
    this box's mirrors (a read-through cache serves a peer file this box never
    refreshed as current — measured on cc-04 2026-10-17: the bound mirror held
    60 of 99 of the bound agent's rows, and every flagged row read resolved in
    the authoritative copy). Same seam as human-blocked-defer-join.py after
    g-115-4265. The failure is a PROBLEM, not a silent local read: a fleet
    classification computed from a snapshot must say so (pin 2).
    """
    try:
        from storage_backend import get_backend  # noqa: PLC0415
        return get_backend(), []
    except Exception as e:  # noqa: BLE001 — fail-open; a dead backend is a problem
        return None, [f"storage backend unavailable ({type(e).__name__})"]


def _load_questions_unioned(path, backend, problems, agent_name):
    """EVERY entry for ONE agent: the store of record, the local mirror beneath.

    The store copy is read with read_authoritative_bytes on the ABSOLUTE path
    (read_text/path.read_bytes serves a diverged local mirror — the defect this
    goal closes); the local copy stays known beneath it, so a question its owner
    filed minutes ago and the store has not received is still seen (g-115-4265's
    union rule). Merge: for a shared id the STORE entry wins; a local id absent
    from the store is appended; id-less entries are deduped by exact content,
    so a not-yet-pushed id-less row is never double-counted and never dropped.

    A store copy that could not be read (backend error, or a store file that
    exists but will not parse) is a PROBLEM appended to `problems` — the caller
    marks the agent incomplete, never empty-as-clean (pin 2). A corrupt LOCAL
    copy is moot beside a good store and only named when the store copy is
    unavailable too (same rule as the pattern file). An agent whose file is
    absent from BOTH copies is a complete zero, not an incomplete one.
    """
    if not path.is_absolute():
        path = path.resolve()

    # STORE COPY: one authoritative read, mirroring human-blocked-defer-join
    # (g-115-4265). Both backends raise FileNotFoundError for an absent file
    # (LocalBackend: a plain read; OwnCloudBackend: documented, line 2222) —
    # that is legitimate "no questions," NOT a problem. Any OTHER failure, or
    # a read that came back but will not parse, means the authoritative copy
    # was THERE and is unreadable: a problem, so the agent reads INCOMPLETE,
    # never a clean zero (pin 2).
    store_rows: list = []
    store_problem: str | None = None
    raw = None
    if backend is None:
        # The caller already named the missing backend in `problems` once;
        # per-agent we mark the store copy unavailable (pin 2: incomplete).
        store_problem = "storage backend unavailable (see problems)"
    else:
        try:
            raw = backend.read_authoritative_bytes(path)
        except (FileNotFoundError, NotADirectoryError):
            # An absent file is legitimate "no questions," NOT a problem:
            # raw stays None so the parse below is skipped (the parse must
            # never run over an unbound read — g-115-12001 pin 2's own
            # negative control caught exactly that).
            raw = None
        except Exception as e:  # noqa: BLE001
            store_problem = f"store read failed ({type(e).__name__})"
        if store_problem is None and raw is not None:
            store_rows, store_problem = _parse_bytes_to_question_entries(raw)
    if store_problem:
        problems.append(f"{agent_name} store: {store_problem}")

    # LOCAL COPY: a mirror; its absence is unremarkable, its corruption is
    # named only when it is all this box has (a bad mirror is moot beside a
    # good store — the pattern file's rule).
    local_rows, local_problem = ([], None)
    if path.exists():
        try:
            raw = path.read_bytes()
        except OSError as e:
            local_problem = f"local read failed ({type(e).__name__})"
        else:
            local_rows, local_problem = _parse_bytes_to_question_entries(raw)
    if local_problem and store_problem:
        problems.append(f"{agent_name} local: {local_problem}")
    return _union_question_entries(store_rows, local_rows)


def _parse_bytes_to_question_entries(raw: bytes) -> tuple[list, str | None]:
    """(entries, problem) for a pq file's BYTES; None problem = clean parse
    (including an empty file: no questions, no problem)."""
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        at = f" line {mark.line + 1} col {mark.column + 1}" if mark is not None else ""
        return [], f"YAMLError{at}"
    except UnicodeDecodeError as e:
        return [], f"UnicodeDecodeError at byte {e.start}"
    except ValueError as e:  # a constructor refusing a value, e.g. an impossible date
        return [], type(e).__name__
    if data is None:
        return [], None
    entries = []
    if isinstance(data, dict):
        entries = data.get("questions", []) or []
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                if "questions" in item and isinstance(item["questions"], list):
                    entries.extend(item["questions"])
                elif "id" in item:
                    entries.append(item)
    return [e for e in entries if isinstance(e, dict)], None


def _union_question_entries(store_rows, local_rows):
    """Merge one agent's two copies: store wins on a shared id, local-only ids
    are appended, id-less rows deduped by exact content."""
    store_by_id = {e.get("id"): e for e in store_rows if e.get("id")}
    merged = []
    seen_no_id = set()

    def _no_id_key(e):
        return json.dumps(e, sort_keys=True, default=str)

    for e in store_rows:
        eid = e.get("id")
        if eid:
            merged.append(e)
        elif _no_id_key(e) not in seen_no_id:
            seen_no_id.add(_no_id_key(e))
            merged.append(e)
    for e in local_rows:
        eid = e.get("id")
        if eid:
            if eid in store_by_id:
                continue  # the store wins on a shared id
            merged.append(e)
        elif _no_id_key(e) not in seen_no_id:
            seen_no_id.add(_no_id_key(e))
            merged.append(e)
    return merged


def _load_completed_goal_ids():
    """Load completed/superseded goal IDs from world+agent aspiration queues.

    Reads each line as an aspiration record and harvests goals whose
    `status == "completed"`, OR `status == "skipped"` with a "superseded"
    indicator in the outcome note. Fail-open at every layer: missing files
    or parse errors yield an empty set rather than aborting the sweep.

    Used by `_h_source_goal_completed` to detect pending-questions whose
    source goal has already wrapped up — closes the sentinel-lifecycle gap
    that left pq-g-115-305-roblox-publish lingering 12d after both source
    goals completed (g-115-485 finding).
    """
    return _load_goal_index()["completed_goal_ids"]


def _load_goal_index():
    """One pass over both aspiration queues; two indexes out.

    Split out of `_load_completed_goal_ids` (which now delegates here) because
    the carrier check needs a SECOND projection of the same records, and the
    world queue is multi-megabyte — walking it twice to build two dicts is pure
    waste. Returns:

      completed_goal_ids — unchanged semantics, for `_h_source_goal_completed`.
      carriers           — {pq_id: [{id, status, has_user_leg, via,
                           link_evidence}, ...]}, every goal in EITHER queue
                           that mentions that question id in any field; `via`
                           names the field(s), `link_evidence` is whether any
                           of them is in LINK_FIELDS.
      goals_scanned      — the unfiltered population, so a caller can tell
                           "nothing references this question" from "the index
                           never loaded" (guard-2298: a zero is reported beside
                           the population it was drawn from, never alone).

    TERMINAL GOALS ARE INDEXED, NOT FILTERED OUT, and that is load-bearing:
    guard-2526 measured that a query filtered to non-terminal status cannot
    answer "has work been queued for X?" — it excludes the already-done
    population by construction, so an empty result is ambiguous between "never
    filed" and "finished". Keeping terminal carriers lets `_carrier_verdict`
    report that third state instead of collapsing it into `uncarried`.

    Fail-open at every layer, as before: a missing file or a bad line yields a
    smaller index rather than aborting the sweep.
    """
    ids = set()
    carriers = {}
    goals_scanned = 0
    candidates = []
    if WORLD_DIR:
        candidates.append(Path(WORLD_DIR) / "aspirations.jsonl")
    if AGENT_DIR:
        candidates.append(Path(AGENT_DIR) / "aspirations.jsonl")
    for path in candidates:
        if not path.exists():
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    for goal in rec.get("goals", []) or []:
                        if not isinstance(goal, dict):
                            continue
                        gid = goal.get("id")
                        status = goal.get("status")
                        if not gid:
                            continue
                        goals_scanned += 1
                        if status == "completed":
                            ids.add(gid)
                        elif status == "skipped":
                            note = " ".join(
                                str(goal.get(f) or "") for f in
                                ("outcome_note", "completion_note", "skip_reason")
                            ).lower()
                            if "supersed" in note:
                                ids.add(gid)
                        # Carrier projection. Scan FIELD BY FIELD rather than one
                        # serialized blob, and keep only the pq ids plus the
                        # field names that mentioned them — never the text
                        # itself, which would hold the whole queue in memory.
                        #
                        # The field name is the JUDGMENT SIGNAL, and recording it
                        # is why this is not a blob scan. A literal id match
                        # cannot tell "this goal will act on the question" from
                        # "this goal's prose happens to cite the id", and both
                        # occur in live data: g-115-9049 ("Apply: close-pending-
                        # questions") enumerates 8 ids in its description and IS
                        # a carrier, while g-115-3714 cites 2 of the same ids as
                        # measurement evidence and is NOT. No predicate separates
                        # them, so the sweep reports WHERE it matched and a
                        # reader decides — which is the goal's own stated design
                        # ("surface for judgment; do not automate the fix").
                        # LINK_FIELDS below is the strong half of that evidence.
                        by_field = {}
                        for key, value in goal.items():
                            if isinstance(value, str):
                                text = value
                            elif isinstance(value, (list, dict)):
                                try:
                                    text = json.dumps(value, default=str)
                                except (TypeError, ValueError):
                                    continue
                            else:
                                continue
                            if "pq-" not in text:
                                continue
                            for pq_id in PQ_ID_RE.findall(text):
                                by_field.setdefault(pq_id, set()).add(key)
                        if not by_field:
                            continue
                        participants = goal.get("participants") or []
                        has_user_leg = (
                            isinstance(participants, list)
                            and "user" in participants
                        )
                        for pq_id, fields in by_field.items():
                            carriers.setdefault(pq_id, []).append({
                                "id": gid,
                                "status": status,
                                "has_user_leg": has_user_leg,
                                "via": sorted(fields),
                                "link_evidence": bool(fields & LINK_FIELDS),
                            })
        except OSError as e:
            print(
                f"[pending-questions-sweep] could not read {path}: {e}",
                file=sys.stderr,
            )
            continue
    return {
        "completed_goal_ids": ids,
        "carriers": carriers,
        "goals_scanned": goals_scanned,
    }


def _parse_date(s):
    if not s:
        return None
    if isinstance(s, datetime):
        return s
    s = str(s).strip()
    # Strip surrounding quotes that some entries have ('"2026-04-21"')
    s = s.strip('"').strip("'")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _age_days(entry, now):
    for field in ("created", "created_at", "date", "asked_at", "logged_at"):
        d = _parse_date(entry.get(field))
        if d is not None:
            return (now - d).total_seconds() / 86400.0
    return None  # unknown age


def _age_field(entry):
    """Name the FIRST date field _age_days would use, or None (its basis).

    Mirrors _age_days's field order and _parse_date acceptance exactly, so
    the reported basis and the computed age can never disagree.
    """
    for field in ("created", "created_at", "date", "asked_at", "logged_at"):
        if _parse_date(entry.get(field)) is not None:
            return field
    return None


def _is_decision_log(entry):
    """True when the entry is a self.md Decision-Authority decision-log (g-115-1369).

    Decision-logs are FILED at goal completion with the decision already
    executed (default_action prefixed "Already executed:") so the user can
    review and override retroactively (.claude/rules/self.md "Decision
    Authority"). They are MEANT to outlive their source goal — auto-resolving
    them the same iteration the source goal completes silently defeats the
    oversight mechanism.

    Either signal suffices:
      - default_action begins with the "Already executed:" marker (primary;
        matches the pq-ollama-numparallel-2026-06-08 incident exactly)
      - an explicit decision-log type ("*-decision", or one of DECISION_LOG_TYPES)
    """
    da = str(entry.get("default_action") or "").strip().lower()
    if da.startswith(DECISION_LOG_MARKER):
        return True
    qtype = str(entry.get("type") or "").strip().lower()
    if qtype.endswith("-decision") or qtype in DECISION_LOG_TYPES:
        return True
    return False


# ---------------------------------------------------------------------------
# Heuristics — return (verdict, reason, confidence) or None to fall through
# ---------------------------------------------------------------------------

def _h_already_terminal(entry, now, ctx):
    """Heuristic 1: status already terminal AND has resolution → INERT.

    Emits `already_terminal`, NOT the old shared `cleanup_only` (g-115-3753 /
    g-115-5025). This class is NOTHING TO DO and persists by design: an entry
    that is terminal-with-resolution re-classifies here on every sweep forever,
    so its count is a steady state and can never reach zero. Sharing one verdict
    with the actionable heuristic below made the combined count unreadable —
    neither "there is work" nor "there is none" could be told from it, which is
    the silent-failure-discriminator class (a metric whose clean state and dirty
    state look identical). Measured on cc-07 2026-08-10: 38 `cleanup_only` was
    24 actionable + 14 inert, and the flag fired on all 38.
    """
    status = entry.get("status")
    if status in TERMINAL_STATUSES and entry.get("resolution"):
        return ("already_terminal", f"already {status} with non-empty resolution", 1.0)
    return None


def _h_answered_not_cleaned(entry, now, ctx):
    """Heuristic 2: status=answered AND has answer → ACTIONABLE.

    Emits `needs_transition`. This IS a backlog: the user's answer is already
    recorded and only the status flip to `resolved` is outstanding, so the count
    falls to zero once the work is done. Discharged by `--apply-cleanup`, which
    is deliberately NOT folded into `--apply` — see the flag's help text.
    """
    if entry.get("status") == "answered" and entry.get("answer"):
        return ("needs_transition", "answered with non-empty answer; transition to resolved", 0.95)
    return None


def _h_agent_self_answered(entry, now, ctx):
    """Heuristic 3: agent_answered + grace period → likely_resolved."""
    if entry.get("status") != "agent_answered":
        return None
    if not entry.get("agent_self_answer") and not entry.get("answer"):
        return None
    age = _age_days(entry, now)
    if age is None or age < AGENT_ANSWER_GRACE_DAYS:
        return None
    return (
        "likely_resolved",
        f"agent_answered {age:.0f}d ago; no user objection within {AGENT_ANSWER_GRACE_DAYS}d grace",
        0.8,
    )


def _h_source_goal_completed(entry, now, ctx):
    """Heuristic 3.5: source_goal completed/superseded → auto_resolve.

    The pending question's premise has dissolved when its source goal
    has wrapped up. Closes the sentinel-lifecycle gap that left
    pq-g-115-305-roblox-publish lingering 12d after both source goals
    completed (g-115-485 / g-001-226 finding). Inserted after
    `_h_agent_self_answered` per the g-115-486 spec so that an agent's
    own self-answer still wins when both signals are present.
    """
    sg = entry.get("source_goal")
    if not sg:
        return None
    completed_ids = ctx.get("completed_goal_ids") or set()
    if sg not in completed_ids:
        return None
    if entry.get("status") in TERMINAL_STATUSES:
        return None
    # g-115-1369: EXEMPT decision-log pending-questions. A decision-log is the
    # self.md Decision-Authority retroactive-review mechanism — filed AT goal
    # completion, MEANT to outlive the source goal so the user can review the
    # executed decision and override. Auto-resolving it the same iteration the
    # source goal completes means it never reaches the user pending-review
    # queue, silently defeating the oversight. Contrast a BLOCKING pending-
    # question ("should I do X for goal G?"), which correctly becomes moot when
    # G completes — this heuristic conflated the two shapes. Decision-logs fall
    # through to _h_noop_auto_resolve (14d) / _h_pending_old (30d
    # flag_for_review) / explicit user resolution instead.
    if _is_decision_log(entry):
        return None
    return (
        "auto_resolve",
        f"source_goal {sg} completed/superseded; pending-question premise dissolved",
        0.95,
    )


def _h_stale_infra(entry, now, ctx):
    """Heuristic 4: infra-state question + age > 14d → likely_stale."""
    text = " ".join(filter(None, [
        entry.get("question", ""),
        entry.get("default_action", ""),
        entry.get("context", ""),
    ]))
    if not INFRA_PATTERN.search(text):
        return None
    age = _age_days(entry, now)
    if age is None or age < INFRA_STALENESS_DAYS:
        return None
    if entry.get("status") in TERMINAL_STATUSES:
        return None
    return (
        "likely_stale",
        f"infra-state question {age:.0f}d old (PID/port/process state likely changed)",
        0.7,
    )


def _h_ritual_superseded(entry, now, ctx):
    """Heuristic 6: ritual entry whose newer sibling already resolved → likely_stale."""
    qtype = entry.get("type")
    if qtype not in RITUAL_TYPES:
        return None
    if entry.get("status") in TERMINAL_STATUSES:
        return None
    # Look across all entries for a newer same-type resolved sibling
    own_age = _age_days(entry, now)
    if own_age is None:
        return None
    for other in ctx.get("all_entries", []):
        if other is entry:
            continue
        if other.get("type") != qtype:
            continue
        if other.get("status") not in TERMINAL_STATUSES:
            continue
        other_age = _age_days(other, now)
        if other_age is None:
            continue
        if other_age < own_age:
            return (
                "likely_stale",
                f"superseded by newer resolved {qtype} sibling ({other.get('id')})",
                0.85,
            )
    return None


def _h_pending_old(entry, now, ctx):
    """Heuristic 7: pending > 30 days → flag_for_review (catch-all)."""
    if entry.get("status") != "pending":
        return None
    age = _age_days(entry, now)
    if age is None or age < STALENESS_DAYS:
        return None
    return (
        "flag_for_review",
        f"pending for {age:.0f}d (>{STALENESS_DAYS}d threshold); user review desired",
        0.4,
    )


def _h_noop_auto_resolve(entry, now, ctx):
    """Heuristic 8: pending + default_action is no-op + age > 14d → auto_resolve.

    The agent already declared it would do nothing. Time has validated that
    posture (no user override arrived). Safe to mark resolved without LLM
    judgment. This is the ONE heuristic that auto-resolves.
    """
    if entry.get("status") != "pending":
        return None
    da = entry.get("default_action") or ""
    if not DEFAULT_ACTION_NOOP.search(da):
        return None
    age = _age_days(entry, now)
    if age is None or age < NOOP_AUTO_RESOLVE_DAYS:
        return None
    return (
        "auto_resolve",
        f"no-op default_action active for {age:.0f}d without user override",
        0.9,
    )


HEURISTIC_CHAIN = [
    _h_already_terminal,
    _h_answered_not_cleaned,
    _h_agent_self_answered,
    _h_source_goal_completed,  # g-115-486: catches sentinel-lifecycle gap
    _h_stale_infra,
    _h_ritual_superseded,
    _h_noop_auto_resolve,  # before _h_pending_old so noop entries auto-resolve
    _h_pending_old,
]


def _describe_carriers(rows, limit=3):
    """Render carrier rows as `g-115-9049 (via description)`, strongest first.

    The `via` clause is the whole reason the index stores field names: it is what
    lets a reader tell a structural link from a passing prose mention without
    opening the goal. Rows carrying LINK_FIELDS evidence sort first so the
    strongest evidence survives the truncation.
    """
    ordered = sorted(
        rows,
        key=lambda r: (not r.get("link_evidence"), str(r.get("id"))),
    )
    parts = []
    for r in ordered[:limit]:
        via = ", ".join(r.get("via") or []) or "unknown field"
        parts.append(f"{r.get('id')} (via {via})")
    if len(ordered) > limit:
        parts.append(f"+{len(ordered) - limit} more")
    return "; ".join(parts)


def _carrier_verdict(entry, ctx):
    """Forward-direction check: does an OPEN question have a goal that will act?

    Deliberately NOT a member of HEURISTIC_CHAIN (design record: g-115-3714).
    That chain is priority-ordered and first-match-wins (`_evaluate` below), and
    its verdicts all answer "should this question be CLOSED?". Carrier-presence
    answers "will anyone ACT on it?" — an orthogonal axis, so putting it in the
    chain would make the two suppress each other (a stale question would hide
    its own orphanhood, or vice versa). It rides alongside the verdict as its
    own field, which is also what g-115-3714 asked for: "emit uncarried as a
    distinct flag".

    Returns (carrier_verdict, reason) or None when not applicable.

      uncarried           — no goal in either queue mentions this question id.
                            The 2026-07-28 orphan shape: real work, no goal,
                            structurally invisible to the goal selector.
      carrier_terminal    — every referencing goal is terminal. The work ran;
                            the question was never closed. Reported separately
                            because guard-2526 measured that folding this into
                            "uncarried" makes "never filed" and "already
                            finished" indistinguishable.
      carrier_no_user_leg — a live carrier exists but none carries a user leg.
                            Measured 2026-08-24 (foxtrot): user-blocker-
                            escalation-check keys on `user` in participants, not
                            on the carrier link, so such a question is absent
                            from the user digest — present in the queue and
                            still unreachable. Two of four rows had this shape,
                            and a carrier-presence-only check scores both clean.
      carried             — a live carrier WITH a user leg.

    The conjunction is the point (reclaim-routed-work.md rule 7 / guard-1802): a
    predicate narrower than the population's creator reports clean forever.
    """
    if is_closed(entry.get("status")):
        return None
    pq_id = entry.get("id")
    if not pq_id:
        return None
    # Fail-safe: with no goal index there is no evidence of absence, and
    # emitting `uncarried` for every open question would be a fleet-wide false
    # positive built out of a failed read.
    if not ctx.get("goals_scanned"):
        return ("unknown", "goal index empty or unavailable — carrier state not determined")
    refs = (ctx.get("carriers") or {}).get(pq_id) or []
    if not refs:
        return ("uncarried", "no goal in either queue references this question id")
    live = [r for r in refs if r.get("status") not in GOAL_TERMINAL_STATUSES]
    if not live:
        return (
            "carrier_terminal",
            f"all {len(refs)} referencing goal(s) are terminal "
            f"[{_describe_carriers(refs)}]; work finished but the question is "
            f"still open",
        )
    with_user_leg = [r for r in live if r.get("has_user_leg")]
    if not with_user_leg:
        return (
            "carrier_no_user_leg",
            f"live carrier(s) {_describe_carriers(live)} exist but none lists "
            f"`user` in participants, so the question is absent from the user digest",
        )
    return (
        "carried",
        f"live carrier(s) {_describe_carriers(with_user_leg)} with a user leg",
    )


def _evaluate(entry, now, ctx):
    """Run heuristics in priority order. First match wins."""
    for h in HEURISTIC_CHAIN:
        try:
            result = h(entry, now, ctx)
        except Exception as e:  # noqa: BLE001 — fail-open per heuristic
            print(
                f"[pending-questions-sweep] heuristic {h.__name__} failed on "
                f"{entry.get('id')}: {e}",
                file=sys.stderr,
            )
            continue
        if result is not None:
            verdict, reason, confidence = result
            return {
                "id": entry.get("id"),
                "status": entry.get("status"),
                "verdict": verdict,
                "reason": reason,
                "confidence": confidence,
            }
    return {
        "id": entry.get("id"),
        "status": entry.get("status"),
        "verdict": "no_action",
        "reason": "no heuristic matched",
        "confidence": 0.0,
    }


# ---------------------------------------------------------------------------
# Sub-commands
# ---------------------------------------------------------------------------

def _walk_entries(data):
    """Yield (parent_list, index, entry) tuples for every entry across the
    three container shapes _load_questions tolerates. Lets `_apply_auto_resolve`
    mutate entries in place without re-implementing shape detection."""
    if isinstance(data, dict):
        questions = data.get("questions")
        if isinstance(questions, list):
            for i, e in enumerate(questions):
                if isinstance(e, dict):
                    yield questions, i, e
    elif isinstance(data, list):
        for top_idx, item in enumerate(data):
            if isinstance(item, dict):
                if "questions" in item and isinstance(item["questions"], list):
                    for i, e in enumerate(item["questions"]):
                        if isinstance(e, dict):
                            yield item["questions"], i, e
                elif "id" in item:
                    yield data, top_idx, item


def _apply_auto_resolve(path, ids_to_resolve, results_by_id):
    """Mutate pending-questions.yaml in place: mark `verdict=auto_resolve`
    entries as `status=resolved` with timestamp + resolution note. Atomic
    via tempfile + os.replace so a crash mid-write cannot leave a partial
    file. Returns the count of entries actually mutated.

    Pattern mirrors `defer-recheck.sh --apply`, `blocker-recheck.sh --apply`,
    `monitor-stale-check.sh --apply` — single-writer, idempotent, fail-quiet."""
    if not path.exists() or not ids_to_resolve:
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        print(
            f"[pending-questions-sweep] --apply read failed: {e}",
            file=sys.stderr,
        )
        return 0
    if raw is None:
        return 0
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    mutated = 0
    for _parent, _idx, entry in _walk_entries(raw):
        eid = entry.get("id")
        if eid not in ids_to_resolve:
            continue
        if entry.get("status") in TERMINAL_STATUSES:
            continue
        verdict_info = results_by_id.get(eid, {})
        reason = verdict_info.get("reason", "auto_resolve heuristic match")
        entry["status"] = "resolved"
        entry["resolved_at"] = now_iso
        entry["resolution"] = f"auto-resolved by sweep: {reason}"
        mutated += 1
    if mutated == 0:
        return 0
    import os
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            yaml.safe_dump(
                raw, f,
                sort_keys=False, allow_unicode=True, default_flow_style=False,
            )
        os.replace(str(tmp), str(path))
    except OSError as e:
        print(
            f"[pending-questions-sweep] --apply write failed: {e}",
            file=sys.stderr,
        )
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return 0
    return mutated


def _resolve_pq_path(args):
    if args.pq_path:
        return Path(args.pq_path)
    if AGENT_DIR is None:
        print(json.dumps({"error": "MIND_AGENT not resolved", "exit": 2}))
        sys.exit(2)
    return Path(AGENT_DIR) / "session" / "pending-questions.yaml"


def _fleet_roster(backend, problems):
    """EVERY agent name this fleet form can see: the store listing plus the
    local agent dirs, unioned (g-115-4265's roster rule, g-115-12001).

    A glob over local FILES cannot tell an unreadable file from an agent with
    none, and sees nothing for a peer a cold box never materialised (guard-980,
    guard-2549) — which is exactly the class this flag exists to cover. The
    roster is the union of the two surfaces: an agent present in only ONE of
    them is still swept, from the copy it happens to have.
    """
    try:
        root = Path(agents_root())
    except Exception as e:  # noqa: BLE001 — fail-open; a broken root yields no roster
        problems.append(f"agents_root unavailable ({type(e).__name__})")
        return []
    names: set[str] = set()
    try:
        names.update(d.name for d in root.iterdir() if d.is_dir())
    except OSError as e:
        problems.append(f"agents_root unreadable ({type(e).__name__})")
    if backend is not None:
        try:
            # The sanctioned union (g-115-4265): store names are admitted as-is,
            # including a peer dir this box never materialised — filtering them
            # by local presence would recreate the exact narrowing guard-980/
            # guard-2549 name. A store name with no pq file in either copy
            # yields a complete zero row, which is the honest reading.
            names.update(Path(str(n).rstrip("/")).name for n in backend.list_dir(root))
        except Exception as e:  # noqa: BLE001
            problems.append(f"store listing failed ({type(e).__name__})")
    return sorted(names)


def _all_agent_pq_paths(backend=None, problems=None):
    """Every agent's pending-questions.yaml, one row per fleet agent.

    ROUTED THROUGH agents_root(), NOT a depth-1 PROJECT_ROOT scan. This is a
    cross-agent glob consumer, the class that silently scans NOTHING after an
    AGENTS_PARENT_DIR relocation while remaining invisible to every audit grep
    (guard-1318, guard-653, `agent-dir-resolution.md`). The derived audit
    surface is `core/scripts/cross-agent-glob-audit.py`, which finds this site
    by AST.

    g-115-12001: the ROSTER is the fleet (_fleet_roster: store listing plus
    local dirs), and one path is returned per roster member — including agents
    whose file this box has never materialised, because the store of record
    holds it. Path existence is no longer a roster criterion: a file absent
    from BOTH copies yields a complete zero, a store file that exists but will
    not read or parse names the agent INCOMPLETE (the caller's problem), and a
    store-only file is read authoritatively. `problems` (a list, when given)
    collects the listing failures; the legacy no-arg call still returns a
    plain path list (local glob) so an unexpected positional caller cannot
    break.
    """
    if backend is None and problems is None:
        try:
            root = Path(agents_root())
        except Exception:  # noqa: BLE001 — fail-open; a broken root yields no paths
            return []
        try:
            return sorted(root.glob("*/session/pending-questions.yaml"))
        except OSError:
            return []
    if problems is None:
        problems = []
    root = Path(agents_root())
    return [
        root / name / "session" / "pending-questions.yaml"
        for name in _fleet_roster(backend, problems)
    ]


def _sweep_one(path, args, allow_apply=True, preloaded_entries=None):
    """Sweep ONE pending-questions file. Returns the single-agent result dict.

    `allow_apply=False` suppresses the write half only; the read half and every
    count are unchanged, so a non-writable agent still contributes findings.
    `preloaded_entries`, when the caller passed it, is the agent's entries as
    the caller already read them (the fleet form's store-of-record union); the
    local-file read below then happens only in the single-file form.
    """
    if preloaded_entries is not None:
        entries = preloaded_entries
    else:
        entries = _load_questions(path)
    now = datetime.now()
    goal_index = _load_goal_index()
    ctx = {
        "all_entries": entries,
        "completed_goal_ids": goal_index["completed_goal_ids"],
        "carriers": goal_index["carriers"],
        "goals_scanned": goal_index["goals_scanned"],
    }

    results = [_evaluate(e, now, ctx) for e in entries]

    # Carrier axis, attached alongside each verdict rather than folded into it.
    # Closed questions get no carrier field at all — absence means "not
    # applicable", which is why the counts below are taken over the open set.
    for entry, result in zip(entries, results):
        try:
            carrier = _carrier_verdict(entry, ctx)
        except Exception as e:  # noqa: BLE001 — fail-open, matching _evaluate
            print(
                f"[pending-questions-sweep] carrier check failed on "
                f"{entry.get('id')}: {e}",
                file=sys.stderr,
            )
            continue
        if carrier is not None:
            result["carrier"] = carrier[0]
            result["carrier_reason"] = carrier[1]

    counts = {
        "total": len(results),
        "auto_resolve": 0,
        "already_terminal": 0,
        "needs_transition": 0,
        "likely_resolved": 0,
        "likely_stale": 0,
        "flag_for_review": 0,
        "no_action": 0,
    }
    for r in results:
        v = r["verdict"]
        if v in counts:
            counts[v] += 1

    # BACK-COMPAT, deliberately derived rather than emitted by a heuristic:
    # `cleanup_only` no longer exists as a verdict, but it stays in `counts` as
    # the sum of the two halves it used to conflate, so an older consumer reading
    # counts["cleanup_only"] keeps seeing the same number instead of a KeyError.
    # It is NOT what any flag or applier keys on any more — that is the whole
    # point of the split (g-115-3753 / g-115-5025).
    counts["cleanup_only"] = counts["already_terminal"] + counts["needs_transition"]

    # Carrier counts are a SEPARATE block, not merged into `counts`: they are
    # taken over the OPEN subset while every count above is over all entries,
    # and summing across two different denominators is how a tally starts lying.
    # `open_total` and `goals_scanned` ride along as the unfiltered populations
    # so a reader can never take `uncarried: 0` as clean without seeing whether
    # anything was examined at all (guard-2298 / guard-2448).
    carrier_counts = {
        "open_total": 0,
        "carried": 0,
        "carrier_no_user_leg": 0,
        "carrier_terminal": 0,
        "uncarried": 0,
        "unknown": 0,
        "goals_scanned": ctx["goals_scanned"],
    }
    for r in results:
        c = r.get("carrier")
        if c is None:
            continue
        carrier_counts["open_total"] += 1
        if c in carrier_counts:
            carrier_counts[c] += 1

    flags = []
    if counts["auto_resolve"]:
        flags.append("auto_resolvable")
    # Fires on the ACTIONABLE half ONLY. Keyed on the combined count it fired
    # forever: `already_terminal` never reaches zero by design, so the flag was
    # on permanently and carried no information. Measured on cc-07 2026-08-10 —
    # 14 of the 38 were inert, so the flag would still have been on after every
    # piece of real work was finished.
    if counts["needs_transition"]:
        flags.append("cleanup_available")
    if counts["likely_resolved"] or counts["likely_stale"]:
        flags.append("candidates_for_resolution")
    if counts["flag_for_review"]:
        flags.append("stale_entries_need_review")
    # Surfaced for JUDGMENT, never auto-filed. About 11 of the 24 questions in
    # the originating audit correctly need no carrier (pure decisions awaiting a
    # human), so auto-filing carriers would manufacture queue noise at roughly a
    # 2:1 wrong-to-right ratio. The sweep reports; a reader decides.
    if carrier_counts["uncarried"]:
        flags.append("uncarried_questions")
    if carrier_counts["carrier_no_user_leg"]:
        flags.append("carrier_missing_user_leg")
    if carrier_counts["carrier_terminal"]:
        flags.append("carrier_terminal_only")
    if carrier_counts["unknown"]:
        flags.append("carrier_index_unavailable")

    summary = (
        f"sweep: {counts['auto_resolve']} auto, "
        f"{counts['needs_transition']} needs-transition, "
        f"{counts['already_terminal']} already-terminal (inert), "
        f"{counts['likely_resolved'] + counts['likely_stale']} likely, "
        f"{counts['flag_for_review']} review, {counts['no_action']} no-action "
        f"out of {counts['total']} total"
    )
    summary = (
        f"{summary}; carrier: {carrier_counts['uncarried']} uncarried, "
        f"{carrier_counts['carrier_no_user_leg']} no-user-leg, "
        f"{carrier_counts['carrier_terminal']} terminal-only, "
        f"{carrier_counts['carried']} carried "
        f"of {carrier_counts['open_total']} open "
        f"({carrier_counts['goals_scanned']} goals scanned)"
    )

    applied = 0
    apply_ids = set()
    if allow_apply and getattr(args, "apply", False):
        apply_ids |= {
            r.get("id") for r in results
            if r.get("verdict") == "auto_resolve" and r.get("id")
        }
    if allow_apply and getattr(args, "apply_cleanup", False):
        apply_ids |= {
            r.get("id") for r in results
            if r.get("verdict") == "needs_transition" and r.get("id")
        }
    if apply_ids:
        results_by_id = {r.get("id"): r for r in results if r.get("id")}
        applied = _apply_auto_resolve(path, apply_ids, results_by_id)
        if applied:
            summary = f"{summary}; applied={applied}"

    return {
        "subcommand": "sweep",
        "summary": summary,
        "flags": flags,
        "counts": counts,
        "carrier_counts": carrier_counts,
        "entries": results,
        "applied": applied,
        "thresholds": {
            "staleness_days": STALENESS_DAYS,
            "infra_staleness_days": INFRA_STALENESS_DAYS,
            "agent_answer_grace_days": AGENT_ANSWER_GRACE_DAYS,
            "noop_auto_resolve_days": NOOP_AUTO_RESOLVE_DAYS,
        },
    }


def cmd_sweep(args):
    """Sweep the bound agent's file, or — with --all-agents — every agent's.

    WHY THE FLEET FORM EXISTS (g-115-9715). The sweep read ONE file, and precheck
    lane 0.5b.5 invoked it with no --pq-path, so on any box it covered 1/N of the
    fleet corpus while reporting a clean-looking zero. The tell was that its
    reported total tracked the bound agent's own record count EXACTLY on every
    box (bravo 47/47, alpha 60/60, echo 29/29, foxtrot 29/29, zeta 29/29) — a
    correct tool on the wrong population, failing in ONE direction only: always
    under-reporting work.

    WHY --apply IS CONFINED TO THE BOUND AGENT. Writing another agent's dir is
    not merely discouraged, it is mechanically refused: the backend raises
    NoClaimError ("this box does not hold the live runner claim for agent dir X.
    The write did NOT land, and NO retry or refresh can EVER succeed from
    here ... STRUCTURAL, not a race"). So the fleet form READS everywhere and
    WRITES only where it legitimately can, and marks each row `writable` so a
    reader can tell a finding it may act on from one it must relay. Discovering
    that fence at write time instead would leave a half-applied sweep behind
    (guard-3050: a fix applied to your own copy of a per-agent store reaches no
    other agent — the propagation half needs the relay the error itself names).
    """
    if not getattr(args, "all_agents", False):
        return _sweep_one(_resolve_pq_path(args), args)

    bound = None
    if AGENT_DIR is not None:
        try:
            bound = (Path(AGENT_DIR) / "session" / "pending-questions.yaml").resolve()
        except OSError:
            bound = None

    # g-115-12001: the fleet form reads every peer from the STORE OF RECORD
    # (this box's tree is a read-through cache; a peer file this box never
    # refreshed is served as current, and the whole classification is computed
    # from that snapshot — measured on cc-04: the bound mirror held 60 of 99 of
    # the bound agent's own rows, and every flagged row read resolved in the
    # authoritative copy). Roster = store listing plus local dirs; per agent,
    # the store copy wins and the local mirror sits beneath it. A copy that
    # could not be read names the agent INCOMPLETE, never empty-as-clean.
    problems: list[str] = []
    backend, backend_problems = _get_store_backend(problems)
    problems.extend(backend_problems)
    paths = _all_agent_pq_paths(backend, problems)
    per_agent = []
    counts = {}
    carrier_counts = {}
    flags = set()
    applied = 0
    bound_total = 0

    for path in paths:
        agent_name = path.parent.parent.name
        agent_problems: list[str] = []
        try:
            entries = _load_questions_unioned(path, backend, agent_problems, agent_name)
        except Exception as e:  # noqa: BLE001 — fail-open, named, never a silent zero
            entries = []
            agent_problems.append(f"union read failed ({type(e).__name__})")
        problems.extend(agent_problems)
        try:
            writable = bound is not None and path.resolve() == bound
        except OSError:
            writable = False
        # The READ is the store-of-record union (above). The --apply WRITE
        # still targets the LOCAL file: _apply_auto_resolve re-reads `path`
        # itself, so a store-only row has no local file to mutate from here
        # (it stays a finding to relay), while a local-only row that earned an
        # auto_resolve verdict is still written. No double-write: the writer
        # never sees the union.
        one = _sweep_one(
            path,
            args,
            allow_apply=writable,
            preloaded_entries=entries,
        )
        row = {
            "agent": agent_name,
            "path": str(path),
            "writable": writable,
            "summary": one["summary"],
            "flags": one["flags"],
            "counts": one["counts"],
            "carrier_counts": one["carrier_counts"],
            "applied": one["applied"],
            "entries": one["entries"],
        }
        if agent_problems:
            # A copy that could not be read names the agent INCOMPLETE — a
            # fleet row computed without the authoritative copy must say so,
            # never read as a clean zero (pin 2).
            row["problems"] = agent_problems
            row["incomplete"] = True
        per_agent.append(row)
        for k, v in one["counts"].items():
            counts[k] = counts.get(k, 0) + v
        for k, v in one["carrier_counts"].items():
            carrier_counts[k] = carrier_counts.get(k, 0) + v
        flags.update(one["flags"])
        applied += one["applied"]
        if writable:
            bound_total += one["counts"].get("total", 0)

    # POSITIVE CONTROL, emitted rather than left to the reader (guard-2298): the
    # defect's signature was fleet_total == bound_agent_total, so the two numbers
    # ride together and a regression to one-file coverage is visible in the
    # summary itself instead of needing a separate census to detect.
    counts.setdefault("total", 0)
    incomplete_agents = [a["agent"] for a in per_agent if a.get("incomplete")]
    if incomplete_agents:
        # A fleet row computed without its authoritative copy must flag itself:
        # otherwise "0 findings" is indistinguishable from "could not read" —
        # the exact confidence the defect manufactured (pin 2).
        flags.add("store_incomplete")
    fleet_control = {
        "agents_swept": len(per_agent),
        "agent_names": [a["agent"] for a in per_agent],
        "fleet_total": counts["total"],
        "bound_agent_total": bound_total,
        "covers_more_than_bound_agent": counts["total"] > bound_total,
        "writable_agents": [a["agent"] for a in per_agent if a["writable"]],
        "incomplete_agents": incomplete_agents,
    }
    if not per_agent:
        flags.add("no_agent_files_found")

    summary = (
        f"fleet sweep: {len(per_agent)} agent file(s) "
        f"({', '.join(fleet_control['agent_names']) or 'none'}); "
        f"{counts['total']} entries fleet-wide vs {bound_total} for the bound agent; "
        f"{counts.get('auto_resolve', 0)} auto, "
        f"{counts.get('needs_transition', 0)} needs-transition, "
        f"{counts.get('likely_resolved', 0) + counts.get('likely_stale', 0)} likely, "
        f"{counts.get('flag_for_review', 0)} review; applied={applied} "
        f"(writes confined to {', '.join(fleet_control['writable_agents']) or 'no agent — none writable from this box'})"
    )

    return {
        "subcommand": "sweep",
        "scope": "all-agents",
        "summary": summary,
        "flags": sorted(flags),
        "counts": counts,
        "carrier_counts": carrier_counts,
        "fleet_control": fleet_control,
        "per_agent": per_agent,
        "problems": problems,
        "applied": applied,
        "thresholds": {
            "staleness_days": STALENESS_DAYS,
            "infra_staleness_days": INFRA_STALENESS_DAYS,
            "agent_answer_grace_days": AGENT_ANSWER_GRACE_DAYS,
            "noop_auto_resolve_days": NOOP_AUTO_RESOLVE_DAYS,
        },
    }


def cmd_stats(args):
    if getattr(args, "all_agents", False):
        # g-115-12001: same store-of-record read as the fleet sweep — stats is
        # the per-agent census precheck reads, so a stale mirror here would
        # re-manufacture the exact defect the sweep no longer has.
        problems: list[str] = []
        backend, backend_problems = _get_store_backend(problems)
        problems.extend(backend_problems)
        paths = _all_agent_pq_paths(backend, problems)
        per_agent = []
        by_status = {}
        by_type = {}
        total = 0
        incomplete_agents = []
        for path in paths:
            agent_name = path.parent.parent.name
            agent_problems: list[str] = []
            entries = _load_questions_unioned(path, backend, agent_problems, agent_name)
            problems.extend(agent_problems)
            total += len(entries)
            statuses = {}
            for e in entries:
                s = e.get("status", "unknown")
                statuses[s] = statuses.get(s, 0) + 1
                by_status[s] = by_status.get(s, 0) + 1
                t = e.get("type", "general")
                by_type[t] = by_type.get(t, 0) + 1
            row = {
                "agent": agent_name,
                "path": str(path),
                "total": len(entries),
                "by_status": statuses,
            }
            if agent_problems:
                row["problems"] = agent_problems
                row["incomplete"] = True
                incomplete_agents.append(agent_name)
            per_agent.append(row)
        flags = []
        if incomplete_agents:
            flags.append("store_incomplete")
        return {
            "subcommand": "stats",
            "scope": "all-agents",
            "summary": (
                f"{total} entries across {len(per_agent)} agent file(s); "
                f"statuses={by_status}"
            ),
            "flags": sorted(flags),
            "counts": {"total": total},
            "by_status": by_status,
            "by_type": by_type,
            "per_agent": per_agent,
            "problems": problems,
            "incomplete_agents": incomplete_agents,
        }
    path = _resolve_pq_path(args)
    entries = _load_questions(path)
    by_status = {}
    by_type = {}
    for e in entries:
        s = e.get("status", "unknown")
        by_status[s] = by_status.get(s, 0) + 1
        t = e.get("type", "general")
        by_type[t] = by_type.get(t, 0) + 1
    return {
        "subcommand": "stats",
        "summary": f"{len(entries)} entries; statuses={by_status}",
        "flags": [],
        "counts": {"total": len(entries)},
        "by_status": by_status,
        "by_type": by_type,
    }


def cmd_stale(args):
    """Read-only: OPEN (status=pending) questions older than --max-age-days.

    Built for the aspirations-all-blocked Step B2.5 S1 signal (g-115-11656),
    which aged entries by `asked_at` alone — a field most entries do not carry
    (ZDS measurement: 1 of 26 live questions). Aging here goes through
    `_age_days`, the SAME fallback chain the sweep's own heuristics use
    (created, created_at, date, asked_at, logged_at), so the two can never
    drift apart: S1 counts exactly what the sweep already considers stale-age.

    READ-ONLY: no --apply flag reaches here, and the function never writes.
    Exit contract follows the script: 0 = nothing stale, 1 = stale found
    (the LLM should act), 2 = input error. `--pq-path` names ONE file;
    --all-agents is refused for this subcommand, because S1 acts on the
    BOUND agent's file and a mixed population would count other agents'
    questions as this agent's signals.
    """
    if getattr(args, "all_agents", False):
        print(json.dumps({
            "error": "stale does not support --all-agents",
            "detail": (
                "The S1 signal acts on the bound agent's "
                "pending-questions.yaml only; pass --pq-path to name a file."
            ),
            "exit": 2,
        }))
        sys.exit(2)
    path = _resolve_pq_path(args)
    entries = _load_questions(path)
    now = datetime.now()
    max_days = getattr(args, "max_age_days", None) or 1.0
    stale = []
    for e in entries:
        if _pq_normalize(e.get("status")) != "pending":
            continue  # S1 is about UNANSWERED questions; settled/transition ones
        age = _age_days(e, now)
        if age is None:
            continue  # no parseable date field — unknown age, not stale
        if age > max_days:
            stale.append({
                "id": e.get("id"),
                "question": (e.get("question") or "")[:60],
                "age_days": round(age, 3),
                "age_field": _age_field(e),
            })
    stale.sort(key=lambda s: s["age_days"], reverse=True)
    return {
        "subcommand": "stale",
        "summary": (
            f"{len(stale)} open question(s) older than {max_days:g}d "
            f"out of {len(entries)} total"
        ),
        "flags": ["stale_pending_questions"] if stale else [],
        "counts": {"total": len(entries), "stale": len(stale)},
        "max_age_days": max_days,
        "entries": stale,
    }


DISPATCH = {
    "sweep": cmd_sweep,
    "stats": cmd_stats,
    "stale": cmd_stale,
}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Pending-questions self-resolution sweep",
        prog="pending-questions-sweep",
    )
    parser.add_argument(
        "subcommand",
        choices=list(DISPATCH.keys()),
        help="sweep | stats | stale",
    )
    parser.add_argument(
        "--pq-path",
        default=None,
        help="Override default <agent>/session/pending-questions.yaml path",
    )
    parser.add_argument(
        "--all-agents",
        action="store_true",
        help=(
            "Sweep EVERY agent's pending-questions.yaml in one invocation, "
            "discovered through the agent-dir helper. Reads all of them; "
            "--apply/--apply-cleanup still write ONLY the bound agent's file, "
            "because the backend mechanically refuses a write to another "
            "agent's dir (NoClaimError). Each per_agent row carries `writable` "
            "so a reader can tell an actionable finding from one that must be "
            "relayed. Mutually exclusive with --pq-path."
        ),
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            "sweep only: mutate pending-questions.yaml in place — mark "
            "verdict=auto_resolve entries as status=resolved with timestamp."
        ),
    )
    parser.add_argument(
        "--max-age-days",
        type=float,
        default=1.0,  # 24 hours, the S1 signal threshold
        help=(
            "stale only: report OPEN (status=pending) questions whose age "
            "exceeds this many days (default 1.0 = 24h). Age is computed by "
            "_age_days, the SAME fallback chain the sweep itself uses "
            "(created, created_at, date, asked_at, logged_at) — NOT asked_at "
            "alone, a field most entries do not carry (g-115-11656)."
        ),
    )
    parser.add_argument(
        "--apply-cleanup",
        action="store_true",
        help=(
            "sweep only: ALSO discharge verdict=needs_transition entries "
            "(status=answered with a non-empty answer) by flipping them to "
            "status=resolved. Deliberately SEPARATE from --apply rather than "
            "folded into it: --apply runs unattended from precheck, and these "
            "entries carry a real user answer, so bulk-closing them without an "
            "explicit opt-in is a large unattended state change. The entry's "
            "`answer` field is never touched — the writer sets status, "
            "resolved_at and resolution only. verdict=already_terminal is "
            "NEVER applied by either flag: it is inert by construction."
        ),
    )
    args = parser.parse_args(argv)

    # REFUSED rather than silently resolved either way: --pq-path names ONE file
    # and --all-agents names every file, so any precedence we picked would be a
    # silent narrowing or a silent widening. Silent narrowing is the exact defect
    # this flag was added to fix (g-115-9715), so it must not be reintroduced at
    # the CLI. Exit 2 = input error, per this script's documented contract.
    if getattr(args, "all_agents", False) and args.pq_path:
        print(json.dumps({
            "error": "--all-agents and --pq-path are mutually exclusive",
            "detail": (
                "--pq-path names one file; --all-agents names every agent's. "
                "Pass one or the other."
            ),
            "exit": 2,
        }))
        sys.exit(2)

    try:
        result = DISPATCH[args.subcommand](args)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 — fail-open to keep consolidation moving
        print(
            f"[pending-questions-sweep] FATAL fail-open: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        result = {
            "subcommand": args.subcommand,
            "summary": f"failed-open: {type(e).__name__}",
            "flags": [],
            "counts": {"total": 0},
            "error": str(e),
        }

    try:
        log_script_decision("pending-questions-sweep", {
            "subcommand": result.get("subcommand"),
            "flags": result.get("flags", []),
            "total": result.get("counts", {}).get("total", 0),
        })
    except Exception:  # noqa: BLE001 — logging failure must never block the sweep
        pass

    print(json.dumps(result, ensure_ascii=False, default=str))
    sys.exit(1 if result.get("flags") else 0)


if __name__ == "__main__":
    main()
