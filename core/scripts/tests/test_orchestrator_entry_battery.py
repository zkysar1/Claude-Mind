"""Tests for orchestrator-entry-battery.py ().

Covers: clean run (nothing actionable), WM-slot detection, file-presence
detection (compact-checkpoint / pending-agents), fail-open on missing agent
binding, and JSON emit shape.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "orchestrator_entry_battery", SCRIPTS / "orchestrator-entry-battery.py"
)
oeb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oeb)


def _run(capsys, agent=None, wm_path=None, as_json=True):
    rc = oeb.run(agent, wm_path, as_json)
    out = capsys.readouterr().out
    assert rc == 0
    if as_json:
        return json.loads(out.splitlines()[0])
    return out


@pytest.fixture()
def init_markers(tmp_path, monkeypatch):
    """Three PRESENT `.initialized` markers, wired into the battery's one seam.

    An INITIALIZED world is the default: the init-markers check (2026-09-20)
    reads three real paths, and without this every "clean run" test below would
    dispatch init against whatever this box happens to hold for "testagent".
    Returns the {tier: Path} dict so a test can remove one.
    """
    markers = {}
    for tier in ("world", "agent", "meta"):
        d = tmp_path / "markers" / tier
        d.mkdir(parents=True)
        (d / ".initialized").touch()
        markers[tier] = d / ".initialized"
    monkeypatch.setattr(oeb, "_init_marker_paths", lambda agent: dict(markers))
    return markers


@pytest.fixture()
def fake_state_dir(tmp_path, monkeypatch, init_markers):
    state = tmp_path / "agents" / "testagent" / "session"
    state.mkdir(parents=True)
    import _paths

    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: state)
    # The body_manners row answers only on a box where the vessel's body verb exists (): pin it silent so
    # these tests read the same on a vessel box as on a fleet box. Its own tests are in test_body_manners.py.
    import body_manners

    monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    return state


def _empty_wm(tmp_path):
    p = tmp_path / "wm.yaml"
    p.write_text("slots: {}\n", encoding="utf-8")
    return str(p)


def test_clean_run_no_actionable(fake_state_dir, tmp_path, capsys):
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    assert rep["checks"] == len(oeb.ENTRY_CHECKS) == 9
    assert rep["actionable"] == []
    assert "error" not in rep


def test_wm_slot_detection(fake_state_dir, tmp_path, capsys):
    wm = tmp_path / "wm.yaml"
    wm.write_text(
        'slots:\n  pending_phase_6_spark: {"goal_id": "g-x", "outcome": "deep"}\n'
        '  blocked_sleep_until: "2026-07-18T09:00:00"\n',
        encoding="utf-8",
    )
    rep = _run(capsys, agent="testagent", wm_path=str(wm))
    names = [e["name"] for e in rep["actionable"]]
    assert names == ["pending_phase_6_spark", "blocked_sleep_until"]
    spark = rep["actionable"][0]
    assert spark["phase"] == "-0.5c.2"
    assert spark["payload"]["goal_id"] == "g-x"
    # item 384: the battery decides the row; no record and no diary is a fire
    assert spark["payload"]["decision"] == "fire"
    assert "DECISION: fire" in spark["dispatch"]


def test_file_presence_detection(fake_state_dir, tmp_path, capsys):
    (fake_state_dir / "compact-checkpoint.yaml").write_text("slots: {}\n")
    (fake_state_dir / "pending-agents.yaml").write_text("agents: []\n")
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    names = [e["name"] for e in rep["actionable"]]
    # Protocol order: pending-agents (-0.5a) before compact-checkpoint (-0.5c)
    assert names == ["pending_agents", "compact_checkpoint"]
    assert rep["actionable"][1]["payload"]["path"].endswith("compact-checkpoint.yaml")


def test_a_notice_that_prime_never_showed_is_shown_here(fake_state_dir, tmp_path, capsys):
    """/prime step 5.4 is the only step that shows session/recovery-notice, and most starts never reach it
    (g-391-421). The row carries the text itself and prime's own command, which shows the notice once and deletes it."""
    notice = fake_state_dir / "recovery-notice"
    notice.write_text("this start: today's report is due\n", encoding="utf-8")
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    assert [e["name"] for e in rep["actionable"]] == ["recovery_notice"]
    row = rep["actionable"][0]
    assert row["payload"] == {"notice": "this start: today's report is due"}
    # the composed caller lifts the dispatch and not the payload, so the command has to be in it
    command = row["dispatch"].split("`")[1]
    assert any(command in d for f in rep["findings"] for d in f["detail"])
    assert notice.exists(), "the battery only reads"
    shown = subprocess.run([BASH, "-c", command], cwd=tmp_path, capture_output=True, text=True,
                           env={**os.environ, "MIND_AGENT": "testagent"})
    assert shown.stdout == "this start: today's report is due\n" and shown.returncode == 0, shown
    assert _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))["actionable"] == []


