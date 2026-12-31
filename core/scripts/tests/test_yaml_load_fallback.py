"""test_yaml_load_fallback.py —  regression.

The add-goal gates and both working-memory readers parsed with yaml.safe_load, the
pure-Python scanner: 18.19 s on alpha's 8.6 MB working memory and 8.95 s on the
2.36 MB tree index, against 1.53 s and 1.31 s through libyaml (measured 2026-10-28).
They now read through _yaml_load.safe_load, which parses with libyaml and retries
with the pure scanner whenever libyaml refuses a document.

These tests pin:
  * equivalence: where both scanners accept a document, libyaml builds the objects
    the pure scanner builds, compared type-strictly with key order;
  * the divergences measured on 2026-10-28: a lone-surrogate escape, which the
    default Dumper writes, still reads (through the retry); a tab only libyaml
    accepts keeps libyaml's reading;
  * error parity: a document neither scanner accepts raises what yaml.safe_load did;
  * every changed reader parses with libyaml first, retries only on a refusal, and
    parses once with the pure loader when this PyYAML has no libyaml.

g-115-13259 moved ten more: intake_route.load_config, which parses the 214 KB
core/config/aspirations.yaml on every add-goal (0.564 s pure-Python against 0.038 s),
and nine config readers in aspirations_write on the complete, complete-intent, add,
complete-by and claim paths.

g-115-11949 moved the two readers behind aspiration-trajectory.py's shared-data load:
load_yaml (the 2.7 MB tree index and the 214 KB config) and the front-matter parse of
every tree node, 3,825 documents per call. The tree-index and tree-node parses of one
call took 3.62-5.42 s pure-Python against 0.55-1.03 s through libyaml (alternating
runs, one box, 2026-11-11), and the two scanners built identical objects for all 3,823
front matters and both whole files.

g-306-718 moved the config overlay and the goal picker's two own config loaders:
_config_overlay.merged_config, load_handoff_config and
load_critical_blocker_surface_config. Importing the picker parsed the 236 KB
core/config/aspirations.yaml 17 times, fifteen through the overlay and two direct:
12.5 s of a 14.3 s import with every parse timed (one box, 2026-12-16), 0.42 s a
parse pure-Python against 0.02 s through libyaml, and the two scanners built
identical objects for all 34 files under core/config.

On 2026-12-24 the 36 scripts in BETWEEN_GOALS moved: what a Mind runs between closing
one goal and starting the next. Most parse core/config/aspirations.yaml (244 KB) in a
process of their own, 0.17 s a parse pure-Python against 0.02 s through libyaml. One such
stretch, timed offline, spent 16.9 of its 100.5 s of CPU in the pure scanner.
"""

from __future__ import annotations

