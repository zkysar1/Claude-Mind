"""owner_gated_setting_gate.py -- the write-time gate for owner-gated settings (, guard-795).

guard-795 (a spend setting's value is the owner's decision, changed in neither direction without
it) was honor-system at the file write: nothing looked at the Write / Edit / MultiEdit calls that
author the files the setting lives in. This file pins the gate -- a refusal per tool and per
binding form, the removal rule, the identifier and comment boundaries, per-site ratified values,
the registry parser, the fail-open paths, the loader's cost contract -- and the hook that calls
it, through the production shape (the bash wrapper, no agent bound).

BOTH DIRECTIONS ARE PINNED (rb-8987): a fence that only proves it REFUSES has not been shown to
still ADMIT the work it must not block.

Fixtures use a generic setting (WIDGET_POOL_SIZE) and generic paths (svc/deploy.py, svc/Pool.java).
The real setting and sites live in the world's registry, never in core.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))    # _bash_helpers lives beside the tests

import owner_gated_setting_gate as ogs  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

HOOK_SH = SCRIPTS / "path-resolution-hook.sh"
HOOK_PY = SCRIPTS / "path-resolution-hook.py"
NAME = "WIDGET_POOL_SIZE"
NOWHERE = "/nonexistent-ayoai-setting-dir"      # a path whose file cannot exist, so a Write has no baseline
DEPLOY = NOWHERE + "/svc/deploy.py"
POOL = NOWHERE + "/svc/Pool.java"
OWNER_NOTE = "owner directive, 2026-01-01"


def _site(path="svc/deploy.py", authorized=(1,), by=OWNER_NOTE):
    return {"path": path, "authorized": list(authorized), "ratified_by": by}


def _reg(*sites, name=NAME, guard="guard-0", sid="pool-size", value_regex=None):
    entry = {"id": sid, "guard": guard, "name": name, "sites": list(sites) or [_site()]}
    if value_regex is not None:
        entry["value_regex"] = value_regex
    return {"settings": [entry]}


REG = _reg()


def _check(tool, tool_input, path=DEPLOY, registry=None):
    return ogs.check(tool, tool_input, path, registry=REG if registry is None else registry, record=False)


def _write(content, path=DEPLOY, registry=None):
    return _check("Write", {"file_path": path, "content": content}, path, registry)


def _edit(old, new, path=DEPLOY, registry=None):
    return _check("Edit", {"file_path": path, "old_string": old, "new_string": new}, path, registry)


def _multi(pairs, path=DEPLOY, registry=None):
    edits = [{"old_string": o, "new_string": n} for o, n in pairs]
    return _check("MultiEdit", {"file_path": path, "edits": edits}, path, registry)


# --- refusals: one per tool ---------------------------------------------------------------------

def test_edit_that_binds_an_unratified_value_is_refused_and_names_the_setting():
    v = _edit(NAME + "=1", NAME + "=2")
    assert v.decision == "refuse"
    assert NAME in v.message and "guard-0" in v.message and "[2]" in v.message and "[1]" in v.message
    assert "Nothing was written." in v.message


def test_write_is_judged_against_the_file_as_it_stands(tmp_path):
    f = tmp_path / "svc" / "deploy.py"
    f.parent.mkdir()
    f.write_text("a = 1\n" + NAME + "=1\n", encoding="utf-8")
    p = str(f)
    assert _write("a = 2\n" + NAME + "=1\n", p).decision == "allow"             # binding unchanged
    assert _write(NAME + "=1\n" + NAME + "=1\n", p).decision == "allow"         # one more at the ratified value
    assert _write("a = 2\n" + NAME + "=2\n", p).decision == "refuse"            # 2 is bound
    assert _write("a = 1\n", p).decision == "refuse"                            # the ratified binding is dropped
    fresh = str(tmp_path / "other" / "svc" / "deploy.py")                       # no file, no baseline
    assert _write(NAME + "=2", fresh).decision == "refuse"
    assert _write(NAME + "=1", fresh).decision == "allow"


def test_a_none_old_string_is_an_empty_baseline_not_the_file_on_disk(tmp_path):
    f = tmp_path / "svc" / "deploy.py"
    f.parent.mkdir()
    f.write_text(NAME + "=1\n", encoding="utf-8")
    for new, decision in ((NAME + "=2", "refuse"), (NAME + "=1", "allow")):
        v = ogs.check("Edit", {"old_string": None, "new_string": new}, str(f), registry=REG, record=False)
        assert v.decision == decision


def test_multiedit_is_judged_per_edit_not_in_aggregate():
    v = _multi([(NAME + "=1", "x"), ("y", NAME + "=1")])    # edit 1 drops the binding; edit 2 puts one elsewhere
    assert v.decision == "refuse" and "edit 1 of 2" in v.message
    v = _multi([("a", "b"), ("c", NAME + "=2")])
    assert v.decision == "refuse" and "edit 2 of 2" in v.message
    assert _multi([("a", "b"), (NAME + "=1", NAME + "=1  # still one")]).decision == "allow"


# --- what counts as a binding ------------------------------------------------------------------

FORMS = [
    "{n}={v}", "{n} = {v}", "{n}: {v}", "export {n}={v}", "{n}='{v}'", '"{n}": "{v}"',
    '("{n}", "{v}")', 'getOrDefault("{n}", "{v}")', "  {n}  =  {v}  # trailing note",
]


@pytest.mark.parametrize("form", FORMS)
def test_every_binding_form_is_seen_in_both_directions(form):
    bound = lambda v: form.format(n=NAME, v=v)      # noqa: E731
    assert _edit("x", bound(2)).decision == "refuse"            # binds 2
    assert _edit("x", bound(1)).decision == "allow"             # binds the ratified 1
    assert _edit(bound(1), "x").decision == "refuse"            # drops the ratified binding
    assert _edit(bound(2), "x").decision == "allow"             # drops an unratified one


@pytest.mark.parametrize("text", [
    "MY_" + NAME + "=2", NAME + "_MAX=2", NAME + "2=2", NAME + "X: 2",       # a longer identifier binds nothing
    "if " + NAME + " == 2:", NAME + "=${N}", NAME + "=$N", NAME + "=",       # a comparison, a variable, no value
    "print(" + NAME + ")", "OTHER_SETTING=2",
    "# " + NAME + "=2", "    # " + NAME + "=2", "// " + NAME + "=2", "/* " + NAME + "=2 */", " * " + NAME + "=2",
])
def test_text_that_binds_nothing_is_never_refused(text):
    assert _edit("x", text).decision == "allow"
    assert _write(text).decision == "allow"


def test_a_flag_continuation_line_is_not_a_comment():
    assert _edit("x", "  --env " + NAME + "=2 \\").decision == "refuse"


def test_a_binding_shaped_string_in_a_registered_file_is_a_binding():
    # the gate reads text, so a quoted binding in the very file the setting lives in is judged like one
    assert _edit("x", 'cmd = "' + NAME + '=2"').decision == "refuse"


def test_without_a_value_regex_any_word_is_a_value():
    reg = _reg(_site(authorized=("auto",)))
    assert _edit(NAME + "=auto", NAME + "=manual", registry=reg).decision == "refuse"
    assert _edit(NAME + "=manual", NAME + "=auto", registry=reg).decision == "allow"


def test_a_value_regex_narrows_what_counts_as_a_value_and_alternation_is_contained():
    digits = _reg(_site(), value_regex=r"\d+")
    assert _edit("x", NAME + "=auto", registry=digits).decision == "allow"
    assert _edit("x", NAME + "=2", registry=digits).decision == "refuse"
    switch = _reg(_site(authorized=("on",)), value_regex="on|off")
    assert _edit("x", NAME + "=off", registry=switch).decision == "refuse"
    assert _edit("x", NAME + "=on", registry=switch).decision == "allow"


def test_a_value_must_end_at_a_word_boundary():
    digits = _reg(_site(), value_regex=r"\d+")
    assert _edit("x", NAME + "=2x", registry=digits).decision == "allow"       # not the integer 2
    assert _edit("x", NAME + "=2_", registry=digits).decision == "allow"
    assert _edit("x", NAME + "=2,", registry=digits).decision == "refuse"      # a delimiter ends it


# --- the removal rule and the pass-through ----------------------------------------------------------

def test_returning_to_the_ratified_value_is_never_refused():
    assert _edit(NAME + "=2", NAME + "=1").decision == "allow"
    assert _edit(NAME + "=0", NAME + "=1").decision == "allow"


def test_removing_the_last_ratified_binding_is_refused_and_says_why():
    v = _edit(NAME + "=1", "x")
    assert v.decision == "refuse" and "fall back to the code's own default" in v.message
    assert _edit(NAME + "=1", "# " + NAME + "=1").decision == "refuse"      # commenting it out is the same removal
    assert _edit(NAME + "=1\n" + NAME + "=2", NAME + "=2").decision == "refuse"   # only an unratified one is left


def test_dropping_one_of_several_ratified_bindings_leaves_it_bound_and_passes():
    assert _edit(NAME + "=1\n" + NAME + "=1", NAME + "=1").decision == "allow"
    assert _edit(NAME + "=1", NAME + "=1\n" + NAME + "=1").decision == "allow"


def test_a_moved_binding_and_an_edit_to_other_lines_are_no_change():
    assert _edit(NAME + "=1\nfoo", "foo\n" + NAME + "=1").decision == "allow"
    assert _edit("foo", "bar").decision == "allow"
    assert _edit(NAME + "=1", NAME + "=1  # note").decision == "allow"
    assert _edit("# note about " + NAME + "=2", "# new note about " + NAME + "=2").decision == "allow"


def test_an_extra_unratified_binding_beside_the_ratified_one_is_refused():
    assert _edit(NAME + "=1", NAME + "=1\n" + NAME + "=3").decision == "refuse"
    assert _edit(NAME + "=2", NAME + "=2\n" + NAME + "=2").decision == "refuse"       # a second binding at 2


def test_a_variable_value_binds_nothing_so_replacing_the_ratified_binding_with_one_is_a_removal():
    assert _edit(NAME + "=1", NAME + "=${N}").decision == "refuse"
    assert _edit(NAME + "=2", NAME + "=${N}").decision == "allow"


# --- ratified values are per site and may be several ---------------------------------------------------

def test_a_site_may_ratify_several_values():
    reg = _reg(_site(authorized=(1, 2)))
    assert _edit(NAME + "=1", NAME + "=2", registry=reg).decision == "allow"
    assert _edit(NAME + "=1", NAME + "=3", registry=reg).decision == "refuse"
    assert _edit(NAME + "=2", "x", registry=reg).decision == "refuse"          # 2 is ratified here
    assert _edit(NAME + "=3", "x", registry=reg).decision == "allow"


def test_a_string_and_an_int_ratify_the_same_value():
    for authorized in (("1",), (" 1 ",)):                  # surrounding blanks are not part of the value
        reg = _reg(_site(authorized=authorized))
        assert _edit(NAME + "=1", NAME + "=2", registry=reg).decision == "refuse"
        assert _edit(NAME + "=2", NAME + "=1", registry=reg).decision == "allow"


def test_each_site_judges_against_its_own_ratified_values():
    reg = _reg(_site("svc/deploy.py", (1,)), _site("svc/Pool.java", (0,)))
    assert _edit(NAME + "=0", NAME + "=1", POOL, reg).decision == "refuse"     # 1 is the deploy value, not this site's
    assert _edit(NAME + "=1", NAME + "=0", DEPLOY, reg).decision == "refuse"
    assert _edit(NAME + "=1", NAME + "=0", POOL, reg).decision == "allow"
    assert _edit(NAME + "=0", NAME + "=1", DEPLOY, reg).decision == "allow"


def test_two_settings_at_one_site_are_judged_independently():
    reg = {"settings": [{"id": "a", "name": "ALPHA_LIMIT", "sites": [_site(authorized=(5,))]},
                        {"id": "b", "name": NAME, "sites": [_site()]}]}
    assert _edit("ALPHA_LIMIT=5", "ALPHA_LIMIT=6", registry=reg).decision == "refuse"
    assert _edit(NAME + "=1", NAME + "=1  # x\nALPHA_LIMIT=5", registry=reg).decision == "allow"
    assert _edit(NAME + "=1", NAME + "=2\nALPHA_LIMIT=5", registry=reg).decision == "refuse"


@pytest.mark.parametrize("path,decision", [
    (NOWHERE + "/svc/deploy.py", "refuse"), ("svc/deploy.py", "refuse"),
    ("/r/other/svc/deploy.py", "refuse"),                                    # a worktree copy of the site
    ("/r/SVC/Deploy.PY", "refuse"), ("C:\\r\\svc\\deploy.py", "refuse"),    # case and separators
    ("/r/mysvc/deploy.py", "allow"), ("/r/svc/deploy.py.bak", "allow"),     # a suffix is matched on a boundary
    ("/r/svc/xdeploy.py", "allow"), ("/r/deploy.py", "allow"),
])
def test_a_site_matches_on_a_separator_boundary_and_ignores_case_and_separators(path, decision):
    assert _edit(NAME + "=1", NAME + "=2", path).decision == decision


# --- the deny text -------------------------------------------------------------------------------------

def test_the_message_names_the_setting_and_the_ratified_value_and_no_remedy_and_survives_braces():
    reg = _reg(_site(), guard="guard-{0}")
    msgs = [_write(NAME + "=2", NOWHERE + "/{x}/svc/deploy.py", reg).message,
            _edit(NAME + "=1", NAME + "=2", NOWHERE + "/{name}/svc/deploy.py", reg).message,
            _multi([(NAME + "=1", "x")], registry=reg).message]
    for m in msgs:
        assert m and NAME in m and "[1]" in m and "guard-{0}" in m
        low = m.lower()
        # guard-5502: a refusal that ends with its own exception is read as a procedure
        assert not any(w in low for w in ("override", "bypass", "waive", "--force", "registry", "ratified_by",
                                          "authorized", ogs.REGISTRY_NAME))


# --- the registry parser ---------------------------------------------------------------------------------

def test_parse_registry_names_every_malformed_entry_and_keeps_the_good_ones():
    good = {"id": "ok", "name": NAME, "sites": [_site()]}

    def bad(**kw):
        return dict({"id": "x", "name": NAME, "sites": [_site()]}, **kw)

    def site(**kw):
        return dict({"path": "svc/x.py", "authorized": [1], "ratified_by": "w"}, **kw)

    entries = [
        5, {"name": NAME, "sites": [_site()]},                                 # not a mapping; no id
        bad(name="1bad"), bad(name=7),                                         # name is not an identifier
        bad(value_regex=r"(\d+)"), bad(value_regex="["),                       # a capture group; an unusable pattern
        bad(sites=[site(ratified_by="")]), bad(sites=[{"path": "svc/x.py", "authorized": [1]}]),   # no ratified_by
        bad(sites=[site(path="")]), bad(sites=[site(authorized=[])]), bad(sites=[site(authorized=["  "])]),
        bad(sites=[site(authorized=[True])]), bad(sites=[site(authorized=[1.5])]),   # a yes/no read as a bool; a float
        bad(sites="svc/x.py"),
    ]
    settings, problems = ogs.parse_registry({"settings": [entries[0], good] + entries[1:]})
    assert [s["id"] for s in settings] == ["ok"]
    text = "\n".join(problems)
    for needle in ("is not a mapping", "has no id", "no usable name", "unusable value_regex", "no ratified_by",
                   "has no path", "no usable authorized list", "gates nothing"):
        assert needle in text, needle
    assert len(problems) >= len(entries)


def test_a_bad_site_does_not_disable_its_good_sibling():
    reg = {"settings": [{"id": "s", "name": NAME,
                         "sites": [{"path": "svc/x.py", "authorized": [1]}, _site()]}]}
    settings, problems = ogs.parse_registry(reg)
    assert len(settings) == 1 and [s["path"] for s in settings[0]["sites"]] == ["svc/deploy.py"]
    assert any("ratified_by" in p for p in problems)
    v = _edit(NAME + "=1", NAME + "=2", registry=reg)
    assert v.decision == "refuse" and any("ratified_by" in n for n in v.notes)    # still enforced, and says what it skipped


@pytest.mark.parametrize("raw,problem", [
    (None, None), ({}, None), ({"settings": None}, None), ([], None), ({"settings": "x"}, "not a list"),
])
def test_an_empty_registry_is_empty_not_broken_and_a_wrong_shape_is_named(raw, problem):
    settings, problems = ogs.parse_registry(raw)
    assert settings == []
    assert problems == [] if problem is None else any(problem in p for p in problems)


class _Boom(dict):
    def get(self, *a, **k):
        raise RuntimeError("boom")


def test_a_registry_the_parser_cannot_read_is_named_never_clean():
    assert ogs.parse_registry(_Boom()) == ([], ["registry unreadable: RuntimeError"])


def test_registry_problems_with_no_site_hit_make_the_gate_unavailable_not_clean():
    reg = {"settings": [{"id": "s", "name": NAME, "sites": [{"path": "svc/x.py", "authorized": [1]}]}]}
    v = _edit(NAME + "=1", NAME + "=2", registry=reg)
    assert v.decision == "unavailable" and any("ratified_by" in n for n in v.notes)
    assert _edit(NAME + "=1", NAME + "=2", registry={}).decision == "allow"       # deliberately none


# --- the gate's own failures fail OPEN, and say so -------------------------------------------------------

@pytest.mark.parametrize("tool,tool_input", [
    ("Write", None), ("Write", "text"), ("Write", {}), ("Write", {"content": 7}),
    ("Edit", {"new_string": None, "old_string": 3}),
    ("MultiEdit", {"edits": "no"}), ("MultiEdit", {"edits": [None, 5]}),
])
def test_malformed_input_is_allowed_and_never_raises(tool, tool_input):
    assert ogs.check(tool, tool_input, DEPLOY, registry=REG, record=False).decision == "allow"


@pytest.mark.parametrize("path", [None, "", "   ", 7])
def test_a_missing_path_is_allowed(path):
    assert ogs.check("Edit", {"old_string": "a", "new_string": NAME + "=2"}, path, registry=REG,
                     record=False).decision == "allow"


def test_an_internal_error_is_unavailable_and_names_its_type():
    v = ogs.check("Edit", _Boom(), DEPLOY, registry=REG, record=False)
    assert v.decision == "unavailable" and "RuntimeError" in v.notes[0]


def test_a_registry_loader_that_raises_is_unavailable(monkeypatch):
    def raises(path):
        raise OSError("disk")
    monkeypatch.setattr(ogs, "_load_registry", raises)
    v = ogs.check("Edit", {"old_string": "a", "new_string": NAME + "=2"}, DEPLOY, record=False)
    assert v.decision == "unavailable" and "OSError" in v.notes[0]


def test_other_tools_are_not_judged():
    assert _check("Bash", {"command": "echo " + NAME + "=2"}).decision == "allow"
    assert _check("NotebookEdit", {"new_source": NAME + "=2"}).decision == "allow"


# --- one row per judgment that scanned a site, labelled by branch (guard-502) ------------------------------

@pytest.fixture
def rows(monkeypatch):
    got = []
    monkeypatch.setattr(ogs, "_telemetry", lambda decision, tool, path, label, **kw: got.append((decision, label, kw)))
    return got


def test_each_logged_branch_carries_its_own_decision_path(rows):
    for old, new in ((NAME + "=1", NAME + "=2"), (NAME + "=1", "x"), (NAME + "=1", NAME + "=1  # x")):
        ogs.check("Edit", {"old_string": old, "new_string": new}, DEPLOY, registry=REG)
    assert [(d, p) for d, p, _ in rows] == [("refuse", "refuse_adds"), ("refuse", "refuse_removes"),
                                            ("allow", "allow_scanned")]
    assert (rows[0][2]["added"], rows[0][2]["removed"], rows[0][2]["setting"]) == (["2"], ["1"], "pool-size")


def test_the_hot_path_leaves_no_row(rows):
    ogs.check("Edit", {"old_string": "a", "new_string": "b"}, DEPLOY, registry=REG)             # does not name the setting
    ogs.check("Edit", {"old_string": NAME + "=1", "new_string": NAME + "=2"}, NOWHERE + "/other.py", registry=REG)
    ogs.check("Bash", {"command": NAME + "=2"}, DEPLOY, registry=REG)
    ogs.check("Edit", {"old_string": NAME + "=1", "new_string": NAME + "=2"}, DEPLOY, registry=REG, record=False)
    assert rows == []


def test_registry_problems_and_internal_errors_leave_fail_open_rows_without_misusing_gate_error(rows):
    bad = {"settings": [{"id": "s", "name": NAME, "sites": [{"path": "svc/x.py", "authorized": [1]}]}]}
    ogs.check("Edit", {"old_string": NAME + "=1", "new_string": NAME + "=2"}, DEPLOY, registry=bad)
    ogs.check("Edit", _Boom(), DEPLOY, registry=REG)
    (d1, p1, kw1), (d2, p2, kw2) = rows
    assert (d1, p1) == ("unavailable", "registry_entry_skipped") and "ratified_by" in kw1["registry_error"]
    assert kw1.get("error") is None                                    # a validation message is not an exception
    assert (d2, p2, kw2["error"]) == ("unavailable", "gate_exception", "RuntimeError")


def test_the_row_the_gate_hands_to_gate_log_has_the_documented_shape(monkeypatch):
    import _gate_log
    seen = []
    monkeypatch.setattr(_gate_log, "log", lambda gate_id, decision, **kw: seen.append((gate_id, decision, kw)))
    ogs._telemetry("refuse", "Edit", DEPLOY, "refuse_adds", setting="pool-size", added=["2"], removed=["1"])
    ogs._telemetry("allow", "Write", DEPLOY, "allow_scanned", setting="pool-size")
    ogs._telemetry("unavailable", "Edit", DEPLOY, "registry_entry_skipped", registry_error="s has no ratified_by")
    ogs._telemetry("unavailable", "Edit", DEPLOY, "gate_exception", error="RuntimeError")
    assert [(g, d) for g, d, _ in seen] == [(ogs.GATE_ID, "block"), (ogs.GATE_ID, "noop"),
                                            (ogs.GATE_ID, "fail_open"), (ogs.GATE_ID, "fail_open")]
    block, noop, skipped, raised = (kw for _, _, kw in seen)
    assert block["trigger_matched"] == "pool-size" and block["caller"] == "path-resolution-hook"
    assert block["extra"] == {"decision_path": "refuse_adds", "tool": "Edit", "basename": "deploy.py",
                              "setting": "pool-size", "added": ["2"], "removed": ["1"]}     # a name, never the path or text
    assert noop["trigger_matched"] is None and noop["extra"]["decision_path"] == "allow_scanned"
    assert skipped["gate_error"] is None and skipped["extra"]["registry_error"] == "s has no ratified_by"
    assert raised["gate_error"] == "RuntimeError" and "registry_error" not in raised["extra"]


def test_a_telemetry_failure_never_reaches_the_caller(monkeypatch):
    import _gate_log

    def broken(*a, **k):
        raise OSError("spool full")
    monkeypatch.setattr(_gate_log, "log", broken)
    ogs._telemetry("refuse", "Edit", DEPLOY, "refuse_adds", setting="pool-size")      # must not raise
    v = ogs.check("Edit", {"old_string": NAME + "=1", "new_string": NAME + "=2"}, DEPLOY, registry=REG)
    assert v.decision == "refuse"                                                      # and the verdict stands


# --- the loader: where the registry comes from and what it costs ------------------------------------------

REG_YAML = """\
settings:
  - id: pool-size
    guard: guard-0
    name: WIDGET_POOL_SIZE
    value_regex: '\\d+'
    sites:
      - path: svc/deploy.py
        authorized: [1]
        ratified_by: "owner directive, 2026-01-01"
