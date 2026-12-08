"""A/B experiment lifecycle endpoints — parity with core/scripts/meta-experiment.py.

Daemonises the 5 meta-experiment subcommands (Batch 6; record added 2026-12-02). META-scoped
(meta/experiments/{active,completed}-experiments.yaml). No X-Mind-Agent gate
(agent-agnostic); changelog attribution uses the header defaulting to "system".

  POST /v1/meta/experiment/create   {strategy,field,baseline,variant}   write
  GET  /v1/meta/experiment/status?id=<id>                                read
  POST /v1/meta/experiment/resolve  {id}                                 write
  GET  /v1/meta/experiment/list?completed=1                              read
  POST /v1/meta/experiment/record   {learning_value,close_key|goal_id}  write

A/A NOISE CHECK (2026-12-02): create accepts {"aa": true} (variant defaults to
and must equal baseline); record appends one goal's learning_value to each
active experiment: an A/A run files it under its current phase and flips the
phase every goals_per_phase goals; an A/B run files it under the arm whose
value is live in the strategy file and skips it when neither arm is live;
duplicates of a close_key are dropped. resolve adopts or reverts only past
max(significance_threshold, t * pooled SE), t being Student's t with
noise_z's tail at the Welch degrees of freedom. See _noise_verdict.

WRITE mechanism: _fileops.locked_write_yaml (CSafeDumper + history snapshot +
changelog "edit", NO summary). Replicated here via the daemon file_locks/
history/changelog helpers with base_dir = ctx.paths.meta (resolve_base_dir
returns META_DIR for meta/experiments/* in the CLI). create writes ONE file;
resolve writes BOTH active + completed in TWO separate locked cycles (NOT
atomic across files — faithful to CLI lines 156-157).

BYTE-COMPATIBILITY:
  - create stdout: json.dumps({"status":"created","id","strategy","field"})
    (default ensure_ascii=True, no indent) + "\n". Timestamp-free.
  - resolve stdout: json.dumps({"status":"resolved","id","outcome","delta",
    "margin","se"} plus "reason" / "fixed_gate_outcome" when set) + "\n".
    Timestamp-free (every value is deterministic).
  - status/list stdout: json.dumps(obj, ensure_ascii=False, default=str) + "\n"
    (ensure_ascii=False + default=str are both load-bearing).
  - The written YAML carries datetime.now() stamps (created/resolved) -> the
    test normalises them. Missing file -> empty list (status/list NOT 404).

sys.exit MAPPING: max_concurrent exceeded -> 409 (CLI exit 1, msg to stderr);
experiment-not-found (status/resolve) -> 404; bad float baseline/variant -> 400;
missing required create params -> 400. The PyYAML import guard is unreachable.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import yaml

from .. import file_locks, history, changelog
from ..agent_paths import assert_not_cruft

from _fileops import _atomic_write_with_fallback, _validate_no_surrogates  # noqa: E402



# Sentinel: a strategy field whose live value could not be read.
_UNREAD = object()

def _agent_name(ctx) -> str:
    return (ctx.headers.get("x-mind-agent") or "").strip() or "system"


def _active_path(ctx) -> Path:
    return ctx.paths.meta / "experiments" / "active-experiments.yaml"


def _completed_path(ctx) -> Path:
    return ctx.paths.meta / "experiments" / "completed-experiments.yaml"


def _config(ctx) -> Dict[str, Any]:
    return _read_yaml(ctx.paths.project_root / "core" / "config" / "meta.yaml")


def _read_yaml(path: Path, force_fresh: bool = False) -> Dict[str, Any]:
    """force_fresh=True force-pulls the latest remote object AND records its
    ETag as the If-Match fence token, so a locked_rmw retry re-reads the peer's
    landed write and re-fences against the etag the remote actually holds. A
    cache-TTL read inside a retry loop re-fences against an etag the remote no
    longer has, and the 412 then repeats forever against a remote that never
    changes — the per-object stale-IfMatch DEADLOCK (rb-2639). Mirrors
    meta_yaml._read_yaml."""
    from storage_backend import get_backend
    if force_fresh:
        get_backend().refresh(path)  # force-pull latest + set If-Match fence (rb-2639)
    else:
        get_backend().ensure_local(path)  # own-cloud read-path fix 2026-07-02: materialize an S3-only file on a fresh box before the local read; no-op on LocalBackend and for out-of-root/git-shipped paths (keystone in owncloud_backend._refresh)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if data is not None else {}


def _atomic_write_yaml(path: Path, data: Any) -> None:
    """Byte-identical to _fileops.locked_write_yaml's inner write (CSafeDumper)."""
    assert_not_cruft(path.parent, "mkdir (meta_experiment)")
    path.parent.mkdir(parents=True, exist_ok=True)

    def _write(handle):
        yaml.dump(data, handle, Dumper=yaml.CSafeDumper,
                  default_flow_style=False, allow_unicode=True, sort_keys=False)

    _atomic_write_with_fallback(
        path, _write, fallback_counter_key="daemon_meta_experiment_write")


