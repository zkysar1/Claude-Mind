""" — `update-goal` must refuse an unregistered goal field at the WRITE.

THE DEFECT. `aspirations-update-goal.sh <goal> <field> <value>` accepted ANY field
name and silently created it on the shared goal record. `aspirations-update-goal.sh
g-115-5642 __probe__ x` wrote a `__probe__` key with no warning, and setting it to
the documented clearing value `null` left the key PRESENT with value None — while
CLAUDE.md forbids the direct JSONL edit that would remove it. One keystroke slip
was a permanent schema mutation on a store the whole fleet reads.

WHY IT IS SELF-CONCEALING, which is the part that makes a write-path gate the only
real fix. Every consumer that reads a goal by field name — goal-selector scoring,
the reclaim lanes, the sweeps, the daemon compose — silently ignores a stray twin.
So the write LOOKS accepted and has no effect, and the author moves on believing
state changed. Measured cost already on the record: a `precondition_unmet` FIELD
(that string is a defer_reason PREFIX, not a field name) on a goal whose author
believed it had been deferred. It never was, and nothing said so.

SCALE AT DERIVATION (2026-08-18, alpha, cc-08): 147 distinct top-level keys across
2,791 live goals in every status, 27 of them strays.

WHY THE DAEMON IS THE PRIMARY TARGET. This framework is daemon-only
(`.claude/rules/no-python-cli-fallback.md`): the wrapper reaches
`rt_call POST /v1/aspirations/update-goal`, so `aspirations.py::cmd_update_goal` is
not on the production path. The CLI twin carries the same refusal, and the last two
tests here pin that BOTH call sites import the one shared list rather than keeping
hand-typed copies — a test that exercised only the CLI copy would pass while the
defect stayed fully open (guard-742/547, the same class this codebase re-learns).
"""
import json
import os
import pathlib
import subprocess
import sys

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
if str(_SRC.parent) not in sys.path:
    sys.path.insert(0, str(_SRC.parent))
_CORE_SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(_CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_CORE_SCRIPTS))
_REPO_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# One package root, so no second file_locks module and no orphan hold-sampler thread ().
from mind_api.src.endpoints.aspirations_write import update_goal  # noqa: E402
import _goal_fields  # noqa: E402

_PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]


class _StubPaths:
    project_root = pathlib.Path(".")
    # Deliberately NOT cwd, and deliberately not a real directory. On the ADMIT
    # path `update_goal` reaches `log_unstructured_override(ctx.paths.world, ...)`,
    # which appends to `world / "blocker-gate-overrides.jsonl"` — so a
    # cwd-relative world made every run of this file drop a real audit ledger at
    # PROJECT_ROOT. That artifact was then committed (989031be4) and shipped on
    # origin/main, arming a merge wedge on every box whose test run recreated it
    # (). The autouse fixture below replaces this per test; the poison
    # value is what guarantees that deleting the fixture can never silently
    # restore the cwd write — the ledger would land somewhere unwritable instead,
    # and the positive control in the override test would fail.
    world = pathlib.Path("/nonexistent/g-115-6814-stub-world-not-patched")
    agent_name = "test-agent"


@pytest.fixture(autouse=True)
def _stub_world(tmp_path, monkeypatch):
    """Point the stub's world at a per-test tmp dir, for EVERY test here.

    Module-wide rather than applied only to the one test that writes today. The
    allowlist gate fires BEFORE path resolution, so *which* tests reach I/O is a
    property of which ones the gate ADMITS — and that set changes whenever the
    allowlist does. Scoping the redirect to the current writer would leave the
    next admitted test to rediscover this at PROJECT_ROOT, which is exactly how
    the artifact got committed the first time.
    """
    monkeypatch.setattr(_StubPaths, "world", tmp_path)
    return tmp_path


class _StubCtx:
    """Minimal ctx. The allowlist gate fires BEFORE source resolution, path
    resolution, the gates pipeline and the lock — deliberately, so a bad field
    name costs no I/O — which is exactly what lets a stub reach it without any
    live fleet state."""

    def __init__(self, field, headers=None):
        self.query = {"id": "g-115-6573", "field": field}
        self.body = b'"x"'
        self.headers = headers or {}
        self.paths = _StubPaths()


