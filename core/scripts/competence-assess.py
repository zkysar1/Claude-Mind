"""Compute and write developmental competence score from concrete evidence.

Producer for the `developmental-stage.current_assessment.average_competence`
metric consumed by curriculum gate-type `metric_threshold` (see
`core/scripts/curriculum.py`). Without a producer, the metric stays at
its initial value (0.0) and metric-threshold gates can never pass —
curriculum-gate-asymmetry, 2026-05-21 (pipeline:
`2026-05-20_curriculum-gate-asymmetry`, outcome CORRECTED).

Formula: the gate metric is completion_breadth ALONE, capped at 1.0
(changed 2026-08-26, g-115-5153 — it was an equal-weighted mean of the four
components below until then; a stored value from before that date is NOT
comparable to one after it, guard-1881).

  completion_breadth  = completed_goals_where(completed_by == agent) / N4

  competence = completion_breadth    in [0.0, 1.0]

Three further components are still COMPUTED and REPORTED under `components`
for diagnostics, and are EXCLUDED from the metric:

  knowledge_density   = nodes_with_files / N1     # tree growth
  pipeline_activity   = (resolved + 0.5*active) / N2   # judgment applied
  encoded_lessons     = (rb_active + 0.5*guardrails_active) / N3   # lessons captured

Why they are excluded: each is WORLD-scoped by construction — the tree,
pipeline, reasoning bank and guardrails have no per-agent partition — so
they are identical for every agent sharing a world and cannot discriminate
between them. Measured 2026-08-26: five agents, four different assessment
timestamps, all reading average_competence exactly 1.0 with every component
saturated 22x-564x past its target. A per-agent graduation gate keyed to a
world-level measurement certified nothing. `completed_by` is the only
per-agent attribution the stores carry (reasoning-bank and guardrails have
no attribution field at all), so completion is the only component that can
carry the gate. The emitted `component_scope` map names each component
world or agent so a consumer never has to re-derive this.

N4 (N_COMPLETION_AGENT) counts BOTH the live aspirations store and
aspirations-archive.jsonl — the archive holds the large majority of
completed goals, and reading only the live store made the score sawtooth
downward on every archival run. It is calibrated against the live
cumulative per-agent spread so the fleet straddles both live gate
thresholds (0.25 and 0.55) with no agent pinned at the cap.

Domain-agnostic: reads framework state (tree, pipeline, reasoning-bank,
guardrails, completed goals) only — no domain strings.

Implementation lives in `core/scripts/_competence.py` (SSOT, g-115-2026)
so both curriculum evaluate paths (CLI `cmd_evaluate` + daemon
`/v1/curriculum/evaluate`) refresh the metric in-process before gate
evaluation. This file is the CLI entry point for manual/diagnostic runs.

The assessment output also carries what the stage readers used to read the
agent's YAML whole for (item 356): `previous: {stage, highest}` read before the
write, `stage_changed`, `highest_changed`, and `stage_definition`, the new
stage's row from core/config/developmental-stage.yaml.

Usage:
    py -3 core/scripts/competence-assess.py            # compute + write + print JSON
    py -3 core/scripts/competence-assess.py --dry-run  # compute + print, no write
    py -3 core/scripts/competence-assess.py --read     # stored stage summary, no assessment, no write
    py -3 core/scripts/competence-assess.py --schema-op ACCOMMODATION --finding "<text>"
        # append one dated entry to schema_operations.log, nothing else

--read prints {stage, highest_capability, lowest_capability, tree_maturity,
exploration_epsilon, assessed_at, stage_definition} and never schema_operations
(the log is most of the file). Exit 1 when the agent's file is missing or
unreadable.

--schema-op appends {date, operation, finding}; an ACCOMMODATION also sets
schema_operations.equilibration_state to "disequilibrium". It rewrites the file
the same read-merge-replace way write_developmental_stage does, and like that
writer it takes no lock: a refresh landing in the same instant can drop the
entry. The window is the length of one YAML round trip.
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import WORLD_DIR, AGENT_DIR, AGENT_NAME, CONFIG_DIR
from _competence import assess, write_developmental_stage

STAGE_FILE = "developmental-stage.yaml"
SCHEMA_OPS = ("ACCOMMODATION", "ASSIMILATION")


def _load_yaml(path: Path):
    """Parsed mapping, or None when the file is absent, unparseable or not a mapping."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return doc if isinstance(doc, dict) else None


