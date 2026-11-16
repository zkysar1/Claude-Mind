"""Tests for commons_send.py - the send stage of the commons contribution lane.

The owner's story (g-306-652): every Mind contributes what it learns to the commons, under its
world's sharing tier, and nothing concrete leaves with it. The queue stage decided WHAT may leave.
This stage decides WHETHER it goes, and it is the only code of the lane that opens a socket. These
tests pin the promises that make that safe, each with its positive control beside its negative:

  - nothing leaves under a private dial, nor under a private gateway tier (only a probe record that
    holds nothing of the world is ever sent to learn the tier), and BOTH must permit;
  - what is sent is made again from the live source and must reproduce its ledger row: an edited,
    retired or newly restricted lesson is not sent as it was;
  - the one function every request is built in re-checks the dial, wire-checks each record and
    refuses a contribute the preview did not accept;
  - preview first, then contribute exactly the accepted records; every outcome is recorded; a
    second run sends nothing twice; the cap and the single-flight lock hold;
  - the key never appears in an answer, a ledger row or an error.

No test reaches a real gateway: a fake one answers in the recorded handler's shapes, the one real
transport function is exercised against a loopback server, and under pytest that transport refuses
any host that is not this machine.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_send.py -q
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_lane as lane  # noqa: E402
import commons_screen as screen  # noqa: E402
import commons_send as send  # noqa: E402

_REAL_ENV_VALUE = send._env_value                # the autouse fixture swaps the module's for a table; this one is kept to be tested
URL = "https://gateway.example.test"
KEY = "tk" + "-" + "7f3a9c1e5b2d4f60"        # key-shaped, assembled so no scanner takes it for a credential
BASE = "2026-11-12T13:00:00.000001"          # the baseline the lane's first sweep writes
NEW = "2026-11-12T14:00:00"                  # a lesson created after it: admitted
T1, T2, T3 = "2026-11-12T15:00:00.000001", "2026-11-12T16:00:00.000001", "2026-11-12T17:00:00.000001"
NOW = "2026-11-13T09:00:00.000001"           # this test run's clock
YESTERDAY = "2026-11-12T10:00:00.000001"
ENDPOINT_PREVIEW, ENDPOINT_CONTRIBUTE = URL + "/v1/mycelium/preview", URL + "/v1/mycelium/contribute"


# ---------------------------------------------------------------------------------- helpers --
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


def numbered_rb(i):
    return ops_rb(f"rb-{i}", title=f"Check item number {i} by reading it back after the write",
                  content=f"After the write of item {i} the stored copy was stale. Read item {i} back and compare it.")


def good_record(**over):
    cand = lane.make_candidate("reasoning-bank", ops_rb(**over))
    return lane.generalize(cand, "agent-operations", {"never_leave": {"categories": [], "tags": []}, "private_terms": [],
                                                       "redact": [], "agent_names": [], "since": None, "daily_cap": 20,
                                                       "present": True}, env_id="world-1")["record"]


def write_config(world, text=""):
    (world / lane.CONFIG_NAME).write_text(text, encoding="utf-8")


def sweep_at(world, entries, now):
    return lane.sweep(world, entries, cfg=lane.effective_config(world), env_id="world-1", now=now)


def append_row(world, row):
    with open(world / lane.LEDGER_NAME, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def gateway_hash(pattern):
    """The gateway's own content hash for the squatter guard (the recorded handler's formula)."""
    body = json.dumps([pattern["context"], pattern["approach"], pattern["outcome"], pattern["lesson"], pattern["tags"]],
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]


class FakeGateway:
    """The commons gateway as a transport, answering in the shapes of the recorded handler:
    key check, tier gate (a private tier is 403 tier_private on both endpoints), 1..100 records,
    the shape gate, the leakage gate (the lane's own screen port), the squatter guard, preview with
    stored:false, contribute with a MERGE count. Everything it saw is in `calls`."""

    def __init__(self, tier="selective", key=KEY):
        self.tier, self.key = tier, key
        self.calls = []             # {"kind", "url", "headers", "records", "channel"} per request
        self.store = {}             # signature -> content hash: what the commons holds
        self.decline = {}           # signature -> reasons: refused at preview and at contribute
        self.decline_late = {}      # signature -> reasons: accepted at preview, refused at contribute
        self.squatted = set()       # signatures the commons holds under other content
        self.omit = set()           # signatures the preview answer does not mention
        self.fail = {}              # kind -> (status, payload): answered instead
        self.mutate_preview = None  # callable(payload, records) -> payload

    def kinds(self):
        return [c["kind"] for c in self.calls]

    def __call__(self, url, headers, body, timeout):
        kind = url.rsplit("/", 1)[-1]
        hdr = {k.lower(): v for k, v in headers.items()}
        if hdr.get("x-api-key") != self.key:
            return 401, json.dumps({"error": "unauthorized"}).encode()
        req = json.loads(body.decode("utf-8"))
        records = req.get("records")
        self.calls.append({"kind": kind, "url": url, "headers": hdr, "records": records, "channel": req.get("channel")})
        if kind in self.fail:
            status, payload = self.fail[kind]
            return status, json.dumps(payload).encode()
        if self.tier == "private":
            return 403, json.dumps({"error": "tier_private", "message": "This environment is Private."}).encode()
        if not isinstance(records, list) or not records:
            return 400, json.dumps({"error": "invalid_records"}).encode()
        if len(records) > 100:
            return 400, json.dumps({"error": "too_many_records"}).encode()
        accepted, rejected, conflicts = [], [], []
        for rec in records:
            sig, pat = rec["signature"], rec["pattern"]
            passed, reasons = screen.leakage_test(pat)
            if sig in self.decline:
                rejected.append({"signature": sig, "reasons": self.decline[sig]})
            elif pat.get("signature") != sig:
                rejected.append({"signature": sig, "reasons": ["pattern is not a well-formed GeneralizedPattern"]})
            elif not passed:
                rejected.append({"signature": sig, "reasons": reasons})
            elif sig in self.squatted or (sig in self.store and self.store[sig] != gateway_hash(pat)):
                conflicts.append(sig)
            elif kind == "contribute" and sig in self.decline_late:
                rejected.append({"signature": sig, "reasons": self.decline_late[sig]})
            else:
                accepted.append(rec)
        if kind == "preview":
            payload = {"ok": True, "preview": True, "stored": False, "envTier": self.tier, "channel": "generalized",
                       "maturity": "unproven", "wouldContribute": len(accepted),
                       "accepted": [{"signature": r["signature"], "distinctSources": 1} for r in accepted
                                    if r["signature"] not in self.omit],
                       "rejected": rejected, "conflicts": conflicts}
            if self.mutate_preview:
                payload = self.mutate_preview(payload, records)
            return 200, json.dumps(payload).encode()
        for rec in accepted:
            self.store.setdefault(rec["signature"], gateway_hash(rec["pattern"]))
        return 200, json.dumps({"ok": True, "contributed": len(accepted), "channel": "generalized",
                                "envTier": self.tier, "rejected": rejected, "conflicts": conflicts}).encode()


class Loopback:
    """A real HTTP server on this machine, so the one real transport function runs for real.
    `responder(path, headers, body) -> (status, extra headers, payload bytes)`."""

    def __init__(self, responder):
        outer = self
        self.requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                headers = {k.lower(): v for k, v in self.headers.items()}
                outer.requests.append({"path": self.path, "headers": headers, "body": body})
                status, extra, payload = responder(self.path, headers, body)
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def world(tmp_path):
    return tmp_path


@pytest.fixture
def env():
    return {send.ENV_URL: URL, send.ENV_KEY: KEY}


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch, env):
    # A call that forgets its world, clock or credentials must raise or see nothing, never reach
    # the production ledger, the real clock or the real key (guard-1039, guard-1041).
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    monkeypatch.setattr(lane, "_default_env_id", lambda: None)
    monkeypatch.setattr(lane, "_agent_names_from_disk", lambda: [])
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "selective"))
    monkeypatch.setattr(lane, "_now", lambda: NOW)
    monkeypatch.setattr(send, "_env_value", lambda name: env.get(name, ""))
    for var in ("MIND_AGENT", "MIND_SID", "COMMONS_POLICY"):
        monkeypatch.delenv(var, raising=False)


class Lab:
    def __init__(self, world, gateway, stores, reads, capsys):
        self.world, self.gw, self.stores, self.reads, self.capsys = world, gateway, stores, reads, capsys

    def add(self, source, entry):
        self.stores[source].append(entry)

    def queue(self, now=T1):
        return sweep_at(self.world, {s: list(v) for s, v in self.stores.items()}, now)

    def run(self, *argv, transport=None):
        self.capsys.readouterr()
        rc = send.main(list(argv), transport=self.gw if transport is None else transport)
        out = self.capsys.readouterr()
        return rc, out.out, out.err

    def ledger(self):
        path = self.world / lane.LEDGER_NAME
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def rows(self):
        return lane.read_rows(self.world)

    def latest(self):
        return lane.ledger_state(self.world)[0]

    def statuses(self):
        return {k: v["status"] for k, v in self.latest().items()}


@pytest.fixture
def lab(world, monkeypatch, capsys):
    """A tmp world whose lane has started (baseline written), a fake gateway, and two fake stores."""
    stores = {"reasoning-bank": [], "guardrail": []}
    reads = []

    def fake_read(source, agent):
        reads.append(source)
        return stores[source]

    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)
    monkeypatch.setattr(lane, "_default_env_id", lambda: "world-1")
    monkeypatch.setattr(lane, "read_store", fake_read)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    write_config(world, "")
    sweep_at(world, {}, BASE)
    return Lab(world, FakeGateway(), stores, reads, capsys)


@pytest.fixture
def queued(lab):
    """The usual case: one agent-operations lesson and one developer-tool lesson, queued."""
    lab.add("reasoning-bank", ops_rb())
    lab.add("guardrail", dev_guard())
    lab.queue()
    return lab


# ---------------------------------------------------------------------- the whole path, once --
def test_a_queued_lesson_is_previewed_then_contributed_and_recorded(queued):
    rc, out, err = queued.run()
    assert rc == 0, err
    assert queued.gw.kinds() == ["preview", "preview", "contribute"]
    probe, batch, contribution = queued.gw.calls
    assert [r["signature"] for r in probe["records"]] == [send.PROBE_SIGNATURE]
    assert len(batch["records"]) == 2 and contribution["records"] == batch["records"]      # the same bytes
    assert [c["url"] for c in queued.gw.calls] == [ENDPOINT_PREVIEW, ENDPOINT_PREVIEW, ENDPOINT_CONTRIBUTE]
    assert all(c["channel"] == "generalized" and c["headers"]["x-api-key"] == KEY for c in queued.gw.calls)
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "contributed"}
    row = queued.latest()["reasoning-bank:rb-7"]
    assert row["tier"] == "selective" and row["channel"] == "generalized" and row["signature"] in queued.gw.store
    assert row["src_hash"] and row["rules_hash"] and row["content_hash"] and row["audience"] == "agent-operations"
    sends = [r for r in queued.rows() if r["op"] == "send"]
    assert len(sends) == 1 and sends[0]["contributed"] == 2 and sends[0]["tier"] == "selective" and sends[0]["agent"] == "alpha"
    assert "contributed 2" in out and "cap: 2 of 20 sent today" in out
    assert KEY not in queued.ledger() + out + err


def test_the_cap_line_counts_what_this_world_has_sent_today_across_runs_not_within_one(queued):
    rc, out, err = queued.run("--limit", "1")
    assert rc == 0 and "contributed 1" in out and "cap: 1 of 20 sent today" in out
    rc, out, err = queued.run()
    assert rc == 0 and "contributed 1" in out and "cap: 2 of 20 sent today" in out


def test_agent_operations_lessons_leave_tagged_members_only_and_developer_lessons_do_not(queued):
    queued.run()
    records = queued.gw.calls[1]["records"]
    ops = next(r for r in records if r["signature"].startswith("mind-ops-"))
    dev = next(r for r in records if r["signature"].startswith("mind-dev-"))
    assert {"agent-operations", "members-only"} <= set(ops["pattern"]["tags"])
    assert "developer-tool" in dev["pattern"]["tags"] and "members-only" not in dev["pattern"]["tags"]
    for rec in records:
        assert rec["provenance"] == lane.PROVENANCE and rec["pattern"]["sourceTraceIds"] == []
        assert len(rec["pattern"]["contributorIds"]) == 1 and rec["distinctSources"] == 1


def test_a_developer_tool_lesson_leaves_with_its_topic_words_and_none_of_the_tags_it_was_written_with(lab):
    """Its tags are public beside its signature and the lesson is not members-only, so an entry's own tags (a skill name, an
    internal label) are not sent: the gateway receives the topic words of the shared taxonomy and the audience tag."""
    lab.add("guardrail", dev_guard(tags=["database", "iteration-push", "lane-ledger"]))
    lab.queue()
    assert lab.statuses() == {"guardrail:guard-9": "screened"} and lab.latest()["guardrail:guard-9"]["audience"] == "developer-tool"
    rc, out, err = lab.run()
    assert rc == 0, err
    assert [r["pattern"]["tags"] for r in lab.gw.calls[1]["records"]] == [["database", "developer-tool"]]
    wire = json.dumps(lab.gw.calls)
    assert "iteration-push" not in wire and "lane-ledger" not in wire


def test_a_lesson_about_a_pipeline_is_sent_with_the_ci_topic_word(lab):
    """`ci` is two letters and the wire check wanted three: every lesson that reached that topic word was skipped for good
    (`wire_check:tag_shape`), however clean it was."""
    lab.add("guardrail", dev_guard("guard-5", category="pipeline", trigger_condition="a step reports success",
                                   rule="A pipeline step that reports success must have its output checked before the next "
                                        "step relies on it."))
    lab.queue()
    assert lab.statuses() == {"guardrail:guard-5": "screened"}
    rc, out, err = lab.run()
    assert rc == 0, err
    assert lab.statuses() == {"guardrail:guard-5": "contributed"}
    assert [r["pattern"]["tags"] for r in lab.gw.calls[1]["records"]] == [["ci", "developer-tool"]]


def test_neither_the_worlds_id_nor_a_declared_name_reaches_the_gateway_in_a_signature_a_tag_or_a_text(lab, monkeypatch):
    """Condition c of the owner's decision of 2026-11-14: Lodestar shows a lesson's signature and tags to anyone, so no
    request may carry the name of the home. The names are looked for in the records the gateway received."""
    home, name = "willow-hollow-home", "Maple Court"
    monkeypatch.setattr(lane, "_default_env_id", lambda: home)
    write_config(lab.world, f'private_terms: ["{name}"]\n')
    lab.add("reasoning-bank", ops_rb("rb-1", tags=["verification", "good-tag", home, "maple-court", "maplecourt"]))
    lab.add("reasoning-bank", ops_rb("rb-2", title="Check the stored copy again after the write",
                                     content=f"After the deploy inside {home} the stored copy was stale. Read it back and compare it."))
    lab.add("guardrail", dev_guard("guard-9", rule="A database read right after a write at maple-court must be a consistent "
                                                   "read, or it can return the stale item."))
    lane.sweep(lab.world, {s: list(v) for s, v in lab.stores.items()}, cfg=lane.effective_config(lab.world), env_id=home, now=T1)
    assert lab.statuses() == {"reasoning-bank:rb-1": "screened", "reasoning-bank:rb-2": "refused", "guardrail:guard-9": "refused"}
    rc, out, err = lab.run()
    assert rc == 0, err
    assert lab.statuses()["reasoning-bank:rb-1"] == "contributed"
    sent = lab.gw.calls[1]["records"]
    assert len(sent) == 1 and {"verification", "good-tag"} <= set(sent[0]["pattern"]["tags"])          # the control: a clean lesson went
    wire = json.dumps([call["records"] for call in lab.gw.calls]).lower()
    for spelling in (home, "willowhollowhome", "maple court", "maple-court", "maplecourt"):
        assert spelling not in wire, spelling


def test_a_second_run_sends_nothing_and_asks_the_gateway_nothing(queued):
    assert queued.run()[0] == 0
    calls = len(queued.gw.calls)
    rc, out, err = queued.run()
    assert rc == 0 and "nothing to send" in out and len(queued.gw.calls) == calls
    assert len(queued.gw.store) == 2


# ------------------------------------------------------------------ the dial and the tier --
def test_a_private_dial_sends_nothing_reads_nothing_and_writes_nothing(queued, monkeypatch, world):
    before = queued.ledger()
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("deny", "private"))
    rc, out, err = queued.run()
    assert rc == 0 and "OFF" in out and "private" in out
    assert queued.gw.calls == [] and queued.reads == [] and queued.ledger() == before
    assert not list(world.glob("*.lock"))
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "selective"))       # the positive control
    assert queued.run()[0] == 0 and "contribute" in queued.gw.kinds()


def test_a_private_gateway_tier_costs_one_tier_check_and_nothing_of_the_world(queued):
    queued.gw.tier = "private"
    rc, out, err = queued.run()
    assert rc == 0 and "PRIVATE" in out
    assert queued.gw.kinds() == ["preview"]
    assert [r["signature"] for r in queued.gw.calls[0]["records"]] == [send.PROBE_SIGNATURE]
    wire = json.dumps(queued.gw.calls)
    assert "reading it back" not in wire and "consistent read" not in wire and "mind-ops-" not in wire.replace(send.PROBE_SIGNATURE, "")
    assert queued.reads == [] and lane.status(queued.world)["screened"] == 2
    queued.gw.tier = "selective"                                                         # the positive control
    assert queued.run()[0] == 0 and "contribute" in queued.gw.kinds()


@pytest.mark.parametrize("dial,tier,leaves", [
    (("allow", "selective"), "selective", True), (("allow", "selective"), "public", True),
    (("allow", "public"), "selective", True), (("allow", "public"), "public", True),
    (("deny", "private"), "selective", False), (("deny", "private"), "public", False),
    (("allow", "selective"), "private", False),
])
def test_both_the_world_dial_and_the_gateway_tier_must_permit(queued, monkeypatch, dial, tier, leaves):
    monkeypatch.setattr(lane, "egress_verdict", lambda: dial)
    queued.gw.tier = tier
    rc, out, err = queued.run()
    assert rc == 0
    assert ("contribute" in queued.gw.kinds()) is leaves
    if not leaves:
        assert all(rec["signature"] == send.PROBE_SIGNATURE for c in queued.gw.calls for rec in c["records"])


@pytest.mark.parametrize("how", ["http500", "garbage", "no-tier", "transport"])
def test_a_tier_that_cannot_be_read_sends_nothing(queued, how):
    gw = queued.gw
    if how == "http500":
        gw.fail["preview"] = (500, {"error": "internal"})
    elif how == "garbage":
        gw.fail["preview"] = (200, {"ok": True, "preview": True, "stored": False, "channel": "generalized",
                                     "accepted": [], "rejected": [], "conflicts": []})
    elif how == "no-tier":
        gw.mutate_preview = lambda payload, records: {**payload, "envTier": "mystery"}

    def boom(url, headers, body, timeout):
        raise RuntimeError("unreachable " + KEY)
    rc, out, err = queued.run(transport=boom if how == "transport" else None)
    assert rc == 1 and "could not be read" in err and KEY not in out + err
    assert len(gw.calls) <= 1 and queued.reads == [] and lane.status(queued.world)["screened"] == 2


# ---------------------------------------------------------------------------- preconditions --
def _no_config(lab, mp, env):
    (lab.world / lane.CONFIG_NAME).unlink()
    return "no commons-lane.yaml"


def _partial_screen(lab, mp, env):
    mp.setattr(screen, "SCREEN_COMPLETE", False)
    return "partial port"


def _unreadable_dial(lab, mp, env):
    mp.setattr(lane, "egress_verdict", lambda: ("unavailable", "COMMONS_POLICY could not be resolved (boom)"))
    return "could not be resolved"


def _no_agent(lab, mp, env):
    mp.delenv("MIND_AGENT")
    return "no bound agent"


def _no_identity(lab, mp, env):
    mp.setattr(lane, "_default_env_id", lambda: None)
    return "no identity"


def _no_key(lab, mp, env):
    del env[send.ENV_KEY]
    return send.ENV_KEY


def _no_url(lab, mp, env):
    env[send.ENV_URL] = ""
    return send.ENV_URL


def _plain_http(lab, mp, env):
    env[send.ENV_URL] = "http://gateway.example.test"
    return "plain http"


def _url_with_credentials(lab, mp, env):
    env[send.ENV_URL] = "https://someone:hunter2xx@gateway.example.test"
    return "credentials"


def _broken_config(lab, mp, env):
    write_config(lab.world, "daily_cap: -1\n")
    return "daily_cap"


@pytest.mark.parametrize("breaker", [_no_config, _partial_screen, _unreadable_dial, _no_agent, _no_identity, _no_key,
                                     _no_url, _plain_http, _url_with_credentials, _broken_config])
def test_every_precondition_refuses_before_anything_is_read_or_sent(queued, monkeypatch, env, breaker):
    before = queued.ledger()
    expected = breaker(queued, monkeypatch, env)
    rc, out, err = queued.run()
    assert rc == 2 and expected in err and "REFUSED" in err
    assert queued.gw.calls == [] and queued.reads == [] and queued.ledger() == before
    assert KEY not in out + err and "hunter2xx" not in out + err and "gateway.example.test" not in out + err


def test_a_world_with_nothing_queued_is_not_an_error_and_needs_no_credentials(lab, env):
    env.clear()
    rc, out, err = lab.run()
    assert rc == 0 and "nothing to send" in out and lab.gw.calls == [] and err == ""


def test_dry_run_calls_nothing_writes_nothing_and_needs_no_credentials(queued, env, world):
    env.clear()
    before = queued.ledger()
    rc, out, err = queued.run("--dry-run")
    assert rc == 0, err
    assert "2 record(s) would be previewed" in out
    assert queued.gw.calls == [] and queued.ledger() == before and not list(world.glob("*.lock"))


def test_preview_only_previews_and_contributes_and_records_nothing(queued):
    before = queued.ledger()
    rc, out, err = queued.run("--preview-only")
    assert rc == 0, err
    assert queued.gw.kinds() == ["preview", "preview"] and queued.ledger() == before
    assert "previewed (nothing contributed)" in out and "accepted 2" in out
    assert queued.gw.store == {}


def test_the_two_dry_modes_are_exclusive_and_the_limit_is_bounded(queued):
    for argv in (["--dry-run", "--preview-only"], ["--limit", "0"], ["--limit", str(send.MAX_LIMIT + 1)]):
        rc, out, err = queued.run(*argv)
        assert rc == 2 and "REFUSED" in err and queued.gw.calls == []


# ------------------------------------------------------- made again from the live source --
def test_an_edited_lesson_is_not_sent_as_it_was(queued):
    queued.stores["reasoning-bank"][0]["content"] = "The body was rewritten after it was queued and says something else."
    rc, out, err = queued.run()
    assert rc == 0 and "stale_row 1" in out and "run `queue`" in out
    assert queued.statuses() == {"reasoning-bank:rb-7": "screened", "guardrail:guard-9": "contributed"}
    assert [r["signature"][:9] for r in queued.gw.calls[1]["records"]] == ["mind-dev-"]      # the edited one never left
    queued.queue(T2)                                                                    # the queue stage re-queues the new text
    assert queued.run()[0] == 0 and queued.statuses()["reasoning-bank:rb-7"] == "contributed"


def test_a_lesson_retired_after_queueing_is_not_sent_and_leaves_no_row(queued):
    queued.stores["guardrail"][0]["status"] = "retired"
    rows_before = len(queued.rows())
    rc, out, err = queued.run()
    assert rc == 0 and "source_inactive 1" in out
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "screened"}
    assert len(queued.gw.calls[1]["records"]) == 1
    assert len(queued.rows()) == rows_before + 2        # the contributed row and the send row only


def test_a_run_that_found_nothing_it_could_send_previews_nothing_and_adds_no_row_at_all(queued):
    queued.stores["reasoning-bank"][0]["content"] = "The body was rewritten after it was queued and says something else."
    queued.stores["guardrail"].clear()                  # the other lesson is gone from its store
    before = queued.ledger()
    rc, out, err = queued.run()
    assert rc == 0 and "source_inactive 1" in out and "stale_row 1" in out
    assert queued.gw.kinds() == ["preview"]             # the tier check alone: no batch was previewed
    assert queued.ledger() == before                    # no entry row, and no summary row for a run that did nothing
    assert queued.statuses() == {"reasoning-bank:rb-7": "screened", "guardrail:guard-9": "screened"}


def test_a_rule_changed_after_queueing_stops_every_send_until_the_lane_has_looked_again(queued):
    ops_sig = _sig(queued, "reasoning-bank:rb-7")
    write_config(queued.world, "never_leave:\n  categories: [verification]\n")
    rc, out, err = queued.run()
    # The rules hash covers the whole config, so BOTH rows are stale: nothing is sendable, and the
    # only call is the tier check.
    assert rc == 0 and "stale_row 2" in out and queued.gw.kinds() == ["preview"]
    assert queued.statuses() == {"reasoning-bank:rb-7": "screened", "guardrail:guard-9": "screened"}
    queued.queue(T2)                                      # the queue stage re-evaluates and says why
    assert queued.statuses() == {"reasoning-bank:rb-7": "refused", "guardrail:guard-9": "screened"}
    assert queued.latest()["reasoning-bank:rb-7"]["reason"] == "never_leave_category"
    rc, out, err = queued.run()
    assert rc == 0 and queued.statuses()["guardrail:guard-9"] == "contributed"
    assert all(rec["signature"] != ops_sig for call in queued.gw.calls for rec in call["records"])   # it never left


def test_a_ledger_hash_the_regeneration_does_not_reproduce_is_not_sent(queued, world):
    lines = [json.loads(x) for x in queued.ledger().splitlines()]
    for row in lines:
        if row.get("key") == "reasoning-bank:rb-7":
            row["content_hash"] = "0" * 64
    (world / lane.LEDGER_NAME).write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    rc, out, err = queued.run()
    assert rc == 0 and "stale_row 1" in out
    assert queued.statuses()["reasoning-bank:rb-7"] == "screened"
    assert [r["signature"][:9] for r in queued.gw.calls[1]["records"]] == ["mind-dev-"]


def test_an_unreadable_store_skips_its_rows_and_the_exit_code_says_so(queued, monkeypatch):
    def broken(source, agent):
        if source == "guardrail":
            raise RuntimeError("guardrails-read.sh rc=1")
        return queued.stores[source]
    monkeypatch.setattr(lane, "read_store", broken)
    rc, out, err = queued.run()
    assert rc == 1 and "could not read guardrail" in err and "store_unreadable 1" in out
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "screened"}


# ------------------------------------------------------------------------------- duplicates --
def _twin_rows(queued):
    """rb-8 is the same lesson as rb-7 under another id, with its own `screened` row (what two boxes
    sweeping at once can leave behind); the lane's own sweep would have called it a duplicate."""
    queued.stores["guardrail"].clear()
    row = dict(queued.latest()["reasoning-bank:rb-7"])
    append_row(queued.world, {**row, "key": "reasoning-bank:rb-8", "src_id": "rb-8", "ts": T2})
    queued.add("reasoning-bank", ops_rb("rb-8"))


