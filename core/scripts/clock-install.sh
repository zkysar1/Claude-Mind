#!/usr/bin/env bash
# clock-install.sh - install (or remove) the timer that runs clock-tick.sh every minute on THIS box: a cron
# line, or on a box without cron a systemd service and timer. It installs NOTHING when no enabled job in the
# clock registries names this box (core/scripts/clock.py). PATH, HOME and the agent go to tick-env.sh beside
# the logs, which the timer sources: cron takes at most 998 characters of a command (some versions cut the rest
# without an error), and one box's PATH can be longer.
# usage: clock-install.sh [--agent NAME] [--box NAME] [--carrier cron|systemd] [--dry-run] [--uninstall]
#   --agent    the agent whose local-paths.conf the timer runs with (default: $MIND_AGENT)
#   --box      this box's name as the registries list it (default: MACHINE_ID, else the hostname)
#   --carrier  cron or systemd (default: cron when the box has a crontab command, else systemd). A systemd
#              install writes two units into /etc/systemd/system, so it needs root.
set -euo pipefail

AGENT="${MIND_AGENT:-}"
BOX=""
CARRIER=""
DRY=0
REMOVE=0
while [ $# -gt 0 ]; do
    # A forgotten name must not take the next option: `--uninstall --box --dry-run` uninstalled for real.
    case "$1 ${2:-}" in
        "--agent -"*|"--box -"*) echo "clock-install: $1 needs a name (got '$2'); nothing changed" >&2; exit 2 ;;
    esac
    case "$1" in
        --agent) AGENT="${2:?--agent needs a name}"; shift 2 ;;
        --box) BOX="${2:?--box needs a name}"; shift 2 ;;
        --carrier) CARRIER="${2:?--carrier needs cron or systemd}"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        --uninstall) REMOVE=1; shift ;;
        -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
        *) echo "clock-install: unknown argument $1" >&2; exit 2 ;;
    esac
done
case "$CARRIER" in ""|cron|systemd) ;; *) echo "clock-install: --carrier is cron or systemd, not '$CARRIER'" >&2; exit 2 ;; esac
[ -n "$AGENT" ] && export MIND_AGENT="$AGENT"
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"

MARKER="# core-clock:$PROJECT_ROOT"
LOG_DIR="${CLOCK_STATE_DIR:-$CORE_ROOT/logs/clock}"
ENV_FILE="$LOG_DIR/tick-env.sh"
RUN_FILE="$LOG_DIR/tick-run.sh"
CRONTAB="${CLOCK_CRONTAB_CMD:-crontab}"
SYSTEMCTL="${CLOCK_SYSTEMCTL_CMD:-systemctl}"
SYSTEMD_DIR="${CLOCK_SYSTEMD_DIR:-/etc/systemd/system}"
# One unit pair per checkout, so two checkouts on one box never share a timer.
UNIT="core-clock-$(printf '%s' "$PROJECT_ROOT" | cksum | awk '{print $1}')"

have() { command -v "$1" >/dev/null 2>&1; }

current_crontab() {
    local out
    if out="$("$CRONTAB" -l 2>&1)"; then printf '%s' "$out"; return 0; fi
    case "$out" in
        *"no crontab"*) return 0 ;;
    esac
    echo "clock-install: cannot read the current crontab, so nothing is changed: $out" >&2
    return 1
}

without_ours() {  # stdin: a crontab. Prints every line that is not this checkout's clock line.
    awk -v m="$MARKER" 'length($0) < length(m) || substr($0, length($0) - length(m) + 1) != m'
}

write_crontab() {  # $1: the crontab to install. The one it replaces is kept beside the logs first.
    mkdir -p "$LOG_DIR"
    printf '%s\n' "$old" > "$LOG_DIR/crontab.before-$(date +%Y%m%dT%H%M%S)"
    printf '%s\n' "$1" | "$CRONTAB" -
}

