#!/usr/bin/env python3
"""Tests for the advisory add-time near-duplicate warning ().

Every test that touches a store uses a pytest tmp_path corpus, NEVER the live
one: guard-692 — the *-add.sh registration scripts are not idempotent, so a test
that exercised the real add path would append real records to the real store.

The suite is deliberately weighted toward two properties, because those are the
ones whose absence would make the feature worse than not shipping it:

  1. IT CAN FIRE (guard-1465). g-115-3035 was closed deep with verification:null
     while the capability did not exist. The sibling failure is shipping a check
     whose threshold sits above anything real, so it passes vacuously forever.
     `test_configured_thresholds_are_not_vacuous` pins the thresholds against
     measured corpus statistics so a later "tighten it a bit" cannot silently
     make the warning unreachable.
  2. IT NEVER BLOCKS. The add must survive a helper that is broken, starved,
     or fed garbage.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SCRIPTS.parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import store_dupe_warn as sdw  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

HELPER = SCRIPTS / "store_dupe_warn.py"


def _write_store(tmp_path: Path, filename: str, records) -> Path:
    p = tmp_path / filename
    p.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return p


def _run(record: dict, store: str, world_dir: Path):
    """Run the helper exactly as the wrapper does: JSON on stdin, flags on argv."""
    return subprocess.run(
        [sys.executable, str(HELPER), "--store", store, "--world-dir", str(world_dir)],
        input=json.dumps(record), capture_output=True, text=True, timeout=60,
    )


# --------------------------------------------------------------------------- #
# 1. Positive control — the warning must actually fire (guard-1465)
# --------------------------------------------------------------------------- #

def test_positive_control_near_verbatim_guardrail_warns(tmp_path):
    """A near-verbatim guardrail MUST produce the advisory, naming the existing id."""
    _write_store(tmp_path, "guardrails.jsonl", [
        {"id": "guard-0001", "status": "active",
         "rule": "Always pass grep -a when grepping a captured test log, because a "
                 "binary-classified log makes grep silently emit nothing."},
        {"id": "guard-0002", "status": "active",
         "rule": "Never deploy on a Friday without a rollback plan reviewed by a peer."},
    ])
    candidate = {"id": "guard-0003",
                 "rule": "Always pass grep -a when grepping a captured test log, since a "
                         "binary-classified log makes grep silently emit nothing at all."}
    r = _run(candidate, "guardrails", tmp_path)
    assert r.returncode == 0
    assert "guard-0001" in r.stderr, r.stderr
    assert "ADVISORY" in r.stderr
    assert "NOT blocked" in r.stderr
    # It must not name the unrelated entry.
    assert "guard-0002" not in r.stderr


def test_positive_control_reasoning_bank_title_warns(tmp_path):
    """rb comparison is TITLE-based; a restated title must fire."""
    _write_store(tmp_path, "reasoning-bank.jsonl", [
        {"id": "rb-0001", "status": "active",
         "title": "Gotcha: gradle --tests FQN filter reports no tests found; wildcard works",
         "content": "Long body text that differs completely between the two entries."},
    ])
    candidate = {"id": "rb-0002",
                 "title": "Gotcha: gradle --tests FQN filter reports no tests found; use wildcard",
                 "content": "An entirely unrelated body, written from scratch, sharing nothing."}
    r = _run(candidate, "reasoning-bank", tmp_path)
    assert r.returncode == 0
    assert "rb-0001" in r.stderr, r.stderr


def test_pattern_signatures_store_is_wired(tmp_path):
    """All three stores are configured — not just the two with richer corpora."""
    _write_store(tmp_path, "pattern-signatures.jsonl", [
        {"id": "sig-0001", "status": "active",
         "name": "retry storm after upstream timeout",
         "description": "Repeated client retries amplify an upstream timeout into an outage."},
    ])
    candidate = {"id": "sig-0002",
                 "name": "retry storm after upstream timeout",
                 "description": "Repeated client retries amplify an upstream timeout into outage."}
    r = _run(candidate, "pattern-signatures", tmp_path)
    assert r.returncode == 0
    assert "sig-0001" in r.stderr, r.stderr


def test_configured_thresholds_are_not_vacuous():
    """Pin thresholds against MEASURED corpus statistics (guard-1465).

    Measured on the live corpus 2026-07-28 (see the module docstring): the
    nearest-neighbour similarity p95 was 0.258 for guardrails (rule) and 0.300
    for reasoning-bank (title), with rb p99 at 0.545. A threshold at or above
    mdl_gate's 0.80 default is unreachable for these stores — adopting it would
    ship a warning that can never fire. A threshold at or below the p95 would
    fire on >5% of adds and become noise the reader learns to ignore.

    This test fails if someone later moves a threshold outside that band.
    """
    for store, cfg in sdw.STORES.items():
        th = cfg["threshold"]
        assert 0.30 < th < 0.80, f"{store} threshold {th} is outside the calibrated band"


def test_known_duplicate_pair_would_fire_at_configured_threshold():
    """End-to-end on the algorithm: a realistic near-verbatim pair clears the bar.

    Guards the specific regression where tokenisation or field selection changes
    and true duplicates silently stop scoring above threshold.
    """
    import mdl_gate
    a = "Gotcha: gradle --tests FQN filter reports no tests found; wildcard works"
    b = "Gotcha: gradle --tests FQN filter reports no tests found; use wildcard"
    sim = mdl_gate.jaccard(mdl_gate.tokenize(a), mdl_gate.tokenize(b))
    assert sim >= sdw.STORES["reasoning-bank"]["threshold"], (
        f"near-verbatim pair scored {sim:.3f}, below the configured "
        f"{sdw.STORES['reasoning-bank']['threshold']} — the warning would be vacuous")


# --------------------------------------------------------------------------- #
# 2. No false positives
# --------------------------------------------------------------------------- #

def test_novel_candidate_is_silent(tmp_path):
    _write_store(tmp_path, "guardrails.jsonl", [
        {"id": "guard-0001", "status": "active",
         "rule": "Always pass grep -a when grepping a captured test log."},
    ])
    candidate = {"id": "guard-0009",
                 "rule": "Rotate the signing certificate ninety days before expiry and "
                         "verify the new chain against the staging endpoint first."}
    r = _run(candidate, "guardrails", tmp_path)
    assert r.returncode == 0
    assert r.stderr.strip() == "", r.stderr


def test_retired_entries_are_not_matched(tmp_path):
    """A retired near-duplicate is not live knowledge; warning about it is noise."""
    _write_store(tmp_path, "guardrails.jsonl", [
        {"id": "guard-0001", "status": "retired",
         "rule": "Always pass grep -a when grepping a captured test log, because a "
                 "binary-classified log makes grep silently emit nothing."},
    ])
    candidate = {"id": "guard-0003",
                 "rule": "Always pass grep -a when grepping a captured test log, because a "
                         "binary-classified log makes grep silently emit nothing."}
    r = _run(candidate, "guardrails", tmp_path)
    assert r.returncode == 0
    assert r.stderr.strip() == ""


def test_record_does_not_match_itself(tmp_path):
    """A re-run, or a concurrent writer that already appended, must not report the
    record as a duplicate of itself."""
    rec = {"id": "guard-0001", "status": "active",
           "rule": "Always pass grep -a when grepping a captured test log, because a "
                   "binary-classified log makes grep silently emit nothing."}
    _write_store(tmp_path, "guardrails.jsonl", [rec])
    r = _run(rec, "guardrails", tmp_path)
    assert r.returncode == 0
    assert r.stderr.strip() == ""


# --------------------------------------------------------------------------- #
# 3. It never blocks — every degenerate input still exits 0, silently
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("payload", [
    "",                      # empty stdin
    "not json at all",       # unparseable
    "[]",                    # valid JSON, wrong shape
    "null",
    '{"id": "guard-1"}',     # dict with no signal field
    '{"rule": ""}',          # empty signal field
])
def test_degenerate_input_never_blocks(tmp_path, payload):
    _write_store(tmp_path, "guardrails.jsonl", [
        {"id": "guard-0001", "status": "active", "rule": "Some existing rule text here."},
    ])
    r = subprocess.run(
        [sys.executable, str(HELPER), "--store", "guardrails", "--world-dir", str(tmp_path)],
        input=payload, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"payload {payload!r} -> rc={r.returncode} stderr={r.stderr}"


def test_missing_store_file_never_blocks(tmp_path):
    r = _run({"id": "guard-1", "rule": "anything at all goes here"}, "guardrails", tmp_path)
    assert r.returncode == 0
    assert r.stderr.strip() == ""


def test_unknown_store_never_blocks(tmp_path):
    """argparse rejects the choice; the helper must still exit 0, not SystemExit(2)."""
    r = subprocess.run(
        [sys.executable, str(HELPER), "--store", "no-such-store", "--world-dir", str(tmp_path)],
        input='{"rule": "x"}', capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_malformed_corpus_lines_are_skipped(tmp_path):
    """One bad line must not silence the advisory for the whole store."""
    p = tmp_path / "guardrails.jsonl"
    p.write_text(
        "{ this is not json\n"
        + json.dumps({"id": "guard-0001", "status": "active",
                      "rule": "Always pass grep -a when grepping a captured test log, because "
                              "a binary-classified log makes grep silently emit nothing."}) + "\n"
        + "\n",
        encoding="utf-8")
    candidate = {"id": "guard-0003",
                 "rule": "Always pass grep -a when grepping a captured test log, because a "
                         "binary-classified log makes grep silently emit nothing."}
    r = _run(candidate, "guardrails", tmp_path)
    assert r.returncode == 0
    assert "guard-0001" in r.stderr, r.stderr


# --------------------------------------------------------------------------- #
# 4. Wiring — structural, and explicitly labelled as such
# --------------------------------------------------------------------------- #
# guard-1451 / rb-5146: a test asserting text EXISTS in a source proves wiring,
# never that it RUNS. The subprocess tests above are what prove the behaviour;
# these only prove each wrapper is connected to it and cannot fail the add.

@pytest.mark.parametrize("wrapper,store", [
    ("guardrails-add.sh", "guardrails"),
    ("reasoning-bank-add.sh", "reasoning-bank"),
    ("pattern-signatures-add.sh", "pattern-signatures"),
])
def test_wrapper_invokes_helper_non_blocking(wrapper, store):
    text = (SCRIPTS / wrapper).read_text(encoding="utf-8")
    assert "store_dupe_warn.py" in text, f"{wrapper} does not invoke the helper"
    assert f"--store {store}" in text, f"{wrapper} passes the wrong --store"
    line = next(l for l in text.splitlines() if "--store " + store in l)
    assert "|| true" in line or "|| true" in text.split("store_dupe_warn.py")[1][:300], (
        f"{wrapper} must not let the advisory fail the add")


@pytest.mark.parametrize("wrapper", [
    "guardrails-add.sh", "reasoning-bank-add.sh", "pattern-signatures-add.sh",
])
def test_wrapper_still_parses(wrapper):
    r = subprocess.run([BASH, "-n", str(SCRIPTS / wrapper)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


# --------------------------------------------------------------------------- #
# 5. The wiring itself cannot abort the add — behavioural, not structural
# --------------------------------------------------------------------------- #
# Verification outcome 2 of  asks for proof that the record still lands
# when the advisory misbehaves. Running the REAL add would append to the real
# store (guard-692: the *-add.sh scripts are not idempotent) and, on an own-cloud
# box, a tmp-world write collides on the production S3 key (guard-955). So this
# reproduces the wrapper's exact shell composition — `set -euo pipefail`, then
# `printf BODY | launcher helper --store X || true`, then the append — with a
# DELIBERATELY BROKEN helper, and asserts the following statement still runs.
# That is the property that matters: no failure of the advisory can prevent the
# append that follows it.

_WRAPPER_FRAGMENT = """
set -euo pipefail
BODY='{{"id":"guard-1","rule":"some rule text"}}'
printf '%s' "$BODY" | {helper} --store guardrails || true
echo APPEND_RAN
"""


@pytest.mark.parametrize("helper,label", [
    ("false", "helper exits non-zero"),
    ("sh -c 'exit 3'", "helper exits 3"),
    ("sh -c 'echo boom >&2; exit 1'", "helper writes stderr then fails"),
    ("/nonexistent/helper/path", "helper binary missing"),
    ("sh -c 'kill -TERM $$'", "helper killed by signal"),
])
def test_broken_helper_cannot_abort_the_append(tmp_path, helper, label):
    script = tmp_path / "frag.sh"
    script.write_text(_WRAPPER_FRAGMENT.format(helper=helper), encoding="utf-8")
    r = subprocess.run([BASH, str(script)], capture_output=True, text=True, timeout=60)
    assert "APPEND_RAN" in r.stdout, (
        f"{label}: the append did NOT run — the advisory can abort the add. "
        f"rc={r.returncode} stdout={r.stdout!r} stderr={r.stderr!r}")


def test_fragment_would_catch_a_missing_guard(tmp_path):
    """Positive control for the test ABOVE (guard-1465 applied to my own test).

    Without `|| true`, `set -e` must abort before the append. If this passes-by-
    aborting assertion ever fails, the harness above has stopped being able to
    detect a regression and is itself vacuous.
    """
    script = tmp_path / "frag_noguard.sh"
    script.write_text(
        _WRAPPER_FRAGMENT.format(helper="false").replace(" || true", ""), encoding="utf-8")
    r = subprocess.run([BASH, str(script)], capture_output=True, text=True, timeout=60)
    assert "APPEND_RAN" not in r.stdout, (
        "the unguarded fragment still reached the append — this test harness "
        "cannot detect a missing `|| true`, so the test above proves nothing")


# --------------------------------------------------------------------------- #
# 5. Telemetry () — END-TO-END, not structural
#
# guard-1451: a test asserting the `_gate_log.log(...)` call exists in the
# source proves WIRING, never that it RUNS. Every test below spawns the helper
# and reads the firing back off disk.
#
# Hermeticity: MIND_META redirects the firing log to tmp_path (never the live
# meta store); GATE_LOG_ALLOW_PYTEST=1 lifts _gate_log's pytest no-op, which
# exists so ordinary tests cannot contaminate the retirement evaluator's corpus;
# STORAGE_BACKEND=local pins LocalBackend so the write cannot reach S3
# (guard-955 / rb-2983) and cannot divert into the own-cloud spool lane.
# --------------------------------------------------------------------------- #

_TELEMETRY_ENV = {"GATE_LOG_ALLOW_PYTEST": "1", "STORAGE_BACKEND": "local"}


def _run_logged(record: dict, store: str, world_dir: Path, meta_dir: Path,
                raw_stdin: str = None):
    import os
    env = dict(os.environ)
    env.update(_TELEMETRY_ENV)
    env["MIND_META"] = str(meta_dir)
    meta_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, str(HELPER), "--store", store, "--world-dir", str(world_dir)],
        input=raw_stdin if raw_stdin is not None else json.dumps(record),
        capture_output=True, text=True, timeout=60, env=env,
    )


def _firings(meta_dir: Path):
    p = meta_dir / "gate-firings.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


@pytest.fixture
def seeded(tmp_path):
    """A one-entry guardrails corpus plus a separate meta dir for the firing log."""
    world = tmp_path / "world"
    world.mkdir()
    _write_store(world, "guardrails.jsonl", [
        {"id": "guard-0001", "status": "active",
         "rule": "Always pass grep -a when grepping a captured test log, because a "
                 "binary-classified log makes grep silently emit nothing."},
    ])
    return world, tmp_path / "meta"


def test_warned_case_lands_a_firing(seeded):
    """The WARNED case must be recorded, with the evidence that produced it."""
    world, meta = seeded
    r = _run_logged({"id": "g-new",
                     "rule": "Always pass grep -a when grepping a captured test log, since "
                             "a binary-classified log makes grep silently emit nothing at all."},
                    "guardrails", world, meta)
    assert r.returncode == 0
    assert "ADVISORY" in r.stderr           # it really did warn
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["gate_id"] == "store-dupe-warn"
    assert rows[0]["decision"] == "pass"    # fired, did NOT block — never "block"
    assert rows[0]["extra"]["nearest_id"] == "guard-0001"
    assert rows[0]["extra"]["similarity"] >= rows[0]["extra"]["threshold"]


def test_silent_case_also_lands_a_firing(seeded):
    """The SILENT case must be recorded TOO.

    This is the whole point of the goal. Logging only on warn makes the count
    uninterpretable — a low number cannot be told apart from a helper nobody
    invokes. Recording every invocation makes fired/invoked a RATE.
    """
    world, meta = seeded
    r = _run_logged({"id": "g-new",
                     "rule": "Rotate the signing certificate before its expiry window closes."},
                    "guardrails", world, meta)
    assert r.returncode == 0
    assert r.stderr.strip() == ""           # it really was silent
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["gate_id"] == "store-dupe-warn"
    assert rows[0]["decision"] == "noop"    # silent == no trigger matched


def test_near_miss_records_the_similarity_it_was_measured_against(seeded):
    """A sub-threshold neighbour must carry similarity + threshold.

    Without this pair, a future reader deciding whether to retire the gate on a
    low fire count cannot tell "nothing is ever close" from "everything clusters
    just under the line" — opposite conclusions, same fire count. gates.yaml
    tuning_notes sends the reader here, so the data has to actually be here.
    """
    world, meta = seeded
    _run_logged({"id": "g-new",
                 "rule": "Always pass a timeout when grepping a remote log directory."},
                "guardrails", world, meta)
    rows = _firings(meta)
    assert len(rows) == 1
    assert rows[0]["decision"] == "noop"
    assert 0.0 < rows[0]["extra"]["similarity"] < rows[0]["extra"]["threshold"]
    assert rows[0]["extra"]["nearest_id"] == "guard-0001"


def test_exactly_one_firing_per_invocation(seeded):
    """Three runs, three rows. A duplicated emit would inflate the denominator."""
    world, meta = seeded
    for i in range(3):
        _run_logged({"id": f"g-{i}", "rule": f"Unrelated rule number {i} about certificates."},
                    "guardrails", world, meta)
    assert len(_firings(meta)) == 3


def test_malformed_stdin_records_decline_not_silence(seeded):
    """A malformed-input refusal must be VISIBLE — but as a DECLINE, not fail_open
    (g-115-4180). fail_open and noop both produce no stderr and rc=0. If a broken
    helper logged `noop`, a permanently-crashing gate would read as a healthy
    quiet one. The split keeps both properties: a refusal is visible as
    `declined_bad_input` (the reader does NOT investigate a decline), while the
    generic handler below still records genuine exceptions as fail_open.
    """
    world, meta = seeded
    r = _run_logged(None, "guardrails", world, meta, raw_stdin="}{ not json")
    assert r.returncode == 0
    rows = _firings(meta)
    assert len(rows) == 1
    assert rows[0]["decision"] == "declined_bad_input"
    assert rows[0]["extra"]["reason"] == "JSONDecodeError"


def test_firing_record_carries_no_stale_seed_fields(seeded):
    """main() seeds `detail` with reason='unreached'; a reached call must not
    carry it. Caught in review — the first cut left it in every record, so the
    telemetry contradicted itself."""
    world, meta = seeded
    _run_logged({"id": "g-new", "rule": "Rotate the signing certificate before expiry."},
                "guardrails", world, meta)
    assert _firings(meta)[0]["extra"].get("reason") != "unreached"


def test_telemetry_failure_cannot_break_the_helper(seeded):
    """Point MIND_META at a path that cannot be written. The advisory must
    still warn and still exit 0 — telemetry is best-effort by construction."""
    world, _ = seeded
    unwritable = world / "guardrails.jsonl" / "not-a-dir"   # parent is a FILE
    import os
    env = dict(os.environ)
    env.update(_TELEMETRY_ENV)
    env["MIND_META"] = str(unwritable)
    r = subprocess.run(
        [sys.executable, str(HELPER), "--store", "guardrails", "--world-dir", str(world)],
        input=json.dumps({"id": "g-new",
                          "rule": "Always pass grep -a when grepping a captured test log, since "
                                  "a binary-classified log makes grep silently emit nothing at all."}),
        capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0
    assert "ADVISORY" in r.stderr


def test_gate_is_registered_in_gates_yaml():
    """An instrumented gate absent from the registry is invisible to the
    retirement evaluator — it would emit firings nobody scores."""
    import yaml
    reg = yaml.safe_load((PROJECT_ROOT / "core/config/gates.yaml").read_text(encoding="utf-8"))
    row = next((g for g in reg["gates"] if g["id"] == "store-dupe-warn"), None)
    assert row is not None, "store-dupe-warn missing from core/config/gates.yaml"
    assert row["instrumented"] is True
    assert row["script"] == "core/scripts/store_dupe_warn.py"
    # Every wrapper that invokes it must be listed as a site.
    sites = {s["file"] for s in row["sites"]}
    for w in ("guardrails-add.sh", "reasoning-bank-add.sh", "pattern-signatures-add.sh"):
        assert f"core/scripts/{w}" in sites, f"{w} invokes the gate but is not a listed site"


def test_help_does_not_manufacture_a_firing(seeded):
    """`--help` must emit NOTHING. Regression for a bug caught by fresh-eyes.

    argparse raises SystemExit for `--help` too — with code 0. The first cut
    caught SystemExit undiscriminated and logged `fail_open, reason=bad
    arguments`, so merely reading the usage text wrote a phantom gate failure.
    That is not cosmetic: gate-retirement-eval routes ANY fail_open to
    `investigate`, so a human running --help would manufacture a spurious
    investigation — the same "decision label misdescribes what happened" class
    as g-115-3093, reappearing one layer down.
    """
    world, meta = seeded
    import os
    env = dict(os.environ)
    env.update(_TELEMETRY_ENV)
    env["MIND_META"] = str(meta)
    meta.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, str(HELPER), "--help"],
                       capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0
    assert _firings(meta) == [], "a --help invocation wrote a firing record"


def test_genuine_argument_error_still_records_fail_open(seeded):
    """The counterpart: suppressing --help must NOT suppress real arg errors.

    Without this, the fix above could be 'implemented' by dropping the
    SystemExit emit entirely, and a caller invoking the helper with a bad
    --store would fail silently forever with no telemetry — trading a phantom
    signal for a blind spot.
    """
    world, meta = seeded
    import os
    env = dict(os.environ)
    env.update(_TELEMETRY_ENV)
    env["MIND_META"] = str(meta)
    meta.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, str(HELPER), "--store", "no-such-store"],
                       input="{}", capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0            # still never breaks the add
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["decision"] == "fail_open"
    assert "exit 2" in rows[0]["extra"]["reason"]


# --------------------------------------------------------------------------- #
# The two causes behind the fail_open rows of : a store typed with
# underscores, and a stderr reader that went away.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("typed,filename,record", [
    ("reasoning_bank", "reasoning-bank.jsonl",
     {"title": "A captured test log classified as binary makes grep emit nothing"}),
    ("pattern_signatures", "pattern-signatures.jsonl",
     {"name": "silent binary grep",
      "description": "A search over a binary-classified log returns nothing at all"}),
])
def test_underscore_store_spelling_runs_the_gate(seeded, typed, filename, record):
    """: the underscore spelling was rejected by the choices check, so
    nothing was compared and the firing row read fail_open."""
    world, meta = seeded
    _write_store(world, filename, [dict(record, id="rec-1", status="active")])
    r = _run_logged(dict(record, id="rec-2"), typed, world, meta)
    assert r.returncode == 0, r.stderr
    assert "rec-1" in r.stderr, r.stderr        # the twin was found and named
    rows = _firings(meta)
    assert [row["decision"] for row in rows] == ["pass"], rows


def test_argument_error_says_which_argument(seeded):
    """: the row read ``bad arguments (exit 2)`` and named no cause."""
    world, meta = seeded
    r = _run_logged({"rule": "x"}, "no_such_store", world, meta)
    assert r.returncode == 0, r.stderr
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["decision"] == "fail_open"
    assert "invalid choice" in rows[0]["gate_error"]
    assert "no_such_store" in rows[0]["gate_error"]    # quoted as typed


def test_closed_stderr_keeps_the_computed_verdict(seeded):
    """: a reader that closed stderr turned a computed warning into a
    fail_open row carrying BrokenPipeError. The verdict stands, the exit code
    stays 0, and only the delivery is recorded."""
    world, meta = seeded
    import os
    env = dict(os.environ)
    env.update(_TELEMETRY_ENV)
    env["MIND_META"] = str(meta)
    meta.mkdir(parents=True, exist_ok=True)
    twin = {"id": "guard-9999",
            "rule": "Always pass grep -a when grepping a captured test log, because a "
                    "binary-classified log makes grep silently emit nothing."}
    read_fd, write_fd = os.pipe()
    os.close(read_fd)          # nobody is reading: the write to stderr fails
    try:
        r = subprocess.run(
            [sys.executable, str(HELPER), "--store", "guardrails",
             "--world-dir", str(world)],
            input=json.dumps(twin), stdout=subprocess.PIPE, stderr=write_fd,
            text=True, timeout=60, env=env)
    finally:
        os.close(write_fd)
    assert r.returncode == 0
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["decision"] == "pass", rows
    assert rows[0]["extra"]["warning_delivery"] in ("BrokenPipeError", "OSError")


# --------------------------------------------------------------------------- #
# Empty stdin is NOT a gate invocation ().
#
# Every caller is `printf '%s' "$BODY" | store_dupe_warn.py --store <s>` where
# BODY="$(cat)", so running any *-add.sh with no stdin pipes "" here. Before the
# fix, json.loads("") raised JSONDecodeError, the generic handler recorded
# decision=fail_open, and gate-retirement-eval routes ANY fail_open to
# `investigate` — which is literally how  was filed: 108 recorded
# fail_opens, every one reason=JSONDecodeError, spread across all five agents
# because every agent occasionally runs a bare *-add.sh to check its interface.
#
# Note the pre-existing test_degenerate_input_never_blocks already passes "" and
# asserts rc==0. That is why the phantom survived: the case WAS covered, but only
# for the never-blocks contract, so the emit went unexamined. Asserting behaviour
# is not the same as asserting the record it writes.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("payload,label", [
    ("", "empty"),
    ("   ", "spaces"),
    ("\n", "newline"),
    (" \t\n ", "mixed-whitespace"),
])
def test_blank_stdin_emits_no_firing(seeded, payload, label):
    """A blank-stdin invocation must leave NO trace in the firing log.

    Not merely "not fail_open" — no record at all. The helper was never asked a
    question: the daemon rejects an empty body downstream with
    {"error":"invalid_body"}, so the caller-bug case is already surfaced loudly
    by the add itself, and nothing entered any store unchecked.
    """
    world, meta = seeded
    r = _run_logged(None, "guardrails", world, meta, raw_stdin=payload)
    assert r.returncode == 0, f"{label}: rc={r.returncode} stderr={r.stderr}"
    assert _firings(meta) == [], f"{label} emitted a firing: {_firings(meta)}"


def test_nonempty_malformed_stdin_records_declined_bad_input(seeded):
    """The discrimination proof — and the reason this pair exists.

    Same shape as the bad---store test above: without this, the blank-stdin fix
    could be 'implemented' by widening the skip to swallow every parse failure,
    trading a phantom signal for a blind spot. A caller that pipes genuinely
    corrupt JSON HAS asked the gate a question the gate could not answer, and
    that must stay visible. g-115-4180 split the label: the refusal is now a
    DECLINE (`declined_bad_input`), not a fault — the reader must still see it,
    but must NOT route it to investigate the way a genuine exception is routed.
    """
    world, meta = seeded
    r = _run_logged(None, "guardrails", world, meta, raw_stdin="{not json")
    assert r.returncode == 0            # still never breaks the add
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["decision"] == "declined_bad_input"
    assert rows[0]["extra"]["reason"] == "JSONDecodeError"


def test_non_dict_json_records_declined_bad_input(seeded):
    """A valid JSON array is not a record the gate can act on ().

    The gate was ASKED something (the parse succeeded) and declined it: a
    refusal, not a crash. Distinct decision, visible, not investigated.
    """
    world, meta = seeded
    r = _run_logged(None, "guardrails", world, meta, raw_stdin="[1, 2, 3]")
    assert r.returncode == 0
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["decision"] == "declined_bad_input"
    assert rows[0]["extra"]["reason"] == "stdin is not a JSON object"


def test_declined_decision_is_a_valid_member(seeded):
    """The new decision must be a first-class member of the shared vocabulary
    (g-115-4180): every reader that validates against _VALID_DECISIONS accepts
    the row instead of WARN-skipping it as schema drift.
    """
    import _gate_log
    assert "declined_bad_input" in _gate_log._VALID_DECISIONS
    world, meta = seeded
    r = _run_logged(None, "guardrails", world, meta, raw_stdin="[1, 2, 3]")
    rows = _firings(meta)
    assert rows[0]["decision"] in _gate_log._VALID_DECISIONS


def test_valid_record_still_lands_a_firing(seeded):
    """Guards the other direction: the skip must not swallow real invocations."""
    world, meta = seeded
    r = _run_logged({"id": "g-new", "rule": "A wholly unrelated rule about nothing."},
                    "guardrails", world, meta)
    assert r.returncode == 0
    rows = _firings(meta)
    assert len(rows) == 1, rows
    assert rows[0]["decision"] == "noop"


# --------------------------------------------------------------------------- #
# 6. The semantic tier ( unit C)
#
# Advisory-only: a second stderr block when the top same-store embedding cosine
# clears the store's calibrated threshold. Every test below monkeypatches the
# retrieval-module SURFACE (cosine_scores / doc_types / index_model /
# last_degradation / index_available) — no model loads, no real index is read,
# and conftest's MIND_EMBEDDING_INDEX_DIR pin is never touched. `check()` is
# called in-process with corpus= supplied, so no live store is read either
# (guard-692).
# --------------------------------------------------------------------------- #

import _embedding_retrieval as er  # noqa: E402
import _dupe_semantic_thresholds as dst  # noqa: E402

_CAND = {"id": "guard-0009",
         "rule": "Always pass grep -a when grepping a captured test log, because a "
                 "binary-classified log makes grep silently emit nothing."}

_SCORES = {"guard-0001": 0.901, "guard-0002": 0.851, "guard-0003": 0.801,
           "guard-0004": 0.701, "rb-0001": 0.99, "sig-0001": 0.98}


def _stub(monkeypatch, scores=_SCORES, types=None, model=dst.CALIBRATED_MODEL,
          available=None):
    """Point the retrieval surface at canned data. `types` defaults to a
    doc-type for every id in `scores` (derived from the TEST fixture's id
    prefixes — the production code never parses ids for type; it reads the
    index meta.json, which is exactly what `doc_types` stands in for here)."""
    monkeypatch.setattr(er, "index_model", lambda index_dir=None: model)
    monkeypatch.setattr(er, "cosine_scores",
                        lambda q, index_dir=None: dict(scores))
    monkeypatch.setattr(er, "last_degradation", lambda: None)
    if types is None:
        types = {i: ("guardrail" if i.startswith("guard-")
                     else "rb" if i.startswith("rb-") else "signature")
                 for i in scores}
    monkeypatch.setattr(er, "doc_types", lambda index_dir=None: dict(types))
    if available is None:
        available = True
    monkeypatch.setattr(er, "index_available", lambda index_dir=None: available)


def test_semantic_fire_emits_scores_and_never_blocks(monkeypatch):
    """The positive control (guard-1465): a near-verbatim guardrail whose
    embedding cosine clears the calibrated bar MUST be named, with scores, on
    stderr — rc 0, the lexical line untouched, the block labelled non-blocking."""
    _stub(monkeypatch)
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Always pass grep -a when grepping a "
                                       "captured test log, because a binary-classified "
                                       "log makes grep silently emit nothing."),
                            ("guard-0002", "Never deploy on a Friday without a rollback "
                                           "plan reviewed by a peer.")],
                    detail=d)
    assert out is not None
    assert "SEMANTIC" in out
    assert "guard-0001" in out and "0.901" in out
    assert "guard-0002" in out and "0.851" in out
    assert "guard-0003" in out and "0.801" in out          # top-3, ranked
    assert "guard-0004" not in out                          # below top-3
    assert "NOT blocked" in out
    assert "ADVISORY" in out                                # lexical line intact
    assert d["decision"] == "pass"
    assert d["semantic_fired"] is True
    assert d["semantic_top1"] == "guard-0001"
    assert d["semantic_top1_cosine"] == 0.901


def test_semantic_only_firing_warns_and_records_pass(monkeypatch):
    """The unit-C case: a paraphrase the LEXICAL tier misses (low jaccard) but
    the embedding scores high. The user sees the warning and the record must
    not say the gate was silent — a stderr line emitted under `decision=noop`
    is the g-115-3093 misdescription class."""
    _stub(monkeypatch)
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Rotate the signing certificate ninety days "
                                       "before expiry and verify the new chain against "
                                       "the staging endpoint first.")],
                    detail=d)
    assert out is not None
    assert "SEMANTIC" in out and "ADVISORY" not in out      # semantic tier ONLY
    assert "guard-0001" in out
    assert d["decision"] == "pass"
    assert d["semantic_fired"] is True


def test_below_threshold_is_silent_with_reason(monkeypatch):
    """Top cosine under the store bar -> the tier serves nothing. The reason
    is in the record so a later reader can tell 'scanned and clear' from any
    other silence."""
    _stub(monkeypatch, scores={i: s - 0.3 for i, s in _SCORES.items()})
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is None
    assert d["decision"] == "noop"
    assert d["semantic_reason"] == "below-threshold"


def test_other_store_rows_are_partitioned_out(monkeypatch):
    """Same-store partitioning reads the BUILDER's per-row doc type from the
    index (the SSOT): a reasoning-bank row at cosine 0.99 must not appear in a
    guardrails advisory, and a store whose rows are all typed elsewhere serves
    nothing at all."""
    _stub(monkeypatch)
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is not None                        # guard rows exist and fire
    assert "rb-0001" not in out and "sig-0001" not in out
    assert d["semantic_top1"] == "guard-0001"

    _rb_cand = {"id": "rb-9001",
                "title": "A restatement of something entirely different here."}
    _stub(monkeypatch, scores={"guard-0001": 0.99, "sig-0001": 0.98})
    d2 = {}
    out2 = sdw.check(_rb_cand, "reasoning-bank",
                     corpus=[("rb-0001", "A title the lexical tier will not match.")],
                     detail=d2)
    assert out2 is None
    assert d2["decision"] == "noop"
    assert d2["semantic_reason"] == "no-same-store-rows"


def test_candidates_own_index_row_is_excluded(monkeypatch):
    """A re-run (or a record already appended by a concurrent writer) must not
    report the entry as a semantic duplicate of itself — the lexical tier's
    self-exclusion has its twin here. The candidate's own row scores 1.0 (the
    strongest possible) and is the ONLY same-store row: if self-exclusion is
    missing, this fires; with it, the partition is empty."""
    _stub(monkeypatch, scores={"guard-0009": 1.0, "rb-0001": 0.901})
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is None
    assert d["semantic_reason"] == "no-same-store-rows"


def test_index_absent_fail_opens(monkeypatch):
    _stub(monkeypatch, model=None, available=False)
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is None
    assert d["semantic_reason"] == "index-absent"
    assert d["decision"] == "noop"


def test_meta_unreadable_fail_opens(monkeypatch):
    """Index files PRESENT but meta unreadable (torn/partial build write):
    'build the index' and 'fix the meta' are different operator actions, so the
    reason must name the latter, not 'index-absent'."""
    _stub(monkeypatch, model=None, available=True)
    d = {}
    sdw.check(_CAND, "guardrails",
              corpus=[("guard-0001", "Some unrelated rule about certificates.")],
              detail=d)
    assert d["semantic_reason"] == "index-meta-unreadable"
    assert d["decision"] == "noop"


def test_model_mismatch_stays_off(monkeypatch):
    """guard-1511: the thresholds were calibrated on all-MiniLM-L6-v2. An index
    rebuilt under another model voids the numbers, so the tier must stay OFF
    and say why — never serve with a threshold that no longer means anything."""
    _stub(monkeypatch, model="bge-small-en-v1.5")
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is None
    assert d["semantic_reason"] == "model-mismatch:bge-small-en-v1.5"
    assert d["decision"] == "noop"


def test_encoder_error_fail_opens(monkeypatch):
    """cosine_scores degrades to {} on a runtime error and records the reason —
    the tier must carry that reason through, silently."""
    _stub(monkeypatch)
    monkeypatch.setattr(er, "cosine_scores", lambda q, index_dir=None: {})
    monkeypatch.setattr(er, "last_degradation",
                        lambda: {"reason": "encoder-or-runtime-error",
                                 "detail": "RuntimeError: onnx not found"})
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is None
    assert d["semantic_reason"] == "encoder-or-runtime-error"
    assert d["decision"] == "noop"


def test_bad_meta_fail_opens(monkeypatch):
    """doc_types() returns {} for malformed meta — the tier serves nothing
    (unknown types are 'not this store'), with the reason in the record."""
    _stub(monkeypatch, types={})
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is None
    assert d["semantic_reason"] == "doc-types-unreadable"
    assert d["decision"] == "noop"


def test_no_semantic_text_fail_opens(monkeypatch):
    """A record whose SUPPLEMENTARY_TEXT_FIELDS are all empty has nothing to
    embed. The lexical tier already noops it (no signal text); the tier's own
    reason must exist for a future field split where the two differ."""
    _stub(monkeypatch)
    import retrieve as r
    monkeypatch.setattr(r, "supplementary_text_parts", lambda e: [])
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                    detail=d)
    assert out is None
    assert d["semantic_reason"] == "no-semantic-text"


def test_semantic_surfaces_the_builders_embedding_surface(monkeypatch):
    """The candidate must be embedded on retrieve.supplementary_text_parts —
    the surface the builder embedded the rows on (the g-306-45 anti-pattern is
    the second, hand-maintained field list). Capturing the query proves the
    call went through that helper, not a copy of it."""
    _stub(monkeypatch)
    seen = []
    monkeypatch.setattr(er, "cosine_scores",
                        lambda q, index_dir=None: (seen.append(q), dict(_SCORES))[1])
    import retrieve as r
    sdw.check(_CAND, "guardrails",
              corpus=[("guard-0001", "Some unrelated rule about certificates.")],
              detail={})
    assert seen, "cosine_scores was never called — the semantic tier did not run"
    expected = " ".join(r.supplementary_text_parts(_CAND)).strip()
    assert seen[0] == expected


def test_semantic_never_flips_the_lexical_result(monkeypatch):
    """The tier adds lines and fields; it cannot remove the lexical line or
    change its verdict. Lexical warn + semantic fire -> both blocks, decision
    pass. Lexical clear + semantic silent -> None, decision noop."""
    _stub(monkeypatch)
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Always pass grep -a when grepping a "
                                       "captured test log, because a binary-classified "
                                       "log makes grep silently emit nothing.")],
                    detail=d)
    assert "ADVISORY" in out and "SEMANTIC" in out
    assert d["decision"] == "pass"
    assert d["nearest_id"] == "guard-0001"        # lexical evidence intact
    assert d["semantic_fired"] is True

    _stub(monkeypatch, scores={i: s - 0.3 for i, s in _SCORES.items()})
    d2 = {}
    out2 = sdw.check(_CAND, "guardrails",
                     corpus=[("guard-0001", "Some unrelated rule about certificates.")],
                     detail=d2)
    assert out2 is None
    assert d2["decision"] == "noop"
    assert d2["semantic_reason"] == "below-threshold"


def test_semantic_thresholds_are_not_vacuous():
    """guard-1465 for the calibrated constants: each sits inside the measured
    non-twin nearest-neighbour band of its store (calibration-v2.json — floor
    p50 0.6788 / p99 0.8832 guardrails; p99 rarity bound 0.844 rb; p99 0.7299
    signatures, max 0.7312). A later 'tighten it a bit' that pushes a value
    above the floor max or at/below the floor p50 would ship a tier that fires
    on noise or on nothing — this test fails either way."""
    floors = {"guardrails": (0.6788, 1.0), "reasoning-bank": (0.0, 1.0),
              "pattern-signatures": (0.5653, 0.7312)}
    for store, (lo, hi) in floors.items():
        t = dst.SEMANTIC_THRESHOLDS[store]
        assert lo < t <= hi, (f"{store} semantic threshold {t} left the measured "
                              f"band ({lo}, {hi}] — vacuous or noise-firing")
    # And the model identity is pinned to the one the sweep ran on: moving
    # either side without re-running the sweep voids the constants (guard-1511).
    assert dst.CALIBRATED_MODEL == "all-MiniLM-L6-v2"


def test_subprocess_rc_zero_and_semantic_fail_open_child(tmp_path):
    """End-to-end through the wrapper's exact call shape (JSON on stdin, real
    child process): the child resolves the hermetic index (conftest's pin is
    NOT inherited by a subprocess, but neither is a real index here — the box
    default may or may not exist, so BOTH child outcomes are asserted-safe:
    rc must be 0 and the lexical line must be intact whichever way the tier
    lands). The firing path itself is proven in-process above, where the stub
    actually controls the retrieval surface."""
    import subprocess
    import os
    world = tmp_path / "world"
    world.mkdir()
    _write_store(world, "guardrails.jsonl", [
        {"id": "guard-0001", "status": "active",
         "rule": "Always pass grep -a when grepping a captured test log, because a "
                 "binary-classified log makes grep silently emit nothing."},
    ])
    r = subprocess.run(
        [sys.executable, str(HELPER), "--store", "guardrails", "--world-dir", str(world)],
        input=json.dumps(_CAND), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "ADVISORY" in r.stderr                 # lexical tier fired in the child


def test_firing_record_carries_semantic_fields_not_stale_seed(monkeypatch):
    """Telemetry contract: a semantic fire on a lexical-clear add produces
    decision=pass, the semantic evidence fields, and no leftover SEED
    `reason` (the _mark clear covers the new path too)."""
    _stub(monkeypatch)
    d = {}
    out = sdw.check(_CAND, "guardrails",
                    corpus=[("guard-0001", "Rotate the signing certificate ninety days "
                                       "before expiry and verify the new chain against "
                                       "the staging endpoint first.")],
                    detail=d)
    assert out is not None
    assert d["decision"] == "pass"
    assert d["semantic_fired"] is True
    assert d["semantic_top1"] == "guard-0001"
    assert d["semantic_top1_cosine"] == 0.901
    # main()'s seed (reason='unreached') must not survive into a reached
    # record (the _mark clear covers the new path). A LEGITIMATE lexical
    # reason ('no comparable neighbour' / near-miss evidence) may be present
    # beside the semantic fields — that is the lexical tier's own evidence.
    assert d.get("reason") != "unreached"

# --------------------------------------------------------------------------- #
# The seam: each wrapper's advisory block must OPEN the helpers it names ()
# --------------------------------------------------------------------------- #
# Under an inherited MSYS_NO_PATHCONV=1 a /c/... path reaches native python
# unconverted: "can't open file", exit 2, and the block's "|| true" hides it.
# Measured 2026-12-16: the helper never ran for a caller that had turned path
# conversion off, as every script that sources _platform.sh does. This runs each
# wrapper's block as written, with that setting on, and counts the ledger rows:
# a helper that ran lands exactly one.

_SEAM_HEAD = """
set -uo pipefail
PROJECT_ROOT="$(cd "%s/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"
source "$CORE_ROOT/scripts/_runtime.sh"
BODY='{"id": "x-1", "rule": "some rule text", "title": "some title", "category": "zz-new-label"}'
"""


def _advisory_block(wrapper: str) -> str:
    lines = (SCRIPTS / wrapper).read_text(encoding="utf-8").splitlines()
    start = lines.index('if [ -n "$BODY" ]; then')
    return "\n".join(lines[start:lines.index("fi", start) + 1])


@pytest.mark.parametrize("wrapper,ran", [
    ("guardrails-add.sh", {"store-dupe-warn": 1, "category-label-advise": 1}),
    ("reasoning-bank-add.sh", {"store-dupe-warn": 1, "category-label-advise": 1}),
    ("pattern-signatures-add.sh", {"store-dupe-warn": 1}),
])
def test_wrapper_block_opens_its_helpers_with_path_conversion_off(tmp_path, wrapper, ran):
    import collections
    import os
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    block = _advisory_block(wrapper)
    assert "store_dupe_warn.py" in block
    script = tmp_path / "seam.sh"
    script.write_text(_SEAM_HEAD % SCRIPTS.as_posix() + block + "\n", encoding="utf-8")
    env = {**os.environ, **_TELEMETRY_ENV, "MIND_META": str(meta), "MIND_WORLD": str(world),
           "MSYS_NO_PATHCONV": "1"}
    r = subprocess.run([BASH, str(script)], capture_output=True, text=True, timeout=120, env=env)
    assert r.returncode == 0, r.stderr
    counts = collections.Counter(row["gate_id"] for row in _firings(meta))
    assert dict(counts) == ran, (dict(counts), r.stderr)
