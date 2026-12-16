#!/usr/bin/env python3
"""Stale background-process scanner.

Identifies and optionally reaps long-running OS processes that exceed their
type-specific lifetime threshold, with multi-layer safety to protect the
scanner's own ancestor chain and concurrent agent sessions.

Subcommands:
  report     Dry-run: identify candidates, write report, no kill (default)
  reconcile  Deregister dead-PID entries from every agent's background-jobs.yaml
  scan       Same as report; with --auto-kill, kill candidates that pass
             every safety check (report freshness, max-kills cap, cooldown,
             graceful-first)
  reap-orphans  Report, then stop the confident orphans (CONFIDENT_ORPHAN_LABELS)
             that a second reading of the process table still lists. Graceful
             request only. Housekeeping lane F runs it on every box.

Detection tiers:
  Tier A — Registered jobs past their type-specific lifetime (via each agent's
           background-jobs.yaml).
  Tier B — Unregistered OS-level orphans matching known command-line signatures.
           The framework ships five, all gated on a dead parent (_parent_is_live,
           which walks through launch plumbing: the py launcher, env, the
           .python-shim bash):
           hook-python, stuck hook processes, where a 30-min threshold alone is
           too short to tell a stuck orphan from a slow hook that still has its
           parent; inline-python, a py launcher running inline code that has no
           child left; console-helper, the helper a dead MSYS parent leaves
           behind, listed only when no other live process shares its console;
           tail-devnull, a `tail -f /dev/null` wait (no --pid) whose wrapper
           was killed: on Windows nothing ends it (rb-101849); and tool-pipeline,
           a grep/find/cut-style stage still running after the Bash call that
           piped it timed out (guard-7453).
           The last four name no repo, so `scan --auto-kill` lists them and never
           kills them (REPORT_ONLY_LABELS). `reap-orphans` stops one of the four,
           console-helper (CONFIDENT_ORPHAN_LABELS).

The engine is generic. A deployment adds its own process types through the world
overlay world/config/stale-scanner.yaml (domain-overlay-pattern.md). With no
overlay the scan still runs, on the framework's signatures:
  thresholds    {label: hours}, merged over DEFAULT_THRESHOLDS per key
  signatures    [{label, cmdline, name}], regexes tried before the framework's
  protect_hook  a Python file, relative to the world, whose
                protected_pids(all_procs) returns pids that must never be
                candidates: the place for a do-not-kill rule that needs code.
                A hook that cannot run leaves the do-not-kill set incomplete, so
                the report says so and --auto-kill kills nothing.

Do-not-kill set (built at scan start):
  - Self ancestor chain: Win32_Process.ParentProcessId walk, validated by
    CreationDate ordering to detect recycled PIDs.
  - Registered PIDs across all agents' background-jobs.yaml files.
  - Any live Claude-Code-like process (cmdline signature match).
  - Whatever the overlay's protect_hook returns.

Safety nets for --auto-kill:
  - Requires a report file younger than REPORT_FRESHNESS_HOURS.
  - Max MAX_KILLS_PER_RUN kills per invocation; if more candidates, reports
    all and kills none (prevents cascade from a miscategorized signature).
  - Skips processes younger than MIN_PROCESS_AGE_SECONDS (newborn cooldown).
  - Graceful taskkill first (no /F), waits GRACEFUL_KILL_WAIT_SECONDS, then /F.
  - Every kill logged to core/logs/stale-scanner-kills.jsonl with the
    do-not-kill set size at decision time.
"""

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import yaml

from _paths import CORE_ROOT, PROJECT_ROOT, WORLD_DIR, agent_dir, agents_root
from _world_config import load_world_config
from tree_lock import _win_pid_alive

IS_WINDOWS = os.name == "nt"

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

LOG_DIR = CORE_ROOT / "logs"
REPORT_FILE = LOG_DIR / "stale-scanner-report.jsonl"
KILL_LOG = LOG_DIR / "stale-scanner-kills.jsonl"

# Default lifetime thresholds (hours). The overlay's thresholds merge over these.
DEFAULT_THRESHOLDS = {
    "hook-python": 0.5,    # transient hook/shim; 30min = unambiguously stuck
    "inline-python": 0.5,  # the same class with no script path on its command line
    "console-helper": 1,   # 60 min, the age the first by-hand reap of these held to
    "tail-devnull": 1,     # a deliberate wait lasts minutes; an hour past a dead wrapper is an orphan
    "tool-pipeline": 1,    # a pipeline stage an hour past its dead Bash call is an orphan
    "default": 12,
}

# Labels with a per-label gate in identify_candidates, on top of the threshold.
_HOOK_PYTHON_LABEL = "hook-python"
_INLINE_PYTHON_LABEL = "inline-python"
_CONSOLE_HELPER_LABEL = "console-helper"
_TAIL_DEVNULL_LABEL = "tail-devnull"
_TOOL_PIPELINE_LABEL = "tool-pipeline"
_PARENT_GATED_LABELS = {_HOOK_PYTHON_LABEL, _INLINE_PYTHON_LABEL, _CONSOLE_HELPER_LABEL,
                        _TAIL_DEVNULL_LABEL, _TOOL_PIPELINE_LABEL}

# Listed, never killed by `scan --auto-kill`: nothing on these command lines ties them to this
# repo, and guard-725 limits an automatic reap to this repo's own orphans. They
# also stay out of MAX_KILLS_PER_RUN, or a pile of them (11 helpers on one box,
# ) would hold that gate shut for every other candidate, the floor
#  removed for foreign orphans.
REPORT_ONLY_LABELS = {_INLINE_PYTHON_LABEL, _CONSOLE_HELPER_LABEL, _TAIL_DEVNULL_LABEL,
                      _TOOL_PIPELINE_LABEL}

# Stopped by `reap-orphans`, which housekeeping lane F runs on every box (owner
# approval 2026-12-15, after five by-hand reaps of this class: 356, 4, 4 and 20
# helpers among them, none a wrong stop). What makes a label confident is what
# the process is NOT: a console helper whose parent is gone and whose console no
# live process uses serves nothing that runs, whichever repo started it, and that
# is the question guard-725 asks. The other report-only labels have no such
# proof: a detached `tail -f /dev/null`, `py -c` or `find` can be somebody's on
# purpose. A label joins this set only with evidence of that kind.
CONFIDENT_ORPHAN_LABELS = {_CONSOLE_HELPER_LABEL}
# Oldest first, the rest wait for the next run: a wrong signature can then stop
# at most this many per run, and a pile still drains (rb-1620).
MAX_CONFIDENT_KILLS_PER_RUN = 10
CONFIDENT_KILL_WAIT_SECONDS = 10
# The image a confident label must still carry when it is stopped. The request
# names it, so taskkill itself refuses a pid the system has since given to
# another program.
_CONFIDENT_IMAGE = {_CONSOLE_HELPER_LABEL: "cygwin-console-helper.exe"}

_PYTHON_NAME = re.compile(r"^(python\.exe|py\.exe|python3?)$", re.I)
_CORE_SCRIPTS = re.compile(r"core[\\/]+scripts", re.I)
_INLINE_PY = re.compile(r"(?:^|\s)-c(?:\s|$)")
_PY_LAUNCHER_NAME = re.compile(r"^py\.exe$", re.I)
_CONSOLE_HELPER_NAME = re.compile(r"^cygwin-console-helper\.exe$", re.I)
_TAIL_NAME = re.compile(r"^tail(\.exe)?$", re.I)
# Follow mode, /dev/null, and no --pid (a --pid tail ends with that process). Measured
# command line of an MSYS tail on Windows: "C:\Program Files\Git\usr\bin\tail.exe" -f /dev/null
_TAIL_DEVNULL = re.compile(r"^(?!.*--pid)(?=.*\s(?:-[a-z]*f|--follow\b)).*/dev/null", re.I)
# A text-tool stage of a shell pipeline, matched by image name alone: its arguments
# are whatever the caller piped, so the name is the whole signature.
_TOOL_PIPELINE_NAME = re.compile(
    r"^(?:grep|egrep|fgrep|rg|find|sed|awk|gawk|cut|head|tail|sort|uniq|tr|wc|xargs|jq)(?:\.exe)?$",
    re.I)