def test_the_same_content_under_two_keys_is_sent_once(queued):
    _twin_rows(queued)
    rc, out, err = queued.run()
    assert rc == 0 and len(queued.gw.calls[1]["records"]) == 1
    assert queued.statuses()["reasoning-bank:rb-7"] == "contributed"
    twin = queued.latest()["reasoning-bank:rb-8"]
    assert twin["status"] == "duplicate" and twin["duplicate_of"] == "reasoning-bank:rb-7"
    assert len(queued.gw.store) == 1


def test_content_already_contributed_under_another_key_is_never_sent_again(queued):
    _twin_rows(queued)
    first = dict(queued.latest()["reasoning-bank:rb-7"])
    append_row(queued.world, {**first, "status": "contributed", "ts": T3, "tier": "selective", "channel": "generalized"})
    rc, out, err = queued.run()
    assert rc == 0 and queued.gw.kinds() == ["preview"]       # the tier check only: there is nothing new to send
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "reasoning-bank:rb-8": "duplicate",
                                 "guardrail:guard-9": "screened"}
    assert queued.latest()["reasoning-bank:rb-8"]["duplicate_of"] == "reasoning-bank:rb-7"
    sends = [r for r in queued.rows() if r["op"] == "send"]
    assert len(sends) == 1 and sends[0]["previewed"] == 0 and sends[0]["duplicate"] == 1   # a run that only wrote a row still gets its summary


