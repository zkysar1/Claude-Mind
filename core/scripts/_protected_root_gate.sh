#!/usr/bin/env bash
# _protected_root_gate.sh — the protected-workspace spawn decision: exempt or refuse.
# Sourced by BOTH spawn chokepoints (one definition, two callers — the
# _daemon_host_hold.sh pattern, guard-2676):
#
#   core/scripts/_runtime.sh        rt_spawn          (wrapper auto-spawn path)
#   core/scripts/mind-api-start.sh                        (direct / hook / /start path)
#
# THE DEFECT (, remainder of  outcome 1). The shipped gate
# refuses an auto-spawn whenever PROJECT_ROOT sits inside RT_PROTECTED_ROOT, with
# only the RT_NO_AUTOSPAWN=1 override. But the box that OWNS the protected
# workspace — the environment's own vessel — is exactly where a daemon SHOULD be
# spawned, and it was being refused like every other box. The exemption must be
# decided from what the box already knows about ITSELF, never from a host name:
# a host name proves nothing (an operator box can be named anything, a vessel can
# be renamed) and naming one would bake a deployment detail into core.
#
# THE VESSEL SIGNAL — three generic env declarations, all of which a provisioned
# environment vessel already carries and an operator box does not. They are the
# SAME signals the inbound-drain lane reads to decide whether this box is an
# environment host (inbound-drain-default.sh, inbound_drain.py _destination_fence):
#
#   1. INBOUND_SPOOL_ROOT set and existing — this box is configured to belong to
#      an environment spool;
#   2. this box's OWN world root (WORLD_PATH or WORLD_DIR, resolved) sits UNDER
#      the spool root — the containment test _destination_fence applies: true on
#      a real environment host, false on a fleet box that merely mounts the spool;
#   3. INBOUND_ENVIRONMENT_KEY non-empty AND <spool root>/<key> existing — the
#      declaration inbound-drain-default.sh requires before it will drain.
#
# All three required. Any missing or unresolvable signal reads as NOT a vessel:
# the gate FAILS CLOSED, exactly like the refusal it supplements — an exempt box
# that cannot prove its identity is still refused.
#
# DOMAIN-FREE: no product term, no new env var, no host name. The world configures
# RT_PROTECTED_ROOT and the spool variables; this file names only the generic ones.
#
# CONTRACT: caller sets _prg_state to one of
#   outside — gate inert (var unset, or PROJECT_ROOT not under the protected root)
#   exempt  — inside the protected root AND this box proved vessel identity
#   refuse  — inside the protected root, vessel identity not proved
# The caller keeps its own message + exit discipline (rt_spawn returns 0 per the
# set -e contract; mind-api-start.sh exits 1). RT_NO_AUTOSPAWN=1 is honored by the
# caller BEFORE calling this predicate, as it was before.

protected_root_gate() {
    _prg_state="outside"
    [ -n "${RT_PROTECTED_ROOT:-}" ] || return 0
    [ -n "${PROJECT_ROOT:-}" ] || return 0
    _prg_pr="$(canon_dir "$PROJECT_ROOT")"
    _prg_prr="$(canon_dir "$RT_PROTECTED_ROOT")"
    if [ "$_prg_pr" != "$_prg_prr" ] && [ "${_prg_pr#"$_prg_prr"/}" = "$_prg_pr" ]; then
        return 0  # outside the protected root: gate inert
    fi
    # Inside the protected root. Decide vessel identity from box-known env only.
    _prg_state="refuse"
    _prg_root="${INBOUND_SPOOL_ROOT:-}"
    [ -n "$_prg_root" ] && [ -d "$_prg_root" ] || return 0
    _prg_key="${INBOUND_ENVIRONMENT_KEY:-}"
    [ -n "$_prg_key" ] && [ -d "$_prg_root/$_prg_key" ] || return 0
    _prg_world="${WORLD_PATH:-${WORLD_DIR:-}}"
    [ -n "$_prg_world" ] || return 0
    _prg_world="$(canon_dir "$_prg_world")"
    _prg_root="$(canon_dir "$_prg_root")"
    if [ "$_prg_world" = "$_prg_root" ] || [ "${_prg_world#"$_prg_root"/}" != "$_prg_world" ]; then
        _prg_state="exempt"
    fi
    return 0
}