_ANY_CMDLINE = re.compile(r"\S")

# Signatures for Tier B (unregistered orphan) classification.
# Each entry: (label, cmdline_regex, name_filter_regex_or_None).
# name_filter_regex narrows matching by Win32_Process.Name so bash wrappers
# that source scripts *mentioning* a target don't false-positive. When None,
# no name filter is applied.
FRAMEWORK_SIGNATURES = [
    # hook-python: a python.exe whose cmdline references core/scripts — the
    # PreToolUse hook (bash-agent-inject), inline `py -c` calls, and the
    # .python-shim chain. These are SUPPOSED to be sub-second; a dead Claude
    # Code session leaves them stuck and orphaned (the
    # "windows-process-orphan-blind-spot" tree node: 68 such orphans observed
    # 2026-05-06, 21 reaped 2026-05-28). They register with neither Tier A nor
    # any prior signature. The name filter keeps `bash core/scripts/foo.sh`
    # wrappers (Name=bash.exe) out — only true python.exe processes match.
    # SAFETY: this label alone never reaps. identify_candidates additionally
    # requires the parent (claude/bash) to be DEAD via _parent_is_live, so an
    # active hook with a live parent is protected; the 0.5h threshold is the
    # second guard. Orthogonal to the daemon is_pid_alive console-less fix
    # (lifecycle.py, 2026-05-28): that restored the daemon's SELF-reaping; this
    # janitor reaps stuck hook orphans, which have no self-reap path.
    (_HOOK_PYTHON_LABEL, _CORE_SCRIPTS, _PYTHON_NAME),
    # The same class with no core/scripts on its command line: a py.exe launcher
    # running inline `-c` code, which reads its hook JSON from stdin (:
    # 3 present on one box, none listed). A py.exe holding a live child is a
    # launcher at work, so identify_candidates also requires no child here.
    (_INLINE_PYTHON_LABEL, _INLINE_PY, _PY_LAUNCHER_NAME),
    # console-helper: MSYS starts one per console. Its 2-argument form takes two
    # handles; only that form was measured safe to stop ().
    (_CONSOLE_HELPER_LABEL,
     re.compile(r'cygwin-console-helper\.exe"?\s+0x[0-9a-f]+\s+0x[0-9a-f]+\s*$', re.I),
     _CONSOLE_HELPER_NAME),
    # tail-devnull: `timeout N tail -f /dev/null` used as a wait. On Windows a hard kill
    # of the wrapper leaves the tail with no parent and nothing ever ends it: 200 had piled
    # up unseen on one desktop over 9 days (rb-101849). tail-devnull-wait-gate.sh now
    # refuses the wait on Windows; this lists what still gets through (its override, a tail
    # the gate cannot parse) for a person to stop.
    (_TAIL_DEVNULL_LABEL, _TAIL_DEVNULL, _TAIL_NAME),
    # tool-pipeline: a text tool from a Bash call's pipeline, still running after the
    # call timed out. The harness ends the call's shell, not the programs it started
    # (rb-12264), and a slow scan keeps going: three stages of one
    # `grep -oE '.{0,320}X.{0,320}' <transcript> | tail -3 | cut -c1-700` ran 4.2h,
    # the grep at ~65% of a core, on a desktop (2026-11-29). Over a shared store the
    # same orphan holds a read handle that refuses every writer on the box
    # (guard-7453). Each stage's parent is an MSYS fork that is already gone, so the
    # ordinary parent gate sees it. find is a stage too: a `find` over two trees, at
    # ~85% of a core, outlived its timed-out call the same night (guard-2576).
    # Last, so tail-devnull keeps its waits.
    (_TOOL_PIPELINE_LABEL, _ANY_CMDLINE, _TOOL_PIPELINE_NAME),
]

# Signatures for processes that must NEVER be candidates, regardless of age.
# Matches Claude Code itself and anything wrapping it.
PROTECTED_SIGNATURES = [
    re.compile(r"@anthropic-ai[\\/]claude-code", re.I),
    re.compile(r"node(\.exe)?.*cli\.mjs", re.I),
    re.compile(r"\\claude\.exe", re.I),
]

MIN_PROCESS_AGE_SECONDS = 10 * 60
MAX_KILLS_PER_RUN = 3
GRACEFUL_KILL_WAIT_SECONDS = 30
# Forceful kill polling — Windows taskkill /F (and Unix SIGKILL) return when
# the syscall completes, but the OS still needs to release handles, propagate
# the exit code to the parent, and (on Windows) update WMI's process snapshot.
# The window is typically 300-2000ms. Without polling, an immediate is_alive
# check often returns True and the script wrongly reports outcome='failed'
# for a process that is actually about to die.  traced two such
# false-negatives in core/logs/stale-scanner-kills.jsonl (PID 21556 + PID
# 27336). 5s poll matches the graceful path's wait-for-state pattern at a
# shorter horizon since /F has already done the cleanup-skipping forceful
# work; we just need the OS to acknowledge it.
FORCEFUL_KILL_WAIT_SECONDS = 5
REPORT_FRESHNESS_HOURS = 24
ANCESTOR_WALK_MAX_DEPTH = 30


def log(msg):
    print(f"[stale-jobs-scan] {msg}", file=sys.stderr)


def now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _overlay():
    return load_world_config("stale-scanner", default={}) or {}


def load_config():
    """The thresholds: the overlay's merged over DEFAULT_THRESHOLDS per key."""
    thresh = DEFAULT_THRESHOLDS.copy()
    overlay = _overlay().get("thresholds")
    if isinstance(overlay, dict):
        thresh.update(overlay)
    return {"thresholds": thresh}


def _overlay_signatures():
    """The overlay's signatures, compiled. One bad entry is skipped and named on
    stderr, so a typo cannot take the rest down."""
    out = []
    entries = _overlay().get("signatures") or []
    for entry in entries if isinstance(entries, list) else []:
        try:
            name = entry.get("name")
            out.append((entry["label"], re.compile(entry["cmdline"], re.I),
                        re.compile(name, re.I) if name else None))
        except (AttributeError, KeyError, TypeError, re.error) as e:
            log(f"overlay signature skipped: {entry!r}: {e}")
    return out


_SIGNATURES = None


def orphan_signatures():
    """The overlay's signatures, then the framework's: hook-python matches any
    python naming core/scripts, so a more specific label has to be tried first."""
    global _SIGNATURES
    if _SIGNATURES is None:
        _SIGNATURES = _overlay_signatures() + FRAMEWORK_SIGNATURES
    return _SIGNATURES


# ---------------------------------------------------------------------------
# Process inspection
# ---------------------------------------------------------------------------

def _ps_run(ps_command, timeout=30):
    """Run a PowerShell -Command and return stdout stripped, or '' on failure.

    Prepends a stanza that forces Console.OutputEncoding to UTF-8 and sets
    $OutputEncoding — without this, PowerShell emits Windows-1252 (or
    UTF-16LE in some hosts) and Python's text-mode decode raises
    UnicodeDecodeError on any CommandLine containing bytes like 0x83,
    losing the entire output. errors='replace' is the last line of
    defense against single-byte corruption inside otherwise-valid UTF-8.
    DO NOT remove the encoding stanza."""
    prelude = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", prelude + ps_command],
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        if result.returncode != 0:
            return ""
        return result.stdout.strip()
    except Exception:
        return ""


