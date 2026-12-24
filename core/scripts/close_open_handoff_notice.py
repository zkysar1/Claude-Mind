"""Close-time open-handoff notice ().

At the DEV merge handoff a READY post names the goal that holds the merge. When
that goal closes on the READY itself, the TURN the sequencer offers on that READY
has no Body able to claim it and lapses without a merge. The carriers that exist
(g-370-12478 sequencer pass-over, g-370-12477 HANDOFF MISSED) act AFTER that state
exists; nothing acted at the close that creates it.

This script prints a notice naming the post when a goal close follows an OPEN
READY or TURN that names the closing goal. It is a NOTICE, not a gate: it never
refuses a close, and it FAILS OPEN — any board-read fault prints nothing and
exits 0, the pre-fix state. Sited in iteration-close.sh do_verify BEFORE the
status write so the notice is on the record before the goal reads closed.

The TURN half reuses core/scripts/turn_open.py (the SSOT recogniser, g-370-12354)
so the two cannot drift. The READY half recognises a post whose text starts with
`READY` (the holder class the sequencer reads) and whose tags or text name the
closing goal.

Public API:
    find_open_handoffs(goal_id, world_dir, now=None) -> list[dict]
        dicts with keys: kind ('ready'|'turn'), post_id, post.
    main(argv) -> int   (argparse; prints the notice, always exits 0)
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

# Reuse the SSOT TURN recogniser so the two cannot drift ().
try:
    from turn_open import open_turn_goal_ids  # type: ignore
except Exception:  # noqa: BLE001 — fail open toward the pre-fix state
    open_turn_goal_ids = None  # type: ignore

# The board is SEGMENTED (BOARD_SEGMENTED_CHANNELS=coordination, ): the
# live base file coordination.jsonl stopped growing (measured stale at Sep 30 on
# this box) and today's posts land in coordination-<date>.jsonl. Reading the base
# file directly would see nothing and print a false all-clear — the exact failure
# _board_paths.py's docstring names. The segment-aware seam enumerates archive +
# live + date segments; it is the one definition of "which files make up a
# channel", shared by every reader ().
try:
    import _board_paths  # type: ignore
except Exception:  # noqa: BLE001 — fail open toward the pre-fix state
    _board_paths = None  # type: ignore

# Goal-id shape: g-<asp>-<n> with an optional single-letter suffix, plus the
# plane-qualified multi-letter suffix (). Anchored fullmatch, never
# substring — a `target:pr-<n>` or `target:<agent>` token names no goal.
_GID_RE = re.compile(r"g-\d+-\d+(?:-[a-z])?")
_GID_QUALIFIED_RE = re.compile(r"g-\d+-\d+-[a-z]{2,}")


def _tags_of(post):
    tags = post.get("tags")
    if isinstance(tags, str):
        return [tags]
    if isinstance(tags, (list, tuple)):
        return [str(t) for t in tags]
    return []


def _names_goal(post, goal_id):
    """True when a READY post names `goal_id` — a goal-shaped tag, or the goal
    id in its text. A `target:pr-<n>` or `target:<agent>` tag names no goal."""
    for t in _tags_of(post):
        cand = t[len("target:"):] if t.startswith("target:") else t
        if _GID_RE.fullmatch(cand) == goal_id:
            return True
        m = _GID_QUALIFIED_RE.fullmatch(cand)
        if m and (cand == goal_id or m.group(0).rsplit("-", 1)[0] == goal_id):
            return True
    return goal_id in str(post.get("text") or "")


def _read_posts(world_dir):
    """Raw coordination-board posts under `world_dir`, segment-aware. FAILS OPEN:
    a missing board, an unreadable file or a parse fault returns [] — never raises.

    Uses `_board_paths.channel_paths` + `read_paths` (the reader-side seam, g-358-110)
    so the segmented board is read correctly: the base file alone is stale once
    `BOARD_SEGMENTED_CHANNELS=coordination` mints date segments (measured stale at
    Sep 30 on this box while today's posts land in coordination-<date>.jsonl). The
    seam enumerates archive + live + date segments oldest-first and tolerates a
    segment evicted mid-read. Without the seam this helper would read the stale base
    file and print a false all-clear — the failure _board_paths.py names."""
    try:
        board_dir = Path(world_dir) / "board"
        if _board_paths is not None:
            paths = _board_paths.channel_paths(board_dir, "coordination", include_archive=False)
            posts, _missing = _board_paths.read_paths(paths)
            return posts
        # Fallback: the seam is absent (a partial core/scripts copy). Read the base
        # file only — stale on a segmented box, but the pre-fix state, and the
        # notice is advisory, so a stale read prints nothing rather than wedging.
        board = board_dir / "coordination.jsonl"
        posts = []
        if board.exists():
            text = board.read_text(encoding="utf-8")
            for line in text.splitlines():
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    posts.append(json.loads(line))
                except ValueError:
                    continue  # one corrupt row costs that row, not the read
        return posts
    except Exception:  # noqa: BLE001 — fail open toward the pre-fix state
        return []


def find_open_handoffs(goal_id, world_dir, now=None):
    """[{kind, post_id, post}, ...] for every OPEN READY or TURN naming
    `goal_id`. Empty on any fault (fail open)."""
    now = now or datetime.now()
    posts = _read_posts(world_dir)
    out = []
    # READY half: a holder-class post (text starts with READY) naming the goal.
    for p in posts:
        if not isinstance(p, dict):
            continue
        text = str(p.get("text") or "").lstrip()
        if not text.upper().startswith("READY"):
            continue
        if _names_goal(p, goal_id):
            out.append({"kind": "ready", "post_id": p.get("id"), "post": p})
    # TURN half: the SSOT recogniser, so the two cannot drift.
    if open_turn_goal_ids is not None:
        try:
            open_ids = open_turn_goal_ids(posts, now)
        except Exception:  # noqa: BLE001 — fail open toward the pre-fix state
            open_ids = set()
        if goal_id in open_ids:
            for p in posts:
                if not isinstance(p, dict):
                    continue
                text = str(p.get("text") or "").lstrip()
                if text.startswith("TURN:") and "turn-open" in _tags_of(p):
                    out.append({"kind": "turn", "post_id": p.get("id"), "post": p})
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--world-dir", default=None)
    ap.add_argument("--now", default=None)
    args = ap.parse_args(argv)

    world_dir = args.world_dir
    if not world_dir:
        # Fail open: no world dir is the pre-fix state, print nothing.
        return 0
    now = None
    if args.now:
        try:
            now = datetime.fromisoformat(args.now)
        except ValueError:
            now = None

    handoffs = find_open_handoffs(args.goal, world_dir, now)
    for h in handoffs:
        kind = h["kind"].upper()
        pid = h["post_id"]
        print(f"[close-open-handoff] NOTICE: closing {args.goal} while an open {kind} "
              f"({pid}) names it — the merge the sequencer offers on that {kind} has no "
              f"Body able to claim it and will lapse without a merge. Re-post the READY "
              f"under the goal that now holds the merge, or let the pass-over (g-370-12478) "
              f"carry it.", file=sys.stderr)
    # A NOTICE, never a gate: always exit 0.
    return 0


if __name__ == "__main__":
    sys.exit(main())