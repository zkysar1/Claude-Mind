#!/usr/bin/env python3
"""log_credential_gate.py -- the write-time gate for log statements that carry credentials (, guard-4525).

WHY IT EXISTS. The owner's standing directive (guard-4525; guard-7377 is its code-review twin) is
that a credential must never reach an application log, and the statement that leaks one has a
mechanical shape: a handler that logs a whole header block, argument list, environment dump or
request or response body, or its whole inbound event. A service logged an auth header on nearly
every invocation for months that way, and nothing alerts on the class: it is found by looking.
Nothing looked at the Write / Edit / MultiEdit calls that author such a statement, so the only
defence was a reviewer remembering the rule. This module is the check at that moment.

THE PREDICATE. A Python file is parsed and every log statement is judged. A statement is
  - a call to print / pprint, to a level method (debug, info, warning, error, exception,
    critical, fatal, log) on a logger (a receiver whose last name is log, logger, logging, or ends
    in logger / _log, or a getLogger(...) call), or to sys.stderr.write / sys.stdout.write;
and it is REFUSED when an argument, looked at through the wrappers that carry a value along
(f-strings, % and + joins, .format, str / repr / dict, json dumps and loads, tuples, lists, dicts,
conditional expressions; list / sorted / tuple / set carry a value too, except over a header
block, the environment or an event, where they list its KEYS), is one of these whole objects:
  env-dump       os.environ (copy, items and values included), or a bare `environ`
  arg-list       sys.argv or a slice of it, a bare `argv`, vars(args), args.__dict__, parse_args()
  header-block   any `.headers` attribute, a `headers` key lookup (["headers"], .get("headers")),
                 and a name bound from one of those inside the same function
  inbound-event  the first parameter of a handler: `event` in a function that takes (event,
                 context) or whose name ends in handler
  message-body   a handler event's body / queryStringParameters / requestContext, a request's
                 body, data, json, form, values, args, cookies (and the Django spellings), and
                 text / content / json() / read() of an HTTP client response
A projection passes: one named header, a key list, a length, a derived boolean, and any value
that went through a function this gate does not know (a redaction helper is exactly that). The
refusal text says so, because "log the field NAMES you need, never the values" is the rule.

ONLY A NEW STATEMENT IS JUDGED. The file after the write is compared with the file before it
(Edit and MultiEdit are applied to the text on disk in memory; Write is compared with the file on
disk, or with nothing for a new file). A statement that was already there, moved, or only
reformatted (the comparison is on the unparsed statement, not the line) is not new, so work on
a file that already carries one is never blocked for it. A file that does not parse, before or
after, is allowed: the gate cannot tell what changed, and a file that does not parse does not run.

NO OVERRIDE, BY DESIGN (guard-5502). The way to satisfy the gate is to write the statement so it
names fields, which is what the rule asks. The refusal names no flag or token that waives it.

FAIL-OPEN, LOUDLY (guard-142, guard-3737). A refusal blocks work, so the gate's own failure never
blocks: any internal error returns `unavailable` and leaves a fail_open firing row. The hot path
(a clean parse) leaves no row; a row is left for every refusal, for a write whose file carries a
statement of this shape that is not new, and for every fail-open, labelled in extra.decision_path
(guard-502). Rows carry names, categories and counts, never the text written. The deny text is
built by concatenation, never str.format, so text with a brace in it cannot raise inside the
refusal (guard-3803), and it does not echo the code.

KNOWN LIMITS, stated so a clean verdict is not over-read. This is an ENUMERATION of leaking
shapes, and an enumeration leaks by construction (rb-5390): a log call through a wrapper this
gate does not know, a handler that passes the object to another function that logs it, a value
bound through a loop, a tuple unpack, a comprehension or a parameter, a header dict built by hand,
a logger the receiver-name test does not recognise, a `pprint` method of an object other than the
pprint module, a single named header whose value is the credential, and a source nested deeper than
the interpreter's recursion limit (an elif chain or a concatenation of about a thousand terms: the
gate is unavailable for that write, which is allowed and leaves a fail_open row). Not covered at all: any file that is not Python (JavaScript, TypeScript, Java, Lua,
shell), a write made through Bash (heredoc, redirect, sed -i), a merge or checkout that brings the
statement in, NotebookEdit, and the log CONFIGURATION (a format string or handler that dumps a
record's whole context). A bare variable named `headers` is NOT treated as a header block unless
it was bound from one in the same function, because the same name holds a table's column titles.
Existing statements are not found by this gate: `--scan` lists them.
"""
from __future__ import annotations

