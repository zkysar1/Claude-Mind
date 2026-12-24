"""Tests for the idle-sleep research gate ().

The founding case: in one DEV first run (2026-12-02) the resident slept 599, 600 and 549 s on its own wake after refused recurring claims,
55% of its active span, while the research step of the all-blocked handler never ran. The gate refuses an idle sleep of 300 s or more under
the Zak-Code harness until research-topic has started since the Mind's last idle sleep.

guard-1451: every deny/approve case is BEHAVIORAL -- it spawns the real gate as a subprocess, feeds it a real PreToolUse payload on stdin and
asserts the decision. Every ALLOWED shape has a TWIN that differs in one property and must be REFUSED, so an allow that passes for an
unrelated reason (an early exit, a mis-parse) shows up.

The ledger is a tmp folder named by IDLE_RESEARCH_LEDGER_DIR, so no case writes core/logs/idle-research. guard-1742: the wrapper cases run
in the harness's environment (no MIND_*, no WORLD_*, no BODY_*) through the wrapper's absolute path. The dispatcher cases replay the three
waits of the founding run with the live registry entries and without them. guard-1943: the registration tests pin the live registry.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
TESTS = Path(__file__).resolve().parent
GATE = SCRIPTS / "idle-sleep-research-gate.py"
WRAPPER = SCRIPTS / "idle-sleep-research-gate.sh"
SETTINGS = PROJECT_ROOT / ".claude" / "settings.json"
REGISTRY = PROJECT_ROOT / "core" / "config" / "hook-registry.json"
GATE_COMMAND = "bash $CLAUDE_PROJECT_DIR/core/scripts/idle-sleep-research-gate.sh"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))
from _runtime_bash import BASH  # noqa: E402
import _idle_sleep_research_predicate as P  # noqa: E402
import hook_dispatch as hd  # noqa: E402
import hook_registry  # noqa: E402
from test_hook_dispatcher import BEHAVIORS, Rig, payload_for  # noqa: E402

_SCRUB_PREFIXES = ("MIND_", "WORLD_", "META_", "STORAGE_", "ENVIRONMENT_", "BODY_", "IDLE_RESEARCH_")
_SCRUB_KEYS = ("PROJECT_ROOT", "CLAUDE_PROJECT_DIR", "CLAUDECODE", "ZAKCODE_SESSION")
HARNESS = {
    "zak": {"ZAKCODE_SESSION": "test-session"},
    "cc": {"CLAUDECODE": "1"},
    "none": {},
    "both": {"ZAKCODE_SESSION": "test-session", "CLAUDECODE": "1"},
}


def _env(**overrides):
    env = {k: v for k, v in os.environ.items() if not k.startswith(_SCRUB_PREFIXES) and k not in _SCRUB_KEYS}
    env.update(overrides)
    return env


def sl(seconds):
    """The founding waits' shape: the interruptible-sleep script with no env word (a bare one)."""
    return "bash core/scripts/interruptible-sleep.sh %s" % seconds


@pytest.fixture
def ledger(tmp_path):
    return tmp_path / "ledger"  # not created: the gate makes it


class Session:
    """One resident's calls through the real gate, each in its own subprocess, with a ledger folder of its own."""

    def __init__(self, ledger, sid="sid-1", harness="zak", **env):
        self.ledger, self.sid = Path(ledger), sid
        self.env = _env(IDLE_RESEARCH_LEDGER_DIR=str(ledger), **HARNESS[harness], **env)

    def run(self, tool, tool_input, **extra):
        payload = {"tool_name": tool, "tool_input": tool_input}
        if self.sid is not None:
            payload["session_id"] = self.sid
        payload.update(extra)
        proc = subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), capture_output=True, text=True,
                              timeout=30, env=self.env)
        assert proc.returncode == 0, "gate must always exit 0; got %s" % proc.returncode
        return proc.stdout

    def bash(self, command, **extra):
        return self.run("Bash", {"command": command}, **extra)

    def skill(self, name, tool="Skill", key="skill", **extra):
        return self.run(tool, {key: name}, **extra)

    def denied(self, command, **extra):
        out = self.bash(command, **extra)
        assert out.strip(), "expected a deny payload, got empty stdout for: %s" % command
        hso = json.loads(out)["hookSpecificOutput"]
        assert hso["permissionDecision"] == "deny", hso
        return hso["permissionDecisionReason"]

    def approved(self, command, **extra):
        out = self.bash(command, **extra)
        assert out.strip() == "", "expected approve (empty stdout), got: %s" % out[:400]

    def researched(self, **kwargs):
        out = self.skill("research-topic", **kwargs)
        assert out.strip() == "", "a research record approves in silence, got: %s" % out[:400]

    def entries(self):
        path = P.ledger_path(self.sid, self.env)
        return P.read_entries(path) if path and os.path.exists(path) else []