# Every stray shape actually measured on live records, one per failure mode.
@pytest.mark.parametrize("bad", [
    "__probe__",            # the goal's own reproduction case
    "_probe",               # a second agent ran the same schema probe
    "precondition_unmet",   # a defer_reason PREFIX typed into the field slot
    "complete-by",          # hyphenated; matches a SCRIPT name, not a field
    "created",              # twin of created_at (1,935 goals carry the real one)
    "lastAchieved",         # camelCase drift from lastAchievedAt
    "description_append",   # invented to append to description
    "defer_resaon",         # a plain typo — the everyday case, never observed
                            # on disk precisely because the gate is what makes
                            # it visible
])
def test_unknown_field_is_refused_by_the_daemon(bad):
    resp = update_goal(_StubCtx(bad))
    assert resp is not None, f"{bad!r} was admitted — the gate did not fire"
    assert resp.status == 400
    body = str(getattr(resp, "body", ""))
    assert "unknown_goal_field" in body, body[:300]
    # The message must NAME the field. A refusal that does not is unactionable:
    # the caller cannot tell which of its arguments was wrong.
    assert bad in body, body[:300]


def test_refusal_names_the_field_the_author_probably_meant():
    """A near-miss should be repairable from the message alone.

    Every stray measured in the census was either a probe artifact or a near-miss
    of a real field, so the single most useful thing the refusal can carry is the
    canonical name.
    """
    body = str(getattr(update_goal(_StubCtx("created")), "body", ""))
    assert "created_at" in body, body[:300]


@pytest.mark.parametrize("good", [
    "status", "defer_reason", "progress_note", "outcome_class",
    "participants", "verification", "priority", "description",
    # Rare BUT legitimate and documented — rarity was deliberately not used to
    # classify, because these would have been refused by a frequency rule.
    "deliverable_file", "closes_knowledge_debt",
])
def test_known_fields_pass_the_allowlist_gate(good):
    """The control, and the more important half of this file.

    A false refusal on a shared write path breaks live work for the WHOLE fleet,
    which is strictly worse than the drift being fixed. `resp is None` here would
    mean the gate admitted it and execution continued past this point; any
    non-None Response means the gate refused a legitimate field.
    """
    resp = update_goal(_StubCtx(good))
    if resp is not None:
        body = str(getattr(resp, "body", ""))
        assert "unknown_goal_field" not in body, (
            f"{good!r} is legitimate but the allowlist gate refused it: {body[:300]}"
        )


def test_worker_retrospective_marker_passes_the_allowlist_gate():
    """ — the retrospective marker must be writable.

    worker_retrospective._write_marker writes MARKER_FIELD with no override, so
    while the name was unregistered every stamp was refused and none landed (0
    of 4006 live goals carried it, 2026-09-28). The name comes from the WRITER's
    own constant, never retyped here: the writer and aspiration-trajectory both
    reach it through that constant, which is why a scan for field-name literals
    missed it. test_unknown_field_is_refused_by_the_daemon is the control: with
    the registration reverted this test fails while that one still passes.
    """
    import worker_retrospective
    field = worker_retrospective.MARKER_FIELD
    assert _goal_fields.is_known(field), f"{field!r} is missing from GOAL_KNOWN_FIELDS"
    resp = update_goal(_StubCtx(field))
    if resp is not None:
        body = str(getattr(resp, "body", ""))
        assert "unknown_goal_field" not in body, body[:300]


