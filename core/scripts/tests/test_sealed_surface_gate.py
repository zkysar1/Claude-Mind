"""Behavioural tests for the sealed-surface gate (, guard-7665; guard-1451: subprocess, not import).

These run the gate the way the hook runs it -- the real wrapper, a real process, the real stdin JSON --
because an import-level test cannot see the wrapper, the cheap leave, the stdin contract or the fail-open
path, which is where this shape has broken before. Fixtures are SYNTHETIC and domain-free: no real surface,
no game id. Every assertion that a call is APPROVED sits beside a positive control (the same shape, refused)
so a gate that refuses nothing cannot pass.
"""

import importlib.util
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))
import _sealed_surface_predicate as P  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

WRAPPER = SCRIPT_DIR / "sealed-surface-gate.sh"
AUDIT = SCRIPT_DIR / "sealed-surface-audit.py"
FENCE = "\x60" * 3
MARK = "REDACT-MARK"
WC = r"wc\s+-l\s*<\s*[^\s|;&<>$\x60()]+"

TREE = {
    "id": "vault-tree", "guard": "guard-test", "needles": ["sealed-tree"],
    "path_regexes": [r"sealed-tree/(?:inner|deep)(?![A-Za-z0-9_-])",
                     r"sealed-tree\b[^\n]*[/\s](?:inner|deep)(?![A-Za-z0-9_-])"],
    "redactor_markers": [MARK], "redactor_hint": "sed -E 's/x/y/' # " + MARK,
    "safe_forms": [WC],
    "deny_always_regexes": [r"\bcd\s+[^\n;&|]*sealed-tree/inner/[^\s;&|]+"],
    "always_message": "a cd makes the harness print the directory name, which no pipe reaches.",
}
PLAIN = {
    "id": "plain-file", "guard": "guard-test", "needles": ["secret-list"],
    "path_regexes": [r"reports/one/secret-list\.txt"], "redactor_markers": [], "safe_forms": [WC],
}
EXAMPLES = {
    "deny": [
        {"tool": "Bash", "input": {"command": "ls sealed-tree/inner/"}},
        {"tool": "Read", "input": {"file_path": "/x/sealed-tree/inner/f"}},
        {"tool": "Grep", "input": {"pattern": "p", "path": "/x/sealed-tree/deep"}},
        {"tool": "Glob", "input": {"pattern": "/x/sealed-tree/inner/*"}},
        {"tool": "Bash", "input": {"command": "cat reports/one/secret-list.txt"}},
        {"tool": "Read", "input": {"file_path": "/x/reports/one/secret-list.txt"}},
        {"tool": "Grep", "input": {"pattern": "p", "path": "/x/reports/one/secret-list.txt"}},
        {"tool": "Glob", "input": {"pattern": "/x/reports/one/secret-list.txt"}},
    ],
    "allow": [
        {"tool": "Bash", "input": {"command": "ls /tmp"}},
        {"tool": "Bash", "input": {"command": "( ls sealed-tree/inner/ ) 2>&1 | sed -E 's/x/y/' # " + MARK}},
        {"tool": "Read", "input": {"file_path": "/x/other"}},
    ],
}


def _cfg(surfaces=None, **extra):
    cfg = {"schema": 1, "enabled": True, "surfaces": [TREE, PLAIN] if surfaces is None else surfaces,
           "examples": EXAMPLES}
    cfg.update(extra)
    return cfg


def _write_cfg(tmp_path, cfg, name="sealed-surfaces.md"):
    p = tmp_path / name
    p.write_text("# doc\n\n" + FENCE + "json sealed-surfaces\n" + json.dumps(cfg) + "\n" + FENCE + "\n")
    return p


@pytest.fixture
def env(tmp_path):
    """(config path, cache path, env dict) with a fresh synthetic world config."""
    cfg = _write_cfg(tmp_path, _cfg())
    cache = tmp_path / "needles"
    e = dict(os.environ)
    e.update({"SEALED_SURFACES_CONFIG": str(cfg), "SEALED_SURFACES_CACHE": str(cache)})
    e.pop("SEALED_SURFACE_GATE_PY", None)
    return cfg, cache, e


def _run(env_t, payload=None, raw=None, extra_env=None):
    _cfgp, _cache, e = env_t
    e = dict(e)
    e.update(extra_env or {})
    data = raw if raw is not None else json.dumps(payload)
    return subprocess.run([BASH, WRAPPER.as_posix()], input=data, capture_output=True, text=True, env=e, timeout=60)


def _bash(cmd):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}}


def _denied(r):
    assert r.returncode == 0
    if not r.stdout.strip():
        return False
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def _reason(r):
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


# ---- Layer A: the decision -------------------------------------------------------------------------------

def test_unrelated_call_is_approved_untouched(env):
    r = _run(env, _bash("ls /tmp"))
    assert r.returncode == 0 and r.stdout.strip() == ""


def test_bash_naming_a_surface_is_refused_with_an_actionable_reason(env):
    r = _run(env, _bash("ls sealed-tree/inner/"))
    assert _denied(r)
    why = _reason(r)
    assert "vault-tree" in why and "guard-test" in why
    assert MARK in why                      # the redactor to put on the call
    assert P.DEFAULT_OVERRIDE in why        # the quote-only escape


def test_redactor_marker_clears_the_same_command(env):
    bare = "ls sealed-tree/inner/"
    assert _denied(_run(env, _bash(bare)))                                    # positive control
    assert not _denied(_run(env, _bash("( " + bare + " ) 2>&1 | sed -E 's/x/y/' # " + MARK)))


def test_wc_on_stdin_prints_no_name_and_is_allowed_but_a_path_argument_is_not(env):
    assert not _denied(_run(env, _bash("wc -l < sealed-tree/inner/f")))
    assert _denied(_run(env, _bash("wc -l sealed-tree/inner/f")))              # prints the path
    assert _denied(_run(env, _bash("wc -l < sealed-tree/inner/f; ls sealed-tree/inner")))   # not the WHOLE command


