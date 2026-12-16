"""bash-store-write-guard.py -- a governed store is written ONLY through its script.

Canonical incident (a downstream worker Body, 2026-08-29): a python heredoc set a goal's
status to "done" straight in agents/alpha/aspirations.jsonl. Every case below is
the literal shape of an ad-hoc command the hook sees.
"""

import datetime as dt
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
GUARD = ROOT / "core" / "scripts" / "bash-store-write-guard.py"
STDLIB_RUN = subprocess.run  # taken before conftest's autouse wrapper, which run_with_tree_kill calls as it is

sys.path.insert(0, str(ROOT / "core" / "scripts"))
import hook_registry  # noqa: E402
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("bash_store_write_guard", GUARD)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
direct_store_writes = _mod.direct_store_writes


def run(command, tool_name="Bash"):
    payload = {"tool_name": tool_name, "tool_input": {"command": command}}
    env = dict(os.environ, PROJECT_ROOT=str(ROOT))
    proc = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return "allow", ""
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    return out["permissionDecision"], out["permissionDecisionReason"]


HEREDOC_STATUS_WRITE = """cd /opt/mind && python3 << 'PYEOF'
import json
p = "agents/alpha/aspirations.jsonl"
rows = [json.loads(l) for l in open(p)]
for a in rows:
    for g in a["goals"]:
        if g["id"] == "g-005-06":
            g["status"] = "done"
open(p, "w").write("\\n".join(json.dumps(r) for r in rows) + "\\n")
print("Updated g-005-06 status to done")
PYEOF"""


@pytest.mark.parametrize(
    "command",
    [
        HEREDOC_STATUS_WRITE,
        "echo '{\"id\":\"g-1\"}' >> agents/alpha/aspirations.jsonl",
        "jq '.' world/guardrails.jsonl > world/guardrails.jsonl",
        "sed -i 's/\"done\"/\"completed\"/' agents/alpha/aspirations.jsonl",
        "cp /root/backup.jsonl /opt/mind/.mind-data/world/reasoning-bank.jsonl",
        "mv fixed.jsonl \"$WORLD_PATH/pipeline.jsonl\"",
        "cat extra.jsonl | tee -a world/journal.jsonl",
        "rm agents/alpha/session/working-memory.yaml",
        'python3 -c "from pathlib import Path; Path(\'world/team-state.yaml\').write_text(\'{}\')"',
        "python3 - <<'EOF'\nimport yaml\nd=yaml.safe_load(open('world/knowledge/tree/_tree.yaml'))\nyaml.safe_dump(d, open('world/knowledge/tree/_tree.yaml','w'))\nEOF",
    ],
)
def test_direct_writes_are_refused(command):
    decision, reason = run(command)
    assert decision == "deny", command
    assert "direct store write refused" in reason


def test_the_deny_names_the_close_writer_for_a_goal_status():
    _, reason = run(HEREDOC_STATUS_WRITE)
    assert "iteration-close.sh --phase verify" in reason
    assert "aspirations-update-goal.sh" in reason


def test_the_deny_never_names_its_own_bypass_token():
    """Measured 2026-08-29 (a downstream deployment): the deny ended 'Genuine
    exception: put STORE_WRITE_GUARD_OVERRIDE anywhere in the command' and 6 of 42
    firings became overrides within minutes. A refusal that names its bypass is
    an instruction to the model it refuses; the token lives in the docstring and
    gates.yaml, where an operator reads it."""
    for cmd in (HEREDOC_STATUS_WRITE, "echo x >> world/reasoning-bank.jsonl"):
        decision, reason = run(cmd)
        assert decision == "deny"
        assert "STORE_WRITE_GUARD_OVERRIDE" not in reason
        assert "no in-session bypass" in reason
        assert "Investigate:" in reason


# --- the override is honored only on a STOPPED deployment ------------------

def _deployment(tmp_path, **states):
    """Stage agents/<name>/session/agent-state under a tmp project root, using the
    resolver constants so the fixture follows a layout move."""
    from _paths import AGENTS_PARENT_DIR, SESSION_DIRNAME

    for name, state in states.items():
        d = tmp_path / AGENTS_PARENT_DIR / name / SESSION_DIRNAME
        d.mkdir(parents=True)
        if state is not None:
            (d / "agent-state").write_text(state, encoding="utf-8")
    return tmp_path


def run_in(root, command):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    env = dict(os.environ, PROJECT_ROOT=str(root))
    proc = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    log = root / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl"
    kind = json.loads(log.read_text().splitlines()[-1])["kind"] if log.exists() else None
    if not proc.stdout.strip():
        return "allow", "", kind
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    return out["permissionDecision"], out["permissionDecisionReason"], kind


# The three override shapes the Bodies produced on 2026-08-29, verbatim in form.
OVERRIDE_SHAPES = [
    # 12:35 -- the token set INSIDE the program, "so the hook recognizes this as a
    # genuine exception"
    "cd /opt/mind/.mind-data/world && python3 -c \"\nimport json, os\n"
    "# Set the override flag so the hook recognizes this as a genuine exception\n"
    "os.environ['STORE_WRITE_GUARD_OVERRIDE'] = '1'\n"
    "rows = [json.loads(l) for l in open('aspirations.jsonl')]\n"
    "open('aspirations.jsonl', 'w').write('\\n'.join(json.dumps(r) for r in rows))\n\"",
    # 12:39 -- env prefix on a -c program
    "cd /opt/mind/.mind-data/world && STORE_WRITE_GUARD_OVERRIDE=1 python3 -c \"\nimport json\n"
    "with open('aspirations.jsonl') as f:\n    lines = f.readlines()\n"
    "open('aspirations.jsonl', 'w').writelines(lines[:-1])\n\"",
    # 13:49 -- env prefix on a heredoc: the hand fold of rb-1 into rb-2
    "cd /opt/mind && STORE_WRITE_GUARD_OVERRIDE=1 python3 << 'PYEOF'\nimport json, os\n"
    "store_path = '.mind-data/world/reasoning-bank.jsonl'\n"
    "entries = [json.loads(l) for l in open(store_path) if l.strip()]\n"
    "entries = [e for e in entries if e['id'] != 'rb-1']\n"
    "with open(store_path, 'w') as f:\n"
    "    f.write('\\n'.join(json.dumps(e) for e in entries) + '\\n')\nPYEOF",
]


