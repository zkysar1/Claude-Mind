""" — residents lose writes to call shapes the skills leave implicit.

The daemon access logs of 16 fleet runs (g-374-150) held 31 rejected writes that never
re-landed. The refusal text named the problem every time, so the loss was the CALLER giving
up on a shape the skill never showed. Four families, one test section each:

  1. experience-add: the reflect-on-outcome call sites show `echo '<experience-json>'` and a
     field list, never a body. The daemon refuses a missing required field, a content_path
     whose file does not exist yet, and a content_path under temp/.
  2. evolution-log-append: skills put a `<today>` placeholder in single quotes (never
     expanded), name the call with no body, or show `echo '<json>'`. The wrapper now mends
     the date and refuses an empty body or two events in one call with a Usage line.
  3. experience-archive-goal: the call interpolates {goal.skill_name_slug}, a field no goal
     has, so every skill-less goal sent an empty --skill-slug (400 missing_param).
  4. fresh-world writes: the tree write endpoint answered a bare 404 tree_not_found and the
     journal store a bare 400 "Invalid session: 0" (both texts are the daemon's, so the
     corrective step lives there and reaches every wrapper that calls it); the merge-then-add
     pair that carried session 0 came from skill text naming `journal-merge.sh <session-num>`
     with no number. journal-append.sh also hid a refused index add behind `|| true`.

WHY A DAEMON AND NOT A STUB. Each contract here is a statement about what the daemon
ACCEPTS after the wrapper has done its part, so a stubbed `_runtime.sh` would test the
wrapper against my own guess of the daemon. DaemonFixture runs the real daemon in-process
over a temp world and meta; the REAL wrappers run as subprocesses with RT_DIR pointed at
it, so nothing here touches a governed store or the live daemon.

WHY THE SKILL TEXT IS EXECUTED. "The documented call lands" is only true if the documented
call is what runs. The evolution and experience sections therefore extract the call lines
from the SKILL.md files and run them through `bash -c`, instead of re-typing a body that
would test my retyping (guard-359, rb-6002).

DISCRIMINATION. Every positive control has a negative twin that reproduces the original
refusal on the same harness (a missing file, a temp/ path, an empty slug, two events in one
body, no tree), so a green run cannot be the harness accepting anything. The scripts
themselves were mutation-proven with mutation-partition-proof.sh (see the goal's closure).
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402

SKILLS = PROJECT_ROOT / ".claude" / "skills"


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------

@pytest.fixture()
def df(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    with DaemonFixture(world) as fixture:
        yield fixture


def _env(df, **extra):
    env = os.environ.copy()
    for key in ("MIND_SID", "BODY_ROLE", "BODY_WM_PATH"):
        env.pop(key, None)            # never the worker gate of the caller's own session
    env.update(
        RT_DIR=str(df.runtime_dir),
        MIND_AGENT=df.agent,
        STORAGE_BACKEND="local",
        MIND_WORLD=str(df.world),
        MIND_META=str(df.project_root / "meta"),
    )
    env.update(extra)
    return env


def _run(df, argv, stdin=None, **extra_env):
    return subprocess.run(
        argv, input=stdin, capture_output=True, text=True, cwd=str(PROJECT_ROOT),
        env=_env(df, **extra_env), timeout=120,
        stdin=None if stdin is not None else subprocess.DEVNULL,
    )


def _script(df, name, args=(), stdin=None, **extra_env):
    return _run(df, [BASH, str(CORE_SCRIPTS / name), *args], stdin, **extra_env)


def _shell(df, command, **extra_env):
    """Run one documented call line exactly as the skill prints it, from the repo root."""
    return _run(df, [BASH, "-c", command], None, **extra_env)


def _both(res):
    return (res.stdout or "") + (res.stderr or "")


def _utc_today():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def _jsonl(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _evolution_rows(df):
    return _jsonl(df.project_root / "meta" / "evolution-log.jsonl")


# ---------------------------------------------------------------------------
# 2. evolution-log-append.sh — the wrapper mends the date, refuses an unusable body
# ---------------------------------------------------------------------------

ABSENT = object()


def _event(date=ABSENT, event="probe", details="probe detail"):
    body = {"event": event, "details": details}
    if date is not ABSENT:
        body["date"] = date
    return json.dumps(body)


@pytest.mark.parametrize("date", [
    pytest.param(ABSENT, id="absent"),
    pytest.param(None, id="null"),
    pytest.param("", id="empty"),
    pytest.param("<today>", id="angle-today"),
    pytest.param("{today}", id="brace-today"),
    pytest.param("<date>", id="angle-date"),
    pytest.param("...", id="ellipsis"),
    pytest.param("$(date +%Y-%m-%d)", id="unexpanded-command-substitution"),
    pytest.param("`date +%F`", id="unexpanded-backticks"),
])
def test_a_missing_or_placeholder_date_is_filled_with_today(df, date):
    before = _utc_today()
    res = _script(df, "evolution-log-append.sh", stdin=_event(date))
    after = _utc_today()
    rows = _evolution_rows(df)
    assert res.returncode == 0, _both(res)
    assert len(rows) == 1, rows
    assert rows[0]["date"] in {before, after}, rows[0]
    assert (rows[0]["event"], rows[0]["details"]) == ("probe", "probe detail")


def test_a_real_date_is_kept_untouched(df):
    res = _script(df, "evolution-log-append.sh", stdin=_event("2026-01-02"))
    assert res.returncode == 0, _both(res)
    assert _evolution_rows(df)[0]["date"] == "2026-01-02"


def test_a_malformed_date_that_is_no_placeholder_still_gets_the_daemons_refusal(df):
    res = _script(df, "evolution-log-append.sh", stdin=_event("yesterday"))
    assert res.returncode == 1, _both(res)
    assert "Invalid date format" in _both(res)
    assert _evolution_rows(df) == []


def test_missing_details_is_still_refused_by_the_daemon_even_though_the_date_is_filled(df):
    res = _script(df, "evolution-log-append.sh", stdin=json.dumps({"event": "probe"}))
    assert res.returncode == 1, _both(res)
    assert "details" in _both(res)
    assert _evolution_rows(df) == []


@pytest.mark.parametrize("body", [
    pytest.param("", id="empty"),
    pytest.param("  \n\t\n", id="whitespace-only"),
])
def test_an_empty_body_prints_a_usage_line_and_exits_2(df, body):
    res = _script(df, "evolution-log-append.sh", stdin=body)
    assert res.returncode == 2, _both(res)
    assert "Usage:" in res.stderr and "empty body" in res.stderr, res.stderr
    assert _evolution_rows(df) == []


def test_two_events_in_one_body_print_a_usage_line_exit_2_and_write_neither(df):
    two = _event(event="first") + "\n" + _event(event="second")
    res = _script(df, "evolution-log-append.sh", stdin=two)
    assert res.returncode == 2, _both(res)
    assert "Usage:" in res.stderr and "ONE event" in res.stderr, res.stderr
    assert _evolution_rows(df) == [], "the first event must not slip through"


def test_a_body_that_is_not_json_reaches_the_daemons_refusal_not_the_usage_line(df):
    res = _script(df, "evolution-log-append.sh", stdin="this is not json")
    assert res.returncode == 1, _both(res)        # 1 = the daemon refused; 2 would be our Usage
    assert "Usage:" not in res.stderr
    assert _evolution_rows(df) == []


def test_help_states_that_date_is_optional(df):
    res = _script(df, "evolution-log-append.sh", args=["--help"])
    assert res.returncode == 0
    assert "defaults to today" in res.stderr


# --- the documented call lines -------------------------------------------------

EVOLUTION_CALL = re.compile(r"echo\s+'(?P<body>.*)'\s*\|\s*bash\s+core/scripts/evolution-log-append\.sh")
DOC_MENTION = re.compile(
    r"\*\*Calls\*\*|\|\s*Calls\s*\||terminal action|Return Protocol|Never end with|^\s*`evolution-log-append\.sh`")


def _skill_lines(pattern_text):
    """(skill, line-number-after-joining, text) for every line mentioning the script.

    Backslash-newline continuations are joined first, so a call written over two lines is
    ONE call line (aspirations-evolve prints one that way)."""
    out = []
    # A skill's text may live in files it Reads (reflect-maintain's modes, item 55; the spark
    # handlers, reflect-on-outcome's modes and create-aspiration's from-self phases, which the
    # LLM-reduction PRs moved out of those skills' SKILL.md).
    paths = [(path.parent.name, path) for path in sorted(SKILLS.glob("*/SKILL.md"))]
    paths += [("reflect-maintain", path) for path in
              sorted((PROJECT_ROOT / "core" / "config" / "reflect-maintain-modes").glob("*.md"))]
    paths += [("aspirations-spark", path) for path in
              sorted((PROJECT_ROOT / "core" / "config" / "spark-handlers").glob("*.md"))]
    paths += [("reflect-on-outcome", path) for path in
              sorted((PROJECT_ROOT / "core" / "config" / "reflect-modes").glob("outcome-*.md"))]
    paths += [("create-aspiration", PROJECT_ROOT / "core" / "config" / "create-aspiration-from-self-phases.md")]
    paths += [("aspirations-spark", PROJECT_ROOT / "core" / "config" / "spark-question-review.md")]  # item 486
    for skill, path in paths:
        text = re.sub(r"\\\n\s*", " ", path.read_text(encoding="utf-8"))
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if pattern_text in line:
                out.append((skill, i, line, lines))
    return out


# A call as any reader of the tree sees it: the wrapper run with bash, however its body arrives. The
# collector reads only bodies piped from echo, so a call that gets its body another way (a here-string,
# a heredoc, a file) counts here and not there, and the equality below names it.
ANY_CALL = re.compile(r"\bbash\s+(?:\S*/)?evolution-log-append\.sh")


def _calls_in_the_tree():
    """Every call in the skill and config texts, found without the collector's path list."""
    out = []
    for root in (SKILLS, PROJECT_ROOT / "core" / "config"):
        for path in sorted(root.rglob("*.md")):
            text = re.sub(r"\\\n\s*", " ", path.read_text(encoding="utf-8"))
            out += [(path.relative_to(PROJECT_ROOT).as_posix(), line.strip()[:110])
                    for line in text.splitlines() if ANY_CALL.search(line)]
    return out