def _parse_creation_date(cd):
    """PowerShell ToString('o') produces ISO 8601 like 2026-04-16T10:41:05.1234567-07:00."""
    if not cd or not isinstance(cd, str):
        return None
    try:
        # Strip sub-second precision beyond microseconds to satisfy fromisoformat
        # e.g. .1234567 -> .123456
        m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(.*)", cd)
        if not m:
            return None
        base, frac, tz = m.groups()
        if frac:
            frac = frac[:7]  # keep up to 6 fractional digits
        rebuilt = base + (frac or "") + (tz or "")
        dt = datetime.fromisoformat(rebuilt)
        # : CONVERT the offset, never discard it. PowerShell emits
        # Windows SYSTEM local time carrying an offset; Python's naive
        # datetime.now() follows the TZ env instead. Dropping tzinfo WITHOUT
        # converting overstated every process age by exactly the box UTC offset
        # (measured constant at 14400.00s on a 4h-offset box, at true ages
        # 2.80s / 18.58s / 67.36s). Two consequences, both toward MORE killing on
        # `scan --auto-kill`: the MIN_PROCESS_AGE_SECONDS newborn cooldown could
        # never fire, because every age carried a +offset floor; and
        # _identity_matches (tolerance 5s) inverted, driving a recycled-PID delta
        # negative into the re-registration branch so an innocent process became
        # a kill candidate. astimezone() with no argument converts to the same
        # zone datetime.now() uses. An offset-less (naive) dt is already treated
        # as being in that zone, so this stays a no-op for those inputs, and the
        # skew is the BOX offset -- never a hardcoded constant.
        return dt.astimezone().replace(tzinfo=None)
    except Exception:
        return None


def _system_uptime_seconds():
    """Seconds since boot, or None when unreadable (non-Linux, restricted /proc).

    Used as the sanity BOUND on `ps -o etimes`: no process can predate boot, so
    an etimes exceeding uptime is provably corrupt rather than merely surprising.
    """
    try:
        with open("/proc/uptime") as fh:
            return float(fh.read().split()[0])
    except Exception:
        return None


def _system_btime():
    """Wall-clock epoch of boot from /proc/stat, or None when unreadable."""
    try:
        with open("/proc/stat") as fh:
            for line in fh:
                if line.startswith("btime"):
                    return int(line.split()[1])
    except Exception:
        pass
    return None


def _proc_age_seconds(pid, btime):
    """True age of `pid` from /proc/<pid>/stat, or None if unobtainable.

    field 22 (0-indexed 19 after the comm field) is starttime in clock ticks
    since boot, so age = now - (btime + starttime/HZ). Authoritative exactly
    where `ps -o etimes` is not (see the corruption note in get_all_processes).

    Deliberately btime-relative, NOT `uptime - starttime/HZ`. The latter is the
    formula `ps` itself uses, and reproducing it here reproduces the very defect
    this function exists to repair: on a box where /proc/uptime and (now - btime)
    disagree -- 15.8s apart when measured -- the uptime form under-reports by
    that skew and goes NEGATIVE for any process younger than it, which is what
    wraps etimes in the first place. Verified against ground truth: a process
    spawned and measured 4s later returns 4.0 here, while the uptime form
    returns -11.8. Caught only because a post-fix check compared this against
    reality instead of trusting it (12s-old wrappers were reporting 0s).
    """
    if btime is None:
        return None
    try:
        with open("/proc/%d/stat" % pid) as fh:
            fields = fh.read().rsplit(")", 1)[1].split()
        age = time.time() - (btime + int(fields[19]) / os.sysconf("SC_CLK_TCK"))
        # Negative only via a race (process born between our two reads) -> 0.
        return age if age > 0 else 0.0
    except Exception:
        return None


def get_all_processes():
    """Enumerate all OS processes. Returns list of dicts with keys:
    ProcessId (int), ParentProcessId (int|None), Name, CommandLine,
    CreationDate (datetime|None)."""
    if IS_WINDOWS:
        # Emit one JSON object per line (NDJSON) so a single malformed
        # command line doesn't invalidate the whole 200+ process batch.
        # A single ConvertTo-Json -Compress over the full list has been
        # observed to fail at ~100K chars on Windows PowerShell 5.x.
        ps_cmd = (
            "Get-CimInstance Win32_Process | ForEach-Object { "
            "[PSCustomObject]@{"
            "ProcessId=$_.ProcessId;"
            "ParentProcessId=$_.ParentProcessId;"
            "Name=$_.Name;"
            "CommandLine=$_.CommandLine;"
            "CreationDate=if($_.CreationDate){$_.CreationDate.ToString('o')}else{''}"
            "} | ConvertTo-Json -Compress }"
        )
        out = _ps_run(ps_cmd, timeout=60)
        if not out:
            return []
        procs = []
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                p = json.loads(line)
            except Exception:
                continue  # skip malformed line rather than losing the batch
            p["CreationDate"] = _parse_creation_date(p.get("CreationDate"))
            procs.append(p)
        return procs
    # Unix fallback — limited; CreationDate best-effort from etime
    #
    # `ps -o etimes` IS NOT TRUSTWORTHY FOR YOUNG PROCESSES (, measured
    # 2026-08-06 on Linux 6.8.0-136-generic). For a process younger than the
    # box's btime/uptime skew (~16s here) it returns 4123168576 — an exact 32-bit
    # unsigned wrap of a negative elapsed (4294967296 - 4123168576 = 171798720).
    # `ps -o lstart` and /proc were both correct for the same PID at the same
    # instant, so this is an etimes-specific defect, not a clock problem.
    #
    # The consequence INVERTS this scanner: the YOUNGEST processes report as the
    # OLDEST (~130 years => 1145324h), past every threshold at once. The
    # MIN_PROCESS_AGE_SECONDS newborn cooldown cannot catch it, because that guard
    # is computed FROM this same corrupted age -- the one check written to protect
    # young processes is the one the defect disables. Demonstrated live: a
    # 1-SECOND-old healthy `python3 ... core/scripts ...` was reported as a
    # hook-python B-orphan at elapsed=1145324.6h against a 0.5h threshold, i.e. a
    # SIGTERM/SIGKILL candidate under `scan --auto-kill`, in its first second.
    #
    # The wrap is only the visible half. Measured against a known-age control,
    # etimes is ~15s LOW even when it looks perfectly sane (true 20s -> 5, true
    # 40s -> 25); the wrap is just what happens once that skew drives it below
    # zero. So "detect corruption and substitute" would inherit a systematic
    # error AND depend on recognising every form the corruption can take -- a
    # heuristic, inside a script that issues SIGKILL.
    #
    # Fix: /proc is AUTHORITATIVE and is read FIRST (verified accurate at 2s, 8s,
    # 20s and 40s true ages). etimes is demoted to the fallback for platforms
    # with no /proc, where it is bounded by the hard invariant that no process
    # predates boot. If neither yields a value, emit CreationDate=None. None is
    # the fail-safe sentinel on all three consumers -- Tier A (`elapsed_h is
    # None` -> skip), Tier B (`age_h is None` -> skip), and _parent_is_live (None
    # skips the recycled-PID gate -> reports parent LIVE -> protects). An
    # un-ageable process is therefore never reaped, while staying present in
    # by_pid so ancestry/parent lookups do not see a phantom hole.
    #
    # NOT ONE BOX'S QUIRK -- do not narrow this repair back. Everything above was
    # measured on a single machine, which leaves the btime-relative choice in
    # _proc_age_seconds looking over-fitted to it. It is not. Confirmed 2026-08-13
    # (): a second box reads a 16.1s skew, within 0.3s of the first's
    # 15.8s, and the symptom reproduces byte-identically -- a freshly spawned
    # process reported etimes=4123168576 with starttime=182872.09s against a
    # concurrent uptime=182857.43s, i.e. the start stamped 14.66s in the FUTURE, so
    # the uptime-relative age is -14.66s. The btime-relative age for that same PID
    # was a correct 1.41s. The second box ran a newer kernel, so the skew SURVIVES
    # A KERNEL BUMP. Measured population is 2 of 4 Linux boxes, so treat it as a
    # platform property with two witnesses rather than four.
    uptime_s = _system_uptime_seconds()
    btime = _system_btime()
    try:
        # -ww lifts the width cap: without it ps cuts each line at $COLUMNS, and a
        # Python parent that imported readline (pytest 9 does at startup) hands every
        # child COLUMNS=80, so a signature past column 80 matched nothing ().
        res = subprocess.run(
            ["ps", "-ww", "-eo", "pid,ppid,etimes,comm,args"],
            capture_output=True, text=True, timeout=15,
        )
        if res.returncode != 0:
            return []
        procs = []
        for line in res.stdout.splitlines()[1:]:
            parts = line.strip().split(None, 4)
            if len(parts) < 5:
                continue
            try:
                pid = int(parts[0]); ppid = int(parts[1]); etime_s = int(parts[2])
            except ValueError:
                continue
            age_s = _proc_age_seconds(pid, btime)
            if age_s is None:
                # No /proc (non-Linux, or the process exited mid-scan). Fall back
                # to etimes, rejecting values that violate the no-process-predates
                # -boot invariant.
                if etime_s < 0 or (uptime_s is not None
                                   and etime_s > uptime_s + 60):
                    age_s = None
                else:
                    age_s = etime_s
            created = (datetime.now() - timedelta(seconds=age_s)
                       if age_s is not None else None)
            procs.append({
                "ProcessId": pid,
                "ParentProcessId": ppid,
                "Name": parts[3],
                "CommandLine": parts[4],
                "CreationDate": created,
            })
        return procs
    except Exception as e:
        log(f"ps enumeration failed: {e}")
        return []


