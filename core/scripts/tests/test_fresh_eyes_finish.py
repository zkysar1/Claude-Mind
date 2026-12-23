"""fresh-eyes-finish.py: the rituals' staging path and their four closing steps.

The three fresh-eyes rituals used to type the stamp, the read-back, the archive
move (with a Phase 4 timestamp re-typed hundreds of lines later) and the board
post by hand. These tests pin what the script took over: the steps run in order,
a failed step never skips a later one, the stamp's failure is the exit code, a
failed post never is, and the slot, tag and file name come from the ritual's
own aspirations.yaml block, where the cadence gate reads them.

Hermetic: every wrapper is an injected runner, and the agent dir is tmp_path.
No test launches record-tick, encode-readback or board-post.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
CONFIG = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"
sys.path.insert(0, str(SCRIPT_DIR))
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash")

BLOCKS = ["fresh_eyes_review", "fresh_eyes_program", "fresh_eyes_tree"]
NOW = datetime(2026, 12, 20, 9, 5, 7)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(SCRIPT_DIR / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fin():
    return _load("fresh_eyes_finish_under_test", "fresh-eyes-finish.py")


class Runner:
    """Records each call; answers (rc, stdout) per script name, default (0, "")."""

    def __init__(self, **answers):
        self.answers = {k.replace("_", "-") + ".sh": v for k, v in answers.items()}
        self.calls = []

    def __call__(self, argv, stdin=None):
        name = Path(argv[0]).name
        self.calls.append((name, list(argv[1:]), stdin))
        rc, out = self.answers.get(name, (0, ""))
        return rc, out, "" if rc == 0 else f"{name} said no"

    def names(self):
        return [c[0] for c in self.calls]


def _plain(script, *args):
    return [str(script), *args]


@pytest.fixture
def review(fin):
    return fin.load_block("fresh_eyes_review", CONFIG)


@pytest.fixture
def agent(tmp_path):
    (tmp_path / "temp").mkdir()
    return tmp_path


def _staged(fin, block, agent):
    path = agent / "temp" / fin.briefing_name(block, NOW)
    path.write_text("briefing", encoding="utf-8")
    return path


def test_failed_stamp_exits_1_and_every_later_step_still_runs(fin, review, agent):
    brief = _staged(fin, review, agent)
    run = Runner(fresh_eyes_record_tick=(1, ""))
    code, lines = fin.finish(review, str(brief), "S.", agent, run, _plain)
    assert code == 1
    assert run.names() == ["fresh-eyes-record-tick.sh", "encode-readback.sh", "board-post.sh"]
    assert lines[0].startswith("stamp: failed (rc=1"), lines
    assert lines[2].startswith("archive: ok"), lines
    assert (agent / "temp" / "drained" / brief.name).is_file() and not brief.exists()
    assert lines[3].startswith("post: ok"), lines


def test_drift_names_the_nodes_in_the_post_and_exits_3(fin, review, agent):
    out = "DRIFT           a/b.md\nIN-SYNC         c.md\nencode-readback: 2 node(s)\n"
    run = Runner(encode_readback=(3, out))
    code, lines = fin.finish(review, None, "Done.", agent, run, _plain)
    assert code == 3
    assert lines[1] == "readback: drift (a/b.md)", lines
    assert run.calls[2][2] == "Done. Drifted, not encoded: a/b.md.\n"


@pytest.mark.parametrize("rc", [4, 2, None])
def test_a_read_back_that_did_not_measure_exits_4(fin, review, agent, rc):
    code, lines = fin.finish(review, None, "S.", agent, Runner(encode_readback=(rc, "")), _plain)
    assert code == 4 and lines[1].startswith("readback: unverified"), lines


def test_a_failed_stamp_outranks_drift(fin, review, agent):
    run = Runner(fresh_eyes_record_tick=(1, ""), encode_readback=(3, "DRIFT x.md\n"))
    assert fin.finish(review, None, "S.", agent, run, _plain)[0] == 1


def test_a_failed_post_leaves_exit_0(fin, review, agent):
    brief = _staged(fin, review, agent)
    code, lines = fin.finish(review, str(brief), "S.", agent,
                             Runner(board_post=(1, "")), _plain)
    assert code == 0 and lines[3].startswith("post: failed (rc=1"), lines


def test_a_briefing_outside_the_agents_temp_is_refused_and_not_moved(fin, review, agent):
    outside = agent / fin.briefing_name(review, NOW)
    outside.write_text("b", encoding="utf-8")
    run = Runner()
    code, lines = fin.finish(review, str(outside), "S.", agent, run, _plain)
    assert lines[2].startswith("archive: refused") and outside.is_file(), lines
    assert code == 0 and len(run.calls) == 3


def test_a_briefing_whose_name_misses_the_glob_is_refused(fin, review, agent):
    other = agent / "temp" / "fresh-eyes-program-2026-12-20T09-05-07.md"
    other.write_text("b", encoding="utf-8")
    _, lines = fin.finish(review, str(other), "S.", agent, Runner(), _plain)
    assert lines[2].startswith("archive: refused") and other.is_file(), lines


def test_a_briefing_already_drained_is_never_overwritten(fin, review, agent):
    staged = _staged(fin, review, agent)
    drained = agent / "temp" / "drained" / staged.name
    drained.parent.mkdir()
    drained.write_text("an earlier briefing", encoding="utf-8")
    code, lines = fin.finish(review, str(staged), "S.", agent, Runner(), _plain)
    assert lines[2] == f"archive: failed ({drained} already exists)" and code == 0, lines
    assert staged.is_file() and drained.read_text(encoding="utf-8") == "an earlier briefing"


def test_a_missing_briefing_is_named(fin, review, agent):
    gone = agent / "temp" / fin.briefing_name(review, NOW)
    _, lines = fin.finish(review, str(gone), "S.", agent, Runner(), _plain)
    assert lines[2] == f"archive: missing {gone}", lines


def test_no_briefing_skips_only_the_archive(fin, review, agent):
    run = Runner()
    code, lines = fin.finish(review, None, "Fresh-eyes PROGRAM pre-pass: no_change.",
                             agent, run, _plain)
    assert code == 0 and lines[2] == "archive: skipped (no --briefing)", lines
    assert run.calls[2][2].startswith("Fresh-eyes PROGRAM pre-pass")


@pytest.mark.parametrize("block", BLOCKS)
def test_each_block_ticks_its_own_slot_and_posts_its_own_tag(fin, agent, block):
    """The gate reads `wm_slot` and looks for a post tagged `artifact_tag`."""
    cfg = fin.load_block(block, CONFIG)
    run = Runner()
    fin.finish(cfg, None, "S.", agent, run, _plain)
    assert run.calls[0][1] == [cfg["wm_slot"]]
    assert run.calls[2][1] == ["--channel", "general", "--type", "status",
                               "--tags", cfg["artifact_tag"]]


@pytest.mark.parametrize("block", BLOCKS)
def test_the_staged_name_is_one_the_cadence_gate_finds(fin, tmp_path, block):
    """The gate's auto-reconcile and staged-briefing checks glob `report_glob` and
    parse the trailing timestamp, so the staged name must satisfy both."""
    gate = _load("fresh_eyes_cadence_check_for_finish", "fresh-eyes-cadence-check.py")
    cfg = fin.load_block(block, CONFIG)
    name = fin.briefing_name(cfg, NOW)
    assert re.fullmatch(r"fresh-eyes-[a-z-]*\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.md", name)
    (tmp_path / name).write_text("b", encoding="utf-8")
    hit = gate.newest_reconcilable_report(tmp_path, cfg["report_glob"],
                                          NOW.timestamp() - 60)
    assert hit is not None and hit[0].name == name


def test_review_keeps_its_unsuffixed_file_name(fin):
    """report_glob `fresh-eyes-[0-9]*.md` keeps program/tree briefings out of the
    review's checks, so the review's file is NOT named after its tag."""
    cfg = fin.load_block("fresh_eyes_review", CONFIG)
    assert fin.briefing_name(cfg, NOW) == "fresh-eyes-2026-12-20T09-05-07.md"


def test_a_block_without_the_three_keys_is_refused(fin, tmp_path):
    cfg = tmp_path / "a.yaml"
    cfg.write_text("x:\n  wm_slot: s\n  artifact_tag: t\n", encoding="utf-8")
    with pytest.raises(ValueError, match="report_glob"):
        fin.load_block("x", cfg)
    with pytest.raises(ValueError, match="no block"):
        fin.load_block("y", cfg)


def _wrapper(*args, agent_dir):
    env = dict(os.environ, MIND_AGENT_DIR=str(agent_dir))
    return subprocess.run(bash_cmd(SCRIPT_DIR / "fresh-eyes-finish.sh", *args),
                          capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT))


def test_stage_prints_a_timestamped_path_in_temp_and_writes_no_file(tmp_path):
    r = _wrapper("stage", "--config-block", "fresh_eyes_tree", agent_dir=tmp_path)
    assert r.returncode == 0, r.stderr
    path = Path(r.stdout.strip())
    assert path.parent == tmp_path / "temp"
    assert re.fullmatch(r"fresh-eyes-tree-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.md", path.name)
    assert list((tmp_path / "temp").iterdir()) == []


@pytest.mark.parametrize("args", [
    ("finish", "--config-block", "no_such_block", "--summary", "x"),
    ("finish", "--config-block", "fresh_eyes_review", "--summary", "  "),
    ("finish", "--config-block", "fresh_eyes_review"),
    (),
])
def test_usage_errors_exit_2_before_any_step(tmp_path, args):
    r = _wrapper(*args, agent_dir=tmp_path)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "stamp:" not in r.stdout


def test_selftest_passes():
    r = subprocess.run([sys.executable, str(SCRIPT_DIR / "fresh-eyes-finish.py"), "--selftest"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "selftest: OK" in r.stdout, (r.stdout, r.stderr)


def test_wrapper_follows_the_repo_pattern():
    text = (SCRIPT_DIR / "fresh-eyes-finish.sh").read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/fresh-eyes-finish.py" "$@"'):
        assert line in text.splitlines(), line
    assert os.access(SCRIPT_DIR / "fresh-eyes-finish.sh", os.X_OK)


# ── stage --compose: the script copies self.md / program.md into the briefing ──
#
# The model used to retype the whole self.md (50-60 KB) into the briefing's Self
# section. compose copies the source in at one marker line. A staged briefing
# is the cadence gate's proof the ritual ran, so compose leaves either the whole
# briefing at the printed path or nothing.

SELF_MD = (b"---\nlast_updated: 2026-12-18\nrevision_id: self-x\n---\n\n# Self\n\n"
           b"I am alpha.\n\n```\nfenced\n```\n")
PROSE = "# Fresh-eyes review\n\nIntro.\n\n## Self snapshot\n\n{{SELF_BODY}}\n\nTail.\n"


@pytest.fixture
def composed(fin, review, agent):
    """compose(review) in a tmp agent dir; returns a callable taking overrides."""
    def go(prose=PROSE, source=SELF_MD, block_name="fresh_eyes_review", run=None,
           prose_path=None):
        src = agent / "self.md"
        if source is not None:
            src.write_bytes(source)
        p = prose_path or agent / "temp" / "scratch" / "sid" / "fresh-eyes-prose.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        if prose is not None:
            p.write_bytes(prose.encode("utf-8") if isinstance(prose, str) else prose)
        block = fin.load_block(block_name, CONFIG) if block_name in BLOCKS else review
        dest = agent / "temp" / fin.briefing_name(block, NOW)
        code, msg = fin.compose(block_name, block, p, src, dest, NOW, run or Runner())
        return code, msg, dest
    return go


def _temp_files(agent):
    return sorted(p.name for p in (agent / "temp").iterdir() if p.is_file())


def test_compose_puts_the_whole_self_md_byte_for_byte_at_the_marker(composed, agent):
    code, msg, dest = composed()
    assert code == 0, msg
    out = dest.read_bytes()
    header = (b"Current Self (last updated 2 days ago, 2026-12-18; 12 lines, "
              b"copied whole by stage --compose):")
    assert out == (b"# Fresh-eyes review\n\nIntro.\n\n## Self snapshot\n\n" + header
                   + b"\n\n````markdown\n" + SELF_MD + b"````\n\nTail.\n")
    assert _temp_files(agent) == [dest.name], "no temp file left beside the briefing"


def test_compose_keeps_crlf_bom_and_a_missing_final_newline_exact(composed):
    src = "\ufeff---\r\nlast_updated: 2026-12-19\r\n---\r\n# Self\r\nWe ``x``\r\nend".encode()
    code, msg, dest = composed(source=src)
    assert code == 0, msg
    out = dest.read_bytes()
    assert src in out and out.count(src) == 1
    assert b"last updated 1 day ago, 2026-12-19" in out
    assert b"\n```markdown\n" + src + b"\n```\n" in out, "a fence longer than any run in it"


def test_compose_program_dates_from_git_when_program_md_has_no_front_matter(fin, agent):
    block = fin.load_block("fresh_eyes_program", CONFIG)
    world = agent / "world"
    world.mkdir()
    (world / "program.md").write_bytes(b"# The Program\n\nDo good work.\n")
    prose = agent / "p.md"
    prose.write_text("# P\n\n{{PROGRAM_BODY}}\n", encoding="utf-8")
    run = Runner()
    run.answers["git"] = (0, "2026-12-01\n")
    dest = agent / "temp" / fin.briefing_name(block, NOW)
    code, msg = fin.compose("fresh_eyes_program", block, prose, world / "program.md",
                            dest, NOW, run)
    assert code == 0, msg
    assert run.calls == [("git", ["-C", str(world), "log", "-1", "--format=%ad",
                                  "--date=short", "--", "program.md"], None)]
    out = dest.read_bytes()
    assert out.startswith(b"# P\n\nCurrent Program, world/program.md (last updated 19 days ago,"
                          b" 2026-12-01; 3 lines, copied whole by stage --compose):\n\n```markdown\n"
                          b"# The Program\n\nDo good work.\n```\n")


def test_compose_survives_a_date_no_calendar_has(composed):
    """yaml raises ValueError, not YAMLError, on 2026-02-30."""
    src = b"---\nlast_updated: 2026-02-30\n---\n# Self\n"
    code, msg, dest = composed(source=src)
    assert code == 0, msg
    out = dest.read_bytes()
    assert b"(no last-updated date in its front matter; 4 lines," in out and src in out


def test_exit_2_is_corrected_once_and_exit_3_stops():
    """Exit 2 can be a fault in the model's own prose: stopping there threw the whole review away."""
    root = Path(__file__).resolve().parents[3]
    for name in ("fresh-eyes-review", "fresh-eyes-program"):
        text = (root / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        step = text[text.index("fresh-eyes-finish.sh stage --config-block"):]
        two, three = step.splitlines()[1:3]
        assert two.startswith("Exit 2 (nothing written)") and "run once more" in two
        assert three.startswith("Exit 3, or 2 again") and "stop the fire" in three


def test_compose_says_so_when_no_date_can_be_read(fin, agent):
    block = fin.load_block("fresh_eyes_program", CONFIG)
    (agent / "program.md").write_bytes(b"# The Program\n")
    prose = agent / "p.md"
    prose.write_text("{{PROGRAM_BODY}}", encoding="utf-8")
    run = Runner()
    run.answers["git"] = (128, "")
    dest = agent / "temp" / fin.briefing_name(block, NOW)
    assert fin.compose("fresh_eyes_program", block, prose, agent / "program.md",
                       dest, NOW, run) == (0, "")
    out = dest.read_bytes()
    assert b"(no last-updated date in its front matter or git log; 1 line," in out
    assert out.endswith(b"# The Program\n```"), "no newline added after a final marker line"


@pytest.mark.parametrize("source, why", [
    (None, "No such file"),
    (b"---\nlast_updated: 2026-12-18\n---\n\n  \n", "empty"),
    (b"", "empty"),
    (b"# Self\n\xff\xfe\n", "not UTF-8"),
])
def test_an_unreadable_or_empty_source_exits_3_and_writes_nothing(composed, agent, source, why):
    code, msg, dest = composed(source=source)
    assert code == 3 and why in msg and "nothing written" in msg, msg
    assert _temp_files(agent) == []


@pytest.mark.parametrize("program", [b"", b"---\nlast_updated: 2026-12-01\n---\n\n \n"])
def test_an_empty_program_md_is_staged_with_a_line_saying_so(fin, agent, program):
    """init-world.sh seeds program.md with `touch`, so a new world's Program is
    empty, and that is the Program most worth reviewing: stage, do not refuse."""
    block = fin.load_block("fresh_eyes_program", CONFIG)
    (agent / "program.md").write_bytes(program)
    prose = agent / "p.md"
    prose.write_text("# P\n\n{{PROGRAM_BODY}}\n\nObservations.\n", encoding="utf-8")
    run = Runner()
    dest = agent / "temp" / fin.briefing_name(block, NOW)
    assert fin.compose("fresh_eyes_program", block, prose, agent / "program.md",
                       dest, NOW, run) == (0, "")
    assert dest.read_bytes() == (b"# P\n\nCurrent Program, world/program.md (empty, 0 lines):\n\n"
                                 b"world/program.md is empty: there is no Program text yet.\n"
                                 b"\nObservations.\n")
    assert run.calls == [], "no age is read for an empty Program"
    assert _temp_files(agent) == [dest.name]


@pytest.mark.parametrize("program, why", [(None, "No such file"), (b"\xff\xfe# P\n", "not UTF-8")])
def test_a_missing_or_undecodable_program_md_still_exits_3(fin, agent, program, why):
    block = fin.load_block("fresh_eyes_program", CONFIG)
    if program is not None:
        (agent / "program.md").write_bytes(program)
    prose = agent / "p.md"
    prose.write_text("{{PROGRAM_BODY}}\n", encoding="utf-8")
    dest = agent / "temp" / fin.briefing_name(block, NOW)
    code, msg = fin.compose("fresh_eyes_program", block, prose, agent / "program.md",
                            dest, NOW, Runner())
    assert code == 3 and why in msg and "nothing written" in msg, msg
    assert _temp_files(agent) == []


def test_an_unconfigured_source_exits_3(fin, review, agent):
    prose = agent / "p.md"
    prose.write_text(PROSE, encoding="utf-8")
    dest = agent / "temp" / fin.briefing_name(review, NOW)
    code, msg = fin.compose("fresh_eyes_review", review, prose, None, dest, NOW, Runner())
    assert code == 3 and "not configured" in msg and _temp_files(agent) == []


@pytest.mark.parametrize("prose", [
    "# R\n\nno marker here\n",
    "{{SELF_BODY}}\n\n{{SELF_BODY}}\n",
    "> {{SELF_BODY}}\n",
    "{{PROGRAM_BODY}}\n",
    None,
    b"\xff{{SELF_BODY}}\n",
])
def test_a_prose_file_without_exactly_one_marker_line_exits_2(composed, agent, prose):
    code, msg, _ = composed(prose=prose)
    assert code == 2 and "nothing written" in msg, msg
    assert _temp_files(agent) == []


def test_the_tree_ritual_has_no_compose_source(composed, agent):
    code, msg, _ = composed(block_name="fresh_eyes_tree")
    assert code == 2 and "no --compose source" in msg and _temp_files(agent) == []


def test_a_prose_file_the_cadence_gate_would_count_is_refused(fin, composed, review, agent):
    inside = agent / "temp" / "fresh-eyes-2026-12-20T09-00-00.md"
    code, msg, _ = composed(prose_path=inside)
    assert code == 2 and "staged briefing" in msg, msg
    assert _temp_files(agent) == [inside.name], "nothing written beside it"


def test_the_scratch_prose_is_never_matched_by_report_glob_but_the_briefing_is(fin, composed,
                                                                                review, agent):
    gate = _load("fresh_eyes_cadence_check_for_compose", "fresh-eyes-cadence-check.py")
    code, msg, dest = composed()
    assert code == 0, msg
    temp = agent / "temp"
    assert [p.name for p in temp.rglob("*") if p.is_file()] != [dest.name], "the prose is there"
    assert [p.name for p in temp.glob(review["report_glob"])] == [dest.name]
    hit = gate.newest_reconcilable_report(temp, review["report_glob"], NOW.timestamp() - 60)
    assert hit is not None and hit[0].name == dest.name


def test_an_existing_briefing_is_never_overwritten(composed, agent, fin, review):
    dest = agent / "temp" / fin.briefing_name(review, NOW)
    dest.write_text("earlier", encoding="utf-8")
    code, msg, _ = composed()
    assert code == 3 and "already exists" in msg
    assert dest.read_text(encoding="utf-8") == "earlier" and _temp_files(agent) == [dest.name]


def test_a_failed_rename_leaves_no_file(fin, composed, agent, monkeypatch):
    def refuse(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(fin.os, "replace", refuse)
    code, msg, _ = composed()
    assert code == 3 and "disk full" in msg and "nothing written" in msg
    assert _temp_files(agent) == []


def test_a_read_back_that_differs_removes_the_briefing(fin, composed, agent, monkeypatch):
    real = fin.os.replace

    def corrupt(src, dst):
        real(src, dst)
        Path(dst).write_bytes(b"half a briefing")
    monkeypatch.setattr(fin.os, "replace", corrupt)
    code, msg, _ = composed()
    assert code == 3 and "read-back" in msg and "nothing written" in msg
    assert _temp_files(agent) == []


def test_stage_compose_through_the_wrapper_writes_and_prints_the_briefing(tmp_path):
    (tmp_path / "self.md").write_bytes(SELF_MD)
    prose = tmp_path / "temp" / "scratch" / "s1" / "prose.md"
    prose.parent.mkdir(parents=True)
    prose.write_text(PROSE, encoding="utf-8")
    r = _wrapper("stage", "--config-block", "fresh_eyes_review", "--compose", str(prose),
                 agent_dir=tmp_path)
    assert r.returncode == 0, r.stderr
    path = Path(r.stdout.strip())
    assert path.parent == tmp_path / "temp"
    assert re.fullmatch(r"fresh-eyes-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.md", path.name)
    assert SELF_MD in path.read_bytes() and b"{{SELF_BODY}}" not in path.read_bytes()


def test_stage_compose_program_reads_the_world_dir(tmp_path):
    world = tmp_path / "w"
    world.mkdir()
    (world / "program.md").write_bytes(b"---\nlast_updated: 2026-12-01\n---\n# Program\n")
    prose = tmp_path / "prose.md"
    prose.write_text("{{PROGRAM_BODY}}\n", encoding="utf-8")
    env = dict(os.environ, MIND_AGENT_DIR=str(tmp_path), MIND_WORLD=str(world))
    r = subprocess.run(bash_cmd(SCRIPT_DIR / "fresh-eyes-finish.sh", "stage", "--config-block",
                                "fresh_eyes_program", "--compose", str(prose)),
                       capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT))
    assert r.returncode == 0, r.stderr
    out = Path(r.stdout.strip()).read_bytes()
    assert out.endswith(b"```markdown\n---\nlast_updated: 2026-12-01\n---\n# Program\n```\n")


def test_stage_compose_stages_a_new_worlds_empty_program(tmp_path):
    world = tmp_path / "w"
    world.mkdir()
    (world / "program.md").write_bytes(b"")
    prose = tmp_path / "prose.md"
    prose.write_text("{{PROGRAM_BODY}}\n", encoding="utf-8")
    env = dict(os.environ, MIND_AGENT_DIR=str(tmp_path), MIND_WORLD=str(world))
    r = subprocess.run(bash_cmd(SCRIPT_DIR / "fresh-eyes-finish.sh", "stage", "--config-block",
                                "fresh_eyes_program", "--compose", str(prose)),
                       capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT))
    assert r.returncode == 0, r.stderr
    assert b"world/program.md is empty" in Path(r.stdout.strip()).read_bytes()


