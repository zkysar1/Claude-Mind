"""Tests for `verify-check-registry.py run` (LLM-usage reduction).

`run` executes a slice's `Bash (name):` rows and reports each verdict, so
/verify-learning's model no longer pastes and runs each one by hand. These
cases pin what a reader of its report depends on: the verdict rule, that a
multi-line row runs with its body, that a hung row is a TIMEOUT and not a pass,
that nothing but `Bash (name):` rows ever runs, and the exit code.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "core" / "scripts" / "verify-check-registry.py"
STEP = "Step 3: Evidence Check"


def load_module():
    spec = importlib.util.spec_from_file_location("vcr_run_under_test", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rec(kind, raw, section="ZZ", ident=None):
    o = {"k": kind, "raw": raw, "S": STEP, "x": section}
    if ident:
        o["i"] = ident
    return o


@pytest.fixture
def registry(tmp_path, monkeypatch):
    marker = tmp_path / "bare-ran"
    rows = [
        rec("check", "   Check: a prose check the model judges\n"),
        rec("bash_named", "   Bash (passes): echo 'PASS: fine'\n", ident="passes"),
        rec("bash_named", "   Bash (fails): echo 'PASS: part one'; echo '  FAIL: part two'\n",
            ident="fails"),
        rec("bash_named", "   Bash (silent): echo 'nothing to say'\n", ident="silent"),
        rec("bash_named", "   Bash (multi): python3 -c \"\n", ident="multi"),
        {"k": "body", "raw": "print('PASS: body ran')\n"},
        {"k": "body", "raw": "\"\n"},
        rec("bash_bare", f"   Bash: touch {marker}\n"),
        rec("bash_named", "   Bash (other): echo 'PASS: other section'\n",
            section="YY", ident="other"),
    ]
    path = tmp_path / "reg.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    mod = load_module()
    monkeypatch.setattr(mod, "REGISTRY", path)
    return mod, marker


def run(mod, capsys, *argv):
    rc = mod.main(["run", "--output", "json", *argv])
    out = capsys.readouterr().out
    return rc, (json.loads(out) if out.strip() else None)


@pytest.mark.parametrize("output,verdict", [
    ("PASS: ok", "PASS"),
    ("PASS: a\nFAIL: b", "FAIL"),
    ("   FAIL: indented", "FAIL"),
    ("all good, no verdict word", "OTHER"),
    ("PASSWORD reset", "OTHER"),
    ("", "OTHER"),
])
def test_verdict_rule(output, verdict):
    assert load_module()._verdict(output) == verdict


def test_slice_counts_and_exit_code(registry, capsys):
    mod, marker = registry
    rc, d = run(mod, capsys, "--section", "ZZ")
    assert d["ran"] == 4
    assert d["counts"] == {"PASS": 2, "FAIL": 1, "OTHER": 1}
    assert rc == 1  # a FAIL makes the slice fail
    ids = {r["id"]: r for r in d["not_passed"]}
    assert set(ids) == {"fails", "silent"}
    assert ids["fails"]["tail"][-1].strip() == "FAIL: part two"


def test_multiline_row_runs_with_its_body(registry, capsys):
    mod, _ = registry
    rc, d = run(mod, capsys, "--id", "multi")
    assert (rc, d["counts"]) == (0, {"PASS": 1})


def test_only_named_rows_run(registry, capsys):
    mod, marker = registry
    run(mod, capsys)
    assert not marker.exists()  # the bare `Bash:` row was never executed


def test_timeout_is_not_a_pass(tmp_path, monkeypatch, capsys):
    path = tmp_path / "reg.jsonl"
    path.write_text(json.dumps(rec("bash_named", "   Bash (hang): sleep 5; echo 'PASS: late'\n",
                                   ident="hang")) + "\n", encoding="utf-8")
    mod = load_module()
    monkeypatch.setattr(mod, "REGISTRY", path)
    rc, d = run(mod, capsys, "--timeout", "1")
    assert d["counts"] == {"TIMEOUT": 1}
    assert rc == 1


def test_no_match_is_a_usage_error(registry, capsys):
    mod, _ = registry
    rc, d = run(mod, capsys, "--section", "NOPE")
    assert rc == 2 and d is None


def test_every_live_named_row_has_a_command():
    """Positive control on the real registry: no `Bash (name):` row comes out
    with an empty command, which would read as OTHER and hide the check."""
    mod = load_module()
    blocks = mod.load_registry(REPO / mod.REGISTRY)
    bodies = {}
    for b in blocks:
        if b["kind"] == "body" and b["parent_seq"] is not None:
            bodies.setdefault(b["parent_seq"], []).append(b)
    named = [b for b in blocks if b["kind"] == "bash_named"]
    assert len(named) > 300
    assert all(mod._named_command(b, bodies) for b in named)
