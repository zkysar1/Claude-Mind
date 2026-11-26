#!/usr/bin/env python3
"""Credential Defer Recheck — re-probe human_blocked: defers naming env-read probes.

For each goal with defer_reason starting "human_blocked:" that names an
env-read/credential probe (e.g., "human_blocked: credential SERVICE_API_KEY
missing"), re-runs `env-read.sh has <KEY>`. When the value is now present,
clears defer_reason and returns the goal to pending.

CONSTRAINT: only auto-clears defers where:
  (a) an env-var key can be extracted from the defer text, AND
  (b) env-read.sh has <KEY> exits 0 (key now present).

Defers with no extractable key (genuinely human-only: user approve-click,
legal counsel, GUI, hardware) are NEVER auto-cleared. This ensures the sweep
only touches agent-re-provisionable blocks, as required by g-115-1709 /
probe-before-defer.md / capability-before-user.md.

Part of the Phase 0.5b re-probe family (mirrors defer-recheck.py pattern):
  Phase 0.5b.3: precondition_unmet: (precondition-defer-recheck.sh)
  Phase 0.5b.4: blocked_on_dependency: (defer-recheck.sh)
  Phase 0.5b.9: human_blocked: env-read-provisionable (this script)

Called by aspirations-precheck Phase 0.5b.9 (Credential Defer Auto-Clear).
Dry-run by default; --apply actually clears defer_reason.

SECOND POPULATION (g-115-3172): a goal whose blocker_ref is type
credentials-required and PAST expires_at. The expiry used to be the whole
verdict (a clock, not a measurement, guard-2620); it now triggers a live
re-probe of the env key the ref names (in its why or external_id, or in the
goal's defer_reason):
  present  -> goal restored blocked->pending (when it has no blocked_by),
              blocker_ref cleared, correction posted to the board with the
              probe evidence
  absent   -> blocker_ref re-stamped: fresh created_at/expires_at, the first
              assertion kept in first_created_at, the evidence appended to
              why. A ref's age then means last-verified, not first-asserted.
  no key named, key not in the env registry, probe fault, or a write refused
           -> nothing changes: today's clock behaviour stands, and the goal is
              never left half-written (status is written before the ref).
Only credentials-required is touched; the clock-shaped types (user_action,
partner-response, security-trust, physical-hardware, ...) keep their expiry
semantics unchanged.

Exit: always 0 (reporting tool, never blocks the loop on error).

JSON output:
  {
    "scanned": N,
    "eligible": N,          # human_blocked: with age >= max_age_hours
    "skipped_no_key": N,    # human-only (no extractable env key)
    "skipped_probe_fail": N, # key extracted but env-read still absent
    "cleared": N,           # cleared on --apply
    "would_clear": [...],   # dry-run list of goal_ids
    "details": [...],
    "blockers_expired": N,       # second population (see above)
    "blockers_cleared": N,       # ref cleared + goal restored, on --apply
    "blockers_restamped": N,     # still denied: ref re-stamped, on --apply
    "blockers_unprobeable": N,   # no probeable key: clock behaviour stands
    "blockers_probe_error": N,   # probe fault: clock behaviour stands
    "blockers_write_failed": N,  # a write was refused: reported, never raised
    "blockers_board_failed": N,  # cleared, but the board correction failed
    "would_clear_blockers": [...], "would_restamp_blockers": [...],
    "blocker_details": [...]
  }
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402  (shared tzinfo-stripping naive-ISO parse, )
# Shared scope vocabulary (). Imported, never re-derived: the four
# reclaim lanes and the coverage reporter all draw from this one table, and a
# local copy here would drift from them silently.
from gates.defer_scope import (  # noqa: E402
    SENTINEL as _DEFER_SCOPE_SENTINEL,
    classify as _defer_scope_classify,
)

import _rt
from _paths import WORLD_DIR
from _fileops import locked_append_jsonl

# ---------------------------------------------------------------------------
# Env-key extraction — conservative patterns
# ---------------------------------------------------------------------------
# Order matters: more specific patterns are tried first. The fallback bare-key
# pattern only fires when at least one "env/credential" indicator word appears
# in the defer text, so purely human-only defers ("user approve-click",
# "legal counsel sign-off") that contain no such indicator never match.

_INDICATOR_RE = re.compile(
    r'\b(?:credential|env[-_\s]?read|env[-_\s]?var|env[-_\s]?key)\b',
    re.IGNORECASE,
)

# Env-var name: uppercase, may include digits and underscores, at least one
# underscore (distinguishes from English words like "NOT", "THE"), min 4 chars.
_KEY_NAME_RE = re.compile(r'\b([A-Z][A-Z0-9]*_[A-Z0-9][A-Z0-9_]{2,})\b')

# Ordered extraction patterns (most explicit first).
_EXTRACT_PATTERNS = [
    # "env-read.sh has SERVICE_API_KEY" or "env-read has SERVICE_API_KEY"
    re.compile(r'env-?read(?:\.sh)?\s+has\s+([A-Z][A-Z0-9]*_[A-Z0-9][A-Z0-9_]{2,})',
               re.IGNORECASE),
    # "credential SERVICE_API_KEY"
    re.compile(r'\bcredential\s+([A-Z][A-Z0-9]*_[A-Z0-9][A-Z0-9_]{2,})'),
    # "env var/key SERVICE_API_KEY"
    re.compile(r'\benv[-_\s]?(?:var|key)\s+([A-Z][A-Z0-9]*_[A-Z0-9][A-Z0-9_]{2,})'),
]


def _extract_env_key(defer_reason: str) -> str | None:
    """Return the first env-var key embedded in a human_blocked: defer text.

    Returns None when:
      - No env/credential indicator word found (human-only defer → never clear).
      - An indicator is found but no well-formed KEY can be extracted.

    The extracted key must be ALL_CAPS_WITH_UNDERSCORE (min 4 chars, at least
    one underscore) so English words like "NOT" or "THE" never match.
    """
    # Strip the structured prefix before scanning.
    text = re.sub(r'^human_blocked:\s*', '', defer_reason, flags=re.IGNORECASE)

    # Try explicit extraction patterns first (most specific → least).
    for pat in _EXTRACT_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(1)

    # Fallback: any uppercase-with-underscore word — but ONLY when the defer
    # text contains an env/credential indicator. Pure human-only defers
    # ("user approve-click the deployment") never contain an indicator and
    # never reach this branch.
    if _INDICATOR_RE.search(text):
        m = _KEY_NAME_RE.search(text)
        if m:
            return m.group(1)

    return None


# ---------------------------------------------------------------------------
# Probe — env-read.sh has <KEY>
# ---------------------------------------------------------------------------

def _probe_env_key(key: str) -> bool:
    """Return True iff env-read.sh reports the key as present (exit 0)."""
    env_read = SCRIPT_DIR / "env-read.sh"
    from _runtime_bash import bash_cmd  # guard-580 + guard-581
    result = subprocess.run(
        bash_cmd(env_read, "has", key),
        capture_output=True,
        timeout=10,
    )
    return result.returncode == 0


# ---------------------------------------------------------------------------
# Goal reading + defer clearing — mirrors defer-recheck.py exactly
# ---------------------------------------------------------------------------

def _read_goals(source: str) -> list[dict]:
    """Read world or agent goals via daemon (_rt). Fatal on RtError."""
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        print(f"[credential-defer-recheck] {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)
    data = _rt.tolerant_decode_aggregate(f"[credential-defer-recheck] {source}", out)
    if data is None:
        return []
    goals = []
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            goals.append(g)
    return goals


def _age_hours(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        t = parse_naive_iso(ts)
        return (dt.datetime.now() - t).total_seconds() / 3600
    except Exception:
        return None


def _clear_defer(source: str, goal_id: str) -> bool:
    """Clear defer_reason via aspirations.py update-goal.

    Calls aspirations.py directly (not via bash) — same rationale as
    blocker-recheck.py / defer-recheck.py: shell wrappers are unreliable
    from Python on Windows (bash may resolve to WSL).
    """
    result = subprocess.run(
        [sys.executable,
         str(SCRIPT_DIR / "aspirations.py"),
         "--source", source,
         "update-goal",
         goal_id, "defer_reason", "null"],
        capture_output=True,
    )
    return result.returncode == 0


# ---------------------------------------------------------------------------
# Expired credentials-required blocker_ref — re-probe instead of lapsing
# ()
# ---------------------------------------------------------------------------
# A credentials-required blocker_ref asserts a probe result ("every credential
# source I could resolve was denied"). Its expires_at was the only thing that
# ever reopened that claim, and every reader of an expired ref takes the lapse
# itself as the verdict: a clock, not a measurement (guard-2620). This section
# makes the expiry one more probe. The only runner is the env-key presence
# probe the defer lane already uses, so a ref that names no probeable key keeps
# today's clock behaviour, and the clock-shaped types are not touched at all.

BLOCKER_TYPE = "credentials-required"
BOARD_TAG = "credential-blocker-reprobe"
_BLOCKER_LIVE_STATUSES = ("blocked", "pending", "in-progress")
_REVERIFIED_NOTE_RE = re.compile(r"\s*\[re-verified [^\]]*\]\s*$")


def _expired_credential_ref(goal: dict, now: dt.datetime) -> dict | None:
    """Return the goal's credentials-required blocker_ref iff it is past expires_at.

    None for everything else, each on purpose: a goal whose status is not
    blocked, pending or in-progress; no ref, or a bare-string ref (a separate
    reader-supported shape, g-115-3313); any other type (the clock-shaped types
    keep their expiry semantics); and an absent or unparseable expires_at (there
    is no expiry claim to re-probe).
    """
    if goal.get("status") not in _BLOCKER_LIVE_STATUSES:
        return None
    ref = goal.get("blocker_ref")
    if not isinstance(ref, dict) or ref.get("type") != BLOCKER_TYPE:
        return None
    expires = parse_naive_iso(ref.get("expires_at"))
    return ref if expires is not None and expires < now else None


def _probe_env_key_state(key: str) -> tuple[str, str]:
    """Env-read presence probe with four answers: (state, detail). Never raises.

    The defer lane's _probe_env_key folds every non-zero exit into "absent".
    That is the safe direction for CLEARING a defer and the unsafe one here: a
    probe that reads an instrument fault as "still denied" would re-stamp the
    blocker and extend a block on no evidence (rb-6226). So "absent" needs
    three readings from the one parser. has ended rc 1 on a final "false" line,
    so a dead interpreter cannot read as absent. status shows some key present,
    so a wrong path or an empty read cannot read as absent. And the key is in
    the status registry, so a token that was never a credential (a status
    constant in free text) cannot read as absent. Answers: present, absent,
    unregistered (absence proves nothing), error (the instrument faulted).
    """
    try:
        from _runtime_bash import bash_cmd  # guard-580 + guard-581
        env_read = SCRIPT_DIR / "env-read.sh"
        run = dict(capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=10)
        has = subprocess.run(bash_cmd(env_read, "has", key), **run)
        lines = (has.stdout or "").strip().splitlines()
        last = lines[-1].strip() if lines else ""
        if has.returncode == 0 and last == "true":
            return "present", "env-read has returned true"
        if not (has.returncode == 1 and last == "false"):
            return "error", f"env-read has gave rc={has.returncode} and no true/false verdict"
        status = subprocess.run(bash_cmd(env_read, "status"), **run)
        rows = json.loads(status.stdout) if status.returncode == 0 else None
        rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
        if not any(r.get("present") is True for r in rows):
            return "error", "env-read status control read no present key (env file unread?)"
        if not any(r.get("key") == key for r in rows):
            return "unregistered", "key is not in the env registry, so its absence proves nothing"
        return "absent", ("env-read has returned false for a registered key; "
                          "the status control read a present key")
    except Exception as e:  # timeout, spawn failure, unparseable status
        return "error", f"env-read probe raised {type(e).__name__}"


def _reprobe_credential_ref(goal: dict, ref: dict) -> dict:
    """Re-probe the env key an expired credentials-required ref names.

    The key is read only from the ref's own text and the goal's defer_reason,
    never the goal's title or description: those mention many keys, and probing
    the wrong one would clear a real block. Outcomes: cleared (key present),
    still_blocked (absent, controls verified), unprobeable (no probeable key
    named) and error (the probe faulted).
    """
    text = " ".join(str(v) for v in (ref.get("why"), ref.get("external_id"),
                                     goal.get("defer_reason")) if v)
    key = _extract_env_key(text)
    if key is None:
        return {"outcome": "unprobeable", "key": None,
                "detail": "no env-var key named in the ref's why/external_id or the defer_reason"}
    state, detail = _probe_env_key_state(key)
    outcome = {"present": "cleared", "absent": "still_blocked",
               "unregistered": "unprobeable"}.get(state, "error")
    return {"outcome": outcome, "key": key, "detail": detail}


def _restamp_ref(source: str, goal: dict, ref: dict, key: str, detail: str,
                 now_iso: str) -> tuple[bool, str]:
    """Re-stamp a still-denied ref: fresh created_at/expires_at, evidence kept.

    created_at and expires_at are DROPPED from the payload so the daemon's
    blocker_ref validator stamps them from its own TTL table (gates/blocker_ref.py;
    a copy here would drift). The first assertion survives in first_created_at,
    and the probe evidence rides in why as ONE trailing note, replaced rather
    than stacked on each re-stamp: the validator drops a structured
    credential_source_enumeration by design, so why plus the metrics record are
    where the evidence can live.
    """
    new_ref = {k: v for k, v in ref.items() if k not in ("created_at", "expires_at")}
    first = ref.get("first_created_at") or ref.get("created_at")
    if first:
        new_ref["first_created_at"] = first
    base = _REVERIFIED_NOTE_RE.sub("", str(ref.get("why") or ""))
    new_ref["why"] = f"{base} [re-verified {now_iso}: still denied; {key}: {detail}]".strip()
    try:
        _rt.aspirations_update_goal(goal["id"], "blocker_ref", new_ref, source)
    except Exception as e:  # RtError carries the daemon's body
        return False, str(getattr(e, "body", None) or e)[:200]
    return True, "blocker_ref re-stamped"


def _clear_blocker(source: str, goal: dict) -> tuple[bool, str]:
    """Restore the goal, then drop its blocker_ref: status FIRST, ref second.

    The reverse order can strand a goal blocked with no ref and no blocked_by,
    which nothing re-examines. This order leaves at worst a pending goal still
    carrying its expired ref, which the next sweep finds and clears again.
    blocked_since is left alone: it is the stall clock, set once on purpose
    (stalled-goal-ratchet.py), and the dependent-unblock restore leaves it too.
    """
    steps: list[str] = []
    try:
        if goal.get("status") == "blocked" and not goal.get("blocked_by"):
            _rt.aspirations_update_goal(goal["id"], "status", "pending", source)
            steps.append("status->pending")
        _rt.aspirations_update_goal(goal["id"], "blocker_ref", None, source)
        steps.append("blocker_ref->null")
    except Exception as e:  # RtError carries the daemon's body
        why = str(getattr(e, "body", None) or e)
        return False, f"{', '.join(steps) or 'nothing written'}; refused: {why}"[:300]
    return True, ", ".join(steps)


def _correction_body(goal: dict, ref: dict, key: str, detail: str, now_iso: str) -> str:
    asserted = ref.get("first_created_at") or ref.get("created_at") or "an unrecorded time"
    return (
        f"Credential blocker cleared on {goal['id']}: {key} is present now.\n\n"
        f"Its credentials-required blocker_ref (first asserted {asserted}, expired "
        f"{ref.get('expires_at')}) said every credential source was denied. A live "
        f"re-probe at {now_iso} read: {detail}. The goal is back to pending and "
        f"agent-executable. This re-tests presence only, not that the value "
        f"authenticates: if its first use is refused, file a fresh blocker that "
        f"carries that denial as its evidence."
    )


def _post_board(body: str, tags: str) -> tuple[bool, str]:
    """Post a status message to the coordination board. Never raises."""
    try:
        from _runtime_bash import bash_cmd  # guard-580 + guard-581
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "board-post.sh", "--channel", "coordination",
                     "--type", "status", "--tags", tags),
            input=body, capture_output=True, text=True, timeout=120)
    except Exception as e:
        return False, f"board-post raised: {e}"[:200]
    if proc.returncode == 0:
        return True, (proc.stdout or "").strip()[:120]
    return False, f"board-post rc={proc.returncode} {(proc.stderr or '')[:160]}"


# ---------------------------------------------------------------------------
# Metrics logging
# ---------------------------------------------------------------------------

def _resolve_metrics_log(cli_path: str | None) -> Path | None:
    if cli_path == "":
        return None
    if cli_path is not None:
        return Path(cli_path)
    return Path(WORLD_DIR) / "credential-defer-recheck-metrics.jsonl"


def _append_metric(path: Path | None, record: dict) -> None:
    if path is None:
        return
    try:
        locked_append_jsonl(path, record)
    except Exception:
        pass  # metrics are advisory; never block the sweep


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Re-probe human_blocked: defers and expired credentials-required "
                    "blockers that name an env-read probe.")
    ap.add_argument("--max-age-hours", type=float, default=2.0,
                    help="Minimum defer age before re-probe (default 2h)")
    ap.add_argument("--apply", action="store_true",
                    help="Actually clear defers and clear/re-stamp expired blockers "
                         "(default: dry-run)")
    ap.add_argument("--output", choices=["json", "human"], default="json")
    ap.add_argument("--metrics-log", default=None,
                    help="Path to JSONL metrics log. Empty string to disable.")
    args = ap.parse_args()

    metrics_path = _resolve_metrics_log(args.metrics_log)
    run_ts = dt.datetime.now().isoformat(timespec="seconds")

    all_goals = _read_goals("world") + _read_goals("agent")

    scanned = 0
    eligible = 0
    skipped_no_key = 0
    skipped_probe_fail = 0
    cleared = 0
    would_clear: list[str] = []
    details: list[dict] = []

    for goal in all_goals:
        if goal.get("status") not in ("pending", "in-progress"):
            continue
        defer_reason = goal.get("defer_reason") or ""
        if not defer_reason.lower().startswith("human_blocked:"):
            continue

        scanned += 1

        # Age gate: skip defers younger than max_age_hours to prevent thrash.
        age = _age_hours(goal.get("defer_reason_set_at"))
        if age is not None and age < args.max_age_hours:
            details.append({
                "goal_id": goal["id"],
                "action": "skipped_too_young",
                "age_hours": round(age, 1),
                "defer_reason": defer_reason[:120],
            })
            continue

        eligible += 1

        # Try to extract an env-var key.
        key = _extract_env_key(defer_reason)
        if key is None:
            # A MISS HERE IS ABOUT THIS SWEEP'S KEY-SPACE, NOT ABOUT THE ITEM
            # (, rb-7289). Measured on a fleet box: scanned 17, eligible 17,
            # skipped_no_key 16 — every one of them reported "human-only defer".
            # Classifying the SAME population through the shared vocabulary in
            # gates/defer_scope.py found 7 of 7 credential-lane defers KEYABLE,
            # 6 of them by an IAM action string (`<service>:<PascalCaseAction>`)
            # this file's ALL_CAPS_WITH_UNDERSCORE pattern cannot see.
            #
            # So before recording a miss, ask the shared classifier whether the
            # text is keyable at all. It is imported rather than re-derived: a
            # second predicate here would drift from the one the coverage
            # reporter and the other three lanes use, which is the mismatch this
            # goal exists to close.
            scope = _defer_scope_classify("credential", defer_reason)
            skipped_no_key += 1
            if scope != _DEFER_SCOPE_SENTINEL:
                # Keyable, but not by env-read. An IAM permission or an account
                # grant is a real, recognised scope that this sweep has no probe
                # for — which is a statement about the PROBE, not the defer.
                details.append({
                    "goal_id": goal["id"],
                    "action": "skipped_no_key",
                    "scope": scope,
                    "reason": f"no env-var-shaped token found; defer_scope classifies "
                              f"it as '{scope}', which env-read.sh cannot probe",
                    "defer_reason": defer_reason[:120],
                })
            else:
                # REPORT THE OBSERVATION, NOT THE CONCLUSION. The old wording
                # said "human-only defer" — an inference this sweep is not
                # entitled to draw from its own miss, and the reason the
                # mismatch stayed invisible: a reader who sees "human-only"
                # stops asking whose key-space failed to match.
                details.append({
                    "goal_id": goal["id"],
                    "action": "skipped_no_key",
                    "scope": scope,
                    "reason": "no env-var-shaped or IAM-action-shaped token found "
                              "in defer text (unrecognised by this sweep's "
                              "key-space; NOT established as human-only)",
                    "defer_reason": defer_reason[:120],
                })
            continue

        # Re-probe the named env key.
        try:
            present = _probe_env_key(key)
        except Exception as e:
            details.append({
                "goal_id": goal["id"],
                "action": "probe_error",
                "key": key,
                "error": str(e),
            })
            continue

        if not present:
            skipped_probe_fail += 1
            details.append({
                "goal_id": goal["id"],
                "action": "skipped_probe_fail",
                "key": key,
                "reason": f"env-read.sh has {key} returned false; defer stays",
            })
            continue

        # Credential is now present → clear the defer.
        if args.apply:
            source = goal.get("_source", "world")
            ok = _clear_defer(source, goal["id"])
            action = "cleared" if ok else "clear_failed"
            if ok:
                cleared += 1
                _append_metric(metrics_path, {
                    "type": "defer_cleared",
                    "goal_id": goal["id"],
                    "key": key,
                    "source": source,
                    "ts": run_ts,
                })
        else:
            would_clear.append(goal["id"])
            action = "would_clear"

        details.append({
            "goal_id": goal["id"],
            "action": action,
            "key": key,
            "defer_reason": defer_reason[:120],
        })

    # --- Second population: expired credentials-required blocker_refs ().
    # The loop above never sees these (no human_blocked: defer). Dry-run still
    # PROBES, which is read-only, and reports what --apply would do. An
    # unprobeable ref, a probe fault or a refused write changes nothing: today's
    # clock behaviour stands and no goal is left half-written.
    now = dt.datetime.now()
    bc = dict.fromkeys(("expired", "cleared", "restamped", "unprobeable",
                        "probe_error", "write_failed", "board_failed"), 0)
    would_clear_blockers: list[str] = []
    would_restamp_blockers: list[str] = []
    blocker_details: list[dict] = []

    for goal in all_goals:
        ref = _expired_credential_ref(goal, now)
        if ref is None:
            continue
        bc["expired"] += 1
        gid = goal["id"]
        source = goal.get("_source", "world")
        probe = _reprobe_credential_ref(goal, ref)
        outcome, key, detail = probe["outcome"], probe["key"], probe["detail"]
        entry = {"goal_id": gid, "outcome": outcome, "key": key, "detail": detail}
        blocker_details.append(entry)

        if outcome == "unprobeable":
            bc["unprobeable"] += 1
        elif outcome == "error":
            bc["probe_error"] += 1
        elif not args.apply:
            if outcome == "cleared":
                would_clear_blockers.append(gid)
            else:
                would_restamp_blockers.append(gid)
        else:
            if outcome == "cleared":
                ok, note = _clear_blocker(source, goal)
            else:
                ok, note = _restamp_ref(source, goal, ref, key, detail, run_ts)
            if not ok:
                bc["write_failed"] += 1
                entry["write_error"] = note
                continue
            entry["applied"] = note
            record = {"type": "blocker_expiry_reprobe", "goal_id": gid, "key": key,
                      "outcome": "cleared" if outcome == "cleared" else "restamped",
                      "credential_source_enumeration": [{
                          "source": "env-read", "identity": key, "probed": True,
                          "denied": outcome != "cleared"}],
                      "source": source, "ts": run_ts}
            if outcome == "cleared":
                bc["cleared"] += 1
                board_ok, board_note = _post_board(
                    _correction_body(goal, ref, key, detail, run_ts),
                    f"{BOARD_TAG},{gid}")
                if not board_ok:
                    bc["board_failed"] += 1
                    entry["board_error"] = board_note
                    record["board_error"] = board_note
            else:
                bc["restamped"] += 1
            _append_metric(metrics_path, record)

    result = {
        "scanned": scanned,
        "eligible": eligible,
        "skipped_no_key": skipped_no_key,
        "skipped_probe_fail": skipped_probe_fail,
        "cleared": cleared,
        "would_clear": would_clear,
        "details": details,
        "blockers_expired": bc["expired"],
        "blockers_cleared": bc["cleared"],
        "blockers_restamped": bc["restamped"],
        "blockers_unprobeable": bc["unprobeable"],
        "blockers_probe_error": bc["probe_error"],
        "blockers_write_failed": bc["write_failed"],
        "blockers_board_failed": bc["board_failed"],
        "would_clear_blockers": would_clear_blockers,
        "would_restamp_blockers": would_restamp_blockers,
        "blocker_details": blocker_details,
    }

    _append_metric(metrics_path, {
        "type": "run_summary",
        "ts": run_ts,
        "apply": args.apply,
        **{k: result[k] for k in ("scanned", "eligible", "cleared", "blockers_expired",
                                  "blockers_cleared", "blockers_restamped")},
    })

    if args.output == "json":
        print(json.dumps(result))
    else:
        print(f"credential-defer-recheck: scanned={scanned} eligible={eligible} "
              f"skipped_no_key={skipped_no_key} skipped_probe_fail={skipped_probe_fail} "
              f"cleared={cleared}")
        print(f"  blockers: expired={bc['expired']} cleared={bc['cleared']} "
              f"restamped={bc['restamped']} unprobeable={bc['unprobeable']} "
              f"probe_error={bc['probe_error']} write_failed={bc['write_failed']} "
              f"board_failed={bc['board_failed']}")
        for d in details:
            print(f"  {d['goal_id']}: {d['action']}"
                  + (f" key={d['key']}" if "key" in d else ""))
        for d in blocker_details:
            print(f"  {d['goal_id']}: blocker {d['outcome']}"
                  + (f" key={d['key']}" if d["key"] else ""))


if __name__ == "__main__":
    main()
