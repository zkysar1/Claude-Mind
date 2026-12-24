#!/usr/bin/env python3
"""The extracted-strategies store, read and written by one parser.

`world/knowledge/strategies/extracted-strategies.md` holds the strategies
/reflect --extract-patterns mines. Before this script its three writers and
its one reader worked on it by hand: reflect-on-self Step 3 built YAML-shaped
blocks and wrote them into the file; reflect-on-outcome (Hypothesis mode)
Step 7.7e was to bump `times_applied` and `last_applied` by editing it; and
reflect-maintain curate-memory 1a read it and worked out staleness. The file
is not YAML. Each strategy is a section

    ## Strategy 3: <title>

    - **condition**: When ...
    - **status**: active
    - **times_applied**: 0

so a parse written from the writers' YAML template matched none of it, and no
script ever wrote `times_applied`: it read 0 on every strategy, including one
reinforced two days earlier (curate-memory 1a's notes, guard-841, guard-2750).

Commands:
  add                  JSON object on stdin: condition and action (required),
                       title, expected_outcome, strategy_type, success_rate,
                       sample_size, confidence, temporal_credit_total,
                       first_observed, last_reinforced (YYYY-MM-DD; default
                       today). The script sets status active, times_applied 0
                       and last_applied null, numbers the strategy and appends
                       it. A condition already present (case and spacing
                       ignored) is refused with that strategy's id: reinforce
                       it instead.
  reinforce <id>       last_reinforced = today, sample_size += 1.
  apply <id>[,<id>..]  times_applied += 1 and last_applied = today on each.
  list [--stale-days N] [--json]
                       every strategy with its status word, dates and
                       counter; stale = status active AND last_reinforced
                       more than N (default 30) days ago AND times_applied
                       == 0. counter_live = any times_applied > 0.

Writes hold the store's lock for the whole cycle and re-read the store fresh
inside it (the class (b) fence-only pattern,
core/config/conventions/governed-store-write-classes.md), change only the
lines they name and leave every other byte of the file as it was.

Positive control: every `## Strategy` heading must parse as
`## Strategy N: title`, numbers must be unique, every section must carry at
least one `- **field**: value` line, a front-matter `strategies_count` must
equal the strategies parsed, and field lines may not sit outside a section.
A file that fails any of these is unparseable: nothing is written and the
script prints no count.

The first `add` makes the file. Until then `list` answers none, with a note, in
a world whose setup made the store's folder (its _index.yaml is there).

Exit: 0 ok; 1 refused (duplicate condition, unknown id, bad input; nothing
written); 2 the store is missing (reinforce, apply; list where the folder was
never set up either), unreadable or unparseable.
"""

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STORE_REL = ("knowledge", "strategies", "extracted-strategies.md")
STALE_DAYS = 30

HEAD = re.compile(r"^## Strategy (\d+):[ \t]*(.*)$", re.M)
ANY_HEAD = re.compile(r"^#{2,}[ \t]*Strategy\b", re.M)
SECTION_END = re.compile(r"^#{1,2} ", re.M)
FIELD = re.compile(r"^- \*\*([a-z_]+)[^*\n]*\*\*:[ \t]*(.*)$", re.M)
COUNT_LINE = re.compile(r"^strategies_count:[ \t]*(\d+)[ \t]*$", re.M)
UPDATED_LINE = re.compile(r"^last_updated:[ \t]*.*$", re.M)
DATE = re.compile(r'^(\s*"?)(\d{4}-\d{2}-\d{2})')
INT = re.compile(r"^(\s*)(\d+)")

ADD_ORDER = ("condition", "action", "expected_outcome", "strategy_type", "success_rate",
             "sample_size", "confidence", "temporal_credit_total", "first_observed",
             "last_reinforced", "status", "times_applied", "last_applied")
ADD_ALLOWED = set(ADD_ORDER) - {"status", "times_applied", "last_applied"} | {"title"}


