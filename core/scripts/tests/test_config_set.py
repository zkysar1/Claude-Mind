"""config-set.py: a tuned setting takes effect, stays in its limits and is recorded.

The write runs through the REAL daemon handlers in this process (_inprocess_meta.py)
against a temp meta dir, and every value is read back through the reader that uses it.
The same path over HTTP and through the wrapper is in
mind_api/tests/test_wrapper_config_set.py.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

from _inprocess_meta import InProcessMeta

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # a dataclass in the module looks itself up here
    spec.loader.exec_module(mod)
    return mod


cs = _load("config_set", "config-set.py")

# goal-selector.py needs MIND_AGENT to load; put the environment back afterwards
# (rb-1096), as test_goal_selector_outcome_alignment_config.py does.
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "bravo")
import _paths  # noqa: E402

gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
WHY = ["--reason", "leaves pile up", "--triggered-by", "tree debt over its limit"]

# What a vessel writes for itself. No tuning may drop it.
VESSEL = {"aspirations.reducer_selection_policy.worker_threshold": 1}


@pytest.fixture
def meta(tmp_path, monkeypatch):
    import _config_overlay
    h = InProcessMeta(tmp_path)
    h.seed("config-overrides.yaml", {"overrides": dict(VESSEL)})
    h.seed("config-changes.yaml", {"changes": []})
    monkeypatch.setattr(_config_overlay, "META_DIR", h.meta)
    monkeypatch.setattr(cs._rt, "rt_call", lambda m, p, body=None, **kw: _serve(h, p, body))
    return h


def _serve(h, path, body):
    handler = {"/v1/meta/yaml/set": h.my.set_field, "/v1/meta/yaml/append": h.my.append_item}[path]
    status, text = h._call(handler, body=json.loads(body))
    if status != 200:
        raise cs._rt.RtError(f"daemon HTTP {status}", status=status, body=text)
    return text


def run(capsys, *args, why=WHY):
    rc = cs.main([*args, *why])
    return rc, json.loads(capsys.readouterr().out)


def _files(h):
    return {p.name: p.read_bytes() for p in h.meta.iterdir() if p.is_file()}


# --- the fault -----------------------------------------------------------------

def test_a_dotted_set_into_overrides_is_refused_not_answered_set(meta):
    """It used to answer "set" and store nested maps no reader looks at."""
    before = _files(meta)
    status, text = meta.set_field("config-overrides.yaml", "overrides.tree.config.K_max",
                                  '{"value": 12, "previous": 40}')
    assert status == 400 and "config-set.sh" in text
    assert _files(meta) == before


def test_other_writes_to_the_overrides_file_still_work(meta):
    assert meta.set_field("config-overrides.yaml", "overrides", '{"tree.config.K_max": 12}')[0] == 200
    assert meta.load("config-overrides.yaml")["overrides"] == {"tree.config.K_max": 12}


# --- the repair ----------------------------------------------------------------

def test_a_tuned_setting_is_read_back_and_recorded(meta, capsys):
    from _config_overlay import merged_config
    old = merged_config("tree.yaml")["config"]["K_max"]
    rc, out = run(capsys, "tree", "K_max", "12", why=[*WHY, "--session", "7"])
    assert rc == 0
    assert (out["status"], out["key"], out["value"], out["previous"]) == (
        "set", "tree.config.K_max", 12, old)
    assert merged_config("tree.yaml")["config"]["K_max"] == 12

    overrides = meta.load("config-overrides.yaml")["overrides"]
    entry = overrides.pop("tree.config.K_max")
    assert overrides == VESSEL, "every other override stays"
    assert set(entry) == {"value", "previous", "changed_date"}
    assert (entry["value"], entry["previous"]) == (12, old)

    (change,) = meta.load("config-changes.yaml")["changes"]
    assert change.pop("date").startswith(entry["changed_date"])
    assert change == {"param": "tree.config.K_max", "config_file": "tree.yaml",
                      "old_value": old, "new_value": 12, "reason": WHY[1], "session": 7,
                      "triggered_by": WHY[3]}
    assert meta.meta_log()[-1]["field"] == "overrides.tree.config.K_max"
    assert meta.meta_log()[-1]["meta_change_id"] == out["meta_change_id"]


def test_a_second_tuning_replaces_the_first_and_keeps_its_value_as_previous(meta, capsys):
    run(capsys, "tree", "config.K_max", "12")
    rc, out = run(capsys, "tree.yaml", "K_max", "15")
    assert rc == 0 and out["previous"] == 12
    assert meta.load("config-overrides.yaml")["overrides"]["tree.config.K_max"]["value"] == 15
    assert [c["new_value"] for c in meta.load("config-changes.yaml")["changes"]] == [12, 15]


def test_a_fresh_meta_dir_gets_both_files(meta, capsys):
    (meta.meta / "config-overrides.yaml").unlink()
    (meta.meta / "config-changes.yaml").unlink()
    rc, _ = run(capsys, "tree", "K_max", "12")
    assert rc == 0
    assert meta.load("config-overrides.yaml")["overrides"]["tree.config.K_max"]["value"] == 12
    assert len(meta.load("config-changes.yaml")["changes"]) == 1


def test_the_value_already_in_effect_writes_nothing(meta, capsys):
    before = _files(meta)
    rc, out = run(capsys, "aspirations", "recurring.urgency_max", "4.0")
    assert rc == 0 and out["status"] == "unchanged"
    assert _files(meta) == before


# --- refusals: exit 2 and not one byte written ----------------------------------

@pytest.mark.parametrize("args,why", [
    (("tree", "K_max", "41"), "outside [3, 40]"),
    (("tree", "K_max", "2"), "outside [3, 40]"),
    (("tree", "K_max", "1" + "0" * 400), "outside [3, 40]"),
    (("tree", "K_max", "1e999"), "not a number"),
    (("tree", "K_max", "12.5"), "not a whole number"),
    (("tree", "K_max", "true"), "not a number"),
    (("tree", "K_max", "NaN"), "not a number"),
    (("tree", "K_max", "[12]"), "not a number"),
    (("tree", "K_max", "twelve"), "not a number"),
    (("aspirations", "default_scope", "galaxy"), "not one of"),
    (("tree", "K_mx", "12"), "not in the modifiable: block"),
    (("tree", "l1_domains", "12"), "not in the modifiable: block"),
    # Two keys end in the name; the modifiable name ends no key at all.
    (("tree", "max_decompose_per_invocation", "10"), "ambiguous"),
    (("skill-gaps", "max_skills", "50"), "none"),
    # goal-selector.py and the claim gate read it straight from the file.
    (("aspirations", "multi_agent.claim_timeout_hours", "6"), "TAKES_EFFECT"),
    (("../tree.yaml", "K_max", "12"), "not a core/config file name"),
    (("absent", "K_max", "12"), "not read"),
])
def test_refused(meta, capsys, args, why):
    before = _files(meta)
    rc, out = run(capsys, *args)
    assert rc == 2 and out["status"] == "refused" and why in out["error"], out
    assert _files(meta) == before


def test_an_empty_reason_is_refused(meta, capsys):
    rc, out = run(capsys, "tree", "K_max", "12", why=["--reason", " ", "--triggered-by", "x"])
    assert rc == 2 and out["status"] == "refused"


def test_no_meta_dir_is_refused(meta, capsys, monkeypatch):
    import _config_overlay
    monkeypatch.setattr(_config_overlay, "META_DIR", None)
    rc, out = run(capsys, "tree", "K_max", "12")
    assert rc == 2 and "no meta dir" in out["error"]


# --- a failure is never reported as set ------------------------------------------

def test_a_write_that_lands_elsewhere_is_failed(meta, capsys, monkeypatch, tmp_path):
    other = InProcessMeta(tmp_path / "other")
    monkeypatch.setattr(cs._rt, "rt_call", lambda m, p, body=None, **kw: _serve(other, p, body))
    rc, out = run(capsys, "tree", "K_max", "12")
    assert rc == 1 and out["status"] == "failed"
    assert out["written"] is True and out["recorded"] is False and "read back 40" in out["error"]


def test_a_missing_service_is_failed_with_nothing_written(meta, capsys, monkeypatch):
    def down(*a, **kw):
        raise cs._rt.RtError("daemon not reachable")
    monkeypatch.setattr(cs._rt, "rt_call", down)
    before = _files(meta)
    rc, out = run(capsys, "tree", "K_max", "12")
    assert rc == 1 and out["written"] is False and "not reachable" in out["error"]
    assert _files(meta) == before


def test_a_change_that_could_not_be_recorded_says_so(meta, capsys):
    meta.seed("config-changes.yaml", {"changes": "not a list"})
    rc, out = run(capsys, "tree", "K_max", "12")
    assert rc == 1 and out["written"] is True and out["recorded"] is False
    assert "not_a_list" in out["error"]


# --- the endpoint's literal key path ------------------------------------------------

def test_key_path_is_literal_and_checked(meta):
    call = lambda **body: meta._call(meta.my.set_field, body={"file": "x.yaml", "value": 1, **body})
    assert call(key_path=["a", "b.c[0]"])[0] == 200
    assert meta.load("x.yaml") == {"a": {"b.c[0]": 1}}
    for bad in ([], "a.b", ["a", ""], ["a", 3]):
        assert call(key_path=bad)[0] == 400, bad
    assert call(key_path=["a"], dotpath="a")[0] == 400
    assert call(key_path=["a", "b.c[0]", "d"])[0] == 400, "no walking through a scalar"
    assert meta.load("x.yaml") == {"a": {"b.c[0]": 1}}


# --- TAKES_EFFECT: every setting on the list reaches its own reader ------------------

def _other_value(row):
    """A value inside the limits that isn't the current one."""
    if row.get("values"):
        return next(v for v in row["values"] if v != row["current"])
    lo, hi, cur = row["min"], row["max"], row["current"]
    return lo if cur != lo else hi