quoted() {  # $1 as one single-quoted sh word
    printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

need_crontab() {
    have "$CRONTAB" || { echo "clock-install: no crontab command on this box; nothing changed" >&2; exit 1; }
}

need_systemd() {
    have "$SYSTEMCTL" || { echo "clock-install: no systemctl on this box; nothing changed" >&2; exit 1; }
    { [ -d "$SYSTEMD_DIR" ] && [ -w "$SYSTEMD_DIR" ]; } || { echo "clock-install: cannot write $SYSTEMD_DIR (a systemd install needs root); nothing changed" >&2; exit 1; }
}

has_cron_line() {  # this checkout's line only: a line ENDING in the marker, as without_ours keeps them apart
    have "$CRONTAB" && "$CRONTAB" -l 2>/dev/null | tr -d '\r' \
        | awk -v m="$MARKER" 'length($0) >= length(m) && substr($0, length($0) - length(m) + 1) == m { found = 1 } END { exit !found }'
}

has_units() { [ -f "$SYSTEMD_DIR/$UNIT.timer" ] || [ -f "$SYSTEMD_DIR/$UNIT.service" ]; }

write_env() {  # PATH, HOME and the agent, for the timer's tick to source
    mkdir -p "$LOG_DIR"
    printf '# written by clock-install.sh; the timer sources this\nexport PATH=%s\nexport HOME=%s\nexport MIND_AGENT=%s\nexport TZ=UTC\n' \
        "$(quoted "$PATH")" "$(quoted "$HOME")" "$(quoted "$AGENT")" > "$ENV_FILE"
}

if [ "$REMOVE" -eq 1 ]; then
    removed=""
    if have "$CRONTAB"; then
        old="$(current_crontab)" || exit 1
        kept="$(printf '%s\n' "$old" | without_ours)"
        if [ "$kept" != "$old" ]; then
            if [ "$DRY" -eq 1 ]; then
                echo "clock-install: would remove this checkout's clock line"
            else
                write_crontab "$kept"
                if has_cron_line; then echo "clock-install: the line is still there" >&2; exit 1; fi
            fi
            removed="cron line"
        fi
    fi
    if has_units; then
        if [ "$DRY" -eq 1 ]; then
            echo "clock-install: would disable and delete $UNIT.timer and $UNIT.service"
        else
            need_systemd
            "$SYSTEMCTL" disable --now "$UNIT.timer" || { echo "clock-install: could not disable $UNIT.timer; the units are left in place" >&2; exit 1; }
            rm -f "$SYSTEMD_DIR/$UNIT.timer" "$SYSTEMD_DIR/$UNIT.service"
            "$SYSTEMCTL" daemon-reload
        fi
        removed="$removed${removed:+ and }systemd timer"
    fi
    if [ -z "$removed" ]; then echo "clock-install: no clock timer for this checkout; nothing changed"; exit 0; fi
    [ "$DRY" -eq 1 ] && exit 0
    rm -f "$ENV_FILE" "$RUN_FILE"
    echo "clock-install: removed the $removed"
    exit 0
fi

[ -n "$BOX" ] || BOX="$(python3 "$CORE_ROOT/scripts/clock.py" box)"
case "$BOX" in
    ""|*[!A-Za-z0-9._-]*) echo "clock-install: unusable box name '$BOX'; pass --box NAME" >&2; exit 1 ;;
esac
JOBS="$(python3 "$CORE_ROOT/scripts/clock.py" jobs --candidates-only --box "$BOX" | tr -d '\r')"
if [ -z "$JOBS" ]; then
    if ! python3 "$CORE_ROOT/scripts/clock.py" validate; then
        echo "clock-install: the registry has problems (above), so whether a job names box '$BOX' is unknown; nothing installed" >&2
        exit 1
    fi
    echo "clock-install: no enabled job names box '$BOX'; nothing installed"
    exit 0
fi
[ -n "$AGENT" ] || { echo "clock-install: --agent is required: the timer runs with an agent's local-paths.conf" >&2; exit 2; }
if [ -z "$CARRIER" ]; then
    if have "$CRONTAB"; then CARRIER=cron
    elif have "$SYSTEMCTL"; then CARRIER=systemd
    else echo "clock-install: this box has neither crontab nor systemctl; nothing installed" >&2; exit 1; fi
fi

