"""Pin: on Zak Code the loop driver runs the critic and the judge itself, through POST /complete.

The critic and the judge read files and write one file, with no tool. When a Zak Code server serves
the workspace (a fresh `.served` marker), the driver sends their text to the server's /complete with a
JSON schema, writes findings.json / verdict.json from the answer and goes on in the same Stop-hook
call, so the parent spawns only the research step. With no marker, a stale one, or a failed call it
asks for the spawn, as before.
"""
from __future__ import annotations

import importlib.util
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "aspirations-driver.py"


def _load():
    spec = importlib.util.spec_from_file_location("aspirations_driver_complete", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DRIVER = _load()


class _Server:
    """A stand-in for Zak Code's /complete: answers the critic and the judge by their schema."""

    def __init__(self, judge_score=5, status=200):
        self.calls = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.calls.append((self.path, body, self.headers.get("Authorization")))
                if status != 200:
                    self.send_response(status)
                    self.end_headers()
                    return
                if "score" in body["schema"]["properties"]:
                    data = {"score": judge_score, "pass": judge_score >= 4, "issues": []}
                else:
                    data = {"topic": "t", "facts": ["a merged fact", "another", "a third"]}
                out = json.dumps({"data": data, "text": json.dumps(data)}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def close(self):
        self.httpd.shutdown()


def _setup(tmp_path, monkeypatch, **extra) -> Path:
    agent_dir = tmp_path / "agents" / "a1"
    session = agent_dir / "session"
    session.mkdir(parents=True)
    state = {"goals": [{"id": "g-1", "topic": "first topic"}, {"id": "g-2", "topic": "second topic"}],
             "n": 2, **extra}
    (session / "driver-state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setenv("HOOK_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("HOOK_AGENT", "a1")
    monkeypatch.delenv("ZAKCODE_AUTH_TOKEN", raising=False)
    return tmp_path


def _served(ws: Path, url: str, age: float = 0.0) -> None:
    marker = ws / ".served"
    marker.write_text(json.dumps({"pid": os.getpid(), "session": "s", "since": 0, "url": url}), encoding="utf-8")
    if age:
        t = time.time() - age
        os.utime(marker, (t, t))


def _researched(ws: Path, n: int = 2) -> None:
    for k in range(1, n + 1):
        (ws / f"findings_{k}.json").write_text(json.dumps({"facts": [f"fact {k}"]}), encoding="utf-8")


def _step(capsys) -> str:
    assert DRIVER.main() == 0
    return json.loads(capsys.readouterr().out)["reason"]


def _state(ws: Path) -> dict:
    return json.loads((ws / "agents" / "a1" / "session" / "driver-state.json").read_text(encoding="utf-8"))


def test_critic_and_judge_run_inline_and_the_next_goal_is_spawned(tmp_path, monkeypatch, capsys):
    ws = _setup(tmp_path, monkeypatch, critic_model="m-critic", judge_model="m-judge")
    srv = _Server(judge_score=5)
    try:
        _served(ws, srv.url)
        monkeypatch.setenv("ZAKCODE_AUTH_TOKEN", "tok")
        assert "execute" in _step(capsys)  # g-1 research is still a spawn
        _researched(ws)
        reason = _step(capsys)  # critic + judge inline, g-1 encoded, g-2 research asked for
    finally:
        srv.close()
    assert "goal 2/2" in reason and "execute" in reason
    assert [c[0] for c in srv.calls] == ["/complete", "/complete"]
    (_, critic, auth), (_, judge, _) = srv.calls
    assert auth == "Bearer tok"
    assert critic["model"] == "m-critic" and judge["model"] == "m-judge"
    assert "fact 1" in critic["prompt"] and "fact 2" in critic["prompt"]  # the attempts are inlined
    assert "a merged fact" in judge["prompt"]  # the judge scores what the critic wrote
    st = _state(ws)
    assert st["encoded"] == ["g-1"] and st["cursor"] == 1 and st["pending"] == "execute"
    journal = (ws / "agents" / "a1" / "session" / "driver-journal.jsonl").read_text(encoding="utf-8")
    assert "complete" in journal  # the verdict says it came from /complete


def test_a_failing_judge_score_redoes_the_goal(tmp_path, monkeypatch, capsys):
    ws = _setup(tmp_path, monkeypatch)
    srv = _Server(judge_score=2)
    try:
        _served(ws, srv.url)
        _step(capsys)
        _researched(ws)
        reason = _step(capsys)
    finally:
        srv.close()
    assert "goal 1/2" in reason and "REDO" in reason
    assert _state(ws)["retries"] == 1


def test_no_marker_asks_for_the_critic_spawn(tmp_path, monkeypatch, capsys):
    ws = _setup(tmp_path, monkeypatch)
    _step(capsys)
    _researched(ws)
    assert "SYNTHESIS" in _step(capsys)


def test_a_stale_marker_asks_for_the_critic_spawn(tmp_path, monkeypatch, capsys):
    ws = _setup(tmp_path, monkeypatch)
    srv = _Server()
    try:
        _served(ws, srv.url, age=DRIVER.SERVED_STALE_S + 5)
        _step(capsys)
        _researched(ws)
        reason = _step(capsys)
    finally:
        srv.close()
    assert "SYNTHESIS" in reason and srv.calls == []


def test_a_server_error_asks_for_the_critic_spawn(tmp_path, monkeypatch, capsys):
    ws = _setup(tmp_path, monkeypatch)
    srv = _Server(status=502)
    try:
        _served(ws, srv.url)
        _step(capsys)
        _researched(ws)
        reason = _step(capsys)
    finally:
        srv.close()
    assert "SYNTHESIS" in reason and len(srv.calls) == 1


def test_the_judge_falls_back_when_too_little_hook_time_is_left(tmp_path, monkeypatch, capsys):
    ws = _setup(tmp_path, monkeypatch)
    srv = _Server()
    real = DRIVER._complete

    def slow(*a, **k):  # the critic call takes the whole budget
        out = real(*a, **k)
        monkeypatch.setattr(DRIVER.time, "monotonic", lambda: 1e9)
        return out

    try:
        _served(ws, srv.url)
        _step(capsys)
        _researched(ws)
        monkeypatch.setattr(DRIVER, "_complete", slow)
        reason = _step(capsys)
    finally:
        srv.close()
    assert "VERIFY" in reason and len(srv.calls) == 1
    assert (ws / "findings.json").exists()
