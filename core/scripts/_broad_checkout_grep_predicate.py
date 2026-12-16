"""Predicate for broad-checkout-grep-gate (single source of truth).

What it refuses: under the Zak-Code harness, a recursive GNU ``grep`` (``-r``/``-R``,
``--recursive``, ``-d recurse``) whose search root is the WHOLE Mind checkout, the local
world/meta mirror, or the mirror's parent folder, when the command names no
``--exclude-dir`` at all.

Why (measured 2026-11-28 on the worker Bodies): a Body's checkout held about 18 GB in
235,600 files -- 14 GB of it the local world mirror (staged working memory 5.8 GB, audit
reports 4.4 GB, telemetry 2.0 GB), then .git 1.8 GB and agents 1.7 GB, and one such search
reads all of it. Replayed over about 24 hours of the workers' Bash calls, this predicate
matches 295 of 8,811, which ran for 6.0 hours (116 over 60 s, none over 300 s); one helper
spent 3.5 hours on 96 searches for the id of the goal its Body held. Nearly all were
looking for a goal id (the store query answers in seconds) or for a name in framework
code (a few hundred MB under core/, .claude/ and mind_api/). ``--include`` filters and
post-filters such as ``| grep -v .git/`` do not make the search cheap: the 253 matches
that carried an ``--include`` ran 4.7 of the 6.0 hours.

Why only under Zak-Code: in a Claude Code Bash call ``grep`` is a shell function running
an embedded ugrep with ``--ignore-files`` (guard-7435), which skips the git-ignored mirror
and temp folders, so the same command is fast there. The harness markers are the ones
hook_dispatch.detect_semantics reads: Claude Code exports CLAUDECODE, Zak-Code exports
ZAKCODE_SESSION. Neither marker, or both: unknown harness, approve.

What it lets through: an ``--exclude-dir`` that skips the mirror (its folder name, such as
``.mind-data``, or a glob matching it) or any ``--exclude-dir`` on a root that IS the mirror
(the author scoped a read inside it); a root below the checkout (``core``,
``$WORLD_PATH/knowledge`` ...); ``rg`` (it skips hidden and git-ignored folders by default);
``find``; a relative root after a ``cd`` in the same command (the folder is unknown); and a
command carrying ``BROAD_GREP_OK=`` (a deliberate whole-tree read, named in the deny).

Follow-up (measured 2026-11-29 on the same workers, after this gate reached them): the
searches it still let through were an ``--exclude-dir=.git``-style grep of the checkout that
never skipped the mirror (3 calls, 729 s in 6 hours), a root ABOVE the checkout such as
``/opt`` (274 s in 3 hours), and the deny's own old framework-code advice, ``grep -rn`` over
``core .claude mind_api``: 2.9 s warm on a worker against 78 ms for ``git grep`` over the
same tracked files, because ``core`` also holds untracked logs; one such search with
``agents`` added (about 1.6 GB of session data) ran 31 s while the host read 146 MB/s. So a
proper ancestor of the checkout (never ``/``) is a broad root, an ``--exclude-dir`` counts
only when it skips the mirror, and the deny suggests ``git grep`` for framework code.

NOT covered, stated so a pass is not over-read: ``find ... -exec grep`` and
``... | xargs grep``; ``rg --hidden``/``--no-ignore``/``-uu``; ``git grep`` (tracked files
only, already fast); a glob below a root (``<checkout>/*`` skips the dot folders, but
``$WORLD_PATH/*`` expands to every mirror subfolder); a grep inside ``bash -c '...'``,
``ssh ...``, ``lxc exec ...`` (one quoted token here, and it runs elsewhere).

Every error path returns None (fail open): a broken predicate must approve.
"""

import fnmatch
import os

try:
    from _leading_wildcard_grep_predicate import (
        _GREP_LONG_VALUE,
        _GREP_SHORT_VALUE,
        _expand,
        _grep_invocation,
        _record_assignments,
        _simple_commands,
        _strip_heredoc_bodies,
        _strip_redirects,
        _tokenize,
    )
    from _path_helpers import normalize_msys_path
except Exception:  # pragma: no cover - fail open, never break the hook
    _tokenize = None