def _evolution_call_lines():
    return [(skill, i, EVOLUTION_CALL.search(line).group(0))
            for skill, i, line, _ in _skill_lines("evolution-log-append") if EVOLUTION_CALL.search(line)]


def test_the_collector_sees_every_skill_this_goal_edited():
    skills = {skill for skill, _, _ in _evolution_call_lines()}
    for wanted in ("aspirations-consolidate", "aspirations-evolve", "aspirations-spark",
                   "reflect-maintain", "create-aspiration"):
        assert wanted in skills, "the collector found no call line in %s: %s" % (wanted, sorted(skills))
    # aspirations-state-update and reflect-tree-update no longer type the capability_unlock
    # body: capability-propagate.sh writes it (test_capability_propagate.py checks the body).
    for moved in ("aspirations-state-update", "reflect-tree-update"):
        text = (PROJECT_ROOT / ".claude" / "skills" / moved / "SKILL.md").read_text(encoding="utf-8")
        assert "capability-propagate.sh" in text, "%s names neither call" % moved


def test_each_moved_text_file_is_read_by_the_skill_it_is_counted_for():
    # _skill_lines credits a core/config file's call lines to a skill; that is only true while
    # the skill still tells its reader to load the file.
    for skill, loads in (("aspirations-spark", "core/config/spark-handlers/"),
                         ("reflect-on-outcome", "core/config/reflect-modes/outcome-"),
                         ("create-aspiration", "core/config/create-aspiration-from-self-phases.md"),
                         ("aspirations-spark", "core/config/spark-question-review.md")):
        assert loads in (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8"), (skill, loads)


def test_every_skill_line_that_calls_the_wrapper_names_a_body():
    """Each mention is a call line with a literal body, a documentation mention, or a lead-in
    whose body is the next command. The old shapes (`echo '<json>'`, `... with:` plus a field
    list, `via evolution-log-append.sh` with nothing after it) fit none of the three."""
    bad = []
    for skill, i, line, lines in _skill_lines("evolution-log-append"):
        if EVOLUTION_CALL.search(line):
            body = EVOLUTION_CALL.search(line).group("body")
            try:
                json.loads(body)
            except ValueError:
                if "'$" not in body and "$'" not in body:       # shell-interpolated pieces are checked by running them
                    bad.append("%s: body is not JSON: %s" % (skill, body[:80]))
            continue
        if DOC_MENTION.search(line):
            continue
        following = [x for x in lines[i + 1:i + 4] if x.strip() and not x.strip().startswith("```")]
        if line.rstrip().endswith(":") and following and EVOLUTION_CALL.search(following[0]):
            continue
        bad.append("%s: %s" % (skill, line.strip()[:110]))
    assert not bad, "call lines that name no body:\n  " + "\n  ".join(bad)


def test_every_documented_evolution_call_line_lands_through_the_wrapper(df):
    calls = _evolution_call_lines()
    # Not a fixed floor: call lines keep moving into scripts that write the row themselves. What must
    # hold is that the collector misses none that is left, wherever a later change puts it.
    in_tree = _calls_in_the_tree()
    assert calls and len(calls) == len(in_tree), "the collector sees %d of %d call lines; in the tree:\n  %s" % (
        len(calls), len(in_tree), "\n  ".join("%s: %s" % c for c in in_tree))
    env = dict(active_count="7", avg_completion="0.3", justification="because")   # interpolated by a few sites
    failures, before = [], 0
    today = {_utc_today()}
    for skill, i, command in calls:
        res = _shell(df, command, **env)
        rows = _evolution_rows(df)
        landed = res.returncode == 0 and len(rows) == before + 1
        if landed:
            row = rows[-1]
            landed = (re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("date", "")))
                      and row.get("event") and isinstance(row.get("details"), str) and row["details"])
        if not landed:
            failures.append("%s: rc=%s %s" % (skill, res.returncode, _both(res).strip()[:160]))
        before = len(rows)
    today.add(_utc_today())
    assert not failures, "documented calls that did not land:\n  " + "\n  ".join(failures)
    assert {r["date"] for r in _evolution_rows(df)} <= today, "a placeholder date reached the store"