import ast
import json
import os
import sys
from collections import Counter, namedtuple
from dataclasses import dataclass, field

GATE_ID = "log-credential-write-gate"
WRITE_TOOLS = ("Write", "Edit", "MultiEdit")
MAX_SOURCE_BYTES = 1_500_000      # a file this large is not parsed on the write path: allow, and say so
_CALLER = "path-resolution-hook"

WHAT = {
    "env-dump": "the whole process environment",
    "arg-list": "the whole process argument list",
    "header-block": "a whole HTTP header block",
    "inbound-event": "the whole inbound event of a handler",
    "message-body": "a whole request or response body",
}
_RESPONSE = "http-response"       # an internal scope mark: a name bound from an HTTP client call

_LOG_LEVELS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"})
_LOGGER_NAMES = frozenset({"log", "logger", "logging", "_log", "_logger", "lg", "_lg"})
_HEADER_ATTRS = frozenset({"headers", "request_headers", "requestheaders", "multivalueheaders"})
_HEADER_KEYS = frozenset({"headers", "multiValueHeaders", "requestHeaders"})
_EVENT_KEYS = frozenset({"body", "queryStringParameters", "multiValueQueryStringParameters", "requestContext"})
_REQUEST_NAMES = frozenset({"request", "req"})
_REQUEST_ATTRS = frozenset({"body", "data", "json", "form", "values", "args", "cookies", "POST", "GET",
                            "COOKIES", "META", "environ", "query_params"})
_REQUEST_CALLS = frozenset({"get_json", "get_data"})
_RESPONSE_NAMES = frozenset({"response", "resp", "rsp", "http_response"})
_RESPONSE_ATTRS = frozenset({"text", "content", "body", "data", "raw"})
_RESPONSE_CALLS = frozenset({"json", "text", "read", "body"})
_HTTP_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "request", "send"})
_HTTP_CLIENTS = frozenset({"requests", "httpx", "session", "client", "http", "urllib3", "pool", "aiohttp"})
_CARRIERS = frozenset({"str", "repr", "dict", "dumps", "dump", "pformat", "format", "copy", "deepcopy", "items",
                       "values", "decode", "encode", "join", "bytes", "ascii", "loads", "load", "model_dump",
                       "asdict", "to_dict", "as_dict"})
_KEY_LISTERS = frozenset({"list", "tuple", "set", "frozenset", "sorted"})   # over a mapping they yield its KEYS
_MAPPING_CATEGORIES = frozenset({"env-dump", "header-block", "inbound-event"})
_CONTEXT_PARAMS = frozenset({"context", "ctx", "_context", "_"})

Finding = namedtuple("Finding", "category sink line sig")


@dataclass
class Verdict:
    decision: str                       # allow | refuse | unavailable
    message: str = ""                   # deny text, ready for the hook (refuse only)
    notes: list = field(default_factory=list)   # why the gate was unavailable


# --- the parse: which statements are log statements, and what they carry ---------------------------------------

