#!/usr/bin/env python3
"""Phase 2.0 prior-series read for /fresh-eyes-program and /fresh-eyes-tree.

Each ritual's series node is the memory of every prior pass: dated `### `
sections, Decision Rules, and the paragraphs reviewers wrote so their
successors would not re-derive a closed finding. Phase 2.0 had the model list
the files, sort the passes by heading date, cat each rules child one per call,
grep the retraction paragraphs and, for the tree, subtract the newest entry's
world count from the team stamp. This script does those reads and joins and
prints the result; reading it and deciding what is settled stays with the model.

    fresh-eyes-series-read.sh --ritual program|tree [--passes 3] [--page K] [--json]

What it reads (the world copy the skill read, under WORLD_PATH):
  program  parts   system/program-alignment-health/program-alignment-health-assessment-history-*.md
                   plus every note filed under a part (<part>/**/*.md)
           rules   the parent's `## Decision Rules` section, if any, plus every
                   system/program-alignment-health/program-alignment-health-decision-rules-*.md
                   in the order of the first number in its name
           retractions  paragraphs of the printed passes and rules holding
                   "Corrected" / "caveat" / "RETRACTED" / "already filed"
  tree     passes  .../l1-taxonomy-health/l1-taxonomy-health-assessments.md (oldest-first)
           rules   the parent l1-taxonomy-health.md `## Decision Rules` section,
                   plus any l1-taxonomy-health-decision-rules-*.md child
           retractions  paragraphs of the parent holding "RETRACTED" /
                   "recorded so the next reviewer" / "does not re-run" / "FALSIFIED"
           lost_window  the Phase 2.0b join: team stamp world count minus the
                   newest heading's world count, against fresh_eyes_tree.goal_cadence

Passes are the last N `### ` sections by the DATE in the heading, never by
file position (file order has not been date order). A pass tied on date with
the Nth is kept, so a cut never drops one of two same-day passes. Word matches
are case-insensitive. `last_fire` is the team stamp (fired_by, world count,
timestamp); `duplicate_cadence` is true when another agent fired within 50
world goals. A heading reading "counter NNNN" (before 2026-08-01) is
agent-relative and is marked unusable for the join, never compared.

OUTPUT: text in pages of --max-bytes (default 24000, under the Bash tool's
output cap), each ending with the command for the next page; --json prints
everything at once. Exit 0 printed; 2 a part, rules file or parent is
unreadable, no dated pass or no Decision Rule was found, or --page is out of
range (nothing on stdout, reason on stderr): an empty series is never printed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

DUPLICATE_WINDOW = 50
DEFAULT_MAX_BYTES = 24000
TREE_DIR = Path("knowledge") / "tree" / "system"

RITUALS = {
    "program": {
        "parent": TREE_DIR / "program-alignment-health.md",
        "part_glob": "program-alignment-health-assessment-history-*.md",
        "rules_glob": "program-alignment-health-decision-rules-*.md",
        "slot": "last_fresh_eyes_program_review",
        "words": ("corrected", "caveat", "retracted", "already filed"),
        "retraction_scope": "passes+rules",
        "newest_first_in_file": True,
        "program_pass_titles": True,
    },
    "tree": {
        "parent": TREE_DIR / "tree-taxonomy-review-mechanism" / "l1-taxonomy-health.md",
        "part_glob": "l1-taxonomy-health-assessments.md",
        "rules_glob": "l1-taxonomy-health-decision-rules-*.md",
        "slot": "last_fresh_eyes_tree_review",
        "words": ("retracted", "recorded so the next reviewer", "does not re-run",
                  "falsified"),
        "retraction_scope": "parent",
        "newest_first_in_file": False,
    },
}

DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
HEADING_LEVEL_RE = re.compile(r"^(#{1,3}) ")
PROGRAM_PASS_RE = re.compile(r"^# Program-review pass ")
PROGRAM_PASS_NUM_RE = re.compile(r"^# Program-review pass (\d+) ")
HEADING_PASS_RE = re.compile(r"\bpass (\d+)\b", re.IGNORECASE)
COUNTER_RE = re.compile(r"\bcounter\s+(\d+)", re.IGNORECASE)
DR_RE = re.compile(r"\b(?:DR\s?|Decision Rule\s+|Rule\s+)(\d+)\b")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


class SeriesError(Exception):
    """An input the read depends on is unreadable or empty."""


def _world_count_re():
    """The tree pre-pass's heading parser (`### YYYY-MM-DD -- world-count NNNN`)."""
    spec = importlib.util.spec_from_file_location(
        "fetp_heading", SCRIPTS / "fresh-eyes-tree-prepass.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.HEADING_RE


WORLD_COUNT_RE = _world_count_re()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SeriesError("unreadable: {} ({})".format(path, e.__class__.__name__))


def _body_lines(text: str) -> list:
    """Lines after a leading YAML front matter block."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return lines[i + 1:]
    return lines


def _headings(lines: list):
    """(index, level, line) for every markdown heading of level 1-3 outside fences."""
    fenced = False
    for i, line in enumerate(lines):
        if FENCE_RE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            m = HEADING_LEVEL_RE.match(line)
            if m:
                yield i, len(m.group(1)), line


def dated_sections(text: str, source: str, program_pass_titles: bool = False) -> list:
    """Every `### ` section whose heading holds a date, with its text up to the
    next heading of level 1-3 (headings inside code fences do not count).
    With `program_pass_titles` (the program ritual), a note filed with a
    level-1 `# Program-review pass N (...)` title (the per-pass practice since
    pass 110) is a dated section too; its section runs to the end of the note,
    since the note's `## Findings` heading is not a section boundary for it."""
    lines = _body_lines(text)
    heads = list(_headings(lines))
    out = []
    for n, (i, level, line) in enumerate(heads):
        if program_pass_titles and level == 1 and PROGRAM_PASS_RE.match(line):
            m = DATE_RE.search(line)
            if not m:
                continue
            out.append({"date": m.group(1), "heading": line, "source": source,
                        "position": i, "text": "\n".join(lines[i:]).rstrip() + "\n",
                        "world_count": None, "counter_heading": False,
                        "pass_number": int(PROGRAM_PASS_NUM_RE.match(line).group(1))})
            continue
        if level != 3:
            continue
        m = DATE_RE.search(line)
        if not m:
            continue
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        wc = WORLD_COUNT_RE.match(line)
        counter = COUNTER_RE.search(line)
        out.append({"date": m.group(1), "heading": line, "source": source,
                    "position": i, "text": "\n".join(lines[i:end]).rstrip() + "\n",
                    "world_count": int(wc.group(2)) if wc else None,
                    "counter_heading": bool(counter) and not wc,
                    "pass_number": None})
    return out


def section(text: str, title: str) -> str | None:
    """The `## <title>` section (heading included) up to the next level 1-2 heading."""
    lines = _body_lines(text)
    heads = list(_headings(lines))
    for n, (i, level, line) in enumerate(heads):
        if level == 2 and line[3:].strip().lower() == title.lower():
            end = next((j for j, lv, _ in heads[n + 1:] if lv <= 2), len(lines))
            return "\n".join(lines[i:end]).rstrip() + "\n"
    return None


def paragraphs_matching(text: str, words) -> list:
    """Blank-line separated paragraphs holding any of `words` (case-insensitive)."""
    paras = re.split(r"\n\s*\n", "\n".join(_body_lines(text)))
    return [p.strip() for p in paras
            if any(w in p.lower() for w in words) and p.strip()]


def _first_number(path: Path) -> int:
    m = re.search(r"(\d+)", path.stem.rsplit("decision-rules-", 1)[-1])
    return int(m.group(1)) if m else 10 ** 9


def select_passes(sections: list, n: int, newest_first_in_file: bool,
                  pass_titles: bool = False) -> list:
    """The last n by heading date, newest first, keeping any pass tied with the nth.
    Ties order by source path (later part first), then file position (as the
    ritual's files are written: program parts newest-first, tree oldest-first).
    With `pass_titles` (the program ritual), passes on one date order by pass
    number (a level-1 note's title, or `pass N` in a `### ` heading; none sorts
    last), since two can carry the same date (passes 121-echo and 121-zeta) or
    sit in different parts."""
    def key(s):
        num = s.get("pass_number")
        if num is None and pass_titles:
            m = HEADING_PASS_RE.search(s["heading"])
            num = int(m.group(1)) if m else None
        # One tuple shape for every section: a `### ` pass and a level-1 note can
        # share a date, and two shapes compared an int with a str (TypeError).
        return (s["date"], -1 if num is None else num, s["source"],
                -s["position"] if newest_first_in_file else s["position"])
    ordered = sorted(sections, key=key, reverse=True)
    if len(ordered) <= n:
        return ordered
    cut = ordered[n - 1]["date"]
    return [s for s in ordered if s["date"] >= cut]


def read_series(world: Path, ritual: str, passes: int = 3) -> dict:
    """Pure read of the series files under `world`. Raises SeriesError."""
    cfg = RITUALS[ritual]
    parent = world / cfg["parent"]
    child_dir = parent.with_suffix("")
    files = []
    if ritual == "program":
        parts = sorted(child_dir.glob(cfg["part_glob"]))
        if not parts:
            raise SeriesError("no assessment-history part under {}".format(child_dir))
        for part in parts:
            files.append(part)
            note_dir = part.with_suffix("")
            if note_dir.is_dir():
                files.extend(sorted(note_dir.rglob("*.md")))
    else:
        files.append(child_dir / cfg["part_glob"])
    sections = []
    for f in files:
        sections.extend(dated_sections(_read(f), str(f.relative_to(world)),
                                       cfg.get("program_pass_titles", False)))
    if not sections:
        raise SeriesError("no dated `### ` pass in {} file(s)".format(len(files)))
    chosen = select_passes(sections, passes, cfg["newest_first_in_file"],
                           cfg.get("program_pass_titles", False))

    parent_text = _read(parent) if parent.exists() else None
    rules = []
    if parent_text is not None:
        own = section(parent_text, "Decision Rules")
        if own:
            rules.append({"source": str(parent.relative_to(world)) + " ## Decision Rules",
                          "text": own})
    for f in sorted(child_dir.glob(cfg["rules_glob"]), key=_first_number):
        rules.append({"source": str(f.relative_to(world)),
                      "text": "\n".join(_body_lines(_read(f))).strip() + "\n"})
    if not rules:
        raise SeriesError("no Decision Rules found (parent section or rules child)")
    rules_text = "\n".join(r["text"] for r in rules)
    numbers = sorted({int(x) for x in DR_RE.findall(rules_text)})
    highest = numbers[-1] if numbers else None

    if cfg["retraction_scope"] == "parent":
        scan = [(str(parent.relative_to(world)), parent_text or "")]
    else:
        scan = [(p["source"] + " " + p["heading"], p["text"]) for p in chosen]
        scan += [(r["source"], r["text"]) for r in rules]
    retractions, seen = [], set()
    for src, text in scan:
        for para in paragraphs_matching(text, cfg["words"]):
            if para not in seen:
                seen.add(para)
                retractions.append({"source": src, "text": para})

    return {"ritual": ritual, "files_read": len(files), "dated_sections": len(sections),
            "passes": [{k: v for k, v in p.items() if k != "position"} for p in chosen],
            "decision_rules": {"sources": [{"source": r["source"], "bytes": len(r["text"].encode())}
                                           for r in rules],
                               "text": rules_text, "count": len(numbers),
                               "highest_dr": highest,
                               "missing": [i for i in range(1, highest + 1) if i not in numbers]
                               if highest else []},
            "retractions": retractions,
            "newest": chosen[0]}


def last_fire(stamp, world_count, agent) -> dict:
    """Who fired last (team stamp) and whether a sibling ran within 50 world goals."""
    if not isinstance(stamp, dict):
        return {"agent": None, "counter": None, "date": None, "goals_since": None,
                "duplicate_cadence": None, "reason": "no team stamp"}
    count = stamp.get("world_goals_count_at_last_fire")
    by = stamp.get("fired_by")
    since = world_count - count if isinstance(count, int) and isinstance(world_count, int) else None
    dup = None
    if since is not None and by:
        dup = since < DUPLICATE_WINDOW and by != agent
    return {"agent": by, "counter": count, "date": stamp.get("timestamp"),
            "goals_since": since, "duplicate_cadence": dup}


def lost_window(stamp, newest: dict, cadence) -> dict:
    """Phase 2.0b: did a fire advance the stamp without leaving an entry?"""
    out = {"stamp_count": None, "stamp_by": None, "entry_count": newest.get("world_count"),
           "entry_heading": newest.get("heading"), "gap": None, "cadence": cadence,
           "fired_and_left_no_entry": None}
    if isinstance(stamp, dict):
        out["stamp_count"] = stamp.get("world_goals_count_at_last_fire")
        out["stamp_by"] = stamp.get("fired_by")
    if newest.get("counter_heading"):
        out["reason"] = "newest heading is a pre-08-01 'counter NNNN' heading (agent-relative); unusable"
    elif not isinstance(out["entry_count"], int):
        out["reason"] = "newest heading carries no world-count"
    elif not isinstance(out["stamp_count"], int):
        out["reason"] = "no team stamp world count"
    elif not isinstance(cadence, int):
        out["reason"] = "cadence unreadable"
    else:
        out["gap"] = out["stamp_count"] - out["entry_count"]
        out["fired_and_left_no_entry"] = out["gap"] >= cadence
    return out


def build(world: Path, ritual: str, passes: int, stamp, world_count, agent, cadence) -> dict:
    return attach(read_series(world, ritual, passes), stamp, world_count, agent, cadence)


def attach(res: dict, stamp, world_count, agent, cadence) -> dict:
    """Add the team's last fire and, for the tree, the lost-window join."""
    ritual = res["ritual"]
    newest = res.pop("newest")
    res["last_fire"] = last_fire(stamp, world_count, agent)
    if ritual == "tree":
        res["lost_window"] = lost_window(stamp, newest, cadence)
    return res


def render(res: dict) -> str:
    dr = res["decision_rules"]
    lf = res["last_fire"]
    out = ["SERIES {r}: {p} pass(es) of {d} dated sections in {f} file(s); "
           "{c} Decision Rule numbers, {h}{m}; {x} retraction paragraph(s)".format(
               r=res["ritual"], p=len(res["passes"]), d=res["dated_sections"],
               f=res["files_read"], c=dr["count"],
               h="highest DR{}".format(dr["highest_dr"]) if dr["highest_dr"] else "no DR number found",
               m=" (numbers not seen in the text: {})".format(dr["missing"]) if dr["missing"] else "",
               x=len(res["retractions"]))]
    out.append("LAST FIRE: " + json.dumps(lf, sort_keys=True))
    if "lost_window" in res:
        out.append("LOST WINDOW: " + json.dumps(res["lost_window"], sort_keys=True))
    for i, p in enumerate(res["passes"], 1):
        out.append("")
        out.append("===== PASS {}/{}: {} (from {})".format(i, len(res["passes"]), p["date"], p["source"]))
        out.append(p["text"].rstrip())
    out.append("")
    out.append("===== DECISION RULES (every one, in order; sources: {})".format(
        ", ".join("{} {} B".format(s["source"], s["bytes"]) for s in dr["sources"])))
    out.append(dr["text"].rstrip())
    out.append("")
    out.append("===== RETRACTIONS AND CAVEATS")
    for r in res["retractions"]:
        out.append("-- " + r["source"])
        out.append(r["text"])
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def paginate(text: str, max_bytes: int) -> list:
    pages, cur, size = [], [], 0
    for line in text.splitlines(keepends=True):
        n = len(line.encode())
        if cur and size + n > max_bytes:
            pages.append("".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += n
    if cur:
        pages.append("".join(cur))
    return pages


def gather_context(ritual: str):
    """Team stamp, world-only goal count, agent and tree cadence from the live repo."""
    stamp = world_count = cadence = None
    agent = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT")
    try:
        spec = importlib.util.spec_from_file_location(
            "fecc", SCRIPTS / "fresh-eyes-cadence-check.py")
        fecc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fecc)
        stamp = fecc.team_stamp_value(RITUALS[ritual]["slot"])
        world_count = fecc.count_completed_goals(world_only=True)
        import yaml
        cfg = yaml.safe_load((SCRIPTS.parent / "config" / "aspirations.yaml")
                             .read_text(encoding="utf-8"))
        cadence = int(cfg["fresh_eyes_tree"]["goal_cadence"])
    except Exception:
        pass
    return stamp, world_count, agent, cadence


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ritual", required=True, choices=sorted(RITUALS))
    ap.add_argument("--passes", type=int, default=3, help="passes to print (default 3)")
    ap.add_argument("--page", type=int, default=1, help="text page to print (default 1)")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES,
                    help="bytes per text page (default %d)" % DEFAULT_MAX_BYTES)
    ap.add_argument("--json", action="store_true", help="print everything as one JSON object")
    ap.add_argument("--world-dir", help="world root (default: WORLD_PATH)")
    args = ap.parse_args(argv)
    if args.passes < 1:
        print("fresh-eyes-series-read: --passes must be >= 1", file=sys.stderr)
        return 2
    if args.world_dir:
        world = Path(args.world_dir)
    else:
        import _paths
        world = Path(_paths.WORLD_DIR)
    try:
        res = read_series(world, args.ritual, args.passes)
    except SeriesError as e:
        print("fresh-eyes-series-read: FAIL: {} -- the prior series is NOT read this "
              "pass; do not proceed as if it were empty".format(e), file=sys.stderr)
        return 2
    attach(res, *gather_context(args.ritual))
    if args.json:
        print(json.dumps(res, indent=1, sort_keys=True))
        return 0
    pages = paginate(render(res), args.max_bytes)
    if not 1 <= args.page <= len(pages):
        print("fresh-eyes-series-read: --page {} out of range 1..{}".format(
            args.page, len(pages)), file=sys.stderr)
        return 2
    sys.stdout.write(pages[args.page - 1])
    if args.page < len(pages):
        extra = "".join(" --{} {}".format(k.replace("_", "-"), v) for k, v in (
            ("passes", args.passes), ("max_bytes", args.max_bytes), ("world_dir", args.world_dir))
            if v not in (None, 3, DEFAULT_MAX_BYTES))
        print("-- page {} of {}. NEXT: bash core/scripts/fresh-eyes-series-read.sh "
              "--ritual {}{} --page {}".format(args.page, len(pages), args.ritual, extra,
                                               args.page + 1))
    else:
        print("-- page {} of {}. Series complete.".format(args.page, len(pages)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
