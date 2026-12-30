#!/usr/bin/env python3
"""risk-lines.py -- the program risk list: its readings, its answers and its upkeep.

  status [--json]      every line's state, the verdict (refocus | look | hold) and what needs doing
  tick [--dry-run]     take the readings that are due, record what changed, file the answers, carry the
                       derived stamp into a new month (the tick job)
  read <line> [--holds yes|no] [--note TEXT]
                       take one reading now; a hand look is answered with --holds
  answer [--dry-run]   file the answer of every line in trouble that has none open
  miss --what TEXT --seen-by WHO        somebody outside the fleet saw a problem first
  miss --settle ID (--line rl-x | --because TEXT)   the line that would have seen it, or why none can
  derived [--dry-run]  stamp the list as checked against the Program as it stands; refuses while it is not
  ensure [--dry-run]   give a world that has none the list and its seed lines
  measure NAME         one whole number for a seed line: oldest-unlanded-days | oldest-owner-question-days |
                       days-to-drain

The list, its states and the verdict are read only through _risk_lines.py. Lines are added and changed by editing
the node, never here. Convention: core/config/conventions/risk-lines.md. Run via risk-lines.sh.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _risk_lines as _rl  # noqa: E402

try:  # the one predicate the owner-facing reports use for a park the owner already decided ()
    from gates.owner_decided_park import owner_decided_ref  # noqa: E402
except ImportError as _exc:  # fail toward the higher reading: every step is counted, and the line says so
    sys.stderr.write("risk-lines: could not import gates.owner_decided_park (%s): owner-decided parks count as waiting\n" % _exc)

    def owner_decided_ref(goal):  # type: ignore[misc]
        return None

SCRIPTS = Path(__file__).resolve().parent
SEED = SCRIPTS.parent / "config" / "risk-lines-seed.md"
CONVENTION = "core/config/conventions/risk-lines.md"
OPEN = ("pending", "in-progress", "blocked", "candidate")
SETTLE_HOURS = 48          # a closed answer gets this long to show in the readings before the next one is asked for
DERIVE_AGAIN_DAYS = 7      # a closed derive goal that left no stamp is asked for again after this
DERIVE_ORIGIN = "detector:risk-list:derive"
DRAIN_WINDOW_DAYS = 2      # closes per day are counted over this much: the store keeps closed goals three days
TURN_MINUTES = 10          # one box saying "I file this" holds the others back this long
# What completed-not-committed-sweep.py files: a finished goal whose commit was never pushed, or was pushed and
# never merged. An open one is finished work that has not landed.
SWEEP_ORIGINS = ("investigate:stranded-unmerged-", "investigate:completed-not-committed-")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _box() -> str:
    try:
        from cold_snapshot import box_name
        return box_name()
    except Exception:
        return ""


def _refresh(path: Path) -> None:
    try:
        from storage_backend import get_backend
        get_backend().refresh(path)
    except Exception as exc:  # absent or unreachable: the local copy is read
        try:
            from storage_backend import note_swallowed_backend_error
            note_swallowed_backend_error("refresh", path, exc)
        except Exception:
            pass


def _jsonl(path: Path) -> List[Dict[str, Any]]:
    _refresh(path)
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    rec = json.loads(ln) if ln.strip() else None
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


class World:
    """One world's list, readings, Program and queues, each read fresh once."""

    def __init__(self, world_dir: str, now: Optional[datetime] = None):
        self.dir = Path(world_dir)
        self.now = now or _now()
        self.led, self.rows, self.program = _rl.read_world(self.dir, self.now, _refresh)
        self._shared: Optional[Dict[str, Dict[str, Any]]] = None
        self._all: Optional[Dict[str, Dict[str, Any]]] = None

    def verdict(self) -> Dict[str, Any]:
        return _rl.verdict(self.led, self.rows, self.program, self.now)

    @staticmethod
    def _queue(base: Path) -> Dict[str, Dict[str, Any]]:
        return {str(g["id"]): g for asp in _jsonl(base / "aspirations.jsonl")
                for g in asp.get("goals") or [] if isinstance(g, dict) and g.get("id")}

    def shared_goals(self) -> Dict[str, Dict[str, Any]]:
        """{id: goal} of the world queue. A measure reads this alone, so every box computes the same number."""
        if self._shared is None:
            self._shared = self._queue(self.dir)
        return self._shared

    def goals(self) -> Dict[str, Dict[str, Any]]:
        """The same with every agent queue on this box; the world's record wins an id both hold."""
        if self._all is None:
            from _paths import enumerate_agent_confs
            self._all = {}
            for conf in enumerate_agent_confs():
                self._all.update(self._queue(conf.parent))
            self._all.update(self.shared_goals())
        return self._all

    def my_turn(self, what: str) -> bool:
        """Whether this box files "what". Two boxes can see the same trouble within seconds, before either's goal
        reaches the other's duplicate check, so each says so in the shared file first and the earlier word files.
        File order decides, not the clocks."""
        me = uuid.uuid4().hex[:8]
        self.record([{"kind": "turn", "what": what, "turn": me, "at": _now().isoformat()}])
        for r in _jsonl(_rl.readings_paths(self.dir, self.now)[-1]):
            if r.get("kind") == "turn" and r.get("what") == what and (
                    _now() - (_rl.when(r.get("at")) or datetime.min) < timedelta(minutes=TURN_MINUTES)):
                return r.get("turn") == me
        return True

    def record(self, rows: List[Dict[str, Any]]) -> None:
        """Append to this month's readings (one locked write) and keep them in hand."""
        if not rows:
            return
        from _fileops import locked_append_jsonl_many
        stamp = {"at": self.now.isoformat(), "box": _box(), "agent": os.environ.get("MIND_AGENT") or ""}
        rows = [dict(stamp, **r) for r in rows]
        locked_append_jsonl_many(_rl.readings_paths(self.dir, self.now)[-1], rows)
        self.rows.extend(dict(r, _at=self.now) for r in rows)

    def line(self, line_id: str) -> Dict[str, Any]:
        for ln in _rl.active(self.led["lines"]):
            if ln["id"] == line_id:
                return ln
        raise SystemExit("risk-lines: no active, usable line has the id %s (risk-lines.sh status lists them)" % line_id)


