#!/usr/bin/env python3
"""episode-chain-step.py: the bookkeeping half of the episode-chain retry protocol.

The episode-chain protocol (core/config/episode-chain-protocol-digest.md,
aspirations-execute Phase 4-post) retries a deep-outcome failure with the
model's own reflection between attempts. The reflection is the model's work.
The rest was bookkeeping the model also did by hand: read the zone from
context-budget.json, look up the zone's episode cap, read the chain from
working memory, build the episode entry with its number and timestamp, write
the chain back, copy the episodes onto the goal, write a diary breadcrumb,
reset the goal to in-progress, and clear the chain when it is done.

Subcommands (each prints one JSON object on stdout, exit 0):

  decide --goal-id G
      Reads the zone DIRECTLY from <agent>/session/context-budget.json (never a
      working-memory mirror, guard-157) and the cap from aspirations.yaml
      episode_chaining.context_zone_override[zone]. A missing budget file, a
      missing zone or a zone the override does not cover is an error, never a
      default (the digest's "crashes loud by design"): action "error", no retry.
      Otherwise action "retry" (current_episode < max_episodes) or
      "max-reached"; on max-reached it also clears the chain from working
      memory. Also carries the context-budget banner line, which the digest
      asks the model to quote before the chain decision.

  record --goal-id G --source S --max-episodes N
      Stdin: {"approach", "outcome", "key_observations", "reflection"} (the
      model's own words). Appends the numbered, timestamped episode to the
      working-memory chain (starting a new chain when it belongs to another
      goal), writes the goal's episode_history, appends the approach_change
      diary breadcrumb, and sets the goal back to in-progress.

  clear --goal-id G
      Clears the chain when it belongs to G (the no-chaining path).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
CONFIG = SCRIPT_DIR.parent / "config" / "aspirations.yaml"
ENTRY_FIELDS = ("approach", "outcome", "key_observations", "reflection")


class StepError(Exception):
    pass


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def _call(run, script, *args, stdin=None):
    rc, out, err = run(script, *args, stdin=stdin)
    if rc != 0:
        raise StepError("%s exit %s: %s" % (script, rc, (err or out or "").strip()[:160]))
    return out or ""


def _budget_file():
    from _paths import AGENT_DIR
    if not AGENT_DIR:
        raise StepError("no agent bound: cannot locate context-budget.json")
    return Path(AGENT_DIR) / "session" / "context-budget.json"


def zone_cap(budget_file, config_file):
    """(zone, max_episodes). Raises StepError on any gap; never defaults."""
    try:
        zone = json.loads(Path(budget_file).read_text(encoding="utf-8")).get("zone")
    except (OSError, ValueError) as e:
        raise StepError("context-budget.json unreadable (%s): the status line never "
                        "wrote it; no zone, so no retry" % e)
    if not zone:
        raise StepError("context-budget.json has no zone field")
    import yaml
    cfg = yaml.safe_load(Path(config_file).read_text(encoding="utf-8")) or {}
    overrides = ((cfg.get("episode_chaining") or {}).get("context_zone_override") or {})
    if zone not in overrides:
        raise StepError("episode_chaining.context_zone_override has no '%s' entry "
                        "(config drift; no fallback by design)" % zone)
    return zone, int(overrides[zone])


# The slot is read with `wm-read.sh episode_chain --json` and written with
# `wm-set.sh episode_chain` (the chain JSON on stdin, or null to clear).
def read_chain(run):
    out = _call(run, "wm-read.sh", "episode_chain", "--json").strip()
    if not out or out == "null":
        return None
    try:
        chain = json.loads(out)
    except ValueError:
        raise StepError("wm-read.sh episode_chain: not JSON (%d bytes)" % len(out))
    return chain if isinstance(chain, dict) else None


def _clear(run):
    _call(run, "wm-set.sh", "episode_chain", stdin="null")


def decide(goal_id, run, budget_file, config_file):
    banner = ""
    try:
        rc, out, _ = run("context-budget-banner.sh")
        banner = (out or "").strip() if rc == 0 else ""
    except Exception:  # noqa: BLE001 - the banner is informational
        pass
    zone, max_episodes = zone_cap(budget_file, config_file)
    chain = read_chain(run)
    current = int(chain.get("current_episode", 0)) if chain and chain.get("goal_id") == goal_id else 0
    result = {"zone": zone, "max_episodes": max_episodes, "current_episode": current,
              "banner": banner}
    if current < max_episodes:
        result.update(action="retry", next_episode=current + 1)
    else:
        if chain is not None:
            _clear(run)
        result.update(action="max-reached", cleared=chain is not None)
    return result


def record(goal_id, source, max_episodes, entry_in, run, now=None):
    missing = [f for f in ("approach", "reflection") if not entry_in.get(f)]
    if missing:
        raise StepError("episode entry is missing %s" % ", ".join(missing))
    chain = read_chain(run)
    if not chain or chain.get("goal_id") != goal_id:
        chain = {"goal_id": goal_id, "max_episodes": max_episodes,
                 "current_episode": 0, "episodes": []}
    n = int(chain.get("current_episode", 0)) + 1
    entry = {"episode": n}
    for f in ENTRY_FIELDS:
        entry[f] = entry_in.get(f)
    entry["outcome"] = entry["outcome"] or "failed"
    entry["key_observations"] = list(entry["key_observations"] or [])
    entry["timestamp"] = (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S")
    chain.setdefault("episodes", []).append(entry)
    chain["current_episode"] = n
    chain["max_episodes"] = max_episodes
    _call(run, "wm-set.sh", "episode_chain", stdin=json.dumps(chain))
    _call(run, "aspirations-update-goal.sh", "--source", source, goal_id,
          "episode_history", json.dumps(chain["episodes"]))
    summary = str(entry["reflection"]).strip().splitlines()[0][:200]
    _call(run, "execution-diary.sh", "append", stdin=json.dumps({
        "entry_type": "approach_change", "goal_id": goal_id,
        "content": "Episode %d/%d: %s" % (n, max_episodes, summary)}))
    _call(run, "aspirations-update-goal.sh", "--source", source, goal_id, "status", "in-progress")
    return {"action": "recorded", "episode": n, "max_episodes": max_episodes,
            "line": "▸ EPISODE CHAIN: Attempt %d/%d — retrying with reflection context"
                    % (n + 1, max_episodes)}


def clear(goal_id, run):
    chain = read_chain(run)
    if chain and chain.get("goal_id") == goal_id:
        _clear(run)
        return {"action": "cleared"}
    return {"action": "unchanged"}


def main(argv=None, run=_run, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--goal-id", required=True)
    d.add_argument("--budget-file", default=None, help="default: <agent>/session/context-budget.json")
    d.add_argument("--config", default=str(CONFIG))
    r = sub.add_parser("record")
    r.add_argument("--goal-id", required=True)
    r.add_argument("--source", required=True, choices=["world", "agent"])
    r.add_argument("--max-episodes", required=True, type=int)
    c = sub.add_parser("clear")
    c.add_argument("--goal-id", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "decide":
            res = decide(args.goal_id, run, args.budget_file or _budget_file(), args.config)
        elif args.cmd == "record":
            text = stdin if stdin is not None else sys.stdin.read()
            try:
                entry = json.loads(text)
            except ValueError as e:
                raise StepError("episode entry on stdin is not JSON (%s)" % e)
            if not isinstance(entry, dict):
                raise StepError("episode entry on stdin is not a JSON object")
            res = record(args.goal_id, args.source, args.max_episodes, entry, run)
        else:
            res = clear(args.goal_id, run)
    except StepError as e:
        res = {"action": "error", "error": str(e)}
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