class StoreError(Exception):
    """The store is missing, unreadable or unparseable (exit 2)."""


class Refused(Exception):
    """The request cannot be applied to this store (exit 1)."""


def store_path():
    from _paths import WORLD_DIR
    if not WORLD_DIR:
        raise StoreError("no world directory resolved (run through strategies.sh)")
    return Path(WORLD_DIR).joinpath(*STORE_REL)


# ── parsing ──────────────────────────────────────────────────────────────

def _front_matter_span(text):
    """(start, end) of the front matter body, or None."""
    if not text.startswith("---\n"):
        return None
    close = text.find("\n---\n", 3)
    if close < 0 and text.endswith("\n---"):
        close = len(text) - 4
    if close < 0:
        return None
    return 4, close + 1


def parse(text):
    """Parse the store. Returns {"strategies": [...], "declared": int|None}.

    Each strategy: {"id", "title", "start", "end", "fields": {name: (value,
    value_start, value_end)}, "last_field_end"} with offsets into text."""
    fm = _front_matter_span(text)
    declared = None
    if fm:
        m = COUNT_LINE.search(text, fm[0], fm[1])
        declared = int(m.group(1)) if m else None
    body_start = fm[1] + 4 if fm else 0
    heads = [m for m in HEAD.finditer(text) if m.start() >= body_start]
    any_heads = [m for m in ANY_HEAD.finditer(text) if m.start() >= body_start]
    if len(any_heads) != len(heads):
        bad = [text[m.start():text.find("\n", m.start())] for m in any_heads
               if not HEAD.match(text, m.start())]
        raise StoreError("heading not in the '## Strategy N: title' form: %s" % bad[:3])
    strategies, seen = [], set()
    for m in heads:
        sid = int(m.group(1))
        if sid in seen:
            raise StoreError("strategy number %d appears twice" % sid)
        seen.add(sid)
        nxt = SECTION_END.search(text, m.end() + 1)
        end = nxt.start() if nxt else len(text)
        fields, last_end = {}, None
        for f in FIELD.finditer(text, m.end(), end):
            fields.setdefault(f.group(1), (f.group(2), f.start(2), f.end(2)))
            last_end = f.end()
        if not fields:
            raise StoreError("strategy %d has no '- **field**: value' line" % sid)
        strategies.append({"id": sid, "title": m.group(2).strip(), "start": m.start(),
                           "end": end, "fields": fields, "last_field_end": last_end})
    first = heads[0].start() if heads else len(text)
    if FIELD.search(text, body_start, first):
        raise StoreError("'- **field**:' lines outside any '## Strategy N:' section")
    if declared is not None and declared != len(strategies):
        raise StoreError("front matter strategies_count is %d but %d strategies parsed"
                         % (declared, len(strategies)))
    return {"strategies": strategies, "declared": declared}


def read_store(path, *, missing_ok=False):
    """Refresh the local copy from the backend, then read it."""
    from storage_backend import get_backend
    get_backend().refresh(path)
    if not path.exists():
        if missing_ok:
            return None
        raise StoreError("store missing: %s" % path)
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise StoreError("store unreadable: %s (%s)" % (path, e))


def _clean(value):
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        v = v[1:-1]
    return v


def _int_of(value):
    m = INT.match(value)
    return int(m.group(2)) if m else None


def _date_of(value):
    m = DATE.match(value)
    if not m:
        return None
    try:
        return datetime.date.fromisoformat(m.group(2))
    except ValueError:
        return None


