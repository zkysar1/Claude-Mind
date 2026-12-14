#!/usr/bin/env python3
"""claim_spill_census -- how often a Body's claim output spills the harness inline bound,
and what the Body did next (g-353-13571).

A Body harness saves a tool result past its inline bound to a file and shows the model a preview
plus a notice ("the output is N characters in M lines; its first K characters are shown. The whole
output is in <path>"). The g-353-13571 fix prints a CLAIMED verdict line first in the claim output
so a spilled preview still says whether the claim landed. This census measures what is left: over
a time window of Body transcripts it counts the claim calls, the claim results that carry the
notice (spilled), the spilled previews that still hold the CLAIMED line, and the spilled claims
that were followed by another claim call before any call read the saved output or ran entry-brief.

The notice control: a window where no tool result of ANY kind carries the notice is not a window
with no spills, it is a window the notice parser cannot see (another harness, a wrong window), so
every spill count is reported UNMEASURED and the exit code is 3.

Sources: the transcript archive (default; every machine's index, core/scripts/transcript_archive.py)
or --dir PATH (transcript .jsonl files on this box). Read-only. Prints numbers and short command
heads only.

    bash core/scripts/claim-spill-census.sh --days 7
    bash core/scripts/claim-spill-census.sh --since 2026-11-19T02:00:00 --until 2026-11-21T02:00:00 --json
"""
from __future__ import annotations

import argparse
import calendar
import collections
import datetime
import json
import re
import sys
import time
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

NOTICE = re.compile(r"output is ([\d,]+) \w+ in ([\d,]+) \w+; its first ([\d,]+) \w+ are shown")
SAVED = re.compile(r"whole output is in (\S+?):\s")
CLAIMED = re.compile(r"\bCLAIMED\s+(g-\d+-\d+(?:-[a-z])?)\b")
GOAL = re.compile(r"\bg-\d+-\d+(?:-[a-z])?\b")
CLAIM_CALL = re.compile(
    r"(?<![\w-])(?:bash|sh)\s+\S*aspirations-claim\.sh\b"
    r"|(?<![\w-])(?:py|python3?)(?:\s+-\w+)*\s+\S*worker_execute\.py\s+(?P<top>claim-top)\b")
LOOKAHEAD = 8          # tool calls after a spilled claim that still belong to the same claim cycle
MAX_EVENTS = 60        # spilled claims listed in the report (the counts are never capped)
ISO = "%Y-%m-%dT%H:%M:%S"


def result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(x.get("text", "") for x in c if isinstance(x, dict))
    return ""


def lines_of(chunks: Iterable[bytes]) -> Iterator[bytes]:
    buf = b""
    for chunk in chunks:
        buf += chunk
        parts = buf.split(b"\n")
        buf = parts.pop()
        for ln in parts:
            if ln.strip():
                yield ln
    if buf.strip():
        yield buf


def analyze(lines: Iterable[bytes], since: str = "", until: str = "") -> Tuple[dict, List[dict]]:
    """One transcript -> (counters, the tool calls in order). A call carries its result summary."""
    uses: Dict[object, dict] = {}
    seq: List[dict] = []
    out = {"bad_lines": 0, "tool_results": 0, "notices_any_tool": 0}
    for raw in lines:
        try:
            o = json.loads(raw)
        except ValueError:
            out["bad_lines"] += 1
            continue
        if not isinstance(o, dict):
            continue
        ts = o.get("timestamp")
        ts = ts[:19] if isinstance(ts, str) else ""
        if ts and ((since and ts < since) or (until and ts >= until)):
            continue
        msg = o.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            kind = b.get("type")
            if kind == "tool_use":
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                cmd = inp.get("command") if isinstance(inp.get("command"), str) else ""
                hit = CLAIM_CALL.search(cmd)
                call = {"ts": ts, "name": str(b.get("name")), "cmd": cmd[:300],
                        "blob": json.dumps(inp)[:600], "claim": bool(hit),
                        "kind": "" if not hit else "claim-top" if hit.group("top") else "claim.sh",
                        "res": None}
                uses[b.get("id")] = call
                seq.append(call)
            elif kind == "tool_result":
                out["tool_results"] += 1
                txt = result_text(b)
                n = NOTICE.search(txt)
                if n:
                    out["notices_any_tool"] += 1
                call = uses.get(b.get("tool_use_id"))
                if call is not None:
                    s = SAVED.search(txt) if n else None
                    c = CLAIMED.search(txt)
                    call["res"] = {"spilled": bool(n),
                                   "out_chars": int(n.group(1).replace(",", "")) if n else None,
                                   "saved": s.group(1) if s else None,
                                   "claimed_id": c.group(1) if c else None}
    return out, seq


def _goal_of(call: dict) -> Optional[str]:
    """The goal a claim call is about: the id its result names as CLAIMED, else the id in its command."""
    r = call["res"] or {}
    if r.get("claimed_id"):
        return r["claimed_id"]
    m = GOAL.search(call["cmd"])
    return m.group(0) if m else None


