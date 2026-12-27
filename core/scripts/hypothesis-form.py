#!/usr/bin/env python3
"""hypothesis-form: form one hypothesis in one call -- check it, compute its windows, land its writes.

The sq-009 spark handler (core/config/spark-handlers/sq-009.md) and decompose's Companion
Hypothesis Generation had the model build the pipeline record and the goal by hand, take the
goal's resolution windows from a YAML comment, and make up to six store writes in a fixed
order, each with its own failure. The refusal those steps kept producing was pipeline-add's
"Missing required fields" (rb-8127 and three more sessions; the header of
tests/test_skill_pipeline_add_required_fields.py), and the move's formation-quality gate
raises one gap per attempt. This script names every gap before the first write, computes the
windows, and runs the writes through the existing wrappers. A re-run with the same id reads
back what landed and skips it.

What stays with the model: whether a prediction exists, the claim, the confidence (under the
calibration cap), the pre-mortem, the horizon, the experience .md and its anchors, and any goal
text or window it wants to set instead of the defaults.

Usage
  hypothesis-form.sh --asp <asp-id> --source world|agent --from-goal <goal-id>
                     --origin <origin_signal> [--blocked-by g-1,g-2] [--no-spark-log]
                     [--dry-run] < formation.json

formation.json -- the judgement. The script adds id, stage and formed_date:
  slug | id     id = <today>_<slug>; give `id` (printed by the first run) to resume a run
  title, claim, position, confidence, horizon (session|short|long), type, category
  resolution_criteria | resolution_method | rationale    short and long: >=10 chars
  measurement_channel                                     short: >=5 chars
  any other pipeline field (tests_node, context_consulted, ...) goes on the record as given
  decisive_check  one such field: the cheap check of the claim's decisive risk (g-378-18246).
                  Without it, an intervention-to-metric claim priced above 0.5 gets an
                  `advice` line in the report (advisory, nothing refused; guard-900)
  goal        optional goal fields: title, description, verification, priority (default
              MEDIUM), and resolves_no_earlier_than / resolves_by to replace the defaults
  experience  optional {tree_nodes_related: [...], verbatim_anchors: [{key, content}, ...]};
              write <agent dir>/experience/exp-<id>.md first (--dry-run prints the path)

Steps, in order, each through its wrapper:
  pipeline-add      the record, stage discovered
  goal-add          aspirations-add-goal.sh: participants [agent], skill /review-hypotheses
                    --hypothesis <id>, hypothesis_id, horizon, the windows, origin_signal
  move-active       pipeline-move.sh <id> active (/review-hypotheses reads active only)
  experience        experience-add.sh, then pipeline-update-field.sh <id> experience_ref.
                    rc 3 from the add is a worker Body (g-306-418, g-115-6155): the payload and
                    the ref command go into --from-goal's outcome_note through
                    goal-field-append.sh (marker reducer-deferred-<id>), and experience_ref
                    stays unset until the reducer runs the add (g-115-5646).
  spark-log         evolution-log-append.sh, event spark (left out by --no-spark-log)

Default windows for the goal (the pipeline record carries none; pipeline-add defaults its own):
  resolves_no_earlier_than  formed_date 00:00 + horizons.<h>.re_probe_window_hours from
                            meta/cognitive-horizons.yaml, the single source; 0 -> null
  resolves_by               formed_date 00:00 + hypothesis_resolves_by_days.<h> days from
                            core/config/aspirations.yaml (meta overrides apply);
                            session -> the session_end sentinel
  Midnight of formed_date is the anchor precheck-eval's re-probe gate uses.

Exit codes
  0  every step landed, on this run or an earlier one
  2  refused before any write; every gap is named
  3  a write failed: the report names the steps that landed and the one that failed.
     Re-run with the same input and the printed id to resume.
  4  a read-back could not tell whether a step had landed; nothing more was written
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

from _runtime_bash import bash_cmd  # noqa: E402
from sq009_formation_gates import shape_gate  # noqa: E402

HORIZONS = ("session", "short", "long")  # micro stays in working memory, never a goal
SESSION_END = "session_end"  # resolves_by sentinel read by review-hypotheses resolve.md
SCRIPT_OWNED = ("stage", "formed_date")
GOAL_OWNED = ("participants", "skill", "hypothesis_id", "horizon", "origin_signal", "blocked_by")
RESOLUTION_FIELDS = ("resolution_criteria", "resolution_method", "rationale")
CHANNEL_FIELDS = ("measurement_channel", "verification_channel", "resolution_source")
SLUG_RE = re.compile(r"^[a-z0-9-]+$")
NOT_FOUND = re.compile(r'"error"\s*:\s*"not_found"')
# The block a reducer reads in a worker's outcome_note (; the heading is unchanged).
DEFERRED_HEADING = ("REDUCER-DEFERRED experience-add payload (pipe the JSON below\n"
                    "verbatim to core/scripts/experience-add.sh, then run the\n"
                    "pipeline-update-field command that follows it):")

RC_OK, RC_REFUSED, RC_PARTIAL, RC_UNREADABLE = 0, 2, 3, 4


class Unreadable(Exception):
    """A read-back neither found the record nor said it was absent."""


def run_wrapper(script, args, stdin=None):
    """(rc, stdout, stderr) of core/scripts/<script> run with bash from PROJECT_ROOT."""
    res = subprocess.run(bash_cmd(HERE / script, *args), cwd=str(PROJECT_ROOT),
                         input=(stdin or "").encode("utf-8"), capture_output=True)
    return (res.returncode, res.stdout.decode("utf-8", "replace"),
            res.stderr.decode("utf-8", "replace"))


def _load_pipeline():
    import pipeline  # the CLI module: REQUIRED_FIELDS and both validators live there
    return pipeline


def load_windows(meta_dir=None, config_get=None):
    """{horizon: (resolves_no_earlier_than hours or None, resolves_by days or SESSION_END)}.

    Raises ValueError naming what is missing: there is no hard-coded fallback (guard-424).
    """
    if meta_dir is None:
        from _paths import META_DIR as meta_dir
    if meta_dir is None:
        raise ValueError("META_DIR unresolved: cannot read meta/cognitive-horizons.yaml")
    path = Path(meta_dir) / "cognitive-horizons.yaml"
    if not path.is_file():
        raise ValueError(f"cognitive-horizons.yaml not found at {path}")
    from _yaml_load import safe_load
    with open(path, encoding="utf-8") as f:
        horizons = (safe_load(f) or {}).get("horizons") or {}
    if config_get is None:
        spec = importlib.util.spec_from_file_location("config_get", HERE / "config-get.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        config_get = mod.get
    keys = [f"hypothesis_resolves_by_days.{h}" for h in ("short", "long")]
    days = config_get("aspirations.yaml", keys)
    out, gaps = {}, []
    for h in HORIZONS:
        hours = (horizons.get(h) or {}).get("re_probe_window_hours")
        if not isinstance(hours, (int, float)) or isinstance(hours, bool):
            gaps.append(f"cognitive-horizons.yaml horizons.{h}.re_probe_window_hours")
            continue
        if h == "session":
            out[h] = (hours or None, SESSION_END)
            continue
        d = days["values"].get(f"hypothesis_resolves_by_days.{h}")
        if not isinstance(d, (int, float)) or isinstance(d, bool):
            gaps.append(f"aspirations.yaml hypothesis_resolves_by_days.{h}")
            continue
        out[h] = (hours or None, d)
    if gaps:
        raise ValueError("cannot compute windows, missing: " + ", ".join(gaps))
    return out


def _stamp(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def default_windows(formed_date, horizon, windows):
    """(resolves_no_earlier_than, resolves_by) for a goal formed on formed_date."""
    hours, by = windows[horizon]
    start = datetime.combine(formed_date, datetime.min.time())
    rne = _stamp(start + timedelta(hours=hours)) if hours else None
    rby = by if by == SESSION_END else _stamp(start + timedelta(days=by))
    return rne, rby


def _parse_when(value):
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _text(value, n):
    return isinstance(value, str) and len(value.strip()) >= n


def build(formation, args, today, windows, agent_dir, pipeline=None):
    """(plan, errors). plan holds the record, the goal, the experience and the spark entry."""
    errors = []
    if not isinstance(formation, dict):
        return None, ["formation must be a JSON object"]
    pipeline = pipeline or _load_pipeline()
    f = dict(formation)
    goal_extra = f.pop("goal", None) or {}
    exp_in = f.pop("experience", None)
    slug = f.pop("slug", None)
    hid = f.pop("id", None)

    for key in SCRIPT_OWNED:
        if key in f:
            errors.append(f"{key}: script-owned, leave it out (the script sets it)")
    formed = today
    if hid is not None:
        if not isinstance(hid, str) or not pipeline.ID_RE.match(hid):
            errors.append(f"id: {hid!r} is not YYYY-MM-DD_slug (lowercase a-z0-9-)")
            hid = None
        else:
            try:
                formed = date.fromisoformat(hid[:10])
            except ValueError:
                errors.append(f"id: {hid[:10]!r} is not a real date")
                hid = None
    elif not isinstance(slug, str) or not SLUG_RE.match(slug):
        errors.append("slug: give a slug (lowercase a-z0-9-), or the id of the run to resume")
    else:
        hid = f"{today.isoformat()}_{slug}"

    rec = dict(f, id=hid or "", stage="discovered", formed_date=formed.isoformat())
    missing = sorted(pipeline.REQUIRED_FIELDS - set(rec))
    for key in missing:
        errors.append(f"{key}: required by pipeline-add (REQUIRED_FIELDS, core/scripts/pipeline.py)")
    horizon = rec.get("horizon")
    if "horizon" in rec and horizon not in HORIZONS:
        errors.append(f"horizon: {horizon!r} is not one of {', '.join(HORIZONS)}"
                      " (micro stays in working memory)")
    if "type" in rec and rec["type"] not in pipeline.VALID_TYPES:
        errors.append(f"type: {rec['type']!r} is not one of {', '.join(sorted(pipeline.VALID_TYPES))}")
    conf = rec.get("confidence")
    if "confidence" in rec and (isinstance(conf, bool) or not isinstance(conf, (int, float))
                                or not 0 <= conf <= 1):
        errors.append(f"confidence: {conf!r} must be a number from 0 to 1")
    if "position" in rec and not isinstance(rec["position"], str):
        errors.append("position: must be a string (YES/NO or a multi-word claim)")
    # The active-stage contract (validate_formation_quality), checked here so every gap is
    # named at once; the validators themselves run below as the final word.
    if not _text(rec.get("claim"), 20):
        errors.append("claim: required at stage active, >=20 chars")
    if horizon in ("short", "long") and not any(_text(rec.get(k), 10) for k in RESOLUTION_FIELDS):
        errors.append("resolution_criteria|resolution_method|rationale: one is required for a "
                      f"{horizon} horizon at stage active, >=10 chars saying how it is decided")
    if horizon == "short" and not any(_text(rec.get(k), 5) for k in CHANNEL_FIELDS):
        errors.append("measurement_channel: required for a short horizon at stage active, "
                      ">=5 chars naming what settles it")

    if not isinstance(goal_extra, dict):
        errors.append("goal: must be an object of goal fields")
        goal_extra = {}
    for key in GOAL_OWNED:
        if key in goal_extra:
            errors.append(f"goal.{key}: script-owned, leave it out")
    rne = rby = None
    if horizon in HORIZONS:
        rne, rby = default_windows(formed, horizon, windows)
    rne = goal_extra.get("resolves_no_earlier_than", rne)
    rby = goal_extra.get("resolves_by", rby)
    if rne is not None and _parse_when(rne) is None:
        errors.append(f"goal.resolves_no_earlier_than: {rne!r} is not an ISO date or datetime")
    if rby is not None and rby != SESSION_END and _parse_when(rby) is None:
        errors.append(f"goal.resolves_by: {rby!r} is not an ISO date, datetime or session_end")
    elif (rne is not None and rby not in (None, SESSION_END) and _parse_when(rne)
          and _parse_when(rby) and _parse_when(rne) > _parse_when(rby)):
        errors.append(f"goal: resolves_no_earlier_than {rne} is after resolves_by {rby}")

    exp = None
    if exp_in is not None:
        if not isinstance(exp_in, dict):
            errors.append("experience: must be an object")
        else:
            anchors = exp_in.get("verbatim_anchors")
            if not isinstance(anchors, list) or not anchors or not all(
                    isinstance(a, dict) and _text(a.get("key"), 1) and _text(a.get("content"), 1)
                    for a in anchors):
                # A list of bare excerpts is refused validation_failed and the record is simply
                # absent: twice in two days (, ; guard-1870).
                errors.append("experience.verbatim_anchors: a non-empty list of {key, content} "
                              "objects, not bare strings (experience-add refuses those)")
            nodes = exp_in.get("tree_nodes_related", [])
            if not isinstance(nodes, list):
                errors.append("experience.tree_nodes_related: must be a list")
            if agent_dir is None:
                errors.append("experience: no agent is bound (MIND_AGENT), so the .md has no home")
            elif hid:
                md = Path(agent_dir) / "experience" / f"exp-{hid}.md"
                if not md.is_file() and not args.dry_run:  # a dry run is how a caller learns the path
                    errors.append(f"experience: write {md} first (the formation context the "
                                  "record points at)")
                try:
                    content_path = md.relative_to(PROJECT_ROOT).as_posix()
                except ValueError:
                    content_path = str(md)
                exp = {
                    "id": f"exp-{hid}", "type": "hypothesis_formation",
                    "category": rec.get("category"),
                    "summary": f"Hypothesis: {rec.get('claim')} (confidence: {conf})",
                    "goal_id": args.from_goal, "hypothesis_id": hid,
                    "tree_nodes_related": nodes, "verbatim_anchors": anchors,
                    "content_path": content_path,
                }

    if not errors:
        # The validators the writes will meet, on the record as the move will see it.
        trial = pipeline.normalize_record(dict(rec))
        trial["stage"] = "active"
        for check in (pipeline.validate_record, pipeline.validate_formation_quality):
            try:
                check(trial)
            except ValueError as exc:
                errors.append(f"{check.__name__}: {exc}")
    if errors:
        return None, errors

    goal = {
        "title": f"Resolve hypothesis: {rec['title']}",
        "description": (f"Resolve the pipeline hypothesis {hid} (confidence {conf}, {horizon} "
                        f"horizon), formed from {args.from_goal}. The claim, the resolution "
                        "criteria and the measurement channel are in the pipeline record."),
        "priority": "MEDIUM", "category": rec["category"],
    }
    goal.update({k: v for k, v in goal_extra.items()
                 if k not in ("resolves_no_earlier_than", "resolves_by")})
    goal.update({
        "participants": ["agent"], "skill": f"/review-hypotheses --hypothesis {hid}",
        "hypothesis_id": hid, "horizon": horizon,
        "resolves_no_earlier_than": rne, "resolves_by": rby,
        "origin_signal": args.origin,
    })
    # An agent-queue filing must name its executor: with no intended_agent the daemon's
    # capability router stamps a different agent by content, and the agent-queue routing
    # gate refuses that row (agent_queue_routing_blocked), so the pipeline record lands
    # and the resolve goal does not — exit 3 partial (measured on , two categories
    # on 2026-12-21; same fix as cargo-cult-detector's add, which cites ).
    # A caller-set value passes through goal_extra untouched (the router skips it).
    if args.source == "agent" and "intended_agent" not in goal:
        goal["intended_agent"] = os.environ.get("MIND_AGENT", "").strip() or "either"
    if args.blocked_by:
        goal["blocked_by"] = args.blocked_by
    claim_line = " ".join(rec["claim"].split())[:200]
    spark = None if args.no_spark_log else {
        "date": today.isoformat(), "event": "spark",
        "details": f"hypothesis spark: formed {hid} from {args.from_goal}: {claim_line}",
    }
    plan = {"id": hid, "record": rec, "goal": goal, "experience": exp, "spark": spark}
    # The claim-shape lane (): advice only, never a refusal.
    verdict = shape_gate(rec["claim"], rec["title"], rec.get("decisive_check"))
    if verdict["advice"] and conf > verdict["shape_cap"]:
        plan["advice"] = [f"confidence {conf}: {verdict['advice']}"]
    return plan, []


def _read(runner, script, args):
    """The record a read wrapper returns, None when it answers not_found, else Unreadable."""
    rc, out, err = runner(script, args, None)
    if rc == 0:
        try:
            return json.loads(out)
        except ValueError:
            raise Unreadable(f"{script} {' '.join(args)}: rc 0 but not JSON")
    if NOT_FOUND.search(err) or NOT_FOUND.search(out):
        return None
    raise Unreadable(f"{script} {' '.join(args)}: rc {rc}: {err.strip()[:300]}")


def _spark_landed(meta_dir, hid):
    """True when meta/evolution-log.jsonl already holds this hypothesis's spark line."""
    path = Path(meta_dir) / "evolution-log.jsonl" if meta_dir else None
    if path is None or not path.is_file():
        return False
    needle = f"formed {hid} from "
    with open(path, encoding="utf-8") as f:
        for line in f:
            if needle in line and '"spark"' in line:
                return True
    return False


