"""test_skill_gaps_hardening.py —  regression pins.

Covers the meta-yaml.py list-value/dotpath hardening + the skill-gaps schema
validator that together make the gaps-as-string + orphan-key corruption class
unable to recur:

  - parse_value: a JSON list/dict value round-trips instead of being stored as
    a literal string (gaps-as-string fix).
  - navigate: bracket-index notation (gaps[N]) routes to a list index instead
    of creating a literal sibling key (orphan-key fix).
  - cmd_set: index == len(list) appends (the real list-overlay behavior the
    orphan-key bug faked).
  - skill-gaps-validate: detects each corruption class as a detective net.

Pure stdlib + importlib (loads the hyphen-named scripts as modules). Hermetic:
parse_value / navigate / cmd_set run in-process with the I/O boundary
monkeypatched, so nothing touches the live meta/ or world/ directories
(guard-652 — no live MIND_WORLD/MIND_META coupling; no subprocess).
"""
from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import types
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent          # core/scripts
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))  # so meta-yaml's `from _paths import` resolves


def _load(modname: str, filename: str):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Loaded once (each exec runs meta-yaml's reconfigure_stdio — keep it to one call).
_MY = _load("meta_yaml_mod", "meta-yaml.py")
_VAL = _load("skill_gaps_validate_mod", "skill-gaps-validate.py")


# ---------------------------------------------------------------------------
# parse_value — JSON list/dict round-trip (gaps-as-string fix)
# ---------------------------------------------------------------------------

def test_parse_value_json_list_and_dict():
    assert _MY.parse_value("[1, 2, 3]") == [1, 2, 3]
    assert _MY.parse_value('["a", "b"]') == ["a", "b"]
    assert _MY.parse_value('{"id": "gap-007"}') == {"id": "gap-007"}
    assert _MY.parse_value('[{"id": "x"}]') == [{"id": "x"}]


def test_parse_value_scalars_unchanged():
    assert _MY.parse_value("null") is None
    assert _MY.parse_value("true") is True
    assert _MY.parse_value("false") is False
    assert _MY.parse_value("42") == 42
    assert _MY.parse_value("3.14") == 3.14
    assert _MY.parse_value("hello") == "hello"


def test_parse_value_invalid_json_falls_through_to_string():
    # Looks like JSON but isn't valid -> stays a string (no crash).
    assert _MY.parse_value("[draft] needs review") == "[draft] needs review"
    assert _MY.parse_value("{unquoted: bad}") == "{unquoted: bad}"
    assert _MY.parse_value("[") == "["


# ---------------------------------------------------------------------------
# navigate — bracket-index normalization (orphan-key fix)
# ---------------------------------------------------------------------------

def test_navigate_bracket_index_routes_to_list():
    data = {"gaps": [{"id": "gap-001"}, {"id": "gap-002"}]}
    parent, key = _MY.navigate(data, "gaps[1].id")
    assert parent is data["gaps"][1]
    assert key == "id"
    parent, key = _MY.navigate(data, "gaps[1]")
    assert parent is data["gaps"]
    assert key == 1


def test_navigate_dotted_numeric_still_works():
    data = {"gaps": [{"id": "gap-001"}]}
    parent, key = _MY.navigate(data, "gaps.0.id")
    assert parent is data["gaps"][0]
    assert key == "id"


def test_navigate_append_position_returns_len():
    data = {"gaps": [{"id": "gap-001"}, {"id": "gap-002"}]}
    parent, key = _MY.navigate(data, "gaps[2]")   # index == len -> append slot
    assert parent is data["gaps"]
    assert key == 2


# ---------------------------------------------------------------------------
# cmd_set — list-index append + list-value round-trip (real code, stubbed I/O)
# ---------------------------------------------------------------------------

def _run_cmd_set(initial: dict, dotpath: str, value: str, string: bool = False) -> dict:
    """Drive the real cmd_set with the I/O boundary stubbed; return written dict."""
    captured: dict = {}
    orig = (_MY.read_yaml, _MY.write_yaml, _MY.resolve_path, _MY.append_log)
    _MY.read_yaml = lambda path: initial
    _MY.write_yaml = lambda path, data: captured.update(data=data)
    _MY.resolve_path = lambda rel: Path(rel)
    _MY.append_log = lambda *a, **k: "mc-test"
    try:
        args = types.SimpleNamespace(
            file="skill-gaps.yaml", dotpath=dotpath, value=value,
            string=string, reason="g-115-1263 test",
        )
        _MY.cmd_set(args)
    finally:
        _MY.read_yaml, _MY.write_yaml, _MY.resolve_path, _MY.append_log = orig
    return captured["data"]


def test_cmd_set_appends_via_bracket_index():
    out = _run_cmd_set(
        {"gaps": [{"id": "gap-001"}, {"id": "gap-002"}]},
        "gaps[2]", '{"id": "gap-003", "status": "registered"}',
    )
    gaps = out["gaps"]
    assert isinstance(gaps, list) and len(gaps) == 3
    assert gaps[2] == {"id": "gap-003", "status": "registered"}
    assert "gaps[2]" not in out  # the orphan key MUST NOT exist


def test_cmd_set_list_value_round_trips_as_list():
    out = _run_cmd_set({}, "years", "[2025, 2026]")
    assert out["years"] == [2025, 2026]
    assert not isinstance(out["years"], str)


def test_cmd_set_string_flag_forces_literal():
    out = _run_cmd_set({}, "note", "[2025, 2026]", string=True)
    assert out["note"] == "[2025, 2026]"  # --string keeps it verbatim


# ---------------------------------------------------------------------------
# duplicate id — no append stores a record whose id the list holds (guard-2159)
# ---------------------------------------------------------------------------

def _run_cmd_append(initial: dict, dotpath: str, raw: str):
    """Drive the real cmd_append with the I/O boundary stubbed; return the written dict."""
    # cmd_append reads, checks and writes inside ONE _fileops.locked_modify_yaml call, so
    # that call is the boundary: the stub hands the modifier `initial` and records what
    # it returns. A bare read_yaml or write_yaml (an unlocked read-modify-write, inside
    # which a peer's append could land and be lost) fails the test.
    import _fileops
    captured: dict = {}
    orig = (_fileops.locked_modify_yaml, _MY.read_yaml, _MY.write_yaml, _MY.resolve_path,
            sys.stdin)
    _fileops.locked_modify_yaml = lambda path, fn, *a, **k: captured.update(data=fn(initial))
    _MY.read_yaml = _MY.write_yaml = _unlocked_io
    _MY.resolve_path = lambda rel: Path(rel)
    sys.stdin = io.StringIO(raw)
    try:
        _MY.cmd_append(types.SimpleNamespace(file="skill-gaps.yaml", dotpath=dotpath))
    finally:
        (_fileops.locked_modify_yaml, _MY.read_yaml, _MY.write_yaml, _MY.resolve_path,
         sys.stdin) = orig
    return captured.get("data")


def _unlocked_io(*_args, **_kwargs):
    raise AssertionError("cmd_append must read and write inside one locked_modify_yaml call")


def _exit_code(fn):
    try:
        fn()
    except SystemExit as e:
        return e.code
    return None


def test_cmd_append_refuses_an_id_the_list_holds():
    initial = {"gaps": [{"id": "gap-242"}, {"id": "gap-243", "procedure_name": "theirs"}]}
    code = _exit_code(lambda: _run_cmd_append(
        initial, "gaps", '{"id": "gap-243", "procedure_name": "mine"}'))
    assert code == 1
    assert initial["gaps"] == [{"id": "gap-242"}, {"id": "gap-243", "procedure_name": "theirs"}]


def test_cmd_append_stores_a_new_id():
    out = _run_cmd_append({"gaps": [{"id": "gap-001"}]}, "gaps", '{"id": "gap-002"}')
    assert [g["id"] for g in out["gaps"]] == ["gap-001", "gap-002"]


def test_cmd_append_leaves_records_without_id_unchecked():
    out = _run_cmd_append({"roi_history": [{"date": "2026-12-06", "roi": 1.0}]},
                          "roi_history", '{"date": "2026-12-06", "roi": 1.0}')
    assert len(out["roi_history"]) == 2


def test_cmd_append_does_not_refuse_a_null_id():
    out = _run_cmd_append({"gaps": [{"note": "no id here"}]}, "gaps", '{"id": null, "note": "x"}')
    assert len(out["gaps"]) == 2


def test_cmd_set_refuses_an_id_the_list_holds_on_index_append():
    initial = {"gaps": [{"id": "gap-001"}, {"id": "gap-002"}]}
    code = _exit_code(lambda: _run_cmd_set(initial, "gaps[2]", '{"id": "gap-001"}'))
    assert code == 1
    assert initial["gaps"] == [{"id": "gap-001"}, {"id": "gap-002"}]


def test_cmd_set_refuses_a_positional_set_over_another_id():
    """A gaps[<len>] whose <len> is stale lands below the true length, and it used to
    replace the record there whole, at rc 0 (guard-4739)."""
    initial = {"gaps": [{"id": "gap-001"}, {"id": "gap-002"}, {"id": "gap-003"}]}
    code = _exit_code(lambda: _run_cmd_set(initial, "gaps[2]", '{"id": "gap-099"}'))
    assert code == 1
    assert initial["gaps"][2] == {"id": "gap-003"}


def test_cmd_set_still_replaces_a_record_with_its_own_id():
    out = _run_cmd_set({"gaps": [{"id": "gap-001", "status": "registered"}]},
                       "gaps[0]", '{"id": "gap-001", "status": "forged"}')
    assert out["gaps"] == [{"id": "gap-001", "status": "forged"}]


def test_forge_gap_read_back_checks_content_in_both_skills():
    """Both forge-gap lanes write through skill-gap-record.sh, which reads a new gap
    back by content, never by id presence (guard-2159): an id-presence probe passes
    on a colliding record. The script's own behavior is pinned in
    test_skill_gap_record.py; this pins that neither lane drifts back to prose."""
    for rel in ("core/config/encode-session-lanes/full-pass.md", ".claude/skills/aspirations-spark/SKILL.md"):
        text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        assert "skill-gap-record.sh" in text, rel
        assert 'meta-set.sh skill-gaps.yaml "gaps[' not in text, rel
    script = (PROJECT_ROOT / "core/scripts/skill-gap-record.py").read_text(encoding="utf-8")
    assert "_registered_by_content" in script
    assert '_REFUSALS = ("duplicate_id", "id_mismatch")' in script


# ---------------------------------------------------------------------------
# skill-gaps-validate — detective layer catches each corruption class
# ---------------------------------------------------------------------------

def test_validator_passes_valid():
    data = {"last_updated": "2026-05-27",
            "gaps": [{"id": "gap-001"}, {"id": "gap-002"}]}
    assert _VAL.validate(data) == []


def test_validator_catches_gaps_as_string():
    issues = _VAL.validate({"gaps": "[{'id': 'gap-001'}]"})
    assert any("STRING" in i for i in issues)


def test_validator_catches_orphan_key():
    issues = _VAL.validate({"gaps": [{"id": "gap-001"}], "gaps[1]": {"id": "gap-002"}})
    assert any("orphan key" in i for i in issues)


def test_validator_catches_duplicate_id():
    issues = _VAL.validate({"gaps": [{"id": "gap-001"}, {"id": "gap-001"}]})
    assert any("duplicate gap id" in i for i in issues)


def test_validator_catches_missing_id_and_nonmap_entry():
    issues = _VAL.validate({"gaps": [{"no_id": 1}, "not-a-mapping"]})
    assert any("missing a non-empty string 'id'" in i for i in issues)
    assert any("expected a mapping" in i for i in issues)


def test_validator_catches_missing_gaps_key():
    issues = _VAL.validate({"last_updated": "2026-05-27"})
    assert any("missing top-level 'gaps'" in i for i in issues)


# ---------------------------------------------------------------------------
# gap_statuses vocabulary — SSOT + the drift checks guard-426 prescribes
# (). The suppressing set was copied into three readers with no
# authoritative source; these pin the copies to the declaration so a fourth
# status cannot be coined ad hoc and silently mis-classified again.
# ---------------------------------------------------------------------------

PROJECT_ROOT = TESTS_DIR.parents[2]


def _vocab():
    v = _VAL.load_status_vocabulary()
    assert v, ("gap_statuses is unreadable in core/config/skill-gaps.yaml — the "
               "status check degrades to a silent skip without it")
    return v


def test_status_vocabulary_loads_from_config_ssot():
    """The reader is wired to a real declaration, not to nothing (rb-335)."""
    v = _vocab()
    for name, spec in v.items():
        assert isinstance(spec, dict), f"{name} is {type(spec).__name__}, expected a mapping"
        # Both axes are required and DISTINCT: deferred-to-goal suppresses
        # forging without being terminal, so neither may be inferred from the other.
        for axis in ("terminal", "suppresses_forge"):
            assert isinstance(spec.get(axis), bool), f"{name}.{axis} must be a bool"
    assert any(s["terminal"] for s in v.values()), "no terminal status declared"
    assert any(s["suppresses_forge"] and not s["terminal"] for s in v.values()), (
        "no non-terminal suppressing status declared — the two axes have "
        "collapsed, which is the distinction gap_statuses exists to hold")


def test_validator_accepts_every_declared_status_and_absence():
    v = _vocab()
    data = {"gaps": [{"id": f"gap-{i:03d}", "status": s}
                     for i, s in enumerate(sorted(v))]}
    assert _VAL.validate(data, status_vocabulary=v) == []
    # A gap with no status at all stays valid — declaring the vocabulary does
    # not make the field mandatory (guard-334: no schema weight past the writer).
    assert _VAL.validate({"gaps": [{"id": "gap-001"}]}, status_vocabulary=v) == []


def test_validator_flags_undeclared_status():
    issues = _VAL.validate({"gaps": [{"id": "gap-001", "status": "coined-ad-hoc"}]},
                           status_vocabulary=_vocab())
    assert any("undeclared status" in i and "coined-ad-hoc" in i for i in issues)


def test_validator_skips_status_check_without_vocabulary():
    """No vocabulary => skip, never fail. An unreadable config is not corruption
    of the file under test; main() prints the NOTE that keeps it non-silent."""
    assert _VAL.validate({"gaps": [{"id": "gap-001", "status": "anything"}]}) == []


def test_main_actually_passes_the_vocabulary():
    """Pins the PRODUCTION path. validate() defaults the check OFF, so a reader
    that main() forgot to wire would leave every test above green while the CLI
    checked nothing — the writer-without-reader trap one level up (rb-335)."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "skill-gaps.yaml"
        p.write_text("gaps:\n- id: gap-001\n  status: coined-ad-hoc\n", encoding="utf-8")
        assert _VAL.main(["skill-gaps-validate", str(p)]) == 1
        p.write_text("gaps:\n- id: gap-001\n  status: registered\n", encoding="utf-8")
        assert _VAL.main(["skill-gaps-validate", str(p)]) == 0


def test_terminal_set_matches_declared_vocabulary():
    """coordination_merge keeps an inline copy on the cross-box merge hot path.
    guard-426 permits that ONLY with a drift check diffing it against the source."""
    cm = _load("coordination_merge_mod", "coordination_merge.py")
    v = _vocab()
    declared_terminal = {k for k, s in v.items() if s["terminal"]}
    assert set(cm._SKILL_GAP_TERMINAL) == declared_terminal, (
        f"_SKILL_GAP_TERMINAL {set(cm._SKILL_GAP_TERMINAL)} has drifted from "
        f"gap_statuses terminal subset {declared_terminal}")
    assert cm._SKILL_GAP_DEFERRED in v, "_SKILL_GAP_DEFERRED is not a declared status"
    assert v[cm._SKILL_GAP_DEFERRED]["suppresses_forge"] is True
    assert v[cm._SKILL_GAP_DEFERRED]["terminal"] is False


# spark's forge filters and tracker re-check load on demand from this file
# (LLM-reduction item 407), so spark's text is its SKILL.md plus the digest.
_SPARK_FORGE_DIGEST = "core/config/spark-forge-digest.md"


def _skill_text(rel):
    body = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
    if rel == ".claude/skills/aspirations-spark/SKILL.md":
        body += (PROJECT_ROOT / _SPARK_FORGE_DIGEST).read_text(encoding="utf-8")
    return body


def test_forge_filters_name_every_declared_suppressing_status():
    """The two SKILL.md forge filters are prose copies of the same set. A status
    absent from one re-qualifies its gap as forge-ready on every evolve pass.

    Matches the DELIMITED token (`x` / "x" / 'x'), not a bare substring. A bare
    substring search false-passes on incidental prose, and measurably so on the
    exact word that matters: g-115-3517's own text predicts `rejected` and
    `superseded` as the likely next additions, and declaring `rejected` made the
    bare-substring form report BOTH files compliant when neither filter named it
    — it was matching "Bare \"sq-018\" is rejected" and a convention-changes
    `status = "rejected"`. All four real statuses appear delimited in both files;
    both hypotheticals now fail correctly.

    RESIDUAL, stated rather than papered over: evolve alone still carries one
    delimited `"rejected"` (an unrelated convention-changes status), so a
    per-file assertion would false-pass there. The test is sound only because it
    requires BOTH files — do not weaken it to one.
    """
    import re
    v = _vocab()
    suppressing = {k for k, s in v.items() if s["suppresses_forge"]}
    for rel in (".claude/skills/aspirations-evolve/SKILL.md",
                ".claude/skills/aspirations-spark/SKILL.md"):
        body = _skill_text(rel)
        missing = sorted(s for s in suppressing
                         if not re.search(r"[`\"']" + re.escape(s) + r"[`\"']", body))
        assert not missing, (f"{rel} (spark: with {_SPARK_FORGE_DIGEST}) does not name suppressing "
                             f"status {missing} as a delimited token")


_QUEUE_LOCAL_TOKENS = ("QUEUE-LOCAL IDS", "MIND_AGENT=<gap.registered_by>")


def _missing_queue_local_tokens(body: str) -> list:
    return [t for t in _QUEUE_LOCAL_TOKENS if t not in body]


def test_tracker_recheck_carries_queue_local_ids_clause_in_both_skills():
    """The `deferred-to-goal` tracker re-check is prose in TWO skills (guard-426: a copy
    needs a drift check). A per-agent tracker id (g-001-NN) names a different goal in
    every agent's queue, so a bare probe answers about the CALLER's goal and can void or
    complete a live deferral from an unrelated one. Both copies must keep the clause
    (rationale: core/config/rationale/gap-tracker-queue-local-ids.md).

    The helper is positive-controlled first: a body without the clause must report BOTH
    tokens missing, so a green result below cannot be a vacuous pass."""
    assert _missing_queue_local_tokens("a body with no such clause") == list(_QUEUE_LOCAL_TOKENS)
    for rel in (".claude/skills/aspirations-evolve/SKILL.md",
                ".claude/skills/aspirations-spark/SKILL.md"):
        body = _skill_text(rel)
        missing = _missing_queue_local_tokens(body)
        assert not missing, f"{rel} lost the tracker queue-local-ids clause: missing {missing}"


def test_spark_keeps_the_gap_write_inline_and_loads_the_forge_digest_after_it():
    """Spark carries the forge gate, the lookup, both gap writes and the `type` rule,
    then names the digest; the verdict handling and the forge criteria check live only
    in the digest (item 407). Order matters: the pointer must come after the register
    call, where the verdict prints, and before the next Phase 6.5 handler."""
    skill = (PROJECT_ROOT / ".claude/skills/aspirations-spark/SKILL.md").read_text(encoding="utf-8")
    digest = (PROJECT_ROOT / _SPARK_FORGE_DIGEST).read_text(encoding="utf-8")
    start = skill.index("# Forge awareness:")
    block = skill[start:skill.index("# -- Pattern-Outcome Recording", start)]
    for token in ('{"find":', '"gap_id":', '"procedure_name":', "g-115-3131"):
        assert token in block, f"spark's forge block lost {token}"
    pointer = block.index("Read core/config/spark-forge-digest.md")
    assert pointer > block.rindex("skill-gap-record.sh"), "the digest pointer precedes the gap write"
    # At the IF/ELSE level: one level deeper, only a newly registered gap would reach the forge check.
    indent = {len(ln) - len(ln.lstrip()) for ln in block.splitlines()
              if ln.lstrip().startswith(("Read core/config/spark-forge-digest.md", "IF gap already exists"))}
    assert len(indent) == 1, "the digest pointer sits inside one branch of the gap lookup"
    for token in ("forge-ready-file.sh", "skill-gap-deferral-recheck.sh", "guard-1578"):
        assert token in digest, f"the forge digest lost {token}"
        assert token not in skill, f"{token} is back in spark's always-loaded text"


# ---------------------------------------------------------------------------
# Aggregate runner (mirrors the repo's def-main test convention)
# ---------------------------------------------------------------------------

def main() -> int:
    tests = [obj for name, obj in sorted(globals().items())
             if name.startswith("test_") and callable(obj)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS: {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL: {t.__name__}: {e}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"ERROR: {t.__name__}: {type(e).__name__}: {e}", file=sys.stderr)
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
