"""Improvement-velocity (imp@k) endpoints — parity with core/scripts/meta-impk.py.

Daemonises the two imp@k subcommands (Batch 6):

  GET  /v1/meta/impk/compute   (cmd_compute)   ?window=<int>&metric=<str>
  POST /v1/meta/impk/snapshot  (cmd_snapshot)  ?goal_id=&learning_value=&category=&active_changes=&close_key=

SCOPE: META. Both operate on META_DIR/improvement-velocity.yaml.
base_dir = ctx.paths.meta; resolve_base_dir returns
META_DIR for the CLI, so the write path snapshots + changelogs. No
X-Mind-Agent header REQUIRED (meta is agent-agnostic); attribution uses the
header when present, defaulting to "system" like _fileops._agent_name.

BYTE-COMPATIBILITY:
  - compute (read): json.dumps(result, ensure_ascii=False) + "\n"
    (meta-impk.py cmd_compute). The result dict's KEY ORDER is significant — replicate
    the two CLI dict literals exactly (insufficient_data branch vs computed
    branch).
  - snapshot (write): improvement-velocity.yaml via _fileops.locked_write_yaml
    -> yaml.dump(data, handle, Dumper=yaml.CSafeDumper, default_flow_style=False,
    allow_unicode=True, sort_keys=False) + save_history(...)
    [no summary] + append_changelog(..., "edit") [NO lines_changed -> 0, NO
    summary]. The appended entry stamps date=now()
    (cmd_snapshot), so the file is NOT byte-identical run-to-run; the test
    normalises the date. STDOUT: json.dumps({"status":"recorded","goal_id",
    "learning_value"}) + "\n".

NUL-byte guard (g-115-1271, meta-impk.py read_yaml): a transiently un-synced OneDrive
replica reads as NUL bytes; the CLI raises ValueError and the write ABORTS (no
clobber). Replicated in _read_yaml so the daemon snapshot path also refuses to
overwrite a corrupt replica.

sys.exit MAPPING: the only command-level sys.exit is the import-time PyYAML
guard at the top of meta-impk.py, which cannot fire in the daemon (yaml is already
imported). Structural-validation failures (validate_velocity_structure) raise
ValueError -> propagate to the server's 500 handler, exactly as the CLI crashes
loudly with a traceback + non-zero exit and writes nothing.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

import yaml

from .. import file_locks, history, changelog
from ..agent_paths import assert_not_cruft

from _fileops import _atomic_write_with_fallback, _validate_no_surrogates  # noqa: E402


def _agent_name(ctx) -> str:
    return (ctx.headers.get("x-mind-agent") or "").strip() or "system"


def _path(ctx) -> Path:
    return ctx.paths.meta / "improvement-velocity.yaml"


def _read_yaml(path: Path, force_fresh: bool = False) -> Dict[str, Any]:
    """Mirror meta-impk.py:read_yaml incl. the NUL-byte guard.

    force_fresh=True force-pulls the latest remote object AND records its ETag
    as the If-Match fence token (get_backend().refresh), so a locked_rmw retry
    cycle re-reads the peer's landed write and re-fences on each attempt — the
    only way to break the per-object stale-IfMatch conflict deadlock (rb-2639).
    Used by the snapshot() write cycle. Default False keeps the read-only
    compute() path on the cache-TTL ensure_local (byte-identical, no extra S3
    GET per read).
    """
    from storage_backend import get_backend
    if force_fresh:
        get_backend().refresh(path)  # force-pull latest + set If-Match fence (rb-2639: break the per-object stale-IfMatch deadlock so each retry re-applies on the peer's landed write)
    else:
        get_backend().ensure_local(path)  # own-cloud read-path fix 2026-07-02: materialize an S3-only file on a fresh box before the local read; no-op on LocalBackend and for out-of-root/git-shipped paths (keystone in owncloud_backend._refresh)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()
    if chr(0) in raw:
        raise ValueError(
            f"{path.name}: {raw.count(chr(0))} NUL byte(s) detected -- transient "
            f"OneDrive sync corruption of a shared meta hot-file. NOT overwriting "
            f"(read aborts, no clobber). (g-115-1271)")
    data = yaml.safe_load(raw)
    return data if data is not None else {}


def _validate_velocity_structure(data: Any, label: str = "") -> None:
    """Mirror meta-impk.py:validate_velocity_structure."""
    prefix = f"[{label}] " if label else ""
    if not isinstance(data, dict):
        raise ValueError(f"{prefix}Expected dict, got {type(data).__name__}")
    allowed_keys = {"entries", "rolling_averages"}
    unexpected = set(data.keys()) - allowed_keys
    if unexpected:
        raise ValueError(f"{prefix}Unexpected top-level keys: {unexpected}")
    entries = data.get("entries", [])
    if not isinstance(entries, list):
        raise ValueError(f"{prefix}'entries' is {type(entries).__name__}, expected list")
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"{prefix}entries[{i}] is {type(entry).__name__}, expected dict")
        if "goal_id" not in entry:
            raise ValueError(f"{prefix}entries[{i}] missing 'goal_id'")
        if "learning_value" not in entry:
            raise ValueError(f"{prefix}entries[{i}] missing 'learning_value'")
    ra = data.get("rolling_averages")
    if ra is not None and not isinstance(ra, dict):
        raise ValueError(f"{prefix}'rolling_averages' is {type(ra).__name__}, expected dict")


def _atomic_write_yaml(path: Path, data: Any) -> None:
    """Byte-identical to _fileops.locked_write_yaml's inner write (CSafeDumper)."""
    assert_not_cruft(path.parent, "mkdir (meta_impk)")
    path.parent.mkdir(parents=True, exist_ok=True)

    def _write(handle):
        yaml.dump(data, handle, Dumper=yaml.CSafeDumper,
                  default_flow_style=False, allow_unicode=True, sort_keys=False)

    _atomic_write_with_fallback(
        path, _write, fallback_counter_key="daemon_meta_impk_write")


