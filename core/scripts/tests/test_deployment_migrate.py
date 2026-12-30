"""The deployment migration: a release brings a deployment's own files up to what it asks of them ().

An install keeps a few files whole because each holds content only that deployment owns
(.claude/settings.json, the Gate D corpus's home, the root .gitattributes). deployment_migrate.py makes
the change a release needs in them once, instead of a hand edit at every install. These tests pin:

* the hook layout a per-slot settings file takes, what it must never lose, and that a deployment's own
  hooks stay where they were;
* the hooks the release asks of the non-tool events (added when missing, a lower timeout raised, a higher
  one kept) and that the list in settings-hooks-required.json is the release's own settings.json, read both ways;
* that the release's own settings.json is a fixpoint of the migration, so the file a release ships and the
  file the migration produces cannot drift apart (a slot timeout left stale was how this was found);
* the file rewrite (indent and line ends kept, refused when the structural anchor says no, nothing written
  in check mode);
* the Gate D corpus move (copied by sha256, removed only when git holds the bytes, the variable dropped only
  when it named that file), the attribute routes, and the command line.

Design: core/config/conventions/hook-dispatcher.md
"""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import deployment_migrate as dm  # noqa: E402
import framework_pull as fp  # noqa: E402
import git_attributes_block as gab  # noqa: E402
import hook_registry as hr  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

needs_git = pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
                               reason="git not available")
needs_python = pytest.mark.skipif(not (shutil.which("python3") or shutil.which("py")),
                                  reason="no python launcher the wrapper can use")

# A parent git hook (a suite run from pre-commit, say) exports GIT_DIR and friends, which would point
# every git call below at the wrong repository.
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


REGISTRY = load(REPO / dm.REGISTRY)
REQUIRED = load(REPO / dm.REQUIRED)
RELEASE = load(REPO / dm.SETTINGS)  # the settings.json this release ships
NAME = dm._default_corpus_name(REPO)
CORPUS = b'{"id": 1}\n{"id": 2}\n'
OWN_BASH = "bash $CLAUDE_PROJECT_DIR/core/scripts/deployment-own-bash-hook.sh"
OWN_TOOL = "bash $CLAUDE_PROJECT_DIR/core/scripts/deployment-own-tool-hook.sh"
OWN_STOP = "bash $CLAUDE_PROJECT_DIR/core/scripts/deployment-own-stop-hook.sh"


def per_slot(settings=None):
    """The settings as a deployment installed before the dispatcher has them: every hook its own slot."""
    return hr.effective_settings(copy.deepcopy(RELEASE if settings is None else settings), REGISTRY)


def migrated(settings):
    return dm.migrate_settings(copy.deepcopy(settings), REGISTRY, REQUIRED)


def hooks_of(settings, events=None):
    """Every hook as (event, matcher, command, timeout, statusMessage), read through the registry, sorted."""
    effective = hr.effective_settings(copy.deepcopy(settings), REGISTRY)
    rows = [(event, block.get("matcher"), hook.get("command"), hook.get("timeout"), hook.get("statusMessage"))
            for event, blocks in (effective.get("hooks") or {}).items() if events is None or event in events
            for block in blocks for hook in block.get("hooks") or []]
    return sorted(rows, key=repr)


def required_rows():
    return sorted(((event, item.get("matcher"), item["command"], item["timeout"], item.get("statusMessage"))
                   for event, items in REQUIRED["events"].items() for item in items), key=repr)


# --------------------------------------------------------------------------- the hook layout


def test_per_slot_settings_take_the_dispatcher_layout():
    legacy = per_slot()
    assert hr.DISPATCHER_SCRIPT not in json.dumps(legacy), "the fixture must be the layout from before the dispatcher"
    new, notes = migrated(legacy)
    assert notes
    for event in hr.TOOL_EVENTS:
        slots = [(block, hook) for block in new["hooks"][event] for hook in block["hooks"]
                 if hr.DISPATCHER_SCRIPT in hook["command"]]
        assert len(slots) == 1, event
        block, hook = slots[0]
        assert new["hooks"][event][0] is block and block["matcher"] == "*", event
        assert hook["timeout"] == hr.worst_case_seconds(REGISTRY, event) + 10, event
        owned = {h["command"] for b in REGISTRY["hooks"][event] for h in b["hooks"]}
        assert [h["command"] for b in new["hooks"][event] for h in b["hooks"] if h["command"] in owned] == [], event


def test_the_migrated_file_passes_the_structural_anchor_and_runs_every_hook_it_ran():
    legacy = per_slot()
    new, _ = migrated(legacy)
    ok, reason = hr.validate_settings(new)
    assert ok, reason
    assert hooks_of(new) == hooks_of(legacy)


def test_the_release_settings_are_a_fixpoint_of_their_own_migration():
    new, notes = migrated(RELEASE)
    assert notes == [], ("the settings.json this release ships is not what its own migration produces; "
                         "run: py -3 core/scripts/deployment_migrate.py --apply")
    assert new == RELEASE


def test_the_per_slot_form_of_the_release_settings_migrates_back_to_the_release_settings():
    new, _ = migrated(per_slot())
    assert new == RELEASE


def test_a_second_run_changes_nothing():
    first, _ = migrated(per_slot())
    again, notes = migrated(first)
    assert notes == [] and again == first


def without_quotes(settings):
    """The settings as every release until 2026-12-26 wrote them: no quotes around the project folder."""
    return json.loads(json.dumps(settings).replace('\\"$CLAUDE_PROJECT_DIR\\"', "$CLAUDE_PROJECT_DIR"))


