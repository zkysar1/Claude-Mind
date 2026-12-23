#!/usr/bin/env python3
"""Make /prime's board and insight reads and print the rendered lines.

/prime Phase 2 had the model make five reads in a fixed order with no branch
between them (steps 6, 7, 8 and 10), then render them by hand: one line per
coordination post from seven per-type templates, an `[HH:MM] author: text
[tags]` line per reasoning musing (the last 10), and the insights block with
its count, its newest five lines and a curation-debt suffix at 50 or more.
This script makes the same reads, with the same arguments, in the same order:

  board-read.sh --channel coordination --since 2h --json --mark-read
  board-read.sh --channel general --since 24h --tag forge --mark-read
  board-read.sh --channel reasoning --since 24h --json --mark-read
  insights-read.sh --count
  insights-read.sh --newest 5 --brief

The board reads mark each displayed post read (g-304-03), as the skill's did.
Nothing here marks an insight processed: prime is a read surface, and curation
is /felt-sense-checkin's. Insights are the agent's own reasoning notes from
capture-insights.py; without this read they pile up unread.

Prints up to four blocks, each omitted when its section is empty:
  Coordination (2h):                    one line per post
  Forge (24h):                          the board's own lines, id lines dropped
  Recent musings (cross-agent, 24h):    the last 10
  Recent insights (self, N unprocessed[ — consider /felt-sense-checkin to curate]):

A read that fails, times out or prints output this script cannot parse prints
"<section>: not read (<reason>)" in place of its block, never an empty block or
a zero, and the other reads still run. insights-read.sh prints 0 when no agent
dir resolves, so with neither MIND_AGENT_DIR nor MIND_AGENT set (its own
resolution, through _paths.sh) the insights section is "not read (no agent
dir)" and insights-read.sh is not called.

Usage: prime-board-lines.py [--selftest]
Exit 0 always: priming must never block on a display.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from goal_id_patterns import GOAL_ID_ANCHORED  # noqa: E402  (needs the path insert above)

TIMEOUT = 60
MUSINGS_SHOWN = 10
CURATE_AT = 50

COORD = ("board-read.sh", "--channel", "coordination", "--since", "2h", "--json", "--mark-read")
FORGE = ("board-read.sh", "--channel", "general", "--since", "24h", "--tag", "forge", "--mark-read")
REASONING = ("board-read.sh", "--channel", "reasoning", "--since", "24h", "--json", "--mark-read")
INSIGHT_COUNT = ("insights-read.sh", "--count")
INSIGHT_BRIEF = ("insights-read.sh", "--newest", "5", "--brief")
READS = (COORD, FORGE, REASONING, INSIGHT_COUNT, INSIGHT_BRIEF)

H_COORD = "Coordination (2h)"
H_FORGE = "Forge (24h)"
H_MUSINGS = "Recent musings (cross-agent, 24h)"
H_INSIGHTS = "Recent insights (self)"

_EMPTY_CHANNEL = re.compile(r"^Channel '[^']*' is empty or does not exist\.$")
_FOOTER = re.compile(r"^-- (?:(\d+) message\(s\);|0 messages matched;)")
_UNCOVERED = re.compile(r"NOT (?:verified|fully) ?")  # board.py's footer when a store refresh failed


class Unread(Exception):
    """A read that cannot be trusted; its message is the reason shown."""


def _run(script, *args):
    from _runtime_bash import bash_cmd
    # _platform.sh exported MSYS_NO_PATHCONV=1 for this script's own start. insights-read.sh does not
    # source it: with the flag inherited it hands a Windows python /c/... and reads 0 insights.
    env = {k: v for k, v in os.environ.items() if k != "MSYS_NO_PATHCONV"}
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=TIMEOUT)


def read(run, call):
    """stdout of one read, or Unread naming why it cannot be used."""
    try:
        p = run(*call)
    except subprocess.TimeoutExpired:
        raise Unread(f"{call[0]} timed out after {TIMEOUT}s")
    except OSError as e:
        raise Unread(f"{call[0]}: {str(e)[:100]}")
    if p.returncode != 0:
        tail = [ln.strip() for ln in (p.stderr or "").splitlines() if ln.strip()]
        raise Unread(f"{call[0]} exit {p.returncode}" + (f": {tail[-1][:100]}" if tail else ""))
    return p.stdout or ""


def posts(stdout):
    """The JSONL posts of a --json board read ([] for an empty or absent channel)."""
    if _EMPTY_CHANNEL.match(stdout.strip()):
        return []
    out = []
    for ln in stdout.splitlines():
        if not ln.strip():
            continue
        try:
            p = json.loads(ln)
        except ValueError:
            raise Unread("unparseable output")
        if not isinstance(p, dict):
            raise Unread("unparseable output")
        out.append(p)
    return out


def _one_line(v):
    return " ".join(str(v if v is not None else "").split())


def _tags(p):
    t = p.get("tags")
    return [str(x) for x in t] if isinstance(t, list) else []


def _goal_id(p):
    for t in _tags(p):
        cand = t.split(":", 1)[-1]
        if GOAL_ID_ANCHORED.match(cand):
            return cand
    return "?"


def coord_line(p):
    """Step 6's templates; an untyped or status post is shown as is."""
    author = p.get("author") or "?"
    typ = p.get("type") or "status"
    text = _one_line(p.get("text"))
    tags = _tags(p)
    if typ == "claim":
        return f"{author} is working on {_goal_id(p)}"
    if typ == "complete":
        return f"{author} completed {_goal_id(p)}"
    if typ == "handoff":
        return f"{author} completed {_goal_id(p)}: {text}"
    if typ == "blocked":
        return f"{author} is blocked: {text}"
    if typ == "encoding":
        return f"{author} encoding {tags[0] if tags else '?'}"
    if typ == "release":
        return f"{author} released {_goal_id(p)}: {text}"
    if typ == "status":
        return f"{author}: {text}"
    return f"{author} ({typ}): {text}"