# ---------------------------------------------------------------------------
# Registry scanning (per-agent background-jobs.yaml)
# ---------------------------------------------------------------------------

def read_all_agent_registries():
    """Discover every agent's background-jobs.yaml and load it.
    Returns list of (agent_name, pid_set, jobs_list).

    The glob `<agents root>/*/session/background-jobs.yaml` is already specific
    enough: only directories that contain a session/ subdir with that exact file
    match. It read PROJECT_ROOT/* until 2026-11-06, which stopped matching
    anything when agent dirs moved under agents/, so this protect layer and
    Tier A were empty for months with no error (g-115-14344).

    Used for do-not-kill construction (cross-agent awareness). For Tier A
    candidate detection, use read_this_agent_registry() — alpha's scanner
    must not flag bravo's registered jobs as stale (plan-enforced scope)."""
    results = []
    for yml in sorted(agents_root().glob("*/session/background-jobs.yaml")):
        agent_name = yml.parent.parent.name
        if agent_name.startswith("."):
            continue
        try:
            data = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
            jobs = data.get("jobs") or []
            pids = {j.get("pid") for j in jobs if j.get("pid")}
            results.append((agent_name, pids, jobs))
        except Exception as e:
            log(f"read {yml} failed: {e}")
    return results


def read_this_agent_registry():
    """Read ONLY the current agent's (MIND_AGENT) background-jobs.yaml.
    Returns (agent_name, pid_set, jobs_list) or None when MIND_AGENT is
    unset / missing.

    Tier A must use this — not read_all_agent_registries — to preserve the
    "each agent scans its own" scope invariant. An agent scanning another
    agent's Tier A would risk killing a legitimately in-flight job the
    other agent is still monitoring."""
    agent = os.environ.get("MIND_AGENT", "").strip()
    if not agent:
        return None
    yml = agent_dir(agent) / "session" / "background-jobs.yaml"
    if not yml.exists():
        return (agent, set(), [])
    try:
        data = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        jobs = data.get("jobs") or []
        pids = {j.get("pid") for j in jobs if j.get("pid")}
        return (agent, pids, jobs)
    except Exception as e:
        log(f"read {yml} failed: {e}")
        return (agent, set(), [])


def _parse_launched_at(s):
    """Parse a job's launched_at string into a naive-local datetime, or
    None on failure."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _identity_matches(proc, job, tolerance_seconds=5):
    """Confirm `proc` (Win32_Process dict) is the same process that `job`
    registered: CreationDate must be near launched_at AND CommandLine must
    be non-conflicting with the registered job type.

    DO NOT remove this check from Tier A / reconcile. Without it, a stale
    job whose PID was recycled to an unrelated process (Windows recycles
    PIDs in seconds; 8h+ stale windows make recycling near-certain) will
    be flagged as 'the same stale job' and the innocent process killed."""
    proc_cd = proc.get("CreationDate")
    launched_at = _parse_launched_at(job.get("launched_at"))
    if proc_cd is None or launched_at is None:
        # Cannot verify identity. Return False so the caller skips the
        # candidate — fail-safe on destructive actions. The general
        # framework "fail open" rule applies to soft checks (notifications,
        # blocker creation), NOT to kill decisions. Never escalate an
        # unverified process to a kill candidate.
        return False
    delta_signed = (proc_cd - launched_at).total_seconds()
    if abs(delta_signed) <= tolerance_seconds:
        return True
    #  fallback: re-registration via background-jobs.sh updates
    # launched_at to the registration time, leaving it LATER than the live
    # process's actual CreationDate (negative signed delta). Recycled PIDs
    # go the opposite way — a new process born AFTER the original
    # registration has CreationDate > launched_at (positive signed delta).
    # When delta is negative AND the live process's CommandLine classifies
    # to the SAME orphan label as the registered job.type, treat as the
    # same logical process (re-registration) rather than recycling.
    # Recycled PIDs (positive delta) and signature mismatches still reject.
    if delta_signed < 0:
        proc_cmdline = proc.get("CommandLine") or ""
        proc_name = proc.get("Name") or ""
        proc_label = classify_orphan(proc_cmdline, proc_name)
        if proc_label and proc_label == job.get("type"):
            return True
    return False


# ---------------------------------------------------------------------------
# Do-not-kill set
# ---------------------------------------------------------------------------

def build_ancestor_set(all_procs):
    """Walk up Win32_Process.ParentProcessId from our own PID.
    Each step after the first verifies CreationDate ordering: if a candidate
    parent was created AFTER its supposed child, the ParentProcessId points
    at a recycled PID — the chain is broken, stop before adding the forgery.
    Returns set of protected PIDs including our own.

    DO NOT reorder: the first iteration adds os.getpid() unconditionally
    (we must always protect ourselves); subsequent iterations must check
    CreationDate ordering BEFORE adding, or one recycled-PID ancestor will
    leak into the protected set each time the walk encounters recycling.
    """
    by_pid = {p["ProcessId"]: p for p in all_procs if p.get("ProcessId")}
    ancestors = set()
    cur = os.getpid()
    prev_cd = None
    for step in range(ANCESTOR_WALK_MAX_DEPTH):
        if cur is None or cur <= 0 or cur in ancestors:
            break
        p = by_pid.get(cur)
        cur_cd = p.get("CreationDate") if p else None
        # Recycled-PID gate: from step 1 onward, cur's CreationDate must be
        # <= prev_cd (cur is supposed to be the parent of the previously-
        # walked process). If later, this PID was recycled — do not add.
        if step > 0 and prev_cd is not None and cur_cd is not None and cur_cd > prev_cd:
            break
        ancestors.add(cur)
        if not p:
            break
        prev_cd = cur_cd
        cur = p.get("ParentProcessId")
    return ancestors


def is_protected_signature(cmdline):
    if not cmdline:
        return False
    return any(pat.search(cmdline) for pat in PROTECTED_SIGNATURES)


def build_do_not_kill(all_procs, agent_registries):
    """Union of: ancestor chain, all agents' registered PIDs, and protected-signature
    matches. The overlay's hook is added by protect_hook_pids, whose failure the
    caller has to see."""
    dnk = build_ancestor_set(all_procs)
    for (_name, pids, _jobs) in agent_registries:
        dnk |= {p for p in pids if p}
    for p in all_procs:
        if is_protected_signature(p.get("CommandLine") or ""):
            pid = p.get("ProcessId")
            if pid:
                dnk.add(pid)
    return dnk


def protect_hook_pids(all_procs):
    """(pids, problem) from the overlay's protect_hook. problem is None when there
    is no hook or it ran. Any failure names itself, because the hook gates a KILL:
    the caller must not act on a do-not-kill set it knows is short."""
    hook = _overlay().get("protect_hook")
    if not hook:
        return set(), None
    try:
        path = Path(WORLD_DIR) / hook
        spec = importlib.util.spec_from_file_location("stale_scan_protect_hook", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return {int(p) for p in module.protected_pids(all_procs)}, None
    except Exception as e:  # noqa: BLE001 -- a hook is outside this file's control
        return set(), f"protect_hook {hook}: {type(e).__name__}: {e}"[:300]


# ---------------------------------------------------------------------------
# Candidate identification
# ---------------------------------------------------------------------------

def classify_orphan(cmdline, name=None):
    """Match cmdline against orphan_signatures(), with optional Name narrowing.
    Both the cmdline regex AND the name filter must match (when name filter
    is set) so bash wrappers that source scripts *mentioning* a target name
    don't false-positive."""
    if not cmdline:
        return None
    for (label, cmd_pat, name_pat) in orphan_signatures():
        if not cmd_pat.search(cmdline):
            continue
        if name_pat is not None:
            if not name or not name_pat.search(name):
                continue
        return label
    return None