def claim_events(seq: List[dict], lookahead: int = LOOKAHEAD) -> List[dict]:
    """One event per claim call. A spilled one also says what the Body did next."""
    events = []
    for i, c in enumerate(seq):
        if not c["claim"]:
            continue
        r = c["res"] or {}
        ev = {"ts": c["ts"], "kind": c["kind"], "has_result": c["res"] is not None,
              "spilled": bool(r.get("spilled")), "claimed_line": bool(r.get("claimed_id")),
              "out_chars": r.get("out_chars"), "head": c["cmd"][:80]}
        if ev["spilled"]:
            saved = r.get("saved")
            recovered, nxt, gap = False, None, None
            for j in range(i + 1, min(len(seq), i + 1 + lookahead)):
                d = seq[j]
                if d["claim"]:
                    nxt, gap = d, j - i
                    break
                if "entry-brief" in d["cmd"] or (saved and saved in d["blob"]):
                    recovered = True
            ev["recovered"] = recovered
            ev["gap"] = gap
            ev["next_claim"] = None
            ev["next_head"] = None
            if nxt is not None:
                first, second = _goal_of(c), _goal_of(nxt)
                ev["next_claim"] = ("same" if first and second and first == second
                                    else "other" if first and second else "unknown")
                ev["next_head"] = nxt["cmd"][:80]
        events.append(ev)
    return events


def census(sources: Iterable[Tuple[str, str, Iterable[bytes]]], since: str = "", until: str = "",
           lookahead: int = LOOKAHEAD) -> dict:
    """sources yields (machine, label, byte chunks). Returns the report."""
    tot: collections.Counter = collections.Counter()
    by_machine: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    by_day: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    by_kind: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    listed: List[dict] = []
    for machine, label, chunks in sources:
        size = {"n": 0}

        def counted(it=chunks, box=size):
            for ch in it:
                box["n"] += len(ch)
                yield ch

        counters, seq = analyze(lines_of(counted()), since, until)
        tot["transcripts"] += 1
        tot["bytes"] += size["n"]
        for k in ("bad_lines", "tool_results", "notices_any_tool"):
            tot[k] += counters[k]
        by_machine[machine]["transcripts"] += 1
        for ev in claim_events(seq, lookahead):
            row = (tot, by_machine[machine], by_day[ev["ts"][:10] or "undated"], by_kind[ev["kind"]])
            for t in row:
                t["claims"] += 1
                if ev["claimed_line"]:
                    t["claims_with_claimed_line"] += 1
                if ev["spilled"]:
                    t["spilled"] += 1
                    if ev["claimed_line"]:
                        t["spilled_with_claimed_line"] += 1
                    if ev["next_claim"] is not None:
                        t["claim_after_spill"] += 1
                        if not ev["recovered"]:
                            t["unrecovered"] += 1
            if ev["spilled"] and len(listed) < MAX_EVENTS:
                listed.append(dict(ev, machine=machine))
    seated = tot["notices_any_tool"] > 0 and tot["claims"] > 0
    return {"since": since, "until": until, "lookahead": lookahead,
            "controls": {"transcripts": tot["transcripts"], "bytes": tot["bytes"],
                         "tool_results": tot["tool_results"], "notices_any_tool": tot["notices_any_tool"],
                         "claim_calls": tot["claims"], "bad_lines": tot["bad_lines"], "seated": seated},
            "verdict": "MEASURED" if seated else "UNMEASURED",
            "totals": {k: tot[k] for k in ("claims", "claims_with_claimed_line", "spilled",
                                           "spilled_with_claimed_line", "claim_after_spill", "unrecovered")},
            "by_machine": {m: dict(c) for m, c in sorted(by_machine.items())},
            "by_day": {d: dict(c) for d, c in sorted(by_day.items())},
            "by_kind": {k: dict(c) for k, c in sorted(by_kind.items())},
            "spilled_events": listed}


# ---------------------------------------------------------------- sources

def dir_sources(dirs: List[str]) -> Iterator[Tuple[str, str, Iterable[bytes]]]:
    for d in dirs:
        root = Path(d)
        for p in sorted(root.rglob("*.jsonl")):
            yield root.name, p.name, _file_chunks(p)


def _file_chunks(p: Path) -> Iterator[bytes]:
    with open(p, "rb") as fh:
        while True:
            ch = fh.read(1 << 20)
            if not ch:
                return
            yield ch


