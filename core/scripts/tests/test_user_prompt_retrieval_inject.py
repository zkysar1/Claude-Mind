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
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _runtime_bash import bash_cmd  # noqa: E402  guard-580: never bare "bash"
import _owner_prompt  # noqa: E402
import _proc_tree  # noqa: E402
from _typed_prompt import PERSON, row  # noqa: E402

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


def test_a_memo_that_names_no_agent_is_not_heard(tmp_path):
    """A binding-less session is known only by its resolved-agent memo. A name there with no
    agents/<name>/local-paths.conf is a torn or stale memo and is ignored (g-378-18880); the agent's
    own name is still heard (positive control)."""
    sid = "hook-test-sid-0007"
    env = _binding_tree(tmp_path, sid, "assistant", "assistant")
    shutil.rmtree(tmp_path / "agents" / "tau" / "sessions" / sid)
    memo = tmp_path / "core" / "logs" / "bash-inject-resolved" / sid
    memo.parent.mkdir(parents=True)
    memo.write_text("tauu", encoding="utf-8")
    assert _run_env(sid, env).stdout.strip() == ""
    memo.write_text("tau", encoding="utf-8")
    assert json.loads(_run_env(sid, env).stdout) == {"dryrun": True, "agent": "tau", "mode": "assistant"}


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


def test_an_owner_message_is_recorded_in_its_own_session_in_every_mode(tmp_path):
    """P7 review B3 (2026-12-01): what the owner types into a session that runs the loop is
    recorded in that session's own log, and the notice names the record it wrote, so a goal
    filed for the message can cite prompt:<id>. Since 2026-12-26 a session the owner is talking
    to is recorded too, where the add path looks for the words a goal quotes; it gets the
    pre-pass and no notice, because it has nothing to cite. Nothing else is recorded."""
    sid = "hook-test-sid-0004"
    env = _binding_tree(tmp_path, sid, "autonomous", "autonomous")
    pid = _owner_prompt_notice(_run_env(sid, env))
    log = tmp_path / "agents" / "tau" / "sessions" / sid / "owner-prompts.jsonl"
    (rec,) = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert rec["id"] == pid
    assert rec["text"] == "a substantive domain question long enough to pass every text gate"
    # a session the owner is talking to gets the pre-pass, no notice, and its own record
    for n, mode in enumerate(("assistant", "reader")):
        sid2 = f"hook-test-sid-005{n}"
        env2 = _binding_tree(tmp_path, sid2, mode, "autonomous")
        out = _run_env(sid2, env2).stdout
        assert json.loads(out)["dryrun"] is True and "prompt:" not in out
        (rec2,) = [json.loads(ln) for ln in (tmp_path / "agents" / "tau" / "sessions" / sid2
                                             / "owner-prompts.jsonl").read_text(
                                                 encoding="utf-8").splitlines() if ln.strip()]
        assert rec2["text"] == rec["text"]
    # a perception frame is the vessel reporting, never the owner: no record, no notice
    r = subprocess.run(bash_cmd(SCRIPT), input=json.dumps(_payload(
        "[perception — from your vessel, not from a person] envelope=e1 the world moved", sid=sid)),
        capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode != 2 and r.stdout.strip() == ""
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1


def _paste(text, n=1):
    """What the user pastes, as the host hands it to this hook: between two lines of its own (hooks
    reference, "UserPromptSubmit input"; read 2026-12-27)."""
    return f'<pasted_content id="{n}">\n{text}\n</pasted_content id="{n}">'


ASK = "please look at the garden gate, it squeaks and needs to be oiled"


def test_what_the_owner_pastes_is_recorded_without_the_hosts_frame(tmp_path):
    """2026-12-27: the frame's "<" made a pasted message read as machine text, so the first owner
    request filed on the new door proved nothing and was parked. Only this frame comes off. What a
    person pastes may open with "<" or "/" and be of any length, and what they type after it counts.
    A line that an operator's script types can come framed as a paste too, and is still no person's."""
    page, log_text = "<p>the gate squeaks again</p>", "/var/log/gate: a line of the log " * 600
    recorded = {
        _paste(ASK): ASK,
        f"see this:\n{_paste(ASK)}\nthanks": f"see this: {ASK} thanks",
        _paste(ASK, 1) + "\n" + _paste("and the back door as well", 2): f"{ASK} and the back door as well",
        '<pasted_content id="1" path="/tmp/paste-1.txt">\n' + ASK + "\n</pasted_content>": ASK,
        _paste(page): page,
        _paste(log_text) + ASK: log_text + ASK,
    }
    refused = (_paste("too short to tie a goal"), _paste(f"[operator relaunch 2026-12-27] {ASK}"),
               f'<cross-session-message from="s2">{_paste(ASK)}</cross-session-message>')
    for n, prompt in enumerate([*recorded, *refused]):
        sid = f"hook-test-sid-006{n}"
        env = _binding_tree(tmp_path, sid, "assistant", "assistant")
        r = subprocess.run(bash_cmd(SCRIPT), input=json.dumps(_payload(prompt, sid=sid)),
                           capture_output=True, text=True, timeout=60, env=env)
        assert r.returncode == 0, prompt
        log = tmp_path / "agents" / "tau" / "sessions" / sid / "owner-prompts.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        assert [json.loads(ln)["text"] for ln in lines] == (
            [recorded[prompt]] if prompt in recorded else []), prompt[:80]


