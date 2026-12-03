r"""Extract provenance records from a PostToolUse[WebFetch|WebSearch] payload.

Reads the hook JSON on stdin, writes the session id on line 1 and then one
`kind<TAB>value` record per line.

WHY THIS IS A FILE AND NOT AN INLINE `python3 -c` IN THE HOOK. The URL-scanning
regex needs a character class containing both quote characters and backslashes.
Embedded in a double-quoted bash string that is unwritable: bash rewrites `\"`
to `"` and leaves `\s` alone, so the program python receives is not the program
that was authored — and because a PostToolUse hook swallows stderr, the result
is a hook that exits 0 and silently records nothing (measured, g-357-43). A
separate file passes the bytes through untouched and is directly testable.

RESULT_CAP bounds the work one tool call can cause.
"""
import json
import os
import re
import sys

# Deliberately permissive on the left, trimmed on the right: match to the first
# whitespace, then peel the delimiters and punctuation that commonly abut a URL
# inside serialized JSON or prose.
_URL_RE = re.compile(r"https?://\S+")
_TRAILING = "\"'<>)]},.;:\\"


# GIT AND GH READS (). A source read through `git show` or `gh` leaves the
# same blind spot the curl branch closed: Q4 then reports `decorative-citation` on a
# file or a pull request the session genuinely read (measured on five independent
# PR reviews, 2026-11-23 to 2026-12-01). This records the read, and it records ONLY a
# WHOLE one, which is guard-6205's line between the two halves: a command that
# fetches the whole resource is honest provenance, while a pipe, a redirect, a
# filter flag or a truncated output is a fragment and records nothing.
#
# THREE GATES, all required, and each fails CLOSED because a miss here is a false
# alarm while an over-record is a laundered citation (guard-1901):
#   1. the command names a literal git blob or a gh pull/issue/API READ, with no
#      variable, glob, pipe, redirect (a bare `2>&1` and `2>/dev/null` are not
#      filters) or heredoc anywhere in it. A merge, a comment, a POST (a gh api field
#      with no method is one), --web and any projection flag (--json, --jq, --template,
#      --name-only) are not reads. A tree or a contents directory listing is not a read
#      of the files under it;
#   2. the response says the session SAW the output: a non-empty stdout, not
#      interrupted and not an error line. The tool_response is not always in the
#      payload (deploy-detect-hook.sh), so an absent one records nothing, and the
#      Bash tool cuts output past about 30,000 characters, so a longer one records
#      nothing either;
#   3. a bare pull request number is resolved only against the payload's own
#      working directory, and not after a `cd` or beside GH_REPO or GH_HOST, which move it.
# RESIDUAL LIMIT, as for curl above: this records that a whole-resource read ran and
# returned output, not that the output supports the claim.
_WHOLE_MAX = 29000
_REPO_KIND = "repo"
_PR_URL_RE = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/(?:pull|issues)/\d+")
_REMOTE_RE = re.compile(r"github\.com[:/](?P<o>[\w.-]+)/(?P<n>[\w.-]+?)(?:\.git)?/?$")
_OWNER_NAME_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_]\w*=")
_FAILED_OUT_RE = re.compile(r"\s*(?:fatal|error|gh):|\s*\{\s*\"message\"", re.IGNORECASE)
_FAILED_ERR_RE = re.compile(r"^\s*(?:fatal|error|gh):", re.IGNORECASE | re.MULTILINE)
# The verbs whose stdout IS a read of the named pull request or issue. merge, comment, review,
# edit, close, reopen and ready print a confirmation, and a confirmation is not a read.
_GH_PR_VERBS = frozenset({"view", "diff", "checks", "create"})
# Flags that make a gh command a projection of the resource, a write, or no read at all.
_GH_NOT_A_READ = frozenset({"--web", "-w", "--json", "--jq", "-q", "--template", "-t",
                            "--name-only", "--input", "--silent", "--hostname"})
# Flags that take a value, so the value is never mistaken for the endpoint or the number.
_GH_VALUE_FLAGS = frozenset({"-R", "--repo", "-X", "--method", "-H", "--header", "-f", "--raw-field",
                             "-F", "--field", "-q", "--jq", "-t", "--template", "--json", "--input",
                             "--cache", "--hostname", "-p", "--preview"})


def _cap():
    try:
        return int(os.environ.get("RESULT_CAP", "10"))
    except ValueError:
        return 10


