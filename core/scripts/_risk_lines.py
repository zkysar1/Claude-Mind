#!/usr/bin/env python3
"""_risk_lines.py -- the ONE reader of the program risk list and of its readings.

The list is the knowledge-tree node program-risks: one "## rl-<slug>: <title>"
section per line, each holding one yaml block. A line is an OPEN CONDITION of
the Program: something its plan needs that no step of the plan gives. It says
what must hold, how that is read, the limit and why, and what the fleet does
the same day when it stops holding. Schema, derivation and upkeep:
core/config/conventions/risk-lines.md.

Every consumer reads through this module and none parses the node or the
readings itself:
  * risk-lines.py               the tick (readings, answers) and the commands
  * self-assess-and-decide.sh   the reviews' second answer, refocus | look | hold
  * goal-selector.py            criterion outcome_alignment: answers first, adding to the trouble last

Contract: nothing here raises, reads the environment, or writes. An ABSENT list
is inert for the selector (no lanes) and a reason to look for the reviews. An
unusable line is named in "problems" and its neighbours still count. Every path
and the clock are arguments, so the daemon can call it.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import yaml
from _yaml_load import safe_load as _safe_load

NODE_KEY = "program-risks"
# A fixed path, on purpose: a permanent spot every world has, read by plain code.
NODE_RELPATH = "knowledge/tree/system/" + NODE_KEY + ".md"
# world/telemetry/**/*.jsonl already merges by line union across boxes
# (coordination_merge.merge_handler_for), so the readings need no handler of their own.
READINGS_PREFIX = "telemetry/risk-line-readings-"
EVERY_PROGRAM = "every program"          # "protects" of a line no Program passage is quoted for
MAX_LINES = 15                           # past this the list is a catalogue, and nobody owns it
MIN_QUOTE_CHARS = 12                    # a shorter quote can match anywhere: it is a list problem, not coverage

# The id ends at a space, a colon or the end of the heading: "## rl-pile_two: x" is a malformed heading, never the id "rl-pile".
LINE_HEAD_RE = re.compile(r"^##\s+(rl-[a-z0-9]+(?:-[a-z0-9]+)*)(?=\s|:|$)\s*:?\s*(.*?)\s*$")
NO_LINE_HEAD_RE = re.compile(r"^##\s+parts of the program that need no line\b", re.IGNORECASE)
FENCE = "\x60\x60\x60"
LINE_KEYS = frozenset({
    "holds", "protects", "reads", "limit_because", "every_hours", "by", "warn_days",
    "then", "answered_by", "adds_to_it", "status", "retired_because"})
READ_TYPES = frozenset({"metric_threshold", "command_succeeds"})
EVERY_HOURS_DEFAULT, EVERY_HOURS_MAX = 24.0, 720.0
WARN_DAYS_DEFAULT, WARN_DAYS_MAX = 7.0, 90.0
TREND_DAYS = 7.0                         # the slope is taken over this much history
CONFIRM_MINUTES = 15                     # trouble is a limit missed at two moments this far apart
TROUBLE = ("crossed", "heading")         # every state, and what it means: the convention's "States"
CALM = ("ok", "waiting")


# ------------------------------------------------------------------ small helpers


def node_path(world_dir) -> Path:
    return Path(world_dir) / NODE_RELPATH


def readings_paths(world_dir, now: datetime) -> List[Path]:
    """This month's file and the one before: enough history for every state, and a
    bound on what one append rewrites."""
    first = now.replace(day=1)
    before = first - timedelta(days=1)
    return [Path(world_dir) / (READINGS_PREFIX + d.strftime("%Y-%m") + ".jsonl") for d in (before, first)]


def when(value) -> Optional[datetime]:
    """A naive-UTC datetime from a yaml or json stamp; None when there is none."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        got = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    return got.astimezone(timezone.utc).replace(tzinfo=None) if got.tzinfo else got


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _ids(value) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v).strip() for v in value if isinstance(v, str) and v.strip()]


def _flat(text: str) -> str:
    """Text as the passage check compares it: no markdown marks, one space, no case."""
    return " ".join(re.sub(r"[*_\x60>#|]", " ", str(text or "")).split()).lower()


