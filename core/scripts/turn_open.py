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
    wait_for_turn(goal_id, read_posts, ...) -> (verdict, turn, reads, failed)

Run as a script (turn-wait.sh <goal_id> [--pr <Repo>#<n>]) it is a holder's watch: it ends
when an open TURN names the goal (g-370-12608), or that one PR of it (g-370-12670), and when a
merge record says that the change is merged already, so no TURN will come (g-370-12719).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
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


def _is_turn(p):
    return (isinstance(p, dict) and "turn-open" in _tags_of(p)
            and str(p.get("text") or "").lstrip().startswith("TURN:"))


def _when(p):
    """The post's `timestamp` as a naive datetime, or None when it does not parse."""
    try:
        ts = datetime.fromisoformat(str(p.get("timestamp") or ""))
    except (ValueError, TypeError):
        return None
    return ts.replace(tzinfo=None) if ts.tzinfo else ts


def _starts(posts):
    """[(index, when, reply_to, goal ids it names), ...] for every `TURN STARTED`
    post. The goal ids come from (a) its own gid tags, `target:` tags included,
    and (b) goal ids in its text (g-370-12306: a reply carries the gid in its
    TEXT, not always its tags); a plane-qualified id also names its base
    (g-370-12463)."""
    out = []
    for i, p in enumerate(posts):
        if not isinstance(p, dict):
            continue
        text = str(p.get("text") or "")
        if not text.lstrip().startswith("TURN STARTED"):
            continue
        named = set()
        for t in _tags_of(p):
            cand = t[len("target:"):] if t.startswith("target:") else t
            named |= _resolve_gids(cand)
        for m in _GID_RE.finditer(text):
            named.add(m.group(0))
        for m in _GID_QUALIFIED_RE.finditer(text):
            named |= _resolve_gids(m.group(0))
        out.append((i, _when(p), str(p.get("reply_to") or ""), named))
    return out


def _turn_started(turn, index, gid, starts, turn_ids):
    """Whether a start closes THIS TURN for `gid`. A start that replies to it does.
    A start that replies to ANOTHER TURN closes that one only, so a recurring goal's
    earlier, started TURN does not close its next one. Any other start closes it
    when it names the goal and comes after it: by timestamp when both parse, else
    by board order."""
    tid = str(turn.get("id") or "")
    t_when = _when(turn)
    for s_index, s_when, reply_to, named in starts:
        if reply_to and reply_to == tid:
            return True
        if reply_to in turn_ids:
            continue
        if gid not in named:
            continue
        if s_when is not None and t_when is not None:
            if s_when >= t_when:
                return True
        elif s_index > index:
            return True
    return False


def parse_open_turns(posts, now=None, only=None):
    """[(goal_id, post), ...] for every OPEN, unstarted merge TURN in `posts` that `only` (a
    test on the TURN post) accepts, all of them when `only` is None. A TURN it rejects still
    takes its TURN STARTED reply.

    A TURN is open when: its text starts with `TURN:`, it carries the
    `turn-open` tag, it names a goal via a goal-shaped `target:` tag, its
    `expires:` start-by (when present and parseable) has NOT passed, and no
    `TURN STARTED` reply or tag closes it. A TURN with no `expires:` tag is
    treated as still open. An expired TURN is NOT open (handoff-watch, per
    g-370-12354, records it as a miss; flooring a lapsed goal would hoist work
    whose turn is over).
    """
    now = now or datetime.now()
    starts = _starts(posts)
    turn_ids = {str(p.get("id")) for p in posts if _is_turn(p) and p.get("id") is not None}
    out = []
    seen = set()
    for index, p in enumerate(posts):
        if not isinstance(p, dict):
            continue
        text = str(p.get("text") or "").lstrip()
        if not text.startswith("TURN:") or (only is not None and not only(p)):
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
        live = {g for g in gids
                if not _turn_started(p, index, g, starts, turn_ids)}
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


# The PR a TURN is for, from its first words: `TURN: <Repo> PR <n> -> <branch> (<goal>)`. One goal
# may carry several PRs, each with a TURN of its own ().
_TURN_PR_RE = re.compile(r"\s*TURN:\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s+PR\s+(\d+)\b")


def _pr_parts(pr):
    """(repo in lower case or "", number) of a PR given as `<Repo>#<n>` or `<n>`."""
    m = re.fullmatch(r"(?:([A-Za-z0-9][A-Za-z0-9._-]*)#)?(\d+)", pr)
    if not m:
        raise ValueError("--pr takes <Repo>#<n> or <n>, not %r" % pr)
    return (m.group(1) or "").lower(), m.group(2)


def _names_pr(pr):
    """A test for TURN posts of one PR, given as `<Repo>#<n>` (or `<n>`, any repo)."""
    repo, number = _pr_parts(pr)

    def wanted(post):
        hit = _TURN_PR_RE.match(str(post.get("text") or ""))
        return bool(hit) and hit.group(2) == number and (not repo or hit.group(1).lower() == repo)

    return wanted


# A HOLDER'S WATCH (). The sequencer's wake of a TURN's goal leaves a CLAIMED goal
# alone, and claim-top's hint reaches only a Body that claims, so a session that keeps its goal
# claimed while its PR waits hears of the TURN only by watching the board itself. Run as a
# background task, this process ends when the TURN opens, and the harness re-invokes the session.
# The window must cover the start-bys, not just the watch's own age: long-lead TURNs
# carry start-bys about 24 h out ( F1 — 50 of 321 TURNs in 14 days; measured 2026-12-23:
# a TURN posted 7 h earlier with a 24 h start-by gave wait_for_turn = timeout while the goal stayed
# open). 26 h = the 24 h start-by plus margin; the daemon parses a <int><s|m|h|d> duration.
_WAIT_SINCE = "26h"

# A TURN with no `expires:` tag has this long to start (rules b and c; the sequencer's own
# TURN_START_MINUTES).
TURN_START_MINUTES = 30


# A MERGE WITHOUT A TURN (). The merge job lands several READY changes as one set and
# posts one record, tagged `merged-record`, the repo in lower case, and `pr-<n>` and `target:<goal>`
# for each of them. Measured 2026-12-28: PR 2195 was merged so at 11:13Z, and its holder's watch,
# which knew only TURNs, waited on for a TURN that could not come any more.
def _merge_record_of(goal_id, records, start, pr=None):
    """The newest of `records` that says the holder's change is merged, or None. With `pr` it must
    name that PR, and its repo or, for a bare number, the goal: two repos can both have a PR of that
    number. Without `pr` it must name the goal and be posted since `start`: an older one is about
    another PR of the goal."""
    repo, number = _pr_parts(pr) if pr else ("", "")
    for post in sorted(records, key=lambda p: str(p.get("timestamp") or ""), reverse=True):
        tags = _tags_of(post)
        if "merged-record" not in tags:
            continue
        if pr:
            if "pr-" + number in tags and (repo in tags if repo else "target:" + goal_id in tags):
                return post
        elif "target:" + goal_id in tags and (_when(post) or start) >= start:
            return post
    return None


def _open_turn_of(goal_id, turns, read_posts, now, wanted=None):
    """The open, unstarted TURN post for `goal_id` among `turns` that `wanted` accepts, or None.
    A `TURN STARTED` reply need not carry the tag the first read filters on (g-370-12268), so the
    replies are read from the TURN's own time. If that read fails the TURN stays open: its
    start-by is still ahead."""
    wanted = wanted or (lambda p: True)
    first = next((p for g, p in parse_open_turns(turns, now, wanted) if g == goal_id), None)
    if first is None:
        return None
    later = read_posts(str(first.get("timestamp") or "")[:19] or _WAIT_SINCE, None)
    if later is None:
        return first
    ids = {p.get("id") for p in turns}
    rows = turns + [p for p in later if p.get("id") not in ids]
    # A TURN RESULT ends a TURN too (); parse_open_turns reads only TURN STARTED. The
    # ended TURN stays in the rows, so its TURN STARTED reply cannot close a later one ().
    ended = {p.get("reply_to") for p in rows
             if str(p.get("text") or "").lstrip().startswith("TURN RESULT")}
    return next((p for g, p in parse_open_turns(rows, now, lambda p: p.get("id") not in ended and wanted(p))
                 if g == goal_id), None)


# A HOLDER THAT HANDS ITS TURN ON (). A READY may name another session to take the
# turn. When that session is busy or cut off, no other session acts, and the job ends the TURN
# at its start-by (PR 1052, 2026-12-24). With `takeover_min` the holder's watch stays quiet until
# the TURN is that close to its start-by with no TURN STARTED, so the holder can still start it.
def _takeover_due(turn, now, takeover_min):
    """True once `turn` is within `takeover_min` minutes of its start-by: the `expires:` tag, else
    TURN_START_MINUTES after it opened."""
    expires = next((t[len("expires:"):] for t in _tags_of(turn) if t.startswith("expires:")), "")
    try:
        start_by = datetime.fromisoformat(expires)
    except ValueError:
        opened = _when(turn)
        if opened is None:
            return True
        start_by = opened + timedelta(minutes=TURN_START_MINUTES)
    return now >= start_by - timedelta(minutes=takeover_min)


def wait_for_turn(goal_id, read_posts, now_fn=None, sleep=None, every_s=60, timeout_s=21600,
                  max_failures=10, takeover_min=None, pr=None):
    """Poll until an open, unstarted TURN names `goal_id`. With `pr` (`<Repo>#<n>`) only that PR's
    TURN counts: a goal may carry several PRs, and another one's TURN is not the holder's (g-370-12670).

    With `takeover_min` (g-370-12636: a holder that handed its turn to another session) the open
    TURN ends the watch only once it is that close to its start-by. A started TURN never ends it,
    so a later TURN of the same goal (a second PR) is still watched (g-370-12636). For the same
    reason such a watch ends on a merge record only when `pr` names the PR.

    read_posts(since, tag) returns the coordination posts (a list), or None when the read failed.
    Returns (verdict, post_or_None, reads, failed_reads). verdict is 'open' (the post is the TURN),
    'merged' (the post is the merge record), 'timeout', or 'unreadable' (`max_failures` polls failed
    in a row, so the watch sees nothing)."""
    now_fn = now_fn or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    sleep = sleep or time.sleep
    wanted = _names_pr(pr) if pr else None
    start = now_fn()
    reads = failed = in_a_row = 0
    while True:
        turns = read_posts(_WAIT_SINCE, "turn-open")
        reads += 1
        turn = None
        if turns is None:
            failed += 1
            in_a_row += 1
            if in_a_row >= max_failures:
                return "unreadable", None, reads, failed
        else:
            in_a_row = 0
            turn = _open_turn_of(goal_id, turns, read_posts, now_fn(), wanted)
            if turn is not None and (takeover_min is None
                                     or _takeover_due(turn, now_fn(), takeover_min)):
                return "open", turn, reads, failed
            if turn is None and (takeover_min is None or pr):
                record = _merge_record_of(goal_id, read_posts(_WAIT_SINCE, "merged-record") or [], start, pr)
                if record is not None:
                    return "merged", record, reads, failed
        # A takeover watch does not time out while a TURN waits unstarted: its start-by bounds it
        # (a long-lead start-by is about 24 h, past the 6 h default) ().
        if (now_fn() - start).total_seconds() >= timeout_s and turn is None:
            return "timeout", None, reads, failed
        sleep(every_s)


def _read_coordination(since, tag):
    """The coordination posts since `since` (a span like 6h, or a timestamp), optionally with one
    tag, through the board reader; None when the read failed."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv

    args = ["--channel", "coordination", "--since", since] + (["--tag", tag] if tag else []) + ["--json"]
    try:
        proc = subprocess.run(bash_cmd(str(Path(__file__).resolve().parent / "board-read.sh"), *args),
                              capture_output=True, encoding="utf-8", errors="replace", timeout=90)
        if proc.returncode != 0:
            return None
        return [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="turn-wait.sh",
                                 description="End when an open merge TURN names the goal.")
    ap.add_argument("goal_id")
    ap.add_argument("--every", type=int, default=60, help="seconds between board reads (default 60)")
    ap.add_argument("--timeout-min", type=int, default=360,
                    help="give up after this many minutes (default 360)")
    ap.add_argument("--takeover", type=int, metavar="MIN",
                    help="your READY names another session to take the turn: end only when the TURN "
                         "is still unstarted MIN minutes before its start-by (start it yourself)")
    ap.add_argument("--pr", metavar="REPO#N",
                    help="watch only the TURN of this PR (a goal may carry several PRs)")
    a = ap.parse_args(argv)
    if a.pr is not None:
        try:
            _names_pr(a.pr)
        except ValueError as exc:
            ap.error(str(exc))
    if a.takeover is not None and a.takeover < 1:
        ap.error("--takeover takes minutes, 1 or more")
    if not _resolve_gids(a.goal_id):
        ap.error("not a goal id: %r" % a.goal_id)
    print("turn-wait: watching the coordination board for an open TURN of %s%s (every %ss, up to %s min)"
          % (a.goal_id, " for PR %s" % a.pr if a.pr else "", a.every, a.timeout_min), flush=True)
    verdict, turn, reads, failed = wait_for_turn(a.goal_id, _read_coordination,
                                                 every_s=max(a.every, 5), timeout_s=a.timeout_min * 60,
                                                 takeover_min=a.takeover, pr=a.pr)
    if verdict == "open":
        expires = next((t[len("expires:"):] for t in _tags_of(turn) if t.startswith("expires:")), "")
        if a.takeover is not None:
            print("NOBODY STARTED the TURN of %s and it has %d min or less left. Read the board once "
                  "more; with no TURN STARTED there, the turn is yours again: tell the session you "
                  "named to leave it." % (a.goal_id, a.takeover))
        print("TURN OPEN for %s: %s opened %s, start by %s. Post the TURN STARTED reply to that post "
              "FIRST, then merge in your turn. If this TURN has a dedicated lane hold, post the "
              "hold status BEFORE merging (g-370-12614 F3)." % (
                  a.goal_id, turn.get("id"), str(turn.get("timestamp") or "")[:19], expires or "not stated"))
        return 0
    if verdict == "merged":
        prs = ", ".join(t[len("pr-"):] for t in _tags_of(turn) if t.startswith("pr-"))
        print("MERGED ALREADY for %s: %s of %s says so (it merged PR %s), and no TURN comes for it. The "
              "build of that merge is reported as a reply to that post: read it before you close the goal."
              % (a.goal_id, turn.get("id"), str(turn.get("timestamp") or "")[:19], prs))
        return 5
    if verdict == "unreadable":
        print("turn-wait: the board read failed %d times in a row, so this watch sees nothing. "
              "Check the board by hand, or release the goal." % failed)
        return 4
    if a.takeover is not None:
        print("turn-wait: no TURN of %s needed you in %s min (%d reads, %d failed). Run this again only "
              "if a TURN of it is still to come." % (a.goal_id, a.timeout_min, reads, failed))
        return 3
    print("turn-wait: no open TURN for %s in %s min (%d reads, %d failed). Run this again to keep "
          "watching, or release the goal so the sequencer's wake can reach a worker."
          % (a.goal_id, a.timeout_min, reads, failed))
    return 3


if __name__ == "__main__":
    sys.exit(main())
