"""Once .mind-data/ exists, it decides where world and meta are, for every agent, and what an agent's
local-paths.conf names is not looked at. A further agent with folders in it took the memory of the others out of
their sight, and validate-paths.sh told them to remove it. Now the setup of such an agent stops before it creates
anything, and at each session start validate-paths.sh names the folders that nobody uses."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]


def project(root):
    """A project with the real path scripts. The three that create the folders only say that they ran."""
    (root / "core" / "scripts").mkdir(parents=True)
    for name in ("_paths.sh", "_platform.sh", "validate-paths.sh", "init-mind.sh", "session-state-get.sh"):
        if (SCRIPTS / name).exists():
            shutil.copy(SCRIPTS / name, root / "core" / "scripts" / name)
    for name in ("init-world.sh", "init-agent.sh", "init-meta.sh"):
        (root / "core" / "scripts" / name).write_text(f"echo ran {name}\n", encoding="utf-8")
    return root


@pytest.fixture
def home(tmp_path):
    return project(tmp_path / "mind")


@pytest.fixture(params=["mind", "My Projects/a mind"])
def any_home(tmp_path, request):
    """One of the two has spaces in its path, as on many a Mac or Windows machine."""
    return project(tmp_path / request.param)


def agent(home, name, world, meta, state=None, mkdir=True, quote='"'):
    """An agent whose conf names these two folders, relative to the project or absolute, created as the interview does."""
    folder = home / "agents" / name
    (folder / "session").mkdir(parents=True)
    (folder / "local-paths.conf").write_text(f"WORLD_PATH={quote}{(home / world).as_posix()}{quote}\nMETA_PATH={quote}{(home / meta).as_posix()}{quote}\n", encoding="utf-8")
    if state:
        (folder / "session" / "agent-state").write_text(state + "\n", encoding="utf-8")
    for path in (world, meta) if mkdir else ():
        (home / path).mkdir(parents=True, exist_ok=True)


def memory(home, *folders):
    for folder in folders:
        (home / folder).mkdir(parents=True, exist_ok=True)
        (home / folder / "a-lesson.md").write_text("learned\n", encoding="utf-8")


MADE_BY_THE_SETUP = {"world": "knowledge/tree/_tree.yaml", "meta": "strategy-archive.yaml"}
NAMED_BY_NOBODY = re.compile("OUT OF SIGHT|STRAY|NOT READ")  # what the check says of a folder in the project that no agent names


def set_up(home, *folders):
    """Memories that a setup has made. It leaves these files in them."""
    memory(home, *folders)
    for folder in folders:
        for name in (".initialized", MADE_BY_THE_SETUP[Path(folder).name]):
            (home / folder / name).parent.mkdir(parents=True, exist_ok=True)
            (home / folder / name).write_text("", encoding="utf-8")


def test_a_memory_is_known_by_files_that_every_setup_makes():
    for kind, name in MADE_BY_THE_SETUP.items():
        assert f'"${kind.upper()}/{name}"' in (SCRIPTS / f"init-{kind}.sh").read_text(encoding="utf-8"), name
        for asks in ("validate-paths.sh", "bash-path-resolution-hook.py"):
            assert name + '"' in (SCRIPTS / asks).read_text(encoding="utf-8"), (asks, name)


def run(home, script, *args, who, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "WORLD_", "META_"))}
    return subprocess.run([BASH, str(home / "core" / "scripts" / script), *args], capture_output=True, text=True,
                          timeout=60, cwd=str(home), env={**clean, "MIND_AGENT": who, **env})


@pytest.mark.parametrize("mkdir", [True, False], ids=["created by the interview", "only named"])
def test_a_further_agent_cannot_take_the_others_memory_out_of_sight(home, mkdir):
    for name in ("ann", "amy"):
        agent(home, name, "world", "meta", state="IDLE")
    memory(home, "world", "meta")
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", mkdir=mkdir)
    proc = run(home, "init-mind.sh", "ben", who="ben")
    assert proc.returncode == 1 and "ran init-" not in proc.stdout, proc.stdout + proc.stderr
    assert proc.stderr.count("NOT IN USE") == 2, proc.stderr  # each folder once
    assert f"NOT IN USE: {(home / 'world').as_posix()}, the WORLD_PATH of agent 'amy'" in proc.stderr, proc.stderr
    assert f"NOT IN USE: {(home / 'meta').as_posix()}, the META_PATH of agent 'amy'" in proc.stderr, proc.stderr
    assert (home / ".mind-data").exists() == mkdir


@pytest.mark.parametrize("first, further", [
    (("world", "meta"), ("world", "meta")),
    ((".mind-data/world", ".mind-data/meta"), (".mind-data/world", ".mind-data/meta")),
    (("../shared/world", "../shared/meta"), ("../shared/world", "../shared/meta")),
    (("world", "meta"), ("../other/world", "../other/meta")),  # each has its own, and each finds it
    (None, (".mind-data/world", ".mind-data/meta")), (None, ("world", "meta")), (None, ("world", "../shared/meta"))])
def test_control_an_agent_whose_folders_are_used_is_set_up(home, first, further):
    if first:
        agent(home, "ann", *first, state="IDLE")
        memory(home, *first)
    agent(home, "ben", *further)
    proc = run(home, "init-mind.sh", "ben", who="ben")
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr
    seen = run(home, "validate-paths.sh", who="ben")
    assert "NOT IN USE" not in proc.stderr + seen.stderr and not NAMED_BY_NOBODY.search(seen.stderr), seen.stderr


@pytest.mark.parametrize("world, meta, line", [
    ("../shared/world", ".mind-data/meta", "WORLD_PATH"), (".mind-data/world", "../shared/meta", "META_PATH")])
def test_a_shared_folder_beside_mind_data_has_to_be_named_there_too(home, world, meta, line):
    agent(home, "ann", world, meta)
    proc = run(home, "init-mind.sh", "ann", who="ann")
    shared = home / (world if line == "WORLD_PATH" else meta)
    assert proc.returncode == 1 and f"NOT IN USE: {shared.as_posix()}, the {line} of agent 'ann'" in proc.stderr, proc.stderr
    (home / ".mind-data" / ".env.local").write_text(f'{line}="{shared.as_posix()}"\n', encoding="utf-8")
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr


@pytest.mark.parametrize("state", ["RUNNING", "IDLE"])
def test_a_mind_that_runs_is_told_and_not_stopped(home, state):
    agent(home, "ann", "world", "meta", state=state)
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", state=state)
    memory(home, "world", "meta", ".mind-data/world")
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr
    for who in ("ann", "ben"):
        proc = run(home, "validate-paths.sh", who=who)
        assert proc.returncode == 0 and "NOT IN USE: " + (home / "world").as_posix() in proc.stderr, proc.stderr
        assert "PATH VALIDATOR: ok" not in proc.stderr, proc.stderr
        assert "Nothing in there is lost" in proc.stderr and not NAMED_BY_NOBODY.search(proc.stderr), proc.stderr


def test_an_empty_folder_and_one_that_is_gone_are_not_reported(home):
    agent(home, "ann", "world", "meta", state="IDLE")
    agent(home, "cid", "../gone/world", "../gone/meta", state="IDLE", mkdir=False)
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", state="IDLE")
    proc = run(home, "validate-paths.sh", who="ben")
    assert "PATH VALIDATOR: ok" in proc.stderr, proc.stderr


def test_a_folder_named_by_way_of_a_link_is_not_taken_for_empty(home, tmp_path):
    """find does not follow a link that it starts from unless told to, so a linked folder full of files read as
    empty and nothing named it."""
    memory(tmp_path, "elsewhere")
    link = tmp_path / "linked"
    try:
        link.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"no links here: {exc}")
    agent(home, "ann", link.as_posix(), "meta", state="IDLE", mkdir=False)
    agent(home, "ben", ".mind-data/world", ".mind-data/meta")
    proc = run(home, "validate-paths.sh", who="ben")
    assert f"NOT IN USE: {link.as_posix()}, the WORLD_PATH of agent 'ann'" in proc.stderr, proc.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="the stub stands in for cygpath; Git Bash has the real one")
def test_a_folder_not_yet_made_counts_when_the_conf_spells_it_in_another_way(home, tmp_path):
    """On Git Bash the project root reads /c/... and a conf says C:/...; the .mind-data/ that the setup will make
    has to count all the same. The stub gives the root that second spelling."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "cygpath").write_text(
        f'#!/usr/bin/env bash\np="${{@: -1}}"\ncase "$p" in "{home.as_posix()}"*) p="X:/Pr${{p#"{home.as_posix()}"}}" ;; esac\n'
        'printf "%s\\n" "$p"\n', encoding="utf-8", newline="\n")
    (stubs / "cygpath").chmod(0o755)
    agent(home, "ann", "world", "meta", state="IDLE")
    memory(home, "world", "meta")
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", mkdir=False)
    (home / "agents" / "ben" / "local-paths.conf").write_text(
        "WORLD_PATH=x:/pr/.mind-data/world\nMETA_PATH=x:/pr/.mind-data/meta\n", encoding="utf-8")
    proc = run(home, "init-mind.sh", "ben", who="ben", PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}")
    assert proc.returncode == 1 and "ran init-" not in proc.stdout, proc.stdout + proc.stderr
    assert f"NOT IN USE: {(home / 'world').as_posix()}, the WORLD_PATH of agent 'ann'" in proc.stderr, proc.stderr