def test_override_token_allows_a_command_that_only_quotes_the_path(env):
    quoted = "echo 'see sealed-tree/inner/' "
    assert _denied(_run(env, _bash(quoted)))                                   # positive control
    assert not _denied(_run(env, _bash(quoted + P.DEFAULT_OVERRIDE)))


def test_cd_into_the_surface_is_refused_even_with_the_marker(env):
    cd = "( cd sealed-tree/inner/run-1 && ls ) 2>&1 | sed -E 's/x/y/' # " + MARK
    r = _run(env, _bash(cd))
    assert _denied(r)
    assert "makes the harness print the directory name" in _reason(r)
    # the same listing without the cd is cleared by the marker (positive control for the exception)
    assert not _denied(_run(env, _bash("( ls sealed-tree/inner/ ) 2>&1 | sed -E 's/x/y/' # " + MARK)))


def test_cd_to_the_tree_root_without_a_name_below_it_is_not_the_always_deny(env):
    r = _run(env, _bash("cd sealed-tree/inner && pwd # " + MARK))
    assert not _denied(r)


def test_a_path_wrapped_across_lines_is_joined_and_still_refused(env):
    # split INSIDE the token: only the joined text carries sealed-tree/inner (the same-line form cannot bridge a split word)
    assert _denied(_run(env, _bash("ls sealed-tr\\\nee/inner/")))
    assert not _denied(_run(env, _bash("ls sealed-tr\\\nee/other/")))          # negative control


def test_same_line_form_catches_a_cd_to_the_parent_then_a_listing(env):
    assert _denied(_run(env, _bash("cd /w/sealed-tree && ls inner")))
    assert not _denied(_run(env, _bash("cd /w/sealed-tree && ls other")))     # sibling: negative control


def test_a_sibling_directory_is_not_the_surface(env):
    assert not _denied(_run(env, _bash("ls sealed-tree/scripts/")))
    assert _denied(_run(env, _bash("ls sealed-tree/inner/")))


@pytest.mark.parametrize("tool,key,value", [
    ("Read", "file_path", "/x/sealed-tree/inner/f"),
    ("Grep", "path", "/x/sealed-tree/deep"),
    ("Grep", "glob", "sealed-tree/inner/*.txt"),
    ("Glob", "pattern", "/x/sealed-tree/inner/*"),
    ("Glob", "path", "/x/sealed-tree/deep"),
])
def test_read_grep_glob_on_a_surface_are_refused_no_redactor_can_sit_there(env, tool, key, value):
    r = _run(env, {"tool_name": tool, "tool_input": {key: value, "pattern": "p"} if key != "pattern" else {key: value}})
    assert _denied(r)
    assert "no redactor can sit on that tool" in _reason(r)


@pytest.mark.parametrize("tool,inp", [
    ("Read", {"file_path": "/x/other/f"}),
    ("Grep", {"pattern": "p", "path": "/x/other"}),
    ("Glob", {"pattern": "/x/other/*"}),
])
def test_read_grep_glob_elsewhere_are_approved(env, tool, inp):
    assert not _denied(_run(env, {"tool_name": tool, "tool_input": inp}))


def test_a_surface_with_no_redactor_form_is_not_cleared_by_another_surfaces_marker(env):
    cmd = "cat reports/one/secret-list.txt # " + MARK
    r = _run(env, _bash(cmd))
    assert _denied(r)
    assert "No redactor form exists" in _reason(r)
    # positive control: the same marker DOES clear the surface that declares it
    assert not _denied(_run(env, _bash("ls sealed-tree/inner/ # " + MARK)))


def test_unrelated_tools_and_malformed_inputs_are_approved(env):
    for payload in (
        {"tool_name": "Edit", "tool_input": {"file_path": "/x/sealed-tree/inner/f"}},
        {"tool_name": "Bash", "tool_input": None},
        {"tool_name": "Bash", "tool_input": {"command": 7}},
        {"tool_name": "Bash"},
        {"tool_input": {"command": "ls sealed-tree/inner/"}},
    ):
        assert not _denied(_run(env, payload))
    assert _denied(_run(env, _bash("ls sealed-tree/inner/")))                  # positive control


def test_a_json_unicode_escape_in_the_payload_still_reaches_the_decision(env):
    raw = '{"tool_name": "Bash", "tool_input": {"command": "echo \\u00e9; ls sealed-tree/inner/"}}'
    assert _denied(_run(env, raw=raw))


# ---- fail-open --------------------------------------------------------------------------------------------

def test_garbage_stdin_exits_zero_and_prints_nothing(env):
    r = _run(env, raw="not json")
    assert r.returncode == 0 and r.stdout.strip() == ""


