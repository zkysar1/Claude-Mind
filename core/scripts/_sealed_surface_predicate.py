#!/usr/bin/env python3
"""Shared predicate for the sealed-surface gate -- THE SINGLE SOURCE OF TRUTH ().

A SEALED SURFACE is a set of paths whose directory names or file contents carry a value the console
must never print (a held-out identifier, a credential-bearing path). The world declares its surfaces
as DATA -- the fenced "json sealed-surfaces" block of world/conventions/sealed-surfaces.md -- so core names
no domain literal and a world without that file gets a gate that does nothing (existence-gated hook
slot, domain-hooks.md Pattern B).

Given ONE tool call (its name and its input) and that data, decide() answers: may this call run?
  Bash  : refused when the command text matches a surface's path_regexes unless the command carries
          one of the surface's redactor_markers (the outer redactor is on the call), is a safe_form
          (a command that prints no name), or carries the surface's override token (the command only
          QUOTES the path). A deny_always regex refuses even with a marker or the token (a channel no
          redactor reaches: the harness prints the new directory after a cd). A command that names no
          surface is judged as if it did when the payload's working directory matches the surface's
          path_regexes; it clears only by a marker, a safe_form, or a first clause that is an absolute cd out.
  Read, Grep, Glob : refused when the path input matches; no redactor can sit on those tools.
  Any tool: a text longer than MAX_INSPECT_CHARS is never run through a surface's regexes (their cost on such
          a text is not bounded); it is refused when it holds one of the surface's needles or the surface
          declares none.

Imported by BOTH sealed-surface-gate.py (Layer A, PreToolUse) and sealed-surface-audit.py (Layer C,
the config's own controls through the real wrapper). Do NOT inline this logic in either caller: a gate
and its detective that disagree each report the corpus clean for a different half of it.

FAIL-OPEN: any parse, regex or logic error approves. A surface whose regex does not compile is SKIPPED
and reported by compile_surfaces() so the audit can name it; a silent skip would be a hole.
"""

import json
import os
import re
import time

CONFIG_RELPATH = os.path.join("conventions", "sealed-surfaces.md")
DEFAULT_TOOLS = ("Bash", "Read", "Grep", "Glob")
DEFAULT_OVERRIDE = "SEALED_SURFACE_TEXT_ONLY"
NEVER_MATCHES = "SEALED_SURFACE_NEEDLE_NEVER_MATCHES"
# No surface regex runs over a text longer than this. The world writes the regexes, and a same-line form is quadratic in the length of its
# line: 0.69 CPU-s at 67 KB and 2.67 at 134 KB on the world's own surface (), against a hook timeout of 10 s that lets the call
# through. Over 228,515 Bash commands on one box the longest was 31,734 characters (99th percentile 5,427, none over 65,536), so the cap
# refuses nothing that was observed.
MAX_INSPECT_CHARS = 65536
# A needle must survive JSON encoding unchanged, or the wrapper's raw-payload prefilter could miss it.
# Matched with .match(): a "$" anchor would let a trailing newline through, and that newline would split the two-line cache.
_NEEDLE_OK = re.compile(r"[A-Za-z0-9._/@:=+ -]+\Z")
_BLOCK = re.compile(r"`{3}json[ \t]+sealed-surfaces[ \t]*\r?\n(?P<body>.*?)\r?\n`{3}", re.S)
_ERE_SPECIAL = re.compile(r"([.\[\]{}()*+?^$|\\])")
# A path wrapped across lines by a backslash-newline is JOINED by inspected_texts (as the shell joins it), but the JSON payload the wrapper
# prefilters holds it as the four characters \\\n, which splits every needle: a payload carrying that sequence is never left early.
_CONTINUATION_ERE = r"\\\\\\n"


def _list_field(raw, key):
    """A list-typed field of a surface, or () when absent. A bare string would be iterated per character (a marker "REDACT-MARK" would
    clear every command holding an R), so a non-list is an error the audit names, not a value."""
    v = raw.get(key)
    if v is None:
        return ()
    if not isinstance(v, (list, tuple)):
        raise ValueError("%s must be a list, got %s" % (key, type(v).__name__))
    return tuple(v)