import copy
import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
for _p in (REPO_ROOT, CORE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

os.environ.setdefault("MIND_AGENT", "echo")

import _config_overlay  # noqa: E402
import _yaml_load  # noqa: E402
import wm  # noqa: E402
from gates import aspiration_supply, capability, goal_duplication, intake_route  # noqa: E402
from mind_api.src import yaml_cache  # noqa: E402
from mind_api.src.endpoints import aspirations_write, wm_write  # noqa: E402

# aspiration-trajectory.py is hyphenated -> load by path
_spec_trajectory = importlib.util.spec_from_file_location(
    "aspiration_trajectory", CORE_SCRIPTS / "aspiration-trajectory.py")
aspiration_trajectory = importlib.util.module_from_spec(_spec_trajectory)
_spec_trajectory.loader.exec_module(aspiration_trajectory)

LIBYAML = bool(getattr(yaml, "__with_libyaml__", False))
needs_libyaml = pytest.mark.skipif(not LIBYAML, reason="this PyYAML has no libyaml binding")

LONE_SURROGATE_ESCAPE = 'a: "\\ud800"\n'
# The shape of the lone surrogate server.py met persisted (U+DC9D, ).
SURROGATE_VALUE = "before\udc9dafter"
# wm.py write_yaml and wm_write._write_wm dump with these settings.
DUMP_KW = dict(default_flow_style=False, allow_unicode=True, sort_keys=False)


def _diff(a, b, at="$"):
    """None when a and b are identical type-strictly, dict key order included, else
    where they first differ. Stricter than ==, which equates 1, 1.0 and True."""
    if type(a) is not type(b):
        return f"{at}: {type(a).__name__} vs {type(b).__name__}"
    if isinstance(a, dict):
        if [(type(k), k) for k in a] != [(type(k), k) for k in b]:
            return f"{at}: keys {list(a)!r} vs {list(b)!r}"
        pairs = [(a[k], b[k], f"{at}[{k!r}]") for k in a]
    elif isinstance(a, (list, tuple)):
        if len(a) != len(b):
            return f"{at}: {len(a)} items vs {len(b)}"
        pairs = [(x, y, f"{at}[{i}]") for i, (x, y) in enumerate(zip(a, b))]
    elif a == b or (isinstance(a, float) and a != a and b != b):  # NaN matches NaN
        return None
    else:
        return f"{at}: {a!r} vs {b!r}"
    for x, y, where in pairs:
        found = _diff(x, y, where)
        if found:
            return found
    return None


def _spy(monkeypatch):
    """Record the Loader of every yaml.load call. yaml.safe_load calls this module's
    load() too, so a reader reverted to it records SafeLoader here."""
    seen = []
    real = yaml.load

    def load(stream, Loader):
        seen.append(Loader)
        return real(stream, Loader)

    monkeypatch.setattr(yaml, "load", load)
    return seen


# --- the comparator and the spy can see what they certify -------------------------

@pytest.mark.parametrize("a, b", [
    pytest.param(yaml.safe_load("a: 1\nb: 2\n"), yaml.safe_load("b: 2\na: 1\n"), id="key order"),
    pytest.param({"k": 1}, {"k": True}, id="1 vs true"),
    pytest.param({"k": 1}, {"k": 1.0}, id="1 vs 1.0"),
    pytest.param({1: "v"}, {True: "v"}, id="key type"),
])
def test_the_comparator_sees_differences_plain_equality_misses(a, b):
    assert a == b
    assert _diff(a, b) is not None


def test_the_comparator_passes_a_deep_copy_nan_included():
    doc = yaml.safe_load("a: [1, 1.5, .nan, true, null, {b: 2026-10-28}]\n")
    assert _diff(doc, copy.deepcopy(doc)) is None


def test_the_spy_sees_a_reader_still_on_yaml_safe_load(monkeypatch):
    seen = _spy(monkeypatch)
    yaml.safe_load("a: 1\n")
    assert seen == [yaml.SafeLoader]


# --- equivalence where both scanners accept ---------------------------------------

_LONG_QUOTED = {"note": "tab\tthen spaces   " * 30 + "end", "fact": "x" * 300 + "\nline two"}

BOTH_ACCEPT = {
    "yaml 1.1 scalars": "b: [yes, No, on, OFF, true, False]\nn: [~, null, '']\n"
                        "i: [0o17, 0x1F, 1_000, 0b1010, 1:30, +7]\nf: [1.5, .inf, -.Inf, .nan, 6.02e+23]\n",
    "timestamps": "t: 2026-10-28T15:35:20Z\nd: 2026-10-28\nt2: 2026-10-28 15:35:20.5 +02:00\n",
    "double-quoted escapes": 'd: "tab\\there nl\\n hex \\x41 bmp \\u263A astral \\U0001F600 '
                             'nel \\N nbsp \\_ ls \\L ps \\P esc \\e nul \\0 bell \\a bs \\b vt \\v ff \\f"\n',
    "escaped slash": 'd: "a\\/b"\n',
    "escaped space and tab": 'd: "a\\ b\\\tc"\n',
    "single quotes": "s: 'it''s: # here'\n",
    "plain folding": "p: one\n  two\n\n  three\n",
    "block scalars": "k: |+\n  one\n    two\n\ns: |-\n  x\nf: >\n  a\n  b\n\n  c\nind: |2\n    kept\n",
    "anchors and merge": "base: &b {a: 1, b: [x, y]}\ncopy: *b\nm:\n  <<: *b\n  c: 3\n",
    "flow collections": 'f: {k1: v1, "k 2": [1, {n: m}], k3: null}\n',
    "set and omap": "s: !!set {a, b}\no: !!omap [x: 1, y: 2]\n",
    "unicode": "ключ: значение 🚀\n\"q: k\": v\ne: \"😀 ✓\"\n",
    "binary and explicit tags": "b: !!binary aGVsbG8=\ns: !!str 123\ni: !!int \"42\"\n",
    "complex key": "? complex\n: value\n",
    "directive and markers": "%YAML 1.1\n---\na: 1\n...\n",
    "CRLF": "a: 1\r\nb:\r\n  - x\r\n  - 'y z'\r\nc: |\r\n  l1\r\n  l2\r\n",
    "BOM": "\ufeffa: 1\nb: two\n",
    "raw NEL LS PS in double quotes": 'q: "a\x85b\u2028c\u2029d"\n',
    "raw NEL as a line break": "a: 1\x85b: 2\n",
    "tab inside double quotes": 'a: "x\ty"\n',
    "trailing spaces": 'a: "keep   "\nb: plain   \n',
    "long plain line": "a: " + "w" * 1500 + "\n",
    "folded long double-quoted strings": yaml.dump(_LONG_QUOTED, **DUMP_KW),
    "empty document": "",
    "only a comment": "# nothing\n",
    "duplicate keys": "a: 1\na: 2\n",
    "deep nesting": "a: " + "[" * 200 + "]" * 200 + "\n",
}


@needs_libyaml
@pytest.mark.parametrize("name", sorted(BOTH_ACCEPT))
def test_libyaml_builds_the_objects_the_pure_scanner_builds(name):
    text = BOTH_ACCEPT[name]
    pure = yaml.load(text, Loader=yaml.SafeLoader)
    assert _diff(yaml.load(text, Loader=yaml.CSafeLoader), pure) is None
    assert _diff(_yaml_load.safe_load(text), pure) is None


# --- where the scanners disagree --------------------------------------------------

# Each document also holds a half pair libyaml refuses, so the second try reads all of it.
HALF_PAIRS = {
    "keys and values": '"k \\uD83D": "v \\ude42"\n',
    "two halves side by side": 'a: "\\ud83d\\ude42"\n',
    "after escaped backslashes": 'a: "\\\\ud83d \\\\\\ud83d \\\\\\\\ud83d"\n',
    "letters where a backslash is no escape": "a: \\ud83d x\nb: '\\ud83d \\\\uD83D'\nc: |\n  \\uDe42\nd: >-\n  \\\\\\ud83d\n\\ud83d: e\n",
    "comments": "# \\ud83d\na: 1 # \\ud83d\n",
    "folded": 'a: "one \\ud83d\n  two \\\n  \\ud83d"\n',
    "anchors, merges and tags": 'b: &x {"\\ud83d": 1}\nc: {<<: *x, d: !!str "\\ud83d"}\ne: &y "\\ud83d"\nf: *y\n',
    "other scalars": "t: 2026-10-28T15:35:20Z\nn: [1, 1.5, yes, ~]\n",
    "an unpaired u": 'a: "\\u00e9 \\ud7ff \\ue000"\n',
    "a stand-in in the text": "a: \U0010d83d\nb: '\\U0010D83D'\nc: \"\\U0010D83D\"\n",
    "a key too long with the stand-in": '"' + "k" * 1012 + '\\ud83d": 1\n',
}


@pytest.mark.parametrize("kind", [str, bytes], ids=["text", "bytes"])
@pytest.mark.parametrize("name", sorted(HALF_PAIRS))
def test_a_document_with_half_pairs_reads_as_the_pure_scanner_reads_it(name, kind):
    text = 'half: "\\uD800"\n' + HALF_PAIRS[name]
    pure = yaml.load(text, Loader=yaml.SafeLoader)
    assert _diff(_yaml_load.safe_load(text if kind is str else text.encode("utf-8")), pure) is None


@pytest.mark.parametrize("rest", ['b: "open\n', "b: !unknown x\n", "b: 2026-02-30\n", "b: x\ud800y\n", 'b: !!int "\\ud83d"\n'])
def test_a_broken_document_with_a_half_pair_raises_what_safe_load_raised(rest):
    text = 'half: "\\uD800"\n' + rest
    with pytest.raises((yaml.YAMLError, ValueError)) as old:
        yaml.safe_load(text)
    with pytest.raises((yaml.YAMLError, ValueError)) as new:
        _yaml_load.safe_load(text)
    assert (type(new.value), str(new.value)) == (type(old.value), str(old.value))


def test_a_lone_surrogate_escape_reads_through_the_retry():
    if LIBYAML:
        with pytest.raises(yaml.YAMLError):
            yaml.load(LONE_SURROGATE_ESCAPE, Loader=yaml.CSafeLoader)
    assert _diff(_yaml_load.safe_load(LONE_SURROGATE_ESCAPE), {"a": "\ud800"}) is None


def test_a_lone_surrogate_the_default_dumper_wrote_reads_back():
    data = {"slots": {"spark_capture": [{"fact": SURROGATE_VALUE, "n": 3}]}}
    text = yaml.dump(data, **DUMP_KW)
    assert "\\uDC9D" in text
    if LIBYAML:
        with pytest.raises(yaml.YAMLError):
            yaml.load(text, Loader=yaml.CSafeLoader)
    assert _diff(_yaml_load.safe_load(text), data) is None


def test_a_file_object_is_read_once_so_the_retry_parses_the_same_text(tmp_path):
    path = tmp_path / "doc.yaml"
    path.write_text(LONE_SURROGATE_ESCAPE, encoding="utf-8")
    with open(path, encoding="utf-8") as f:
        assert _yaml_load.safe_load(f) == {"a": "\ud800"}


@pytest.mark.parametrize("text, libyaml_reads", [
    pytest.param("a:\tvalue\n", {"a": "value"}, id="tab after colon"),
    pytest.param("a: x\ty\n", {"a": "x\ty"}, id="tab inside a plain scalar"),
])
def test_a_tab_only_libyaml_accepts_keeps_libyamls_reading(text, libyaml_reads):
    with pytest.raises(yaml.YAMLError):
        yaml.load(text, Loader=yaml.SafeLoader)
    if LIBYAML:
        assert _diff(_yaml_load.safe_load(text), libyaml_reads) is None
    else:
        with pytest.raises(yaml.YAMLError):
            _yaml_load.safe_load(text)


BOTH_REJECT = {
    "tab indentation": "a:\n\t- x\n",
    "simple key over 1024 characters": "k" * 1100 + ": v\n",
    "control character in double quotes": 'a: "x\x07y"\n',
    "raw C1 control": "a: x\x9by\n",
    "raw NUL": "a: x\x00y\n",
    "unterminated quote": 'a: "open\n',
    "bad indentation": "a:\n  - x\n - y\n",
    "unclosed flow sequence": "a: [1, 2\n",
    "raw lone-surrogate character": "a: x\ud800y\n",
}


@pytest.mark.parametrize("name", sorted(BOTH_REJECT))
def test_a_document_neither_scanner_accepts_raises_what_safe_load_raised(name):
    text = BOTH_REJECT[name]
    with pytest.raises(yaml.YAMLError) as old:
        yaml.safe_load(text)
    with pytest.raises(yaml.YAMLError) as new:
        _yaml_load.safe_load(text)
    assert type(new.value) is type(old.value)


# rb-12837: for these the shared SafeConstructor raises a plain ValueError, outside
# the YAMLError tree. Both scanners build through it, so the helper passes the error
# through without a retry, as yaml.safe_load raised it.
CONSTRUCTOR_REJECT = {
    "impossible date": "d: 2026-02-30\n",
    "non-numeric int tag": 'i: !!int "abc"\n',
    "non-numeric float tag": 'f: !!float "x"\n',
}


@pytest.mark.parametrize("name", sorted(CONSTRUCTOR_REJECT))
def test_a_constructor_error_raises_what_safe_load_raised(name):
    text = CONSTRUCTOR_REJECT[name]
    with pytest.raises(ValueError) as old:
        yaml.safe_load(text)
    with pytest.raises(ValueError) as new:
        _yaml_load.safe_load(text)
    assert (type(new.value), str(new.value)) == (type(old.value), str(old.value))


@needs_libyaml
def test_libyaml_refuses_a_raw_lone_surrogate_outside_the_yaml_error_tree():
    """Why _yaml_load also catches UnicodeEncodeError: without it the parity case
    above escapes every `except yaml.YAMLError` that used to catch it."""
    with pytest.raises(UnicodeEncodeError):
        yaml.load(BOTH_REJECT["raw lone-surrogate character"], Loader=yaml.CSafeLoader)


@pytest.mark.parametrize("loader", [None, yaml.SafeLoader], ids=["as-installed", "without-libyaml"])
@pytest.mark.parametrize("text", ["a: 1\nb: [1, 2\nc: }\n", "a: \x07\n"], ids=["syntax", "character"])
def test_an_error_names_the_broken_file_as_safe_load_did(text, loader, tmp_path):
    path = tmp_path / "broken.yaml"
    path.write_text(text, encoding="utf-8")
    for load in (yaml.safe_load, lambda f: _yaml_load.safe_load(f, loader)):
        with path.open(encoding="utf-8") as f, pytest.raises(yaml.YAMLError) as caught:
            load(f)
        assert f'in "{path}"' in str(caught.value)
        assert "<unicode string>" not in str(caught.value)


def test_undecodable_bytes_raise_the_decode_error_safe_load_raised(tmp_path):
    path = tmp_path / "torn.yaml"
    path.write_bytes(b"a: x\xffy\n")
    with open(path, encoding="utf-8") as f, pytest.raises(UnicodeDecodeError):
        yaml.safe_load(f)
    with open(path, encoding="utf-8") as f, pytest.raises(UnicodeDecodeError):
        _yaml_load.safe_load(f)


# --- the helper's loader choice ---------------------------------------------------

@needs_libyaml
def test_the_helper_parses_once_with_libyaml_and_retries_only_on_refusal(monkeypatch):
    seen = _spy(monkeypatch)
    assert _yaml_load.safe_load("a: 1\n") == {"a": 1}
    assert seen == [yaml.CSafeLoader]
    seen.clear()
    assert _yaml_load.safe_load(LONE_SURROGATE_ESCAPE) == {"a": "\ud800"}
    assert seen == [yaml.CSafeLoader, _yaml_load._HalfPairLoader]  # libyaml both times
    seen.clear()
    assert _yaml_load.safe_load('a: "\\ud800"\nb: \U0010d800\n') == {"a": "\ud800", "b": "\U0010d800"}
    assert seen == [yaml.CSafeLoader, yaml.SafeLoader]


def test_without_libyaml_the_helper_parses_once_with_the_pure_loader(monkeypatch):
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    seen = _spy(monkeypatch)
    assert _yaml_load.safe_load(LONE_SURROGATE_ESCAPE) == {"a": "\ud800"}
    with pytest.raises(yaml.YAMLError):
        _yaml_load.safe_load("a: [1, 2\n")
    assert seen == [yaml.SafeLoader, yaml.SafeLoader]


# --- every changed reader ---------------------------------------------------------

def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.dump(data, **DUMP_KW), encoding="utf-8")


