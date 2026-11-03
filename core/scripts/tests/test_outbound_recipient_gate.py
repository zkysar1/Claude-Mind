"""outbound_recipient_gate.py -- the recipient gate (, guard-3834).

guard-3834 is the owner's standing directive: nothing is sent to a customer, a prospect or a
signup without asking him first. It was honor-system. This file pins the checker (default-deny on
the recipient, an owner-approved registry as the way to satisfy it, three verdicts that stay
distinct), the notification dispatcher's use of it (exit 8, before anything is routed or ledgered)
and the telemetry that keeps an inert gate from passing for a clean one.

Fixtures use example.com / example.org / example.net only. The owner is operator@example.com.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import notify_dispatch as nd  # noqa: E402
import outbound_recipient_gate as org  # noqa: E402
from _paths import enumerate_agent_confs  # noqa: E402

MODULE = SCRIPTS / "outbound_recipient_gate.py"
OWNER = "operator@example.com"
FLEET = "fleet@example.org"
CUSTOMER = "customer@example.net"
VENDOR = "vendor@example.org"
SHAPED_CUSTOMER = "c***@e***.net"
SHAPED_OWNER = "o***@e***.com"
TODAY = dt.date(2026, 11, 1)
# The CLI imports _paths, which warns on stderr when MIND_AGENT names an agent this checkout has no
# local-paths.conf for. The identity handed to it is the first one the tree under test holds (rb-3643).
_CONFS = enumerate_agent_confs()
AGENT = _CONFS[0].parent.name if _CONFS else "alpha"


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """No test reads the box's real owner/fleet addresses: neither the environment nor .env.local."""
    for key in org.BASELINE_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    import env as _env
    monkeypatch.setattr(_env, "parse_local", lambda: {})


def pol(*exact, domains=(), registry="ok", problems=()):
    return org.Policy(exact={a: "test" for a in exact}, domains={d: "test" for d in domains},
                      baseline=len(exact), registry=registry, problems=list(problems))


@pytest.fixture
def firings(monkeypatch):
    import _gate_log
    calls = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: calls.append((a, k)))
    return calls


# --- addresses ----------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("operator@example.com", ["operator@example.com"]),
    ("Operator <Operator@Example.COM>", ["operator@example.com"]),
    ("mailto:a@example.com", ["a@example.com"]),
    ('["a@example.com","b@example.org"]', ["a@example.com", "b@example.org"]),
    ("ToAddresses=a@example.com,b@example.org", ["a@example.com", "b@example.org"]),
    ("a@example.com; a@example.com", ["a@example.com"]),
    ("a@example.com.", ["a@example.com"]),
    ("first.last+tag@mail.example.co.uk", ["first.last+tag@mail.example.co.uk"]),
])
def test_addresses_in_reads_each_form(text, expected):
    assert org.addresses_in(text) == expected


@pytest.mark.parametrize("text", ["", "no address here", "a@b", "@example.com", "a@.com", "a@example", "a b@",
                                  "user at example dot com"])
def test_addresses_in_ignores_what_is_not_an_address(text):
    assert org.addresses_in(text) == []


@pytest.mark.parametrize("hostile", [
    "a" * 200_000, "a@" * 100_000, ("a" * 64 + "@" + "b" * 63 + ".") * 2_000, "." * 200_000 + "@",
    "@" * 200_000, "a." * 100_000 + "@x", "a@" + "b." * 100_000,
])
def test_addresses_in_is_linear_on_hostile_input(hostile):
    # A command can carry a heredoc of tens of kilobytes; an unbounded quantifier made a long run of
    # local-part characters quadratic (200 kB = minutes). Linear is well under a second.
    t0 = time.perf_counter()
    org.addresses_in(hostile)
    assert time.perf_counter() - t0 < 5.0


def test_a_local_part_over_64_characters_is_read_as_its_last_64_and_is_on_no_list():
    long_local = "x" * 100
    [found] = org.addresses_in(f"{long_local}@example.com")
    assert found == "x" * 64 + "@example.com"
    assert not pol(OWNER).allows(found)


@pytest.mark.parametrize("addr, expected", [
    ("operator@example.com", SHAPED_OWNER),
    ("x@mail.example.co.uk", "x***@m***.uk"),
    ("A@B.test", "A***@B***.test"),
])
def test_shape(addr, expected):
    assert org.shape(addr) == expected


@pytest.mark.parametrize("junk", ["", "nope", "@example.com", "a@b", "a@"])
def test_shape_of_something_that_is_not_an_address(junk):
    assert org.shape(junk) == "<malformed>"


def test_a_shape_carries_neither_the_local_part_nor_the_domain_name():
    s = org.shape(CUSTOMER)
    assert "ustomer" not in s and "xample" not in s and s == SHAPED_CUSTOMER