def process_age_hours(proc):
    cd = proc.get("CreationDate")
    if not cd:
        return None
    try:
        return (datetime.now() - cd).total_seconds() / 3600
    except Exception:
        return None


# Launch plumbing: processes that exist only to start the one under them, so their
# being alive says nothing about whether anything still owns that process.
_PLUMBING_NAME = re.compile(r"^(?:py|env)(?:\.exe)?$", re.I)
_SHELL_NAME = re.compile(r"^(?:bash|sh)(?:\.exe)?$", re.I)
_PYTHON_SHIM_PATH = re.compile(r"[\\/]\.python-shim[\\/]", re.I)
_MAX_PLUMBING_HOPS = 8


def _is_launch_plumbing(proc):
    """True for the py launcher, env, and a shell running the .python-shim."""
    if _PLUMBING_NAME.match(proc.get("Name") or ""):
        return True
    return bool(_SHELL_NAME.match(proc.get("Name") or "")
                and _PYTHON_SHIM_PATH.search(proc.get("CommandLine") or ""))


def _parent_is_live(proc, by_pid):
    """True iff `proc`'s parent is still alive AND is plausibly the REAL parent
    (not a recycled PID). Gates the hook-python Tier-B label: an inline-python /
    hook process referencing core/scripts is an ACTIVE hook (protect) while its
    claude/bash parent runs, and a stuck orphan (reap-eligible) once the parent
    has exited.

    Windows does NOT reparent orphans to PID 1, so a dead parent's PID either
    vanishes from the process table or gets recycled to an unrelated, LATER-born
    process. Mirrors build_ancestor_set's recycled-PID guard: a real parent is
    born BEFORE its child, so parent.CreationDate > child.CreationDate means the
    PID was recycled and the true parent is dead.

    Liveness is read from the already-enumerated by_pid table (Win32_Process /
    ps), NOT os.kill(pid, 0): on Windows os.kill(pid, 0) is CTRL_C_EVENT and
    false-negatives from a console-less caller — the lifecycle.is_pid_alive root
    cause fixed 2026-05-28. The process-table snapshot is the console-independent
    liveness source the rest of this scanner already relies on (build_do_not_kill,
    is_alive's Get-CimInstance path).

    Launch plumbing is walked THROUGH, not stopped at (2026-11-29). On Windows a
    hook runs as <owner> -> env.exe -> bash .python-shim/python3 -> py.exe ->
    python.exe, and the py launcher and the shim each wait on their child, so
    they stay alive exactly as long as a stuck hook does. Stopping at the
    immediate parent read every such hook as active: three bash-store-write-guard
    hooks ran 7.6-8.3h at ~80% of a core each and were never listed. So a parent
    that is plumbing (_is_launch_plumbing) is stepped through, and the first
    process that is not plumbing decides, under the same gone/recycled checks.
    An ordinary shell is NOT plumbing: a bash running a script owns its
    children even after its own parent exits (a detached runner)."""
    child = proc
    for _ in range(_MAX_PLUMBING_HOPS):
        ppid = child.get("ParentProcessId")
        if not ppid or ppid <= 0:
            return False
        parent = by_pid.get(ppid)
        if parent is None:
            return False  # parent gone from the table -> dead
        p_cd = parent.get("CreationDate")
        c_cd = child.get("CreationDate")
        if p_cd is not None and c_cd is not None and p_cd > c_cd:
            return False  # parent PID recycled (born after child) -> true parent dead
        if not _is_launch_plumbing(parent):
            return True
        child = parent  # plumbing only waits on its child: judge what started IT
    return True  # deeper than any launch chain, so read the last one as an owner


def _has_child(proc, all_procs):
    """True iff a live process names `proc` as its parent and was born after it,
    so a recycled pid cannot read as a child."""
    pid = proc.get("ProcessId")
    born = proc.get("CreationDate")
    for p in all_procs:
        if p.get("ParentProcessId") != pid:
            continue
        cd = p.get("CreationDate")
        if born is None or cd is None or cd >= born:
            return True
    return False


# Runs in its own process, because AttachConsole replaces the caller's console.
_CONSOLE_MEMBERS_CODE = """
import ctypes, json, sys
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.FreeConsole()
if not k.AttachConsole(int(sys.argv[1])):
    print(json.dumps({"error": ctypes.get_last_error()}))
    sys.exit()
buf = (ctypes.c_ulong * 256)()
n = k.GetConsoleProcessList(buf, 256)
print(json.dumps({"pids": list(buf[:n]) if 0 < n <= 256 else None, "probe": __import__("os").getpid()}))
"""


def _console_members(pid):
    """The pids attached to `pid`'s console, the probe left out, or None when the
    probe cannot tell. Attaching to a pid that cannot exist fails with error 87
    (measured), which is what makes an empty answer here mean something."""
    try:
        r = subprocess.run([sys.executable, "-c", _CONSOLE_MEMBERS_CODE, str(pid)],
                           capture_output=True, text=True, timeout=30)
        out = json.loads(r.stdout)
        return None if out.get("pids") is None else set(out["pids"]) - {out["probe"]}
    except Exception:  # noqa: BLE001 -- cannot tell is not the same as alone
        return None


def console_is_shared(proc, by_pid):
    """True when another live process shares `proc`'s console, False when it is
    alone, None when the probe cannot tell. A dead pid can stay on the console's
    list, so only pids in this scan's table count. The caller lists a helper only
    on False: one whose console is in use is working, and one it cannot read
    stays off the report rather than read as alone."""
    members = _console_members(proc.get("ProcessId"))
    if members is None:
        return None
    return bool({p for p in members if p != proc.get("ProcessId") and p in by_pid})


_FOREIGN_ROOT_RE = re.compile(r"((?:[A-Za-z]:)?/[^\s\"']*)/core/scripts")


