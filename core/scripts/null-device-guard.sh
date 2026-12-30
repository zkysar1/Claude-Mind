#!/usr/bin/env bash
# null-device-guard.sh -- keep the null device a real character device that no command can replace ().
#
#   check   [--dev PATH]   one line, rc 0 when PATH is a character device 1:3, mode 666 and a mount point of its own
#   repair  [--dev PATH]   re-create it when it is not a 1:3 device, fix the mode, bind-mount it onto itself, then check again
#   install [--dev PATH] [--unit-dir DIR] [--no-enable]
#                          write the one-shot boot unit that runs repair, reload systemd and enable it (default dir /etc/systemd/system)
#
# Why a self bind mount: with the mount in place a link, move, remove or copy over the device is refused with
# "Device or resource busy" while reads and writes still work, and the same command without the mount replaces it.
# Exit codes: 0 ok, 1 check found a defect, 2 usage, 3 the device is right but the mount is not possible here
# (a container that forbids it): the check stays the guard on such a box, so it is reported and never read as ok.
# Env NULL_GUARD_MOUNTINFO names an alternative mountinfo file (tests).
set -u
DEV=/dev/null
UNIT_DIR=/etc/systemd/system
ENABLE=1
CMD="${1:-}"
[ $# -gt 0 ] && shift
while [ $# -gt 0 ]; do
  case "$1" in
    --dev) DEV="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --unit-dir) UNIT_DIR="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --no-enable) ENABLE=0; shift ;;
    *) echo "null-device-guard: unknown option $1" >&2; exit 2 ;;
  esac
done
[ -n "$DEV" ] || { echo "null-device-guard: --dev needs a path" >&2; exit 2; }
[ -n "$UNIT_DIR" ] || { echo "null-device-guard: --unit-dir needs a path" >&2; exit 2; }
SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
MOUNTINFO="${NULL_GUARD_MOUNTINFO:-/proc/self/mountinfo}"

is_mounted() { awk -v p="$DEV" '$5 == p { found = 1 } END { exit !found }' "$MOUNTINFO"; }

# prints the defects, one word each, nothing when the device is right
defects() {
  local ft rest
  if [ ! -e "$DEV" ] && [ ! -L "$DEV" ]; then echo missing; return; fi
  if [ -L "$DEV" ]; then echo symlink; return; fi
  ft="$(stat -c '%F %t:%T %a' "$DEV" 2>/dev/null)" || { echo unreadable; return; }
  case "$ft" in
    "character special file 1:3 666") ;;
    "character special file 1:3 "*) echo "mode-${ft##* }" ;;
    "character special file "*) rest="${ft#character special file }"; echo "wrong-device-${rest%% *}" ;;
    *) echo "not-a-character-device" ;;
  esac
  is_mounted || echo not-mounted
}

do_check() {
  local d; d="$(defects | tr '\n' ',' | sed 's/,$//')"
  if [ -z "$d" ]; then echo "null-guard: dev=$DEV verdict=OK (character 1:3, mode 666, mounted onto itself)"; return 0; fi
  echo "null-guard: dev=$DEV verdict=BAD defects=$d"; return 1
}

do_repair() {
  local d; d="$(defects | tr '\n' ' ')"
  case "$d" in
    *missing*|*symlink*|*wrong-device*|*not-a-character-device*|*unreadable*)
      if [ -e "$DEV" ] || [ -L "$DEV" ]; then
        if is_mounted; then umount "$DEV" 2>/dev/null || true; fi
        command rm -f -- "$DEV" || { echo "null-guard: cannot clear $DEV" >&2; return 1; }
      fi
      mknod -m 666 "$DEV" c 1 3 || { echo "null-guard: mknod failed for $DEV" >&2; return 1; } ;;
  esac
  chmod 666 "$DEV" 2>/dev/null || true
  if ! is_mounted; then
    mount --bind "$DEV" "$DEV" 2>/dev/null || {
      if [ -z "$(defects | grep -v '^not-mounted$')" ]; then
        echo "null-guard: dev=$DEV verdict=MOUNT-IMPOSSIBLE (device right, self bind mount refused here); the check is the guard"; return 3
      fi
      echo "null-guard: dev=$DEV verdict=BAD after repair" >&2; return 1; }
  fi
  do_check
}

do_install() {
  local unit="$UNIT_DIR/null-device-guard.service"
  mkdir -p "$UNIT_DIR" || return 1
  cat > "$unit" <<UNIT
[Unit]
Description=Keep $DEV a character device that no command can replace
After=local-fs.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/env bash $SELF repair --dev $DEV

[Install]
WantedBy=multi-user.target
UNIT
  [ -s "$unit" ] || { echo "null-guard: unit not written" >&2; return 1; }
  echo "null-guard: unit written to $unit"
  if [ "$ENABLE" = 1 ]; then
    systemctl daemon-reload && systemctl enable --now null-device-guard.service || return 1
    systemctl is-active null-device-guard.service
  fi
}

case "$CMD" in
  check) do_check ;;
  repair) do_repair ;;
  install) do_install ;;
  *) echo "usage: null-device-guard.sh check|repair|install [--dev PATH] [--unit-dir DIR] [--no-enable]" >&2; exit 2 ;;
esac