def describe(s, today, stale_days=STALE_DAYS):
    f = {k: v[0] for k, v in s["fields"].items()}
    status_text = _clean(f.get("status", ""))
    word = (re.match(r"[A-Za-z-]+", status_text) or [""])[0].lower()
    lr = _date_of(f["last_reinforced"]) if "last_reinforced" in f else None
    ta = _int_of(f["times_applied"]) if "times_applied" in f else None
    days = (today - lr).days if lr else None
    unreadable = [k for k, v in (("status", word or None), ("last_reinforced", lr),
                                 ("times_applied", ta)) if v is None]
    if word and word != "active":
        stale = False
    elif not word or days is None or ta is None:
        stale = None
    else:
        stale = days > stale_days and ta == 0
    la = _clean(f.get("last_applied", "")) or None
    return {"id": s["id"], "title": s["title"], "status": word or None,
            "status_text": status_text or None,
            "condition": _clean(f.get("condition", "")) or None,
            "action": _clean(f.get("action", "")) or None,
            "last_reinforced": lr.isoformat() if lr else None,
            "days_since_reinforced": days, "times_applied": ta,
            "last_applied": None if la in (None, "null") else la,
            "stale": stale, "unreadable": unreadable}


def listing(text, today, stale_days=STALE_DAYS):
    parsed = parse(text)
    rows = [describe(s, today, stale_days) for s in parsed["strategies"]]
    return {"status": "ok", "bytes": len(text.encode("utf-8")), "parsed": len(rows),
            "declared_count": parsed["declared"], "today": today.isoformat(),
            "stale_days": stale_days,
            "counter_live": any((r["times_applied"] or 0) > 0 for r in rows),
            "stale": [r["id"] for r in rows if r["stale"]],
            "undecided": [r["id"] for r in rows if r["stale"] is None],
            "strategies": rows}


# ── edits (pure: text in, text out) ──────────────────────────────────────

def _splice(text, edits):
    """Apply (start, end, replacement) edits, right to left."""
    for start, end, rep in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:start] + rep + text[end:]
    return text


def _date_edit(s, name, today):
    if name not in s["fields"]:
        return (s["last_field_end"], s["last_field_end"], "\n- **%s**: %s" % (name, today))
    value, vs, ve = s["fields"][name]
    m = DATE.match(value)
    if m:
        return (vs + m.start(2), vs + m.end(2), today.isoformat())
    return (vs, ve, today.isoformat())


def _bump_edit(s, name, *, missing_ok):
    if name not in s["fields"]:
        if missing_ok:
            return None, None
        return (s["last_field_end"], s["last_field_end"], "\n- **%s**: 1" % name), 1
    value, vs, ve = s["fields"][name]
    m = INT.match(value)
    if m:
        n = int(m.group(2)) + 1
        return (vs + m.start(2), vs + m.end(2), str(n)), n
    if _clean(value) in ("", "null"):
        return (None, None) if missing_ok else ((vs, ve, "1"), 1)
    raise StoreError("strategy %d %s is not a number: %r" % (s["id"], name, value))


def _by_id(parsed, ids):
    index = {s["id"]: s for s in parsed["strategies"]}
    unknown = [i for i in ids if i not in index]
    if unknown:
        raise Refused("no strategy with id %s (ids present: %s)"
                      % (unknown, sorted(index)))
    return [index[i] for i in ids]


def apply_text(text, ids, today):
    parsed = parse(text)
    edits, out = [], []
    for s in _by_id(parsed, ids):
        bump, n = _bump_edit(s, "times_applied", missing_ok=False)
        edits += [bump, _date_edit(s, "last_applied", today)]
        out.append({"id": s["id"], "times_applied": n, "last_applied": today.isoformat()})
    return _splice(text, edits), out


def reinforce_text(text, sid, today):
    parsed = parse(text)
    s = _by_id(parsed, [sid])[0]
    bump, n = _bump_edit(s, "sample_size", missing_ok=True)
    edits = [_date_edit(s, "last_reinforced", today)] + ([bump] if bump else [])
    return _splice(text, edits), {"id": sid, "last_reinforced": today.isoformat(),
                                  "sample_size": n}


def _norm(value):
    return re.sub(r"\s+", " ", _clean(value)).strip().rstrip(".").casefold()