def _persist_unlocked(ctx, path: Path, data: Any) -> None:
    """_persist's body WITHOUT the lock, for callers already inside a
    locked_rmw cycle. file_locks.locked is NOT reentrant (a plain
    threading.Lock), so nesting it inside locked_rmw deadlocks the daemon
    thread. Mirrors meta_yaml._persist_unlocked.

    WHY these two files need the locked_rmw treatment (g-115-3834, measured —
    do not re-derive from shape): coordination_merge.merge_handler_for returns
    None for BOTH active-experiments.yaml and completed-experiments.yaml, so
    both are write-class (b) FENCE-ONLY — nothing reconciles below the write,
    and a stale If-Match fence is a PERMANENT per-object wedge rather than a
    transient miss. Classify by PATH via that one lookup, never by the sibling
    module or the enclosing directory (guard-1733)."""
    base_dir = ctx.paths.meta
    agent = _agent_name(ctx)
    assert_not_cruft(path.parent, "mkdir (meta_experiment)")
    path.parent.mkdir(parents=True, exist_ok=True)
    _validate_no_surrogates(data, path)
    history.snapshot(path, base_dir, agent)
    _atomic_write_yaml(path, data)
    changelog.append(base_dir, agent, path, "edit")


# The bare-lock `_persist` that used to live here is DELETED, not retained
# (). Both paths this module writes — active-experiments.yaml and
# completed-experiments.yaml — are class (b) fence-only, so a bare-lock persist
# here is not merely unused, it is ALWAYS the wrong call, and leaving it in
# place arms the next editor to reach for the shorter name. `_persist_unlocked`
# + `file_locks.locked_rmw` is the only correct pair in this module.


def _next_id(experiments) -> str:
    max_num = 0
    for e in experiments:
        eid = e.get("id", "")
        if eid.startswith("exp-meta-"):
            try:
                max_num = max(max_num, int(eid.split("-")[-1]))
            except ValueError:
                pass
    return "exp-meta-{:03d}".format(max_num + 1)


# ---------------------------------------------------------------------------
# Noise-aware verdict and sample recording (parity with core/scripts/meta-experiment.py)
# ---------------------------------------------------------------------------

def _arm_stats(values):
    """(n, mean, sample variance or None) over the numeric samples of one arm."""
    xs = [float(v) for v in values
          if isinstance(v, (int, float)) and not isinstance(v, bool)]
    n = len(xs)
    if not n:
        return 0, 0.0, None
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1) if n >= 2 else None
    return n, mean, var