# ------------------------------------------------------------ the founding waits, per harness

@pytest.mark.parametrize("seconds", [600, 540])
def test_the_founding_waits_are_refused_under_zakcode(ledger, seconds):
    reason = Session(ledger).denied(sl(seconds))
    assert "idle-sleep-research-gate" in reason and "Nothing in this command ran" in reason
    assert "%d s (a bare interruptible-sleep.sh)" % seconds in reason
    assert "0 s idle so far; 300 s is the most before research" in reason
    # the refusal names the research it asks for and the two other doors: the registered wait and the recorded override
    for way in ("research-topic", "EXTERNAL_WAIT=1", "IDLE_RESEARCH_OK=", "g-374-16861",
                "core/config/conventions/idle-sleep-research.md"):
        assert way in reason, way


@pytest.mark.parametrize("harness", ["cc", "none", "both"])
def test_the_same_wait_is_approved_under_claude_code_an_unknown_harness_and_both_markers(ledger, harness):
    Session(ledger, harness=harness).approved(sl(600))
    assert not ledger.exists()  # nothing was recorded either
    Session(ledger).denied(sl(600))  # twin: the Zak-Code harness refuses the same call
    assert ledger.exists()


def test_the_rest_a_mind_with_a_body_is_told_to_take_passes_as_printed(ledger):
    """bravo on run 5: the rest the loop prints has to go through as it is typed (body_manners.py rest_call, which the park prints
    too). The two long sleeps its Mind made up itself were refused."""
    import body_manners
    command = body_manners.rest_call(500).split('"')[1]
    assert command == "bash core/scripts/body-manners.sh rest 500"
    s = Session(ledger)
    for _ in range(4):
        s.approved(command)
    assert s.entries() == []  # it uses no research up, and a sleep after it is judged as before
    s.denied("sleep 540")


# ------------------------------------------------------------ research unlocks one sleep

def test_research_started_since_the_last_sleep_unlocks_one_sleep_of_any_length(ledger):
    s = Session(ledger)
    s.denied(sl(600))
    s.researched()
    s.approved(sl(600))  # the same sleep, now allowed
    s.denied(sl(60))  # the next idle sleep needs research again, even a short one
    s.researched()
    s.approved(sl(3600))
    s.denied(sl(300))
    assert [e["k"] for e in s.entries()] == ["deny", "research", "sleep", "deny", "research", "sleep", "deny"]


@pytest.mark.parametrize("name", ["reflect", "research", "research-topic-extra", "topic", ""])
def test_a_skill_that_is_not_research_unlocks_nothing(ledger, name):
    s = Session(ledger)
    assert s.skill(name).strip() == ""
    s.denied(sl(600))
    assert [e["k"] for e in s.entries()] == ["deny"]


@pytest.mark.parametrize("tool,key,value", [
    ("Skill", "skill", "research-topic"),
    ("Skill", "name", "research-topic"),
    ("use_skill", "name", "research-topic"),
    ("Skill", "skill", "/research-topic"),
    ("Skill", "skill", "some-plugin:research-topic"),
    ("Skill", "skill", " Research-Topic "),
])
def test_every_spelling_of_the_research_skill_call_counts(ledger, tool, key, value):
    s = Session(ledger)
    assert s.skill(value, tool=tool, key=key).strip() == ""
    s.approved(sl(600))


def test_other_ways_to_name_research_do_not_count(ledger):
    s = Session(ledger)
    assert s.run("Read", {"skill": "research-topic"}).strip() == ""  # another tool carrying the same input
    s.approved("cat .claude/skills/research-topic/SKILL.md")  # a command that only names the skill
    s.denied(sl(600))
    assert [e["k"] for e in s.entries()] == ["deny"]


def test_research_under_claude_code_is_not_recorded(ledger):
    s = Session(ledger, harness="cc")
    s.researched()
    assert not ledger.exists()


def test_research_is_kept_per_session(ledger):
    a, b = Session(ledger, sid="sid-a"), Session(ledger, sid="sid-b")
    a.researched()
    b.denied(sl(600))
    a.approved(sl(600))


# ------------------------------------------------------------ how much idle time passes

def test_the_limit_is_exact(ledger):
    Session(ledger, sid="under").approved(sl(299))
    Session(ledger, sid="at").denied(sl(300))