def test_a_message_proves_an_ask_once_the_transcript_says_a_person_sent_it(tmp_path):
    """The seam, hook to add path: the payload does not say who sent a message, so the record names
    the transcript and its length, and the row the app writes there next decides."""
    goal = {"title": "Oil the garden gate", "description": f"Owner: {ASK}"}
    for sid, origin, proven in (("hook-test-sid-0070", PERSON, True), ("hook-test-sid-0071", None, False)):
        env = _binding_tree(tmp_path, sid, "assistant", "assistant")
        transcript = tmp_path / f"{sid}.jsonl"
        transcript.write_text(row("the session's own earlier wakeup", origin=None), encoding="utf-8")
        r = subprocess.run(bash_cmd(SCRIPT), capture_output=True, text=True, timeout=60, env=env,
                           input=json.dumps(_payload(_paste(ASK), sid=sid, transcript_path=str(transcript))))
        assert r.returncode == 0
        log_dir = tmp_path / "agents" / "tau" / "sessions" / sid
        rec = json.loads((log_dir / "owner-prompts.jsonl").read_text(encoding="utf-8"))
        assert (rec["transcript"], rec["size"]) == (str(transcript), transcript.stat().st_size)
        assert not _owner_prompt.quotes_any(log_dir, goal)      # the row is not there yet
        with open(transcript, "a", encoding="utf-8") as f:
            f.write(row(_paste(ASK), origin=origin))
        assert _owner_prompt.quotes_any(log_dir, goal) is proven, sid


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
    """SOURCE PIN of the budget and of the call shape that enforces it.

    Band 30-60 s (g-378-18788). The floor is the measurement: on one fleet box every
    one of 40 `retrieval-failed` firings was a /v1/retrieve the daemon answered
    200 in 5.0-23.8 s, and one cold Windows concept-index rebuild alone took
    24.4 s, so a budget back under 30 s re-creates those failures. The ceiling
    keeps the dead air before the model starts bounded.

    The call must go through run_with_tree_kill: a bare subprocess.run bounds
    nothing on Windows (guard-4375), which is how the old 5 s budget turned into
    the settings-grant kill the owner saw ("timed out after 25s").
    """
    src = SCRIPT.read_text(encoding="utf-8")
    m = re.search(r"^RETRIEVE_TIMEOUT_S\s*=\s*(\d+)", src, re.M)
    assert m, "the latency budget must be a named constant, not an inline literal"
    assert 30 <= int(m.group(1)) <= 60, "budget outside the measured-safe band"
    assert "timeout=budget_s" in src, "the budget must be the timeout in force"
    assert re.search(r"run_with_tree_kill\(\s*subprocess\.run,", src), \
        "the retrieval must run through run_with_tree_kill (guard-4375)"
    assert not re.search(r"subprocess\.run\(", src), \
        "a bare subprocess.run call does not bound the retrieval on Windows"