def _betainc(a, b, x):
    """Regularized incomplete beta I_x(a, b), by its continued fraction (modified Lentz)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if x > (a + 1.0) / (a + b + 2.0):
        return 1.0 - _betainc(b, a, 1.0 - x)
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log(1.0 - x)) / a
    tiny = 1e-300
    c, d = 1.0, 1.0 - (a + b) * x / (a + 1.0)
    d = 1.0 / (d if abs(d) > tiny else tiny)
    f = d
    for m in range(1, 300):
        for step in (0, 1):
            if step == 0:
                num = m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m))
            else:
                num = -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))
            d = 1.0 + num * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + num / c
            c = c if abs(c) > tiny else tiny
            f *= c * d
        if abs(c * d - 1.0) < 1e-12:
            break
    return front * f


def _noise_crit(z, df):
    """The critical value the margin multiplies the SE by.

    noise_z sets the confidence (1.96: 2.5% in each tail). With few samples the
    SE is itself estimated, so the gap over SE follows Student's t, not the
    normal: at 5 + 5 goals (about 8 degrees of freedom) 1.96 lets 8.4% of
    no-difference runs past instead of 5%. This returns the t value with the
    same tail as z at df (Welch-Satterthwaite), and z itself when df is None.
    """
    if df is None or not math.isfinite(df) or df <= 0:
        return z
    tail = 0.5 * math.erfc(z / math.sqrt(2.0))
    lo, hi = z, max(z, 1.0) * 1000.0
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if 0.5 * _betainc(df / 2.0, 0.5, df / (df + mid * mid)) > tail:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _welch_df(vb, nb, vv, nv):
    """Welch-Satterthwaite degrees of freedom of the gap's SE, or None when both arms are flat."""
    a, b = vb / nb, vv / nv
    den = (a * a / (nb - 1) if a else 0.0) + (b * b / (nv - 1) if b else 0.0)
    return (a + b) ** 2 / den if den > 0 else None


def _noise_verdict(exp, config):
    """Decide an experiment's outcome from its samples, with a noise-aware margin.

    Parity twin: core/scripts/meta-experiment.py::noise_verdict. The two may
    not import each other (core/BOUNDARY.md), so keep them identical.

    Before 2026-12-02 the gate adopted whenever variant_avg - baseline_avg
    exceeded a fixed 0.05, with no estimate of how much two runs of the SAME
    configuration differ. arXiv 2611.23068 (10M+ calls, 7 methods, 6 models)
    found typical method gaps smaller than run-to-run gaps and selection on
    noisy scores no better than random; arXiv 2611.10787 (TRUST) cut bad
    acceptances from 45.6% to 2.8% with a noise-aware test. This is the
    smallest step in that direction: margin = max(threshold, t * SE) with SE the
    pooled standard error of the two arm means and t the Student value with
    noise_z's tail at the Welch degrees of freedom (_noise_crit), so a 5 + 5 goal
    run is held to the confidence noise_z names, not a looser one. Fewer than 2 samples in either
    arm cannot estimate noise, so the outcome is inconclusive with
    reason insufficient_data rather than a delta computed from nothing.

    kind == "aa" (variant == baseline): the outcome says whether the measured
    gap stayed inside the margin (aa_within_noise) or crossed it
    (aa_false_signal), and fixed_gate_outcome records what the old fixed-0.05
    gate would have done with the same data.
    """
    exp_cfg = (config or {}).get("experiments", {}) or {}
    threshold = float(exp_cfg.get("significance_threshold", 0.05))
    z = float(exp_cfg.get("noise_z", 1.96))
    metrics = exp.get("metrics", {}) or {}
    nb, mb, vb = _arm_stats(metrics.get("baseline", []) or [])
    nv, mv, vv = _arm_stats(metrics.get("variant", []) or [])
    delta = (mv - mb) if (nb and nv) else 0.0
    out = {"delta": delta, "n_baseline": nb, "n_variant": nv,
           "se": None, "margin": threshold, "reason": None}
    if vb is None or vv is None:
        out["reason"] = "insufficient_data"
        out["outcome"] = "inconclusive"
    else:
        se = math.sqrt(vb / nb + vv / nv)
        margin = max(threshold, _noise_crit(z, _welch_df(vb, nb, vv, nv)) * se)
        out["se"] = se
        out["margin"] = margin
        if delta > margin:
            out["outcome"] = "adopted"
        elif delta < -margin:
            out["outcome"] = "reverted"
        else:
            out["outcome"] = "inconclusive"
    if exp.get("kind") == "aa":
        fixed = ("adopted" if delta > threshold
                 else "reverted" if delta < -threshold else "inconclusive")
        out["fixed_gate_outcome"] = fixed
        if out["reason"] == "insufficient_data":
            out["outcome"] = "inconclusive"
        else:
            out["outcome"] = ("aa_within_noise" if abs(delta) <= out["margin"]
                              else "aa_false_signal")
    return out


