"""Every file a framework script keeps in an agent's session folder is on the list, core/config/session-manifest.yaml.

The list decides what the shared-store sync does with a session file (owncloud_sync.py). A file it does not name is not
left alone: with a data extension it is copied like any other, and once two machines' copies differ every later pass
skips it as a conflict. The write gate sees only files that an agent writes with an edit tool, and the orphan check sees
only what already lies in one machine's folder. So a script can bring a new file in with every check green: twenty-eight
names had come in that way, twenty of them data files, among them three that their own scripts call machine-local or
box-local.

This test reads the source instead. It knows the ways the scripts name such a file (`_FORMS` below). A name that is put
together from the name of another file is not seen there, so the code that builds the ones we know of is asked for it. A
new one of that kind is still missed: an empty answer is no proof that nothing is missing.
"""
from __future__ import annotations

import fnmatch
import importlib.util
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
LIST = REPO / "core" / "config" / "session-manifest.yaml"
if str(REPO / "core" / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "core" / "scripts"))

import context_reads  # noqa: E402
import owncloud_sync  # noqa: E402

# Names that stand in the source beside "session/" and are no session file.
NOT_FILES = {
    "foo.txt",               # session-manifest-write-gate.py explains itself with a made-up name
    "pending-body-merges",   # a folder; the files in it are on the list as patterns
}

_DATA = r"(?:yaml|yml|jsonl|json|txt|md|csv|tsv)"
_WORD = r"[A-Za-z0-9_.{}$*-]+"
_FOLDER = r"""(?:["']session["']|agent_state_dir\([^()\n]*\)\)?)"""
_FORMS = (
    # Python: <...> / "session" / "name" and agent_state_dir(a) / "name"
    re.compile(_FOLDER + r"""\s*/\s*f?["'](?P<name>""" + _WORD + r""")["']"""),
    # os.path.join(..., "session", "name")
    re.compile(r"""\bjoin\([^\n]*["']session["']\s*,\s*f?["'](?P<name>""" + _WORD + r""")["']"""),
    # the same with the name in a constant of that file, and character-loop.py's own helper for the folder
    re.compile(r"(?:" + _FOLDER + r"\s*/\s*|_session_file\()(?P<const>[A-Z_][A-Z0-9_]*)\b"),
    # a path written out, in a shell string or in prose: .../session/name.json
    re.compile(r"(?<![\w-])session/(?P<name>" + _WORD + r"\." + _DATA + r")(?!\w|\.\w)"),
    # a path written out in a shell string, without an extension: "$dir/session/name"
    re.compile(r"""/session/(?P<name>[a-z][a-z0-9]*(?:-[a-z0-9]+)+)(?=["'\s)])"""),
)
_VARIABLE = re.compile(r"\$\{[^}]*\}|\$\w+|\{[^}]*\}")


def names_in(text: str) -> dict[str, int]:
    """{session file name: the first line that names it} for one source file."""
    constants = dict(re.findall(r"""^\s*([A-Z_][A-Z0-9_]*)\s*(?::\s*\w+\s*)?=\s*["']([^"'\n]+)["']""", text, re.M))
    # a variable that holds the folder: session = agent_dir / "session"
    folders = set(re.findall(r"^\s*(\w+)\s*(?::\s*\w+\s*)?=\s*[^\n]*?" + _FOLDER + r"\s*(?:#.*)?$", text, re.M))
    forms = list(_FORMS)
    if folders:
        held = r"(?<![\w.])(?:" + "|".join(sorted(folders)) + r")\s*/\s*"
        forms.append(re.compile(held + r"""f?["'](?P<name>""" + _WORD + r""")["']"""))
        forms.append(re.compile(held + r"(?P<const>[A-Z_][A-Z0-9_]*)\b"))
    found: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), 1):
        for form in forms:
            for hit in form.finditer(line):
                parts = hit.groupdict()
                name = parts.get("name") or constants.get(parts.get("const") or "")
                # a part that is filled in at run time becomes "x", so that a pattern on the list can match it
                name = _VARIABLE.sub("x", name or "")
                if re.search(r"[A-Za-z0-9]{2}", re.sub(r"\.\w+$", "", name)) and "*" not in name:
                    found.setdefault(name, number)
    return found


