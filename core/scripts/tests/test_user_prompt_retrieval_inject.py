"""test_user_prompt_retrieval_inject.py — skip-path pins for the
UserPromptSubmit auto-retrieval hook (2026-08-21).

The hook's danger surface is its EXIT CODE: on UserPromptSubmit, exit 2
BLOCKS AND ERASES the user's prompt. Every pin below therefore asserts
rc in (0, 1) — never 2 — alongside the skip behavior. The happy path
(binding + live daemon + index) is exercised manually and by real use;
these pins cover the hermetic skip lattice that must stay silent."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _runtime_bash import bash_cmd  # noqa: E402  guard-580: never bare "bash"

SCRIPT = Path(__file__).resolve().parent.parent / "user-prompt-retrieval-inject.sh"

# bash-agent-inject exports these into Bash tool calls only, never into a UserPromptSubmit hook
# (guard-1742); a run that inherits them tests a shape the host never produces.
_INJECTED_ENV = ("MIND_AGENT", "MIND_SID", "BODY_ROLE", "BODY_WM_PATH", "MIND_GOAL_ID")


def _payload(prompt, sid="s1", **extra):
    """A UserPromptSubmit input in the shape the host delivers: the common fields plus the typed text
    as `prompt` (hooks reference, "UserPromptSubmit input", https://code.claude.com/docs/en/hooks). The
    key set is the one read from a live claude 2.1.341 session in g-378-18174; the key this hook read
    before then, `user_input`, is not in it."""
    doc = {"session_id": sid, "prompt_id": "00000000-0000-4000-8000-000000000000",
           "transcript_path": "/tmp/x.jsonl", "cwd": "/tmp", "permission_mode": "default",
           "hook_event_name": "UserPromptSubmit", "prompt": prompt}
    doc.update(extra)
    return doc


def _run(payload):
    r = subprocess.run(bash_cmd(SCRIPT),
                       input=json.dumps(payload) if isinstance(payload, dict) else payload,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode != 2, "exit 2 on UserPromptSubmit erases the user's prompt"
    return r


def test_short_prompt_is_silent():
    r = _run(_payload("ok thanks"))
    assert r.stdout.strip() == ""
    assert r.returncode == 0


def test_ack_prompt_is_silent():
    r = _run(_payload("sounds good, go ahead and do it!"))
    assert r.stdout.strip() == ""


def test_slash_command_is_silent():
    r = _run(_payload("/encode-session please run this now"))
    assert r.stdout.strip() == ""


def test_expansion_typed_prompt_is_silent():
    r = _run(_payload("a long enough prompt that would otherwise pass the length gate",
                      expansion_type="slash_command", command_name="start"))
    assert r.stdout.strip() == ""


def test_unresolvable_binding_is_silent():
    r = _run(_payload("a substantive question about the architecture of the retrieval system",
                      sid="no-such-sid-anywhere-000"))
    assert r.stdout.strip() == ""
    assert r.returncode == 0


def test_garbage_payload_never_blocks():
    r = _run("this is not json at all {{{")
    assert r.stdout.strip() == ""
    assert r.returncode in (0, 1)


def test_empty_stdin_never_blocks():
    r = _run("")
    assert r.returncode in (0, 1)


def test_wakeup_sentinel_is_silent():
    """Loop-continuation sentinels are machine re-entry prompts, not questions
    (schedule-wakeup-correctness.md). Without this skip every deadman wakeup
    burned a junk retrieval (measured 2026-08-21)."""
    r = _run(_payload("<<autonomous-loop-dynamic>> resume the loop iteration"))
    assert r.stdout.strip() == ""


def _binding_tree(tmp_path, sid, binding_mode, file_mode):
    """Resolvable Phase-2.6 tree: the resolver cross-checks session_id AND
    agent fields against the on-disk layout AND requires local-paths.conf —
    a fixture missing any of the three resolves to None and a gate test
    passes at the wrong exit (vacuous; caught live 2026-08-21)."""
    adir = tmp_path / "agents" / "tau"
    (adir / "sessions" / sid).mkdir(parents=True)
    (adir / "session").mkdir(exist_ok=True)  # reentrant: the per-session dedup pin builds two SIDs under ONE agent tree (sharing the root is the whole point — separate roots would make that test vacuous)
    (adir / "local-paths.conf").write_text("# test\n", encoding="utf-8")
    (adir / "sessions" / sid / "binding.yaml").write_text(
        "agent: tau\nsession_id: %s\nmode: %s\n" % (sid, binding_mode),
        encoding="utf-8")
    (adir / "session" / "agent-mode").write_text(file_mode + "\n",
                                                encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _INJECTED_ENV}
    env["MIND_PROMPT_HOOK_ROOT"] = str(tmp_path)
    env["MIND_PROMPT_HOOK_DRYRUN"] = "1"
    return env


def _run_env(sid, env):
    r = subprocess.run(
        bash_cmd(SCRIPT),
        input=json.dumps(_payload("a substantive domain question long "
                                  "enough to pass every text gate", sid=sid)),
        capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode != 2, "exit 2 on UserPromptSubmit erases the user's prompt"
    return r


def _owner_prompt_notice(r):
    """The autonomous branch prints one thing: the P7 owner-prompt notice, never the
    dryrun marker or an index. Returns the prompt id the notice names."""
    out = json.loads(r.stdout)
    assert "dryrun" not in out, out
    ctx = out["hookSpecificOutput"]["additionalContext"]
    m = re.match(r"\[owner-prompt\] This message is recorded as prompt:(p-[0-9a-f]{12}) \(P7\)\.", ctx)
    assert m, ctx
    return m.group(1)


def test_autonomous_mode_session_gets_no_retrieval(tmp_path):
    """Binding mode autonomous → no retrieval injection: the loop retrieves for itself.
    DRYRUN seam makes the negative non-vacuous — were the gate absent, the
    dryrun marker would print. What does print is the P7 owner-prompt notice."""
    env = _binding_tree(tmp_path, "hook-test-sid-0001", "autonomous", "autonomous")
    r = _run_env("hook-test-sid-0001", env)
    assert _owner_prompt_notice(r)


def test_observer_binding_mode_overrides_agent_file(tmp_path):
    """Session-first ordering: an observer session (binding mode assistant)
    beside a RUNNING loop (agent-wide file autonomous) MUST still get the
    pre-pass — the agent file is only the binding-less fallback."""
    env = _binding_tree(tmp_path, "hook-test-sid-0002", "assistant", "autonomous")
    r = _run_env("hook-test-sid-0002", env)
    out = json.loads(r.stdout)
    assert out == {"dryrun": True, "agent": "tau", "mode": "assistant"}


def test_agent_file_fallback_gates_bindingless_autonomous(tmp_path):
    """A binding that carries no mode field falls back to the agent-wide
    file: file=autonomous → silent. (The memo-resolved binding-less path
    shares this fallback leg — same read, no per-session mode available.)"""
    sid = "hook-test-sid-0003"
    env = _binding_tree(tmp_path, sid, "autonomous", "autonomous")
    # strip the mode line from the binding so the fallback leg is exercised
    b = tmp_path / "agents" / "tau" / "sessions" / sid / "binding.yaml"
    b.write_text("agent: tau\nsession_id: %s\n" % sid, encoding="utf-8")
    r = _run_env(sid, env)
    assert _owner_prompt_notice(r)


def test_the_pre_fix_user_input_key_is_still_heard(tmp_path):
    """The key this hook read before . The host sends `prompt`, not this; a caller that
    still sends it must be heard, not silenced (`user_input` alone on stdin, no `prompt`)."""
    sid = "hook-test-sid-0006"
    env = _binding_tree(tmp_path, sid, "autonomous", "autonomous")
    legacy = {"session_id": sid,
              "user_input": "a substantive domain question long enough to pass every text gate"}
    r = subprocess.run(bash_cmd(SCRIPT), input=json.dumps(legacy), capture_output=True,
                       text=True, timeout=60, env=env)
    assert r.returncode != 2, "exit 2 on UserPromptSubmit erases the user's prompt"
    assert _owner_prompt_notice(r)


def test_an_owner_message_in_a_loop_session_is_recorded_for_a_prompt_cite(tmp_path):
    """P7 review B3 (2026-12-01): what the owner types into a session that runs the loop is
    recorded in that session's own log, and the notice names the record it wrote, so a goal
    filed for the message can cite prompt:<id>. Nothing else is recorded."""
    sid = "hook-test-sid-0004"
    env = _binding_tree(tmp_path, sid, "autonomous", "autonomous")
    pid = _owner_prompt_notice(_run_env(sid, env))
    log = tmp_path / "agents" / "tau" / "sessions" / sid / "owner-prompts.jsonl"
    (rec,) = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert rec["id"] == pid
    assert rec["text"] == "a substantive domain question long enough to pass every text gate"
    # an observer session gets the pre-pass and records nothing
    sid2 = "hook-test-sid-0005"
    env2 = _binding_tree(tmp_path, sid2, "assistant", "autonomous")
    assert json.loads(_run_env(sid2, env2).stdout)["dryrun"] is True
    assert not (tmp_path / "agents" / "tau" / "sessions" / sid2 / "owner-prompts.jsonl").exists()
    # a perception frame is the vessel reporting, never the owner: no record, no notice
    r = subprocess.run(bash_cmd(SCRIPT), input=json.dumps(_payload(
        "[perception — from your vessel, not from a person] envelope=e1 the world moved", sid=sid)),
        capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode != 2 and r.stdout.strip() == ""
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1


# --- session dedup + latency budget ( outcomes 2 and 3) -------------
#
# These use MIND_PROMPT_HOOK_FAKE_RETRIEVAL, a seam in the same family as
# MIND_PROMPT_HOOK_DRYRUN: it supplies the retrieval JSON directly. Without
# it a dedup pin needs a live daemon AND a stable corpus, which makes it an
# integration test that cannot actually pin the branch.

FAKE = json.dumps({
    "meta": {"embedding_channel": "test"},
    "tree_nodes": [{"key": "system/alpha", "summary": "first node"},
                   {"key": "system/beta", "summary": "second node"}],
    "reasoning_bank": [{"id": "rb-1", "title": "a lesson"}],
    "guardrails": [],
    "framework_rules": [],
})


def _assistant_tree(tmp_path, sid):
    env = _binding_tree(tmp_path, sid, "assistant", "assistant")
    env.pop("MIND_PROMPT_HOOK_DRYRUN", None)   # we want the real inject path
    env["MIND_PROMPT_HOOK_FAKE_RETRIEVAL"] = FAKE
    return env


def _ctx(r):
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


def test_first_injection_carries_the_index(tmp_path):
    """Positive control for every dedup pin below. Without it a suppression
    test cannot distinguish 'deduped' from 'never injected anything'."""
    env = _assistant_tree(tmp_path, "dedup-sid-0001")
    ctx = _ctx(_run_env("dedup-sid-0001", env))
    assert "system/alpha" in ctx and "system/beta" in ctx and "rb-1" in ctx


def test_identical_hits_are_not_re_injected_in_the_same_session(tmp_path):
    """Outcome 3. The second identical message must not repeat the index."""
    sid = "dedup-sid-0002"
    env = _assistant_tree(tmp_path, sid)
    first = _ctx(_run_env(sid, env))
    second = _ctx(_run_env(sid, env))
    assert first != second
    assert "already injected earlier this session" in second
    # The bulk is gone: no summaries/titles are repeated...
    assert "first node" not in second and "a lesson" not in second
    # ...but the POINTER survives. Silence here would read to the model as
    # "nothing matched", which is the opposite of the truth.
    assert "system/alpha" in second and "rb-1" in second


def test_dedup_is_per_session_not_global(tmp_path):
    """A different SID must get the full index — the state is session-scoped,
    and a global suppression would blind every later session on this box."""
    env_a = _assistant_tree(tmp_path, "dedup-sid-0003")
    _run_env("dedup-sid-0003", env_a)
    env_b = _assistant_tree(tmp_path, "dedup-sid-0004")
    ctx = _ctx(_run_env("dedup-sid-0004", env_b))
    assert "first node" in ctx


def test_partially_seen_hits_inject_only_the_new_ones(tmp_path):
    """Filter BEFORE cap: a session that saw some hits gets the rest, plus a
    count of what was withheld."""
    sid = "dedup-sid-0005"
    env = _assistant_tree(tmp_path, sid)
    seen = tmp_path / "agents" / "tau" / "sessions" / sid / "prompt-injected-hits.txt"
    seen.write_text("t:system/alpha\n", encoding="utf-8")
    ctx = _ctx(_run_env(sid, env))
    assert "second node" in ctx          # the unseen one is injected
    assert "first node" not in ctx       # the seen one is not
    assert "not repeated" in ctx or "already injected" in ctx


def test_dedup_failure_fails_OPEN_toward_injecting(tmp_path):
    """The load-bearing asymmetry: a broken state file must never SUPPRESS.
    Under-injecting silently disables the whole hook and is indistinguishable
    from 'no matches'; over-injecting only costs tokens."""
    sid = "dedup-sid-0006"
    env = _assistant_tree(tmp_path, sid)
    p = tmp_path / "agents" / "tau" / "sessions" / sid / "prompt-injected-hits.txt"
    p.mkdir(parents=True)     # a DIRECTORY where a file belongs -> read raises
    ctx = _ctx(_run_env(sid, env))
    assert "first node" in ctx and "rb-1" in ctx


def test_dedup_never_exits_2(tmp_path):
    """The hook's danger surface is unchanged by dedup: exit 2 erases the
    user's prompt, so the new branches must not introduce one."""
    sid = "dedup-sid-0007"
    env = _assistant_tree(tmp_path, sid)
    for _ in range(3):
        assert _run_env(sid, env).returncode != 2


def test_latency_budget_is_bounded_in_source():
    """Outcome 2's untested half.

    SOURCE PIN, AND WEAKER THAN A TIMING ASSERTION — labelled so rather than
    reported as if it measured anything. It pins the declared ceiling, not
    observed latency; a real timing test would need a deliberately-slow
    daemon and would be flaky on a loaded box. Measured on cc-08 2026-09-03,
    this script's exact invocation ran 957/1037/1575 ms, so 5s is ~3.2x the
    observed max while capping user-visible dead air.

    The regression this blocks is the one that was live until 2026-09-03:
    the ceiling silently sitting at 18s, where a pathological retrieval
    stalls the user's prompt for 18 seconds before the model even starts.
    """
    src = SCRIPT.read_text(encoding="utf-8")
    m = re.search(r"^RETRIEVE_TIMEOUT_S\s*=\s*(\d+)", src, re.M)
    assert m, "the latency budget must be a named constant, not an inline literal"
    assert 2 <= int(m.group(1)) <= 8, "budget outside the measured-safe band"
    assert "timeout=RETRIEVE_TIMEOUT_S" in src, "the constant must be the one in force"


# --- fire log () ---------------------------------------------------

def _fire_records(tmp_path):
    p = tmp_path / "core" / "logs" / "prompt-retrieval-fires.jsonl"
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip()]