def _record_sample(exp, learning_value, goal_id, goals_per_phase, live=_UNREAD):
    """Append one goal's learning_value to the arm it was actually measured under.

    Returns a dict describing what happened, or None when goal_id (the close
    key, so each recurring close counts once) was already recorded.

    kind "aa": both arms hold the same value, so the arm alternates every
    goals_per_phase goals; nothing about the strategy changes.

    A/B: the arm is read from the strategy field's LIVE value at record time
    (live), never from a phase counter. Nothing here or in aspirations-evolve
    sets a variant on a schedule, because a scheduled set could leave an
    unproven value live after resolve (PR 24 review, 2026-12-04). A sample
    whose live value matches neither arm, or that could not be read, is
    skipped rather than filed under the wrong arm.
    """
    value = float(learning_value)
    if not math.isfinite(value):
        return {"id": exp.get("id"), "skipped": "non_finite_learning_value"}
    recorded = exp.setdefault("recorded_goals", [])
    if goal_id and goal_id in recorded:
        return None
    if exp.get("kind") == "aa":
        phase = exp.get("phase", "baseline")
        if phase not in ("baseline", "variant"):
            phase = "baseline"
    else:
        if live is _UNREAD:
            return {"id": exp.get("id"), "skipped": "live_value_unreadable"}
        if _same_value(live, exp.get("baseline_value")):
            phase = "baseline"
        elif _same_value(live, exp.get("variant_value")):
            phase = "variant"
        else:
            return {"id": exp.get("id"), "skipped": "live_value_matches_neither_arm"}
    metrics = exp.setdefault("metrics", {"baseline": [], "variant": []})
    metrics.setdefault("baseline", [])
    metrics.setdefault("variant", [])
    metrics[phase].append(round(value, 6))
    if goal_id:
        recorded.append(goal_id)
    exp["total_goals"] = int(exp.get("total_goals", 0)) + 1
    out = {"id": exp.get("id"), "phase": phase, "total_goals": exp["total_goals"],
           "n_baseline": len(metrics["baseline"]),
           "n_variant": len(metrics["variant"])}
    if exp.get("kind") == "aa":
        exp["phase_goals"] = int(exp.get("phase_goals", 0)) + 1
        if goals_per_phase > 0 and exp["phase_goals"] >= goals_per_phase:
            new_phase = "variant" if phase == "baseline" else "baseline"
            exp["phase"] = new_phase
            exp["phase_goals"] = 0
            out["phase_changed_to"] = new_phase
    return out


def _same_value(a, b):
    """Equal as numbers when both parse as finite floats, else as strings."""
    try:
        fa, fb = float(a), float(b)
        if math.isfinite(fa) and math.isfinite(fb):
            return abs(fa - fb) <= 1e-9
    except (TypeError, ValueError):
        pass
    return a is not None and b is not None and str(a) == str(b)


def _live_value(strategy_path, dotpath, read):
    """The field's current value in the strategy file, or _UNREAD."""
    try:
        if not strategy_path.exists():
            return _UNREAD
        current = read(strategy_path)
    except Exception:  # noqa: BLE001 - a read failure must only skip the sample
        return _UNREAD
    for part in re.sub(r"\[(\d+)\]", r".\1", str(dotpath)).lstrip(".").split("."):
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return _UNREAD
        elif isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return _UNREAD
    return current