# ---------------------------------------------------------------------------
# GET /v1/meta/impk/compute
# ---------------------------------------------------------------------------

# MIRROR of core/scripts/meta-impk.py SIGNIFICANCE_SE_MULTIPLE. This copy is the
# LIVE one: meta-impk.sh is a daemon-only wrapper, so the CLI file alone changes
# nothing at runtime (guard-742/547). Edit BOTH or neither.
SIGNIFICANCE_SE_MULTIPLE = 2.0
def _population_variance(entries):
    """Population variance of learning_value over `entries` (0.0 for n<2).

    Population rather than sample: these windows ARE the population of the
    interval being described, not a draw from a larger one, and the n-1
    correction would only inflate the SE at small windows — i.e. make the
    gate more conservative exactly where the goal that motivated this
    (g-115-5902) found it firing on noise. Conservative in the safe
    direction is fine; being conservative for a reason that does not apply
    is a number nobody can re-derive.
    """
    vals = [float(e.get("learning_value", 0) or 0) for e in entries]
    n = len(vals)
    if n < 2:
        return 0.0
    mean = sum(vals) / n
    return sum((v - mean) ** 2 for v in vals) / n


def _direction_from_significance(delta, significance, threshold):
    """Total mapping from (delta, significance) to a direction label.

    TOTAL by construction (guard-805): a sub-threshold significance, an
    unmeasurable one (None), and delta == 0 all land in "stable", so no input
    falls through to a wrong fallback.
    """
    if significance is None or significance < threshold:
        return "stable"
    if delta > 0:
        return "improving"
    if delta < 0:
        return "declining"
    return "stable"


def _significance_param(ctx):
    """Optional ?significance=<float> override; falls back to the module default.

    Fail-soft on a malformed value rather than 400: this parameter only tunes
    label sensitivity, and refusing the whole computation over it would take a
    working metric offline for a cosmetic input error.
    """
    raw = ctx.query.get("significance")
    if raw is None or raw == "":
        return SIGNIFICANCE_SE_MULTIPLE
    try:
        return float(raw)
    except (TypeError, ValueError):
        return SIGNIFICANCE_SE_MULTIPLE