"""


def _world(tmp_path, monkeypatch, text=None):
    world = tmp_path / "world"
    (world / "config").mkdir(parents=True)
    if text is not None:
        (world / "config" / (ogs.REGISTRY_NAME + ".yaml")).write_text(text, encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.delenv("MIND_AGENT", raising=False)
    return world


def _from_world(old, new, path=DEPLOY):
    return ogs.check("Edit", {"old_string": old, "new_string": new}, path, record=False)


def test_the_world_registry_is_read_and_enforced(tmp_path, monkeypatch):
    _world(tmp_path, monkeypatch, REG_YAML)
    assert _from_world(NAME + "=1", NAME + "=2").decision == "refuse"
    assert _from_world(NAME + "=1", "x").decision == "refuse"
    assert _from_world(NAME + "=1", NAME + "=1  # x").decision == "allow"
    assert _from_world(NAME + "=2", NAME + "=1").decision == "allow"
    assert _from_world(NAME + "=1", NAME + "=2", NOWHERE + "/SVC/Deploy.PY").decision == "refuse"   # case-insensitive


def test_no_registry_file_is_inert_and_never_asks_the_storage_layer(tmp_path, monkeypatch):
    import yaml
    import _world_config
    _world(tmp_path, monkeypatch, None)
    monkeypatch.setattr(_world_config, "load_world_config", lambda *a, **k: pytest.fail("loader materialises overlays"))
    monkeypatch.setattr(yaml, "safe_load", lambda *a, **k: pytest.fail("parsed a registry that is not there"))
    assert _from_world(NAME + "=1", NAME + "=2").decision == "allow"


def test_a_write_to_a_file_the_registry_does_not_name_never_parses_the_registry(tmp_path, monkeypatch):
    import yaml
    _world(tmp_path, monkeypatch, REG_YAML)
    monkeypatch.setattr(yaml, "safe_load", lambda *a, **k: pytest.fail("parsed the registry for an unrelated file"))
    assert _from_world(NAME + "=1", NAME + "=2", NOWHERE + "/notes.md").decision == "allow"


def test_a_registry_that_is_not_valid_yaml_is_unavailable_and_names_the_error(tmp_path, monkeypatch):
    _world(tmp_path, monkeypatch, "# svc/deploy.py\nsettings: [unclosed\n")
    v = _from_world(NAME + "=1", NAME + "=2")
    assert v.decision == "unavailable" and "Error" in v.notes[0]


# --- the registry names the gate and the hook really calls it ----------------------------------------------

def test_the_gate_is_registered_and_the_hook_calls_it_after_the_pii_gate_and_before_agent_resolution():
    import yaml
    reg = yaml.safe_load((REPO / "core" / "config" / "gates.yaml").read_text(encoding="utf-8"))
    gate = {g["id"]: g for g in reg["gates"]}[ogs.GATE_ID]
    assert gate["script"] == "core/scripts/owner_gated_setting_gate.py" and (REPO / gate["script"]).is_file()
    assert gate["instrumented"] is True and gate["retirement_eligible"] is False and gate["override_flag"] is None
    assert {Path(s["file"]).name for s in gate["sites"]} == {"path-resolution-hook.py"}
    src = HOOK_PY.read_text(encoding="utf-8")
    pii, ours, resolve = (src.index("owner_pii_write_gate"), src.index("owner_gated_setting_gate"),
                          src.index("# --- Resolve agent binding ---"))
    assert pii < ours < resolve and ogs.GATE_ID in src


# --- the hook, through the production shape ---------------------------------------------------------------------
# The harness runs `bash core/scripts/path-resolution-hook.sh` with the tool call as JSON on stdin and
# no MIND_AGENT in its environment (guard-1742: a hand-run with the agent set is a different shape).

pytestmark_hook = pytest.mark.skipif(shutil.which(BASH) is None, reason="needs bash")


def _hook_world(tmp_path, registry=True):
    """A tmp world (holding the registry) and a tmp site file that binds the setting to 1."""
    (tmp_path / "world" / "config").mkdir(parents=True)
    (tmp_path / "meta").mkdir(exist_ok=True)
    if registry:
        (tmp_path / "world" / "config" / (ogs.REGISTRY_NAME + ".yaml")).write_text(REG_YAML, encoding="utf-8")
    site = tmp_path / "repo" / "svc" / "deploy.py"
    site.parent.mkdir(parents=True)
    site.write_text("a = 1\n" + NAME + "=1\n", encoding="utf-8")
    return site


def _env(tmp_path, log):
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_AGENT", "MIND_SID", "GATE_LOG_ALLOW_PYTEST")}
    env.update({"STORAGE_BACKEND": "local", "PROJECT_ROOT": str(REPO).replace("\\", "/"),
                "MIND_META": str(tmp_path / "meta"), "MIND_WORLD": str(tmp_path / "world")})
    if log:
        env["GATE_LOG_ALLOW_PYTEST"] = "1"
    return env


def _payload(site, tool, old, new):
    path = str(site)
    tin = {"Write": {"file_path": path, "content": new},
           "Edit": {"file_path": path, "old_string": old, "new_string": new},
           "MultiEdit": {"file_path": path, "edits": [{"old_string": old, "new_string": new}]}}[tool]
    return {"tool_name": tool, "tool_input": tin, "session_id": "unbound-test"}


def _run_hook(tmp_path, payload, *, log=False):
    return subprocess.run([BASH, HOOK_SH.as_posix()], input=json.dumps(payload), env=_env(tmp_path, log),
                          cwd=str(REPO), capture_output=True, text=True, timeout=120)


def _decision(p):
    if not p.stdout.strip():
        return "approve", ""
    hs = json.loads(p.stdout)["hookSpecificOutput"]
    return hs["permissionDecision"], hs["permissionDecisionReason"]


def _gate_rows(tmp_path):
    rows = []
    for f in sorted((tmp_path / "meta").glob("gate-firings*.jsonl")):
        rows += [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r["gate_id"] == ogs.GATE_ID]


@pytestmark_hook
@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_the_hook_denies_each_write_tool_with_no_agent_bound(tmp_path, tool):
    site = _hook_world(tmp_path)
    p = _run_hook(tmp_path, _payload(site, tool, NAME + "=1", NAME + "=2"))
    decision, reason = _decision(p)
    assert (p.returncode, decision) == (0, "deny"), p.stderr
    assert NAME in reason and "guard-0" in reason and "[1]" in reason
    assert "registry" not in reason.lower()


@pytestmark_hook
@pytest.mark.parametrize("old,new", [
    (NAME + "=1", NAME + "=1  # still one"),            # the binding is unchanged
    ("a = 1", "a = 2"),                                 # another line
    (NAME + "=1", NAME + "=1\nb = 2"),
])
def test_the_hook_still_admits_work_that_leaves_the_setting_alone(tmp_path, old, new):
    site = _hook_world(tmp_path)
    p = _run_hook(tmp_path, _payload(site, "Edit", old, new))
    assert (p.returncode, p.stdout.strip()) == (0, "")


@pytestmark_hook
def test_the_hook_admits_returning_the_setting_to_the_ratified_value(tmp_path):
    site = _hook_world(tmp_path)
    site.write_text("a = 1\n" + NAME + "=2\n", encoding="utf-8")       # a lapse left it at 2
    p = _run_hook(tmp_path, _payload(site, "Edit", NAME + "=2", NAME + "=1"))
    assert (p.returncode, p.stdout.strip()) == (0, "")


@pytestmark_hook
def test_the_hook_leaves_labelled_rows_and_never_the_text(tmp_path):
    site = _hook_world(tmp_path)
    sentinel = "sentinel-7f3a9c"
    deny = _run_hook(tmp_path, _payload(site, "Edit", NAME + "=1", NAME + "=2  # " + sentinel), log=True)
    assert _decision(deny)[0] == "deny" and sentinel not in deny.stdout + deny.stderr
    assert _decision(_run_hook(tmp_path, _payload(site, "Edit", NAME + "=1", NAME + "=1  # " + sentinel),
                               log=True))[0] == "approve"
    assert _decision(_run_hook(tmp_path, _payload(site, "Edit", "a = 1", "a = 2  # " + sentinel),
                               log=True))[0] == "approve"             # does not name the setting: no row
    rows = _gate_rows(tmp_path)
    assert [(r["decision"], r["extra"]["decision_path"]) for r in rows] == [("block", "refuse_adds"),
                                                                           ("noop", "allow_scanned")]
    assert rows[0]["trigger_matched"] == "pool-size" and rows[0]["caller"] == "path-resolution-hook"
    assert (rows[0]["extra"]["added"], rows[0]["extra"]["removed"]) == (["2"], ["1"])
    blob = "\n".join(f.read_text(errors="replace") for f in tmp_path.rglob("*") if f.is_file())
    assert sentinel not in blob, "no store may receive the text that was written"


@pytestmark_hook
def test_without_a_registry_the_hook_admits_and_leaves_no_row(tmp_path):
    site = _hook_world(tmp_path, registry=False)
    p = _run_hook(tmp_path, _payload(site, "Edit", NAME + "=1", NAME + "=2"), log=True)
    assert (p.returncode, p.stdout.strip()) == (0, "") and _gate_rows(tmp_path) == []


@pytestmark_hook
def test_a_broken_gate_module_fails_open_and_the_hook_leaves_a_fail_open_row(tmp_path):
    site = _hook_world(tmp_path)
    # the hook's own except branch: the module is present in sys.modules but has no `check`
    code = ("import sys, types, runpy; sys.modules['owner_gated_setting_gate'] = "
            "types.ModuleType('owner_gated_setting_gate'); runpy.run_path(%r, run_name='__main__')" % str(HOOK_PY))
    p = subprocess.run([sys.executable, "-c", code], input=json.dumps(_payload(site, "Edit", NAME + "=1", NAME + "=2")),
                       env=_env(tmp_path, True), cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert (p.returncode, p.stdout.strip()) == (0, "")
    [row] = _gate_rows(tmp_path)
    assert (row["decision"], row["gate_error"], row["caller"]) == ("fail_open", "ImportError", "path-resolution-hook")
    assert row["extra"]["decision_path"] == "hook_import_failed"
