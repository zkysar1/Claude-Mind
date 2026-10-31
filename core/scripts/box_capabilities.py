#!/usr/bin/env python3
"""Per-box capability status: does THIS box run with its important features on? ()

THE GAP. Measured 2026-10-30: 10 of the 21 live Bodies ran with no embedding
index and no encoder library, so every retrieval on them fell back to word
overlap, and nothing told anyone. Three things hid it:
  1. The one probe of the channel (RetrievalIndexProbe) fires on model DRIFT
     only, never on a dead channel.
  2. Its signal is `agent_status.<agent>.retrieval_index`: ONE row per agent,
     merged whole-row newest-wins, and a non-reducer Body never writes it
     (`heartbeat-tick.sh --body-only` exits before that publish). The row only
     ever showed the reducer's box, and a degraded worker box hid behind it.
  3. Its events reached only a box-local log that nobody reads.

THREE LEGS.
  CHECK   -- this module. heartbeat-tick.sh runs `write` on EVERY box, in the
             background, when the cached line is over 30 minutes old or the
             embedding index was rebuilt after it. One line is cached in
             mind_api/state/box-capabilities: `<epoch> <iso-utc> <caps>`.
  PUBLISH -- heartbeat-tick.sh copies that line into this Body's carrier
             (`caps`, `caps_at` in session/body-heartbeat-<SID>.json). Carriers
             are per SID and every Body publishes its own, so every box reports
             for itself and no box can mask another.
  REPORT  -- agent-watchdog.py CapabilityAlertProbe, on each agent's reducer,
             reads that agent's carriers from the store of record, files one
             goal per (box, feature) that stays off, closes it when the box
             reports the feature on again or stops reporting for a day, and
             emails the user when something newly goes off.

FEATURES is the one registry of what counts. To add a feature, add a row whose
check returns a status token: `ok`, `unknown` (this box cannot tell; never
alerted, never cleared), or `off:<reason>`. The carrier and the probe know only
that grammar, so a new row needs no change anywhere else.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ROOT = SCRIPT_DIR.parent.parent

#: Must equal install-git-hooks.sh WANT; a test pins the two together.
HOOKS_PATH = "core/githooks"

#: Settings the Mind API service must carry from .claude/settings.json `env`.
#: A service started from a bare shell has neither (guard-6713). Key -> the
#: reason token reported when the running service disagrees.
DAEMON_ENV_KEYS = (("TZ", "tz"), ("OWNCLOUD_GZIP_STORES", "gzip"))

KEY_RE = re.compile(r"^[a-z0-9-]{1,24}$")
STATUS_RE = re.compile(r"^(ok|unknown|off:[a-z0-9-]{1,40})$")
#: The whole published value. heartbeat-tick.sh guards the carrier field with
#: this same character class and length (a test pins the two together).
CAPS_RE = re.compile(r"^[a-z0-9=:;-]{1,200}$")


def _hostname() -> str:
    try:
        return socket.gethostname() or "unknown"
    except Exception:
        return "unknown"


# ─────────────────────────────────────────────────────────────────────────────
# Checks. Each takes the project root, returns a status token, and never
# raises (compute() still guards it).
# ─────────────────────────────────────────────────────────────────────────────

def check_embedding(root: Path) -> str:
    """Map retrieve.embedding_channel_status() onto a status token.

    A scoped call into the one owner of the channel predicate, never a copy
    (RetrievalIndexProbe reads the same function). retrieve resolves the index
    from its own location, so `root` is unused here. Run in a fresh process,
    the per-process "last scoring attempt" leg never applies and the answer is
    about the BOX: the flags, the index files, an importable encoder stack. It
    does not load the model; `embedding-index-build.py --stats` does.
    """
    try:
        import retrieve
        status = retrieve.embedding_channel_status()
    except Exception:
        return "unknown"
    if status == "alive":
        return "ok"
    if status == "off":
        return "off:disabled"
    if status.startswith("DEAD: flags ON but no per-box index"):
        # The channel reports the missing index first; the remedy also needs
        # to know whether the library is missing too.
        try:
            import _vendor_path
            no_library = bool(_vendor_path.stack_absent_reason())
        except Exception:
            no_library = False
        return "off:no-index-no-library" if no_library else "off:no-index"
    if status.startswith("DEAD: index present but this process cannot import"):
        return "off:no-library"
    if status.startswith("DRIFT:"):
        return "off:model-drift"
    if status.startswith("DEAD:"):
        return "off:dead"
    return "unknown"


def check_hooks(root: Path) -> str:
    """core.hooksPath is the tracked hooks dir, and git can execute the hooks.

    The installer's own predicate (`git config --local`, compared literally).
    A hook without its exec bit is skipped by git in silence, so on POSIX each
    hook must be executable too (the 2026-05..07 pre-commit outage).
    """
    try:
        proc = subprocess.run(
            ["git", "config", "--local", "--get", "core.hooksPath"],
            cwd=str(root), capture_output=True, text=True, timeout=20)
    except Exception:
        return "unknown"
    value = (proc.stdout or "").strip()
    if proc.returncode == 1 and not value:
        return "off:unset"
    if proc.returncode != 0:
        return "unknown"
    if value != HOOKS_PATH:
        return "off:other-path"
    if os.name != "nt":
        try:
            hooks = [p for p in (root / HOOKS_PATH).iterdir() if p.is_file()]
        except OSError:
            return "off:no-hooks-dir"
        if not hooks:
            return "off:no-hooks-dir"
        if any(not os.access(p, os.X_OK) for p in hooks):
            return "off:not-executable"
    return "ok"


def _settings_env(root: Path) -> Optional[dict]:
    try:
        data = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    env = data.get("env") if isinstance(data, dict) else None
    return env if isinstance(env, dict) else {}


def check_daemon_env(root: Path) -> str:
    """The running Mind API service carries the settings.json values it needs.

    Reads /proc/<pid>/environ, so Linux only; elsewhere `unknown`. Only the
    DAEMON_ENV_KEYS names are taken out of the environ: nothing else in it is
    kept, compared or printed, because the rest can hold credentials.
    """
    if not sys.platform.startswith("linux"):
        return "unknown"
    want = _settings_env(root)
    if want is None:
        return "unknown"
    keys = [(k, tok) for k, tok in DAEMON_ENV_KEYS if k in want]
    if not keys:
        return "ok"
    # The daemon's own runtime-dir contract (mind_api lifecycle.runtime_dir).
    run_dir = Path(os.environ.get("RUNTIME_DIR") or (root / "mind_api" / "state"))
    try:
        pid = int((run_dir / "daemon.pid").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return "unknown"
    proc_dir = Path("/proc") / str(pid)
    try:
        if b"mind_api" not in (proc_dir / "cmdline").read_bytes():
            return "unknown"  # a stale pid file: that pid is another process now
        raw = (proc_dir / "environ").read_bytes()
    except OSError:
        return "unknown"  # not running, or not readable by this user
    names = {k for k, _ in keys}
    have = {}
    for part in raw.split(b"\0"):
        k, sep, v = part.partition(b"=")
        name = k.decode("ascii", "replace")
        if sep and name in names:
            have[name] = v.decode("utf-8", "replace")
    bad = [tok for k, tok in keys if have.get(k) != str(want[k])]
    return ("off:" + "-".join(bad)) if bad else "ok"


class Feature(NamedTuple):
    key: str
    label: str
    remedy: str
    check: Callable[[Path], str]


FEATURES = (
    Feature(
        "embedding", "embedding search",
        "provision the encoder stack (pip install --target ~/.ayoai-vendor/py fastembed, "
        "rb-5120), build this box's index with HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0 "
        "python3 core/scripts/embedding-index-build.py --build on the configured model "
        "(never --model: guard-1427, guard-5905), confirm --stats reads model_loadable "
        "true, then restart the Mind API service with the .claude/settings.json env "
        "exported (guard-6713). off:model-drift is fixed by --update instead; "
        "off:disabled means the fleet config turned the channel off "
        "(core/config/tree.yaml embedding_blend_enabled, embedding_tree_channel_enabled)",
        check_embedding),
    Feature(
        "hooks", "git hooks",
        "run bash core/scripts/install-git-hooks.sh in this checkout: it sets "
        "core.hooksPath to core/githooks and restores the hooks' exec bit",
        check_hooks),
    Feature(
        "daemon-env", "Mind API service settings",
        "restart the Mind API service with the .claude/settings.json env exported "
        "(TZ, OWNCLOUD_GZIP_STORES), never from a bare shell (guard-6713), then "
        "census the service processes against daemon.pid",
        check_daemon_env),
)
FEATURE_KEYS = tuple(f.key for f in FEATURES)

#: Plain words for each `off:` reason, for goal titles and the alert email.
REASON_TEXT = {
    "no-index-no-library": "no index and no encoder library",
    "no-index": "no index",
    "no-library": "no encoder library",
    "model-drift": "index built on another model",
    "disabled": "turned off in the fleet config",
    "dead": "channel dead",
    "unset": "core.hooksPath unset",
    "other-path": "core.hooksPath points elsewhere",
    "no-hooks-dir": "hooks dir missing",
    "not-executable": "hooks not executable",
    "tz": "service runs without TZ=UTC",
    "gzip": "service runs without OWNCLOUD_GZIP_STORES",
    "tz-gzip": "service runs without TZ=UTC and OWNCLOUD_GZIP_STORES",
}


def feature(key: str) -> Optional[Feature]:
    for f in FEATURES:
        if f.key == key:
            return f
    return None


def reason_text(status: str) -> str:
    reason = status[len("off:"):] if status.startswith("off:") else status
    return REASON_TEXT.get(reason, reason)


def compute(root: Optional[Path] = None) -> Dict[str, str]:
    root = Path(root) if root else ROOT
    out: Dict[str, str] = {}
    for f in FEATURES:
        try:
            status = f.check(root)
        except Exception:
            status = "unknown"
        out[f.key] = status if isinstance(status, str) and STATUS_RE.match(status) else "unknown"
    return out


def encode(statuses: Dict[str, str]) -> str:
    return ";".join("%s=%s" % (k, v) for k, v in statuses.items())


def decode(caps) -> Optional[Dict[str, str]]:
    """{feature: status} from a published value; None when there is none.

    Parts that do not parse are dropped rather than failing the whole value,
    so a box running newer code with a feature this reader does not know still
    reports the features it does.
    """
    if not isinstance(caps, str) or not CAPS_RE.match(caps):
        return None
    out: Dict[str, str] = {}
    for part in caps.split(";"):
        k, sep, v = part.partition("=")
        if sep and KEY_RE.match(k) and STATUS_RE.match(v):
            out[k] = v
    return out or None


def cache_path(root: Optional[Path] = None) -> Path:
    """Read by heartbeat-tick.sh at $PROJECT_ROOT/mind_api/state/box-capabilities."""
    return (Path(root) if root else ROOT) / "mind_api" / "state" / "box-capabilities"


def write(root: Optional[Path] = None) -> str:
    """Compute and cache this box's line atomically; return the line."""
    root = Path(root) if root else ROOT
    caps = encode(compute(root))
    now = datetime.now(timezone.utc)
    line = "%d %s %s\n" % (int(now.timestamp()), now.strftime("%Y-%m-%dT%H:%M:%S"), caps)
    p = cache_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name("%s.tmp.%d" % (p.name, os.getpid()))
    try:
        # Bytes, not write_text: on Windows text mode ends the line "\r\n", and
        # the tick's guard rejects the whole value for the stray "\r".
        tmp.write_bytes(line.encode("utf-8"))
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return line