OVERRIDE = "BROAD_GREP_OK="
# The path variables a command may spell a root with. Values come from the hook's
# environment (the wrapper sources _paths.sh) and from assignments in the command itself.
_ROOT_VARS = ("PROJECT_ROOT", "CLAUDE_PROJECT_DIR", "WORLD_PATH", "WORLD_DIR", "META_PATH", "META_DIR")


def harness_is_zakcode(environ):
    return bool((environ.get("ZAKCODE_SESSION") or "").strip()) and not (environ.get("CLAUDECODE") or "").strip()


def _norm(path):
    p = path.replace("\\", "/") if path else ""
    if p and os.name == "nt":
        p = normalize_msys_path(p)  # Git Bash writes C:/x as /c/x
        if p[1:2] == ":":
            p = p[0].upper() + p[1:]
    p = os.path.normpath(p) if p else ""
    return p.replace("\\", "/")


def _is_absolute(path):
    return path.startswith("/") or os.path.isabs(path)  # isabs: a drive-letter path on Windows


def broad_roots(environ):
    """The checkout root and its proper ancestors (never ``/``), the world and meta mirrors,
    and the mirrors' parent folder when it sits inside the checkout (the local mirror folder)."""
    project = _norm(environ.get("PROJECT_ROOT") or environ.get("CLAUDE_PROJECT_DIR") or "")
    roots = {project} if project else set()
    above = _norm(os.path.dirname(project)) if _is_absolute(project) else ""
    while above not in ("", "/", ".") and above != _norm(os.path.dirname(above)):  # a drive root is not a broad root
        roots.add(above)
        above = _norm(os.path.dirname(above))
    for name in ("WORLD_PATH", "WORLD_DIR", "META_PATH", "META_DIR"):
        value = _norm(environ.get(name) or "")
        if not value:
            continue
        roots.add(value)
        parent = _norm(os.path.dirname(value))
        if project and parent != project and parent.startswith(project + "/"):
            roots.add(parent)
    roots.discard("/")
    roots.discard("")
    roots.discard(".")
    return roots


def mirror_paths(environ):
    """The world and meta mirrors themselves (a root that IS one may scope with any --exclude-dir)."""
    return {_norm(environ.get(n) or "") for n in ("WORLD_PATH", "WORLD_DIR", "META_PATH", "META_DIR")} - {"", "/", "."}


def mirror_names(environ):
    """Folder names an --exclude-dir must skip for a root that CONTAINS the mirror: each mirror's
    own name and its parent's name when that parent sits inside the checkout."""
    project = _norm(environ.get("PROJECT_ROOT") or environ.get("CLAUDE_PROJECT_DIR") or "")
    names = set()
    for value in mirror_paths(environ):
        names.add(os.path.basename(value))
        parent = _norm(os.path.dirname(value))
        if project and parent != project and parent.startswith(project + "/"):
            names.add(os.path.basename(parent))
    return names - {""}


def _skips_mirror(excludes, names):
    """True when an --exclude-dir value (a glob, or a shell {a,b} list) matches a mirror folder name."""
    for value in excludes:
        parts = value[1:-1].split(",") if value.startswith("{") and value.endswith("}") else [value]
        if any(fnmatch.fnmatchcase(name, part) for part in parts if part for name in names):
            return True
    return False


def _parse_recursive_grep(argv):
    """(recursive, operands, exclude_dir_values) for a grep/egrep argv."""
    recursive = pattern_given = False
    excludes = []
    positional = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        i += 1
        if tok == "--":
            positional.extend(argv[i:])
            break
        if tok.startswith("--"):
            name, eq, val = tok.partition("=")
            if name in ("--recursive", "--dereference-recursive"):
                recursive = True
            elif name == "--exclude-dir":
                excludes.append(val if eq else (argv[i] if i < len(argv) else ""))
                i += 0 if eq else 1
            elif name == "--directories":
                value = val if eq else (argv[i] if i < len(argv) else "")
                i += 0 if eq else 1
                recursive = recursive or value == "recurse"
            elif name in ("--regexp", "--file"):
                pattern_given = True
                i += 0 if eq else 1
            elif name in _GREP_LONG_VALUE and not eq:
                i += 1
            continue
        if tok.startswith("-") and len(tok) > 1:
            j = 1
            while j < len(tok):
                c = tok[j]
                j += 1
                if c in "rR":
                    recursive = True
                if c in _GREP_SHORT_VALUE:
                    value = tok[j:]
                    if not value and i < len(argv):
                        value = argv[i]
                        i += 1
                    if c in "ef":
                        pattern_given = True
                    elif c == "d" and value == "recurse":
                        recursive = True
                    break
            continue
        positional.append(tok)
    operands = positional if pattern_given else positional[1:]
    return recursive, operands, excludes