def test_control_a_folder_that_no_agent_names_is_still_a_stray(home):
    agent(home, "ann", "../shared/world", "../shared/meta", state="IDLE")
    memory(home, "world")
    set_up(home, "../shared/world")
    proc = run(home, "validate-paths.sh", who="ann")
    assert "STRAY world/ AT REPO ROOT" in proc.stderr and "1 warning(s)" in proc.stderr, proc.stderr
    assert "Leave those that it has, also when they differ, and tell the user which ones differ" in proc.stderr, proc.stderr
    assert not re.search(r"\b(remove|delete|rm|rmdir)\b", proc.stderr, re.I), proc.stderr


@pytest.mark.parametrize("under, told_in", [("", "conf"), (".mind-data/", "conf"), ("", ".env.local")])
def test_a_folder_in_use_is_recognised_when_the_home_is_reached_by_way_of_a_link(home, tmp_path, under, told_in):
    try:
        (tmp_path / "link").symlink_to(home, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"no links here: {exc}")
    agent(home, "ann", under + "world", under + "meta", state="IDLE")
    memory(home, under + "world", under + "meta")
    named = (tmp_path / "link").as_posix() + "/" + under
    conf = home / "agents" / "ann" / "local-paths.conf"
    if told_in == ".env.local":
        conf.write_text("", encoding="utf-8")
        (home / ".mind-data").mkdir()
        conf = home / ".mind-data" / ".env.local"
    conf.write_text(f'WORLD_PATH="{named}world"\nMETA_PATH="{named}meta"\n', encoding="utf-8")
    proc = run(home, "validate-paths.sh", who="ann")
    assert "PATH VALIDATOR: ok" in proc.stderr and "WARN" not in proc.stderr, proc.stderr