def test_an_installed_file_without_quotes_gets_them_and_no_hook_is_doubled():
    old = without_quotes(RELEASE)
    assert old != RELEASE and '\\"$CLAUDE' not in json.dumps(old)
    old["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": OWN_STOP, "timeout": 11}]})
    new, notes = migrated(old)
    assert OWN_STOP in [h["command"] for b in new["hooks"]["Stop"] for h in b["hooks"]], "a deployment's own hook keeps its spelling"
    new["hooks"]["Stop"].pop()
    assert new == RELEASE
    assert len(notes) == len(RELEASE["hooks"]) and all("quotes around the project folder" in n for n in notes), notes


def test_a_file_from_before_the_dispatcher_without_quotes_ends_at_the_release_settings():
    new, _ = migrated(without_quotes(per_slot()))
    assert new == RELEASE


def test_a_registry_hook_written_with_quotes_is_still_the_registrys():
    """Who copies a registry hook into the file with the quotes that a settings.json needs must not get it run twice."""
    legacy = per_slot()
    quoted = PARKED.replace("$CLAUDE_PROJECT_DIR", '"$CLAUDE_PROJECT_DIR"')
    legacy["hooks"]["PreToolUse"].append({"matcher": "Bash", "hooks": [{"type": "command", "command": quoted, "timeout": 7}]})
    new, _ = migrated(legacy)
    assert new == RELEASE


def test_a_deployments_own_hooks_stay_where_they_were():
    legacy = per_slot()
    bash_block = next(b for b in legacy["hooks"]["PreToolUse"] if b.get("matcher") == "Bash")
    bash_block["hooks"].append({"type": "command", "command": OWN_BASH, "timeout": 7})
    legacy["hooks"]["PreToolUse"].append({"matcher": "DeploymentOnlyTool",
                                          "hooks": [{"type": "command", "command": OWN_TOOL, "timeout": 9}]})
    legacy["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": OWN_STOP, "timeout": 11}]})
    new, notes = migrated(legacy)
    pre = new["hooks"]["PreToolUse"]
    assert pre[0]["matcher"] == "*" and hr.DISPATCHER_SCRIPT in pre[0]["hooks"][0]["command"]
    assert [h["command"] for b in pre if b.get("matcher") == "Bash" for h in b["hooks"]] == [OWN_BASH]
    assert [h["command"] for b in pre if b.get("matcher") == "DeploymentOnlyTool" for h in b["hooks"]] == [OWN_TOOL]
    assert OWN_STOP in [h["command"] for b in new["hooks"]["Stop"] for h in b["hooks"]]
    assert hooks_of(new) == hooks_of(legacy)
    assert any("of the deployment's own stay" in n and not n.endswith(", 0 of the deployment's own stay") for n in notes)


PARKED = "bash $CLAUDE_PROJECT_DIR/core/scripts/parked-body-gate.sh"  # the registry runs it on named tools only
PRESENCE = "bash $CLAUDE_PROJECT_DIR/core/scripts/presence-tick.sh"  # the registry runs it, before a call, by a pattern
PROBES = ("Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Agent", "WebFetch", "mcp__own__tool")


def tools_running(settings, command, event="PreToolUse", aliases=False):
    """{tool: how many separate slots start `command` for it}: the registry's through the dispatcher, plus the file's own."""
    own = {"hooks": {event: [b for b in settings["hooks"][event] if hr.DISPATCHER_SCRIPT not in json.dumps(b)]}}
    dispatching = own["hooks"][event] != settings["hooks"][event]
    sources = [own] + ([REGISTRY] if dispatching else [])
    counts = {t: sum(command == c["command"] for s in sources for c in hr.select_children(s, event, t, aliases)) for t in PROBES}
    return {t: n for t, n in counts.items() if n}


@pytest.mark.parametrize("matcher, kept", [
    ("NotebookEdit", ["NotebookEdit"]),
    ("Edit|NotebookEdit", ["NotebookEdit"]),
    ("^Notebook", ["NotebookEdit"]),
    ("Edit$", ["NotebookEdit"]),
    ("*", ["NotebookEdit", "Read", "Agent", "WebFetch", "mcp__own__tool"]),
    ("Bash|Write", []),
])
def test_a_release_hook_the_deployment_runs_on_more_tools_keeps_running_there(matcher, kept):
    legacy = per_slot()
    legacy["hooks"]["PreToolUse"].append({"matcher": matcher, "hooks": [{"type": "command", "command": PARKED, "timeout": 7}]})
    before = tools_running(legacy, PARKED)
    new, _ = migrated(legacy)
    after = tools_running(new, PARKED)
    assert set(after) == set(before) == {"Bash", "Write", "Edit", "MultiEdit", *kept}
    for aliases in (False, True):
        assert set(tools_running(new, PARKED, aliases=aliases).values()) == {1}, "no tool may run it twice"
    assert hr.validate_settings(new)[0]
    again, notes = migrated(new)
    assert notes == [] and again == new


