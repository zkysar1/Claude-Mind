#!/usr/bin/env python3
"""Message board engine for inter-agent communication.

Manages JSONL channel files in world/board/. Each channel is a separate file.
Messages are append-only — never edited or deleted.

The board-*.sh wrappers call the daemon, not this file: the live code is
mind_api/src/endpoints/board.py (reads) and board_write.py (writes).

Subcommands left here, which some scripts still run directly:
  post      — Post a message to a channel
  mark-read — Mark message IDs as read
  channels  — List available channels with message counts
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta

# : force utf-8 on stdin/stdout/stderr (covers Windows cp1252 fallback
# when callers bypass the _platform.sh PYTHONIOENCODING=utf-8 shim).
from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

from _paths import WORLD_DIR
from _board_paths import group_by_channel, post_in_live_half, write_name  # noqa: E402
from _board_paths import author_refusal, channel_refusal  # noqa: E402

BOARD_DIR = WORLD_DIR / "board"
DEFAULT_CHANNELS = ["general", "findings", "coordination", "decisions"]

# Reference list — not enforced (any string accepted as --type).
# Source of truth: core/config/conventions/board.md → Message Types table.
VALID_MESSAGE_TYPES = [
    "claim",           # Agent claimed a goal for execution
    "release",         # Agent released a goal (failed/abandoned)
    "complete",        # Agent finished a goal
    "blocked",         # Agent is blocked on something
    "encoding",        # Agent is encoding to a tree node
    "finding",         # Agent discovered something
    "review-request",  # Code change needs peer review
    "escalation",      # Goal stuck after repeated failures
    "handoff",         # Goal done, follow-up needed by other agent
    "blocker-alert",   # Shared resource blocked
    "directive",           # Strategic direction or priority change
    "execution-feedback",  # Cross-agent goal quality feedback
    "status",              # General update (backward-compatible default)
]

def require_board():
    """Ensure board directory exists."""
    BOARD_DIR.mkdir(parents=True, exist_ok=True)

def channel_path(name):
    """Get the JSONL file path for a channel."""
    return BOARD_DIR / f"{name}.jsonl"

def generate_message_id(channel, author, *, items=None):
    """Generate a unique message ID.

    When `items` is supplied (the channel records, read inside a lock by
    cmd_post's allocator), the count is computed from that snapshot —
    no separate file read, no race window. When called outside a lock
    (legacy callers), the function still works but reads the file
    unlocked, which is the original race documented in the
    msg-20260428-045553-alpha-NNN finding.
    """
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    if items is None:
        # Legacy fallback: count existing lines without locking. Caller is
        # responsible for race-handling. cmd_post no longer takes this path.
        ch_path = channel_path(channel)
        count = 0
        if ch_path.exists():
            with open(ch_path, "r", encoding="utf-8") as f:
                count = sum(1 for line in f if line.strip())
    else:
        count = len(items)
    return f"msg-{ts}-{author}-{count + 1:03d}"

def parse_duration(duration_str):
    """Parse a duration string like '90s', '30m', '1h', '2d' into a timedelta."""
    if not duration_str:
        return None
    unit = duration_str[-1].lower()
    try:
        value = int(duration_str[:-1])
    except ValueError:
        return None
    if unit == "s":
        return timedelta(seconds=value)
    elif unit == "m":
        return timedelta(minutes=value)
    elif unit == "h":
        return timedelta(hours=value)
    elif unit == "d":
        return timedelta(days=value)
    return None

# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_post(args):
    """Post a message to a channel."""
    require_board()

    # Read message from stdin
    text = sys.stdin.read().strip()
    if not text:
        print("Error: No message text provided (pipe to stdin)", file=sys.stderr)
        sys.exit(1)

    channel = args.channel
    why = (channel_refusal(channel)
           or author_refusal(args.author, os.environ.get("MIND_AGENT", "")))
    if why:
        print(f"Error: {why}", file=sys.stderr)
        sys.exit(1)
    author = args.author or os.environ.get("MIND_AGENT", "system")

    # Structured message type (optional, defaults to "status" for backward compat)
    msg_type = getattr(args, "type", None) or "status"

    # The shared writer rule (): today's date segment when this channel
    # is named in BOARD_SEGMENTED_CHANNELS, the live file otherwise. Twin of
    # board_write.py post, which imports the same rule.
    ch_path = BOARD_DIR / write_name(channel)
    from _fileops import locked_append_jsonl_with_allocator

    # Build msg INSIDE the lock so the count component of msg-id reflects
    # the channel's actual record count at write time. The previous
    # generate_message_id-then-locked_append split was the
    # msg-20260428-045553-alpha-NNN race — two posts in the same wall-clock
    # second from one agent's parallel processes both saw count=N and
    # both wrote msg-...-(N+1).
    def _build(items):
        # : WARN (do NOT block) on a dangling reply_to — one that
        # references no existing message in this channel silently dangles
        # thread linkage. Cross-box lag means the parent may legitimately not
        # be local yet, so this is advisory only. Fail-open: any error skips
        # the check. Twin: board_write.py daemon post handler.
        if args.reply_to:
            try:
                # The whole live half, not only the held file: a segment holds
                # one day, so most parents are in another file.
                if not post_in_live_half(ch_path, channel, args.reply_to, items):
                    print(f"[board-post] WARN: reply_to '{args.reply_to}' not "
                          f"found in channel '{channel}' ({len(items)} "
                          f"messages) — thread linkage may dangle (cross-box "
                          f"lag can delay the parent; not blocking)",
                          file=sys.stderr)
            except Exception:
                pass
        # : WARN (do NOT block) on a tag that LOOKS like an address but
        # routes to nobody — `requires_action_by:` is the only recognised
        # prefix, so `forward-to:<agent>@<peer-env>` parses to agent
        # `forward-to:<agent>` and matches nothing. Free-form tags mean the poster
        # otherwise gets no feedback at all. Suppressed when another tag on the
        # same post already routes to that agent. Fail-open. Twin:
        # board_write.py daemon post handler.
        try:
            from peer_surface import suspected_routing_tags
            _tags = [t.strip() for t in args.tags.split(",")] if args.tags else []
            for bad_tag, who in suspected_routing_tags(_tags):
                print(f"[board-post] WARN: tag '{bad_tag}' looks like it "
                      f"addresses '{who}' but routes to NOBODY — "
                      f"`requires_action_by:` is the only recognised prefix. "
                      f"Use 'requires_action_by:{who}' or "
                      f"'requires_action_by:{who}@<env-id>' (a bare '{who}' "
                      f"also routes). Posting anyway; not blocking.",
                      file=sys.stderr)
        except Exception:
            pass
        # : WARN (do NOT block) on an addressed post the sweep will drop as untyped
        # (requires_action_by with no action_type). Fail-open. Twin: board_write.py.
        try:
            from peer_surface import untyped_ask_message, untyped_ask_target
            _ask = untyped_ask_target([t.strip() for t in args.tags.split(",")] if args.tags else [])
            if _ask:
                print(f"[board-post] WARN: {untyped_ask_message(_ask)}", file=sys.stderr)
        except Exception:
            pass
        # : WARN (do NOT block) on a review ask posted under another --type, which
        # board triage does not read as one. Fail-open. Twin: board_write.py.
        try:
            from peer_surface import mistyped_review_ask
            _mistyped = mistyped_review_ask(msg_type, text)
            if _mistyped:
                print(f"[board-post] WARN: {_mistyped}", file=sys.stderr)
        except Exception:
            pass
        # : WARN (do NOT block) on an ask that names NO carrier goal — a post alone
        # reaches no queue, so the work is unaccounted for until a sweep notices it. Narrow
        # predicate (measured ~0.25% fire rate, not the broad 11.5% is_ask set). Fail-open.
        # Twin: board_write.py daemon post handler.
        #  (F5): strip each tag here too — the daemon handler strips and this
        # call site did not, so a space after a comma made the CLI fire / the daemon
        # silent on the same post. (F6): pass the author as intended_agent so the remedy
        # names an addressee.
        try:
            from peer_surface import carrier_goal_advisory
            _carrier = carrier_goal_advisory(
                msg_type, text,
                [t.strip() for t in args.tags.split(",")] if args.tags else [],
                intended_agent=author)
            if _carrier:
                print(f"[board-post] WARN: {_carrier}", file=sys.stderr)
        except Exception:
            pass
        return {
            "id": generate_message_id(channel, author, items=items),
            "author": author,
            # session_id is the PreToolUse-injected SID (core/scripts/bash-agent-inject.py).
            # Lets future readers distinguish observer posts from runner posts by comparing
            # against <agent>/session/running-session-id without needing a new schema concept.
            # Empty string when MIND_SID is absent (rare hook-timeout case) — purely additive.
            "session_id": os.environ.get("MIND_SID", ""),
            "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "channel": channel,
            "type": msg_type,
            "text": text,
            "reply_to": args.reply_to,
            "tags": [t.strip() for t in args.tags.split(",")] if args.tags else [],
        }

    msg = locked_append_jsonl_with_allocator(ch_path, _build)
    print(msg["id"])

    # : wake any sleeping peer agents when this is a coordination
    # post — peers polling interruptible-sleep.sh will exit 2 (light-precheck
    # branch) within 1s instead of running their full quiescent sleep.
    # Coordination is the cross-agent signal channel (claims, releases,
    # directives, abstentions). Other channels currently do not fan wake
    # signals — findings/general/decisions deliberately stay quiet so a busy
    # board doesn't thrash partner sleep cycles.
    # Best-effort: import lazily and swallow any failure. A board post must
    # not fail because a peer's filesystem is unavailable.
    if channel == "coordination":
        try:
            from _wake_signals import touch_peer_signals
            touch_peer_signals("board-activity")
        except Exception:
            pass

    # : source-tag attribution — guard-NNN / rb-NNN tags on a
    # findings post bump the named entry's times_inferred_helpful (half-
    # weight in utilization_score per reasoning-bank.py recompute). The
    # finding's existence IS positive signal: the gate fired, defect surfaced.
    #
    # CRITICAL — never change `times_inferred_helpful` to `times_cited`:
    # times_cited carries zero weight in the active v1 utilization_score
    # formula. The whole point is to FLOW value into the score; switching
    # to times_cited silently re-creates the measurement gap (guard-343
    # read 0.04 despite producing 57% of critical findings, n=246,
    # 2026-04-27..05-09).
    #
    # DAEMON-ROUTED (): the previous subprocess spawn of
    # `reasoning-bank.py <family> increment ...` had been a silent no-op
    # since H2 Wave 2 (2026-05-15) removed the rb CLI subcommands — the
    # child imported the library and exited 0 without writing. Route
    # through _rt.store_increment (POST /v1/store/increment), the same
    # canonical Python->daemon client utilization-feedback.py uses.
    # Fail-soft with a VISIBLE stderr line per cite — silent swallow is
    # exactly how this path stayed dead for two months.
    # ID width \d{3,}: rb/guard IDs crossed into 4 digits (rb-3742,
    # guard-1151); the old \d{3} silently excluded every modern cite.
    if channel == "findings":
        cited = {t for t in msg["tags"] if re.fullmatch(r"(?:guard|rb)-\d{3,}", t)}
        if cited:
            try:
                import _rt
            except Exception as e:  # fail-soft: the post already landed
                print(f"[board] citation increments skipped — _rt import "
                      f"failed: {e}", file=sys.stderr)
                _rt = None
            for cite in sorted(cited) if _rt else []:
                store = "reasoning-bank" if cite.startswith("rb-") else "guardrails"
                try:
                    _rt.store_increment(store, cite,
                                        "utilization.times_inferred_helpful")
                except Exception as e:  # fail-soft per-cite, visibly
                    print(f"[board] citation increment failed for {cite} "
                          f"({store}): {e}", file=sys.stderr)

    # : a reply IS a disposition. Write the HANDLED receipt for the
    # post it answers, for the author, in the channel the reply landed in — the
    # truthful writer that --unhandled-only reads (twin: board_write.py post,
    # side-effect 3). Fail-soft and visible: the post already landed, so a failed
    # receipt only means the parent re-surfaces.
    if args.reply_to:
        try:
            _append_receipts(channel, author, os.environ.get("MIND_SID", ""),
                             [args.reply_to], "handled")
        except Exception as e:  # fail-soft: the post already landed
            print(f"[board-post] WARN: HANDLED receipt for '{args.reply_to}' "
                  f"was NOT written ({e}) — the post it answers will "
                  f"re-surface on --unhandled-only reads", file=sys.stderr)

def reads_sidecar_path(channel):
    """Get the sidecar path for a channel's read events."""
    return BOARD_DIR / f"{channel}-reads.jsonl"

def _append_receipts(channel, reader, reader_sid, msg_ids, kind=""):
    """Append one receipt row per msg_id the reader has no receipt of this kind for.

    kind="" is the SHOWN receipt (g-2797: the post was displayed); kind="handled"
    is the HANDLED receipt (g-115-5921: the reader disposed of it). A HANDLED
    write dedupes against HANDLED rows only, because a shown post can still be
    handled later; a SHOWN write dedupes against every row. Returns the number of
    rows written. Twin: board_write.py _write_receipts.
    """
    read_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    sidecar = reads_sidecar_path(channel)
    sidecar.parent.mkdir(parents=True, exist_ok=True)

    # Dedup against existing sidecar rows so re-marking the same msg_id by the
    # same agent is a no-op (idempotent). Cross-agent re-marks still write.
    seen = _load_read_msg_ids(channel, reader, kind or None)

    from _fileops import locked_append_jsonl_many
    rows = []
    for mid in msg_ids:
        if mid in seen:
            continue
        row = {
            "msg_id": mid,
            "reader_agent": reader,
            "reader_sid": reader_sid,
            "read_at": read_at,
        }
        if kind:
            # Appended LAST and only on a HANDLED row, so a SHOWN row stays
            # byte-identical to every row written before .
            row["kind"] = kind
        rows.append(row)
        seen.add(mid)
    # ONE lock, ONE backend write for the batch (): on own-cloud a
    # per-row append re-PUTs the whole 0.6 to 0.9 MB ledger once per row.
    locked_append_jsonl_many(sidecar, rows)
    written = len(rows)
    return written

def cmd_mark_read(args):
    """Mark message IDs as read by the current agent.

    Reads msg_ids from --ids (comma-separated) OR from stdin (one per line).
    Appends one row per msg_id to <channel>-reads.jsonl.
    Idempotent: re-marking the same msg_id by the same agent is allowed but
    consumers can dedupe by (msg_id, reader_agent) when reporting.
    """
    require_board()
    why = channel_refusal(args.channel)
    if why:
        print(f"Error: {why}", file=sys.stderr)
        sys.exit(1)

    if args.ids:
        msg_ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    else:
        msg_ids = [line.strip() for line in sys.stdin if line.strip()]

    if not msg_ids:
        print("Error: No message IDs provided (use --ids or pipe stdin)",
              file=sys.stderr)
        sys.exit(1)

    reader = args.reader or os.environ.get("MIND_AGENT", "unknown")
    reader_sid = os.environ.get("MIND_SID", "")
    kind = getattr(args, "kind", None) or ""

    written = _append_receipts(args.channel, reader, reader_sid, msg_ids, kind)
    print(f"Marked {written} new message(s) {kind or 'read'} in {args.channel} by "
          f"{reader} ({len(msg_ids) - written} already {kind or 'read'})",
          file=sys.stderr)

def _load_read_msg_ids(channel, reader_agent, kind=None):
    """Return the set of msg_ids in <channel>-reads.jsonl already read by reader_agent.

    kind=None counts every row by the reader (SHOWN: a handled row implies the
    post was shown); kind="handled" counts only rows carrying kind=handled
    (HANDLED). Legacy rows carry no kind, so they never count as handled.

    Fail-open: returns empty set on any error so --unread-only never blocks read.
    """
    sidecar = reads_sidecar_path(channel)
    if not sidecar.exists():
        return set()
    seen = set()
    try:
        with open(sidecar, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("reader_agent") == reader_agent:
                    if kind and row.get("kind") != kind:
                        continue
                    mid = row.get("msg_id")
                    if mid:
                        seen.add(mid)
    except OSError:
        return set()
    return seen

def cmd_channels(args):
    """List available channels with message counts."""
    require_board()

    if not BOARD_DIR.exists():
        print("No board directory yet.")
        return

    files = sorted(BOARD_DIR.glob("*.jsonl"))
    if not files:
        print("No channels yet.")
        return

    # Fold date segments into their parent channel (). A bare `.stem`
    # made findings-2026-09-17.jsonl a channel of its own beside findings, so the
    # per-row counts stopped showing real depth. group_by_channel is SHARED with
    # the daemon twin so the parity this module's docstring claims is structural.
    groups = group_by_channel(files)

    print("Channels:")
    for name in sorted(groups):
        count = 0
        newest = ""
        for ch in groups[name]:
            if not ch.exists():
                continue
            with open(ch, "r", encoding="utf-8") as f:
                last_line = ""
                for line in f:
                    if line.strip():
                        count += 1
                        last_line = line
            if last_line:
                try:
                    ts = json.loads(last_line)["timestamp"]
                except (json.JSONDecodeError, KeyError):
                    continue
                if ts > newest:
                    newest = ts
        last_ts = f" (last: {newest})" if newest else ""
        print(f"  {name}: {count} messages{last_ts}")

# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description="Message board for inter-agent communication")
    sub = parser.add_subparsers(dest="command", required=True)

    # post
    post_p = sub.add_parser("post", help="Post a message (text from stdin)")
    post_p.add_argument("--channel", required=True, help="Channel name")
    post_p.add_argument("--author", help="Author name (defaults to MIND_AGENT)")
    post_p.add_argument("--reply-to", help="Message ID to reply to")
    post_p.add_argument("--tags", help="Comma-separated tags")
    post_p.add_argument("--type", help="Message type (claim, complete, blocked, encoding, finding, status)",
                        default="status")

    # mark-read (standalone — pre-existing msg IDs)
    mr_p = sub.add_parser("mark-read", help="Mark message IDs as read (g-304-03)")
    mr_p.add_argument("--channel", required=True, help="Channel name")
    mr_p.add_argument("--ids", help="Comma-separated msg IDs (or pipe one-per-line via stdin)")
    mr_p.add_argument("--reader", help="Reader agent (defaults to MIND_AGENT)")
    mr_p.add_argument("--kind", choices=["handled"],
                      help="Write a HANDLED receipt (the post was disposed of, not merely "
                           "shown) so --unhandled-only stops returning it (g-115-5921)")

    # channels
    sub.add_parser("channels", help="List channels with message counts")

    return parser

def main():
    parser = build_parser()
    args = parser.parse_args()
    dispatch = {
        "post": cmd_post,
        "mark-read": cmd_mark_read,
        "channels": cmd_channels,
    }
    dispatch[args.command](args)

if __name__ == "__main__":
    main()