class Surface:
    """One compiled surface. Plain attributes; built only by compile_surfaces()."""

    def __init__(self, raw):
        self.id = str(raw.get("id") or "unnamed")
        self.guard = str(raw.get("guard") or "")
        self.tools = tuple(str(t) for t in _list_field(raw, "tools")) or DEFAULT_TOOLS
        self.override = str(raw.get("override_token") or DEFAULT_OVERRIDE)
        self.markers = tuple(str(m) for m in _list_field(raw, "redactor_markers") if str(m))
        self.hint = str(raw.get("redactor_hint") or "")
        self.always_message = str(raw.get("always_message") or "")
        self.needles = tuple(str(n) for n in _list_field(raw, "needles"))
        self.path_res = tuple(re.compile(p) for p in _list_field(raw, "path_regexes"))
        self.safe_res = tuple(re.compile(p) for p in _list_field(raw, "safe_forms"))
        self.always_res = tuple(re.compile(p) for p in _list_field(raw, "deny_always_regexes"))
        # The wrapper's needle test is byte-exact, so a surface whose path regexes ignore case needs case-folded needles (needle_ere).
        self.ci = any(r.flags & re.IGNORECASE for r in self.path_res)


def parse_config(md_text):
    """The decoded config dict from the markdown file's json block, or None (absent, bad json, wrong schema)."""
    try:
        m = _BLOCK.search(md_text or "")
        if not m:
            return None
        cfg = json.loads(m.group("body"))
        if not isinstance(cfg, dict) or cfg.get("schema") != 1 or not isinstance(cfg.get("surfaces"), list):
            return None
        return cfg
    except Exception:
        return None


def compile_surfaces(cfg):
    """(surfaces, errors). A surface that fails to compile is skipped and named in errors."""
    surfaces, errors = [], []
    if not cfg or cfg.get("enabled", True) is False:
        return surfaces, errors
    for raw in cfg.get("surfaces") or []:
        try:
            s = Surface(raw)
            bad = [n for n in s.needles if not _NEEDLE_OK.match(n)]
            if bad:
                raise ValueError("needle not JSON-stable: " + repr(bad[0]))
            if not s.path_res:
                raise ValueError("no path_regexes")
            surfaces.append(s)
        except Exception as e:  # noqa: BLE001 -- reported, never raised
            errors.append("%s: %s" % ((raw or {}).get("id", "?") if isinstance(raw, dict) else "?", e))
    return surfaces, errors


_KEYS = {"Bash": ("command",), "Read": ("file_path",), "Grep": ("path", "glob"), "Glob": ("pattern", "path")}


def _leaf_strings(v, depth=0):
    """Every string a tool input carries, to a bounded depth."""
    if isinstance(v, str):
        yield v
    elif depth < 4 and isinstance(v, dict):
        for x in v.values():
            yield from _leaf_strings(x, depth + 1)
    elif depth < 4 and isinstance(v, (list, tuple)):
        for x in v:
            yield from _leaf_strings(x, depth + 1)


def inspected_texts(tool_name, tool_input):
    """The strings of one call that can name a path. A backslash-newline is JOINED (as the shell joins it), so a path wrapped across
    lines still matches. For every tool but Bash a backslash is a Windows path separator, so each text also gets a slash-spelled copy
    (inside a Bash command a backslash is an escape and is left alone). A tool outside the four built in, which a surface can add to its
    "tools" and the registry can wire, has no known path field and is read through every string it carries."""
    if not isinstance(tool_input, dict):
        return []
    keys = _KEYS.get(tool_name)
    vals = [tool_input.get(k) for k in keys] if keys else list(_leaf_strings(tool_input))
    out = []
    for v in vals:
        if isinstance(v, str) and v:
            t = v.replace("\\\n", "")
            out.append(t)
            if tool_name != "Bash" and "\\" in t:
                out.append(t.replace("\\", "/"))
    return out


_CONVENTION = "core/config/conventions/sealed-surfaces.md"


def _head(s):
    return "REFUSED (sealed-surface-gate" + ((", " + s.guard) if s.guard else "") + "): "