def _one_line(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        raise Refused("a value is true/false, not text or a number")
    if isinstance(value, (int, float)):
        return repr(value) if isinstance(value, float) else str(value)
    if not isinstance(value, str):
        raise Refused("a value is %s, not text or a number" % type(value).__name__)
    return re.sub(r"\s+", " ", value).strip()


def validate_new(rec, today):
    if not isinstance(rec, dict):
        raise Refused("stdin is not a JSON object")
    extra = sorted(set(rec) - ADD_ALLOWED)
    if extra:
        raise Refused("keys not accepted: %s (status, times_applied and last_applied "
                      "are set by the script)" % extra)
    for k in ("condition", "action"):
        if not isinstance(rec.get(k), str) or not rec[k].strip():
            raise Refused("%s is required text" % k)
    for k in ("first_observed", "last_reinforced"):
        if k in rec and rec[k] is not None:
            try:
                datetime.date.fromisoformat(str(rec[k])[:10])
            except ValueError:
                raise Refused("%s is not YYYY-MM-DD: %r" % (k, rec[k]))
    fields = {k: _one_line(rec[k]) for k in ADD_ORDER if k in rec}
    for k in ("first_observed", "last_reinforced"):
        if fields.get(k) == "null":
            del fields[k]            # null means "not given": today below
        elif k in fields:
            fields[k] = fields[k][:10]
    fields.setdefault("first_observed", today.isoformat())
    fields.setdefault("last_reinforced", today.isoformat())
    fields.update(status="active", times_applied="0", last_applied="null")
    title = _one_line(rec.get("title") or rec["condition"])
    if len(title) > 80:
        title = title[:77].rstrip() + "..."
    return title, fields


def add_text(text, rec, today):
    title, fields = validate_new(rec, today)
    if text is None:
        text = "---\nstrategies_count: 0\nlast_updated: %s\n---\n\n# Extracted Strategies\n" % today
    parsed = parse(text)
    want = _norm(fields["condition"])
    for s in parsed["strategies"]:
        if "condition" in s["fields"] and _norm(s["fields"]["condition"][0]) == want:
            raise Refused("duplicate:%d" % s["id"])
    sid = max((s["id"] for s in parsed["strategies"]), default=0) + 1
    block = "## Strategy %d: %s\n\n%s\n" % (
        sid, title, "\n".join("- **%s**: %s" % (k, fields[k]) for k in ADD_ORDER if k in fields))
    fm = _front_matter_span(text)
    if fm:
        head, rest = text[:fm[1]], text[fm[1]:]
        if COUNT_LINE.search(head):
            head = COUNT_LINE.sub("strategies_count: %d" % (len(parsed["strategies"]) + 1),
                                  head, count=1)
        head = UPDATED_LINE.sub("last_updated: %s" % today, head, count=1)
        text = head + rest
    text = text.rstrip("\n") + "\n\n" + block
    parse(text)   # the result must parse as the input did
    return text, {"id": sid, "title": title}


# ── locked read-modify-write ─────────────────────────────────────────────

def modify(path, fn, *, create=False):
    """Run fn(text) -> (new_text, result) under the store's lock, on a fresh
    in-cycle read, and write the new text atomically. Returns result."""
    from _fileops import (acquire_lock, release_lock, resolve_base_dir, save_history,
                          append_changelog, _atomic_write_with_fallback,
                          _rmw_with_conflict_retry, _agent_name)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    base_dir = resolve_base_dir(path)
    lock_path = path.with_suffix(".lock")
    acquire_lock(lock_path)
    try:
        agent = _agent_name()

        def _cycle():
            text = read_store(path, missing_ok=create)
            new_text, result = fn(text)
            if new_text != text:
                if base_dir and text is not None:
                    save_history(path, base_dir, agent)
                _atomic_write_with_fallback(path, lambda h: h.write(new_text),
                                            fallback_counter_key="strategies")
            return result

        result = _rmw_with_conflict_retry(path, _cycle)
        if base_dir:
            append_changelog(base_dir, agent, path, "edit")
        return result
    finally:
        release_lock(lock_path)


# ── CLI ──────────────────────────────────────────────────────────────────

def _ids(arg):
    out = []
    for part in arg.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(?:strategy[- ]?)?(\d+)", part, re.I)
        if not m:
            raise Refused("not a strategy id: %r" % part)
        if int(m.group(1)) not in out:
            out.append(int(m.group(1)))
    if not out:
        raise Refused("no strategy id given")
    return out


def _read_body(stream):
    """The add record. A piped caller has its bytes in the pipe at exec, so a
    stdin that stays idle for 2 s (an inherited, never-closed descriptor) is a
    wrong call shape: refuse it rather than wait forever (guard-2229)."""
    if stream is not None:
        return stream.read()
    if sys.stdin.isatty():
        raise Refused("add reads one JSON object on stdin; none was piped")
    if os.name != "nt":   # select() cannot poll a pipe on Windows
        import select
        if not select.select([sys.stdin], [], [], 2)[0]:
            raise Refused("stdin open but idle for 2 s: pipe the JSON object in")
    return sys.stdin.read()


def render(r):
    lines = ["strategies: %d parsed from %d B; stale (active, last_reinforced > %d d, "
             "times_applied 0): %s; counter_live: %s"
             % (r["parsed"], r["bytes"], r["stale_days"], r["stale"] or "none",
                str(r["counter_live"]).lower())]
    if r.get("note"):
        lines.append("  " + r["note"])
    if r["undecided"]:
        lines.append("  undecided (a field unreadable): %s" % r["undecided"])
    for s in r["strategies"]:
        lines.append("  %d [%s] %s | last_reinforced %s (%s d) | times_applied %s | "
                     "last_applied %s%s" % (
                         s["id"], s["status"], s["title"], s["last_reinforced"],
                         s["days_since_reinforced"], s["times_applied"], s["last_applied"],
                         " | STALE" if s["stale"] else ""))
    return "\n".join(lines)


def main(argv=None, *, path=None, today=None, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add")
    p = sub.add_parser("reinforce")
    p.add_argument("id")
    p = sub.add_parser("apply")
    p.add_argument("ids")
    p = sub.add_parser("list")
    p.add_argument("--stale-days", type=int, default=STALE_DAYS)
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    today = today or datetime.date.today()
    try:
        raw = _read_body(stdin) if args.cmd == "add" else None
        path = Path(path) if path else store_path()
        if args.cmd == "list":
            text = read_store(path, missing_ok=(path.parent / "_index.yaml").is_file())
            r = listing(text or "", today, args.stale_days)
            r["path"] = str(path)
            if text is None:
                r["note"] = "no store file: no strategy has been added in this world yet"
            print(json.dumps(r, indent=2, sort_keys=True) if args.json else render(r))
            return 0
        if args.cmd == "add":
            try:
                rec = json.loads(raw)
            except ValueError:
                raise Refused("stdin is not JSON")
            result = modify(path, lambda t: add_text(t, rec, today), create=True)
        elif args.cmd == "reinforce":
            sid = _ids(args.id)
            if len(sid) != 1:
                raise Refused("reinforce takes one id")
            result = modify(path, lambda t: reinforce_text(t, sid[0], today))
        else:
            ids = _ids(args.ids)
            result = {"applied": modify(path, lambda t: apply_text(t, ids, today))}
        out = {"status": "ok", "op": args.cmd, "path": str(path)}
        out.update(result)
        print(json.dumps(out, sort_keys=True))
        return 0
    except Refused as e:
        msg = str(e)
        if msg.startswith("duplicate:"):
            sid = int(msg.split(":", 1)[1])
            print(json.dumps({"status": "duplicate", "id": sid,
                              "error": "strategy %d already has this condition: "
                                       "run `strategies.sh reinforce %d` instead" % (sid, sid)}))
        else:
            print(json.dumps({"status": "refused", "error": msg}))
        return 1
    except StoreError as e:
        print(json.dumps({"status": "unreadable", "error": str(e), "path": str(path or "")}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
