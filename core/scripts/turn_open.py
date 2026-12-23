"""Open-merge-TURN recogniser — SSOT shared by the selector, the claim walk and
the daemon claim endpoint (g-370-12354).

THE DEFECT. A merge TURN is a board post on the coordination channel that opens
a deadline: a `TURN:` post carrying the `turn-open` tag, a `target:<gid>` tag
and an `expires:<iso>` start-by, with no `TURN STARTED` reply to it. The
dev-sequencer seat posts these (world/scripts/dev-sequencer-order.py) and
handoff-watch records the ones that end unstarted as a miss whose cause is
'open'. Before this module existed, every consumer of "is a TURN open for
goal X?" re-derived it inline — _open_turn_goal_ids in goal-selector.py (a
full-board scan returning a SET), _open_turn_allow_early_reason in
worker_execute.py (a board-read subprocess returning ONE goal's reason), and
nothing at all in the daemon claim endpoint — and the re-derivations could
drift. Measured 2026-12-15 (g-370-12354, handoff-watch cause 'open', PR 1470):
a TURN lapsed unstarted because its goal was selector-invisible during the
TURN window; the selector's fix (g-370-12306 floor + hour-gate bypass) landed,
but the daemon still refused the open-turn claim the selector had surfaced.

WHY THIS MODULE. Two components that must agree on one condition keep it in ONE
place (gates.reallocation_exempt records the same rule: rb-3452 "assert the
mechanism, not the case"). The three recognisers below parse IDENTICALLY:
  * `parse_open_turns(posts, now)` — the raw parse, returns
    [(goal_id, post), ...] for every OPEN, unstarted TURN.
  * `open_turn_goal_ids(posts, now)` — the set of goal ids.
  * `goal_has_open_turn(goal_id, world_dir, now)` — the single-goal predicate
    the daemon's claim gate calls (reads the coordination board under
    world_dir/board/ and applies the same parse).

DAEMON SAFETY. `goal_has_open_turn` FAILS OPEN: a missing board, an unreadable
file or a parse fault returns False — the pre-fix state — never raises. The
predicate is pure over its arguments apart from the single file read; no env
reads, no telemetry, no clock beyond the optional `now` parameter.

Public API:
    parse_open_turns(posts, now=None) -> list[tuple[str, dict]]
    open_turn_goal_ids(posts, now=None) -> set[str]
    goal_has_open_turn(goal_id, world_dir, now=None) -> bool
"""
from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

# Goal-id shape the turn tags use: g-<asp>-<n> with an optional single letter
# suffix. Anchored fullmatch, never substring — a `target:pr-<n>` or
# `target:<agent>` tag must NOT name a goal.
_GID_RE = re.compile(r"g-\d+-\d+(?:-[a-z])?")

# : a PLANE-QUALIFIED goal token — g-<asp>-<n>-<alias> with a
# MULTI-character lowercase suffix (measured 2026-12-20: PR 1487's TURN carried
# `target:-<alias>`; the legacy shape above admitted only a single
# letter, so the target resolved to no goal, the goal never entered
# open_turn_ids, and both the open-turn floor () and the
# precondition bypass () missed it — handoff-watch cause 'open').
# A single-letter suffix is a REAL goal id (-a is live in the
# store) and stays under _GID_RE alone; two-or-more letters is a qualifier,
# and its resolution emits the token AND its g-<asp>-<n> base, because every
# consumer tests membership against the ids the store holds and either shape
# may be the one stored.
_GID_QUALIFIED_RE = re.compile(r"g-\d+-\d+-[a-z]{2,}")


def _resolve_gids(cand):
    """The goal ids a tag candidate names (): the candidate itself
    when it is a goal id (legacy shape, single-letter suffix included), plus
    its g-<asp>-<n> base when the candidate is plane-qualified (multi-letter
    suffix). Empty for anything else — a `target:pr-<n>` or `target:<agent>`
    tag names no goal."""
    if _GID_RE.fullmatch(cand):
        return {cand}
    m = _GID_QUALIFIED_RE.fullmatch(cand)
    if m:
        base = m.group(0).rsplit("-", 1)[0]
        return {cand, base}
    return set()


def _tags_of(post):
    tags = post.get("tags")
    if isinstance(tags, str):
        return [tags]
    if isinstance(tags, (list, tuple)):
        return [str(t) for t in tags]
    return []