def _bash_reason(s):
    """The refusal for a command that names a surface. Built by concatenation, never a format string: a refusal that fails to build becomes an approval
    (guard-3803). It names only forms the gate accepts, and never the override token: a refusal that ends with its own exception is read as a procedure
    (guard-5502, rb-9686). The one exception, a note that only quotes the path, is in the convention this text points to."""
    msg = _head(s) + "this command names the sealed surface '" + s.id + "' and carries no outer redactor, so any name or line it prints can put a sealed value on the console."
    if s.markers:
        msg += " Wrap the WHOLE call and its stderr: ( <your command> ) 2>&1 | " + (s.hint or s.markers[0]) + " . Or run"
    else:
        msg += " No redactor form exists for this surface: run"
    msg += " a program that prints only counts or True/False and keep the sealed path off the command line (the program opens the surface itself; a command that names the path is refused whatever it runs)."
    if s.safe_res:
        msg += " A command shaped like a safe form the world declares (one that prints no name, such as a line count read from stdin) is also accepted."
    return msg + " The accepted forms and the one exception: " + _CONVENTION + "."


def _always_reason(s):
    return (
        "REFUSED (sealed-surface-gate%s): %s" % (
            (", " + s.guard) if s.guard else "",
            s.always_message or ("this command reaches '%s' by a channel no redactor can cover." % s.id)))


def _tool_reason(tool_name, s):
    return (
        "REFUSED (sealed-surface-gate%s): the %s tool would print raw names or contents from the sealed surface '%s', "
        "and no redactor can sit on that tool. Use Bash with the outer redactor on the whole call, or a program that "
        "prints only counts or True/False." % ((", " + s.guard) if s.guard else "", tool_name, s.id)
    )


def _cwd_reason(s):
    msg = (_head(s) + "the working directory of this shell is inside the sealed surface '" + s.id + "', so a bare listing or read here prints names from it, and this command carries "
           "no outer redactor. Leave first: start the command with an absolute cd to a directory outside the surface (cd /abs/path && ...)")
    if s.markers:
        msg += ", or wrap the WHOLE call and its stderr: ( <your command> ) 2>&1 | " + (s.hint or s.markers[0]) + " ."
    else:
        msg += "."
    return msg + " " + _CONVENTION + "."


def _over_cap_reason(s, n):
    return (_head(s) + "this text is " + str(n) + " characters long, over the " + str(MAX_INSPECT_CHARS) + " the gate reads (a longer text could not be checked in the time a hook has), "
            "and it may name the sealed surface '" + s.id + "'. Put the long body in a file with the Write tool and send a short command. " + _CONVENTION + ".")


def _holds_needle(s, text):
    """True when the text holds one of the surface's needles (case-folded for a case-insensitive surface), or the surface declares none: a text that cannot be ruled out may name it."""
    if not s.needles:
        return True
    hay = text.lower() if s.ci else text
    return any((n.lower() if s.ci else n) in hay for n in s.needles)


def _cwd_texts(cwd):
    """The payload's working directory as the path texts a surface's regexes are tried on: slash-spelled (it is a path, so a backslash is a separator), bare and with a trailing
    slash (a directory is named by its children). Empty when the payload carries none."""
    if not isinstance(cwd, str) or not cwd or len(cwd) > MAX_INSPECT_CHARS:
        return ()
    c = cwd.replace("\\", "/")
    return (c, c.rstrip("/") + "/")


_PATHCH = r"""[^\s;&|<>$\x60()'"\\]"""
# A command that opens by leaving: a lone cd, cd ~, or cd to an absolute path, then the end of the command, &&, ; or a new line. Nothing else leaves a working directory (a cd in a pipe runs in a subshell).
_LEAVE = re.compile(r"\s*cd(?:[ \t]+(?:--[ \t]+)?(?P<t>~|/" + _PATHCH + r"*|[A-Za-z]:/" + _PATHCH + r"*))?[ \t]*(?:\Z|&&|;|\r?\n)")


def _leaves(cmd, surfaces):
    """True when the command opens with a cd to home or to a directory that no surface's path_regexes match."""
    m = _LEAVE.match(cmd)
    if not m:
        return False
    t = m.group("t")
    if t is None or t == "~":
        return True
    return not any(r.search(c) for c in (t, t.rstrip("/") + "/") for s in surfaces for r in s.path_res)


