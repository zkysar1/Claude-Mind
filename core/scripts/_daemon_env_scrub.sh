#!/usr/bin/env bash
# _daemon_env_scrub.sh — THE one definition of the environment scrub applied
# before spawning the mind_api daemon. Sourced by BOTH spawn sites:
#
#   core/scripts/_runtime.sh      rt_spawn        (wrapper auto-respawn)
#   core/scripts/mind-api-start.sh                (direct / --restart launcher)
#
# WHY A SHARED FILE RATHER THAN A LIST IN EACH (). The two spawn
# sites are already documented twins — both carry "Twin of the … spawn site —
# fix both or neither" comments for their `cd`/`disown` shape and their log
# cap. The scrub was the one thing that existed on ONE side only, and that
# asymmetry is precisely what the 2026-09-02 incident rode in on: the launcher
# spawned the SHARED daemon with the caller env intact, so the daemon resolved
# STORAGE_BACKEND=local on an own-cloud box and every daemon-mediated world
# write from that box stayed on the local mirror for six hours. A second copy
# of the list would have re-armed exactly that drift, so there is one list and
# two callers (guard-2676 — a capability is a scoped CALL into the shared
# component, never a transcription of it).
#
# WHAT IS SCRUBBED, and why each group:
#   - test markers (PYTEST_*, MOTO_*) and the tempdir-tripwire escape hatch.
#     No daemon should ever carry a test session's flags.
#   - every storage/config key the daemon self-resolves from .env.local / the
#     environment registry (_N3_ALLOWED_EXACT in mind_api/src/__main__.py,
#     minus RUNTIME_DIR and minus the keys the committed settings env block
#     delivers, see PRECEDENCE below). mind_api's _load_env_local uses setdefault
#     ("explicit launch env wins"), so an inherited var BLOCKS the .env.local
#     value — which is what makes an inherited STORAGE_BACKEND decisive rather
#     than merely advisory (guard-2617: the DAEMON resolves the backend, so
#     the only env that matters is the one the daemon is handed).
#   - git's repository-override variables. git exports these into HOOK
#     processes; a daemon that inherits GIT_INDEX_FILE points at a temp index
#     that is deleted seconds later, and every git call it makes afterwards
#     runs against a MISSING index (observed 2026-09-02: the uncommitted-work
#     gate called every tracked file dirty while `git status` was clean).
#   - credentials the daemon never reads (daemon_env_key_is_credential). Unlike
#     every group above, this subset is applied to EVERY spawn, an operator
#     launch of mind-api-start.sh included: a hand-set env shapes the daemon on
#     purpose, a credential never does, and a respawn from a key-holding shell
#     otherwise re-creates a holder each time (: mind_api/src has
#     0 references to it; every script that reads it loads it from .env.local
#     itself). mind-api-start.sh applies it in a statement of
#     its own and leaves the pytest-only scrub line above it as it was:
#     daemon-backend-parity.py keys its OPEN claim (the storage keys are still
#     unscrubbed on an operator launch) on that line's text, and
#     test_spawn_log_rotation.py allows 20 lines between the log cap and the
#     spawn redirect, which that statement must stay inside.
#   - the spawning session's identity: MIND_AGENT, MIND_SID, MIND_GOAL_ID
#     (). One daemon serves every agent on the box and each request
#     names its caller in the X-Mind-Agent / X-Mind-Sid headers, so an inherited
#     value only names whichever session happened to start the daemon, and is
#     wrong for every other caller (guard-2480). Measured 2026-09-29: a test whose
#     wrapper call found the daemon down started the shared one carrying its
#     fixture agent, which then served the real session for about an hour, and a
#     production write was attributed to that fixture. Absent, the readers a
#     request reaches fall back to a neutral default ('system', 'unknown', empty;
#     no reader subscripts the variable), and the retrieve endpoint's per-request
#     swap restores "was unset" by popping the name. It rides the full scrub, so
#     it applies where that does: rt_spawn always, the launcher for a pytest
#     parent or a spawn into the shared runtime dir (not under --keep-env). A
#     private daemon an operator launches into an isolated RUNTIME_DIR keeps
#     what they set.
#
# WHAT IS DELIBERATELY KEPT:
#   - RUNTIME_DIR — the sanctioned per-test daemon-isolation override
#     (lifecycle.runtime_dir). Spawning into your own runtime dir is never a
#     hijack, so isolation must survive the scrub.
#   - WORLD_PATH / META_PATH — the documented spawn-shell path channel
#     (see _load_env_local's docstring). These arrive from the spawning shell
#     BY DESIGN and are not self-resolved from .env.local.
#
# Adding a key to the daemon's self-resolved set (_N3_ALLOWED_EXACT) means
# adding it HERE too, once. `test_daemon_env_scrub_parity.py` pins this list
# against that set, derived from the daemon's source, so a key added there alone
# turns it red (). `test_runtime_spawn_env_scrub.py` and
# `test_daemon_start_env_scrub.py` pin the two call sites against this list.
#
# WHAT IS FILLED IN (): daemon_overlay_settings_env exports each key
# of the committed .claude/settings.json "env" block that the spawning shell
# does NOT carry. That block reaches a Claude Code session's own tool calls as
# it stood when the SESSION LAUNCHED; a detached daemon has no session and
# takes whatever shell spawned it. The pull that brings a new flag also moves
# the daemon's code, and the staleness respawn then runs in that same pre-pull
# shell, so the flag misses the one process that acts on it. Measured on the
# segmented board writer (BOARD_SEGMENTED_CHANNELS): 21h after the flip reached
# main, four boxes' daemons still wrote the legacy channel file.
#   - FILL, never override: an inherited value wins (the "explicit launch env
#     wins" contract of _load_env_local), so a hand-set or test-pinned value
#     survives — including an empty one.
#   - never a scrubbed key: those are the daemon's to resolve (above).
#   - not when the parent is a test (PYTEST_CURRENT_TEST): a test daemon gets
#     exactly the environment its test built.
#   - fail-open: a missing or malformed settings file fills nothing.
# `test_daemon_env_settings_overlay.py` pins it at both call sites.
#
# PRECEDENCE for a key that is BOTH in _N3_ALLOWED_EXACT and in the committed
# settings env block (RETRIEVAL_TRACE_SEGMENTED, TREE_RETRIEVAL_SPOOLED and
# UTILIZATION_COUNTERS_SPOOLED today; test_daemon_env_scrub_parity.py computes the
# set). Such a key is exempt from the scrub, because a scrubbed key is never filled.
# The daemon then holds, in this order (decided in , no behaviour change):
#   1. the spawning shell's value, when that shell carries the key at all (an empty
#      value included);
#   2. otherwise the committed settings value, which the overlay above exports before
#      the daemon starts;
#   3. otherwise the .env.local value, because _load_env_local only fills a key that is
#      still absent.
# So once the overlay has run, .env.local cannot override the committed value for these
# keys; a differing non-empty .env.local value draws the loader's "inherited env
# OVERRIDES .env.local" warning () and changes nothing. The committed block
# is the fleet-wide declaration of a flip (), and a per-box override belongs in
# the launch env, where an inherited value wins. The .env.local entry still matters
# where the overlay stands down: a pytest parent, no python launcher, or a settings
# file that is unreadable or malformed.