def test_folders_that_the_caller_names_are_the_callers_business(home, tmp_path):
    agent(home, "ann", "world", "meta", state="IDLE")
    memory(home, "world", "meta")
    agent(home, "ben", ".mind-data/world", ".mind-data/meta")
    proc = run(home, "init-mind.sh", "ben", who="ben", MIND_WORLD=str(tmp_path / "w"), MIND_META=str(tmp_path / "m"))
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr


def follow(home, printed, world, meta):
    """What an agent does that has only the printed words, to the letter, once the user has named these two folders."""
    for words in ("where there is a .mind-data/ it decides which, not local-paths.conf", "Ask the user which two folders",
                  "Put these two lines, with the quotes, into .mind-data/.env.local and into each agents/*/local-paths.conf"):
        assert words in printed, printed
    lines = re.findall(r"^ +((?:WORLD|META)_PATH=.*)$", printed, re.M)
    assert len(lines) == 2 and "    bash core/scripts/mind-api-start.sh --restart\n" in printed, printed
    lines = [line.replace("<full path>", (home / folder).as_posix()) for line, folder in zip(lines, (world, meta))]
    (home / ".mind-data").mkdir(exist_ok=True)
    for file in (home / ".mind-data" / ".env.local", *home.glob("agents/*/local-paths.conf")):
        file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def refused(home, command, who):
    """Does the framework's own hook refuse this command of an agent?"""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "WORLD_", "META_"))}
    proc = subprocess.run([sys.executable, str(SCRIPTS / "bash-path-resolution-hook.py")], capture_output=True, text=True, timeout=60, cwd=str(home),
                          input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}), env={**clean, "MIND_AGENT": who, "PROJECT_ROOT": str(home)})
    said = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return said.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def put_away(home, seen, who):
    """Follows the last line for each folder that nobody uses, and gives these folders, with their files where they are now."""
    commands = re.findall(r"^ +(mv .*)$", seen, re.M)
    assert len(commands) == len(re.findall("STRAY|OUT OF SIGHT", seen)), seen
    for command in commands:
        assert not refused(home, command, who), command
        assert subprocess.run([BASH, "-c", command], cwd=str(home), timeout=60).returncode == 0, command
    return sorted(command.split()[1] for command in commands)