def test_an_empty_notice_is_silent(fake_state_dir, tmp_path, capsys):
    (fake_state_dir / "recovery-notice").write_text(" \n", encoding="utf-8")
    assert _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))["actionable"] == []


def test_the_notice_comes_after_the_boot_rows_and_before_the_goal_work(fake_state_dir, tmp_path, capsys, init_markers):
    init_markers["meta"].unlink()
    for name in ("recovery-notice", "pending-agents.yaml"):
        (fake_state_dir / name).write_text("agents: []\n", encoding="utf-8")
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    assert [e["name"] for e in rep["actionable"]] == ["world_not_initialized", "recovery_notice", "pending_agents"]


def test_null_string_slot_not_actionable(fake_state_dir, tmp_path, capsys):
    wm = tmp_path / "wm.yaml"
    wm.write_text('slots:\n  pending_phase_6_spark: "null"\n', encoding="utf-8")
    rep = _run(capsys, agent="testagent", wm_path=str(wm))
    assert rep["actionable"] == []


def test_no_agent_binding_fails_open(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    rep = _run(capsys, agent=None, wm_path=_empty_wm(tmp_path))
    assert "no_agent_binding" in rep.get("error", "")
    assert rep["actionable"] == []


def test_human_output_footer(fake_state_dir, tmp_path, capsys):
    out = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path), as_json=False)
    assert "all 9 entry checks clean" in out
    assert "always-run entry calls" in out
    assert "idle-tick.sh (-0.5e)" in out


def _bare_python_entries(footer):
    """Words naming a .py without the `py -3 core/scripts/` form a skill phase uses."""
    words = footer.split()
    return [
        w for i, w in enumerate(words)
        if ".py" in w
        and not (w.startswith("core/scripts/") and w.endswith(".py") and words[i - 2:i] == ["py", "-3"])
    ]


def test_footer_spells_the_interpreter_for_every_python_entry(fake_state_dir, tmp_path, capsys):
    """: after an autocompact the footer is the only copy of the entry
    protocol in context, and a bare `<name>.py` was run as `bash <name>.py` at two
    consecutive re-entries (rc=2). Every .py entry carries `py -3 core/scripts/`
    and names a script that exists."""
    out = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path), as_json=False)
    footer = next(line for line in out.splitlines() if "always-run entry calls" in line)
    assert ".py" in footer
    assert _bare_python_entries(footer) == []
    for w in footer.split():
        if w.endswith(".py"):
            assert (SCRIPTS.parents[1] / w).is_file(), w
    # non-vacuity: the checker does flag the pre-fix shape
    assert _bare_python_entries("quiescence-cycle-cache.py check -> idle-tick.sh") == ["quiescence-cycle-cache.py"]


def test_footer_carries_the_dry_spin_guard_in_protocol_order(fake_state_dir, tmp_path, capsys):
    """: aspirations/SKILL.md Phase -0.5e.0c runs dry-spin-guard.py check
    between the dry-idle cache (-0.5e.0b) and idle-tick (-0.5e), but the footer,
    the one line that survives an autocompact, omitted it, so a compacted
    re-entry skipped the guard forever."""
    out = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path), as_json=False)
    footer = next(line for line in out.splitlines() if "always-run entry calls" in line)
    guard = "py -3 core/scripts/dry-spin-guard.py check (-0.5e.0c)"
    assert guard in footer, footer
    assert (footer.index("dry-idle-cycle-cache.py check (-0.5e.0b)")
            < footer.index(guard) < footer.index("idle-tick.sh (-0.5e)")), footer