# daemon_env_key_is_credential <name> — exit 0 when <name> is a credential the
# daemon must never inherit. The subset of the scrubbed set that
# `daemon_scrub_inherited_env credentials` applies on every spawn.
daemon_env_key_is_credential() {
    # By suffix: this seed-shipped file must not carry a deployment's own
    # credential variable name (the domain-leak scan blocklists it).
    # : widened by SUFFIX/PREFIX, not by name, so the next key of the
    # same shape is covered without an edit. The need list that licenses each
    # shape (mind_api/src has 0 references to any name it matches; every script
    # that reads one loads it from .env.local itself) is on that goal's
    # progress_note, marker u1-needlist-20261120. NOT widened to a bare
    # *KEY*/*TOKEN* glob: that hits EFS_SSH_KEY_PATH and the harness flags, which
    # are not credentials. OWNCLOUD_OBJECT_CACHE_TOKEN is one (a bearer token the
    # daemon loads from .env.local itself): it is scrubbed by name in the storage
    # list of daemon_env_key_is_scrubbed, beside MIND_API_TOKEN ( unit 3).
    #  unit 3: *_SECRET joins the suffixes, and the cloud SDK's three
    # ambient credential names join by name. The SDK reads those from the
    # environment, so a source grep of 0 was no evidence (guard-4571); the
    # clean-environment run is on that goal's progress_note, marker
    # u3-cleanenv-20261124: with none of them in the environment the daemon's
    # backend signed with the scoped MIND_AWS_* pair and read the store, and with
    # only the root pair it refused (OwnCloudBackend.from_env fails closed), so a
    # root pair from the spawning shell is never used by it. The one deployment
    # shape this takes a credential from is the opt-in to the default chain
    # (MIND_AWS_ALLOW_DEFAULT_CHAIN) on static keys exported only from the
    # spawning shell; that opt-in is documented for an instance or task role,
    # which has no static keys.
    case "$1" in
        *_OPERATOR_KEY|*_API_KEY|*_ADMIN_KEY|*_CONTRIBUTE_KEY|*_PASSWORD|*_SECRET) return 0 ;;
        COLD_SNAPSHOT_AWS_*) return 0 ;;
        AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN) return 0 ;;
    esac
    return 1
}

