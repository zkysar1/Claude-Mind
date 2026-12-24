"""POST /v1/board/post, POST /v1/board/mark-read, GET /v1/board/channels.

Daemonises core/scripts/board.py cmd_post / cmd_mark_read / cmd_channels.
The read path (GET /v1/board/read) already lives in endpoints/board.py; this
module adds the WRITE + listing surface.

BYTE-COMPATIBILITY with the CLI write path is a hard requirement so a channel
alternately written by the CLI and the daemon does not churn .history / git.
Compatibility holds because:

  1. Each appended line is `json.dumps(rec, ensure_ascii=True) + "\n"` —
     the EXACT serialization of _fileops's locked appends (board.py cmd_post
     writes through locked_append_jsonl_with_allocator, cmd_mark_read through
     locked_append_jsonl_many). The record dict is built with the SAME key
     insertion order as cmd_post's _build and the row in _append_receipts, so the
     JSON line is byte-identical except for the wall-clock fields (id ts,
     timestamp, read_at) which differ by construction between any two writes.

  2. On the local backend an append is one line (open "a"), NEVER a full
     rewrite — a rewrite would re-serialize pre-existing lines and reflow the
     channel file. The own-cloud backend has no native append: it reads the
     file, adds the record and puts the whole object again.

  3. The msg-id count component is computed INSIDE file_locks.locked(path)
     from the channel's record snapshot, closing the
     msg-YYYYMMDD-HHMMSS-author-NNN allocator race (board.py cmd_post's _build).

  4. Agent attribution comes from the X-Mind-Agent header, NOT os.environ.
     The daemon serves all agents from one process; _fileops._agent_name's
     env read would mis-attribute every write to whatever the daemon was
     started with. Mirrors endpoints/store.py _agent_name / _require_agent_header.

  5. history.snapshot + changelog.append mirror _fileops.save_history /
     append_changelog (board channels live under WORLD_DIR, so resolve_base_dir
     returns WORLD_DIR — daemon uses base = ctx.paths.world to match).

SIDE-EFFECTS replicated from board.py cmd_post:
  - coordination channel -> _wake_signals.touch_peer_signals("board-activity")
  - findings channel with guard-NNN / rb-NNN tags -> bump the cited entry's
    utilization.times_inferred_helpful. board.py routes via _rt.store_increment
    (g-115-2351 — its old reasoning-bank.py subprocess was a silent no-op after
    H2 Wave 2); here we drive the canonical in-process store increment
    (store.py increment), no subprocess hop. NEVER switch the counter to
    times_cited — it carries zero weight in the active utilization_score v1
    formula (board.py cmd_post, guard-343 measurement-gap incident).
  - a reply, on any channel -> the author's HANDLED receipt for the post it
    answers (g-115-5921).
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from .. import file_locks, history, changelog
from ..jsonl_cache import cache as _jsonl_cache
from ..agent_paths import assert_not_cruft

from _fileops import _validate_no_surrogates  # noqa: E402
from _board_paths import group_by_channel, post_in_live_half, write_name  # noqa: E402
from _board_paths import author_refusal, channel_refusal  # noqa: E402
from storage_backend import get_backend  # noqa: E402  # s5c: own-cloud read freshness

DEFAULT_CHANNELS = ["general", "findings", "coordination", "decisions"]

# Citation tag form: guard-NNN / rb-NNN, 3+ digits (board.py cmd_post twin).
# : the old \d{3} (exactly three) silently excluded every 4-digit
# ID once rb/guard numbering crossed 999 (rb-3742, guard-1151 live) — modern
# findings cites produced ZERO attribution. Keep both regexes in sync.
_CITE_RE = re.compile(r"(?:guard|rb)-\d{3,}")


# ---------------------------------------------------------------------------
# Paths + small helpers
# ---------------------------------------------------------------------------

def _reads_sidecar_path(ctx, channel: str) -> Path:
    return ctx.paths.world / "board" / f"{channel}-reads.jsonl"


def _agent_name(ctx) -> str:
    return (ctx.headers.get("x-mind-agent") or "").strip() or "system"


def _require_agent_header(ctx):
    """Reject board writes when X-Mind-Agent is missing (mirrors store.py)."""
    from ..server import Response
    agent = (ctx.headers.get("x-mind-agent") or "").strip()
    if not agent:
        return Response.error(
            400, "missing_agent_header",
            "X-Mind-Agent header required for board writes. Caller "
            "environment likely has MIND_AGENT empty/unset (g-115-957).")
    return None


def _read_jsonl(path: Path):
    # s5c (own-cloud): force-fresh via the backend before reading. In-lock RMW
    # callers get lost-update prevention + the If-Match fence etag; plain probe
    # reads get the latest remote state. No-op on LocalBackend.
    get_backend().refresh(path)
    items = []
    if not path.exists():
        return items
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def _generate_message_id(author: str, items) -> str:
    """msg-YYYYMMDD-HHMMSS-author-NNN. Count from the in-lock snapshot
    (board.py generate_message_id, items branch)."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"msg-{ts}-{author}-{len(items) + 1:03d}"


