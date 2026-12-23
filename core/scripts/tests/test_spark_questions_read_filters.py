"""spark-questions-read.sh --category / --brief, and the spark step that uses them (item 379).

The convention documented `--category <cat>` but the wrapper refused it with exit 2,
so the spark step printed every active question in full and filtered by category by
eye. The wrapper now passes `--category <a,b,...>` (repeatable) and `--brief` to the
endpoint, refuses a missing or flag-like category value with exit 2 before any query,
and keeps today's exit 1 when the daemon refuses the read (an unknown category or an
unreadable store), so a failed read never prints [].

The wrapper runs in a throwaway project root beside the real _argv_strict.sh and a stub
_runtime.sh (the pattern of test_aspirations_query_unapplied_args.py): no daemon is
reached, and the stub's log shows the query that would have been sent.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2].parent
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
SPARK_SKILL = PROJECT_ROOT / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"
SEED = PROJECT_ROOT / "core" / "config" / "spark-questions.yaml"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

WRAPPER = "spark-questions-read.sh"

_STUB_RUNTIME = """#!/usr/bin/env bash
rt_url_encode() { printf '%s' "$1"; }
rt_call() {
    printf '%s\\n' "$*" >> "$SQ_STUB_LOG"
    if [ -n "${SQ_STUB_RC:-}" ]; then
        echo '{"error": "unknown_category"}' >&2
        return "$SQ_STUB_RC"
    fi
    printf '[]'
}
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub rt_no_daemon_error: $1" >&2; exit 1; }
"""


@pytest.fixture
def sandbox(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in (WRAPPER, "_argv_strict.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    with open(scripts / "_runtime.sh", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_STUB_RUNTIME)
    return scripts, tmp_path / "rt_call.log"


def _run(sandbox, *argv, rc=None):
    scripts, log = sandbox
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"  # guard-955
    env["SQ_STUB_LOG"] = log.as_posix()
    env.pop("SQ_STUB_RC", None)
    if rc is not None:
        env["SQ_STUB_RC"] = str(rc)
    return subprocess.run(bash_cmd(scripts / WRAPPER, *argv), capture_output=True,
                          text=True, input="", env=env, timeout=60)


def _queries(sandbox):
    log = sandbox[1]
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_active_brief_category_reach_the_query(sandbox):
    r = _run(sandbox, "--active", "--brief", "--category", "transfer,surprise")
    assert r.returncode == 0, r.stderr
    assert _queries(sandbox) == [
        "GET /v1/spark-questions/read --query category=transfer,surprise&active=1&brief=1"]


def test_repeated_category_flags_join_into_one_list(sandbox):
    r = _run(sandbox, "--active", "--category", "transfer", "--category", "surprise")
    assert r.returncode == 0, r.stderr
    assert _queries(sandbox) == [
        "GET /v1/spark-questions/read --query category=transfer,surprise&active=1"]


@pytest.mark.parametrize("argv", [
    ("--active", "--category"),             # value missing at the end of argv
    ("--active", "--category", ""),         # empty value
    ("--active", "--category", "--brief"),  # the next flag would be eaten as the value
])
def test_bad_category_value_exits_2_before_any_query(sandbox, argv):
    r = _run(sandbox, *argv)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "--category" in r.stderr
    assert _queries(sandbox) == []


def test_refused_read_exits_1_and_prints_no_list(sandbox):
    # The endpoint answers an unknown category or an unreadable store with a 4xx/5xx,
    # which rt_call returns as rc 2; the wrapper must exit 1 with nothing on stdout.
    r = _run(sandbox, "--active", "--brief", "--category", "nope", rc=2)
    assert r.returncode == 1
    assert r.stdout == ""
    assert "unknown_category" in r.stderr


def test_help_and_refusal_name_the_new_flags(sandbox):
    assert "--category <a,b,...> | --brief" in _run(sandbox, "--help").stdout
    r = _run(sandbox, "--nonexistent-flag")
    assert r.returncode == 2
    assert "--category <a,b,...> | --brief" in r.stderr


def _routine_block():
    text = SPARK_SKILL.read_text(encoding="utf-8")
    start = text.index('IF outcome_class == "routine_spark":')
    return text[start:text.index("RETURN  # Skip full spark evaluation", start)]


def test_spark_routine_step_lets_the_script_filter():
    block = _routine_block()
    assert "--active --brief --category <routine_categories, comma-joined>" in block
    assert ("--active --brief --category aspiration_generation,work_discovery"
            in block)
    assert "q.category in" not in block  # no hand filter left
    # verify-learning 6723 greps the quoted name; 9630-9631 want the tuple named.
    for name in ("first_principles", "transfer", "surprise", "self_evolution"):
        assert f'"{name}"' in block


def test_every_category_the_spark_step_names_is_seeded():
    # An unknown category exits 1, so each name the routine and R2 reads pass must be
    # carried by a seeded record (retire keeps the record, so it stays known).
    block = _routine_block()
    tuple_names = re.findall(r'^\s+"([a-z_]+)"', block, flags=re.M)
    assert len(tuple_names) == 7
    names = set(tuple_names) | {"aspiration_generation", "work_discovery"}
    seed = yaml.safe_load(SEED.read_text(encoding="utf-8"))
    seeded = {q["category"] for key in ("seed_questions", "seed_candidates")
              for q in seed[key]}
    assert names <= seeded, names - seeded
