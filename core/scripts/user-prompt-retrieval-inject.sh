#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-prompt latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# user-prompt-retrieval-inject.sh — UserPromptSubmit hook: automatic retrieval
# pre-pass on every substantive user message (2026-08-21, owner-directed).
#
# WHY: assistant mode structurally under-retrieved — measured 271 of 56,605
# daemon calls (0.48%) were /v1/retrieve. The per-turn mandate lived in
# /respond Step 4, but (a) routing every message through /respond is
# honor-system, and (b) the skill-dedup gate refuses Skill(respond)
# re-invocation after its first load, so the mandate's own carrier was blocked
# by our own gate. This hook moves the FIRST retrieval below the model
# entirely: the search happens before the model starts thinking, and the
# ranked index it injects is scent for deeper voluntary retrieval.
#
# FAIL-OPEN IS STRUCTURAL: exit 2 on UserPromptSubmit BLOCKS AND ERASES the
# user's prompt (per hooks docs) — this script must NEVER exit 2. Every error
# path exits 0 (silent no-inject) or 1 (non-blocking notice). The ERR trap
# pins the failure exit to 1.
#
# Injection contract (hooks docs, confirmed 2026-08-21): stdout JSON
# {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
#   "additionalContext": "..."}} on exit 0; 10,000-char cap on the string.
#
# SKIPS (silent, exit 0): payload unparseable; expansion-typed prompts (slash
# commands / mcp — those are commands, not questions); text < 24 chars; bare
# acknowledgements; loop-continuation sentinels (<<…>> prompts); sessions
# whose live agent-mode is autonomous (the loop has its own retrieval
# discipline and its continuation prompts are machine-generated); no
# resolvable session→agent binding. A retrieval that fails or runs out of
# time is NOT silent: it injects a short notice telling the model it has no
# Tier-1 context for the message yet (see the retrieval block below).
#
# The user's text is NEVER shell-interpolated (guard-165 class): it travels
# via env into python and via argv-list into subprocess.
# Launch ledger (): count this firing before anything that can fail (see _hook_launch_count.sh).
{ source "${BASH_SOURCE[0]%/*}/_hook_launch_count.sh" && hook_launch_count UserPromptSubmit user-prompt-retrieval-inject; } 2>/dev/null || true
trap 'exit 1' ERR
# Bounded stdin (, rb-1568). The grant is 75 s; a trip leaves the payload empty, which the python below skips silently (exit 0).
source "$(cd "$(dirname "$0")" && pwd)/_hook_stdin.sh"
hook_stdin_read stdin_payload 8
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"

JSON_PAYLOAD="$stdin_payload" SCRIPTS_DIR="$(cd "$(dirname "$0")" && pwd)" \
    PROJECT_ROOT="${PROJECT_ROOT:-}" \
    python3 - <<'PY' 2>/dev/null || exit 1
import json, os, re, subprocess, sys

# FIRE LOG (). One JSON line per firing (index / all-repeat / no-match
# / retrieval-failed) plus the autonomous mode-gate skip, appended to
# core/logs/prompt-retrieval-fires.jsonl (gitignored, per box). Before this the
# fire rate was knowable only by grepping session transcripts ().
# Bounded at write time like bash-inject-misses.jsonl (guard-583, guard-586).
# Fail-open: a logging fault must never change what the hook injects.
_FIRE_LOG_ROTATE_BYTES = 400_000
_FIRE_LOG_KEEP_LINES = 2000


def _fire_log(root, rec):
    try:
        import time
        p = root / 'core' / 'logs' / 'prompt-retrieval-fires.jsonl'
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > _FIRE_LOG_ROTATE_BYTES:
            kept = p.read_text(encoding='utf-8').splitlines()[-_FIRE_LOG_KEEP_LINES:]
            p.write_text('\n'.join(kept) + '\n', encoding='utf-8')
        with p.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(dict({'ts': time.strftime('%Y-%m-%dT%H:%M:%S')},
                                     **rec)) + '\n')
    except Exception:
        pass


payload = os.environ.get('JSON_PAYLOAD', '')
try:
    d = json.loads(payload) if payload else {}
except Exception:
    sys.exit(0)

# Expansion-typed prompts (slash_command / mcp_prompt) are commands, not
# questions — the UserPromptExpansion sibling handles their telemetry.
if d.get('expansion_type'):
    sys.exit(0)