def test_fire_log_records_each_injection(tmp_path):
    """Outcome 1: one record per firing, carrying timestamp, agent, mode, query
    length and bytes injected -- the fire rate is countable from one file."""
    env = _assistant_tree(tmp_path, "fire-sid-0001")
    ctx = _ctx(_run_env("fire-sid-0001", env))
    recs = _fire_records(tmp_path)
    assert len(recs) == 1
    r = recs[0]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", r["ts"])
    assert (r["agent"], r["mode"], r["outcome"]) == ("tau", "assistant", "index")
    assert r["sid"] == "fire-sid-0001" and r["query_len"] > 0
    assert r["bytes_injected"] == len(ctx.encode("utf-8"))
    # a second, all-repeat firing is its own record, not a silent no-op
    _run_env("fire-sid-0001", env)
    assert [x["outcome"] for x in _fire_records(tmp_path)] == ["index", "all-repeat"]


def test_fire_log_records_autonomous_skip_with_both_mode_readings(tmp_path):
    """The stale-binding miss (binding autonomous, agent-wide file assistant
    after a /stop) must be countable, so the skip carries BOTH readings. The
    DRYRUN seam is set, so an empty stdout proves the gate, not a crash."""
    env = _binding_tree(tmp_path, "fire-sid-0002", "autonomous", "assistant")
    pid = _owner_prompt_notice(_run_env("fire-sid-0002", env))
    (r,) = _fire_records(tmp_path)
    assert r["outcome"] == "skip-autonomous" and r["owner_prompt"] == pid
    assert (r["binding_mode"], r["agent_file_mode"]) == ("autonomous", "assistant")