def test_a_poll_under_the_floor_is_neither_refused_nor_counted(ledger):
    s = Session(ledger, sid="polls")
    for _ in range(10):
        s.approved(sl(59))
    assert s.entries() == []
    s.approved(sl(299))
    # twin: at the floor a sleep counts
    Session(ledger, sid="floor-over").approved(sl(60))
    Session(ledger, sid="floor-over").denied(sl(240))
    Session(ledger, sid="floor-under").approved(sl(60))
    Session(ledger, sid="floor-under").approved(sl(239))


def test_short_sleeps_cannot_be_strung_together_to_go_round_the_limit(ledger):
    s = Session(ledger, sid="s149")
    s.approved(sl(149))
    s.approved(sl(150))  # 299 idle seconds so far
    s.denied(sl(60))
    t = Session(ledger, sid="s150")
    t.approved(sl(150))
    t.denied(sl(150))  # 300


def test_a_chain_counts_each_sleep_it_makes(ledger):
    Session(ledger, sid="two").approved("sleep 100 && sleep 100")
    Session(ledger, sid="three").denied("sleep 100 && sleep 100 && sleep 100")
    Session(ledger, sid="mixed").denied("date; " + sl(200) + "; sleep 100")
    Session(ledger, sid="polls").approved("sleep 30; sleep 30; sleep 30")  # none reaches the floor


@pytest.mark.parametrize("command,form", [
    (sl(600), "a bare interruptible-sleep.sh"),
    ("DRY_SLEEP=1 " + sl(600), "a DRY_SLEEP interruptible-sleep.sh"),
    ("sleep 600", "a plain sleep"),
    ("core/scripts/interruptible-sleep.sh 600", "a bare interruptible-sleep.sh"),
    ("./core/scripts/interruptible-sleep.sh 600", "a bare interruptible-sleep.sh"),
    ("bash -x core/scripts/interruptible-sleep.sh 600", "a bare interruptible-sleep.sh"),
    ("nohup " + sl(600), "a bare interruptible-sleep.sh"),
    ("timeout 700 sleep 600", "a plain sleep"),
    (sl(600) + " &", "a bare interruptible-sleep.sh"),
    ("cd /tmp && " + sl(600) + " 2>&1", "a bare interruptible-sleep.sh"),
    ("sleep 10m", "a plain sleep"),
    (sl("10m"), "a bare interruptible-sleep.sh"),
    ("N=600; sleep $N", "a plain sleep"),
])
def test_every_idle_sleep_form_is_refused_and_named(ledger, command, form):
    reason = Session(ledger).denied(command)
    assert "600 s (%s)" % form in reason


@pytest.mark.parametrize("command,approved", [
    ("sleep 4m", True), ("sleep 5m", False), ("sleep 1.5m", True), ("sleep 0.5h", False),
    (sl("4m"), True), (sl("1h"), False),
])
def test_units_are_read_in_seconds(ledger, command, approved):
    s = Session(ledger)
    if approved:
        s.approved(command)
    else:
        s.denied(command)


# ------------------------------------------------------------ what is not an idle sleep

@pytest.mark.parametrize("command", [
    "EXTERNAL_WAIT=1 " + sl(600),
    "QUIESCENCE_SLEEP=1 " + sl(600),
    "export EXTERNAL_WAIT=1; " + sl(600),
])
def test_a_wait_the_script_registers_itself_is_not_an_idle_sleep_and_is_not_counted(ledger, command):
    s = Session(ledger)
    s.approved(command)
    assert s.entries() == []
    s.approved(sl(299))  # the registered wait left the idle seconds at 0


@pytest.mark.parametrize("command", [
    "EXTERNAL_WAIT=0 " + sl(600),  # only 1 registers
    "OTHER_WAIT=1 " + sl(600),
    "EXTERNAL_WAIT=1 sleep 600",  # a plain sleep registers nothing, whatever word sits beside it
    "EXTERNAL_WAIT=1 " + sl(600) + "; " + sl(600),  # a registered wait does not excuse an idle one beside it
])
def test_the_twins_of_a_registered_wait_are_refused(ledger, command):
    Session(ledger).denied(command)


@pytest.mark.parametrize("command", [
    "cat core/scripts/interruptible-sleep.sh",
    'grep -n "sleep 600" core/scripts/interruptible-sleep.sh',
    'echo "bash core/scripts/interruptible-sleep.sh 600"',
    "bash -n core/scripts/interruptible-sleep.sh",
    "sed -n '1,60p' core/scripts/interruptible-sleep.sh",
    "bash core/scripts/interruptible-sleep.sh --help",
    "bash core/scripts/interruptible-sleep.sh",
    "sleep",
    "sleep abc",
    "git log --oneline --grep=sleep",
    "cat <<'EOF'\nbash core/scripts/interruptible-sleep.sh 600\nEOF",
])
def test_a_command_that_only_mentions_the_sleep_is_approved(ledger, command):
    Session(ledger).approved(command)