class _SubCtx:
    """Minimal ctx shim to drive store.py handlers in-process (findings
    citation increment). Forwards the parent request's paths + headers
    (so the increment is attributed to the posting agent), supplies fresh
    query/body."""

    __slots__ = ("paths", "headers", "query", "body")

    def __init__(self, ctx, query):
        self.paths = ctx.paths
        self.headers = ctx.headers
        self.query = query
        self.body = b""


HANDLED_KIND = "handled"


def _write_receipts(ctx, channel: str, reader: str, reader_sid: str,
                    msg_ids: list, kind: str = "") -> int:
    """Append one receipt row per msg_id the reader has no receipt of this kind for.

    Returns the number of rows written; raises OSError (callers decide whether
    that is a 500 or a warning). kind="" is the SHOWN receipt (g-2797: the post
    was displayed); kind="handled" is the HANDLED receipt (g-115-5921: the reader
    disposed of it). A HANDLED write dedupes against HANDLED rows only, because a
    shown post can still be handled later; a SHOWN write dedupes against every
    row, because a handled post was shown. The sync merge line-unions this
    sidecar, so the extra key cannot collide with an existing row.
    """
    sidecar = _reads_sidecar_path(ctx, channel)
    base = ctx.paths.world
    agent = _agent_name(ctx)
    read_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    label = f"board-mark-read {channel}" + (f" {kind}" if kind else "")
    written = 0

    assert_not_cruft(sidecar.parent, "mkdir (board mark-read)")
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    with file_locks.locked(sidecar):
        existing = _read_jsonl(sidecar)
        seen = {r.get("msg_id") for r in existing
                if r.get("reader_agent") == reader
                and (not kind or r.get("kind") == kind)}
        new_rows = []
        for mid in msg_ids:
            if mid in seen:
                continue
            # Key order MUST match board.py cmd_mark_read for byte-compat;
            # kind is appended LAST and only on a HANDLED row, so a SHOWN row
            # is byte-identical to every row written before .
            row = {
                "msg_id": mid,
                "reader_agent": reader,
                "reader_sid": reader_sid,
                "read_at": read_at,
            }
            if kind:
                row["kind"] = kind
            _validate_no_surrogates(row, sidecar)
            new_rows.append(row)
            seen.add(mid)
            written += 1
        if new_rows:
            history.snapshot(sidecar, base, agent, summary=label)
            # s5c (own-cloud): append the read-rows through the backend so
            # the sidecar reaches S3, as ONE call (). On own-cloud a
            # per-row append is a fenced read+append+whole-object PUT of a 0.6
            # to 0.9 MB ledger, so N rows cost N PUTs; append_jsonl_records is
            # one read-modify-write whatever N is. LocalBackend writes the same
            # bytes in the same order as N singular appends.
            get_backend().append_jsonl_records(sidecar, new_rows)
            changelog.append(base, agent, sidecar, "edit",
                             summary=label, lines_changed=len(new_rows))
            _jsonl_cache().invalidate(sidecar)
    return written