def _world(root, value):
    """One world holding every file the changed readers open, each carrying value."""
    _write(root / "team-state.yaml", {
        "recent_completions": [{"goal_id": "g-1-1", "completed_by": "alpha", "key_finding": value}],
        "agent_status": {"alpha": {"in_flight": {"goal_id": "g-2-2", "title": value}}},
    })
    _write(root / "knowledge" / "tree" / "_tree.yaml", {"nodes": {
        "root": {"depth": 0, "summary": "root"},
        "widget-node": {"depth": 2, "summary": value, "saturated_topics": [value]},
    }})
    _write(root / "forged-skills.yaml", {"skills": {"widget-skill": {"triggers": [value]}}})
    _write(root / "conventions" / "capability-gate-noise-phrases.yaml", {"phrases": [value]})
    _write(root / "working-memory.yaml", {"slots": {"note": value}})
    # The world root doubles as the project root for the config readers. No
    # runner_heartbeat.stale_minutes: the two holder probes stop right after parsing.
    _write(root / "core" / "config" / "aspirations.yaml", {
        "candidate_tier": {"enabled": True, "candidate_origins": [value], "exempt_origins": ["unblock"]},
        "recurring": {"rehome_container": value, "streak_mult": 3.5, "realloc_overdue_ratio": 1.5},
        "multi_agent": {"reallocation_hours": 7, "claim_timeout_hours": 5.5},
        "idle_supply": {"note": value},
        "intent_satisfaction": {"note": value},
    })
    return root