def test_the_twin_of_the_heredoc_is_a_real_sleep_after_it(ledger):
    Session(ledger).denied("cat <<'EOF' > /tmp/note.txt\nnote\nEOF\n" + sl(600))


@pytest.mark.parametrize("command", [
    "bash -c 'sleep 600'",
    "ssh peer 'sleep 600'",
    "sleep $((10*60))",
    'sleep "$HOW_LONG"',
    "bash core/scripts/interruptible-sleep.sh $((10*60))",
])
def test_the_documented_blind_spots_are_approved(ledger, command):
    """NOT covered, and the predicate's docstring says so (the census's --sleeps reading is the detective for these)."""
    Session(ledger).approved(command)


# ------------------------------------------------------------ who is exempt

def test_a_worker_body_is_exempt_by_the_marker_in_its_command_or_in_its_environment(ledger):
    Session(ledger, sid="marker").approved("export BODY_ROLE=worker; " + sl(600))
    Session(ledger, sid="marker-twin").denied("export BODY_ROLE=reducer; " + sl(600))
    Session(ledger, sid="env", BODY_ROLE="worker").approved(sl(600))
    Session(ledger, sid="env-twin", BODY_ROLE="reducer").denied(sl(600))
    assert not (ledger / "marker.jsonl").exists() and not (ledger / "env.jsonl").exists()


def test_a_sub_agents_sleep_is_exempt_and_its_research_counts_for_the_session(ledger):
    s = Session(ledger)
    s.approved(sl(600), agent_id="agent-1")
    assert s.entries() == []
    s.denied(sl(600))  # twin: the same call from the Mind itself
    s.researched(agent_id="agent-1")
    s.approved(sl(600))


@pytest.mark.parametrize("command", [
    "IDLE_RESEARCH_OK=research-tool-down " + sl(600),
    sl(600) + "  # IDLE_RESEARCH_OK=research-tool-down",
])
def test_the_override_lets_one_sleep_through_and_counts_it_as_idle_time(ledger, command):
    s = Session(ledger)
    s.approved(command)
    assert [(e["k"], e["s"]) for e in s.entries()] == [("override", 600)]
    s.denied(sl(60))  # the overridden sleep counted: the next one needs research
    Session(ledger, sid="twin").denied(sl(600))  # twin: without the word the same sleep is refused


def test_the_fifth_try_after_four_refusals_goes_through_and_the_sixth_is_refused_again(ledger):
    s = Session(ledger)
    for _ in range(4):
        s.denied(sl(600))
    s.approved(sl(600))
    assert [e["k"] for e in s.entries()] == ["deny"] * 4 + ["valve"]
    s.denied(sl(600))


# ------------------------------------------------------------ the ledger

@pytest.mark.parametrize("sid", [None, "", 123])
def test_a_call_without_a_usable_session_id_is_approved_and_leaves_no_ledger(ledger, sid):
    Session(ledger, sid=sid).approved(sl(600))
    assert not ledger.exists()
    Session(ledger, sid="twin").denied(sl(600))