def orphan_is_foreign(cmdline):
    """True iff `cmdline` carries an ABSOLUTE `<root>/core/scripts` whose root
    is NOT this PROJECT_ROOT (g-115-1518). A hook-python orphan rooted in a
    SIBLING Mind install belongs to THAT install's scanner — counting it here
    forms a permanent candidate floor that pins MAX_KILLS_PER_RUN and starves
    reaping of our OWN orphans (canonical g-115-106: 4 of 8 Tier-B orphans were
    sibling-rooted and held the count-gate shut).

    Positive-foreign exclusion by design: relative/ambiguous `core/scripts`
    references (inline `py -c "...sys.path.insert(0, 'core/scripts')..."`) and
    product-process cmdlines carry no absolute foreign root and stay
    candidates. The exclusion removes only the provably-foreign floor.

    Re-applied 2026-07-10 (g-115-1923): the 2026-07-08 restoration (g-115-1807)
    was clobbered by the own-cloud no-baseline reconcile pulling the stale S3
    object over the local-only edit — this version is pushed through
    owncloud_sync.py --file so S3 carries it.
    """
    if not cmdline:
        return False
    norm = cmdline.replace("\\", "/")
    our_root = os.path.normcase(str(PROJECT_ROOT).replace("\\", "/").rstrip("/"))
    for match in _FOREIGN_ROOT_RE.finditer(norm):
        root = os.path.normcase(match.group(1).rstrip("/"))
        if root and root != our_root:
            return True
    return False


def identify_candidates(all_procs, this_agent_registry, all_registries,
                         do_not_kill, thresholds, never_reap=None, spared=None,
                         only_pids=None):
    """Return list of candidate dicts (tier, pid, type, elapsed, reason, cmdline, ...).

    Tier A: this agent's registered jobs past their type-specific lifetime
      AND whose running process identity still matches what was registered.
      We do NOT consult do_not_kill in Tier A — do_not_kill exists to
      protect against Tier B misclassification (OS-level orphan scanning).
      A stale registered job being past lifetime IS the Tier A signal, and
      its own pid will trivially appear in do_not_kill (we registered it);
      gating on that would make Tier A unreachable.
      Tier A DOES skip never_reap: the pids the overlay's protect_hook names
      and the PROTECTED_SIGNATURES matches, which are never candidates
      whatever their age. Before g-115-15203 a registered long-running
      service that the hook protects was listed once past its threshold,
      and `scan --auto-kill` would kill it whenever the candidate count was
      within MAX_KILLS_PER_RUN (kill_candidate does not re-check). When
      spared is a list, each pid skipped this way is appended to it, so the
      report says the protection fired instead of going silent.
    Tier B: OS-level orphans matching known signatures, excluding any pid
      registered by any agent and excluding do_not_kill. With only_pids, just
      those pids are judged: the second reading before a reap.
    """
    never_reap = never_reap or set()
    candidates = []
    by_pid = {p["ProcessId"]: p for p in all_procs if p.get("ProcessId")}
    # do_not_kill already contains every registered PID from every agent
    # (see build_do_not_kill). Do NOT reintroduce a separate `registered_pids`
    # set here — it would duplicate that work and split the single source
    # of truth for "pids we must never treat as orphans."

    # Tier A — scoped to THIS agent's registry only.
    if this_agent_registry is not None:
        agent_name, _pids, jobs = this_agent_registry
        for job in jobs:
            pid = job.get("pid")
            if not pid:
                continue
            proc = by_pid.get(pid)
            if not proc:
                continue  # dead — reconcile_dead handles it, never a kill candidate
            # Identity verification — see _identity_matches docstring.
            if not _identity_matches(proc, job):
                continue
            jtype = (job.get("type") or "default").lower()
            threshold_h = thresholds.get(jtype, thresholds["default"])
            launched_at = job.get("launched_at", "")
            try:
                elapsed_h = (datetime.now() - datetime.fromisoformat(launched_at)).total_seconds() / 3600
            except Exception:
                elapsed_h = None
            if elapsed_h is None or elapsed_h < threshold_h:
                continue
            if pid in never_reap:
                if spared is not None:
                    spared.append(pid)
                continue
            candidates.append({
                "tier": "A-registered",
                "agent": agent_name,
                "job_id": job.get("job_id"),
                "pid": pid,
                "type": jtype,
                "launched_at": launched_at,
                "elapsed_hours": round(elapsed_h, 2),
                "threshold_hours": threshold_h,
                "cmdline": (proc.get("CommandLine") or "")[:240],
                "reason": f"registered {jtype} running {elapsed_h:.1f}h (> {threshold_h}h threshold)",
            })

    # Tier B: unregistered orphans matching known signatures.
    # do_not_kill is the single gate — it already includes all registered
    # PIDs plus ancestors plus protected-signature matches.
    foreign_excluded = 0
    for proc in all_procs:
        pid = proc.get("ProcessId")
        if not pid or pid in do_not_kill:
            continue
        if only_pids is not None and pid not in only_pids:
            continue
        cmdline = proc.get("CommandLine") or ""
        name = proc.get("Name") or ""
        label = classify_orphan(cmdline, name=name)
        if not label:
            continue
        # : an orphan rooted in a SIBLING install is that install's
        # scanner's responsibility — scope it out before any per-label gate so
        # it can neither be reaped from here nor pin the count-gate.
        if orphan_is_foreign(cmdline):
            foreign_excluded += 1
            continue
        # These labels have per-label gates: list ONLY when the parent
        # (claude/bash) is dead. An active hook with a live parent is legitimately
        # running — protect it. Other labels rely on their threshold alone (a
        # stuck long job keeps its parent, so a parent-dead gate would wrongly
        # spare it).
        if label in _PARENT_GATED_LABELS and _parent_is_live(proc, by_pid):
            continue
        if label == _INLINE_PYTHON_LABEL and _has_child(proc, all_procs):
            continue
        age_h = process_age_hours(proc)
        if age_h is None:
            continue
        if age_h * 3600 < MIN_PROCESS_AGE_SECONDS:
            continue  # newborn cooldown
        threshold_h = thresholds.get(label, thresholds["default"])
        if age_h < threshold_h:
            continue
        # Last, because it spawns a process per helper.
        if label == _CONSOLE_HELPER_LABEL and console_is_shared(proc, by_pid) is not False:
            continue
        cd = proc.get("CreationDate")
        candidates.append({
            "tier": "B-orphan",
            "agent": None,
            "job_id": None,
            "pid": pid,
            "type": label,
            "launched_at": cd.isoformat() if cd else None,
            "elapsed_hours": round(age_h, 2),
            "threshold_hours": threshold_h,
            "cmdline": cmdline[:240],
            "reason": f"unregistered {label} running {age_h:.1f}h (> {threshold_h}h threshold)",
        })

    if foreign_excluded:
        log(f"foreign-root orphans scoped out (g-115-1518): {foreign_excluded}")

    return candidates


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------