def test_the_notes_the_generalizer_made_are_recorded_on_the_contributed_row(queued):
    queued.add("reasoning-bank", ops_rb("rb-8", title="Compare a stored copy with the one written before trusting it",
                                        content="After the write of rb-12 the stored copy was stale. Read it back and "
                                                "compare it with the earlier lesson."))
    queued.queue(T2)
    assert queued.latest()["reasoning-bank:rb-8"]["notes"] == ["id"]       # the queue stage noted that an id was removed
    rc, out, err = queued.run()
    assert rc == 0, err
    latest = queued.latest()
    assert latest["reasoning-bank:rb-8"]["status"] == "contributed" and latest["reasoning-bank:rb-8"]["notes"] == ["id"]
    assert latest["reasoning-bank:rb-7"]["status"] == "contributed" and latest["reasoning-bank:rb-7"]["notes"] == []


# ----------------------------------------------------------------------- cap, order, batches --
def _three_in_order(lab):
    for i, t in ((1, T1), (2, T2), (3, T3)):
        lab.add("reasoning-bank", numbered_rb(i))
        lab.queue(t)


def test_the_daily_cap_bounds_what_leaves_and_the_oldest_lesson_goes_first(lab):
    write_config(lab.world, "daily_cap: 2\n")
    _three_in_order(lab)
    rc, out, err = lab.run()
    assert rc == 0, err
    assert "cap: 2 of 2 sent today" in out
    assert len(lab.gw.calls[1]["records"]) == 2                       # never previews more than the cap allows
    assert lab.statuses() == {"reasoning-bank:rb-1": "contributed", "reasoning-bank:rb-2": "contributed",
                              "reasoning-bank:rb-3": "screened"}
    calls = len(lab.gw.calls)
    rc, out, err = lab.run()
    assert rc == 0 and "daily cap is reached (2 of 2" in out and len(lab.gw.calls) == calls   # not even a tier check
    assert lane.status(lab.world)["sent_today"] == 2 and lane.status(lab.world)["daily_cap"] == 2


def test_yesterdays_contributions_do_not_count_against_todays_cap(lab):
    write_config(lab.world, "daily_cap: 2\n")
    _three_in_order(lab)
    for i in range(5):
        append_row(lab.world, {"ts": YESTERDAY, "op": "entry", "key": f"reasoning-bank:old-{i}", "status": "contributed",
                               "content_hash": f"{i:064d}"})
    assert lane.status(lab.world)["sent_today"] == 0
    rc, out, err = lab.run()
    now = {k: v for k, v in lab.statuses().items() if not k.startswith("reasoning-bank:old-")}
    assert rc == 0 and now == {"reasoning-bank:rb-1": "contributed", "reasoning-bank:rb-2": "contributed",
                               "reasoning-bank:rb-3": "screened"}


def test_only_a_contributed_entry_row_stamped_with_todays_date_counts_against_the_cap():
    today = NOW[:10]
    rows = [{"op": "entry", "status": "contributed"},                          # no time at all
            {"op": "entry", "status": "contributed", "ts": None},
            {"op": "entry", "status": "contributed", "ts": 20261113},          # a number, not a time
            {"op": "entry", "status": "refused", "ts": NOW},
            {"op": "send", "status": "contributed", "ts": NOW},
            {"op": "entry", "status": "contributed", "ts": YESTERDAY},
            {"op": "entry", "status": "contributed", "ts": NOW}]
    assert lane.contributed_today(rows, today) == 1
    assert lane.contributed_today(rows[:-1], today) == 0
    assert lane.contributed_today(rows + [{"op": "entry", "status": "contributed", "ts": T3[:10] + "T23:59:59"}], YESTERDAY[:10]) == 2


def test_a_cap_of_zero_pauses_the_lane_and_the_limit_flag_narrows_a_run(lab):
    _three_in_order(lab)
    write_config(lab.world, "daily_cap: 0\n")
    rc, out, err = lab.run()
    assert rc == 0 and "cap is reached" in out and lab.gw.calls == []
    write_config(lab.world, "daily_cap: 5\n")
    rc, out, err = lab.run("--limit", "1")
    assert rc == 0 and len(lab.gw.calls[1]["records"]) == 1 and lab.statuses()["reasoning-bank:rb-1"] == "contributed"


def test_a_large_queue_goes_in_batches_of_at_most_a_hundred(lab):
    write_config(lab.world, "daily_cap: 500\n")
    for i in range(105):
        lab.add("reasoning-bank", numbered_rb(i))
    lab.queue()
    rc, out, err = lab.run("--limit", "150")
    assert rc == 0, err
    sizes = [(c["kind"], len(c["records"])) for c in lab.gw.calls]
    assert sizes == [("preview", 1), ("preview", 100), ("contribute", 100), ("preview", 5), ("contribute", 5)]
    assert len(lab.gw.store) == 105 and all(s == "contributed" for s in lab.statuses().values())


def _item(n):
    return ({"key": f"k{n}"}, {"record": {"x": "a" * 300}})


def test_chunks_keep_their_order_obey_the_count_and_the_byte_budget_and_drop_nothing(monkeypatch):
    items = [_item(n) for n in range(7)]
    one = len(json.dumps(items[0][1]["record"], separators=(",", ":")))
    empty = len(json.dumps({"records": [], "channel": "generalized"}, separators=(",", ":")))
    monkeypatch.setattr(send, "MAX_BODY", empty + 3 * one + 2)                    # three records and their two commas, exactly
    runs = list(send._chunks(items, 100))
    assert [len(r) for r in runs] == [3, 3, 1] and [i for r in runs for i in r] == items
    monkeypatch.setattr(send, "MAX_BODY", empty + 3 * one + 1)                    # one byte short of three
    assert [len(r) for r in send._chunks(items, 100)] == [2, 2, 2, 1]
    monkeypatch.setattr(send, "MAX_BODY", 10 ** 9)                                # room for all: only the count bound applies
    assert [len(r) for r in send._chunks(items, 2)] == [2, 2, 2, 1]
    assert [len(r) for r in send._chunks(items, 100)] == [7]
    monkeypatch.setattr(send, "MAX_BODY", 10)                                     # a record over the budget still goes, alone
    assert [len(r) for r in send._chunks(items, 100)] == [1] * 7
    assert list(send._chunks([], 100)) == []


def test_a_batch_too_big_for_one_request_is_split_by_size_so_it_can_always_be_sent(lab, monkeypatch):
    for i in (1, 2, 3):
        lab.add("reasoning-bank", numbered_rb(i))
    lab.queue()
    cfg = lane.effective_config(lab.world)
    sizes = [len(json.dumps(lane.generalize(lane.make_candidate("reasoning-bank", numbered_rb(i)), "agent-operations", cfg,
                                            env_id="world-1")["record"], separators=(",", ":"))) for i in (1, 2, 3)]
    empty = len(json.dumps({"records": [], "channel": "generalized"}, separators=(",", ":")))
    monkeypatch.setattr(send, "MAX_BODY", empty + max(sizes) + 10)                # one record fits a request, two do not
    rc, out, err = lab.run()
    assert rc == 0, err
    assert [(c["kind"], len(c["records"])) for c in lab.gw.calls] == [("preview", 1)] + [("preview", 1), ("contribute", 1)] * 3
    assert sorted(lab.statuses().values()) == ["contributed"] * 3 and len(lab.gw.store) == 3


# ------------------------------------------------------------------ what the gateway says --
def _sig(lab, key):
    return lab.latest()[key]["signature"]