def test_a_release_hook_the_registry_runs_by_a_pattern_takes_the_releases_tools():
    # The release moved presence-tick from every tool to a pattern that leaves tools out on purpose, so the
    # `*` an older per-slot file carries is the old release's, not the deployment's own choice.
    legacy = per_slot()
    for block in legacy["hooks"]["PreToolUse"]:
        block["hooks"] = [h for h in block["hooks"] if h["command"] != PRESENCE]
    legacy["hooks"]["PreToolUse"].append({"matcher": "*", "hooks": [{"type": "command", "command": PRESENCE, "timeout": 5}]})
    new, _ = migrated(legacy)
    assert tools_running(new, PRESENCE) == {t: 1 for t in ("Agent", "WebFetch", "mcp__own__tool")}


def test_a_migration_that_would_stop_running_a_hook_on_one_tool_is_refused(monkeypatch):
    monkeypatch.setattr(dm, "_uncovered", lambda matcher, registry, event, command: None)
    legacy = per_slot()
    legacy["hooks"]["PreToolUse"].append({"matcher": "NotebookEdit", "hooks": [{"type": "command", "command": PARKED, "timeout": 7}]})
    with pytest.raises(ValueError, match="stop running.*NotebookEdit"):
        migrated(legacy)


def test_a_hook_the_deployment_lacked_arrives_from_the_registry():
    legacy = per_slot()
    block = next(b for b in REGISTRY["hooks"]["PreToolUse"] if b["hooks"])
    lacked = block["hooks"][0]["command"]
    for b in legacy["hooks"]["PreToolUse"]:
        b["hooks"] = [h for h in b["hooks"] if h["command"] != lacked]
    legacy["hooks"]["PreToolUse"] = [b for b in legacy["hooks"]["PreToolUse"] if b["hooks"]]
    assert lacked not in [r[2] for r in hooks_of(legacy)]
    new, _ = migrated(legacy)
    assert lacked in [r[2] for r in hooks_of(new)]


def test_env_permissions_and_the_deployments_other_keys_are_left_alone():
    legacy = per_slot()
    legacy["env"]["DEPLOYMENT_ONLY_KEY"] = "kept"
    legacy["permissions"].setdefault("allow", []).append("Bash(deployment-only:*)")
    legacy["deploymentOnlyKey"] = {"a": 1}
    new, _ = migrated(legacy)
    for key in ("env", "permissions", "deploymentOnlyKey", "skillListingBudgetFraction"):
        assert new[key] == legacy[key], key


def test_a_migration_that_would_stop_running_a_hook_is_refused(monkeypatch):
    # The guard's own negative control: behind a slot that does not dispatch, the hooks the registry
    # would have run are simply gone, which the migration must see and refuse.
    def not_a_dispatcher(registry, event):
        return {"matcher": "*", "hooks": [{"type": "command",
                                           "command": "bash $CLAUDE_PROJECT_DIR/core/scripts/not-the-dispatcher.sh",
                                           "timeout": 10}]}

    monkeypatch.setattr(dm.hr, "dispatcher_slot", not_a_dispatcher)
    with pytest.raises(ValueError, match="stop running"):
        dm.migrate_settings(per_slot(), REGISTRY, REQUIRED)


def slot_timeout(settings, event="PreToolUse"):
    return next(h["timeout"] for b in settings["hooks"][event] for h in b["hooks"] if hr.DISPATCHER_SCRIPT in h["command"])


def test_a_dispatcher_slot_timeout_below_what_the_registry_needs_is_raised_and_a_higher_one_kept():
    needed = hr.worst_case_seconds(REGISTRY, "PreToolUse") + 10
    settings = copy.deepcopy(RELEASE)
    for timeout, expected, note in ((needed - 110, needed, True), (needed + 500, needed + 500, False)):
        for block in settings["hooks"]["PreToolUse"]:
            for hook in block["hooks"]:
                if hr.DISPATCHER_SCRIPT in hook["command"]:
                    hook["timeout"] = timeout  # the installed value this was found at was 330 against 440
        new, notes = migrated(settings)
        assert slot_timeout(new) == expected
        assert bool(notes) is note and (not note or "dispatcher slot timeout %d -> %d" % (timeout, needed) in notes[0]), notes


# --------------------------------------------------------------------------- the non-tool events


def test_the_required_file_names_exactly_the_non_tool_hooks_of_the_release_settings():
    non_tool = [e for e in RELEASE["hooks"] if e not in hr.TOOL_EVENTS]
    assert hooks_of(RELEASE, non_tool) == required_rows()
    assert sorted(REQUIRED["events"]) == sorted(non_tool)


def test_a_deployment_from_before_those_hooks_gets_them_with_their_matchers_and_status_text():
    legacy = per_slot()
    for event in REQUIRED["events"]:
        legacy["hooks"].pop(event, None)
    new, notes = migrated(legacy)
    non_tool = list(REQUIRED["events"])
    assert hooks_of(new, non_tool) == required_rows()
    assert len([n for n in notes if ": added " in n]) == len(required_rows())
    for event, items in REQUIRED["events"].items():
        for item in items:
            blocks = [b for b in new["hooks"][event] if any(h["command"] == item["command"] for h in b["hooks"])]
            assert [b.get("matcher") for b in blocks] == [item.get("matcher")], (event, item["command"])