def plain(value) -> str:
    """A number as a person writes it: 41, not 41.0."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def stands(state: Dict[str, Any]) -> str:
    """Where a line stands, as a person says it."""
    value = state["value"]
    if value is None:
        return "not read yet"
    if isinstance(value, bool):
        return "the last look says " + ("yes" if value else "no")
    return "it reads %s, the limit is %s" % (plain(value), state["limit"])


# -------------------------------------------------------------------- the list


def _sections(text: str) -> List[Tuple[str, List[str]]]:
    """[(heading line, body lines)] of every ## section; fenced text never opens one."""
    out: List[Tuple[str, List[str]]] = []
    fenced = False
    for ln in text.replace("\r\n", "\n").split("\n"):
        if ln.lstrip().startswith(FENCE):
            fenced = not fenced
        if not fenced and re.match(r"^#{1,2}\s", ln):
            out.append((ln, []))
        elif out:
            out[-1][1].append(ln)
    return out


def _yaml_block(body: List[str]) -> Tuple[Any, Optional[str]]:
    """(value, problem) of the section's one yaml block."""
    blocks, cur = [], None
    for ln in body:
        s = ln.strip()
        if cur is None and s.lower() in (FENCE + "yaml", FENCE + "yml"):
            cur = []
        elif cur is not None and s == FENCE:
            blocks.append("\n".join(cur))
            cur = None
        elif cur is not None:
            cur.append(ln)
    if cur is not None:
        return None, "its yaml block is never closed"
    if len(blocks) != 1:
        return None, "it needs exactly one yaml block (it has %d)" % len(blocks)
    try:
        return _safe_load(blocks[0]), None
    except yaml.YAMLError as e:
        return None, "its yaml does not parse: " + " ".join(str(e).split())[:160]


def _line(line_id: str, title: str, raw: Any) -> Tuple[Dict[str, Any], List[str]]:
    """(line, problems). A line with a problem is never evaluated."""
    bad: List[str] = []
    if not isinstance(raw, dict):
        return {"id": line_id, "title": title}, ["its yaml block is not a mapping"]
    unknown = sorted(str(k) for k in raw if k not in LINE_KEYS)
    if unknown:
        bad.append("unknown key(s): " + ", ".join(unknown))
    for key in ("holds", "protects", "then"):
        if not (isinstance(raw.get(key), str) and raw[key].strip()):
            bad.append(key + " is missing")
    protects = str(raw.get("protects") or "").strip()
    if protects and protects.lower() != EVERY_PROGRAM and len(_flat(protects)) < MIN_QUOTE_CHARS:
        bad.append("protects is only %d characters; a quote under %d can match anywhere, "
                   "so it reads as coverage without covering: copy a real passage" % (
                       len(_flat(protects)), MIN_QUOTE_CHARS))
    status = str(raw.get("status") or "active").strip().lower()
    if status not in ("active", "retired"):
        bad.append("status must be active or retired")
    if status == "retired" and not str(raw.get("retired_because") or "").strip():
        bad.append("a retired line says why in retired_because")
    reads = raw.get("reads")
    hand = lo = hi = None
    if not isinstance(reads, dict):
        bad.append("reads is missing (a reading by command, or {hand: <question>})")
        reads = {}
    elif "hand" in reads:
        hand = str(reads.get("hand") or "").strip()
        if not hand or len(reads) != 1:
            bad.append("a hand look is {hand: <the question to answer>} and nothing else")
    else:
        if reads.get("type") not in READ_TYPES:
            bad.append("reads.type must be one of " + ", ".join(sorted(READ_TYPES)))
        if not str(reads.get("command") or "").strip():
            bad.append("reads.command is missing")
        if reads.get("type") == "metric_threshold":
            lo, hi = _number(reads.get("min")), _number(reads.get("max"))
            if lo is None and hi is None:
                bad.append("reads needs a max or a min, as a number")
            elif not str(raw.get("limit_because") or "").strip():
                bad.append("limit_because is missing: say what in the plan makes this the limit")
    every = raw.get("every_hours", EVERY_HOURS_DEFAULT)
    warn = raw.get("warn_days", WARN_DAYS_DEFAULT)
    if _number(every) is None or not 1 <= every <= EVERY_HOURS_MAX:
        bad.append("every_hours must be a number from 1 to %d" % EVERY_HOURS_MAX)
        every = EVERY_HOURS_DEFAULT
    if _number(warn) is None or not 0 <= warn <= WARN_DAYS_MAX:
        bad.append("warn_days must be a number from 0 to %d" % WARN_DAYS_MAX)
        warn = WARN_DAYS_DEFAULT
    by = when(raw.get("by"))
    if raw.get("by") is not None and by is None:
        bad.append("by is not a date")
    return {
        "id": line_id, "title": title or str(raw.get("holds") or "").strip(),
        "holds": str(raw.get("holds") or "").strip(),
        "protects": str(raw.get("protects") or "").strip(),
        "reads": reads, "hand": hand, "min": lo, "max": hi,
        "limit_because": str(raw.get("limit_because") or "").strip(),
        "every_hours": float(every), "warn_days": float(warn), "by": by,
        "then": str(raw.get("then") or "").strip(),
        "answered_by": _ids(raw.get("answered_by")), "adds_to_it": _ids(raw.get("adds_to_it")),
        "status": status,
    }, bad