def read_cache(root: Optional[Path] = None) -> Optional[dict]:
    try:
        parts = cache_path(root).read_text(encoding="utf-8").split()
    except OSError:
        return None
    if len(parts) != 3:
        return None
    return {"epoch": parts[0], "at": parts[1], "caps": decode(parts[2])}


# ─────────────────────────────────────────────────────────────────────────────
# Fleet side: what the probe and `fleet` read out of the carriers.
# ─────────────────────────────────────────────────────────────────────────────

#: One sanctioned head for every goal this family files. `drift_detected:` is
#: the detection lane the candidate tier exempts (an `investigate:` head is
#: parked as a candidate the selector never offers -- StoreOvercapProbe's
#: measurement, 2026-10-02).
SIGNAL_PREFIX = "drift_detected:capability-off-"
#: A box whose newest carrier is younger than this is live.
LIVE_S = 3600
#: A box whose newest carrier is older than this (or that has no carrier at
#: all) has left; its goals close, since nothing can ever clear them.
GONE_S = 24 * 3600
#: A capability line older than this is not a reading of the box as it is now.
#: The cache refreshes every 30 minutes, so three hours is six missed refreshes.
CAPS_STALE_S = 3 * 3600


def host_slug(host) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(host or "").lower()).strip("-")


def signal_for(feature_key: str, agent: str, host) -> str:
    return "%s%s-%s-on-%s" % (SIGNAL_PREFIX, feature_key, agent, host_slug(host))


