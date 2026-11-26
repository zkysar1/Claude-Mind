r"""Single source of truth: "would this Bash command print secret VALUES from an environment source?"

Imported by xtrace-credential-gate.py (Layer A -- the second check of that PreToolUse[Bash] hook; the first is xtrace).
Layer B is guard-6847 and guard-1563 themselves; no rule file was added. The measurement below was made by shipping
this file to each Body and calling prints_secret_values over its transcript's Bash calls -- do that again to re-measure,
and never copy the predicate inline: a copy drifts from what the gate enforces.

THE HAZARD (guard-6847, guard-1563). An env file, /proc/<pid>/environ and a shell's own environment are
credential stores. A command that prints one of them filtered by a PREFIX, a substring or nothing at all writes
every secret it matches into a transcript that persists. MEASURED 2026-11-26 over an 11-Body worker fleet, 3 days,
~36,600 tool calls: 6 calls printed secret-named values this way -- a whole env file numbered with `grep -n ""`,
`cat <env file> | grep -n "STORAGE\|ENVIRONMENT\|..."`, `env | sort | grep -i "agent\|home\|path"`, a daemon's
environ -- each one written to read ONE config value. Both guardrails were correct; neither is read at the moment
of use, which is why this check lives in a hook.

WHAT STAYS ALLOWED -- guard-6847's own INSTEAD, so the deny never removes a way to get the answer:
  - names only:   `... | cut -d= -f1`, `awk -F= '{print $1}'` (or `print $1, length($2)`)
  - masked:       a sed substitution that consumes the value to the end of the line: `sed 's/=.*/=<masked>/'`
  - presence:     `grep -c`, `grep -q`, `grep -l`, `wc`, `env-read.sh has NAME`
  - exact names:  `grep -E '^(STORAGE_BACKEND|AGENT_NAME)=' <source>` when no named key is secret-like
  - not printed:  output sent to a file or /dev/null, a read inside `$( )` (captured), `source <env file>`

WHAT IT CANNOT SEE (stated so a pass is not over-read): a value printed by a LATER command from a file this one
wrote (`env | grep X > f; cat f` passes), an interpreter that prints the source (`python3 -c 'print(open(...))'`),
a variable echoed by name (`echo $SOME_TOKEN`), a recursive grep over a directory that holds an env file, and a
`while read` loop fed from a source (its body is not analysed). A command it cannot tokenize is approved: the
hook fails open.
"""

import os
import re
import shlex

# `.env`, `.env.local`, `.env.<word>`, never the committed templates.
_DOTENV_BASENAME = re.compile(r"^\.env(?:\.(?!(?:example|sample|template|dist)$)[A-Za-z0-9_-]+)?$")
_ENVIRON_PATH = re.compile(r"^/proc/[^/\s]+/environ$")

# A key whose VALUE must not be printed: guard-1563's list plus API keys. An access key ID is an identifier and
# safe by class, so a bare `KEY` inside a name does not make it secret (`..._ACCESS_KEY_ID` stays printable).
SECRET_NAME = re.compile(r"SECRET|PASSW|TOKEN|PRIVATE|CREDENTIAL|AUTH|(?:^|_)API_?KEY|(?:^|_)KEY$")

_GREP = {"grep", "egrep", "fgrep", "zgrep", "rg"}
_SED = {"sed", "gsed"}
_AWK = {"awk", "gawk", "mawk", "nawk"}
# Readers that print their file operands (all operands are files).
_PLAIN_READERS = {"cat", "tac", "head", "tail", "less", "more", "nl", "sort", "uniq", "strings", "od", "xxd",
                  "hexdump", "column", "paste", "fold", "fmt", "rev", "cut", "diff", "bat", "batcat"}
# Words that only introduce or group a command; the verb is the next word.
_PREFIX_WORDS = {"(", "{", "!", "if", "then", "else", "elif", "do", "while", "until", "time", "command",
                 "builtin", "exec", "nohup", "sudo", "nice", "ionice"}