@pytest.mark.parametrize("first, right", [
    (("world", "meta"), ("world", "meta")), (("../shared/world", ".mind-data/meta"), ("../shared/world", ".mind-data/meta")),
    ((".mind-data/world", "../shared/meta"), (".mind-data/world", "../shared/meta"))])
@pytest.mark.parametrize("mkdir", [True, False], ids=["created by the interview", "only named"])
def test_the_printed_steps_lead_out_of_a_setup_that_stopped(any_home, first, right, mkdir):
    home = any_home
    if first == ("world", "meta"):
        agent(home, "ann", *first, state="IDLE")
        memory(home, *first)
        agent(home, "ben", ".mind-data/world", ".mind-data/meta", mkdir=mkdir)
    else:  # the first agent, whose world or meta belongs to another project
        agent(home, "ben", *first, mkdir=mkdir)
        memory(home, *(folder for folder in first if "shared" in folder))
    proc = run(home, "init-mind.sh", "ben", who="ben")
    assert proc.returncode == 1 and "ran init-" not in proc.stdout and "After that, run init-mind.sh again." in proc.stderr, proc.stdout + proc.stderr
    interview = (SCRIPTS.parent / "config" / "start-uninitialized-ceremony.md").read_text(encoding="utf-8")
    assert "NOT IN USE" in proc.stderr and "Stops with `NOT IN USE`" in interview
    nothing = ", which holds nothing" if mkdir and first == ("world", "meta") else ", which is not there now"
    assert proc.stderr.count(nothing) == proc.stderr.count("NOT IN USE"), proc.stderr
    follow(home, proc.stderr, *right)
    proc = run(home, "init-mind.sh", "ben", who="ben")
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr
    seen = run(home, "validate-paths.sh", who="ben").stderr
    assert "NOT IN USE" not in seen and not NAMED_BY_NOBODY.search(seen), seen