def _deregister_job(agent_name, job_id):
    """Delegate to background-jobs.py so the canonical atomic write is used.

    Bypasses bash: on Windows, ``subprocess.run(["bash", ...])`` resolved
    WSL bash ahead of Git Bash in PATH, and WSL bash refused absolute
    Windows paths like ``C:/...``. Earlier code also passed ``str(bg_sh)``
    with backslashes, which bash treated as escape sequences (``\\s`` -> ``s``,
    ``\\b`` -> ``b``), routing to a nonexistent ``corescriptsbackground-jobs.sh``.
    Calling the .py directly with ``sys.executable`` sidesteps both layers
    and stays cross-platform. Exit code is now checked so silent 127s
    surface in logs instead of accumulating zombies forever.
    """
    bg_py = CORE_ROOT / "scripts" / "background-jobs.py"
    try:
        env = {**os.environ, "MIND_AGENT": agent_name}
        r = subprocess.run(
            [sys.executable, str(bg_py), "deregister", "--id", job_id],
            env=env, capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0:
            log(f"deregister {agent_name}/{job_id} exit={r.returncode} stderr={r.stderr.strip()[:200]}")
    except Exception as e:
        log(f"deregister {agent_name}/{job_id} failed: {e}")


def reconcile_dead(all_procs, agent_registries):
    """Deregister entries where the tracked process no longer exists OR
    has been recycled to an unrelated process (identity mismatch).

    Without the identity check, recycled-PID entries become invisible:
    Tier A skips them (identity fails) and reconcile keeps them (pid
    alive), and they accumulate in background-jobs.yaml forever."""
    by_pid = {p.get("ProcessId"): p for p in all_procs if p.get("ProcessId")}
    removed = []
    for (agent_name, _pids, jobs) in agent_registries:
        for job in jobs:
            pid = job.get("pid")
            if not pid:
                continue
            proc = by_pid.get(pid)
            reason = None
            if proc is None:
                reason = "pid-dead"
            elif not _identity_matches(proc, job):
                reason = "pid-recycled"
            if reason:
                jid = job.get("job_id")
                _deregister_job(agent_name, jid)
                removed.append((agent_name, jid, job.get("type"), pid, reason))
    return removed


# ---------------------------------------------------------------------------
# Kill execution
# ---------------------------------------------------------------------------

def is_alive(pid):
    """Liveness for post-kill polling: True, False, or None when it cannot tell.

    None never means gone (g-115-14282). This returned `"Y" in out`, so a
    PowerShell probe that failed or timed out on a busy box read as dead, and
    kill_candidate logged 'graceful' for a process that was still running
    (measured 2026-11-05 on a Windows desktop). The PowerShell probe is now only
    the fallback, and only an exact 'Y' or 'N' counts.
    """
    if IS_WINDOWS:
        alive = _win_pid_alive(pid)
        if alive is not None:
            return alive
        out = _ps_run(f"if (Get-CimInstance Win32_Process -Filter 'ProcessId={pid}') {{ 'Y' }} else {{ 'N' }}", timeout=8)
        return {"Y": True, "N": False}.get(out)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists; we may not signal it
    except OSError:
        return None


def kill_candidate(cand, force=True, wait=None, image=None):
    """Kill with graceful-first, then forceful. Returns outcome dict.

    force=False sends the graceful request only: a process still there after
    `wait` seconds (GRACEFUL_KILL_WAIT_SECONDS when None) is left alone,
    outcome "survived". `image` limits the graceful request on Windows to a
    process of that image name.

    DO NOT collapse into a single forceful kill. Graceful taskkill /PID
    (no /F) allows the target to clean up child processes — skipping it
    orphans spawned subshells, file handles on a shared filesystem, and
    control sockets. Only escalate to /F after the 30s grace window expires."""
    pid = cand["pid"]
    wait = GRACEFUL_KILL_WAIT_SECONDS if wait is None else wait
    result = {
        "pid": pid,
        "type": cand.get("type"),
        "tier": cand.get("tier"),
        "cmdline": cand.get("cmdline"),
        "reason": cand.get("reason"),
        "attempted_at": now_iso(),
    }
    # Every exit test below is `is_alive(pid) is False`: an outcome is recorded
    # only for a death that was SEEN. A probe that cannot tell (None) keeps the
    # loop waiting, and ends as "unverified", never as a kill ().
    if IS_WINDOWS:
        try:
            only = ["/FI", f"IMAGENAME eq {image}"] if image else []
            subprocess.run(["taskkill", "/PID", str(pid)] + only, capture_output=True, timeout=15)
        except Exception as e:
            result["graceful_error"] = str(e)
        for _ in range(wait):
            if is_alive(pid) is False:
                result["outcome"] = "graceful"
                return result
            time.sleep(1)
        if not force:
            result["outcome"] = "unverified" if is_alive(pid) is None else "survived"
            return result
        try:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=15)
            # Poll for OS state update — see FORCEFUL_KILL_WAIT_SECONDS docstring.
            # Mirrors the graceful path's wait-for-state pattern; without it
            # an immediate is_alive check races the WMI snapshot and produces
            # false 'failed' outcomes ().
            for _ in range(FORCEFUL_KILL_WAIT_SECONDS):
                if is_alive(pid) is False:
                    result["outcome"] = "forceful"
                    return result
                time.sleep(1)
            result["outcome"] = "unverified" if is_alive(pid) is None else "failed"
        except Exception as e:
            result["outcome"] = "failed"
            result["error"] = str(e)
        return result
    # Unix
    import signal
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception as e:
        result["graceful_error"] = str(e)
    for _ in range(wait):
        if is_alive(pid) is False:
            result["outcome"] = "graceful"
            return result
        time.sleep(1)
    if not force:
        result["outcome"] = "unverified" if is_alive(pid) is None else "survived"
        return result
    try:
        os.kill(pid, signal.SIGKILL)
        # Poll for OS state update — same rationale as Windows path above.
        # SIGKILL is processed immediately by the kernel but parent-side
        # cleanup (zombie reaping, /proc removal) is asynchronous.
        for _ in range(FORCEFUL_KILL_WAIT_SECONDS):
            if is_alive(pid) is False:
                result["outcome"] = "forceful"
                return result
            time.sleep(1)
        result["outcome"] = "unverified" if is_alive(pid) is None else "failed"
    except Exception as e:
        result["outcome"] = "failed"
        result["error"] = str(e)
    return result


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def ensure_log_dir():
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def write_report(candidates, do_not_kill_size, total_procs, degraded=None, spared=0, reaped=0):
    ensure_log_dir()
    entry = {
        "timestamp": now_iso(),
        "total_processes_scanned": total_procs,
        "do_not_kill_size": do_not_kill_size,
        "candidate_count": len(candidates),
        "candidates": candidates,
    }
    if degraded:
        entry["do_not_kill_degraded"] = degraded
    if spared:
        entry["registered_spared"] = spared
    if reaped:
        entry["reaped"] = reaped
    with REPORT_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def append_kill_log(kill_result, do_not_kill_size):
    ensure_log_dir()
    entry = dict(kill_result)
    entry["do_not_kill_size"] = do_not_kill_size
    entry["logged_at"] = now_iso()
    with KILL_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def report_is_fresh():
    if not REPORT_FILE.exists():
        return False
    try:
        mtime = datetime.fromtimestamp(REPORT_FILE.stat().st_mtime)
        return (datetime.now() - mtime).total_seconds() < REPORT_FRESHNESS_HOURS * 3600
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Pretty-print
# ---------------------------------------------------------------------------

def print_report(entry):
    print(f"=== stale-jobs-scan report ({entry['timestamp']}) ===")
    print(f"Scanned {entry['total_processes_scanned']} processes | "
          f"do-not-kill: {entry['do_not_kill_size']} PIDs")
    if entry.get("do_not_kill_degraded"):
        print(f"DO-NOT-KILL SET INCOMPLETE: {entry['do_not_kill_degraded']}")
    if entry.get("registered_spared"):
        print(f"Spared {entry['registered_spared']} registered job(s) past their threshold: "
              f"a protect set names them, so they are never candidates.")
    if entry.get("reaped"):
        print(f"Stopped {entry['reaped']} confident orphan(s) this run; this is what is left.")
    c = entry["candidates"]
    if not c:
        print("No stale candidates.")
        return
    print(f"Candidates ({len(c)}):")
    for cand in c:
        print(f"  [{cand['tier']}] pid={cand['pid']} type={cand['type']} "
              f"elapsed={cand['elapsed_hours']}h (threshold {cand['threshold_hours']}h)")
        cmdline = cand["cmdline"]
        print(f"    cmd: {cmdline[:140]}")
        if cand.get("agent"):
            print(f"    registered under: {cand['agent']} / {cand['job_id']}")


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def _judge(only_pids=None):
    """One reading of the process table: candidates, the do-not-kill set, why that
    set is short, the table's size and the spared count. With only_pids, Tier B
    judges just those pids and Tier A is skipped: the second reading before a reap."""
    cfg = load_config()
    all_procs = get_all_processes()
    all_regs = read_all_agent_registries()
    this_reg = None if only_pids is not None else read_this_agent_registry()
    dnk = build_do_not_kill(all_procs, all_regs)
    hook_pids, degraded = protect_hook_pids(all_procs)
    dnk |= hook_pids
    # Tier A skips these (); see identify_candidates.
    never_reap = hook_pids | {p["ProcessId"] for p in all_procs if p.get("ProcessId")
                              and is_protected_signature(p.get("CommandLine") or "")}
    spared = []
    cands = identify_candidates(all_procs, this_reg, all_regs, dnk, cfg["thresholds"],
                                never_reap=never_reap, spared=spared, only_pids=only_pids)
    return cands, dnk, degraded, len(all_procs), len(spared)