# ---------------------------------------------------------------------------
# 1. experience-add — the reflect-on-outcome call sites show a body that lands
# ---------------------------------------------------------------------------

# Anchored to a line that STARTS with the echo: a commented-out call (a leading '#') is not a documented call.
EXPERIENCE_CALL = re.compile(r"(?m)^[ \t]*echo\s+'(?P<body>\{\"id\".*)'\s*\|\s*bash\s+core/scripts/experience-add\.sh")
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z_. -]*)\}")
FILL = {
    "hypothesis_id": "hyp-probe", "category": "framework", "key insight": "an insight",
    "goal.id": "g-001-01", "goal.category": "framework", "signals": "sig-a", "outcomes": "none",
}


def _reflect_on_outcome_experience_calls():
    # The skill routes to its mode files (core/config/reflect-modes/outcome-*.md), which
    # carry the Step 2.6b and Step 4 calls; read the skill and every mode file together.
    modes = [PROJECT_ROOT / "core" / "config" / "reflect-modes" / f"outcome-{m}.md"   # skill order
             for m in ("hypothesis-1", "hypothesis-2", "execution", "batch-micro")]
    text = "\n".join(f.read_text(encoding="utf-8")
                     for f in [SKILLS / "reflect-on-outcome" / "SKILL.md", *modes])
    return [m.group(0) for m in EXPERIENCE_CALL.finditer(text)]