def test_missing_config_approves_everything(env, tmp_path):
    cfg, cache, e = env
    e = dict(e, SEALED_SURFACES_CONFIG=str(tmp_path / "absent.md"))
    r = subprocess.run([BASH, WRAPPER.as_posix()], input=json.dumps(_bash("ls sealed-tree/inner/")),
                       capture_output=True, text=True, env=e, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == ""


@pytest.mark.parametrize("body", ["# doc with no block\n", FENCE + "json sealed-surfaces\n{not json\n" + FENCE + "\n",
                                  FENCE + "json sealed-surfaces\n" + json.dumps({"schema": 2, "surfaces": []}) + "\n" + FENCE + "\n"])
def test_unparseable_or_wrong_schema_config_approves(env, tmp_path, body):
    cfg, cache, e = env
    cfg.write_text(body)
    assert not _denied(_run(env, _bash("ls sealed-tree/inner/")))


def test_enabled_false_is_the_off_switch(env, tmp_path):
    cfg, cache, e = env
    _write_cfg(tmp_path, _cfg(enabled=False))
    assert not _denied(_run(env, _bash("ls sealed-tree/inner/")))
    _write_cfg(tmp_path, _cfg())                                                 # positive control: the same surfaces, enabled, refuse it
    assert _denied(_run(env, _bash("ls sealed-tree/inner/")))


def test_a_config_of_another_schema_is_not_enforced_even_with_live_surfaces(env, tmp_path):
    _write_cfg(tmp_path, dict(_cfg(), schema=2))
    assert not _denied(_run(env, _bash("ls sealed-tree/inner/")))
    _write_cfg(tmp_path, _cfg())                                                 # positive control: the same surfaces under schema 1 refuse it
    assert _denied(_run(env, _bash("ls sealed-tree/inner/")))


def test_a_surface_with_no_path_regexes_is_a_compile_error_not_a_silent_no_op(tmp_path):
    surfaces, errors = P.compile_surfaces(_cfg(surfaces=[dict(TREE, path_regexes=[]), PLAIN]))
    assert [s.id for s in surfaces] == ["plain-file"] and any("vault-tree" in e and "no path_regexes" in e for e in errors)


def test_a_surface_whose_regex_does_not_compile_is_skipped_and_the_others_still_hold(env, tmp_path):
    broken = dict(TREE, id="broken", path_regexes=["(unclosed"])
    _write_cfg(tmp_path, _cfg(surfaces=[broken, PLAIN]))
    assert _denied(_run(env, _bash("cat reports/one/secret-list.txt")))
    assert not _denied(_run(env, _bash("ls sealed-tree/inner/")))              # the broken surface is skipped
    _surfaces, errors = P.compile_surfaces(P.parse_config((tmp_path / "sealed-surfaces.md").read_text()))
    assert any("broken" in e for e in errors)                                  # and NAMED, not silent


@pytest.mark.parametrize("needle", ['a"b', "a\n", "a\\b", "\u00e9", "a|b"], ids=["quote", "trailing-newline", "backslash", "non-ascii", "pipe"])
def test_a_needle_that_json_or_the_cache_would_alter_is_rejected_at_compile(needle):
    # a trailing newline would split the two-line cache (the next needle becomes the config line), so it is refused too
    bad = dict(TREE, needles=[needle])
    surfaces, errors = P.compile_surfaces(_cfg(surfaces=[bad]))
    assert surfaces == [] and any("needle" in e for e in errors)
    ok, none = P.compile_surfaces(_cfg(surfaces=[dict(TREE, needles=["sealed-tree"])]))      # positive control: a plain needle compiles
    assert len(ok) == 1 and none == []


@pytest.mark.parametrize("key", ["redactor_markers", "tools", "path_regexes", "needles", "safe_forms", "deny_always_regexes"])
def test_a_string_where_a_list_belongs_is_a_compile_error_not_a_list_of_characters(key):
    bad = dict(TREE, **{key: "REDACT-MARK"})
    surfaces, errors = P.compile_surfaces(_cfg(surfaces=[bad]))
    assert surfaces == [] and any("vault-tree" in e and key in e and "must be a list" in e for e in errors)
    ok, none = P.compile_surfaces(_cfg(surfaces=[TREE]))                         # positive control: the list form compiles
    assert len(ok) == 1 and none == []


def test_needle_ere_escapes_specials_and_never_matches_when_empty():
    surfaces, _ = P.compile_surfaces(_cfg(surfaces=[dict(PLAIN, needles=["a.b", "c+d"])]))
    # the line-continuation alternative rides in every ERE: a payload holding that sequence is never left early
    assert set(P.needle_ere(surfaces).split("|")) == {P._CONTINUATION_ERE, r"a\.b", r"c\+d"}
    slash, _ = P.compile_surfaces(_cfg(surfaces=[dict(PLAIN, needles=["a/b"])]))
    assert r"a(/|\\\\)b" in P.needle_ere(slash)                                  # the payload holds a Windows separator as two backslashes
    ci, _ = P.compile_surfaces(_cfg(surfaces=[dict(PLAIN, needles=["ab"], path_regexes=["(?i)ab/x"])]))
    assert "[aA][bB]" in P.needle_ere(ci)                                        # a case-insensitive surface: the wrapper's match is byte-exact
    assert "[aA]" not in P.needle_ere(P.compile_surfaces(_cfg(surfaces=[dict(PLAIN, needles=["ab"])]))[0])   # control: a case-sensitive one is not folded
    assert P.needle_ere([]) == P.NEVER_MATCHES
    no_needle, _ = P.compile_surfaces(_cfg(surfaces=[dict(PLAIN, needles=[])]))
    assert P.needle_ere(no_needle) == ""                                       # undeclared: the prefilter must not leave early
    # ONE surface without needles disables the prefilter for ALL of them: the others' needles alone would skip a call naming it
    mixed, _ = P.compile_surfaces(_cfg(surfaces=[TREE, dict(PLAIN, needles=[])]))
    assert P.needle_ere(mixed) == ""


# ---- the cheap leave (the wrapper's cache) ----------------------------------------------------------------

def _marker_gate(tmp_path):
    ran = tmp_path / "ran"
    fake = tmp_path / "fake-gate.py"
    fake.write_text("import pathlib\npathlib.Path(%r).write_text('x')\n" % str(ran))
    return fake, ran


def _make_cache(cache, cfg, needle, delta_ns=0):
    """A cache the wrapper may trust: its mtime EQUALS the config's, as the body stamps it. A nonzero delta is a stale one, older or newer."""
    cache.write_bytes((needle + "\n" + str(cfg) + "\n").encode())
    t = cfg.stat().st_mtime_ns + delta_ns
    os.utime(cache, ns=(t, t))


def test_a_payload_with_no_needle_never_starts_the_gate_body(env, tmp_path):
    cfg, cache, _ = env
    fake, ran = _marker_gate(tmp_path)
    _make_cache(cache, cfg, "sealed-tree|secret-list")
    r = _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert r.returncode == 0 and not ran.exists()
    r = _run(env, _bash("ls sealed-tree/inner/"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})   # positive control
    assert r.returncode == 0 and ran.exists()


@pytest.mark.parametrize("delta_ns", [-50 * 10**9, 50 * 10**9], ids=["cache-older-than-config", "cache-newer-than-config"])
def test_a_cache_whose_mtime_is_not_the_configs_defeats_the_cheap_leave(env, tmp_path, delta_ns):
    cfg, cache, _ = env
    fake, ran = _marker_gate(tmp_path)
    _make_cache(cache, cfg, "sealed-tree|secret-list", delta_ns=delta_ns)
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert ran.exists()                                                          # the cache cannot be shown to describe THIS config: the body decides
    ran.unlink()
    _make_cache(cache, cfg, "sealed-tree|secret-list")                           # positive control: stamped equal, the same call leaves early
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert not ran.exists()


def test_a_config_swapped_in_with_an_older_mtime_is_not_masked_by_the_old_cache(env, tmp_path):
    cfg, cache, _ = env
    probe = "cat other/sealed.txt"
    assert not _denied(_run(env, _bash(probe)))                                  # warm: no surface names this path yet
    late = dict(PLAIN, id="late", needles=["sealed.txt"], path_regexes=[r"other/sealed\.txt"])
    _write_cfg(tmp_path, _cfg(surfaces=[late]))                                  # a different config lands at the same path ...
    t = cache.stat().st_mtime_ns - 50 * 10**9
    os.utime(cfg, ns=(t, t))                                                     # ... OLDER than the cache (a restore, a synced copy)
    assert _denied(_run(env, _bash(probe)))


def test_no_cache_means_the_body_decides(env, tmp_path):
    fake, ran = _marker_gate(tmp_path)
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert ran.exists()


def test_the_body_writes_the_cache_and_the_next_call_leaves_early(env, tmp_path):
    cfg, cache, _ = env
    assert not cache.exists()
    assert not _denied(_run(env, _bash("ls /tmp")))
    lines = cache.read_text().splitlines()
    assert lines[0] == P.needle_ere(P.compile_surfaces(P.parse_config(cfg.read_text()))[0])
    assert "sealed-tree" in lines[0] and "secret-list" in lines[0] and lines[1] == str(cfg)
    fake, ran = _marker_gate(tmp_path)
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert not ran.exists()


def test_a_world_with_no_config_pays_no_interpreter_after_the_first_call(env, tmp_path):
    cfg, cache, e = env
    absent = tmp_path / "absent.md"
    env2 = (absent, cache, dict(e, SEALED_SURFACES_CONFIG=str(absent)))
    assert not _denied(_run(env2, _bash("ls sealed-tree/inner/")))
    assert cache.read_text().splitlines()[0] == P.NEVER_MATCHES
    fake, ran = _marker_gate(tmp_path)
    _run(env2, _bash("ls sealed-tree/inner/"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert not ran.exists()
    # the config appears later: it is newer than the cache, so the body runs once and rebuilds it
    time.sleep(0.05)
    _write_cfg(tmp_path, _cfg(), name="absent.md")
    r = _run(env2, _bash("ls sealed-tree/inner/"))
    assert _denied(r)
    assert "sealed-tree" in cache.read_text().splitlines()[0]


@pytest.mark.parametrize("delta_ns", [-50 * 10**9, 50 * 10**9], ids=["older", "newer"])
def test_the_body_restamps_a_cache_with_the_right_content_but_the_wrong_mtime(env, delta_ns):
    cfg, cache, _ = env
    assert not _denied(_run(env, _bash("ls /tmp")))                              # the body writes the cache, stamped with the config's mtime
    assert cache.stat().st_mtime_ns == cfg.stat().st_mtime_ns
    t = cfg.stat().st_mtime_ns + delta_ns
    os.utime(cache, ns=(t, t))                                                   # same content, a mtime that is no longer the config's
    assert cache.stat().st_mtime_ns != cfg.stat().st_mtime_ns
    assert not _denied(_run(env, _bash("ls /tmp")))                              # the wrapper cannot leave early, so the body runs
    assert cache.stat().st_mtime_ns == cfg.stat().st_mtime_ns                    # and it re-stamps the cache to EQUAL the config's


def test_load_ex_reports_the_mtime_of_the_file_it_parsed_and_keeps_the_path_of_a_missing_one(tmp_path):
    p = _write_cfg(tmp_path, _cfg())
    cfg, surfaces, errors, path, mtime_ns = P.load_ex(str(p))
    assert cfg is not None and len(surfaces) == 2 and errors == [] and path == str(p) and mtime_ns == p.stat().st_mtime_ns
    gone = tmp_path / "gone.md"
    assert P.load_ex(str(gone)) == (None, [], [], str(gone), None)               # the would-be path survives, so the cache can hold it


def test_refresh_cache_rewrites_only_a_cache_that_is_not_current(tmp_path):
    p = _write_cfg(tmp_path, _cfg())
    cache = tmp_path / "needles"
    surfaces = P.load_ex(str(p))[1]
    assert P.refresh_cache(str(cache), str(p), surfaces) is True                 # absent: written, stamped with the config's mtime
    assert cache.stat().st_mtime_ns == p.stat().st_mtime_ns
    assert P.refresh_cache(str(cache), str(p), surfaces) is False                # current: left alone
    t = p.stat().st_mtime_ns + 50 * 10**9
    os.utime(cache, ns=(t, t))
    assert P.refresh_cache(str(cache), str(p), surfaces) is True                 # same content, wrong stamp: rewritten
    assert cache.stat().st_mtime_ns == p.stat().st_mtime_ns


def test_a_failed_cache_write_reports_false_and_leaves_no_temp_file(tmp_path):
    cache = tmp_path / "needles"
    cache.mkdir()                                                                # os.replace onto a directory fails
    surfaces, _ = P.compile_surfaces(_cfg())
    assert P.write_needle_cache(str(cache), str(tmp_path / "c.md"), surfaces) is False
    assert [p.name for p in tmp_path.iterdir()] == ["needles"]                   # no needles.<pid>.tmp left behind
    ok = tmp_path / "ok-needles"
    assert P.write_needle_cache(str(ok), str(tmp_path / "c.md"), surfaces) is True      # positive control: a writable path works
    assert ok.read_bytes().count(b"\r") == 0 and ok.read_bytes().endswith(b"\n")


def test_a_payload_holding_a_line_continuation_is_never_left_early(env, tmp_path):
    cfg, cache, _ = env
    assert not _denied(_run(env, _bash("ls /tmp")))                              # the body builds the cache
    fake, ran = _marker_gate(tmp_path)
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert not ran.exists()                                                      # control: this cache leaves early
    _run(env, _bash("echo a\\\nb"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert ran.exists()                                                          # a backslash-newline anywhere: the body decides


def test_a_path_wrapped_across_lines_is_refused_on_a_warm_cache_too(env):
    wrapped = "ls sealed-tr\\\nee/inner/"
    assert _denied(_run(env, _bash(wrapped)))                                    # cold: the body decides (and writes the cache)
    assert not _denied(_run(env, _bash("ls /tmp")))                              # the cache is warm now
    assert _denied(_run(env, _bash(wrapped)))                                    # and the wrapped path is still refused
    assert not _denied(_run(env, _bash("ls sealed-tr\\\nee/other/")))            # negative control: joined, but not the surface


def test_a_cache_with_crlf_line_ends_reads_like_an_lf_one(env, tmp_path):
    cfg, cache, _ = env
    fake, ran = _marker_gate(tmp_path)
    t = cfg.stat().st_mtime_ns
    cache.write_bytes(("sealed-tree|secret-list\r\n" + str(cfg) + "\r\n").encode())
    os.utime(cache, ns=(t, t))
    _run(env, _bash("cat reports/one/secret-list.txt"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert ran.exists()                                                          # the LAST needle still matches (a kept CR would make it "secret-list\r")
    ran.unlink()
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert not ran.exists()                                                      # control: the cache still leaves early for an unrelated call
    os.utime(cache, ns=(t + 50 * 10**9, t + 50 * 10**9))
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert ran.exists()                                                          # a stale CRLF cache is still stale: the config line kept no CR to hide it


def test_a_cache_whose_needle_is_not_a_valid_pattern_is_never_trusted(env, tmp_path):
    cfg, cache, _ = env
    fake, ran = _marker_gate(tmp_path)
    _make_cache(cache, cfg, "(unclosed")                                         # the leave helper reads an invalid pattern as "no match" and would leave
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert ran.exists()


@pytest.mark.parametrize("body", ["", "sealed-tree\n", "\n" + "x\n"], ids=["empty", "no-config-line", "no-needle-line"])
def test_a_cache_missing_a_line_is_never_trusted(env, tmp_path, body):
    cfg, cache, _ = env
    fake, ran = _marker_gate(tmp_path)
    cache.write_bytes(body.encode())
    t = cfg.stat().st_mtime_ns
    os.utime(cache, ns=(t, t))
    _run(env, _bash("ls /tmp"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert ran.exists()


def test_a_case_insensitive_surface_is_refused_on_a_warm_cache_in_any_case(env, tmp_path):
    ci = dict(TREE, path_regexes=[r"(?i)sealed-tree/(?:inner|deep)(?![A-Za-z0-9_-])"])
    _write_cfg(tmp_path, _cfg(surfaces=[ci, PLAIN]))
    assert not _denied(_run(env, _bash("ls /tmp")))                              # warm: the body builds the cache
    assert _denied(_run(env, _bash("ls SEALED-TREE/Inner/")))                    # a case variant still reaches the body
    assert not _denied(_run(env, _bash("ls /tmp")))
    _write_cfg(tmp_path, _cfg())                                                 # control: a case-sensitive surface does not claim that spelling
    assert not _denied(_run(env, _bash("ls SEALED-TREE/Inner/")))
    assert _denied(_run(env, _bash("ls sealed-tree/inner/")))


def test_a_windows_separator_in_a_path_tool_reaches_the_body_on_a_warm_cache(env, tmp_path):
    win = {"id": "win-tree", "guard": "guard-test", "needles": ["vault/runs"], "path_regexes": [r"vault/runs(?![A-Za-z0-9_-])"],
           "redactor_markers": [], "safe_forms": []}
    _write_cfg(tmp_path, _cfg(surfaces=[win]))
    assert not _denied(_run(env, _bash("ls /tmp")))                              # warm: the body builds the cache
    assert _denied(_run(env, {"tool_name": "Read", "tool_input": {"file_path": "C:\\w\\vault\\runs\\f"}}))     # the payload holds vault\\runs, the needle says vault/runs
    assert not _denied(_run(env, {"tool_name": "Read", "tool_input": {"file_path": "C:\\w\\vault\\other\\f"}}))   # sibling: negative control


@pytest.mark.parametrize("tool,inp", [
    ("Read", {"file_path": "C:\\w\\sealed-tree\\inner\\f"}),
    ("Grep", {"pattern": "p", "path": "C:\\w\\sealed-tree\\deep"}),
    ("Glob", {"pattern": "C:\\w\\sealed-tree\\inner\\*"}),
])
def test_a_windows_separator_in_a_path_tool_is_read_as_a_slash(env, tool, inp):
    assert _denied(_run(env, {"tool_name": tool, "tool_input": inp}))
    sibling = {k: (v.replace("inner", "other").replace("deep", "other") if isinstance(v, str) else v) for k, v in inp.items()}
    assert sibling != inp and not _denied(_run(env, {"tool_name": tool, "tool_input": sibling}))   # sibling: negative control


def test_a_tool_a_surface_adds_to_its_tools_is_refused_through_every_string_it_carries(env, tmp_path):
    extra = dict(TREE, tools=["Bash", "Read", "Grep", "Glob", "NotebookEdit"])
    _write_cfg(tmp_path, _cfg(surfaces=[extra, PLAIN]))
    hit = {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "/x/sealed-tree/inner/n.ipynb", "new_source": "x"}}
    r = _run(env, hit)
    assert _denied(r) and "NotebookEdit" in _reason(r)
    assert not _denied(_run(env, {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "/x/other/n.ipynb", "new_source": "x"}}))   # sibling
    _write_cfg(tmp_path, _cfg())                                                 # a surface that does not list the tool leaves it alone
    assert not _denied(_run(env, hit))


@pytest.mark.parametrize("body", ["import sys\nsys.exit(3)\n", "import sys\nsys.stderr.write('boom')\nsys.exit(1)\n", "raise RuntimeError('boom')\n"],
                         ids=["exit-3", "stderr-then-exit-1", "traceback"])
def test_a_failing_gate_body_still_approves_with_no_output_at_all(env, tmp_path, body):
    fake = tmp_path / "failing-gate.py"
    fake.write_text(body)
    r = _run(env, _bash("ls sealed-tree/inner/"), extra_env={"SEALED_SURFACE_GATE_PY": str(fake)})
    assert r.returncode == 0 and r.stdout.strip() == "" and r.stderr.strip() == ""
    assert _denied(_run(env, _bash("ls sealed-tree/inner/")))                    # positive control: the real body refuses the same call


# ---- Layer C: the audit ------------------------------------------------------------------------------------

def _registry(tmp_path, tools=("Bash", "Read", "Grep", "Glob"), command="bash $CLAUDE_PROJECT_DIR/core/scripts/sealed-surface-gate.sh"):
    reg = {"schema": 1, "hooks": {"PreToolUse": [
        {"matcher": t, "hooks": [{"type": "command", "command": command, "timeout": 10}]}
        for t in tools]}}
    p = tmp_path / "registry.json"
    p.write_text(json.dumps(reg))
    return p


def _audit(cfg, reg):
    r = subprocess.run([sys.executable, str(AUDIT), "--config", str(cfg), "--registry", str(reg), "--json"],
                       capture_output=True, text=True, timeout=180)
    return r.returncode, json.loads(r.stdout)


def test_audit_is_clean_when_the_controls_hold_and_the_hooks_are_wired(env, tmp_path):
    cfg, _cache, _e = env
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 0 and res["findings"] == [] and res["status"] == "ok"
    assert res["deny_examples"] == 8 and res["allow_examples"] == 3


def test_audit_names_a_tool_the_registry_does_not_wire(env, tmp_path):
    cfg, _cache, _e = env
    rc, res = _audit(cfg, _registry(tmp_path, tools=("Bash", "Read", "Grep")))
    assert rc == 1 and any(f.startswith("wiring_missing") and "Glob" in f for f in res["findings"])


def test_audit_catches_a_deny_example_the_gate_lets_through(env, tmp_path):
    cfg, _cache, _e = env
    ex = {"deny": EXAMPLES["deny"] + [{"tool": "Bash", "input": {"command": "ls /tmp"}}], "allow": EXAMPLES["allow"]}
    _write_cfg(tmp_path, _cfg(examples=ex))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith("deny_example_passed") for f in res["findings"])


def test_audit_catches_an_allow_example_the_gate_refuses(env, tmp_path):
    cfg, _cache, _e = env
    ex = {"deny": EXAMPLES["deny"], "allow": EXAMPLES["allow"] + [{"tool": "Bash", "input": {"command": "ls sealed-tree/inner/"}}]}
    _write_cfg(tmp_path, _cfg(examples=ex))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith("allow_example_refused") for f in res["findings"])


def test_audit_catches_a_needle_the_deny_examples_do_not_contain(env, tmp_path):
    cfg, _cache, _e = env
    _write_cfg(tmp_path, _cfg(surfaces=[dict(TREE, needles=["zz-not-in-any-payload"]), PLAIN]))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith("needle_gap") for f in res["findings"])
    # and the gap is visible end to end: the audit's gate runs share one cache, so the wrapper really left early on a deny example
    assert any(f.startswith("deny_example_passed") for f in res["findings"])


def test_audit_names_a_surface_that_has_no_positive_control(env, tmp_path):
    cfg, _cache, _e = env
    only_tree = {"deny": EXAMPLES["deny"][:4], "allow": EXAMPLES["allow"]}
    _write_cfg(tmp_path, _cfg(examples=only_tree))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any("surface_without_control" in f and "plain-file" in f for f in res["findings"])


def test_audit_reports_a_surface_that_does_not_compile(env, tmp_path):
    cfg, _cache, _e = env
    _write_cfg(tmp_path, _cfg(surfaces=[TREE, PLAIN, dict(PLAIN, id="broken", path_regexes=["(unclosed"])]))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith("compile_error") and "broken" in f for f in res["findings"])


def test_audit_with_no_config_is_clean_not_an_error(tmp_path):
    rc, res = _audit(tmp_path / "absent.md", _registry(tmp_path))
    assert rc == 0 and res["status"] == "no_config"


def test_audit_flags_an_unparseable_config(env, tmp_path):
    cfg, _cache, _e = env
    cfg.write_text("# no block\n")
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and res["status"] == "config_invalid"


def test_config_path_resolution_order(monkeypatch, tmp_path):
    """The seam, then an argument, then the exported world, then the world the bound agent resolves to, else None."""
    for k in ("SEALED_SURFACES_CONFIG", "WORLD_PATH", "WORLD_DIR"):
        monkeypatch.delenv(k, raising=False)
    rel = os.path.join("conventions", "sealed-surfaces.md")
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=tmp_path / "bound"))
    assert P.config_path() == os.path.join(str(tmp_path / "bound"), rel)
    monkeypatch.setenv("WORLD_DIR", str(tmp_path / "dir"))
    assert P.config_path() == os.path.join(str(tmp_path / "dir"), rel)               # WORLD_DIR outranks the world the bound agent resolves to
    monkeypatch.setenv("WORLD_PATH", str(tmp_path / "exported"))
    assert P.config_path() == os.path.join(str(tmp_path / "exported"), rel)          # WORLD_PATH outranks WORLD_DIR
    assert P.config_path(str(tmp_path / "arg")) == os.path.join(str(tmp_path / "arg"), rel)
    monkeypatch.setenv("SEALED_SURFACES_CONFIG", str(tmp_path / "seam.md"))
    assert P.config_path(str(tmp_path / "arg")) == str(tmp_path / "seam.md")
    monkeypatch.delenv("SEALED_SURFACES_CONFIG")
    monkeypatch.delenv("WORLD_PATH")
    monkeypatch.delenv("WORLD_DIR")
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=None))
    assert P.config_path() is None