def _target_gid(tags):
    """First goal-shaped `target:` tag's resolved goal ids, or an empty set.

    g-370-12463: a plane-qualified tag (multi-letter suffix, `target:g-X-Y-alias`)
    resolves to BOTH the suffixed token and its g-<asp>-<n> base; the legacy
    single-goal shape still resolves to itself. The caller takes the FIRST tag
    that names any goal, exactly as before — the first goal-shaped tag wins, it
    is only resolved through _resolve_gids now."""
    for t in tags:
        if not t.startswith("target:"):
            continue
        gids = _resolve_gids(t[len("target:"):])
        if gids:
            return gids
    return set()


def _started_ids(posts):
    """Every goal id a `TURN STARTED` post closes, resolved by (a) its own gid
    tag, (b) a goal-id in its text, (c) the goal of the post it replies to
    (g-370-12306: a reply carries the gid in its TEXT, not always its tags)."""
    posts_by_id = {}
    for p in posts:
        if not isinstance(p, dict):
            continue
        text = str(p.get("text") or "").lstrip()
        if not text.startswith("TURN:") or "turn-open" not in _tags_of(p):
            continue
        pid = p.get("id")
        if pid is not None:
            posts_by_id[str(pid)] = _target_gid(_tags_of(p))
    started = set()
    for p in posts:
        if not isinstance(p, dict):
            continue
        if not str(p.get("text") or "").lstrip().startswith("TURN STARTED"):
            continue
        rt = str(p.get("reply_to") or "")
        if rt:
            started.add(rt)
            target_gids = posts_by_id.get(rt)
            if target_gids:
                started |= set(target_gids)
        for t in _tags_of(p):
            cand = t[len("target:"):] if t.startswith("target:") else t
            started |= _resolve_gids(cand)
        text = str(p.get("text") or "")
        for m in _GID_RE.finditer(text):
            started.add(m.group(0))
        for m in _GID_QUALIFIED_RE.finditer(text):
            started |= _resolve_gids(m.group(0))
    return started


def parse_open_turns(posts, now=None):
    """[(goal_id, post), ...] for every OPEN, unstarted merge TURN in `posts`.

    A TURN is open when: its text starts with `TURN:`, it carries the
    `turn-open` tag, it names a goal via a goal-shaped `target:` tag, its
    `expires:` start-by (when present and parseable) has NOT passed, and no
    `TURN STARTED` reply or tag closes it. A TURN with no `expires:` tag is
    treated as still open. An expired TURN is NOT open (handoff-watch, per
    g-370-12354, records it as a miss; flooring a lapsed goal would hoist work
    whose turn is over).
    """
    now = now or datetime.now()
    started = _started_ids(posts)
    out = []
    seen = set()
    for p in posts:
        if not isinstance(p, dict):
            continue
        text = str(p.get("text") or "").lstrip()
        if not text.startswith("TURN:"):
            continue
        tags = _tags_of(p)
        if "turn-open" not in tags:
            continue
        expires = None
        for t in tags:
            if t.startswith("expires:"):
                expires = t[len("expires:"):]
        if expires:
            try:
                if now > datetime.fromisoformat(expires):
                    continue  # lapsed, not open
            except (ValueError, TypeError):
                pass  # unparseable start-by: treat as still open (selector parity)
        gids = _target_gid(tags)
        if not gids:
            continue
        live = gids - started
        if not live:
            continue  # every id this target names has a TURN STARTED: the turn is taken
        if all(g in seen for g in live):
            continue
        seen |= live
        for g in sorted(live):
            out.append((g, p))
    return out


def open_turn_goal_ids(posts, now=None):
    """Set of goal ids with an OPEN, unstarted merge TURN in `posts`."""
    return {gid for gid, _ in parse_open_turns(posts, now)}


def goal_has_open_turn(goal_id, world_dir, now=None):
    """True iff `goal_id` has an OPEN, unstarted merge TURN on the coordination
    board under `world_dir`. FAILS OPEN (False on any fault) — the daemon's
    claim gate must never wedge on a board fault."""
    try:
        board = Path(world_dir) / "board" / "coordination.jsonl"
        posts = []
        if board.exists():
            import json
            text = board.read_text(encoding="utf-8")
            for line in text.splitlines():
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    posts.append(json.loads(line))
                except ValueError:
                    continue  # one corrupt row costs that row, not the read
        return goal_id in open_turn_goal_ids(posts, now)
    except Exception:  # noqa: BLE001 — fail open toward the pre-fix state
        return False