# A redirect into one of these closes a compound command whose body this module does not analyse.
_COMPOUND_ENDS = {"done", "fi", "esac", "}", ")"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIR = re.compile(r"^(\d*|&)?(>>|>&|<&|<>|>|<)(.*)$")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_NOT_PRINTED = {"/dev/null"}
_PRINTED_FILES = {"/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd/1", "/dev/fd/2"}


def _strip_heredocs(cmd):
    """Drop every heredoc body: its text is data handed to a command, never a command."""
    out, pending = [], []
    for line in cmd.split("\n"):
        if pending:
            if line.strip() == pending[0]:
                pending.pop(0)
            continue
        out.append(line)
        pending.extend(m.group(2) for m in _HEREDOC.finditer(line))
    return "\n".join(out)


def _match_close(s, i):
    """s[i] is just past an opening `$(`, `<(` or `>(`; return the index just past its matching `)`."""
    depth, q = 1, None
    while i < len(s):
        c = s[i]
        if q:
            if c == "\\" and q == '"':
                i += 2
                continue
            if c == q:
                q = None
        elif c in "'\"":
            q = c
        elif c == "\\":
            i += 2
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ValueError("unbalanced substitution")


def _pipelines(cmd):
    """Split a command into pipelines of stages at the top level. Every substitution body is replaced by one
    placeholder word, so a read whose output is captured is never seen as printed. Raises ValueError on input
    it cannot balance."""
    pipes, stages, buf = [], [], []
    i, n, q = 0, len(cmd), None

    def cut_stage():
        stages.append("".join(buf))
        buf.clear()

    def cut_pipe():
        cut_stage()
        pipes.append(stages[:])
        stages.clear()

    while i < n:
        c = cmd[i]
        if q == "'":
            buf.append(c)
            if c == "'":
                q = None
            i += 1
            continue
        if q == '"':
            if c == "\\" and i + 1 < n:
                buf.append(cmd[i:i + 2])
                i += 2
                continue
            if cmd.startswith("$(", i):
                i = _match_close(cmd, i + 2)
                buf.append("__SUBST__")
                continue
            if c == "`":
                j = cmd.find("`", i + 1)
                if j < 0:
                    raise ValueError("unbalanced backtick")
                buf.append("__SUBST__")
                i = j + 1
                continue
            buf.append(c)
            if c == '"':
                q = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            buf.append(cmd[i:i + 2])
            i += 2
            continue
        if c in "'\"":
            q = c
            buf.append(c)
            i += 1
            continue
        if c == "#" and (not buf or buf[-1][-1:] in " \t"):
            j = cmd.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in "$<>" and cmd.startswith("(", i + 1):
            i = _match_close(cmd, i + 2)
            buf.append("__SUBST__")
            continue
        if c == "`":
            j = cmd.find("`", i + 1)
            if j < 0:
                raise ValueError("unbalanced backtick")
            buf.append("__SUBST__")
            i = j + 1
            continue
        if cmd.startswith("||", i) or cmd.startswith("&&", i):
            cut_pipe()
            i += 2
            continue
        if cmd.startswith("|&", i):
            cut_stage()
            i += 2
            continue
        if c == "|":
            cut_stage()
            i += 1
            continue
        if c in ";\n":
            cut_pipe()
            i += 1
            continue
        if c == "&" and not (buf and buf[-1][-1:] in "<>") and not cmd.startswith("&>", i):
            cut_pipe()
            i += 1
            continue
        buf.append(c)
        i += 1
    if q:
        raise ValueError("unbalanced quote")
    cut_pipe()
    return [[s for s in p if s.strip()] for p in pipes if any(s.strip() for s in p)]


def _parse_stage(stage):
    """Words, input-redirect targets, and whether stdout goes somewhere that is not printed."""
    words = shlex.split(stage, posix=True)
    args, ins, to_file = [], [], False
    i = 0
    while i < len(words):
        w = words[i]
        m = _REDIR.match(w)
        if m:
            fd, op, target = m.group(1) or "", m.group(2), m.group(3)
            if not target and i + 1 < len(words) and op not in (">&", "<&"):
                target = words[i + 1]
                i += 1
            if op == "<":
                ins.append(target)
            elif op in (">", ">>") and fd in ("", "1", "&") and target not in _PRINTED_FILES:
                to_file = True
            i += 1
            continue
        args.append(w)
        i += 1
    return args, ins, to_file


def _verb_and_rest(args):
    i = 0
    while i < len(args):
        w = args[i]
        if _ASSIGN.match(w) or w in _PREFIX_WORDS:
            i += 1
            continue
        if w == "timeout":
            i += 1
            while i < len(args) and args[i].startswith("-"):
                i += 2 if args[i] in ("-s", "-k", "--signal", "--kill-after") else 1
            i += 1
            continue
        break
    if i >= len(args):
        return None, []
    verb, rest = os.path.basename(args[i]), args[i + 1:]
    if verb == "env":
        j = 0
        while j < len(rest):
            r = rest[j]
            if r in ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"):
                j += 2
            elif r.startswith("-") or _ASSIGN.match(r):
                j += 1
            else:
                return _verb_and_rest(rest[j:])
        return "env", []
    return verb, rest


def _is_source_path(p):
    return bool(_DOTENV_BASENAME.match(os.path.basename(p.rstrip("/"))) or _ENVIRON_PATH.match(p))


def _split_opts(verb, rest):
    """(options, patterns given by -e/--regexp or a script given by -e/-f, positional operands)."""
    opts, given, operands = [], [], []
    takes_value = {"-e", "--regexp", "-f", "--file", "-m", "--max-count", "-A", "-B", "-C", "-d", "-F", "-f",
                   "--delimiter", "--fields", "--expression", "-v"} if verb in _AWK else \
                  {"-e", "--regexp", "-f", "--file", "-m", "--max-count", "-A", "-B", "-C", "-d", "--delimiter",
                   "-f", "--fields", "--expression", "--include", "--exclude", "-g", "--glob", "-t", "--type"}
    i = 0
    while i < len(rest):
        r = rest[i]
        if r == "--":
            operands.extend(rest[i + 1:])
            break
        if r.startswith("-") and len(r) > 1:
            if r in ("-e", "--regexp", "--expression") and i + 1 < len(rest):
                given.append(rest[i + 1])
                opts.append(r)
                i += 2
                continue
            if r.startswith("--expression=") or r.startswith("--regexp="):
                given.append(r.split("=", 1)[1])
                opts.append(r)
                i += 1
                continue
            if r in takes_value and i + 1 < len(rest):
                opts.extend([r, rest[i + 1]])
                i += 2
                continue
            opts.append(r)
            i += 1
            continue
        operands.append(r)
        i += 1
    return opts, given, operands


def _file_operands(verb, rest):
    if verb in _PLAIN_READERS:
        return [r for r in _split_opts(verb, rest)[2]]
    if verb in _GREP or verb in _SED or verb in _AWK:
        opts, given, operands = _split_opts(verb, rest)
        has_script = bool(given) or "-f" in opts or "--file" in opts
        return operands if has_script else operands[1:]
    return []


def _is_dump(verb, rest):
    if verb == "env":
        return True
    names = [r for r in rest if not r.startswith("-")]
    if verb == "printenv":
        return not names
    if verb == "export":
        return not names
    if verb in ("declare", "typeset"):
        flags = "".join(r[1:] for r in rest if r.startswith("-"))
        return not names and ("x" in flags or "p" in flags)
    return False


def _opt_value(rest, short, long_):
    for i, r in enumerate(rest):
        if r == short or r == long_:
            return rest[i + 1] if i + 1 < len(rest) else None
        if r.startswith(long_ + "="):
            return r.split("=", 1)[1]
        if r.startswith(short) and len(r) > len(short) and not r.startswith("--"):
            return r[len(short):]
    return None


def _masks_value(script):
    """A sed `s` command whose regex holds `=` and runs `.*` to the end of the line: it replaces the value, keeping
    at most what its replacement puts back (`s/=.*//`, `s/=.*/=<masked>/`, `s/\\(TOKEN\\)=.*/\\1=<m>/`)."""
    m = re.match(r"^s(.)(.*?)(?<!\\)\1", script)
    if not m:
        return False
    regex = m.group(2)
    return "=" in regex and re.search(r"\.\*\$?$", regex) is not None


def _reduces(verb, rest):
    """True when this stage's output can hold no value: names only, a count, or nothing."""
    if verb == "wc":
        return True
    if verb in _GREP:
        shorts = "".join(r[1:] for r in rest if r.startswith("-") and not r.startswith("--"))
        longs = {r.split("=", 1)[0] for r in rest if r.startswith("--")}
        return bool(set(shorts) & set("cqlL")) or bool(longs & {"--count", "--quiet", "--silent",
                                                                  "--files-with-matches",
                                                                  "--files-without-match"})
    if verb == "cut":
        d, f = _opt_value(rest, "-d", "--delimiter"), _opt_value(rest, "-f", "--fields")
        return d == "=" and f is not None and re.fullmatch(r"1(?:-1)?", f) is not None
    if verb in _SED:
        opts, given, operands = _split_opts(verb, rest)
        if any(o.startswith("--in-place") or (o.startswith("-") and not o.startswith("--") and "i" in o)
               for o in opts):
            return True
        scripts = given or operands[:1]
        return any(_masks_value(s) for s in scripts)
    if verb in _AWK:
        fs = _opt_value(rest, "-F", "--field-separator")
        prog = next((r for r in _split_opts(verb, rest)[2]), "")
        bare = re.sub(r"length\(\s*\$\d+\s*\)", "", prog)
        return fs == "=" and re.search(r"print\s+\$1\s*(?:[,;}]|$)", bare) is not None and "$0" not in bare \
            and not re.search(r"\$[2-9]", bare)
    return False


_NAME = r"[A-Za-z_][A-Za-z0-9_]*"


def _exact_names(verb, rest):
    """The key names a grep stage selects when every pattern is an exact `NAME=` (optionally `^`-anchored, or an
    alternation `^(A|B)=`); None when the stage is not such a selection."""
    if verb in _SED:
        opts, given, operands = _split_opts(verb, rest)
        scripts = given or operands[:1]
        if "-n" not in opts or len(scripts) != 1:
            return None
        ere = scripts[0].replace("\\(", "(").replace("\\)", ")").replace("\\|", "|")
        m = re.fullmatch(r"/\^?\(?(" + _NAME + r"(?:\|" + _NAME + r")*)\)?=[^/]*/p", ere)
        return m.group(1).split("|") if m else None
    if verb not in _GREP:
        return None
    opts, given, operands = _split_opts(verb, rest)
    shorts = "".join(o[1:] for o in opts if o.startswith("-") and not o.startswith("--"))
    if "v" in shorts or "--invert-match" in opts:
        return None
    patterns = given or operands[:1]
    if not patterns:
        return None
    names = []
    for p in patterns:
        ere = p.replace("\\(", "(").replace("\\)", ")").replace("\\|", "|")
        m = re.fullmatch(r"\^?\((" + _NAME + r"(?:\|" + _NAME + r")*)\)=.*", ere)
        if m:
            names.extend(m.group(1).split("|"))
            continue
        alts = ere.split("|")
        for a in alts:
            m = re.fullmatch(r"\^?(" + _NAME + r")=.*", a)
            if not m:
                return None
            names.append(m.group(1))
    return names


def _secret_names(names):
    return [x for x in names if SECRET_NAME.search(x.upper())]


def _source_of(verb, rest, ins):
    for p in ins:
        if _is_source_path(p):
            return p
    if verb is None:
        return None
    if _is_dump(verb, rest):
        return verb
    for p in _file_operands(verb, rest):
        if _is_source_path(p):
            return p
    return None


_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}


