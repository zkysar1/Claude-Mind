"""GET /v1/aspirations/read — pre-migration cmd_read parity.

Bash wrapper translates flags to query parameters:
    --active            -> ?active=1
    --active-compact    -> ?active_compact=1
    --summary           -> ?summary=1
    --archive           -> ?archive=1
    --stepping-stones   -> ?stepping_stones=1
    --meta              -> ?meta=1
    --blocked           -> ?blocked=1
    --id ASP            -> ?id=ASP
    --id ASP --no-goals -> ?nogoals_id=ASP   (the record minus goals, plus goal_count)
    --limit N           -> &limit=N
    --source agent      -> &source=agent          (default: world)

Response Content-Type:
  text/plain  for --summary (multi-line, one aspiration per line)
  application/json  for every other flag (matches cmd_read's stdout shape)

Output equivalence with the existing CLI is the acceptance test — every byte
that `python3 core/scripts/aspirations.py read --<flag>` would print to
stdout must come back in the response body.

What this endpoint does NOT do (Phase A scope-cut, see mind_api/docs/development-history/DECISIONS.md):
  - Call `_log_goal_read` on --id reads (low-value observability side effect;
    the stale-read gate that would have consumed it was retired g-115-2107,
    so this logging is not coming back).
  - Honour `WORLD_ONLY_COMMANDS` — `read` is never in that set, so safe.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from ..jsonl_cache import cache
from ._jsonl_common import parse_int_param


# --- Output shaping --------------------------------------------------------

# SSOT for the compact goal projection (). The CLI copy
# (core/scripts/aspirations.py COMPACT_GOAL_KEEP) was retired — it had been
# orphaned since the daemon-only cutover removed the CLI read path. Kept
# local (not imported) to stay independent of aspirations.py's import side
# effects (utf-8 stdio reconfigure, _gate_log import chain). Field
# provenance: filed_by_agent  (temp-pressure drain-goal dedup);
# work_class  (cmd_cycles all-product suppression, rb-3820);
# blocker_ref + defer_reason_set_at ride with defer_reason so
# goal-selector collect_blocked() and the quiescence gate need no second
# store read. claimed_by intentionally excluded — use aspirations-query.sh.
_COMPACT_GOAL_KEEP = {
    "id", "title", "status", "priority", "category", "skill",
    "recurring", "interval_hours", "lastAchievedAt", "achievedCount",
    "currentStreak", "longestStreak",
    "participants", "blocked_by", "blocked_since", "deferred_until", "defer_reason",
    "defer_reason_set_at", "blocker_ref",
    "args", "parent_goal", "discovered_by", "started",
    "depends_on", "abstained_by", "filed_by_agent",
    # filed_by_agent (): needed by precheck-eval cmd_temp_pressure to
    # agent-scope the drain-goal dedup — the undrained-doc COUNT targets the
    # BOUND agent's temp/, so the dedup must match. Without it in the compact, a
    # world-queue drain goal filed by ANY agent suppressed EVERY other agent's
    # drain suggestion (temp/ grew unbounded fleet-wide but for one agent).
    "work_class",
    # work_class (): needed by precheck-eval cmd_cycles to suppress
    # zero_learning_velocity on all-product windows — product-repo commits are
    # invisible to compute_learning_velocity's five counters (rb-3820), so a
    # stretch of product Fix-closes false-positives without this field. A
    # cycles-side check on a field absent from this projection would be a dead
    # branch ( class).
    "completed_at",
    # completed_at (): needed by precheck-eval cmd_cycles to order its
    # lookback window by close time, not store position. About 39 B per goal that
    # carries it (237 goals, +0.40% of the compact, measured 2026-10-26). A compact
    # read from a daemon that predates this key lacks it, and cmd_cycles then keeps
    # store order (the pre-change behaviour).
    "skip_kind",
    # skip_kind (): needed by precheck-eval cmd_cycles to drop a skip
    # that its closer stamped as a disposition; without it that read is a dead
    # branch ( class). Only a stamped skip carries it (about 20 B each),
    # and a compact from a daemon that predates the key lacks it, which keeps
    # every skip as evidence (the pre-change behaviour).
    "displaced_claims",
    # displaced_claims (): the take-over listing coordination_merge's
    # _displaced_pair reads to let a taker's claim stand over the claim it
    # displaced. Without it the compact projection strips the listing, the merge
    # sees neither side listing, and first-claim-wins puts the DISPLACED
    # session's triple back. Only take-over records carry it (a small list per
    # record); a compact from a daemon that predates the key lacks it, and the
    # merge falls back to first-claim-wins (the pre-change behaviour).
}


def _compact_aspiration(asp: Dict[str, Any], source: str) -> Dict[str, Any]:
    result = {k: v for k, v in asp.items() if k != "goals"}
    result.pop("description", None)
    result["source"] = source
    result["goals"] = [
        {k: v for k, v in g.items() if k in _COMPACT_GOAL_KEEP}
        for g in asp.get("goals", [])
    ]
    return result


def _find_by_id(items: List[Dict[str, Any]], asp_id: str):
    for i, asp in enumerate(items):
        if asp.get("id") == asp_id:
            return (i, asp)
    return None


def _lookup_by_id(asp_id: str, source: str, live_path, archive_path, jc):
    """Return (record, None), or (None, the 404 Response) when no store holds it.

    Live store first, then the archive. Shared by the `id` and `nogoals_id`
    reads so both answer a miss with the same body.
    """
    from ..server import Response

    result = _find_by_id(jc.get(live_path), asp_id)
    if result is None:
        result = _find_by_id(jc.get(archive_path), asp_id)
    if result is not None:
        return result[1], None
    # A LOCALLY-ABSENT RECORD AND AN AUTHORITATIVELY-ABSENT RECORD MUST
    # NOT SHARE ONE MESSAGE ( item 2; the guard-1555 shape
    # `_archived_aspiration_hint` already pins one file over). When the
    # agent queue belongs to a dir this box does not own, its mirror is
    # structurally behind the store of record and the rows it is missing
    # are the newest ones — so "not found" here may simply mean "never
    # reached this box." Same HTTP status (no caller's rc changes); the
    # ERROR KEY and the body are what carry the distinction, which is
    # what a consumer actually reads.
    if source == "agent":
        from ..peer_queue_read import (agent_queue_unverified,
                                       unverified_detail)
        unverified_agent = agent_queue_unverified(live_path)
        if unverified_agent is not None:
            return None, Response.error(
                404, "not_found_unverified",
                f"Aspiration {asp_id} not found LOCALLY — this is NOT a "
                f"verified absence. "
                + unverified_detail(unverified_agent, "the queried"),
            )
    return None, Response.error(404, "not_found", f"Aspiration {asp_id} not found")


# Every key a nogoals_id read refuses: the other selectors, and `limit`, which
# only stepping_stones reads. The aspiration id rides IN nogoals_id rather than
# in `id` so a daemon that predates the key answers 400 missing_flag instead of
# the whole record with every goal.
_NOGOALS_EXCLUSIVE = ("active_compact", "active", "id", "summary", "archive",
                      "stepping_stones", "meta", "blocked", "limit")


def _read_no_goals(q, source: str, live_path, archive_path, jc):
    """`?nogoals_id=ASP`: one aspiration without its `goals`, plus `goal_count`.

    For a reader that needs the aspiration's own fields (scope, motivation),
    not its goal list, which is most of the record's bytes.
    """
    from ..server import Response

    clash = [k for k in _NOGOALS_EXCLUSIVE if k in q]
    if clash:
        return Response.error(
            400, "nogoals_combination",
            f"nogoals_id takes only source; drop {', '.join(clash)}")
    asp_id = (q.get("nogoals_id") or "").strip()
    if not asp_id:
        return Response.error(400, "nogoals_needs_id",
                              "nogoals_id needs an aspiration id")
    record, err = _lookup_by_id(asp_id, source, live_path, archive_path, jc)
    if err is not None:
        return err
    out = {k: v for k, v in record.items() if k != "goals"}
    goals = record.get("goals")
    out["goal_count"] = len(goals) if isinstance(goals, list) else 0
    return Response.text(
        json.dumps(out, indent=2, ensure_ascii=False),
        content_type="application/json",
    )


# --- Path resolution -------------------------------------------------------

def _resolve_paths(ctx, source: str):
    """Return (live, archive, meta) paths for the given source.

    `source` is "world" (default) or "agent". When "agent", paths point to
    AGENT_DIR; otherwise WORLD_DIR. Matches aspirations.py main()'s
    `args.source == "agent"` branch.

    INVARIANT: the live path must equal `aspirations_write.py:_resolve_paths`'s
    live_path for the same (source, agent). jsonl_cache keys on the Path
    object — divergent construction here vs there silently desyncs the
    get (read) from the invalidate (write).
    """
    if source == "agent":
        base = ctx.paths.agent
    else:
        base = ctx.paths.world
    return (
        base / "aspirations.jsonl",
        base / "aspirations-archive.jsonl",
        base / "aspirations-meta.json",
    )


# --- Handlers --------------------------------------------------------------

def read(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response

    q = ctx.query
    source = (q.get("source") or "world").lower()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", f"source must be world or agent, got {source!r}")

    # source=agent requires an EXPLICIT X-Mind-Agent header. The resolver
    # falls back to "first available agent" when the header is missing,
    # which is a sensible default for daemon-internal calls — but for
    # source=agent we want an explicit choice from the caller.
    if source == "agent":
        explicit_agent = (ctx.headers.get("x-mind-agent") or "").strip()
        if not explicit_agent:
            return Response.error(400, "agent_unset",
                                  "X-Mind-Agent header required for source=agent")

    live_path, archive_path, meta_path = _resolve_paths(ctx, source)
    jc = cache()

    # Before every other selector, so it can refuse to be combined with one.
    if "nogoals_id" in q:
        return _read_no_goals(q, source, live_path, archive_path, jc)

    # The flags are mutually exclusive at the CLI; the daemon honours the
    # first matched one in cmd_read's argparse order to keep parity.
    if _flag(q, "active_compact"):
        items = jc.get(live_path)
        items = [a for a in items if a.get("status") == "active"]
        compact = [_compact_aspiration(a, source=source) for a in items]
        return Response.text(
            json.dumps(compact, indent=None, separators=(",", ":"), ensure_ascii=True),
            content_type="application/json",
        )

    if _flag(q, "active"):
        items = jc.get(live_path)
        # Parity with the active_compact branch above: --active means
        # status == "active", not "everything still in the live file".
        # Retired-but-unarchived records (e.g. fixture tombstones) must not
        # surface here (; found via the  rb-3382 check).
        items = [a for a in items if a.get("status") == "active"]
        return Response.text(
            json.dumps(items, indent=2, ensure_ascii=False),
            content_type="application/json",
        )

    asp_id = q.get("id")
    if asp_id:
        record, err = _lookup_by_id(asp_id, source, live_path, archive_path, jc)
        if err is not None:
            return err
        return Response.text(
            json.dumps(record, indent=2, ensure_ascii=False),
            content_type="application/json",
        )

    if _flag(q, "summary"):
        items = jc.get(live_path)
        lines = []
        for asp in items:
            progress = asp.get("progress", {}) or {}
            completed = progress.get("completed_goals", 0)
            total = progress.get("total_goals", 0)
            recurring = progress.get("recurring_goals", 0)
            status = (asp.get("status", "unknown") or "unknown").upper()
            rec_suffix = f" + {recurring} recurring" if recurring else ""
            pending = total - completed
            lines.append(
                f"{asp['id']}: {asp['title']} [{status}] ({pending} pending, {completed} done of {total}{rec_suffix})"
            )
        return Response.text("\n".join(lines), content_type="text/plain")

    if _flag(q, "archive"):
        items = jc.get(archive_path)
        return Response.text(
            json.dumps(items, indent=2, ensure_ascii=False),
            content_type="application/json",
        )

    if _flag(q, "stepping_stones"):
        # positive_only=False preserves this site's pre-existing raw-int slice
        # (`?limit=-3` means archived[:-3]); the other four sites clamp to their
        # default. Only the UNPARSEABLE case changes here — it was an uncaught
        # ValueError and therefore an HTTP 500, now a 400 ().
        limit, err = parse_int_param(q.get("limit"), "limit", 5, positive_only=False)
        if err is not None:
            return err
        # list() wrap is load-bearing: jc.get returns the SHARED cache copy
        # (see jsonl_cache.JsonlCache.get docstring). Sorting the original
        # would corrupt the cache for every other reader. Do NOT remove.
        archived = list(jc.get(archive_path))
        archived.sort(key=lambda a: a.get("completed_at") or "", reverse=True)
        stones = []
        for asp in archived[:limit]:
            # B9-deep: an archived aspiration may have been goal-evicted while
            # live, so its `goals` list under-counts. Fold archived_census back
            # in for an accurate stepping-stone tally (read inline — see
            # core/scripts/_goal_census.py; display-only, no import coupling).
            # Effective count = legacy by_status baseline + evicted_ids id-set
            # lengths ( merge-correct census).
            _census = asp.get("archived_census") or {}
            _bs = _census.get("by_status") or {}
            _ids = _census.get("evicted_ids") if isinstance(
                _census.get("evicted_ids"), dict) else {}
            _evicted_total = sum(v for v in _bs.values() if isinstance(v, int))
            _evicted_completed = _bs.get("completed", 0) if isinstance(_bs.get("completed"), int) else 0
            for _st, _v in _ids.items():
                if isinstance(_v, list):
                    _evicted_total += len(_v)
                    if _st == "completed":
                        _evicted_completed += len(_v)
            stones.append({
                "id": asp["id"],
                "title": asp["title"],
                "motivation": asp.get("motivation", ""),
                "scope": asp.get("scope", "unknown"),
                "tags": asp.get("tags", []),
                "goals_completed": len([g for g in asp.get("goals", [])
                                        if g.get("status") == "completed"])
                                   + _evicted_completed,
                "goals_total": len(asp.get("goals", [])) + _evicted_total,
                "goal_summaries": [
                    {"title": g["title"], "status": g.get("status", "unknown"),
                     "category": g.get("category")}
                    for g in asp.get("goals", [])
                ],
            })
        return Response.text(
            json.dumps(stones, indent=2, ensure_ascii=False),
            content_type="application/json",
        )

    if _flag(q, "meta"):
        from storage_backend import get_backend
        get_backend().ensure_local(meta_path)  # own-cloud read-path fix: materialize S3-only file before local read
        if not meta_path.exists():
            return Response.text("{}", content_type="application/json")
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return Response.error(500, "meta_read_failed", str(e))
        return Response.text(
            json.dumps(data, indent=2, ensure_ascii=False),
            content_type="application/json",
        )

    if _flag(q, "blocked"):
        items = jc.get(live_path)
        blocked_goals = []
        non_terminal = {"pending", "in-progress", "blocked"}
        for asp in items:
            for g in asp.get("goals", []):
                status = g.get("status", "pending")
                if status not in non_terminal:
                    continue
                if status == "blocked" or g.get("defer_reason"):
                    blocked_goals.append({
                        "aspiration_id": asp["id"],
                        "aspiration_title": asp.get("title", ""),
                        "goal": g,
                    })
        return Response.text(
            json.dumps(blocked_goals, indent=2, ensure_ascii=False),
            content_type="application/json",
        )

    return Response.error(
        400, "missing_flag",
        "Specify one of: active, active_compact, id, summary, archive, "
        "stepping_stones, meta, blocked",
    )


def _flag(q: Dict[str, str], name: str) -> bool:
    """A query-string flag is "set" iff present with a truthy value.

    Match what the bash wrapper produces: it passes `?summary=1` (or =true).
    Empty or 0 is treated as unset to be forgiving of caller idiom.
    """
    v = q.get(name)
    if v is None:
        return False
    return v.lower() not in ("", "0", "false", "no")


def register(routes) -> None:
    routes[("GET", "/v1/aspirations/read")] = read
