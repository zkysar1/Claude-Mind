""" -- the alert pairs the  review measured, end to end.

WHAT THIS PINS. A daily instrument's alerts reach the owner through the dispatcher's
prior-outreach gate, which used to decide "have I told him this already" from the subject's
words and the first 400 characters of the body. Both are blind to what differs between two
of that instrument's alerts, so on 2026-10-30 the day's second alert (a different set of
tripped checks) was refused as a copy of the first, 160 s inside the 24 h blocker window.
The producer now states the identity of each alert (XOutreach: a key and a repeat window)
and the dispatcher compares that. These tests run the PAIRS through the real dispatcher:

  * the alert payloads come from the guard's OWN payload builder (extracted verbatim from
    the world script with extract-embedded-block.sh, never retyped) fed with reports made by
    the engine's OWN check functions, so a renamed engine field breaks a test here instead
    of quietly emptying the key;
  * the dispatcher is the real one, against a tmp world whose transport is a fake that
    records what it was handed. Nothing here reaches a real transport and no real ledger is
    read or written.

The guard is a WORLD (domain) script and this file lives in core, so every test skips LOUDLY
when the world files are absent (test_notification_routing_wiring.py does the same).
STORAGE_BACKEND is pinned local by the shared harness (guard-955).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notification_outreach as no  # noqa: E402
import notify_dispatch as nd  # noqa: E402
from test_notify_dispatch import world, _ledger, _run, _sent  # noqa: E402,F401  (the harness is shared)

NOW_EPOCH = 1_793_000_000.0
REF = {"onboarding_grant_usd": 5.0, "spend_velocity_alert_usd_per_hour": 2.0,
       "watched_accounts": {"A#dormant-1": {"pinned_balance_usd": 20.0, "label": "dormant one"},
                            "A#dormant-2": {"pinned_balance_usd": 20.0, "label": "dormant two"}}}
PRIOR = {"A#a": 10.0, "A#b": 10.0, "A#v": 100.0, "A#dormant-1": 20.0, "A#dormant-2": 20.0}
GRANTED = {"A#a", "A#b", "A#v"}
SNAPSHOT = {"balances": PRIOR, "granted": sorted(GRANTED), "at_epoch": NOW_EPOCH - 24 * 3600}
RATE = {"check": "per_model_rate", "verdict": "ALERT", "detail": "rate 0.0041 vs 0.0021"}


@pytest.fixture(scope="module")
def guard():
    """The guard script's payload builder (verbatim), its GUARD_TRIPWIRES, and the engine module."""
    try:
        from _paths import WORLD_DIR
    except Exception as exc:  # noqa: BLE001
        pytest.skip("world path not resolvable: %s" % exc)
    scripts = Path(WORLD_DIR) / "scripts"
    sh, engine_py = scripts / "billing-accuracy-guard.sh", scripts / "billing_accuracy_guard.py"
    if not (sh.is_file() and engine_py.is_file()):
        pytest.skip("the billing guard's world files are not present on this box")
    # sys.executable and the .py, not bash and the .sh wrapper: started from a native
    # Windows python, Git bash re-parses the command line and strips the single quotes of
    # an argument that has no whitespace, so "<<'PYEOF'" arrived as <<PYEOF and the marker
    # was never found (rb-225; guard-5633 is the double-quote sibling). The wrapper only
    # picks a python and execs this file with the same arguments.
    cp = subprocess.run([sys.executable, str(CORE_SCRIPTS / "extract-embedded-block.py"), "--grammar", "shell",
                         "--file", sh.as_posix(), "--open-marker", "<<'PYEOF'", "--close-line", "PYEOF"],
                        capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0 and cp.stdout.strip(), "builder extraction failed: %s" % cp.stderr
    compile(cp.stdout, "billing-guard-builder", "exec")
    m = re.search(r'^export GUARD_TRIPWIRES="([^"]+)"', sh.read_text(encoding="utf-8"), re.M)
    assert m, "GUARD_TRIPWIRES is no longer exported by the wrapper"
    spec = importlib.util.spec_from_file_location("billing_accuracy_guard_under_test", engine_py)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    return SimpleNamespace(builder=cp.stdout, tripwires=m.group(1), engine=engine)


def _engine_checks(guard, balances):
    e = guard.engine
    return {"mint_drift": e.check_mint_drift(balances, SNAPSHOT, REF, GRANTED),
            "spend_velocity": e.check_spend_velocity(balances, SNAPSHOT, REF, NOW_EPOCH),
            "watchlist": e.check_watchlist(balances, REF)}


def _alert(guard, checks, tripwires=None):
    """The payload the guard's builder makes from an engine report holding these checks."""
    with tempfile.TemporaryDirectory() as td:
        report = Path(td) / "report.json"
        report.write_text(json.dumps({"verdict": "ALERT", "rows_scanned": 4100, "checks": checks}))
        cp = subprocess.run([sys.executable, "-", str(report)], input=guard.builder, capture_output=True, text=True,
                            env={**os.environ, "GUARD_TRIPWIRES": tripwires or guard.tripwires}, timeout=60)
    assert cp.returncode == 0 and cp.stdout.strip(), cp.stderr
    return json.loads(cp.stdout), cp.stderr


@pytest.fixture
def alerts(guard):
    """The five alert shapes, each from the engine's own check results."""
    mint_a = _engine_checks(guard, {**PRIOR, "A#a": 22.5})["mint_drift"]
    mint_b = _engine_checks(guard, {**PRIOR, "A#b": 17.0})["mint_drift"]
    watch = _engine_checks(guard, {**PRIOR, "A#dormant-1": 17.0})["watchlist"]
    velocity = _engine_checks(guard, {**PRIOR, "A#v": 10.0})["spend_velocity"]
    both = _engine_checks(guard, {**PRIOR, "A#a": 22.5, "A#dormant-1": 17.0})
    for c in (mint_a, mint_b, watch, velocity, both["mint_drift"], both["watchlist"]):
        assert c["verdict"] == "ALERT", "the fixture no longer trips %s: %r" % (c["check"], c["detail"])
    shapes = {"money_a": [mint_a], "money_b": [mint_b], "velocity": [velocity], "watch": [watch],
              "money_watch_rate": [both["mint_drift"], both["watchlist"], RATE]}
    return {name: _alert(guard, checks)[0] for name, checks in shapes.items()}


def _send(world, payload):
    """Exactly how email-send.sh re-enters the dispatcher for an error-shaped alert."""
    return _run(world, "--payload-stdin", "--category", "blocker", stdin=json.dumps(payload))


def test_the_pairs_are_sent_or_refused_as_stated(world, alerts):
    # Three of these share ONE title and ONE body (money_a, money_b, velocity): only the stated
    # identity can tell them apart.
    assert alerts["money_a"]["Title"] == alerts["money_b"]["Title"] == alerts["velocity"]["Title"]
    assert alerts["money_a"]["Body"] == alerts["money_b"]["Body"] == alerts["velocity"]["Body"]
    for name in ("money_a", "money_b", "velocity", "money_watch_rate", "watch"):
        p = _send(world, alerts[name])
        assert p.returncode == nd.RC_SENT, "%s must be sent: rc=%s %s" % (name, p.returncode, p.stderr[-400:])
    assert len(_sent(world)) == 5
    sent_keys = [r["match_key"] for r in _ledger(world)]
    assert len(set(sent_keys)) == 5, "each alert is a different notice and must carry its own key"
    # a true repeat of an alert already sent inside the window is still refused
    for name in ("money_a", "money_watch_rate"):
        p = _send(world, alerts[name])
        assert p.returncode == nd.RC_DUP, "%s repeated inside the window must be refused: rc=%s %s" % (name, p.returncode, p.stderr[-400:])
        assert "same match key" in p.stderr
    assert len(_sent(world)) == 5, "a refused repeat must not reach the transport"


def test_without_the_stated_identity_the_same_pairs_are_refused(world, alerts):
    """CONTROL (the measured failure): strip XOutreach and the dispatcher guesses from the text."""
    bare = {name: {k: v for k, v in payload.items() if k != "XOutreach"} for name, payload in alerts.items()}
    assert _send(world, bare["money_a"]).returncode == nd.RC_SENT
    for name in ("money_b", "velocity", "money_watch_rate"):
        p = _send(world, bare[name])
        assert p.returncode == nd.RC_DUP, "%s should be mistaken for a copy without its identity: rc=%s" % (name, p.returncode)
    assert len(_sent(world)) == 1


def test_an_unrelated_notice_is_not_refused_against_the_alerts(world, alerts):
    """NEGATIVE CONTROL (): the key does not make everything look like a duplicate."""
    assert _send(world, alerts["money_a"]).returncode == nd.RC_SENT
    other = {"InfoType": "Decision Needed", "Title": "Retire the legacy PK? (g-9-9)",
             "Body": "I decided to keep it 30 days; override if you disagree.", "XPayloadProvenance": "test/v1"}
    assert _run(world, "--payload-stdin", "--category", "decision-needed", stdin=json.dumps(other)).returncode == nd.RC_SENT


def test_the_alert_window_is_shorter_than_the_daily_cadence(alerts):
    hours = alerts["money_a"]["XOutreach"]["window_hours"]
    assert hours == 20, "the guard declares a 20 h window (the cost-report precedent)"
    assert no.window_for("blocker", hours) == timedelta(hours=20) < no.window_for("blocker") == timedelta(hours=24)
    # the same scheduler's slot was measured 571 s early at worst: the window must clear that gap
    assert timedelta(hours=hours) < timedelta(hours=24) - timedelta(seconds=571)
    assert nd._outreach_identity(alerts["money_a"])[1] == 20.0


@pytest.mark.parametrize("age_s,rc", [(86240, nd.RC_SENT), (19 * 3600, nd.RC_DUP)])
def test_the_next_days_repeat_is_sent_and_a_same_day_repeat_is_refused(world, alerts, age_s, rc):
    """86,240 s is the 2026-10-29 -> 10-30 gap that the 24 h window refused by 160 s ()."""
    alert = alerts["money_a"]
    subject, body = nd._subject_body_from_payload(alert)
    key, _hours = nd._outreach_identity(alert)
    no._append(no.ledger_path(world), no.build_record(
        agent="hunit-b", category="blocker", subject=subject, body=body, rc=0, transport="notify-transport.sh",
        now=no._now() - timedelta(seconds=age_s), match_key=key))
    p = _send(world, alert)
    assert p.returncode == rc, "prior %d s old: rc=%s %s" % (age_s, p.returncode, p.stderr[-300:])


def test_the_key_names_the_checks_and_the_accounts_the_engine_flagged(alerts):
    keys = {name: a["XOutreach"]["key"] for name, a in alerts.items()}
    assert keys["money_a"].endswith("mint_drift=A#a") and "A#b" not in keys["money_a"]
    assert keys["money_b"].endswith("mint_drift=A#b")
    assert keys["velocity"].endswith("spend_velocity=A#v")
    assert keys["watch"].endswith("watchlist=A#dormant-1")
    assert keys["money_watch_rate"].endswith("mint_drift=A#a;per_model_rate=;watchlist=A#dormant-1")
    assert "$" not in "".join(keys.values()), "an amount in the key would make every re-run a new notice"


def test_accounts_beyond_the_engines_listing_still_change_the_key(guard):
    """The engine lists at most 10 offending accounts; an 11th must not hide behind the same first 10."""
    def key_for(n):
        prior = {"A#x%02d" % i: 10.0 for i in range(n)}
        snap = {"balances": prior, "granted": sorted(prior), "at_epoch": NOW_EPOCH - 3600}
        now = {k: 22.5 for k in prior}
        check = guard.engine.check_mint_drift(now, snap, REF, set(prior))
        assert check["verdict"] == "ALERT" and check["unexplained_accounts"] == n and len(check["increases"]) == min(n, 10)
        return _alert(guard, [check])[0]["XOutreach"]["key"]
    k10, k11, k12 = key_for(10), key_for(11), key_for(12)
    assert "more" not in k10 and "+1 more" in k11 and "+2 more" in k12
    assert len({k10, k11, k12}) == 3


def test_every_money_tripwire_has_an_engine_scenario_here(guard):
    """Adding a tripwire to GUARD_TRIPWIRES must also add its accounts to the builder's key."""
    assert set(guard.tripwires.split(",")) == {"mint_drift", "spend_velocity", "watchlist"}, (
        "GUARD_TRIPWIRES changed: add the new check's engine scenario to this file and its ACCOUNTS_OF entry to "
        "the builder in billing-accuracy-guard.sh, or two alerts naming different accounts share one identity again")


def test_a_tripwire_the_key_cannot_read_still_sends_the_alert_and_says_so(guard):
    """An alarm is never lost to its own bookkeeping: no key, the window still declared, a loud line."""
    unknown = {"check": "brand_new_check", "verdict": "ALERT", "detail": "something moved"}
    payload, stderr = _alert(guard, [unknown], tripwires=guard.tripwires + ",brand_new_check")
    assert payload["Title"].startswith("Billing: 1 MONEY TRIPWIRE(S) tripped")
    assert "key" not in payload["XOutreach"] and payload["XOutreach"]["window_hours"] == 20
    assert "no outreach key for this alert" in stderr and "KeyError" in stderr
    assert nd._outreach_identity(payload) == ("", 20.0)