def execute(plan, args, runner=run_wrapper, meta_dir=None):
    """Land the plan's writes in order. Returns (rc, report)."""
    hid = plan["id"]
    steps = []
    report = {"id": hid, "steps": steps}

    def did(step, status, rc=None, detail=None):
        row = {"step": step, "status": status}
        if rc is not None:
            row["rc"] = rc
        if detail:
            row["detail"] = detail
        steps.append(row)

    def fail(step, rc, err):
        did(step, "failed", rc, err.strip()[:600])
        report["result"] = "partial"
        report["resume"] = f'add "id": "{hid}" to the formation and run again'
        return RC_PARTIAL, report

    try:
        existing = _read(runner, "pipeline-read.sh", ["--id", hid])
        goal_row = exp_row = None
        spark_done = False
        if existing is not None:
            rec = plan["record"]
            if (existing.get("title"), existing.get("claim")) != (rec["title"], rec["claim"]):
                report["result"] = "refused"
                report["errors"] = [f"id: {hid} already holds a different hypothesis "
                                    f"(title {existing.get('title')!r}): resume with the same "
                                    "title and claim, or pick another slug"]
                return RC_REFUSED, report
            asp = _read(runner, "aspirations-read.sh", ["--source", args.source, "--id", args.asp])
            if not isinstance(asp, dict) or not isinstance(asp.get("goals"), list):
                raise Unreadable(f"aspirations-read.sh --id {args.asp}: no goals list")
            goal_row = next((g for g in asp["goals"] if g.get("hypothesis_id") == hid), None)
            if plan["experience"] and existing.get("experience_ref") != plan["experience"]["id"]:
                exp_row = _read(runner, "experience-read.sh", ["--id", plan["experience"]["id"]])
            if plan["spark"]:
                spark_done = _spark_landed(meta_dir, hid)
    except Unreadable as exc:
        report["result"] = "unreadable"
        report["errors"] = [str(exc)]
        return RC_UNREADABLE, report

    if existing is not None:
        did("pipeline-add", "already")
    else:
        rc, out, err = runner("pipeline-add.sh", [], json.dumps(plan["record"], ensure_ascii=False))
        if rc != 0:
            return fail("pipeline-add", rc, err)
        did("pipeline-add", "landed", rc)

    if goal_row is not None:
        report["goal_id"] = goal_row.get("id")
        did("goal-add", "already")
    else:
        rc, out, err = runner("aspirations-add-goal.sh", ["--source", args.source, args.asp],
                              json.dumps(plan["goal"], ensure_ascii=False))
        if rc != 0:
            return fail("goal-add", rc, err)
        try:
            report["goal_id"] = json.loads(out).get("id")
        except (ValueError, AttributeError):
            pass
        did("goal-add", "landed", rc)

    if existing is not None and existing.get("stage") != "discovered":
        did("move-active", "already")
    else:
        rc, out, err = runner("pipeline-move.sh", [hid, "active"], None)
        if rc != 0:
            return fail("move-active", rc, err)
        did("move-active", "landed", rc)

    exp = plan["experience"]
    if exp is None:
        did("experience", "skipped")
    elif existing is not None and existing.get("experience_ref") == exp["id"]:
        did("experience", "already")
    else:
        ref_cmd = f'bash core/scripts/pipeline-update-field.sh {hid} experience_ref "{exp["id"]}"'
        payload = json.dumps(exp, ensure_ascii=False)
        rc = 0
        if exp_row is None:
            rc, out, err = runner("experience-add.sh", [], payload)
        if rc == 3:
            # A worker Body may add only an experience scoped to a goal it holds ().
            # The payload rides in the goal record because that is the one channel carrying
            # the instruction and its payload together in both topologies ().
            # Never stage it in agents/<agent>/temp/: that tree is fleet-synced
            # (guard-3422) but asynchronously, so a reducer can read the instruction before
            # the file arrives (the 08-11 run of  lost its formation; 08-13 survived
            # by luck), and a same-box forked Body's tree is never synced at all.
            note = f"{DEFERRED_HEADING}\n{payload}\n{ref_cmd}"
            rc, out, err = runner("goal-field-append.sh",
                                  ["--source", args.source, args.from_goal, "outcome_note",
                                   f"reducer-deferred-{hid}", "--value-stdin"], note)
            if rc != 0:
                return fail("experience", rc, err)
            did("experience", "deferred-to-reducer", rc,
                f"payload in {args.from_goal} outcome_note; experience_ref left for the reducer")
        elif rc != 0:
            return fail("experience", rc, err)
        else:
            rc, out, err = runner("pipeline-update-field.sh",
                                  [hid, "experience_ref", exp["id"]], None)
            if rc != 0:
                return fail("experience-ref", rc, err)
            did("experience", "landed", rc)

    if plan["spark"] is None:
        did("spark-log", "skipped")
    elif spark_done:
        did("spark-log", "already")
    else:
        rc, out, err = runner("evolution-log-append.sh", [],
                              json.dumps(plan["spark"], ensure_ascii=False))
        if rc != 0:
            return fail("spark-log", rc, err)
        did("spark-log", "landed", rc)

    report["result"] = "ok"
    return RC_OK, report