def test_normalize_lowercases_trims_and_drops_the_trailing_dot():
    assert org.normalize("  Operator@Example.COM. ") == OWNER


# --- the registry ----------------------------------------------------------------------------

def parse(raw, today=TODAY):
    return org.parse_registry(raw, today=today)


def entry(**kw):
    base = {"approved_by": "owner email 2026-11-01"}
    base.update(kw)
    return base


def test_a_valid_address_and_a_valid_domain_are_honored():
    exact, domains, problems = parse({"recipients": [
        entry(address="Vendor@Example.org"), entry(domain="@Partner.Example.org.")]})
    assert list(exact) == [VENDOR] and list(domains) == ["partner.example.org"] and problems == []
    assert exact[VENDOR].startswith("registry: owner email")


@pytest.mark.parametrize("bad, reason", [
    ({"address": "a@example.org"}, "no approved_by"),
    ({"address": "a@example.org", "approved_by": ""}, "no approved_by"),
    ({"address": "a@example.org", "approved_by": "   "}, "no approved_by"),
    ({"address": "a@example.org", "approved_by": 5}, "no approved_by"),
    ({"approved_by": "x"}, "exactly one of address / domain"),
    ({"address": "a@example.org", "domain": "example.org", "approved_by": "x"}, "exactly one of address / domain"),
    ({"address": "not an address", "approved_by": "x"}, "exactly one address"),
    ({"address": "", "approved_by": "x"}, "exactly one address"),
    ({"address": "a@example.org, b@example.org", "approved_by": "x"}, "exactly one address"),
    ({"domain": "example", "approved_by": "x"}, "bare domain"),
    ({"domain": "*.example.org", "approved_by": "x"}, "bare domain"),
    ({"domain": "exa mple.org", "approved_by": "x"}, "bare domain"),
    ({"domain": "gmail.com", "approved_by": "x"}, "consumer mail provider"),
    ({"domain": "@GMail.com.", "approved_by": "x"}, "consumer mail provider"),
    ({"domain": "outlook.com", "approved_by": "x"}, "consumer mail provider"),
    ({"address": "a@example.org", "approved_by": "x", "valid_to": "someday"}, "valid_to is not a date"),
    ({"address": "a@example.org", "approved_by": "x", "valid_to": True}, "valid_to is not a date"),
    ({"address": "a@example.org", "approved_by": "x", "valid_to": dt.date(2026, 10, 31)}, "expired 2026-10-31"),
    ({"address": "a@example.org", "approved_by": "x", "valid_to": "2026-10-31"}, "expired 2026-10-31"),
    ("just a string", "not a mapping"),
    (None, "not a mapping"),
])
def test_an_entry_that_is_not_sound_is_skipped_and_named(bad, reason):
    exact, domains, problems = parse({"recipients": [bad]})
    assert exact == {} and domains == {}
    assert len(problems) == 1 and problems[0].startswith("entry 1 skipped") and reason in problems[0]


@pytest.mark.parametrize("valid_to", [
    dt.date(2026, 11, 1), dt.date(2026, 11, 2), dt.datetime(2026, 11, 1, 23, 59), "2026-11-01", "2026-11-01T10:00:00",
])
def test_an_approval_lasts_through_its_last_day(valid_to):
    exact, _, problems = parse({"recipients": [entry(address=VENDOR, valid_to=valid_to)]})
    assert list(exact) == [VENDOR] and problems == []


def test_a_bad_entry_does_not_take_the_ones_around_it_down():
    exact, domains, problems = parse({"recipients": [
        entry(address=VENDOR), entry(address="b@example.org", approved_by=""), entry(domain="partner.example.org")]})
    assert list(exact) == [VENDOR] and list(domains) == ["partner.example.org"]
    assert len(problems) == 1 and problems[0].startswith("entry 2 skipped")


def test_unknown_keys_are_ignored():
    exact, _, problems = parse({"recipients": [entry(address=VENDOR, note="renewal", extra={"a": 1})], "version": 3})
    assert list(exact) == [VENDOR] and problems == []


def test_a_consumer_address_can_be_approved_by_its_full_address_only():
    consumer = "someone@" "gmail.com"           # split: a real consumer-mail address in a literal trips the confidentiality scan
    exact, domains, problems = parse({"recipients": [entry(address=consumer)]})
    assert list(exact) == [consumer] and domains == {} and problems == []


@pytest.mark.parametrize("raw, problems", [
    (None, []), ([], []), ("text", []), (5, []), ({}, []), ({"recipients": None}, []),
    ({"recipients": "x"}, ["recipients is not a list"]), ({"recipients": {"a": 1}}, ["recipients is not a list"]),
])
def test_a_registry_that_is_empty_or_not_a_mapping_is_empty_and_never_raises(raw, problems):
    assert parse(raw) == ({}, {}, problems)