def _inner_command(rest):
    for i, r in enumerate(rest):
        if r.startswith("-") and not r.startswith("--") and "c" in r[1:]:
            return rest[i + 1] if i + 1 < len(rest) else None
    return None


def _pipeline_finding(stages, depth):
    parsed = []
    for s in stages:
        args, ins, to_file = _parse_stage(s)
        verb, rest = _verb_and_rest(args)
        parsed.append((verb, rest, ins, to_file))
    for k, (verb, rest, ins, _) in enumerate(parsed):
        if verb in _SHELLS and depth < 3:
            inner = _inner_command(rest)
            reason = prints_secret_values(inner, _depth=depth + 1) if inner else None
            if reason:
                return reason
        if verb == "printenv":
            named = [r for r in rest if not r.startswith("-")]
            if named and _secret_names(named):
                return "printenv of a secret-named variable ({})".format(", ".join(_secret_names(named)))
        if verb in _COMPOUND_ENDS:
            continue
        src = _source_of(verb, rest, ins)
        if not src:
            continue
        for v2, r2, _i2, f2 in parsed[k:]:
            if f2 or (v2 and _reduces(v2, r2)):
                break
            names = _exact_names(v2, r2)
            if names is not None:
                secret = _secret_names(names)
                if secret:
                    return "{} selected by a secret-named key ({})".format(src, ", ".join(secret))
                break
        else:
            return "{} printed with no names-only reduction and no exact-name selection".format(src)
    return None


def prints_secret_values(command, _depth=0):
    """A one-line reason when `command` would print secret values from an environment source, else None.
    Never raises: a command it cannot tokenize returns None (the hook fails open)."""
    if not command or not isinstance(command, str):
        return None
    if "env" not in command and "export" not in command and "declare" not in command and "typeset" not in command:
        return None
    try:
        for stages in _pipelines(_strip_heredocs(command)):
            reason = _pipeline_finding(stages, _depth)
            if reason:
                return reason
    except (ValueError, IndexError):
        return None
    return None
