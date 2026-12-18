#!/usr/bin/env python3
"""Layer C of the sealed-surface defense (): prove the world's controls through the REAL gate.

An inert gate and a clean corpus produce the same silence, and the gate fails open, so this is not optional.
It reads the world's conventions/sealed-surfaces.md and, for the config as it stands:

  1. every examples.deny entry is refused and every examples.allow entry is approved, each run through the
     production entry point (sealed-surface-gate.sh, a real process, the real stdin JSON), not through the
     predicate in-process (probe-with-canonical-code-path.md: canonical binary AND canonical invocation);
  2. every surface compiles, and every surface AND every tool it covers is named by at least one refused deny
     example (a control that names no surface and tool is unproven); at least one allow example exists (a gate
     that refuses everything must not pass); an example naming a tool no surface covers never reaches the gate
     and is a finding; a malformed example is a finding, not a crash;
  3. every deny example's raw payload holds a declared needle (or the line-continuation sequence the body joins),
     so the wrapper's cheap leave cannot skip it;
  4. the registry wires the gate on every tool a surface covers (Bash, Read, Grep and Glob by default): a
     command with a word whose basename is sealed-surface-gate.sh, not a substring;
  5. no path regex costs more than 3 CPU-seconds on a long line made of its own needle (CPU time drops the wait for a core,
     not the rate: one probe read 1.1 s on a fast core, 1.9 on a slow one and 2.2 with every other core busy, so a fixture
     stays two orders under the bound; timed in a child process with a hard bound: an exponential pattern would otherwise
     hang the check).

A world with no config FILE prints "no_config" and exits 0: the gate is an existence-gated slot, not a duty. A run that
cannot even resolve a world to look in exits 2 and says nothing was checked, so an unreachable config is never read as clean.

  py -3 core/scripts/sealed-surface-audit.py [--config PATH] [--registry PATH] [--json]

EXIT  0 clean (or no config file)  |  1 findings  |  2 usage, or no world path to look in
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import _sealed_surface_predicate as P  # noqa: E402
import hook_registry as HR  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

GATE_SH = SCRIPT_DIR / "sealed-surface-gate.sh"


def _run_gate(payload, cfg_path, cache_path, token_log=None):
    env = dict(os.environ)
    env["SEALED_SURFACES_CONFIG"] = cfg_path
    env["SEALED_SURFACES_CACHE"] = cache_path
    if token_log:
        env["SEALED_SURFACES_TOKEN_LOG"] = token_log   # an example that carries the token must not count as a use in the live log
    r = subprocess.run(bash_cmd(GATE_SH), input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)
    denied = False
    reason = ""
    try:
        out = json.loads(r.stdout) if r.stdout.strip() else {}
        hso = out.get("hookSpecificOutput") or {}
        denied = hso.get("permissionDecision") == "deny"
        reason = hso.get("permissionDecisionReason") or ""
    except ValueError:
        pass
    return r.returncode, denied, reason


KNOWN_TOOLS = frozenset(P.DEFAULT_TOOLS)
SLOW_REGEX_S = 3.0     # CPU seconds one path regex may cost over one long line built from its own needle. CPU time drops the wait for a core, not the rate: the same probe read 1.1 s on a fast core, 1.9 on a slow one, 2.2 with every other core busy ()
SLOW_TOTAL_S = 60      # the hard bound on the whole regex-cost child process
_PROBE_BYTES = P.MAX_INSPECT_CHARS   # the longest text decide() runs a regex over: the worst case the hook can see


def _runs_gate(cmd):
    """True when a registry command runs sealed-surface-gate.sh: the exact basename of one of its words, not a substring (a .disabled copy, a comment)."""
    try:
        return any(os.path.basename(tok) == GATE_SH.name for tok in shlex.split(cmd or ""))
    except ValueError:
        return False


def _examples(raw, kind, findings):
    """The usable entries of examples.<kind>. A malformed entry is a finding, never a crash and never a control that proves nothing."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        findings.append("examples_malformed: examples.%s must be a list, got %s" % (kind, type(raw).__name__))
        return []
    out = []
    for i, ex in enumerate(raw):
        if isinstance(ex, dict) and isinstance(ex.get("tool"), str) and isinstance(ex.get("input"), dict) and (ex.get("cwd") is None or isinstance(ex.get("cwd"), str)):
            out.append(ex)
        else:
            findings.append("example_malformed: %s[%d] needs a string tool, an object input and, when it has one, a string cwd" % (kind, i))
    return out