def _read_by_its_reader(stem, path, meta, monkeypatch):
    if stem == "tree":
        import tree
        monkeypatch.setattr(tree, "META_DIR", meta.meta)
        from mind_api.src.world import tree_write
        leaf = path.split(".")[-1]
        accessor = {"K_max": "_config_k_max", "D_max": "_config_d_max",
                    "decompose_threshold": "_config_threshold"}.get(leaf)
        if accessor:
            daemon = getattr(tree_write, accessor)(type("Ctx", (), {"paths": meta.paths}))
            assert daemon == getattr(tree, accessor)()
            return daemon
        if leaf == "D_retrieval":
            return tree._config_d_retrieval()
        plan = tree.get_maintain_plan({"nodes": {}}, tree._merged_config())
        return plan["limits"][leaf]
    section, _, leaf = path.rpartition(".")
    if section == "recurring":
        return gs.load_recurring_config()[leaf]
    if section == "strategic_scan":
        return _load("strategic_scan_world", "strategic_scan_world.py").load_config()[leaf]
    return cs.config_get.get(f"{stem}.yaml", [path])["values"][path]


@pytest.mark.parametrize("stem,path", [(s, p) for s, ps in cs.TAKES_EFFECT.items() for p in ps])
def test_every_listed_setting_takes_effect(stem, path, meta, capsys, monkeypatch):
    monkeypatch.setattr(_paths, "META_DIR", meta.meta)
    row = cs.find_row(f"{stem}.yaml", path)
    new = _other_value(row)
    assert _read_by_its_reader(stem, path, meta, monkeypatch) == row["current"]
    rc, out = run(capsys, stem, path, str(new))
    assert rc == 0 and out["status"] == "set", out
    assert _read_by_its_reader(stem, path, meta, monkeypatch) == new


# --- the texts that name it ----------------------------------------------------------

def test_evolve_and_the_reference_name_the_command():
    skill = (REPO / ".claude/skills/aspirations-evolve/SKILL.md").read_text(encoding="utf-8")
    step = skill[skill.index("0.5. **Config Parameter Tuning**"):skill.index("0.5b. **Structural")]
    assert "config-set.sh" in step and "meta-set.sh" not in step
    ref = (REPO / "core/config/architecture-reference.md").read_text(encoding="utf-8")
    section = ref[ref.index("## Config Override Conventions"):ref.index("## Skill Forging Conventions")]
    assert "config-set.sh" in section and "<file-stem>.<path in the file>" in section