def parse(text: str) -> Dict[str, Any]:
    """{lines, problems, no_line_needed} of the node's markdown."""
    res: Dict[str, Any] = {"lines": [], "problems": [], "no_line_needed": {}}
    seen = set()
    for head, body in _sections(text):
        if NO_LINE_HEAD_RE.match(head):
            got, bad = _yaml_block(body)
            if bad is None and not isinstance(got or {}, dict):
                bad = "it is not a mapping of <part>: <why it needs none>"
            if bad:
                res["problems"].append({"where": head.lstrip("# "), "what": bad})
                continue
            for part, why in (got or {}).items():
                if str(why or "").strip():
                    res["no_line_needed"][str(part).strip()] = str(why).strip()
                else:
                    res["problems"].append({"where": str(part), "what": "it gives no reason for needing no line"})
            continue
        m = LINE_HEAD_RE.match(head)
        if not m:
            if re.match(r"^##\s+rl\b", head, re.IGNORECASE):
                res["problems"].append({"where": head.lstrip("# "), "what": "a line's heading is '## rl-<lowercase-words>: <title>'"})
            continue
        raw, bad = _yaml_block(body)
        line, bads = _line(m.group(1), m.group(2), raw) if bad is None else ({"id": m.group(1)}, [bad])
        if m.group(1) in seen:
            bads = bads + ["two lines have this id"]
        seen.add(m.group(1))
        if bads:
            res["problems"].extend({"where": m.group(1), "what": b} for b in bads)
        else:
            res["lines"].append(line)
    n = len(active(res["lines"]))
    if n > MAX_LINES:
        res["problems"].append({"where": NODE_KEY, "what": "%d active lines; the list holds at most %d: merge or retire some" % (n, MAX_LINES)})
    return res


def load(path) -> Dict[str, Any]:
    """{path, present, error, lines, problems, no_line_needed}. Never raises."""
    p = Path(path)
    res: Dict[str, Any] = {"path": str(p), "present": False, "error": None,
                           "lines": [], "problems": [], "no_line_needed": {}}
    try:
        if not p.is_file():
            return res
        res["present"] = True
        res.update(parse(p.read_text(encoding="utf-8")))
    except Exception as e:  # undecodable or unreadable: the caller picks the direction
        res["error"] = "%s: %s" % (type(e).__name__, e)
    return res