def _machines(dest, ta) -> List[str]:
    root = getattr(dest, "root", None)
    if root is not None:                                  # a local archive destination
        base = Path(root) / ta.ARCHIVE_PREFIX
        return sorted(p.name for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    prefix = "%s/%s/" % (dest.env_id, ta.ARCHIVE_PREFIX)  # a remote archive destination
    names, token = [], None
    while True:
        kw = {"Bucket": dest.bucket, "Prefix": prefix, "Delimiter": "/"}
        if token:
            kw["ContinuationToken"] = token
        r = dest.s3.list_objects_v2(**kw)
        names += [p["Prefix"][len(prefix):].strip("/") for p in r.get("CommonPrefixes", [])]
        token = r.get("NextContinuationToken")
        if not token:
            return sorted(names)


def archive_sources(dest, harness: str, since_epoch: float,
                    machines: Optional[List[str]] = None) -> Iterator[Tuple[str, str, Iterable[bytes]]]:
    import transcript_archive as ta                       # core/scripts, this directory
    for m in (machines or _machines(dest, ta)):
        idx = ta.load_index(dest, m)
        for key, entry in sorted(idx.get("entries", {}).items()):
            if not key.startswith(harness + "/"):
                continue
            mt = entry.get("mtime")
            if isinstance(mt, (int, float)) and mt < since_epoch:
                continue                                  # not modified in the window: holds nothing in it
            yield m, key, _entry_chunks(dest, ta, entry)


def _entry_chunks(dest, ta, entry: dict) -> Iterator[bytes]:
    for p in ta.pieces(entry):
        for chunk in dest.iter_range(p["key"], 0, None if p["whole"] else p["size"]):
            yield chunk


# ---------------------------------------------------------------- report

def render(rep: dict, harness: str, source: str) -> str:
    c, t = rep["controls"], rep["totals"]
    L = ["claim-spill census | window %s .. %s | harness %s | source %s"
         % (rep["since"] or "start", rep["until"] or "now", harness, source),
         "controls: %d transcripts, %.1f MB, %d tool results, %d carry the notice (any tool), %d claim calls, %d bad lines"
         % (c["transcripts"], c["bytes"] / 1048576.0, c["tool_results"], c["notices_any_tool"],
            c["claim_calls"], c["bad_lines"]),
         "verdict: %s%s" % (rep["verdict"], "" if c["seated"] else
                            " -- no tool result of any kind carries the notice (or no claim call): every spill count below is NOT a measurement")]
    if c["seated"]:
        rate = 100.0 * t["spilled"] / max(1, t["claims"])
        L.append("claims %d | with a CLAIMED line in the result %d | spilled %d (%.2f%%) | spilled preview still holding the CLAIMED line %d"
                 % (t["claims"], t["claims_with_claimed_line"], t["spilled"], rate, t["spilled_with_claimed_line"]))
        L.append("spilled and followed by another claim call within %d tool calls: %d | of those with no read of the saved output or entry-brief between: %d"
                 % (rep["lookahead"], t["claim_after_spill"], t["unrecovered"]))
        L.append("by claim path (spilled/claims, spilled previews holding the CLAIMED line): " + ", ".join(
            "%s %d/%d (%d)" % (k, v.get("spilled", 0), v.get("claims", 0), v.get("spilled_with_claimed_line", 0))
            for k, v in rep["by_kind"].items()))
        L.append("by day (UTC): " + ", ".join("%s %d/%d" % (d, v.get("spilled", 0), v.get("claims", 0))
                                              for d, v in rep["by_day"].items()))
        L.append("by machine (spilled/claims): " + ", ".join(
            "%s %d/%d" % (m, v.get("spilled", 0), v.get("claims", 0)) for m, v in rep["by_machine"].items()
            if v.get("claims")))
        for ev in rep["spilled_events"]:
            nxt = ("claim %s %s: %s" % (ev["next_claim"], ev["gap"], ev["next_head"])) if ev["next_claim"] else "no claim within the window"
            L.append("  spilled %s %s %s %s chars claimed_line=%s recovered=%s next=%s"
                     % (ev["machine"], ev["ts"], ev["kind"], ev["out_chars"], ev["claimed_line"], ev["recovered"], nxt))
    return "\n".join(L)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=float, default=7.0, help="window start = now minus this many days (default 7)")
    ap.add_argument("--since", default="", help="window start, UTC YYYY-MM-DDTHH:MM:SS (overrides --days)")
    ap.add_argument("--until", default="", help="window end (exclusive), UTC YYYY-MM-DDTHH:MM:SS")
    ap.add_argument("--harness", default="zak-code", help="archive harness name (default zak-code)")
    ap.add_argument("--machine", action="append", default=None, help="archive machine to read (repeatable)")
    ap.add_argument("--dir", action="append", default=None,
                    help="read *.jsonl transcripts under this directory instead of the archive (repeatable)")
    ap.add_argument("--lookahead", type=int, default=LOOKAHEAD)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    since = a.since or (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=a.days)).strftime(ISO)
    try:
        since_epoch = calendar.timegm(time.strptime(since, ISO))
    except ValueError:
        print("--since must read YYYY-MM-DDTHH:MM:SS", file=sys.stderr)
        return 2
    if a.dir:
        src, label = dir_sources(a.dir), "dir"
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import transcript_archive as ta
        dest, _me = ta.resolve(Path(__file__).resolve().parent.parent.parent)
        src, label = archive_sources(dest, a.harness, since_epoch, a.machine), "archive"
    rep = census(src, since, a.until, a.lookahead)
    print(json.dumps(rep, indent=1) if a.json else render(rep, a.harness, label))
    return 0 if rep["verdict"] == "MEASURED" else 3


if __name__ == "__main__":
    sys.exit(main())