def test_fire_when_passes_the_allowlist_gate():
    """fire_when must be writable: goal-schemas.md documents it and five readers act on it.

    goal-selector.py, recurring-precondition-sweep.py, recurring-starvation-check.py,
    the streak-break canary in aspirations_write.py and gates/paid_probe.py all read a
    goal's fire_when, and update_goal runs a paid-probe check on a fire_when edit
    (g-306-572). While the name was unregistered every write was refused, at add and at
    update alike, so that check could never run and no goal carried the field (0 records
    in any queue, 2026-12-05). It holds a dict, so it is a structured field too: a
    malformed JSON value is refused rather than stored as text no reader would act on.
    test_unknown_field_is_refused_by_the_daemon is the control: with the registration
    reverted this test fails while that one still passes.
    """
    assert _goal_fields.is_known("fire_when"), "'fire_when' is missing from GOAL_KNOWN_FIELDS"
    assert "fire_when" in _goal_fields.GOAL_STRUCTURED_FIELDS
    resp = update_goal(_StubCtx("fire_when"))
    if resp is not None:
        body = str(getattr(resp, "body", ""))
        assert "unknown_goal_field" not in body, body[:300]


def test_serves_outcome_passes_the_allowlist_gate():
    """ - serves_outcome must be writable.

    The proving-lane advisory (core/scripts/gates/proving_lane_serves.py) tells a filer to set
    serves_outcome on a goal that serves an open outcome, and the census ratchet read the name as 1
    undeclared name on 3 world goals (2026-12-13) while it sat outside GOAL_KNOWN_FIELDS, so an
    update-goal write of it was refused as unknown_goal_field.
    test_unknown_field_is_refused_by_the_daemon is the control: with the registration reverted this
    test fails while that one still passes.
    """
    assert _goal_fields.is_known("serves_outcome"), "'serves_outcome' is missing from GOAL_KNOWN_FIELDS"
    resp = update_goal(_StubCtx("serves_outcome"))
    if resp is not None:
        body = str(getattr(resp, "body", ""))
        assert "unknown_goal_field" not in body, body[:300]


def test_retire_disposition_stamps_only_registered_goal_fields():
    """ - every name the retire-time disposition stamps must be registered.

    _disposition_open_goals_on_retire sets its fields straight on the goal dict, so the
    update-goal allowlist never sees them. skipped_at and stranded_on_retire went
    unregistered that way, and the census ratchet read them as 2 undeclared names (49
    world goals each, 2026-12-11). This runs the real writer and checks the names it
    ACTUALLY set, so a field added to it later fails here and not in a ratchet days on.
    test_unknown_field_is_refused_by_the_daemon is the control: with the registration
    reverted this test fails while that one still passes.
    """
    from mind_api.src.endpoints.aspirations_write import _disposition_open_goals_on_retire
    goal = {"id": "g-900-01", "status": "pending", "recurring": False}
    before = set(goal)
    assert _disposition_open_goals_on_retire({"goals": [goal]}, "asp-900") == ["g-900-01"]
    new_names = set(goal) - before
    assert {"skipped_at", "stranded_on_retire"} <= new_names, (
        f"the writer no longer sets the names this test pins: {sorted(new_names)}")
    unregistered = sorted(f for f in new_names if not _goal_fields.is_known(f))
    assert not unregistered, (
        f"the retire-time disposition stamps goal fields missing from GOAL_KNOWN_FIELDS: "
        f"{unregistered}")


def test_override_header_admits_a_new_field(_stub_world):
    """The escape hatch must actually open, or the gate is a wall.

    A genuinely new field is a deliberate act with a justification on the audit
    ledger — not something the author has to route around by inventing a
    different name, which is how strays are born in the first place.
    """
    resp = update_goal(_StubCtx(
        "genuinely_new_field",
        headers={"x-mind-allow-new-field": "shipping its writer in this change"},
    ))
    body = str(getattr(resp, "body", "")) if resp is not None else ""
    assert "unknown_goal_field" not in body, (
        "the override header did not admit the field: " + body[:300]
    )

    # POSITIVE CONTROL, and the pin against  regressing. This is the
    # ONE test that runs past the gate into real I/O, and the writer is
    # best-effort — `log_unstructured_override` swallows every write error and
    # returns None. So pointing `world` at the wrong place does not fail: it
    # silently disables the audit trail while the assertion above still passes.
    # Asserting the record landed in the tmp dir is a complete inverse of the
    # defect: if the write went to cwd (PROJECT_ROOT) instead, this is missing.
    ledger = _stub_world / "blocker-gate-overrides.jsonl"
    assert ledger.exists(), (
        "the field was admitted but no override record reached the audit ledger "
        f"at {ledger} — either the world path is wrong (the write escaped to cwd, "
        "which is the g-115-6814 defect) or the logging call was dropped"
    )
    record = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
    assert record["source"] == "daemon:update_goal:allow-new-field", record
    assert record["justification"] == "shipping its writer in this change", record


