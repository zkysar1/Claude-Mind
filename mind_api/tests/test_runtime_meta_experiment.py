"""POST /v1/meta/experiment/{create,resolve} + GET .../{status,list}.

Layers:
  1. HTTP round-trip (running_daemon): create + status read-back, list,
     resolve, max_concurrent 409, not-found 404, bad-float 400.
  2. Byte-compat (direct handler vs the REAL CLI meta-experiment.py):
       - create stdout (timestamp-free) byte-identical + written
         active-experiments.yaml byte-compat (timestamp-normalised, CSafeDumper,
         history + changelog side-effects present).
       - status/list stdout byte-for-byte (ensure_ascii=False, default=str).
       - resolve stdout (delta deterministic) byte-identical + both written
         files byte-compat (timestamp-normalised).

META-scoped; CLI redirected via MIND_META; CONFIG (max_concurrent=1,
significance_threshold=0.05) is the real core/config/meta.yaml read by both.
Agent set to alpha on both sides so changelog attribution matches.
"""
from __future__ import annotations

import json
from datetime import datetime
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_PY = REPO_ROOT / "core" / "scripts" / "meta-experiment.py"


def _seed_active(meta, experiments):
    exp_dir = meta / "experiments"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "active-experiments.yaml").write_text(
        yaml.dump({"experiments": experiments}, Dumper=yaml.CSafeDumper,
                  default_flow_style=False, allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def _seed_strategy(meta):
    """: create now REFUSES a field that does not resolve in the target
    strategy file, so a fixture that ships no strategy file makes every create
    400. Seed a minimal one carrying the weights these tests reference.

    Note what this fixture caught: the tests previously used `weights.novelty`,
    which does not exist — the live key is `weights.novelty_bonus`. The suite was
    itself encoding the exact defect the gate now refuses.
    """
    (meta / "goal-selection-strategy.yaml").write_text(
        yaml.dump({"weights": {"novelty_bonus": 1.0, "priority": 1.0}},
                  Dumper=yaml.CSafeDumper, default_flow_style=False,
                  allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def _setup(tmp_path, name="x"):
    base = tmp_path / name
    meta = base / "meta"
    agent = base / "agents" / "alpha"
    for d in (meta, agent):
        d.mkdir(parents=True, exist_ok=True)
    _seed_strategy(meta)
    return meta, agent


def _run_cli(meta, agent, args, check_rc=True):
    env = dict(os.environ)
    env["MIND_META"] = str(meta)
    env["MIND_WORLD"] = str(meta.parent / "world")
    env["MIND_AGENT"] = "alpha"
    env["MIND_AGENT_DIR"] = str(agent)
    proc = subprocess.run(
        [sys.executable, str(EXP_PY), *args],
        text=True, encoding="utf-8", env=env, cwd=str(REPO_ROOT),
        capture_output=True, timeout=60,
    )
    if check_rc:
        assert proc.returncode == 0, (
            f"CLI meta-experiment.py failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc


class _FakePaths:
    def __init__(self, meta, agent):
        self.meta = meta
        self.agent = agent
        self.project_root = REPO_ROOT


class _FakeCtx:
    def __init__(self, meta, agent, query=None, body=None, headers=None):
        self.paths = _FakePaths(meta, agent)
        self.query = query or {}
        self.body = body
        self.headers = headers if headers is not None else {"x-mind-agent": "alpha"}


_TS_RE = re.compile(r'(created|resolved):\s*\S+')


def _norm(text):
    return _TS_RE.sub(r'\1: <TS>', text)


def _http(port, method, path, query=None, body=None):
    qs = ("?" + urllib.parse.urlencode(query)) if query else ""
    url = f"http://127.0.0.1:{port}{path}{qs}"
    data = body.encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, method=method, data=data)
    req.add_header("X-Mind-Agent", "alpha")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, resp.read().decode("utf-8")


_RESOLVABLE = {
    "id": "exp-meta-001", "created": "2026-05-01T00:00:00",
    "strategy_file": "goal-selection-strategy.yaml", "field": "weights.novelty_bonus",
    "baseline_value": 1.0, "variant_value": 1.5, "status": "active",
    "phase": "variant", "total_goals": 20,
    "metrics": {"baseline": [0.5, 0.5], "variant": [0.9, 0.9]},  # delta=+0.4 -> adopted
}


# ---------------------------------------------------------------------------
# HTTP round-trip
# ---------------------------------------------------------------------------

def test_create_then_status(running_daemon):
    pr, port = running_daemon
    _seed_strategy(pr / "meta")
    body = {"strategy": "goal-selection-strategy.yaml", "field": "weights.novelty_bonus",
            "baseline": 1.0, "variant": 1.5}
    status, out = _http(port, "POST", "/v1/meta/experiment/create", body=json.dumps(body))
    assert status == 200
    created = json.loads(out)
    assert created["status"] == "created" and created["id"].startswith("exp-meta-")
    status, out = _http(port, "GET", "/v1/meta/experiment/status")
    assert status == 200
    assert json.loads(out)["active_experiments"] >= 1


def test_create_max_concurrent_409(running_daemon):
    # First create fills the single slot; second must 409.
    pr, port = running_daemon
    _seed_strategy(pr / "meta")
    # : the strategy + field must RESOLVE, or the first create is
    # refused 400 and never fills the slot — the second then 400s too and this
    # test can no longer reach the 409 it exists to pin. The old synthetic
    # {"strategy": "s", "field": "f"} pair worked only because create validated
    # neither.
    body = {"strategy": "goal-selection-strategy.yaml", "field": "weights.novelty_bonus",
            "baseline": 1.0, "variant": 2.0}
    try:
        _http(port, "POST", "/v1/meta/experiment/create", body=json.dumps(body))
    except urllib.error.HTTPError:
        pass  # a prior test may have filled the slot already
    try:
        _http(port, "POST", "/v1/meta/experiment/create", body=json.dumps(body))
    except urllib.error.HTTPError as e:
        assert e.code == 409
        assert json.loads(e.read())["error"] == "max_concurrent"
    else:
        raise AssertionError("expected 409 at max_concurrent")


def test_create_bad_float_400(running_daemon):
    _, port = running_daemon
    body = {"strategy": "s", "field": "f", "baseline": "abc", "variant": 2.0}
    try:
        _http(port, "POST", "/v1/meta/experiment/create", body=json.dumps(body))
    except urllib.error.HTTPError as e:
        assert e.code == 400
    else:
        raise AssertionError("expected 400 for bad float")


def test_status_not_found_404(running_daemon):
    _, port = running_daemon
    try:
        _http(port, "GET", "/v1/meta/experiment/status", {"id": "exp-meta-999"})
    except urllib.error.HTTPError as e:
        assert e.code == 404
    else:
        raise AssertionError("expected 404 for unknown experiment")


def test_list_route(running_daemon):
    _, port = running_daemon
    status, out = _http(port, "GET", "/v1/meta/experiment/list", {"completed": "1"})
    assert status == 200
    assert "count" in json.loads(out)


# ---------------------------------------------------------------------------
# Byte-compat
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not EXP_PY.exists(), reason="core/scripts/meta-experiment.py missing")
class TestByteCompat:
    def test_create(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        cli_meta, cli_agent = _setup(tmp_path, "cli")
        dmn_meta, dmn_agent = _setup(tmp_path, "dmn")
        args = ["create", "--strategy", "goal-selection-strategy.yaml",
                "--field", "weights.novelty_bonus", "--baseline", "1.0", "--variant", "1.5"]
        cli_out = _run_cli(cli_meta, cli_agent, args).stdout
        body = {"strategy": "goal-selection-strategy.yaml", "field": "weights.novelty_bonus",
                "baseline": 1.0, "variant": 1.5}
        resp = meta_experiment.create(
            _FakeCtx(dmn_meta, dmn_agent, body=json.dumps(body).encode("utf-8")))
        assert resp.status == 200
        assert resp.body.decode("utf-8") == cli_out  # timestamp-free stdout
        cli_yaml = (cli_meta / "experiments" / "active-experiments.yaml").read_text(encoding="utf-8")
        dmn_yaml = (dmn_meta / "experiments" / "active-experiments.yaml").read_text(encoding="utf-8")
        assert _norm(dmn_yaml) == _norm(cli_yaml)
        # First create: file was new -> NO history snapshot (matches CLI
        # save_history), but a changelog entry IS appended.
        assert not (dmn_meta / ".history" / "snapshots" / "experiments" / "active-experiments.yaml").exists()
        assert (dmn_meta / "changelog.jsonl").exists()

    def test_create_409(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        _seed_active(meta, [dict(_RESOLVABLE)])  # 1 active == max_concurrent
        proc = _run_cli(meta, agent, [
            "create", "--strategy", "s", "--field", "f",
            "--baseline", "1", "--variant", "2"], check_rc=False)
        assert proc.returncode == 1  # CLI sys.exit(1)
        resp = meta_experiment.create(_FakeCtx(meta, agent, body=json.dumps(
            {"strategy": "s", "field": "f", "baseline": 1, "variant": 2}).encode("utf-8")))
        assert resp.status == 409

    def test_status_single(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        _seed_active(meta, [dict(_RESOLVABLE)])
        cli = _run_cli(meta, agent, ["status", "--id", "exp-meta-001"]).stdout
        resp = meta_experiment.status(_FakeCtx(meta, agent, query={"id": "exp-meta-001"}))
        assert resp.body.decode("utf-8") == cli

    def test_status_all(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        _seed_active(meta, [dict(_RESOLVABLE)])
        cli = _run_cli(meta, agent, ["status"]).stdout
        resp = meta_experiment.status(_FakeCtx(meta, agent))
        assert resp.body.decode("utf-8") == cli

    def test_status_missing_file_empty(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)  # no experiments dir
        cli = _run_cli(meta, agent, ["status"]).stdout
        resp = meta_experiment.status(_FakeCtx(meta, agent))
        assert resp.body.decode("utf-8") == cli
        assert json.loads(resp.body.decode("utf-8"))["active_experiments"] == 0

    def test_list_active(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        _seed_active(meta, [dict(_RESOLVABLE)])
        cli = _run_cli(meta, agent, ["list"]).stdout
        resp = meta_experiment.list_experiments(_FakeCtx(meta, agent))
        assert resp.body.decode("utf-8") == cli

    def test_resolve(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        cli_meta, cli_agent = _setup(tmp_path, "cli")
        dmn_meta, dmn_agent = _setup(tmp_path, "dmn")
        _seed_active(cli_meta, [dict(_RESOLVABLE)])
        _seed_active(dmn_meta, [dict(_RESOLVABLE)])
        cli_out = _run_cli(cli_meta, cli_agent, ["resolve", "--id", "exp-meta-001"]).stdout
        resp = meta_experiment.resolve(
            _FakeCtx(dmn_meta, dmn_agent, body=json.dumps({"id": "exp-meta-001"}).encode("utf-8")))
        assert resp.status == 200
        assert resp.body.decode("utf-8") == cli_out  # outcome=adopted, delta=0.4
        out = json.loads(cli_out)
        assert out["outcome"] == "adopted" and out["delta"] == 0.4
        for fname in ("active-experiments.yaml", "completed-experiments.yaml"):
            cli_y = (cli_meta / "experiments" / fname).read_text(encoding="utf-8")
            dmn_y = (dmn_meta / "experiments" / fname).read_text(encoding="utf-8")
            assert _norm(dmn_y) == _norm(cli_y), fname
        # active-experiments.yaml pre-existed -> resolve DOES snapshot it.
        assert (dmn_meta / ".history" / "snapshots" / "experiments" / "active-experiments.yaml").exists()
        assert (dmn_meta / "changelog.jsonl").exists()

    def test_resolve_not_found_404(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        _seed_active(meta, [dict(_RESOLVABLE)])
        proc = _run_cli(meta, agent, ["resolve", "--id", "exp-meta-999"], check_rc=False)
        assert proc.returncode == 1
        resp = meta_experiment.resolve(_FakeCtx(meta, agent, body=json.dumps(
            {"id": "exp-meta-999"}).encode("utf-8")))
        assert resp.status == 404


def test_create_refuses_field_that_does_not_resolve(running_daemon):
    """: a field absent from the target strategy file must be REFUSED.

    The defect this pins: an experiment on a nonexistent field can never
    accumulate a sample, so aspirations-evolve Step 0.7's `past
    min_duration_goals` resolution gate never fires, the record sits `active`
    forever, and that same step's `IF no active experiment` guard then blocks
    ALL A/B experimentation. Measured: exp-meta-001 (`weights.x`) held the
    single slot 6 days and would have held it permanently.

    NOTE the shape of the regression this file itself carried: before this fix,
    two tests here ASSERTED that creating on `weights.x` returns 200, and a
    third used `weights.novelty` — a key that does not exist either (the live
    key is `weights.novelty_bonus`). The suite encoded the defect as the
    contract.
    """
    pr, port = running_daemon
    _seed_strategy(pr / "meta")
    body = {"strategy": "goal-selection-strategy.yaml", "field": "weights.x",
            "baseline": 1.0, "variant": 1.5}
    try:
        _http(port, "POST", "/v1/meta/experiment/create", body=json.dumps(body))
    except urllib.error.HTTPError as exc:
        assert exc.code == 400
        detail = exc.read().decode("utf-8")
        # The message must NAME the valid keys — a bare refusal leaves the author
        # guessing, and guessing is what produced weights.x.
        assert "weights.x" in detail
        assert "novelty_bonus" in detail, detail
    else:
        raise AssertionError("create accepted a field that does not resolve")


def test_create_refuses_missing_strategy_file(running_daemon):
    """ companion: a strategy FILE that does not exist cannot host a
    field, so it is refused for the same reason and with the same fail-closed
    posture. Without this, a typo in the filename would slip past the field
    check by making every dotpath vacuously unresolvable."""
    pr, port = running_daemon
    _seed_strategy(pr / "meta")
    body = {"strategy": "no-such-strategy.yaml", "field": "weights.novelty_bonus",
            "baseline": 1.0, "variant": 1.5}
    try:
        _http(port, "POST", "/v1/meta/experiment/create", body=json.dumps(body))
    except urllib.error.HTTPError as exc:
        assert exc.code == 400
        assert "no-such-strategy.yaml" in exc.read().decode("utf-8")
    else:
        raise AssertionError("create accepted a nonexistent strategy file")


def test_list_surfaces_stuck_zero_sample_experiment(running_daemon):
    """ outcome 2: an active experiment that CANNOT progress must be
    surfaced, not left occupying the single slot until someone notices by hand.

    Zero samples means it can never reach min_duration_goals, so Step 0.7's
    resolution gate never fires; and that same step gates new experiments on
    `IF no active experiment`. Surfacing happens at the list endpoint because
    that is what evolve reads immediately before making that decision.

    Report-only: `stuck` is advisory. The record stays in `experiments` and
    nothing is resolved or mutated — a fresh experiment is legitimately young,
    and auto-resolving on a wall clock would discard real baselines.
    """
    pr, port = running_daemon
    _seed_strategy(pr / "meta")
    _seed_active(pr / "meta", [{
        "id": "exp-meta-001", "created": "2026-01-01T00:00:00",
        "strategy_file": "goal-selection-strategy.yaml", "field": "weights.x",
        "baseline_value": 1.0, "variant_value": 1.5, "status": "active",
        "phase": "baseline", "total_goals": 0,
        "metrics": {"baseline": [], "variant": []},
    }])
    status, out = _http(port, "GET", "/v1/meta/experiment/list")
    assert status == 200
    payload = json.loads(out)
    assert payload["count"] == 1, payload
    assert payload.get("stuck_count") == 1, payload
    entry = payload["stuck"][0]
    assert entry["id"] == "exp-meta-001"
    assert entry["total_goals"] == 0
    assert entry["age_hours"] > 48
    # The record itself is untouched — advisory, not a mutation.
    assert payload["experiments"][0]["status"] == "active"


def test_list_does_not_flag_a_fresh_zero_sample_experiment(running_daemon):
    """Negative control for the test above. A brand-new experiment also has zero
    samples, so a stuck-check keyed on sample count ALONE would flag every
    experiment the moment it is created. The age clause is what makes the signal
    mean anything, and without this control a always-fires bug would pass.
    """
    pr, port = running_daemon
    _seed_strategy(pr / "meta")
    _seed_active(pr / "meta", [{
        "id": "exp-meta-001",
        "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "strategy_file": "goal-selection-strategy.yaml",
        "field": "weights.novelty_bonus",
        "baseline_value": 1.0, "variant_value": 1.5, "status": "active",
        "phase": "baseline", "total_goals": 0,
        "metrics": {"baseline": [], "variant": []},
    }])
    status, out = _http(port, "GET", "/v1/meta/experiment/list")
    assert status == 200
    payload = json.loads(out)
    assert payload["count"] == 1
    assert "stuck" not in payload, payload
    assert "stuck_count" not in payload, payload


# ---------------------------------------------------------------------------
# A/A noise check (2026-12-02): record, noise-aware resolve, create --aa.
# Every case runs on BOTH twins (CLI core/scripts/meta-experiment.py and the
# daemon handler) and pins byte-identical stdout and written YAML.
# ---------------------------------------------------------------------------

# Means 0.5 vs 0.65 (delta +0.15). Sample variances 0.0333 and 0.0567, so the
# pooled SE is 0.15. With 4 + 4 samples the gap over its SE follows Student's t
# at about 5.6 Welch degrees of freedom, so the margin is t(0.975, 5.62) * 0.15
# = 0.373 (1.96 * 0.15 = 0.294 before 2026-12-05). The old fixed 0.05 gate would
# ADOPT this; the noise-aware gate calls it inconclusive.
_NOISY = {"baseline": [0.3, 0.7, 0.4, 0.6], "variant": [0.5, 0.9, 0.4, 0.8]}


def _exp(metrics, kind=None, phase="baseline", total=0):
    e = {
        "id": "exp-meta-001", "created": "2026-05-01T00:00:00",
        "strategy_file": "goal-selection-strategy.yaml", "field": "weights.novelty_bonus",
        "baseline_value": 1.0, "variant_value": 1.0 if kind == "aa" else 1.5,
        "status": "active", "phase": phase, "total_goals": total,
        "metrics": {"baseline": list(metrics["baseline"]),
                    "variant": list(metrics["variant"])},
    }
    if kind:
        e["kind"] = kind
    return e


def _both_resolve(tmp_path, exp):
    from mind_api.src.meta import meta_experiment
    cli_meta, cli_agent = _setup(tmp_path, "cli")
    dmn_meta, dmn_agent = _setup(tmp_path, "dmn")
    _seed_active(cli_meta, [dict(exp)])
    _seed_active(dmn_meta, [dict(exp)])
    cli_out = _run_cli(cli_meta, cli_agent, ["resolve", "--id", exp["id"]]).stdout
    resp = meta_experiment.resolve(_FakeCtx(
        dmn_meta, dmn_agent, body=json.dumps({"id": exp["id"]}).encode("utf-8")))
    assert resp.status == 200
    assert resp.body.decode("utf-8") == cli_out
    for fname in ("active-experiments.yaml", "completed-experiments.yaml"):
        cli_y = (cli_meta / "experiments" / fname).read_text(encoding="utf-8")
        dmn_y = (dmn_meta / "experiments" / fname).read_text(encoding="utf-8")
        assert _norm(dmn_y) == _norm(cli_y), fname
    return json.loads(cli_out)


@pytest.mark.skipif(not EXP_PY.exists(), reason="core/scripts/meta-experiment.py missing")
class TestNoiseAwareGate:
    def test_noisy_gap_is_inconclusive_not_adopted(self, tmp_path):
        out = _both_resolve(tmp_path, _exp(_NOISY))
        assert out["delta"] == 0.15
        assert out["se"] == 0.15
        assert out["margin"] == pytest.approx(0.3731, abs=1e-4)
        assert out["outcome"] == "inconclusive"
        assert "reason" not in out

    def test_clear_gap_is_still_adopted(self, tmp_path):
        out = _both_resolve(tmp_path, _exp(
            {"baseline": [0.40, 0.42, 0.38, 0.41], "variant": [0.80, 0.82, 0.79, 0.81]}))
        assert out["outcome"] == "adopted"
        assert out["delta"] > out["margin"]

    def test_zero_samples_says_insufficient_data(self, tmp_path):
        out = _both_resolve(tmp_path, _exp({"baseline": [], "variant": []}))
        assert out["outcome"] == "inconclusive"
        assert out["reason"] == "insufficient_data"
        assert out["se"] is None and out["margin"] == 0.05

    def test_aa_inside_noise_and_old_gate_would_have_adopted(self, tmp_path):
        out = _both_resolve(tmp_path, _exp(_NOISY, kind="aa"))
        assert out["outcome"] == "aa_within_noise"
        assert out["fixed_gate_outcome"] == "adopted"  # the false adoption the A/A run exposes

    def test_aa_gap_past_margin_is_a_false_signal(self, tmp_path):
        out = _both_resolve(tmp_path, _exp(
            {"baseline": [0.40, 0.42, 0.38, 0.41], "variant": [0.80, 0.82, 0.79, 0.81]},
            kind="aa"))
        assert out["outcome"] == "aa_false_signal"


# Five goals per arm, equal spread (sample SD 0.114 each), delta +0.15. The SE is
# 0.0721; 1.96 * SE = 0.141 would call the gap real, but at 8 degrees of freedom
# the 2.5% tail is t = 2.306, margin 0.166, so the gap is inside the noise.
_FIVE_EACH = {"baseline": [0.2, 0.4, 0.3, 0.5, 0.4],
              "variant": [0.35, 0.55, 0.45, 0.65, 0.55]}


def _crit_twins():
    """Both twins' _noise_crit, loaded without importing the CLI's path module."""
    import ast
    import math
    from mind_api.src.meta import meta_experiment
    tree = ast.parse(EXP_PY.read_text(encoding="utf-8"))
    ns = {"math": math}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in ("_betainc", "_noise_crit", "_welch_df"):
            exec(compile(ast.Module([node], []), str(EXP_PY), "exec"), ns)
    return ns, meta_experiment


@pytest.mark.skipif(not EXP_PY.exists(), reason="core/scripts/meta-experiment.py missing")
class TestSmallSampleMargin:
    """noise_z names a confidence; with few goals the margin must be Student's t at that tail."""

    def test_crit_matches_the_t_table_in_both_twins(self):
        cli, dmn = _crit_twins()
        for df, table in [(1, 12.706), (2, 4.303), (5, 2.571), (8, 2.306), (30, 2.042), (120, 1.980)]:
            assert cli["_noise_crit"](1.96, df) == pytest.approx(table, abs=2e-3), df
            assert dmn._noise_crit(1.96, df) == pytest.approx(table, abs=2e-3), df
        assert cli["_noise_crit"](1.96, None) == 1.96
        assert dmn._noise_crit(1.96, None) == 1.96
        assert cli["_noise_crit"](1.96, 1e7) == pytest.approx(1.96, abs=1e-3)

    def test_welch_df_and_flat_arms(self):
        cli, dmn = _crit_twins()
        for twin in (cli["_welch_df"], dmn._welch_df):
            assert twin(0.013, 5, 0.013, 5) == pytest.approx(8.0)
            assert twin(0.0, 5, 0.0, 5) is None

    def test_five_goal_ab_gap_inside_t_margin_is_not_adopted(self, tmp_path):
        out = _both_resolve(tmp_path, _exp(_FIVE_EACH))
        assert out["delta"] == pytest.approx(0.15)
        assert 1.96 * out["se"] < out["delta"] < out["margin"]
        assert out["margin"] == pytest.approx(0.1663, abs=1e-4)
        assert out["outcome"] == "inconclusive"

    def test_five_goal_aa_gap_inside_t_margin_is_within_noise(self, tmp_path):
        out = _both_resolve(tmp_path, _exp(_FIVE_EACH, kind="aa"))
        assert out["outcome"] == "aa_within_noise"
        assert out["fixed_gate_outcome"] == "adopted"


@pytest.mark.skipif(not EXP_PY.exists(), reason="core/scripts/meta-experiment.py missing")
class TestCreateAA:
    def test_create_aa_byte_compat(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        cli_meta, cli_agent = _setup(tmp_path, "cli")
        dmn_meta, dmn_agent = _setup(tmp_path, "dmn")
        cli_out = _run_cli(cli_meta, cli_agent, [
            "create", "--aa", "--strategy", "goal-selection-strategy.yaml",
            "--field", "weights.priority", "--baseline", "1.0"]).stdout
        resp = meta_experiment.create(_FakeCtx(dmn_meta, dmn_agent, body=json.dumps({
            "strategy": "goal-selection-strategy.yaml", "field": "weights.priority",
            "baseline": 1.0, "aa": True}).encode("utf-8")))
        assert resp.status == 200
        assert resp.body.decode("utf-8") == cli_out
        assert json.loads(cli_out)["kind"] == "aa"
        cli_y = (cli_meta / "experiments" / "active-experiments.yaml").read_text(encoding="utf-8")
        dmn_y = (dmn_meta / "experiments" / "active-experiments.yaml").read_text(encoding="utf-8")
        assert _norm(dmn_y) == _norm(cli_y)
        rec = yaml.safe_load(cli_y)["experiments"][0]
        assert rec["variant_value"] == rec["baseline_value"] == 1.0

    def test_create_aa_refuses_a_different_variant(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        proc = _run_cli(meta, agent, [
            "create", "--aa", "--strategy", "goal-selection-strategy.yaml",
            "--field", "weights.priority", "--baseline", "1.0", "--variant", "2.0"],
            check_rc=False)
        assert proc.returncode == 1
        resp = meta_experiment.create(_FakeCtx(meta, agent, body=json.dumps({
            "strategy": "goal-selection-strategy.yaml", "field": "weights.priority",
            "baseline": 1.0, "variant": 2.0, "aa": True}).encode("utf-8")))
        assert resp.status == 400


@pytest.mark.skipif(not EXP_PY.exists(), reason="core/scripts/meta-experiment.py missing")
class TestRecord:
    def _record_both(self, tmp_path, exp, values, live=None):
        """values: (key, learning_value) pairs. live: value to write into the
        strategy field before recording (None leaves the seed's 1.0)."""
        from mind_api.src.meta import meta_experiment
        cli_meta, cli_agent = _setup(tmp_path, "cli")
        dmn_meta, dmn_agent = _setup(tmp_path, "dmn")
        for m in (cli_meta, dmn_meta):
            if live is not None:
                (m / "goal-selection-strategy.yaml").write_text(
                    yaml.dump({"weights": {"novelty_bonus": live, "priority": 1.0}}),
                    encoding="utf-8")
        _seed_active(cli_meta, [dict(exp)])
        _seed_active(dmn_meta, [dict(exp)])
        outs = []
        for key, lv in values:
            cli_out = _run_cli(cli_meta, cli_agent, [
                "record", "--learning-value", str(lv), "--goal-id", key.split(":")[0],
                "--close-key", key]).stdout
            resp = meta_experiment.record(_FakeCtx(dmn_meta, dmn_agent, body=json.dumps(
                {"learning_value": str(lv), "goal_id": key.split(":")[0],
                 "close_key": key}).encode("utf-8")))
            assert resp.status == 200
            assert resp.body.decode("utf-8") == cli_out
            outs.append(json.loads(cli_out))
        cli_y = (cli_meta / "experiments" / "active-experiments.yaml").read_text(encoding="utf-8")
        dmn_y = (dmn_meta / "experiments" / "active-experiments.yaml").read_text(encoding="utf-8")
        assert _norm(dmn_y) == _norm(cli_y)
        return outs, yaml.safe_load(cli_y)["experiments"][0]

    def test_ab_sample_goes_to_the_live_arm_not_a_phase_counter(self, tmp_path):
        # PR 24 review note 2: the field only moves when evolve runs, so a
        # phase counter would file many samples under the wrong value.
        vals = [("g-%d" % i, 0.1 * i) for i in range(1, 7)]
        outs, rec = self._record_both(tmp_path, _exp({"baseline": [], "variant": []}), vals)
        assert rec["metrics"]["baseline"] == [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
        assert rec["metrics"]["variant"] == []
        assert all("phase_changed_to" not in o["recorded"][0] for o in outs)
        assert all("set_value" not in o["recorded"][0] for o in outs)
        _outs, rec = self._record_both(
            tmp_path / "v", _exp({"baseline": [], "variant": []}), [("g-1", 0.7)], live=1.5)
        assert rec["metrics"] == {"baseline": [], "variant": [0.7]}

    def test_ab_sample_skipped_when_live_value_matches_neither_arm(self, tmp_path):
        outs, rec = self._record_both(
            tmp_path, _exp({"baseline": [], "variant": []}), [("g-1", 0.4)], live=9.0)
        assert outs[0]["recorded"][0]["skipped"] == "live_value_matches_neither_arm"
        assert rec["metrics"] == {"baseline": [], "variant": []}
        assert rec["total_goals"] == 0

    def test_aa_alternates_arms_every_five_goals(self, tmp_path):
        vals = [("g-%d" % i, 0.5) for i in range(1, 7)]
        outs, rec = self._record_both(
            tmp_path, _exp({"baseline": [], "variant": []}, kind="aa"), vals)
        flip = outs[4]["recorded"][0]
        assert flip["phase_changed_to"] == "variant"
        assert "set_value" not in flip
        assert rec["metrics"]["baseline"] == [0.5] * 5 and rec["metrics"]["variant"] == [0.5]

    def test_same_close_counts_once_but_a_recurring_close_counts_again(self, tmp_path):
        # PR 24 review note 4: dedup by close key, not goal id.
        outs, rec = self._record_both(
            tmp_path, _exp({"baseline": [], "variant": []}),
            [("g-1:t1", 0.4), ("g-1:t1", 0.4), ("g-1:t2", 0.6)])
        assert outs[1]["duplicate_skipped"] == ["exp-meta-001"]
        assert rec["metrics"]["baseline"] == [0.4, 0.6] and rec["total_goals"] == 2

    def test_non_finite_learning_value_refused_by_both_twins(self, tmp_path):
        # PR 24 review note 5.
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        _seed_active(meta, [_exp({"baseline": [], "variant": []}, kind="aa")])
        for bad in ("nan", "inf"):
            proc = _run_cli(meta, agent, ["record", "--learning-value", bad], check_rc=False)
            assert proc.returncode == 1
            resp = meta_experiment.record(_FakeCtx(meta, agent, body=json.dumps(
                {"learning_value": bad}).encode("utf-8")))
            assert resp.status == 400

    def test_no_active_experiment(self, tmp_path):
        from mind_api.src.meta import meta_experiment
        meta, agent = _setup(tmp_path)
        cli_out = _run_cli(meta, agent, ["record", "--learning-value", "0.3"]).stdout
        resp = meta_experiment.record(_FakeCtx(meta, agent, body=json.dumps(
            {"learning_value": 0.3}).encode("utf-8")))
        assert resp.body.decode("utf-8") == cli_out
        assert json.loads(cli_out) == {"status": "no_active"}


def test_record_route_registered(running_daemon):
    _, port = running_daemon
    status, out = _http(port, "POST", "/v1/meta/experiment/record",
                        body=json.dumps({"learning_value": 0.2, "goal_id": "g-route"}))
    assert status == 200
    assert json.loads(out)["status"] in ("no_active", "recorded")