def test_payload_truncation_preserves_short_machine_keys(fake_state_dir, tmp_path, capsys):
    """: a long `summary` written BEFORE set_at/expires_at must not
    push them past the 400-char human-mode cap — Phase -0.5a0's contract is
    that the payload on the line IS the read (no wm re-read)."""
    wm = tmp_path / "wm.yaml"
    long_summary = "x" * 600
    wm.write_text(
        "slots:\n"
        '  pending_phase_6_spark: {"goal_id": "g-y", "outcome": "deep",'
        f' "source": "world", "summary": "{long_summary}",'
        ' "expires_at": "2026-07-18T02:00:00", "set_at": "2026-07-18T01:00:00"}\n',
        encoding="utf-8",
    )
    out = _run(capsys, agent="testagent", wm_path=str(wm), as_json=False)
    line = next(l for l in out.splitlines() if "pending_phase_6_spark" in l)
    assert '"set_at": "2026-07-18T01:00:00"' in line
    assert '"expires_at": "2026-07-18T02:00:00"' in line
    assert '"goal_id": "g-y"' in line
    assert "…" in line  # the cap still fires — it eats only the prose tail


def test_payload_str_short_dict_order_stable():
    """All-short dicts pass through untruncated with keys intact."""
    s = oeb._payload_str({"a": 1, "b": "short"})
    assert s == '{"a": 1, "b": "short"}'


# --- the composed-caller seam (2026-08-18, ) -----------------------
#
# Every test above pins what the battery COMPUTES into `actionable`. None pinned
# whether that reaches iteration-open.py, which composes this script as its
# `entry-checks` stage and lifts payload["findings"] / payload["blind"] BY NAME.
# Emitting only `actionable` made this stage structurally silent inside
# `iteration-open.sh --apply`. It was one of TWO such stages (the other being
# precheck-sentinel-battery, fixed in the same pass); only
# precheck-always-run-battery already emitted `findings`, and that one working
# sibling kept the wrapper's FINDINGS section non-empty on most runs, so nothing
# ever looked dead — guard-4243.


def _load_iteration_open():
    s = importlib.util.spec_from_file_location(
        "iteration_open", SCRIPTS / "iteration-open.py"
    )
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def test_actionable_checks_reach_the_composed_caller(fake_state_dir, tmp_path, capsys):
    """An ACTIONABLE entry check must survive the hop into iteration-open."""
    wm = tmp_path / "wm.yaml"
    wm.write_text('slots:\n  blocked_sleep_until: "2026-08-18T09:00:00"\n',
                  encoding="utf-8")
    report = _run(capsys, agent="testagent", wm_path=str(wm))
    assert report["actionable"], "precondition: the slot is actionable"

    itopen = _load_iteration_open()
    lifted = itopen._findings_from("entry-checks", report)
    assert len(lifted) == len(report["actionable"]), (
        "every actionable check must reach the composed caller -- if this is "
        "empty the stage is invisible inside iteration-open again and its run "
        "renders as an all-clear"
    )
    assert all(f["detail"] for f in lifted), "a finding with no detail is unactionable"

    # NEGATIVE CONTROL: the pre-fix payload must lift NOTHING. Without it this
    # test passes for a trivially green reason and cannot detect the regression
    # it exists for (guard-2903/guard-2536: assert the path was REACHED).
    pre_fix = {k: v for k, v in report.items() if k != "findings"}
    assert itopen._findings_from("entry-checks", pre_fix) == [], (
        "the pre-fix shape must lift ZERO, or this test cannot fail for the "
        "right reason"
    )


def test_fail_open_reports_blind_rather_than_clean(tmp_path, capsys, monkeypatch):
    """Fail-open must not read as fail-SILENT to the composed caller.

    Zero findings AND zero blind is indistinguishable from a genuinely clean
    run, which would defeat iteration-open's own "N lane(s) blind" branch
    (guard-4093).
    """
    monkeypatch.delenv("MIND_AGENT", raising=False)
    report = _run(capsys, agent="", wm_path=str(tmp_path / "nope.yaml"))
    assert report.get("error"), "no agent binding is an error condition"

    itopen = _load_iteration_open()
    assert itopen._blind_from("entry-checks", report), (
        "an errored battery must surface as BLIND, else its failure renders "
        "as an all-clear"
    )
    assert itopen._findings_from("entry-checks", report) == [], (
        "and it must not manufacture findings it never computed"
    )


# --- a world that was never initialized (2026-09-20) --------------------------
#
# State RUNNING is set by /start, which then chains into boot, whose Phase -2 runs
# the init scripts. Measured 2026-09-19 on a served loop: the model loaded boot,
# answered with text, and every later turn ran THIS loop in a world with no meta
# tier. The battery ran each turn and said nothing; the selector failed 9 of 9.


