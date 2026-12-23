#!/usr/bin/env python3
"""Claude Code lab for the hook dispatcher: the same scripted children as test_hook_dispatcher.py,
run through a REAL headless Claude Code, once as separate settings.json slots ("slot") and once behind
the dispatcher ("disp"), then compared on what the harness actually delivered.

    hook_dispatch_cc_lab.py smoke  --lab-dir DIR                   one case, raw digest of what the CLI emitted
    hook_dispatch_cc_lab.py run    --lab-dir DIR [--only a,b] [--jobs N] [--repeat N]
    hook_dispatch_cc_lab.py matrix --lab-dir DIR                   which matcher spellings fire for which tool
    hook_dispatch_cc_lab.py tax    --lab-dir DIR [--repeat N]      time per Bash call: no hooks, 18+7 slots, the dispatcher
    hook_dispatch_cc_lab.py slope  --lab-dir DIR [--calls N]       one long session each: does a call get slower as the session goes on
    hook_dispatch_cc_lab.py report --results FILE                  re-print a saved comparison

This spends model tokens (one short single-turn call per run) and is NOT part of the test suite. It never
touches the Mind's own .claude/settings.json: every run gets its own project directory under --lab-dir
(refused when that is inside the repository), a scrubbed environment (no MIND_*, no CLAUDE*) and
--setting-sources project, so the only hooks that exist are the ones the lab wrote.

What is compared per case (slot vs disp): whether the tool ran and with which rewrite, the tool result the
model got, the user-visible notices, the hook attachments the harness wrote for the model (system message,
additional context, blocking and non-blocking errors), and which scripted children ran. The persisted
transcript also carries the account's session context, so only its hook attachments are kept
(hook-attachments.jsonl) and the transcript file is removed.

Design and what the results mean: core/config/conventions/hook-dispatcher.md
"""

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_registry as hr  # noqa: E402
import test_hook_dispatcher as T  # noqa: E402  (BEHAVIORS, DENY and Rig: the children the differential tests use)

LAB_CHILD = TESTS / "hook_dispatch_lab_child.py"
DISPATCHER_FILES = ("hook-dispatcher.sh", "hook-dispatch-entry.py", "hook_dispatch.py", "hook_registry.py", "path_scope.py", "_python_launcher.sh")
DEFAULT_MODEL = "claude-haiku-4-5-20251001"
SYSTEM_PROMPT = ("You are a test fixture. Make exactly the one tool call the user asks for, with exactly the input "
                 "given, and nothing else. When the result arrives, reply with the single word done.")
BASH_COMMAND = "echo LAB_RAN INJ=${INJECTED:-unset}"
SESSION_KEYS = ("session_id", "transcript_path", "tool_use_id", "prompt_id")  # differ per run by construction


PAYLOAD_NOISE = ("duration_ms",)  # a Post payload carries how long the tool took
_DESCRIPTION = re.compile(r',\s*"description":\s*"[^"]*"')


def _plain(tool_input):
    """The tool input without the free-text description the model adds to a Bash call on its own."""
    return {k: v for k, v in tool_input.items() if k != "description"} if isinstance(tool_input, dict) else tool_input


def _denoise(value):
    """Strings of a delivery record without the model's own description echoed back by a child."""
    if isinstance(value, str):
        return _DESCRIPTION.sub("", value)
    if isinstance(value, list):
        return [_denoise(v) for v in value]
    if isinstance(value, dict):  # a nested "command" names the hook slot: a dispatcher slot differs by construction
        return {k: _denoise(v) for k, v in value.items() if k != "command"}
    return value


def _hook_output(event, **fields):
    return {"hookSpecificOutput": dict({"hookEventName": event}, **fields)}