def test_a_lower_timeout_is_raised_and_a_higher_one_is_kept():
    legacy = per_slot()
    start = REQUIRED["events"]["SessionStart"][0]
    stop = REQUIRED["events"]["Stop"][0]
    for event, item, timeout in (("SessionStart", start, 120), ("Stop", stop, stop["timeout"] * 10)):
        for block in legacy["hooks"][event]:
            for hook in block["hooks"]:
                if hook["command"] == item["command"]:
                    hook["timeout"] = timeout
    new, notes = migrated(legacy)
    timeouts = {h["command"]: h["timeout"] for e in ("SessionStart", "Stop") for b in new["hooks"][e] for h in b["hooks"]}
    assert timeouts[start["command"]] == start["timeout"]
    assert timeouts[stop["command"]] == stop["timeout"] * 10
    assert any(n.endswith("timeout 120 -> %d" % start["timeout"]) for n in notes), notes
    assert not any(stop["command"].rsplit("/", 1)[-1] in n for n in notes), notes


# --------------------------------------------------------------------------- the file


def make_deployment(tmp_path, settings, raw=None, git=False):
    """A scratch deployment under tmp_path: the release's own hook files, the Gate D wrapper and the route list."""
    root = tmp_path / "deploy"
    for rel in (dm.REGISTRY, dm.REQUIRED, dm.GATE_D_WRAPPER, gab.ROUTES_FILE):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, root / rel)
    (root / dm.SETTINGS).parent.mkdir(parents=True, exist_ok=True)
    text = raw if raw is not None else json.dumps(settings, indent=2) + "\n"
    (root / dm.SETTINGS).write_bytes(text.encode("utf-8"))
    if git:
        assert run_git(root, "init", "-q").returncode == 0
        commit_all(root)
    return root


def run_git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], env=ENV, capture_output=True, text=True, timeout=120)