def assess():
    """One scan: judge the table, write and print the report. Returns what a kill
    decision needs: candidates, the do-not-kill set, and why that set is short."""
    cands, dnk, degraded, total, spared = _judge()
    print_report(write_report(cands, len(dnk), total, degraded, spared=spared))
    return cands, dnk, degraded


def cmd_report(args):
    assess()


def cmd_reconcile(args):
    all_procs = get_all_processes()
    regs = read_all_agent_registries()
    removed = reconcile_dead(all_procs, regs)
    if not removed:
        print("No dead or recycled-PID entries found. Registries clean.")
        return
    print(f"Reconciled {len(removed)} entries:")
    for (agent, jid, jtype, pid, reason) in removed:
        print(f"  {agent}: {jid} (type={jtype}, pid={pid}, reason={reason})")


def cmd_scan(args):
    cands, dnk, degraded = assess()

    if not args.auto_kill:
        return
    if degraded:
        log(f"do-not-kill set incomplete ({degraded}). Not killing.")
        return
    cands = [c for c in cands if c["type"] not in REPORT_ONLY_LABELS]
    # Safety gates
    if not report_is_fresh():
        # This shouldn't happen — we just wrote a report — but guard anyway
        log(f"report freshness precondition not met (<{REPORT_FRESHNESS_HOURS}h). Not killing.")
        return
    if not cands:
        return
    if len(cands) > MAX_KILLS_PER_RUN:
        log(f"{len(cands)} candidates exceeds MAX_KILLS_PER_RUN={MAX_KILLS_PER_RUN}. "
            f"Report-only — manual review required.")
        return
    print(f"\nAuto-kill engaged. Killing {len(cands)} candidate(s):")
    for cand in cands:
        result = kill_candidate(cand)
        append_kill_log(result, len(dnk))
        print(f"  pid={cand['pid']} ({cand['type']}) -> {result.get('outcome', '?')}")


def _same_process_now(cand):
    """The last look before one stop: True only when the pid still holds the image
    its label expects and the start time the readings saw. Every other answer, a
    probe that failed included, is False. The stops of a run go one after another
    and each can wait CONFIDENT_KILL_WAIT_SECONDS, so the second reading is old by
    the time the later ones are sent."""
    image = _CONFIDENT_IMAGE.get(cand.get("type"))
    if not (IS_WINDOWS and image and cand.get("launched_at")):
        return False
    out = _ps_run("Get-CimInstance Win32_Process -Filter 'ProcessId=%d' | ForEach-Object "
                  "{ $_.Name + '|' + $_.CreationDate.ToString('o') }" % int(cand["pid"]),
                  timeout=15)
    name, _, born = out.partition("|")
    born = _parse_creation_date(born.strip())
    return (born is not None and name.strip().lower() == image.lower()
            and born.isoformat() == cand["launched_at"])


def cmd_reap_orphans(args):
    """Report, then stop the confident orphans (CONFIDENT_ORPHAN_LABELS).

    The stop is decided on a SECOND reading of the process table, taken after the
    report. A candidate is stopped only when that reading lists it again with the
    same pid, start time and label: every gate runs twice (parent gone, age, the
    do-not-kill set, the console probe), and a pid the system reused in between
    is refused. The oldest MAX_CONFIDENT_KILLS_PER_RUN go first and the rest
    wait for the next run. Each stop then looks once more at its own pid
    (_same_process_now) and names the expected image in the request, which is the
    graceful one only. When anything
    was stopped, a second report record holds what is left, so the latest record
    describes the box as this run left it.
    """
    cands, dnk, degraded, total, spared = _judge()
    print_report(write_report(cands, len(dnk), total, degraded, spared=spared))
    confident = sorted((c for c in cands if c["type"] in CONFIDENT_ORPHAN_LABELS
                        and c.get("tier") == "B-orphan"),
                       key=lambda c: c.get("launched_at") or "")
    if not confident:
        return
    if degraded:
        log(f"do-not-kill set incomplete ({degraded}). Not stopping anything.")
        return
    chosen = confident[:MAX_CONFIDENT_KILLS_PER_RUN]
    again, dnk2, degraded2, _total, _spared = _judge(only_pids={c["pid"] for c in chosen})
    if degraded2:
        log(f"do-not-kill set incomplete on the second reading ({degraded2}). "
            f"Not stopping anything.")
        return
    same = {(c["pid"], c.get("launched_at"), c["type"]) for c in again}
    print(f"\nStopping up to {len(chosen)} of {len(confident)} confident orphan(s):")
    gone = set()
    for cand in chosen:
        if (cand["pid"], cand.get("launched_at"), cand["type"]) not in same:
            print(f"  pid={cand['pid']} ({cand['type']}) -> left: the second reading "
                  f"does not list it")
            continue
        if not _same_process_now(cand):
            print(f"  pid={cand['pid']} ({cand['type']}) -> left: it is no longer the "
                  f"process the two readings saw")
            continue
        result = kill_candidate(cand, force=False, wait=CONFIDENT_KILL_WAIT_SECONDS,
                                image=_CONFIDENT_IMAGE.get(cand["type"]))
        result["lane"] = "reap-orphans"
        try:
            append_kill_log(result, len(dnk2))
        except Exception as e:      # the request is sent: say so, and go on to the rest
            log(f"kill log not written ({e}): {json.dumps(result)}")
        print(f"  pid={cand['pid']} ({cand['type']}) -> {result.get('outcome', '?')}")
        if result.get("outcome") == "graceful":
            gone.add(cand["pid"])
    if gone:
        left = [c for c in cands if c["pid"] not in gone]
        print()
        print_report(write_report(left, len(dnk), total - len(gone), degraded,
                                  spared=spared, reaped=len(gone)))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(description="Stale background-process scanner")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("report", help="Dry-run (default): identify candidates, write report, no kill")
    sub.add_parser("reconcile", help="Deregister dead-PID entries from every agent's registry")
    scan = sub.add_parser("scan", help="Scan and optionally kill (with --auto-kill)")
    scan.add_argument("--auto-kill", action="store_true",
                      help="Kill candidates (gated by config flag + report freshness + caps)")
    sub.add_parser("reap-orphans",
                   help="Report, then stop the confident orphans a second reading still lists")
    return p


DISPATCH = {"report": cmd_report, "reconcile": cmd_reconcile, "scan": cmd_scan,
            "reap-orphans": cmd_reap_orphans}


def main():
    parser = build_parser()
    args = parser.parse_args()
    cmd = args.command or "report"
    fn = DISPATCH.get(cmd)
    if fn is None:
        parser.error(f"Unknown command: {cmd}")
    if not hasattr(args, "auto_kill"):
        args.auto_kill = False
    fn(args)


if __name__ == "__main__":
    main()