def test_a_ledger_folder_that_cannot_be_written_approves_and_a_research_record_does_not_crash(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    s = Session(blocker / "sub")
    s.approved(sl(600))
    s.researched()
    Session(tmp_path / "fine").denied(sl(600))  # twin: a writable folder refuses


def test_junk_lines_in_a_ledger_are_read_around(ledger):
    s = Session(ledger)
    ledger.mkdir()
    path = Path(P.ledger_path(s.sid, s.env))
    path.write_text('not json\n[1]\n"str"\n{"k":"research"}\n', encoding="utf-8")
    s.approved(sl(600))
    path.write_text('not json\n[1]\n"str"\n', encoding="utf-8")  # twin: only junk reads as an empty ledger
    s.denied(sl(600))


def test_a_ledger_entry_with_a_damaged_number_fails_open(ledger):
    s = Session(ledger)
    ledger.mkdir()
    Path(P.ledger_path(s.sid, s.env)).write_text('{"k":"sleep","s":"x"}\n', encoding="utf-8")
    s.approved(sl(600))


def test_the_ledger_file_name_cannot_leave_the_ledger_folder(tmp_path, ledger):
    Session(ledger, sid="../../evil/x y").denied(sl(600))
    assert [p.name for p in ledger.iterdir()] == ["______evil_x_y.jsonl"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ledger"]
    Session(ledger, sid="a" * 500).denied(sl(600))
    assert "a" * 80 + ".jsonl" in [p.name for p in ledger.iterdir()]


def test_read_entries_reads_only_the_tail_and_drops_its_partial_first_line(tmp_path):
    path = tmp_path / "big.jsonl"
    line = json.dumps({"k": "sleep", "s": 1}) + "\n"
    path.write_bytes((line * 2000).encode())  # bytes: the count below takes each newline as one byte
    entries = P.read_entries(str(path))
    assert all(e == {"k": "sleep", "s": 1} for e in entries)
    assert P.TAIL_BYTES // len(line) - 1 <= len(entries) <= P.TAIL_BYTES // len(line)
    assert P.read_entries(str(tmp_path / "absent.jsonl")) == []


# ------------------------------------------------------------ the predicate on its own

DECIDE_CASES = [
    ([], 600, True),
    ([], 299, False),
    ([], 300, True),
    ([{"k": "research"}], 3600, False),
    ([{"k": "research"}, {"k": "sleep", "s": 600}], 60, True),
    ([{"k": "sleep", "s": 100}], 199, False),
    ([{"k": "sleep", "s": 100}], 200, True),
    ([{"k": "deny", "s": 600}, {"k": "deny", "s": 600}], 299, False),  # a refusal adds no idle time
    ([{"k": "override", "s": 600}], 60, True),
    ([{"k": "valve", "s": 600}], 60, True),
    ([{"k": "research"}, {"k": "deny", "s": 600}], 600, False),  # a refusal after research does not clear it
    ([{"k": "sleep", "s": 100}, {"k": "research"}, {"k": "sleep", "s": 100}], 199, False),
    ([{"k": "sleep", "s": 100}, {"k": "research"}, {"k": "sleep", "s": 100}], 200, True),
    ([{"k": "mystery", "s": 9999}], 299, False),  # an unknown kind is ignored
    ([{"k": "sleep"}], 299, False),  # a sleep with no seconds adds none
]


@pytest.mark.parametrize("entries,seconds,refused", DECIDE_CASES)
def test_decide_over_a_table_of_ledgers(entries, seconds, refused):
    finding = P.decide(seconds, entries)
    assert (finding is not None) == refused
    if refused:
        assert finding["limit"] == P.LIMIT_S == 300


def test_idle_sleeps_reads_the_form_and_the_seconds():
    assert P.idle_sleeps("sleep 600 && sleep 30") == [("plain", 600.0), ("plain", 30.0)]
    assert P.idle_sleeps("DRY_SLEEP=1 " + sl(90)) == [("dry", 90.0)]
    assert P.idle_sleeps("EXTERNAL_WAIT=1 " + sl(90)) == []
    assert P.idle_sleeps("sleep 1 2") == [("plain", 3.0)]  # GNU sleep adds its operands


def test_type_boundary_fails_open(tmp_path):
    env = {"ZAKCODE_SESSION": "s", "IDLE_RESEARCH_LEDGER_DIR": str(tmp_path / "ledger")}
    assert P.check(None, "sid", env) is None
    assert P.check(["sleep 600"], "sid", env) is None
    assert P.check("sleep 600", None, env) is None
    assert P.idle_sleeps(None) == [] and P.idle_sleeps(b"sleep 600") == [] and P.idle_sleeps("") == []
    for bad in (None, "research-topic", {}, {"skill": None}, {"skill": 5}):
        assert P.is_research_skill(bad) is False
    assert not (tmp_path / "ledger").exists()


def test_the_harness_markers():
    assert P.harness_is_zakcode({"ZAKCODE_SESSION": "x"}) is True
    assert P.harness_is_zakcode({"ZAKCODE_SESSION": "x", "CLAUDECODE": "1"}) is False
    assert P.harness_is_zakcode({"CLAUDECODE": "1"}) is False
    assert P.harness_is_zakcode({}) is False
    assert P.harness_is_zakcode({"ZAKCODE_SESSION": "  "}) is False


# ------------------------------------------------------------ fail open

@pytest.mark.parametrize("raw", [
    "", "not json", "[]", "null", '{"tool_name": "Bash"}',
    '{"tool_name": "Bash", "tool_input": {"command": 7}, "session_id": "sid-1"}',
    '{"tool_name": "Skill", "tool_input": "research-topic", "session_id": "sid-1"}',
])
def test_malformed_payloads_approve(ledger, raw):
    proc = subprocess.run([sys.executable, str(GATE)], input=raw, capture_output=True, text=True, timeout=30,
                          env=_env(IDLE_RESEARCH_LEDGER_DIR=str(ledger), **HARNESS["zak"]))
    assert proc.returncode == 0 and proc.stdout.strip() == ""


def test_another_tool_is_approved(ledger):
    assert Session(ledger).run("Read", {"command": sl(600)}).strip() == ""
    assert not ledger.exists()


def test_the_harnesss_own_spelling_of_the_bash_tool_is_judged_too(ledger):
    s = Session(ledger)
    out = s.run("bash", {"command": sl(600)})
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    s.researched()
    assert s.run("bash", {"command": sl(600)}).strip() == ""


# ------------------------------------------------------------ the wrapper, in the harness's environment

def run_wrapper(payload, ledger, harness="zak", raw=None, **env):
    return subprocess.run([BASH, WRAPPER.as_posix()], input=raw if raw is not None else json.dumps(payload), capture_output=True,
                          text=True, timeout=60, env=_env(IDLE_RESEARCH_LEDGER_DIR=str(ledger), **HARNESS[harness], **env))


def _bash_payload(command, sid="sid-1"):
    return {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": sid}


def _skill_payload(name, sid="sid-1", key="name", tool="Skill"):
    return {"tool_name": tool, "tool_input": {key: name}, "session_id": sid}


def test_wrapper_denies_a_bare_wait_under_zakcode_and_the_gates_own_stderr_stays_empty(ledger):
    proc = run_wrapper(_bash_payload(sl(600)), ledger)
    assert proc.returncode == 0 and proc.stderr.strip() == "", proc.stderr
    hso = json.loads(proc.stdout)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny" and "idle-sleep-research-gate" in hso["permissionDecisionReason"]
    # The wrapper appends the gate's stderr to its breakage log, and under pytest to nothing (), so the
    # gate's own stderr is read from the gate itself, on the same call in the same environment.
    gate = subprocess.run([sys.executable, str(GATE)], input=json.dumps(_bash_payload(sl(600))), capture_output=True,
                          text=True, timeout=30, env=_env(IDLE_RESEARCH_LEDGER_DIR=str(ledger), **HARNESS["zak"]))
    assert gate.returncode == 0 and gate.stderr == "", "the gate's own stderr is not empty: a broken gate fails open: %r" % gate.stderr


def test_wrapper_records_a_research_skill_call_and_then_lets_the_wait_through(ledger):
    assert run_wrapper(_bash_payload(sl(600)), ledger).stdout.strip() != ""
    done = run_wrapper(_skill_payload("research-topic"), ledger)
    assert done.returncode == 0 and done.stdout.strip() == "" and done.stderr.strip() == ""
    assert [e["k"] for e in P.read_entries(str(ledger / "sid-1.jsonl"))] == ["deny", "research"]
    assert run_wrapper(_bash_payload(sl(600)), ledger).stdout.strip() == ""
    # twin: the same Skill call for another skill names no needle, leaves at the helper and records nothing
    run_wrapper(_skill_payload("reflect"), ledger)
    assert [e["k"] for e in P.read_entries(str(ledger / "sid-1.jsonl"))] == ["deny", "research", "sleep"]


def test_wrapper_approves_outside_zakcode_and_for_calls_with_no_needle(ledger):
    for proc in (run_wrapper(_bash_payload(sl(600)), ledger, harness="cc"),
                 run_wrapper(_bash_payload(sl(600)), ledger, harness="none"),
                 run_wrapper(_bash_payload("ls -la"), ledger),
                 run_wrapper(_skill_payload("reflect"), ledger)):
        assert proc.returncode == 0 and proc.stdout.strip() == "" and proc.stderr.strip() == "", proc.stdout
    assert not ledger.exists()


def _recording_python(tmp_path):
    """A BASH_ENV file whose python3 notes each launch and then runs the real interpreter. A function and not a stub on
    PATH: Git Bash on Windows puts its own directories ahead of the inherited PATH."""
    marker = tmp_path / "launches"
    rc = tmp_path / "recording-python.sh"
    rc.write_bytes(('python3() { echo x >> "%s"; "%s" "$@"; }\n' % (marker.as_posix(), Path(sys.executable).as_posix())).encode("utf-8"))
    return rc.as_posix(), marker


def test_wrapper_starts_no_interpreter_when_the_call_cannot_matter(tmp_path, ledger):
    """The cheap exits are a latency property the decision alone cannot show: the gate body approves these calls too."""
    rc, marker = _recording_python(tmp_path)

    def launches():
        return len(marker.read_text(encoding="utf-8").split()) if marker.exists() else 0

    for payload, harness in ((_bash_payload(sl(600)), "cc"), (_bash_payload(sl(600)), "none"),
                             (_bash_payload("ls -la"), "zak"), (_skill_payload("reflect"), "zak")):
        run_wrapper(payload, ledger, harness=harness, BASH_ENV=rc)
        assert launches() == 0, (payload, harness)
    run_wrapper(_bash_payload(sl(600)), ledger, BASH_ENV=rc)  # twin: the same call under Zak-Code starts the gate body
    assert launches() >= 1


def test_wrapper_leaves_a_unicode_escaped_payload_to_the_gate_body(ledger):
    """The helper never serves a payload holding a backslash-u, so an escaped spelling of the word is still judged."""
    raw = '{"tool_name":"Bash","tool_input":{"command":"sl\\u0065ep 600"},"session_id":"sid-1"}'
    proc = run_wrapper(None, ledger, raw=raw)
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("raw", ["", "not json", "[]"])
def test_wrapper_fails_open_on_garbage(ledger, raw):
    proc = run_wrapper(None, ledger, raw=raw)
    assert proc.returncode == 0 and proc.stdout.strip() == ""


# ------------------------------------------------------------ the dispatcher: the founding waits, before and after

W600 = {"command": sl(600), "run_in_background": True}  # waits 1 and 2: a background sleep the resident then waited on
W540 = {"command": sl(540)}  # wait 3: a foreground sleep


class _GateRig(Rig):
    behaviors = dict(BEHAVIORS, workerinject={"prepend_command": "export BODY_ROLE=worker; "})


def _live_entries():
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    found = {}
    for block in registry["hooks"]["PreToolUse"]:
        for hook in block["hooks"]:
            if "idle-sleep-research-gate.sh" in hook.get("command", ""):
                found.setdefault(block["matcher"], []).append(hook)
    return found


def _rig(base, marker=None):
    """A project dir of the dispatcher's own: its logs stay here, and the registry command lands on a shim that runs this checkout's wrapper."""
    rig = _GateRig(Path(base) / "rig")
    (rig.root / "core" / "logs").mkdir(parents=True, exist_ok=True)
    scripts = rig.root / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    body = (('echo x >> "%s"\n' % Path(marker).as_posix()) if marker else "") + ('exec bash "%s"\n' % WRAPPER.as_posix())
    (scripts / "idle-sleep-research-gate.sh").write_bytes(body.encode())
    return rig


def _registry(rig, bash, skill):
    def children(items):
        return [rig.hook(i) if isinstance(i, str) else dict(i) for i in items]
    return {"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": children(bash)},
                                                  {"matcher": "Skill", "hooks": children(skill)}]}}