def commit_all(root):
    assert run_git(root, "add", "-A").returncode == 0
    done = run_git(root, "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                   "-c", "core.hooksPath=" + str(root.parent / "no-hooks"), "commit", "-q", "-m", "seed")
    assert done.returncode == 0, done.stdout + done.stderr


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def listing(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if ".git" not in p.parts)


def step(rows, name):
    return next(r for r in rows if r["step"] == name)


def test_check_mode_writes_nothing_and_apply_converges(tmp_path):
    root = make_deployment(tmp_path, per_slot())
    before, tree = digest(root / dm.SETTINGS), listing(root)
    rows = dm.migrate(root, None, apply=False)
    assert step(rows, "settings")["status"] == "pending" and dm.exit_code(rows, False) == 3
    assert digest(root / dm.SETTINGS) == before and listing(root) == tree
    rows = dm.migrate(root, None, apply=True)
    assert step(rows, "settings")["status"] == "changed" and step(rows, "settings")["files"] == [".claude/settings.json"]
    assert dm.exit_code(rows, True) == 0
    assert load(root / dm.SETTINGS) == RELEASE
    assert not [n for n in listing(root) if ".migrate-" in n], "a temp file was left behind"
    rows = dm.migrate(root, None, apply=False)
    assert step(rows, "settings")["status"] == "current" and dm.exit_code(rows, False) == 0


@pytest.mark.skipif(os.name != "posix", reason="file modes")
def test_the_rewrite_keeps_the_files_mode(tmp_path):
    root = make_deployment(tmp_path, per_slot())
    os.chmod(root / dm.SETTINGS, 0o600)
    dm.migrate(root, None, apply=True)
    assert (root / dm.SETTINGS).stat().st_mode & 0o777 == 0o600


def test_the_rewrite_keeps_the_files_indent_escaping_and_line_ends(tmp_path):
    legacy = per_slot()
    legacy["env"]["DEPLOYMENT_NOTE"] = "caf\u00e9"
    raw = json.dumps(legacy, indent=4, ensure_ascii=True).replace("\n", "\r\n") + "\r\n"
    root = make_deployment(tmp_path, None, raw=raw)
    rows = dm.migrate(root, None, apply=True)
    assert step(rows, "settings")["status"] == "changed"
    written = (root / dm.SETTINGS).read_bytes().decode("utf-8")
    assert "\r\n" in written and "\n" not in written.replace("\r\n", "")
    lines = written.split("\r\n")
    assert lines[1].startswith('    "') and not lines[1].startswith("     ")
    assert "caf\\u00e9" in written
    assert hr.validate_settings(json.loads(written))[0]


def test_a_migration_the_structural_anchor_refuses_leaves_the_file_as_it_was(tmp_path):
    legacy = per_slot()
    for block in legacy["hooks"]["PreToolUse"]:
        block["hooks"] = [h for h in block["hooks"] if "settings-structural-validator" not in h["command"]]
    root = make_deployment(tmp_path, legacy)
    before = digest(root / dm.SETTINGS)
    rows = dm.migrate(root, None, apply=True)
    refused = step(rows, "settings")
    assert refused["status"] == "refused" and "structural validator" in refused["detail"]
    assert digest(root / dm.SETTINGS) == before
    assert dm.exit_code(rows, True) == 1 and dm.exit_code(rows, False) == 1


def test_a_settings_file_that_is_not_json_is_refused_and_left_alone(tmp_path):
    root = make_deployment(tmp_path, None, raw="{ not json")
    rows = dm.migrate(root, None, apply=True)
    assert step(rows, "settings")["status"] == "refused"
    assert (root / dm.SETTINGS).read_text(encoding="utf-8") == "{ not json"
    assert dm.exit_code(rows, True) == 1


def test_a_checkout_with_no_settings_file_skips_the_step(tmp_path):
    root = make_deployment(tmp_path, per_slot())
    (root / dm.SETTINGS).unlink()
    rows = dm.migrate(root, None, apply=True)
    assert step(rows, "settings")["status"] == "skipped" and dm.exit_code(rows, True) == 0
    assert not (root / dm.SETTINGS).exists()


# --------------------------------------------------------------------------- the Gate D corpus


def gate_d_deployment(tmp_path, committed=True, variable=None):
    """A scratch git deployment holding the default-named corpus in core/config, its settings naming it."""
    legacy = per_slot()
    legacy["env"][dm.GATE_D_ENV] = variable or ("C:\\Users\\deploy\\mind\\core\\config\\" + NAME)
    root = make_deployment(tmp_path, legacy, git=True)
    (root / dm.CORPUS_DIR / NAME).write_bytes(CORPUS)
    if committed:
        commit_all(root)
    return root, tmp_path / "world"


def test_the_default_corpus_name_is_read_from_the_real_wrapper():
    assert NAME and NAME.startswith("gate-d-corpus") and NAME.endswith(".jsonl")
    assert "$WORLD_PATH/config/" + NAME in (REPO / dm.GATE_D_WRAPPER).read_text(encoding="utf-8")


@needs_git
def test_a_tracked_corpus_moves_to_the_world_and_the_variable_that_named_it_is_dropped(tmp_path):
    root, world = gate_d_deployment(tmp_path)
    rows = dm.migrate(root, world, apply=False)
    gate = step(rows, "gate-d")
    assert gate["status"] == "pending" and "would be copied to" in gate["detail"]
    assert not (world / "config" / NAME).exists() and (root / dm.CORPUS_DIR / NAME).exists()
    rows = dm.migrate(root, world, apply=True)
    gate = step(rows, "gate-d")
    assert gate["status"] == "changed" and gate["files"] == [(dm.CORPUS_DIR / NAME).as_posix()]
    assert (world / "config" / NAME).read_bytes() == CORPUS
    assert not (root / dm.CORPUS_DIR / NAME).exists()
    assert run_git(root, "show", "HEAD:" + (dm.CORPUS_DIR / NAME).as_posix()).stdout.replace("\r\n", "\n") == CORPUS.decode()
    env = load(root / dm.SETTINGS)["env"]
    assert dm.GATE_D_ENV not in env and env["TZ"] == RELEASE["env"]["TZ"]
    rows = dm.migrate(root, world, apply=True)
    assert step(rows, "gate-d")["status"] == "current" and step(rows, "settings")["status"] == "current"


@needs_git
def test_a_different_file_already_in_the_worlds_config_refuses_the_move(tmp_path):
    root, world = gate_d_deployment(tmp_path)
    (world / "config").mkdir(parents=True)
    (world / "config" / NAME).write_bytes(b"another corpus\n")
    rows = dm.migrate(root, world, apply=True)
    assert step(rows, "gate-d")["status"] == "refused" and dm.exit_code(rows, True) == 1
    assert (root / dm.CORPUS_DIR / NAME).read_bytes() == CORPUS
    assert (world / "config" / NAME).read_bytes() == b"another corpus\n"
    assert dm.GATE_D_ENV in load(root / dm.SETTINGS)["env"]


@needs_git
@pytest.mark.parametrize("state", ["untracked", "modified"])
def test_an_original_git_does_not_hold_is_copied_and_never_removed(tmp_path, state):
    root, world = gate_d_deployment(tmp_path, committed=(state == "modified"))
    if state == "modified":
        (root / dm.CORPUS_DIR / NAME).write_bytes(CORPUS + b'{"id": 3}\n')
    rows = dm.migrate(root, world, apply=True)
    gate = step(rows, "gate-d")
    assert gate["status"] == "changed" and gate["files"] == [] and "git does not hold" in gate["detail"]
    assert (root / dm.CORPUS_DIR / NAME).exists()
    assert (world / "config" / NAME).read_bytes() == (root / dm.CORPUS_DIR / NAME).read_bytes() or state == "modified"


def test_a_copy_that_does_not_match_its_source_is_refused_and_leaves_no_file(tmp_path):
    src = tmp_path / "source.jsonl"
    src.write_bytes(CORPUS)
    dest = tmp_path / "world" / "config" / "copy.jsonl"
    with pytest.raises(OSError, match="does not match"):
        dm._copy_verified(src, dest, "0" * 64)
    assert list(dest.parent.iterdir()) == []
    dm._copy_verified(src, dest, hashlib.sha256(CORPUS).hexdigest())
    assert dest.read_bytes() == CORPUS and [p.name for p in dest.parent.iterdir()] == ["copy.jsonl"]


@needs_git
def test_a_refused_settings_step_leaves_the_corpus_where_it_was(tmp_path):
    root, world = gate_d_deployment(tmp_path)
    broken = load(root / dm.SETTINGS)
    for block in broken["hooks"]["PreToolUse"]:
        block["hooks"] = [h for h in block["hooks"] if "settings-structural-validator" not in h["command"]]
    (root / dm.SETTINGS).write_text(json.dumps(broken, indent=2) + "\n", encoding="utf-8")
    rows = dm.migrate(root, world, apply=True)
    assert step(rows, "settings")["status"] == "refused" and step(rows, "gate-d")["files"] == []
    assert (root / dm.CORPUS_DIR / NAME).read_bytes() == CORPUS  # the variable still names it, so it stays
    assert (world / "config" / NAME).read_bytes() == CORPUS


@needs_git
@pytest.mark.parametrize("error", [TypeError("bad shape"), KeyError("hooks"), OSError("disk full")])
def test_an_unexpected_error_in_the_settings_step_is_a_refused_row_after_the_copy(tmp_path, monkeypatch, error):
    """The Gate D copy has already run when the settings step starts. An error there
    other than ValueError must come back as the settings step's refused row, so the
    rows still say what the copy did, and the corpus stays where the variable names it."""
    root, world = gate_d_deployment(tmp_path)

    def boom(*args, **kwargs):
        raise error

    monkeypatch.setattr(dm, "migrate_settings", boom)
    rows = dm.migrate(root, world, apply=True)
    settings_row = step(rows, "settings")
    assert settings_row["status"] == "refused" and type(error).__name__ in settings_row["detail"]
    assert step(rows, "gate-d")["files"] == [] and dm.exit_code(rows, True) == 1
    assert (root / dm.CORPUS_DIR / NAME).read_bytes() == CORPUS
    assert (world / "config" / NAME).read_bytes() == CORPUS
    assert dm.GATE_D_ENV in load(root / dm.SETTINGS)["env"]


@needs_git
def test_a_corpus_already_moved_by_hand_only_drops_the_variable(tmp_path):
    root, world = gate_d_deployment(tmp_path, committed=False)
    (root / dm.CORPUS_DIR / NAME).unlink()
    (world / "config").mkdir(parents=True)
    (world / "config" / NAME).write_bytes(CORPUS)
    rows = dm.migrate(root, world, apply=True)
    assert step(rows, "gate-d")["status"] == "changed" and step(rows, "gate-d")["files"] == []
    assert dm.GATE_D_ENV not in load(root / dm.SETTINGS)["env"]


@needs_git
def test_a_variable_naming_another_corpus_is_left_alone(tmp_path):
    root, world = gate_d_deployment(tmp_path, variable="/srv/deployment/gate-d-corpus-own.jsonl")
    dm.migrate(root, world, apply=True)
    assert load(root / dm.SETTINGS)["env"][dm.GATE_D_ENV] == "/srv/deployment/gate-d-corpus-own.jsonl"


@needs_git
def test_a_skipped_settings_step_keeps_the_corpus_the_variable_still_names(tmp_path):
    """The release's hook files cannot be read, so the settings step is skipped and the variable stays:
    the file it names must stay too, and the report must not say either was dropped or removed."""
    root, world = gate_d_deployment(tmp_path, variable=(dm.CORPUS_DIR / NAME).as_posix())
    (root / dm.REGISTRY).write_text("{ not json", encoding="utf-8")
    rows = dm.migrate(root, world, apply=True)
    gate = step(rows, "gate-d")
    assert step(rows, "settings")["status"] == "skipped"
    assert load(root / dm.SETTINGS)["env"][dm.GATE_D_ENV] == (dm.CORPUS_DIR / NAME).as_posix()
    assert (root / dm.CORPUS_DIR / NAME).read_bytes() == CORPUS  # what Gate D still reads
    assert gate["files"] == [] and "dropped" not in gate["detail"] and "removed" not in gate["detail"]
    assert (world / "config" / NAME).read_bytes() == CORPUS
    shutil.copy(REPO / dm.REGISTRY, root / dm.REGISTRY)  # the next install reads them: the move finishes
    rows = dm.migrate(root, world, apply=True)
    assert step(rows, "gate-d")["files"] == [(dm.CORPUS_DIR / NAME).as_posix()]
    assert not (root / dm.CORPUS_DIR / NAME).exists() and dm.GATE_D_ENV not in load(root / dm.SETTINGS)["env"]


@needs_git
def test_a_corpus_already_in_the_world_keeps_the_variable_when_the_settings_step_is_skipped(tmp_path):
    root, world = gate_d_deployment(tmp_path, committed=False)
    (root / dm.CORPUS_DIR / NAME).unlink()
    (world / "config").mkdir(parents=True)
    (world / "config" / NAME).write_bytes(CORPUS)
    (root / dm.REGISTRY).write_text("{ not json", encoding="utf-8")
    rows = dm.migrate(root, world, apply=True)
    gate = step(rows, "gate-d")
    assert gate["status"] != "changed" and "dropped" not in gate["detail"]
    assert dm.GATE_D_ENV in load(root / dm.SETTINGS)["env"]


@needs_git
def test_a_variable_naming_a_different_file_of_the_same_name_is_left_alone(tmp_path):
    """Only the file name used to be compared, so the deployment's own corpus B was swapped for core/config's A."""
    own = tmp_path / "own" / NAME
    own.parent.mkdir()
    own.write_bytes(b'{"corpus": "B-the-deployments-own"}\n')
    root, world = gate_d_deployment(tmp_path, variable=str(own))
    rows = dm.migrate(root, world, apply=True)
    assert load(root / dm.SETTINGS)["env"][dm.GATE_D_ENV] == str(own)
    assert "dropped" not in step(rows, "gate-d")["detail"]
    assert own.read_bytes() == b'{"corpus": "B-the-deployments-own"}\n'


@needs_git
def test_a_corpus_already_in_the_world_leaves_a_variable_naming_other_bytes_alone(tmp_path):
    """The core/config copy is gone, so the step compares the variable's file with the world's copy."""
    own = tmp_path / "own" / NAME
    own.parent.mkdir()
    own.write_bytes(b'{"corpus": "B-the-deployments-own"}\n')
    root, world = gate_d_deployment(tmp_path, variable=str(own), committed=False)
    (root / dm.CORPUS_DIR / NAME).unlink()
    (world / "config").mkdir(parents=True)
    (world / "config" / NAME).write_bytes(CORPUS)
    rows = dm.migrate(root, world, apply=True)
    assert step(rows, "gate-d")["status"] == "current"
    assert load(root / dm.SETTINGS)["env"][dm.GATE_D_ENV] == str(own)


@needs_git
def test_a_variable_naming_a_same_named_copy_with_the_same_bytes_is_dropped(tmp_path):
    own = tmp_path / "own" / NAME
    own.parent.mkdir()
    own.write_bytes(CORPUS)
    root, world = gate_d_deployment(tmp_path, variable=str(own))
    dm.migrate(root, world, apply=True)
    assert dm.GATE_D_ENV not in load(root / dm.SETTINGS)["env"]
    assert (world / "config" / NAME).read_bytes() == CORPUS


def test_without_a_world_dir_the_gate_d_step_is_skipped(tmp_path):
    root = make_deployment(tmp_path, per_slot())
    assert step(dm.migrate(root, None, apply=True), "gate-d")["status"] == "skipped"


# --------------------------------------------------------------------------- the attribute routes


@needs_git
def test_the_release_attribute_routes_land_in_info_attributes(tmp_path):
    root = make_deployment(tmp_path, per_slot(), git=True)
    world = tmp_path / "world"
    rows = dm.migrate(root, world, apply=False)
    assert step(rows, "attributes")["status"] == "pending"
    assert not (root / ".git" / "info" / "attributes").exists()
    rows = dm.migrate(root, world, apply=True)
    assert step(rows, "attributes")["status"] == "changed"
    assert gab.BEGIN in (root / ".git" / "info" / "attributes").read_text(encoding="utf-8")
    assert step(dm.migrate(root, world, apply=False), "attributes")["status"] == "current"


# --------------------------------------------------------------------------- the install flows


def init_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@example.invalid"),
                 ("config", "user.name", "t"), ("config", "commit.gpgsign", "false")):
        assert run_git(path, *args).returncode == 0
    return path