def decide_ex(tool_name, tool_input, surfaces, cwd=None):
    """(reason, token_uses). reason is a REASON to refuse, or None to allow; token_uses names each surface whose override token was what let an allowed call through (empty when
    the call is refused, or the token was not needed). Same-call only: a PreToolUse gate has no cross-call state."""
    try:
        texts = inspected_texts(tool_name, tool_input)
        if not texts or not surfaces:
            return None, ()
        cwds = _cwd_texts(cwd) if tool_name == "Bash" else ()
        used = []
        for s in surfaces:
            if tool_name not in s.tools:
                continue
            big = [t for t in texts if len(t) > MAX_INSPECT_CHARS]
            if big and any(_holds_needle(s, t) for t in big):
                return _over_cap_reason(s, max(len(t) for t in big)), ()
            near = [t for t in texts if len(t) <= MAX_INSPECT_CHARS]
            if not any(r.search(t) for t in near for r in s.path_res):
                if cwds and any(r.search(c) for c in cwds for r in s.path_res):
                    cmd = texts[0]
                    if any(m in cmd for m in s.markers):
                        continue
                    if len(cmd) <= MAX_INSPECT_CHARS and (_leaves(cmd, surfaces) or any(r.fullmatch(cmd.strip()) for r in s.safe_res)):
                        continue
                    return _cwd_reason(s), ()
                continue
            if tool_name != "Bash":
                return _tool_reason(tool_name, s), ()
            cmd = near[0]
            if any(r.search(cmd) for r in s.always_res):
                return _always_reason(s), ()
            cleared = any(m in cmd for m in s.markers) or any(r.fullmatch(cmd.strip()) for r in s.safe_res)
            if s.override in cmd:
                if not cleared:
                    used.append(s.id)
                continue
            if cleared:
                continue
            return _bash_reason(s), ()
        return None, tuple(used)
    except Exception:
        return None, ()


def decide(tool_name, tool_input, surfaces, cwd=None):
    """Return a REASON to refuse, or None to allow: decide_ex without the token accounting."""
    return decide_ex(tool_name, tool_input, surfaces, cwd)[0]


TOKEN_LOG_NAME = "sealed-surface-token-uses"


def token_log_path():
    """Where the gate counts the calls an override token let through: SEALED_SURFACES_TOKEN_LOG, else core/logs/<name> beside the needle cache."""
    env = os.environ.get("SEALED_SURFACES_TOKEN_LOG")
    if env:
        return env
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", TOKEN_LOG_NAME)