def test_an_initialized_world_dispatches_nothing(fake_state_dir, tmp_path, capsys):
    """The fleet-wide false-positive guard: this battery runs on every live agent
    every iteration, so a healthy world MUST stay silent."""
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    assert [e["name"] for e in rep["actionable"]] == []
    assert rep["blind"] == []


def test_a_missing_marker_dispatches_init_and_names_the_tier(
        fake_state_dir, init_markers, tmp_path, capsys):
    """POSITIVE CONTROL (guard-5501: a diagnostic's silence proves nothing until
    it is shown to FIRE). The sample-4 shape: agent planted, world+meta never run."""
    init_markers["world"].unlink()
    init_markers["meta"].unlink()
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    hit = [e for e in rep["actionable"] if e["name"] == "world_not_initialized"]
    assert len(hit) == 1
    assert hit[0]["payload"] == {"missing": ["meta", "world"], "present": ["agent"]}
    assert "init-mind.sh" in hit[0]["dispatch"], "the dispatch must carry the command"
    assert rep["actionable"][0]["name"] == "world_not_initialized", (
        "it is FIRST: nothing after it means anything in an uninitialized world")


def test_the_dispatch_reaches_the_composed_caller(
        fake_state_dir, init_markers, tmp_path, capsys):
    """iteration-open lifts payload['findings'] BY NAME; an actionable the composed
    path cannot see is the g-115-6618 defect all over again."""
    init_markers["meta"].unlink()
    report = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    lifted = _load_iteration_open()._findings_from("entry-checks", report)
    assert any(f["name"] == "world_not_initialized" for f in lifted), lifted


def test_an_unresolvable_root_is_blind_never_a_false_dispatch(
        fake_state_dir, tmp_path, capsys, monkeypatch):
    """"I cannot tell" is not "it is missing". Dispatching init on a box whose
    world root does not resolve would send every agent there to run init."""
    monkeypatch.setattr(oeb, "_init_marker_paths",
                        lambda agent: {"world": None, "agent": None, "meta": None})
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    assert not [e for e in rep["actionable"] if e["name"] == "world_not_initialized"]
    blind = [b for b in rep["blind"] if b["name"] == "world_not_initialized"]
    assert len(blind) == 1 and "unresolved" in blind[0]["reason"]


def test_human_line_carries_the_runnable_command(
        fake_state_dir, init_markers, tmp_path, capsys):
    """The model reads the HUMAN line. The command must be on it verbatim, so the
    cue lands on an action the model already takes (run what the battery names)."""
    init_markers["meta"].unlink()
    out = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path), as_json=False)
    line = next(l for l in out.splitlines() if "world_not_initialized" in l)
    assert "bash core/scripts/init-mind.sh $MIND_AGENT" in line
    assert '"missing": ["meta"]' in line


# --- a RUNNING autonomous loop whose persona write was skipped () --
#
# Boot Phase -1 is the only persona write on the autonomous path. Measured 3 of 3
# examined (two served runs, one live vessel): RUNNING + autonomous with
# persona-active "false" -- the provisioner's pre-/start reset -- for the whole
# run, which a vessel folds as NOT ready.


def _session(state_dir, state="RUNNING", mode="autonomous", persona="false"):
    for name, value in (("agent-state", state), ("agent-mode", mode),
                        ("persona-active", persona)):
        p = state_dir / name
        if value is None:
            if p.exists():
                p.unlink()
        else:
            p.write_text(value + "\n", encoding="utf-8")


def _persona_hits(rep):
    return [e for e in rep["actionable"] if e["name"] == "persona_not_active"]


def test_running_autonomous_with_persona_false_dispatches_the_boot_step(
        fake_state_dir, tmp_path, capsys):
    """POSITIVE CONTROL (the goal's check, guard-5501): a world constructed to
    hold the measured state -- RUNNING, autonomous, persona-active "false" --
    is reported, so the silence of a healthy fleet means something."""
    _session(fake_state_dir)
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    hit = _persona_hits(rep)
    assert len(hit) == 1
    assert hit[0]["payload"] == {"agent_state": "RUNNING", "agent_mode": "autonomous",
                                 "persona_active": "false"}
    assert hit[0]["phase"] == "boot -1"


def test_an_unset_persona_is_also_reported(fake_state_dir, tmp_path, capsys):
    """Unset is ON to the framework but NOT ready to a vessel; after boot
    Phase -1 it is never unset, so absence under a RUNNING loop is the same skip."""
    _session(fake_state_dir, persona=None)
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    hit = _persona_hits(rep)
    assert len(hit) == 1 and hit[0]["payload"]["persona_active"] == "unset"


