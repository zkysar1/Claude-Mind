#!/usr/bin/env bash
# graded-run-precheck.sh — refuse a graded DEV resident launch that does not arm
# PEARL_ENCODE_STEPS (lever 2 of  / ).
#
# WHY: a graded DEV first run ( run 3, env 56ac0668, 2026-12-08) wrote 22 tree
# notes + 5 findings + 2 hypotheses but 0 lessons (reasoning-bank.jsonl 0 lines). Its
# launch.vars showed PEARL_ENCODE_STEPS="" (empty, lever 2 off). The fileworld-smoke-
# launch-recipe.md § "Fresh-birth graded resident run" (line 486) requires PEARL_ENCODE_STEPS=1
# for a graded resident run carrying lever 2, but the checklist is advisory: nothing forces a
# graded run to arm lever 2, so the omission is silent and the run is unrepresentative.
#
# This gate is a LAUNCH-TIME check, not a code-default change. The provision-env.sh default
# stays OFF by design ( A/B: "NOTHING IN PRODUCTION PASSES THIS FLAG YET: it exists
# so a graded DEV run can test whether naming the steps in the goal text lands them"). The
# gate enforces the checklist at launch time so a graded run that forgets lever 2 fails fast
# rather than silently producing a 0-lesson bundle.
#
# USAGE:
#   graded-run-precheck.sh --graded --env <env-key> [--strict]
#
#   --graded   : this launch is a graded DEV resident run (the checklist applies).
#   --env      : the env key being launched (for the error message and the record).
#   --strict   : accepted for callers that pass it. A lever that is switched off (0/false/no/off)
#                is refused without it too.
#
# Exit codes:
#   0  : the launch is OK to proceed (lever 2 armed, or not a graded run).
#   1  : the launch is REFUSED (graded run without lever 2 armed).
#   2  : a usage or environment error.
#
# The gate reads PEARL_ENCODE_STEPS from the environment (the same var env-session-lifecycle.sh
# threads into the launch payload). It does NOT read launch.vars (that is a post-launch remote-store read).
# Call it BEFORE the launch POST, after the env vars are set.

set -euo pipefail

# --- source the shared paths helper if present (for die/log) ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${SCRIPT_DIR}/_paths.sh" ]; then
  # shellcheck disable=SC1091
  source "${SCRIPT_DIR}/_paths.sh" 2>/dev/null || true
fi

die() {
  echo "graded-run-precheck: REFUSED${ENV_KEY:+ (env $ENV_KEY)} — $*" >&2
  exit 1
}

err() {
  echo "graded-run-precheck: ERROR — $*" >&2
  exit 2
}

# --- parse args ---
GRADED=0
ENV_KEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --graded) GRADED=1; shift ;;
    --strict) shift ;;   # an explicit off is refused either way (see USAGE)
    --env)
      [ $# -ge 2 ] || err "--env requires a value"
      ENV_KEY="$2"; shift 2 ;;
    --env=*) ENV_KEY="${1#--env=}"; shift ;;
    -h|--help)
      echo "Usage: graded-run-precheck.sh --graded --env <env-key> [--strict]"
      echo "Refuse a graded DEV resident launch that does not arm PEARL_ENCODE_STEPS (lever 2)."
      exit 0 ;;
    *) err "unknown argument: $1" ;;
  esac
done

# --- not a graded run? nothing to enforce. ---
if [ "$GRADED" -ne 1 ]; then
  echo "graded-run-precheck: not a graded run — no lever-2 enforcement (exit 0)."
  exit 0
fi

# --- graded run: PEARL_ENCODE_STEPS must be armed. ---
# Normalize: strip leading/trailing whitespace, lowercase, as env-session-lifecycle.sh does.
_raw="${PEARL_ENCODE_STEPS:-}"
_norm="$(printf '%s' "$_raw" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]')"

case "$_norm" in
  1|true|yes|on)
    # Lever 2 armed. Good.
    echo "graded-run-precheck: lever 2 armed (PEARL_ENCODE_STEPS='$_raw') — graded run OK (exit 0)."
    exit 0 ;;
  0|false|no|off)
    # Explicitly disarmed: the launch would proceed without lever 2 and produce a 0-lesson
    # bundle, exactly as with an unset value, so it is refused the same way.
    die "graded run with lever 2 switched off: PEARL_ENCODE_STEPS='$_raw' is explicitly disarmed; a graded run needs lever 2 armed (1/true/yes/on)."
    ;;
  "")
    # Unset — the omission that caused  run 3's 0-lesson bundle.
    die "graded run without lever 2: PEARL_ENCODE_STEPS is unset (empty). A graded DEV resident run MUST arm PEARL_ENCODE_STEPS=1 (fileworld-smoke-launch-recipe.md § 'Fresh-birth graded resident run', item: lever 2). Without it, the planted first goal does not name the three encode steps (bin/note-hypothesis.sh, bin/note-guardrail.sh, bin/note-tree.sh), the resident writes tree notes and findings but 0 lessons (reasoning-bank.jsonl stays 0 lines), and the run grade is unrepresentative. Set PEARL_ENCODE_STEPS=1 before launching, or relabel this as a non-graded run (drop --graded)."
    ;;
  *)
    # Malformed value.
    die "graded run with malformed PEARL_ENCODE_STEPS='$_raw': must be one of 1/true/yes/on (arm) or 0/false/no/off (disarm). A graded run needs an armed value."
    ;;
esac