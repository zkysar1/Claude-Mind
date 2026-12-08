#!/usr/bin/env python3
"""A/B experiment lifecycle management for meta-strategies.

Subcommands:
  create  — create a new experiment (baseline vs variant)
  status  — check experiment status
  record  — add one goal's learning_value to every active experiment
  resolve — resolve experiment (adopt variant or revert to baseline)
  list    — list active or completed experiments

A/A noise check (p19 paper note, 2026-12-02): `create --aa` starts an
experiment whose variant equals its baseline, so any gap it measures is noise.
`resolve` no longer compares the mean gap to the fixed significance_threshold
alone: the margin is max(significance_threshold, t * pooled standard
error), t being Student's t with noise_z's tail at the Welch degrees of
freedom, so a gap the data cannot tell from run-to-run noise stays
inconclusive. Parity twin: mind_api/src/meta/meta_experiment.py.
"""

import argparse
import json
import math
import re
import sys
from datetime import datetime

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import META_DIR, CONFIG_DIR



# Sentinel: a strategy field whose live value could not be read.
_UNREAD = object()

def read_yaml(path):
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if data is not None else {}


def write_yaml(path, data):
    """Atomically write YAML with locking and history."""
    from _fileops import locked_write_yaml
    locked_write_yaml(path, data)


def next_id(experiments):
    """Generate next experiment ID."""
    existing = [e.get("id", "") for e in experiments]
    max_num = 0
    for eid in existing:
        if eid.startswith("exp-meta-"):
            try:
                num = int(eid.split("-")[-1])
                max_num = max(max_num, num)
            except ValueError:
                pass
    return f"exp-meta-{max_num + 1:03d}"


def resolve_dotpath(data, dotpath):
    """Read-only dotpath resolution — an EXISTENCE check, never a mutation.

    Returns (found, value, deepest_container, resolved_prefix). On a miss,
    deepest_container is the last thing successfully navigated into, so the
    caller can name the keys that ARE available at that level.

    Deliberately NOT meta-yaml.navigate(): that helper "creates intermediate
    dicts as needed for set operations", so it can never report a missing
    segment — it materialises one. A setter's navigator is the wrong instrument
    for a validity check (g-115-5154).
    """
    parts = re.sub(r"\[(\d+)\]", r".\1", dotpath).lstrip(".").split(".")
    current = data
    prefix = []
    for part in parts:
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return False, None, current, ".".join(prefix)
        elif isinstance(current, dict):
            if part not in current:
                return False, None, current, ".".join(prefix)
            current = current[part]
        else:
            return False, None, current, ".".join(prefix)
        prefix.append(part)
    return True, current, None, dotpath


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


