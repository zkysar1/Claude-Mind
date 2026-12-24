#!/usr/bin/env python3
"""select-batch-plan — the mechanical half of /aspirations-select's batching and
self-alignment trigger.

After ranking, the skill had the model read the context zone from
context-budget.json and build the batch from ranked_goals by a fixed rule per
zone, then work out all_recurring and recurring_heavy and compare the
alignment counter with planning.check_interval_goals. This command does that.
Two things stay with the model: in the tight zone, whether the candidates are
"minimal effort" (no goal field records effort), and the work-alignment and
Program-alignment calls when the trigger fires.

INPUT: ranked_goals as a JSON list on stdin (goal-selector's entries:
goal_id, aspiration_id, category, skill, recurring), or --ranked-ids A,B,...:
their ids in ranked_goals' order, each looked up in the rows this session's
last `pace_forecast.py walk --top N` kept (pace_forecast.load_kept_rows), so
the caller need not echo the rows back. The given order is kept: the select
phases can pin a row to the top or re-sort after the walk. When that list is
only the first rows of the ranking, --recurring R/M gives the counts over the
whole ranking, which the trigger is about.

Batching, from the top-ranked goal (kept from the skill):
  fresh  (pct_to_autocompact < 50):  up to 3 goals of the same category
  normal (50 to 85):                 up to 2 of the same category and aspiration
  tight  (85 and up):                same category, aspiration and skill; the
                                     extra goals are listed as `tight_candidates`
                                     and join the batch only if the model judges
                                     them minimal effort.
Trigger: all_recurring OR recurring_heavy (at least 5 goals and over 90%%
recurring) OR goals_since_last_alignment_check >= check_interval_goals.

Zones are distance to autocompact (pct_to_autocompact), not raw usage:
context-budget-status.py classify_zone is the source of truth.

context-budget.json is read WITHOUT a fallback: a missing file is real
breakage (guard-160, g-243-01, rb-215), so the command fails loud (exit 3).
One host writes none by design: where a Mind has a body
(body_manners.body_present) no status line runs. There a MISSING file plans
with no zone at all: `zone` null, `zone_unread` says why, and the batch is the
top goal alone, since every larger batch needs a known zone. No zone is made
up, and the trigger, which needs none, still fires. A file that is there and
unreadable fails there too.
Writes nothing. Exit 0 planned; 2 usage; 3 budget file missing or unreadable,
or no ranking to plan: empty stdin (a failed upstream, never an empty ranking,
which is "[]"), or with --ranked-ids no saved walk in the last 600 s or an id
it did not keep (named; never a shorter batch).

--banner first prints context-budget-banner.sh's own line, the CTX banner the
skill quotes, so the skill makes one call where it made two. The banner runs
as the skill's separate call ran it: the same environment (so it reads this
session's own budget copy when there is one, while the plan keeps reading the
agent's file as before), never this command's stdin. Once the arguments parse
it prints whatever the plan's outcome, `CTX: unavailable (...)` included. A
banner that exits non-zero or prints nothing shows as `CTX: banner failed (rc N:
<its last stderr line>)`, never as a zone. The plan's JSON and exit code are the
same with or without it.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _ranking_summary import recurring_counts  # noqa: E402

LIMITS = {"fresh": 3, "normal": 2, "tight": 1}
BANNER = SCRIPT_DIR / "context-budget-banner.sh"
ZONE_UNREAD = "no budget file: no status line runs where a Mind has a body, so the batch is the top goal alone"


def check_interval():
    try:
        import yaml
        cfg = yaml.safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml")
                             .read_text(encoding="utf-8")) or {}
        return int((cfg.get("planning") or {}).get("check_interval_goals", 3))
    except Exception:  # noqa: BLE001
        return 3


def budget_path():
    from _paths import AGENT_DIR
    if not AGENT_DIR:
        raise FileNotFoundError("no agent bound, so no context-budget.json")
    return Path(AGENT_DIR) / "session" / "context-budget.json"


def read_zone(path):
    """(zone, pct). (None, None) only for a missing file where a Mind has a body: unknown, never a guess."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        from body_manners import body_present
        if body_present():
            return None, None
        raise
    data = json.loads(text)
    zone = data.get("zone")
    if zone not in LIMITS:
        raise ValueError("context-budget.json zone is %r" % zone)
    return zone, data.get("pct_to_autocompact")


def banner_line():
    """--banner: the banner script's stdout as it prints it, or a `CTX: banner failed` line."""
    try:
        from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
        proc = subprocess.run(bash_cmd(BANNER), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=30)
    except Exception as e:  # noqa: BLE001 -- say it failed, never make up a zone
        return "CTX: banner failed (%s: %s)" % (type(e).__name__, str(e)[:200])
    out = proc.stdout.rstrip("\n")
    if proc.returncode == 0 and out.strip():
        return out
    err = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
    return "CTX: banner failed (rc %s: %s)" % (proc.returncode, err[-1][:200] if err else "no output")