def stage_definition(config_path: Path, stage):
    doc = _load_yaml(config_path) or {}
    row = (doc.get("stages") or {}).get(stage)
    return row if isinstance(row, dict) else None


def read_summary(agent_dir: Path, config_path: Path):
    doc = _load_yaml(agent_dir / STAGE_FILE)
    if doc is None:
        return None
    ca = doc.get("current_assessment") or {}
    stage = doc.get("overall_stage")
    return {
        "stage": stage,
        "highest_capability": ca.get("highest_capability"),
        "lowest_capability": ca.get("lowest_capability"),
        "tree_maturity": ca.get("tree_maturity"),
        "exploration_epsilon": (doc.get("exploration") or {}).get("epsilon"),
        "assessed_at": ca.get("assessed_at"),
        "stage_definition": stage_definition(config_path, stage),
    }


def assess_and_report(world_dir, agent_dir, config_path, dry_run=False):
    old = _load_yaml(agent_dir / STAGE_FILE) or {}
    previous = {
        "stage": old.get("overall_stage"),
        "highest": (old.get("current_assessment") or {}).get("highest_capability"),
    }
    result = assess(world_dir, agent_dir)
    if not dry_run:
        path = write_developmental_stage(agent_dir, result)
        result["written_to"] = str(path)
    sa = result["stage_assessment"]
    result["previous"] = previous
    result["stage_changed"] = sa["stage"] != previous["stage"]
    result["highest_changed"] = sa["highest_capability"] != previous["highest"]
    result["stage_definition"] = stage_definition(config_path, sa["stage"])
    return result


def append_schema_op(agent_dir: Path, operation: str, finding: str) -> dict:
    stage_path = agent_dir / STAGE_FILE
    if stage_path.exists():
        doc = _load_yaml(stage_path)
        if doc is None:
            raise ValueError(f"{stage_path} is unreadable; nothing written")
    else:
        doc = {}
    ops = doc.setdefault("schema_operations", {})
    if not isinstance(ops, dict) or not isinstance(ops.setdefault("log", []), list):
        raise ValueError("schema_operations is not a {log: [...]} mapping; nothing written")
    entry = {"date": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
             "operation": operation, "finding": finding}
    ops["log"].append(entry)
    if operation == "ACCOMMODATION":
        ops["equilibration_state"] = "disequilibrium"
    tmp = stage_path.with_name(f"{STAGE_FILE}.{os.getpid()}.tmp")
    stage_path.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    os.replace(str(tmp), str(stage_path))
    return {"appended": entry, "equilibration_state": ops.get("equilibration_state"),
            "log_entries": len(ops["log"]), "written_to": str(stage_path)}


def run(argv, world_dir, agent_dir, config_path, agent_name=None):
    """(exit code, payload). Paths are explicit so tests can pass temp dirs."""
    ap = argparse.ArgumentParser(prog="competence-assess.py")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--read", action="store_true")
    mode.add_argument("--schema-op", choices=SCHEMA_OPS)
    ap.add_argument("--finding")
    args = ap.parse_args(argv)
    if args.finding is not None and not args.schema_op:
        ap.error("--finding goes with --schema-op")
    if args.schema_op and not (args.finding or "").strip():
        ap.error("--schema-op needs a non-empty --finding")
    if agent_dir is None or (world_dir is None and not (args.read or args.schema_op)):
        return 2, {"error": "WORLD_DIR or AGENT_DIR unresolved (MIND_AGENT unset?)"}
    agent_dir = Path(agent_dir)
    if args.read:
        summary = read_summary(agent_dir, config_path)
        if summary is None:
            return 1, {"error": f"{agent_dir / STAGE_FILE} is missing or unreadable"}
        return 0, summary
    if args.schema_op:
        try:
            return 0, append_schema_op(agent_dir, args.schema_op, args.finding.strip())
        except ValueError as exc:
            return 1, {"error": str(exc)}
    result = assess_and_report(Path(world_dir), agent_dir, config_path, args.dry_run)
    result["agent"] = agent_name
    return 0, result


def main():
    rc, payload = run(sys.argv[1:], WORLD_DIR, AGENT_DIR, CONFIG_DIR / STAGE_FILE, AGENT_NAME)
    print(json.dumps(payload, indent=2), file=sys.stdout if rc == 0 else sys.stderr)
    sys.exit(rc)


if __name__ == "__main__":
    main()