def _hhmm(ts):
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return "??:??"
    if t.tzinfo:
        t = t.astimezone(timezone.utc)  # project timestamps are naive UTC
    return t.strftime("%H:%M")


def musing_line(p):
    tags = _tags(p)
    line = f"[{_hhmm(p.get('timestamp'))}] {p.get('author') or '?'}: {_one_line(p.get('text'))}"
    return line + (f"   [{', '.join(tags)}]" if tags else "")


def forge_lines(stdout):
    """The message lines of the human-form forge read ([] when it matched none), and the footer
    too when it says the window was not covered: that is not a clean empty read."""
    if _EMPTY_CHANNEL.match(stdout.strip()):
        return []
    lines = stdout.splitlines()
    at = next((i for i in range(len(lines) - 1, -1, -1) if _FOOTER.match(lines[i])), None)
    if at is None:
        raise Unread("unparseable output (no footer)")
    n = int(_FOOTER.match(lines[at]).group(1) or 0)
    body = lines[:at]
    if sum(1 for ln in body if ln.startswith("  id: ")) != n:
        raise Unread("unparseable output (message count differs from footer)")
    shown = [ln for ln in body if ln.strip() and not ln.startswith("  id: ")]
    return shown + ([lines[at]] if _UNCOVERED.search(lines[at]) else [])


def _block(header, lines):
    return [f"{header}:"] + [f"  {ln}" for ln in lines] if lines else []


def render(run, agent_resolvable):
    """Every printed line, reads made in READS order."""
    out = []

    def section(header, build):
        try:
            out.extend(build())
        except Unread as e:
            out.append(f"{header}: not read ({e})")
        except Exception as e:  # a bug here must not block priming either
            out.append(f"{header}: not read ({type(e).__name__}: {str(e)[:100]})")

    section(H_COORD, lambda: _block(H_COORD, [coord_line(p) for p in posts(read(run, COORD))]))
    section(H_FORGE, lambda: _block(H_FORGE, forge_lines(read(run, FORGE))))
    section(H_MUSINGS, lambda: _block(
        H_MUSINGS, [musing_line(p) for p in posts(read(run, REASONING))[-MUSINGS_SHOWN:]]))

    def insights():
        if not agent_resolvable:
            raise Unread("no agent dir")
        raw = read(run, INSIGHT_COUNT).strip()
        if not raw.isascii() or not raw.isdigit():
            raise Unread("unparseable count")
        brief = [ln for ln in read(run, INSIGHT_BRIEF).splitlines() if ln.strip()]
        count = int(raw)
        if count == 0 or not brief:
            return []
        suffix = " — consider /felt-sense-checkin to curate" if count >= CURATE_AT else ""
        return _block(f"Recent insights (self, {count} unprocessed{suffix})", brief)

    section(H_INSIGHTS, insights)
    return out


def _agent_resolvable():
    # _paths.sh: AGENT_DIR is the MIND_AGENT_DIR override, else agent_dir($MIND_AGENT), else "".
    return bool(os.environ.get("MIND_AGENT_DIR") or os.environ.get("MIND_AGENT"))


def _selftest():
    def ok(stdout):
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    def jl(*recs):
        return "".join(json.dumps(r) + "\n" for r in recs)

    forge = ("[2026-12-22T09:00:00] beta: forged x [forge]\n  id: m1\n\n"
             "-- 1 message(s); window covered 2026-12-22T09:00:00 .. 2026-12-22T09:00:00; "
             "filters: channel=general since=24h tag=forge")
    replies = {
        COORD: ok(jl({"author": "beta", "type": "claim", "tags": ["claim", "g-001-02", "beta"]},
                     {"author": "gamma", "type": "release", "text": "gave\nup", "tags": ["g-001-03", "x"]},
                     {"author": "delta", "text": "hello"})),
        FORGE: ok(forge),
        REASONING: ok(jl(*({"author": "a", "text": f"m{i}", "timestamp": f"2026-12-22T10:{i:02d}:00",
                            "tags": ["t"] if i == 11 else []} for i in range(12)))),
        INSIGHT_COUNT: ok("51\n"),
        INSIGHT_BRIEF: ok("2026-12-22 10:00  one\n"),
    }
    calls = []

    def run(*call):
        calls.append(call)
        return replies[call]

    got = render(run, True)
    assert calls == list(READS), calls
    assert got == [
        "Coordination (2h):", "  beta is working on g-001-02", "  gamma released g-001-03: gave up",
        "  delta: hello",
        "Forge (24h):", "  [2026-12-22T09:00:00] beta: forged x [forge]",
        "Recent musings (cross-agent, 24h):"] + [f"  [10:{i:02d}] a: m{i}" for i in range(2, 11)] + [
        "  [10:11] a: m11   [t]",
        "Recent insights (self, 51 unprocessed — consider /felt-sense-checkin to curate):",
        "  2026-12-22 10:00  one"], got
    replies[COORD] = SimpleNamespace(returncode=1, stdout="", stderr="no daemon\n")
    replies[REASONING] = ok("not json\n")
    replies[FORGE] = ok("-- 0 messages matched; filters: channel=general\n   (empty is scoped)")
    got = render(run, False)
    assert got[0] == "Coordination (2h): not read (board-read.sh exit 1: no daemon)", got
    assert got[1:] == ["Recent musings (cross-agent, 24h): not read (unparseable output)",
                       "Recent insights (self): not read (no agent dir)"], got
    print("prime-board-lines selftest: ok")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        _selftest()
        return 0
    for line in render(_run, _agent_resolvable()):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