@pytest.mark.parametrize("state,mode,persona", [
    ("RUNNING", "autonomous", "true"),   # booted: the healthy fleet case
    ("RUNNING", "autonomous", "TRUE"),   # case-insensitive, as the vessel reads it
    ("IDLE", "autonomous", "false"),     # before /start flips RUNNING
    ("RUNNING", "assistant", "false"),   # not the autonomous path
    (None, None, None),                  # an uninitialized agent
])
def test_no_dispatch_outside_the_skipped_write_state(
        fake_state_dir, tmp_path, capsys, state, mode, persona):
    """The fleet-wide false-positive guard: this runs every iteration on every
    live agent, so everything but the defect state must stay silent."""
    _session(fake_state_dir, state=state, mode=mode, persona=persona)
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    assert _persona_hits(rep) == []


@pytest.mark.parametrize("signal", ["stop-requested", "stop-loop", "stop-checkpoint.json"])
def test_a_stop_in_flight_suppresses_the_dispatch(
        fake_state_dir, tmp_path, capsys, signal):
    """A stop owns the session files until it lands; the dispatch must never race it."""
    _session(fake_state_dir)
    (fake_state_dir / signal).write_text("", encoding="utf-8")
    rep = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    assert _persona_hits(rep) == []


def test_persona_dispatch_carries_the_command_and_reaches_the_composed_caller(
        fake_state_dir, tmp_path, capsys):
    """The model reads the HUMAN line, and iteration-open lifts findings BY NAME;
    the dispatch must survive both hops."""
    _session(fake_state_dir)
    out = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path), as_json=False)
    line = next(l for l in out.splitlines() if "persona_not_active" in l)
    assert "bash core/scripts/session-persona-set.sh true" in line
    report = _run(capsys, agent="testagent", wm_path=_empty_wm(tmp_path))
    lifted = _load_iteration_open()._findings_from("entry-checks", report)
    assert any(f["name"] == "persona_not_active" for f in lifted), lifted


# --- Phase -0.5c.2 decided here (LLM-reduction item 384) ---------------------
#
# The battery runs spark-fire-dedup's decide() on a non-null pending_phase_6_spark and puts
# `decision` + `why` in the payload; the dispatch text is the protocol, so aspirations/SKILL.md
# keeps a pointer and the old pseudocode moved to core/config/orchestrator-branches/. These
# run run() end to end on a temp WM file and a temp diary; nothing touches a live store.

SPARK_NOW = "2026-08-05T05:30:00"


@pytest.fixture()
def spark_env(fake_state_dir, tmp_path, monkeypatch):
    """A fixed battery clock and a writer for the WM file the battery reads."""
    monkeypatch.setattr(oeb, "_now_iso", lambda: SPARK_NOW)

    def write(sentinel, fired=None):
        slots = {"pending_phase_6_spark": sentinel}
        if fired is not None:
            slots["spark_fired_session"] = fired
        wm = tmp_path / "wm-spark.yaml"
        wm.write_text(json.dumps({"slots": slots}), encoding="utf-8")  # JSON is YAML
        return str(wm)

    return write


def _spark_entry(capsys, wm, as_json=True):
    rep = _run(capsys, agent="testagent", wm_path=wm, as_json=as_json)
    if not as_json:
        return rep
    return next(e for e in rep["actionable"] if e["name"] == "pending_phase_6_spark")


DEEP = {"goal_id": "g-335-717", "outcome": "deep", "source": "world", "summary": "s",
        "set_at": "2026-08-05T05:21:32", "expires_at": "2026-08-05T06:21:32"}


def test_a_deep_sentinel_fired_after_set_at_is_a_skip(spark_env, capsys):
    e = _spark_entry(capsys, spark_env(DEEP, {"g-335-717": "2026-08-05T05:25:00"}))
    assert e["payload"]["decision"] == "skip"
    assert "spark_fired_session" in e["payload"]["why"]
    assert "do not fire it again" in e["dispatch"]
    assert "echo null | bash core/scripts/verified-wm-set.sh pending_phase_6_spark" in e["dispatch"]


def test_a_deep_sentinel_never_fired_is_a_fire(spark_env, capsys):
    e = _spark_entry(capsys, spark_env(DEEP, {"g-other": "2026-08-05T05:25:00"}))
    assert e["payload"]["decision"] == "fire"
    assert "invoke /aspirations-spark with the payload's goal_id, source and summary" in e["dispatch"]
    for key in ("goal_id", "source", "summary"):
        assert e["payload"][key] == DEEP[key], "the spark's arguments stay in the payload"