def commit_files(repo, files, message="commit"):
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="")
    assert run_git(repo, "add", "-A").returncode == 0
    done = run_git(repo, "commit", "-q", "--no-verify", "-m", message)
    assert done.returncode == 0, done.stdout + done.stderr


@needs_git
def test_record_installed_brings_the_deployments_own_files_up_to_the_release(tmp_path):
    root = make_deployment(tmp_path, per_slot(), git=True)
    assert run_git(root, "tag", "v1.2.3").returncode == 0
    world = tmp_path / "world"
    result = fp.record_installed(project_root=root, world_dir=world, tag="v1.2.3", verified=True)
    assert result["ok"] is True and (world / "installed-release.yaml").is_file()
    assert step(result["migration"], "settings")["status"] == "changed"
    assert load(root / dm.SETTINGS) == RELEASE
    again = fp.record_installed(project_root=root, world_dir=world, tag="v1.2.3", verified=True)
    assert step(again["migration"], "settings")["status"] == "current"


@needs_git
def test_a_migration_that_raises_never_undoes_the_record(tmp_path, monkeypatch):
    root = make_deployment(tmp_path, per_slot(), git=True)
    assert run_git(root, "tag", "v1.2.3").returncode == 0

    def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(dm, "migrate", boom)
    result = fp.record_installed(project_root=root, world_dir=tmp_path / "world", tag="v1.2.3", verified=False)
    assert result["ok"] is True and (tmp_path / "world" / "installed-release.yaml").is_file()
    assert [r["status"] for r in result["migration"]] == ["refused"]
    assert "disk on fire" in result["migration"][0]["detail"]