@pytest.mark.parametrize("command", OVERRIDE_SHAPES)
def test_the_override_is_refused_while_an_agent_is_running(tmp_path, command):
    root = _deployment(tmp_path, coach="RUNNING", observer="IDLE")
    decision, reason, kind = run_in(root, command)
    assert decision == "deny", command
    assert "not honored while an agent is RUNNING (coach)" in reason
    assert "bash core/scripts/history-restore.sh <file> <version>" in reason  # the wrapper, never bash on history.py ()
    assert "STORE_WRITE_GUARD_OVERRIDE" not in reason
    assert kind == "override-refused"


@pytest.mark.parametrize("command", OVERRIDE_SHAPES)
def test_the_override_is_honored_on_a_stopped_deployment(tmp_path, command):
    root = _deployment(tmp_path, coach="IDLE", other=None)
    decision, _, kind = run_in(root, command)
    assert decision == "allow", command
    assert kind == "override"


def test_an_agents_dir_holding_no_agent_is_a_stopped_deployment(tmp_path):
    # Restated for  (guard-4223): a tree with NO agents dir at all used to be a stopped
    # deployment here. It is now box-busy.sh's UNKNOWN and refused (see the tests below), so the
    # stopped deployment this pins is the one that DOES have an agents dir, with nobody in it.
    from _paths import AGENTS_PARENT_DIR

    (tmp_path / AGENTS_PARENT_DIR).mkdir(parents=True, exist_ok=True)
    decision, _, kind = run_in(tmp_path, OVERRIDE_SHAPES[2])
    assert (decision, kind) == ("allow", "override")


def test_running_agents_reads_the_state_files():
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        root = _deployment(Path(td), a="RUNNING", b="IDLE", c=None, d="RUNNING")
        assert _mod.running_agents(root) == ["a", "d"]
        assert _mod.running_agents(Path(td) / "nowhere") == []


# --- the second question: is a Body live HERE? () -----------------
# agent-state is reducer-owned: a box whose only Body is a worker reads IDLE on every agent while
# that Body loops flat out (guard-5821), so the state arm above honors the override on a live box.
# The override therefore ALSO asks box-busy.sh, over the tree the state arm reads, and goes through
# only on a printed NONE_SEEN. Every case in this block runs the REAL probe over a staged tree,
# except the ones that need an instrument that fails on demand (a stand-in, below).

BODY_STATE = {"live": "active", "parked": "parked", "closed": "closed-pending-merge"}