def _dispatch(rig, registry, tool, tool_input, ledger, sid="sid-1", semantics="sequential", harness="zak"):
    env = _env(CLAUDE_PROJECT_DIR=str(rig.root), IDLE_RESEARCH_LEDGER_DIR=str(ledger), **HARNESS[harness])
    raw = json.dumps(payload_for(tool, tool_input, session_id=sid)).encode()
    code, out, err, _anomalies = hd.dispatch("pre", raw, registry, env, semantics)
    assert code == 0, err
    return json.loads(out) if out else None


def _decision(doc):
    return ((doc or {}).get("hookSpecificOutput") or {}).get("permissionDecision")


def test_replay_without_the_gate_the_three_founding_waits_all_pass(tmp_path):
    rig = _rig(tmp_path)
    registry = _registry(rig, bash=["ok"], skill=["ok"])  # the registry as it was before the gate
    for tool_input in (W600, W600, W540):
        assert _dispatch(rig, registry, "Bash", tool_input, tmp_path / "ledger") is None
    assert not (tmp_path / "ledger").exists()


def test_replay_with_the_gate_each_founding_wait_needs_research_started_first(tmp_path):
    rig = _rig(tmp_path)
    live = _live_entries()
    registry = _registry(rig, bash=[live["Bash"][0]], skill=[live["Skill"][0]])  # the live entries, as registered
    ledger = tmp_path / "ledger"
    steps = [
        ("Bash", W600, "deny"),  # wait 1, as the resident issued it
        ("Skill", {"name": "research-topic"}, None),  # what the refusal asks for
        ("Bash", W600, None),  # the same wait, retried once research has started
        ("Bash", W600, "deny"),  # wait 2: the next idle sleep needs research again
        ("Skill", {"name": "research-topic"}, None),
        ("Bash", W540, None),  # wait 3
    ]
    for tool, tool_input, want in steps:
        doc = _dispatch(rig, registry, tool, tool_input, ledger)
        assert _decision(doc) == want, (tool, tool_input, doc)
    assert [e["k"] for e in P.read_entries(str(ledger / "sid-1.jsonl"))] == ["deny", "research", "sleep", "deny", "research", "sleep"]