def _tail(node):
    """The last name of a Name / Attribute chain, else None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _const_str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_logger(node):
    if isinstance(node, ast.Call):                      # logging.getLogger(name).info(...)
        return _tail(node.func) == "getLogger"
    name = (_tail(node) or "").lower()
    return name in _LOGGER_NAMES or name.endswith("logger") or name.endswith("_log")


def _sink(call):
    """'print' | 'logger' | 'stream' when this call writes to a log or console, else None."""
    f = call.func
    if isinstance(f, ast.Name):
        return "print" if f.id in ("print", "pprint") else None
    if isinstance(f, ast.Attribute):
        if f.attr in _LOG_LEVELS and _is_logger(f.value):
            return "logger"
        if f.attr == "pprint" and _tail(f.value) == "pprint":
            return "print"
        if f.attr == "write" and isinstance(f.value, ast.Attribute) and f.value.attr in ("stderr", "stdout") \
                and _tail(f.value.value) == "sys":
            return "stream"
    return None


def _is_the_mapping_itself(node):
    """True for the bare mapping (a name, an attribute, a key lookup, a .get), False for a call that
    turns it into values (.items(), .values(), dict(...), .copy())."""
    if isinstance(node, ast.Call):
        return isinstance(node.func, ast.Attribute) and node.func.attr == "get"
    return True


def _is_http_call(node):
    while isinstance(node, ast.Await):
        node = node.value
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    if isinstance(f, ast.Name):
        return f.id == "urlopen"
    if isinstance(f, ast.Attribute):
        if f.attr == "urlopen":
            return True
        return f.attr in _HTTP_VERBS and (_tail(f.value) or "").lower() in _HTTP_CLIENTS
    return False


def _handler_event_param(fn):
    """'event' when this function is a handler that receives an inbound event, else None."""
    a = fn.args
    params = [p.arg for p in a.posonlyargs + a.args]
    if params and params[0] in ("self", "cls"):
        params = params[1:]
    if not params or params[0] != "event":
        return None
    if (len(params) > 1 and params[1] in _CONTEXT_PARAMS) or fn.name.lower().endswith("handler"):
        return "event"
    return None


def _all_param_names(fn):
    a = fn.args
    names = [p.arg for p in a.posonlyargs + a.args + a.kwonlyargs]
    names += [p.arg for p in (a.vararg, a.kwarg) if p is not None]
    return names


class _Walker(ast.NodeVisitor):
    """Walks a module in source order, keeping one scope of name -> category per function."""

    def __init__(self):
        self.scopes = [{}]
        self.found = []

    # -- what a name holds
    def _lookup(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def _is_response(self, node):
        if isinstance(node, ast.Name) and self._lookup(node.id) == _RESPONSE:
            return True
        return (_tail(node) or "") in _RESPONSE_NAMES or _is_http_call(node)

    def cat(self, node):
        """The category of the whole sensitive object this expression is, else None."""
        if isinstance(node, ast.Name):
            held = self._lookup(node.id)
            if held is not None:
                return None if held == _RESPONSE else held
            return {"argv": "arg-list", "environ": "env-dump"}.get(node.id)
        if isinstance(node, ast.Attribute):
            attr, base = node.attr, node.value
            if attr in ("environ", "environb") and _tail(base) == "os":
                return "env-dump"
            if attr == "argv" and _tail(base) == "sys":
                return "arg-list"
            if attr == "__dict__" and isinstance(base, ast.Name) and base.id == "args":
                return "arg-list"
            if attr.lower() in _HEADER_ATTRS:
                return "header-block"
            if (_tail(base) or "") in _REQUEST_NAMES and attr in _REQUEST_ATTRS:
                return "message-body"
            if attr in _RESPONSE_ATTRS and self._is_response(base):
                return "message-body"
            return None
        if isinstance(node, ast.Subscript):
            key = _const_str(node.slice)
            if key in _HEADER_KEYS:
                return "header-block"
            if key in _EVENT_KEYS and self.cat(node.value) == "inbound-event":
                return "message-body"
            if isinstance(node.slice, ast.Slice) and self.cat(node.value) == "arg-list":
                return "arg-list"
            return None
        if isinstance(node, ast.Call):
            return self._cat_call(node)
        if isinstance(node, ast.JoinedStr):
            return self._first(v.value for v in node.values if isinstance(v, ast.FormattedValue))
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return self._first(node.elts)
        if isinstance(node, ast.Dict):
            return self._first(node.values)
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, (ast.Add, ast.Mod, ast.BitOr)):      # concatenation, formatting, a dict merge
                return self._first((node.left, node.right))
            return None                                                  # a - b, a * b: not the whole object
        if isinstance(node, ast.BoolOp):
            return self._first(node.values)
        if isinstance(node, ast.IfExp):
            return self._first((node.body, node.orelse))
        if isinstance(node, ast.Await):
            return self.cat(node.value)
        if isinstance(node, ast.Starred):               # print(*os.environ) unpacks a mapping's KEYS
            category = self.cat(node.value)
            return None if category in _MAPPING_CATEGORIES and _is_the_mapping_itself(node.value) else category
        return None

    def _first(self, nodes):
        for n in nodes:
            found = self.cat(n)
            if found is not None:
                return found
        return None

    def _cat_call(self, node):
        f = node.func
        name = _tail(f)
        if isinstance(f, ast.Attribute) and f.attr == "get" and node.args:
            key = _const_str(node.args[0])
            if key in _HEADER_KEYS:
                return "header-block"
            if key in _EVENT_KEYS and self.cat(f.value) == "inbound-event":
                return "message-body"
            return None                                 # os.environ.get("X"), headers.get("X"): one named value
        if isinstance(f, ast.Attribute):
            if f.attr in _REQUEST_CALLS and (_tail(f.value) or "") in _REQUEST_NAMES:
                return "message-body"
            if f.attr in _RESPONSE_CALLS and self._is_response(f.value):
                return "message-body"
            if f.attr == "parse_args":
                return "arg-list"
        if name == "vars" and len(node.args) == 1 and isinstance(node.args[0], ast.Name) and node.args[0].id == "args":
            return "arg-list"
        if name in _KEY_LISTERS and isinstance(f, ast.Name):
            for part in node.args:                      # sorted(request.headers) lists header NAMES: a projection
                category = self.cat(part)
                if category in _MAPPING_CATEGORIES and _is_the_mapping_itself(part):
                    continue
                if category is not None:
                    return category
            return None
        if name in _CARRIERS:
            parts = list(node.args) + [k.value for k in node.keywords]
            if isinstance(f, ast.Attribute):
                parts.append(f.value)
            return self._first(parts)
        return None                                     # a function this gate does not know: a projection

    # -- bindings
    def _kind(self, value):
        """What a name bound from `value` holds. An argument list is NOT carried into a name: a list
        bound from sys.argv is nearly always file operands (6 of the 7 refusals in a replay of this
        framework's history were one copied helper printing them), so only the direct form is judged."""
        if _is_http_call(value):
            return _RESPONSE
        category = self.cat(value)
        return None if category == "arg-list" else category

    def _bind(self, target, kind):
        scope = self.scopes[-1]
        if isinstance(target, ast.Name):
            scope[target.id] = kind                     # None records "now clean", which shadows an outer name
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind(elt.value if isinstance(elt, ast.Starred) else elt, None)

    def visit_Assign(self, node):
        self.visit(node.value)
        kind = self._kind(node.value)
        for target in node.targets:
            self._bind(target, kind)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.visit(node.value)
            self._bind(node.target, self._kind(node.value))

    def visit_With(self, node):
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self._bind(item.optional_vars, self._kind(item.context_expr))
        for stmt in node.body:
            self.visit(stmt)

    visit_AsyncWith = visit_With

    def visit_FunctionDef(self, node):
        scope = {name: None for name in _all_param_names(node)}
        event = _handler_event_param(node)
        if event:
            scope[event] = "inbound-event"
        self.scopes.append(scope)
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        sink = _sink(node)
        if sink is not None:
            for arg in list(node.args) + [k.value for k in node.keywords]:
                category = self.cat(arg)
                if category is not None:
                    self.found.append(Finding(category, sink, node.lineno, category + "|" + ast.unparse(node)[:240]))
                    break
        self.generic_visit(node)


def scan(text):
    """The log statements in `text` that carry a whole sensitive object, as a list of Finding,
    or None when the text does not parse (or is too deep to parse). A tree that parses and is then
    too deep to WALK raises RecursionError: check() turns that into a fail-open row, main() counts the file."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    walker = _Walker()
    walker.visit(tree)
    return walker.found


def new_findings(pre_text, post_text):
    """The findings in post_text that pre_text did not already hold, matched statement for
    statement; None when the answer cannot be known (either side does not parse)."""
    post = scan(post_text)
    if post is None:
        return None
    if not post:
        return []
    pre = scan(pre_text) if pre_text else []
    if pre is None:
        return None
    held = Counter(f.sig for f in pre)
    new = []
    for f in post:
        if held[f.sig] > 0:
            held[f.sig] -= 1
        else:
            new.append(f)
    return new


# --- the write: what the file will hold after the tool call ---------------------------------------------------

def _disk(file_path):
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _texts(tool_name, tool_input, file_path):
    """(text on disk before, text after the call), the second None when there is nothing to judge:
    a shape the tool would reject, or an edit whose old_string is not in the file."""
    disk = _disk(file_path)
    if tool_name == "Write":
        content = tool_input.get("content")
        return (disk or ""), (content if isinstance(content, str) else None)
    if disk is None:
        return "", None                                 # an Edit of a file that is not there fails by itself
    edits = [tool_input] if tool_name == "Edit" else tool_input.get("edits")
    if not isinstance(edits, list) or not edits:
        return disk, None
    text = disk
    for edit in edits:
        if not isinstance(edit, dict):
            return disk, None
        old, new = edit.get("old_string"), edit.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str) or not old or old not in text:
            return disk, None
        text = text.replace(old, new) if edit.get("replace_all") else text.replace(old, new, 1)
    return disk, text


# --- the verdict -----------------------------------------------------------------------------------------------

def _message(tool_name, file_path, found):
    """Built by concatenation, never str.format (guard-3803); it names the lines and what each
    statement writes, and never echoes the code. It names no flag or token that waives the gate
    (guard-5502): the way through is the one the rule asks for."""
    shown = found[:5]
    lines = "".join("\n  line " + str(f.line) + ": a " + f.sink + " statement writes " + WHAT[f.category]
                    for f in shown)
    more = "" if len(found) <= len(shown) else "\n  ... and " + str(len(found) - len(shown)) + " more"
    return (GATE_ID + ": REFUSED by the log-statement credential gate (guard-4525, guard-7377, g-306-572) -- this "
            + tool_name + " would add " + str(len(found)) + " log statement(s) to " + str(file_path) + " that write "
            "a whole object which carries credentials:" + lines + more + "\nNothing was written. The owner's standing "
            "directive is that a credential never reaches an application log, and a header block, an argument list, "
            "an environment dump, a request or response body and a handler's whole event all carry them. "
            "Log the field NAMES you need, a count, or a derived yes/no, never the values; a statement that "
            "passes only named fields is not refused, and neither is any statement that was already in the file.")


def _telemetry(decision, tool_name, file_path, path, *, categories=(), count=0, error=None):
    """One gate-firings row per refusal, per write whose file carries a statement of this shape
    that is not new, and per fail-open. `path` is the branch label (guard-502). Names, categories
    and counts only, never the text. Best-effort, never raises."""
    try:
        import _gate_log
        _gate_log.log(
            GATE_ID, {"allow": "noop", "refuse": "block", "unavailable": "fail_open"}[decision],
            caller=_CALLER, trigger_matched=",".join(sorted(set(categories))) or None, gate_error=error,
            extra={"decision_path": path, "tool": tool_name,
                   "basename": (file_path or "").replace("\\", "/").rsplit("/", 1)[-1],
                   "categories": sorted(set(categories)), "count": count})
    except Exception:
        pass


def _judge(tool_name, tool_input, file_path, record):
    if (tool_name not in WRITE_TOOLS or not isinstance(tool_input, dict)
            or not isinstance(file_path, str) or not file_path.lower().endswith(".py")):
        return Verdict("allow")
    pre, post = _texts(tool_name, tool_input, file_path)
    if post is None:
        return Verdict("allow")
    if len(post) > MAX_SOURCE_BYTES:
        if record:
            _telemetry("allow", tool_name, file_path, "allow_too_large")
        return Verdict("allow")
    found = new_findings(pre, post)
    if found is None:
        if scan(post) is not None and record:           # the file after the write parses; the one before does not
            _telemetry("allow", tool_name, file_path, "allow_baseline_unparseable")
        return Verdict("allow")
    if found:
        if record:
            _telemetry("refuse", tool_name, file_path, "refuse_new_statement", categories=[f.category for f in found],
                       count=len(found))
        return Verdict("refuse", _message(tool_name, file_path, found))
    if record and scan(post):
        _telemetry("allow", tool_name, file_path, "allow_existing_statement", count=len(scan(post)))
    return Verdict("allow")


def check(tool_name, tool_input, file_path, *, record=True):
    """Judge one Write / Edit / MultiEdit call. NEVER raises.

    `refuse` means the hook must deny with verdict.message; `allow` and `unavailable` mean
    proceed. record=False leaves no firing row."""
    try:
        return _judge(tool_name, tool_input, file_path, record)
    except Exception as exc:        # the gate's own failure fails OPEN, and says so (guard-142, guard-3737)
        if record:
            _telemetry("unavailable", tool_name, file_path, "gate_exception", error=type(exc).__name__)
        return Verdict("unavailable", notes=[GATE_ID + ": unavailable (" + type(exc).__name__ + ")"])


# --- the census: `--scan` lists the statements already in a tree ---------------------------------------------------

def _python_files(paths):
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, names in os.walk(p):
                dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__", ".venv", "venv")]
                for n in sorted(names):
                    if n.endswith(".py"):
                        yield os.path.join(root, n)
        elif p.endswith(".py"):
            yield p


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "--scan" or len(args) < 2:
        sys.stderr.write("usage: log_credential_gate.py --scan PATH [PATH ...]\n")
        return 2
    files = unparseable = total = 0
    for path in _python_files(args[1:]):
        text = _disk(path)
        if text is None:
            continue
        files += 1
        try:
            hits = scan(text)
        except RecursionError:      # parses, then the walk runs out of stack: counted, not fatal
            hits = None
        if hits is None:
            unparseable += 1
            continue
        for f in hits:
            total += 1
            sys.stdout.write(json.dumps({"path": path, "line": f.line, "category": f.category, "sink": f.sink}) + "\n")
    sys.stdout.write(json.dumps({"files": files, "unparseable": unparseable, "findings": total}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