def _increment_citation(ctx, store: str, cite: str) -> None:
    """Drive the canonical store increment for a findings source-tag.
    Fail-open per-cite (board.py cmd_post, findings block)."""
    from . import store as _store
    _store.increment(_SubCtx(ctx, {
        "store": store,
        "id": cite,
        "field": "utilization.times_inferred_helpful",
    }))


# ---------------------------------------------------------------------------
# POST /v1/board/post
# ---------------------------------------------------------------------------

def post(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/board/post?channel=&author=&type=&reply_to=&tags=  body: text.

    Message text is the raw request body (the CLI reads it from stdin).
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err

    channel = (ctx.query.get("channel") or "").strip()
    if not channel:
        return Response.error(400, "missing_param",
                              "query parameter 'channel' is required")
    why = channel_refusal(channel)
    if why:
        return Response.error(400, "invalid_channel", why)

    text = (ctx.body or b"").decode("utf-8").strip()
    if not text:
        return Response.error(400, "empty_text",
                              "message text required in request body")

    requested = (ctx.query.get("author") or "").strip()
    why = author_refusal(requested, _agent_name(ctx))
    if why:
        return Response.error(400, "author_refused", why)
    author = requested or _agent_name(ctx)
    msg_type = (ctx.query.get("type") or "").strip() or "status"
    reply_to = ctx.query.get("reply_to") or None
    tags_raw = ctx.query.get("tags")
    tags = [t.strip() for t in tags_raw.split(",")] if tags_raw else []
    session_id = (ctx.headers.get("x-mind-sid") or "").strip()

    # The shared writer rule (): today's date segment when this channel
    # is named in BOARD_SEGMENTED_CHANNELS, the live file otherwise. board.py
    # cmd_post imports the same rule, so the two lanes cannot disagree.
    ch_path = ctx.paths.world / "board" / write_name(channel)
    base = ctx.paths.world
    agent = _agent_name(ctx)
    msg: dict = {}
    reply_warnings: list = []

    try:
        assert_not_cruft(ch_path.parent, "mkdir (board post)")
        ch_path.parent.mkdir(parents=True, exist_ok=True)
        with file_locks.locked(ch_path):
            items = _read_jsonl(ch_path)
            # : WARN (do NOT block) on a dangling reply_to — one that
            # references no existing message in this channel silently dangles
            # thread linkage (observed 2026-07-21: a reply posted with a GUESSED
            # msg id succeeded with no signal). Cross-box lag means the parent
            # may legitimately not be local yet, so this is advisory only.
            # Fail-open: any error skips the check. Twin: board.py cmd_post.
            if reply_to:
                try:
                    # The whole live half, not only the held file: a segment
                    # holds one day, so most parents are in another file.
                    if not post_in_live_half(ch_path, channel, reply_to, items):
                        reply_warnings.append(
                            f"reply_to '{reply_to}' not found in channel "
                            f"'{channel}' ({len(items)} messages) — thread "
                            f"linkage may dangle (cross-box lag can delay the "
                            f"parent; not blocking)")
                except Exception:
                    pass
            # : WARN (do NOT block) on a tag that LOOKS like an address
            # but routes to nobody. Board tags are free-form, so a poster who
            # writes `forward-to:<agent>@<peer-env>` (parses to agent
            # `forward-to:<agent>`) currently gets NO feedback at all — the post
            # looks addressed and reaches no one. Measured: six such posts over
            # ten days by four different agents, including two time-critical
            # user relays to a peer deployment; `requires_action_by:` is the
            # only recognised prefix. Suppressed when another tag on the SAME
            # post already routes to that agent, because consumers test with
            # any() and one good tag is enough. Fail-open. Twin: board.py.
            try:
                from peer_surface import suspected_routing_tags
                for bad_tag, who in suspected_routing_tags(tags):
                    reply_warnings.append(
                        f"tag '{bad_tag}' looks like it addresses '{who}' but "
                        f"routes to NOBODY — `requires_action_by:` is the only "
                        f"recognised prefix. Use 'requires_action_by:{who}' or "
                        f"'requires_action_by:{who}@<env-id>' (a bare '{who}' "
                        f"also routes). Posting anyway; not blocking.")
            except Exception:
                pass
            # : WARN (do NOT block) on an addressed post the sweep drops as
            # untyped (requires_action_by, no action_type). Fail-open. Twin: board.py.
            try:
                from peer_surface import untyped_ask_message, untyped_ask_target
                _ask = untyped_ask_target(tags)
                if _ask:
                    reply_warnings.append(untyped_ask_message(_ask))
            except Exception:
                pass
            # : WARN (do NOT block) on a review ask posted under another --type,
            # which board triage does not read as one. Fail-open. Twin: board.py.
            try:
                from peer_surface import mistyped_review_ask
                _mistyped = mistyped_review_ask(msg_type, text)
                if _mistyped:
                    reply_warnings.append(_mistyped)
            except Exception:
                pass
            # : WARN (do NOT block) on an ask that names NO carrier goal — a post
            # alone reaches no queue, so the work is unaccounted for until a sweep notices it.
            # Narrow predicate (measured ~0.25% fire rate, not the broad 11.5% is_ask set).
            # Fail-open. Twin: board.py cmd_post.
            #  (F6): pass the author as intended_agent so the remedy names an addressee.
            try:
                from peer_surface import carrier_goal_advisory
                _carrier = carrier_goal_advisory(msg_type, text, tags,
                                                 intended_agent=agent)
                if _carrier:
                    reply_warnings.append(_carrier)
            except Exception:
                pass
            # Key order MUST match board.py cmd_post's _build for byte-compat.
            msg = {
                "id": _generate_message_id(author, items),
                "author": author,
                "session_id": session_id,
                "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "channel": channel,
                "type": msg_type,
                "text": text,
                "reply_to": reply_to,
                "tags": tags,
            }
            _validate_no_surrogates(msg, ch_path)
            history.snapshot(ch_path, base, agent,
                             summary=f"board-post {channel} {msg['id']}")
            # s5c (own-cloud): route the append through the backend so the post
            # reaches S3 (board posts are primary domain state, not a deferrable
            # audit log). LocalBackend does the IDENTICAL raw open('a') append —
            # byte-for-byte unchanged on the default path.
            get_backend().append_jsonl_record(ch_path, msg)
            changelog.append(base, agent, ch_path, "edit",
                             summary=f"board-post {channel} {msg['id']}",
                             lines_changed=1)
            _jsonl_cache().invalidate(ch_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # Side-effect 1: wake sleeping peers on coordination posts (board.py cmd_post).
    if channel == "coordination":
        try:
            from _wake_signals import touch_peer_signals
            touch_peer_signals("board-activity",
                               agents_root=ctx.paths.agents_root,
                               self_agent=ctx.paths.agent_name)
        except Exception:
            pass

    # Side-effect 2: source-tag attribution on findings posts (board.py cmd_post).
    if channel == "findings":
        cited = {t for t in msg["tags"] if _CITE_RE.fullmatch(t)}
        for cite in sorted(cited):
            store = "reasoning-bank" if cite.startswith("rb-") else "guardrails"
            try:
                _increment_citation(ctx, store, cite)
            except Exception:
                pass  # fail-open per-cite

    # Side-effect 3 (): a reply IS a disposition. Write the HANDLED
    # receipt for the post it answers, for the author, in the channel the reply
    # landed in — the truthful writer that --unhandled-only reads. Without it a
    # shown directive would come back every iteration even after it was acked.
    # Fail-open: the post is already durable, so a failed receipt only means the
    # parent re-surfaces on the next unhandled read; the warning says so.
    if reply_to:
        try:
            _write_receipts(ctx, channel, author, session_id, [reply_to],
                            HANDLED_KIND)
        except Exception as e:  # noqa: BLE001
            reply_warnings.append(
                f"HANDLED receipt for '{reply_to}' was NOT written ({e}) — the "
                f"post it answers will re-surface on --unhandled-only reads")

    resp = {"ok": True, "id": msg["id"], "record": msg}
    if reply_warnings:
        resp["warnings"] = reply_warnings
    return Response.json(resp)


# ---------------------------------------------------------------------------
# POST /v1/board/mark-read
# ---------------------------------------------------------------------------

def mark_read(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/board/mark-read?channel=&reader=&ids=a,b,c  (or ids via body,
    one per line).

    Appends one row per NOT-already-read msg_id to <channel>-reads.jsonl.
    Idempotent for (msg_id, reader_agent): re-marking the same pair is a
    no-op. Cross-agent re-marks still write (board.py _append_receipts).
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err

    channel = (ctx.query.get("channel") or "").strip()
    if not channel:
        return Response.error(400, "missing_param",
                              "query parameter 'channel' is required")
    why = channel_refusal(channel)
    if why:
        return Response.error(400, "invalid_channel", why)

    ids_raw = ctx.query.get("ids")
    if ids_raw:
        msg_ids = [i.strip() for i in ids_raw.split(",") if i.strip()]
    else:
        body = (ctx.body or b"").decode("utf-8")
        msg_ids = [line.strip() for line in body.splitlines() if line.strip()]
    if not msg_ids:
        return Response.error(400, "missing_ids",
                              "no message IDs (use ?ids=a,b,c or request body)")

    reader = (ctx.query.get("reader") or "").strip() or _agent_name(ctx)
    reader_sid = (ctx.headers.get("x-mind-sid") or "").strip()
    kind = (ctx.query.get("kind") or "").strip().lower()
    if kind not in ("", HANDLED_KIND):
        return Response.error(400, "invalid_param",
                              "kind must be omitted (SHOWN receipt) or 'handled'")

    try:
        written = _write_receipts(ctx, channel, reader, reader_sid, msg_ids, kind)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    resp = {"ok": True, "channel": channel, "marked": written,
            "already_read": len(msg_ids) - written}
    if kind:
        resp["kind"] = kind
    return Response.json(resp)


# ---------------------------------------------------------------------------
# GET /v1/board/channels
# ---------------------------------------------------------------------------

def channels(ctx) -> "Response":  # type: ignore[name-defined]
    """GET /v1/board/channels — list channels with message counts + last ts.

    Mirrors board.py cmd_channels enumeration (every *.jsonl under board/,
    including -reads sidecars) but returns structured JSON. The wrapper
    formats for human display.
    """
    from ..server import Response

    board_dir = ctx.paths.world / "board"
    result = []
    if board_dir.exists():
        # Fold date segments into their parent channel () — see
        # _board_paths.group_by_channel. SHARED with core/scripts/board.py
        # cmd_channels so the parity this docstring claims is structural rather
        # than two hand-synced copies of the rule.
        groups = group_by_channel(sorted(board_dir.glob("*.jsonl")))
        for name in sorted(groups):
            count = 0
            last_ts = None
            for ch in groups[name]:
                try:
                    with ch.open("r", encoding="utf-8") as f:
                        last_line = ""
                        for line in f:
                            if line.strip():
                                count += 1
                                last_line = line
                    if last_line:
                        try:
                            ts = json.loads(last_line).get("timestamp")
                        except (json.JSONDecodeError, KeyError):
                            ts = None
                        if ts and (last_ts is None or ts > last_ts):
                            last_ts = ts
                except OSError:
                    pass
            result.append({"name": name, "count": count, "last_timestamp": last_ts})

    return Response.json({"ok": True, "channels": result})


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def register(routes) -> None:
    routes[("POST", "/v1/board/post")] = post
    routes[("POST", "/v1/board/mark-read")] = mark_read
    routes[("GET", "/v1/board/channels")] = channels
