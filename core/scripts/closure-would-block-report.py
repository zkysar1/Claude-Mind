#!/usr/bin/env python3
"""closure-would-block-report.py — what a closure-evidence gate would have refused ().

Read-only view over the `closure-would-block` firings the daemon writes at its two
close chokepoints (update_goal status=completed, complete_by). It exists so the
enforcement-scope decision (g-115-5160) is made from a measured refusal rate on the
closes the real gate never sees, not from a feared 73 percent and not from the
do_verify rate, which excludes those closes by construction.

Usage:
  python3 core/scripts/closure-would-block-report.py [--days N] [--output text|json]

  --days N     Look-back window in days (default 30).
  --output     text (default) or json.
  --meta-dir   Read this meta dir instead of the resolved one (tests).

How to read it:
  population   holder = the session holding the claim closed the goal. Only holder
               closes count toward a rate. non_holder (recovery sweeps close and
               reopen foreign goals by design) and unattributed (no claim session on
               the record) are listed so the exclusion is visible, never silent.
  gated        The close has a closure-evidence-gate firing for the same goal in the
               hours before it that JUDGED it (decision pass, block or override).
               UNGATED closes are the ones nothing judged, and the rate that matters
               is would-block among them. A `noop` firing (nothing to evidence: a
               recurring goal, which closes through complete-by, or a goal with no
               verification outcomes) or a `fail_open` firing (the gate faulted and
               the close proceeded) judged nothing, so it does not gate the close; the
               report keeps it as its own field (gated_sanity.unjudged_by), never
               folded into the judged count (guard-4178).
  would-block  The structural half of the closure-evidence verdict only (a table
               exists, every outcome has a row, MET carries a value, NOT MET names a
               carrier). A LOWER BOUND on what the full gate would refuse.
  outcome_class
               Joined from the stamp row iteration-close writes after the status
               commit. "unstamped" means no stamp followed within two hours, which
               is itself the sign of a close that did not go through do_verify.
  character    The game-character loop's closes (closer_role `character`, which
               its record sends on complete-by), counted apart from the holder rate
               because that loop claims nothing, so none of its closes is a holder
               close. Its would-block rate among closes with verification outcomes
               is the share of game goals recorded done with no body-log proof, plus
               any proven done on a goal that declares several outcomes: a proven
               done writes one evidence row only for a goal with one outcome, since
               one entry proves one act (core/config/conventions/character-loop.md,
               section 4). A done with no proof closes only a goal no aspire was sent
               for: one whose proof never came after an aspire is a lapse, which
               closes nothing (expired, or a skipped cycle), so it is not counted here.

A window with no close rows prints a NO-DATA line and exits 3. It is not a clean
rate: mind_api/src has no autoreload, so an observer that landed on disk but whose
daemon was never recycled records nothing.

Contract: never raises on a malformed row (counted, one stderr WARN). Exit 0 = a
report with data, 3 = no close rows in the window.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_log import firings_paths  # noqa: E402

LEDGER_ID = "closure-would-block"
REAL_GATE_ID = "closure-evidence-gate"
# The X-Mind-Body-Role the game-character loop's record sends on complete-by (character-loop.py CLOSER_ROLE;
# a test pins the two together).
CHARACTER_ROLE = "character"

# Decisions the real gate STORES when it judged NOTHING (): closure_evidence.evaluate returns
# "noop" for a recurring goal or a goal with no verification outcomes, and the gate emits
# "error" when it faulted and failed open, which _gate_log coerces to "fail_open" (it is not
# a valid decision). A firing with one of these does not gate a close.
NOT_A_JUDGMENT = ("noop", "fail_open")

# The real gate runs before the status write, and a close that runs the domain suite
# between them can take a while; the join looks this far back for the gate's firing.
GATE_LOOKBACK = timedelta(hours=6)
# iteration-close stamps outcome_class right after the status commit.
STAMP_WINDOW = timedelta(hours=2)

EXIT_OK = 0
EXIT_NO_DATA = 3


def _ts(value):
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def read_rows(meta_dir, since):
    """-> (rows, malformed) for the two gate ids with ts >= since, oldest file first."""
    rows, malformed = [], 0
    for path in firings_paths(meta_dir):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if "closure-" not in line:        # cheap pre-filter on a 70 MB store
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    malformed += 1
                    continue
                if not isinstance(row, dict) or row.get("gate_id") not in (LEDGER_ID, REAL_GATE_ID):
                    continue
                ts = _ts(row.get("ts"))
                if ts is None:
                    malformed += 1
                    continue
                if ts >= since:
                    row["_ts"] = ts
                    rows.append(row)
    return rows, malformed


def _bucket():
    return {"closes": 0, "gated": 0, "ungated": 0, "ungated_with_outcomes": 0,
            "would_block_ungated": 0, "no_table_ungated": 0, "would_block_gated": 0}


def _add(bucket, close):
    bucket["closes"] += 1
    if close["gated"]:
        bucket["gated"] += 1
        bucket["would_block_gated"] += 1 if close["would_block"] else 0
        return
    bucket["ungated"] += 1
    if close["has_outcomes"]:
        bucket["ungated_with_outcomes"] += 1
    if close["would_block"]:
        bucket["would_block_ungated"] += 1
        bucket["no_table_ungated"] += 1 if close["no_table"] else 0


def _rates(bucket):
    out = dict(bucket)
    u, uo = bucket["ungated"], bucket["ungated_with_outcomes"]
    out["rate_ungated"] = round(bucket["would_block_ungated"] / u, 3) if u else None
    out["rate_ungated_with_outcomes"] = (
        round(bucket["would_block_ungated"] / uo, 3) if uo else None)
    return out


def build_report(rows, *, window_start, now, malformed=0):
    ledger = [r for r in rows if r["gate_id"] == LEDGER_ID]
    gate_by_hash = defaultdict(list)
    for r in rows:
        if r["gate_id"] == REAL_GATE_ID and r.get("payload_hash"):
            gate_by_hash[r["payload_hash"]].append((r["_ts"], r.get("decision")))
    stamps_by_hash = defaultdict(list)
    for r in ledger:
        ex = r.get("extra") or {}
        if ex.get("event") == "outcome_class" and r.get("payload_hash"):
            stamps_by_hash[r["payload_hash"]].append((r["_ts"], ex.get("outcome_class") or "unstamped"))

    closes, populations, fail_open = [], Counter(), 0
    for r in ledger:
        ex = r.get("extra") or {}
        if r.get("decision") == "fail_open":
            fail_open += 1
            continue
        if ex.get("event") != "close" or r["_ts"] < window_start:
            continue
        h, ts = r.get("payload_hash"), r["_ts"]
        firings = sorted(((t, d) for t, d in gate_by_hash.get(h, []) if timedelta(0) <= ts - t <= GATE_LOOKBACK),
                         key=lambda td: td[0])
        real = [(t, d) for t, d in firings if d not in NOT_A_JUDGMENT]
        stamp = sorted((t, c) for t, c in stamps_by_hash.get(h, []) if timedelta(0) <= t - ts <= STAMP_WINDOW)
        closes.append({
            "closure_path": ex.get("closure_path") or "?",
            "population": ex.get("population") or "?",
            "gated": bool(real),
            "real_decision": real[-1][1] if real else None,
            "unjudged_by": None if real else (firings[-1][1] if firings else "no_firing"),
            "note_chars": ex.get("note_chars"),
            "would_block": bool(ex.get("would_block")),
            "no_table": bool(ex.get("no_table")),
            "has_outcomes": bool(ex.get("has_outcomes")),
            "recurring": bool(ex.get("recurring")),
            "outcome_class": stamp[0][1] if stamp else "unstamped",
            "closer_role": ex.get("closer_role") or "-",
            "hypothesis_goal": bool(ex.get("hypothesis_goal")),
            "origin_kind": ex.get("origin_kind") or "-",
        })
        populations[(closes[-1]["closure_path"], closes[-1]["population"])] += 1

    holder = [c for c in closes if c["population"] == "holder"]
    groups = {}
    for name, key in (("by_path", lambda c: c["closure_path"]),
                      ("by_outcome_class", lambda c: c["outcome_class"]),
                      ("by_has_outcomes", lambda c: "with_outcomes" if c["has_outcomes"] else "no_outcomes"),
                      ("by_closer_role", lambda c: c["closer_role"]),
                      ("by_hypothesis_goal", lambda c: "hypothesis" if c["hypothesis_goal"] else "other"),
                      ("by_origin_kind", lambda c: c["origin_kind"]),
                      ("by_path_and_class", lambda c: f'{c["closure_path"]}/{c["outcome_class"]}')):
        b = defaultdict(_bucket)
        for c in holder:
            _add(b[key(c)], c)
        groups[name] = {k: _rates(v) for k, v in sorted(b.items())}
    overall = _bucket()
    for c in holder:
        _add(overall, c)
    character = [c for c in closes if c["closer_role"] == CHARACTER_ROLE]
    with_outcomes = [c for c in character if c["has_outcomes"]]
    blocked = sum(1 for c in with_outcomes if c["would_block"])

    return {
        "window": {"from": window_start.isoformat(timespec="seconds"),
                   "to": now.isoformat(timespec="seconds")},
        "rows": {"close": len(closes), "fail_open": fail_open,
                 "real_gate": sum(len(v) for v in gate_by_hash.values()),
                 "malformed": malformed},
        "populations": {f"{p}/{pop}": n for (p, pop), n in sorted(populations.items())},
        "holder": _rates(overall),
        "character": {
            "closes": len(character),
            "with_outcomes": len(with_outcomes),
            "would_block": blocked,
            "no_table": sum(1 for c in with_outcomes if c["would_block"] and c["no_table"]),
            "populations": dict(Counter(c["population"] for c in character)),
            "rate_would_block_with_outcomes": round(blocked / len(with_outcomes), 3) if with_outcomes else None,
        },
        "gated_sanity": {
            "gated_would_block": overall["would_block_gated"],
            "gated_would_block_empty_note": sum(
                1 for c in holder if c["gated"] and c["would_block"] and c["note_chars"] == 0),
            "real_decisions": dict(Counter(c["real_decision"] for c in holder if c["gated"])),
            "unjudged_by": dict(Counter(c["unjudged_by"] for c in holder if not c["gated"])),
        },
        **groups,
    }


def _fmt_rate(v):
    return "  n/a" if v is None else f"{100 * v:4.0f}%"


def render_text(rep):
    w, rows = rep["window"], rep["rows"]
    out = [f"closure-would-block report  {w['from']} .. {w['to']}",
           f"rows: {rows['close']} close, {rows['fail_open']} observer fault(s), "
           f"{rows['real_gate']} real-gate firing(s) joined, {rows['malformed']} malformed",
           "",
           "POPULATION (only holder counts toward a rate; the rest is listed, not hidden):"]
    for k, n in rep["populations"].items():
        out.append(f"  {k:<28} {n:>6}")
    h, san = rep["holder"], rep["gated_sanity"]
    unjudged = ", ".join(f"{k} {n}" for k, n in sorted(san["unjudged_by"].items())) or "none"
    out += ["",
            "HOLDER CLOSES: %d | judged by the real gate: %d | UNGATED: %d (%d carry verification outcomes)"
            % (h["closes"], h["gated"], h["ungated"], h["ungated_with_outcomes"]),
            "  UNGATED = nothing judged the close; the gate's own firing was: %s" % unjudged,
            "  would-block among ungated: %d = %s of ungated, %s of ungated-with-outcomes "
            "(the figure comparable to the 73%% fear); %d of them had NO table at all"
            % (h["would_block_ungated"], _fmt_rate(h["rate_ungated"]).strip(),
               _fmt_rate(h["rate_ungated_with_outcomes"]).strip(), h["no_table_ungated"]),
            "  sanity: judged closes the structural verdict would refuse: %d (expected ~0); %d of them had an "
            "empty outcome_note at the status write (a --summary-only close lands its note after it)"
            % (san["gated_would_block"], san["gated_would_block_empty_note"]),
            ""]
    ch = rep["character"]
    out += ["CHARACTER LOOP CLOSES (closer_role %s; the game loop claims nothing, so none counts above): %d | "
            "with verification outcomes: %d" % (CHARACTER_ROLE, ch["closes"], ch["with_outcomes"]),
            "  would-block among them: %d = %s (done with no body-log proof, or proven on a goal with several "
            "outcomes); %d of them had NO table"
            % (ch["would_block"], _fmt_rate(ch["rate_would_block_with_outcomes"]).strip(), ch["no_table"]),
            ""]
    for title, key in (("BY PATH", "by_path"), ("BY OUTCOME CLASS", "by_outcome_class"),
                       ("BY VERIFICATION", "by_has_outcomes"), ("BY CLOSER ROLE", "by_closer_role"),
                       ("BY GOAL KIND", "by_hypothesis_goal"), ("BY ORIGIN", "by_origin_kind")):
        out.append(f"{title}:   closes gated ungated u+outc  wb-ungated  rate(u)  rate(u+outc)")
        for name, b in rep[key].items():
            out.append(f"  {name:<24}{b['closes']:>5}{b['gated']:>6}{b['ungated']:>8}{b['ungated_with_outcomes']:>7}"
                       f"{b['would_block_ungated']:>11}   {_fmt_rate(b['rate_ungated'])}     {_fmt_rate(b['rate_ungated_with_outcomes'])}")
        out.append("")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--output", choices=("text", "json"), default="text")
    ap.add_argument("--meta-dir", default=None)
    ap.add_argument("--now", default=None, help="ISO timestamp standing in for now (tests)")
    args = ap.parse_args(argv)

    now = _ts(args.now) if args.now else datetime.now()
    if now is None:
        print("closure-would-block-report: --now is not an ISO timestamp", file=sys.stderr)
        return 2
    window_start = now - timedelta(days=args.days)
    meta_dir = Path(args.meta_dir) if args.meta_dir else None
    rows, malformed = read_rows(meta_dir, window_start - GATE_LOOKBACK)
    if malformed:
        print(f"closure-would-block-report: WARN {malformed} malformed firing row(s) skipped", file=sys.stderr)
    rep = build_report(rows, window_start=window_start, now=now, malformed=malformed)
    print(json.dumps(rep, indent=2, sort_keys=True) if args.output == "json" else render_text(rep))
    if rep["rows"]["close"] == 0:
        print("NO-DATA: no closure-would-block close rows in the window. This is not a clean rate: "
              "mind_api/src has no autoreload, so check the daemon was recycled after the observer "
              "landed before reading this as 'nothing was closed'.", file=sys.stderr)
        return EXIT_NO_DATA
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