@pytest.mark.parametrize("right", ["", ".mind-data/"], ids=["the first agent's folders", "the later ones"])
def test_the_printed_steps_never_end_in_a_removal(any_home, right):
    """It happened under an older release. The user says which folders are right, and the others belong to no agent any more."""
    home = any_home
    agent(home, "ann", "world", "meta", state="IDLE")
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", state="IDLE")
    set_up(home, "world", "meta", ".mind-data/world", ".mind-data/meta")
    told = run(home, "validate-paths.sh", who="ann").stderr
    follow(home, told, right + "world", right + "meta")
    seen = run(home, "validate-paths.sh", who="ann").stderr
    assert "NOT IN USE" not in seen and seen.count("holds another one") == 2, seen
    for text in (told, seen):
        assert not re.search(r"\b(remove|delete|rm|rmdir)\b", text, re.I), text
    assert "Leave the other folders as they are for now" in told, told
    assert "which holds nothing" not in told and "not there now" not in told, told
    assert refused(home, "mv world /elsewhere", "ann")  # so the printed target has to be a relative one
    assert put_away(home, seen, "ann") == (["meta", "world"] if right else [".mind-data/meta", ".mind-data/world"])
    assert len(list(home.parent.glob("*-set-aside/a-lesson.md"))) == 2
    seen = run(home, "validate-paths.sh", who="ann").stderr
    assert "PATH VALIDATOR: ok" in seen, seen


def test_folders_in_mind_data_that_hold_nothing_are_no_strays(home):
    agent(home, "ann", "../shared/world", "../shared/meta", state="IDLE")
    (home / ".mind-data" / "world" / "knowledge").mkdir(parents=True)
    (home / ".mind-data" / ".env.local").write_text((home / "agents" / "ann" / "local-paths.conf").read_text(encoding="utf-8"), encoding="utf-8")
    assert "PATH VALIDATOR: ok" in run(home, "validate-paths.sh", who="ann").stderr
    memory(home, ".mind-data/world")
    set_up(home, "../shared/world")
    assert "STRAY .mind-data/world/ AT REPO ROOT" in run(home, "validate-paths.sh", who="ann").stderr


def test_a_memory_behind_a_link_is_one(home, tmp_path):
    memory(tmp_path, "drive/knowledge", "drive/strategies", "drive/theirs")
    try:
        (home / "world").symlink_to(tmp_path / "drive" / "knowledge", target_is_directory=True)
        (home / "meta").symlink_to(tmp_path / "drive" / "strategies", target_is_directory=True)
        (home / ".mind-data").mkdir()
        (home / ".mind-data" / "world").symlink_to(tmp_path / "drive" / "theirs", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"no links here: {exc}")
    agent(home, "ann", "world", "meta", state="IDLE", mkdir=False)
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", mkdir=False)
    proc = run(home, "init-mind.sh", "ben", who="ben")
    assert proc.returncode == 1 and proc.stderr.count("NOT IN USE") == 2, proc.stdout + proc.stderr
    assert f"In use is {(home / '.mind-data' / 'world').as_posix()}\n" in proc.stderr, proc.stderr  # and not: which holds nothing


def test_an_agents_folder_is_no_stray_when_its_line_lacks_the_quotes(tmp_path):
    """So the interview has written it until now. bash reads nothing there, and the agent's memory would have to go."""
    home = project(tmp_path / "My Projects" / "mind")
    agent(home, "ann", "world", "meta", state="IDLE", quote="")
    memory(home, "world", "meta")
    seen = run(home, "validate-paths.sh", who="ann").stderr
    assert not NAMED_BY_NOBODY.search(seen) and "NOT CONFIGURED" in seen, seen


def moved(home, under, since=""):
    """A project whose settings name its memory in full, and then its folder gets another name."""
    agent(home, "ann", under + "world", under + "meta", state="IDLE")
    set_up(home, under + "world", under + "meta")
    if under:
        shutil.copy(home / "agents" / "ann" / "local-paths.conf", home / ".mind-data" / ".env.local")
    now = home.rename(home.with_name("another name"))
    if since == "a start has left its line there":  # start-state-writes.sh does, before anybody looks
        memory(home, under + "world/telemetry")
    elif since == "an older release has begun another memory there":
        set_up(home, under + "world", under + "meta")
    return now


