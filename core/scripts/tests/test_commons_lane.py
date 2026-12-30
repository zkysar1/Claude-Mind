"""Tests for commons_lane.py - the lessons a world may share with the commons, queued and screened.

The owner's story (g-306-652): every Mind contributes what it learns to the commons, under its
world's sharing tier, and nothing concrete leaves with it. This stage classifies, generalizes
and screens; it sends nothing. These tests pin the promises that make a later send safe:

  - a lesson earns a shareable audience (default is NOT shared), and the world's never-leave
    rules beat everything;
  - what leaves is replaced, not trimmed: ids, paths, hosts, addresses, hashes, agent names and
    the world's own redactions are gone from the record, and the record passes the local screen;
  - what cannot be made safe is REFUSED with a reason, never dropped and never sent raw;
  - the ledger is append-only, idempotent, admits only what was learned after the lane started,
    and is merge class (a);
  - a real run needs a permitting dial and a stated config; under a private dial the lane is OFF.

Every refusal and gate has a positive control (the thing that must happen) beside its negative.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_lane.py -q
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
import threading
import time
import types
import unicodedata
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_lane as lane  # noqa: E402
import commons_screen as screen  # noqa: E402

REAL_EGRESS_VERDICT = lane.egress_verdict

BASE = "2026-11-12T13:00:00.000001"      # the baseline a first sweep writes in these tests
OLD = "2026-11-12T12:00:00"             # created before the baseline: not admitted
NEW = "2026-11-12T14:00:00"             # created after it: admitted
T1, T2, T3 = "2026-11-12T15:00:00.000001", "2026-11-12T16:00:00.000001", "2026-11-12T17:00:00.000001"
# A key-shaped fixture (the documented example shape, not a credential). It is assembled so this
# file holds no token-shaped literal for the commit-time secret scanner to mistake for one.
FAKE_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.fixture
def world(tmp_path):
    return tmp_path


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    # A call that forgets world_dir falls back to the process-global world; make that fallback
    # "no world" so a slip raises instead of writing to the production ledger (guard-1039).
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    monkeypatch.setattr(lane, "_default_env_id", lambda: None)
    monkeypatch.setattr(lane, "_agent_names_from_disk", lambda: [])
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "selective"))
    for var in ("MIND_AGENT", "MIND_SID", "COMMONS_POLICY"):
        monkeypatch.delenv(var, raising=False)


def cfg_for(**over):
    cfg = {"never_leave": {"categories": [], "tags": []}, "private_terms": [], "redact": [],
           "agent_names": [], "since": None, "daily_cap": 20, "present": True}
    cfg.update(over)
    return cfg


def ops_rb(ident="rb-7", **over):
    entry = {"id": ident, "status": "active", "type": "failure", "applies_to": "framework",
             "title": "Verify a write by reading it back, not by trusting the exit code",
             "content": "After the writer returned success the file on disk was stale. Read it back and "
                        "compare before reporting that the write landed.\n\nA second paragraph of detail.",
             "category": "verification", "tags": ["verification", "evidence"],
             "when_to_use": {"conditions": ["about to report a write as done"]}, "created": NEW}
    entry.update(over)
    return entry


def dev_guard(ident="guard-9", **over):
    entry = {"id": ident, "status": "active", "category": "database", "source": "measured incident",
             "rule": "A database read right after a write to the same key must be a consistent read, "
                     "or it can return the stale item.",
             "trigger_condition": "reading an item right after updating it", "created": NEW}
    entry.update(over)
    return entry


def cand_of(source, entry):
    cand = lane.make_candidate(source, entry)
    assert cand is not None
    return cand


def gen(entry, source="reasoning-bank", audience="agent-operations", cfg=None, env_id="world-1"):
    return lane.generalize(cand_of(source, entry), audience, cfg or cfg_for(), env_id=env_id)


def sweep(world, entries, now, **kw):
    kw.setdefault("cfg", cfg_for())
    kw.setdefault("env_id", "world-1")
    return lane.sweep(world, entries, now=now, **kw)


def entry_rows(world):
    return [r for r in lane.read_rows(world) if r.get("op") == "entry"]


# ------------------------------------------------------------------ candidates --

def test_inactive_and_textless_records_are_not_candidates():
    assert lane.make_candidate("reasoning-bank", ops_rb(status="retired")) is None
    assert lane.make_candidate("reasoning-bank", ops_rb(content="")) is None
    assert lane.make_candidate("guardrail", dev_guard(rule="")) is None
    assert lane.make_candidate("journal", ops_rb()) is None            # only the two stores are sources
    assert lane.make_candidate("reasoning-bank", ops_rb()) is not None  # positive control


def test_guardrail_without_a_title_uses_its_first_sentence_and_keeps_the_action_hint():
    cand = cand_of("guardrail", dev_guard(action_hint="Add consistentRead to the request."))
    assert cand["lesson"].startswith("A database read right after a write")
    assert cand["lesson"].endswith("consistent read, or it can return the stale item.")
    assert "Add consistentRead to the request." in cand["body"]
    assert cand["outcome"] == "rule"


def test_source_hash_changes_with_the_text_and_not_with_the_id_or_date():
    a = cand_of("reasoning-bank", ops_rb("rb-1"))
    b = cand_of("reasoning-bank", ops_rb("rb-2", created=OLD))
    c = cand_of("reasoning-bank", ops_rb("rb-3", content="Different text altogether, long enough to matter."))
    assert a["src_hash"] == b["src_hash"] != c["src_hash"]
    assert a["key"] == "reasoning-bank:rb-1"


# --------------------------------------------------------------- classification --

def test_a_lesson_must_earn_a_shareable_audience_and_the_default_is_domain():
    cfg = cfg_for()
    assert lane.classify(cand_of("reasoning-bank", ops_rb()), cfg) == ("agent-operations", "operations")
    assert lane.classify(cand_of("guardrail", dev_guard()), cfg) == ("developer-tool", "developer_topic")
    unknown = ops_rb(applies_to="", category="billing-disputes", tags=["customer-x"])
    assert lane.classify(cand_of("reasoning-bank", unknown), cfg) == ("domain", "unclassified_domain")


def test_never_leave_categories_and_tags_beat_every_other_rule():
    cfg = cfg_for(never_leave={"categories": ["verification"], "tags": ["hush"]})
    assert lane.classify(cand_of("reasoning-bank", ops_rb()), cfg) == ("domain", "never_leave_category")
    tagged = ops_rb(category="retrieval", tags=["Hush"])
    assert lane.classify(cand_of("reasoning-bank", tagged), cfg) == ("domain", "never_leave_tag")
    # positive control: the same entries leave when nothing is declared
    assert lane.classify(cand_of("reasoning-bank", ops_rb()), cfg_for())[0] == "agent-operations"
    assert lane.classify(cand_of("reasoning-bank", tagged), cfg_for())[0] == "agent-operations"


def test_user_provided_and_user_origin_entries_never_leave():
    cfg = cfg_for()
    assert lane.classify(cand_of("reasoning-bank", ops_rb(type="user_provided")), cfg) == ("domain", "user_provided")
    owner = dev_guard(source="owner directive 2026-11-01")
    assert lane.classify(cand_of("guardrail", owner), cfg) == ("domain", "user_origin")
    assert lane.classify(cand_of("guardrail", dev_guard(source="measured incident")), cfg)[0] == "developer-tool"


def test_operations_outranks_a_developer_topic_and_keywords_match_whole_words_only():
    both = ops_rb(applies_to="", category="verification", tags=["database"])
    assert lane.classify(cand_of("reasoning-bank", both), cfg_for())[0] == "agent-operations"
    assert lane.topic_buckets(["rest endpoint"]) == ["api"]            # positive control
    assert lane.topic_buckets(["restraint"]) == []                      # `rest` is not `restraint`
    assert lane.ops_match(["agent loops"]) and not lane.ops_match(["agentless"])


# ---------------------------------------------------------------- generalization --

KITCHEN_SINK = ops_rb(
    title="Re-read g-115-4412 before trusting the exit code from commons_lane.py",
    content=("On 2026-11-12 alpha ran core/scripts/commons_lane.py against https://api.internal.example.com/v1/items "
             "and bob@example.org saw 10." "1.2.3 fail; request 3f2504e0-4f89-41d3-9a0c-0305e82c3301 and hash "
             "0123456789abcdef0123 were logged (see rb-4412 and /aspirations). Host cc-77 had it too.\n\n"
             "A second paragraph about guard-77 and C:\\Users\\bob\\notes.txt.\n\n"
             "A third paragraph: the run set WIDGET_MODE=strict at 7e4d90b2 and wrote agents/<agent>/notes.jsonl."),
    when_to_use={"conditions": ["after a run on the box named cc-77"]},
    tags=["verification", "alpha", "Q3-secret-project", "cc-77"])

LEAKS = ["g-115-4412", "commons_lane.py", "core/scripts", "api.internal.example.com", "bob@example.org",
         "10." "1.2.3", "3f2504e0", "0123456789abcdef0123", "rb-4412", "/aspirations", "guard-77",
         "C:\\Users", "notes.txt", "alpha", "cc-77", "Q3-secret-project", "https://",
         "WIDGET_MODE", "7e4d90b2", "<agent>", "notes.jsonl"]


def test_everything_internal_is_replaced_and_the_record_passes_the_local_screen():
    cfg = cfg_for(agent_names=["alpha"], redact=[r"(?<![\w-])cc-\d+(?![\w-])"])
    out = gen(KITCHEN_SINK, cfg=cfg)
    blob = json.dumps(out["record"])
    for leak in LEAKS:
        assert leak not in blob, f"{leak!r} survived generalization"
    pattern = out["record"]["pattern"]
    assert "a task" in pattern["lesson"] and "a script" in pattern["lesson"]
    for word in ("a link", "an address", "a network address", "an identifier", "a hash", "an earlier lesson",
                 "a command", "an agent", "a rule", "a path", "a private name", "a setting"):
        assert word in " ".join(pattern["approach"] + [pattern["context"]]), word
    assert screen.leakage_test(pattern) == (True, [])
    assert {"url", "email", "uuid", "ip", "path", "file", "id", "hash", "setting", "redacted", "agent", "command"} <= set(out["notes"])


def test_the_negative_control_the_same_text_raw_trips_the_screen():
    raw = {"context": "", "approach": [KITCHEN_SINK["content"]], "outcome": "failure", "lesson": "x",
           "tags": [], "signature": "", "sourceTraceIds": [], "contributorIds": []}
    ok, reasons = screen.leakage_test(raw)
    assert not ok and len(reasons) >= 5


# ----------------------------------------- what the first read of a real batch found still standing --
# Reading the lessons a world was about to send showed what the cleaning had left in them: the names of settings, short hashes,
# paths written as templates (`data/<user>/notes.jsonl`), file types it did not know, and an id with a letter after its numbers.
# Each shape is tried in the layouts a real text has (alone, quoted, one to a line, beside punctuation) and beside the look-alikes
# that must stay.

def cleaned(text):
    return lane.clean_text(text)[0]


SETTING_NAMES = ["WIDGET_MODE", "V2_ENDPOINT", "MAX_RETRY_COUNT"]       # short enough that the long-token pass never reads one alone
SETTING_LAYOUTS = [
    ("{n}", "a setting"), ("Set {n} before the run.", "Set a setting before the run."), ("`{n}`", "a setting"),
    ("'{n}' and \"{n}\"", "'a setting' and \"a setting\""), ("{n}=local", "a setting=local"), ("{n} = 40", "a setting = 40"),
    ("one\n{n}\nthree", "one\na setting\nthree"), ("a,{n},b", "a,a setting,b"), ("({n}).", "(a setting)."),
    ("--{n}", "--a setting"), ("lines[-{n}:]", "lines[-a setting:]"), ("x {n}\n\ny {n}", "x a setting\n\ny a setting"),
]
PUBLIC_CODES = ["E_ACCESSDENIED", "O_APPEND", "ERROR_MORE_DATA", "ERR_NOT_FOUND", "STATUS_PENDING", "AF_INET", "SIG_IGN",
                "ORIG_HEAD", "FETCH_HEAD", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REBASE_HEAD"]
HASHES = ["0a1b2c3d", "7e4d90b2", "1a2b3c4", "0a1b2c3d4e", "5c8f13a96d0", "5C8F13A9", "0A1b2C3d"]       # seven to eleven, any case
HASH_LAYOUTS = [
    ("{h}", "a hash"), ("`{h}`", "a hash"), ("({h})", "(a hash)"), ("{h}.", "a hash."), ("run {h}, then", "run a hash, then"),
    ("ref: {h}\nnext", "ref: a hash\nnext"), ("a,{h},b", "a,a hash,b"), ("{h}/x", "a hash/x"), ("v-{h}", "v-a hash"),
    ("{h}-x", "a hash-x"),
]


@pytest.mark.parametrize("name", SETTING_NAMES)
@pytest.mark.parametrize("layout, expected", SETTING_LAYOUTS)
def test_a_settings_name_is_replaced_in_every_layout_a_text_has(name, layout, expected):
    assert cleaned(layout.format(n=name)) == expected


@pytest.mark.parametrize("code", PUBLIC_CODES)
def test_a_code_of_the_system_a_protocol_or_git_is_no_worlds_setting_and_stays(code):
    # A lesson that was already sent carried one. Replacing it changes what that lesson hashes to, and it would be sent again.
    assert cleaned(f"It returned {code} twice.") == f"It returned {code} twice."


@pytest.mark.parametrize("name", ["ERRORS_LIST", "OFFSET_LIMIT", "SIGNAL_MASK", "STATUSBAR_MODE", "E2_NAME", "ORIG_HEADER_X",
                                  "EXAMPLE_NAME"])
def test_a_name_that_only_begins_like_a_public_code_is_still_a_setting(name):
    assert cleaned(f"saw {name} here") == "saw a setting here"


def test_a_name_of_twenty_characters_or_more_that_is_all_words_is_still_a_setting():
    # The long-token pass reads this 21-character run, finds only words joined by underscores, and leaves it for this rule.
    assert cleaned("saw MAX_RETRY_COUNT_LIMIT here") == "saw a setting here"


@pytest.mark.parametrize("text", ["saw widget_mode here", "saw Widget_Mode here", "read lane.WIDGET_MODE here", "JSON and YAML and HTTP"])
def test_only_a_capitalized_name_that_is_not_read_off_a_module_is_a_setting(text):
    assert cleaned(text) == text


@pytest.mark.parametrize("ident", HASHES)
@pytest.mark.parametrize("layout, expected", HASH_LAYOUTS)
def test_a_short_hash_is_replaced_in_every_layout_a_text_has(ident, layout, expected):
    assert cleaned(layout.format(h=ident)) == expected


@pytest.mark.parametrize("text", ["1a2b3c", "effaced", "deadbee", "20261115", "12345678", "abcdefab"])
def test_a_run_too_short_a_number_and_a_word_made_of_hex_letters_are_not_a_hash(text):
    assert cleaned(f"at {text} now") == f"at {text} now"


def test_a_hash_a_setting_and_a_public_code_in_one_text_are_each_met_as_themselves():
    assert cleaned("0a1b2c3d and WIDGET_MODE and E_ACCESSDENIED") == "a hash and a setting and E_ACCESSDENIED"


def test_a_slug_ending_in_a_hash_is_replaced_whole_by_the_long_token_pass():
    assert cleaned("branch trial/pr-948-on-0a1b2c3d here") == "branch an identifier here"


def test_a_name_in_a_token_the_long_token_pass_spaces_out_is_still_replaced():
    # `FEATURE_X2_ENABLED=true` is a 23-character token that pass writes as `FEATURE_X2_ENABLED = true`
    assert cleaned("run with FEATURE_X2_ENABLED=true now") == "run with a setting = true now"


def test_a_setting_beside_a_credential_shaped_value_goes_whole_with_it():
    value = "aB3" + "dE6gH9jK2mN5pQ8sT1v"                    # assembled: this file holds no token-shaped literal
    assert cleaned(f"export SERVICE_KEY={value} please") == "export an identifier please"


def test_a_hash_is_not_cut_out_of_a_run_the_screen_would_refuse():
    run = "ab12cd34/" + "Xy9ZqLw3Rt7Uv"          # 22 characters, and 13 after the slash: under the screen's floor of 20 once cut
    assert cleaned(f"saw {run} here") == f"saw {run} here"
    with pytest.raises(lane.Refused) as exc:
        gen(ops_rb(content=f"The header carried {run} on every call, which the proxy then logged in full."))
    assert exc.value.reason.startswith("residual:")


def test_a_name_and_value_the_gateways_scan_reads_as_a_secret_pass_once_the_name_is_gone():
    token = "WIDGET_DEFAULT_PROVIDER=acmecloud"          # 33 characters: the scan counts its entropy, the lane's own check does not
    assert screen.secret_findings(token) == ["high-entropy-token"]          # the control: as written it is refused
    out = gen(ops_rb(content=f"Run the check with {token} pinned, or the fixture writes to the shared store."))
    assert "a setting=acmecloud" in out["record"]["pattern"]["approach"][0]
    assert screen.leakage_test(out["record"]["pattern"]) == (True, [])


def test_a_setting_whose_value_is_a_secret_is_still_refused_after_its_name_is_replaced():
    value = "QwErTy" + "UiOpAs" + "DfGhJk" + "LzXcVb"       # 24 letters in mixed case, assembled
    with pytest.raises(lane.Refused) as exc:
        gen(ops_rb(content=f"Run the check with WIDGET_DEFAULT_PROVIDER={value} pinned, or the fixture writes to the shared store."))
    assert exc.value.reason == "residual:SECRET"


@pytest.mark.parametrize("name, word", [("parse.ts", "a script"), ("view.tsx", "a script"), ("load.cjs", "a script"),
                                        ("load.mjs", "a script"), ("page.test.tsx", "a script"), ("notes.txt", "a data file"),
                                        ("run.out", "a data file")])
def test_a_file_of_a_type_the_lane_did_not_once_know_is_named_by_its_kind(name, word):
    assert cleaned(f"see {name} now") == f"see {word} now"


@pytest.mark.parametrize("text", ["Next.js", "Vert.x", "json.dumps", "e.g.", "a.b", "README.md", "conftest.py"])
def test_a_product_name_a_call_and_a_public_file_are_not_replaced(text):
    assert cleaned(f"see {text} now") == f"see {text} now"


@pytest.mark.parametrize("path", ["data/<user>/notes.jsonl", "sessions/<SID>/scratch/", "Widgets/<env>/history.jsonl", "/proc/<pid>",
                                  "world/<name>/x", "a/<b>/c", "<a>/<b>/<c>"])
def test_a_path_written_as_a_template_is_a_path(path):
    assert cleaned(f"see {path} now") == "see a path now"


@pytest.mark.parametrize("text", ["x <y> z", "List<String>/x", "a < b and c > d", "if a<b>c"])
def test_angle_brackets_that_make_no_path_leave_the_text_alone(text):
    assert cleaned(f"see {text} now") == f"see {text} now"


@pytest.mark.parametrize("ident", ["g-374-137-e", "g-12-3-d", "g-12-3"])
def test_a_goal_id_with_a_letter_after_its_numbers_is_one_id(ident):
    assert cleaned(f"see {ident} now") == "see a task now"


# ------------------------------------------ an address the screen's email pattern cannot read --
# The screen's email pattern needs a name character right before the `@`, and the host rules skip a host that follows an `@`, so an
# address whose local part is a template (`name+<id>@domain`) passed the cleaner and the screen whole, domain and all. The first read
# of a real batch (2026-11-17) found one: it stood in a lesson, and the screen refused that lesson only because the domain held a
# listed name. Each shape is tried in the layouts a real text has, beside the look-alikes that must stay, and what cleaning cannot
# replace and still holds an `@` before a host refuses the lesson. The addresses here are synthetic, on reserved documentation domains.

# A template that ENDS the local part is the gap: with a name character right before the `@` the screen's pattern already reads the tail.
TEMPLATE_LOCALS = ["jane+<id>", "<user>", "<first>.<last>", "{name}", "{user}+{id}", "[user]", "x<y>"]
ADDRESS_LAYOUTS = [
    ("{a}", "an address"), ("mail {a} now", "mail an address now"), ("write to {a}.", "write to an address."),
    ("({a})", "(an address)"), ("`{a}`", "an address"), ("'{a}' and \"{a}\"", "'an address' and \"an address\""),
    ("one\n{a}\nthree", "one\nan address\nthree"), ("a,{a},b", "a,an address,b"),
]
ADDRESS_DOMAINS = ["example.com", "mail.example.com", "example.org", "example.museum"]      # the last: a suffix the host rule does not know
# Each look-alike is no address, and replacing or refusing it would break what the lesson says:
NOT_AN_ADDRESS = [
    "@pytest.mark.parametrize",      # a decorator: no name before the `@`, and its last label is no top-level domain
    "@app.route",                    # the same, two labels
    "@types/node",                   # a package scope: no host after the `@`
    "pkg@v1.2.3",                    # a version pin: `v1.2.3` is no host
    "HEAD@{upstream}",               # a git ref: a brace after the `@`
    "stash@{0}",                     # a git ref
    "@org.junit.Test",               # an annotation: its last label is no top-level domain
    "ask @someone",                  # a handle: no host
    "a@b",                           # no dot, no host
]


@pytest.mark.parametrize("local", TEMPLATE_LOCALS)
@pytest.mark.parametrize("layout, expected", ADDRESS_LAYOUTS)
def test_an_address_with_a_template_before_its_at_sign_is_replaced_in_every_layout_a_text_has(local, layout, expected):
    assert cleaned(layout.format(a=f"{local}@example.com")) == expected


@pytest.mark.parametrize("domain", ADDRESS_DOMAINS)
def test_the_domain_of_a_template_address_goes_with_it(domain):
    assert cleaned(f"mail jane+<id>@{domain} now") == "mail an address now"


@pytest.mark.parametrize("text", NOT_AN_ADDRESS)
def test_an_at_sign_that_is_no_address_leaves_the_text_alone_and_is_not_refused(text):
    out = cleaned(f"see {text} now")
    assert out == f"see {text} now"
    assert lane._lane_residuals(out, cfg_for(), None) == []


def test_a_bare_at_domain_left_by_cleaning_refuses_the_lesson_and_the_same_text_without_the_at_sign_does_not():
    with pytest.raises(lane.Refused) as exc:
        gen(ops_rb(content="Allow mail from @example.com only, or the filter drops the rest."))
    assert exc.value.reason == "residual:AT_DOMAIN" and "AT_DOMAIN" in exc.value.detail
    out = gen(ops_rb(content="Allow mail from example.com only, or the filter drops the rest."))      # the control: a host is replaced
    assert "a host" in out["record"]["pattern"]["approach"][0]


def test_a_lesson_with_a_template_address_leaves_without_the_address_and_keeps_the_rest():
    out = gen(ops_rb(content="Send the report to jane+<id>@example.com once the run ends, so the owner sees it."))
    pattern, blob = out["record"]["pattern"], json.dumps(out["record"])
    assert "example.com" not in blob and "<id>" not in blob                                                       # the leak is gone
    assert pattern["approach"][0] == "Send the report to an address once the run ends, so the owner sees it."    # its place and the text around it stay
    assert "email" in out["notes"] and screen.leakage_test(pattern) == (True, [])


def test_with_the_replacement_switched_off_the_lane_refuses_a_template_address_it_could_not_replace(monkeypatch):
    entry = ops_rb(content="Send the report to jane+<id>@example.com once the run ends, so the owner sees it.")
    monkeypatch.setattr(lane, "_EMAIL_TEMPLATE", re.compile(r"(?!)"))          # the control: a rule that matches nothing
    with pytest.raises(lane.Refused) as exc:
        gen(entry)
    assert exc.value.reason == "residual:AT_DOMAIN"


def test_the_record_shape_signature_tags_and_world_identity():
    out = gen(ops_rb(), env_id="world-1")
    rec, pattern = out["record"], out["record"]["pattern"]
    assert rec["signature"] == pattern["signature"] == out["signature"]
    assert re.fullmatch(r"mind-ops-[a-z]{16}", rec["signature"])
    assert not rec["signature"].startswith("zds:omni:") and screen.is_opaque_signature(rec["signature"])
    assert {"agent-operations", "members-only"} <= set(pattern["tags"])
    assert pattern["sourceTraceIds"] == [] and pattern["contributorIds"] == [lane.world_token("world-1")]
    assert pattern["contributorIds"][0] != lane.world_token("world-2")
    assert rec["distinctSources"] == 1 and rec["provenance"] == lane.PROVENANCE
    assert rec["emittedAt"] == NEW[:10] + "T00:00:00Z"           # the day it was created, and no time of day
    assert pattern["outcome"] == "failure"


def test_developer_tool_lessons_are_not_members_only_and_use_their_own_prefix():
    out = gen(dev_guard(), source="guardrail", audience="developer-tool")
    tags = out["record"]["pattern"]["tags"]
    assert "developer-tool" in tags and "members-only" not in tags and "database" in tags
    assert re.fullmatch(r"mind-dev-[a-z]{16}", out["signature"])


# --------------------------------------- a developer-tool lesson's tags are public: topic words only --
# Lodestar shows a lesson's signature and tags to anyone, and a developer-tool lesson (unlike an agent-operations one) is not
# members-only. An entry's own tags are the words of the world that wrote it: a skill name or an internal label reads as a
# plain word to every screen, and one went out in 5 of the first 6 developer-tool records a dry run built on 2026-11-14. So
# such a record keeps the topic words of the shared taxonomy (twelve of its thirteen buckets, the same in every world,
# naming no one; the thirteenth, `agent`, is the agent-operations vocabulary) and its audience tag.

NEUTRAL_TAGS = ["lane-ledger", "iteration-push", "good-tag"]    # plain letters, no id, no name, no word of the agent-operations
#                                                                 vocabulary (that would classify the entry as one): every earlier rule kept them
TOPIC_WORDS = [bucket for bucket, _ in lane.DEV_TOPICS]


def dev_tags(entry, source="reasoning-bank"):
    return gen(entry, source=source, audience="developer-tool")["record"]["pattern"]["tags"]


def test_a_developer_tool_record_keeps_only_topic_words_and_its_audience_tag():
    assert dev_tags(dev_guard(tags=["database", *NEUTRAL_TAGS]), source="guardrail") == ["database", "developer-tool"]


@pytest.mark.parametrize("bucket", TOPIC_WORDS)
def test_each_topic_word_is_kept_however_the_entry_reached_it_and_no_tag_of_the_entry_is(bucket):
    first, second = dict(lane.DEV_TOPICS)[bucket][:2]           # two words of the topic (a bucket's own name is not always one)
    assert lane.topic_buckets([first]) == lane.topic_buckets([second]) == [bucket]    # each reaches exactly this topic
    by_category = ops_rb(category=first, tags=NEUTRAL_TAGS)
    by_tag = ops_rb(category="verification", tags=[second, *NEUTRAL_TAGS])
    assert dev_tags(by_category) == dev_tags(by_tag) == sorted([bucket, "developer-tool"])


def test_the_same_entry_keeps_its_own_tags_on_an_operations_record_and_loses_them_on_a_developer_tool_one():
    entry = ops_rb(category="database", tags=["verification", *NEUTRAL_TAGS])
    assert {"verification", *NEUTRAL_TAGS} <= set(gen(entry, audience="agent-operations")["record"]["pattern"]["tags"])
    assert dev_tags(entry) == ["database", "developer-tool"]    # members-only keeps its own words; the public record does not


def test_a_developer_tool_lesson_is_queued_once_and_a_second_sweep_adds_nothing(world):
    admitted_world(world)
    entry = dev_guard(tags=["database", *NEUTRAL_TAGS])
    first = sweep(world, {"guardrail": [entry]}, T1)
    assert first["summary"]["screened"] == 1 and entry_rows(world)[0]["audience"] == "developer-tool"
    again = sweep(world, {"guardrail": [entry]}, T2)
    assert again["summary"]["unchanged"] == 1 and again["rows"] == []


def test_the_same_content_gives_the_same_signature_and_different_content_does_not():
    a, b = gen(ops_rb("rb-1")), gen(ops_rb("rb-2"))
    assert a["signature"] == b["signature"] and a["content_hash"] == b["content_hash"]
    c = gen(ops_rb("rb-3", content="Entirely different reasoning that is long enough to count as a body."))
    assert c["signature"] != a["signature"]


def test_long_bodies_are_cut_on_a_boundary_and_noted():
    body = "\n\n".join(f"Paragraph {i}: " + "word " * 80 for i in range(20))
    out = gen(ops_rb(content=body))
    pattern = out["record"]["pattern"]
    assert len(pattern["approach"]) <= lane.MAX_STEPS
    assert sum(len(s) for s in pattern["approach"]) <= lane.MAX_APPROACH_CHARS
    assert all(len(s) <= lane.MAX_STEP for s in pattern["approach"])
    assert "truncated" in out["notes"]


def test_a_tag_that_names_something_internal_is_dropped_not_sent():
    cfg = cfg_for(agent_names=["alpha"], private_terms=["Zebra"], redact=[r"cc-\d+"])
    entry = ops_rb(tags=["alpha-notes", "zebra-plan", "box-cc-12", "rb-12", "exp-capture", "good-tag", "framework"])
    tags = gen(entry, cfg=cfg)["record"]["pattern"]["tags"]
    for bad in ("alpha-notes", "zebra-plan", "box-cc-12", "rb-12", "exp-capture", "framework"):
        assert bad not in tags, bad
    assert "good-tag" in tags                                            # positive control


# ---------------------------- names that must not reach a reader, and the signature that names no one --
# Lodestar shows a lesson's signature and tags to anyone (owner decision 2026-11-14, condition c: a lesson's signature
# never carries the name of the home it came from). The signature is made from the lesson's content and nothing else,
# so no world can be in it. The world's own id is the one name the lane always holds, so it needs no config. A name the
# lane cannot know, such as a display name, is declared under `private_terms`; a declared name of two or more words is
# met in any spelling, because a tag holds only letters and hyphens and could never match the literal `Willow Hollow`.
# The ids differ in shape on purpose: several words, digits, one word, and `mind`, a word the lane writes itself.
# `acme-demo-01` and `acme-demo-03` are in on purpose. Made into a contributor token of `mind-` and sixteen letters, each
# was a finding of the gateway's secret scan, and every lesson from such a world was refused as SECRET whatever it said.
# The token is fourteen letters now, and the section on the contributor token, below, sweeps it.

WORLD_IDS = ["maple-hollow-home", "willow-hollow-home", "acme-demo-01", "acme-demo-02", "acme-demo-03", "mapleholl",
             "mind", "x9"]
SPELLINGS = ["maple-hollow-home", "Maple Hollow Home", "MAPLE_HOLLOW_HOME", "maplehollowhome", "maple\nhollow  home",
             "Maple-hollow_Home"]


@pytest.mark.parametrize("world_id", WORLD_IDS)
def test_the_signature_is_made_from_the_content_alone_whatever_the_world_is_called(world_id):
    base = gen(ops_rb(), env_id="world-1")
    out = gen(ops_rb(), env_id=world_id)               # a world named `mind` must not refuse every lesson
    assert out["signature"] == base["signature"] and out["content_hash"] == base["content_hash"]
    rec = out["record"]
    seen = json.dumps({**rec["pattern"], "signature": "", "contributorIds": []}).lower()
    assert world_id not in seen and world_id not in rec["signature"][len("mind-ops-"):]
    assert rec["pattern"]["contributorIds"] == [lane.world_token(world_id)]


@pytest.mark.parametrize("world_id", ["maple-hollow-home", "willow-hollow-home", "mapleholl"])
def test_a_tag_that_carries_the_worlds_own_id_is_dropped_with_no_config(world_id):
    carrying = [world_id, world_id + "-notes", "notes-" + world_id, world_id.replace("-", ""), world_id + "s", "my" + world_id]
    entry = ops_rb(tags=["verification", "good-tag", *carrying])
    tags = gen(entry, env_id=world_id)["record"]["pattern"]["tags"]
    assert {"verification", "good-tag"} <= set(tags)
    assert not [t for t in tags if world_id.replace("-", "") in t.replace("-", "")]
    assert set(carrying) <= set(gen(entry, env_id="world-1")["record"]["pattern"]["tags"])      # the control: another world keeps them


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_text_that_carries_the_worlds_own_id_in_any_spelling_refuses_the_entry(spelling):
    entry = ops_rb(content=f"After the deploy inside {spelling} the file on disk was stale. Read it back before "
                           "reporting that the write landed.")
    with pytest.raises(lane.Refused) as exc:
        gen(entry, env_id="maple-hollow-home")
    assert exc.value.reason == "residual:WORLD_ID" and exc.value.detail == ["WORLD_ID"]
    assert gen(entry, env_id="world-1")["record"]                      # the control: the same lesson is fine from another world


def test_only_the_whole_id_is_met_so_a_lesson_that_shares_a_word_with_it_passes():
    entry = ops_rb(content="Read the maple listing back after the deploy inside the hollow, then compare it with the write.")
    assert gen(entry, env_id="maple-hollow-home")["record"]


def test_a_world_id_kept_in_another_unicode_form_is_still_met_in_the_text_the_gateway_would_scan():
    # The text is put in NFKC form before anything looks at it, so an id kept in a wider form must be read in that form
    # too. The form is built from code points (full-width letters), so that no tool can re-normalize this file.
    wide = "".join(chr(ord(c) + 0xFEE0) if "a" <= c <= "z" else c for c in "maple-hollow-home")
    assert wide != "maple-hollow-home" and len(wide) == len("maple-hollow-home")
    entry = ops_rb(content="After the deploy inside Maple Hollow Home the file on disk was stale. Read it back before reporting.")
    with pytest.raises(lane.Refused) as exc:
        gen(entry, env_id=wide)
    assert exc.value.reason == "residual:WORLD_ID"
    assert gen(entry, env_id="world-1")["record"]                      # the control: the same lesson is fine from another world


def test_a_name_has_the_boundaries_of_a_single_word_private_term_a_whole_token_in_a_text_and_a_part_in_a_tag():
    # Side by side, so that the one cannot move without the other: a declared one-word term and the world's own id.
    zebra = ops_rb(content="After the deploy the Zebras file on disk was stale. Read it back before reporting that it landed.")
    assert gen(zebra, cfg=cfg_for(private_terms=["Zebra"]))["record"]                      # a plural is not the term in a text
    homes = ops_rb(content="After the deploy the Maple Hollow Homes file on disk was stale. Read it back before reporting.")
    assert gen(homes, env_id="maple-hollow-home")["record"]                                 # nor is it the id
    entry = ops_rb(tags=["verification", "zebras", "maple-hollow-homes"])
    tags = gen(entry, cfg=cfg_for(private_terms=["Zebra"]), env_id="maple-hollow-home")["record"]["pattern"]["tags"]
    assert "verification" in tags and "zebras" not in tags and "maple-hollow-homes" not in tags    # but both go from a tag


@pytest.mark.parametrize("spelling", ["Willow Hollow", "willow-hollow", "WILLOW_HOLLOW", "willowhollow", "Willow\nHollow"])
def test_a_declared_name_of_two_words_is_met_in_any_spelling_in_a_text(spelling):
    cfg = cfg_for(private_terms=["Willow Hollow"])
    entry = ops_rb(content=f"After the deploy at {spelling} the file on disk was stale. Read it back before reporting "
                           "that the write landed.")
    with pytest.raises(lane.Refused) as exc:
        gen(entry, cfg=cfg)
    assert exc.value.reason == "residual:PRIVATE_TERM"
    assert gen(entry)["record"]                                        # the control: with nothing declared the same text passes


def test_a_declared_name_of_two_words_drops_its_tag_in_any_spelling():
    entry = ops_rb(tags=["verification", "good-tag", "willow-hollow", "willowhollow", "willow-hollow-notes"])
    tags = gen(entry, cfg=cfg_for(private_terms=["Willow Hollow"]))["record"]["pattern"]["tags"]
    assert {"verification", "good-tag"} <= set(tags) and not [t for t in tags if "willow" in t]
    assert {"willow-hollow", "willowhollow", "willow-hollow-notes"} <= set(gen(entry)["record"]["pattern"]["tags"])    # the control


def test_a_declared_term_that_is_one_word_with_or_without_marks_is_still_matched_as_typed():
    for term, text in (("Zebra", "The Zebra plan"), ("C++", "Fixed it in C++ today")):
        entry = ops_rb(content=f"After the deploy {text} the file on disk was stale. Read it back before reporting.")
        with pytest.raises(lane.Refused) as exc:
            gen(entry, cfg=cfg_for(private_terms=[term]))
        assert exc.value.reason == "residual:PRIVATE_TERM"
        assert gen(entry)["record"]


# ------------------------------------ a declared name with marks in it: an apostrophe, a symbol, an emoji --
# A name is its words, and the marks between and around them are not part of it: "Rosie's Bakery" is met as "Rosies Bakery",
# as "Rosie" + a curly apostrophe + "s Bakery", and as "rosie's-bakery", and "Willow Hollow" with an emoji after it is met as the
# plain "Willow Hollow". A term of one word keeps its marks as typed: they are not a second word. The forms are built from code
# points so that no tool can re-normalize this file from under the tests.

STRAIGHT, CURLY, TREE = "'", chr(0x2019), chr(0x1F333)


@pytest.mark.parametrize("term, spelling", [
    (f"Rosie{STRAIGHT}s Bakery", f"Rosie{CURLY}s Bakery"),               # the other apostrophe
    (f"Rosie{STRAIGHT}s Bakery", "Rosies Bakery"),                       # no apostrophe
    (f"Rosie{STRAIGHT}s Bakery", f"Rosie{STRAIGHT}s-Bakery"),            # a hyphen for the space
    (f"Rosie{STRAIGHT}s Bakery", "ROSIES_BAKERY"),                       # case, and an underscore
    (f"Rosie{CURLY}s Bakery", f"Rosie{STRAIGHT}s Bakery"),               # the term typed with the curly one
    (f"Willow Hollow {TREE}", "Willow Hollow"),                          # the emoji left off
    (f"Willow Hollow {TREE}", "willow-hollow"),
    (f"{TREE} Willow Hollow", "Willow Hollow"),                          # an emoji in front
    ('Acme: "Project X"', "Acme Project X"),                             # quotes and a colon
])
def test_a_declared_name_with_marks_is_met_in_any_spelling_in_a_text(term, spelling):
    cfg = lane.parse_config({"private_terms": [term]})
    entry = ops_rb(content=f"After the deploy at {spelling} the file on disk was stale. Read it back before reporting "
                           "that the write landed.")
    with pytest.raises(lane.Refused) as exc:
        gen(entry, cfg=cfg)
    assert exc.value.reason == "residual:PRIVATE_TERM"
    assert gen(entry)["record"]                                        # the control: with nothing declared the same text passes


def test_a_declared_name_with_marks_drops_its_tag_in_any_spelling():
    entry = ops_rb(tags=["verification", "good-tag", "rosies-bakery", "rosiesbakery", "rosies-bakery-notes"])
    tags = gen(entry, cfg=lane.parse_config({"private_terms": [f"Rosie{STRAIGHT}s Bakery"]}))["record"]["pattern"]["tags"]
    assert {"verification", "good-tag"} <= set(tags) and not [t for t in tags if "rosie" in t]
    assert {"rosies-bakery", "rosiesbakery", "rosies-bakery-notes"} <= set(gen(entry)["record"]["pattern"]["tags"])    # the control


@pytest.mark.parametrize("term, text", [
    (f"Rosie{STRAIGHT}s Bakery", "the Rosie listing and the bakery listing"),     # words of the name, not the name
    (f"Rosie{STRAIGHT}s Bakery", "the Rosies Bakeries listing"),                   # a plural of the whole name
    (f"Willow Hollow {TREE}", "the Willow Hollows listing"),
    (f"Rosie{STRAIGHT}s Bakery", "the Mrosies Bakery listing"),                    # the name at the end of a longer word
    ("C++", "a plain C library"),                                                  # one word and marks: the marks are no second word
])
def test_a_declared_name_with_marks_is_met_as_a_whole_and_a_word_with_marks_is_not_widened(term, text):
    entry = ops_rb(content=f"After the deploy, {text} on disk was stale. Read it back before reporting that the write landed.")
    assert gen(entry, cfg=lane.parse_config({"private_terms": [term]}))["record"]


def test_the_rules_version_is_one_of_the_inputs_of_the_rules_hash(monkeypatch):
    base = lane.rules_hash(cfg_for())
    monkeypatch.setattr(lane, "RULES_VERSION", lane.RULES_VERSION + 1)
    assert lane.rules_hash(cfg_for()) != base


# ------------------------------------------------ the contributor token: one world, one source, never a finding --
# The gateway reads contributor ids as text, and its secret scan takes a run of 20 or more characters of `A-Za-z0-9_-/+=`
# whose Shannon entropy is 4.0 bits or more. The token is `mind-` and letters, so one of 20 or more characters is a finding
# for some worlds (2026-11-14, over the whole screen: sixteen letters for 13.99% of 20000 ids, fifteen for 9.12%, fourteen
# or fewer for none), and every lesson from such a world is refused as SECRET whatever it says. Fourteen letters make 19
# characters, under the floor, so no token can be one. The token is how the gateway counts a world as one source, so it
# changed before any world sent: changing it after would count that world twice.

TOKEN_SWEEP = 3000


def token_of(env_id, letters):
    """The lane's own token for `env_id` with another letter count: the formula and the hash are the lane's, only n varies."""
    return "mind-" + lane._letters(hashlib.sha256(("commons-lane-world:" + env_id).encode("utf-8")).digest(), letters)


def clean_pattern_with(token):
    return {"context": "general", "approach": ["Read the file back before reporting the write."], "outcome": "success",
            "lesson": "Read a file back after writing it.", "tags": ["verification"], "signature": "",
            "sourceTraceIds": [], "contributorIds": [token]}


def refused_in_a_sweep(make_token):
    """How many of TOKEN_SWEEP environment ids make a token that the whole screen refuses, in a record otherwise clean."""
    return sum(0 if screen.leakage_test(clean_pattern_with(make_token(f"sweep-world-{i}")))[0] else 1
               for i in range(TOKEN_SWEEP))


def test_the_world_token_is_mind_and_fourteen_letters_and_names_one_world():
    ids = WORLD_IDS + ["world-1", "world-2"]
    tokens = [lane.world_token(i) for i in ids]
    assert all(re.fullmatch(r"mind-[a-z]{14}", t) for t in tokens)
    assert len(set(tokens)) == len(ids)                                  # one world, one token, and no two worlds share one
    assert lane.world_token("world-1") == lane.world_token("world-1")    # stable: the gateway counts sources by it
    assert [token_of(i, 14) for i in ids] == tokens                      # the control's formula is the lane's own


def test_no_world_token_is_a_finding_of_the_gateways_screen():
    assert refused_in_a_sweep(lane.world_token) == 0
    # The controls: the same sweep refuses the shapes that were findings, so that a clean sweep says something, and the
    # screen refuses nothing it should not.
    assert refused_in_a_sweep(lambda i: token_of(i, 16)) > TOKEN_SWEEP // 20
    assert refused_in_a_sweep(lambda i: token_of(i, 15)) > TOKEN_SWEEP // 40
    assert screen.leakage_test(clean_pattern_with("mind-abc"))[0]


def test_the_rules_version_is_past_the_one_whose_token_could_be_a_finding():
    # Lessons refused under an older rule set are screened again once the version has gone up.
    assert lane.RULES_VERSION >= 3


def test_the_rules_version_is_past_the_one_that_let_a_developer_tool_record_carry_raw_tags():
    # A developer-tool row screened before holds a content hash made with tags the generalizer no longer makes. The send stage
    # refuses such a row as stale, and only a new version has the queue stage screen it again.
    assert lane.RULES_VERSION >= 4


def test_the_rules_version_is_past_the_one_that_left_hashes_and_setting_names_in_a_lesson():
    # A row screened under version 4 holds a content hash made with text that still carried them. The send stage refuses such a
    # row as stale, and only a new version has the queue stage screen it again.
    assert lane.RULES_VERSION >= 5


def test_the_rules_version_is_past_the_one_that_let_a_template_address_through():
    # A row screened under version 5 holds a content hash made with text that still carried the address (or was refused only because
    # its domain held a listed name). The send stage refuses such a row as stale, and only a new version has the queue stage screen it again.
    assert lane.RULES_VERSION >= 6


def test_the_rules_version_is_past_the_one_that_met_a_name_with_marks_only_as_typed():
    # A row screened under version 6 may hold a lesson that spells a declared name with marks another way (the other apostrophe,
    # no apostrophe, no emoji). The send stage refuses such a row as stale, and only a new version has the queue stage screen it
    # again.
    assert lane.RULES_VERSION >= 7


def test_every_topic_word_fits_the_tag_shape_so_a_record_that_carries_one_is_not_refused_for_it():
    # `ci` is two letters, and a shape that wanted three refused every record the word reached, at the wire check, so a lesson
    # about a pipeline or a workflow was skipped for good.
    assert all(lane._TAG_OK.fullmatch(bucket) for bucket in TOPIC_WORDS)
    shapes = ["c", "ci", "c-i", "a" * 28, "a" * 29, "-ci", "ci-", "Ci", "c1", "c_i"]
    assert [t for t in shapes if lane._TAG_OK.fullmatch(t)] == ["ci", "c-i", "a" * 28]


# ------------------------------------- config typed in another Unicode form than the text it meets --
# The text is NFKC-normalized before any detector looks, so a term, name or pattern kept in another form
# never matched anything. The word is invented, and every form is built from code points so that no tool
# can re-normalize this file from under the test.

COMPOSED = "Caf" + chr(0xE9) + "zone"
TYPED_AS = {
    "decomposed": "Cafe" + chr(0x301) + "zone",
    "full-width": "".join(chr(c) for c in (0xFF23, 0xFF41, 0xFF46, 0xE9, 0xFF5A, 0xFF4F, 0xFF4E, 0xFF45)),
}


def sample(word):
    return ops_rb(content=f"The {word} staging box failed again after the deploy; read the result back to confirm it landed.")


@pytest.mark.parametrize("form", sorted(TYPED_AS))
def test_a_private_term_typed_in_another_unicode_form_still_refuses_the_entry(form):
    cfg = lane.parse_config({"private_terms": [TYPED_AS[form]]})
    with pytest.raises(lane.Refused) as exc:
        gen(sample(COMPOSED), cfg=cfg)
    assert exc.value.reason == "residual:PRIVATE_TERM"
    assert gen(sample("plain"), cfg=cfg)["record"]                                       # an entry without the term still passes
    with pytest.raises(lane.Refused):
        gen(sample(COMPOSED), cfg=lane.parse_config({"private_terms": [COMPOSED]}))      # the form the text is in refused all along


@pytest.mark.parametrize("form", sorted(TYPED_AS))
def test_an_agent_name_typed_in_another_unicode_form_is_still_replaced(form):      # a redact pattern is refused instead: see below
    out = gen(sample(COMPOSED), cfg=lane.parse_config({"agent_names": [TYPED_AS[form]]}))
    blob = unicodedata.normalize("NFKC", json.dumps(out["record"], ensure_ascii=False)).lower()
    assert COMPOSED.lower() not in blob
    assert "The agent staging" in " ".join(out["record"]["pattern"]["approach"])


@pytest.mark.parametrize("name, text", [
    ("zo" + chr(0xEB), "ZO" + chr(0xCB) + " ran"),                 # a non-ASCII letter written in the other case
    ("Zo" + chr(0xEB), "zo" + chr(0xEB) + " ran"),
    (chr(0x130) + "lker", chr(0x130) + "lker ran"),                # I with a dot above, whose lower() is TWO characters
    ("Zeta", "the zeta agent"),
])
def test_an_agent_name_is_found_in_its_text_without_regard_to_case(name, text):
    rx = lane._agent_regex(lane.parse_config({"agent_names": [name]})["agent_names"])
    assert rx.search(text)


def test_an_agent_name_is_found_beside_a_non_ascii_letter_and_not_inside_an_ascii_word():
    rx = lane._agent_regex(["acme"])
    assert rx.search(chr(0xE9) + "acme ran") and rx.search("acme" + chr(0xE9) + " ran")
    assert not rx.search("macme ran") and not rx.search("acmes ran")


def test_an_agent_name_with_a_non_ascii_letter_is_replaced_in_a_lesson():
    cfg = lane.parse_config({"agent_names": [chr(0x130) + "lker"]})
    out = gen(sample(chr(0x130) + "lker"), cfg=cfg)
    assert "The agent staging" in " ".join(out["record"]["pattern"]["approach"])


DOTLESS_I, DOTTED_I = chr(0x131), chr(0x130)


@pytest.mark.parametrize("text", ["alpha" + DOTLESS_I + " ran", DOTTED_I + "alpha ran", "alpha" + DOTTED_I,
                                  "the alpha" + DOTLESS_I + "n box failed"])
def test_an_agent_name_beside_a_dotless_or_dotted_i_is_still_found_and_replaced(text):
    """Under IGNORECASE the class [A-Za-z] also takes these two letters (and two more that NFKC rewrites first), so edges
    built from it read `alpha` + dotless i as a longer word and the name stayed in the lesson."""
    rx = lane._agent_regex(lane.parse_config({"agent_names": ["alpha"]})["agent_names"])
    assert rx.search(text)
    out, fired = lane.clean_text(text, rx)
    assert "alpha" not in out.lower() and fired == ["agent"]
    assert not rx.search("alphas ran") and not rx.search("calpha ran") and not rx.search("alpha_x ran")     # the edges still hold


@pytest.mark.parametrize("name, text, longer", [
    ("Gro" + chr(0xDF) + "mann", "GROSSMANN ran", "GROSSMANNS ran"),
    ("Strau" + chr(0xDF), "the STRAUSS box", "the STRAUSSE box"),
    ("Strau" + chr(0xDF), "Strau" + chr(0xDF) + " ran", "Strau" + chr(0xDF) + "e ran"),
])
def test_a_name_with_a_sharp_s_is_found_written_in_capitals(name, text, longer):
    """Python's case-insensitive matching is one letter to one letter, and SS is not the capital of the sharp s; the name's
    full case fold is listed beside it."""
    rx = lane._agent_regex(lane.parse_config({"agent_names": [name]})["agent_names"])
    assert rx.search(text) and not rx.search(longer)                               # the control: the edge still holds


def test_a_tag_naming_a_private_term_typed_full_width_is_dropped():
    term = "".join(chr(c) for c in (0xFF23, 0xFF41, 0xFF46, 0xFF45, 0xFF5A, 0xFF4F, 0xFF4E, 0xFF45))     # full-width "Cafezone"
    cfg = lane.parse_config({"private_terms": [term]})
    tags = gen(ops_rb(tags=["verification", "cafezone-plan", "good-tag"]), cfg=cfg)["record"]["pattern"]["tags"]
    assert "cafezone-plan" not in tags and "good-tag" in tags


# ----------------------------------------------------------------------------- redact patterns --
# Each pattern is compiled and applied on its own and the spans they match are merged, so what is replaced
# depends on neither the order the patterns are listed in nor how long their text is.

def redacted(patterns, text):
    return lane._redactions(patterns).subn("<X>", text)[0]


@pytest.mark.parametrize("patterns", [["build", "buildhost"], ["buildhost", "build"]])
def test_a_shorter_redact_pattern_listed_beside_a_longer_one_leaves_no_tail(patterns):
    assert redacted(patterns, "the buildhost failed") == "the <X> failed"
    out = gen(sample("buildhost"), cfg=lane.parse_config({"redact": patterns}))
    approach = " ".join(out["record"]["pattern"]["approach"]).lower()
    assert "host" not in approach and "private name" in approach


@pytest.mark.parametrize("patterns", [["acme-prod-eu", "acme(?:-prod)?"], ["acme(?:-prod)?", "acme-prod-eu"]])
def test_a_pattern_with_optional_parts_does_not_beat_a_longer_literal(patterns):
    """Sorted by the length of the pattern TEXT, `acme(?:-prod)?` (14 characters) ran ahead of `acme-prod-eu` (12),
    matched `acme-prod`, and left `-eu` in the text."""
    assert redacted(patterns, "the acme-prod-eu box failed") == "the <X> box failed"


def test_overlapping_matches_of_one_pattern_are_all_replaced():
    assert redacted(["aba"], "xababax") == "x<X>x"                 # a scan that resumed after each match would leave `ba`


@pytest.mark.parametrize("patterns", [["ab", "cd"], ["cd", "ab"]])
def test_redact_matches_that_touch_become_one_replacement(patterns):
    assert redacted(patterns, "abcd ab") == "<X> <X>"


def test_a_shorter_match_inside_a_longer_one_does_not_cut_the_replacement_short():
    assert redacted(["abcde", "bc"], "xabcdey") == "x<X>y"


def test_a_pattern_that_matches_zero_width_at_the_end_of_the_text_does_not_loop():
    result = []
    worker = threading.Thread(target=lambda: result.append(redacted([r"\b"], "ab cd")), daemon=True)
    worker.start()
    worker.join(10)
    assert result == ["ab cd"]                                      # a zero-width match names no text; an unbounded scan never returns


def test_a_lookahead_pattern_replaces_only_what_it_matches():
    assert redacted(["foo(?=bar)"], "foobar foobaz") == "<X>bar foobaz"


def test_a_redact_pattern_matches_without_regard_to_case():
    assert redacted(["buildhost"], "the BuildHost and BUILDHOST and buildhost") == "the <X> and <X> and <X>"
    out = gen(sample("BuildHost"), cfg=lane.parse_config({"redact": ["buildhost"]}))
    assert "private name" in " ".join(out["record"]["pattern"]["approach"])


def test_a_tag_that_a_redact_pattern_names_is_dropped():
    """`box-cc-12` in the tag test above is dropped for its digits before the redaction clause is reached; this tag is
    plain letters and hyphens, so only the redact pattern can stop it."""
    cfg = lane.parse_config({"redact": ["buildhost"]})
    tags = gen(ops_rb(tags=["verification", "buildhost-plan", "good-tag"]), cfg=cfg)["record"]["pattern"]["tags"]
    assert "buildhost-plan" not in tags and "good-tag" in tags
    assert "buildhost-plan" in gen(ops_rb(tags=["verification", "buildhost-plan"]))["record"]["pattern"]["tags"]   # the control


@pytest.mark.parametrize("pattern, text, expected", [
    (r"(a)\1", "a aa", "a <X>"),                                    # a group and a back-reference mean what they say
    (r"(?i)buildhost", "the BuildHost", "the <X>"),                 # so does a leading inline flag
    (r"(?:ab)+c", "xababc", "x<X>"),
    (r"host-[a-z]+\.internal", "see host-db.internal now", "see <X> now"),
])
def test_each_redact_pattern_is_compiled_on_its_own(pattern, text, expected):
    cfg = lane.parse_config({"redact": [pattern, r"cc-\d+"]})
    assert redacted(cfg["redact"], text) == expected


@pytest.mark.parametrize("pattern", ["x*", "a?", "(?:)", "|foo"])
def test_a_redact_pattern_that_matches_the_empty_string_is_refused_when_the_config_is_read(pattern):
    with pytest.raises(lane.ConfigError) as exc:
        lane.parse_config({"redact": [pattern]})
    assert "empty string" in str(exc.value)


def test_redact_patterns_that_need_at_least_one_character_are_accepted():              # the control for the refusal above
    assert lane.parse_config({"redact": ["x+", "a", "foo(?=bar)", r"\bfoo\b"]})["redact"] == ["x+", "a", "foo(?=bar)", r"\bfoo\b"]


def test_a_redact_pattern_that_is_not_a_regex_is_refused_when_the_config_is_read():
    with pytest.raises(lane.ConfigError) as exc:
        lane.parse_config({"redact": ["(unclosed"]})
    assert "not a regex" in str(exc.value)


def fullwidth(text):
    """`text` with each printable ASCII character in its full-width form (U+FF01 to U+FF5E) and a space as U+3000. The tests
    build their patterns with it, since a tool that normalizes this file would turn a typed one into its ASCII form."""
    return "".join(chr(0x3000) if c == " " else chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


# Each is a pattern NFKC would rewrite, and a rewritten pattern is a different pattern: the comment says what it would become.
NFKC_REWRITTEN = {
    "group": fullwidth("(x)"),                                      # (x)
    "alternation": fullwidth("a|b"),                                # a|b
    "star": fullwidth("foo*"),                                      # foo*
    "hyphen": fullwidth("foo-") + "bar",                            # foo-bar
    "quantifier digit": "a{" + fullwidth("2") + "}",                # a{2}
    "escape letter": "acme\\" + fullwidth("b") + "ox",              # acme\box: a word boundary where a literal letter was typed
    "escape hex": "host\\" + fullwidth("x") + "41",                 # host\x41: the letter A
    "escape class": "\\" + fullwidth("S"),                          # \S
    "inline flag": "(?" + fullwidth("x") + ")acme prod",            # (?x): whitespace ignored from here on
    "no-break space": "(?x)acme" + chr(0xA0) + "prod",              # a space the verbose flag would then ignore
    "ideographic space": "(?x)acme" + chr(0x3000) + "prod",
    "ligature": chr(0xFB01) + "sh",                                 # fish
    "micro sign": chr(0xB5),                                        # the Greek letter, which is what the text holds
    "accent as two characters": "Cafe" + chr(0x301),                # Caf + e-acute: composed, as the text holds it
    "accent ends a class range": "[a-e" + chr(0x301) + "]",         # [a-e-acute]: a range that takes in every letter from a to there
    "accent after an escape letter": "\\s" + chr(0x327),            # \s-cedilla: the class \s turned into a literal letter
}


@pytest.mark.parametrize("kind", sorted(NFKC_REWRITTEN))
def test_a_redact_pattern_that_nfkc_would_rewrite_is_refused_when_the_config_is_read(kind):
    """The skeleton check this replaced (ASCII punctuation and digits compared before and after) let through a letter after
    a backslash, a flag letter and a space under `(?x)`; any pattern NFKC would change is refused instead."""
    with pytest.raises(lane.ConfigError) as exc:
        lane.parse_config({"redact": [NFKC_REWRITTEN[kind]]})
    assert "NFKC rewrites" in str(exc.value) and "it would read" in str(exc.value)


def test_redact_patterns_in_plain_characters_are_accepted_exactly_as_typed():
    plain = ["acme-prod", r"\(x\)", r"\bfoo\b", "(?x) acme prod", r"host-[a-z]+\.internal", "Caf" + chr(0xE9),
             "[a-" + chr(0xE9) + "]"]
    assert lane.parse_config({"redact": plain})["redact"] == plain                  # the control for the refusals above
    assert redacted([r"\(x\)"], "see (x) and xx") == "see <X> and xx"               # an ASCII escape matches literally
    assert redacted(["Caf" + chr(0xE9)], "the Caf" + chr(0xE9) + " box") == "the <X> box"   # an accent in the form the text holds


def test_a_redact_pattern_with_an_accent_typed_as_two_characters_is_refused_and_the_message_shows_the_composed_form():
    with pytest.raises(lane.ConfigError) as exc:
        lane.parse_config({"redact": ["Cafe" + chr(0x301)]})
    assert repr("Caf" + chr(0xE9)) in str(exc.value)                                # what to type instead


def test_the_record_carries_the_day_an_entry_was_created_and_no_time_of_day():
    def stamp(created, **kw):
        out = lane.generalize(cand_of("reasoning-bank", ops_rb(created=created)), "agent-operations", cfg_for(),
                              env_id="world-1", **kw)
        return out["record"]["emittedAt"]
    assert stamp("2026-11-12T14:03:27") == stamp("2026-11-12T14:03:27.123456") == stamp("2026-11-12") == "2026-11-12T00:00:00Z"
    assert stamp("2026-11-12T01:00:00") == stamp("2026-11-12T23:59:59")                 # the same day is the same record
    assert stamp("", now="2026-11-13T09:15:00.5") == "2026-11-13T00:00:00Z"             # no usable `created`: the day of the clock given
    assert stamp("not a date", now="2026-11-13T09:15:00.5") == "2026-11-13T00:00:00Z"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T00:00:00Z", stamp(""))                      # and with no clock given, today


# 2026-11-12 in Arabic-Indic digits, built from code points
ARABIC_INDIC_DAY = "-".join("".join(chr(0x660 + int(d)) for d in part) for part in ("2026", "11", "12"))


@pytest.mark.parametrize("text, ok", [
    ("2026-11-13", True), ("2024-02-29", True), ("2026-02-29", False), ("2026-13-45", False), ("2026-1-13", False),
    ("2026-11-13T00", False), ("2026-W46-5", False), (ARABIC_INDIC_DAY, False), (None, False), (20261113, False),
])
def test_valid_day_wants_a_real_calendar_day_in_ascii_digits(text, ok):
    assert lane.valid_day(text) is ok


@pytest.mark.parametrize("created, expected", [
    ("2026-11-12T14:03:27", "2026-11-12"),
    ("2026-11-13T23:59:59", "2026-11-13"),                  # today itself stands
    ("2026-11-14T00:00:00", "2026-11-13"),                  # tomorrow does not: the pages rank by this day
    ("2099-01-01", "2026-11-13"),
    ("2026-13-45T10:00:00", "2026-11-13"),                  # not a day
    ("2026-02-30", "2026-11-13"),
    ("2026-W46-5T10:00:00", "2026-11-13"),                  # a week date: ten characters, and not YYYY-MM-DD
    (ARABIC_INDIC_DAY + "T10:00:00", "2026-11-13"),         # \d takes these digits and [0-9] does not
    ("", "2026-11-13"), (None, "2026-11-13"), (20261112, "2026-11-13"),
])
def test_the_stamp_day_is_a_real_day_that_is_not_in_the_future(created, expected):
    assert lane.stamp_day(created, "2026-11-13") == expected


def test_a_created_that_is_no_real_day_gives_the_day_of_the_clock_in_the_record():
    for created in ("2026-13-45T10:00:00", ARABIC_INDIC_DAY, "2099-01-01T00:00:00"):
        out = lane.generalize(cand_of("reasoning-bank", ops_rb(created=created)), "agent-operations", cfg_for(),
                              env_id="world-1", now="2026-11-13T09:15:00.5")
        assert out["record"]["emittedAt"] == "2026-11-13T00:00:00Z"


def test_with_no_clock_given_the_day_is_todays_date_in_utc(monkeypatch):
    real = lane._dt.datetime

    class Clock:                                            # the local clock is two hours ahead and already on the next day
        @staticmethod
        def now(tz=None):
            return real(2026, 11, 13, 23, 30, 0, tzinfo=tz) if tz else real(2026, 11, 14, 1, 30, 0)

    monkeypatch.setattr(lane, "_dt", types.SimpleNamespace(datetime=Clock, timezone=lane._dt.timezone, date=lane._dt.date))
    out = lane.generalize(cand_of("reasoning-bank", ops_rb(created="")), "agent-operations", cfg_for(), env_id="world-1")
    assert out["record"]["emittedAt"] == "2026-11-13T00:00:00Z"


def test_a_ledger_row_whose_key_or_hash_is_not_text_does_not_break_the_readers_or_the_sweep(world):
    sweep(world, {}, BASE)
    with open(lane.ledger_path(world), "a", encoding="utf-8") as fh:
        for row in ({"op": "entry", "key": ["reasoning-bank", "rb-1"], "ts": T1, "status": "screened"},        # unhashable, used as a key
                    {"op": "entry", "key": "reasoning-bank:rb-2", "ts": T1, "status": "screened", "content_hash": ["a"]},
                    {"op": "entry", "key": "reasoning-bank:rb-3", "ts": T1, "status": "contributed", "content_hash": {"h": 1}}):
            fh.write(json.dumps(row) + "\n")
    assert set(lane.ledger_state(world)[0]) == {"reasoning-bank:rb-2", "reasoning-bank:rb-3"}      # the list names no entry
    res = sweep(world, {"reasoning-bank": [ops_rb("rb-9", created=NEW)]}, T2)                      # builds `taken` from the hashes
    assert any(r.get("key") == "reasoning-bank:rb-9" and r.get("status") == "screened" for r in res["rows"])


def test_a_ledger_row_whose_stamp_is_not_text_does_not_break_the_readers(world):
    sweep(world, {}, BASE)
    with open(lane.ledger_path(world), "a", encoding="utf-8") as fh:
        for row in ({"op": "entry", "key": "reasoning-bank:rb-1", "ts": 20261113, "status": "screened"},     # each sorted list gets
                    {"op": "entry", "key": "reasoning-bank:rb-2", "ts": T1, "status": "screened"},          # a pair that cannot be
                    {"op": "sweep", "ts": None}, {"op": "send", "ts": 7}, {"op": "send", "ts": T1}):        # compared as it stands
            fh.write(json.dumps(row) + "\n")
    latest, _, baseline = lane.ledger_state(world)                     # sorted on the raw `ts` and raised TypeError
    assert {"reasoning-bank:rb-1", "reasoning-bank:rb-2"} <= set(latest) and baseline == BASE
    assert lane.status(world, cfg_for())["queued"] == 2


def test_a_ledger_row_whose_status_or_reason_is_not_text_does_not_break_status(world):
    sweep(world, {}, BASE)
    with open(lane.ledger_path(world), "a", encoding="utf-8") as fh:
        for row in ({"op": "entry", "key": "reasoning-bank:rb-1", "ts": T1, "status": ["screened"]},           # a Counter hashes what it counts
                    {"op": "entry", "key": "reasoning-bank:rb-2", "ts": T1, "status": "refused", "reason": ["x"]},
                    {"op": "entry", "key": "reasoning-bank:rb-3", "ts": T1, "status": "refused", "reason": "secret_in_source"}):
            fh.write(json.dumps(row) + "\n")
    st = lane.status(world, cfg_for())                                  # raised TypeError: unhashable type
    assert st["queued"] == 3 and st["refused"] == 2
    assert st["refused_by_reason"] == {"unreadable": 1, "secret_in_source": 1}


# ---------------------------------------------------------------------- refusals --

def test_a_credential_in_the_source_refuses_the_entry_outright():
    secret = ops_rb(content=f"Rotate the key {FAKE_KEY} after the incident, then verify the new one.")
    with pytest.raises(lane.Refused) as exc:
        gen(secret)
    assert exc.value.reason == "secret_in_source"
    assert gen(ops_rb(content="Rotate the key after the incident, then verify the new one."))   # control


def test_a_secret_only_the_gateways_scan_knows_is_refused_before_the_wire():
    # a credential-bearing URL of a scheme the lane's own cleaning does not rewrite
    cred_url = "postgres://svc:hunter2pw@db"
    with pytest.raises(lane.Refused) as exc:
        gen(ops_rb(content=f"The deploy failed until the connection string {cred_url} was replaced by the vault reference and re-run."))
    assert exc.value.reason == "residual:SECRET"
    assert gen(ops_rb(content="The deploy failed until the connection string was replaced by the vault reference and re-run."))   # control


def test_a_private_term_refuses_the_entry_and_a_clean_entry_passes():
    cfg = cfg_for(private_terms=["Project Zebra"])
    with pytest.raises(lane.Refused) as exc:
        gen(ops_rb(content="The Project Zebra launch showed that reading back is the only proof of a write."), cfg=cfg)
    assert exc.value.reason == "residual:PRIVATE_TERM"
    assert gen(ops_rb(), cfg=cfg)


def test_a_person_in_context_refuses_the_entry():
    with pytest.raises(lane.Refused) as exc:
        gen(ops_rb(content="When it stalls, contact Jane Smith and ask for the longer window to be applied."))
    assert exc.value.reason == "residual:PERSON_NAME"


def test_a_base64_looking_run_is_refused_rather_than_split_into_pieces():
    for token in ("aB3dE7fG9hJ2kL4mN6pQ/rS8tU0vW1xY3zA5bC7", "aB3dE7fG9hJ2kL4mN6pQ+rS8tU0vW1xY3zA5bC7"):
        with pytest.raises(lane.Refused) as exc:
            gen(ops_rb(content=f"The header carried {token} on every call, which the proxy then logged in full."))
        assert exc.value.reason == "residual:HIGH_ENTROPY_TOKEN"
    # positive control: a run of plain identifiers joined by slashes is a compound, not a secret
    out = gen(ops_rb(content="Typed getters getString/getJsonArray throw on a missing key and read cleanly otherwise."))
    assert "getString / getJsonArray" in out["record"]["pattern"]["approach"][0]


def test_refusals_have_a_reason_for_every_precondition():
    cand = cand_of("reasoning-bank", ops_rb())
    with pytest.raises(lane.Refused) as exc:
        lane.generalize(cand, "domain", cfg_for(), env_id="w")
    assert exc.value.reason == "not_shareable"
    with pytest.raises(lane.Refused) as exc:
        lane.generalize(cand, "agent-operations", cfg_for(), env_id="")
    assert exc.value.reason == "no_world_identity"
    with pytest.raises(lane.Refused) as exc:
        gen(ops_rb(title="x"))
    assert exc.value.reason == "empty_after_cleaning"


def test_an_entry_over_the_length_cap_is_refused_before_any_cleaning_and_one_at_the_cap_is_not(monkeypatch):
    cand = cand_of("reasoning-bank", ops_rb(content="Read the result back to confirm it landed. " * 30))
    size = len("\n".join([cand["lesson"], cand["body"], *cand["conditions"]])) + len(cand["category"])
    monkeypatch.setattr(lane, "MAX_SOURCE_CHARS", size)
    assert lane.generalize(cand, "agent-operations", cfg_for(), env_id="w")["record"]       # at the cap: cleaned as usual
    monkeypatch.setattr(lane, "MAX_SOURCE_CHARS", size - 1)
    with pytest.raises(lane.Refused) as exc:
        lane.generalize(cand, "agent-operations", cfg_for(), env_id="w")
    assert exc.value.reason == "source_too_long" and exc.value.detail == size


@pytest.mark.parametrize("field", ["content", "category"])        # the category is cleaned too, when an entry has no conditions
def test_a_redact_pattern_never_runs_over_a_run_longer_than_the_cap(field):
    """One pattern over one unbroken run takes time in proportion to the square of the run, about a second and a half at the
    cap. The refusal comes before any pattern looks."""
    entry = ops_rb(when_to_use={"conditions": []}, **{field: "a" * (lane.MAX_SOURCE_CHARS + 1)})
    started = time.monotonic()
    with pytest.raises(lane.Refused) as exc:
        gen(entry, cfg=lane.parse_config({"redact": ["[a-z]+"]}))
    assert exc.value.reason == "source_too_long" and time.monotonic() - started < 1.0


def test_a_credential_in_an_entry_over_the_cap_is_still_reported_as_a_credential():
    entry = ops_rb(content=f"Rotate the key {FAKE_KEY} after the incident. " + "More detail follows. " * 1100)
    assert len(entry["content"]) > lane.MAX_SOURCE_CHARS
    with pytest.raises(lane.Refused) as exc:
        gen(entry)
    assert exc.value.reason == "secret_in_source"


# ------------------------------------------------------------------------- config --

def write_config(world, text):
    (Path(world) / lane.CONFIG_NAME).write_text(text, encoding="utf-8")


def test_config_absent_is_defaults_with_present_false_and_empty_is_present_true(world):
    assert lane.load_config(world)["present"] is False
    write_config(world, "")
    cfg = lane.load_config(world)
    assert cfg["present"] is True and cfg["never_leave"] == {"categories": [], "tags": []}


def test_config_reads_every_key_and_lowercases_the_never_leave_lists(world):
    write_config(world, "never_leave:\n  categories: [Billing]\n  tags: [Hush]\nprivate_terms: [Zebra]\n"
                        "redact: ['cc-\\d+']\nagent_names: [Alpha]\nsince: 2026-11-01\ndaily_cap: 5\n")
    cfg = lane.load_config(world)
    assert cfg["never_leave"] == {"categories": ["billing"], "tags": ["hush"]}
    assert cfg["private_terms"] == ["Zebra"] and cfg["redact"] == ["cc-\\d+"] and cfg["agent_names"] == ["Alpha"]   # as written: matching ignores case
    assert cfg["since"] == "2026-11-01T00:00:00" and cfg["daily_cap"] == 5


@pytest.mark.parametrize("text", [
    "never-leave: {categories: [x]}\n",                 # a misspelt key must not become no deny-list
    "never_leave: {categories: [x], extra: [y]}\n",
    "never_leave: {categories: x}\n",
    "private_terms: [1, 2]\n",
    "redact: ['(unclosed']\n",
    "daily_cap: -1\n",
    "daily_cap: true\n",
    "since: yesterday\n",
    "- a\n- list\n",
    "key: [unterminated\n",
])
def test_a_bad_config_is_an_error_never_a_silent_default(world, text):
    write_config(world, text)
    with pytest.raises(lane.ConfigError):
        lane.load_config(world)


def test_no_world_directory_is_a_config_error():
    with pytest.raises(lane.ConfigError):
        lane.load_config(None)


def test_effective_config_adds_agent_names_from_the_checkout_and_nothing_box_local(world, monkeypatch):
    monkeypatch.setattr(lane, "_agent_names_from_disk", lambda: ["alpha", "bravo"])
    cfg = lane.effective_config(world, extra_agent_names=["xy", "Charlie"])
    assert cfg["agent_names"] == ["alpha", "bravo", "charlie"]          # `xy` is under three letters
    assert cfg["redact"] == []                                           # no host name joins the config


def test_the_rules_hash_follows_every_input_that_decides_a_verdict():
    base = lane.rules_hash(cfg_for())
    assert lane.rules_hash(cfg_for()) == base
    assert lane.rules_hash(cfg_for(private_terms=["x"])) != base
    assert lane.rules_hash(cfg_for(never_leave={"categories": ["x"], "tags": []})) != base
    assert lane.rules_hash(cfg_for(agent_names=["alpha"])) != base
    assert lane.rules_hash(cfg_for(redact=["x"])) != base
    assert lane.rules_hash(cfg_for(since="2026-01-01T00:00:00")) == base   # admission is not a verdict
    assert lane.rules_hash(cfg_for(redact=["a", "b"])) == lane.rules_hash(cfg_for(redact=["b", "a"]))


# ---------------------------------------------------------------------- admission --

@pytest.mark.parametrize("created,cutoff,expected", [
    ("2026-11-12T14:00:00", "2026-11-12T13:00:00.000001", True),
    ("2026-11-12T13:00:00", "2026-11-12T13:00:00.000001", True),     # the cutoff second itself is admitted
    ("2026-11-12T12:59:59", "2026-11-12T13:00:00.000001", False),
    ("2026-11-12", "2026-11-12T00:00:00", True),                     # a bare date is the start of its day
    ("2026-11-12", "2026-11-12T10:00:00", False),                    # and so is not later than a cutoff inside it
    ("2026-11-13", "2026-11-12T10:00:00", True),
    ("", "2026-11-12T10:00:00", False),                              # no date: never admitted
    ("sometime", "2026-11-12T10:00:00", False),
    (None, "2026-11-12T10:00:00", False),
])
def test_admitted(created, cutoff, expected):
    assert lane.admitted(created, cutoff) is expected


def test_the_first_sweep_sets_the_baseline_and_evaluates_nothing(world):
    res = sweep(world, {"reasoning-bank": [ops_rb(created=NEW)]}, BASE)
    assert res["summary"]["baseline_set"] is True and res["summary"]["evaluated"] == 0
    assert [r["op"] for r in lane.read_rows(world)] == ["baseline", "sweep"]
    assert entry_rows(world) == []
    _, _, baseline = lane.ledger_state(world)
    assert baseline == BASE


def test_after_the_baseline_only_what_was_learned_later_is_admitted(world):
    sweep(world, {}, BASE)
    entries = {"reasoning-bank": [ops_rb("rb-old", created=OLD), ops_rb("rb-new", created=NEW,
               content="A different body so that this one is not a duplicate of the old one at all.")]}
    res = sweep(world, entries, T1)
    assert res["summary"]["before_cutoff"] == 1 and res["summary"]["evaluated"] == 1
    assert [r["key"] for r in entry_rows(world)] == ["reasoning-bank:rb-new"]
    assert not res["summary"]["baseline_set"]


def test_config_since_replaces_the_baseline_and_needs_none(world):
    entries = {"reasoning-bank": [ops_rb("rb-old", created=OLD)]}
    res = sweep(world, entries, BASE, cfg=cfg_for(since="2026-11-01T00:00:00"))
    assert res["summary"]["evaluated"] == 1 and not res["summary"]["baseline_set"]
    assert [r["op"] for r in lane.read_rows(world)] == ["entry", "sweep"]     # no baseline row was written


def test_a_preview_cutoff_applies_to_one_call_and_writes_no_baseline_when_dry(world):
    entries = {"reasoning-bank": [ops_rb("rb-old", created=OLD)]}
    res = sweep(world, entries, BASE, dry_run=True, since="1970-01-01T00:00:00")
    assert res["summary"]["evaluated"] == 1
    assert not (world / lane.LEDGER_NAME).exists()


def test_the_cutoff_admits_and_never_withdraws_a_queued_entry(world):
    sweep(world, {}, BASE)
    sweep(world, {"reasoning-bank": [ops_rb("rb-1", created=NEW)]}, T1)
    later = cfg_for(since="2026-12-01T00:00:00")          # a cutoff moved past the entry afterwards
    res = sweep(world, {"reasoning-bank": [ops_rb("rb-1", created=NEW)]}, T2, cfg=later)
    assert res["summary"]["unchanged"] == 1 and res["summary"]["before_cutoff"] == 0
    assert lane.ledger_state(world)[0]["reasoning-bank:rb-1"]["status"] == "screened"


def test_the_earliest_baseline_wins_and_the_latest_entry_row_is_chosen_by_ts_not_position(world):
    path = world / lane.LEDGER_NAME
    rows = [{"op": "baseline", "ts": "2026-11-12T09:00:00.000001"},
            {"op": "entry", "key": "k", "ts": "2026-11-12T11:00:00.000001", "status": "refused"},
            {"op": "baseline", "ts": "2026-11-12T08:00:00.000001"},
            {"op": "entry", "key": "k", "ts": "2026-11-12T10:00:00.000001", "status": "screened"}]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    latest, _, baseline = lane.ledger_state(world)
    assert baseline == "2026-11-12T08:00:00.000001" and latest["k"]["status"] == "refused"


def test_a_torn_line_hides_nothing_else_in_the_ledger(world):
    path = world / lane.LEDGER_NAME
    path.write_text('{"op": "baseline", "ts": "2026-11-12T08:00:00.000001"}\n{"op": "ent\n[1, 2]\n', encoding="utf-8")
    assert lane.ledger_state(world)[2] == "2026-11-12T08:00:00.000001"


# --------------------------------------------------------------------- the ledger --

def admitted_world(world):
    """A world whose lane has started: baseline written at BASE."""
    sweep(world, {}, BASE)
    return world


def test_a_second_sweep_writes_no_entry_rows_and_the_ledger_stays_append_only(world):
    admitted_world(world)
    entries = {"reasoning-bank": [ops_rb()], "guardrail": [dev_guard()]}
    first = sweep(world, entries, T1)
    assert first["summary"]["screened"] == 2
    before = (world / lane.LEDGER_NAME).read_text(encoding="utf-8")
    second = sweep(world, entries, T2)
    after = (world / lane.LEDGER_NAME).read_text(encoding="utf-8")
    assert second["summary"]["unchanged"] == 2 and second["summary"]["screened"] == 0
    assert after.startswith(before) and len(entry_rows(world)) == 2          # only a sweep row was added
    for line in after.splitlines():                                           # guard-5469: one dict per line
        assert isinstance(json.loads(line), dict)


def test_a_changed_source_is_evaluated_again_and_the_latest_row_wins(world):
    admitted_world(world)
    sweep(world, {"reasoning-bank": [ops_rb()]}, T1)
    changed = ops_rb(content="The body was rewritten after the first sweep and says something else now.")
    res = sweep(world, {"reasoning-bank": [changed]}, T2)
    assert res["summary"]["screened"] == 1 and res["summary"]["unchanged"] == 0
    rows = [r for r in entry_rows(world) if r["key"] == "reasoning-bank:rb-7"]
    assert len(rows) == 2 and lane.ledger_state(world)[0]["reasoning-bank:rb-7"]["ts"] == T2


def test_changed_rules_re_evaluate_every_row(world):
    admitted_world(world)
    sweep(world, {"reasoning-bank": [ops_rb()]}, T1)
    res = sweep(world, {"reasoning-bank": [ops_rb()]}, T2, cfg=cfg_for(private_terms=["Zebra"]))
    assert res["summary"]["screened"] == 1 and res["summary"]["unchanged"] == 0
    assert lane.status(world, cfg_for(private_terms=["Zebra"]))["stale_rules"] == 0
    assert lane.status(world, cfg_for())["stale_rules"] == 1


def test_the_same_content_under_another_key_is_a_duplicate_and_is_not_queued_twice(world):
    admitted_world(world)
    res = sweep(world, {"reasoning-bank": [ops_rb("rb-1"), ops_rb("rb-2")]}, T1)
    assert res["summary"]["screened"] == 1 and res["summary"]["duplicate"] == 1
    latest = lane.ledger_state(world)[0]
    assert latest["reasoning-bank:rb-2"]["status"] == "duplicate"
    assert latest["reasoning-bank:rb-2"]["duplicate_of"] == "reasoning-bank:rb-1"


def test_a_domain_entry_gets_no_row_and_is_counted_by_reason(world):
    admitted_world(world)
    cfg = cfg_for(never_leave={"categories": ["verification"], "tags": []})
    res = sweep(world, {"reasoning-bank": [ops_rb()], "guardrail": [dev_guard()]}, T1, cfg=cfg)
    assert res["summary"]["not_shared"] == {"never_leave_category": 1}
    assert [r["key"] for r in entry_rows(world)] == ["guardrail:guard-9"]
    assert res["summary"]["screened"] == 1                                    # positive control: dev one queued


def test_an_entry_that_becomes_never_leave_after_queueing_is_withdrawn_with_a_refusal_row(world):
    admitted_world(world)
    sweep(world, {"reasoning-bank": [ops_rb()]}, T1)
    cfg = cfg_for(never_leave={"categories": ["verification"], "tags": []})
    res = sweep(world, {"reasoning-bank": [ops_rb()]}, T2, cfg=cfg)
    assert res["summary"]["refused"] == {"never_leave_category": 1}
    assert lane.ledger_state(world)[0]["reasoning-bank:rb-7"]["status"] == "refused"
    again = sweep(world, {"reasoning-bank": [ops_rb()]}, T3, cfg=cfg)
    assert again["summary"]["refused"] == {}                                  # and stays quiet afterwards


def test_a_contributed_entry_that_turns_unshareable_is_reported_not_unsent(world):
    admitted_world(world)
    sweep(world, {"reasoning-bank": [ops_rb()]}, T1)
    row = dict(lane.ledger_state(world)[0]["reasoning-bank:rb-7"], status="contributed", ts=T2)
    with open(world / lane.LEDGER_NAME, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    cfg = cfg_for(never_leave={"categories": ["verification"], "tags": []})
    res = sweep(world, {"reasoning-bank": [ops_rb()]}, T3, cfg=cfg)
    assert res["summary"]["contributed_now_unshareable"] == 1 and res["summary"]["refused"] == {}


def mark_contributed(world, key, ts):
    row = dict(lane.ledger_state(world)[0][key], status="contributed", ts=ts)
    with open(world / lane.LEDGER_NAME, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def test_a_rules_change_leaves_a_contributed_row_contributed_when_what_it_would_send_is_unchanged(world, monkeypatch):
    # A re-screen wrote `screened` over `contributed` (measured 2026-11-14 on a tmp world: status went from contributed 1 to 0),
    # so the counts said nothing had been contributed and the next send called the lesson a duplicate of itself. It was never
    # sent twice: the send stage reads every contributed row ever. A row that was not sent is still screened again (the control).
    admitted_world(world)
    unsent = ops_rb("rb-8", title="Check item number 8 by reading it back after the write",
                    content="After the write of item 8 the stored copy was stale. Read item 8 back and compare it.")
    sweep(world, {"reasoning-bank": [ops_rb(), unsent]}, T1)
    mark_contributed(world, "reasoning-bank:rb-7", T2)
    monkeypatch.setattr(lane, "RULES_VERSION", lane.RULES_VERSION + 1)
    res = sweep(world, {"reasoning-bank": [ops_rb(), unsent]}, T3)
    latest = lane.ledger_state(world)[0]
    assert latest["reasoning-bank:rb-7"]["status"] == "contributed" and latest["reasoning-bank:rb-7"]["ts"] == T2
    assert latest["reasoning-bank:rb-8"]["rules_hash"] == lane.rules_hash(cfg_for())       # the control: it was screened again
    assert res["summary"]["screened"] == 1 and res["summary"]["unchanged"] == 1
    st = lane.status(world, cfg_for())
    assert (st["contributed"], st["screened"], st["duplicate"], st["stale_rules"]) == (1, 1, 0, 0)
    again = sweep(world, {"reasoning-bank": [ops_rb(), unsent]}, "2026-11-12T18:00:00.000001")
    assert again["summary"]["screened"] == 0 and again["rows"] == []                       # and a second sweep is a no-op


def test_a_contributed_lesson_that_was_edited_is_still_queued_again(world):
    admitted_world(world)
    sweep(world, {"reasoning-bank": [ops_rb()]}, T1)
    mark_contributed(world, "reasoning-bank:rb-7", T2)
    edited = ops_rb(content="After the writer returned success the stored copy was stale. Compare it with the one you wrote.")
    res = sweep(world, {"reasoning-bank": [edited]}, T3)
    assert res["summary"]["screened"] == 1 and lane.ledger_state(world)[0]["reasoning-bank:rb-7"]["status"] == "screened"


def test_refused_entries_are_recorded_with_their_reason_and_detail_never_dropped(world):
    admitted_world(world)
    bad = ops_rb("rb-8", content=f"Rotate the key {FAKE_KEY} after the incident and then verify the new one.")
    res = sweep(world, {"reasoning-bank": [ops_rb(), bad]}, T1)
    assert res["summary"]["refused"] == {"secret_in_source": 1} and res["summary"]["screened"] == 1
    row = lane.ledger_state(world)[0]["reasoning-bank:rb-8"]
    assert row["status"] == "refused" and row["reason"] == "secret_in_source"
    assert "AKIA" not in json.dumps(lane.read_rows(world))                    # the credential is never written down


def test_a_dry_run_writes_nothing_and_still_returns_the_rows(world):
    admitted_world(world)
    before = (world / lane.LEDGER_NAME).read_text(encoding="utf-8")
    res = sweep(world, {"reasoning-bank": [ops_rb()]}, T1, dry_run=True)
    assert res["summary"]["dry_run"] is True and len(res["rows"]) == 1
    assert (world / lane.LEDGER_NAME).read_text(encoding="utf-8") == before


def test_the_sweep_does_not_modify_its_input(world):
    admitted_world(world)
    entries = {"reasoning-bank": [ops_rb()]}
    snapshot = json.dumps(entries, sort_keys=True)
    sweep(world, entries, T1)
    assert json.dumps(entries, sort_keys=True) == snapshot


def test_the_sweep_without_a_world_raises_instead_of_writing_elsewhere():
    with pytest.raises(OSError):
        lane.sweep(None, {}, cfg=cfg_for(since="2026-01-01"), env_id="w", now=BASE)


def test_status_reports_the_per_world_counts_the_dial_and_the_admission(world):
    admitted_world(world)
    bad = ops_rb("rb-8", content=f"Rotate the key {FAKE_KEY} after the incident and then verify the new one.")
    sweep(world, {"reasoning-bank": [ops_rb(), ops_rb("rb-2"), bad], "guardrail": [dev_guard()]}, T1)
    st = lane.status(world, cfg_for())
    assert (st["queued"], st["screened"], st["duplicate"], st["refused"]) == (4, 2, 1, 1)
    assert st["refused_by_reason"] == {"secret_in_source": 1} and st["contributed"] == 0
    assert st["dial_verdict"] == "allow" and st["dial"] == "selective"
    assert st["baseline"] == BASE and st["cutoff"] == BASE[:19] and st["cutoff_from"] == "baseline"
    assert st["screen_complete"] is True and st["last_sweep"] == T1
    assert lane.status(world, cfg_for(since="2026-01-01T00:00:00"))["cutoff_from"] == "config since"


def test_the_ledger_is_merge_class_a_and_its_name_is_pinned():
    import coordination_merge as cm
    assert lane.LEDGER_NAME == "commons-lane-ledger.jsonl"
    assert cm.merge_handler_for("world/" + lane.LEDGER_NAME) is cm._HANDLERS[lane.LEDGER_NAME]
    assert cm._HANDLERS[lane.LEDGER_NAME] is cm.merge_append_only_jsonl
    assert cm.merge_handler_for("world/" + lane.CONFIG_NAME) is None         # operator-edited: fence-only


# ------------------------------------------------------------------ the dial gate --

def test_the_dial_verdict_maps_the_resolved_policy_and_an_unreadable_dial_is_unavailable(monkeypatch):
    import _paths
    for policy, verdict in (("selective", "allow"), ("public", "allow"), ("private", "deny")):
        monkeypatch.setattr(_paths, "COMMONS_POLICY", policy)
        assert REAL_EGRESS_VERDICT() == (verdict, policy)
    monkeypatch.delattr(_paths, "COMMONS_POLICY")
    assert REAL_EGRESS_VERDICT()[0] == "unavailable"


# ---------------------------------------------------------------------------- CLI --

@pytest.fixture
def cli(world, monkeypatch, capsys):
    """main() against a tmp world with the stores faked; returns (run, reads) where `reads`
    records every store read, so 'nothing was read' is an assertion and not a hope."""
    reads = []
    long_ago = "2000-01-01T00:00:00"      # older than any real baseline, whatever this box's clock says
    stores = {"reasoning-bank": [ops_rb(created=long_ago)], "guardrail": [dev_guard(created=long_ago)],
              "pattern-signature": []}

    def fake_read(source, agent):
        reads.append(source)
        return stores[source]

    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)
    monkeypatch.setattr(lane, "_default_env_id", lambda: "world-1")
    monkeypatch.setattr(lane, "read_store", fake_read)
    monkeypatch.setenv("MIND_AGENT", "alpha")

    def run(*argv):
        capsys.readouterr()
        rc = lane.main(list(argv))
        out = capsys.readouterr()
        return rc, out.out, out.err

    run.stores, run.reads = stores, reads
    return run


def test_a_private_dial_turns_the_lane_off_and_nothing_is_read_or_written(cli, world, monkeypatch):
    write_config(world, "")
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("deny", "private"))
    rc, out, err = cli("queue")
    assert rc == 0 and "OFF" in out and "private" in out
    assert cli.reads == [] and not (world / lane.LEDGER_NAME).exists()


def test_an_unreadable_dial_refuses_a_real_run(cli, world, monkeypatch):
    write_config(world, "")
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("unavailable", "COMMONS_POLICY could not be resolved"))
    rc, out, err = cli("queue")
    assert rc == 2 and "REFUSED" in err and cli.reads == [] and not (world / lane.LEDGER_NAME).exists()


def test_a_world_without_a_config_refuses_a_real_run_and_a_dry_run_still_works(cli, world):
    rc, out, err = cli("queue")
    assert rc == 2 and lane.CONFIG_NAME in err and cli.reads == [] and not (world / lane.LEDGER_NAME).exists()
    rc, out, err = cli("queue", "--dry-run")
    assert rc == 0 and "dry run" in out and not (world / lane.LEDGER_NAME).exists()


def test_since_is_a_preview_flag_and_a_real_run_refuses_it(cli, world):
    write_config(world, "")
    rc, out, err = cli("queue", "--since", "2026-01-01")
    assert rc == 2 and "preview" in err and cli.reads == []
    rc, out, err = cli("queue", "--dry-run", "--since", "not-a-date")
    assert rc == 2 and "since" in err
    rc, out, err = cli("queue", "--dry-run", "--since", "1990-01-01")
    assert rc == 0 and "evaluated 2" in out


def test_a_real_run_sets_the_baseline_first_and_queues_only_later_lessons(cli, world):
    write_config(world, "")
    rc, out, err = cli("queue")
    assert rc == 0 and "baseline" in out and "evaluated 0" in out
    assert [r["op"] for r in lane.read_rows(world)] == ["baseline", "sweep"]
    cli.stores["reasoning-bank"].append(ops_rb("rb-99", created="2999-01-01T00:00:00",
                                               content="A lesson learned long after the lane started, in its own words."))
    rc, out, err = cli("queue")
    assert rc == 0 and "screened 1" in out and "nothing was sent" in out
    assert [r["key"] for r in entry_rows(world)] == ["reasoning-bank:rb-99"]


def test_a_real_run_needs_a_bound_agent_and_reports_a_store_that_cannot_be_read(cli, world, monkeypatch):
    write_config(world, "")
    monkeypatch.delenv("MIND_AGENT")
    rc, out, err = cli("queue")
    assert rc == 2 and "MIND_AGENT" in err
    monkeypatch.setenv("MIND_AGENT", "alpha")

    def broken(source, agent):
        raise RuntimeError("reader exploded")

    monkeypatch.setattr(lane, "read_store", broken)
    rc, out, err = cli("queue")
    assert rc == 1 and "could not read" in err and not (world / lane.LEDGER_NAME).exists()


def test_one_unreadable_store_does_not_hide_the_other_and_the_exit_code_says_so(cli, world, monkeypatch):
    write_config(world, "since: 1990-01-01\n")

    def half(source, agent):
        if source == "guardrail":
            raise RuntimeError("guardrail reader down")
        return [ops_rb(created="2000-01-01T00:00:00")]

    monkeypatch.setattr(lane, "read_store", half)
    rc, out, err = cli("queue")
    assert rc == 1 and "guardrail" in err and "screened 1" in out


def test_a_broken_config_refuses_every_command_and_no_world_is_a_refusal(cli, world, monkeypatch):
    write_config(world, "never-leave: {categories: [x]}\n")
    for argv in (("queue",), ("status",), ("queue", "--dry-run")):
        rc, out, err = cli(*argv)
        assert rc == 2 and "unknown key" in err
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    rc, out, err = cli("status")
    assert rc == 2 and "world directory" in err


def test_status_prints_the_gates_and_json_is_the_same_data(cli, world):
    rc, out, err = cli("status")
    assert rc == 0 and "dial: selective" in out and "absent" in out and "no cutoff yet" in out
    assert "screen: lodestar-commons" in out and "PARTIAL" not in out    # the port is complete: no send is refused for it
    rc, out, err = cli("status", "--json")
    data = json.loads(out)
    assert rc == 0 and data["config_present"] is False and data["dial_verdict"] == "allow"


# ---------------------------------------------------------------- this stage sends nothing --

FORBIDDEN_IMPORTS = {"urllib", "http", "socket", "requests", "ssl", "smtplib", "ftplib", "boto3", "aiohttp",
                     "httpx", "asyncio", "email", "xmlrpc", "telnetlib"}


@pytest.mark.parametrize("module", ["commons_lane.py", "commons_screen.py"])
def test_the_queue_stage_has_no_network_code(module):
    tree = ast.parse((SCRIPTS / module).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not (imported & FORBIDDEN_IMPORTS), imported & FORBIDDEN_IMPORTS


def test_the_store_readers_are_wrapper_scripts_and_they_exist():
    assert set(lane.READERS) == set(lane.SOURCES)
    for name in lane.READERS.values():
        assert (SCRIPTS / name).is_file(), name


# --------------------------------------------------------------------- performance --

@pytest.mark.parametrize("shape", [
    lambda n: "a." * (n // 2), lambda n: "b+" * (n // 2), lambda n: "1." * (n // 2),
    lambda n: "/a" * (n // 2), lambda n: "rb-1/" * (n // 5), lambda n: "a" * n + "!",
    lambda n: "a.b" * (n // 3) + ".c0m", lambda n: "xx.sh " * (n // 6),
    lambda n: "<a>/" * (n // 4), lambda n: "<a" * (n // 2), lambda n: "A_" * (n // 2), lambda n: "-A_B" * (n // 4),
    lambda n: "A" * n + "_", lambda n: "a1b2c3d4 " * (n // 9), lambda n: "a1" * (n // 2),
    lambda n: "<a>" * (n // 3), lambda n: "<a>x" * (n // 4),
    # the address rules: a local part is a run, a host is a run, and an `@` is the one literal between them
    lambda n: "a" * n + "@", lambda n: "<a>" * (n // 3) + "@", lambda n: "{a}" * (n // 3) + "@", lambda n: "a@" * (n // 2),
    lambda n: "x@" + "a." * (n // 2), lambda n: "<a>" * (n // 6) + "@" + "a." * (n // 4), lambda n: " @a.b" * (n // 5),
], ids=["dotted", "plus", "digit-dots", "slashes", "id-slashes", "one-long-run", "dotted-tld", "files",
        "templates", "open-angles", "caps-underscores", "minus-caps", "one-long-caps-run", "hash-words", "one-long-hex-run",
        "angle-pairs", "angle-words", "run-then-at", "angle-pairs-then-at", "brace-pairs-then-at", "at-runs", "host-run",
        "template-then-host-run", "bare-at-hosts"])
def test_cleaning_stays_linear_on_pathological_input(shape):
    # 100k characters; a quadratic pattern takes tens of seconds here, a linear one a few hundredths.
    text = shape(100_000)
    started = time.monotonic()
    lane.clean_text(text)
    assert time.monotonic() - started < 5.0


# --- : a private term inside text written without spaces (Chinese, Japanese, Thai) or beside a non-ASCII letter ---

CJK_FRAME = "部署之后{0}的文件还是旧的，报告写入完成之前先读回来核对。After the deploy the file on disk was stale; read it back before reporting."

@pytest.mark.parametrize("term, text", [
    ("柳树谷", "。柳树谷。"),                      # a Chinese term alone between marks
    ("柳树谷", "我们在柳树谷的服务器上"),          # inside a sentence, no space on either side
    ("柳树谷", "ABC柳树谷"),                       # a Latin letter on the left only
    ("Zebra", "斑马Zebra项目"),                    # a Latin term with Chinese right beside it
    ("Zebra", "斑马Zebra"),
    ("Zebra", "Zebraé"),                           # beside an accented letter: still the term
    ("柳树谷 Zebra", "在柳树谷Zebra里"),           # a mixed term of two words
    ("柳树 山谷", "在柳树山谷里"),                  # two words, written with no space in the text
    ("ひだまり", "ひだまりの家で"),                  # Japanese
    ("บ้านสวน", "ที่บ้านสวนแห่งนี้"),             # Thai
])
def test_a_private_term_inside_text_without_spaces_is_refused(term, text):
    cfg = cfg_for(private_terms=[term])
    entry = ops_rb(content=CJK_FRAME.format(text))
    with pytest.raises(lane.Refused) as exc:
        gen(entry, cfg=cfg)
    assert exc.value.reason == "residual:PRIVATE_TERM"
    assert gen(ops_rb(content=CJK_FRAME.format("别的地方")), cfg=cfg)["record"]        # the control: the same frame without the term goes

@pytest.mark.parametrize("term, text", [("Zebra", "Zebras"), ("Zebra", "Zebra2"), ("Zebra", "xZebra"), ("Willow Hollow", "Willow Hollows")])
def test_a_longer_latin_word_that_only_begins_like_the_term_still_goes(term, text):
    entry = ops_rb(content=f"After the deploy the {text} file on disk was stale. Read it back before reporting that it landed.")
    assert gen(entry, cfg=cfg_for(private_terms=[term]))["record"]