@needs_git
def test_the_record_installed_command_line_prints_the_migration_and_warns_on_a_refusal(tmp_path):
    def cli(root, world):
        return subprocess.run([sys.executable, str(SCRIPTS / "framework_pull.py"), "--project-root", str(root),
                               "--world-dir", str(world), "--record-installed", "v1.2.3"],
                              env=ENV, capture_output=True, text=True, timeout=120)

    root = make_deployment(tmp_path / "ok", per_slot(), git=True)
    assert run_git(root, "tag", "v1.2.3").returncode == 0
    done = cli(root, tmp_path / "ok" / "world")
    assert done.returncode == 0 and "deployment-migrate: settings: changed" in done.stdout, done.stdout + done.stderr
    assert "WARNING" not in done.stderr
    broken = make_deployment(tmp_path / "broken", None, raw="{ not json", git=True)
    assert run_git(broken, "tag", "v1.2.3").returncode == 0
    done = cli(broken, tmp_path / "broken" / "world")
    assert done.returncode == 0 and "deployment-migrate: settings: refused" in done.stdout, done.stdout + done.stderr
    assert "WARNING: deployment-migrate refused a step" in done.stderr


@needs_git
def test_adopt_migrates_the_kept_files_before_the_adopt_commit_so_the_commit_carries_them(tmp_path):
    release = {rel.as_posix(): (REPO / rel).read_text(encoding="utf-8")
               for rel in (dm.REGISTRY, dm.REQUIRED, gab.ROUTES_FILE, dm.GATE_D_WRAPPER, dm.SETTINGS)}
    source = init_repo(tmp_path / "source")
    commit_files(source, release, "release")
    assert run_git(source, "tag", "-a", "v1.0.0", "-m", "r1").returncode == 0
    legacy = per_slot()
    next(b for b in legacy["hooks"]["PreToolUse"] if b.get("matcher") == "Bash")["hooks"].append(
        {"type": "command", "command": OWN_BASH, "timeout": 7})
    target = init_repo(tmp_path / "target")
    commit_files(target, {"CLAUDE.md": "v0\n", dm.SETTINGS.as_posix(): json.dumps(legacy, indent=2) + "\n"}, "init")
    plan = {"gate": {"grafts": [dm.SETTINGS.as_posix()]}, "daemon_recycle_required": False}
    result = fp.adopt(project_root=target, source_repo=source, newest="v1.0.0", plan=plan,
                      world_dir=tmp_path / "world", verify=lambda: (True, "VERDICT: CLEAN"),
                      restart=lambda root: True, pusher=lambda: True)
    assert result["adopted"] is True, result
    names = [s["step"] for s in result["steps"]]
    assert names.index("re-graft") < names.index("deployment-migrate") < names.index("adopt-commit")
    migrate_step = next(s for s in result["steps"] if s["step"] == "deployment-migrate")
    assert migrate_step["ok"] is True and "settings" in migrate_step["changed"]
    on_disk = load(target / dm.SETTINGS)
    assert any(hr.DISPATCHER_SCRIPT in h["command"] for b in on_disk["hooks"]["PreToolUse"] for h in b["hooks"])
    assert OWN_BASH in [h["command"] for b in on_disk["hooks"]["PreToolUse"] for h in b["hooks"]]
    assert hr.validate_settings(on_disk)[0]
    assert run_git(target, "status", "--porcelain", "--", dm.SETTINGS.as_posix()).stdout.strip() == ""
    assert json.loads(run_git(target, "show", "HEAD:" + dm.SETTINGS.as_posix()).stdout) == on_disk