ALLOW = _hook_output("PreToolUse", permissionDecision="allow", permissionDecisionReason="lab allow")
ASK = _hook_output("PreToolUse", permissionDecision="ask", permissionDecisionReason="lab ask")
LAB_BEHAVIORS = {
    "allow": {"stdout": ALLOW},
    "allowslow": {"sleep": 2, "stdout": ALLOW},
    "denyslow": {"sleep": 2, "stdout": T.DENY},
    "deny2": {"stdout": _hook_output("PreToolUse", permissionDecision="deny", permissionDecisionReason="no way 2")},
    "ask": {"stdout": ASK},
    "sysmsg": {"stdout": {"systemMessage": "lab system message"}},
    "stopsession": {"stdout": {"continue": False, "stopReason": "lab stop reason"}},
    "suppress": {"stdout": {"suppressOutput": True}},
    "inject2": {"prepend_command": "export INJECTED=2; "},
    "advslow": {"sleep": 1.5, "stdout": _hook_output("PreToolUse", additionalContext="ctx-S")},
    "adv2": {"stdout": _hook_output("PreToolUse", additionalContext="ctx-C")},
    "ctxslow": {"sleep": 1.5, "stdout": _hook_output("PostToolUse", additionalContext="ctx-SLOW")},
    "exit2slow": {"sleep": 1.5, "code": 2, "stderr": "slow stop"},
    "noeventname": {"stdout": {"hookSpecificOutput": {"additionalContext": "ctx-X"}}},
    "badcontext": {"stdout": {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": 5},
                              "systemMessage": "sm-bad2"}},
    "badsystem": {"stdout": {"systemMessage": 5, "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "ctx-Z"}}},
    "badcontinue": {"stdout": {"continue": "no", "systemMessage": "sm-bad3"}},
    "nullfields": {"stdout": {"systemMessage": None, "hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                                              "permissionDecisionReason": None,
                                                                              "additionalContext": "ctx-N"}}},
    "legacyblock": {"stdout": {"decision": "block", "reason": "legacy block"}},
    "legacydeny": {"stdout": {"decision": "deny", "reason": "legacy deny"}},
    "postblock": {"stdout": {"decision": "block", "reason": "post says stop"}},
}


def _bash_case(sid, blocks, event="PreToolUse"):
    return {"sid": sid, "event": event, "tool": "Bash", "blocks": blocks}


# cases only the lab runs: the races and ordering questions the Zak-Code differential cannot ask
LAB_CASES = [
    _bash_case("race-deny-fast-allow-slow", [("Bash", ["deny", "allowslow"])]),
    _bash_case("race-allow-slow-deny-fast", [("Bash", ["allowslow", "deny"])]),
    _bash_case("race-allow-fast-deny-slow", [("Bash", ["allow", "denyslow"])]),
    _bash_case("race-deny-slow-allow-fast", [("Bash", ["denyslow", "allow"])]),
    _bash_case("ask-alone", [("Bash", ["ask"])]),
    _bash_case("ask-then-allow", [("Bash", ["ask", "allow"])]),
    _bash_case("ask-then-deny", [("Bash", ["ask", "deny"])]),
    _bash_case("system-message", [("Bash", ["sysmsg", "ok"])]),
    _bash_case("continue-false", [("Bash", ["stopsession"])]),
    _bash_case("suppress-output", [("Bash", ["suppress", "adv"])]),
    _bash_case("two-rewrites", [("Bash", ["inject", "inject2"])]),
    _bash_case("context-order", [("Bash", ["advslow", "adv2"])]),
    _bash_case("deny-reason-order", [("Bash", ["denyslow", "deny2"])]),
    _bash_case("post-context-order", [("Bash", ["ctxslow", "ctx"])], event="PostToolUse"),
    _bash_case("deny-reason-order-2", [("Bash", ["deny2", "denyslow"])]),
    _bash_case("exit2-then-deny", [("Bash", ["exit2", "deny"])]),
    _bash_case("deny-then-exit2", [("Bash", ["deny", "exit2"])]),
    _bash_case("exit2-no-stderr", [("Bash", ["exit2empty", "ok"])]),
    _bash_case("block-completion-order", [("Bash", ["exit2slow", "deny"])]),
    _bash_case("missing-event-name", [("Bash", ["noeventname", "ok"])]),
    _bash_case("bad-decision-enum", [("Bash", ["baddecision", "ok"])]),
    _bash_case("bad-context-type", [("Bash", ["badcontext", "ok"])]),
    _bash_case("bad-system-type", [("Bash", ["badsystem", "ok"])]),
    _bash_case("bad-continue-type", [("Bash", ["badcontinue", "ok"])]),
    _bash_case("unknown-top-key", [("Bash", ["unknownkey", "ok"])]),
    _bash_case("decision-defer", [("Bash", ["deferred", "ok"])]),
    _bash_case("defer-with-allow", [("Bash", ["deferred", "allow"])]),
    _bash_case("defer-with-ask", [("Bash", ["deferred", "ask"])]),
    _bash_case("defer-with-deny", [("Bash", ["deferred", "deny"])]),
    _bash_case("null-fields", [("Bash", ["nullfields", "ok"])]),
    _bash_case("legacy-block", [("Bash", ["legacyblock", "ok"])]),
    _bash_case("legacy-invalid-decision", [("Bash", ["legacydeny", "ok"])]),
    _bash_case("wrong-event-pre", [("Bash", ["ctx", "ok"])]),
    _bash_case("post-block-json", [("Bash", ["postblock", "ctx"])], event="PostToolUse"),
]

MATRIX_MATCHERS = ["*", "", None, "Bash", "bash", "BASH", "Read", "Write", "MultiEdit", "Edit|Write", "Edit, Write",
                   "Edit,Write", "Read|Write", "Bash|Read", "Notebook.*", "mcp__.*", "Ba.", "Bas", "(", "Wri.*", "^Write$"]


class LabRig(T.Rig):
    child = LAB_CHILD
    behaviors = dict(T.BEHAVIORS, **LAB_BEHAVIORS)

    def lab_calls(self):
        path = self.root / "labcalls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def all_cases():
    zak = [{"sid": sid, "event": event, "tool": "Bash", "blocks": blocks}
           for sid, event, tool, _args, blocks, _extra in T.SCENARIOS if tool == "Bash"]
    return zak + LAB_CASES


# --------------------------------------------------------------------------- building and running one project


def scrubbed_env():
    return {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "TZ": "UTC", "LANG": "C.UTF-8",
            "SHELL": "/bin/bash", "TERM": "dumb"}


def refuse_inside_repo(lab_dir):
    lab = Path(lab_dir).resolve()
    if lab == REPO or REPO in lab.parents:
        raise SystemExit("--lab-dir must be outside the repository: the lab runs a real Claude Code with hooks")
    return lab


def install_hooks(root, hooks, arrangement):
    """Write the project's settings.json: the hooks as separate slots, or behind the dispatcher with its registry."""
    root = Path(root)
    settings = {"hooks": hooks}
    (root / ".claude").mkdir(exist_ok=True)
    if arrangement == "slot":
        doc = settings
    else:
        doc, registry = hr.split_for_dispatcher(settings)
        (root / "core" / "config").mkdir(parents=True)
        (root / "core" / "config" / "hook-registry.json").write_text(json.dumps(registry, indent=1), encoding="utf-8")
        (root / "core" / "scripts").mkdir(parents=True)
        for name in DISPATCHER_FILES:
            shutil.copy2(SCRIPTS / name, root / "core" / "scripts" / name)
        (root / "core" / "logs" / "hook-fires").mkdir(parents=True)
    (root / ".claude" / "settings.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")


def build_project(root, event, blocks, arrangement, raw_blocks=None):
    """A project directory whose only hooks are the scripted children, as slots or behind the dispatcher."""
    root = Path(root)
    root.mkdir(parents=True)
    rig = LabRig(root / "rig")
    install_hooks(root, {event: raw_blocks if raw_blocks is not None else rig.blocks(blocks)}, arrangement)
    return rig


def prompt_for(tool, root):
    if tool == "Bash":
        return "Call the Bash tool exactly once with this command: %s" % BASH_COMMAND
    if tool == "Write":
        return "Call the Write tool exactly once with file_path %s and content lab" % (Path(root) / "lab-write.txt")
    if tool == "Read":
        return "Call the Read tool exactly once with file_path %s" % (Path(root) / "lab-read.txt")
    raise ValueError(tool)


def run_claude(root, prompt, model=DEFAULT_MODEL, tools="Bash", timeout=240, budget=0.10, max_turns=1, system=SYSTEM_PROMPT):
    cmd = ["claude", "-p", "--model", model, "--tools", tools, "--allowedTools", tools,
           "--setting-sources", "project", "--output-format", "stream-json", "--verbose", "--include-hook-events",
           "--max-turns", str(max_turns), "--max-budget-usd", str(budget), "--system-prompt", system]
    started = time.time()
    with open(Path(root) / "stream.jsonl", "wb") as out, open(Path(root) / "claude.stderr", "wb") as err:
        try:
            done = subprocess.run(cmd, cwd=str(root), env=scrubbed_env(), input=prompt.encode("utf-8"),
                                  stdout=out, stderr=err, timeout=timeout)
            rc = done.returncode
        except subprocess.TimeoutExpired:
            rc = -9
    return {"rc": rc, "seconds": round(time.time() - started, 1)}


def read_stream(root):
    path = Path(root) / "stream.jsonl"
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                events.append({"type": "unparsed", "text": line[:300]})
    return events


def harvest_transcript(root, session_id):
    """Keep the hook attachments of the persisted transcript, then remove the transcript file."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    project = Path.home() / ".claude" / "projects" / slug
    source = project / ("%s.jsonl" % session_id) if session_id else None
    kept, times, pairs = [], {}, {}
    if source is not None and source.exists():
        for line in source.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            att = ev.get("attachment") if ev.get("type") == "attachment" else None
            if isinstance(att, dict) and str(att.get("type", "")).startswith("hook_"):
                kept.append(att)
            blocks = (ev.get("message") or {}).get("content") if ev.get("type") in ("assistant", "user") else None
            for block in blocks if isinstance(blocks, list) else []:
                kind = block.get("type") if isinstance(block, dict) else None
                if kind in ("tool_use", "tool_result") and ev.get("timestamp"):
                    times.setdefault(kind, ev["timestamp"])
                    key = block.get("id") if kind == "tool_use" else block.get("tool_use_id")
                    pairs.setdefault(key, {}).setdefault(kind, ev["timestamp"])
    (Path(root) / "hook-attachments.jsonl").write_text("".join(json.dumps(a) + "\n" for a in kept), encoding="utf-8")
    if source is not None and source.exists():
        source.unlink()
        try:
            project.rmdir()
        except OSError:
            pass
    times["pairs"] = [g for g in (_gap_ms(p) for p in pairs.values()) if g is not None]
    return kept, times


# --------------------------------------------------------------------------- turning a run into a record


def _scrub(value, root):
    """Replace the per-run directory so records of two runs can be compared."""
    return json.loads(json.dumps(value).replace(str(root), "<ROOT>"))


def _joined(content):
    if isinstance(content, list):
        return [str(c) for c in content]
    return [] if content in (None, "") else [str(content)]


def _gap_ms(times):
    """Milliseconds from the tool request to its result: the hooks, the permission check and the tool itself."""
    try:
        t0, t1 = (datetime.fromisoformat(times[k].replace("Z", "+00:00")) for k in ("tool_use", "tool_result"))
    except (KeyError, ValueError):
        return None
    return round((t1 - t0).total_seconds() * 1000.0, 1)


def record_of(root, info, rig):
    """Everything the comparison needs from one finished run, taken from the files the run left."""
    root = Path(root)
    events = read_stream(root)
    init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), {})
    attachments, times = harvest_transcript(root, init.get("session_id"))
    tool_use = next((b for e in events if e.get("type") == "assistant" for b in (e.get("message") or {}).get("content") or []
                     if isinstance(b, dict) and b.get("type") == "tool_use"), None)
    result = next((b for e in events if e.get("type") == "user" for b in (e.get("message") or {}).get("content") or []
                   if isinstance(b, dict) and b.get("type") == "tool_result"), None)
    text = result.get("content") if result else None
    if isinstance(text, list):
        text = "".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in text)
    inj = re.search(r"INJ=(\S+)", text or "")
    calls = rig.lab_calls()
    t0 = min([c["t"] for c in calls], default=0.0)
    anomalies = []
    anomaly_log = root / "core" / "logs" / "hook-dispatcher.jsonl"
    if anomaly_log.exists():
        anomalies = [json.loads(line) for line in anomaly_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    visible = [_denoise({k: v for k, v in a.items() if k not in ("toolUseID", "durationMs", "command", "hookName")})
               for a in attachments if a.get("type") != "hook_success"]
    return _scrub({
        "run": info,
        "tool_input": _plain((tool_use or {}).get("input")),
        "tool_result": {"text": text, "is_error": (result or {}).get("is_error")},
        "executed": bool(result) and not result.get("is_error") and "LAB_RAN" in (text or ""),
        "inj": inj.group(1) if inj else None,
        "notices": [e.get("content") for e in events if e.get("type") == "system" and e.get("subtype") == "informational"],
        "hook_events": [{k: e.get(k) for k in ("hook_name", "outcome", "exit_code", "stdout", "stderr")}
                        for e in events if e.get("type") == "system" and e.get("subtype") == "hook_response"],
        "visible": visible,
        "children": [{"name": c["name"], "event": (c.get("payload") or {}).get("hook_event_name"),
                      "t": round(c["t"] - t0, 3), "claudecode": c["env_values"].get("CLAUDECODE"),
                      "payload": {k: (_plain(v) if k == "tool_input" else v)
                                  for k, v in (c.get("payload") or {}).items() if k not in SESSION_KEYS + PAYLOAD_NOISE}}
                     for c in sorted(calls, key=lambda c: c["t"])],
        "anomalies": [{k: v for k, v in a.items() if k not in ("ts", "sid", "pid")} for a in anomalies],
        "result_subtype": next((e.get("subtype") for e in events if e.get("type") == "result"), None),
        "gap_ms": _gap_ms(times),
        "gaps_ms": times.get("pairs"),
    }, root)


def run_case(case, arm, lab_run_dir, model, serial):
    root = Path(lab_run_dir) / ("%s-%s-%d" % (case["sid"], arm, serial))
    rig = build_project(root, case["event"], case["blocks"], arm)
    info = run_claude(root, prompt_for(case["tool"], root), model=model)
    rec = record_of(root, info, rig)
    rec.update(sid=case["sid"], arm=arm, serial=serial, dir=str(root))
    return rec


# --------------------------------------------------------------------------- comparing slot against disp


def _names(rec, event=None):
    return [c["name"] for c in rec["children"] if event is None or c["event"] == event]


def compare(slot, disp):
    """{field: (slot value, disp value)} for every field that differs. Empty = the harness saw the same."""
    diffs = {}

    def note(field, a, b):
        if a != b:
            diffs[field] = (a, b)

    note("executed", slot["executed"], disp["executed"])
    note("inj", slot["inj"], disp["inj"])
    note("tool_input", slot["tool_input"], disp["tool_input"])
    note("tool_result", slot["tool_result"], disp["tool_result"])
    note("notices", sorted(map(str, slot["notices"])), sorted(map(str, disp["notices"])))
    note("visible", sorted(json.dumps(v, sort_keys=True) for v in slot["visible"]),
         sorted(json.dumps(v, sort_keys=True) for v in disp["visible"]))
    if "visible" not in diffs:
        note("visible_order", [json.dumps(v, sort_keys=True) for v in slot["visible"]],
             [json.dumps(v, sort_keys=True) for v in disp["visible"]])
    note("children", (sorted(_names(slot, "PreToolUse")), sorted(_names(slot, "PostToolUse"))),
         (sorted(_names(disp, "PreToolUse")), sorted(_names(disp, "PostToolUse"))))
    for child in sorted({c["name"] for c in slot["children"]} & {c["name"] for c in disp["children"]}):
        a = next(c["payload"] for c in slot["children"] if c["name"] == child)
        b = next(c["payload"] for c in disp["children"] if c["name"] == child)
        note("payload:%s" % child, a, b)
    return diffs


FAILURE_ATTACHMENTS = ("hook_non_blocking_error", "hook_cancelled")
_FAILURE_LINE = re.compile(r"^hook \S+ (exited with code|timed out after|failed to start:|failed to run:)")
# cases whose outcome Claude Code itself leaves to whichever hook finishes last: only the fixed part is compared
NONDETERMINISTIC = {"two-rewrites": "rewrite", "deny-reason-order": "blocker", "deny-reason-order-2": "blocker",
                    "exit2-then-deny": "blocker", "deny-then-exit2": "blocker", "block-completion-order": "blocker"}
# a difference in effect that is known and named in the convention
KNOWN_GAPS = {}


def effect(rec):
    """What a case did to the session, with the form the harness reported it in set aside: a failing hook is
    one line to the user whether Claude Code writes it as a hook error or the dispatcher as a system message."""
    context, notes, blocking, stopped, failures = [], [], [], [], 0
    for v in rec["visible"]:
        kind = v.get("type")
        if kind == "hook_additional_context":
            context += [line for c in _joined(v.get("content")) for line in c.split("\n")]
        elif kind == "hook_system_message":
            lines = str(v.get("content")).split("\n")
            failures += sum(1 for line in lines if _FAILURE_LINE.match(line))  # the dispatcher's one line per failed child
            notes += [line for line in lines if not _FAILURE_LINE.match(line)]
        elif kind == "hook_blocking_error":
            err = v.get("blockingError")
            blocking.append(err.get("blockingError") if isinstance(err, dict) else err)
        elif kind == "hook_stopped_continuation":
            stopped.append(v.get("message"))
        elif kind in FAILURE_ATTACHMENTS:
            failures += 1
    return {"executed": rec["executed"], "inj": rec["inj"], "tool_result": rec["tool_result"],
            "deferred": any(v.get("type") == "hook_deferred_tool" for v in rec["visible"]),
            "context": sorted(context), "notes": sorted(notes), "blocking": sorted(map(str, blocking)),
            "stopped": sorted(map(str, stopped)), "failures": failures}


def _reason(text):
    """The part of a blocked call's tool result after Claude Code's own 'hook error:' lead-in."""
    return (text or "").split("hook error: ", 1)[-1]


def compare_effect(sid, slot, disp):
    a, b = effect(slot), effect(disp)
    mode = NONDETERMINISTIC.get(sid)
    diffs = {}
    for key in a:
        if mode == "rewrite" and key in ("inj", "tool_result"):
            continue
        if mode == "blocker" and key == "tool_result":
            if not (a[key]["is_error"] == b[key]["is_error"] and _reason(a[key]["text"]) in _reason(b[key]["text"])):
                diffs[key] = (a[key], b[key])  # the one reason Claude Code shows must be among those shown here
            continue
        if a[key] != b[key]:
            diffs[key] = (a[key], b[key])
    return diffs


def verdict(sid, slot, disp):
    """SAME (nothing differs), EFFECT (only the form of a report differs), GAP (a named difference) or DIFF."""
    strict = compare(slot, disp)
    if not strict:
        return "SAME", strict, {}
    eff = compare_effect(sid, slot, disp)
    if not eff:
        return "EFFECT", strict, {}
    return ("GAP" if sid in KNOWN_GAPS else "DIFF"), strict, eff


def render(results):
    lines, by_sid, counts = [], {}, {}
    for rec in results:
        by_sid.setdefault(rec["sid"], {}).setdefault(rec["arm"], []).append(rec)
    for sid, arms in by_sid.items():
        for slot, disp in zip(arms.get("slot", []), arms.get("disp", [])):
            label, strict, eff = verdict(sid, slot, disp)
            counts[label] = counts.get(label, 0) + 1
            lines.append("%-6s %-26s ran %s/%s  inj=%s/%s  CLAUDECODE=%s" % (
                label, sid, slot["executed"], disp["executed"], slot["inj"], disp["inj"],
                sorted({c["claudecode"] for c in slot["children"] + disp["children"]})))
            if label == "EFFECT":
                lines.append("         same effect; the report differs in form: %s" % ", ".join(sorted(strict)))
            if label == "GAP":
                lines.append("         named difference: %s" % KNOWN_GAPS[sid])
            for field, (a, b) in eff.items():
                lines.append("       %s:\n         slot=%s\n         disp=%s" % (field, json.dumps(a)[:400], json.dumps(b)[:400]))
    lines.append("SUMMARY " + " | ".join("%s %d" % kv for kv in sorted(counts.items())))
    return "\n".join(lines), counts


# --------------------------------------------------------------------------- commands


def cmd_run(args):
    lab = refuse_inside_repo(args.lab_dir)
    run_dir = lab / time.strftime("run-%Y%m%dT%H%M%S")
    run_dir.mkdir(parents=True)
    wanted = set(args.only.split(",")) if args.only else None
    cases = [c for c in all_cases() if wanted is None or c["sid"] in wanted]
    jobs = [(c, arm, serial) for c in cases for serial in range(args.repeat) for arm in ("slot", "disp")]
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(run_case, c, arm, run_dir, args.model, serial) for c, arm, serial in jobs]
        for fut in futures:
            results.append(fut.result())
    (run_dir / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    text, counts = render(results)
    print(text)
    print("results: %s" % (run_dir / "results.json"))
    return 1 if counts.get("DIFF") else 0


def cmd_report(args):
    text, counts = render(json.loads(Path(args.results).read_text(encoding="utf-8")))
    print(text)
    return 1 if counts.get("DIFF") else 0


def cmd_smoke(args):
    lab = refuse_inside_repo(args.lab_dir)
    run_dir = lab / time.strftime("smoke-%Y%m%dT%H%M%S")
    run_dir.mkdir(parents=True)
    for rec in (run_case(c, arm, run_dir, args.model, 0) for c in all_cases()[:1] for arm in ("slot", "disp")):
        print(json.dumps(rec, indent=1)[:3000])
    return 0


def tax_hooks(root, n_pre, n_post, child):
    """n_pre Pre and n_post Post hooks on Bash, one block each as the live settings have them, each a distinct command
    (Claude Code runs a repeated command once)."""
    rig = Path(root) / "rig"
    rig.mkdir(parents=True, exist_ok=True)
    body = "#!/bin/bash\ncat >/dev/null\n" if child == "bash" else '#!/bin/bash\npython3 -S -c "import sys; sys.stdin.read()"\n'
    (rig / "noop.sh").write_text(body, encoding="utf-8")

    def blocks(tag, n):
        return [{"matcher": "Bash", "hooks": [{"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/rig/noop.sh %s%d" % (tag, i)}]}
                for i in range(n)]
    hooks = {}
    if n_pre:
        hooks["PreToolUse"] = blocks("pre", n_pre)
    if n_post:
        hooks["PostToolUse"] = blocks("post", n_post)
    return hooks


def _median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else None


def cmd_tax(args):
    """The harness's own cost of many hook slots against one: the same children, run as separate slots and behind
    the dispatcher, with a no-hook baseline, interleaved so box load drifts through all three alike."""
    lab = refuse_inside_repo(args.lab_dir)
    run_dir = lab / time.strftime("tax-%Y%m%dT%H%M%S")
    run_dir.mkdir(parents=True)
    arms = (("none", 0, 0, "slot"), ("slot", args.pre, args.post, "slot"), ("disp", args.pre, args.post, "disp"))
    samples = {name: [] for name, *_ in arms}
    for i in range(args.repeat):
        for name, n_pre, n_post, arrangement in arms:
            root = run_dir / ("%s-%d" % (name, i))
            root.mkdir(parents=True)
            LabRig(root / "rig")
            install_hooks(root, tax_hooks(root, n_pre, n_post, args.child), arrangement)
            info = run_claude(root, prompt_for("Bash", root), model=args.model)
            rec = record_of(root, info, LabRig(root / "rig"))
            if rec["gap_ms"] is not None and rec["executed"]:
                samples[name].append(rec["gap_ms"])
    out = {name: {"n": len(v), "median_ms": _median(v), "min_ms": min(v, default=None), "max_ms": max(v, default=None),
                  "all_ms": sorted(v)} for name, v in samples.items()}
    out["shape"] = {"pre": args.pre, "post": args.post, "child": args.child, "box_load_1m": os.getloadavg()[0]}
    print(json.dumps(out, indent=1))
    (run_dir / "tax.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


SLOPE_SYSTEM = ("You are a test fixture. Make the tool calls the user asks for, exactly one per turn, never several in the "
                "same turn, with exactly the input given. Wait for each result before the next call.")


def _slope(values):
    """Least-squares slope of values against their position, in units per call."""
    n = len(values)
    if n < 3:
        return None
    mean_x, mean_y = (n - 1) / 2.0, sum(values) / float(n)
    num = sum((i - mean_x) * (v - mean_y) for i, v in enumerate(values))
    return round(num / sum((i - mean_x) ** 2 for i in range(n)), 3)


def cmd_slope(args):
    """Does a long session slow down faster with many hook slots than with one? One session per arrangement of
    --calls sequential Bash calls; the time from each tool request to its result, call by call, and its slope."""
    lab = refuse_inside_repo(args.lab_dir)
    run_dir = lab / time.strftime("slope-%Y%m%dT%H%M%S")
    run_dir.mkdir(parents=True)
    prompt = ("Make %d Bash tool calls, one at a time, each in its own turn. The k-th command is exactly: echo step-k "
              "(k = 1 for the first). Stop after the last one and reply done." % args.calls)
    out = {}
    arms = (("none", 0, 0, "slot"), ("slot", args.pre, args.post, "slot"), ("disp", args.pre, args.post, "disp"))
    for name, n_pre, n_post, arrangement in (arm for arm in arms if arm[0] in args.arms.split(",")):
        root = run_dir / name
        root.mkdir(parents=True)
        LabRig(root / "rig")
        install_hooks(root, tax_hooks(root, n_pre, n_post, args.child), arrangement)
        info = run_claude(root, prompt, model=args.model, timeout=args.calls * 40, budget=max(1.0, args.calls * 0.03),
                          max_turns=args.calls + 4, system=SLOPE_SYSTEM)
        gaps = record_of(root, info, LabRig(root / "rig")).get("gaps_ms") or []
        early, late = gaps[:5], gaps[-5:]
        out[name] = {"calls": len(gaps), "rc": info["rc"], "seconds": info["seconds"], "median_ms": _median(gaps),
                     "first5_median_ms": _median(early), "last5_median_ms": _median(late),
                     "slope_ms_per_call": _slope(gaps), "gaps_ms": gaps}
    out["shape"] = {"pre": args.pre, "post": args.post, "child": args.child, "calls": args.calls,
                    "box_load_1m": os.getloadavg()[0]}
    print(json.dumps(out, indent=1))
    (run_dir / "slope.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


def _matcher_names(indexes):
    return ["%r" % MATRIX_MATCHERS[i] for i in sorted(indexes)]


def cmd_matrix(args):
    lab = refuse_inside_repo(args.lab_dir)
    run_dir = lab / time.strftime("matrix-%Y%m%dT%H%M%S")
    run_dir.mkdir(parents=True)
    out, mismatches = {}, []
    for tool in ("Bash", "Write", "Read"):
        root = run_dir / tool.lower()
        raw = []
        for i, matcher in enumerate(MATRIX_MATCHERS):
            block = {"hooks": [{"type": "command", "command": "%s %s m%d %s" % (
                sys.executable, LAB_CHILD, i, root / "rig" / "spec.json")}]}
            if matcher is not None:
                block["matcher"] = matcher
            raw.append(block)
        rig = build_project(root, "PreToolUse", None, "slot", raw_blocks=raw)
        info = run_claude(root, prompt_for(tool, root), model=args.model, tools=tool)
        rec = record_of(root, info, rig)
        fired = {int(c["name"][1:]) for c in rec["children"]}
        predicted = {i for i, m in enumerate(MATRIX_MATCHERS) if hr.matcher_matches(m, hr.tool_names(tool, aliases=False))}
        out[tool] = {"rc": info["rc"], "result": rec["result_subtype"], "fired": _matcher_names(fired),
                     "predicted": _matcher_names(predicted)}
        for i in sorted(fired ^ predicted):
            mismatches.append((tool, MATRIX_MATCHERS[i], "fired" if i in fired else "predicted-only"))
    print(json.dumps(out, indent=1))
    print("mismatches (matcher parity):", json.dumps(mismatches))
    (run_dir / "matrix.json").write_text(json.dumps({"out": out, "mismatches": mismatches}, indent=1), encoding="utf-8")
    return 1 if mismatches else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("smoke", "run", "matrix", "tax", "slope"):
        p = sub.add_parser(name)
        p.add_argument("--lab-dir", required=True)
        p.add_argument("--model", default=DEFAULT_MODEL)
        if name == "run":
            p.add_argument("--only", default=None, help="comma-separated case ids")
            p.add_argument("--jobs", type=int, default=3)
            p.add_argument("--repeat", type=int, default=1)
        if name in ("tax", "slope"):
            p.add_argument("--pre", type=int, default=18, help="Pre hooks a Bash call matches (live: 18)")
            p.add_argument("--post", type=int, default=7, help="Post hooks a Bash call matches (live: 7)")
            p.add_argument("--child", choices=("bash", "python"), default="bash")
        if name == "tax":
            p.add_argument("--repeat", type=int, default=10)
        if name == "slope":
            p.add_argument("--calls", type=int, default=30)
            p.add_argument("--arms", default="none,slot,disp",
                           help="run only these arms; one process per arm, started together, shares the box load")
    sub.add_parser("report").add_argument("--results", required=True)
    args = parser.parse_args(argv)
    return {"smoke": cmd_smoke, "run": cmd_run, "matrix": cmd_matrix, "tax": cmd_tax, "slope": cmd_slope, "report": cmd_report}[args.action](args)


if __name__ == "__main__":
    sys.exit(main())