def test_cli_twin_refuses_without_touching_the_store(tmp_path):
    """The CLI path carries the same refusal, and refuses BEFORE the lock.

    `g-000-00` does not exist; if the gate ran after the read, the error would be
    'not found' instead. Asserting on the gate's own message pins the ORDER, not
    merely the refusal — a gate placed after the lock would still refuse, while
    paying I/O for every typo.
    """
    proc = subprocess.run(
        [sys.executable, "core/scripts/aspirations.py",
         "update-goal", "g-000-00", "__probe__", "x"],
        cwd=str(_PROJECT_ROOT), capture_output=True, text=True, timeout=60,
        env={**os.environ, "MIND_WORLD": str(tmp_path / "world"), "MIND_META": str(tmp_path / "meta")},
    )
    assert proc.returncode != 0, "CLI admitted an unknown field"
    err = proc.stderr
    assert "unknown goal field" in err, err[-400:]
    assert "not found" not in err.lower(), (
        "the gate ran AFTER the store read — it should refuse before any I/O: "
        + err[-400:]
    )


def test_both_write_paths_import_the_one_list_rather_than_copying_it():
    """The structural half, and the reason this file exists at all.

    Two hand-typed copies of an allowlist drift, and NOTHING FAILS when they do:
    the CLI-side list keeps looking correct while the daemon — the live path —
    silently diverges. Pinning the import is what makes a future copy-paste a
    test failure instead of an invisible split.
    """
    daemon_src = (_SRC / "endpoints" / "aspirations_write.py").read_text(encoding="utf-8")
    cli_src = (_CORE_SCRIPTS / "aspirations.py").read_text(encoding="utf-8")
    for name, src in (("daemon", daemon_src), ("cli", cli_src)):
        assert "_goal_fields" in src, f"{name} path does not reference the shared list"
        assert "GOAL_KNOWN_FIELDS = frozenset" not in src, (
            f"{name} path defines its own allowlist — it must IMPORT the one in "
            f"core/scripts/_goal_fields.py, never re-declare it"
        )


def test_allowlist_and_stray_set_are_disjoint():
    """A name in both sets would make the gate's verdict depend on lookup order."""
    overlap = _goal_fields.GOAL_KNOWN_FIELDS & set(_goal_fields.GOAL_STRAY_FIELDS)
    assert not overlap, f"fields classified both ways: {sorted(overlap)}"
    assert len(_goal_fields.GOAL_KNOWN_FIELDS) > 100, (
        "the allowlist collapsed — a generator bug once produced a 1-element set "
        "by concatenating adjacent string literals, which refused every field"
    )


def test_every_goal_template_field_passes_the_allowlist_gate():
    """: a field the goal TEMPLATE tells authors to write must be writable.

    core/config/aspirations.yaml goal_templates._common_fields is where a new
    goal's fields are copied from. review_requested and review_completed sat there
    (and in goal-schemas.md) while GOAL_KNOWN_FIELDS lacked both, so from the
    allowlist's introduction (2026-08-18) until 2026-09-23 the async Review Gate's
    documented write was refused on every goal and its reader never fired. The
    census that derived the allowlist could not see them: no goal carried a field
    nothing could write. Reading the template here, rather than hand-typing its
    names, is what catches the next template field that ships unregistered.
    """
    import yaml
    cfg = yaml.safe_load((_PROJECT_ROOT / "core" / "config" / "aspirations.yaml")
                         .read_text(encoding="utf-8"))
    names = list(cfg["goal_templates"]["_common_fields"])
    assert "review_requested" in names, "the template moved; re-point this test"
    refused = [
        name for name in names
        if "unknown_goal_field" in str(getattr(update_goal(_StubCtx(name)), "body", ""))
    ]
    assert not refused, f"goal-template fields the allowlist refuses: {refused}"