def compute(ctx) -> "Response":  # type: ignore[name-defined]
    """GET /v1/meta/impk/compute?window=<int>&metric=<str>

    Mirrors meta-impk.py cmd_compute (line 90): imp@k over a rolling window.
    """
    from ..server import Response

    # : `metric` is OPTIONAL (default learning_value). The store
    # holds exactly ONE series — per-goal learning_value snapshots — so the
    # old required param was decorative: any name produced identical output,
    # misleading the evolve Step 0.7 caller into believing pipeline_accuracy
    # and goal_completion_rate were independently tracked series.
    metric = ctx.query.get("metric") or "learning_value"
    window_raw = ctx.query.get("window")
    if window_raw is None or window_raw == "":
        return Response.error(400, "missing_param", "query parameter 'window' required")
    try:
        window = int(window_raw)
    except ValueError:
        return Response.error(400, "invalid_param", "window must be an integer")

    vel = _read_yaml(_path(ctx))
    entries = vel.get("entries", [])

    if len(entries) < window:
        result: Dict[str, Any] = {
            "series": "learning_value",
            "window": window,
            "imp_at_k": 0.0,
            "direction": "insufficient_data",
            "entries_available": len(entries),
        }
    else:
        recent = entries[-window:]
        older = (entries[-(window * 2):-window]
                 if len(entries) >= window * 2
                 else entries[:len(entries) - window])

        sig_k = _significance_param(ctx)

    # DIRECTION IS A SIGNIFICANCE TEST ON THE RAW DELTA, NOT A COMPARISON OF
    # `imp` AGAINST A FIXED CONSTANT (, 2026-08-28).
    #
    # The old line was:
    #     direction = "improving" if imp > 0.001 else ("declining" if imp < -0.001 else "stable")
    # and `imp` is `delta / window`. So the quantity being thresholded is
    # divided by the window while the threshold is not — the constant is in
    # DIFFERENT UNITS at every window, and no value of it is correct at all of
    # them (guard-3810: "not slightly tight, it is in the WRONG UNITS").
    #
    # MEASURED on the live series 2026-08-28 (n=9912, mean 0.410, stdev 0.358),
    # the same data returning three different verdicts:
    #     w=5   delta -0.0440  imp -0.008800  0.41 SE -> "declining"
    #     w=10  delta -0.0900  imp -0.009000  1.14 SE -> "declining"
    #     w=20  delta +0.1240  imp +0.006200  2.13 SE -> "improving"
    #     w=40  delta -0.00025 imp -0.000006  0.01 SE -> "stable"
    # Note the ORDERING INVERSION, which is worse than the flip and was not in
    # the goal's filing: w=5 is a 0.41-SE noise blip yet reports a LARGER |imp|
    # than w=20, which is the one window where the shift is arguably real. The
    # old statistic ranked noise above signal.
    #
    # WHY NOT A RELATIVE THRESHOLD (candidate (a) in the goal: |imp| > 0.02 *
    # recent_avg). Measured against the same rows: at recent_avg ~0.35 that bar
    # is ~0.007, which keeps w=5's 0.41-SE blip as "declining" AND demotes
    # w=20's 2.13-SE shift to "stable". It moves both readings the WRONG way,
    # so it is not a cheaper version of this fix — it is worse than the bug.
    # (guard-2260: a remedy is a separate claim from the diagnosis and needs
    # its own measurement. It got one, and it failed.)
    #
    # WHAT THIS DOES INSTEAD. Test `delta` — the actual recent-vs-older shift —
    # against the standard error of that difference. `significance` is how many
    # standard errors the shift is; the label fires only past
    # SIGNIFICANCE_SE_MULTIPLE. SE scales with the window exactly as the noise
    # does, so one threshold is meaningful at every window, which is the
    # property the constant could never have.
    #
    # `imp_at_k` IS UNCHANGED and still reported: it is the documented metric
    # and other readers consume it. Only the LABEL derivation moved.
    #
    # The emitted `delta` / `standard_error` / `significance` /
    # `significance_threshold` fields are guard-3810's "diagnostic before
    # numeric" half: a bare label cannot be re-judged by a reader, and a score
    # without its scorer is uninterpretable. A caller that disagrees with the
    # multiple can now see the number the verdict came from.
    #
    # The mapping is TOTAL (guard-805): every (significance, delta) pair lands
    # in exactly one label, with delta == 0 and every sub-threshold value
    # falling to "stable". No uncovered gap.
        if older:
            recent_avg = sum(e.get("learning_value", 0) for e in recent) / len(recent)
            older_avg = sum(e.get("learning_value", 0) for e in older) / len(older)
            delta = recent_avg - older_avg
            imp = delta / window
            # The spread is pooled over both groups: with fewer than two full
            # windows `older` is short, and a group of one or two readings shows
            # hardly any spread of its own. (SS_r + SS_o) / (n_r + n_o) *
            # (1/n_r + 1/n_o) comes down to these two crossed divisors; with two
            # full windows they are both `window`.
            se = math.sqrt(_population_variance(recent) / len(older)
                           + _population_variance(older) / len(recent))
            if abs(delta) < 1e-9:
                significance = 0.0  # equal averages; the rest is float rounding
            elif se > 0:
                significance = abs(delta) / se
            else:
                significance = float("inf")
        else:
            # See the CLI mirror: absent a baseline the old code reported
            # "improving" on no evidence. "stable" + null significance is the
            # honest verdict and the one that does not fire the META ALERT.
            recent_avg = sum(e.get("learning_value", 0) for e in recent) / len(recent)
            delta = None
            imp = recent_avg / window
            se = None
            significance = None

        direction = _direction_from_significance(delta or 0.0, significance, sig_k)
        result = {
            "series": "learning_value",
            "window": window,
            "imp_at_k": round(imp, 6),
            "direction": direction,
            "recent_avg": round(recent_avg, 4),
            "delta": (round(delta, 6) if delta is not None else None),
            "standard_error": (round(se, 6) if se is not None else None),
            "significance": (
                None if significance is None
                else ("inf" if significance == float("inf") else round(significance, 3))
            ),
            "significance_threshold": sig_k,
        }

    # Non-default label: echo it but state plainly the computation ignored it
    # (pre- output echoed the label as "metric", implying per-metric
    # series that never existed).
    if metric != "learning_value":
        result["metric_label"] = metric
        result["note"] = ("metric is a caller label; computation always runs "
                          "over the single learning_value series")

    return Response.text(json.dumps(result, ensure_ascii=False) + "\n",
                         content_type="application/json")


