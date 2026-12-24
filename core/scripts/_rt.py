#!/usr/bin/env python3
"""Canonical Python -> daemon client. The sys.executable/urllib analog of
_runtime.sh's rt_call, for framework *.py scripts that must invoke a
daemon-migrated operation.

Why this exists: the 2026-05-14 cutover deleted the migrated CLI subcommands
(aspirations.py add-goal/read, wm.py read, ...). Framework Python scripts
called those via subprocess([sys.executable, X.py, subcmd, ...]) (the
guard-468 pattern) because a Python child cannot reach the daemon-aware .sh
wrapper on Windows -- `bash` resolves to WSL bash, which cannot open a
C:\\ drive path (rb-225/rb-247, verified 2026-05-15: every bash invocation
form fails rc=127 / WinError 193). The cutover removed the CLI path without
a Python->daemon replacement; this module is that replacement.

Posture (.claude/rules/no-python-cli-fallback.md): daemon-only. If the daemon
is unreachable this RAISES with a diagnostic -- there is no CLI fallback. The
SessionStart hook (d3e5e6e) proactively spawns the daemon, so any framework
session has it up; a hard failure here means the daemon genuinely needs
attention, not a silent degrade.

Wire behavior is byte-identical to _runtime.sh rt_curl (same URL, headers,
query, raw -d body) so the daemon sees one contract regardless of client.
"""
import json
import os
import pathlib
import subprocess
import urllib.error
import urllib.parse
import urllib.request

_PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]


class RtError(RuntimeError):
    """Daemon unreachable, or answered 4xx/5xx. No fallback is attempted."""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def _port():
    # Resolution mirrors _runtime.sh exactly: RT_PORT_FILE, else
    # RT_DIR/daemon.port, else PROJECT_ROOT/mind_api/state/daemon.port.
    pf = os.environ.get("RT_PORT_FILE")
    if not pf:
        rt_dir = os.environ.get("RT_DIR") or str(_PROJECT_ROOT / "mind_api" / "state")
        pf = str(pathlib.Path(rt_dir) / "daemon.port")
    try:
        return pathlib.Path(pf).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


_ENV_LOCAL_TOKEN_UNRESOLVED = object()
_ENV_LOCAL_TOKEN = _ENV_LOCAL_TOKEN_UNRESOLVED


def _env_local_token():
    """MIND_API_TOKEN read from the gitignored .env.local, cached per process.

    The negative result is cached too, deliberately: on a box with no token
    configured this costs ONE failed open per process instead of one per daemon
    call, and every store read/write on the box goes through rt_call.

    Fail-open by contract: an absent, unreadable, or token-less .env.local
    yields "". Never raises and never logs the value.

    NOT a fleet default (g-358-71). This docstring read "today's default on every
    box" -- the same false premise its shell twin carried (_runtime.sh
    ::_rt_api_token, corrected in the same change). Measured 2026-09-05: one box
    had MIND_API_TOKEN SET while another box had it in neither the ambient env nor
    .env.local, so both states are live simultaneously and the token-set box is
    the one where a missing Authorization header 401s. The caching rationale is
    unchanged; only the claim about the fleet was wrong, and it mattered because
    it answered "does my caller need a bearer?" with a confident no.
    """
    global _ENV_LOCAL_TOKEN
    if _ENV_LOCAL_TOKEN is not _ENV_LOCAL_TOKEN_UNRESOLVED:
        return _ENV_LOCAL_TOKEN
    _ENV_LOCAL_TOKEN = ""
    try:
        raw = (_PROJECT_ROOT / ".env.local").read_text(encoding="utf-8")
    except OSError:
        return _ENV_LOCAL_TOKEN
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip() != "MIND_API_TOKEN":
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        _ENV_LOCAL_TOKEN = val.strip()
        break
    return _ENV_LOCAL_TOKEN


def _api_token():
    """The bearer token for the Authorization header: env first, .env.local second.

    WHY THE FALLBACK EXISTS (g-358-60). Once MIND_API_TOKEN is set on the daemon,
    FR-4 (server.py's bearer check) demands a matching bearer on EVERY request -- LOCAL
    callers included -- but the ambient environment of an ad-hoc Bash tool call
    carries no such variable, so every store call on the box would 401. The one
    surface that reaches every tool call, `.claude/settings.json` env, is
    GIT-TRACKED and must never hold a credential (guard-724). `.env.local` is the
    sanctioned mode-600 gitignored secret store, so the client READS the token
    there rather than the token being pushed into every process environment.

    The env var is re-read on every call (free, and it keeps monkeypatching
    honest); only the FILE read is cached.
    """
    tok = os.environ.get("MIND_API_TOKEN", "").strip()
    if tok:
        return tok
    return _env_local_token()