def _bare_audit(tmp_path, world):
    """The audit as a direct command runs it: no config seam, no exported world, the bound agent's world stubbed to WORLD."""
    code = ("import runpy, sys, types; sys.modules['_paths'] = types.SimpleNamespace(WORLD_DIR=%r); "
            "sys.argv = ['audit', '--registry', %r]; runpy.run_path(%r, run_name='__main__')" % (world, str(_registry(tmp_path)), str(AUDIT)))
    e = {k: v for k, v in os.environ.items() if k not in ("SEALED_SURFACES_CONFIG", "WORLD_PATH", "WORLD_DIR")}
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, timeout=180)


def test_a_direct_audit_reads_the_bound_worlds_config_and_never_calls_an_unresolvable_world_clean(tmp_path):
    world = tmp_path / "world"
    (world / "conventions").mkdir(parents=True)
    _write_cfg(world / "conventions", _cfg())
    found = _bare_audit(tmp_path, str(world))
    assert found.returncode == 0 and "sealed-surface-audit: ok" in found.stdout, found.stdout + found.stderr
    blind = _bare_audit(tmp_path, None)
    assert blind.returncode == 2 and "nothing was checked" in blind.stdout, blind.stdout + blind.stderr


# ---- Layer C: what the audit refuses to call clean ----------------------------------------------------------