@pytest.mark.parametrize("text, held", [
    ("beliefs:\n- {id: bel-001, status: active}\n- {id: bel-002, status: weakened}\n- {id: bel-003, status: falsified}\n", 2),
    ("last_updated: null\nbeliefs: []\n", 0), ("beliefs: null\n", 0), ("- [\n", 0), (None, 0)])
def test_an_install_says_when_this_world_holds_beliefs_no_release_reads_any_more(tmp_path, text, held):
    world = tmp_path / "world"
    (world / "knowledge").mkdir(parents=True)
    if text is not None:
        (world / "knowledge/beliefs.yaml").write_text(text, encoding="utf-8")
    rows = [r for r in dm.migrate(make_deployment(tmp_path, per_slot()), world, apply=True) if r["step"] == "beliefs"]
    assert [r["detail"].split(" ")[0] for r in rows] == ([str(held)] if held else [])
    if text is not None:
        assert (world / "knowledge/beliefs.yaml").read_text(encoding="utf-8") == text


def test_an_install_flow_outlives_the_hooks_self_destruct_timer(tmp_path):
    """migrate() loads the structural validator, a hook body, and loading one arms the hooks' self-destruct timer in
    the process that called it. framework_pull.adopt then waits for its own test suite, 30 to 40 minutes, and was
    ended at 15 with rc 1 and no word: the release committed, not verified, not recorded, not rolled back. Run from
    core/scripts, as framework_pull.py is, with a timer of one second."""
    (tmp_path / ".claude").mkdir()
    for rel in (dm.SETTINGS, dm.REGISTRY, dm.REQUIRED):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, tmp_path / rel)
    code = ("import sys, time, deployment_migrate as dm; rows = dm.migrate(sys.argv[1]); "
            "print(rows[-1]['status'], 'hook_helpers' in sys.modules, flush=True); time.sleep(3); print('still here')")
    env = {k: v for k, v in ENV.items() if not k.startswith("PYTEST")}
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=str(SCRIPTS), capture_output=True, text=True,
                       timeout=60, env={**env, "HOOK_WATCHDOG_S": "1"})
    assert r.stdout.split("\n")[0] == "current True", (r.stdout, r.stderr)  # the hook body was loaded
    assert (r.returncode, r.stdout.split("\n")[1]) == (0, "still here"), (r.returncode, r.stdout, r.stderr)


# --------------------------------------------------------------------------- the command line


@needs_python
def test_the_command_line_reports_then_applies_and_exits_by_what_it_found(tmp_path):
    root = make_deployment(tmp_path, per_slot())

    def cli(*args):
        return subprocess.run([BASH, str(SCRIPTS / "deployment-migrate.sh"), "--root", str(root),
                               "--world", str(tmp_path / "world"), *args],
                              env=ENV, capture_output=True, text=True, timeout=120)

    first = cli("--json")
    assert first.returncode == 3, first.stdout + first.stderr
    doc = json.loads(first.stdout)
    assert doc["apply"] is False and [s["step"] for s in doc["steps"]] == ["attributes", "gate-d", "settings"]
    done = cli("--apply")
    assert done.returncode == 0 and "settings: changed" in done.stdout, done.stdout + done.stderr
    again = cli()
    assert again.returncode == 0 and "settings: current" in again.stdout, again.stdout + again.stderr


@needs_python
def test_the_command_line_exits_1_when_a_step_is_refused(tmp_path):
    root = make_deployment(tmp_path, None, raw="{ not json")
    done = subprocess.run([BASH, str(SCRIPTS / "deployment-migrate.sh"), "--root", str(root),
                           "--world", str(tmp_path / "world"), "--apply"],
                          env=ENV, capture_output=True, text=True, timeout=120)
    assert done.returncode == 1 and "settings: refused" in done.stdout, done.stdout + done.stderr