def test_only_what_the_preview_accepted_is_contributed_and_every_verdict_is_recorded(queued):
    ops_sig, dev_sig = _sig(queued, "reasoning-bank:rb-7"), _sig(queued, "guardrail:guard-9")
    queued.gw.decline[ops_sig] = ["Residual PATH detected: [PATH:len=9]"]
    rc, out, err = queued.run()
    assert rc == 0, err
    batch, contribution = queued.gw.calls[1], queued.gw.calls[2]
    assert [r["signature"] for r in contribution["records"]] == [dev_sig]
    assert contribution["records"] == [r for r in batch["records"] if r["signature"] == dev_sig]
    refused = queued.latest()["reasoning-bank:rb-7"]
    assert refused["status"] == "refused" and refused["reason"] == "gateway_rejected"
    assert refused["detail"] == ["Residual PATH detected: [PATH:len=9]"] and refused["signature"] == ops_sig
    assert queued.statuses()["guardrail:guard-9"] == "contributed"
    sends = [r for r in queued.rows() if r["op"] == "send"]
    assert sends[0]["rejected"] == 1 and sends[0]["contributed"] == 1


def test_a_signature_held_under_other_content_is_a_conflict_and_is_not_retried(queued):
    queued.gw.squatted.add(_sig(queued, "reasoning-bank:rb-7"))
    rc, out, err = queued.run()
    assert rc == 0
    row = queued.latest()["reasoning-bank:rb-7"]
    assert row["status"] == "refused" and row["reason"] == "gateway_conflict" and row["detail"] is None
    sends = [r for r in queued.rows() if r["op"] == "send"]
    assert sends[0]["conflicts"] == 1 and sends[0]["contributed"] == 1                 # the preview's conflict is counted in the summary
    calls = len(queued.gw.calls)
    assert queued.run()[0] == 0 and len(queued.gw.calls) == calls      # terminal: nothing left screened


def test_a_record_the_contribute_refuses_after_a_clean_preview_is_recorded_as_refused(queued):
    queued.gw.decline_late[_sig(queued, "guardrail:guard-9")] = ["Residual EMAIL detected: [EMAIL:len=12]"]
    rc, out, err = queued.run()
    assert rc == 0
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "refused"}
    assert queued.latest()["guardrail:guard-9"]["reason"] == "gateway_rejected"
    assert len(queued.gw.calls[2]["records"]) == 2
    sends = [r for r in queued.rows() if r["op"] == "send"]
    assert sends[0]["rejected"] == 1 and sends[0]["contributed"] == 1 and sends[0]["previewed"] == 2   # the contribute's refusal is counted


def test_a_conflict_the_contribute_answer_names_after_a_clean_preview_is_recorded_as_a_conflict(queued):
    real, late = queued.gw.__call__, _sig(queued, "guardrail:guard-9")

    def conflict_at_contribute(url, headers, body, timeout):
        status, raw = real(url, headers, body, timeout)
        if url.endswith("/contribute"):
            raw = json.dumps({**json.loads(raw), "conflicts": [late]}).encode()
        return status, raw
    rc, out, err = queued.run(transport=conflict_at_contribute)
    assert rc == 0, err
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "refused"}
    row = queued.latest()["guardrail:guard-9"]
    assert row["reason"] == "gateway_conflict" and row["detail"] is None
    sends = [r for r in queued.rows() if r["op"] == "send"]
    assert sends[0]["conflicts"] == 1 and sends[0]["contributed"] == 1 and sends[0]["rejected"] == 0


def test_a_failed_contribute_leaves_the_accepted_records_screened_and_a_rerun_completes_them(queued):
    queued.gw.decline[_sig(queued, "guardrail:guard-9")] = ["Residual PATH detected: [PATH:len=4]"]
    queued.gw.fail["contribute"] = (500, {"error": "contribute_failed", "message": "nothing was recorded"})
    rc, out, err = queued.run()
    assert rc == 1 and "contribute_failed" in err and KEY not in out + err
    assert queued.statuses() == {"reasoning-bank:rb-7": "screened", "guardrail:guard-9": "refused"}   # the preview's verdict is kept
    assert not any(r.get("status") == "contributed" for r in queued.rows())
    del queued.gw.fail["contribute"]
    rc, out, err = queued.run()
    assert rc == 0 and queued.statuses()["reasoning-bank:rb-7"] == "contributed"
    assert len(queued.gw.store) == 1                                    # stored once


def test_a_ledger_that_cannot_be_written_after_a_contribute_loses_nothing_on_the_rerun(queued, monkeypatch):
    real = send._append
    state = {"calls": 0}

    def flaky(path, rows):
        state["calls"] += 1
        if state["calls"] == 1:
            raise OSError("disk full")
        return real(path, rows)
    monkeypatch.setattr(send, "_append", flaky)
    rc, out, err = queued.run()
    assert rc == 1 and "ledger could not be written" in err and "merges" in err
    assert queued.statuses() == {"reasoning-bank:rb-7": "screened", "guardrail:guard-9": "screened"}
    stored = dict(queued.gw.store)
    assert len(stored) == 2
    rc, out, err = queued.run()
    assert rc == 0 and queued.gw.store == stored                       # the same content, merged at the gateway
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "contributed"}


def test_a_record_the_preview_does_not_mention_is_neither_sent_nor_recorded(queued):
    queued.gw.omit.add(_sig(queued, "guardrail:guard-9"))
    rc, out, err = queued.run()
    assert rc == 0 and "unlisted 1" in out
    assert [r["signature"] for r in queued.gw.calls[2]["records"]] == [_sig(queued, "reasoning-bank:rb-7")]
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "screened"}


def test_a_preview_that_says_it_stored_something_stops_the_run_before_any_contribute(queued):
    def lie(payload, records):
        return {**payload, "stored": True} if records[0]["signature"] != send.PROBE_SIGNATURE else payload
    queued.gw.mutate_preview = lie
    rc, out, err = queued.run()
    assert rc == 1 and "not a preview" in err
    assert "contribute" not in queued.gw.kinds() and queued.statuses() == {"reasoning-bank:rb-7": "screened", "guardrail:guard-9": "screened"}


def test_a_tier_that_turns_private_between_the_check_and_the_preview_stops_the_run(queued):
    def flip(payload, records):
        return {**payload, "envTier": "private"} if records[0]["signature"] != send.PROBE_SIGNATURE else payload
    queued.gw.mutate_preview = flip
    rc, out, err = queued.run()
    assert rc == 0 and "PRIVATE" in err and "contribute" not in queued.gw.kinds()


def test_the_gateways_own_count_is_a_merge_count_and_a_difference_is_reported_not_trusted(queued):
    real = queued.gw.__call__

    def stingy(url, headers, body, timeout):
        status, raw = real(url, headers, body, timeout)
        if url.endswith("/contribute"):
            raw = json.dumps({**json.loads(raw), "contributed": 1}).encode()
        return status, raw
    rc, out, err = queued.run(transport=stingy)
    assert rc == 0 and "the gateway counted 1 stored" in out
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "contributed"}
    assert [r for r in queued.rows() if r["op"] == "send"][0]["gateway_contributed"] == 1


def test_a_tier_that_turns_private_between_the_preview_and_the_contribute_stops_the_run_and_records_no_outcome(queued):
    queued.gw.fail["contribute"] = (403, {"error": "tier_private"})
    rc, out, err = queued.run()
    assert rc == 0 and "PRIVATE" in err and queued.gw.kinds() == ["preview", "preview", "contribute"]
    assert set(queued.statuses().values()) == {"screened"}                       # nothing was contributed, so nothing is recorded as such
    queued.gw.fail.clear()                                                       # the tier opens again: the same records go out
    assert queued.run()[0] == 0 and set(queued.statuses().values()) == {"contributed"}


# ---------------------------------------------------------------- how the gateway's answers are read --
_GONE = object()                                         # a field left out of an answer altogether


def two_records():
    return [good_record(), good_record(ident="rb-8", title="Check a second thing by reading it back after the write",
                                       content="After the second write the stored copy was stale. Read it back and compare it.")]


def _answer(base, over):
    return send.Reply(200, {k: v for k, v in {**base, **over}.items() if v is not _GONE}, None)


def _preview_answer(records, **over):
    """A well-formed preview answer that accepts every record; `over` replaces a field (_GONE leaves it out)."""
    return _answer({"ok": True, "preview": True, "stored": False, "envTier": "selective", "channel": "generalized",
                    "accepted": [{"signature": r["signature"], "distinctSources": 1} for r in records],
                    "rejected": [], "conflicts": []}, over)


def _contribute_answer(**over):
    return _answer({"ok": True, "contributed": 1, "channel": "generalized", "envTier": "selective",
                    "rejected": [], "conflicts": []}, over)


def test_a_well_formed_preview_and_a_well_formed_contribute_answer_are_read_in_full():
    recs = two_records()
    sigs = [r["signature"] for r in recs]
    assert len(set(sigs)) == 2
    pv = send.parse_preview(_preview_answer(recs), recs)
    assert pv.tier == "selective" and pv.accepted == sigs and pv.rejected == {} and pv.conflicts == [] and pv.unlisted == []
    assert pv.ticket.tier == "selective" and pv.ticket.accepted == {r["signature"]: send.record_digest(r) for r in recs}
    co = send.parse_contribution(_contribute_answer(contributed=2), recs)
    assert (co.tier, co.count, co.rejected, co.conflicts) == ("selective", 2, {}, [])


@pytest.mark.parametrize("over", [
    {"preview": False}, {"preview": _GONE}, {"preview": "true"},
    {"stored": True}, {"stored": _GONE}, {"stored": "no"},
    {"channel": "raw"}, {"channel": _GONE},
    {"envTier": "gold"}, {"envTier": _GONE},
    {"accepted": "all"}, {"accepted": None}, {"accepted": _GONE},
    {"rejected": {}}, {"rejected": _GONE}, {"conflicts": "none"}, {"conflicts": _GONE},
])
def test_a_preview_answer_that_is_not_exactly_a_preview_of_the_generalized_channel_stops_the_run(over):
    recs = two_records()
    with pytest.raises(send.GatewayError) as info:
        send.parse_preview(_preview_answer(recs, **over), recs)
    assert info.value.reason == "bad_response"


@pytest.mark.parametrize("over", [
    {"contributed": _GONE}, {"contributed": None}, {"contributed": "1"}, {"contributed": 1.0}, {"contributed": True},
    {"contributed": False}, {"contributed": -1},
    {"channel": "raw"}, {"channel": _GONE}, {"envTier": "gold"}, {"envTier": _GONE},
    {"rejected": {}}, {"rejected": _GONE}, {"conflicts": "none"}, {"conflicts": _GONE},
])
def test_a_contribute_answer_that_is_not_a_count_for_the_generalized_channel_stops_the_run(over):
    with pytest.raises(send.GatewayError) as info:
        send.parse_contribution(_contribute_answer(**over), two_records())
    assert info.value.reason == "bad_response"


def test_a_private_tier_is_read_from_the_error_code_or_from_the_answers_own_tier_field():
    recs = two_records()
    for call in (lambda: send.parse_preview(send.Reply(403, None, "tier_private"), recs),
                 lambda: send.parse_preview(_preview_answer(recs, envTier="private"), recs),
                 lambda: send.parse_contribution(send.Reply(403, None, "tier_private"), recs),
                 lambda: send.parse_contribution(_contribute_answer(envTier="private"), recs)):
        with pytest.raises(send.TierPrivate):
            call()
    with pytest.raises(send.GatewayError) as info:
        send.parse_contribution(send.Reply(500, None, "contribute_failed"), recs)
    assert info.value.reason == "contribute_failed"


def test_a_record_the_answer_both_accepts_and_rejects_is_rejected_and_one_it_both_accepts_and_calls_a_conflict_is_a_conflict():
    recs = two_records()
    s1, s2 = (r["signature"] for r in recs)
    pv = send.parse_preview(_preview_answer(recs, rejected=[{"signature": s2, "reasons": ["Residual PATH detected"]}]), recs)
    assert pv.accepted == [s1] and pv.rejected == {s2: ["Residual PATH detected"]} and pv.unlisted == []
    assert set(pv.ticket.accepted) == {s1}
    pv = send.parse_preview(_preview_answer(recs, conflicts=[s2]), recs)
    assert pv.accepted == [s1] and pv.conflicts == [s2] and pv.unlisted == [] and set(pv.ticket.accepted) == {s1}
    pv = send.parse_preview(_preview_answer(recs, accepted=[{"signature": s1}]), recs)
    assert pv.accepted == [s1] and pv.unlisted == [s2] and pv.rejected == {} and pv.conflicts == []