def _delivered(payload):
    """The stdout the session saw, or None when it did not see a whole, successful one."""
    resp = payload.get("tool_response")
    if not isinstance(resp, dict) or resp.get("interrupted"):
        return None
    # A response that says it was cut or spilled to a file is not the whole output.
    if any(resp.get(k) for k in resp if "persist" in k.lower() or "truncat" in k.lower()):
        return None
    out = resp.get("stdout")
    if not isinstance(out, str) or not out.strip() or len(out) >= _WHOLE_MAX:
        return None
    if _FAILED_OUT_RE.match(out):
        return None
    err = resp.get("stderr")
    if isinstance(err, str) and _FAILED_ERR_RE.search(err):
        return None
    return out


def _segments(command):
    """The command as token lists, one per simple command; None when stdout is filtered.

    A pipe, an output redirect (except a stderr discard), an input redirect, a heredoc
    or a background `&` means what the session saw is not the whole resource. A whole-line
    comment is skipped; a comment after code, or any word that opens with `#` (a quoted one
    cannot be told from a comment here), returns None, because it can hide either of those.
    """
    import shlex
    segs = []
    for line in command.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""  # a `#` inside a word (a path, a URL fragment) stays in the word
        try:
            toks = list(lex)
        except ValueError:
            return None
        if any(t.startswith("#") for t in toks):
            return None  # a comment after code can hide a pipe or a second command
        cur, i = [], 0
        while i < len(toks):
            t = toks[i]
            if t and all(c in "();<>|&" for c in t):
                if t in ("&&", "||", ";"):
                    if cur:
                        segs.append(cur)
                    cur = []
                elif (t == ">" and cur and cur[-1] == "2" and i + 1 < len(toks)
                      and toks[i + 1] == "/dev/null") or (
                        t == ">&" and cur and cur[-1] == "2" and i + 1 < len(toks)
                        and toks[i + 1] == "1"):
                    cur.pop()
                    i += 1
                else:
                    return None
            else:
                cur.append(t)
            i += 1
        if cur:
            segs.append(cur)
    return segs


def _strip_env(seg):
    i = 0
    while i < len(seg) and _ENV_ASSIGN_RE.match(seg[i]):
        i += 1
    return seg[i:]


def _name(seg):
    toks = _strip_env(seg)
    if not toks:
        return ""
    base = toks[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def _git_blob(seg):
    """["<rev>:<path>"] for `git show <rev>:<path>` and `git cat-file -p|blob <rev>:<path>`."""
    toks = _strip_env(seg)
    i = 1
    while i < len(toks):
        if toks[i] in ("-C", "-c"):
            i += 2
        elif (toks[i] == "--no-pager" or toks[i].startswith("--git-dir=")
              or toks[i].startswith("--work-tree=")):
            i += 1
        else:
            break
    rest = toks[i:]
    if len(rest) == 2 and rest[0] == "show":
        spec = rest[1]
    elif len(rest) == 3 and rest[0] == "cat-file" and rest[1] in ("-p", "blob"):
        spec = rest[2]
    else:
        return []
    rev, sep, path = spec.partition(":")
    if not sep or not rev or not path or rev.startswith("-") or path.endswith("/"):
        return []
    if any(c in spec for c in "$`*?[]{}\\"):
        return []
    return [spec]


def _origin_repo(cwd):
    """"owner/name" of the origin remote of the repository at `cwd`, or None."""
    import subprocess
    try:
        r = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"],
                           capture_output=True, text=True, timeout=3)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    m = _REMOTE_RE.search((r.stdout or "").strip()) if r.returncode == 0 else None
    return f"{m.group('o')}/{m.group('n')}" if m else None


def _is_listing(stdout):
    """True when stdout is a contents-API directory listing: rows naming a type and a path."""
    s = stdout.lstrip()
    if not s.startswith("["):
        return False
    try:
        rows = json.loads(s)
    except ValueError:
        return False
    return isinstance(rows, list) and bool(rows) and all(
        isinstance(r, dict) and "type" in r and "path" in r for r in rows)