def record_token_uses(tool_name, surface_ids, path=None):
    """Best effort, never raises: one JSON line per surface whose override token let a call through, stamped with naive UTC. A line names the tool and the surface and nothing the call
    held (a command that quotes a sealed path must not be copied into a log). The token is an honor-system escape, so its use is counted where the audit can read it."""
    try:
        p = path or token_log_path()
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        body = "".join(json.dumps({"at": stamp, "surface": str(sid), "tool": str(tool_name)}, sort_keys=True) + "\n" for sid in surface_ids)
        with open(p, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        return True
    except Exception:
        return False


def read_token_uses(path=None):
    """(count, last_at) of the token log; (0, None) when there is none or it cannot be read. A line that does not parse is not counted."""
    n, last = 0, None
    try:
        with open(path or token_log_path(), "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("at"):
                    n += 1
                    last = str(rec["at"])
    except OSError:
        return 0, None
    return n, last


def _needle_part(n, ci):
    """One needle as an ERE fragment: every special escaped; "/" also matches a JSON-escaped backslash (the payload holds a Windows
    separator as two); and, for a surface whose path regexes ignore case, every letter is a [xX] class (the wrapper's match is byte-exact)."""
    out = []
    for c in n:
        if c == "/":
            out.append(r"(/|\\\\)")
        elif ci and c.isalpha():
            out.append("[%s%s]" % (c.lower(), c.upper()))
        else:
            out.append(_ERE_SPECIAL.sub(r"\\\1", c))
    return "".join(out)


def needle_ere(surfaces):
    """One extended regex every refusable payload must match, or "" when any surface declares no needle
    (an undeclared needle means the prefilter must not leave early: correctness over speed). The regex always carries the line-continuation
    sequence too: a payload holding one is never left early, because inspected_texts joins what that sequence splits."""
    if not surfaces:
        return NEVER_MATCHES
    parts = [_CONTINUATION_ERE]
    for s in surfaces:
        if not s.needles:
            return ""
        parts.extend(_needle_part(n, s.ci) for n in s.needles)
    return "|".join(sorted(set(parts)))


def write_needle_cache(cache_path, cfg_path, surfaces, mtime_ns=None):
    """Best-effort atomic write: line 1 = needle ERE, line 2 = the config path it was built from. LF line ends on every platform (a
    text-mode write on Windows would leave a CR on each line the wrapper reads). When the config's mtime is known the file is stamped with
    exactly it, so the wrapper can test "built from THIS version of the config" with two builtin tests (see refresh_cache)."""
    tmp = None
    try:
        d = os.path.dirname(cache_path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = "%s.%d.tmp" % (cache_path, os.getpid())
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(needle_ere(surfaces) + "\n" + cfg_path + "\n")
        if mtime_ns is not None:
            os.utime(tmp, ns=(mtime_ns, mtime_ns))
        os.replace(tmp, cache_path)
        return True
    except Exception:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def _bound_world():
    """The world this agent is bound to, for a direct run that exports no WORLD_PATH (the gate wrapper always exports it)."""
    try:
        import _paths
        return str(_paths.WORLD_DIR) if _paths.WORLD_DIR else None
    except Exception:
        return None


def config_path(world_dir=None):
    """Where the world's config lives: SEALED_SURFACES_CONFIG, else <world>/conventions/sealed-surfaces.md (the argument, the exported
    WORLD_PATH or WORLD_DIR, or the world the bound agent resolves to), else None."""
    env = os.environ.get("SEALED_SURFACES_CONFIG")
    if env:
        return env
    w = world_dir or os.environ.get("WORLD_PATH") or os.environ.get("WORLD_DIR") or _bound_world()
    return os.path.join(w, CONFIG_RELPATH) if w else None


def load_ex(cfg_path=None):
    """(cfg, surfaces, errors, path, mtime_ns). Everything None/empty when there is no readable config. mtime_ns is read from the SAME
    handle the text is read through, and BEFORE it: an edit that lands between the two leaves the older stamp on the newer text, which
    the wrapper reads as stale (a rebuild), never the newer stamp on the older text (a cache trusted for a config it was not built from). Source: g-376-159."""
    p = cfg_path or config_path()
    if not p:
        return None, [], [], None, None
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            mtime_ns = os.fstat(fh.fileno()).st_mtime_ns
            cfg = parse_config(fh.read())
    except OSError:
        return None, [], [], p, None
    surfaces, errors = compile_surfaces(cfg)
    return cfg, surfaces, errors, p, mtime_ns


def load(cfg_path=None):
    """(cfg, surfaces, errors, path): load_ex without the mtime."""
    return load_ex(cfg_path)[:4]


def refresh_cache(cache_path, cfg_path, surfaces, mtime_ns=None):
    """Rewrite the wrapper's needle cache unless it is current: the same content AND an mtime EQUAL to the config's. Equal, not "newer":
    a config moved over the old one with an older mtime (a restore, a synced copy), or a slower writer that lost a race, leaves a cache
    newer than the config it does not describe, and the wrapper can tell that from a current one only by equality (-nt and -ot, both
    builtin). Any cache written before this stamp existed fails the test once and is rebuilt.
    With no config the cache holds the never-matching needle and the would-be config path, so a world that declares no surface pays no
    per-call interpreter start; a config added later makes the wrapper run this gate once to rebuild it."""
    try:
        want = needle_ere(surfaces) + "\n" + (cfg_path or "") + "\n"
        if mtime_ns is None and cfg_path:
            try:
                mtime_ns = os.stat(cfg_path).st_mtime_ns
            except OSError:
                mtime_ns = None
        try:
            with open(cache_path, "r", encoding="utf-8", newline="") as fh:
                same = fh.read() == want
            fresh = mtime_ns is None or os.stat(cache_path).st_mtime_ns == mtime_ns
            if same and fresh:
                return False
        except OSError:
            pass
        return write_needle_cache(cache_path, cfg_path or "", surfaces, mtime_ns)
    except Exception:
        return False