def test_a_verdict_about_a_signature_that_was_not_sent_is_ignored():
    recs = two_records()
    s1, s2 = (r["signature"] for r in recs)
    ghost = "mind-ops-" + "z" * 16
    pv = send.parse_preview(_preview_answer(recs, rejected=[{"signature": ghost, "reasons": ["x"]}, {"signature": s2, "reasons": ["y reason"]},
                                                           {"signature": 7, "reasons": ["z"]}, "not a mapping"],
                                            conflicts=[ghost, s1, 7, None]), recs)
    assert pv.rejected == {s2: ["y reason"]} and pv.conflicts == [s1]
    co = send.parse_contribution(_contribute_answer(rejected=[{"signature": ghost, "reasons": ["x"]}], conflicts=[ghost]), recs)
    assert co.rejected == {} and co.conflicts == []


def test_a_rejection_reason_is_trimmed_bounded_in_length_and_count_and_never_empty():
    recs = two_records()
    s1, s2 = (r["signature"] for r in recs)
    many = [f"reason number {i}" for i in range(20)]
    pv = send.parse_preview(_preview_answer(recs, rejected=[{"signature": s1, "reasons": ["x" * 500]}, {"signature": s2, "reasons": many}]), recs)
    assert pv.rejected[s1] == ["x" * 160] and pv.rejected[s2] == many[:8]
    for odd in ([], ["  ", "", 5, None], "just text", None, {"a": 1}):
        pv = send.parse_preview(_preview_answer(recs, rejected=[{"signature": s1, "reasons": odd}]), recs)
        assert pv.rejected == {s1: ["no reason given"]}
    pv = send.parse_preview(_preview_answer(recs, rejected=[{"signature": s1, "reasons": ["  padded  ", 5, "", "kept"]}]), recs)
    assert pv.rejected[s1] == ["padded", "kept"]


# ----------------------------------------------------- the batch plan and the rows a run writes --
def test_a_lesson_whose_source_changed_in_any_hashed_field_is_not_sent_as_it_was_queued(queued):
    """The source hash covers a field the generalization never reads (the guardrail's own `source` line): changing it
    leaves the content hash alone, so only the source-hash check can see that the lesson moved since it was queued."""
    queued.stores["guardrail"][0]["source"] = "a different measured incident"
    rc, out, err = queued.run()
    assert rc == 0, err
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "screened"}
    assert len(queued.gw.calls[1]["records"]) == 1 and "stale_row 1" in out


def test_a_lesson_the_generalizer_now_refuses_is_skipped_and_the_rest_still_go(queued, monkeypatch):
    real = lane.generalize

    def refuse_the_guardrail(cand, audience, cfg, **kw):
        if cand["src_id"] == "guard-9":
            raise lane.Refused("residual:PATH", ["PATH"])
        return real(cand, audience, cfg, **kw)
    monkeypatch.setattr(lane, "generalize", refuse_the_guardrail)
    rc, out, err = queued.run()
    assert rc == 0, err
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "screened"} and "stale_row 1" in out


def test_a_record_that_fails_the_wire_check_is_skipped_alone_and_the_exit_code_says_so(queued, monkeypatch):
    bad, good = _sig(queued, "guardrail:guard-9"), _sig(queued, "reasoning-bank:rb-7")
    real = send.wire_check

    def picky(record):
        if record["signature"] == bad:
            raise send.WireRefused("signature_shape", "refused for the test")
        return real(record)
    monkeypatch.setattr(send, "wire_check", picky)
    rc, out, err = queued.run()
    assert rc == 1 and "wire_check:signature_shape 1" in out
    assert queued.statuses() == {"reasoning-bank:rb-7": "contributed", "guardrail:guard-9": "screened"}
    assert [r["signature"] for r in queued.gw.calls[2]["records"]] == [good]


def _planner_case(queued):
    cfg = lane.effective_config(queued.world)
    live = queued.latest()["reasoning-bank:rb-7"]
    stores = {"reasoning-bank": {"rb-7": queued.stores["reasoning-bank"][0]}}
    return cfg, live, stores


@pytest.mark.parametrize("now_audience,row_audience", [("domain", "domain"), ("developer-tool", "agent-operations")])
def test_the_batch_planner_refuses_a_row_whose_audience_is_domain_or_has_changed_whatever_the_generalizer_would_do(
        queued, monkeypatch, now_audience, row_audience):
    """`domain` is the audience that never leaves, and a lesson is sent under the audience it was queued under. Today the
    generalizer's own refusals and the content hash (which holds the audience tags) would stop both; these pin the
    planner's own checks, which are ahead of those on purpose and must still hold the day they change."""
    cfg, live, stores = _planner_case(queued)
    items, _, skipped = send.build_batch([live], stores, cfg, "world-1", {}, 10, NOW, {})
    assert len(items) == 1 and not skipped                                       # the control: as queued, it is sendable
    real = lane.generalize
    monkeypatch.setattr(lane, "classify", lambda cand, config: (now_audience, "test"))
    monkeypatch.setattr(lane, "generalize", lambda cand, audience, config, **kw: real(cand, "agent-operations", config, **kw))
    items, rows, skipped = send.build_batch([{**live, "audience": row_audience}], stores, cfg, "world-1", {}, 10, NOW, {})
    assert items == [] and rows == [] and dict(skipped) == {"stale_row": 1}


def test_the_batch_planner_refuses_a_row_whose_signature_would_now_be_different(queued, monkeypatch):
    """The signature is derived from the audience and the content hash, so today a changed one always comes with a changed
    hash; the planner compares it as well so that a later change to the derivation cannot send a lesson under a new name."""
    cfg, live, stores = _planner_case(queued)
    real = lane.generalize
    monkeypatch.setattr(lane, "generalize", lambda cand, audience, config, **kw: {**real(cand, audience, config, **kw),
                                                                                  "signature": "mind-ops-" + "z" * 16})
    items, rows, skipped = send.build_batch([live], stores, cfg, "world-1", {}, 10, NOW, {})
    assert items == [] and rows == [] and dict(skipped) == {"stale_row": 1}


@pytest.mark.parametrize("field, value, skip", [
    ("src_id", ["rb-7"], "source_inactive"), ("src_id", {"a": 1}, "source_inactive"), ("src_id", 7, "source_inactive"),
    ("source", ["reasoning-bank"], "store_unreadable"), ("source", {"a": 1}, "store_unreadable"), ("source", 7, "store_unreadable"),
])
def test_a_ledger_row_whose_source_or_id_is_not_text_is_skipped_and_the_run_goes_on(queued, field, value, skip):
    """A hand-edited row with a list there used to raise TypeError (a dict lookup hashes), and a run that cannot plan its
    batch exits 1 on every tick until the row is repaired by hand."""
    cfg, live, stores = _planner_case(queued)
    items, rows, skipped = send.build_batch([live], stores, cfg, "world-1", {}, 10, NOW, {})
    assert len(items) == 1 and not skipped                                       # the control: as queued, it is sendable
    items, rows, skipped = send.build_batch([{**live, field: value}, live], stores, cfg, "world-1", {}, 10, NOW, {})
    assert [r["key"] for r, _ in items] == [live["key"]] and rows == [] and dict(skipped) == {skip: 1}


def test_the_queue_is_read_oldest_first_and_a_tie_goes_by_key():
    def row(key, ts):
        return {"op": "entry", "key": key, "ts": ts, "status": "screened"}
    rows = [row("reasoning-bank:rb-9", T1), row("guardrail:guard-1", T2), row("reasoning-bank:rb-1", T1), row("a:x", T3)]
    assert [r["key"] for r in send._screened(rows)] == ["reasoning-bank:rb-1", "reasoning-bank:rb-9", "guardrail:guard-1", "a:x"]
    rows.append({"op": "entry", "key": "reasoning-bank:rb-1", "ts": T3, "status": "contributed"})       # its latest row is no longer `screened`
    assert [r["key"] for r in send._screened(rows)] == ["reasoning-bank:rb-9", "guardrail:guard-1", "a:x"]


def test_a_ledger_row_whose_stamp_or_key_is_not_text_does_not_stop_the_queue_being_read():
    """A hand-edited row used to raise TypeError while sorting, and a run that cannot read its queue exits 1 on every
    tick. Such a row sorts first, as a row with no stamp; the text rows keep their order."""
    rows = [{"op": "entry", "key": "a:late", "ts": T2, "status": "screened"},
            {"op": "entry", "key": "a:int-stamp", "ts": 20261113, "status": "screened"},
            {"op": "entry", "key": "a:early", "ts": T1, "status": "screened"},
            {"op": "entry", "key": "a:no-stamp", "ts": None, "status": "screened"},
            {"op": "entry", "key": 7, "ts": T1, "status": "screened"},                    # a key that is not text names no entry
            {"op": "entry", "key": ["a", "list"], "ts": T1, "status": "screened"}]        # and a list as a key used to raise TypeError
    assert [r["key"] for r in send._screened(rows)] == ["a:int-stamp", "a:no-stamp", "a:early", "a:late"]


def test_a_contributed_row_whose_hash_is_not_text_does_not_stop_the_queue_being_read():
    rows = [{"op": "entry", "key": "a:one", "status": "contributed", "content_hash": "h1"},
            {"op": "entry", "key": "a:two", "status": "contributed", "content_hash": ["h2"]},       # unhashable, used as a dict key
            {"op": "entry", "key": "a:three", "status": "contributed", "content_hash": 7},
            {"op": "entry", "key": "a:four", "status": "contributed", "content_hash": ""}]
    assert send._taken(rows) == {"h1": "a:one"}                                    # only a non-empty text names a hash


@pytest.mark.parametrize("mode", ["--preview-only", "--dry-run"])
def test_a_duplicate_is_recorded_by_a_run_that_sends_and_by_no_other(queued, mode):
    _twin_rows(queued)
    before = queued.ledger()
    assert queued.run(mode)[0] == 0
    assert queued.ledger() == before                                             # no duplicate row, no summary row
    assert queued.run()[0] == 0
    assert queued.latest()["reasoning-bank:rb-8"]["status"] == "duplicate"       # the control: a real run writes it


def test_a_preview_that_accepts_nothing_leads_to_no_contribute_at_all(queued):
    for key in ("reasoning-bank:rb-7", "guardrail:guard-9"):
        queued.gw.decline[_sig(queued, key)] = ["Residual PATH detected: [PATH:len=4]"]
    rc, out, err = queued.run()
    assert rc == 0, err
    assert queued.gw.kinds() == ["preview", "preview"]
    assert queued.statuses() == {"reasoning-bank:rb-7": "refused", "guardrail:guard-9": "refused"}


def test_a_run_that_previewed_but_recorded_no_outcome_still_writes_its_summary_row(queued):
    queued.gw.omit.update({_sig(queued, "reasoning-bank:rb-7"), _sig(queued, "guardrail:guard-9")})     # the preview mentions neither
    rc, out, err = queued.run()
    assert rc == 0 and queued.gw.kinds() == ["preview", "preview"]
    sends = [r for r in queued.rows() if r["op"] == "send"]
    assert len(sends) == 1 and sends[0]["previewed"] == 2 and sends[0]["unlisted"] == 2 and sends[0]["contributed"] == 0
    assert queued.statuses() == {"reasoning-bank:rb-7": "screened", "guardrail:guard-9": "screened"}


@pytest.mark.parametrize("sid", ["session-7", None])
def test_every_row_a_run_writes_names_the_agent_and_the_session_that_wrote_it(queued, monkeypatch, sid):
    if sid:
        monkeypatch.setenv("MIND_SID", sid)
    assert queued.run()[0] == 0
    written = [r for r in queued.rows() if r["op"] == "send" or r.get("status") == "contributed"]
    assert len(written) == 3                                                     # two contributed entries and the run's summary
    assert all(r["agent"] == "alpha" and "session_id" in r and r["session_id"] == sid for r in written)