def _gh_api(endpoint, flags, stdout):
    if {n for n, _ in flags} & _GH_NOT_A_READ:
        return []
    method = next((v for n, v in flags if n in ("-X", "--method")), None)
    fields = [v for n, v in flags if n in ("-f", "--raw-field", "-F", "--field") and v]
    # gh sends a POST whenever a field is given and no method is, so a field alone is a write.
    if (method or ("POST" if fields else "GET")).upper() != "GET":
        return []
    ep = endpoint
    if ep.startswith("https://api.github.com/"):
        ep = ep[len("https://api.github.com/"):]
    ep = ep.lstrip("/")
    m = re.search(r"[?&]ref=([^&#]+)", ep)
    ref = m.group(1) if m else next((v[4:] for v in fields if v.startswith("ref=")), "")
    ep = ep.split("?", 1)[0].split("#", 1)[0]
    parts = ep.split("/")
    if len(parts) < 3 or parts[0] != "repos" or not all(re.fullmatch(r"[\w.@~%+-]+", p) for p in parts):
        return []
    owner, name = parts[1], parts[2]
    vals = ["https://api.github.com/" + ep]
    sect = parts[3] if len(parts) > 3 else ""
    num = parts[4] if len(parts) > 4 else ""
    if sect == "contents" and num:
        # A directory listing names every file under it, so it is not a read of any one of them.
        if not _is_listing(stdout):
            path = "/".join(parts[4:])
            vals.append(f"{owner}/{name}/{path}")
            if ref:
                vals.append(f"{ref}:{path}")
    elif sect == "pulls" and num.isdigit():
        vals.append(f"https://github.com/{owner}/{name}/pull/{num}")
    elif sect == "issues" and num.isdigit():
        vals += [f"https://github.com/{owner}/{name}/issues/{num}",
                 f"https://github.com/{owner}/{name}/pull/{num}"]
    elif sect == "commits" and num:
        vals.append(f"https://github.com/{owner}/{name}/commit/{num}")
    return vals


def _gh_records(seg, cwd, moved, stdout):
    toks = _strip_env(seg)[1:]
    flags, pos, j = [], [], 0
    while j < len(toks):
        t = toks[j]
        name, eq, val = t.partition("=") if t.startswith("--") else (t, "", "")
        if name in _GH_VALUE_FLAGS:
            if eq:
                flags.append((name, val))
                j += 1
            else:
                flags.append((name, toks[j + 1] if j + 1 < len(toks) else ""))
                j += 2
        elif len(t) > 2 and t[0] == "-" and t[1] != "-" and t[:2] in _GH_VALUE_FLAGS:
            flags.append((t[:2], t[2:]))
            j += 1
        elif t.startswith("-"):
            flags.append((t, None))
            j += 1
        else:
            pos.append(t)
            j += 1
    if len(pos) < 2:
        return []
    group, sub = pos[0], pos[1]
    if group == "api":
        return _gh_api(sub, flags, stdout)
    if group not in ("pr", "issue") or sub not in _GH_PR_VERBS:
        return []
    if sub == "create":
        return [m.group(0) for m in _PR_URL_RE.finditer(stdout)]
    if {n for n, _ in flags} & _GH_NOT_A_READ:
        return []
    repo = next((v for n, v in flags if n in ("-R", "--repo") and v), None)
    target = (pos[2] if len(pos) > 2 else "").split("#", 1)[0].split("?", 1)[0]
    if _PR_URL_RE.fullmatch(target):
        return [target]
    if target.isdigit():
        r = repo or (None if moved or not cwd else _origin_repo(cwd))
        if r and _OWNER_NAME_RE.match(r):
            return [f"https://github.com/{r}/{'pull' if group == 'pr' else 'issues'}/{target}"]
    return []


def _repo_read_records(payload, command):
    """[("repo", value), ...] for the whole-resource git and gh reads in `command`."""
    if "git" not in command and "gh" not in command:
        return []
    stdout = _delivered(payload)
    if stdout is None:
        return []
    segs = _segments(command)
    if not segs:
        return []
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
    values, moved = [], "GH_REPO" in command or "GH_HOST" in command
    for seg in segs:
        head = _name(seg)
        if head in ("cd", "pushd"):
            moved = True
        elif head == "git" and "\\" not in command and not stdout.lstrip().startswith("tree "):
            values += _git_blob(seg)
        elif head == "gh":
            values += _gh_records(seg, cwd, moved, stdout)
    seen, out = set(), []
    for v in values:
        if v and v not in seen:
            seen.add(v)
            out.append((_REPO_KIND, v))
        if len(out) >= _cap():
            break
    return out