def test_stage_compose_with_no_self_md_exits_3_and_leaves_temp_empty(tmp_path):
    prose = tmp_path / "prose.md"
    prose.write_text(PROSE, encoding="utf-8")
    r = _wrapper("stage", "--config-block", "fresh_eyes_review", "--compose", str(prose),
                 agent_dir=tmp_path)
    assert r.returncode == 3 and "nothing written" in r.stderr, (r.stdout, r.stderr)
    assert r.stdout == "" and list((tmp_path / "temp").iterdir()) == []


@pytest.mark.parametrize("block, marker", [("fresh_eyes_review", "{{SELF_BODY}}"),
                                           ("fresh_eyes_program", "{{PROGRAM_BODY}}")])
def test_each_skill_template_holds_its_marker_and_stages_with_compose(fin, block, marker):
    skill = (PROJECT_ROOT / ".claude" / "skills" / block.replace("_", "-") / "SKILL.md"
             ).read_text(encoding="utf-8")
    assert fin.COMPOSE[block][0] == marker
    assert [ln for ln in skill.splitlines() if ln.strip() == marker] == [marker], \
        "the Phase 3 template carries the marker once, on a line of its own"
    assert re.search(r"^Bash: bash core/scripts/fresh-eyes-finish\.sh stage --config-block "
                     + block + r" --compose ", skill, re.MULTILINE)
    assert "full text — inline, no link" not in skill, "the hand-typed copy is gone"