_GOAL = {"title": "Investigate: widget behaviour"}


def _recent_completions(w, v, mp):
    r = goal_duplication._check_recent_completions(_GOAL, set(), {"widget"}, "beta", "world", w)
    return "read error" not in r["reason"]


def _partner_in_flight(w, v, mp):
    r = goal_duplication._check_partner_in_flight(_GOAL, set(), {"widget"}, "beta", "world", w)
    return "read error" not in r["reason"]


def _self_completed_ids(w, v, mp):
    return goal_duplication._self_completed_ids(w, "alpha") == {"g-1-1"}


def _saturated_nodes(w, v, mp):
    return [(k, t) for k, _f, t in goal_duplication._load_saturated_nodes(w)] == [("widget-node", [v])]


def _forged_skills(w, v, mp):
    return [s["triggers"] for s in capability._load_forged_skills(w)] == [[v]]


def _noise_phrases(w, v, mp):
    return capability._load_noise_phrases(w) == [v]


def _tree_keys(w, v, mp):
    return aspiration_supply.load_tree_keys(w) == {"root", "widget-node"}


def _wm_read_yaml(w, v, mp):
    return wm.read_yaml(w / "working-memory.yaml") == {"slots": {"note": v}}


def _wm_debt(w, v, mp):
    fn = wm._validate_knowledge_debt_entry
    mp.setitem(fn.__globals__, "WORLD_DIR", w)
    fn({"node_key": "widget-node", "priority": "MEDIUM"})  # sys.exit(1) if unresolved
    return True