def parse_signal(signal, agent: str):
    """(feature_key, host_slug) for a signal this agent's probe filed, else None."""
    if not isinstance(signal, str) or not signal.startswith(SIGNAL_PREFIX):
        return None
    rest = signal[len(SIGNAL_PREFIX):]
    for f in FEATURES:
        tag = "%s-%s-on-" % (f.key, agent)
        if rest.startswith(tag) and len(rest) > len(tag):
            return f.key, rest[len(tag):]
    return None


def _parse_ts(value) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    # Naive stamps are UTC by fleet fiat (TZ=UTC on every box).
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def box_states(rows: List[dict], agent: str, now: Optional[datetime] = None) -> Dict[str, dict]:
    """One agent's boxes, keyed by host slug, from enumerate_carriers() rows.

    Liveness comes from the box's newest carrier; capabilities from the carrier
    with the newest `caps_at`, because one box can hold an old session's
    carrier (written by code with no caps) beside the current one.
    """
    now = now or datetime.now(timezone.utc)
    out: Dict[str, dict] = {}
    for r in rows:
        if r.get("agent") != agent:
            continue
        doc = r.get("doc") or {}
        slug = host_slug(doc.get("host"))
        if not slug:
            continue
        st = out.setdefault(slug, {"host": doc.get("host"), "last_seen": None,
                                   "caps": None, "caps_at": None, "carriers": 0})
        st["carriers"] += 1
        ts = _parse_ts(doc.get("ts"))
        if ts and (st["last_seen"] is None or ts > st["last_seen"]):
            st["last_seen"] = ts
            st["host"] = doc.get("host")
        caps = decode(doc.get("caps"))
        caps_at = _parse_ts(doc.get("caps_at"))
        if caps and caps_at and (st["caps_at"] is None or caps_at > st["caps_at"]):
            st["caps"], st["caps_at"] = caps, caps_at
    for st in out.values():
        age = (now - st["last_seen"]).total_seconds() if st["last_seen"] else None
        caps_age = (now - st["caps_at"]).total_seconds() if st["caps_at"] else None
        st["age_s"] = age
        st["caps_age_s"] = caps_age
        st["live"] = age is not None and age <= LIVE_S
        st["gone"] = age is None or age > GONE_S
        st["reported"] = caps_age is not None and caps_age <= CAPS_STALE_S
    return out