def _hook_grants(doc):
    """Every `timeout` on a hook entry whose command runs this script, at any depth."""
    if isinstance(doc, dict):
        if SCRIPT.name in str(doc.get("command", "")) and "timeout" in doc:
            yield doc["timeout"]
        for v in doc.values():
            yield from _hook_grants(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from _hook_grants(v)


def test_settings_timeout_covers_the_budget():
    """ORDERING PIN (). Claude Code kills the hook at its settings grant
    and discards everything it printed. The grant must cover the stdin bound, the
    retrieval budget, the Windows reap grace and ~15 s of startup (bash, python,
    imports), or the notice the hook prints for a slow retrieval never arrives.
    Both copies are pinned: settings-hooks-required.json is the floor
    deployment_migrate.py raises downstream settings to."""
    src = SCRIPT.read_text(encoding="utf-8")
    budget = int(re.search(r"^RETRIEVE_TIMEOUT_S\s*=\s*(\d+)", src, re.M).group(1))
    stdin_bound = int(re.search(r"hook_stdin_read stdin_payload (\d+)", src).group(1))
    need = stdin_bound + budget + _proc_tree._REAP_GRACE_S + 15
    root = Path(__file__).resolve().parents[3]
    for rel in (".claude/settings.json", "core/config/settings-hooks-required.json"):
        grants = list(_hook_grants(json.loads((root / rel).read_text(encoding="utf-8"))))
        assert len(grants) == 1, "%s: expected one grant for the hook, found %r" % (rel, grants)
        assert grants[0] >= need, "%s grants %s s; the hook needs %s s" % (rel, grants[0], need)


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


# --- slow and failed retrievals () ---------------------------------
#
# These run the REAL retrieval call against a stand-in for retrieve.sh
# (MIND_PROMPT_HOOK_RETRIEVE_SCRIPT) with a short budget
# (MIND_PROMPT_HOOK_RETRIEVE_TIMEOUT_S, which can only shorten it).

def _slow_retrieval_env(tmp_path, sid, script_body, budget="2"):
    env = _assistant_tree(tmp_path, sid)
    env.pop("MIND_PROMPT_HOOK_FAKE_RETRIEVAL", None)   # the real call, not the seam
    fake = tmp_path / "fake-retrieve.sh"
    fake.write_text("#!/usr/bin/env bash\n" + script_body, encoding="utf-8")
    env["MIND_PROMPT_HOOK_RETRIEVE_SCRIPT"] = str(fake)
    env["MIND_PROMPT_HOOK_RETRIEVE_TIMEOUT_S"] = budget
    return env


def test_a_slow_retrieval_ends_at_the_budget_and_injects_a_notice(tmp_path):
    """The budget holds, and a retrieval that runs out of time is NOT silent: the
    model is told it has no Tier-1 context and how to get it. The stand-in sleeps
    past the budget and leaves a grandchild holding the pipes, the shape that made
    subprocess.run overrun its timeout on Windows (guard-4375)."""
    sid = "slow-sid-0001"
    env = _slow_retrieval_env(tmp_path, sid, "sleep 15 &\nsleep 15\n")
    t0 = time.monotonic()
    r = _run_env(sid, env)
    took = time.monotonic() - t0
    assert r.returncode == 0
    assert took < 10, "the 2 s budget did not bound the retrieval (%.1f s)" % took
    ctx = _ctx(r)
    assert ctx.startswith("[auto-retrieval pre-pass] DID NOT COMPLETE"), ctx
    assert "(timeout after " in ctx and "retrieve.sh --category" in ctx, ctx
    (rec,) = _fire_records(tmp_path)
    assert (rec["outcome"], rec["fail"]) == ("retrieval-failed", "timeout")
    assert 1500 <= rec["elapsed_ms"] < 10000, rec
    assert rec["bytes_injected"] == len(ctx.encode("utf-8"))


def test_the_retrieval_never_spawns_the_daemon_and_bounds_its_client(tmp_path):
    """RT_NO_AUTOSPAWN=1: on Windows a daemon started inside the job that a timeout
    terminates would die with it. RT_CURL_TIMEOUT follows the budget, so a curl
    orphaned by a POSIX timeout ends with it. The seam only SHORTENS the budget:
    999 is clamped to RETRIEVE_TIMEOUT_S."""
    src = SCRIPT.read_text(encoding="utf-8")
    budget = int(re.search(r"^RETRIEVE_TIMEOUT_S\s*=\s*(\d+)", src, re.M).group(1))
    seen = tmp_path / "seen-env.txt"
    canned = tmp_path / "canned.json"
    canned.write_text(FAKE, encoding="utf-8")
    body = ("echo \"$RT_NO_AUTOSPAWN|$RT_CURL_TIMEOUT|$MIND_RETRIEVAL_AUTO\" > '%s'\n"
            "cat '%s'\n" % (seen.as_posix(), canned.as_posix()))
    for asked, want in (("7", "1|7|1"), ("999", "1|%d|1" % budget)):
        sid = "env-sid-%s" % asked
        ctx = _ctx(_run_env(sid, _slow_retrieval_env(tmp_path, sid, body, budget=asked)))
        assert seen.read_text(encoding="utf-8").strip() == want
        assert "system/alpha" in ctx          # the stand-in's JSON was injected
    recs = _fire_records(tmp_path)
    assert [x["outcome"] for x in recs] == ["index", "index"]
    assert all(isinstance(x["elapsed_ms"], int) for x in recs), recs


def test_unusable_retrieval_output_is_named_in_the_notice(tmp_path):
    """A retrieval that ends without usable JSON says why, instead of going silent."""
    cases = (("bad-sid-0001", "echo 'no json here'\nexit 7\n", "rc=7"),
             ("bad-sid-0002", "exit 0\n", "empty output"),
             ("bad-sid-0003", "echo 'not json'\n", "unparseable output"))
    for sid, body, why in cases:
        ctx = _ctx(_run_env(sid, _slow_retrieval_env(tmp_path, sid, body, budget="10")))
        assert ctx.startswith("[auto-retrieval pre-pass] DID NOT COMPLETE"), ctx
        assert "(%s after " % why in ctx, ctx
    assert [x["fail"] for x in _fire_records(tmp_path)] == [c[2] for c in cases]


def test_every_id_expander_the_header_names_parses_id():
    """The header tells the reader how to expand an id it lists, and the assistant mode contract
    repeats the pointer. Each `<script>.sh --id` named there must be a script beside this hook that
    parses --id: both named `retrieve.sh --id` from the hook's first commit (f7409aa3a0) until
    2026-12-20, and retrieve.sh has no --id, so following them ended in
    'Error: --category is required.'"""
    texts = (SCRIPT.read_text(encoding="utf-8"),
             (SCRIPT.parent.parent / "config" / "modes" / "assistant.md").read_text(encoding="utf-8"))
    named = sorted({n for t in texts for n in re.findall(r"([\w-]+\.sh) --id\b", t)})
    assert named, "no `<script>.sh --id` pointer found: the pattern no longer reads the header"
    for name in named:
        src = SCRIPT.parent / name
        assert src.is_file(), name
        assert "--id" in src.read_text(encoding="utf-8"), "%s does not parse --id" % name