def _load_audit():
    """The audit module loaded in-process, so a test can pin one constant or collaborator of it (its file name is not importable)."""
    spec = importlib.util.spec_from_file_location("sealed_surface_audit_under_test", AUDIT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_audit_names_a_tool_a_surface_covers_but_no_deny_example_exercises(env, tmp_path):
    cfg, _cache, _e = env
    no_glob = [e for e in EXAMPLES["deny"] if not (e["tool"] == "Glob" and "secret-list" in json.dumps(e))]
    assert len(no_glob) == len(EXAMPLES["deny"]) - 1                             # the second surface's Glob control is the one removed
    _write_cfg(tmp_path, _cfg(examples={"deny": no_glob, "allow": EXAMPLES["allow"]}))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith("tool_without_control") and "plain-file" in f and "Glob" in f for f in res["findings"])


@pytest.mark.parametrize("which,finding", [("allow", "no_allow_examples"), ("deny", "no_deny_examples")])
def test_audit_requires_both_a_positive_and_a_negative_control(env, tmp_path, which, finding):
    cfg, _cache, _e = env
    ex = {"deny": EXAMPLES["deny"], "allow": EXAMPLES["allow"]}
    ex[which] = []
    _write_cfg(tmp_path, _cfg(examples=ex))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith(finding) for f in res["findings"])