def open_capability_goals(agent: str, world_dir, agent_dir) -> Optional[Dict[str, List[dict]]]:
    """Every OPEN goal this agent's probe filed, keyed by origin_signal.

    ONE pass over each queue file. pointer_freshness.open_goal_records reads
    the whole file once per signal, and the world queue is tens of MB, so a
    per-(box, feature) lookup would read it dozens of times per poll. The
    status set is that module's OPEN_STATUSES, so the two cannot disagree on
    what counts as open. None when the world queue cannot be read: the probe
    passes --override-duplication, so this read IS its dedup, and a read that
    saw nothing must not let it file every box again. The agent queue is
    optional.
    """
    import pointer_freshness as pf
    out: Dict[str, List[dict]] = {}
    for source, d in (("world", world_dir), ("agent", agent_dir)):
        if not d:
            if source == "world":
                return None
            continue
        p = Path(d) / "aspirations.jsonl"
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    if SIGNAL_PREFIX not in raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except ValueError:
                        continue
                    for goal in obj.get("goals") or []:
                        sig = goal.get("origin_signal")
                        if (goal.get("status") in pf.OPEN_STATUSES
                                and parse_signal(sig, agent)):
                            out.setdefault(sig, []).append(dict(goal, _source=source))
        except OSError:
            if source == "world":
                return None
            continue
    return out


def _fmt_age(seconds) -> str:
    if seconds is None:
        return "-"
    seconds = int(seconds)
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    if seconds < 172800:
        return "%dh" % (seconds // 3600)
    return "%dd" % (seconds // 86400)


def _cli(argv: List[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "show"
    if cmd == "write":
        sys.stdout.write(write())
        return 0
    if cmd == "show":
        print(json.dumps({"box": _hostname(), "now": compute(), "cached": read_cache()},
                         indent=2))
        return 0
    if cmd == "fleet":
        agent = argv[3] if len(argv) > 3 and argv[2] == "--agent" else None
        import worker_stall as ws
        from _paths import agents_root
        rows, meta = ws.enumerate_carriers(Path(agents_root()))
        print("read_via=%s complete=%s carrier_read_errors=%s"
              % (meta.get("read_via"), meta.get("complete"), meta.get("carrier_read_errors")))
        agents = [agent] if agent else sorted({r.get("agent") for r in rows if r.get("agent")})
        for a in agents:
            for slug, st in sorted(box_states(rows, a).items()):
                if st["gone"]:
                    continue
                caps = st["caps"] or {}
                status = " ".join("%s=%s" % (k, caps.get(k, "-")) for k in FEATURE_KEYS)
                print("%-8s %-18s seen %-4s caps %-4s %s%s" % (
                    a, st["host"], _fmt_age(st["age_s"]), _fmt_age(st["caps_age_s"]),
                    status if st["caps"] else "(no capability report)",
                    "" if st["live"] else "  [not live]"))
        return 0
    sys.stderr.write("usage: box_capabilities.py write | show | fleet [--agent <name>]\n")
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