def _instantiate(command):
    """Fill the skill's {placeholders} and <agent>, the way a caller would."""
    unknown = {name for name in PLACEHOLDER.findall(command) if name not in FILL}
    assert not unknown, "a placeholder this test cannot fill: %s" % sorted(unknown)
    return PLACEHOLDER.sub(lambda m: FILL[m.group(1)], command).replace("<agent>", "alpha")


def _body_of(command):
    return json.loads(EXPERIENCE_CALL.search(command).group("body"))


def test_reflect_on_outcome_names_the_experience_call_with_a_body():
    # Step 2.6b types its body. Execution reflection Step 4's body is built by
    # exec-reflection-record.py; the next test lands that body on the daemon.
    calls = _reflect_on_outcome_experience_calls()
    assert len(calls) == 1, "expected the Step 2.6b call, found %d" % len(calls)
    for command in calls:
        body = _body_of(_instantiate(command))
        assert {"id", "type", "category", "summary", "content_path"} <= set(body), body


def test_the_exec_reflection_script_body_lands_when_its_content_file_exists_first(df):
    import importlib.util
    spec = importlib.util.spec_from_file_location("exec_reflection_record", CORE_SCRIPTS / "exec-reflection-record.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    d = {"title": "probe", "category": "framework", "signals": ["sig-a"], "takeaway": "none"}
    body = mod.experience_body("g-001-01", d, "agents/alpha/experience/exp-exec-g-001-01.md")
    content = df.project_root / body["content_path"]
    content.parent.mkdir(parents=True, exist_ok=True)
    content.write_text(mod.render("g-001-01", d, "2026-12-20") + "x" * 120, encoding="utf-8")
    res = _shell(df, "echo '%s' | bash core/scripts/experience-add.sh" % json.dumps(body))
    assert res.returncode == 0, _both(res)
    assert json.loads(res.stdout)["id"] == "exp-exec-g-001-01"


def test_each_documented_experience_body_lands_when_its_content_file_exists_first(df):
    for command in _reflect_on_outcome_experience_calls():
        command = _instantiate(command)
        content = df.project_root / _body_of(command)["content_path"]
        content.parent.mkdir(parents=True, exist_ok=True)
        content.write_text("# trace\n" + "x" * 120, encoding="utf-8")        # the Write the skill puts FIRST
        res = _shell(df, command)
        assert res.returncode == 0, _both(res)
        assert json.loads(res.stdout)["id"] == _body_of(command)["id"]


def test_the_documented_body_is_refused_when_its_content_file_does_not_exist_yet(df):
    command = _instantiate(_reflect_on_outcome_experience_calls()[0])
    res = _shell(df, command)                                                 # no Write first
    assert res.returncode != 0
    assert "content_path file does not exist" in _both(res), _both(res)


def test_the_documented_body_is_refused_when_content_path_sits_under_temp(df):
    command = _instantiate(_reflect_on_outcome_experience_calls()[0])
    command = command.replace("agents/alpha/experience/", "agents/alpha/temp/")
    content = df.project_root / _body_of(command)["content_path"]
    content.parent.mkdir(parents=True, exist_ok=True)
    content.write_text("# trace\n" + "x" * 120, encoding="utf-8")            # the file EXISTS: temp/ is the refusal
    res = _shell(df, command)
    assert res.returncode != 0
    assert "must not be under a temp/ directory" in _both(res), _both(res)


def test_the_documented_body_is_refused_when_a_required_field_is_missing(df):
    command = _instantiate(_reflect_on_outcome_experience_calls()[0])
    command = command.replace('"summary":"Reflection on hyp-probe: an insight",', "")
    res = _shell(df, command)
    assert res.returncode != 0
    assert "Missing required fields" in _both(res) and "summary" in _both(res), _both(res)


# ---------------------------------------------------------------------------
# 3. experience-archive-goal — a goal with no skill resolves a slug
# ---------------------------------------------------------------------------

def _archive_block():
    text = (SKILLS / "aspirations-execute" / "SKILL.md").read_text(encoding="utf-8")
    start = text.index("## Phase 4.25")
    return text[start:text.index("## Phase 4.26", start)]


def test_phase_4_25_defines_a_slug_with_the_default_and_the_phantom_field_is_gone():
    block = _archive_block()
    # Both pins are anchored to line starts, so a line turned into a comment (a leading '#') no longer satisfies them.
    assert re.search(r'(?m)^skill_slug = <goal\.skill stripped of "/" and params> OR "aspirations-execute"$', block)
    assert re.search(r"(?m)^[ \t]+--goal \{goal\.id\} --skill-slug \{skill_slug\} \\$", block)
    assert "--skill-slug {goal.skill_name_slug}" not in block, "the call still interpolates the phantom field"


def _archive(df, slug):
    trace = df.project_root / "agents" / df.agent / "trace-g-001-01.md"
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_text("# trace of g-001-01\n" + "outcome " * 40, encoding="utf-8")
    return _script(df, "experience-archive-goal.sh",
                   args=["--goal", "g-001-01", "--skill-slug", slug, "--category", "framework",
                         "--summary", "a one-line summary that is long enough", "--trace-file", str(trace)],
                   stdin="{}")


def test_the_documented_call_for_a_goal_with_no_skill_lands_under_the_default_slug(df):
    res = _archive(df, "aspirations-execute")        # what the Phase 4.25 rule yields for a skill-less goal
    assert res.returncode == 0, _both(res)
    assert json.loads(res.stdout)["id"] == "exp-g-001-01-aspirations-execute"


def test_the_old_call_shape_for_that_goal_sent_an_empty_slug_and_was_refused(df):
    res = _archive(df, "")                           # {goal.skill_name_slug} for a skill-less goal
    assert res.returncode != 0
    assert "missing_param" in _both(res) and "skill_slug" in _both(res), _both(res)


# ---------------------------------------------------------------------------
# 4. fresh-world writes — name the corrective step, never seed the index here
# ---------------------------------------------------------------------------

def _seed_tree(df):
    tree = df.world / "knowledge" / "tree"
    tree.mkdir(parents=True, exist_ok=True)
    (tree / "_tree.yaml").write_text(
        "last_updated: '2026-11-11'\ntree_growth_log: []\nnodes:\n  root:\n    file: null\n    depth: 0\n"
        "    parent: null\n    children: []\n    child_count: 0\n    summary: root\n", encoding="utf-8")
    return tree / "_tree.yaml"


def test_a_tree_write_in_a_world_with_no_index_names_the_corrective_step(df):
    res = _script(df, "tree-update.sh", args=["--set", "root", "summary", "hello"])
    assert res.returncode == 1, _both(res)
    assert "tree_not_found" in res.stderr                      # the refusal keeps its code and its path
    assert "_tree.yaml not found at" in res.stderr
    assert "init-world.sh" in res.stderr and "/start" in res.stderr, res.stderr
    assert not (df.world / "knowledge" / "tree" / "_tree.yaml").exists(), \
        "the write path must never seed the index (guard-980: a blank index can overwrite a stored one)"


def test_the_same_tree_write_lands_once_the_world_has_its_index(df):
    tree = _seed_tree(df)
    res = _script(df, "tree-update.sh", args=["--set", "root", "summary", "hello"])
    assert res.returncode == 0, _both(res)
    assert "summary: hello" in tree.read_text(encoding="utf-8")


def test_the_corrective_step_is_not_attached_to_a_different_refusal(df):
    _seed_tree(df)
    res = _script(df, "tree-update.sh", args=["--set", "no-such-node", "summary", "x"])
    assert res.returncode == 1, _both(res)
    assert "init-world.sh" not in res.stderr, res.stderr


def _journal_run(df, agent_dir, args, **extra_env):
    return _script(df, "journal-append.sh",
                   args=["--goal", "g-001-01", "--outcome-class", "routine", "--summary", "probe", *args],
                   MIND_AGENT_DIR=str(agent_dir), **extra_env)


def _journal_rows(df):
    return _jsonl(df.project_root / "agents" / df.agent / "journal.jsonl")


@pytest.fixture()
def agent_dir(tmp_path):
    path = tmp_path / "agent-dir"
    path.mkdir()
    return path


def test_journal_append_indexes_under_session_1_when_the_session_reads_zero(df, agent_dir):
    res = _journal_run(df, agent_dir, ["--session", "0"])
    assert res.returncode == 0, _both(res)
    assert "not a positive integer" in res.stderr and "--session <N>" in res.stderr, res.stderr
    rows = _journal_rows(df)
    assert [r["session"] for r in rows] == [1], rows
    assert "session=1" in res.stdout


def test_journal_append_indexes_a_non_numeric_session_under_1_as_well(df, agent_dir):
    res = _journal_run(df, agent_dir, ["--session", "first"])
    assert res.returncode == 0, _both(res)
    assert "session 'first' is not a positive integer" in res.stderr, res.stderr
    assert [r["session"] for r in _journal_rows(df)] == [1]


def test_journal_append_leaves_a_valid_session_alone(df, agent_dir):
    res = _journal_run(df, agent_dir, ["--session", "5"])
    assert res.returncode == 0, _both(res)
    assert "not a positive integer" not in res.stderr
    assert [r["session"] for r in _journal_rows(df)] == [5]


def test_journal_append_reports_an_index_add_it_could_not_land(df, agent_dir, tmp_path):
    """The add used to be `>/dev/null 2>&1 || true`: a refusal vanished and the wrapper printed ok.

    The `bash` shim refuses journal-add.sh and passes every other call to the real bash. On Windows BASH is Git's
    bin/bash.exe, which puts /mingw64/bin and /usr/bin first on PATH, so the wrapper's nested `bash` never reached
    the shim (guard-4445). Git's usr/bin/bash.exe keeps PATH as given, with Git's usr/bin after the shim for the
    coreutils (rb-101630). The shim is LF and quotes BASH, whose Windows path has a space."""
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "bash").write_text(
        "#!/bin/sh\ncase \"$1\" in *journal-add.sh) echo '{\"error\":\"validation_failed\",\"message\":\"probe refusal\"}' >&2; exit 1;; esac\n"
        "exec '%s' \"$@\"\n" % Path(BASH).as_posix(), encoding="utf-8", newline="\n")
    (shim / "bash").chmod(0o755)
    bash, after_shim = BASH, []
    raw = Path(BASH).parent.parent / "usr" / "bin" / "bash.exe"
    if sys.platform == "win32" and raw.exists():
        bash, after_shim = str(raw), [str(raw.parent)]
    res = _run(df, [bash, str(CORE_SCRIPTS / "journal-append.sh"), "--goal", "g-001-01", "--outcome-class", "routine",
                    "--summary", "probe", "--session", "3"],
               MIND_AGENT_DIR=str(agent_dir), PATH=os.pathsep.join([str(shim), *after_shim, os.environ["PATH"]]))
    assert res.returncode == 0, _both(res)            # fail-open stays: the iteration must continue
    assert "journal index add failed for session 3" in res.stderr and "probe refusal" in res.stderr, res.stderr
    assert _journal_rows(df) == []