@pytest.mark.parametrize("since, there", [
    ("", "is not there"), ("a start has left its line there", "holds none"), ("an older release has begun another memory there", "holds another one")])
@pytest.mark.parametrize("under", ["", ".mind-data/"], ids=["beside core/", "in .mind-data/"])
def test_a_memory_that_moved_with_its_project_is_found_again(any_home, under, since, there):
    """It was called a stray, with a command that puts it away, and the setup made an empty one at the old place."""
    home = moved(any_home, under, since)
    texts = [run(home, "validate-paths.sh", who="ann").stderr]
    if there != "holds another one":
        proc = run(home, "init-mind.sh", "ann", who="ann")
        assert proc.returncode == 1 and "ran init-" not in proc.stdout, proc.stdout + proc.stderr
        texts.append(proc.stderr)
    for text in texts:
        assert text.count("MEMORY OUT OF SIGHT?") == 2 and f"world) {there}." in text and "STRAY" not in text, text
        assert text.index("Leave it where it is, and ask the user which memory is theirs") < text.index("WORLD_PATH=\"") < text.index("\n    mv "), text
        lines = re.findall(r"^ +((?:WORLD|META)_PATH=.*)$", text, re.M)
        assert len(lines) == 2 and ("into .mind-data/.env.local" in text) == bool(under), text
    for file in (home / "agents" / "ann" / "local-paths.conf", *([home / ".mind-data" / ".env.local"] if under else [])):
        file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    seen = run(home, "validate-paths.sh", who="ann").stderr
    assert "PATH VALIDATOR: ok" in seen and f"/another name/{under}world\n" in seen, seen
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr


@pytest.mark.parametrize("under", ["", ".mind-data/"], ids=["beside core/", "in .mind-data/"])
def test_a_memory_that_moved_can_be_put_away_for_an_empty_one(any_home, under):
    home = moved(any_home, under)
    commands = re.findall(r"^ +(mv .*)$", run(home, "init-mind.sh", "ann", who="ann").stderr, re.M)
    assert len(commands) == 2, commands
    for command in commands:
        assert not refused(home, command, "ann"), command
        assert subprocess.run([BASH, "-c", command], cwd=str(home), timeout=60).returncode == 0, command
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr
    assert len(list(home.parent.glob("another name-*-set-aside/a-lesson.md"))) == 2


def test_a_memory_that_was_moved_by_hand_into_the_project_is_found(home):
    """`mv ../old/world/* world/` leaves .initialized behind, and the settings still name the old place."""
    agent(home, "ann", "../old/world", "../old/meta", state="IDLE")
    set_up(home, "world", "meta")
    for kind in ("world", "meta"):
        (home / "../old" / kind / ".initialized").write_text("", encoding="utf-8")
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.returncode == 1 and "ran init-" not in proc.stdout, proc.stdout + proc.stderr