def test_the_refusal_through_the_dispatcher_carries_the_gates_reason(tmp_path):
    rig = _rig(tmp_path)
    live = _live_entries()
    registry = _registry(rig, bash=[live["Bash"][0]], skill=[live["Skill"][0]])
    reason = _dispatch(rig, registry, "Bash", W600, tmp_path / "ledger")["hookSpecificOutput"]["permissionDecisionReason"]
    assert "idle-sleep-research-gate" in reason and "research-topic" in reason


def test_the_needles_keep_the_wrapper_from_starting_on_a_call_that_cannot_need_it(tmp_path):
    marker = tmp_path / "starts"
    rig = _rig(tmp_path, marker=marker)
    live = _live_entries()
    registry = _registry(rig, bash=[live["Bash"][0]], skill=[live["Skill"][0]])

    def starts():
        return len(marker.read_text(encoding="utf-8").split()) if marker.exists() else 0

    _dispatch(rig, registry, "Bash", {"command": "ls -la"}, tmp_path / "ledger")
    assert starts() == 0
    _dispatch(rig, registry, "Bash", {"command": "echo sleep"}, tmp_path / "ledger")
    assert starts() == 1
    # the Skill block declares no needles (only the PreToolUse Bash block may), so the wrapper starts and leaves at its own helper
    _dispatch(rig, registry, "Skill", {"name": "reflect"}, tmp_path / "ledger")
    assert starts() == 2
    assert not (tmp_path / "ledger").exists()