# The typed text arrives as `prompt` in the UserPromptSubmit input (hooks reference, "UserPromptSubmit
# input", https://code.claude.com/docs/en/hooks; key set read from a live claude 2.1.341 session, ).
# `user_input` is the key this hook read before that and the live payload carries no such key; it stays as
# a fallback so a caller that still sends it is heard instead of silenced.
raw_prompt = str(d.get('prompt') or d.get('user_input') or '')
text = ' '.join(raw_prompt.split())
sid = str(d.get('session_id') or '')
# '<<' prefix = loop-continuation sentinels (<<autonomous-loop-dynamic>> and
# the CronCreate <<autonomous-loop>> sibling, schedule-wakeup-correctness.md)
# — machine-generated re-entry prompts, never questions. Measured 2026-08-21:
# without this skip the sentinel burned a full junk retrieval per wakeup.
if (not text or text.startswith('/') or text.startswith('<<')
        or len(text) < 24):
    sys.exit(0)
if re.match(r'^(ok(ay)?|yes|no|go( ahead)?|continue|proceed|thanks?|thank you|'
            r'great|nice|cool|perfect|sounds good|do it|yep|sure|lgtm)[\s!.…]*$',
            text, re.I):
    sys.exit(0)

scripts_dir = os.environ.get('SCRIPTS_DIR', '')
sys.path.insert(0, scripts_dir)
try:
    from pathlib import Path
    from _paths import SESSION_DIRNAME
    from _session_binding import resolve_binding, _agent_dir
    from _runtime_bash import bash_cmd
    # MIND_PROMPT_HOOK_ROOT is a test seam (same pattern as the freshness
    # tick's EMBED_FRESHNESS_INDEX_DIR): _paths.sh unconditionally exports
    # the real PROJECT_ROOT above, so subprocess tests can only redirect the
    # agent-tree root through a dedicated variable.
    root = Path(os.environ.get('MIND_PROMPT_HOOK_ROOT')
                or os.environ.get('PROJECT_ROOT', '') or '.')
    agent = ''
    b = resolve_binding(sid, root) if sid else None
    if b is not None:
        agent = b.agent
    if not agent and sid and not any(c in sid for c in ('/', '\\', '\n', ' ')):
        # Same fallback order as bash-agent-inject: the per-SID resolution memo
        # (core/logs/bash-inject-resolved/<sid>) carries the agent this SID
        # last resolved to. A continued/compacted session routinely has NO
        # binding.yaml yet a live memo (measured on this very session,
        # 2026-08-21). NEVER fall further to first-conf — this is a
        # multi-agent box and that is the  wrong-agent hazard.
        try:
            memo = (root / 'core' / 'logs' / 'bash-inject-resolved' / sid)
            name = memo.read_text(encoding='utf-8').strip()
            # The resolver binds no agent without local-paths.conf, so a name
            # without one is a torn or stale memo ().
            if (re.fullmatch(r'[A-Za-z0-9._-]+', name or '')
                    and (_agent_dir(root, name) / 'local-paths.conf').is_file()):
                agent = name
        except Exception:
            pass
    if not agent:
        sys.exit(0)
    # Autonomous sessions are excluded: the loop retrieves for itself (Phase 4
    # election + gates), and an auto-retrieval on every machine-generated
    # continuation prompt would be fleet-wide waste plus latency on the
    # resurrection turn's re-arm-FIRST path.
    #
    # SESSION-FIRST mode read, deliberately: binding.yaml's mode is THIS
    # session's mode, while agents/<a>/session/agent-mode is AGENT-wide — an
    # observer session (reader/assistant beside a RUNNING loop, the owner's
    # main pattern) shares the agent file, which reads 'autonomous' exactly
    # when the observer most wants injection. Binding wins; the agent file is
    # only the fallback for binding-less sessions (memo-resolved compaction
    # resumes). Known benign miss: post-/stop chat in a formerly-autonomous
    # session keeps its stale binding mode and stays uninjected.
    mode = ''
    if b is not None and getattr(b, 'mode', None):
        mode = str(b.mode).strip().lower()
    if not mode:
        try:
            mode = (_agent_dir(root, agent) / SESSION_DIRNAME /
                    'agent-mode').read_text(encoding='utf-8').strip().lower()
        except Exception:
            mode = ''
    # P7 (2026-12-01; every mode since 2026-12-26): a message the owner types is recorded
    # in the session's own log, where the add path looks for the words a goal quotes
    # (_owner_prompt): through the owner_cites "prompt:<id>" of a session that runs the
    # loop, by itself in a session the owner is talking to. Only a real binding of this
    # agent qualifies, since the add path finds the log through it. The payload does not say
    # who sent the message; the transcript it names does, and the add path reads it there.
    owner_pid = None
    if b is not None and b.agent == agent:
        try:
            import _owner_prompt
            from _paths import SESSIONS_DIRNAME
            owner_pid = _owner_prompt.record(
                _agent_dir(root, agent) / SESSIONS_DIRNAME / sid,
                raw_prompt, transcript=d.get('transcript_path'))
        except Exception:
            owner_pid = None
    if mode == 'autonomous':
        # : record the skip with BOTH mode readings, so the
        # stale-binding miss above (binding still autonomous while the
        # agent-wide file already reads assistant after a /stop) is countable.
        try:
            file_mode = (_agent_dir(root, agent) / SESSION_DIRNAME /
                         'agent-mode').read_text(encoding='utf-8').strip().lower()
        except Exception:
            file_mode = None
        _fire_log(root, {
            'sid': sid, 'agent': agent, 'mode': mode, 'outcome': 'skip-autonomous',
            'binding_mode': (str(b.mode) if b is not None and getattr(b, 'mode', None)
                             else None),
            'agent_file_mode': file_mode, 'query_len': len(text[:400]),
            'owner_prompt': owner_pid})
        if owner_pid:
            print(json.dumps({'hookSpecificOutput': {
                'hookEventName': 'UserPromptSubmit',
                'additionalContext': (
                    f"[owner-prompt] This message is recorded as prompt:{owner_pid} (P7). "
                    f"This session runs the loop, so a goal you file for it with an owner "
                    f"head (user_directive) is the owner's ask only when a person sent it "
                    f"(not when this session scheduled it), its owner_cites names "
                    f"\"prompt:{owner_pid}\" and its description quotes the owner's words: "
                    f"{_owner_prompt.QUOTE_CHARS} characters in a row. Without that it parks "
                    f"as a candidate.")}}))
        sys.exit(0)
    # Test seam (freshness-tick EMBED_FRESHNESS_DRYRUN pattern): prove the
    # gates passed without a daemon-dependent retrieval. Vacuous-pin defense —
    # without a marker, "gate exited" and "retrieval failed" are both empty
    # stdout and a gate test can pass while never reaching the gate (caught
    # live 2026-08-21: a binding fixture missing session_id/local-paths.conf
    # resolved to None and the test went green at the wrong exit).
    if os.environ.get('MIND_PROMPT_HOOK_DRYRUN'):
        print(json.dumps({'dryrun': True, 'agent': agent, 'mode': mode or None}))
        sys.exit(0)