def test_audit_flags_an_example_that_names_a_tool_no_surface_covers(env, tmp_path):
    cfg, _cache, _e = env
    ex = {"deny": EXAMPLES["deny"] + [{"tool": "bash", "input": {"command": "ls sealed-tree/inner/"}}], "allow": EXAMPLES["allow"]}
    _write_cfg(tmp_path, _cfg(examples=ex))                                      # the mistyped tool name never reaches the gate, so it proves nothing
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith("example_tool_unknown") and "bash" in f for f in res["findings"])


@pytest.mark.parametrize("examples,finding", [
    ("not-an-object", "examples_malformed"),
    ({"deny": "ls", "allow": EXAMPLES["allow"]}, "examples_malformed"),
    ({"deny": EXAMPLES["deny"] + [{"tool": 7, "input": {}}], "allow": EXAMPLES["allow"]}, "example_malformed"),
    ({"deny": EXAMPLES["deny"] + ["ls"], "allow": EXAMPLES["allow"]}, "example_malformed"),
    ({"deny": EXAMPLES["deny"], "allow": EXAMPLES["allow"] + [{"tool": "Bash", "input": "ls"}]}, "example_malformed"),
])
def test_audit_names_a_malformed_example_and_never_crashes(env, tmp_path, examples, finding):
    cfg, _cache, _e = env
    _write_cfg(tmp_path, _cfg(examples=examples))
    rc, res = _audit(cfg, _registry(tmp_path))                                   # _audit parses stdout as JSON: a traceback would fail right here
    assert rc == 1 and any(f.startswith(finding) for f in res["findings"])


