"""Census of credential-bearing arguments on a command line, for the credential-in-argv ratchet tests ().

WHY. An argument of a child process is part of its command line, which every local user can read from
/proc/<pid>/cmdline for the life of the call. A credential passed as a header argument (curl -H), a user argument
(-u), a data argument (-d) or a URL query is therefore visible to ps, a /proc scan, a crash dump and a support bundle.
The remedy is to hand the credential over as a curl config (-K) on stdin or on a private descriptor.

WHAT IT READS, said out loud because a scan that does not say is not believed (guard-7000):
  * a whole-line `#` comment in .sh/.py/.yaml is NOT counted - it describes the call, it is not the call;
  * every line of a .md file IS counted - an example in a document is a copyable instruction;
  * string regions and docstrings in code files ARE counted (there is no tokenizer here) - excuse one in the
    caller's allowlist, with a reason, rather than rewording the documentation.

Two layers make a census rather than a grep (rb-6464):
  * residue - every counted hit is either allowlisted or reported;
  * allowlist integrity - an entry must match exactly ONE counted line. Zero means the source was reworded and the
    entry now excuses nothing; two or more means it is absorbing new lines. `in_flight` marks a fix that is delivered
    but not yet merged into the tree being scanned; such an entry may match zero lines, never two.

Pure functions, no environment reads and no network: a caller passes the roots and the allowlist.
"""
import os
import re
from typing import NamedTuple

_NAME = r"(?:Authorization|[A-Za-z-]*api-?key|X-Auth[A-Za-z-]*)"
_VARISH = r"(?:auth|token|key|hdr|header|cred)"
_FLAG_H = r"(?-i:-H|--header)"  # the flag is case-sensitive (-h is --help); the header name is not

PATTERNS = {
    "G0": re.compile(_FLAG_H + r"[\s=]*[\"']?" + _NAME, re.I),
    "G1": re.compile(_FLAG_H + r"[\s=]+(?:\\|\"|')+" + _NAME, re.I),
    "G2": re.compile(_FLAG_H + r"[\s=]+[\"']?\$\{?[A-Za-z_]*" + _VARISH, re.I),
    "G3": re.compile(r"curl[^|#]*\s(?-i:-u|--user|--oauth2-bearer)[\s=]+[\"']?[^\s]*\$", re.I),
    "GURL": re.compile(r"(?:https?://)[^ \"']*[?&](?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|token|secret|key|"
                       r"password)=[^ \"'&]*(?:\$|\{)", re.I),
    "G4A": re.compile(r"[\"']" + _FLAG_H + r"[\"']\s*,\s*[rRfFbB]{0,2}[\"']" + _NAME, re.I),
    "G4B": re.compile(r"[\"']" + _FLAG_H + r"[\"']\s*,\s*[A-Za-z_][\w.\[\]\"']*" + _VARISH, re.I),
    # A data argument carrying a credential: the PARAMETER name looks like one (api_key=$X) or the VARIABLE does ($MY_TOKEN).
    # The short flags -d and -F are also shell test and grep flags, so they count only on a line that names curl; the
    # long flags are curl's own and count on a continuation line too.
    # A credential handed to a helper script as a POSITIONAL argument (): an interpreter, a script path, any
    # arguments, then a variable whose name looks like a credential. Every other pattern here needs a curl flag, so a
    # helper that took the key as argv[2] was invisible. The fix is an environment prefix (KEY="$KEY" py -3 x.py ...).
    "G6": re.compile(r"(?:python3?|py\s+-3|node|ruby|bash|sh)\s+\"?[^\s\"']*\.(?:py|sh|js)\"?"
                     r"(?:\s+\"[^\"]*\"|\s+'[^']*'|\s+[^\s\"'|;&<>`]+)*?\s+\"?\$\{?[A-Za-z_]*"
                     r"(?:api_?key|operator_key|token|secret|passw)", re.I),
    "G5": re.compile(r"(?:--(?:data(?:-raw|-binary|-urlencode|-ascii)?|form(?:-string)?)|curl[^|#]*\s(?-i:-d|-F))[\s=]+[\"']?"
                     r"(?:[^\"'\s]*(?:key|token|secret|passw|cred|bearer|jwt)[^\"'\s]*=\$"
                     r"|[^\"'\s]*\$\{?[A-Za-z_]*(?:key|token|secret|passw|cred|bearer|jwt))", re.I),
}

# A line without any of a pattern's literals cannot match it; checking the literal first keeps a scan of the whole
# tree to a few seconds.
_PREFILTER = {
    "G0": ("-H", "--header"), "G1": ("-H", "--header"), "G2": ("-H", "--header"),
    "G3": ("curl",), "GURL": ("://",), "G4A": ("-H", "--header"), "G4B": ("-H", "--header"),
    "G5": ("--data", "--form", "curl"),
    "G6": (".py", ".sh", ".js"),
}

# The positive controls: per pattern, lines that MUST match it. Placeholders only - no real header or credential name.
# The flags are filled in at import (@H@ and friends) so this file holds no counted line of its own; a census that finds
# its own controls would need an exemption for the tool that defines it.
_FILL = {"@H@": "-H", "@OB@": "--oauth2-bearer", "@DU@": "--data-urlencode", "@D@": "-d", "@Q@": "?", "@PY@": "py", "@SH@": "bash"}


def _fill(line):
    for token, flag in _FILL.items():
        line = line.replace(token, flag)
    return line