except Exception:
    sys.exit(0)

query = text[:400]
env = dict(os.environ)
env['MIND_AGENT'] = agent
# Mark this retrieval AUTOMATIC (). retrieve.sh records every successful
# consultation into the session provenance manifest; this one was not requested
# by the model and may never be read by it, so it must not count as evidence the
# agent consulted its knowledge. Without this flag the retrieval-floor query
# would pass for every session in which a human typed a substantive sentence --
# a floor that can never fail, which is worse than no floor because it reads as
# coverage. See DELIBERATE_RETRIEVAL_KINDS in context-reads.py.
env['MIND_RETRIEVAL_AUTO'] = '1'

# LATENCY BUDGET: 45 s (; it was 5 s). This hook runs BEFORE the
# model starts thinking, so every second here is dead air -- but a pre-pass
# that does not finish leaves the model answering without its stores, and the
# owner ranks that above latency (2026-12-15: "Fetching context is extremely
# important, we cannot have that failing, or else our agents are dumber").
#
# WHY 5 s FAILED. It came from three warm-daemon timings (957 / 1037 / 1575 ms,
# 2026-09-03). Joined against the daemon's access log on one fleet box (2026-12-14T13:14
# to 12-15T11:37), all 40 `retrieval-failed` firings had a matching /v1/retrieve
# the daemon answered 200 in 5.0-23.8 s, and the 20 successes took 1.3-4.6 s:
# every failure was a slow success the budget threw away. On a Windows desktop
# one cold concept-index rebuild alone measured 24.4 s (4.3 s warm; the cache
# block in mind_api/src/endpoints/retrieve.py), before the bash hop.
#
# WHY IT NOW HOLDS ON WINDOWS. On a Windows timeout CPython's subprocess.run
# kills the child, then waits in communicate() with NO timeout until every Git
# Bash grandchild holding the pipes exits (guard-4375, ), so the old
# 5 s bounded nothing there and the settings grant killed the whole hook
# ("timed out after 25s ... output was discarded"). run_with_tree_kill
# (_proc_tree.py) ends the process tree through a job object and reaps for at
# most _REAP_GRACE_S; on POSIX it is the plain stdlib run.
#
# ORDERING. The settings.json grant must cover the stdin bound, this budget,
# the reap grace and startup: test_settings_timeout_covers_the_budget pins it.
# A retrieval that still fails injects a notice below, never silence.
RETRIEVE_TIMEOUT_S = 45