def _probe_main(cfg_path):
    """Child process of the regex-cost check: time every regex a surface declares (path_regexes and deny_always_regexes searched, safe_forms
    full-matched) over a line at the length cap, one JSON line per probe. The lines are made of the surface's own needles AND of its allow
    examples, because a same-line form backtracks hardest on a command that names the prefix and then fails to match, which is what an allow
    example is."""
    cfg, surfaces, _errors, _ = P.load(cfg_path)
    allow = [ex["input"]["command"] for ex in ((cfg or {}).get("examples") or {}).get("allow") or []
             if isinstance(ex, dict) and ex.get("tool") == "Bash" and isinstance(ex.get("input"), dict) and isinstance(ex["input"].get("command"), str) and ex["input"]["command"]]
    for s in surfaces:
        units = []
        for w in (list(s.needles) or [s.id])[:3]:
            units += [w + " ", w + "/"]
        units += [c + " " for c in allow[:12]]
        for unit in units:
            text = unit * max(1, _PROBE_BYTES // len(unit))
            for field, regexes, call in (("path_regexes", s.path_res, "search"), ("deny_always_regexes", s.always_res, "search"), ("safe_forms", s.safe_res, "fullmatch")):
                for i, r in enumerate(regexes):
                    t0 = time.process_time()
                    getattr(r, call)(text)
                    print(json.dumps({"surface": s.id, "field": field, "i": i, "unit": unit[:60], "bytes": len(text), "seconds": time.process_time() - t0}), flush=True)
    return 0


def _slow_regexes(cfg_path):
    """A path regex that backtracks on a long line stalls a hook that runs on every call, and the hook timeout then lets the call through.
    Each regex is timed in a CHILD process, a hard bound (an exponential pattern would never return), on lines made of its surface's own needles."""
    try:
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--probe-regexes", cfg_path],
                           capture_output=True, text=True, timeout=SLOW_TOTAL_S)
    except subprocess.TimeoutExpired:
        return ["regex_slow: the regex-cost probes did not finish in %d s (a path regex backtracks without bound on a long line of its own needle)" % SLOW_TOTAL_S]
    out = []
    for line in r.stdout.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("seconds", 0) > SLOW_REGEX_S:
            out.append("regex_slow: surface '%s' %s[%d] cost %.1f CPU-s on a %d-byte line of %r (keep each regex linear: a fixed literal, then a bounded lookahead)" % (
                d.get("surface"), d.get("field", "path_regexes"), d.get("i"), d["seconds"], d.get("bytes"), d.get("unit")))
    if r.returncode != 0 and not out:
        out.append("regex_probe_failed: rc=%s %s" % (r.returncode, (r.stderr or "")[-200:].strip()))
    return out


