#!/usr/bin/env python3
"""Group the session's journal entries into topical clusters (consolidate Step 0.65).

Step 0.65 had the model read the whole day's journal (often 50-80 KB), split it
into entries and group them by hand: by goal-id family first, then by shared
significant tokens. This script does the split and the grouping; the model
then writes one summary per cluster, which stays judgment.

Entries are the day file's `## HH:MM — <title>` sections. An entry's goal id
is the `(g-NNN-NN)` that journal entries end their title or body with, else the
first goal id in its title; its family is `g-NNN` (asp-NNN). Grouping:
  1. entries with a goal id group by family;
  2. clusters (and entries with no goal id) merge when they share at least
     MERGE_SHARED distinctive tokens and those are at least MERGE_JACCARD of
     the two clusters' distinctive tokens together, so a growing cluster does
     not absorb everything. A distinctive token is a word or path of 4+
     characters that starts with a letter, is not in STOPWORDS, and appears in
     2 or more entries but no more than DISTINCT_SHARE of them (a token in most
     entries is framework vocabulary, not a topic).
Fewer than MIN_ENTRIES entries -> one "session" cluster, as the step says.

The session window: --since (ISO), else working-memory session_start, else the
whole day; `since_source` says which. Read-only.

Usage: journal-cluster.py [--date YYYY-MM-DD] [--since ISO] [--journal PATH]
Exit 0 with JSON; exit 2 with {"error": ...} when the journal cannot be read.
"""
import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402 -- needs SCRIPT_DIR on sys.path

MIN_ENTRIES = 4
MERGE_SHARED = 3
MERGE_JACCARD = 0.25
DISTINCT_SHARE = 0.3
HEADING_CHARS = 160
ENTRY_RE = re.compile(r"^## (\d{1,2}):(\d{2})\s*[—-]+\s*(.*)$")
GOAL_RE = re.compile(r"(?<![\w-])g-(\d{1,4})-\d+\b")
TRAILING_GOAL_RE = re.compile(r"\((g-\d{1,4}-\d+)\)\s*$")
TOKEN_RE = re.compile(r"[a-z][a-z0-9_./-]{3,}")
STOPWORDS = frozenset("""
goal goals deep routine encoded encode encoding committed commit verified verify
outcome outcomes summary value source status reason result results read reads
with from that this they them their there then than when what which were been
have into over under after before about also only same each every both none
because while where would could should does done made make next first last
agent agents session iteration close closed closes ready open note notes line lines
quiet reliability surface users touch stayed solid
""".split())


def _today():
    return dt.datetime.utcnow().date()


def read_session_start():
    """Working-memory session_start, or None (unset or unreadable)."""
    try:
        from _runtime_bash import bash_cmd
        p = subprocess.run(bash_cmd(SCRIPT_DIR / "wm-read.sh", "session_start"),
                           capture_output=True, text=True, timeout=30)
    except Exception:  # noqa: BLE001 -- the window falls back to the whole day
        return None
    raw = (p.stdout or "").strip().strip('"')
    if p.returncode != 0 or raw in ("", "null"):
        return None
    return raw


def split_entries(text, day):
    entries, cur = [], None
    for line in text.splitlines():
        m = ENTRY_RE.match(line)
        if m:
            if cur:
                entries.append(cur)
            hh, mm, title = int(m.group(1)), int(m.group(2)), m.group(3).strip()
            cur = {"time": f"{hh:02d}:{mm:02d}", "at": dt.datetime.combine(day, dt.time(hh % 24, mm)),
                   "title": title, "body": []}
        elif cur is not None:
            cur["body"].append(line)
    if cur:
        entries.append(cur)
    for e in entries:
        body = "\n".join(e.pop("body")).strip()
        e["text"] = e["title"] + "\n" + body
        m = TRAILING_GOAL_RE.search(e["title"]) or TRAILING_GOAL_RE.search(body)
        if not m:
            g = GOAL_RE.search(e["title"])
            gid = g.group(0) if g else None
        else:
            gid = m.group(1)
        e["goal_id"] = gid
        e["family"] = ("g-" + GOAL_RE.match(gid).group(1)) if gid else None
    return entries