def _budget_s():
    """RETRIEVE_TIMEOUT_S, or a SHORTER value from the test seam
    MIND_PROMPT_HOOK_RETRIEVE_TIMEOUT_S. The seam can never lengthen it."""
    try:
        v = float(os.environ.get('MIND_PROMPT_HOOK_RETRIEVE_TIMEOUT_S')
                  or RETRIEVE_TIMEOUT_S)
    except ValueError:
        v = RETRIEVE_TIMEOUT_S
    return min(float(RETRIEVE_TIMEOUT_S), max(1.0, v))


# Test seam, same family as MIND_PROMPT_HOOK_DRYRUN above: supply the
# retrieval JSON directly so the dedup lattice below can be exercised
# hermetically. Without it a dedup test needs a live daemon AND a stable
# corpus, which makes it an integration test that cannot pin the branch.
_fake = os.environ.get('MIND_PROMPT_HOOK_FAKE_RETRIEVAL')
elapsed_ms = None
if _fake:
    try:
        data = json.loads(_fake)
    except Exception:
        sys.exit(0)
else:
    import math, time
    budget_s = _budget_s()
    # POSIX kills only the bash child on a timeout; its curl would run on to
    # RT_CURL_TIMEOUT, so that ends with the budget too.
    env['RT_CURL_TIMEOUT'] = str(int(math.ceil(budget_s)))
    # Never start the daemon from here: on Windows it would join the job that a
    # timeout terminates. A down daemon fails fast, and the notice below sends
    # the model to retrieve.sh, which starts it.
    env['RT_NO_AUTOSPAWN'] = '1'
    # Test seam: a stand-in for retrieve.sh (slow, failing or env-echoing).
    retrieve = (os.environ.get('MIND_PROMPT_HOOK_RETRIEVE_SCRIPT')
                or os.path.join(scripts_dir, 'retrieve.sh'))
    fail, data, t0 = None, None, time.monotonic()
    try:
        from _proc_tree import run_with_tree_kill
        r = run_with_tree_kill(
            subprocess.run,
            bash_cmd(retrieve, '--category', query, '--depth', 'shallow',
                     '--read-only', '--include-framework'),
            capture_output=True, text=True, timeout=budget_s, env=env,
            cwd=os.environ.get('PROJECT_ROOT') or None)
        out = r.stdout or ''
        try:
            data = json.loads(out[out.find('{'):])
        except Exception:
            data = None
        if not isinstance(data, dict):
            fail = ('rc=%d' % r.returncode if r.returncode
                    else 'empty output' if not out.strip()
                    else 'unparseable output')
    except subprocess.TimeoutExpired:
        fail = 'timeout'
    except Exception as exc:
        fail = type(exc).__name__
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if fail:
        # NOT silent (): silence reads to the model exactly like a
        # message that needed no knowledge, so it answers from amnesia.
        notice = ('[auto-retrieval pre-pass] DID NOT COMPLETE for this message '
                  '(%s after %.1f s), so nothing from the stores was injected '
                  'and you have no Tier-1 context for it yet. Before answering '
                  'anything that needs learned knowledge, retrieve it yourself: '
                  'bash core/scripts/retrieve.sh --category "<the topic in a few '
                  'words>" --depth shallow --include-framework'
                  % (fail, elapsed_ms / 1000.0))
        print(json.dumps({'hookSpecificOutput': {
            'hookEventName': 'UserPromptSubmit', 'additionalContext': notice}}))
        _fire_log(root, {'sid': sid, 'agent': agent, 'mode': mode or None,
                         'outcome': 'retrieval-failed', 'fail': fail,
                         'elapsed_ms': elapsed_ms, 'query_len': len(query),
                         'bytes_injected': len(notice.encode('utf-8'))})
        sys.exit(0)

def _clip(s, n):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'

ec = (data.get('meta') or {}).get('embedding_channel', '?')

# ---- SESSION DEDUP ( outcome 3) --------------------------------
# A focused conversation re-retrieves the same nodes turn after turn, so
# without this the identical index is re-injected on every message -- pure
# context burn, and it crowds out the hits that ARE new.
#
# FAIL-OPEN IS IN THE *INJECT* DIRECTION, and that asymmetry is the whole
# design. Any failure reading or writing the state file leaves every hit
# unfiltered: a dedup fault must never be able to SUPPRESS retrieval, because
# that converts a cache miss into a silent regression of the entire hook and
# looks identical to "no matches" from the outside. Over-injecting costs
# tokens; under-injecting costs the feature.
#
# A repeat is never dropped in SILENCE either. When every hit is one this
# session already saw, the recap line below still names the ids -- the scent
# survives at ~1 line instead of ~6, and the model can still expand them.
def _hid(kind, e):
    return '%s:%s' % (kind, e.get('key') or e.get('id') or e.get('path')
                      or e.get('file') or '')