def test_audit_names_a_surface_whose_list_field_is_a_string(env, tmp_path):
    cfg, _cache, _e = env
    _write_cfg(tmp_path, _cfg(surfaces=[dict(TREE, redactor_markers="REDACT-MARK"), PLAIN]))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1 and any(f.startswith("compile_error") and "redactor_markers" in f for f in res["findings"])


def test_audit_requires_a_control_and_wiring_for_every_tool_a_surface_adds(env, tmp_path):
    cfg, _cache, _e = env
    extra = dict(TREE, tools=["Bash", "Read", "Grep", "Glob", "NotebookEdit"])
    _write_cfg(tmp_path, _cfg(surfaces=[extra, PLAIN]))
    rc, res = _audit(cfg, _registry(tmp_path))
    assert rc == 1
    assert any(f.startswith("tool_without_control") and "NotebookEdit" in f for f in res["findings"])
    assert any(f.startswith("wiring_missing") and "NotebookEdit" in f for f in res["findings"])
    ex = {"deny": EXAMPLES["deny"] + [{"tool": "NotebookEdit", "input": {"notebook_path": "/x/sealed-tree/inner/n.ipynb"}}], "allow": EXAMPLES["allow"]}
    _write_cfg(tmp_path, _cfg(surfaces=[extra, PLAIN], examples=ex))
    rc, res = _audit(cfg, _registry(tmp_path, tools=("Bash", "Read", "Grep", "Glob", "NotebookEdit")))
    assert rc == 0 and res["findings"] == []                                     # positive control: a deny example and a wired hook make it clean