def _wm_write_read_yaml(w, v, mp):
    return wm_write._read_yaml(w / "working-memory.yaml") == {"slots": {"note": v}}


def _yaml_cache_load(w, v, mp):
    """The service's read cache: each read of the working memory, the tree index and the team's state."""
    return yaml_cache.YamlCache._load(w / "working-memory.yaml") == {"slots": {"note": v}}


def _wm_write_debt(w, v, mp):
    ctx = SimpleNamespace(paths=SimpleNamespace(world=w))
    wm_write._validate_knowledge_debt_entry(ctx, {"node_key": "widget-node", "priority": "MEDIUM"})
    return True


def _intake_route_config(w, v, mp):
    cfg = intake_route.load_config(w)
    return cfg["enabled"] is True and cfg["candidate_origins"] == {v}


def _rehome_container(w, v, mp):
    return aspirations_write._load_rehome_container(w) == v


def _idle_supply_config(w, v, mp):
    return aspirations_write._load_idle_supply_config(w)["note"] == v


def _intent_satisfaction_config(w, v, mp):
    return aspirations_write._load_intent_satisfaction_config(w) == {"note": v}


def _streak_mult_config(w, v, mp):
    return aspirations_write._load_streak_mult_config(w) == 3.5


def _realloc_config(w, v, mp):
    return aspirations_write._realloc_config(w) == (7, 1.5)