# ------------------------------------------------------------------------------ the lock --
def test_a_second_sender_does_nothing_while_the_first_holds_the_lock(queued, world):
    lock = world / "commons-lane-ledger.send.lock"
    lock.write_text("someone-else", encoding="utf-8")
    rc, out, err = queued.run()
    assert rc == 0 and "another send is running" in out and queued.gw.calls == []
    assert lock.read_text(encoding="utf-8") == "someone-else" and queued.reads == []
    lock.unlink()                                                                       # the positive control
    assert queued.run()[0] == 0 and "contribute" in queued.gw.kinds()


def test_the_lock_is_released_after_a_run_a_failed_run_and_a_crash(queued, world, monkeypatch):
    lock = world / "commons-lane-ledger.send.lock"
    assert queued.run()[0] == 0 and not lock.exists()
    queued.add("reasoning-bank", numbered_rb(5))
    queued.queue(T2)
    queued.gw.fail["contribute"] = (500, {"error": "contribute_failed"})
    assert queued.run()[0] == 1 and not lock.exists()
    monkeypatch.setattr(send, "_execute", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError):
        queued.run()
    assert not lock.exists()


def test_the_send_lock_is_not_the_ledgers_own_lock(world):
    path = lane.ledger_path(world)
    assert path.with_name(path.stem + ".send.lock") != path.with_suffix(".lock")


def test_dry_run_and_preview_only_take_no_lock_and_are_not_stopped_by_one(queued, world):
    lock = world / "commons-lane-ledger.send.lock"
    lock.write_text("someone-else", encoding="utf-8")
    rc, out, err = queued.run("--dry-run")
    assert rc == 0 and "dry run" in out and queued.gw.calls == []
    rc, out, err = queued.run("--preview-only")
    assert rc == 0 and queued.gw.kinds() == ["preview", "preview"]
    assert lock.read_text(encoding="utf-8") == "someone-else"                         # neither took it, neither released it


def test_a_lock_that_cannot_be_taken_for_any_other_reason_fails_closed(queued, monkeypatch):
    import _fileops

    def broken(path, timeout=0, stale_seconds=0):
        raise OSError("disk says no")
    monkeypatch.setattr(_fileops, "acquire_lock", broken)
    rc, out, err = queued.run()
    assert rc == 1 and "could not take the send lock" in err and queued.gw.calls == []


def test_a_queue_another_sender_emptied_between_the_first_look_and_the_lock_asks_the_gateway_nothing(queued, monkeypatch):
    real, looks = lane.read_rows, []

    def emptied(world_dir=None):
        looks.append(1)
        return real(world_dir) if len(looks) == 1 else []
    monkeypatch.setattr(lane, "read_rows", emptied)
    rc, out, err = queued.run()
    assert rc == 0 and "nothing to send" in out and queued.gw.calls == [] and len(looks) == 2


# ----------------------------------------------------------------------------- the chokepoint --
def spy():
    calls = []

    def transport(url, headers, body, timeout):
        calls.append((url, headers, body))
        return 200, json.dumps({"ok": True, "preview": True, "stored": False, "envTier": "selective", "channel": "generalized",
                                "accepted": [], "rejected": [], "conflicts": []}).encode()
    transport.calls = calls
    return transport


def test_the_chokepoint_reads_the_dial_again_and_builds_no_request_without_it(monkeypatch):
    t = spy()
    rec = good_record()
    for verdict in (("deny", "private"), ("unavailable", "boom")):
        monkeypatch.setattr(lane, "egress_verdict", lambda v=verdict: v)
        with pytest.raises(send.SendError) as info:
            send.gateway_post("preview", URL, KEY, [rec], transport=t)
        assert info.value.reason == "dial" and "never built" in info.value.detail
    assert t.calls == []
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "public"))              # the positive control
    assert send.gateway_post("preview", URL, KEY, [rec], transport=t).status == 200 and len(t.calls) == 1


def _extra_top_key(r):
    r["internalId"] = "rb-7"


def _extra_pattern_key(r):
    r["pattern"]["sourcePath"] = "somewhere"


def _foreign_signature(r):
    r["signature"] = r["pattern"]["signature"] = "zds:omni:abc"


def _signature_mismatch(r):
    r["pattern"]["signature"] = "mind-ops-" + "a" * 16


def _content_edited_after_hashing(r):
    r["pattern"]["lesson"] += " and one more clause"


def _trace_ids(r):
    r["pattern"]["sourceTraceIds"] = ["trace-1"]


def _two_contributors(r):
    r["pattern"]["contributorIds"] = r["pattern"]["contributorIds"] * 2


def _contributor_is_an_address(r):
    r["pattern"]["contributorIds"] = ["someone@example.test"]


def _provenance(r):
    r["provenance"] = "gateway-contribute"


def _stamp(r):
    r["emittedAt"] = "yesterday"


def _distinct(r):
    r["distinctSources"] = 7


def _members_only_removed(r):
    r["pattern"]["tags"] = [t for t in r["pattern"]["tags"] if t != "members-only"]


def _outcome(r):
    r["pattern"]["outcome"] = "worked great"


def _not_a_list(r):
    r["pattern"]["approach"] = "one long string"


def _oversized(r):
    r["pattern"]["approach"] = ["x" * 600] * 8 + ["y" * 600] * 8


def _not_a_record(r):
    return 12


def _signature_not_text(r):
    r["signature"] = 12


def _pattern_not_a_mapping(r):
    r["pattern"] = 5


def _context_not_text(r):
    r["pattern"]["context"] = 5


def _lesson_not_text(r):
    r["pattern"]["lesson"] = 5


def _outcome_not_text(r):
    r["pattern"]["outcome"] = 5


def _no_steps(r):
    r["pattern"]["approach"] = []


def _step_not_text(r):
    r["pattern"]["approach"] = r["pattern"]["approach"] + [7]


def _tags_not_a_list(r):
    r["pattern"]["tags"] = "agent-operations members-only"


def _tag_not_text(r):
    r["pattern"]["tags"] = r["pattern"]["tags"] + [3]


def _too_many_steps(r):
    r["pattern"]["approach"] = ["Read the stored copy back."] * 9


def _too_many_tags(r):
    r["pattern"]["tags"] = r["pattern"]["tags"] + [f"extra-tag-{chr(97 + i)}" for i in range(17)]


def _one_huge_step(r):
    r["pattern"]["approach"] = ["x" * 9000]


def _bad_tag(r):
    r["pattern"]["tags"] = r["pattern"]["tags"] + ["Not A Tag!"]


def _distinct_true(r):
    r["distinctSources"] = True


def _stamp_not_text(r):
    r["emittedAt"] = 20261113


def _stamp_not_a_day(r):
    r["emittedAt"] = "2026-13-45T00:00:00Z"


def _stamp_in_other_digits(r):
    r["emittedAt"] = "".join(chr(0x660 + int(d)) if d.isdigit() else d for d in "2026-11-12") + "T00:00:00Z"     # Arabic-Indic digits


def _contributor_is_a_raw_environment_id(r):
    r["pattern"]["contributorIds"] = ["world-1"]


# The token the lane makes is `mind-` and fourteen letters. The neighbours on both sides are refused, so that widening the
# wire pattern to take the shape the lane used before 2026-11-14 as well (sixteen letters, a finding of the gateway's
# secret scan for some worlds) or one letter more or fewer turns a test red.
def _contributor_is_one_letter_short(r):
    r["pattern"]["contributorIds"] = ["mind-" + "a" * 13]


def _contributor_is_one_letter_long(r):
    r["pattern"]["contributorIds"] = ["mind-" + "a" * 15]


def _contributor_is_the_sixteen_letter_token_made_before_2026_11_14(r):
    r["pattern"]["contributorIds"] = ["mind-" + "a" * 16]


def _signature_spelled_from_a_worlds_name(r):
    # sixteen letters after the audience prefix, the same in both fields: well formed, and not what the content derives.
    # The gateway does not scan a letters-only signature as text, so this check is the one that stands between a name and
    # the public page (condition c of the owner's decision of 2026-11-14).
    r["signature"] = r["pattern"]["signature"] = "mind-ops-willowhollowhome"


# (tamper, the check that must refuse it, re-sign so that only that check can). A refusal by ANY check
# would pass a grid that asserted only WireRefused: delete one check and the signature check, which
# every unsigned edit also trips, would hide it. So each case names its check and is re-signed.
TAMPERS = [
    (_extra_top_key, "record_shape", False), (_not_a_record, "record_shape", False),
    (_foreign_signature, "signature_shape", False), (_signature_not_text, "signature_shape", False),
    (_extra_pattern_key, "pattern_shape", False), (_pattern_not_a_mapping, "pattern_shape", False),
    (_signature_mismatch, "signature_mismatch", False),
    (_context_not_text, "pattern_types", True), (_lesson_not_text, "pattern_types", True),
    (_outcome_not_text, "pattern_types", True), (_not_a_list, "pattern_types", True), (_no_steps, "pattern_types", True),
    (_step_not_text, "pattern_types", True), (_tags_not_a_list, "pattern_types", True), (_tag_not_text, "pattern_types", True),
    (_outcome, "outcome", True),
    (_too_many_steps, "size", True), (_too_many_tags, "size", True), (_one_huge_step, "size", True), (_oversized, "size", True),
    (_bad_tag, "tag_shape", True), (_members_only_removed, "audience_tags", True),
    (_trace_ids, "source_trace_ids", False), (_two_contributors, "contributor_ids", False),
    (_contributor_is_an_address, "contributor_ids", False), (_contributor_is_a_raw_environment_id, "contributor_ids", False),
    (_contributor_is_one_letter_short, "contributor_ids", False), (_contributor_is_one_letter_long, "contributor_ids", False),
    (_contributor_is_the_sixteen_letter_token_made_before_2026_11_14, "contributor_ids", False),
    (_distinct, "distinct_sources", False), (_distinct_true, "distinct_sources", False),
    (_stamp, "emitted_at", False), (_stamp_not_text, "emitted_at", False), (_stamp_not_a_day, "emitted_at", False),
    (_stamp_in_other_digits, "emitted_at", False), (_provenance, "provenance", False),
    (_content_edited_after_hashing, "signature_not_content", False),
    (_signature_spelled_from_a_worlds_name, "signature_not_content", False),
]


@pytest.mark.parametrize("tamper,reason,resign", TAMPERS, ids=[case[0].__name__ for case in TAMPERS])
def test_a_record_that_is_not_exactly_what_the_lane_makes_is_refused_by_the_check_that_names_the_fault(tamper, reason, resign):
    t = spy()
    rec = good_record()
    send.wire_check(rec)                                                                  # the control: untouched passes
    bad = json.loads(json.dumps(rec))
    bad = tamper(bad) or bad
    if resign:
        _resign(bad)
    with pytest.raises(send.WireRefused) as info:
        send.gateway_post("preview", URL, KEY, [bad], transport=t)
    assert info.value.reason == reason and t.calls == []


def test_a_developer_tool_record_needs_its_own_audience_tags_and_an_operations_record_needs_members_only():
    dev = json.loads(json.dumps(lane.generalize(lane.make_candidate("guardrail", dev_guard()), "developer-tool",
                                                {"never_leave": {"categories": [], "tags": []}, "private_terms": [], "redact": [],
                                                 "agent_names": [], "since": None, "daily_cap": 20, "present": True},
                                                env_id="world-1")["record"]))
    send.wire_check(dev)                                                                   # the control
    assert "members-only" not in dev["pattern"]["tags"] and "developer-tool" in dev["pattern"]["tags"]
    dev["pattern"]["tags"] = [t for t in dev["pattern"]["tags"] if t != "developer-tool"]
    _resign(dev)
    with pytest.raises(send.WireRefused) as info:
        send.wire_check(dev)
    assert info.value.reason == "audience_tags"


def _resign(rec):
    """Give a hand-edited record the signature its new content derives, so only the screen can object."""
    audience = "agent-operations" if rec["signature"].startswith("mind-ops-") else "developer-tool"
    rec["signature"] = rec["pattern"]["signature"] = lane.signature_for(audience, lane.content_hash(rec["pattern"]))