def test_a_hostile_entry_never_raises():
    exact, domains, problems = parse({"recipients": [None, 3, [], {}, {"address": object(), "approved_by": "x"}]})
    assert exact == {} and domains == {} and len(problems) == 5


# --- the policy: where the allowlist comes from -------------------------------------------------

def _yaml(tmp_path, text):
    p = tmp_path / "approved-recipients.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_the_owner_and_fleet_set_comes_from_the_three_environment_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_EMAIL", OWNER)
    monkeypatch.setenv("NOTIFY_RECIPIENTS", f"{OWNER}, {FLEET}")
    monkeypatch.setenv("AGENTS_GROUP_EMAIL", "Group@Example.org")
    p = org.load_policy(registry_path=tmp_path / "absent.yaml")
    assert set(p.exact) == {OWNER, FLEET, "group@example.org"} and p.baseline == 3
    assert p.exact[OWNER] == "env: USER_EMAIL" and p.exact[FLEET] == "env: NOTIFY_RECIPIENTS"
    assert p.registry == "absent" and p.domains == {} and p.problems == []


def test_an_empty_but_present_environment_key_means_deliberately_none(monkeypatch, tmp_path):
    import env as _env
    monkeypatch.setattr(_env, "parse_local", lambda: {"USER_EMAIL": OWNER})
    monkeypatch.setenv("USER_EMAIL", "")
    assert org.load_policy(registry_path=tmp_path / "absent.yaml").baseline == 0


def test_an_absent_environment_key_falls_back_to_env_local(monkeypatch, tmp_path):
    import env as _env
    monkeypatch.setattr(_env, "parse_local", lambda: {"NOTIFY_RECIPIENTS": FLEET})
    p = org.load_policy(registry_path=tmp_path / "absent.yaml")
    assert list(p.exact) == [FLEET] and p.exact[FLEET] == "env: NOTIFY_RECIPIENTS"


def test_an_env_local_parser_that_crashes_leaves_an_empty_baseline_and_raises_nothing(monkeypatch, tmp_path):
    import env as _env

    def boom():
        raise RuntimeError("boom")
    monkeypatch.setattr(_env, "parse_local", boom)
    assert org.load_policy(registry_path=tmp_path / "absent.yaml").baseline == 0