def active(lines: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [ln for ln in lines if ln.get("status") == "active"]


def limit_text(line: Dict[str, Any]) -> str:
    """The limit in words; a line read as yes or no has "yes" for its limit."""
    parts = []
    if line.get("max") is not None:
        parts.append("at most " + plain(line["max"]))
    if line.get("min") is not None:
        parts.append("at least " + plain(line["min"]))
    return " and ".join(parts) or "yes"


# ---------------------------------------------------------------- the readings


def load_readings(world_dir, now: datetime) -> List[Dict[str, Any]]:
    """Every row of the last two monthly files, oldest first. A line that does not
    parse is skipped; each row gains "_at" (its time as a datetime)."""
    rows: List[Dict[str, Any]] = []
    for path in readings_paths(world_dir, now):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for ln in text.splitlines():
            try:
                row = json.loads(ln) if ln.strip() else None
            except ValueError:
                continue
            at = when(row.get("at")) if isinstance(row, dict) else None
            if at is not None:
                row["_at"] = at
                rows.append(row)
    rows.sort(key=lambda r: r["_at"])
    return rows


def read_world(world_dir, now: datetime, refresh: Callable[[Path], Any] = lambda p: None):
    """(list, readings, Program text) of one world. "refresh" brings a shared file in
    before it is read (the storage backend's); the default reads what is on disk."""
    program = Path(world_dir) / "program.md"
    for p in [node_path(world_dir), program] + readings_paths(world_dir, now):
        try:
            refresh(p)
        except Exception:  # absent or unreachable: the local copy is read
            pass
    try:
        text = program.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = UNREADABLE_PROGRAM  # it is there but cannot be decoded: not an absence
    except OSError:
        text = UNREADABLE_PROGRAM if program.exists() else ""  # present-but-unreadable vs absent
    return load(node_path(world_dir)), load_readings(world_dir, now), text


def holds_now(line: Dict[str, Any], row: Dict[str, Any]) -> Optional[bool]:
    """Whether the reading is inside the line's CURRENT limit (a changed limit
    re-reads the past); None when the row is not a measurement."""
    value = _number(row.get("value"))
    if value is not None and (line.get("min") is not None or line.get("max") is not None):
        return ((line.get("max") is None or value <= line["max"])
                and (line.get("min") is None or value >= line["min"]))
    return row["holds"] if isinstance(row.get("holds"), bool) else None


def _readings_of(line, rows) -> Tuple[List[Tuple[datetime, bool, Optional[float]]], List[datetime]]:
    good, failed = [], []
    for r in rows:
        if r.get("line") != line["id"] or r.get("kind") != "reading":
            continue
        ok = holds_now(line, r)
        if ok is None:
            failed.append(r["_at"])
        else:
            good.append((r["_at"], ok, _number(r.get("value"))))
    return good, failed


def _failing_since(good) -> Optional[datetime]:
    """When the unbroken run of failing readings that ends at the last one began. Two
    boxes reading in the same minute are one look, so the run is timed, not counted."""
    start = None
    for at, ok, _v in reversed(good):
        if ok:
            break
        start = at
    return start


def _confirmed(good) -> bool:
    since = _failing_since(good)
    return since is not None and good[-1][0] - since >= timedelta(minutes=CONFIRM_MINUTES)


def days_to_limit(line, good, now: datetime) -> Optional[float]:
    """Days until the limit at the last week's pace, or None (no limit, under three
    readings, under a day of history, or moving away from it). The pace is the
    median of all pairwise slopes, so one odd reading does not set it."""
    pts = [(at, v) for at, _ok, v in good if v is not None and now - at <= timedelta(days=TREND_DAYS)]
    if len(pts) < 3 or pts[-1][0] - pts[0][0] < timedelta(days=1):
        return None
    slopes = sorted((b[1] - a[1]) / ((b[0] - a[0]).total_seconds() / 86400.0)
                    for i, a in enumerate(pts) for b in pts[i + 1:] if b[0] > a[0])
    if not slopes:
        return None
    mid = len(slopes) // 2
    pace = slopes[mid] if len(slopes) % 2 else (slopes[mid - 1] + slopes[mid]) / 2.0
    last, left = pts[-1][1], []
    if line.get("max") is not None and pace > 0:
        left.append((line["max"] - last) / pace)
    if line.get("min") is not None and pace < 0:
        left.append((last - line["min"]) / -pace)
    return max(0.0, min(left)) if left else None


def blind_after(line) -> timedelta:
    return timedelta(hours=max(24.0, 2 * line["every_hours"]))


def state_of(line: Dict[str, Any], rows: List[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
    """The line's state from its readings alone; the stored state rows are history,
    never an input (they only date the episode, "since")."""
    good, failed = _readings_of(line, rows)
    out: Dict[str, Any] = {"id": line["id"], "title": line["title"], "state": "new", "value": None,
                           "holds": None, "last_at": None, "limit": limit_text(line), "days_to_limit": None,
                           "since": None, "note": ""}
    if not good:
        if line["hand"]:
            out["state"], out["note"] = "overdue", "never looked at"
        elif failed and now - failed[0] >= blind_after(line):
            out["state"], out["note"] = "blind", "no reading has ever worked; tried since " + failed[0].isoformat()
    else:
        at, ok, value = good[-1]
        out["last_at"], out["holds"], out["value"] = at.isoformat(), ok, value if value is not None else ok
        stale = now - at
        if line["by"] is not None and not ok:
            if at >= line["by"]:
                state = "crossed"
            elif now >= line["by"] - timedelta(days=line["warn_days"]):
                state = "heading"
                out["days_to_limit"] = max(0.0, (line["by"] - now).total_seconds() / 86400.0)
            else:
                state = "waiting"
        elif not ok:
            state = "crossed" if line["hand"] or _confirmed(good) else "checking"
        else:
            left = days_to_limit(line, good, now)
            state = "heading" if left is not None and left <= line["warn_days"] else "ok"
            if state == "heading":
                out["days_to_limit"] = left
        if state != "crossed":
            if line["hand"] and stale > timedelta(hours=line["every_hours"]):
                state, out["note"] = "overdue", "last looked at %d days ago" % stale.days
            elif not line["hand"] and stale > blind_after(line):
                state, out["note"] = "blind", "no reading since " + out["last_at"]
        elif stale > blind_after(line):
            out["note"] = "not read since " + out["last_at"]
        out["state"] = state
    out["since"] = _episode_start(line["id"], rows) if out["state"] in TROUBLE else None
    return out


def _episode_start(line_id: str, rows) -> Optional[str]:
    """When the recorded states last turned from no trouble into trouble."""
    start = None
    for r in rows:
        if r.get("line") == line_id and r.get("kind") == "state":
            if r.get("state") in TROUBLE:
                start = start or r["_at"].isoformat()
            elif r.get("state") in CALM:
                start = None
    return start


def last_state(line_id: str, rows) -> Optional[str]:
    got = [r.get("state") for r in rows if r.get("line") == line_id and r.get("kind") == "state"]
    return got[-1] if got else None


def due(line: Dict[str, Any], rows: List[Dict[str, Any]], now: datetime, box: str) -> bool:
    """Whether a box should take this reading now. Any box's reading counts for the
    fleet; a box whose own last try failed waits, so one that cannot read the line
    leaves it to one that can."""
    if line["hand"]:
        return False
    good, _failed = _readings_of(line, rows)
    last = good[-1] if good else None
    mine = [r["_at"] for r in rows if r.get("line") == line["id"] and r.get("kind") == "reading"
            and holds_now(line, r) is None and r.get("box") == box and (last is None or r["_at"] > last[0])]
    if mine and now - mine[-1] < timedelta(hours=max(1.0, line["every_hours"] / 4.0)):
        return False
    if last is None:
        return True
    at, ok, _v = last
    if line["by"] is not None and not ok and at < line["by"] <= now:
        return True
    if line["by"] is None and not ok and not _confirmed(good):
        return now - _failing_since(good) >= timedelta(minutes=CONFIRM_MINUTES)
    return now - at >= timedelta(hours=line["every_hours"])


# ---------------------------------------------------- the list against the Program


def program_parts(text: str) -> Dict[str, str]:
    """{part name: its text}: each ## section with its ### children, and "Opening"
    for what stands before the first one. The marker read_world gives for a Program
    that is present but unreadable is not Program text, so it has no parts."""
    if text == UNREADABLE_PROGRAM:
        return {}
    parts: Dict[str, List[str]] = {}
    name, fenced = "Opening", False
    body = re.sub(r"\A---\n.*?\n---\n", "", text.replace("\r\n", "\n"), flags=re.DOTALL)
    for ln in body.split("\n"):
        if ln.lstrip().startswith(FENCE):
            fenced = not fenced
        m = None if fenced else re.match(r"^##\s+(.*?)\s*$", ln)
        if m:
            name = m.group(1)
        parts.setdefault(name, []).append(ln)
    return {k: "\n".join(v) for k, v in parts.items()
            if any(s.strip() and not s.startswith("#") for s in v)}


def part_hashes(text: str) -> Dict[str, str]:
    return {k: hashlib.sha256(_flat(v).encode("utf-8")).hexdigest()[:12]
            for k, v in program_parts(text).items()}


def coverage(led: Dict[str, Any], program_text: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Which parts of the Program have a line, which need none, and which nobody has
    thought about; plus the quotes the Program no longer holds and the parts that
    changed since the list was last checked against it."""
    parts = program_parts(program_text)
    flat = {k: _flat(v) for k, v in parts.items()}
    by_name = {_flat(k): k for k in parts}
    covered: Dict[str, List[str]] = {}
    gone: List[str] = []
    for ln in active(led["lines"]):
        quote = _flat(ln["protects"])
        if quote == EVERY_PROGRAM:
            continue
        hits = [k for k, v in flat.items() if quote and quote in v]
        for k in hits:
            covered.setdefault(k, []).append(ln["id"])
        if not hits:
            gone.append(ln["id"])
    excused = [by_name[_flat(k)] for k in led["no_line_needed"] if _flat(k) in by_name]
    stamps = [r for r in rows if r.get("kind") == "derived" and isinstance(r.get("parts"), dict)]
    now_hash = part_hashes(program_text)
    changed = ([k for k in parts if stamps[-1]["parts"].get(k) != now_hash[k]] if stamps else [])
    return {"parts": list(parts), "covered": covered, "excused": excused,
            "uncovered": [k for k in parts if k not in covered and k not in excused],
            "gone": gone, "changed": changed,
            "derived_at": stamps[-1]["_at"].isoformat() if stamps else None}


def open_misses(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Problems somebody outside the fleet saw first that no line answers yet."""
    settled = {r.get("miss") for r in rows if r.get("kind") == "miss_settled"}
    return [r for r in rows if r.get("kind") == "missed" and r.get("miss") not in settled]


def _in_trouble(line: Dict[str, Any], s: Dict[str, Any]) -> str:
    """One line in trouble, in whole sentences."""
    left = s["days_to_limit"] or 0
    days = "less than a day" if left < 1 else "about %d day(s)" % round(left)
    if s["state"] == "crossed":
        what = "the date has passed and this is not true" if line["by"] else "this has stopped holding"
    else:
        what = days + (" until this stops holding" if s["holds"] else " left for this to come true")
    said = stands(s)
    return "%s: %s: %s. %s%s.%s" % (line["id"], what, line["holds"].rstrip("."), said[0].upper(), said[1:],
                                    " The date is %s." % line["by"].date().isoformat() if line["by"] else "")


UNREADABLE_PROGRAM = "__unreadable__"  # read_world's marker: program.md is present but cannot be read


def verdict(led: Dict[str, Any], rows: List[Dict[str, Any]], program_text: Optional[str],
            now: datetime) -> Dict[str, Any]:
    """The reviews' second answer, "are we working on the right problems?":
      refocus  something the Program depends on is in trouble: its answer comes first
      look     the list cannot vouch for the plan (never derived, a part nobody has
               thought about, a reading nobody can take, a problem seen first outside)
      hold     every line was read and holds
    Reasons are whole sentences, worst first."""
    states = [state_of(ln, rows, now) for ln in active(led["lines"])]
    by_id = {ln["id"]: ln for ln in led["lines"]}
    trouble, look = [], []
    for s in sorted(states, key=lambda s: TROUBLE.index(s["state"]) if s["state"] in TROUBLE else 9):
        ln = by_id[s["id"]]
        if s["state"] in TROUBLE:
            trouble.append(_in_trouble(ln, s))
        elif s["state"] == "blind":
            look.append("%s cannot be read (%s)." % (s["id"], s["note"]))
        elif s["state"] == "overdue":
            look.append("%s needs a hand look (%s): %s" % (s["id"], s["note"], ln["hand"]))
        elif s["state"] == "new":
            look.append("%s has never been read: bash core/scripts/risk-lines.sh read %s" % (s["id"], s["id"]))
        elif s["state"] == "checking":
            look.append("%s was outside its limit at one reading (%s); a second one %d minutes on decides: "
                        "bash core/scripts/risk-lines.sh read %s" % (s["id"], stands(s), CONFIRM_MINUTES, s["id"]))
    if led["error"]:
        look.insert(0, "The risk list cannot be read: " + led["error"])
    elif not led["present"]:
        look.insert(0, "This world has no risk list yet: bash core/scripts/risk-lines.sh ensure")
    look.extend("%s: %s." % (p["where"], p["what"].rstrip(".")) for p in led["problems"])
    for m in open_misses(rows):
        look.append("Seen first outside the fleet and answered by no line (%s, by %s): %s" % (
            m.get("miss"), m.get("seen_by") or "someone", m.get("what")))
    cov = None
    unreadable = program_text == UNREADABLE_PROGRAM
    if led["present"] and not led["error"] and (program_parts(program_text) or unreadable):
        if unreadable:
            look.append("The Program cannot be read (program.md is present but unreadable), "
                        "so no line can vouch for the plan.")
        else:
            cov = coverage(led, program_text, rows)
            if cov["derived_at"] is None:
                look.append("No line has been derived from this world's Program yet.")
            else:
                look.extend("No one has asked what could go wrong with this part of the Program: %s." % p for p in cov["uncovered"])
                look.extend("This part of the Program changed since the list was checked against it: %s." % p
                            for p in cov["changed"] if p not in cov["uncovered"])
            look.extend("%s quotes a passage the Program no longer holds." % i for i in cov["gone"])
    return {"verdict": "refocus" if trouble else "look" if look else "hold",
            "trouble": trouble, "look": look, "states": states, "coverage": cov}


def track_record(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """How the list has done over the rows at hand (two months): times a line was in
    trouble, how many we saw coming, how many came back and in how many days, and the
    problems somebody outside the fleet saw first."""
    out: Dict[str, Any] = {"episodes": 0, "seen_coming": 0, "came_back": 0, "days_to_come_back": [],
                           "seen_first_outside": sum(1 for r in rows if r.get("kind") == "missed")}
    began: Dict[str, datetime] = {}
    for r in rows:
        if r.get("kind") != "state":
            continue
        line_id, state = r.get("line"), r.get("state")
        if state in TROUBLE and line_id not in began:
            began[line_id] = r["_at"]
            out["episodes"] += 1
            out["seen_coming"] += state == "heading"
        elif state in CALM and line_id in began:
            out["came_back"] += 1
            out["days_to_come_back"].append(round((r["_at"] - began.pop(line_id)).total_seconds() / 86400.0, 1))
    return out


# ------------------------------------------------------------------ for the selector


def lanes(led: Dict[str, Any], states: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """{"trouble": [line ids], "answers": {goal or aspiration id: [line ids]},
    "adds": {aspiration id: [line ids]}} over the lines in trouble only."""
    bad = {s["id"] for s in states if s["state"] in TROUBLE}
    out: Dict[str, Any] = {"trouble": sorted(bad), "answers": {}, "adds": {}}
    for ln in active(led["lines"]):
        if ln["id"] in bad:
            for i in ln["answered_by"]:
                out["answers"].setdefault(i, []).append(ln["id"])
            for i in ln["adds_to_it"]:
                out["adds"].setdefault(i, []).append(ln["id"])
    return out


def risk_list(world_dir, now: datetime):
    """(ids of the active lines, {line id: where it stands} for the lines in trouble).
    The ids are None when this world has no list or it could not be read, and an empty
    list when it was read and holds no active line (then every line id a plan cites is
    unknown, not unchecked). Moved here
    from core/scripts/aspiration-plan-check.py (g-306-731) so the daemon's add endpoint
    and the CLI pre-flight share ONE reader; per the module contract this never prints
    or raises — a world whose list cannot be read returns (None, {}) and the caller
    decides what to say."""
    try:
        led, rows, _program = read_world(world_dir, now)
        if not led["present"] or led["error"]:
            return None, {}
        lines = active(led["lines"])
        if not lines:
            return [], {}
        states = [state_of(ln, rows, now) for ln in lines]
        bad = set(lanes(led, states)["trouble"])
        return ([ln["id"] for ln in lines],
                {s["id"]: "%s: %s" % (s["state"], stands(s)) for s in states if s["id"] in bad})
    except Exception:  # a world whose list cannot be read is checked without it
        return None, {}


ORIGIN = "detector:risk-line:"           # detector: is a sanctioned origin_signal prefix


def origin_line(origin_signal) -> Optional[str]:
    """The line a goal answers, read from the origin_signal risk-lines.py filed it with."""
    s = str(origin_signal or "")
    return s[len(ORIGIN):].split(":")[0] or None if s.startswith(ORIGIN) else None


def is_answer(line: Dict[str, Any], goal_id, origin_signal) -> bool:
    """True when this goal answers the line: risk-lines.py filed it for the line, or the
    line's own answered_by names it. ONE rule for the job that files an answer and for the
    goal picker that lifts one: where the two disagree, an open answer either holds back the
    next filing unseen or is filed and never picked."""
    return origin_line(origin_signal) == line["id"] or str(goal_id) in line["answered_by"]
