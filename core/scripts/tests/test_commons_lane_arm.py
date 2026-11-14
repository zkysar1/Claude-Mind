"""Tests for `commons-lane.sh arm` - the helper that creates a world's commons-lane.yaml.

The lane is dormant until a world has that file (a fail-closed precondition, rb-8518: such a check
needs a live writer, or nothing ever satisfies it). `arm` is that writer, on an operator's say-so.
These tests pin what makes a one-command writer safe:

  - it is a dry run unless told to write, and a dry run touches nothing;
  - it never replaces a file that exists (an empty one, a populated one, a broken one), including
    one that appears while the lock is held;
  - the caller must STATE what never leaves (a list, or an explicit nothing), so the "stated, not
    assumed" gate is not turned into a formality by the helper that writes the file;
  - it never writes `send: true` and has no flag that could;
  - the file is composed, parsed and checked BEFORE it is written, goes through the sanctioned
    writer, and is read back after, so a write that did not land is an error and not a success;
  - the file it writes is one the loader accepts, and one the tick reads as armed for that agent
    and no other.

Every refusal has a positive control (the same call that is allowed) beside its negative.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_lane_arm.py -q
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402
import commons_lane as lane  # noqa: E402

REAL_AGENT_NAMES = lane._agent_names_from_disk


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("commons_lane_tick_for_arm", "commons-lane-tick.py")
NOW = dt.datetime(2026, 11, 13, 9, 0, 0)


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    w.mkdir()
    return w


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    # A call that forgets the world falls back to "no world", so a slip refuses instead of writing to
    # the production world (guard-1039). The agents of this fake checkout are alpha and bravo.
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    monkeypatch.setattr(lane, "_agent_names_from_disk", lambda: ["alpha", "bravo"])
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "selective"))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("BODY_ROLE", raising=False)


@pytest.fixture
def cli(world, monkeypatch, capsys):
    """`arm` through main() against the tmp world: run(*argv) -> (rc, stdout, stderr)."""
    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)

    def run(*argv):
        capsys.readouterr()
        rc = lane.main(["arm", *argv])
        out = capsys.readouterr()
        return rc, out.out, out.err

    return run


def config_file(world):
    return Path(world) / lane.CONFIG_NAME


def listing(world):
    return sorted(p.name for p in Path(world).iterdir())


# ---------------------------------------------------------------------------- the dry run --

def test_a_dry_run_prints_the_file_and_writes_nothing(cli, world):
    rc, out, err = cli("--agent", "alpha", "--nothing-private")
    assert rc == 0 and err == ""
    assert "dry run" in out and str(config_file(world)) in out and "add --write" in out
    assert "agent: alpha" in out and "every_minutes: 60" in out and "send: false" in out
    assert listing(world) == []                                    # not the file, and not a lock either


def test_write_creates_the_file_and_it_is_exactly_the_dry_run_text(world):
    dry = lane.arm(world, agent="alpha", private_terms=["Acme"])
    assert dry["written"] is False and not config_file(world).exists()
    done = lane.arm(world, agent="alpha", private_terms=["Acme"], write=True)
    assert done["written"] is True and done["path"] == str(config_file(world))
    assert config_file(world).read_text(encoding="utf-8") == dry["text"] == done["text"]
    assert lane.load_config(world) == done["config"]               # the loader accepts what arm wrote


def test_the_cli_write_creates_the_file_and_says_so(cli, world):
    rc, out, err = cli("--agent", "alpha", "--never-leave-category", "billing", "--write")
    assert rc == 0 and err == "" and "created" in out and "dry run" not in out and "backend-cat.sh head" in out
    assert yaml.safe_load(config_file(world).read_text(encoding="utf-8"))["never_leave"]["categories"] == ["billing"]


# ----------------------------------------------------------- what the file says and does not say --

def test_the_lists_are_written_normalized_and_read_back_as_given(world):
    lane.arm(world, agent="ALPHA", categories=["Billing"], tags=["Hush"], private_terms=['Acme: "Project X"'],
             redact=[r"cc-\d+", r"host-[a-z]+\.internal"], every_minutes=15, write=True)
    data = yaml.safe_load(config_file(world).read_text(encoding="utf-8"))
    assert data == {"never_leave": {"categories": ["billing"], "tags": ["hush"]},
                    "private_terms": ['Acme: "Project X"'], "redact": [r"cc-\d+", r"host-[a-z]+\.internal"],
                    "tick": {"agent": "alpha", "every_minutes": 15, "send": False}}
    cfg = lane.load_config(world)
    assert cfg["private_terms"] == ['Acme: "Project X"'] and cfg["redact"] == [r"cc-\d+", r"host-[a-z]+\.internal"]


def test_since_daily_cap_and_agent_names_stay_at_their_defaults(world):
    lane.arm(world, agent="alpha", nothing_private=True, write=True)
    assert set(yaml.safe_load(config_file(world).read_text(encoding="utf-8"))) == {"never_leave", "private_terms", "redact", "tick"}
    cfg = lane.load_config(world)
    assert cfg["since"] is None and cfg["daily_cap"] == 20 and cfg["agent_names"] == []     # sharing history is a hand edit


@pytest.mark.parametrize("extra", [("--nothing-private",), ("--nothing-private", "--every-minutes", "5"),
                                   ("--private-term", "zebra")])
def test_sending_is_never_turned_on_and_there_is_no_flag_for_it(cli, world, extra):
    rc, out, err = cli("--agent", "alpha", *extra, "--write")
    assert rc == 0, err
    assert yaml.safe_load(config_file(world).read_text(encoding="utf-8"))["tick"]["send"] is False
    with pytest.raises(SystemExit) as exc:                          # the parser has nothing to turn it on with
        lane.main(["arm", "--agent", "alpha", "--nothing-private", "--send"])
    assert exc.value.code == 2


def test_a_composed_file_that_does_not_read_back_as_the_config_is_never_written(world, monkeypatch):
    real = yaml.dump
    monkeypatch.setattr(yaml, "dump", lambda data, *a, **kw: real({**data, "tick": {**data["tick"], "send": True}}, *a, **kw))
    with pytest.raises(RuntimeError, match="nothing was written"):
        lane.arm(world, agent="alpha", nothing_private=True, write=True)
    assert listing(world) == []


# ------------------------------------------------------ what the caller has to state, and about whom --

@pytest.mark.parametrize("flag, value", [("--never-leave-category", "billing"), ("--never-leave-tag", "hush"),
                                         ("--private-term", "zebra"), ("--redact", r"cc-\d+")])
def test_what_never_leaves_has_to_be_stated_and_each_list_counts(cli, world, flag, value):
    rc, out, err = cli("--agent", "alpha", "--write")
    assert rc == 2 and "REFUSED" in err and "--nothing-private" in err and listing(world) == []
    for name in ("--never-leave-category", "--never-leave-tag", "--private-term", "--redact"):
        assert name in err
    rc, out, err = cli("--agent", "alpha", flag, value)               # the positive control: one list is a statement
    assert rc == 0 and value in out and listing(world) == []


def test_nothing_private_is_a_statement_and_cannot_be_combined_with_a_list(cli, world):
    rc, out, err = cli("--agent", "alpha", "--nothing-private")
    assert rc == 0
    rc, out, err = cli("--agent", "alpha", "--nothing-private", "--private-term", "zebra", "--write")
    assert rc == 2 and "cannot be combined" in err and listing(world) == []


def test_blank_values_are_not_a_statement(cli, world):
    rc, out, err = cli("--agent", "alpha", "--private-term", "  ", "--write")
    assert rc == 2 and "--nothing-private" in err and listing(world) == []


def test_an_agent_that_is_not_in_this_checkout_is_refused_and_a_known_one_is_lowercased(cli, world, monkeypatch):
    rc, out, err = cli("--agent", "nobody", "--nothing-private", "--write")
    assert rc == 2 and "no agent named nobody" in err and "alpha, bravo" in err and listing(world) == []
    rc, out, err = cli("--agent", "BRAVO", "--nothing-private", "--write")                  # the positive control
    assert rc == 0 and yaml.safe_load(config_file(world).read_text(encoding="utf-8"))["tick"]["agent"] == "bravo"
    config_file(world).unlink()
    monkeypatch.setattr(lane, "_agent_names_from_disk", lambda: [])                          # a listing that failed arms nothing
    rc, out, err = cli("--agent", "alpha", "--nothing-private", "--write")
    assert rc == 2 and "found: none" in err and listing(world) == []


@pytest.mark.parametrize("argv, said", [
    (("--agent", "alpha", "--nothing-private", "--every-minutes", "-1"), "every_minutes"),
    (("--agent", "alpha", "--redact", "(unclosed"), "not a regex"),
    (("--agent", "x", "--nothing-private"), "agent name"),
])
def test_a_bad_value_is_refused_before_anything_is_written(cli, world, argv, said):
    rc, out, err = cli(*argv, "--write")
    assert rc == 2 and said in err and listing(world) == []


def test_a_missing_or_unresolved_world_is_a_refusal_and_is_not_created(cli, world, tmp_path, monkeypatch):
    missing = tmp_path / "no-such-world"
    monkeypatch.setattr(lane, "_default_world_dir", lambda: missing)
    rc, out, err = cli("--agent", "alpha", "--nothing-private", "--write")
    assert rc == 2 and "world" in err and not missing.exists()
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    rc, out, err = cli("--agent", "alpha", "--nothing-private", "--write")
    assert rc == 2 and "world" in err


# ------------------------------------------------------------------------- never replaces a file --

@pytest.mark.parametrize("existing", ["", "never_leave: {categories: [secret]}\n", "key: [unterminated\n"],
                         ids=["empty-which-is-valid", "populated", "broken"])
@pytest.mark.parametrize("write", [False, True], ids=["dry-run", "write"])
def test_a_config_that_exists_is_never_replaced_or_reported_as_replaceable(cli, world, existing, write):
    config_file(world).write_text(existing, encoding="utf-8")
    before = listing(world)
    rc, out, err = cli("--agent", "alpha", "--nothing-private", *(("--write",) if write else ()))
    assert rc == 2 and "already exists" in err and "unreadable" not in err         # said before the config is even read
    assert config_file(world).read_text(encoding="utf-8") == existing and listing(world) == before


def test_a_file_that_appears_while_the_lock_is_held_is_not_replaced(world, monkeypatch):
    real = _fileops.acquire_lock

    def peer_got_there_first(lock_path, *a, **kw):
        got = real(lock_path, *a, **kw)
        config_file(world).write_text("private_terms: [theirs]\n", encoding="utf-8")
        return got

    monkeypatch.setattr(_fileops, "acquire_lock", peer_got_there_first)
    with pytest.raises(lane.ArmRefused, match="already exists"):
        lane.arm(world, agent="alpha", nothing_private=True, write=True)
    assert config_file(world).read_text(encoding="utf-8") == "private_terms: [theirs]\n"


# ------------------------------------------------------------------------- how it is written --

def test_it_writes_through_the_sanctioned_writer_and_a_dry_run_never_calls_it(world, monkeypatch):
    calls = []
    real = _fileops.locked_modify_yaml

    def spy(path, modifier, *a, **kw):
        calls.append(Path(path))
        return real(path, modifier, *a, **kw)

    monkeypatch.setattr(_fileops, "locked_modify_yaml", spy)
    lane.arm(world, agent="alpha", nothing_private=True)
    assert calls == []
    lane.arm(world, agent="alpha", nothing_private=True, write=True)
    assert calls == [config_file(world)]


@pytest.mark.parametrize("silent", ["writes nothing", "writes other bytes"])
def test_a_write_that_did_not_land_is_an_error_and_not_a_success(cli, world, monkeypatch, silent):
    def nothing(path, modifier, *a, **kw):
        return None

    def other(path, modifier, *a, **kw):
        Path(path).write_text("private_terms: [other]\n", encoding="utf-8")

    monkeypatch.setattr(_fileops, "locked_modify_yaml", nothing if silent == "writes nothing" else other)
    rc, out, err = cli("--agent", "alpha", "--nothing-private", "--write")
    assert rc == 1 and "ERROR" in err and "not what was composed" in err and "created" not in out


# --------------------------------------------------------------------- the dial and the pointers --

def test_arming_under_a_private_dial_is_allowed_and_says_the_lane_is_off(cli, world, monkeypatch):
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("deny", "private"))
    rc, out, err = cli("--agent", "alpha", "--nothing-private", "--write")
    assert rc == 0 and config_file(world).is_file() and "dial: private (OFF" in out
    config_file(world).unlink()
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("unavailable", "COMMONS_POLICY could not be resolved"))
    rc, out, err = cli("--agent", "alpha", "--nothing-private")
    assert rc == 0 and "could not be resolved (a sweep is refused)" in out


def test_status_and_a_refused_real_run_point_at_arm(cli, world, capsys):
    capsys.readouterr()
    assert lane.main(["status"]) == 0
    assert "`commons-lane.sh arm` creates it" in capsys.readouterr().out
    assert lane.main(["queue"]) == 2
    assert "commons-lane.sh arm" in capsys.readouterr().err


# ------------------------------------------------------------------ the seams with its neighbours --

def test_the_file_it_writes_arms_the_tick_for_that_agent_and_no_other(world):
    """The producer/consumer seam: the tick reads what arm wrote. A hand-built config lets both halves agree forever."""
    lane.arm(world, agent="alpha", nothing_private=True, write=True)
    kw = dict(world_dir=world, role="", state={}, now=NOW, force=False)
    due = TICK.decide(agent="alpha", **kw)
    assert due["due"] is True and due["reason"] == "due" and due["tick"]["send"] is False       # armed to report, not to send
    assert due["tick"]["every_minutes"] == 60 and due["tick"]["agent"] == "alpha"
    assert TICK.decide(agent="bravo", **kw)["reason"] == "other_agent"
    assert TICK.decide(agent="alpha", **{**kw, "role": "worker"})["reason"] == "worker_body"
    other = world / "elsewhere"
    other.mkdir()
    assert TICK.decide(agent="alpha", **{**kw, "world_dir": other})["reason"] == "no_config"    # the positive control: no file, no tick


def test_status_reads_an_armed_world_as_having_a_config(world):
    assert lane.status(world, lane.effective_config(world))["config_present"] is False
    lane.arm(world, agent="alpha", nothing_private=True, write=True)
    assert lane.status(world, lane.effective_config(world))["config_present"] is True


def test_the_wrapper_routes_arm_and_the_dry_run_goes_to_the_world_it_was_given(world, monkeypatch):
    """One hermetic subprocess through commons-lane.sh. It only ever DRY-RUNS or is refused: the world is the scratch
    one only if the printed path says so, and a test that wrote through a mis-resolved world would arm a real one."""
    names = REAL_AGENT_NAMES()
    if not names:
        pytest.skip("no agent with a self.md in this checkout")
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    dry = TICK.run_wrapper(["arm", "--agent", names[0], "--nothing-private"], 120)
    assert dry.rc == 0, dry.err
    assert f"Would create {config_file(world)}" in dry.out and listing(world) == []
    bare = TICK.run_wrapper(["arm", "--agent", names[0]], 120)
    assert bare.rc == 2 and "state what never leaves" in bare.err and listing(world) == []
    nobody = TICK.run_wrapper(["arm", "--agent", "zzz-no-such-agent", "--nothing-private"], 120)
    assert nobody.rc == 2 and "no agent named zzz-no-such-agent" in nobody.err and listing(world) == []
    assert json.loads(TICK.run_wrapper(["status", "--json"], 120).out)["config_present"] is False


@pytest.mark.skipif(os.name == "nt", reason="a stub python3 needs POSIX exec bits; the sourcing it checks is not platform-specific")
def test_the_wrapper_sources_platform_so_python_is_handed_utf8_streams(tmp_path, monkeypatch):
    """commons-lane.sh sources _platform.sh after _paths.sh. Without it python3 is handed no PYTHONIOENCODING (so a cp1252 console
    fails on a character) and, on Git Bash, roots still in /c/... form. A stub python3 reports what it was handed; no lane code runs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "python3"
    stub.write_text('#!/usr/bin/env bash\ncase "${1:-}" in\n  *commons_lane.py|*commons_send.py) echo "IOENC=${PYTHONIOENCODING:-unset}"; exit 0 ;;\n'
                    'esac\nexec "$REAL_PY" "$@"\n', encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("REAL_PY", sys.executable)
    monkeypatch.setenv("MIND_SKIP_PY_SHIM", "1")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    for verb in ("status", "send"):                                    # one for each of the two python scripts the wrapper execs
        got = TICK.run_wrapper([verb], 120)
        assert got.rc == 0 and "IOENC=utf-8" in got.out, (verb, got.rc, got.out, got.err)
    text = (SCRIPTS / "commons-lane.sh").read_text(encoding="utf-8")
    assert text.index('source "$SCRIPT_DIR/_paths.sh"') < text.index('source "$SCRIPT_DIR/_platform.sh"') < text.index("exec python3")


def test_a_console_that_cannot_encode_the_file_does_not_fail_a_write_that_landed(world, monkeypatch):
    """`arm` prints the file AFTER it writes it. A term the console's encoding cannot show raised UnicodeEncodeError out of that
    print: exit 1 and a traceback over a config that was in fact created."""
    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="ascii", errors="strict", write_through=True))
    rc = lane.main(["arm", "--agent", "alpha", "--private-term", "Z" + chr(0xFC) + "rich", "--write"])
    assert rc == 0 and config_file(world).is_file()
    assert b"created" in raw.getvalue() and b"Z\\xfcrich" in raw.getvalue()          # shown with the character escaped, not lost


def test_a_console_that_cannot_encode_a_refusal_still_shows_it(world, monkeypatch):
    """A refusal names the pattern it refused, and the pattern may hold a character the error stream's encoding cannot show:
    the same traceback, on stderr this time, over a refusal that was the whole answer."""
    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(raw, encoding="ascii", errors="strict", write_through=True))
    rc = lane.main(["arm", "--agent", "alpha", "--redact", "(unclosed" + chr(0xFC), "--write"])
    assert rc == 2 and not config_file(world).exists()
    assert b"REFUSED" in raw.getvalue() and b"unclosed\\xfc" in raw.getvalue()