def test_the_registry_adds_to_the_environment_and_the_environment_names_the_basis(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_EMAIL", OWNER)
    path = _yaml(tmp_path, f"recipients:\n  - address: {OWNER}\n    approved_by: dup\n  - address: {VENDOR}\n"
                           "    approved_by: 'owner email 2026-11-01'\n  - domain: partner.example.org\n    approved_by: x\n")
    p = org.load_policy(registry_path=path, today=TODAY)
    assert set(p.exact) == {OWNER, VENDOR} and list(p.domains) == ["partner.example.org"]
    assert p.exact[OWNER] == "env: USER_EMAIL" and p.registry == "ok" and p.baseline == 1


def test_registry_states(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_EMAIL", OWNER)
    assert org.load_policy(registry_path=tmp_path / "absent.yaml").registry == "absent"
    empty = org.load_policy(registry_path=_yaml(tmp_path, ""), today=TODAY)
    assert empty.registry == "ok" and list(empty.exact) == [OWNER] and empty.problems == []
    broken = org.load_policy(registry_path=_yaml(tmp_path, "recipients: [unclosed"), today=TODAY)
    assert broken.registry == "unreadable" and list(broken.exact) == [OWNER]
    assert any("unreadable" in p for p in broken.problems)
    as_dir = tmp_path / "dir.yaml"
    as_dir.mkdir()
    assert org.load_policy(registry_path=as_dir).registry == "unreadable"


def test_registry_problems_reach_the_policy_and_today_is_honored(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_EMAIL", OWNER)
    path = _yaml(tmp_path, f"recipients:\n  - address: {VENDOR}\n    approved_by: x\n    valid_to: 2026-11-10\n")
    assert VENDOR in org.load_policy(registry_path=path, today=dt.date(2026, 11, 10)).exact
    late = org.load_policy(registry_path=path, today=dt.date(2026, 11, 11))
    assert VENDOR not in late.exact and any("expired 2026-11-10" in p for p in late.problems)


# --- the verdict ------------------------------------------------------------------------------

def test_the_owner_and_fleet_set_is_allowed():
    v = org.evaluate([OWNER, FLEET], pol(OWNER, FLEET))
    assert v.decision == "allow" and v.path == "all_allowed" and v.recipients == 2 and v.message == ""


def test_a_foreign_recipient_is_refused_with_its_shape_and_the_rule_and_never_its_address():
    v = org.evaluate([CUSTOMER], pol(OWNER))
    assert v.decision == "refuse" and v.path == "foreign_recipient" and v.foreign == [SHAPED_CUSTOMER]
    assert SHAPED_CUSTOMER in v.message and "guard-3834" in v.message and "Not sent" in v.message
    assert CUSTOMER not in v.message and "example" not in v.message and "ustomer@" not in v.message


def test_one_foreign_recipient_among_allowed_ones_refuses_and_names_only_the_foreign_one():
    v = org.evaluate([OWNER, CUSTOMER], pol(OWNER))
    assert v.decision == "refuse" and v.foreign == [SHAPED_CUSTOMER]
    assert SHAPED_CUSTOMER in v.message and SHAPED_OWNER not in v.message


def test_the_refusal_shows_five_shapes_and_counts_the_rest():
    many = [f"person{i}@example.net" for i in range(7)]
    v = org.evaluate(many, pol(OWNER))
    assert len(v.foreign) == 7 and "(+2 more)" in v.message and v.message.count("***@e***.net") == 5


def test_a_registry_address_is_allowed_and_only_that_address():
    p = pol(OWNER, VENDOR)
    assert org.evaluate([VENDOR], p).decision == "allow"
    assert org.evaluate(["other@example.org"], p).decision == "refuse"


def test_a_registry_domain_is_allowed_for_any_local_part_and_for_nothing_else():
    p = pol(OWNER, domains=["partner.example.org"])
    assert org.evaluate(["anyone@partner.example.org"], p).decision == "allow"
    for tricky in ("anyone@sub.partner.example.org", "anyone@partner.example.org.evil.net",
                   "partner.example.org" "@evil.net", "anyone@xpartner.example.org"):
        assert org.evaluate([tricky], p).decision == "refuse", tricky


def test_a_plus_tag_is_a_different_address():
    assert org.evaluate(["operator+x@example.com"], pol(OWNER)).decision == "refuse"


def test_check_addresses_normalizes_case_and_the_trailing_dot_before_comparing():
    assert org.check_addresses("t", ["Operator@Example.COM."], record=False, policy=pol(OWNER)).decision == "allow"
    assert org.check_addresses("t", ["Customer@Example.NET."], record=False, policy=pol(OWNER)).decision == "refuse"


def test_a_recipient_that_cannot_be_read_is_refused_and_named():
    v = org.evaluate([], pol(OWNER), opaque=["RecipientEmail holds 1 value(s) that are not a readable address"])
    assert v.decision == "refuse" and v.path == "opaque_recipient"
    assert "cannot be checked" in v.message and "plain address" in v.message and "guard-3834" not in v.message


def test_a_foreign_recipient_and_an_unreadable_one_are_both_reported_under_the_foreign_path():
    v = org.evaluate([CUSTOMER], pol(OWNER), opaque=["a value that is not a readable address"])
    assert v.decision == "refuse" and v.path == "foreign_recipient"
    assert SHAPED_CUSTOMER in v.message and "cannot be checked" in v.message


def test_no_recipient_means_nothing_to_judge_even_with_no_allowlist():
    v = org.evaluate([], org.Policy())
    assert v.decision == "allow" and v.path == "no_recipient"


def test_an_allowlist_that_cannot_be_built_is_unavailable_not_a_refusal():
    v = org.evaluate([CUSTOMER], org.Policy())
    assert v.decision == "unavailable" and v.path == "no_allowlist" and v.message == ""
    assert any("UNCHECKED" in n for n in v.notes)


def test_readable_but_empty_DENIES_and_an_allowlist_that_cannot_be_built_is_UNAVAILABLE_and_they_differ():
    # guard-5287: collapsing the two breaks the gate in whichever direction the author picked.
    # Collapse toward open and default-deny silently becomes default-allow; toward closed and a
    # box with no owner address configured refuses every send.
    readable_but_empty = org.Policy(exact={OWNER: "env: USER_EMAIL"}, baseline=1, registry="ok")
    cannot_be_built = org.Policy(registry="absent")
    a, b = org.evaluate([CUSTOMER], readable_but_empty), org.evaluate([CUSTOMER], cannot_be_built)
    assert (a.decision, b.decision) == ("refuse", "unavailable")


def test_a_registry_alone_is_an_allowlist():
    p = org.Policy(exact={VENDOR: "registry: x"}, baseline=0, registry="ok")
    assert org.evaluate([VENDOR], p).decision == "allow"
    assert org.evaluate([CUSTOMER], p).decision == "refuse"


def test_a_registry_that_could_not_be_read_is_reported_in_the_refusal():
    v = org.evaluate([CUSTOMER], pol(OWNER, registry="unreadable"))
    assert v.decision == "refuse" and "could not be read" in v.message


def test_registry_problems_become_warn_notes_on_every_verdict():
    p = pol(OWNER, problems=["entry 2 skipped: no approved_by (whose decision it is)"])
    for v in (org.evaluate([OWNER], p), org.evaluate([CUSTOMER], p), org.evaluate([], p)):
        assert any("entry 2 skipped" in n and n.startswith("[outbound-recipient-gate] WARN") for n in v.notes)


# --- the payload seam --------------------------------------------------------------------------

def payload(**kw):
    d = {"InfoType": "Decision Needed", "Title": "Retire the legacy PK?", "Body": "I decided; override if you disagree."}
    d.update(kw)
    return d


def check(p, policy=None):
    return org.check_payload("notify-user", p, record=False, policy=policy or pol(OWNER))


def test_a_payload_with_no_recipient_field_is_not_judged_whatever_else_it_holds():
    v = check(payload(Body=f"Forwarding a note from {CUSTOMER}", FromEmail=CUSTOMER, Title=f"Re: {CUSTOMER}"))
    assert v.decision == "allow" and v.path == "no_recipient"


def test_the_owner_as_the_recipient_is_allowed():
    assert check(payload(RecipientEmail=OWNER)).path == "all_allowed"


def test_a_foreign_recipient_field_is_refused():
    v = check(payload(RecipientEmail=CUSTOMER))
    assert v.decision == "refuse" and v.path == "foreign_recipient" and v.foreign == [SHAPED_CUSTOMER]


@pytest.mark.parametrize("value", [
    [OWNER, CUSTOMER], {"to": CUSTOMER}, f"{OWNER}, {CUSTOMER}", f"Customer <{CUSTOMER}>", [[CUSTOMER]],
])
def test_a_foreign_recipient_is_found_however_the_field_is_shaped(value):
    v = check(payload(RecipientEmail=value))
    assert v.decision == "refuse" and v.foreign == [SHAPED_CUSTOMER]


@pytest.mark.parametrize("value", ["", "   ", None, False, [], {}])
def test_an_empty_recipient_field_is_nothing_to_judge(value):
    assert check(payload(RecipientEmail=value)).path == "no_recipient"


@pytest.mark.parametrize("value", [
    "not-an-address", "user@exämple.com", 5, [OWNER, "garbage"], {"a": {"b": {"c": {"d": {"e": "x@example.org"}}}}},
])
def test_a_recipient_value_that_holds_something_unreadable_is_refused(value):
    v = check(payload(RecipientEmail=value))
    assert v.decision == "refuse" and v.path == "opaque_recipient" and "not a readable address" in v.message


def test_the_service_reads_the_exact_key_so_so_does_the_gate():
    assert check(payload(recipientemail=CUSTOMER)).path == "no_recipient"


@pytest.mark.parametrize("junk", [None, [], "text", 5, [{"RecipientEmail": CUSTOMER}]])
def test_a_payload_that_is_not_a_mapping_is_not_judged_and_raises_nothing(junk):
    assert check(junk).path == "no_recipient"


# --- telemetry -----------------------------------------------------------------------------------

@pytest.mark.parametrize("fields, decision, path", [
    ({"RecipientEmail": OWNER}, "noop", "all_allowed"),
    ({}, "noop", "no_recipient"),
    ({"RecipientEmail": CUSTOMER}, "block", "foreign_recipient"),
    ({"RecipientEmail": "garbage"}, "block", "opaque_recipient"),
])
def test_every_verdict_leaves_one_row_with_its_decision_and_its_branch(firings, fields, decision, path):
    org.check_payload("notify-user", payload(**fields), policy=pol(OWNER))
    [(args, kw)] = firings
    assert args == (org.GATE_ID, decision) and kw["caller"] == "notify-user"
    assert kw["extra"]["decision_path"] == path and kw["extra"]["surface"] == "notify-user"


def test_an_allowlist_that_cannot_be_built_leaves_a_fail_open_row_naming_why(firings):
    v = org.check_payload("notify-user", payload(RecipientEmail=CUSTOMER), policy=org.Policy())
    [(args, kw)] = firings
    assert v.decision == "unavailable" and args == (org.GATE_ID, "fail_open")
    assert kw["extra"]["decision_path"] == "no_allowlist" and kw["gate_error"] == "no_allowlist"


def test_an_internal_error_is_unavailable_and_leaves_a_fail_open_row(firings, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(org, "evaluate", boom)
    v = org.check_payload("notify-user", payload(RecipientEmail=CUSTOMER), policy=pol(OWNER))
    [(args, kw)] = firings
    assert v.decision == "unavailable" and v.path == "internal_error" and "could not run" in v.notes[0]
    assert args == (org.GATE_ID, "fail_open") and kw["gate_error"].startswith("RuntimeError")


def test_a_payload_scan_that_crashes_is_unavailable_too(firings, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(org, "recipients_in_payload", boom)
    v = org.check_payload("notify-user", payload(RecipientEmail=CUSTOMER), policy=pol(OWNER))
    assert v.decision == "unavailable" and v.path == "internal_error" and len(firings) == 1


def test_a_probe_leaves_no_row(firings):
    for fields in ({"RecipientEmail": OWNER}, {"RecipientEmail": CUSTOMER}, {}):
        org.check_payload("notify-user", payload(**fields), record=False, policy=pol(OWNER))
    org.check_payload("notify-user", payload(RecipientEmail=CUSTOMER), record=False, policy=org.Policy())
    assert firings == []


def test_a_telemetry_failure_never_reaches_the_caller(monkeypatch):
    import _gate_log

    def boom(*a, **k):
        raise RuntimeError("log down")
    monkeypatch.setattr(_gate_log, "log", boom)
    assert org.check_payload("notify-user", payload(RecipientEmail=CUSTOMER), policy=pol(OWNER)).decision == "refuse"


def test_no_full_address_reaches_a_firing_row(firings):
    org.check_payload("notify-user", payload(RecipientEmail=[CUSTOMER, OWNER]), policy=pol(OWNER))
    text = json.dumps(firings, default=str)
    assert SHAPED_CUSTOMER in text and CUSTOMER not in text and "example" not in text and OWNER not in text


def test_the_module_names_no_recipient_of_any_deployment():
    # The owner's side comes from the environment, the approved side from the registry: the only
    # address the source may hold is the documentation example.
    assert set(org.addresses_in(MODULE.read_text(encoding="utf-8"))) <= {"someone@example.org"}


# --- the CLI ----------------------------------------------------------------------------------

def _cli(*args, stdin=None, world=None, **env_over):
    env = {k: v for k, v in os.environ.items() if k not in org.BASELINE_ENV_KEYS}
    env.update({"USER_EMAIL": OWNER, "NOTIFY_RECIPIENTS": "", "AGENTS_GROUP_EMAIL": "", "STORAGE_BACKEND": "local",
                "MIND_AGENT": AGENT})
    if world is not None:
        env["MIND_WORLD"] = str(world)
    env.update(env_over)
    return subprocess.run([sys.executable, str(MODULE), *args], input=stdin, capture_output=True, text=True,
                          env=env, timeout=60)


def _registry(world, text):
    (world / "config").mkdir(exist_ok=True)
    (world / "config" / "approved-recipients.yaml").write_text(text, encoding="utf-8")


def test_cli_allows_the_owner_and_refuses_a_customer_with_a_dedicated_exit_code(tmp_path):
    ok = _cli("--no-record", "--address", OWNER, world=tmp_path)
    assert ok.returncode == 0 and ok.stdout.strip() == "allow"
    no = _cli("--no-record", "--address", CUSTOMER, world=tmp_path)
    assert no.returncode == org.REFUSAL_RC == 8
    assert SHAPED_CUSTOMER in no.stderr and "guard-3834" in no.stderr and CUSTOMER not in no.stdout + no.stderr


def test_cli_honors_the_registry_and_its_expiry(tmp_path):
    _registry(tmp_path, f"recipients:\n  - address: {VENDOR}\n    approved_by: 'owner email'\n")
    assert _cli("--no-record", "--address", VENDOR, world=tmp_path).returncode == 0
    _registry(tmp_path, f"recipients:\n  - address: {VENDOR}\n    approved_by: 'owner email'\n    valid_to: 2020-01-01\n")
    p = _cli("--no-record", "--address", VENDOR, world=tmp_path)
    assert p.returncode == 8 and "expired 2020-01-01" in p.stderr


def test_cli_reads_a_payload_on_stdin(tmp_path):
    assert _cli("--no-record", "--payload-stdin", stdin=json.dumps(payload(RecipientEmail=OWNER)), world=tmp_path).returncode == 0
    p = _cli("--no-record", "--payload-stdin", stdin=json.dumps(payload(RecipientEmail=CUSTOMER)), world=tmp_path)
    assert p.returncode == 8 and CUSTOMER not in p.stdout + p.stderr


def test_cli_with_no_allowlist_proceeds_loudly(tmp_path):
    p = _cli("--no-record", "--address", CUSTOMER, world=tmp_path, USER_EMAIL="")
    assert p.returncode == 0 and "UNCHECKED" in p.stderr


def test_cli_turns_its_own_crash_into_a_warning_never_a_refusal(tmp_path):
    p = _cli("--no-record", "--payload-stdin", stdin="{not json", world=tmp_path)
    assert p.returncode == 0 and "could not run" in p.stderr


def test_cli_usage_error_is_exit_2_not_the_refusal_code(tmp_path):
    assert _cli("--bogus", world=tmp_path).returncode == 2


def test_cli_leaves_a_firing_row_end_to_end(tmp_path):
    # guard-3385: the baseline that tells an inert gate from a working one -- the real _gate_log,
    # a tmp meta dir, the row read back. pytest suppresses _gate_log unless this is set.
    meta = tmp_path / "meta"
    meta.mkdir()
    p = _cli("--address", CUSTOMER, world=tmp_path, MIND_META=str(meta), GATE_LOG_ALLOW_PYTEST="1")
    assert p.returncode == 8, p.stderr
    rows = [json.loads(line) for f in meta.rglob("*.jsonl") for line in f.read_text(encoding="utf-8").splitlines()
            if org.GATE_ID in line]
    assert len(rows) == 1, [str(f) for f in meta.rglob("*")]
    assert rows[0]["decision"] == "block" and rows[0]["extra"]["decision_path"] == "foreign_recipient"
    assert CUSTOMER not in "".join(f.read_text(encoding="utf-8") for f in meta.rglob("*.jsonl"))


# --- the dispatcher ---------------------------------------------------------------------------

FAKE_TRANSPORT = '''#!/usr/bin/env bash
cat > "$FAKE_OUT.$$.json"
echo "dispatched=${NOTIFY_DISPATCHED:-}" >> "$FAKE_OUT.env"
echo "fake transport accepted"
'''
_AWS = "".join(["AKI", "AQWERTYUIOPASDFGH"])


@pytest.fixture
def world(tmp_path):
    (tmp_path / "board").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "notify-transport.sh").write_text(FAKE_TRANSPORT)
    return tmp_path


def _run(world, *args, stdin=None):
    env = {k: v for k, v in os.environ.items() if k not in org.BASELINE_ENV_KEYS}
    env.update({"MIND_WORLD": str(world), "STORAGE_BACKEND": "local", "MIND_AGENT": AGENT, "FAKE_OUT": str(world / "fake"),
                "USER_EMAIL": OWNER, "NOTIFY_RECIPIENTS": "", "AGENTS_GROUP_EMAIL": ""})
    env.pop("EMAIL_SEND_ALLOW_DUPLICATE", None)
    return subprocess.run([sys.executable, str(SCRIPTS / "notify_dispatch.py"), "--no-mirror-peers", "--agent", AGENT, *args],
                          input=stdin, env=env, capture_output=True, text=True, timeout=120)


def _stdin(**kw):
    d = payload(XPayloadProvenance="test/v1")
    d.update(kw)
    return json.dumps(d)


def _sent(world):
    return sorted(world.glob("fake.*.json"))


def _ledger(world):
    p = world / "notifications-sent.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []


def test_the_recipient_exit_code_is_eight_and_distinct():
    others = {nd.RC_SENT, nd.RC_USAGE, nd.RC_ROUTED, nd.RC_DUP, nd.RC_NO_TRANSPORT, nd.RC_TRANSPORT_FAIL, nd.RC_DATA_CLASS}
    assert nd.RC_RECIPIENT == org.REFUSAL_RC == 8 and nd.RC_RECIPIENT not in others


def test_a_customer_recipient_is_refused_before_anything_is_sent_routed_or_recorded(world):
    p = _run(world, "--payload-stdin", "--category", "decision-needed", stdin=_stdin(RecipientEmail=CUSTOMER))
    assert p.returncode == nd.RC_RECIPIENT, p.stderr
    assert SHAPED_CUSTOMER in p.stderr and "guard-3834" in p.stderr and CUSTOMER not in p.stdout + p.stderr
    assert _sent(world) == [], "the transport must not be called"
    assert _ledger(world) == [], "no ledger row for a send that did not happen"
    assert list((world / "board").iterdir()) == [], "nothing is re-routed to the board either"


def test_the_owner_as_recipient_and_no_recipient_at_all_are_sent(world):
    assert _run(world, "--payload-stdin", "--category", "decision-needed", stdin=_stdin(RecipientEmail=OWNER)).returncode == nd.RC_SENT
    # a second, different notice: the outreach ledger refuses a repeat of the first one (rc 4)
    other = _stdin(Title="Keep the nightly export retention? (g-2)",
                   Body="Separate matter: the nightly export for g-2 finished and I kept the default retention. Override if you disagree.")
    assert _run(world, "--payload-stdin", "--category", "decision-needed", stdin=other).returncode == nd.RC_SENT
    assert len(_sent(world)) == 2


def test_an_owner_approved_recipient_is_sent_and_reaches_the_transport(world):
    _registry(world, f"recipients:\n  - address: {VENDOR}\n    approved_by: 'owner email 2026-11-01'\n")
    p = _run(world, "--payload-stdin", "--category", "decision-needed", stdin=_stdin(RecipientEmail=VENDOR))
    assert p.returncode == nd.RC_SENT, p.stderr
    [out] = _sent(world)
    assert json.loads(out.read_text())["RecipientEmail"] == VENDOR


def test_an_expired_approval_is_refused_and_says_so(world):
    _registry(world, f"recipients:\n  - address: {VENDOR}\n    approved_by: 'owner email'\n    valid_to: 2020-01-01\n")
    p = _run(world, "--payload-stdin", "--category", "decision-needed", stdin=_stdin(RecipientEmail=VENDOR))
    assert p.returncode == nd.RC_RECIPIENT and "expired 2020-01-01" in p.stderr and _sent(world) == []


def test_a_recipient_that_cannot_be_read_is_refused(world):
    p = _run(world, "--payload-stdin", "--category", "decision-needed", stdin=_stdin(RecipientEmail="user@exämple.com"))
    assert p.returncode == nd.RC_RECIPIENT and "cannot be checked" in p.stderr and _sent(world) == []


def test_dry_run_gives_the_verdict_and_sends_nothing(world):
    no = _run(world, "--payload-stdin", "--category", "decision-needed", "--dry-run", stdin=_stdin(RecipientEmail=CUSTOMER))
    assert no.returncode == nd.RC_RECIPIENT
    ok = _run(world, "--payload-stdin", "--category", "decision-needed", "--dry-run", stdin=_stdin(RecipientEmail=OWNER))
    assert ok.returncode == nd.RC_SENT and "would_send" in ok.stdout
    assert _sent(world) == [] and _ledger(world) == []


def test_the_data_class_gate_still_speaks_first(world):
    p = _run(world, "--payload-stdin", "--category", "decision-needed",
             stdin=_stdin(RecipientEmail=CUSTOMER, Footer=f"key {_AWS}"))
    assert p.returncode == nd.RC_DATA_CLASS, p.stderr


def test_a_crash_in_the_gate_fails_open_and_loud_and_never_reads_as_a_refusal(world, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(org, "check_payload", boom)
    rc = nd.dispatch(agent=AGENT, category="decision-needed", payload=payload(RecipientEmail=CUSTOMER), world=world,
                     mirror_peers=False, dry_run=True)
    assert rc != nd.RC_RECIPIENT and "could not run" in capsys.readouterr().err


def test_a_missing_gate_module_fails_open_and_loud(world, monkeypatch, capsys):
    # guard-5430: a tree that holds the dispatcher but not the gate (a staged copy, an older checkout)
    # must keep notifying, and the absence must never be invented into a refusal.
    monkeypatch.setitem(sys.modules, "outbound_recipient_gate", None)
    rc = nd.dispatch(agent=AGENT, category="decision-needed", payload=payload(RecipientEmail=CUSTOMER), world=world,
                     mirror_peers=False, dry_run=True)
    assert rc == nd.RC_SENT and "could not run" in capsys.readouterr().err


def test_a_dry_run_asks_the_gate_to_leave_no_row_and_a_real_send_asks_for_one(world, monkeypatch):
    # The gate's own tests prove record=False leaves nothing; this pins that the dispatcher PASSES it.
    seen = []

    def spy(surface, p, *, record=True, policy=None):
        seen.append(record)
        return org.Verdict("refuse", message="stop", path="foreign_recipient")
    monkeypatch.setattr(org, "check_payload", spy)
    for dry in (True, False):
        rc = nd.dispatch(agent=AGENT, category="decision-needed", payload=payload(RecipientEmail=CUSTOMER), world=world,
                         mirror_peers=False, dry_run=dry)
        assert rc == nd.RC_RECIPIENT
    assert seen == [False, True]


def test_the_gate_judges_a_prebuilt_payload_only_and_prints_its_notes_before_the_refusal(world, monkeypatch, capsys):
    calls = []

    def spy(surface, p, *, record=True, policy=None):
        calls.append(p)
        return org.Verdict("refuse", message="REFUSAL-TEXT", notes=["NOTE-LINE"], path="foreign_recipient")
    monkeypatch.setattr(org, "check_payload", spy)
    rc = nd.dispatch(agent=AGENT, category="decision-needed", payload=payload(RecipientEmail=CUSTOMER), world=world,
                     mirror_peers=False, dry_run=True)
    err = capsys.readouterr().err
    assert rc == nd.RC_RECIPIENT and len(calls) == 1
    assert err.index("NOTE-LINE") < err.index("REFUSAL-TEXT")
    # a message the builder assembles carries no recipient field, so the gate is not asked about it
    calls.clear()
    nd.dispatch(agent=AGENT, category="decision-needed", subject="Retire the legacy PK? (g-115-6222)", message="A body.",
                world=world, mirror_peers=False, dry_run=True, builder_args=["--project-root", str(world)])
    assert calls == []


# --- registration -----------------------------------------------------------------------------

def test_the_gate_is_registered_with_its_seams_and_no_override_flag():
    import yaml
    gates = yaml.safe_load((REPO / "core" / "config" / "gates.yaml").read_text(encoding="utf-8"))["gates"]
    [g] = [x for x in gates if x["id"] == org.GATE_ID]
    assert g["script"] == "core/scripts/outbound_recipient_gate.py" and (REPO / g["script"]).is_file()
    assert g["instrumented"] is True and g["override_flag"] is None and g["retirement_eligible"] is False
    assert any(s["file"] == "core/scripts/notify_dispatch.py" for s in g["sites"])
    assert "guard-3834" in g["rb_evidence"]