# ---------------------------------------------------------------- readings


def take(line: Dict[str, Any]) -> Dict[str, Any]:
    """One reading row. A command that could not be read leaves both value and holds
    empty and says why: it is never recorded as a number or as a failing line."""
    import predicate
    reads = dict(line["reads"])
    number = reads["type"] == "metric_threshold"
    if number:
        reads.setdefault("extract", "exact_int")
    res = predicate.evaluate(reads, command_cache=False)
    row: Dict[str, Any] = {"line": line["id"], "kind": "reading"}
    if number and isinstance(res.observed_value, (int, float)):
        row["value"] = res.observed_value
    elif not number and res.observed_value in (0, 1) and not res.launch_failed:
        row["holds"] = res.observed_value == 0
    else:
        row["note"] = " ".join(str(res.reason).split())[:300]
    return row


def changed_states(w: World) -> List[Dict[str, Any]]:
    """A row for each line whose state is not the one last recorded."""
    out = []
    for ln in _rl.active(w.led["lines"]):
        s = _rl.state_of(ln, w.rows, w.now)
        before = _rl.last_state(ln["id"], w.rows)
        if s["state"] not in ("new", before):
            out.append({"line": ln["id"], "kind": "state", "state": s["state"], "from": before, "value": s["value"]})
    return out


# ----------------------------------------------------------------- answers