def _realloc_agent_status(w, v, mp):
    ctx = SimpleNamespace(paths=SimpleNamespace(world=w))
    return aspirations_write._realloc_agent_status(ctx)["alpha"]["in_flight"]["title"] == v


def _claim_timeout_hours(w, v, mp):
    return aspirations_write._load_claim_timeout_hours(w) == 5.5


def _quiet_holder_probe(probe, w, mp):
    """Without stale_minutes the probe returns False straight after parsing, silently;
    a parse that raised would take its except branch, which warns on stderr."""
    err = io.StringIO()
    mp.setattr(sys, "stderr", err)
    ctx = SimpleNamespace(headers={"x-mind-agent": "alpha"},
                          paths=SimpleNamespace(project_root=w, agent=w / "agents" / "alpha",
                                                agents_root=w / "agents", world=w))
    return probe(ctx, "alpha", "sid-1", "g-1-1") is False and err.getvalue() == ""


def _holder_session_is_live_runner(w, v, mp):
    return _quiet_holder_probe(aspirations_write._holder_session_is_live_runner, w, mp)


def _cross_agent_holder_is_live(w, v, mp):
    return _quiet_holder_probe(aspirations_write._cross_agent_holder_is_live, w, mp)


def _trajectory_load_yaml(w, v, mp):
    tree = aspiration_trajectory.load_yaml(w / "knowledge" / "tree" / "_tree.yaml")
    return tree["nodes"]["widget-node"]["summary"] == v


def _trajectory_tree_attribution(w, v, mp):
    """One tree node whose front matter carries value: the walk parses it once."""
    node = w / "knowledge" / "tree" / "widget-node.md"
    node.write_text("---\n" + yaml.dump({"source_goal": "g-1-1", "note": v}, **DUMP_KW) + "---\nbody\n",
                    encoding="utf-8")
    return aspiration_trajectory.build_tree_attribution_map(w / "knowledge" / "tree") == {"g-1-1": 1}