@pytest.mark.parametrize("field,value", [
    ("context", "after editing the file at /srv/data/app/settings.yaml"),
    ("lesson", "Use the key AKIA" + "ABCDEFGHIJKLMNOP when calling the service"),
    ("lesson", "Ask someone@example.com for the access list before you start"),
])
def test_the_screen_runs_at_the_wire_too_on_a_record_that_is_otherwise_perfect(field, value):
    t = spy()
    rec = json.loads(json.dumps(good_record()))
    rec["pattern"][field] = value
    _resign(rec)
    with pytest.raises(send.WireRefused) as info:
        send.gateway_post("preview", URL, KEY, [rec], transport=t)
    assert info.value.reason == "leakage" and value not in info.value.detail and t.calls == []
    clean = json.loads(json.dumps(good_record()))
    _resign(clean)                                                                        # the control: re-signing alone is fine
    send.wire_check(clean)


def test_an_incomplete_screen_stops_every_record_at_the_chokepoint(monkeypatch):
    t = spy()
    monkeypatch.setattr(screen, "SCREEN_COMPLETE", False)
    with pytest.raises(send.WireRefused) as info:
        send.gateway_post("preview", URL, KEY, [good_record()], transport=t)
    assert info.value.reason == "screen_incomplete" and t.calls == []


def test_a_contribute_needs_the_ticket_of_a_preview_of_exactly_these_records():
    t = spy()
    rec, other = good_record(), good_record(ident="rb-8", title="Compare the stored copy to the source after every sync run")
    digest = send.record_digest(rec)
    with pytest.raises(send.SendError) as info:
        send.gateway_post("contribute", URL, KEY, [rec], transport=t)
    assert info.value.reason == "not_previewed"
    for ticket in (send.Ticket("selective", {}), send.Ticket("selective", {rec["signature"]: "0" * 64}),
                   send.Ticket("private", {rec["signature"]: digest}), send.Ticket("mystery", {rec["signature"]: digest}),
                   send.Ticket("selective", {other["signature"]: send.record_digest(other)})):
        with pytest.raises(send.SendError):
            send.gateway_post("contribute", URL, KEY, [rec], ticket=ticket, transport=t)
    assert t.calls == []
    reply = send.gateway_post("contribute", URL, KEY, [rec], ticket=send.Ticket("selective", {rec["signature"]: digest}), transport=t)
    assert reply.status == 200 and len(t.calls) == 1                                       # the positive control


def test_a_record_edited_after_its_preview_is_refused_at_contribute():
    t = spy()
    rec = good_record()
    ticket = send.Ticket("selective", {rec["signature"]: send.record_digest(rec)})
    edited = json.loads(json.dumps(rec))
    edited["emittedAt"] = "2026-01-01T00:00:00Z"                                           # still a valid record, not the previewed one
    send.wire_check(edited)
    with pytest.raises(send.SendError) as info:
        send.gateway_post("contribute", URL, KEY, [edited], ticket=ticket, transport=t)
    assert info.value.reason == "not_previewed" and t.calls == []


def test_the_tier_probe_is_previewed_never_contributed_and_holds_nothing_of_a_world():
    t = spy()
    probe = send.probe_record("world-1")
    send.wire_check(probe)
    assert probe["signature"] == send.PROBE_SIGNATURE == send.probe_record("world-2")["signature"]
    assert send.gateway_post("preview", URL, KEY, [probe], transport=t).status == 200
    with pytest.raises(send.SendError) as info:
        send.gateway_post("contribute", URL, KEY, [probe], ticket=send.Ticket("selective", {probe["signature"]: send.record_digest(probe)}),
                          transport=t)
    assert info.value.reason == "probe_record" and len(t.calls) == 1
    assert probe["pattern"]["contributorIds"] == [lane.world_token("world-1")]


def test_a_request_body_over_the_cap_is_refused_before_it_is_sent(monkeypatch):
    t = spy()
    rec = good_record()
    size = len(json.dumps({"records": [rec], "channel": "generalized"}, separators=(",", ":")))
    monkeypatch.setattr(send, "MAX_BODY", size - 1)
    with pytest.raises(send.SendError) as info:
        send.gateway_post("preview", URL, KEY, [rec], transport=t)
    assert info.value.reason == "body_too_large" and t.calls == []
    monkeypatch.setattr(send, "MAX_BODY", size)                                    # the control: exactly the cap is sent
    assert send.gateway_post("preview", URL, KEY, [rec], transport=t).status == 200 and len(t.calls) == 1


@pytest.mark.parametrize("records,reason", [([], "batch_size"), ("x", "batch_size"), (["x"] * 101, "batch_size")])
def test_a_request_takes_one_to_a_hundred_distinct_records(records, reason):
    with pytest.raises(send.SendError) as info:
        send.gateway_post("preview", URL, KEY, records, transport=spy())
    assert info.value.reason == reason
    rec = good_record()
    with pytest.raises(send.SendError) as info:
        send.gateway_post("preview", URL, KEY, [rec, rec], transport=spy())
    assert info.value.reason == "duplicate_signature"
    with pytest.raises(send.SendError) as info:
        send.gateway_post("settle", URL, KEY, [rec], transport=spy())
    assert info.value.reason == "bad_kind"


def test_the_request_is_a_json_post_of_records_and_the_generalized_channel_and_nothing_else():
    t = spy()
    rec = good_record()
    send.gateway_post("preview", URL + "/", KEY, [rec], transport=t)
    url, headers, body = t.calls[0]
    assert url == ENDPOINT_PREVIEW and headers["x-api-key"] == KEY and headers["content-type"] == "application/json"
    assert json.loads(body) == {"records": [rec], "channel": "generalized"}


def test_the_key_never_appears_in_an_error_a_reply_or_a_summary():
    rec = good_record()
    for exc in (RuntimeError("connection to host failed " + KEY), send.TransportError(KEY), ValueError(KEY)):
        def boom(url, headers, body, timeout, exc=exc):
            raise exc
        reply = send.gateway_post("preview", URL, KEY, [rec], transport=boom)
        assert reply.status == 0 and reply.data is None and KEY not in repr(reply)
    for status, payload in ((500, {"error": KEY}), (403, {"error": "tier_private", "message": KEY}), (418, {"message": KEY}),
                            (502, "<html>" + KEY + "</html>")):
        reply = send.gateway_post("preview", URL, KEY, [rec], transport=lambda *a, s=status, p=payload: (s, json.dumps(p).encode()))
        assert KEY not in repr(reply)
    assert send.gateway_post("preview", URL, KEY, [rec], transport=lambda *a: (500, json.dumps({"error": "internal"}).encode())).error == "internal"
    letters = "abcdefghijklmnopqrstuvwx"          # a key that is itself the shape of a short code: only the key check holds it back

    def echo(url, headers, body, timeout):
        raise send.TransportError(letters)
    reply = send.gateway_post("preview", URL, letters, [rec], transport=echo)
    assert reply.status == 0 and reply.error == "transport:TransportError" and letters not in repr(reply)


def test_an_answer_that_holds_the_key_anywhere_is_refused_whole_and_never_repeated():
    letters = "abcdefghijklmnopqrstuvwx"          # a key that is itself the shape of an error code
    rec = good_record()
    sig = rec["signature"]
    echoes = [
        (500, {"error": letters}),                                                   # as the error code
        (500, {"error": "bad_" + letters}),
        (403, {"error": "tier_private", "message": "key " + letters + " refused"}),  # in a message nothing reads
        (200, {"ok": True, "preview": True, "rejected": [{"signature": sig, "reasons": ["see " + letters]}], "conflicts": []}),
    ]                                                                                # in a reason the ledger would keep
    for status, payload in echoes:
        reply = send.gateway_post("preview", URL, letters, [rec], transport=lambda *a, s=status, p=payload: (s, json.dumps(p).encode()))
        assert (reply.status, reply.data, reply.error) == (status, None, "key_echoed") and letters not in repr(reply)
    reply = send.gateway_post("preview", URL, letters, [rec], transport=lambda *a: (500, json.dumps({"error": "internal"}).encode()))
    assert (reply.status, reply.data, reply.error) == (500, None, "internal")        # the control: the same answers without the key
    reply = send.gateway_post("preview", URL, letters, [rec], transport=lambda *a: (200, json.dumps({"ok": True, "x": 1}).encode()))
    assert (reply.status, reply.data, reply.error) == (200, {"ok": True, "x": 1}, None)


def test_a_gateway_that_repeats_the_key_in_a_reason_stops_the_run_and_the_key_reaches_no_row(queued):
    def echo(payload, records):
        if records[0]["signature"] == send.PROBE_SIGNATURE:
            return payload
        return {**payload, "rejected": [{"signature": records[0]["signature"], "reasons": ["bad key " + KEY]}]}
    queued.gw.mutate_preview = echo
    rc, out, err = queued.run()
    assert rc == 1 and "key_echoed" in err and KEY not in queued.ledger() + out + err
    assert "contribute" not in queued.gw.kinds() and set(queued.statuses().values()) == {"screened"}   # nothing was recorded from that answer


def test_a_gateway_url_that_is_not_allowed_stops_the_request_at_the_chokepoint():
    t = spy()
    for url in ("http://gateway.example.test", "ftp://gateway.example.test", "https://user:pw@gateway.example.test", ""):
        with pytest.raises(send.SendError) as info:
            send.gateway_post("preview", url, KEY, [good_record()], transport=t)
        assert info.value.reason == "bad_url" and "pw" not in info.value.detail
    assert t.calls == []                                                                   # nothing was built, nothing was called


@pytest.mark.parametrize("status,raw,error", [
    (200, b"<html>not json</html>", "bad_response"), (200, b"\xff\xfe\x00", "bad_response"), (200, b"", "bad_response"),
    (200, b"null", "bad_response"), (200, b'{"ok": false}', "bad_response"), (200, b'{"ok": "yes"}', "bad_response"),
    (200, b"[1, 2]", "bad_response"),
    (500, b"<html>down</html>", "http_500"), (502, b"", "http_502"), (418, b'{"error": "I am a teapot!"}', "http_418"),
    (429, b'{"error": "rate_limited"}', "rate_limited"),
])
def test_an_answer_that_is_not_the_gateways_json_is_a_coded_failure_and_never_an_exception(status, raw, error):
    reply = send.gateway_post("preview", URL, KEY, [good_record()], transport=lambda *a: (status, raw))
    assert (reply.status, reply.data, reply.error) == (status, None, error)
    ok = send.gateway_post("preview", URL, KEY, [good_record()], transport=lambda *a: (200, b'{"ok": true, "x": 1}'))
    assert ok.status == 200 and ok.error is None and ok.data == {"ok": True, "x": 1}                  # the control


@pytest.mark.parametrize("url,ok", [
    ("https://gateway.example.test", True), ("https://gateway.example.test/", True), ("https://gateway.example.test/base", True),
    ("https://gateway.example.test:8443", True),
    ("http://127.0.0.1:8123", True), ("http://localhost:8123", True), ("http://[::1]:8123", True),
    ("http://gateway.example.test", False), ("ftp://gateway.example.test", False), ("gateway.example.test", False),
    ("http://10.0.0.5:8123", False), ("https://gateway.example.test:99999", False), ("https://gateway.example.test:abc", False),
    ("https://user:pw@gateway.example.test", False), ("https://user@gateway.example.test", False),
    ("https://gateway.example.test?x=1", False),
    ("https://gateway.example.test#frag", False), ("", False), ("http://", False), ("https://[::1", False),
    ("https://", False), ("https:///path", False),                                    # https with no host at all
    ("https://@gateway.example.test", False), ("https://:pw@gateway.example.test", False),     # empty user info is still user info
    ("https://gateway.example.test@evil.example.test", False),                        # the host a reader sees is not the host dialled
])
def test_the_gateway_url_is_https_or_this_machine_with_no_credentials_in_it(url, ok):
    if ok:
        assert send.check_url(url) == url.rstrip("/")
    else:
        with pytest.raises(send.SendError) as info:
            send.check_url(url)
        assert info.value.reason == "bad_url" and "pw" not in info.value.detail