# --- the refusal a skill-driven call meets (reflect-on-outcome Step 5 names `journal-merge.sh <session-num>` and ---
# --- `journal-add.sh` with no number and no body, so the model sends what it read: 0 in a world with no session) ---

def _journal_add(df, session):
    body = {"session": session, "date": "2026-11-11"}          # journal_file is derived by the daemon
    return _script(df, "journal-add.sh", stdin=json.dumps(body))


def _journal_merge(df, session, goal):
    return _script(df, "journal-merge.sh", args=[str(session)], stdin=json.dumps({"goals_completed": [goal]}))


def test_the_journal_refusal_for_a_non_positive_session_names_the_number_to_send(df):
    res = _journal_add(df, 0)
    assert res.returncode != 0, _both(res)
    assert "Invalid session: 0 (must be a positive integer)" in _both(res)             # the rule stays as it was
    assert "A world's first session is 1" in _both(res) and "journal-merge" in _both(res), _both(res)
    assert _journal_rows(df) == []


def test_the_refusal_is_not_attached_to_a_valid_session(df):
    res = _journal_add(df, 4)
    assert res.returncode == 0, _both(res)
    assert [r["session"] for r in _journal_rows(df)] == [4]


def test_the_fresh_world_sequence_lands_both_writes_once_its_steps_are_followed(df):
    """The shape of the fresh-world run of , replayed on a scratch world: a tree write with no index,
    then a journal merge-then-add under session 0. Each refusal names its step, and taking the step lands it."""
    refused = _script(df, "tree-update.sh", args=["--set", "root", "summary", "hello"])
    assert refused.returncode == 1 and "init-world.sh" in refused.stderr, _both(refused)
    tree = _seed_tree(df)                                                  # what the step produces
    landed = _script(df, "tree-update.sh", args=["--set", "root", "summary", "hello"])
    assert landed.returncode == 0, _both(landed)
    assert "summary: hello" in tree.read_text(encoding="utf-8")

    assert _journal_merge(df, 0, "g-001-01").returncode != 0               # nothing to merge into: the designed probe
    refused = _journal_add(df, 0)
    assert refused.returncode != 0 and "A world's first session is 1" in _both(refused), _both(refused)
    assert _journal_rows(df) == []
    assert _journal_merge(df, 1, "g-001-01").returncode != 0               # the same pair, under the number it names
    assert _journal_add(df, 1).returncode == 0
    assert [r["session"] for r in _journal_rows(df)] == [1]
    merged = _journal_merge(df, 1, "g-001-02")
    assert merged.returncode == 0, _both(merged)
    assert _journal_rows(df)[0]["goals_completed"] == ["g-001-02"], _journal_rows(df)