def _config_overlay_merged(w, v, mp):
    """This world has no overrides file, so merged_config parses the config alone."""
    mp.setattr(_config_overlay, "CONFIG_DIR", w / "core" / "config")
    mp.setattr(_config_overlay, "META_DIR", w / "meta")
    return _config_overlay.merged_config("aspirations.yaml")["idle_supply"] == {"note": v}


READERS = {
    "_config_overlay.merged_config": _config_overlay_merged,
    "goal_duplication._check_recent_completions": _recent_completions,
    "goal_duplication._check_partner_in_flight": _partner_in_flight,
    "goal_duplication._self_completed_ids": _self_completed_ids,
    "goal_duplication._load_saturated_nodes": _saturated_nodes,
    "capability._load_forged_skills": _forged_skills,
    "capability._load_noise_phrases": _noise_phrases,
    "aspiration_supply.load_tree_keys": _tree_keys,
    "aspiration_trajectory.load_yaml": _trajectory_load_yaml,
    "aspiration_trajectory.build_tree_attribution_map": _trajectory_tree_attribution,
    "wm.read_yaml": _wm_read_yaml,
    "wm._validate_knowledge_debt_entry": _wm_debt,
    "wm_write._read_yaml": _wm_write_read_yaml,
    "wm_write._validate_knowledge_debt_entry": _wm_write_debt,
    "yaml_cache.YamlCache._load": _yaml_cache_load,
    "intake_route.load_config": _intake_route_config,
    "aspirations_write._load_rehome_container": _rehome_container,
    "aspirations_write._load_idle_supply_config": _idle_supply_config,
    "aspirations_write._load_intent_satisfaction_config": _intent_satisfaction_config,
    "aspirations_write._load_streak_mult_config": _streak_mult_config,
    "aspirations_write._realloc_config": _realloc_config,
    "aspirations_write._realloc_agent_status": _realloc_agent_status,
    "aspirations_write._load_claim_timeout_hours": _claim_timeout_hours,
    "aspirations_write._holder_session_is_live_runner": _holder_session_is_live_runner,
    "aspirations_write._cross_agent_holder_is_live": _cross_agent_holder_is_live,
}


@needs_libyaml
@pytest.mark.parametrize("value, expected", [
    pytest.param("plain value", ["CSafeLoader"], id="clean"),
    pytest.param(SURROGATE_VALUE, ["CSafeLoader", "_HalfPairLoader"], id="lone-surrogate"),
])
@pytest.mark.parametrize("reader", sorted(READERS))
def test_each_reader_parses_with_libyaml_and_retries_only_on_refusal(
        reader, value, expected, tmp_path, monkeypatch):
    world = _world(tmp_path, value)
    seen = _spy(monkeypatch)
    assert READERS[reader](world, value, monkeypatch)
    assert [loader.__name__ for loader in seen] == expected


@pytest.mark.parametrize("reader", sorted(READERS))
def test_without_libyaml_each_reader_parses_once_with_the_pure_loader(reader, tmp_path, monkeypatch):
    world = _world(tmp_path, SURROGATE_VALUE)
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    # wm and wm_write bind their loader at import; without libyaml it resolves to
    # SafeLoader (test_the_working_memory_twins_bind_their_loader_at_import).
    for fn in (wm.read_yaml, wm_write._read_yaml):
        monkeypatch.setitem(fn.__globals__, "_SAFE_LOADER", yaml.SafeLoader)
    seen = _spy(monkeypatch)
    assert READERS[reader](world, SURROGATE_VALUE, monkeypatch)
    assert seen == [yaml.SafeLoader]


