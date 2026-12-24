#!/usr/bin/env bash
# run-daemon-orphan-linux-sandbox.sh — run the Linux daemon-orphan tests where they cannot touch a live daemon ().
#
# test_daemon_orphan_prevention_linux.py restarts daemons and runs daemon-orphan-sweep.sh --clean, and both act on
# mind_api.src processes SYSTEM-WIDE. This launcher is the only sanctioned way to run it: a STANDALONE shallow clone
# of this checkout (HEAD plus the working-tree edits under core/ and mind_api/), inside a private PID namespace
# (unshare --pid --fork --kill-child --mount-proc) and a private NETWORK namespace (loopback only), with pid 1 of
# the namespace carrying a random seal the tests read back from /proc/1/environ. When pid 1 exits the kernel kills
# everything left in the namespace, so no daemon can outlive a run.
#
# What it does NOT seal: the mount namespace is a copy of the host's, so /run and the host's unix sockets stay
# reachable (the 2026-11-20 sandbox note in world/readings/run-full-suite-baselines.md records the same limit). The
# tests never open them; the claim here is "no process outside the namespace is counted or signalled", not "nothing on
# the host is reachable".
#
# Usage:
#   bash core/scripts/tests/run-daemon-orphan-linux-sandbox.sh [--clone DIR] [--keep] [-- <pytest args>]
#   --clone DIR  use (or create) DIR/repo as the clone and keep it; default is a fresh mktemp -d, removed afterwards.
#   --keep       keep a default clone.
# Default pytest args: -v on the Linux test file. rc is pytest's rc; rc 4 is raised here when the namespace
# cannot be created or has no loopback (never read that as a pass).
set -uo pipefail

SRC="$(cd "$(dirname "$0")/../../.." && pwd)"
CLONE_PARENT=""
KEEP=0
while [ $# -gt 0 ]; do
    case "$1" in
        --clone) shift; CLONE_PARENT="${1:?--clone needs a directory}" ;;
        --keep) KEEP=1 ;;
        --) shift; break ;;
        *) echo "[orphan-linux-sandbox] unknown arg: $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$(uname -s)" = "Linux" ] || { echo "[orphan-linux-sandbox] Linux only" >&2; exit 2; }

# The namespace must really be creatable here; a failure is a failed measurement, never a pass.
if ! unshare --pid --fork --mount-proc --net true 2>/dev/null; then
    echo "[orphan-linux-sandbox] cannot create a private pid+net namespace on this box (unshare failed)" >&2
    exit 4
fi

if [ -z "$CLONE_PARENT" ]; then
    CLONE_PARENT="$(mktemp -d)"
else
    KEEP=1
    mkdir -p "$CLONE_PARENT"
fi
CLONE="$CLONE_PARENT/repo"
if [ ! -d "$CLONE/.git" ]; then
    git clone -q --depth 1 "file://$SRC" "$CLONE" || { echo "[orphan-linux-sandbox] clone failed" >&2; exit 4; }
fi
# Overlay the working-tree edits under core/ and mind_api/ so the clone runs what this checkout holds.
while IFS= read -r -d '' rec; do
    path="${rec:3}"
    case "$path" in core/*|mind_api/*) ;; *) continue ;; esac
    [ -f "$SRC/$path" ] || continue
    mkdir -p "$CLONE/$(dirname "$path")"
    cp -p "$SRC/$path" "$CLONE/$path"
done < <(git -C "$SRC" status --porcelain=v1 -z --untracked-files=all)

if [ $# -eq 0 ]; then
    set -- -v core/scripts/tests/test_daemon_orphan_prevention_linux.py
fi

SEAL="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
# bash is pid 1 of the namespace on purpose: it reaps the daemons the tests kill, where a Python pid 1 would
# leave zombies that kill -0 still sees (the start script waits on them).
env DAEMON_ORPHAN_PIDNS_SEAL="$SEAL" PYTHONDONTWRITEBYTECODE=1 \
    unshare --pid --fork --kill-child --mount-proc --net \
    bash -c 'ip link set lo up || { echo "[orphan-linux-sandbox] no loopback without it, so no daemon can answer" >&2; exit 4; }
             cd "$1" || exit 4; shift; python3 -m pytest -p no:cacheprovider "$@"; exit $?' \
    _ "$CLONE" "$@"
rc=$?

if [ "$KEEP" = "0" ]; then rm -rf "$CLONE_PARENT"; fi
exit $rc