def plan(ranked, zone, since_alignment, interval, counts=None):
    batch, tight = [], []
    if ranked:
        top = ranked[0]
        batch = [top.get("goal_id")]
        for g in ranked[1:]:
            same = g.get("category") == top.get("category")
            if zone == "fresh" and same and len(batch) < LIMITS["fresh"]:
                batch.append(g.get("goal_id"))
            elif zone == "normal" and same and g.get("aspiration_id") == top.get("aspiration_id") \
                    and len(batch) < LIMITS["normal"]:
                batch.append(g.get("goal_id"))
            elif zone == "tight" and same and g.get("aspiration_id") == top.get("aspiration_id") \
                    and g.get("skill") == top.get("skill"):
                tight.append(g.get("goal_id"))
    rec, n = counts or (sum(1 for g in ranked if g.get("recurring")), len(ranked))
    all_recurring = n > 0 and rec == n
    recurring_heavy = n >= 5 and rec / n > 0.90
    reasons = [r for r, on in (("all_recurring", all_recurring), ("recurring_heavy", recurring_heavy),
                               ("cadence", since_alignment is not None and since_alignment >= interval)) if on]
    return {"zone": zone, "batch": batch, "batch_mode": len(batch) > 1, "tight_candidates": tight,
            "all_recurring": all_recurring, "recurring_heavy": recurring_heavy,
            "fire_alignment": bool(reasons), "alignment_reasons": reasons,
            "check_interval_goals": interval}


def ranked_from_walk(ids):
    """The saved walk's rows for `ids`, in the order given. Raises (LookupError naming every id the
    walk did not keep) rather than plan a shorter ranking."""
    from pace_forecast import load_kept_rows
    rows, _top = load_kept_rows()
    by_id = {}
    for r in rows:  # a goal id can repeat across agent queues: the higher-ranked row wins
        by_id.setdefault(r.get("goal_id"), r)
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise LookupError("not kept by the last walk: %s" % ", ".join(missing))
    return [by_id[i] for i in ids]


def read_ranked(args, stdin):
    """ranked_goals from --ranked-ids or stdin, or (None, exit code) after saying why."""
    if args.ranked_ids is not None:
        ids = [i.strip() for i in args.ranked_ids.split(",") if i.strip()]
        try:
            if not ids:
                raise ValueError("--ranked-ids names no goal")
            return ranked_from_walk(ids), 0
        except Exception as e:  # noqa: BLE001 -- every failure is "unknown", never a shorter batch
            print("select-batch-plan: no ranking from the saved walk (%s: %s); "
                  "pipe the ranked_goals JSON instead" % (type(e).__name__, e), file=sys.stderr)
            return None, 3
    text = stdin.read()
    if not text.strip():
        print("select-batch-plan: nothing on stdin (an empty ranking is '[]')", file=sys.stderr)
        return None, 3
    try:
        ranked = json.loads(text)
    except ValueError as e:
        print("select-batch-plan: stdin is not JSON: %s" % e, file=sys.stderr)
        return None, 2
    if not isinstance(ranked, list):
        print("select-batch-plan: stdin must be the ranked_goals JSON list", file=sys.stderr)
        return None, 2
    return ranked, 0


def main(argv=None, stdin=None):
    ap = argparse.ArgumentParser(
        prog="select-batch-plan.sh",
        description="Build the zone-aware goal batch from ranked_goals (JSON list on stdin, or "
                    "--ranked-ids) and decide whether the self-alignment check fires. Writes nothing.")
    ap.add_argument("--goals-since-alignment", type=int, default=None,
                    help="goals_since_last_alignment_check, as restored from loop_state")
    ap.add_argument("--recurring", type=recurring_counts, default=None, metavar="R/M",
                    help="recurring and total goals of the whole ranking, when stdin holds only "
                         "its first rows (default: counted from stdin)")
    ap.add_argument("--ranked-ids", metavar="A,B,...",
                    help="ranked_goals' ids in order, looked up in the last walk --top N's saved "
                         "rows instead of reading stdin")
    ap.add_argument("--budget", help="context-budget.json path (default: the bound agent's)")
    ap.add_argument("--banner", action="store_true",
                    help="first print context-budget-banner.sh's CTX line (whatever the plan's outcome)")
    args = ap.parse_args(argv)
    if args.banner:
        print(banner_line(), flush=True)
    ranked, rc = read_ranked(args, stdin if stdin is not None else sys.stdin)
    if ranked is None:
        return rc
    try:
        zone, pct = read_zone(args.budget or budget_path())
    except (OSError, ValueError) as e:
        print(json.dumps({"error": "context-budget.json: %s (no fallback: fix the status line)" % e}))
        return 3
    result = plan([g for g in ranked if isinstance(g, dict)], zone, args.goals_since_alignment,
                  check_interval(), args.recurring)
    result["pct_to_autocompact"] = pct
    if zone is None:
        result["zone_unread"] = ZONE_UNREAD
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