def test_a_credential_comes_from_the_environment_then_from_env_local_and_only_its_one_name_is_asked_for(monkeypatch):
    import _paths
    monkeypatch.setattr(_paths, "_env_local_vars", {send.ENV_KEY: "  from-file  ", "OTHER": "x"})
    monkeypatch.delenv(send.ENV_KEY, raising=False)
    assert _REAL_ENV_VALUE(send.ENV_KEY) == "from-file"                          # .env.local, stripped
    monkeypatch.setenv(send.ENV_KEY, "  from-env  ")
    assert _REAL_ENV_VALUE(send.ENV_KEY) == "from-env"                           # the environment wins, stripped
    assert _REAL_ENV_VALUE("SET_NOWHERE_AT_ALL") == ""

    class OneNameOnly(dict):
        """The store holds every secret on the box (guard-724): it may be asked for one name, never walked or printed."""
        def __iter__(self):
            raise AssertionError("the store was walked")
        items = keys = values = __repr__ = __str__ = lambda self: (_ for _ in ()).throw(AssertionError("the store was read whole"))
    monkeypatch.delenv(send.ENV_KEY, raising=False)
    monkeypatch.setattr(_paths, "_env_local_vars", OneNameOnly({send.ENV_KEY: "v"}))
    assert _REAL_ENV_VALUE(send.ENV_KEY) == "v" and _REAL_ENV_VALUE("SET_NOWHERE_AT_ALL") == ""
    monkeypatch.delattr(_paths, "_env_local_vars")                               # a store that cannot be read is no credential
    assert _REAL_ENV_VALUE(send.ENV_KEY) == ""


# --------------------------------------------------------------------- the real transport --
def responder_for(gateway):
    """A Loopback responder that answers with the fake gateway's own answers."""
    def respond(path, headers, body):
        status, payload = gateway(f"http://127.0.0.1{path}", headers, body, 0)
        return status, {"content-type": "application/json"}, payload
    return respond


def test_the_real_transport_posts_json_with_the_key_header_to_the_endpoint_path():
    server = Loopback(responder_for(FakeGateway()))
    try:
        record = good_record()
        reply = send.gateway_post("preview", server.url, KEY, [record])                    # no transport injected: the real one
        assert reply.error is None and reply.status == 200 and reply.data["preview"] is True
        got = server.requests[0]
        assert got["path"] == "/v1/mycelium/preview" and got["headers"]["x-api-key"] == KEY
        assert got["headers"]["content-type"] == "application/json"
        assert json.loads(got["body"]) == {"records": [record], "channel": "generalized"}
        full = send.parse_preview(reply, [record])
        assert full.tier == "selective" and full.accepted == [record["signature"]]
    finally:
        server.close()


def test_the_real_transport_reads_an_error_status_as_a_status_and_a_code():
    server = Loopback(lambda path, headers, body: (403, {}, json.dumps({"error": "tier_private"}).encode()))
    try:
        reply = send.gateway_post("preview", server.url, KEY, [good_record()])
        assert (reply.status, reply.error) == (403, "tier_private")
        with pytest.raises(send.TierPrivate):
            send.parse_preview(reply, [good_record()])
    finally:
        server.close()


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirect_is_never_followed_so_the_key_goes_to_the_first_host_only(code):
    """301/302/303 are the codes a stock opener FOLLOWS for a POST (as a GET that keeps the key header), so they are
    the ones that prove the handler; 307/308 are refused by a stock opener too and only show the status is read as such."""
    sink = Loopback(lambda path, headers, body: (200, {}, b'{"ok": true}'))
    hop = Loopback(lambda path, headers, body: (code, {"Location": sink.url + path}, b""))
    try:
        reply = send.gateway_post("preview", hop.url, KEY, [good_record()])
        assert reply.error == "redirect_refused" and reply.status == code
        assert len(hop.requests) == 1 and sink.requests == []
    finally:
        hop.close()
        sink.close()


def test_a_response_larger_than_the_cap_is_refused_not_buffered(monkeypatch):
    monkeypatch.setattr(send, "MAX_RESPONSE", 64)
    server = Loopback(lambda path, headers, body: (200, {}, b"x" * 200))
    try:
        reply = send.gateway_post("preview", server.url, KEY, [good_record()])
        assert reply.error == "transport:response_too_large"
    finally:
        server.close()


def test_a_gateway_that_stalls_costs_one_timeout_and_the_run_does_not_hang():
    def slow(path, headers, body):
        time.sleep(2)
        return 200, {}, b'{"ok": true}'
    server = Loopback(slow)
    try:
        started = time.monotonic()
        reply = send.gateway_post("preview", server.url, KEY, [good_record()], timeout=0.3)
        assert reply.status == 0 and reply.data is None and reply.error.startswith("transport:")
        assert time.monotonic() - started < 1.8
    finally:
        server.close()


def test_a_gateway_that_refuses_the_connection_is_a_transport_failure_that_names_no_address():
    server = Loopback(lambda path, headers, body: (200, {}, b"{}"))
    url = server.url
    server.close()                                                                      # nothing listens there now
    reply = send.gateway_post("preview", url, KEY, [good_record()])
    assert reply.status == 0 and reply.data is None and reply.error == "transport:URLError"
    assert url not in repr(reply) and url.rsplit(":", 1)[1] not in repr(reply)


def test_a_proxy_named_in_the_environment_never_sees_this_machines_traffic(monkeypatch):
    for var in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")             # a dead address: a request that went through it would fail
    for var in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(var, raising=False)
    server = Loopback(lambda path, headers, body: (200, {}, b'{"ok": true}'))
    try:
        reply = send.gateway_post("preview", server.url, KEY, [good_record()])
        assert reply.status == 200 and len(server.requests) == 1
    finally:
        server.close()


def test_under_pytest_the_real_transport_refuses_every_host_that_is_not_this_machine():
    with pytest.raises(send.TransportError, match="pytest_non_loopback"):
        send.urllib_transport(ENDPOINT_PREVIEW, {}, b"{}", 1)
    assert send.gateway_post("preview", URL, KEY, [good_record()]).error == "transport:pytest_non_loopback"
    assert send.is_loopback("127.0.0.1") and send.is_loopback("::1") and send.is_loopback("localhost")
    assert send.is_loopback("[::1]") and send.is_loopback("LocalHost")                  # a bracketed or upper-cased host is the same machine
    assert not send.is_loopback("gateway.example.test") and not send.is_loopback("10.0.0.5") and not send.is_loopback("")


def test_the_default_transport_is_the_real_one_and_is_looked_up_when_a_request_is_made(monkeypatch):
    assert send.DEFAULT_TRANSPORT is send.urllib_transport
    t = spy()
    monkeypatch.setattr(send, "DEFAULT_TRANSPORT", t)
    send.gateway_post("preview", URL, KEY, [good_record()])
    assert len(t.calls) == 1


# ---------------------------------------------------------------------- no other network code --
FORBIDDEN = {"urllib", "http", "socket", "requests", "ssl", "smtplib", "ftplib", "boto3", "aiohttp", "httpx",
             "asyncio", "email", "xmlrpc", "telnetlib"}


def _imports(module):
    tree = ast.parse((SCRIPTS / module).read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_the_send_module_is_the_only_one_of_the_lane_with_network_imports():
    assert "urllib" in _imports("commons_send.py")                              # the positive control: the reader sees it here
    assert not (_imports("commons_send.py") & (FORBIDDEN - {"urllib"}))
    for module in ("commons_lane.py", "commons_screen.py"):
        assert not (_imports(module) & FORBIDDEN), module


def test_nothing_in_the_framework_imports_the_send_module_but_its_own_tests_and_wrapper():
    importers = []
    for path in sorted(SCRIPTS.glob("*.py")):
        if path.name == "commons_send.py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            if any(n.split(".")[0] == "commons_send" for n in names):
                importers.append(path.name)
    assert importers == []
    assert "commons_send.py" in (SCRIPTS / "commons-lane.sh").read_text(encoding="utf-8")


def test_the_wrapper_routes_send_to_the_send_module_and_everything_else_to_the_lane():
    text = (SCRIPTS / "commons-lane.sh").read_text(encoding="utf-8")
    assert 'send) shift; exec python3 "$SCRIPT_DIR_NATIVE/commons_send.py" "$@"' in text
    assert '*) exec python3 "$SCRIPT_DIR_NATIVE/commons_lane.py" "$@"' in text
    r = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / "commons_send.py"), "--help"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "--preview-only" in r.stdout and "--dry-run" in r.stdout


# ------------------------------------------------------------------------------- status --
def test_status_shows_what_was_sent_today_the_cap_and_the_last_gateway_tier(queued):
    st = lane.status(queued.world)
    assert st["sent_today"] == 0 and st["last_send"] is None and st["last_tier"] is None and st["daily_cap"] == 20
    queued.run()
    st = lane.status(queued.world)
    assert st["sent_today"] == 2 and st["contributed"] == 2 and st["screened"] == 0
    assert st["last_send"] == NOW and st["last_tier"] == "selective"
    lane._print_status(st)
    assert "sent today: 2 of 20" in queued.capsys.readouterr().out


def test_status_reports_the_latest_send_by_its_time_not_the_latest_row_and_not_the_row_position(queued, world):
    lane._print_status(lane.status(world))
    assert "last send: never" in queued.capsys.readouterr().out
    queued.run()
    queued.add("reasoning-bank", numbered_rb(5))
    queued.queue("2026-11-13T10:00:00.000001")                       # a row written after the send that is not a send
    assert lane.status(world)["last_send"] == NOW
    append_row(world, {"ts": "2026-11-13T08:00:00.000001", "op": "send", "tier": "public"})      # appended later, happened earlier
    st = lane.status(world)
    assert st["last_send"] == NOW and st["last_tier"] == "selective"
    append_row(world, {"ts": "2026-11-13T09:30:00.000001", "op": "send", "tier": "public"})
    st = lane.status(world)
    assert st["last_send"] == "2026-11-13T09:30:00.000001" and st["last_tier"] == "public"


def test_ledger_state_answers_from_the_rows_it_is_handed_without_reading_the_ledger(world):
    rows = [{"ts": T1, "op": "entry", "key": "reasoning-bank:rb-1", "status": "screened"}]
    latest, last, baseline = lane.ledger_state(world, rows=rows)
    assert set(latest) == {"reasoning-bank:rb-1"} and latest["reasoning-bank:rb-1"]["status"] == "screened"
    assert lane.read_rows(world) == []                                           # no ledger exists: the rows came from the caller


def test_json_mode_prints_the_summary_and_never_a_lesson(queued):
    rc, out, err = queued.run("--json")
    data = json.loads(out)
    assert rc == 0 and data["contributed"] == 2 and data["tier"] == "selective" and data["mode"] == "send"
    assert "reading it back" not in out and KEY not in out


@pytest.mark.parametrize("outcome,extra", [("nothing_queued", {}), ("off", {"dial": "private"}), ("cap_reached", {"cap": 1, "sent_today": 1}),
                                           ("tier_private", {"tier": "private"}), ("locked", {})])
def test_every_early_stop_prints_one_json_document_naming_its_outcome(lab, monkeypatch, outcome, extra):
    if outcome != "nothing_queued":
        lab.add("reasoning-bank", ops_rb())
        lab.queue()
    if outcome == "off":
        monkeypatch.setattr(lane, "egress_verdict", lambda: ("deny", "private"))
    elif outcome == "cap_reached":
        write_config(lab.world, "daily_cap: 1\n")
        assert lab.run()[0] == 0                                                 # the one lesson the cap allows today
        lab.add("reasoning-bank", numbered_rb(2))
        lab.queue(T2)
    elif outcome == "tier_private":
        lab.gw.tier = "private"
    elif outcome == "locked":
        (lab.world / "commons-lane-ledger.send.lock").write_text("someone-else", encoding="utf-8")
    rc, out, err = lab.run("--json")
    data = json.loads(out)
    assert rc == 0 and data["outcome"] == outcome and data["mode"] == "send" and err == ""
    assert all(data[k] == v for k, v in extra.items()) and KEY not in out
