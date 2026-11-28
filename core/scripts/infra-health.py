#!/usr/bin/env python3
"""Infrastructure health check and tracking.

Probes infrastructure components and records results in world/infra-health.yaml.
All shell scripts are thin wrappers around this.

Components are defined dynamically in world/infra-health.yaml. Domain-specific
probe scripts live in world/scripts/probe-{component}.sh and are discovered
automatically when a check is requested.
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# Ensure stdout/stderr handle unicode on all platforms (Windows cp1252 fix)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import AGENT_DIR, PROJECT_ROOT, WORLD_DIR, resolve_file_path
from _fileops import locked_modify_yaml, locked_append_jsonl
from _world_config import load_world_config as _load_world_config
HEALTH_FILE = WORLD_DIR / "infra-health.yaml"
RETIRED_ARCHIVE_FILE = WORLD_DIR / "infra-health-retired.jsonl"
ASPIRATIONS_CONFIG = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"


# ---------------------------------------------------------------------------
# YAML I/O
# ---------------------------------------------------------------------------

def load_health():
    """Lock-less read of world/infra-health.yaml. Returns dict or empty structure.

    READ-ONLY consumers only (cmd_status, cmd_stale, cmd_list, cmd_failing_streak).
    Writers MUST use locked_modify_yaml — see g-248-19 / rb-family locked-RMW
    pattern. An unlocked read-then-write sequence (the previous
    load_health → record_result → save_health flow) loses concurrent updates:
    two agents probing different components both read the same baseline,
    and the second write clobbers the first. Same bug class as g-240-52's
    team-state fix. The fix is the same shape: one lock guards the whole
    read-modify-write window.
    """
    if not HEALTH_FILE.exists():
        return {"components": {}}
    with open(HEALTH_FILE, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if data else {"components": {}}


def _blank_component():
    return {
        "last_success": None,
        "last_failure": None,
        "last_failure_reason": None,
        "consecutive_failures": 0,
        "streak_started_at": None,
        "session_last_checked": None,
    }


# ---------------------------------------------------------------------------
# Credential helper
# ---------------------------------------------------------------------------

# Cache parsed .env.local — read once, reused across all get_credential() calls.
# Avoids spawning multiple bash subprocesses (which timeout on Windows due to
# slow bash startup in Python subprocess).
_ENV_CACHE = None


def _load_env_file():
    """Parse .env.local directly. Returns dict of KEY=VALUE pairs."""
    global _ENV_CACHE
    if _ENV_CACHE is not None:
        return _ENV_CACHE

    _ENV_CACHE = {}
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return _ENV_CACHE

    with open(env_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    _ENV_CACHE[k] = v
    return _ENV_CACHE


def get_credential(key):
    """Load a credential from .env.local. Returns value or None.

    Reads the file directly instead of spawning bash subprocesses,
    which avoids Windows-specific timeout issues where bash startup
    in Python subprocess takes >10s and causes all probes to report
    'no_credentials' despite credentials being configured.
    """
    env = _load_env_file()
    value = env.get(key)
    return value if value else None


# ---------------------------------------------------------------------------
# Plugin probe discovery
# ---------------------------------------------------------------------------

def _find_probe_script(component):
    """Check if world/scripts/probe-{component}.sh exists. Returns Path or None."""
    script = WORLD_DIR / "scripts" / f"probe-{component}.sh"
    if script.exists():
        return script
    return None


def _load_probe_aliases():
    """Return the probe-stem -> canonical-component alias map (WORLD overlay).

    Some probe scripts record their result under a canonical component name that
    differs from their filename stem, because the script body hardcodes
    ``infra-health.sh record <canonical>``. Without an alias,
    _discover_probe_components would derive the STEM as its own component — a
    stale SHADOW duplicating the canonical one. g-115-2768: probe-widget-prod.sh
    records under ``widget`` (per the g-115-151 recurring), but its stem
    otherwise yielded a ``widget-prod`` shadow.

    Lives in world/config/infra-health-probe-aliases.yaml (key: ``probe_aliases``)
    so the domain-specific component names stay OUT of this framework script — the
    same world-overlay pattern as _load_component_categories. Empty dict when the
    overlay is missing/malformed, so discovery is unchanged where no alias is set.
    """
    overlay = _load_world_config(
        "infra-health-probe-aliases",
        default={"probe_aliases": {}},
    )
    aliases = overlay.get("probe_aliases") or {}
    return aliases if isinstance(aliases, dict) else {}


def _load_probe_excludes():
    """Return the probe-script names that answer a different contract (WORLD overlay).

    A script named ``probe-<name>.sh`` is an infra-health probe only if it obeys
    this file's contract: exit 0 AND a JSON object on stdout (see _run_probe_script).
    A precondition probe, whose exit code is the verdict and whose stdout is prose,
    shares the filename namespace. Enrolled by filename it recorded status=failed
    ("invalid JSON") on every healthy run, so last_success stayed null while its
    streak walked to the owner alert about a check that worked (rb-7783). When its
    answer is a fact about the box that runs it, a world-shared component record
    was wrong even for valid JSON: it would flap with whichever box probed last.

    ``probe_exclude`` in world/config/infra-health-probe-aliases.yaml lists the
    ``<name>`` (the part after ``probe-``, before any alias) of each such script.
    Preferred form is a mapping ``<name>: <reason>`` so every exclusion carries its
    reason; a plain list is accepted. The names live in the overlay so
    deployment-specific script names stay out of this framework script, the same
    pattern as _load_probe_aliases. Empty set when the overlay or the key is
    missing or malformed, so discovery is unchanged where nothing is excluded.
    Honored by _discover_probe_components and probe_component. (g-249-58.)
    """
    overlay = _load_world_config(
        "infra-health-probe-aliases",
        default={"probe_aliases": {}},
    )
    excluded = overlay.get("probe_exclude") or {}
    if not isinstance(excluded, (dict, list)):
        return set()
    return {name for name in excluded if isinstance(name, str) and name}


def _load_monitor_probe_stems():
    """Return the script stems registered as MONITOR probes (excluded from discovery).

    Two incompatible probe contracts shared one filename namespace with no
    arbitration between them:

      infra-health (this file, see _run_probe_script): a probe must exit 0 AND
        print parseable JSON on stdout, else the component records status=failed.
      monitor-probes (core/config/monitor-probes.yaml, verbatim): "a script that
        exits 0 when clean and NON-ZERO when it trips; its combined stdout+stderr
        is captured as the trip evidence" — free text BY DESIGN, because the text
        IS the evidence a human reads.

    So a monitor probe obeying its OWN contract prints prose on a clean run, and
    this file parsed that prose as invalid JSON. Enrollment was by FILENAME
    through a bare glob with no opt-out, so such a probe was force-enrolled and
    recorded FAILED on every healthy run: last_success could never leave null --
    not a flake but a structural impossibility -- while the streak walked toward
    the consecutive_failures=3 owner alert about a component that was working.
    Measured 2026-09-21: the stored failure reason contained the probe's own
    word "CLEAN".

    REGISTRATION IS THE DISCRIMINATOR, NOT THE FILENAME. A script listed in the
    registry's `probes:` block has declared which contract it obeys, so excluding
    exactly that set fixes the CLASS: no future monitor probe can be
    force-enrolled whatever it is named, and no naming taboo has to be remembered
    by the next author. The rejected alternative was renaming the probe out of
    the `probe-*.sh` namespace, which repairs one instance and leaves the trap
    armed.

    Returns an empty set when the registry is missing or malformed, so discovery
    is unchanged wherever no monitor probe is registered. (g-249-48.)
    """
    registry = PROJECT_ROOT / "core" / "config" / "monitor-probes.yaml"
    try:
        import yaml
        with open(registry, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except Exception:
        return set()
    if not isinstance(data, dict):
        return set()
    stems = set()
    for entry in data.get("probes") or []:
        if not isinstance(entry, dict):
            continue
        script = entry.get("script")
        if isinstance(script, str) and script.strip():
            stems.add(Path(script.strip()).stem)
    return stems


def _discover_probe_components():
    """Glob world/scripts/probe-*.sh and return the set of component names.

    Component name is the script stem after the 'probe-' prefix, then normalized
    through the probe-alias overlay (see _load_probe_aliases):
        world/scripts/probe-bridge.sh      -> 'bridge'
        world/scripts/probe-widget-prod.sh -> 'widget' (aliased; the script
                                              records under 'widget', g-115-2768)

    Returns a set of strings; empty set when world/scripts/ is missing.
    rb-506 application: probe-script existence is the SSOT for which
    components exist; YAML-registration becomes a reflection of reality
    rather than a drift-prone manual list. The alias keeps discovery agreeing
    with the name a probe script records under, so no shadow component is derived.

    SCOPED (g-249-48): the SSOT is the existence of an INFRA-HEALTH probe, not of
    any file matching the glob. A script registered in core/config/monitor-probes.yaml
    obeys the incompatible monitor-probe contract and is skipped here — see
    _load_monitor_probe_stems for why enrollment by filename recorded healthy
    components as failed. The overlay's probe_exclude list scopes the set the same
    way for scripts that answer a precondition contract instead (g-249-58, see
    _load_probe_excludes).
    """
    probe_dir = WORLD_DIR / "scripts"
    if not probe_dir.is_dir():
        return set()
    aliases = _load_probe_aliases()
    monitor_stems = _load_monitor_probe_stems()
    excluded = _load_probe_excludes()
    discovered = set()
    for script in probe_dir.glob("probe-*.sh"):
        stem = script.stem
        if stem in monitor_stems:
            # Registered MONITOR probe: exits non-zero to TRIP and reports its
            # evidence as prose, so this file's exit-0-plus-JSON contract would
            # record every CLEAN run as failed (, see
            # _load_monitor_probe_stems).
            continue
        if stem.startswith("probe-"):
            name = stem[len("probe-"):]
            # Listed under probe_exclude: it answers a precondition contract,
            # and enrolling it would record its prose as invalid JSON ().
            if name and name not in excluded:
                discovered.add(aliases.get(name, name))
    return discovered


def _find_bash():
    """Find a bash binary that can handle Windows absolute paths.

    On Windows, Python may find MSYS2 bash (Git/usr/bin/bash.EXE) which
    cannot resolve Windows paths like C:/Users/... passed as arguments.
    Git Bash (Git/bin/bash.exe) handles both Windows and POSIX paths.
    Prefer bin/bash.exe when available; fall back to PATH bash on non-Windows.
    """
    if sys.platform == "win32":
        for candidate in [
            Path("C:/Program Files/Git/bin/bash.exe"),
            Path("C:/Program Files (x86)/Git/bin/bash.exe"),
        ]:
            if candidate.exists():
                return str(candidate)
    return "bash"


_BASH_CMD = _find_bash()


def _probe_timeout_seconds(script_path, default=30):
    """Per-probe subprocess timeout (seconds), optionally overridden in the
    probe script's header.

    The default 30s budget fits a single-target probe. A probe that
    legitimately needs longer -- e.g. an end-to-end rollup that composes
    several sub-probes in parallel (the slowest sub-probe sets the floor) --
    may declare a larger budget in its header:

        # infra-health-timeout-seconds: 60

    Bounded to [1, 120] so a typo cannot hang the loop. An absent or malformed
    directive falls back to `default`. Header-only scan (first 30 lines) keeps
    it cheap. Plain string parse (no `re` import).
    """
    marker = "infra-health-timeout-seconds:"
    try:
        with open(script_path, "r", encoding="utf-8") as f:
            for _ in range(30):
                line = f.readline()
                if not line:
                    break
                s = line.strip()
                if s.startswith("#") and marker in s:
                    tail = s.split(marker, 1)[1].split()
                    if tail and tail[0].isdigit():
                        return max(1, min(120, int(tail[0])))
    except Exception:
        pass
    return default


def _run_probe_script(script_path, component):
    """Run a domain-specific probe script and parse its JSON output.

    The script should output a JSON object with at least a "status" field.
    Valid status values: "ok", "failed", "no_credentials", "provisionable".
    """
    timeout_s = _probe_timeout_seconds(script_path)
    start = time.time()
    try:
        result = subprocess.run(
            [_BASH_CMD, str(script_path)],  # str() — Git Bash handles Windows paths
            cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=timeout_s,
        )
        latency_ms = int((time.time() - start) * 1000)

        if result.returncode == 0 and result.stdout.strip():
            try:
                probe_result = json.loads(result.stdout.strip())
                if "latency_ms" not in probe_result:
                    probe_result["latency_ms"] = latency_ms
                return probe_result
            except json.JSONDecodeError:
                return {
                    "status": "failed",
                    "error": f"Probe script returned invalid JSON: {result.stdout.strip()[:200]}",
                    "latency_ms": latency_ms,
                }

        # Exit code 2 = no_target convention: probe ran successfully but had
        # nothing to probe right now (e.g., widget-prod has no game-server EC2
        # running). DO NOT record this as a failure — there's no failure to
        # report. Documented in world/scripts/probe-widget-prod.sh header.
        # Without this, every probe firing while no game-server is up was
        # being recorded as "exit code 2" failure, accumulating spurious
        # consecutive_failures and triggering streak-widget-prod alerts
        # (user-reported 2026-05-05).
        if result.returncode == 2:
            summary = result.stdout.strip()[:200] or result.stderr.strip()[:200] or "no probe target"
            return {"status": "no_target", "summary": summary, "latency_ms": latency_ms}

        error = result.stderr.strip()[:200] or result.stdout.strip()[:200] or f"exit code {result.returncode}"
        return {"status": "failed", "error": error, "latency_ms": latency_ms}

    except subprocess.TimeoutExpired:
        return {"status": "failed", "error": f"Probe script timed out ({timeout_s}s)"}
    except FileNotFoundError:
        return {"status": "failed", "error": "bash command not found"}


def probe_component(component):
    """Probe a component using its plugin script, or return no_probe if none exists."""
    if component in _load_probe_excludes():
        # The script exists but answers another contract (see _load_probe_excludes).
        # check-all also probes every component already stored in the health file,
        # so excluding it from discovery alone would leave a stored record failing.
        return {
            "status": "no_probe",
            "error": (f"probe-{component}.sh answers another contract (listed under "
                      "probe_exclude in the probe overlay); it is not a component probe."),
        }
    script = _find_probe_script(component)
    if script:
        return _run_probe_script(script, component)

    return {
        "status": "no_probe",
        "error": ("No probe defined for component. Add probe via world/scripts/ or domain conventions. "
                  "The error check after a deploy or remote call is: bash core/scripts/infra-health.sh error-check"),
    }


# ---------------------------------------------------------------------------
# The error check (the error-response rule's action)
# ---------------------------------------------------------------------------

#: How long the configured error check may run (seconds).
ERROR_CHECK_TIMEOUT_S = 120


def _error_check_config():
    """The bound agent's ``error_check`` section (agents/<agent>/infra-health.yaml), or None
    when the file, the section or its ``script`` is missing."""
    if AGENT_DIR is None:
        return None
    try:
        data = yaml.safe_load((AGENT_DIR / "infra-health.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    cfg = data.get("error_check") if isinstance(data, dict) else None
    if not isinstance(cfg, dict) or not str(cfg.get("script") or "").strip():
        return None
    return cfg


def run_error_check():
    """Run the configured error check with its ``check_args``; its output goes straight to
    stdout. Returns its exit code (0 when nothing is configured)."""
    cfg = _error_check_config()
    if cfg is None:
        print("error check: none configured (no error_check script in "
              "agents/<agent>/infra-health.yaml); nothing to run.")
        return 0
    name = str(cfg["script"]).strip()
    argv = shlex.split(str(cfg.get("check_args") or ""))
    sys.stdout.flush()
    try:
        rc = subprocess.run([_BASH_CMD, str(resolve_file_path(name)), *argv],
                            cwd=str(PROJECT_ROOT), timeout=ERROR_CHECK_TIMEOUT_S).returncode
    except subprocess.TimeoutExpired:
        print(f"error check: {name} timed out after {ERROR_CHECK_TIMEOUT_S}s")
        return 2
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error check: {name} could not run: {exc}")
        return 2
    print(f"error check: {name} exited {rc}")
    return rc


def _means_error_check(component):
    """True when ``check <component>`` names the error check, not a component: the name starts
    with "error" once case and separators are dropped, and no probe script answers it.

    Measured 2026-11-27: sessions looking for the error-response rule's action ran ``check
    error_check`` and its spellings (error-response, error_alerts, errorcheck, ...), and each
    one auto-created a component that no probe can ever answer in the shared health file."""
    folded = "".join(ch for ch in component.lower() if ch.isalnum())
    return folded.startswith("error") and _find_probe_script(component) is None


# ---------------------------------------------------------------------------
# Result recording
# ---------------------------------------------------------------------------

def record_result(data, component, result):
    """Update infra-health.yaml for a component based on probe result."""
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    components = data.setdefault("components", {})
    entry = components.setdefault(component, _blank_component())

    entry["session_last_checked"] = _get_session_number()

    if result["status"] == "ok":
        entry["last_success"] = now
        entry["last_failure"] = None
        entry["last_failure_reason"] = None
        entry["consecutive_failures"] = 0
        entry["streak_started_at"] = None  # down-episode ended ()
    elif result["status"] in ("failed", "provisionable"):
        prev_consecutive = entry.get("consecutive_failures") or 0
        entry["last_failure"] = now
        entry["last_failure_reason"] = result.get("error", "unknown")
        entry["consecutive_failures"] = prev_consecutive + 1
        # : stamp the down-episode start on the 0->1 transition and
        # preserve it while the streak climbs, so per-episode alert dedup can
        # key on a stable identifier instead of the per-probe last_failure.
        if prev_consecutive == 0:
            entry["streak_started_at"] = now
    # "no_credentials" / "no_probe" / "no_target" — don't update success/failure,
    # just mark checked. "no_target" means the probe ran successfully but had
    # nothing to probe (e.g., widget-prod has no game-server EC2 running right
    # now). The probe-script convention is: exit code 2 from the script → harness
    # classifies as no_target. Documented in world/scripts/probe-widget-prod.sh.


def _get_session_number():
    """Read session number from aspirations-meta.json."""
    meta_file = WORLD_DIR / "aspirations-meta.json"
    if meta_file.exists():
        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                meta = json.load(f)
            return meta.get("session_count", 0)
        except (json.JSONDecodeError, OSError):
            pass
    return None


# ---------------------------------------------------------------------------
# Component discovery
# ---------------------------------------------------------------------------

def _get_known_components():
    """Get the list of known components from world/infra-health.yaml.

    Returns the keys under 'components:' in the health file. If the file
    doesn't exist or has no components, returns an empty list.
    """
    data = load_health()
    return list(data.get("components", {}).keys())


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def cmd_check(args):
    """Probe a single component.

    Checking a component that isn't in infra-health.yaml auto-creates its entry.
    This is intentional — probing implies caring about the component.

    Concurrency (g-248-19, rb-family locked-RMW): probe runs OUTSIDE the lock
    (subprocess, up to 30s); only the record-result write is locked. Previous
    flow used unlocked load → mutate → save: two agents probing different
    components both read the same baseline, second write clobbered first.
    """
    component = args.component
    if _means_error_check(component):
        print(f"infra-health: '{component}' is not a component; running the error check "
              "(next time: bash core/scripts/infra-health.sh error-check)", file=sys.stderr)
        sys.exit(run_error_check())
    result = probe_component(component)
    result["component"] = component

    def _modifier(data):
        if data is None:
            data = {}
        record_result(data, component, result)
        return data

    locked_modify_yaml(HEALTH_FILE, _modifier, initial={"components": {}})
    print(json.dumps(result, ensure_ascii=False))


def cmd_check_all(args):
    """Probe all known components.

    Component set = union of YAML-registered (world/infra-health.yaml
    'components:' keys) and auto-discovered (world/scripts/probe-*.sh).
    Auto-discovery (rb-506) makes probe-script existence the SSOT and
    eliminates manual registration drift — new probe scripts are picked
    up without yaml updates; record_result auto-creates the entry on
    first probe via setdefault.

    Concurrency (g-248-19): same separation as cmd_check — probes run outside
    the lock (23+ components × up to 30s each = holding the lock for minutes
    would block every other writer). All results are batched into a single
    locked modifier that updates each component atomically.
    """
    # Lock-less enumeration of component list — probe targets, not write target.
    data = load_health()
    registered = set(data.get("components", {}).keys())
    discovered = _discover_probe_components()
    components = sorted(registered | discovered)
    results = []

    for component in components:
        result = probe_component(component)
        result["component"] = component
        results.append(result)

    # Single locked RMW applies all results atomically.
    def _modifier(data):
        if data is None:
            data = {}
        for result in results:
            record_result(data, result["component"], result)
        return data

    locked_modify_yaml(HEALTH_FILE, _modifier, initial={"components": {}})
    print(json.dumps(results, ensure_ascii=False))


def _load_status_staleness_hours():
    """Staleness threshold (hours) for the cmd_status annotation.

    A stored component value whose most-recent recorded result is older than
    this many hours is flagged stale=true so a consumer does not misread the
    last reading as the CURRENT state (the 2026-05-25 false roblox-down-10-days
    alarm; structuralizes guard-647). Fail-open default 6.0 — a config read
    failure must never break `status`. Tunable via core/config/aspirations.yaml
    infra_health.status_staleness_hours.
    """
    hours = 6.0
    try:
        if ASPIRATIONS_CONFIG.exists():
            with open(ASPIRATIONS_CONFIG, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            ih = cfg.get("infra_health") or {}
            hours = float(ih.get("status_staleness_hours", hours))
    except Exception:
        pass
    return hours


def _component_staleness(entry, threshold_hours, now=None):
    """Return (is_stale, last_check_iso, hours_ago) for a component entry.

    last_check = the most recent of last_success / last_failure — the last time
    a probe actually recorded a result (no_credentials / no_probe / no_target
    update only session_last_checked, never a timestamp, so they cannot make a
    value look fresh). A component whose last recorded result is older than
    threshold_hours is STALE: its stored consecutive_failures / last_failure
    must NOT be read as the CURRENT state (guard-647).

    None / malformed timestamps are skipped, never crashed on (guard-420
    None-guard before datetime arithmetic + guard-514 safe-getter on persisted
    values): a component that never recorded a result returns (True, None, None)
    — no current reading exists, so it is stale by definition.
    """
    if now is None:
        now = datetime.now()
    candidates = []
    if isinstance(entry, dict):
        for field in ("last_success", "last_failure"):
            val = entry.get(field)
            if not val:
                continue  # guard-420: None-guard before datetime arithmetic
            try:
                candidates.append(datetime.fromisoformat(val))
            except (ValueError, TypeError):
                continue  # guard-514: malformed persisted timestamp -> skip
    if not candidates:
        return True, None, None
    last_dt = max(candidates)
    hours_ago = round((now - last_dt).total_seconds() / 3600, 1)
    return (hours_ago > threshold_hours), last_dt.strftime("%Y-%m-%dT%H:%M:%S"), hours_ago


def cmd_status(args):
    """Read current health state.

    g-318-17: each component is annotated with a staleness guard so a stored
    value older than infra_health.status_staleness_hours reports stale=true
    (plus last_check + staleness_hours_ago) instead of presenting its last
    reading as the current state (guard-647). Annotation is additive and
    read-only — it is never written back to infra-health.yaml.
    """
    data = load_health()
    threshold = _load_status_staleness_hours()
    now = datetime.now()
    for entry in (data.get("components") or {}).values():
        if not isinstance(entry, dict):
            continue
        is_stale, last_check, hours_ago = _component_staleness(entry, threshold, now)
        entry["stale"] = is_stale
        entry["last_check"] = last_check
        entry["staleness_hours_ago"] = hours_ago
    data["staleness_threshold_hours"] = threshold
    print(json.dumps(data, ensure_ascii=False, default=str))


def cmd_record(args):
    """Record a goal-execution outcome against a component without probing.

    Decoupled from cmd_check: probing measures component health NOW; record
    stores the outcome a goal just observed. A goal may succeed against a
    cached or degraded component — don't conflate the two signals.
    Referenced by world/conventions/post-execution.md Step 1.

    Concurrency (g-248-19): locked RMW, no external probe — lock window is
    just the dict mutation.
    """
    component = args.component
    # Synthesize a result dict matching record_result's expected schema.
    # success → status=ok (bumps last_success, clears failure fields)
    # failure → status=failed (bumps last_failure, increments consecutive_failures)
    if args.result == "success":
        result = {"status": "ok", "component": component, "summary": args.summary}
    else:
        result = {"status": "failed", "component": component, "error": args.summary}

    def _modifier(data):
        if data is None:
            data = {}
        record_result(data, component, result)
        return data

    locked_modify_yaml(HEALTH_FILE, _modifier, initial={"components": {}})
    print(json.dumps({"recorded": component, "result": args.result, "summary": args.summary}, ensure_ascii=False))


def cmd_stale(args):
    """List components not checked within N hours."""
    hours = args.hours
    data = load_health()
    cutoff = datetime.now() - timedelta(hours=hours)
    stale = []

    for component in data.get("components", {}).keys():
        entry = data.get("components", {}).get(component, _blank_component())
        last_success = entry.get("last_success")
        if last_success is None:
            stale.append({"component": component, "reason": "never checked"})
        else:
            try:
                last_dt = datetime.fromisoformat(last_success)
                if last_dt < cutoff:
                    stale.append({
                        "component": component,
                        "reason": f"last success {last_success}",
                        "hours_ago": round((datetime.now() - last_dt).total_seconds() / 3600, 1),
                    })
            except ValueError:
                stale.append({"component": component, "reason": f"unparseable timestamp: {last_success}"})

    print(json.dumps(stale, ensure_ascii=False))


def cmd_list(args):
    """List all known components from world/infra-health.yaml."""
    components = _get_known_components()
    for c in components:
        script = _find_probe_script(c)
        probe_status = "probe: " + str(script) if script else "no probe"
        print(f"  {c} ({probe_status})")
    if not components:
        print("  (no components defined in world/infra-health.yaml)")


# ---------------------------------------------------------------------------
# Failing-streak alert () + WM known_blocker sync ()
# ---------------------------------------------------------------------------

def _load_component_categories():
    """Return component_categories mapping for infra-health alerts.

    Resolution order (per 2026-05-18 packaging plan Phase 2.7):
      1. `world/config/infra-health-categories.yaml` (key: component_categories)
         — host-deployment overlay, populated by domain operators.
      2. Legacy `infra_health.component_categories` in core/config/aspirations.yaml
         — back-compat for one cycle (core now ships an empty dict).

    Empty dict on missing/unreadable config — gate degrades to "blocker filed
    without affected_categories" which is harmless to goal-selector (the
    blocker still surfaces in WM but doesn't suppress any goals).
    """
    # Tier 1: world overlay (preferred). Module-level import: any failure
    # here would have crashed at infra-health.py import time, not silently
    # at first call (fresh-eyes review MEDIUM M2, 2026-05-18).
    overlay = _load_world_config(
        "infra-health-categories",
        default={"component_categories": {}},
    )
    cats = overlay.get("component_categories") or {}
    if isinstance(cats, dict) and cats:
        return cats

    # Tier 2: legacy core/config/aspirations.yaml (back-compat for one cycle).
    try:
        if ASPIRATIONS_CONFIG.exists():
            with open(ASPIRATIONS_CONFIG, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            ih = cfg.get("infra_health") or {}
            cats = ih.get("component_categories") or {}
            if isinstance(cats, dict):
                return cats
    except Exception:
        pass
    return {}


def _sync_known_blockers(alerts):
    """: sync streak-* known_blocker entries into per-agent WM.

    Atomic read-modify-write via wm.py module functions under wm.wm_lock().
    Replaces the prior wm-read.sh + wm-set.sh subprocess pair, which had a
    race window between subprocess invocations: two concurrent infra-health
    runs (or one infra-health concurrent with any other wm-set writer) could
    both read the same baseline, compute their preserved lists independently,
    and the second writer clobber non-streak entries the first writer wrote.
    Single locked RMW closes the window. Fix per g-001-239 fresh-eyes finding;
    sister fix to g-001-237 (sig-004-auto-detect race).

    For each alerting component:
      - blocker_id = streak-<component>
      - affected_categories from component_categories config
      - resolution = null (active blocker)

    Removes any pre-existing streak-* entries before re-adding — single sync
    pass = idempotent. Recovery is automatic: when a component drops below
    threshold (no longer in alerts list), its streak-* entry is not re-added
    and is therefore cleared.

    Fail-open: any read or write failure logs to stderr and returns. The
    streak-alert JSON output remains the primary signal; the WM sync is an
    additive observability layer.
    """
    try:
        # Lazy import — wm.py is sibling script_root, AGENT_DIR resolution
        # only succeeds when MIND_AGENT is set in env. Importing at module
        # top would crash any infra-health invocation lacking the env var
        # (sometimes intentional, e.g., cross-agent diagnostic probes).
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import wm  # type: ignore
    except Exception as e:
        print(f"[infra-health] WARN: wm module import failed ({e}) — skipping known_blocker sync",
              file=sys.stderr)
        return

    component_categories = _load_component_categories()

    try:
        with wm.wm_lock():
            data = wm.read_wm()
            if not data:
                print("[infra-health] WARN: working memory not initialized — skipping known_blocker sync",
                      file=sys.stderr)
                return
            parent, key, _is_top = wm.resolve_slot(data, "known_blockers")
            if parent is None:
                print("[infra-health] WARN: known_blockers slot unresolvable — skipping sync",
                      file=sys.stderr)
                return
            existing = parent.get(key) or []
            if not isinstance(existing, list):
                existing = []

            # Drop pre-existing streak-* entries (we re-derive from current alerts).
            def _is_streak(b):
                return (isinstance(b, dict) and isinstance(b.get("blocker_id"), str)
                        and b["blocker_id"].startswith("streak-"))

            # Carry first-detection time across re-derivation ().
            # These entries are rebuilt from scratch on every sync, so stamping
            # detected_at=now below would reset the age on each run and the
            # blocker could never grow old enough for the aged-blocker recheck
            # (blocker-recheck.py) or the proactive user escalation to fire --
            # permanently young instead of permanently ageless, but equally
            # unreachable. Preserve the ORIGINAL stamp keyed by blocker_id;
            # only a genuinely new streak gets `now`.
            prior_detected = {
                b["blocker_id"]: b.get("detected_at")
                for b in existing if _is_streak(b) and b.get("detected_at")
            }

            preserved = [b for b in existing if not _is_streak(b)]

            session_no = _get_session_number()
            _now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            for alert in alerts:
                component = alert.get("component")
                if not component:
                    continue
                preserved.append({
                    "blocker_id": f"streak-{component}",
                    # Field name MUST be `reason` — the field goal-selector's
                    # block-detail renderers consume (trace_root_bottleneck +
                    # collect_blocked both read b.get("reason", "unknown")). A
                    # prior `description` key rendered every streak-gated goal's
                    # block reason as the literal word "unknown" (,
                    # verified 2026-07-21 with the roblox-studio streak blocker
                    # at 20 consecutive failures). Single-source-of-truth: emit
                    # the narrative under the consumed field at this one
                    # construction site rather than patching the 4 renderer sites.
                    "reason": (
                        f"Streak alert: {alert.get('consecutive_failures')} consecutive "
                        f"probe failures. Last failure: {alert.get('last_failure_reason') or 'unknown'}"
                    ),
                    "affected_categories": component_categories.get(component, []),
                    "affected_skills": [],
                    "detected_session": session_no,
                    # Documented schema pairs detected_session with detected_at
                    # (handoff-working-memory.md:159). Only detected_session was
                    # emitted here, so streak blockers carried no parsable age at
                    # all and _age_hours() returned None for every one of them.
                    "detected_at": prior_detected.get(f"streak-{component}") or _now_iso,
                    "resolution": None,
                    "source": "infra-health.streak-alert",
                })

            parent[key] = preserved
            wm.update_modified(data, "known_blockers")
            wm.write_wm(data)
    except Exception as e:
        print(f"[infra-health] WARN: known_blockers sync failed: {e}",
              file=sys.stderr)


def _load_streak_config():
    """Return (threshold, window_hours) from aspirations.yaml infra_health block.

    Fail-open: if the config file is unreadable or the block is missing, use
    defaults (threshold=3, window_hours=6) — the gate still runs, just with
    baseline parameters. This mirrors fresh-eyes-cadence-check's fail-open
    policy: a config read failure must never block a gate invocation.
    """
    threshold = 3
    window_hours = 6.0
    try:
        if ASPIRATIONS_CONFIG.exists():
            with open(ASPIRATIONS_CONFIG, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            ih = cfg.get("infra_health") or {}
            threshold = int(ih.get("failing_streak_threshold", threshold))
            window_hours = float(ih.get("window_hours", window_hours))
    except Exception:
        pass
    return threshold, window_hours


def cmd_failing_streak(args):
    """Report components whose consecutive_failures >= configured threshold.

    Reads world/infra-health.yaml, filters components where:
      - consecutive_failures >= failing_streak_threshold, AND
      - last_failure timestamp is within window_hours of now (recency filter:
        prevents historically-broken but now-known-blocked components from
        spamming after a human has filed a blocker and moved on).

    Prints JSON {components, threshold, window_hours, alert_count} to stdout.
    Exits 0 if alert_count == 0, exit 1 if alert_count > 0. The nonzero exit
    is the primary signal consumers gate on.

    --alert-file PATH (optional): if passed, appends one JSON line per
    alerting component to that file. Recurring-goal verification reads this
    file to route alerts through /notify-user exactly once per threshold
    crossing (dedup by (component, last_failure) key).
    """
    threshold, window_hours = _load_streak_config()
    if args.threshold is not None:
        threshold = args.threshold
    if args.window_hours is not None:
        window_hours = args.window_hours

    if getattr(args, "health_file", None):
        # Hermetic override (): read a seeded fixture instead of the
        # live world file, so the streak test no longer depends on a component
        # HAPPENING to be mid-streak (the live-state decay its header always
        # predicted). Same lock-less read contract as load_health().
        try:
            with open(args.health_file, encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}
        except OSError:
            data = {}
    else:
        data = load_health()
    components = data.get("components") or {}
    now = datetime.now()
    window = timedelta(hours=window_hours)
    alerts = []
    for name, entry in components.items():
        consecutive = int(entry.get("consecutive_failures") or 0)
        if consecutive < threshold:
            continue
        last_failure = entry.get("last_failure")
        if last_failure:
            try:
                lf_dt = datetime.fromisoformat(last_failure)
                # Cross-machine clock/TZ skew (, class from
                # ): a component probed on a box whose local
                # wall-clock is ahead writes a future-dated last_failure,
                # (now - lf_dt) goes negative, and a signed comparison is
                # never > window — the stamp sits inside EVERY window until
                # wall-clock passes it (CASE 3 of the streak test goes red
                # on live skewed data). The docstring's contract is "within
                # window_hours of now", which is a DISTANCE: use abs().
                # (A max(0, delta) clamp — the literal  pattern —
                # is a no-op here: clamped 0 is still never > window.)
                # A future stamp within the window (skew < window) still
                # alerts — the failure is real and recent; age-out is
                # delayed by up to the skew (≤4h fleet-wide), accepted in
                # 's spec.
                if abs(now - lf_dt) > window:
                    continue
            except (ValueError, TypeError):
                pass
        alerts.append({
            "component": name,
            "consecutive_failures": consecutive,
            "last_failure": last_failure,
            "last_failure_reason": entry.get("last_failure_reason"),
            "streak_started_at": entry.get("streak_started_at"),
            "human_gated": bool(entry.get("human_gated")),
            # : per-agent notify blocklist for box-locality false
            # positives. A component whose probe is an environment-reachability
            # gate on a given box (localhost-port / product-box-software /
            # GPU-required) reports "down" on every box that cannot HOST it
            # (rb-2908, guard-1045). Listing an agent here means that box's
            # infra-streak-notify --notify SUPPRESSES the user email for this
            # component (the streak is still tracked). The hosting box, absent
            # from the list, still notifies. Default [] = notify everywhere.
            "notify_suppressed_agents": entry.get("notify_suppressed_agents") or [],
        })

    output = {
        "threshold": threshold,
        "window_hours": window_hours,
        "alert_count": len(alerts),
        "components": alerts,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))

    if args.alert_file and alerts:
        #  (rb-685 family): use locked_append_jsonl instead of plain
        # open("a") so concurrent multi-agent invocations cannot interleave
        # mid-line on Windows NTFS (POSIX append atomicity does not apply).
        # Matches the locking discipline already used elsewhere in this file
        # via locked_modify_yaml.
        alert_path = Path(args.alert_file)
        alert_path.parent.mkdir(parents=True, exist_ok=True)
        for a in alerts:
            locked_append_jsonl(str(alert_path), a)

    # : sync streak-* known_blocker entries into per-agent WM so
    # goal-selector's blocker gate (precheck Phase 0.5b) can suppress
    # dependent goals. ALWAYS called — empty alerts list clears stale
    # streak-* entries (recovery path).
    if not args.no_sync_blockers:
        _sync_known_blockers(alerts)

    if alerts:
        sys.exit(1)


def cmd_probe_freshness(args):
    """Report whether the accumulated probe store is fresh enough to trust.

    streak-alert (cmd_failing_streak) filters to components whose last_failure is
    within window_hours of now. If the WHOLE store is stale -- the NEWEST probe
    across every component is older than window_hours -- that recency filter has
    no in-window data, so a 0-alert result is a false-healthy artifact of
    staleness, NOT a confirmed-healthy state (rb-4013 / g-249-06: the 2026-07-18
    12:08 run reported alert_count=0 while CI had been failing 10 days because no
    check-all had refreshed the store within the window; the 15:00 run WITH a
    fresh check-all first surfaced 5 streaks).

    Reuses _component_staleness (the max-of-last_success/last_failure per-component
    "last recorded a real result" logic) and _load_streak_config's window_hours, so
    the freshness threshold tracks the SAME window streak-alert uses (single source
    of truth). Local YAML read only -- no external probes -- so a caller can gate on
    freshness without paying the check-all cost.

    Prints JSON {newest_probe, newest_age_hours, window_hours, stale,
    components_considered}. stale=True when no component has recorded a result
    within window_hours (including an empty store). Always exits 0 -- the `stale`
    field is the signal a caller reads, not the exit code.
    """
    _threshold, window_hours = _load_streak_config()
    if getattr(args, "window_hours", None) is not None:
        window_hours = args.window_hours
    data = load_health()
    components = data.get("components", {}) or {}
    now = datetime.now()
    newest_dt = None
    considered = 0
    for entry in components.values():
        # _component_staleness returns the newest recorded result (last_check_iso)
        # as its 2nd element; None when the component never recorded one (a
        # never-probed component is neither fresh nor stale evidence -- skip it).
        _is_stale, last_check_iso, _hours_ago = _component_staleness(entry, window_hours, now)
        if not last_check_iso:
            continue
        try:
            dt = datetime.fromisoformat(last_check_iso)
        except (ValueError, TypeError):
            continue  # guard-514: malformed persisted timestamp -> skip
        considered += 1
        if newest_dt is None or dt > newest_dt:
            newest_dt = dt
    if newest_dt is None:
        output = {
            "newest_probe": None,
            "newest_age_hours": None,
            "window_hours": window_hours,
            "stale": True,
            "components_considered": 0,
        }
    else:
        age_hours = round((now - newest_dt).total_seconds() / 3600, 1)
        output = {
            "newest_probe": newest_dt.strftime("%Y-%m-%dT%H:%M:%S"),
            "newest_age_hours": age_hours,
            "window_hours": window_hours,
            "stale": age_hours > window_hours,
            "components_considered": considered,
        }
    print(json.dumps(output, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------
# retire — archive-first component removal
# ---------------------------------------------------------------------------

def _archive_has_receipt(component, retired_at):
    """Read RETIRED_ARCHIVE_FILE back and confirm a receipt for (component, retired_at).

    The whole-record read-back IS the archive verification (archive-before-delete.md
    step 4 — a sampled spot-check is not verification; for a single receipt the
    full read is the verification). Returns False (fail-closed) on any read error
    so a missing/unreadable archive blocks the delete rather than proceeding.
    """
    if not RETIRED_ARCHIVE_FILE.exists():
        return False
    try:
        with open(RETIRED_ARCHIVE_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("component") == component and rec.get("retired_at") == retired_at:
                    return True
    except OSError:
        return False
    return False


def cmd_retire(args):
    """Retire (remove) a component from world/infra-health.yaml — archive-first.

    There was previously no safe way to remove a component: check / record /
    status / stale / list / streak-alert / probe-freshness all CREATE-or-UPDATE,
    never delete — so a stale shadow (widget-prod) or orphan (llm-widget-prod)
    could only be cleared by hand-editing the 60+-component, concurrently-written
    YAML, which loses concurrent probe writes. This is the locked, archive-first
    removal primitive (g-115-2768).

    Archive-before-delete (.claude/rules/archive-before-delete.md): the
    component's current entry is appended to world/infra-health-retired.jsonl
    (OUTSIDE the blast radius — the live system reads infra-health.yaml, never the
    archive), the archive is VERIFIED by read-back, and ONLY THEN is the component
    removed under the _fileops lock. The archive line is the receipt (component,
    entry, retired_at, reason, retired_by) with everything needed to restore.

    Idempotent: retiring an absent component is a no-op success. rb-506: check-all
    discovery re-adds any component still derived from a live
    world/scripts/probe-*.sh (after alias normalization), so a retire only STICKS
    when discovery no longer maps to the name — the command warns when it detects
    a live re-derivation source.
    """
    component = args.component

    # 1. ENUMERATE — snapshot the current entry (lockless read; the authoritative
    #    removal re-reads under lock in step 4).
    data = load_health()
    entry = data.get("components", {}).get(component)
    if entry is None:
        print(json.dumps(
            {"retired": False, "component": component, "reason": "absent"},
            ensure_ascii=False))
        return

    # 2. ARCHIVE (outside blast radius) BEFORE delete.
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    receipt = {
        "retired_at": now,
        "component": component,
        "entry": entry,
        "reason": args.reason,
        "retired_by": os.environ.get("MIND_AGENT", "unknown"),
    }
    locked_append_jsonl(RETIRED_ARCHIVE_FILE, receipt)

    # 3. VERIFY ARCHIVE — read the JSONL back and confirm the receipt landed.
    if not _archive_has_receipt(component, now):
        print(json.dumps(
            {"retired": False, "component": component,
             "reason": "archive_verify_failed",
             "detail": f"receipt for {component}@{now} not found in "
                       f"{RETIRED_ARCHIVE_FILE.name} after append — component NOT removed"},
            ensure_ascii=False))
        sys.exit(1)

    # 4. DELETE — locked RMW pops the component (re-reads under lock; if a
    #    concurrent probe re-created it, the current entry is what we remove).
    def _modifier(d):
        if d is None:
            d = {}
        d.setdefault("components", {}).pop(component, None)
        return d

    locked_modify_yaml(HEALTH_FILE, _modifier, initial={"components": {}})

    # 5. RECEIPT + re-derivation warning (rb-506). check-all re-adds via
    #    _discover_probe_components (the alias-normalized set) — NOT via
    #    _find_probe_script (which matches the raw filename and would false-warn
    #    on an aliased-away stem like widget-prod).
    out = {
        "retired": True,
        "component": component,
        "archived_to": str(RETIRED_ARCHIVE_FILE),
        "retired_at": now,
    }
    if component in _discover_probe_components():
        out["warning"] = (
            f"world/scripts/probe-*.sh discovery still maps to '{component}' — "
            f"check-all will re-add it (add a probe alias or remove the probe script)")
    print(json.dumps(out, ensure_ascii=False))


# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description="Infrastructure health check and tracking")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Probe a single component")
    p_check.add_argument("component", help="Component to probe (from world/infra-health.yaml or any name)")

    sub.add_parser("check-all", help="Probe all known components")

    sub.add_parser("error-check", help="Run the error_check script in agents/<agent>/infra-health.yaml "
                                       "(the error-response rule's check after a deploy or remote call)")

    sub.add_parser("status", help="Read current health state")

    p_stale = sub.add_parser("stale", help="List components not checked recently")
    p_stale.add_argument("--hours", type=float, default=2.0, help="Staleness threshold in hours (default: 2)")

    sub.add_parser("list", help="List known components and their probe status")

    p_record = sub.add_parser("record", help="Record goal-execution outcome without probing")
    p_record.add_argument("component", help="Component the outcome applies to")
    p_record.add_argument("result", choices=["success", "failure"], help="Outcome classification")
    p_record.add_argument("summary", help="One-line summary (stored in last_failure_reason on failure)")

    p_streak = sub.add_parser("streak-alert", help="Report components whose consecutive_failures >= threshold (nonzero exit = alerts pending)")
    p_streak.add_argument("--threshold", type=int, default=None, help="Override failing_streak_threshold (default: aspirations.yaml infra_health.failing_streak_threshold, fallback 3)")
    p_streak.add_argument("--window-hours", type=float, default=None, help="Override recency window (default: aspirations.yaml infra_health.window_hours, fallback 6)")
    p_streak.add_argument("--alert-file", type=str, default=None, help="Optional: append alerting components as JSONL for downstream notify-user dedup")
    p_streak.add_argument("--health-file", type=str, default=None, help="Read component health from this YAML instead of world/infra-health.yaml (hermetic tests; pair with --no-sync-blockers)")
    p_streak.add_argument("--no-sync-blockers", action="store_true", help="Skip per-agent WM known_blocker sync (g-115-360). Use when running ad-hoc / outside an agent context.")

    p_fresh = sub.add_parser("probe-freshness", help="Report whether the probe store is fresh enough to trust a streak-alert result (stale=true means a 0-alert result may be false-healthy)")
    p_fresh.add_argument("--window-hours", type=float, default=None, help="Override recency window (default: aspirations.yaml infra_health.window_hours, fallback 6)")

    p_retire = sub.add_parser("retire", help="Archive-first remove a component from world/infra-health.yaml (locked; recoverable from world/infra-health-retired.jsonl)")
    p_retire.add_argument("component", help="Component to retire (removed from infra-health.yaml after its entry is archived)")
    p_retire.add_argument("--reason", type=str, default=None, help="Why the component is being retired (stored in the archive receipt)")

    return parser


def cmd_error_check(args):
    sys.exit(run_error_check())


DISPATCH = {
    "check": cmd_check,
    "check-all": cmd_check_all,
    "error-check": cmd_error_check,
    "status": cmd_status,
    "stale": cmd_stale,
    "list": cmd_list,
    "record": cmd_record,
    "streak-alert": cmd_failing_streak,
    "probe-freshness": cmd_probe_freshness,
    "retire": cmd_retire,
}


def main():
    parser = build_parser()
    args = parser.parse_args()
    DISPATCH[args.command](args)


if __name__ == "__main__":
    main()