def test_a_deep_sentinel_past_its_ttl_is_still_decided_by_the_record(spark_env, capsys, monkeypatch):
    """guard-2620: expiry is a clock event. Past expires_at, a deep sentinel with no record
    fires and one with a record inside its window skips; neither is cleared on the clock."""
    monkeypatch.setattr(oeb, "_now_iso", lambda: "2026-08-05T06:25:00")
    assert _spark_entry(capsys, spark_env(DEEP, {}))["payload"]["decision"] == "fire"
    inside = {"g-335-717": "2026-08-05T05:40:00"}
    assert _spark_entry(capsys, spark_env(DEEP, inside))["payload"]["decision"] == "skip"


def test_a_routine_sentinel_past_its_ttl_is_clear_expired(spark_env, capsys, monkeypatch):
    monkeypatch.setattr(oeb, "_now_iso", lambda: "2026-08-05T06:25:00")
    e = _spark_entry(capsys, spark_env(dict(DEEP, outcome="routine")))
    assert e["payload"]["decision"] == "clear-expired"
    assert "aspirations-spark" not in e["dispatch"].split("DECISION:")[1]


def test_a_routine_sentinel_inside_its_ttl_is_clear_routine(spark_env, capsys):
    e = _spark_entry(capsys, spark_env(dict(DEEP, outcome="routine")))
    assert e["payload"]["decision"] == "clear-routine"


def test_a_broken_diary_path_fails_to_fire(spark_env, fake_state_dir, capsys):
    """An unreadable diary is no corroboration, so an absent record fires: the battery fails
    the way the check does, never to a skip."""
    (fake_state_dir / "execution-diary.jsonl").mkdir()  # a directory where the file goes
    assert _spark_entry(capsys, spark_env(DEEP, {}))["payload"]["decision"] == "fire"


def test_the_agent_diary_corroborates_an_absent_record(spark_env, fake_state_dir, capsys):
    """The battery reads the bound agent's own diary (state_dir/execution-diary.jsonl)."""
    row = {"entry_type": "observation", "goal_id": "g-335-717", "timestamp": "2026-08-05T05:24:00",
           "content": "worker-spark-replay: checked, 0 observations"}
    (fake_state_dir / "execution-diary.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    e = _spark_entry(capsys, spark_env(DEEP, {}))
    assert e["payload"]["decision"] == "skip"
    assert "execution diary" in e["payload"]["why"]


def test_a_fired_map_stored_as_json_text_is_read(spark_env, capsys):
    e = _spark_entry(capsys, spark_env(DEEP, json.dumps({"g-335-717": "2026-08-05T05:25:00"})))
    assert e["payload"]["decision"] == "skip"


def test_an_internal_error_is_unknown_never_skip(spark_env, capsys, monkeypatch):
    def boom():
        raise RuntimeError("no module")

    monkeypatch.setattr(oeb, "_load_spark_dedup", boom)
    e = _spark_entry(capsys, spark_env(DEEP, {"g-335-717": "2026-08-05T05:25:00"}))
    assert e["payload"]["decision"] == "unknown"
    assert oeb.SPARK_BY_HAND in e["dispatch"]
    assert (SCRIPTS.parents[1] / oeb.SPARK_BY_HAND).is_file(), "the unknown branch names a file that exists"


def test_a_sentinel_that_is_not_a_mapping_is_unknown(spark_env, capsys):
    e = _spark_entry(capsys, spark_env("g-335-717"))
    assert e["payload"] == "g-335-717", "a non-mapping payload is passed through unchanged"
    assert "DECISION: unknown" in e["dispatch"]


def test_the_human_line_carries_the_decision(spark_env, capsys):
    out = _spark_entry(capsys, spark_env(DEEP, {}), as_json=False)
    line = next(ln for ln in out.splitlines() if ln.startswith("▸ ENTRY: pending_phase_6_spark"))
    assert '"decision": "fire"' in line
    assert "DECISION: fire (no recorded fire for g-335-717" in line


def test_the_decision_reaches_the_composed_caller(spark_env, capsys):
    rep = _run(capsys, agent="testagent", wm_path=spark_env(DEEP, {"g-335-717": "2026-08-05T05:25:00"}))
    finding = next(f for f in rep["findings"] if f["name"] == "pending_phase_6_spark")
    assert "DECISION: skip" in finding["detail"][0]