def rt_call(method, path, query=None, body=None, headers=None):
    """Call the daemon; return the response body (str) on HTTP 2xx.

    query: str ("a=1&b=2") or dict (urlencoded). body: str (sent raw, like
    curl -d). Raises RtError on 4xx/5xx or unreachable -- never falls back.
    """
    port = _port()
    if not port:
        raise RtError(
            "daemon not reachable: no mind_api/state/daemon.port. Ensure the daemon "
            "is running (SessionStart hook / core/scripts/mind-api-start.sh). "
            "Daemon-only: no CLI fallback (.claude/rules/no-python-cli-fallback.md)."
        )
    url = "http://127.0.0.1:%s%s" % (port, path)
    if query:
        if not isinstance(query, str):
            query = urllib.parse.urlencode(query)
        url += "?" + query

    h = {
        "X-Runtime-Client": "python",
        # The path's own bytes: http.client sends a header as latin-1 and raises on any other text.
        "X-Mind-Home": os.fsencode(_PROJECT_ROOT).decode("latin-1"),
        "X-Mind-Tenant": os.environ.get("MIND_TENANT", "default"),
    }
    agent = os.environ.get("MIND_AGENT")
    if agent:
        h["X-Mind-Agent"] = agent
    # FR-4 (BRD Shared-State-API): attach the daemon bearer token when one is
    # configured -- ambient env, else .env.local (see _api_token; parity with
    # _runtime.sh rt_curl). Neither → no header → byte-identical to today's
    # localhost-only calls.
    _tok = _api_token()
    if _tok:
        h["Authorization"] = "Bearer " + _tok
    # Forward the calling session's SID, as _runtime.sh rt_curl does: the daemon routes a worker
    # Body's WM to its fork by this header, so without it Python reads missed the fork (guard-5909).
    # Safe as an env read: the daemon never imports this module (guard-2480, measured 2026-11-24).
    sid = os.environ.get("MIND_SID")
    if sid:
        h["X-Mind-Sid"] = sid
    if headers:
        h.update(headers)

    data = None
    if body is not None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        # curl -d default; daemon reads the raw body regardless. Matching the
        # header keeps the wire identical to the .sh client.
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")

    req = urllib.request.Request(url, data=data, method=method, headers=h)
    timeout = float(os.environ.get("RT_CURL_TIMEOUT", "30"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", "replace")
        raise RtError(
            "daemon HTTP %s for %s %s" % (e.code, method, path),
            status=e.code, body=err_body)
    except urllib.error.URLError as e:
        raise RtError(
            "daemon unreachable for %s %s: %s. Daemon-only: no CLI fallback."
            % (method, path, e.reason))
    except (TimeoutError, OSError) as e:
        # READ-PHASE transport failure. urlopen's URLError wrapper covers the
        # CONNECT phase; once the request has been sent and accepted, a socket
        # timeout surfaces as a BARE TimeoutError out of
        # http.client.getresponse -> socket.recv_into and reaches no clause
        # above. So every caller that does `except _rt.RtError` to fail soft
        # could not catch the one failure mode it most needed to.
        #
        # Measured 2026-08-21 (foxtrot, laptop-host, ):
        # cargo-cult-detector.py wraps its only daemon call in exactly that
        # handler, printed "falling back to Idea path", and then died on an
        # unhandled TimeoutError anyway — the Idea was never filed and the
        # counter never reset, while recurring-close's auto-contract path
        # relayed the traceback and still exited 0.
        #
        # ORDERING IS LOAD-BEARING: urllib's HTTPError and URLError are both
        # OSError subclasses, so this arm MUST stay below them or it would
        # swallow their richer diagnostics (status, body, reason). TimeoutError
        # is itself an OSError subclass; it is named explicitly because it is
        # the measured case and the name is the documentation.
        raise RtError(
            "daemon transport failure for %s %s: %r. Daemon-only: no CLI fallback."
            % (method, path, e))


# --- Helpers for the daemon-migrated operations framework .py callers need.
# Query/body contracts copied verbatim from the canonical .sh wrappers
# (aspirations-{add-goal,read,complete-by}.sh, wm-read.sh) so there is one
# contract, owned by the daemon endpoint, with two thin clients.

def _q(s):
    return urllib.parse.quote(str(s), safe="")


def _close_path_header():
    """{"X-Mind-Close-Path": worker|reducer|session}, or {} when the box cannot
    say. Runs the detector the shell wrappers run (close-path.sh), so a completed
    close written from Python carries closed_via too (g-378-19169)."""
    try:
        from _runtime_bash import BASH  # lazy: only close-capable calls pay it
        script = pathlib.Path(__file__).resolve().with_name("close-path.sh")
        via = subprocess.run([BASH, script.as_posix()], capture_output=True,
                             text=True, timeout=30).stdout.strip()
    except (ImportError, OSError, subprocess.SubprocessError):
        return {}
    return {"X-Mind-Close-Path": via} if via else {}


def aspirations_add_goal(asp_id, record, source="world", overrides=None):
    """POST /v1/aspirations/add-goal. record: dict|json-str. overrides:
    {"Duplication": "why", ...} -> X-Mind-Override-Duplication header.
    Returns the parsed daemon response (dict)."""
    query = "asp_id=%s&source=%s" % (_q(asp_id), _q(source))
    hdr = _close_path_header()  # read by the daemon only for a goal filed completed
    for key, val in (overrides or {}).items():
        hdr["X-Mind-Override-%s" % key] = val
    payload = record if isinstance(record, str) else json.dumps(record)
    return json.loads(
        rt_call("POST", "/v1/aspirations/add-goal", query=query,
                body=payload, headers=hdr))


def aspirations_read(source="world", active=False, active_compact=False,
                     asp_id=None, limit=None, archive=False):
    """GET /v1/aspirations/read. Returns the raw JSON text the deleted
    `aspirations.py read` CLI used to print (callers json.loads as before).

    `archive=True` returns aspirations-archive.jsonl instead of the live
    store — a BARE list of aspirations (each with its nested `goals`), not
    the `{"aspirations": [...]}` envelope the active reads return. Callers
    resolving a goal-id MUST read both stores: a goal inside a COMPLETED,
    archived aspiration is absent from every live read, so a live-only
    lookup reports not-found — indistinguishable from an id that never
    existed (guard-1555; g-115-3916 measured a 37-day defer freeze from
    exactly this).
    """
    query = "source=%s" % _q(source)
    if active:
        query += "&active=1"
    if active_compact:
        query += "&active_compact=1"
    if archive:
        query += "&archive=1"
    if asp_id:
        query += "&id=%s" % _q(asp_id)
    if limit is not None:
        query += "&limit=%s" % _q(limit)
    return rt_call("GET", "/v1/aspirations/read", query=query)


def aspirations_complete_by(goal_id, source="world", agent_name=None,
                            key_finding=None):
    """POST /v1/aspirations/complete-by. Returns parsed daemon response."""
    query = "goal_id=%s&source=%s" % (_q(goal_id), _q(source))
    if agent_name:
        query += "&agent_name=%s" % _q(agent_name)
    if key_finding:
        query += "&key_finding=%s" % _q(key_finding)
    return json.loads(
        rt_call("POST", "/v1/aspirations/complete-by", query=query,
                headers=_close_path_header()))


def aspirations_rehome_goal(goal_id, to_asp, reason=None, source="world",
                            dry_run=False):
    """POST /v1/aspirations/rehome-goal (): move ONE goal into `to_asp`
    under its SAME id; the source copy becomes a superseded pointer. Raises
    RtError on any non-2xx, like every rt_call. Returns the parsed response."""
    query = "goal_id=%s&to_asp=%s&source=%s" % (_q(goal_id), _q(to_asp), _q(source))
    if reason:
        query += "&reason=%s" % _q(reason)
    if dry_run:
        query += "&dry_run=true"
    return json.loads(
        rt_call("POST", "/v1/aspirations/rehome-goal", query=query))


def aspirations_update_goal(goal_id, field, value, source="world"):
    """POST /v1/aspirations/update-goal. Returns the parsed daemon response.

    `value` is a PYTHON value, JSON-encoded into the raw body exactly as
    aspirations-update-goal.sh does -- so `None` sends the body `null`, which
    is how a field is CLEARED (guard-5211: the shell form passes the literal
    string "null"; from Python pass None and let json.dumps produce it). The
    shell wrapper's string->type coercion heuristic is deliberately NOT
    duplicated here: it exists to recover types from argv strings, and a
    Python caller already holds the typed value (guard-547 -- do not grow a
    second copy of logic that can drift from the first).

    FAILURE IS LOUD BY CONSTRUCTION. rt_call raises RtError on any non-2xx and
    on an unreachable daemon, and RtError carries the daemon's response body.
    This is the whole point of the function: the deleted-by-cutover
    `aspirations.py update-goal` CLI could print an Error line and still exit
    0 on some boxes, so callers reading only an rc saw a silent no-op
    (g-115-9621). Callers must let RtError propagate or surface `.body` --
    never reduce it to a boolean (rb-10397).
    """
    query = "id=%s&field=%s&source=%s" % (_q(goal_id), _q(field), _q(source))
    sid = os.environ.get("MIND_SID")
    if sid:
        query += "&sid=%s" % _q(sid)
    # A body dict carries the status under "value" (groom.write_status).
    status = value.get("value") if isinstance(value, dict) else value
    closing = field == "status" and status == "completed"
    return json.loads(
        rt_call("POST", "/v1/aspirations/update-goal",
                query=query, body=json.dumps(value),
                headers=_close_path_header() if closing else None))


def aspirations_update_goal_fields(goal_id, fields, source="world"):
    """POST /v1/aspirations/update-goal-fields (): several flat
    fields of ONE goal in ONE locked rewrite of the store, each read back from
    the authoritative store. `fields` maps name -> PYTHON value (None clears).

    Only a narrow allowlist is accepted (the recurring-close counters and
    iteration-close's close stamps, g-374-495); the endpoint names it in the
    refusal. A refusal, and a field the read-back could
    not confirm, both raise RtError (never a False): `.body` is the daemon's
    JSON, whose `unwritten` lists EXACTLY the fields that did not land, so a
    caller can name them without parsing prose.
    """
    query = "id=%s&source=%s" % (_q(goal_id), _q(source))
    return json.loads(
        rt_call("POST", "/v1/aspirations/update-goal-fields",
                query=query, body=json.dumps({"fields": fields})))


def wm_read(slot=None, as_json=True):
    """GET /v1/wm/read. Returns the raw body the deleted `wm.py read` CLI
    printed (JSON when as_json, else YAML)."""
    parts = []
    if slot:
        parts.append("slot=%s" % _q(slot))
    if as_json:
        parts.append("json=1")
    return rt_call("GET", "/v1/wm/read", query="&".join(parts) or None)


def store_increment(store, rec_id, field, expect_key=None):
    """POST /v1/store/increment. Contract copied verbatim from
    reasoning-bank-increment.sh / guardrails-increment.sh
    (store=<key>&id=<id>&field=<dotted>[&expect_key=<16 hex>]). field is the full
    dotted path, e.g. 'utilization.times_helpful'. Returns the parsed daemon response.

    expect_key (g-306-747) is the content key of the record the caller means, for an id
    that a cross-box merge re-identified another record off (daemon: g-115-15964). Leave it
    None unless the daemon refused the plain call as displaced_id_unasserted: an asserted
    increment leaves the counter spool lane and writes the record's embedded counter block
    (guard-7991). A caller that sends one must require the answer's precondition echo,
    because a daemon that predates the parameter ignores it and answers 200 (guard-5505)."""
    query = "store=%s&id=%s&field=%s" % (_q(store), _q(rec_id), _q(field))
    if expect_key is not None:
        query += "&expect_key=%s" % _q(expect_key)
    return json.loads(rt_call("POST", "/v1/store/increment", query=query))


def store_set_field(store, rec_id, field, value, expect_key=None):
    """POST /v1/store/set-field. Contract copied verbatim from
    reasoning-bank-update-field.sh / guardrails-update-field.sh
    (store=<key>&id=<id>&field=<field>&value=<value>[&expect_key=<16 hex>]). Returns the
    parsed daemon response.

    expect_key (g-306-784) is the content key of the record the caller means, for an id that a
    cross-box merge re-identified another record off (daemon: g-115-11557). Leave it None unless
    the daemon refused the plain call as displaced_id_unasserted. A caller that sends one must
    require the answer's precondition echo, because a daemon that predates the parameter ignores
    it and answers 200 (guard-5505).

    The .sh wrappers now send the value as the request body (g-378-18502). This helper keeps the
    query form, which the daemon still serves, because its one caller writes a short flag. A long
    value must go in the body: a request line over 65,536 bytes is refused with 414."""
    query = "store=%s&id=%s&field=%s&value=%s" % (
        _q(store), _q(rec_id), _q(field), _q(value))
    if expect_key is not None:
        query += "&expect_key=%s" % _q(expect_key)
    return json.loads(rt_call("POST", "/v1/store/set-field", query=query))


# --- Tolerant decode helpers () -----------------------------------
# Shared decode primitives for daemon aspirations_read bodies that need the
#  raw_decode recovery + guard-383 fatal contract. Extracted from
# 4 near-identical sites (consolidation-health.py, defer-recheck.py inline,
# parent-supersession-sweep.py, precondition-defer-recheck.py).
#
# Contract per guard-383 (N>=2-source aggregators):
#   - Empty / whitespace-only body: return empty marker (list or None per shape).
#     A genuinely-empty queue is NOT a source error.
#   - Valid JSON: return decoded object.
#   - Valid prefix + trailing garbage ( shape): raw_decode recovers
#     the prefix; recovery is NOT a source error.
#   - JSONDecodeError: emit ONE stderr diagnostic, sys.exit(1).
#   - Wrong-type aggregate: emit stderr diagnostic, sys.exit(1).
#
# The single fail-open boundary is the caller's shell wrapper (`|| echo WARN`),
# never inside the aggregator (rb-347). `source` is treated as an opaque tag
# in stderr — callers pass e.g. "consolidation-health: world" to preserve the
# existing diagnostic identity.

def _raw_decode_or_fatal(source, stripped):
    """Shared body of tolerant_decode_*: raw_decode + JSONDecodeError fatal.
    Returns the decoded object; never returns on JSONDecodeError."""
    import sys
    try:
        obj, _ = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError as exc:
        body_prefix = stripped[:120].replace("\n", "\\n")
        print(
            "%s JSONDecodeError (%s); body prefix: %r" % (source, exc, body_prefix),
            file=sys.stderr,
        )
        sys.exit(1)
    return obj


def tolerant_decode_list(source, raw):
    """Tolerant decode of daemon aspirations_read body that MUST be a list.

    Returns [] on genuinely-empty body; the decoded list on success.
    sys.exit(1) on JSONDecodeError or non-list aggregate (guard-383).

    Used by sites that expect a list-only queue shape (consolidation-health.py).
    """
    import sys
    stripped = (raw or "").lstrip()
    if not stripped:
        return []  # genuinely empty — valid state, not a source error
    obj = _raw_decode_or_fatal(source, stripped)
    if not isinstance(obj, list):
        body_prefix = stripped[:120].replace("\n", "\\n")
        print(
            "%s non-list aggregate (type=%s); body prefix: %r"
            % (source, type(obj).__name__, body_prefix),
            file=sys.stderr,
        )
        sys.exit(1)
    return obj


def tolerant_decode_aggregate(source, raw):
    """Tolerant decode of daemon aspirations_read body that accepts dict-or-list.

    Returns None on genuinely-empty body (caller maps None -> []); dict or list
    on success. sys.exit(1) on JSONDecodeError or non-dict-and-non-list
    aggregate (guard-383).

    Used by sites that accept either a dict (with "aspirations" key) or a bare
    list (parent-supersession-sweep.py, precondition-defer-recheck.py,
    defer-recheck.py).
    """
    import sys
    stripped = (raw or "").lstrip()
    if not stripped:
        return None  # genuinely empty — valid state, not a source error
    obj = _raw_decode_or_fatal(source, stripped)
    if not isinstance(obj, (dict, list)):
        body_prefix = stripped[:120].replace("\n", "\\n")
        print(
            "%s non-dict-and-non-list aggregate (type=%s); body prefix: %r"
            % (source, type(obj).__name__, body_prefix),
            file=sys.stderr,
        )
        sys.exit(1)
    return obj