@pytest.mark.parametrize("command", [
    "bash $CLAUDE_PROJECT_DIR/core/scripts/sealed-surface-gate.sh.disabled",
    "bash $CLAUDE_PROJECT_DIR/core/scripts/old-sealed-surface-gate.sh",
], ids=["suffix", "prefix"])
def test_audit_wiring_needs_the_gates_exact_basename_not_a_substring(env, tmp_path, command):
    cfg, _cache, _e = env
    rc, res = _audit(cfg, _registry(tmp_path, command=command))
    assert rc == 1 and sum(1 for f in res["findings"] if f.startswith("wiring_missing")) == 4


def test_audit_wiring_accepts_a_quoted_path_and_an_env_prefix(env, tmp_path):
    cfg, _cache, _e = env
    rc, res = _audit(cfg, _registry(tmp_path, command='FOO=1 bash "$CLAUDE_PROJECT_DIR/my dir/core/scripts/sealed-surface-gate.sh"'))
    assert rc == 0 and res["findings"] == []


@pytest.mark.parametrize("content", [None, "{not json"], ids=["absent", "unparseable"])
def test_audit_reports_an_unreadable_registry_instead_of_calling_the_wiring_clean(env, tmp_path, content):
    cfg, _cache, _e = env
    reg = tmp_path / "unreadable-registry.json"
    if content is not None:
        reg.write_text(content)
    rc, res = _audit(cfg, reg)
    assert rc == 1 and any(f.startswith("registry_unreadable") for f in res["findings"])


def test_audit_calls_a_dangling_config_link_invalid_not_absent(tmp_path):
    link = tmp_path / "sealed-surfaces.md"
    try:
        link.symlink_to(tmp_path / "nowhere.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    rc, res = _audit(link, _registry(tmp_path))
    assert rc == 1 and res["status"] == "config_invalid"
    rc, res = _audit(tmp_path / "absent.md", _registry(tmp_path))                # control: nothing at all is the existence-gated no_config
    assert rc == 0 and res["status"] == "no_config"


def test_the_audit_never_writes_the_live_needle_cache(env, tmp_path):
    cfg, _cache, _e = env
    live = SCRIPT_DIR.parent / "logs" / "sealed-surface-needles"
    _audit(cfg, _registry(tmp_path))
    # a cache written by the audit's gate runs would carry this synthetic config's path on its second line
    assert str(cfg) not in (live.read_text(errors="replace") if live.exists() else "")


def test_audit_names_a_gate_that_exits_nonzero(env, tmp_path, monkeypatch):
    cfg, _cache, _e = env
    mod = _load_audit()
    fake = tmp_path / "fake" / "sealed-surface-gate.sh"
    fake.parent.mkdir()
    fake.write_text("#!/usr/bin/env bash\nexit 3\n")
    monkeypatch.setattr(mod, "GATE_SH", fake)
    res = mod.audit(str(cfg), str(_registry(tmp_path)))
    assert any(f.startswith("gate_nonzero") and "rc=3" in f for f in res["findings"])


def test_audit_names_a_needle_pattern_that_does_not_compile(env, tmp_path, monkeypatch):
    cfg, _cache, _e = env
    mod = _load_audit()
    assert not any(f.startswith("needle_invalid") for f in mod.audit(str(cfg), str(_registry(tmp_path)))["findings"])   # control: the real pattern is valid
    monkeypatch.setattr(P, "needle_ere", lambda surfaces: "(")
    res = mod.audit(str(cfg), str(_registry(tmp_path)))
    assert any(f.startswith("needle_invalid") for f in res["findings"])


def test_audit_names_a_path_regex_that_costs_too_much_on_a_long_line(env, tmp_path, monkeypatch):
    cfg, _cache, _e = env
    mod = _load_audit()
    assert not any(f.startswith("regex_slow") for f in mod.audit(str(cfg), str(_registry(tmp_path)))["findings"])      # control: the fixture regexes are cheap
    monkeypatch.setattr(mod, "SLOW_REGEX_S", -1.0)                               # every probe now counts as slow: the finding's plumbing, with no timing in it
    res = mod.audit(str(cfg), str(_registry(tmp_path)))
    slow = [f for f in res["findings"] if f.startswith("regex_slow")]
    assert any("vault-tree" in f and "path_regexes[" in f for f in slow) and any("plain-file" in f for f in slow)


def test_audit_bounds_a_path_regex_that_never_returns(env, tmp_path, monkeypatch):
    cfg, _cache, _e = env
    mod = _load_audit()
    monkeypatch.setattr(mod, "SLOW_TOTAL_S", 3)
    boom = dict(TREE, id="boom", path_regexes=[r"(?:[a-z-]+ ?)+!"])              # nested quantifier: exponential on a long run of its own needle
    _write_cfg(tmp_path, _cfg(surfaces=[boom, PLAIN]))
    t0 = time.time()
    res = mod.audit(str(cfg), str(_registry(tmp_path)))
    assert time.time() - t0 < 90
    assert any(f.startswith("regex_slow") and "did not finish" in f for f in res["findings"])


def test_the_real_registry_wires_the_gate_for_every_tool_the_default_surfaces_cover():
    mod = _load_audit()
    reg = mod.HR.load_json(mod.HR.registry_path())
    for t in P.DEFAULT_TOOLS:
        kids = mod.HR.select_children(reg, "PreToolUse", t)
        assert any(mod._runs_gate(k.get("command")) for k in kids), t
    assert not any(mod._runs_gate(k.get("command")) for k in mod.HR.select_children(reg, "PreToolUse", "NoSuchTool"))   # control: not wired everywhere