def noise_verdict(exp, config):
    """Decide an experiment's outcome from its samples, with a noise-aware margin.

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


def record_sample(exp, learning_value, goal_id, goals_per_phase, live=_UNREAD):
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


def cmd_create(args):
    """Create a new A/B experiment."""
    active = read_yaml(META_DIR / "experiments" / "active-experiments.yaml")
    experiments = active.get("experiments", [])

    # Check max concurrent
    config = read_yaml(CONFIG_DIR / "meta.yaml")
    max_concurrent = config.get("experiments", {}).get("max_concurrent", 1)
    if len(experiments) >= max_concurrent:
        print(json.dumps({"error": f"Max {max_concurrent} concurrent experiments"}), file=sys.stderr)
        sys.exit(1)

    # : refuse a field that does not resolve in the target strategy
    # file. An experiment on a nonexistent field can never accumulate a sample,
    # so aspirations-evolve Step 0.7's "resolve only past min_duration_goals"
    # gate can never fire — the record sits `active` forever, and that same step
    # gates NEW experiments on `IF no active experiment`, so ONE typo silently
    # blocks all A/B experimentation from that point on. Nothing errors and
    # nothing reports. Measured: exp-meta-001 (field `weights.x`, which does not
    # exist in goal-selection-strategy.yaml's 26 weight keys) held the single
    # slot for 6 days and would have held it permanently.
    #
    # Fail-closed is safe here and the enumeration is small (guard-1562): the
    # ONLY programmatic caller is aspirations-evolve/SKILL.md:251, the active
    # slot is empty, and the sole historical field value across every stored
    # experiment is `weights.x` — the defect itself. Zero legitimate existing
    # patterns are refused by this check.
    #
    # This is the only moment the author can still correct the typo, which is
    # why it refuses rather than warns.
    strategy_path = META_DIR / args.strategy
    if not strategy_path.exists():
        print(json.dumps({
            "error": f"strategy file not found: {args.strategy}",
            "resolved_to": str(strategy_path),
        }), file=sys.stderr)
        sys.exit(1)
    found, _value, container, resolved_prefix = resolve_dotpath(
        read_yaml(strategy_path), args.field)
    if not found:
        print(json.dumps({
            "error": f"field '{args.field}' does not resolve in {args.strategy}",
            "resolved_prefix": resolved_prefix or "(root)",
            "available_keys_at_prefix": (sorted(container.keys())
                                         if isinstance(container, dict) else []),
        }), file=sys.stderr)
        sys.exit(1)

    variant = args.baseline if (args.aa and args.variant is None) else args.variant
    if variant is None:
        print(json.dumps({"error": "--variant is required unless --aa"}), file=sys.stderr)
        sys.exit(1)
    if args.aa and float(variant) != float(args.baseline):
        print(json.dumps({"error": "an A/A experiment needs variant == baseline"}), file=sys.stderr)
        sys.exit(1)

    exp_id = next_id(experiments)
    experiment = {
        "id": exp_id,
        "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "strategy_file": args.strategy,
        "field": args.field,
        "baseline_value": float(args.baseline),
        "variant_value": float(variant),
        "status": "active",
        "phase": "baseline",
        "total_goals": 0,
        "metrics": {"baseline": [], "variant": []},
    }
    if args.aa:
        experiment["kind"] = "aa"

    experiments.append(experiment)
    active["experiments"] = experiments
    write_yaml(META_DIR / "experiments" / "active-experiments.yaml", active)

    created = {"status": "created", "id": exp_id, "strategy": args.strategy, "field": args.field}
    if args.aa:
        created["kind"] = "aa"
    print(json.dumps(created))


def cmd_record(args):
    """Record one goal's learning_value into every active experiment."""
    try:
        value = float(args.learning_value)
    except (TypeError, ValueError):
        value = None
    if value is None or not math.isfinite(value):
        print(json.dumps({"error": "--learning-value must be a finite number"}), file=sys.stderr)
        sys.exit(1)
    # Dedup key: the close key when given, so each recurring close counts once;
    # the bare goal id otherwise.
    key = (args.close_key or args.goal_id or "").strip()
    path = META_DIR / "experiments" / "active-experiments.yaml"
    active = read_yaml(path)
    experiments = active.get("experiments", [])
    if not experiments:
        print(json.dumps({"status": "no_active"}))
        return
    config = read_yaml(CONFIG_DIR / "meta.yaml")
    per_phase = int(config.get("experiments", {}).get("goals_per_phase", 5))
    results, skipped = [], []
    for exp in experiments:
        live = (_UNREAD if exp.get("kind") == "aa" else
                _live_value(META_DIR / str(exp.get("strategy_file") or ""),
                            exp.get("field"), read_yaml))
        r = record_sample(exp, value, key, per_phase, live)
        if r is None:
            skipped.append(exp.get("id"))
        else:
            results.append(r)
    if any("phase" in r for r in results):
        write_yaml(path, active)
    print(json.dumps({"status": "recorded", "recorded": results,
                      "duplicate_skipped": skipped}))


def cmd_status(args):
    """Check experiment status."""
    active = read_yaml(META_DIR / "experiments" / "active-experiments.yaml")
    experiments = active.get("experiments", [])

    if args.id:
        for exp in experiments:
            if exp["id"] == args.id:
                print(json.dumps(exp, ensure_ascii=False, default=str))
                return
        print(json.dumps({"error": f"Experiment {args.id} not found"}), file=sys.stderr)
        sys.exit(1)
    else:
        print(json.dumps({"active_experiments": len(experiments), "experiments": experiments}, ensure_ascii=False, default=str))