# ---------------------------------------------------------------------------
# POST /v1/meta/impk/snapshot
# ---------------------------------------------------------------------------

def snapshot(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/meta/impk/snapshot?goal_id=&learning_value=&category=&active_changes=&close_key=

    Mirrors meta-impk.py cmd_snapshot (line 128): append a learning_value entry,
    recompute rolling averages, locked CSafeDumper write with history+changelog.

    close_key (optional, g-115-4542) makes the append idempotent per CLOSE: a
    second snapshot carrying a key already present is suppressed with status
    duplicate_suppressed at HTTP 200, instead of double-weighting the goal in
    all three rolling windows. Omitted -> unconditional append, unchanged.
    """
    from ..server import Response

    goal_id = ctx.query.get("goal_id")
    if not goal_id:
        return Response.error(400, "missing_param", "query parameter 'goal_id' required")
    lv_raw = ctx.query.get("learning_value")
    if lv_raw is None or lv_raw == "":
        return Response.error(400, "missing_param", "query parameter 'learning_value' required")
    try:
        learning_value = float(lv_raw)
    except ValueError:
        return Response.error(400, "invalid_param", "learning_value must be a float")
    category = ctx.query.get("category", "")
    active_changes = ctx.query.get("active_changes", "")
    # : optional per-close idempotency token. Absent -> unconditional
    # append, byte-identical to the pre-fix path (so no existing caller changes
    # behaviour and no legitimate row can be lost to a fail-open).
    close_key = (ctx.query.get("close_key") or "").strip()

    live_path = _path(ctx)
    base_dir = ctx.paths.meta
    agent = _agent_name(ctx)

    def _cycle():
        # locked_rmw retries this ENTIRE in-lock body on the backend's
        # optimistic-concurrency ConflictError (own-cloud If-Match 412), up to
        # _CONFLICT_RETRY_CAP attempts with backoff. Each retry MUST begin with
        # a fresh force-pull (_read_yaml force_fresh=True -> get_backend().refresh)
        # so it re-reads the peer's landed write AND re-fences the If-Match token
        # — the only way to break the per-object stale-IfMatch deadlock (rb-2639).
        # On LocalBackend conflict_error is () so this is a transparent single
        # pass, byte-identical to the prior `with locked(): ...` idiom (the
        # daemon-safe test suite runs on LocalBackend and is unaffected).
        vel = _read_yaml(live_path, force_fresh=True)
        _validate_velocity_structure(vel, "post-read")

        if "entries" not in vel:
            vel["entries"] = []

        # Per-close idempotency (). The key names the close EVENT, not
        # the goal: a repeat snapshot for the same goal is overwhelmingly
        # LEGITIMATE (measured 2026-08-09 on 7,814 live entries — 2,066 repeat
        # rows, dominated by asp-001 recurring closes,  alone n=205), so
        # deduping on goal_id would destroy real learning. Suppression must
        # therefore be exact-match on the caller's token and nothing looser.
        #
        # Placed AFTER the force_fresh read inside _cycle, deliberately: on
        # own-cloud a retry re-reads the peer's landed write, so a row that
        # arrived from another box between attempts is seen here rather than
        # duplicated. Returning early skips history.snapshot + changelog.append
        # too — a suppressed write leaves no audit trace of a write that did
        # not happen.
        if close_key and any(
                isinstance(e, dict) and e.get("close_key") == close_key
                for e in vel["entries"]):
            return "duplicate_suppressed"

        entry: Dict[str, Any] = {
            "goal_id": goal_id,
            "date": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "learning_value": learning_value,
        }
        if close_key:
            entry["close_key"] = close_key
        if category:
            entry["category"] = category
        if active_changes:
            entry["active_meta_changes"] = [
                c.strip() for c in active_changes.split(",") if c.strip()]

        vel["entries"].append(entry)

        # Recompute rolling averages (meta-impk.py).
        entries = vel["entries"]
        for w in (5, 10, 20):
            key = f"window_{w}"
            if len(entries) >= w:
                avg = sum(e.get("learning_value", 0) for e in entries[-w:]) / w
                vel.setdefault("rolling_averages", {})[key] = round(avg, 4)
            else:
                vel.setdefault("rolling_averages", {})[key] = 0.0

        _validate_velocity_structure(vel, "pre-write")
        _validate_no_surrogates(vel, live_path)
        history.snapshot(live_path, base_dir, agent)
        _atomic_write_yaml(live_path, vel)
        changelog.append(base_dir, agent, live_path, "edit")
        return "recorded"

    status = "recorded"
    try:
        assert_not_cruft(live_path.parent, "mkdir (meta_impk)")
        live_path.parent.mkdir(parents=True, exist_ok=True)
        # Route the RMW through the shared retry primitive instead of a bare
        # `with file_locks.locked(...)`. locked_rmw acquires the same per-path
        # lock, then runs _cycle under _rmw_with_conflict_retry. A conflict that
        # survives all retries re-raises ConflictError (NOT an OSError), so it
        # propagates past this handler to the server's universal 409
        # "write_conflict" floor — the caller still gets the safe-to-retry 409,
        # never a false 500. (: closes the recurring non-fatal
        # state-update-audit velocity-snapshot failure diagnosed in .)
        status = file_locks.locked_rmw(live_path, _cycle)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # BYTE-COMPAT: the recorded payload keeps its exact pre-fix key order and
    # key set. Suppression is a NEW status, and it exits 200/rc=0 on purpose —
    # iteration-close.sh prints "WARN: state-update-audit.sh failed rc=N
    # (velocity/backpressure snapshot not recorded)" on any non-zero rc, so
    # signalling a correctly-suppressed duplicate as an error would manufacture
    # a false alarm on the very recovery path this fix protects.
    payload: Dict[str, Any] = {"status": status, "goal_id": goal_id,
                               "learning_value": learning_value}
    if status == "duplicate_suppressed":
        payload["close_key"] = close_key
    return Response.text(
        json.dumps(payload) + "\n",
        content_type="application/json")


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def register(routes) -> None:
    routes[("GET", "/v1/meta/impk/compute")] = compute
    routes[("POST", "/v1/meta/impk/snapshot")] = snapshot