def find_violation(command, environ=None, cwd=None):
    """A finding dict when ``command`` is the refused shape, else None (fail open)."""
    try:
        environ = os.environ if environ is None else environ
        if not command or not isinstance(command, str) or _tokenize is None:
            return None
        if "grep" not in command or OVERRIDE in command or not harness_is_zakcode(environ):
            return None
        roots = broad_roots(environ)
        if not roots:
            return None
        mirrors, names = mirror_paths(environ), mirror_names(environ)
        tokens = _tokenize(_strip_heredoc_bodies(command))
        if not tokens:
            return None
        variables = {name: environ[name] for name in _ROOT_VARS if environ.get(name)}
        here = _norm(cwd) if cwd else ""
        for cmd in _simple_commands(tokens):
            cmd = _strip_redirects(cmd)
            if cmd and cmd[0] in ("cd", "pushd", "popd"):
                # An absolute cd target is followed; any other cd leaves the folder unknown.
                dest = _expand(cmd[1], variables) if cmd[0] != "popd" and len(cmd) == 2 else ""
                here = _norm(dest) if _is_absolute(dest) and "$" not in dest else ""
            _record_assignments(cmd, variables)
            hit = _grep_invocation(cmd)
            if not hit or hit[0] not in ("grep", "egrep"):
                continue
            recursive, operands, excludes = _parse_recursive_grep([_expand(t, variables) for t in hit[1]])
            if not recursive:
                continue
            for operand in operands or ["."]:
                if "$" in operand:
                    continue
                if _is_absolute(operand):
                    target = _norm(operand)
                elif here:
                    target = _norm(here + "/" + operand)
                else:
                    continue
                if target in roots:
                    holds_mirror = any(m.startswith(target + "/") for m in mirrors)
                    if excludes and (target in mirrors or not holds_mirror or _skips_mirror(excludes, names)):
                        continue
                    return {"tool": hit[0], "root": target, "operand": operand,
                            "world": _norm(environ.get("WORLD_PATH") or environ.get("WORLD_DIR") or ""),
                            "project": _norm(environ.get("PROJECT_ROOT") or environ.get("CLAUDE_PROJECT_DIR") or "")}
        return None
    except Exception:
        return None


def deny_text(finding):
    """The refusal: what was seen, why it is slow, and the narrow searches that answer the same need."""
    root = finding.get("root") or "the checkout"
    project = finding.get("project") or "<checkout>"
    world = finding.get("world") or "$WORLD_PATH"
    return (
        "BLOCKED (broad-checkout-grep-gate): a recursive grep of " + root + " reads the whole Mind checkout or its "
        "local world mirror. On a worker box that is about 18 GB in 235,000 files, mostly the mirror (staged working "
        "memory, audit reports, telemetry) and .git, so one search can take minutes, --include filters or not "
        "(measured 2026-11-28: 295 such searches in 24 hours cost the workers 6.0 hours). "
        "Search the narrow place instead:\n"
        "  - a goal id: bash core/scripts/aspirations-query.sh --goal-field id <goal-id> --full ; "
        "commits that name it: git log --oneline --grep='<goal-id>'\n"
        "  - framework code, rules or skills (tracked files only, well under a second): git -C " + project
        + " grep -n '<pattern>' -- core .claude mind_api  (grep -rn over those folders also reads their untracked "
        "logs and caches, and agents/ holds about 1.6 GB of session data)\n"
        "  - knowledge or conventions: grep -rn '<pattern>' " + world + "/knowledge " + world + "/conventions\n"
        "  - the whole checkout without the data mirror: rg -n '<pattern>' " + project
        + "  (ripgrep skips hidden and git-ignored folders)\n"
        "If you do need the mirror, scope the read with --exclude-dir (for example --exclude-dir=body-staged-wm "
        "--exclude-dir=audit-reports --exclude-dir=telemetry --exclude-dir=.git), or add BROAD_GREP_OK=<why> to the "
        "command to run it as written (it still reads every file, so expect minutes).\n"
        "Nothing in this command ran: re-run any other steps it held."
    )