def test_the_read_cache_says_a_file_is_broken_and_answers_none_for_a_missing_one(tmp_path):
    broken = tmp_path / "broken.yaml"
    broken.write_text("slots: [1\n}\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        yaml_cache.YamlCache._load(broken)
    assert yaml_cache.YamlCache._load(tmp_path / "missing.yaml") is None


def test_the_working_memory_twins_read_through_one_loader():
    """guard-2323: the daemon's mirror of wm.py read_yaml must not drift again."""
    assert wm_write._SAFE_LOADER is wm._SAFE_LOADER
    assert wm_write._yaml_safe_load is wm._yaml_safe_load is _yaml_load.safe_load


@pytest.mark.parametrize("drop_libyaml", [True, False], ids=["without-libyaml", "as-installed"])
def test_the_working_memory_twins_bind_their_loader_at_import(drop_libyaml):
    code = "\n".join([
        "import sys, yaml",
        f"if {drop_libyaml!r}: del yaml.CSafeLoader",
        f"sys.path[:0] = [{str(CORE_SCRIPTS)!r}, {str(REPO_ROOT)!r}]",
        "import wm",
        "from mind_api.src.endpoints import wm_write",
        "print(wm._SAFE_LOADER.__name__, wm_write._SAFE_LOADER.__name__)",
    ])
    out = subprocess.run([sys.executable, "-c", code], cwd=str(REPO_ROOT),
                         capture_output=True, text=True, timeout=120,
                         env={**os.environ, "MIND_AGENT": os.environ.get("MIND_AGENT") or "echo"})
    assert out.returncode == 0, out.stderr[-2000:]
    expected = "SafeLoader" if drop_libyaml or not LIBYAML else "CSafeLoader"
    assert out.stdout.split()[-2:] == [expected, expected]


@needs_libyaml
def test_the_config_overlay_parses_its_overrides_file_through_libyaml_too(tmp_path, monkeypatch):
    world = _world(tmp_path, "plain value")
    _write(world / "meta" / "config-overrides.yaml",
           {"overrides": {"aspirations.recurring.streak_mult": {"value": 9.5}}})
    monkeypatch.setattr(_config_overlay, "CONFIG_DIR", world / "core" / "config")
    monkeypatch.setattr(_config_overlay, "META_DIR", world / "meta")
    seen = _spy(monkeypatch)
    merged = _config_overlay.merged_config("aspirations.yaml")
    assert [loader.__name__ for loader in seen] == ["CSafeLoader", "CSafeLoader"]
    assert merged["recurring"]["streak_mult"] == 9.5


@needs_libyaml
def test_the_goal_picker_parses_its_config_through_libyaml_at_import(monkeypatch):
    """Every parse of core/config/aspirations.yaml during a fresh import of the goal
    picker, whichever loader makes it. One added on yaml.safe_load shows here: 17 of
    them were 12.5 s of the picker's 14.3 s start (the module docstring has the read)."""
    config_text = (CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8")
    loaders = []
    real = yaml.load

    def load(stream, Loader):
        if hasattr(stream, "read"):
            stream = stream.read()
        text = stream.decode("utf-8", "replace") if isinstance(stream, bytes) else stream
        if text.replace("\r\n", "\n") == config_text:
            loaders.append(Loader.__name__)
        return real(stream, Loader)

    monkeypatch.setattr(yaml, "load", load)
    spec = importlib.util.spec_from_file_location(
        "goal_selector_fresh_import", CORE_SCRIPTS / "goal-selector.py")
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert loaders and set(loaders) == {"CSafeLoader"}, loaders


BETWEEN_GOALS = """
    _escalation_target.py _skill_md.py agent-watchdog.py board_ask_aging.py
    cadence-stale-canary.py completed-not-closed-slate.py completed-not-closed-triage.py
    completed-not-committed-sweep.py compounding-events.py consolidation-health.py
    curriculum-cadence-check.py defer-recheck.py dependency-timeout-check.py
    evolution-cadence-check.py felt-sense-cadence-check.py fresh-eyes-cadence-check.py
    handoff-aging-check.py health-ledger-append.py health-regression-check.py
    history_vacuum_archive.py housekeeping-tick.py inbox-alert-age-check.py l1-skew-check.py
    loop-state-bump-counters.py merge_wedge_aging.py precheck-eval.py
    precheck-medium-battery.py reducer_self_fence.py scar-tissue-check.py
    signal-liveness-canary.py stale-sentinel-canary.py strategic-scan-cadence-check.py
    tree-encoding-drift-gate.py tree-maintain-cadence.py unit_claim.py
    user-blocker-escalation-check.py
""".split()


@pytest.mark.parametrize("name", BETWEEN_GOALS)
def test_the_scripts_between_two_goals_read_through_the_loader(name):
    text = (CORE_SCRIPTS / name).read_text(encoding="utf-8")
    assert "from _yaml_load import safe_load" in text
    assert "yaml.safe_load(" not in text