def parse_args(argv):
    p = argparse.ArgumentParser(prog="hypothesis-form.sh", description=(
        "Form one hypothesis: check the formation on stdin, compute the goal's windows, and "
        "land pipeline-add, the goal, the move to active, the experience record and the "
        "spark log line in order. Exit 0 landed, 2 refused (nothing written), 3 a write "
        "failed (re-run with the printed id), 4 a read-back was unreadable."))
    p.add_argument("--asp", required=True, help="aspiration the hypothesis goal joins")
    p.add_argument("--source", required=True, choices=("world", "agent"))
    p.add_argument("--from-goal", required=True, help="goal the hypothesis was formed from")
    p.add_argument("--origin", required=True,
                   help='origin_signal, e.g. "idea:sq-009-<slug>" or "decomposition:<parent>"')
    p.add_argument("--blocked-by", default="",
                   help="comma-separated goal ids the hypothesis goal waits on (decompose)")
    p.add_argument("--no-spark-log", action="store_true",
                   help="leave out the evolution-log spark line (decompose files none)")
    p.add_argument("--dry-run", action="store_true",
                   help="check and print the plan; read and write nothing")
    args = p.parse_args(argv)
    args.blocked_by = [g.strip() for g in args.blocked_by.split(",") if g.strip()]
    return args