def audit(cfg_path, registry_path):
    findings = []
    if not cfg_path or not os.path.lexists(cfg_path):
        return {"config": cfg_path, "status": "no_config", "findings": []}
    cfg, surfaces, errors, _ = P.load(cfg_path)
    if cfg is None:
        return {"config": cfg_path, "status": "config_invalid", "findings": ["config_invalid: no readable, parseable json sealed-surfaces block with schema 1"]}
    for e in errors:
        findings.append("compile_error: " + e)
    examples = cfg.get("examples")
    if examples is not None and not isinstance(examples, dict):
        findings.append("examples_malformed: examples must be an object with deny and allow lists")
        examples = {}
    examples = examples or {}
    deny_ex = _examples(examples.get("deny"), "deny", findings)
    allow_ex = _examples(examples.get("allow"), "allow", findings)
    if not deny_ex:
        findings.append("no_deny_examples: the config carries no positive control")
    if not allow_ex:
        findings.append("no_allow_examples: the config carries no negative control, so a gate that refuses everything would pass")
    known = KNOWN_TOOLS | {t for s in surfaces for t in s.tools}
    needle = P.needle_ere(surfaces)
    named = set()          # surface ids named by a refused deny example
    controlled = set()     # (surface id, tool) pairs named by a refused deny example
    with tempfile.TemporaryDirectory() as td:
        cache = os.path.join(td, "needles")
        for kind, items in (("deny", deny_ex), ("allow", allow_ex)):
            for i, ex in enumerate(items):
                tool = ex.get("tool")
                tag = "%s[%d] %s" % (kind, i, tool)
                if tool not in known:
                    findings.append("example_tool_unknown: %s names a tool no surface covers, so it never reaches the gate and proves nothing" % tag)
                    continue
                payload = {"tool_name": tool, "tool_input": ex.get("input")}
                if isinstance(ex.get("cwd"), str):
                    payload["cwd"] = ex["cwd"]   # the shell's working directory, as the harness puts it in the hook payload
                rc, denied, reason = _run_gate(payload, cfg_path, cache, os.path.join(td, "token-uses"))
                if rc != 0:
                    findings.append("gate_nonzero: %s rc=%s" % (tag, rc))
                if kind == "deny":
                    if not denied:
                        findings.append("deny_example_passed: " + tag)
                    for s in surfaces:
                        if "'%s'" % s.id in reason:
                            named.add(s.id)
                            controlled.add((s.id, tool))
                    if needle and needle != P.NEVER_MATCHES:
                        try:
                            if not re.search(needle, json.dumps(payload)):
                                findings.append("needle_gap: %s holds no declared needle, the wrapper's cheap leave would skip it" % tag)
                        except re.error as e:
                            findings.append("needle_invalid: %s" % e)
                elif denied:
                    findings.append("allow_example_refused: " + tag)
    for s in surfaces:
        if s.id not in named:
            findings.append("surface_without_control: '%s' is named by no deny example" % s.id)
            continue
        for t in s.tools:
            if (s.id, t) not in controlled:
                findings.append("tool_without_control: surface '%s' covers %s but no refused deny example for that tool names it" % (s.id, t))
    tools = sorted({t for s in surfaces for t in s.tools})
    try:
        reg = HR.load_json(registry_path)
        for t in tools:
            kids = HR.select_children(reg, "PreToolUse", t)
            if not any(_runs_gate(k.get("command")) for k in kids):
                findings.append("wiring_missing: no PreToolUse hook runs sealed-surface-gate.sh for %s" % t)
    except Exception as e:  # noqa: BLE001
        findings.append("registry_unreadable: %s" % e)
    if surfaces:
        findings.extend(_slow_regexes(cfg_path))
    uses, last = P.read_token_uses()
    return {"config": cfg_path, "status": "ok" if not findings else "findings", "surfaces": [s.id for s in surfaces],
            "deny_examples": len(deny_ex), "allow_examples": len(allow_ex), "tools": tools, "findings": findings,
            "token_uses": {"count": uses, "last": last}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config")
    ap.add_argument("--registry")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--probe-regexes", metavar="CONFIG", help=argparse.SUPPRESS)   # internal: the child of the regex-cost check
    a = ap.parse_args(argv)
    if a.probe_regexes:
        return _probe_main(a.probe_regexes)
    cfg_path = a.config or P.config_path()
    if not cfg_path:
        print("sealed-surface-audit: unresolved (no --config, no SEALED_SURFACES_CONFIG, no world path for this agent): nothing was checked")
        return 2
    registry_path = a.registry or HR.registry_path()
    res = audit(cfg_path, registry_path)
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        print("sealed-surface-audit: %s (%s)" % (res["status"], res.get("config")))
        for f in res["findings"]:
            print("  FINDING " + f)
        if res["status"] == "ok":
            print("  %d surface(s), %d deny and %d allow control(s) held through the real gate; wired for %s" % (
                len(res["surfaces"]), res["deny_examples"], res["allow_examples"], ", ".join(res["tools"])))
        tu = res.get("token_uses")
        if tu:
            print("  override token: %d use(s) counted in %s%s (each is a call the token let through that nothing else would have)" % (
                tu["count"], P.token_log_path(), (", last at " + tu["last"]) if tu["last"] else ""))
    return 1 if res["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