# daemon_env_key_is_scrubbed <name> — exit 0 when the scrub removes <name>.
# The ONE statement of the scrubbed set: the scrub unsets it and the overlay
# never fills it.
daemon_env_key_is_scrubbed() {
    daemon_env_key_is_credential "$1" && return 0
    case "$1" in
        PYTEST_*|MOTO_*) return 0 ;;
        GIT_INDEX_FILE|GIT_DIR|GIT_WORK_TREE|GIT_COMMON_DIR|GIT_OBJECT_DIRECTORY|GIT_ALTERNATE_OBJECT_DIRECTORIES|GIT_PREFIX|GIT_NAMESPACE) return 0 ;;
        MIND_ALLOW_TMP_OWNCLOUD_PUT|STORAGE_BACKEND|STORAGE_S3_BUCKET|STORAGE_S3_ENDPOINT_URL|STORAGE_DDB_SESSIONS_TABLE|STORAGE_DDB_LOCK_TABLE|ENVIRONMENT_ID|MACHINE_ID|MACHINE_MULTI|OWNCLOUD_SYNC_INTERVAL|OWNCLOUD_CACHE_TTL|OWNCLOUD_OBJECT_CACHE_TOKEN|MIND_API_TOKEN|MIND_API_BIND|MIND_API_PORT) return 0 ;;
        # : the keys the daemon also reads from .env.local that the arm above
        # never listed (the object-cache pair, its two size knobs, the pull cadence, the
        # sweep-owner, park and scheduled-delivery switches, the designated minter). RUNTIME_DIR stays out, and
        # so does every key the committed settings env block delivers (PRECEDENCE, above).
        OWNCLOUD_OBJECT_CACHE|OWNCLOUD_OBJECT_CACHE_TIMEOUT|OWNCLOUD_PULL_EVERY_N|OWNCLOUD_EXACT_EVERY_N|OWNCLOUD_SWEEP_OWNER|OWNCLOUD_PARK_WITHOUT_AGENT|OWNCLOUD_SCHEDULED_AGENT_PULL|MIND_API_CACHE_MAX_BYTES|MIND_API_CACHE_MAX_OBJECT_BYTES|MIND_API_DESIGNATED_MINTER) return 0 ;;
        MIND_AGENT|MIND_SID|MIND_GOAL_ID) return 0 ;;
    esac
    return 1
}

# daemon_scrub_inherited_env [credentials] — unset every key the spawned daemon
# must resolve for itself, or with `credentials` only the credentials it must
# never hold. Intended to be called INSIDE the caller's spawn subshell, so the
# unsets scope to the child and never disturb the calling shell.
daemon_scrub_inherited_env() {
    local _v _pred=daemon_env_key_is_scrubbed
    if [ "${1:-}" = "credentials" ]; then _pred=daemon_env_key_is_credential; fi
    for _v in $(compgen -e); do
        if "$_pred" "$_v"; then unset "$_v"; fi
    done
}

# daemon_overlay_settings_env <python-launcher> — export each committed
# settings env key the calling shell lacks, and print the names it filled (the
# callers append that line to their spawn log). Call INSIDE the spawn subshell,
# before daemon_scrub_inherited_env. Always returns 0.
daemon_overlay_settings_env() {
    local _py="${1:-}" _settings="${PROJECT_ROOT:-}/.claude/settings.json"
    local _k _v _filled=""
    if [ -n "${PYTEST_CURRENT_TEST:-}" ] || [ -z "$_py" ] || [ ! -r "$_settings" ]; then
        return 0
    fi
    while IFS= read -r -d '' _k && IFS= read -r -d '' _v; do
        case "$_k" in ''|[0-9]*|*[!A-Za-z0-9_]*) continue ;; esac
        if daemon_env_key_is_scrubbed "$_k" || [ -n "${!_k+x}" ]; then continue; fi
        export "$_k=$_v"
        _filled="$_filled $_k"
    done < <($_py -c '
import json, sys
try:
    env = json.load(open(sys.argv[1], encoding="utf-8")).get("env")
except Exception:
    env = None
if isinstance(env, dict):
    for k, v in env.items():
        if isinstance(k, str) and isinstance(v, str) and "\0" not in k + v:
            sys.stdout.buffer.write((k + "\0" + v + "\0").encode("utf-8"))
' "$_settings" 2>/dev/null)
    if [ -n "$_filled" ]; then
        echo "[$(date +%Y-%m-%dT%H:%M:%S)] daemon env: filled from .claude/settings.json (absent in the spawning shell):$_filled"
    fi
    return 0
}