def main(argv=None, stdin=None, runner=run_wrapper, today=None, windows=None,
         agent_dir="unset", meta_dir="unset", pipeline=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    raw = sys.stdin.read() if stdin is None else stdin
    if meta_dir == "unset" or agent_dir == "unset":
        import _paths
        meta_dir = _paths.META_DIR if meta_dir == "unset" else meta_dir
        agent_dir = _paths.AGENT_DIR if agent_dir == "unset" else agent_dir
    try:
        formation = json.loads(raw)
    except ValueError as exc:
        print(json.dumps({"result": "refused", "errors": [f"stdin is not JSON: {exc}"]}))
        return RC_REFUSED
    try:
        windows = windows if windows is not None else load_windows(meta_dir)
    except ValueError as exc:
        print(json.dumps({"result": "refused", "errors": [str(exc)]}))
        return RC_REFUSED
    today = today or datetime.now(timezone.utc).date()
    plan, errors = build(formation, args, today, windows, agent_dir, pipeline)
    if errors:
        print(json.dumps({"result": "refused", "errors": errors}, indent=2, ensure_ascii=False))
        return RC_REFUSED
    if args.dry_run:
        plan["result"] = "dry-run"
        note = (plan["experience"] or {}).get("content_path")
        if note and not (PROJECT_ROOT / note).is_file():
            plan["write_first"] = note
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return RC_OK
    rc, report = execute(plan, args, runner, meta_dir)
    if plan.get("advice"):
        report["advice"] = plan["advice"]
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