@pytest.mark.parametrize("in_env, in_file", [("local", "=own-cloud"), ("own-cloud", "=local"), (None, "=own-cloud  # the folders here are a cache"), (None, " = Own-Cloud\r")])
@pytest.mark.parametrize("here", ["a memory", "files"])
@pytest.mark.parametrize("root", ["a memory", "files", "nothing", "not there"])
def test_what_is_said_about_a_folder_that_nobody_reads(home, monkeypatch, root, here, in_env, in_file):
    """Files are copied only into a memory, a memory is put away only when the user has chosen the other one, and the
    setup is stopped only where a second one would begin."""
    agent(home, "ann", "../drive/world", "../drive/meta", state="IDLE", mkdir=root != "not there")
    for folder, holds in (("", here), ("../drive/", root)):
        if holds in ("a memory", "files"):
            (set_up if holds == "a memory" else memory)(home, folder + "world", folder + "meta")
    (home / ".env.local").write_bytes(f"STORAGE_BACKEND=local\nSTORAGE_BACKEND{in_file}\n# STORAGE_BACKEND=local\n".encode())
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    env = {"STORAGE_BACKEND": in_env} if in_env else {}
    seen = run(home, "validate-paths.sh", who="ann", **env).stderr
    out_of_sight = here == "a memory" and in_env == "local"
    said = "MEMORY OUT OF SIGHT?" if out_of_sight else "STRAY" if (here, root) == ("files", "a memory") else "NOT READ"
    for words in ("MEMORY OUT OF SIGHT?", "STRAY", "NOT READ"):
        assert seen.count(words) == (2 if words == said else 0), seen
    assert ("copy the files" in seen) == (said == "STRAY"), seen
    assert len(re.findall(r"^ +mv ", seen, re.M)) == (0 if said == "NOT READ" else 2), seen
    assert said == "STRAY" or "ask the user" in seen.partition("\n    mv ")[0], seen
    stops = here == "a memory" and root != "a memory" and in_env != "own-cloud"
    agent(home, "ben", "../drive/world", "../drive/meta", mkdir=False)
    for who in ("ann", "ben"):  # for a new agent the setup asks also when there is a memory at the root
        proc = run(home, "init-mind.sh", who, who=who, **env)
        assert (proc.returncode, proc.stdout.count("ran init-")) == ((1, 0) if stops else (0, 3)), (who, proc.stdout + proc.stderr)
        if stops and not in_env:  # init-world.sh asks the environment for exactly this word, and else fetches nothing
            command = re.search(r"^ +(set -a; .*)$", proc.stderr, re.M).group(1)
            assert "OUT OF SIGHT" not in proc.stderr and command.endswith("init-mind.sh " + who), proc.stderr
            (home / "again.sh").write_text(command + "\n", encoding="utf-8", newline="\n")
            proc = run(home, "../../again.sh", who=who)
            leads_out = "=own-cloud" in in_file
            assert (proc.returncode, proc.stdout.count("ran init-")) == ((0, 3) if leads_out else (1, 0)), (who, proc.stdout + proc.stderr)
            assert run(home, "init-mind.sh", who, who=who, STORAGE_BACKEND="Own-Cloud").returncode == 1


def test_a_meta_that_is_out_of_sight_alone_is_found_too(home):
    """Somebody has corrected one of the two lines."""
    agent(home, "ann", "world", "../old name/meta", state="IDLE", mkdir=False)
    set_up(home, "world", "meta")
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.returncode == 1 and "ran init-" not in proc.stdout, proc.stdout + proc.stderr
    assert re.findall(r"^ +((?:WORLD|META)_PATH=.*)$", proc.stderr, re.M) == [f'META_PATH="{(home / "meta").as_posix()}"'], proc.stderr


@pytest.mark.parametrize("left_behind, there", [("", True), (".initialized", True), ("a whole copy", True), ("a-page.md", True), ("a-page.md", False)])
def test_control_no_setup_is_stopped_without_need(home, left_behind, there):
    """The memory was moved by hand, and `mv world/* ../shared/world/` leaves .initialized behind. Or it was copied. Or the
    folder is the project's own."""
    agent(home, "ann", "../shared/world", "../shared/meta", state="IDLE")
    for kind in ("world", "meta"):
        if there:
            set_up(home, "../shared/" + kind)
            (home / "../shared" / kind / ".initialized").unlink()
        if left_behind == "a whole copy":
            set_up(home, kind)
        elif left_behind:
            (home / kind).mkdir()
            (home / kind / left_behind).write_text("", encoding="utf-8")
    for name in (".initialized", "knowledge/tree/_tree.yaml"):  # and the project itself is none of the folders
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text("", encoding="utf-8")
    agent(home, "ben", "../shared/world", "../shared/meta", mkdir=False)
    for who in ("ann", "ben"):  # for a new agent the setup asks also when there is a memory at the root
        proc = run(home, "init-mind.sh", who, who=who)
        assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, (who, proc.stdout + proc.stderr)