def extract(payload):
    """(session_id, [(kind, value), ...]) — pure, so it can be unit-tested."""
    ti = payload.get("tool_input") or {}
    tool = (payload.get("tool_name") or "").lower()
    sid = payload.get("session_id") or ""
    out = []

    url = (ti.get("url") or "").strip()
    if url:
        out.append(("url", url))

    query = (ti.get("query") or "").strip()
    if query:
        out.append(("search", query))

    # BASH-DERIVED FETCH (). The hook this module serves bound only to
    # WebFetch/WebSearch, so a page pulled with `curl` from a Bash call left NO
    # record — while the session-level instruction MANDATES preferring Bash. So
    # obeying the instruction GUARANTEED a Q4 `decorative-citation` on a URL the
    # session genuinely fetched. Measured ( occurrence 10): three URLs
    # fetched live with curl, HTTP 200 and a 49,276-byte body, all three reported
    # "cited but NOT retrieved this session" — a live network GET is the most
    # literal act of retrieval available, and the manifest scored it decorative.
    # guard-4407 already recorded the scope limit honestly; this CLOSES it rather
    # than teaching the consumer to ignore its own answer, which keeps the alarm
    # (a fabricated URL still has no record) instead of demoting the check.
    #
    # A FETCH VERB IS REQUIRED, and that requirement is the whole safety of this
    # branch. Recording every URL that merely APPEARS in a command would let
    # `echo "https://fabricated.example"` register as a retrieval — turning this
    # recorder into a laundering channel for exactly the fabricated citation Q4
    # exists to catch (guard-1901: alarm suppression is the one direction this
    # must never fail in). Requiring curl/wget bounds the claim to "this session
    # ran a fetch command naming this URL".
    #
    # RESIDUAL LIMIT, stated because an unstated limit gets read as total
    # (guard-1760): this records the ATTEMPT, not a 200. A curl that resolved
    # nothing still records. That is the same bar the WebFetch branch above
    # meets, and it is weaker than "the content supports the claim" — which no
    # provenance manifest has ever answered.
    #
    # QUERY AND FRAGMENT ARE STRIPPED — guard-2426, not tidiness. A command line
    # is precisely where credentials ride along as `?token=...`, and this value
    # lands in a durable manifest. It costs nothing: `retrieved_predicate`
    # substring-matches in BOTH directions, so a recorded `https://h/p` still
    # matches a citation of `https://h/p?token=secret`.
    if tool.startswith("bash"):
        command = ti.get("command") or ""
        if isinstance(command, str) and re.search(r"\b(?:curl|wget)\b", command):
            try:
                cap = int(os.environ.get("RESULT_CAP", "10"))
            except ValueError:
                cap = 10
            seen_cmd = set()
            for m in _URL_RE.finditer(command):
                candidate = m.group(0).rstrip(_TRAILING)
                candidate = candidate.split("#", 1)[0].split("?", 1)[0]
                if not candidate or candidate in seen_cmd:
                    continue
                seen_cmd.add(candidate)
                out.append(("url", candidate))
                if len(seen_cmd) >= cap:
                    break
        # Whole-resource git and gh reads: see GIT AND GH READS above ().
        if isinstance(command, str):
            out.extend(_repo_read_records(payload, command))

    # Result URLs live in the RESPONSE, not the input — that is the half a
    # citation would actually quote. The response shape varies by tool version,
    # so scan the serialized blob rather than assuming a key path.
    resp = payload.get("tool_response")
    if resp is not None and tool.startswith("websearch"):
        try:
            blob = resp if isinstance(resp, str) else json.dumps(resp)
        except (TypeError, ValueError):
            blob = ""
        try:
            cap = int(os.environ.get("RESULT_CAP", "10"))
        except ValueError:
            cap = 10
        seen = set()
        for m in _URL_RE.finditer(blob):
            candidate = m.group(0).rstrip(_TRAILING)
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            out.append(("url", candidate))
            if len(seen) >= cap:
                break

    cleaned = []
    for kind, value in out:
        value = str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
        if value:
            cleaned.append((kind, value))
    return sid, cleaned


def main():
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return 0
    if not isinstance(payload, dict):
        return 0
    sid, records = extract(payload)
    print(sid)
    for kind, value in records:
        print(f"{kind}\t{value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
