"""The Python daemon client forwards the caller's session id (X-Mind-Sid), as the bash client does.

The daemon routes a worker Body's working memory by this header (ctx.paths.wm_path(sid)): with it a
read resolves the Body's fork, without it the agent-wide file. _runtime.sh rt_curl has always sent it
(`[ -n "${MIND_SID:-}" ] && -H "X-Mind-Sid: $MIND_SID"`); _rt.rt_call did not (guard-5909, rb-10082).
So on a worker Body a script that wrote its watermark through wm.py (the fork, via BODY_WM_PATH) and
read it back through _rt.wm_read (the agent-wide file) never saw its own write. On 2026-11-24 that
made guardrail-protocol-conflict-check post the same finding to the board 100 times in 2.25 h from
one Body.

The tests drive the public entry points (rt_call, and wm_read, the path the incident crossed) and read
the headers off the urllib Request the client really builds, so they pin the wire, not a helper.
"""
from __future__ import annotations

import importlib
import pathlib
import sys
import urllib.request

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "core" / "scripts"))

FAKE_SID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b"{}"


@pytest.fixture
def client(monkeypatch):
    """_rt with the transport replaced by a recorder: no daemon, no port file, no token read."""
    import _rt
    importlib.reload(_rt)
    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append([(k.lower(), v) for k, v in req.header_items()])
        return _Resp()

    monkeypatch.setattr(_rt, "_port", lambda: "65535")
    monkeypatch.setattr(_rt, "_api_token", lambda: "")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return _rt, sent


def _sid_values(headers):
    return [v for k, v in headers if k == "x-mind-sid"]


def test_sends_session_header_when_sid_set(client, monkeypatch):
    rt, sent = client
    monkeypatch.setenv("MIND_SID", FAKE_SID)
    rt.rt_call("GET", "/v1/anything")
    assert _sid_values(sent[-1]) == [FAKE_SID]


def test_omits_session_header_when_sid_unset(client, monkeypatch):
    rt, sent = client
    monkeypatch.delenv("MIND_SID", raising=False)
    rt.rt_call("GET", "/v1/anything")
    # Positive control: the recorder does see this request's other headers, so the
    # absence below is a measurement and not a blind capture.
    assert ("x-runtime-client", "python") in sent[-1]
    assert _sid_values(sent[-1]) == []


def test_omits_session_header_when_sid_empty(client, monkeypatch):
    # Parity with the bash client's `[ -n "${MIND_SID:-}" ]`: an empty value sends nothing.
    rt, sent = client
    monkeypatch.setenv("MIND_SID", "")
    rt.rt_call("GET", "/v1/anything")
    assert ("x-runtime-client", "python") in sent[-1]
    assert _sid_values(sent[-1]) == []


def test_explicit_header_wins_over_env(client, monkeypatch):
    # body_block_stamp passes the SID it means explicitly; the env must never override it.
    rt, sent = client
    monkeypatch.setenv("MIND_SID", FAKE_SID)
    rt.rt_call("POST", "/v1/anything", headers={"X-Mind-Sid": "explicit-sid"})
    assert _sid_values(sent[-1]) == ["explicit-sid"]


def test_wm_read_carries_session_header(client, monkeypatch):
    # The incident's path: a cadence script reads its watermark slot through _rt.wm_read.
    rt, sent = client
    monkeypatch.setenv("MIND_SID", FAKE_SID)
    rt.wm_read(slot="last_guardrail_conflict_check", as_json=True)
    assert _sid_values(sent[-1]) == [FAKE_SID]