if [ "$CARRIER" = systemd ]; then
    case "$PROJECT_ROOT$LOG_DIR$CORE_ROOT" in
        *%*|*'"'*|*'\'*) echo "clock-install: a unit file cannot hold these paths (a %, a quote or a backslash); nothing installed" >&2; exit 1 ;;
    esac
    if has_cron_line; then echo "clock-install: this checkout already has a cron clock line; run --uninstall first" >&2; exit 1; fi
    SERVICE="[Unit]
Description=Core clock tick of $PROJECT_ROOT (core/scripts/clock.py)

[Service]
Type=oneshot
# The tick starts each run detached and exits; the default KillMode would kill those runs with it.
KillMode=process
ExecStart=/usr/bin/env bash \"$RUN_FILE\"
StandardOutput=append:$LOG_DIR/tick.log
StandardError=append:$LOG_DIR/tick.log
TimeoutStartSec=300"
    TIMER="[Unit]
Description=Every minute: core clock tick of $PROJECT_ROOT

[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=1s
Persistent=true

[Install]
WantedBy=timers.target"
    if [ "$DRY" -eq 1 ]; then
        echo "clock-install: would install $UNIT.service and $UNIT.timer in $SYSTEMD_DIR for the job(s): $(echo $JOBS)"
        printf '%s\n\n%s\n' "$SERVICE" "$TIMER"
        echo "clock-install: PATH, HOME and the agent would go to $ENV_FILE, and $RUN_FILE would run the tick"
        exit 0
    fi
    need_systemd
    write_env
    printf '#!/usr/bin/env bash\n# written by clock-install.sh; %s.service runs this\n. %s && exec bash %s --box %s\n' \
        "$UNIT" "$(quoted "$ENV_FILE")" "$(quoted "$CORE_ROOT/scripts/clock-tick.sh")" "$BOX" > "$RUN_FILE"
    printf '%s\n' "$SERVICE" > "$SYSTEMD_DIR/$UNIT.service"
    printf '%s\n' "$TIMER" > "$SYSTEMD_DIR/$UNIT.timer"
    "$SYSTEMCTL" daemon-reload
    "$SYSTEMCTL" enable --now "$UNIT.timer"
    if ! "$SYSTEMCTL" is-enabled --quiet "$UNIT.timer" || ! "$SYSTEMCTL" is-active --quiet "$UNIT.timer"; then
        echo "clock-install: $UNIT.timer is not enabled and active; see: systemctl status $UNIT.timer" >&2
        exit 1
    fi
    echo "clock-install: installed systemd timer $UNIT for box '$BOX' and agent $AGENT; job(s): $(echo $JOBS)"
    exit 0
fi

if has_units; then echo "clock-install: this checkout already has a systemd clock timer; run --uninstall first" >&2; exit 1; fi
LINE="* * * * * . $(quoted "$ENV_FILE") && bash $(quoted "$CORE_ROOT/scripts/clock-tick.sh") --box $BOX >> $(quoted "$LOG_DIR/tick.log") 2>&1 $MARKER"
case "$LINE" in
    *%*) echo "clock-install: a crontab line cannot hold a %; nothing installed" >&2; exit 1 ;;
esac
if [ "${#LINE}" -gt 998 ]; then
    echo "clock-install: the line is ${#LINE} characters and cron takes 998; nothing installed" >&2
    exit 1
fi
if [ "$DRY" -eq 1 ]; then
    echo "clock-install: would install this line for the job(s): $(echo $JOBS)"
    printf '%s\n' "$LINE"
    echo "clock-install: PATH and the agent would go to $ENV_FILE"
    exit 0
fi
need_crontab
old="$(current_crontab)" || exit 1
kept="$(printf '%s\n' "$old" | without_ours)"
if [ -n "$kept" ]; then new="$kept"$'\n'"$LINE"; else new="$LINE"; fi
write_env
write_crontab "$new"
"$CRONTAB" -l | tr -d '\r' | grep -qxF -- "$LINE" || { echo "clock-install: the line did not read back; the replaced crontab is in $LOG_DIR" >&2; exit 1; }
echo "clock-install: installed, every minute, for box '$BOX' and agent $AGENT; job(s): $(echo $JOBS)"