CONTROLS = {k: tuple(_fill(x) for x in v) for k, v in {
    "G0": ('curl -sS @H@ "X-Api-Key: $SOME_VALUE" https://example.invalid/x',
           'curl -sS @H@"Authorization: Bearer $SOME_VALUE" https://example.invalid/x'),
    "G1": ('cmd = "curl @H@ \\"Authorization: Bearer $SOME_VALUE\\" https://example.invalid/x"',),
    "G2": ('curl @H@ "$AUTH_HEADER_VALUE" https://example.invalid/x',),
    "G3": ('curl -sS @OB@ $SOME_VALUE https://example.invalid/x',),
    "GURL": ('curl -s "https://example.invalid/x@Q@api_key=$SOME_VALUE"',),
    "G4A": ('subprocess.run(["curl", "@H@", f"Authorization: Bearer {value}", url])',),
    "G4B": ('subprocess.run(["curl", "@H@", auth_header, url])',),
    "G6": ('@PY@ -3 "$DIR/helper.py" "$PAYLOAD_JSON" "$SOME_API_KEY"',
           '@SH@ ./helper.sh --flag value $SOME_TOKEN'),
    "G5": ('curl -sS @DU@ "api_key=$SOME_VALUE" https://example.invalid/x',
           '@DU@ "x=$MY_SECRET" \\',
           'curl -sS @D@ "x=$MY_TOKEN" https://example.invalid/x'),
}.items()}

# The known-negative controls (rb-9711): the fixed shapes, ordinary header and data arguments, and the shell tests and
# greps that a bare -d or -F also is (each of the last three was a live false positive before G5 required curl).
DEFUSED = (
    'header = "X-Api-Key: $SOME_VALUE"',
    'curl -sS -K - https://example.invalid/x <<AYOCFG',
    'curl -K /dev/fd/3 "$@" 3<<<"header = \\"Authorization: Bearer ${tok}\\""',
    'curl -sS -H "Content-Type: application/json" -d \'{"a":1}\' https://example.invalid/x',
    'curl -H "Accept: application/json" https://example.invalid/x',
    'curl -sS -d "{\\"name\\":\\"$item_name\\"}" https://example.invalid/x',
    'curl -sS --data-urlencode "q=$QUERY" https://example.invalid/x',
    'grep -h "authorization" file.txt',
    'if [ ! -d "$ROOT/$ENV_KEY" ]; then echo missing; fi',
    'DIRCHK=$(test -d $SP/$RUN_KEY && echo PRESENT || echo ABSENT)',
    'grep -F "$SOME_KEY" file.log | tail -5',
    'SOME_API_KEY="$SOME_API_KEY" py -3 "$DIR/helper.py" "$PAYLOAD_JSON"',
)

SCAN_EXTS = (".sh", ".py", ".md", ".yaml")
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".history", "worktrees"}
_OPAQUE = re.compile(r"[A-Za-z0-9_\-\.]{28,}")


class Hit(NamedTuple):
    label: str
    rel: str
    lineno: int
    pattern: str
    kind: str   # "code" | "comment" | "doc"
    text: str   # the full stripped line; use redact() before printing it


class Allow(NamedTuple):
    label: str
    rel: str
    text: str   # the stripped line, exactly
    reason: str
    in_flight: bool = False


def redact(text):
    """A line safe to print: an opaque run of 28+ characters that is not a variable reference is replaced."""
    return _OPAQUE.sub(lambda m: m.group(0) if m.group(0).startswith("$") else "<LONG>", text.strip())[:160]


def line_kind(rel, line):
    if rel.endswith(".md"):
        return "doc"
    s = line.lstrip()
    return "comment" if s.startswith("#") and not s.startswith("#!") else "code"


def matching_patterns(line):
    return [k for k, rx in PATTERNS.items() if any(s in line for s in _PREFILTER[k]) and rx.search(line)]


def _walk(root, skip_tests):
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in _SKIP_DIRS)
        if skip_tests and "tests" in d.split(os.sep):
            dirs[:] = []
            continue
        for f in sorted(files):
            if f.endswith(SCAN_EXTS):
                yield os.path.join(d, f)


def scan(roots):
    """roots: iterable of (label, path, skip_tests). Returns (hits, stats); stats[label] = {"files", "bytes"}.

    A missing root yields zero files and says so in stats - the caller decides whether that is acceptable.
    """
    hits, stats = [], {}
    for label, root, skip_tests in roots:
        files = size = 0
        for path in _walk(str(root), skip_tests):
            try:
                with open(path, "rb") as fh:
                    text = fh.read().decode("utf-8", "replace")
            except OSError:
                continue
            files += 1
            size += len(text)
            rel = os.path.relpath(path, str(root)).replace(os.sep, "/")
            for n, line in enumerate(text.splitlines(), 1):
                for pat in matching_patterns(line):
                    hits.append(Hit(label, rel, n, pat, line_kind(rel, line), line.strip()))
        stats[label] = {"files": files, "bytes": size}
    return hits, stats


def reconcile(hits, allow):
    """Returns (unlisted, stale, ambiguous).

    unlisted  - counted lines (a line matching several patterns counts once) that no allowlist entry excuses;
    stale     - entries that match no counted line and are not in_flight;
    ambiguous - (entry, [line keys]) for entries that match more than one counted line.
    """
    lines = {}
    for h in hits:
        if h.kind != "comment":
            lines.setdefault((h.label, h.rel, h.lineno), h)
    used, stale, ambiguous = set(), [], []
    for a in allow:
        want = (a.label, a.rel, a.text.strip())
        matched = [k for k, h in lines.items() if (h.label, h.rel, h.text.strip()) == want]
        if not matched and not a.in_flight:
            stale.append(a)
        elif len(matched) > 1:
            ambiguous.append((a, matched))
        used.update(matched)
    unlisted = [h for k, h in sorted(lines.items()) if k not in used]
    return unlisted, stale, ambiguous


def describe(hits):
    return "\n".join("  %s:%s:%d [%s/%s] %s" % (h.label, h.rel, h.lineno, h.pattern, h.kind, redact(h.text)) for h in hits)