def _listed():
    entries = yaml.safe_load(LIST.read_text(encoding="utf-8"))["files"]
    exact = {e["file"] for e in entries if not e.get("glob")}
    patterns = [e["file"] for e in entries if e.get("glob")]
    return lambda name: name in exact or any(fnmatch.fnmatch(name, p) for p in patterns)


def _sources():
    for folder, endings in (("core/scripts", (".py", ".sh")), ("mind_api/src", (".py",)), ("core/githooks", ("",))):
        for path in sorted((REPO / folder).rglob("*")):
            if path.is_file() and "tests" not in path.parts and "__pycache__" not in path.parts and (
                    endings == ("",) or path.suffix in endings):
                yield path


def test_every_session_file_the_scripts_name_is_on_the_list():
    listed = _listed()
    seen, missing = set(), {}
    for path in _sources():
        for name, number in names_in(path.read_text(encoding="utf-8", errors="replace")).items():
            seen.add(name)
            if not listed(name) and name not in NOT_FILES:
                missing.setdefault(name, f"{path.relative_to(REPO).as_posix()}:{number}")
    # the reading itself works: it meets files that have been on the list for months, written in each of the forms
    assert {"working-memory.yaml", "agent-state", "handoff.yaml", "character-park.json"} <= seen, sorted(seen)
    assert not missing, (
        "not in core/config/session-manifest.yaml, so the sync copies them as it does an unknown file and never settles "
        "a difference: " + "; ".join(f"{n} ({where})" for n, where in sorted(missing.items())))


@pytest.mark.parametrize("line", [
    'path = AGENT_DIR / "session" / "brand-new.json"',
    "path = Path(agent_state_dir(agent)) / 'brand-new.json'",
    'path = os.path.join(root, agent, "session", "brand-new.json")',
    'STORE = "brand-new.json"\npath = agent_state_dir(AGENT_NAME) / STORE',
    'STATE = "brand-new.json"\ntext = _session_file(STATE).read_text()',
    'folder = agent_dir / "session"\npath = folder / "brand-new.json"',
    'sig="$REPO/agents/$MIND_AGENT/session/brand-new.json"',
    '# the trend is in agents/<agent>/session/brand-new.json.',
])
def test_a_new_file_is_seen_in_each_form(line):
    assert "brand-new.json" in names_in(line)
    assert not _listed()("brand-new.json")


def test_a_new_signal_without_an_extension_is_seen():
    assert set(names_in('touch "$AGENT_DIR/session/brand-new-signal"')) == {"brand-new-signal"}
    assert set(names_in('flag = AGENT_DIR / "session" / "brand-new-signal"')) == {"brand-new-signal"}


def test_a_name_filled_in_at_run_time_meets_its_pattern():
    listed = _listed()
    for line in ('carrier = agent_dir / "session" / f"body-heartbeat-{sid}.json"',
                 'mark="$AGENT_DIR/session/aspirations-incremented-session-${n}.txt"',
                 'mark = agent_dir / "session" / f".diary-carrier-{sid}.pushed"'):
        names = names_in(line)
        assert names and all(listed(n) for n in names), (line, names)