seen, state_path = set(), None
try:
    from _paths import SESSIONS_DIRNAME
    if sid and re.fullmatch(r'[A-Za-z0-9._-]+', sid):
        state_path = (_agent_dir(root, agent) / SESSIONS_DIRNAME / sid /
                      'prompt-injected-hits.txt')
        if state_path.exists():
            seen = {ln.strip() for ln
                    in state_path.read_text(encoding='utf-8').splitlines()
                    if ln.strip()}
except Exception:
    seen, state_path = set(), None

fresh_ids, repeat_ids = [], []

def _fresh(kind, entries, cap):
    """Filter BEFORE capping, so a session that already saw the top N gets
    the next N rather than nothing -- the repeats are what we are paying to
    remove, not the depth."""
    out = []
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        h = _hid(kind, e)
        if h in seen:
            repeat_ids.append(h)
            continue
        out.append(e)
        fresh_ids.append(h)
        if len(out) >= cap:
            break
    return out

lines = []
tree = _fresh('t', data.get('tree_nodes'), 4)
rb = _fresh('r', data.get('reasoning_bank'), 3)
guards = _fresh('g', data.get('guardrails'), 3)
fw = _fresh('f', data.get('framework_rules'), 2)
if tree:
    lines.append('tree: ' + '; '.join(
        '%s — %s' % (e.get('key'), _clip(e.get('summary'), 60)) for e in tree))
if rb:
    lines.append('rb: ' + '; '.join(
        '%s — %s' % (e.get('id'), _clip(e.get('title'), 60)) for e in rb))
if guards:
    lines.append('guards: ' + '; '.join(
        '%s — %s' % (e.get('id'), _clip(e.get('rule'), 70)) for e in guards))
if fw:
    lines.append('rules: ' + '; '.join(
        _clip(e.get('path') or e.get('file'), 60) for e in fw))

# Persist AFTER building, and only what was actually injected -- recording a
# hit the caller never saw would suppress it forever on the strength of a
# message that never carried it.
if state_path is not None and fresh_ids:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        with state_path.open('a', encoding='utf-8') as fh:
            fh.write('\n'.join(fresh_ids) + '\n')
    except Exception:
        pass

if lines:
    body = ('[auto-retrieval pre-pass | embedding_channel: %s] Store matches for '
            'this message — an INDEX, not an answer. Expand what is relevant '
            '(Read the node file / reasoning-bank-read.sh --id / guardrails-read.sh --id — '
            'a truncated rule head is not the rule, guard-1421) BEFORE answering; '
            'respond Step 4 escalation still applies for depth.\n' % ec
            + '\n'.join(lines))
    if repeat_ids:
        body += ('\n(%d further match(es) were already injected earlier this '
                 'session and are not repeated.)' % len(repeat_ids))
elif repeat_ids:
    # EVERY hit is a repeat. Silence here would be a REGRESSION dressed as a
    # saving: the model would read "no output" identically to "nothing in the
    # stores matches", which is the opposite of the truth. Recap the ids only.
    body = ('[auto-retrieval pre-pass | embedding_channel: %s] Every store match '
            'for this message was already injected earlier this session — not '
            'repeating the index. Still relevant, expand on demand: %s'
            % (ec, ', '.join(h.split(':', 1)[1] for h in repeat_ids[:12] if ':' in h)))
else:
    body = ('[auto-retrieval pre-pass | embedding_channel: %s] No store matches '
            'for this message. If it needs domain knowledge, that absence means '
            'escalate: Tier 2 codebase grep → Tier 2.5 peer-retrieve.sh → Tier 3 '
            'web (retrieval-escalation.md).' % ec)

injected = body[:9500]
print(json.dumps({'hookSpecificOutput': {
    'hookEventName': 'UserPromptSubmit',
    'additionalContext': injected}}))
_fire_log(root, {'sid': sid, 'agent': agent, 'mode': mode or None,
                 'outcome': ('index' if lines else
                             'all-repeat' if repeat_ids else 'no-match'),
                 'query_len': len(query),
                 'bytes_injected': len(injected.encode('utf-8')),
                 'fresh': len(fresh_ids), 'repeat': len(repeat_ids),
                 'embedding_channel': ec, 'elapsed_ms': elapsed_ms})
PY
exit 0
