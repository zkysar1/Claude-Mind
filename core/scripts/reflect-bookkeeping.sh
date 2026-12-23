#!/usr/bin/env bash
# Reflect bookkeeping — Tier 1a hot-path extraction.
# Subcommands: encoding-score|dual-classification|convention-routing|
#              entity-normalize|context-gap|utilization-delta|
#              experience-usefulness|batch-micro|micro-settle|micro-void|surprise|
#              surprise-recalibrate|run-all
#   experience-usefulness [--retrieved] reads a JSON list of {id, owner, useful} on stdin;
#   --retrieved (replay Step 4) also bumps retrieval_count and flushes at once.
#   surprise-recalibrate --surprise S --outcome O reads a JSON list of tree node keys.
#   batch-micro [--apply --cycle-id ID [--init-stats] [--enqueue] [--journal]] reads the
#   micro slot; with --apply it also counts the settled micros into pipeline meta and prunes
#   them. --enqueue queues the promoted surprises first, --journal appends the batch's block.
#   micro-settle reads a JSON list of {claim_prefix, outcome, evidence} on stdin.
#   micro-void --older-than-days N | --resolvers-gone [--dry-run] stamps unsettled
#   micros that can no longer settle as outcome=voided (); voided is an
#   exit, not a score — counted into voided_all_time, never in accuracy.
#   Rationale: core/config/rationale/batch-micro-apply.md
# Plan: ~/.claude/plans/i-had-one-agent-luminous-reddy.md (Tier 1a #2).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/reflect-bookkeeping.py" "$@"
