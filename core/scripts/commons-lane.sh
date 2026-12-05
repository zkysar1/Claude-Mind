#!/usr/bin/env bash
# Commons contribution lane - thin wrapper over core/scripts/commons_lane.py (queue, status) and
# core/scripts/commons_send.py (send, the one module with network code).
#
# Schema, config keys and the CLI contract: core/config/conventions/commons-contribution.md.
# The WHY (sweep not hook, the signature shape, the fail-closed default, the send gates):
# core/config/rationale/commons-contribution-lane.md.
#
#   commons-lane.sh queue [--dry-run] [--since DATE] [--source reasoning-bank|guardrail|pattern-signature|all] [--json]
#   commons-lane.sh send [--dry-run] [--preview-only] [--limit N] [--json]
#   commons-lane.sh status [--json]
#   commons-lane.sh arm --agent NAME (--never-leave-category C | --never-leave-tag T | --private-term W |
#                       --redact RE | --nothing-private)... [--every-minutes N] [--write]
#   commons-lane.sh add-term --private-term TERM [--write]
#
# `queue` classifies, generalizes and screens this world's reasoning-bank, guardrail and settled
# pattern-signature entries and appends what changed to <world>/commons-lane-ledger.jsonl. It SENDS
# NOTHING. A real run needs <world>/commons-lane.yaml and a dial that permits egress (COMMONS_POLICY
# selective or public); under a private dial it prints OFF and exits 0. `--dry-run` has neither
# requirement and writes nothing; `--since` is a preview flag for it.
# `send` makes each queued lesson again from the live source, reads the gateway's tier, previews,
# and contributes what the preview accepted, with this world's own key. It needs the same config and
# dial, plus the gateway URL and key; under a private dial or a private gateway tier nothing of the
# world leaves. `--dry-run` calls nothing; `--preview-only` previews and contributes nothing.
# `status` prints the per-world counts.
# `arm` creates <world>/commons-lane.yaml on an operator's say-so: a dry run unless --write, it makes
# the caller state what never leaves (a list, or --nothing-private), writes `send: false`, and never
# replaces a file that exists.
# `add-term` adds ONE private term to the config `arm` made, keeping every earlier term and every other key (`send` included):
# a dry run unless --write, a term the config already holds writes nothing, and a world with no config, or one the loader
# refuses, is refused. It never prints the term.
# Not daemon-routed, for the same reason grant-use.sh is not: a local append-only ledger with no
# policy half to keep pure.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"
# After _paths.sh, before python: converts the world/meta/agent roots to native form on Git Bash
# (python would otherwise read /c/... as drive C: plus a literal c/ dir, and miss the world), and
# forces UTF-8 on python's streams so a message cannot fail on a cp1252 console.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_platform.sh"

# Git Bash on Windows returns a POSIX-form /c/... path, which a native python reads as
# drive C: plus a literal c/ subdir. Convert to native form; Linux/macOS have no cygpath.
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi
case "${1:-}" in
    send) shift; exec python3 "$SCRIPT_DIR_NATIVE/commons_send.py" "$@" ;;
    *) exec python3 "$SCRIPT_DIR_NATIVE/commons_lane.py" "$@" ;;
esac