def cmd_resolve(args):
    """Resolve an experiment: adopt variant or revert to baseline."""
    active = read_yaml(META_DIR / "experiments" / "active-experiments.yaml")
    completed = read_yaml(META_DIR / "experiments" / "completed-experiments.yaml")
    experiments = active.get("experiments", [])
    completed_list = completed.get("experiments", [])

    target = None
    remaining = []
    for exp in experiments:
        if exp["id"] == args.id:
            target = exp
        else:
            remaining.append(exp)

    if not target:
        print(json.dumps({"error": f"Experiment {args.id} not found"}), file=sys.stderr)
        sys.exit(1)

    # Compute result (noise-aware margin; see noise_verdict)
    config = read_yaml(CONFIG_DIR / "meta.yaml")
    verdict = noise_verdict(target, config)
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

    completed_list.append(target)
    completed["experiments"] = completed_list
    active["experiments"] = remaining

    write_yaml(META_DIR / "experiments" / "active-experiments.yaml", active)
    write_yaml(META_DIR / "experiments" / "completed-experiments.yaml", completed)

    print(json.dumps(_resolve_payload(args.id, target)))


def _resolve_payload(exp_id, target):
    """resolve's stdout. The first four keys are the pre-2026-12-02 shape."""
    out = {"status": "resolved", "id": exp_id, "outcome": target["outcome"],
           "delta": target["delta"], "margin": target["margin"], "se": target["se"]}
    for k in ("reason", "fixed_gate_outcome"):
        if k in target:
            out[k] = target[k]
    return out


def cmd_list(args):
    """List experiments."""
    if args.completed:
        data = read_yaml(META_DIR / "experiments" / "completed-experiments.yaml")
        experiments = data.get("experiments", [])
    else:
        data = read_yaml(META_DIR / "experiments" / "active-experiments.yaml")
        experiments = data.get("experiments", [])

    # : an ACTIVE experiment holding zero samples cannot reach
    # min_duration_goals, so Step 0.7's resolution gate never fires and the
    # single slot stays occupied in silence. Surface it HERE — this is the call
    # site aspirations-evolve reads (`meta-experiment.sh list --active`)
    # immediately before deciding `IF no active experiment`, so a stuck record
    # becomes visible at the exact moment it would otherwise block a new one.
    # Report-only by design: it never resolves or mutates. An experiment can be
    # legitimately young, and auto-resolving on a wall clock would discard real
    # baselines; a human or the evolve step decides.
    stuck = []
    if not args.completed:
        config = read_yaml(CONFIG_DIR / "meta.yaml")
        after_hours = config.get("experiments", {}).get("stuck_after_hours", 48)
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
                    "why": ("zero samples past " + str(after_hours) + "h — cannot reach "
                            "min_duration_goals, so Step 0.7 will never resolve it; "
                            "it is occupying the single slot. Verify the field resolves, "
                            "then `meta-experiment.sh resolve --id <id>`."),
                })

    out = {"count": len(experiments), "experiments": experiments}
    if stuck:
        out["stuck"] = stuck
        out["stuck_count"] = len(stuck)
    print(json.dumps(out, ensure_ascii=False, default=str))


def build_parser():
    parser = argparse.ArgumentParser(description="A/B experiment management")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="Create experiment")
    p_create.add_argument("--strategy", required=True)
    p_create.add_argument("--field", required=True)
    p_create.add_argument("--baseline", required=True)
    p_create.add_argument("--variant", default=None)
    p_create.add_argument("--aa", action="store_true",
                          help="A/A noise check: variant defaults to and must equal baseline")

    p_record = sub.add_parser("record", help="Record a goal's learning_value")
    p_record.add_argument("--learning-value", required=True)
    p_record.add_argument("--goal-id", default="")
    p_record.add_argument("--close-key", default="",
                          help="Idempotency key for this close (goal_id:timestamp)")

    p_status = sub.add_parser("status", help="Check status")
    p_status.add_argument("--id", default=None)

    p_resolve = sub.add_parser("resolve", help="Resolve experiment")
    p_resolve.add_argument("--id", required=True)

    p_list = sub.add_parser("list", help="List experiments")
    p_list.add_argument("--completed", action="store_true")

    return parser


DISPATCH = {
    "create": cmd_create,
    "status": cmd_status,
    "record": cmd_record,
    "resolve": cmd_resolve,
    "list": cmd_list,
}


def main():
    parser = build_parser()
    args = parser.parse_args()
    DISPATCH[args.command](args)


if __name__ == "__main__":
    main()