def test_a_folder_that_has_the_memory_in_it_is_no_stray(home):
    agent(home, "ann", "world/main", "meta/main", state="IDLE")
    memory(home, "world/main", "meta/main")
    seen = run(home, "validate-paths.sh", who="ann").stderr
    assert "PATH VALIDATOR: ok" in seen, seen


@pytest.mark.parametrize("quote", ['"', ""])
def test_a_conf_from_a_windows_editor_names_the_memory_too(any_home, quote):
    home = any_home
    agent(home, "ann", "world", "meta", state="IDLE", quote=quote)
    memory(home, "world", "meta")
    conf = home / "agents" / "ann" / "local-paths.conf"
    conf.write_bytes(conf.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    seen = run(home, "validate-paths.sh", who="ann").stderr
    assert not NAMED_BY_NOBODY.search(seen), seen


@pytest.mark.parametrize("command", ["mkdir -p", "touch", "tee"])
@pytest.mark.parametrize("quote", ['"', "'"])
def test_an_agent_can_make_a_folder_in_a_memory_whose_path_has_a_space(home, tmp_path, command, quote):
    """The hook cut the path at the space, and refused it: what stands in quotes belongs to one word."""
    drive = (tmp_path / "My Drive").as_posix()
    agent(home, "ann", drive + "/world", drive + "/meta", state="IDLE")
    memory(home, drive + "/world/knowledge")
    assert not refused(home, f"{command} {quote}{drive}/world/knowledge/a page{quote}", "ann")
    assert not refused(home, f"{command} {quote}{drive}{quote}/world/knowledge/x {quote}{drive}/world/knowledge/a{quote}-page", "ann")
    assert refused(home, f"{command} {quote}{drive}/elsewhere/a page{quote}", "ann")
    assert refused(home, f"{command} {quote}{drive}{quote}/elsewhere/x", "ann")
    for path in ('"$WORLD_PATH"/knowledge/x', '"$HOME"/work', '"${d}"/f'):  # what they stand for the hook can't know
        assert not refused(home, f"{command} {path}", "ann"), path


@pytest.mark.parametrize("command", ["mkdir -p", "touch", "tee"])
def test_an_apostrophe_in_a_path_belongs_to_its_name(home, tmp_path, command):
    drive = (tmp_path / "Ann's Drive").as_posix()
    agent(home, "ann", drive + "/world", drive + "/meta", state="IDLE")
    memory(home, drive + "/world/knowledge")
    assert not refused(home, f'{command} "{drive}/world/knowledge/it\'s a page"', "ann")
    assert refused(home, f'{command} "{drive}/elsewhere/it\'s a page"', "ann")


def test_beside_a_project_that_is_a_disk_of_its_own_nothing_is_put_away(home, tmp_path):
    """In a container that is /workspace, and what lies beside it is gone with the container."""
    agent(home, "ann", "../shared/world", "../shared/meta", state="IDLE")
    memory(home, "world")
    set_up(home, "meta", "../shared/world")
    (home / "asks.sh").write_text('stat() { case "$3" in */..) echo 2 ;; *) echo 1 ;; esac; }\nexport -f stat\nbash core/scripts/validate-paths.sh\n',
                                  encoding="utf-8", newline="\n")
    seen = run(home, "../../asks.sh", who="ann").stderr
    assert "STRAY world/" in seen and "MEMORY OUT OF SIGHT? No agent reads meta/" in seen, seen
    assert seen.count("Ask the user for a place that lasts") == 2 and not re.search(r"^ +mv ", seen, re.M), seen