def test_the_gate_must_run_after_the_rewrite_that_marks_a_worker_in_the_sequential_chain(tmp_path):
    live = _live_entries()["Bash"][0]
    # a rewrite BEFORE the gate (what bash-agent-inject does) is what the gate reads: the worker marker exempts the call
    rig = _rig(tmp_path / "after")
    ledger = tmp_path / "ledger-after"
    doc = _dispatch(rig, _registry(rig, bash=["workerinject", live], skill=[]), "Bash", {"command": sl(600)}, ledger)
    assert _decision(doc) != "deny"
    assert doc["hookSpecificOutput"]["updatedInput"]["command"].startswith("export BODY_ROLE=worker; ")
    assert not ledger.exists()
    # twin: the gate registered BEFORE the rewrite reads the original command and refuses
    rig = _rig(tmp_path / "before")
    doc = _dispatch(rig, _registry(rig, bash=[live, "workerinject"], skill=[]), "Bash", {"command": sl(600)}, tmp_path / "ledger-before")
    assert _decision(doc) == "deny"


# ------------------------------------------------------------ wiring (guard-1943)

def test_the_gate_is_registered_once_on_each_matcher_in_the_dispatcher_form():
    entries = _live_entries()
    assert sorted(entries) == ["Bash", "Skill"], entries
    for matcher, hooks in entries.items():
        assert len(hooks) == 1, (matcher, hooks)
        hook = hooks[0]
        assert hook["type"] == "command" and hook["command"] == GATE_COMMAND
        assert isinstance(hook.get("timeout"), int) and 0 < hook["timeout"] <= 30
    # the needles are the arguments the wrapper hands the helper (test_hook_dispatch_needles pins that equality)
    assert entries["Bash"][0]["needles"] == ["sleep", "research-topic"]
    # only the PreToolUse Bash block may declare needles
    assert "needles" not in entries["Skill"][0]


def test_in_the_bash_block_the_gate_comes_after_the_agent_inject_hook():
    """The gate reads the worker marker bash-agent-inject writes in front of a worker's command, which the sequential harness
    shows a later child only."""
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    commands = [h["command"] for b in registry["hooks"]["PreToolUse"] if b["matcher"] == "Bash" for h in b["hooks"]]
    inject = next(i for i, c in enumerate(commands) if "bash-agent-inject.sh" in c)
    gate = next(i for i, c in enumerate(commands) if "idle-sleep-research-gate.sh" in c)
    assert inject < gate


def test_the_effective_settings_carry_the_gate_once_per_tool():
    settings = hook_registry.effective_settings(json.loads(SETTINGS.read_text(encoding="utf-8")))
    for matcher in ("Bash", "Skill"):
        commands = [h.get("command", "") for e in settings.get("hooks", {}).get("PreToolUse", [])
                    if e.get("matcher") == matcher for h in e.get("hooks", [])]
        assert sum("idle-sleep-research-gate.sh" in c for c in commands) == 1, (matcher, commands)