# ---------------------------------------------------------------------------
def _resolve_dotpath(data, dotpath):
    """Read-only dotpath resolution — an EXISTENCE check, never a mutation.

    Returns (found, deepest_container, resolved_prefix). On a miss the container
    is the last level successfully navigated, so the caller can name the keys
    that ARE available there.

    Deliberately not the meta-yaml navigator, which "creates intermediate dicts
    as needed for set operations" and therefore can never report a missing
    segment — it materialises one. A setter's navigator is the wrong instrument
    for a validity check (g-115-5154). Parity twin:
    core/scripts/meta-experiment.py::resolve_dotpath.
    """
    parts = re.sub(r"\[(\d+)\]", r".\1", str(dotpath)).lstrip(".").split(".")
    current = data
    prefix: List[str] = []
    for part in parts:
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return False, current, ".".join(prefix)
        elif isinstance(current, dict):
            if part not in current:
                return False, current, ".".join(prefix)
            current = current[part]
        else:
            return False, current, ".".join(prefix)
        prefix.append(part)
    return True, None, str(dotpath)


# POST /v1/meta/experiment/create
# ---------------------------------------------------------------------------

def create(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    try:
        body = json.loads(ctx.body.decode("utf-8")) if ctx.body else {}
    except (ValueError, AttributeError):
        return Response.error(400, "invalid_body", "request body must be JSON")
    if not isinstance(body, dict):
        return Response.error(400, "invalid_body", "request body must be a JSON object")

    strategy = body.get("strategy")
    field = body.get("field")
    baseline = body.get("baseline")
    variant = body.get("variant")
    is_aa = bool(body.get("aa"))
    if is_aa and variant is None:
        variant = baseline
    if strategy is None or field is None or baseline is None or variant is None:
        return Response.error(400, "missing_param",
                              "strategy, field, baseline, variant are required")
    try:
        baseline_value = float(baseline)
        variant_value = float(variant)
    except (ValueError, TypeError):
        return Response.error(400, "invalid_param", "baseline and variant must be floats")
    if is_aa and variant_value != baseline_value:
        return Response.error(400, "invalid_param",
                              "an A/A experiment needs variant == baseline")

    max_concurrent = _config(ctx).get("experiments", {}).get("max_concurrent", 1)
    active_path = _active_path(ctx)
    base_dir = ctx.paths.meta
    agent = _agent_name(ctx)

    assert_not_cruft(active_path.parent, "mkdir (meta_experiment)")
    active_path.parent.mkdir(parents=True, exist_ok=True)

    def _cycle():
        # force_fresh matters most HERE: both the max_concurrent check and
        # _next_id are derived from the list this read returns. A cache-TTL read
        # lets two boxes mint the same exp-NNN and each overwrite the other's,
        # silently — the retry re-derives both against the peer's landed write.
        active = _read_yaml(active_path, force_fresh=True)
        experiments = active.get("experiments", [])
        if len(experiments) >= max_concurrent:
            # No write — locked_rmw makes exactly one pass and returns this.
            return Response.error(409, "max_concurrent",
                                  "Max {} concurrent experiments".format(max_concurrent))
        # : refuse a field that does not resolve in the target strategy
        # file. An experiment on a nonexistent field can never accumulate a
        # sample, so aspirations-evolve Step 0.7's "resolve only past
        # min_duration_goals" gate can never fire — the record sits `active`
        # forever, and that same step gates NEW experiments on `IF no active
        # experiment`, so ONE typo silently blocks all A/B experimentation from
        # then on. Nothing errors and nothing reports. Measured: exp-meta-001
        # (field `weights.x`, absent from goal-selection-strategy.yaml's 26
        # weight keys) held the single slot 6 days and would have held it
        # permanently.
        #
        # Fail-closed, and the guard-1562 enumeration is small: the only
        # programmatic caller is aspirations-evolve/SKILL.md:251, the active slot
        # is empty, and the only historical field value across every stored
        # experiment is `weights.x` — the defect itself.
        #
        # ORDER IS DELIBERATE: after the max_concurrent early-return, matching
        # core/scripts/meta-experiment.py::cmd_create exactly. The parity twins
        # must refuse in the same order or a caller sees a different error code
        # for the same input depending on which path served it. Cost is a
        # strategy-file re-read per locked_rmw retry, which is rare and cheap.
        # ctx.paths.meta, never a module constant (path-resolution.md).
        strategy_path = ctx.paths.meta / str(strategy)
        if not strategy_path.exists():
            return Response.error(400, "strategy_not_found",
                                  "strategy file not found: {}".format(strategy))
        _found, _container, _prefix = _resolve_dotpath(
            _read_yaml(strategy_path), field)
        if not _found:
            _avail = sorted(_container.keys()) if isinstance(_container, dict) else []
            return Response.error(
                400, "field_unresolved",
                "field '{}' does not resolve in {} (resolved as far as '{}'; keys there: {})".format(
                    field, strategy, _prefix or "(root)",
                    ", ".join(_avail) if _avail else "(none)"))
        exp_id = _next_id(experiments)
        experiment = {
            "id": exp_id,
            "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "strategy_file": strategy,
            "field": field,
            "baseline_value": baseline_value,
            "variant_value": variant_value,
            "status": "active",
            "phase": "baseline",
            "total_goals": 0,
            "metrics": {"baseline": [], "variant": []},
        }
        if is_aa:
            experiment["kind"] = "aa"
        experiments.append(experiment)
        active["experiments"] = experiments
        _validate_no_surrogates(active, active_path)
        history.snapshot(active_path, base_dir, agent)
        _atomic_write_yaml(active_path, active)
        changelog.append(base_dir, agent, active_path, "edit")

        created = {"status": "created", "id": exp_id,
                   "strategy": strategy, "field": field}
        if is_aa:
            created["kind"] = "aa"
        return Response.text(json.dumps(created) + "\n",
                             content_type="application/json")

    return file_locks.locked_rmw(active_path, _cycle)


# ---------------------------------------------------------------------------
# GET /v1/meta/experiment/status
# ---------------------------------------------------------------------------

def status(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    active = _read_yaml(_active_path(ctx))
    experiments = active.get("experiments", [])
    exp_id = ctx.query.get("id")
    if exp_id:
        for exp in experiments:
            if exp.get("id") == exp_id:
                return Response.text(
                    json.dumps(exp, ensure_ascii=False, default=str) + "\n",
                    content_type="application/json")
        return Response.error(404, "not_found", "Experiment {} not found".format(exp_id))
    return Response.text(
        json.dumps({"active_experiments": len(experiments), "experiments": experiments},
                   ensure_ascii=False, default=str) + "\n",
        content_type="application/json")


# ---------------------------------------------------------------------------
# POST /v1/meta/experiment/resolve
# ---------------------------------------------------------------------------

def resolve(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    try:
        body = json.loads(ctx.body.decode("utf-8")) if ctx.body else {}
    except (ValueError, AttributeError):
        return Response.error(400, "invalid_body", "request body must be JSON")
    if not isinstance(body, dict):
        return Response.error(400, "invalid_body", "request body must be a JSON object")
    exp_id = (body.get("id") or "").strip()
    if not exp_id:
        return Response.error(400, "missing_param", "id is required")

    active_path = _active_path(ctx)
    completed_path = _completed_path(ctx)
    config = _config(ctx)
    out: Dict[str, Any] = {}

    # Both files are write-class (b), and before  BOTH reads happened
    # entirely outside any lock — the widest RMW window of the five cured sites.
    # Each file now gets its own locked_rmw with a fresh in-cycle read. The two
    # writes remain NON-atomic across files (faithful to CLI, unchanged here):
    # locked_rmw fences one object, so a cross-file transaction is out of its
    # scope and out of this fix's.
    def _cycle_active():
        active = _read_yaml(active_path, force_fresh=True)
        experiments = active.get("experiments", [])

        target = None
        remaining = []
        for exp in experiments:
            if exp.get("id") == exp_id:
                target = exp
            else:
                remaining.append(exp)
        if not target:
            # No write — locked_rmw makes exactly one pass and returns this.
            return Response.error(404, "not_found",
                                  "Experiment {} not found".format(exp_id))

        verdict = _noise_verdict(target, config)
        outcome = verdict["outcome"]
        delta = verdict["delta"]

        target["resolved"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        target["outcome"] = outcome
        target["delta"] = round(delta, 6)
        target["status"] = "resolved"
        target["margin"] = round(verdict["margin"], 6)
        target["se"] = None if verdict["se"] is None else round(verdict["se"], 6)
        if verdict["reason"]:
            target["reason"] = verdict["reason"]
        if "fixed_gate_outcome" in verdict:
            target["fixed_gate_outcome"] = verdict["fixed_gate_outcome"]

        active["experiments"] = remaining
        _persist_unlocked(ctx, active_path, active)
        out["target"] = target
        out["outcome"] = outcome
        out["delta"] = delta
        return None

    not_found = file_locks.locked_rmw(active_path, _cycle_active)
    if not_found is not None:
        return not_found

    def _cycle_completed():
        completed = _read_yaml(completed_path, force_fresh=True)
        completed_list = completed.get("experiments", [])
        completed_list.append(out["target"])
        completed["experiments"] = completed_list
        _persist_unlocked(ctx, completed_path, completed)

    file_locks.locked_rmw(completed_path, _cycle_completed)

    target = out["target"]
    payload = {"status": "resolved", "id": exp_id, "outcome": target["outcome"],
               "delta": target["delta"], "margin": target["margin"], "se": target["se"]}
    for k in ("reason", "fixed_gate_outcome"):
        if k in target:
            payload[k] = target[k]
    return Response.text(json.dumps(payload) + "\n", content_type="application/json")


# ---------------------------------------------------------------------------
# POST /v1/meta/experiment/record
# ---------------------------------------------------------------------------

def record(ctx) -> "Response":  # type: ignore[name-defined]
    """Append one goal's learning_value to every active experiment.

    Before 2026-12-02 nothing wrote metrics.baseline / metrics.variant, so every
    resolve saw zero samples and returned inconclusive with delta 0 (both
    completed experiments on the fleet are exactly that). Called by
    core/scripts/state-update-audit.py after a successful imp@k snapshot.
    Parity twin: core/scripts/meta-experiment.py::cmd_record.
    """
    from ..server import Response
    try:
        body = json.loads(ctx.body.decode("utf-8")) if ctx.body else {}
    except (ValueError, AttributeError):
        return Response.error(400, "invalid_body", "request body must be JSON")
    if not isinstance(body, dict):
        return Response.error(400, "invalid_body", "request body must be a JSON object")
    try:
        value = float(body.get("learning_value"))
    except (TypeError, ValueError):
        value = None
    if value is None or not math.isfinite(value):
        return Response.error(400, "invalid_param", "learning_value must be a finite number")
    # Dedup key: the close key when given, so each recurring close counts once;
    # the bare goal id otherwise.
    goal_id = str(body.get("close_key") or body.get("goal_id") or "").strip()
    per_phase = int(_config(ctx).get("experiments", {}).get("goals_per_phase", 5))
    active_path = _active_path(ctx)

    def _cycle():
        active = _read_yaml(active_path, force_fresh=True)
        experiments = active.get("experiments", [])
        if not experiments:
            return Response.text(json.dumps({"status": "no_active"}) + "\n",
                                 content_type="application/json")
        results, skipped = [], []
        for exp in experiments:
            live = (_UNREAD if exp.get("kind") == "aa" else
                    _live_value(ctx.paths.meta / str(exp.get("strategy_file") or ""),
                                exp.get("field"), _read_yaml))
            r = _record_sample(exp, value, goal_id, per_phase, live)
            if r is None:
                skipped.append(exp.get("id"))
            else:
                results.append(r)
        if any("phase" in r for r in results):
            _persist_unlocked(ctx, active_path, active)
        return Response.text(
            json.dumps({"status": "recorded", "recorded": results,
                        "duplicate_skipped": skipped}) + "\n",
            content_type="application/json")

    return file_locks.locked_rmw(active_path, _cycle)


# ---------------------------------------------------------------------------
# GET /v1/meta/experiment/list
# ---------------------------------------------------------------------------

def list_experiments(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    completed_flag = ctx.query.get("completed")
    use_completed = completed_flag is not None and str(completed_flag).lower() not in ("", "0", "false", "no")
    path = _completed_path(ctx) if use_completed else _active_path(ctx)
    data = _read_yaml(path)
    experiments = data.get("experiments", [])

    # : an ACTIVE experiment holding zero samples cannot reach
    # min_duration_goals, so aspirations-evolve Step 0.7's resolution gate never
    # fires and the single slot stays occupied in silence. Surface it HERE —
    # this is the endpoint evolve reads (`meta-experiment.sh list --active`)
    # immediately before deciding `IF no active experiment`, so a stuck record
    # becomes visible at the exact moment it would otherwise block a new one.
    #
    # Report-only by design: never resolves, never mutates. An experiment can be
    # legitimately young, and auto-resolving on a wall clock would discard real
    # baselines — a human or the evolve step decides.
    #
    # THIS IS THE PATH THAT RUNS. The create-side validation was first written
    # into core/scripts/meta-experiment.py alone and was inert: the wrapper is
    # daemon-only (no CLI fallback since 2026-05-29), so the bogus field was
    # still accepted end-to-end. Parity twin: that file's cmd_list.
    stuck: List[Dict[str, Any]] = []
    if not use_completed:
        after_hours = _config(ctx).get("experiments", {}).get("stuck_after_hours", 48)
        now = datetime.now()
        for exp in experiments:
            if exp.get("total_goals", 0):
                continue
            created = exp.get("created")
            if not created:
                continue
            try:
                age_h = (now - datetime.strptime(created, "%Y-%m-%dT%H:%M:%S")).total_seconds() / 3600.0
            except (TypeError, ValueError):
                continue
            if age_h >= after_hours:
                stuck.append({
                    "id": exp.get("id"),
                    "field": exp.get("field"),
                    "strategy_file": exp.get("strategy_file"),
                    "age_hours": round(age_h, 1),
                    "total_goals": 0,
                    "why": ("zero samples past {}h — cannot reach min_duration_goals, so "
                            "Step 0.7 will never resolve it; it is occupying the single "
                            "slot. Verify the field resolves, then "
                            "`meta-experiment.sh resolve --id <id>`.".format(after_hours)),
                })

    out: Dict[str, Any] = {"count": len(experiments), "experiments": experiments}
    if stuck:
        out["stuck"] = stuck
        out["stuck_count"] = len(stuck)
    return Response.text(
        json.dumps(out, ensure_ascii=False, default=str) + "\n",
        content_type="application/json")


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def register(routes) -> None:
    routes[("POST", "/v1/meta/experiment/create")] = create
    routes[("GET", "/v1/meta/experiment/status")] = status
    routes[("POST", "/v1/meta/experiment/resolve")] = resolve
    routes[("GET", "/v1/meta/experiment/list")] = list_experiments
    routes[("POST", "/v1/meta/experiment/record")] = record