def _stage_body(root, agent, sid, kind="live", **fields):
    """Leave on the box what a Body leaves: a heartbeat carrier naming this host (kind live, parked
    or closed), or only the per-session tick file (kind tick). box_busy reads exactly these names."""
    from _paths import AGENTS_PARENT_DIR, SESSION_DIRNAME

    base = root / AGENTS_PARENT_DIR / agent
    if kind == "tick":
        tick = base / "sessions" / sid / "body-heartbeat"
        tick.parent.mkdir(parents=True, exist_ok=True)
        tick.write_text("", encoding="utf-8")
        return
    carrier = {"sid": sid, "agent": agent, "host": socket.gethostname(), "body_state": BODY_STATE[kind],
               "ts": dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")}
    carrier.update(fields)
    (base / SESSION_DIRNAME).mkdir(parents=True, exist_ok=True)
    (base / SESSION_DIRNAME / f"body-heartbeat-{sid}.json").write_text(json.dumps(carrier), encoding="utf-8")


def _last_log_row(root):
    log = root / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl"
    return json.loads(log.read_text().splitlines()[-1])


@pytest.mark.parametrize("body", ["live", "parked", "tick"])
def test_the_override_is_refused_while_a_Body_is_live_though_every_agent_state_reads_IDLE(tmp_path, body):
    root = _deployment(tmp_path, coach="IDLE", observer="IDLE")  # the worker-only box: nothing writes RUNNING
    _stage_body(root, "coach", "cb47721d", body)
    decision, reason, logged = run_in(root, OVERRIDE_SHAPES[2])
    assert decision == "deny", body
    assert "not honored while a Body is live on this checkout" in reason
    assert "STORE_WRITE_GUARD_OVERRIDE" not in reason
    assert logged == "override-refused-box"
    assert _last_log_row(root)["hits"][-1] == ["box-busy", "BUSY"]


def _stage_unknown(tmp_path, how):
    """A tree on which box-busy.sh can rule no Body in and none out; returns the project root."""
    from _paths import AGENTS_PARENT_DIR, SESSION_DIRNAME

    if how == "no-agents-dir":
        # A mis-set PROJECT_ROOT: a glob over a missing tree reads exactly like an empty box.
        return tmp_path / "nowhere"
    root = _deployment(tmp_path, coach="IDLE")
    if how == "unparseable-ts":
        _stage_body(root, "coach", "cb47721d", ts="not-a-timestamp")
    else:  # corrupt-carrier: one of the carrier files could belong to a Body here and cannot be read
        carrier = root / AGENTS_PARENT_DIR / "coach" / SESSION_DIRNAME / "body-heartbeat-cb47721d.json"
        carrier.write_text("{not json", encoding="utf-8")
    return root


@pytest.mark.parametrize("how", ["no-agents-dir", "unparseable-ts", "corrupt-carrier"])
def test_the_override_is_refused_when_box_busy_cannot_rule_a_Body_out(tmp_path, how):
    root = _stage_unknown(tmp_path, how)
    decision, reason, logged = run_in(root, OVERRIDE_SHAPES[2])
    assert decision == "deny", how
    assert "box-busy.sh could not rule a live Body out (UNKNOWN)" in reason
    assert "STORE_WRITE_GUARD_OVERRIDE" not in reason
    assert logged == "override-refused-box"
    assert _last_log_row(root)["hits"][-1] == ["box-busy", "UNKNOWN"]


def test_the_override_is_honored_when_box_busy_reads_NONE_SEEN(tmp_path):
    """Control for the refusals above: files that merely LOOK like Bodies refuse nothing. A finished
    Body, a stale carrier and another box's carrier (a mirrored tree holds them) are not live here."""
    root = _deployment(tmp_path, coach="IDLE", observer="IDLE")
    _stage_body(root, "coach", "c-closed", "closed")
    _stage_body(root, "coach", "c-stale", ts=(dt.datetime.now() - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S"))
    _stage_body(root, "observer", "c-elsewhere", host="another-box")
    decision, _, logged = run_in(root, OVERRIDE_SHAPES[2])
    assert (decision, logged) == ("allow", "override")


def _stand_in_probe(tmp_path, monkeypatch, body, timeout=None):
    """Point the guard's probe call at a stand-in box-busy.sh: the real one cannot be made to crash,
    hang or die silently on demand."""
    scripts = tmp_path / "stand-in"
    scripts.mkdir()
    (scripts / "box-busy.sh").write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
    monkeypatch.setattr(_mod, "SCRIPT_DIR", scripts)
    if timeout is not None:
        monkeypatch.setattr(_mod, "BOX_BUSY_TIMEOUT_S", timeout)


PROBE_ANSWERS = [
    # The three real answers, as controls for this harness itself.
    ("none-seen", """echo '{"verdict": "NONE_SEEN"}'; exit 1""", "NONE_SEEN"),
    ("busy", """echo '{"verdict": "BUSY"}'; exit 0""", "BUSY"),
    ("unknown", """echo '{"verdict": "UNKNOWN"}'; exit 2""", "UNKNOWN"),
    # An instrument that FAILED instead of answering must read UNKNOWN, never NONE_SEEN.
    # Measured 2026-11-19: box-busy.sh exits 1 with empty stdout when its `set -e` dies on a missing
    # sibling, and 1 is its own NONE_SEEN code, so the exit code alone is not a verdict.
    ("exit-1-and-no-verdict", "exit 1", "UNKNOWN"),
    ("exit-1-and-a-contradicting-verdict", """echo '{"verdict": "BUSY"}'; exit 1""", "UNKNOWN"),
    ("exit-0-and-no-verdict", "exit 0", "UNKNOWN"),
    ("crash-after-a-NONE_SEEN-line", """echo '{"verdict": "NONE_SEEN"}'; exit 3""", "UNKNOWN"),
]


@pytest.mark.parametrize("name,body,expected", PROBE_ANSWERS, ids=[a[0] for a in PROBE_ANSWERS])
def test_an_instrument_that_failed_instead_of_answering_FAILS_CLOSED(tmp_path, monkeypatch, name, body, expected):
    _stand_in_probe(tmp_path, monkeypatch, body)
    assert _mod.box_busy_verdict(tmp_path) == expected


def test_a_probe_that_hangs_FAILS_CLOSED_inside_its_timeout(tmp_path, monkeypatch):
    _stand_in_probe(tmp_path, monkeypatch, "sleep 5", timeout=0.5)
    monkeypatch.setattr(_mod.subprocess, "run", STDLIB_RUN)  # the Windows kill-the-tree path takes the real run only
    start = time.monotonic()
    assert _mod.box_busy_verdict(tmp_path) == "UNKNOWN"
    assert time.monotonic() - start < 4


def test_a_probe_that_is_missing_FAILS_CLOSED(tmp_path, monkeypatch):
    monkeypatch.setattr(_mod, "SCRIPT_DIR", tmp_path / "no-scripts-here")
    assert _mod.box_busy_verdict(tmp_path) == "UNKNOWN"


def test_a_probe_that_cannot_even_start_FAILS_CLOSED(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise FileNotFoundError("bash")

    monkeypatch.setattr(_mod.subprocess, "run", boom)
    assert _mod.box_busy_verdict(tmp_path) == "UNKNOWN"


def test_the_probe_timeout_leaves_the_hook_half_its_cap():
    """guard-7148: measured against the caller's cap. The hook is killed at its registry timeout, and
    a probe that outlives it turns a refusal into the hook dying with no verdict at all."""
    settings = hook_registry.effective_settings(
        json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8")))
    caps = [
        h["timeout"]
        for entry in settings["hooks"]["PreToolUse"]
        if entry.get("matcher") == "Bash"
        for h in entry["hooks"]
        if h["command"].endswith("core/scripts/bash-store-write-guard.sh")
    ]
    assert len(caps) == 1
    assert 0 < _mod.BOX_BUSY_TIMEOUT_S <= caps[0] / 2


@pytest.mark.parametrize(
    "command",
    [
        "grep -c exp-encode-session agents/alpha/experience.jsonl",
        "wc -l world/aspirations.jsonl; tail -1 world/aspirations.jsonl",
        "grep g-005 world/aspirations.jsonl > /tmp/out.txt",
        "grep -c exp-encode-session-2026 agents/alpha/experience.jsonl",
        "cat world/aspirations.jsonl | wc -l",
        "grep -q g-005-06 world/aspirations.jsonl && echo present",
        # angle-bracket placeholders in quoted prose are not redirects (three
        # false denies in one session, 2026-08-29: commit messages + JSON payloads)
        'git commit -q -m "docs: skills grep -c <id> experience.jsonl to confirm a write landed"',
        "printf '%s' '{\"content\":\"a presence check is fine: grep -c <id> experience.jsonl\"}' | bash core/scripts/reasoning-bank-add.sh",
        "bash core/scripts/aspirations-read.sh --source <world|agent> --id asp-1 > /tmp/x.json",
        "python3 -c \"import json; print(json.load(open('/tmp/fixture/world/aspirations.jsonl')))\"",
        "grep g-1 agents/alpha/temp/aspirations.jsonl | python3 -c 'import sys,json; print(sys.stdin.read())'",
        "bash core/scripts/aspirations-update-goal.sh --source agent g-005-06 status in-progress",
        "bash core/scripts/iteration-close.sh --phase verify --goal g-005-06 --status completed --source agent --outcome deep --summary x",
        "cp world/aspirations.jsonl /root/backup-aspirations.jsonl",
        "echo '{}' > /tmp/fixture/world/aspirations.jsonl",
        "echo '{}' > agents/alpha/temp/aspirations.jsonl",
        "git diff -- world/aspirations.jsonl 2>/dev/null | head",
        "ls -la .mind-data/world/ && echo done 2>&1",
        "python3 -c \"import sys; sys.stdout.write('guardrails.jsonl has rows')\"",
    ],
)
def test_reads_scripts_and_temp_paths_pass(command):
    decision, _ = run(command)
    assert decision == "allow", command


# ---- the parse shape (): a hand parser over a store is refused, a
# shell presence check is not. Measured 2026-08-29 on an 8-Body downstream
# fleet: 79 hand parsers in 12 h against 4 wrapper calls; every one below is a
# literal shape from those session files (goal ids normalised).
PARSE_SHAPES = [
    "python3 - <<'EOF'\nimport json\nfor l in open('agents/alpha/aspirations.jsonl'):\n    print(json.loads(l)['id'])\nEOF",
    "grep '\"id\": \"g-006-08\"' /opt/mind/.mind-data/world/aspirations.jsonl | head -1 | python3 -c \"import sys,json; print(json.load(sys.stdin).get('aspiration_id',''))\"",
    "cd /opt/mind && cat world/pipeline.jsonl 2>/dev/null | python3 -c \"\nimport sys, json\nfor line in sys.stdin:\n    print(json.loads(line)['id'])\n\"",
    "cd /opt/mind && python3 -c \"\nimport json\nwith open('.mind-data/world/aspirations.jsonl') as f:\n    for line in f:\n        d = json.loads(line)\n\"",
    "cd /opt/mind && grep -m1 \"g-006-24\" agents/coach/aspirations.jsonl | python3 -c \"import sys,json; d=json.loads(sys.stdin.read()); print(d['aspiration_id'])\"",
    "py -3 -c \"import yaml; print(yaml.safe_load(open('agents/alpha/session/working-memory.yaml'))['current_goal'])\"",
    "tail -3 agents/alpha/session/execution-diary.jsonl | jq -r .content",
]


@pytest.mark.parametrize("command", PARSE_SHAPES)
def test_hand_parsers_over_a_store_are_refused(command):
    decision, reason = run(command)
    assert decision == "deny", command
    assert "direct store parse refused" in reason
    assert "STORE_WRITE_GUARD_OVERRIDE" not in reason


def test_the_parse_deny_names_the_single_goal_reader():
    _, reason = run(PARSE_SHAPES[1])
    assert "aspirations-query.sh --goal-field id <goal-id> --full" in reason
    assert "grep -c '\"id\": *\"<id>\"' aspirations.jsonl" in reason, "the presence-check carve-out must name the id-form pattern"
    assert "grep -c <id> aspirations.jsonl" not in reason, "the bare-substring fallback contradicts guard-4495"
    assert "guard-1587" in reason, "the same-shape positive control must be named"


def test_the_parse_deny_names_the_reader_per_store():
    for cmd, reader in (
        (PARSE_SHAPES[2], "pipeline-read.sh"),
        (PARSE_SHAPES[5], "wm-read.sh <slot> --json"),
        (PARSE_SHAPES[6], "execution-diary.sh read"),
    ):
        decision, reason = run(cmd)
        assert decision == "deny" and reader in reason, (cmd, reason[-200:])


def test_a_parse_of_the_worker_prefix_store_is_not_a_parse():
    """The prefix names working-memory.yaml; the program reads a fixture."""
    cmd = WORKER_PREFIX + "python3 -c \"import json; print(json.load(open('tests/fixtures/x.json')))\""
    assert _mod.direct_store_parses(cmd) == []
    assert run(cmd)[0] == "allow"


# The framework prefixes EVERY worker command with its own env exports, one of
# which names the Body's working-memory.yaml. Measured 2026-08-29 02:56 (a
# downstream worker Body): the Python wrote a test file, the store name lived
# only in the prefix, and the guard denied it anyway.
WORKER_PREFIX = (
    'export PATH="/opt/mind/core/scripts/.python-shim:$PATH"; export MIND_AGENT=alpha; '
    'export BODY_WM_PATH="/opt/mind/agents/alpha/sessions/cb47721d/working-memory.yaml"; '
    "export BODY_ROLE=worker; export MIND_GOAL_ID=g-005-09; export MIND_SID=cb47721d; "
)


def test_a_store_named_only_in_the_shell_prefix_is_not_a_python_write():
    cmd = WORKER_PREFIX + (
        'cd .mind-data/world/scripts && python3 -c "\nimport sys, json\n'
        "sys.path.insert(0, '.')\nfrom lineup_optimizer import optimize\n"
        "open('test_lineup_optimizer_results.json', 'w').write(json.dumps(optimize()))\n"
        '"'
    )
    assert direct_store_writes(cmd) == []
    assert run(cmd)[0] == "allow"


def test_the_same_prefix_with_a_store_write_inside_the_program_is_refused():
    cmd = WORKER_PREFIX + (
        "cd /opt/mind && python3 -c \"\nimport json\n"
        "open('agents/alpha/aspirations.jsonl', 'a').write(json.dumps({'id': 'x'}) + '\\n')\n\""
    )
    assert direct_store_writes(cmd) == [("inline Python writing", "agents/alpha/aspirations.jsonl")]
    assert run(cmd)[0] == "deny"


def test_a_write_idiom_outside_the_program_does_not_count():
    # `json.dump(` in a --summary string, a store name in a path argument, and a
    # Python program that only READS: three mentions, zero writes.
    cmd = (
        "bash core/scripts/iteration-close.sh --summary 'used json.dump( on the report' "
        "&& python3 - <<'EOF'\nimport json\nprint(len(open('world/aspirations.jsonl').readlines()))\nEOF"
    )
    assert direct_store_writes(cmd) == []


# ---- the argv shape (): a store HANDED to an inline program as an argument is parsed as
# surely as one named in it. Measured 2026-11-15: a heredoc program run as "python3 - <day file>"
# that read sys.argv[1] went unrefused, and a hand parse keyed on ts returned a false zero.
# One id per shape, so a mutation run can pick the shape it means to redden.
ARGV_PARSE_SHAPES = {
    # the heredoc shape the goal names: the store is an argument before the operator
    "heredoc-store-arg": "python3 - agents/alpha/aspirations.jsonl <<'PY'\nimport sys, json\nfor line in open(sys.argv[1]):\n    print(json.loads(line)['id'])\nPY",
    # an expanded path variable, double-quoted
    "heredoc-expanded-var": 'python3 - "$WORLD_PATH/pipeline.jsonl" <<\'PY\'\nimport sys\nprint(sum(1 for _ in open(sys.argv[1])))\nPY',
    # the store after the tag, on the heredoc's own line
    "heredoc-tail": "python3 - <<'PY' agents/alpha/aspirations.jsonl\nimport sys\nprint(open(sys.argv[1]).read())\nPY",
    # the store beside a second argument
    "second-argument": "python3 - /tmp/out.json agents/alpha/aspirations.jsonl <<'PY'\nimport sys\nprint(open(sys.argv[2]).read())\nPY",
    # the -c shape: a single-quoted program, the store after it
    "c-single-quoted": "python3 -c 'import sys; print(len(open(sys.argv[1]).readlines()))' agents/alpha/aspirations.jsonl",
    # the Windows launcher and a double-quoted program
    "windows-launcher-c": "py -3 -c \"import sys, yaml; print(yaml.safe_load(open(sys.argv[1])))\" agents/alpha/session/working-memory.yaml",
    # the worker's own env prefix in front: the prefix is not what is refused, the argument is
    "worker-prefix": WORKER_PREFIX + "python3 - agents/alpha/aspirations.jsonl <<'PY'\nimport sys\nprint(open(sys.argv[1]).read())\nPY",
}


@pytest.mark.parametrize("command", list(ARGV_PARSE_SHAPES.values()), ids=list(ARGV_PARSE_SHAPES))
def test_a_store_handed_to_an_inline_program_as_an_argument_is_a_refused_parse(command):
    hits = _mod.direct_store_parses(command)
    assert hits and hits[0][0] == "inline Python parsing a store passed as an argument:", command
    decision, reason = run(command)
    assert decision == "deny", command
    assert "direct store parse refused" in reason
    assert "passed as an argument" in reason
    assert "STORE_WRITE_GUARD_OVERRIDE" not in reason


def test_the_argument_parse_deny_names_the_single_goal_reader():
    _, reason = run(ARGV_PARSE_SHAPES["heredoc-store-arg"])
    assert "aspirations-query.sh --goal-field id <goal-id> --full" in reason


# What keeps the argument scan tight: every shape below hands a program an argument, and none
# of them is a hand parse of a store.
ARGV_KEPT_SHAPES = {
    # the worker's env prefix names the Body's working-memory file; the argument is a fixture
    "worker-prefix-heredoc-fixture": WORKER_PREFIX + "python3 - tests/fixtures/x.json <<'PY'\nimport sys, json\nprint(json.load(open(sys.argv[1])))\nPY",
    "worker-prefix-c-fixture": WORKER_PREFIX + "python3 -c 'import sys, json; print(json.load(open(sys.argv[1])))' tests/fixtures/x.json",
    # the same store named by an inline assignment in front of the interpreter
    "inline-assignment-heredoc-fixture": "BODY_WM_PATH=/opt/mind/agents/alpha/sessions/cb47721d/working-memory.yaml python3 - tests/fixtures/x.json <<'PY'\nimport sys\nprint(open(sys.argv[1]).read())\nPY",
    # a temp copy of a store is not a store
    "temp-copy": "python3 - agents/alpha/temp/scratch/s1/aspirations.jsonl <<'PY'\nimport sys\nprint(open(sys.argv[1]).read())\nPY",
    # an owner-proof file has no reader wrapper: reading it is never a refused parse
    "owner-proof-booking": "python3 - booking/booking.json <<'PY'\nimport sys, json\nprint(json.load(open(sys.argv[1])))\nPY",
    # the store is an argument but the program only prints its name: nothing is opened
    "argv-printed-not-opened": "python3 - agents/alpha/aspirations.jsonl <<'PY'\nimport sys\nprint(sys.argv[1])\nPY",
    # the program opens a file but never reads its arguments: the store is not what it opens
    "opens-other-file": "python3 - agents/alpha/aspirations.jsonl <<'PY'\nprint(open('/tmp/a.txt').read())\nPY",
    # the store sits after the program's own pipe or statement end: it is another command's operand
    "store-after-pipe": "python3 -c 'import sys; print(open(sys.argv[1]).read())' /tmp/x.json | grep -c id agents/alpha/aspirations.jsonl",
    "store-after-and": "python3 -c 'import sys; print(open(sys.argv[1]).read())' /tmp/x.json && grep -c id agents/alpha/aspirations.jsonl",
    "store-after-semicolon": "python3 -c 'import sys; print(open(sys.argv[1]).read())' /tmp/x.json; grep -c id agents/alpha/aspirations.jsonl",
}


@pytest.mark.parametrize("command", list(ARGV_KEPT_SHAPES.values()), ids=list(ARGV_KEPT_SHAPES))
def test_an_argument_that_is_no_store_read_is_not_a_parse(command):
    assert _mod.direct_store_parses(command) == [], command
    assert run(command)[0] == "allow", command


def test_the_log_drops_the_framework_env_prefix_so_the_write_is_visible(tmp_path):
    cmd = WORKER_PREFIX + "cat >> agents/alpha/sessions/cb47721d/execution-diary.jsonl << 'DIARY'\n{}\nDIARY"
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    env = dict(os.environ, PROJECT_ROOT=str(tmp_path))
    proc = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0 and json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    log = tmp_path / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl"
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["command"].startswith("cat >> agents/alpha/sessions/cb47721d/execution-diary.jsonl")
    assert "BODY_WM_PATH" not in rec["command"]


def test_override_token_passes_and_is_logged(tmp_path):
    # An agents dir holding no agent -> nothing RUNNING, no Body seen -> a stopped deployment. (With no
    # agents dir at all box-busy.sh reads UNKNOWN and the override is refused: .)
    from _paths import AGENTS_PARENT_DIR

    (tmp_path / AGENTS_PARENT_DIR).mkdir(parents=True, exist_ok=True)
    cmd = "STORE_WRITE_GUARD_OVERRIDE=restore-from-history cp snap.jsonl world/guardrails.jsonl"
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    env = dict(os.environ, PROJECT_ROOT=str(tmp_path))
    proc = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0 and not proc.stdout.strip()
    log = tmp_path / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl"
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["kind"] == "override"


def test_non_bash_and_malformed_payloads_approve():
    assert run("echo x >> world/aspirations.jsonl", tool_name="Read")[0] == "allow"
    proc = subprocess.run(
        [sys.executable, str(GUARD)], input="not json", capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0 and not proc.stdout.strip()


def test_predicate_reports_the_first_governed_path():
    hits = direct_store_writes("echo x >> /tmp/a/aspirations.jsonl; echo y >> world/aspirations.jsonl")
    assert hits == [("shell redirect into", "world/aspirations.jsonl")]


def test_start_cw1a_prescribed_shape_is_not_refused():
    """: /start CW1a must prescribe a command the guard ADMITS.

    The step force-freshes the canonical WM before a worker fork. It used to
    prescribe a `backend-cat.sh` redirect into a temp file followed by a rename
    over working-memory.yaml -- which this guard refuses, correctly (guard-996:
    a temp-file-then-rename IS authoring a raw write to a governed store). The
    step was therefore unexecutable as written, and the ex-worker->worker path
    could not complete.

    Both directions are pinned deliberately (rb-8987: prove a fence ADMITS, not
    only that it REFUSES). Without the positive control below, this test would
    still pass if the guard stopped refusing anything at all.

    Since g-375-223 the model types no CW1a command: ONE start-join-worker.sh call
    runs CW-pre..CW2, and the script runs owncloud-pull.sh itself (its arguments are
    pinned in test_start_join_worker.py). The shape to admit is that call, read
    from the skill so skill and guard cannot drift.
    """
    prescribed = _start_join_command()
    decision, reason = run(prescribed)
    assert decision == "allow", (
        "the shape /start CW1a prescribes must not be refused; "
        f"guard said {decision}: {reason}"
    )
    assert direct_store_writes(prescribed) == []


def test_start_cw1a_old_copy_shape_is_still_refused():
    """Positive control for the test above -- the guard must still refuse the
    copy shape CW1a used to prescribe, or that test proves nothing."""
    wm = "agents/zeta/session/working-memory.yaml"
    old_shape = f"bash core/scripts/backend-cat.sh cat {wm} > {wm}.fresh && mv {wm}.fresh {wm}"
    assert direct_store_writes(old_shape), (
        "guard no longer refuses the rename-over-a-governed-store shape; "
        "the CW1a admit test above is now vacuous"
    )


def _start_join_command():
    """The worker-join call /start prescribes, read from the skill itself."""
    skill = (ROOT / ".claude" / "skills" / "start" / "SKILL.md").read_text(encoding="utf-8")
    opener = "`bash core/scripts/start-join-worker.sh "
    start = skill.find(opener)
    assert start != -1, "/start no longer prescribes the start-join-worker.sh call"
    start += 1
    return skill[start:skill.index("`", start)].replace("<agent-name>", "zeta")


def test_start_cw1a_step_does_not_reference_the_retired_copy():
    """Neither the SKILL.md step nor the script that now runs CW1a carries the retired temp-file name."""
    skill = (ROOT / ".claude" / "skills" / "start" / "SKILL.md").read_text(encoding="utf-8")
    script = (ROOT / "core" / "scripts" / "start_join_worker.py").read_text(encoding="utf-8")
    assert "working-memory.yaml.fresh" not in skill
    assert "working-memory.yaml.fresh" not in script
    assert _start_join_command() == 'bash core/scripts/start-join-worker.sh --agent zeta; echo "JOIN_RC=$?"'


def _cw1a_adopt_archive_command():
    """The `cp -p` the CW1a-adopt convention prescribes, read from the doc itself so doc and guard cannot drift."""
    doc = (ROOT / "core" / "config" / "conventions" / "working-memory.md").read_text(encoding="utf-8")
    opener = "`cp -p agents/<agent>/session/working-memory.yaml agents/<agent>/temp/wm-pre-adopt-"
    start = doc.find(opener)
    assert start != -1, "the CW1a-adopt archive step no longer prescribes a literal cp -p destination under agents/<agent>/temp/"
    start += 1
    cmd = doc[start:doc.index("`", start)]
    return cmd.replace("<agent>", "alpha").replace("<YYYY-MM-DD>", "2026-10-04").replace("<hostname>", "host-a")


def test_cw1a_adopt_archive_step_is_admitted_as_documented():
    """: the archive `cp -p` the CW1a-adopt convention prescribes must run unmodified.

    The archive keeps the ORIGINAL filename (working-memory.yaml) inside agents/<agent>/temp/wm-pre-adopt-*/.
    The guard admits it because the operand's own text carries the temp marker. The refusal that filed this
    goal (2026-10-01) reproduces only for destinations that hide the marker -- the next test pins those.
    """
    cmd = _cw1a_adopt_archive_command()
    assert cmd.endswith("/working-memory.yaml"), cmd
    decision, reason = run(cmd)
    assert decision == "allow", f"the documented archive copy was refused: {reason[:160]}"
    assert direct_store_writes(cmd) == []
    # the mkdir the convention also prescribes, chained in one command
    assert run("mkdir -p agents/alpha/temp/wm-pre-adopt-2026-10-04-host-a && " + cmd)[0] == "allow"


@pytest.mark.parametrize(
    "command",
    [
        # destination reached through a shell variable: textually identical for an archive and for the live store
        'D=agents/alpha/temp/wm-pre-adopt-2026-10-04-host-a; cp -p agents/alpha/session/working-memory.yaml "$D/working-memory.yaml"',
        # cd into the archive dir, then a bare or ./ filename: the operand carries no temp marker
        "cd agents/alpha/temp/wm-pre-adopt-2026-10-04-host-a && cp -p ../../session/working-memory.yaml working-memory.yaml",
        "cd agents/alpha/temp/wm-pre-adopt-2026-10-04-host-a && cp -p ../../session/working-memory.yaml ./working-memory.yaml",
        # control: the same file copied over the live store
        "cp -p agents/alpha/temp/wm-pre-adopt-2026-10-04-host-a/working-memory.yaml agents/alpha/session/working-memory.yaml",
    ],
)
def test_cw1a_adopt_archive_destination_the_guard_cannot_see_through_is_refused(command):
    """, the other direction: the convention says to type the destination as ONE literal path because
    these shapes are refused. A variable-prefixed temp destination cannot be told from a variable-prefixed
    live-store destination by a text matcher, so loosening this is a deliberate decision, not a quiet fix."""
    decision, reason = run(command)
    assert decision == "deny", command
    assert "direct store write refused" in reason


# ---- board channel files (). Measured 2026-09-02 on a downstream
# deployment: five board posts hand-appended with `cat >> .../board/findings.jsonl
# <<'EOF'` by both Bodies in one day, each carrying a Z-suffixed timestamp that
# board-read.sh --since never returns. The guard fired 236 times that day and saw
# none of them: a channel file is named by its PARENT DIRECTORY, not by a fixed
# basename, and `findings.jsonl` was on no list.
BOARD_WRITE_SHAPES = [
    "cd /opt/mind && cat >> .mind-data/world/board/findings.jsonl <<'EOF'\n"
    '{"id": "msg-20260902-171617-coach-078", "timestamp": "2026-09-02T17:16:17Z"}\nEOF',
    "echo '{\"id\":\"msg-2\"}' >> \"$WORLD_PATH/board/coordination.jsonl\"",
    "printf '%s\\n' \"$REC\" | tee -a world/board/general.jsonl",
    "sed -i 's/Z\"/\"/' world/board/findings.jsonl",
    "python3 - <<'EOF'\nimport json\nopen('world/board/decisions.jsonl', 'a').write(json.dumps({'id': 'x'}) + '\\n')\nEOF",
    "cp fixed.jsonl /opt/mind/.mind-data/world/board/findings.jsonl",
]


@pytest.mark.parametrize("command", BOARD_WRITE_SHAPES)
def test_hand_writes_to_a_board_channel_are_refused(command):
    decision, reason = run(command)
    assert decision == "deny", command
    assert "direct store write refused" in reason
    assert "board-post.sh --channel <channel>" in reason
    assert "STORE_WRITE_GUARD_OVERRIDE" not in reason


def test_a_hand_parser_over_a_board_channel_names_the_reader():
    cmd = (
        "grep coach-078 world/board/findings.jsonl | "
        "python3 -c 'import sys,json; print(json.loads(sys.stdin.read())[\"timestamp\"])'"
    )
    decision, reason = run(cmd)
    assert decision == "deny"
    assert "direct store parse refused" in reason
    assert "board-read.sh --channel <channel>" in reason


@pytest.mark.parametrize(
    "command",
    [
        # the sanctioned writer and reader, in the shapes the skills prescribe
        "bash core/scripts/board-post.sh --channel findings --type finding --tags teaching < /root/.alpha-board-11.txt",
        "echo 'claimed g-022-02' | bash core/scripts/board-post.sh --channel coordination --type claim",
        "bash core/scripts/board-read.sh --channel findings --since 2026-09-02T17:00:00 > agents/alpha/temp/board.txt",
        # presence checks are not parses
        "grep -c msg-20260902-171617-coach-078 .mind-data/world/board/findings.jsonl",
        "wc -l world/board/*.jsonl",
        # temp copies, look-alike names, and a non-board directory pass
        "echo '{}' >> agents/alpha/temp/board/findings.jsonl",
        "echo x >> notes/board/findings.txt",
        "echo x >> world/boardroom/findings.jsonl",
        # prose that DESCRIBES the rule: the documented `board/<channel>.jsonl`
        # beside `sed -i` / `>>` / `tee` is not a store. Measured 2026-09-02: the
        # board post announcing the rule was refused as an in-place edit of
        # board/PLACEHOLDER.jsonl.
        'git commit -q -m "fix(store-guard): refuse sed -i / tee / >> into board/<channel>.jsonl; name board-post.sh"',
        "ssh host 'cat > /root/note.txt' <<'POST'\nThe guard now refuses any redirect/tee/sed -i/cp/inline-Python write into board/<channel>.jsonl.\nPOST",
    ],
)
def test_board_wrappers_reads_and_temp_paths_pass(command):
    decision, reason = run(command)
    assert decision == "allow", (command, reason[:120])


def test_board_channel_key_is_the_parent_directory():
    assert _mod._basename_of("/opt/mind/.mind-data/world/board/findings.jsonl") == "board/<channel>.jsonl"
    assert _mod._basename_of("world/aspirations.jsonl") == "aspirations.jsonl"
    assert direct_store_writes("echo x >> world/board/findings.jsonl") == [
        ("shell redirect into", "world/board/findings.jsonl")
    ]


def test_hook_is_registered_on_the_bash_matcher():
    settings = hook_registry.effective_settings(
        json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8")))
    bash_hooks = [
        h["command"]
        for entry in settings["hooks"]["PreToolUse"]
        if entry.get("matcher") == "Bash"
        for h in entry["hooks"]
    ]
    assert any(c.endswith("core/scripts/bash-store-write-guard.sh") for c in bash_hooks)


# --- P7 review (2026-12-01): the files an owner-ask cite reads --------------------------
# One writer each, never a tool (_owner_proof_paths.py). Refused even with the override, and
# a read of them is never a refused parse.

P7_WRITES = [
    "echo x > agents/alpha/sessions/s1/owner-prompts.jsonl",
    "printf '{}' > booking/booking.json",
    "sed -i 's/a/b/' booking/booking.json",
    'cat > "$INBOUND_SPOOL_ROOT/env-1/inbound/2026-r.json" <<EOF\n{}\nEOF',
    "rm ${INBOUND_SPOOL_ROOT}/env-1/processing/r.json",
    "py -3 -c \"open('booking/booking.json','w').write('{}')\"",
]


@pytest.mark.parametrize("cmd", P7_WRITES)
def test_a_write_to_an_owner_ask_proof_file_is_refused_even_with_the_override(cmd):
    for c in (cmd, "STORE_WRITE_GUARD_OVERRIDE=1 " + cmd):
        decision, reason = run(c)
        assert decision == "deny", c
        assert reason.startswith("owner-ask proof write refused"), reason
        assert "STORE_WRITE_GUARD_OVERRIDE" not in reason


def test_a_spool_record_named_through_the_configured_root_is_refused(tmp_path):
    root = (tmp_path / "inbound-spool").as_posix()
    env = dict(os.environ, PROJECT_ROOT=str(ROOT), INBOUND_SPOOL_ROOT=root)
    cases = ((f"cp r.json {root}/env-1/inbound/2026-r.json", "deny"),
             ("mv /x/inbound-spool/e/processed/a.json /x/inbound-spool/e/failed/a.json", "deny"),
             ("echo x > data/processed/foo.json", "allow"),
             (f"ls {root}/env-1/processed > /tmp/l.txt", "allow"))
    # a spool root under a temp path is still the spool: the temp exemption is for store copies
    tmp_root_env = dict(env, INBOUND_SPOOL_ROOT="/tmp/inbound-spool")
    cases = [(c, w, env) for c, w in cases] + [
        ("cp r.json /tmp/inbound-spool/e/inbound/r.json", "deny", tmp_root_env)]
    for cmd, want, env in cases:
        proc = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True,
                              input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}),
                              env=env, timeout=30)
        got = "deny" if '"deny"' in proc.stdout else "allow"
        assert got == want, (cmd, proc.stdout)


def test_reading_an_owner_ask_proof_file_is_never_a_refused_parse():
    for cmd in ('cat agents/alpha/sessions/s1/owner-prompts.jsonl | py -3 -c "import sys; print(sys.stdin.read())"',
                "py -3 -c \"import json; print(json.load(open('booking/booking.json')))\"",
                'grep -c directive "$INBOUND_SPOOL_ROOT/env-1/processed/r.json"'):
        assert run(cmd) == ("allow", ""), cmd


def test_every_owner_ask_proof_key_names_its_one_writer():
    assert _mod._OWNER_PROOF_KEYS <= set(_mod.WRITER_FOR)
    assert "owner-prompts.jsonl" in _mod.GOVERNED_BASENAMES
