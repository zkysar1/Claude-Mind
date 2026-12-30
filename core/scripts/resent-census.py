#!/usr/bin/env python3
"""Re-sent-context census over a Claude Code session transcript ().

The harness re-attaches the bodies of the skills a session invoked, the instruction files, the skill listing and the
nested rules into every fresh context window after a compaction. This script measures, per window (the span between two
compact_boundary records), how many CHARACTERS each of those blocks carried, and ranks the invoked skills by chars
re-sent. Characters, not tokens; and it counts what the transcript RECORDS as attached, not what the model then read.

Per window it takes the LAST attachment of each kind in that window (the copy the next request carries), so a block that
was attached twice in one window is counted once. The compaction summary is the first user record after the boundary
whose text starts the harness's continuation notice.

Usage: resent-census.py [--transcript FILE]... [--last N] [--json] [--top K]
Exit: 0 printed, 2 usage or no readable transcript or zero windows (never a clean empty).
"""
import argparse, json, os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _claude_records import records_roots  # noqa: E402

SUMMARY_MARK = "continued from a previous conversation"


def blocks_of(rec):
    """(kind, name, chars) triples for one attachment record, or []."""
    a = rec.get("attachment") or {}
    k = a.get("type")
    out = []
    if k == "invoked_skills":
        for s in a.get("skills") or []:
            out.append(("invoked_skill", str(s.get("name")), len(s.get("content") or "")))
    elif k == "instructions":
        out.append(("instructions", "all", sum(len(f.get("content") or "") for f in a.get("files") or [])))
    elif k == "skill_listing":
        out.append(("skill_listing", "all", len(a.get("content") or "")))
    elif k == "nested_memory":
        c = a.get("content") or {}
        out.append(("nested_memory", str(a.get("path") or c.get("path")), len(c.get("content") or "")))
    return out


def census(path):
    windows = []
    cur = {"start": None, "last": {}, "summary": 0}
    seen_kinds = set()
    nlines = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            nlines += 1
            is_cb = '"compact_boundary"' in line
            is_att = '"type":"attachment"' in line
            is_sum = SUMMARY_MARK in line and not is_att
            if not (is_cb or is_att or is_sum):
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
                windows.append(cur)
                cur = {"start": rec.get("timestamp"), "last": {}, "summary": 0}
            elif rec.get("type") == "attachment":
                kinds = {}
                for kind, name, n in blocks_of(rec):
                    kinds.setdefault(kind, {})[name] = n
                    seen_kinds.add(kind)
                for kind, names in kinds.items():
                    if kind == "nested_memory":
                        cur["last"].setdefault(kind, {}).update(names)  # one record per file
                    else:
                        cur["last"][kind] = names
            elif rec.get("type") == "user" and not cur["summary"]:
                msg = rec.get("message") or {}
                c = msg.get("content")
                text = c if isinstance(c, str) else " ".join(
                    b.get("text", "") for b in c or [] if isinstance(b, dict))
                if SUMMARY_MARK in text[:400]:
                    cur["summary"] = len(text)
    windows.append(cur)
    return windows[1:], nlines, seen_kinds  # windows[0] is the span before the first boundary


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--transcript", action="append", default=[])
    ap.add_argument("--last", type=int, default=10)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ns = ap.parse_args(argv)
    paths = ns.transcript or sorted((str(p) for root in records_roots() for p in root.glob("*/*.jsonl")),
                                    key=os.path.getmtime)[-1:]
    paths = [p for p in paths if os.path.isfile(p)]
    if not paths:
        print("no readable transcript", file=sys.stderr)
        return 2
    result = []
    for p in paths:
        wins, nlines, kinds = census(p)
        wins = [w for w in wins if w["last"]]
        if not wins:
            print("%s: zero windows with attachments over %d lines: not a measurement" % (os.path.basename(p), nlines),
                  file=sys.stderr)
            return 2
        sel = wins[-ns.last:]
        rows = []
        for w in sel:
            tot = {k: sum(v.values()) for k, v in w["last"].items()}
            tot["compaction_summary"] = w["summary"]
            rows.append({"start": w["start"], "chars": tot, "skills": w["last"].get("invoked_skill", {})})
        n = len(rows)
        mean = {}
        for r in rows:
            for k, v in r["chars"].items():
                mean[k] = mean.get(k, 0) + v / n
        skill_mean = {}
        for r in rows:
            for k, v in r["skills"].items():
                skill_mean[k] = skill_mean.get(k, 0) + v / n
        total = sum(mean.values()) or 1
        result.append({
            "transcript_bytes": os.path.getsize(p), "lines": nlines, "windows_total": len(wins), "windows_used": n,
            "kinds_seen": sorted(kinds), "mean_chars_per_window": {k: round(v) for k, v in mean.items()},
            "share_of_resent": {k: round(v / total, 3) for k, v in mean.items()},
            "top_skills_mean_chars": sorted(((k, round(v)) for k, v in skill_mean.items()), key=lambda x: -x[1])[:ns.top],
            "windows": rows,
        })
    if ns.json:
        print(json.dumps(result, indent=1))
    else:
        for r in result:
            print("windows used %d of %d | transcript %.0f MB | kinds %s" % (
                r["windows_used"], r["windows_total"], r["transcript_bytes"] / 1e6, ",".join(r["kinds_seen"])))
            for k, v in sorted(r["mean_chars_per_window"].items(), key=lambda x: -x[1]):
                print("  %-20s mean %8d chars  share %5.1f%%" % (k, v, 100 * r["share_of_resent"][k]))
            print("  top invoked skills (mean chars re-sent per window):")
            for k, v in r["top_skills_mean_chars"]:
                print("    %-34s %7d" % (k, v))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