def _file(origin: str, title: str, description: str, dry: bool) -> Dict[str, Any]:
    """File one goal through the shared detector filer (live target, duplicate check, daemon add)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("monitor_finding_convert", SCRIPTS / "monitor-finding-convert.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    prefix, _, rest = origin.partition(":")
    return mod.convert_finding(
        {"id": rest, "origin_signal_prefix": prefix, "title": title, "record_description": description,
         "priority": "HIGH", "category": "program-risk"}, "", dry_run=dry)


def _answer_text(line, state, tries, w: World) -> str:
    parts = [
        "Something the Program depends on is in trouble, and this is the answer agreed in advance.",
        "What must hold: %s" % line["holds"],
        "" if line["protects"] == _rl.EVERY_PROGRAM else "What it protects in the Program: %s" % line["protects"],
        "Where it stands: %s%s (%s since %s)." % (
            _rl.stands(state), "; the date is %s" % line["by"].date().isoformat() if line["by"] else "",
            state["state"], state["since"]),
        "Why that limit: %s" % line["limit_because"] if line["limit_because"] else "",
        "What we said we would do: %s" % line["then"],
    ]
    if tries:
        parts.append("Already tried in this episode, and the line is still in trouble: %s. Read what each one did, "
                     "choose a different answer, and write it into the line's \"then\"." % ", ".join(tries))
    parts.append(
        "Done when the line reads inside its limit again: bash core/scripts/risk-lines.sh read %s. If the answer "
        "agreed in advance no longer fits, change the line first and say why in its section. If it changes a date or "
        "a promise the owner was given, tell them in one plain line." % line["id"])
    return "\n\n".join(p for p in parts if p)


def open_answers(w: World, line) -> List[str]:
    """The goals still open that answer this line: filed for it, or named in its answered_by."""
    return sorted(i for i, g in w.goals().items()
                  if g.get("status") in OPEN and _rl.is_answer(line, i, g.get("origin_signal")))


def answers(w: World, dry: bool) -> List[Dict[str, Any]]:
    """For each line in trouble: the goal that answers it, filed now when none is open."""
    out = []
    for ln in _rl.active(w.led["lines"]):
        s = _rl.state_of(ln, w.rows, w.now)
        if s["state"] not in _rl.TROUBLE:
            continue
        mine = open_answers(w, ln)
        since = _rl.when(s["since"]) or w.now
        tried = [r for r in w.rows if r.get("kind") == "answered" and r.get("line") == ln["id"] and r["_at"] >= since]
        if mine:
            out.append({"line": ln["id"], "goal": mine[0], "did": "open"})
            continue
        if tried:
            last = w.goals().get(tried[-1].get("goal")) or {}
            ended = _rl.when(last.get("completed_at")) or tried[-1]["_at"]
            if w.now - ended < timedelta(hours=SETTLE_HOURS):
                out.append({"line": ln["id"], "goal": tried[-1].get("goal"), "did": "closed, waiting for the readings"})
                continue
        n = len(tried) + 1
        origin = "%s%s:%s:%d" % (_rl.ORIGIN, ln["id"], since.strftime("%Y%m%d"), n)
        if not dry and not w.my_turn(origin):
            out.append({"line": ln["id"], "goal": None, "did": "another box is filing it"})
            continue
        res = _file(origin, "%s (risk line %s)" % (
            textwrap.shorten(ln["then"].split(". ")[0].rstrip("."), 100, placeholder=" ..."), ln["id"]),
                    _answer_text(ln, s, [str(r.get("goal")) for r in tried], w), dry)
        if res.get("goal_id") and not dry:
            w.record([{"line": ln["id"], "kind": "answered", "goal": res["goal_id"], "try": n}])
        out.append({"line": ln["id"], "goal": res.get("goal_id"), "did": "would file" if dry else
                    "filed" if res.get("filed") else "not filed: %s" % (res.get("error") or "a goal with this origin exists")})
    return out


def ask_to_derive(w: World, dry: bool) -> Optional[Dict[str, Any]]:
    """The goal that derives the first lines, filed once the world has a Program and a
    list nobody has checked against it, so a young world does not wait for a review."""
    if not w.led["present"] or not _rl.program_parts(w.program):
        return None
    if any(r.get("kind") == "derived" for r in w.rows):
        return None
    if any(g.get("status") in OPEN and str(g.get("origin_signal") or "").startswith(DERIVE_ORIGIN)
           for g in w.goals().values()):
        return None
    asked = [r["_at"] for r in w.rows if r.get("kind") == "derive_asked"]
    if asked and w.now - asked[-1] < timedelta(days=DERIVE_AGAIN_DAYS):
        return None
    origin = "%s:%s" % (DERIVE_ORIGIN, w.now.strftime("%Y%m%d"))
    if not dry and not w.my_turn(origin):
        return {"goal": None, "did": "another box is filing it"}
    res = _file(origin,
                "Derive this world's risk lines from its Program", (
        "The Program says what this world is for; nothing yet says what it depends on that could quietly stop being "
        "true. Follow %s, \"Deriving the lines\": read the Program part by part, ask its questions, write the lines "
        "into the node %s, take one reading of each, and stamp the list.\n\nDone when bash core/scripts/risk-lines.sh "
        "derived accepts the list and bash core/scripts/risk-lines.sh status shows every line read once.") % (
            CONVENTION, _rl.NODE_KEY), dry)
    if res.get("goal_id") and not dry:
        w.record([{"kind": "derive_asked", "goal": res["goal_id"]}])
    return {"goal": res.get("goal_id"), "did": "would file" if dry else "filed" if res.get("filed") else
            "not filed: %s" % (res.get("error") or "a goal with this origin exists")}


# ---------------------------------------------------------------- commands


def _who_has_it(w: World, line_id: str) -> str:
    """The open answer of a line in trouble and who holds it: what a review has to act on."""
    got = []
    for i in open_answers(w, w.line(line_id)):
        g = w.goals()[i]
        got.append("%s (%s, %s)" % (i, g.get("status"), "claimed by " + str(g["claimed_by"]) if g.get("claimed_by")
                                    else "claimed by nobody"))
    return "its answer: " + ", ".join(got) if got else "no answer is open: bash core/scripts/risk-lines.sh answer"


def cmd_status(w: World, args) -> int:
    v = w.verdict()
    held = {s["id"]: _who_has_it(w, s["id"]) for s in v["states"] if s["state"] in _rl.TROUBLE}
    if args.json:
        cov = v["coverage"]
        print(json.dumps({"verdict": v["verdict"], "trouble": v["trouble"], "look": v["look"], "states": v["states"],
                          "answers": held,
                          "derived_at": cov["derived_at"] if cov else None,
                          "track_record": _rl.track_record(w.rows)}, indent=1))
        return 0
    print("Program risk list: %d active line(s), verdict %s" % (len(v["states"]), v["verdict"].upper()))
    for s in v["states"]:
        print("  %-9s %-34s %s%s" % (s["state"], s["id"], _rl.stands(s), ", since " + s["since"] if s["since"] else ""))
    if v["trouble"]:
        print("In trouble, the answer comes first:")
        for i in v["trouble"]:
            print("  - %s\n      %s" % (i, held[i.split(":")[0]]))
    if v["look"]:
        print("Needs a look:\n" + "\n".join("  - " + i for i in v["look"]))
    t = _rl.track_record(w.rows)
    print("Over the last two months: in trouble %d time(s), seen coming %d, back inside the limit %d%s; seen first "
          "outside the fleet: %d" % (t["episodes"], t["seen_coming"], t["came_back"],
                                     " (days: %s)" % ", ".join(map(str, t["days_to_come_back"])) if t["came_back"] else "",
                                     t["seen_first_outside"]))
    return 0


def carry_stamp(w: World, dry: bool) -> Optional[str]:
    """Copy the newest derived stamp into this month's readings when no stamp is there yet.
    The stamp is written once, by `derived`, and the readings are read two months at a time,
    so without the copy a list derived two months ago would read as never derived. The copy
    keeps the stamp's own time, box, agent, parts and lines, and says which month it was
    carried into. Returns that month, or None when nothing was carried."""
    stamps = [r for r in w.rows if r.get("kind") == "derived" and isinstance(r.get("parts"), dict)]
    month = w.now.strftime("%Y-%m")
    if not stamps or any(r.get("carried_into") == month or r["_at"].strftime("%Y-%m") == month for r in stamps):
        return None
    copy = {k: v for k, v in stamps[-1].items() if k not in ("_at", "carried_into")}
    copy.setdefault("at", stamps[-1]["_at"].isoformat())
    copy["carried_into"] = month
    if not dry:
        w.record([copy])
    return month


def cmd_tick(w: World, args) -> int:
    if not w.led["present"] or w.led["error"]:
        print("risk-lines tick: no usable list (%s)" % (w.led["error"] or "absent; risk-lines.sh ensure"))
        return 0 if not w.led["error"] else 1
    box = _box()
    taken = [take(ln) for ln in _rl.active(w.led["lines"]) if _rl.due(ln, w.rows, w.now, box)]
    if args.dry_run:
        w.rows.extend(dict(r, _at=w.now, box=box) for r in taken)
    else:
        w.record(taken)
    moved = changed_states(w)
    if args.dry_run:
        w.rows.extend(dict(r, _at=w.now) for r in moved)
    else:
        w.record(moved)
    carried = carry_stamp(w, args.dry_run)
    print(json.dumps({"read": taken, "moved": moved, "answers": answers(w, args.dry_run),
                      "derive": ask_to_derive(w, args.dry_run), "stamp_carried_into": carried},
                     indent=1, default=str))
    return 0


def cmd_read(w: World, args) -> int:
    ln = w.line(args.line)
    if ln["hand"]:
        if args.holds is None:
            print("risk-lines: %s is a hand look. Answer it with --holds yes|no and what you saw in --note: %s" % (
                ln["id"], ln["hand"]), file=sys.stderr)
            return 2
        row = {"line": ln["id"], "kind": "reading", "holds": args.holds == "yes", "note": args.note or ""}
    elif args.holds is not None:
        print("risk-lines: %s is read by a command; --holds is for a hand look" % ln["id"], file=sys.stderr)
        return 2
    else:
        row = take(ln)
    w.record([row])
    w.record(changed_states(w))
    s = _rl.state_of(ln, w.rows, w.now)
    unread = _rl.holds_now(ln, row) is None
    print("%s: %s, %s%s" % (ln["id"], s["state"], "this reading failed (%s)" % row.get("note") if unread else _rl.stands(s),
                            ", since " + s["since"] if s["since"] else ""))
    return 1 if unread else 0


def cmd_answer(w: World, args) -> int:
    print(json.dumps(answers(w, args.dry_run), indent=1))
    return 0


def cmd_miss(w: World, args) -> int:
    if args.settle:
        if args.settle not in {m.get("miss") for m in _rl.open_misses(w.rows)}:
            print("risk-lines: no open miss has the id %s" % args.settle, file=sys.stderr)
            return 2
        if args.line:
            w.line(args.line)
        elif len((args.because or "").strip()) < 12:
            print("risk-lines: name the line that would have seen it (--line rl-x), or say why none can (--because)",
                  file=sys.stderr)
            return 2
        w.record([{"kind": "miss_settled", "miss": args.settle, "line": args.line, "because": args.because}])
        print("settled " + args.settle)
        return 0
    if not (args.what and args.seen_by):
        print("risk-lines: miss needs --what and --seen-by, or --settle", file=sys.stderr)
        return 2
    miss = "ms-" + hashlib.sha256((args.what + w.now.isoformat()).encode("utf-8")).hexdigest()[:8]
    w.record([{"kind": "missed", "miss": miss, "what": " ".join(args.what.split())[:400], "seen_by": args.seen_by}])
    print("%s recorded: add or repair the line that would have seen it, then settle it" % miss)
    return 0


def cmd_derived(w: World, args) -> int:
    bad = []
    if not w.led["present"] or w.led["error"]:
        bad.append("the list is %s" % (w.led["error"] or "absent"))
    parts = _rl.program_parts(w.program)
    if w.program == _rl.UNREADABLE_PROGRAM:
        bad.append("this world's Program cannot be read (program.md is present but unreadable)")
    elif not parts:
        bad.append("this world's Program is empty")
    cov = _rl.coverage(w.led, w.program, w.rows)
    bad.extend("%s: %s" % (p["where"], p["what"]) for p in w.led["problems"])
    bad.extend("%s quotes a passage the Program does not hold" % i for i in cov["gone"])
    bad.extend("no line protects this part, and the list does not say why none is needed: %s" % p for p in cov["uncovered"])
    if bad:
        print("risk-lines: not stamped.\n" + "\n".join("  - " + b for b in bad), file=sys.stderr)
        return 1
    if not args.dry_run:
        w.record([{"kind": "derived", "parts": _rl.part_hashes(w.program),
                   "lines": [ln["id"] for ln in _rl.active(w.led["lines"])]}])
    print("%s: %d line(s) over %d part(s) of the Program" % (
        "would stamp" if args.dry_run else "stamped", len(_rl.active(w.led["lines"])), len(parts)))
    return 0


def _ensure_steps():
    """What gives an older world the node a newborn world starts with (core/config/tree.yaml): the tree command that
    adds it, and the index fields that command does not set."""
    import yaml
    with open(SCRIPTS.parent / "config" / "tree.yaml", encoding="utf-8") as f:
        new = yaml.safe_load(f)["initial_state"]["nodes"][_rl.NODE_KEY]
    # --no-dedup: the list has one path in every world, so a sibling on nearby ground never stands in for it.
    add = ["tree-add-child-node.sh", "--parent", new["parent"], "--key", _rl.NODE_KEY, "--summary", new["summary"],
           "--poignancy", str(new["poignancy"]), "--no-dedup", "--reason", "risk-lines.sh ensure"]
    return add, {k: new[k] for k in ("decompose_exempt", "maintain_exempt", "article_count")}


def cmd_ensure(w: World, args) -> int:
    """Add the node where it is missing, then the index fields a newborn world has. What is already there is left
    alone, so a run that stopped half way is finished by running it again."""
    from _runtime_bash import bash_cmd
    node, (add, fields) = _rl.node_path(w.dir), _ensure_steps()

    def call(cmd, text=None):
        got = subprocess.run(bash_cmd(SCRIPTS / cmd[0], *cmd[1:]), input=text, text=True, encoding="utf-8",
                             capture_output=True)
        return got.returncode, got.stdout, (got.stderr or got.stdout).strip()[-600:]

    def parsed(out):
        try:
            return json.loads(out)
        except ValueError:
            return {}

    did = []
    if not w.led["present"]:
        # The tree's own command checks its arguments, the parent, the key and the path in a dry run too.
        rc, out, said = call(add + (["--dry-run"] if args.dry_run else []), SEED.read_text(encoding="utf-8"))
        if rc or not (args.dry_run or node.is_file()):
            print("risk-lines: %s did not add the node (rc %d): %s" % (add[0], rc, said), file=sys.stderr)
            return 1
        told = parsed(out)
        did.append("%s: %s%s" % ("would create" if args.dry_run else "created", node, "".join(
            "; %s: %s" % (k, told[k]) for k in ("store", "pointer") if told.get(k))))
    rc, out, said = call(["tree-read.sh", "--node", _rl.NODE_KEY])
    if rc and w.led["present"]:
        print("risk-lines: %s is there and the tree index has no %s: %s" % (node, _rl.NODE_KEY, said), file=sys.stderr)
        return 1
    have = parsed(out) if rc == 0 else {}
    ops = []
    for field, want in fields.items():
        got = have.get(field)
        if isinstance(want, list):      # a list this world added to keeps what it added
            want = want + [x for x in got or [] if x not in want]
            done = set(want) == set(got or [])
        else:                           # and a count it has raised stays raised
            done = got == want or (type(want) is int and type(got) is int and got > want)
        if not done:
            ops.append({"op": "set", "key": _rl.NODE_KEY, "field": field, "value": want})
    if ops and not args.dry_run:        # one write of the index for all of them
        rc, out, said = call(["tree-update.sh", "--batch"], json.dumps({"operations": ops}))
        if rc:
            print("risk-lines: tree-update.sh --batch did not confirm: %s. A write whose reply was lost can still "
                  "land: run ensure again later, it sets only what is still missing" % said, file=sys.stderr)
            return 1
    did += ["%s %s: %s" % ("would set" if args.dry_run else "set", op["field"], json.dumps(op["value"])) for op in ops]
    print("\n".join(did) if did else "present: %s" % node)
    return 0


def _days_since(stamps: List[Optional[datetime]], now: datetime) -> int:
    ages = [(now - s).days for s in stamps if s is not None and s <= now]
    return max(ages) if ages else 0


def _owner_wait_start(goal: Dict[str, Any], now: datetime) -> Optional[datetime]:
    """The day an owner step began to wait on the owner, or None while it is not waiting on the owner yet.

    Two kinds are not waiting. A park the owner already decided: the daily digest and the 72 h check skip it through
    the same predicate, and counting it here read a ruled-for-later step as 125 days of waiting. A step whose own
    declared precondition is unmet until a date still ahead: the owner has nothing to answer yet. Any other defer, a
    far-future date on a human block included, still counts from the day the step was filed.
    """
    if owner_decided_ref(goal):
        return None
    due = _rl.when(goal.get("deferred_until"))
    if due and due > now and str(goal.get("defer_reason") or "").startswith("precondition_unmet:"):
        return None
    return _rl.when(goal.get("created_at"))


def _box_repos() -> Dict[str, Path]:
    """This box's own product checkouts by folder name, found as product-repo-freshness.py finds them."""
    try:
        spec = importlib.util.spec_from_file_location("product_repo_freshness", SCRIPTS / "product-repo-freshness.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return {p.name: p for p in mod.enumerate_repos()}
    except Exception as exc:  # an unreadable list only leaves commits counted
        sys.stderr.write("risk-lines: could not list this box's checkouts (%s)\n" % exc)
        return {}


def _already_landed(world_dir: Path, commits: Dict[str, str]) -> set:
    """The shas of commits ({sha: the repo path the closing box recorded}) already on the branch they must reach,
    read by the close gate's own three tests: an ancestor, the same content, or listed by a squash. A box whose
    checkouts sit elsewhere finds the repo by name among its delivery repos, then among its own checkouts: the
    world's delivery list names one box layout. Anything this box cannot read stays out, so the commit still
    counts: a missing or stale clone can only raise the reading (g-378-20109)."""
    try:
        from gates import uncommitted_work as gate
    except ImportError as exc:
        sys.stderr.write("risk-lines: could not import gates.uncommitted_work (%s): no commit reads as landed\n" % exc)
        return set()
    by_name = {**_box_repos(), **{p.name: p for p in gate._delivery_repo_roots(world_dir)}}
    here: Dict[Path, List[str]] = {}
    for sha, repo in commits.items():
        path = Path(repo) if repo and (Path(repo) / ".git").exists() else by_name.get(
            repo.replace("\\", "/").rsplit("/", 1)[-1])
        if path is not None:
            here.setdefault(path, []).append(sha)
    done: set = set()
    for path, shas in here.items():
        try:
            ref = gate._repo_landing_ref(path, world_dir)
            if ref is None:
                continue
            on = {s for s in shas if subprocess.run(["git", "-C", str(path), "merge-base", "--is-ancestor", s, ref],
                                                    capture_output=True, timeout=15).returncode == 0}
            on.update(gate._landed_by_content(path, ref, [s for s in shas if s not in on]))
            on.update(gate._listed_in_landed_squash(path, ref, [s for s in shas if s not in on]))
        except (OSError, subprocess.TimeoutExpired):
            continue
        done |= on
    return done


def cmd_measure(w: World, args) -> int:
    goals = w.shared_goals()
    if not goals:
        print("risk-lines: the world queue could not be read, or is empty", file=sys.stderr)
        return 2
    live = [g for g in goals.values() if g.get("status") in OPEN and not g.get("recurring")]
    if args.name == "oldest-unlanded-days":
        # Two records of finished work that has not landed. Commits whose goal closed while another goal still has to
        # land them (the close gate's audit rows), each counted from the first close that left it: handing it on does
        # not make it younger. A commit already on its branch is not waiting, however long its carrier stays open.
        # And the open findings of the stranded-commit sweep, from the day it filed each.
        first, waiting = {}, {}
        for r in _jsonl(w.dir / "uncommitted-work-overrides.jsonl"):
            own = r.get("own_commits") or {}
            if own.get("kind") != "carried-by":
                continue
            for repo, _, sha in (str(c).rpartition(":") for c in own.get("commits") or []):
                first.setdefault(sha, _rl.when(r.get("ts")))
                if (goals.get(own.get("carrier")) or {}).get("status") in OPEN:
                    waiting[sha] = repo
        for sha in _already_landed(w.dir, waiting):
            del waiting[sha]
        found = [_rl.when(g.get("created_at")) for g in goals.values() if g.get("status") in OPEN
                 and str(g.get("origin_signal") or "").startswith(SWEEP_ORIGINS)]
        value = _days_since([first[sha] for sha in waiting] + found, w.now)
    elif args.name == "oldest-owner-question-days":
        value = _days_since([_owner_wait_start(g, w.now) for g in live if "user" in (g.get("participants") or [])], w.now)
    else:
        closed = sum(1 for g in goals.values() if g.get("status") == "completed" and not g.get("recurring")
                     and (_rl.when(g.get("completed_at")) or datetime.min) > w.now - timedelta(days=DRAIN_WINDOW_DAYS))
        waiting = sum(1 for g in live if g.get("status") != "candidate")
        born = min((t for t in (_rl.when(g.get("created_at")) for g in goals.values()) if t), default=None)
        if waiting and not closed and (born is None or born > w.now - timedelta(days=DRAIN_WINDOW_DAYS)):
            # Nothing has been queued for as long as closes are counted over (the goals a world is born with carry
            # no date), so there is no pace to divide by yet. No reading is not a failing one: 999 here would file
            # an answer in a world that has only just begun.
            print("risk-lines: no pace yet: nothing here has been queued for the %d days closes are counted over"
                  % DRAIN_WINDOW_DAYS, file=sys.stderr)
            return 3
        value = 0 if not waiting else 999 if not closed else min(999, round(waiting * DRAIN_WINDOW_DAYS / closed))
    print(value)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="risk-lines.sh", description=__doc__.split("\n")[0])
    ap.add_argument("--world-dir", required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").add_argument("--json", action="store_true")
    for name in ("tick", "answer", "derived", "ensure"):
        sub.add_parser(name).add_argument("--dry-run", action="store_true")
    p = sub.add_parser("read")
    p.add_argument("line")
    p.add_argument("--holds", choices=("yes", "no"))
    p.add_argument("--note")
    p = sub.add_parser("miss")
    p.add_argument("--what")
    p.add_argument("--seen-by", choices=("owner", "customer", "other"))
    p.add_argument("--settle")
    p.add_argument("--line")
    p.add_argument("--because")
    sub.add_parser("measure").add_argument(
        "name", choices=("oldest-unlanded-days", "oldest-owner-question-days", "days-to-drain"))
    args = ap.parse_args(argv)
    return globals()["cmd_" + args.cmd](World(args.world_dir), args)


if __name__ == "__main__":
    sys.exit(main())