def test_fire_log_is_bounded_at_write_time(tmp_path):
    """guard-583/guard-586: an append-only hook log needs a rotation policy in
    place before its first write. Seed past the cap; the append trims first."""
    src = SCRIPT.read_text(encoding="utf-8")
    cap = int(re.search(r"^_FIRE_LOG_ROTATE_BYTES\s*=\s*([\d_]+)", src, re.M)
              .group(1).replace("_", ""))
    keep = int(re.search(r"^_FIRE_LOG_KEEP_LINES\s*=\s*(\d+)", src, re.M).group(1))
    p = tmp_path / "core" / "logs" / "prompt-retrieval-fires.jsonl"
    p.parent.mkdir(parents=True)
    line = json.dumps({"ts": "2026-01-01T00:00:00", "pad": "x" * 200})
    n = cap // len(line) + keep + 10
    p.write_text((line + "\n") * n, encoding="utf-8")
    assert p.stat().st_size > cap        # positive control: the seed is over the cap
    _run_env("fire-sid-0003", _assistant_tree(tmp_path, "fire-sid-0003"))
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == keep + 1
    assert json.loads(lines[-1])["sid"] == "fire-sid-0003"


def test_fire_log_fault_never_changes_the_injection(tmp_path):
    """Fail-open: with core/logs unusable (a FILE where the dir belongs) the
    hook still injects exactly as before and never exits 2."""
    env = _assistant_tree(tmp_path, "fire-sid-0004")
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "logs").write_text("not a dir", encoding="utf-8")
    r = _run_env("fire-sid-0004", env)
    assert r.returncode == 0
    assert "system/alpha" in _ctx(r)