def _tokens(text):
    return {t.strip("./-_") for t in TOKEN_RE.findall(text.lower())} - STOPWORDS - {""}


def cluster(entries):
    """Pure: entries (from split_entries) -> list of clusters."""
    if len(entries) < MIN_ENTRIES:
        return [{"label": "session", "families": sorted({e["family"] for e in entries if e["family"]}),
                 "entries": entries}]
    toks = [_tokens(e["text"]) for e in entries]
    df = {}
    for ts in toks:
        for t in ts:
            df[t] = df.get(t, 0) + 1
    cap = max(1, int(len(entries) * DISTINCT_SHARE))
    distinct = [{t for t in ts if df[t] <= cap and df[t] >= 2} for ts in toks]
    groups, by_family = [], {}
    for i, e in enumerate(entries):
        if e["family"] in by_family:
            by_family[e["family"]]["idx"].append(i)
        else:
            g = {"idx": [i], "families": {e["family"]} if e["family"] else set()}
            groups.append(g)
            if e["family"]:
                by_family[e["family"]] = g
    merged = True
    while merged:
        merged = False
        for a in range(len(groups)):
            ta = set().union(*(distinct[i] for i in groups[a]["idx"]))
            for b in range(a + 1, len(groups)):
                tb = set().union(*(distinct[i] for i in groups[b]["idx"]))
                inter = len(ta & tb)
                if inter >= MERGE_SHARED and inter / len(ta | tb) >= MERGE_JACCARD:
                    groups[a]["idx"] += groups[b]["idx"]
                    groups[a]["families"] |= groups[b]["families"]
                    del groups[b]
                    merged = True
                    break
            if merged:
                break
    out = []
    for g in groups:
        idx = sorted(g["idx"])
        shared = {}
        for i in idx:
            for t in distinct[i]:
                shared[t] = shared.get(t, 0) + 1
        top = [t for t, n in sorted(shared.items(), key=lambda kv: (-kv[1], kv[0])) if n >= 2][:3]
        fams = sorted(f for f in g["families"] if f)
        label = ", ".join("asp-" + f[2:] for f in fams) if fams else (" / ".join(top) or entries[idx[0]]["title"][:40])
        out.append({"label": label, "families": fams, "shared_tokens": top,
                    "entries": [entries[i] for i in idx]})
    out.sort(key=lambda c: c["entries"][0]["at"])
    return out


def render(clusters):
    return [{"label": c["label"], "families": c["families"],
             "shared_tokens": c.get("shared_tokens", []),
             "entries": [{"time": e["time"], "goal_id": e["goal_id"],
                          "title": e["title"][:HEADING_CHARS]} for e in c["entries"]]}
            for c in clusters]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", help="journal day, YYYY-MM-DD (default: today, UTC)")
    ap.add_argument("--since", help="session start, ISO (default: working-memory session_start)")
    ap.add_argument("--journal", help="journal file (default: the agent's file for --date)")
    a = ap.parse_args()
    try:
        day = dt.date.fromisoformat(a.date) if a.date else _today()
    except ValueError:
        print(json.dumps({"error": f"bad --date {a.date!r}"}))
        return 2
    if a.journal:
        path = Path(a.journal)
    else:
        from _paths import AGENT_DIR
        path = Path(AGENT_DIR) / "journal" / f"{day:%Y}" / f"{day:%m}" / f"{day:%Y-%m-%d}.md"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(json.dumps({"error": f"journal unreadable: {e}", "journal": str(path)}))
        return 2
    since_raw, since_source = a.since, "flag"
    if not since_raw:
        since_raw, since_source = read_session_start(), "session_start"
    since = parse_naive_iso(since_raw)
    if since is None:
        since_source = "whole_day"
    all_entries = split_entries(text, day)
    entries = [e for e in all_entries if since is None or e["at"] >= since.replace(second=0, microsecond=0)]
    clusters = cluster(entries)
    print(json.dumps({"journal": str(path), "date": day.isoformat(),
                      "since": since.isoformat() if since else None, "since_source": since_source,
                      "entries_in_day": len(all_entries), "entries": len(entries),
                      "linear": len(entries) < MIN_ENTRIES, "cluster_count": len(clusters),
                      "clusters": render(clusters)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