def test_names_built_from_the_name_of_another_file_are_on_the_list(tmp_path):
    """No line of the source holds them whole, so the code that builds them says what they are."""
    listed, session = _listed(), tmp_path / "agents" / "bravo" / "session"
    session.mkdir(parents=True)
    # beside the list of what a session has read
    scope = context_reads.Scope(tmp_path, agent_dir=session.parent)
    tracker = context_reads.tracker_path(scope)
    beside = [tracker, context_reads.identity_stamps_path(tracker), context_reads.stamp_path(scope),
              context_reads.pulse_state_path(scope)]
    # a working memory that is set aside, and a second one in the same second
    spec = importlib.util.spec_from_file_location("wm_contamination_check",
                                                  REPO / "core" / "scripts" / "wm-contamination-check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    memory = session / "working-memory.yaml"
    memory.write_text("slots: {}\n", encoding="utf-8")
    for _ in range(2):
        done, aside = check.quarantine(memory, REPO)
        assert done, aside
        beside.append(Path(aside))
    assert {p.parent for p in beside} == {session} and len(set(beside)) == 6, beside
    assert [p.name for p in beside if not listed(p.name)] == []


def test_the_folder_of_one_session_is_another_folder():
    """agents/<agent>/sessions/<id>/ never leaves the machine and has no list."""
    assert names_in('path = agent_session_dir(agent, sid) / "brand-new.json"') == {}
    assert names_in('# agents/<agent>/sessions/<sid>/brand-new.json') == {}


@pytest.fixture
def stays(tmp_path, monkeypatch):
    """stays("name") -> (kept on this machine, settled in favour of this machine when both copies changed), as the sync
    answers it for agents/bravo/session/name with the real list."""
    monkeypatch.setattr(owncloud_sync, "_SESSION_TIERS_LOADED", False)
    monkeypatch.setattr(owncloud_sync, "_SESSION_TIERS", None)
    backend = SimpleNamespace(_roots=[(tmp_path, "agents")])

    def ask(name):
        path = tmp_path / "bravo" / "session" / name
        return (owncloud_sync._is_machine_local(path.name, "agents", full_path=path, root_path=tmp_path),
                owncloud_sync._is_single_writer_session_file(path, backend))
    return ask


@pytest.mark.parametrize("name", [
    "anticipated-failures.jsonl", "cadence-fire-counters.json", "hand-command-audit-offsets.json",  # their writers say so
    "commit-refused.json", "board-triage-budget.json", "blocker-recheck-memo.json", "precheck-stage-wall-ring.jsonl",
    "character-turn.json", "character-recall.json", "character-consolidate.json", ".carrier-push-failed.json",
    "context-reads-stamps.json",
])
def test_what_speaks_of_one_machine_stays_there(stays, name):
    assert stays(name) == (True, False)


@pytest.mark.parametrize("name", [
    "board-triage-handled-spool.jsonl", "prolonged-quiescence-pinged.json", "sid-loss-forensics.jsonl",
    "capture-fast-lane.jsonl", "driver-journal.jsonl", "working-memory-snapshot.yaml",
    "working-memory-quarantined-20261224T111900.yaml",
])
def test_what_is_copied_can_be_settled(stays, name):
    assert stays(name) == (False, True)


def test_a_folder_on_the_list_speaks_for_the_files_in_it(stays):
    assert stays("phase-costs/2026-12-24.json") == (True, False)
    assert stays("tree-write-baselines/0123456789abcdef.json") == (True, False)
    assert stays("tree-write-baselines/deeper/x.json") == (True, False)
    # a file with an entry of its own keeps it, in whatever folder it lies
    assert stays("pending-body-merges/u-1-wm.yaml") == (False, True)
    assert stays("phase-costs/working-memory.yaml") == (False, True)
    # a folder without an entry changes nothing: an unknown data file is still copied, an unknown signal is not
    assert stays("some-folder/x.json") == (False, False)
    assert stays("some-folder/x") == (True, False)
    # a file of the folder's name one level up is no folder
    assert stays("some-folder.json") == (False, False)


def test_every_entry_says_how_it_travels():
    """One entry without a valid sync_tier makes the sync distrust the whole list and keep every session file at home."""
    for entry in yaml.safe_load(LIST.read_text(encoding="utf-8"))["files"]:
        assert entry.get("sync_tier") in ("machine_local", "continuity", "ephemeral"), entry
        assert entry.get("type", "file") in ("file", "dir"), entry
