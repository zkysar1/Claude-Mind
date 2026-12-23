#!/usr/bin/env bash
# skill-discovery-plan.sh — aspirations-evolve's Skill Discovery Audit (Step
# 9.5.5) in ONE call: runs `skill-discovery.sh flagged --action-required-only`,
# reads meta/skill-discovery-strategy.yaml, dedups each flagged skill against
# active goals, applies the utility-type downgrade, and prints the plan (skip,
# advisory, or the goal to file). --file files the goals and logs the
# discovery-audit-fire events.
#
#   bash core/scripts/skill-discovery-plan.sh [--file] [--json]
#
# rc 0 = plan printed (and filed); 2 = an input could not be read or a filing
# failed. The rules and why: skill-discovery-plan.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-discovery-plan.py" "$@"
