""": a world overlay adds labeled human-only classes to the notification routing gate.

The incident: a vulnerability-scanner alarm (hundreds of HIGH findings on two production hosts) was sent
as --category update and suppressed to the findings board, because no core human-only class names that
vocabulary. `core/` cannot carry one deployment's alarm vocabulary, so the world supplies it:
`world/config/notification-routing-overlay.yaml` -> `human_only_patterns: [{label, regex}]`.

Three populations are kept apart, because collapsing any pair defeats the change:

  overlay present + text matches  -> SEND under EVERY fleet category, reason names the overlay label
  overlay absent / unreadable     -> identical to the core tuple alone (the old behaviour, pinned)
  a bad ENTRY                     -> skipped and reported; its neighbours still apply

The alarm text is fictional ("Acme Scanner", example.invalid hosts; shape from g-115-11003) and has no core class word, so
the SUPPRESS half is a real positive control: without it a gate that sent everything would pass.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _world_config  # noqa: E402
import notification_routing_gate as gate  # noqa: E402
from notification_routing_gate import SEND, SUPPRESS, decide  # noqa: E402

FLEET = ("info", "update", "completion", "blocker")

ALARM_SUBJECT = "Acme Scanner: 676 HIGH findings on host app-01.example.invalid"
ALARM_BODY = ("Acme Scanner reports 676 HIGH findings on app-01.example.invalid and 669 HIGH findings on "
              "app-02.example.invalid. Both hosts run a deprecated machine image. "
              "Findings list: https://scanner.example.invalid/findings/1")

OVERLAY = ("human_only_patterns:\n"
           "  - label: security exposure\n"
           "    regex: '\\bHIGH findings?\\b|\\bvulnerab\\w*'\n")

# Core classes are matched first and keep their label; one sample per case below.
CORE_SAMPLES = [
    ("update", "rotate the api key", "credential grant"),
    ("info", "invoice overdue", "billing / spend"),
    ("blocker", "needs a captcha", "captcha / anti-bot"),
]

# (category, subject, body, verdict) measured on the gate as it stood BEFORE the overlay existed: 12 rows plus
# the alarm, replayed against the pre-change module and the changed one with no overlay file, 0 verdicts
# differing. This frozen table, not a second call into the code under test, is what "absent overlay == core
# tuple" is pinned against.
LEGACY = [
    ("info", "routine subject", "routine body", SUPPRESS),
    ("update", "Lambda failing", "retry loop exhausted, restarting service", SUPPRESS),
    ("completion", "done", "all green", SUPPRESS),
    ("blocker", "stuck", "waiting on a retry", SUPPRESS),
    ("decision-needed", "pick one", "a or b", SEND),
    ("user-digest", "digest", "three goals waiting", SEND),
    ("reply", "answer", "here you go", SEND),
    ("surprise", "unknown category", "anything", SEND),
    ("update", "rotate the api key", "a credential", SEND),
    ("info", "invoice overdue", "billing", SEND),
    ("blocker", "needs a captcha", "human verification", SEND),
    ("update", "IAM", "user/acme-fleet-agent was denied", SEND),
    ("update", ALARM_SUBJECT, ALARM_BODY, SUPPRESS),
]

# Overlay states that must leave every LEGACY verdict alone: no file, an overlay that matches none of the
# rows, and the real security overlay (whose vocabulary only the alarm row uses, and that row is excluded
# below because it is the one verdict the overlay is MEANT to change).
ADDS_NOTHING_HERE = {
    "absent": None,
    "matches-nothing": "human_only_patterns:\n  - {label: x, regex: 'zzz-never-matches'}\n",
    "security-overlay": OVERLAY,
}


@pytest.fixture(autouse=True)
def _no_gate_firings(monkeypatch):
    """Keep this file's CLI subprocesses out of the production firings store.

    _gate_log is silent under pytest, but test_candidate_transition_gate.py sets GATE_LOG_ALLOW_PYTEST=1 at
    import, which lifts that for every test collected in the same session; a child process inherits it."""
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    w = tmp_path / "world"
    (w / "config").mkdir(parents=True)
    monkeypatch.setenv("MIND_WORLD", str(w))
    _world_config.clear_cache()
    yield w
    _world_config.clear_cache()


def write_overlay(world: Path, text: str) -> Path:
    p = world / "config" / "notification-routing-overlay.yaml"
    p.write_text(text, encoding="utf-8")
    return p


# -- the incident ------------------------------------------------------------------------------

@pytest.mark.parametrize("cat", FLEET)
def test_the_alarm_is_suppressed_today_without_an_overlay(world, cat):
    """The positive control: the incident reproduces on the core tuple alone, under all four fleet categories."""
    verdict, reason, dest = decide(cat, ALARM_SUBJECT, ALARM_BODY)
    assert verdict == SUPPRESS, reason
    assert dest


@pytest.mark.parametrize("cat", FLEET)
def test_the_overlay_escalates_the_alarm_under_every_fleet_category_and_names_its_label(world, cat):
    write_overlay(world, OVERLAY)
    verdict, reason, dest = decide(cat, ALARM_SUBJECT, ALARM_BODY)
    assert verdict == SEND, reason
    assert dest is None
    assert "'security exposure'" in reason and "(world overlay)" in reason, reason


def test_text_the_overlay_does_not_name_is_still_suppressed(world):
    """LOAD-BEARING NEGATIVE (): the overlay adds classes, it does not turn the gate into send-everything."""
    write_overlay(world, OVERLAY)
    for cat in FLEET:
        verdict, reason, _dest = decide(cat, "routine status report", "nothing to see")
        assert verdict == SUPPRESS, (cat, reason)


# -- absent / unreadable == the core tuple, exactly --------------------------------------------

# The alarm row is the one verdict the security overlay exists to change; the tests above cover it.
LEGACY_CASES = [(state, *row) for state in sorted(ADDS_NOTHING_HERE) for row in LEGACY
                if not (state == "security-overlay" and row[1] == ALARM_SUBJECT)]


@pytest.mark.parametrize("state,cat,subject,body,expected", LEGACY_CASES)
def test_the_legacy_verdicts_hold_whatever_the_overlay_state(world, state, cat, subject, body, expected):
    """Outcome 2: absent overlay == the core tuple alone, and an overlay only ever ADDS human-only classes."""
    if ADDS_NOTHING_HERE[state] is not None:
        write_overlay(world, ADDS_NOTHING_HERE[state])
    assert decide(cat, subject, body)[0] == expected


def test_the_core_reason_format_is_unchanged(world):
    verdict, reason, dest = decide("update", "rotate the api key", "")
    assert (verdict, dest) == (SEND, None)
    assert reason == "matched human-only class 'credential grant' (capability-routing.md)"


@pytest.mark.parametrize("content", [
    "",                                                   # empty file
    "human_only_patterns: [unclosed\n",                   # malformed YAML
    "- label: x\n  regex: y\n",                           # top level is a list
    "human_only_patterns:\n",                             # null
    "human_only_patterns: nope\n",                        # not a list
    "human_only_patterns:\n  - 5\n  - just a string\n",   # entries are not mappings
    "human_only_patterns:\n  - {label: only-a-label}\n",  # no regex
    "human_only_patterns:\n  - {regex: 'HIGH findings'}\n",  # no label
    "human_only_patterns:\n  - {label: x, regex: '('}\n",  # regex does not compile
    "human_only_patterns:\n  - {label: x, regex: 7}\n",   # regex is not a string
    "human_only_patterns:\n  - {label: x, regex: ''}\n",  # an empty regex matches EVERYTHING
    "human_only_patterns:\n  - {label: x, regex: '   '}\n",  # blank
    "other_key: 1\n",                                     # unrelated mapping
])
@pytest.mark.parametrize("cat", FLEET)
def test_an_unreadable_overlay_is_the_core_tuple_alone(world, content, cat):
    write_overlay(world, content)
    verdict, reason, _dest = decide(cat, ALARM_SUBJECT, ALARM_BODY)
    assert verdict == SUPPRESS, reason


def test_a_bad_entry_does_not_disable_its_neighbours(world):
    write_overlay(world, "human_only_patterns:\n"
                         "  - {label: broken, regex: '('}\n"
                         "  - {label: security exposure, regex: 'HIGH findings'}\n")
    patterns, problems = gate._load_overlay()
    assert [label for _rx, label in patterns] == ["security exposure"]
    assert len(problems) == 1 and problems[0].startswith("entry 0 skipped"), problems
    assert decide("update", ALARM_SUBJECT, ALARM_BODY)[0] == SEND


def test_a_non_list_reports_one_problem(world):
    write_overlay(world, "human_only_patterns: nope\n")
    patterns, problems = gate._load_overlay()
    assert patterns == () and problems == ["human_only_patterns is a str, not a list"]


@pytest.mark.parametrize("content", ["", "other_key: 1\n", "human_only_patterns:\n"])
def test_an_absent_or_null_key_is_not_a_problem(world, content):
    """A file may grow other sections later, and a bare `human_only_patterns:` is a placeholder, not an
    error; reporting either would put a WARN on every notification."""
    write_overlay(world, content)
    assert gate._load_overlay() == ((), [])


def test_a_label_is_one_clean_bounded_line(world):
    """The reason is one line headed for an audit ledger, and the label comes from a file a person edits."""
    write_overlay(world, 'human_only_patterns:\n  - label: "security\\n\\texposure ' + "x" * 200 + '"\n'
                         '    regex: "HIGH findings"\n')
    (_rx, label), = gate._load_overlay()[0]
    assert label.startswith("security exposure x") and len(label) == 80 and "\n" not in label, label
    verdict, reason, _dest = decide("update", ALARM_SUBJECT, ALARM_BODY)
    assert verdict == SEND and "\n" not in reason and len(reason) < 200, reason


def test_the_overlay_matches_the_body_as_well_as_the_subject(world):
    write_overlay(world, OVERLAY)
    verdict, reason, _dest = decide("update", "status", "676 HIGH findings on app-01.example.invalid")
    assert verdict == SEND and "(world overlay)" in reason, reason


def test_the_loader_never_raises(world, monkeypatch):
    import _world_config as wc

    def boom(*_a, **_k):
        raise RuntimeError("config layer down")

    monkeypatch.setattr(wc, "load_world_config", boom)
    assert gate._load_overlay() == ((), [])
    assert decide("update", ALARM_SUBJECT, ALARM_BODY)[0] == SUPPRESS


# -- ordering, case, hot edit ------------------------------------------------------------------

@pytest.mark.parametrize("cat,text,core_label", CORE_SAMPLES)
def test_the_core_tuple_is_tried_first_and_keeps_its_label(world, cat, text, core_label):
    write_overlay(world, "human_only_patterns:\n  - {label: world-wide, regex: '.*'}\n")
    verdict, reason, _dest = decide(cat, text, "")
    assert verdict == SEND
    assert f"'{core_label}' (capability-routing.md)" in reason, reason


def test_overlay_patterns_are_case_insensitive_like_the_core_tuple(world):
    write_overlay(world, "human_only_patterns:\n  - {label: security exposure, regex: 'high findings'}\n")
    assert decide("info", "x", "676 HIGH FINDINGS")[0] == SEND


def test_a_hot_edit_is_picked_up_without_a_restart(world):
    path = write_overlay(world, "human_only_patterns:\n  - {label: other, regex: 'zzz-never'}\n")
    assert decide("info", ALARM_SUBJECT, ALARM_BODY)[0] == SUPPRESS
    path.write_text(OVERLAY, encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))  # a distinct mtime on any filesystem
    assert decide("info", ALARM_SUBJECT, ALARM_BODY)[0] == SEND


def test_the_overlay_never_turns_a_send_into_a_suppress(world):
    """The overlay is additive: every row the core tuple sends is still sent once an overlay is present."""
    write_overlay(world, OVERLAY)
    for cat, subject, body, expected in LEGACY:
        if expected == SEND:
            assert decide(cat, subject, body)[0] == SEND, (cat, subject)


# -- the CLI (what shell callers run) ----------------------------------------------------------

def _run_cli(world: Path, *extra: str):
    env = dict(os.environ, MIND_WORLD=str(world), STORAGE_BACKEND="local")
    return subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "notification_routing_gate.py"), "--category", "update",
         "--subject", ALARM_SUBJECT, "--body", ALARM_BODY, *extra],
        capture_output=True, text=True, env=env, timeout=60)


def test_the_cli_exits_suppress_without_the_overlay_and_send_with_it(world):
    r = _run_cli(world)
    assert (r.returncode, r.stdout.split(":")[0]) == (SUPPRESS, "SUPPRESS"), (r.stdout, r.stderr)
    write_overlay(world, OVERLAY)
    r = _run_cli(world)
    assert (r.returncode, r.stdout.split(":")[0]) == (SEND, "SEND"), (r.stdout, r.stderr)
    assert "'security exposure' (world overlay)" in r.stdout


def test_the_cli_reports_a_skipped_entry_on_stderr_without_changing_the_verdict(world):
    write_overlay(world, "human_only_patterns:\n"
                         "  - {label: broken, regex: '('}\n"
                         "  - {label: security exposure, regex: 'HIGH findings'}\n")
    r = _run_cli(world, "--quiet")
    assert r.returncode == SEND and r.stdout == "", (r.stdout, r.stderr)
    assert "[notification-routing-gate] WARN: notification-routing-overlay: entry 0 skipped" in r.stderr, r.stderr


def test_the_cli_is_silent_on_stderr_when_the_overlay_is_clean_or_absent(world):
    assert _run_cli(world, "--quiet").stderr == ""
    write_overlay(world, OVERLAY)
    assert _run_cli(world, "--quiet").stderr == ""


# -- the liveness canary reads the same matcher ------------------------------------------------

def _canary():
    spec = importlib.util.spec_from_file_location("signal_liveness_canary_overlay_test",
                                                  CORE_SCRIPTS / "signal-liveness-canary.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_canary_fixture_check_sees_an_overlay_that_swallows_its_probe_text(world):
    """The canary's must-suppress probe is a routine status report. An overlay broad enough to match it
    would make the gate SEND, and the canary must call that a stale fixture, not a dead gate."""
    canary = _canary()
    assert canary._routing_fixture_check("notification_routing_gate.py", canary.ROUTING_GATE_PROBE_ARGS) is None
    write_overlay(world, "human_only_patterns:\n  - {label: catch-all, regex: 'status report'}\n")
    detail = canary._routing_fixture_check("notification_routing_gate.py", canary.ROUTING_GATE_PROBE_ARGS)
    assert detail and "'catch-all'" in detail, detail
