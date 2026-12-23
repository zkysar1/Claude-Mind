#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () -- FIRST executable line, bash-builtin only, fail-open. mtime of
# core/logs/hook-fires/sealed-surface-gate = last call this wrapper saw (it is touched BEFORE the cheap leave below).
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/sealed-surface-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash|Read|Grep|Glob] hook -- Layer A of the sealed-surface defense (, guard-7665).
# Refuse a call that would print names or contents from a sealed surface the world declared, unless the Bash
# command carries the surface's outer redactor. Layer C is sealed-surface-audit.py; the schema and the
# semantics are core/config/conventions/sealed-surfaces.md.
#
# Thin bash wrapper; the Python body is sealed-surface-gate.py (a heredoc on python - would consume stdin before json.load).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed JSON. Empty stdout + exit 0 =
# "approve with no mutation" per Claude Code's PreToolUse hook contract. The unconditional trailing exit 0 is
# what makes an import-time failure of the Python body an approve; do not drop it.
#
# CHEAP LEAVE. The surfaces are world data, so the needles cannot be declared in the registry as the other gates
# declare theirs (a domain literal in core config). The Python body keeps a two-line cache instead: line 1 is one
# ERE every refusable payload must contain (it always carries the line-continuation sequence too: the body joins a path
# a backslash-newline splits, so the raw payload cannot be needle-tested for it), line 2 the config path it was built
# from. A payload that matches the ERE cannot be skipped. The cache is trusted only when its mtime EQUALS the config's
# (the body stamps it): a config newer or older than the cache, or no cache, means the body decides. A world that
# declares no surface caches a never-matching needle, so it pays one bash start and no interpreter.
_SS_CACHE="${SEALED_SURFACES_CACHE:-${BASH_SOURCE[0]%/*}/../logs/sealed-surface-needles}"
if [ -r "$_SS_CACHE" ]; then
  _SS_NE=""; _SS_CFG=""
  { IFS= read -r _SS_NE; IFS= read -r _SS_CFG; } < "$_SS_CACHE" 2>/dev/null
  _SS_NE=${_SS_NE%$'\r'}; _SS_CFG=${_SS_CFG%$'\r'}   # a CRLF cache must read the same as an LF one
  # The config the ENV names, when it names one: the explicit seam, else the world selector _paths.sh reads first. A cache built for another
  # config is never trusted. With neither set the body resolves ONE world per checkout (_paths.sh), which is the granularity of this cache.
  _SS_WANT=${SEALED_SURFACES_CONFIG:-}
  if [ -z "$_SS_WANT" ] && [ -n "${MIND_WORLD:-}" ]; then _SS_WANT="${MIND_WORLD%/}/conventions/sealed-surfaces.md"; fi
  # Equal mtimes: neither -nt nor -ot. A config path that no longer exists is a world that declares none (nothing to compare).
  # A needle that is not a valid ERE (rc 2) is never trusted: the helper would read an invalid pattern as "no match" and leave.
  if [ -n "$_SS_NE" ] && [ -n "$_SS_CFG" ] \
     && { [ -z "$_SS_WANT" ] || [ "$_SS_WANT" = "$_SS_CFG" ]; } \
     && { [ ! -e "$_SS_CFG" ] || { ! [ "$_SS_CFG" -nt "$_SS_CACHE" ] && ! [ "$_SS_CFG" -ot "$_SS_CACHE" ]; }; } \
     && { [[ x =~ $_SS_NE ]]; [ "$?" -ne 2 ]; } \
     && source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire "$_SS_NE"; then
    exit 0
  fi
fi

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT WORLD_PATH

SCRIPT_PATH="${SEALED_SURFACE_GATE_PY:-$PROJECT_ROOT/core/scripts/sealed-surface-gate.py}"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
