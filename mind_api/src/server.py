"""HTTP request router and Response shape.

stdlib http.server.ThreadingHTTPServer is the transport. Concurrent requests
are handled on a thread pool managed by the stdlib. Endpoints are pure
functions; thread safety is the cache + jsonl_cache's job.

Why ThreadingHTTPServer over asyncio: stdlib + zero learning curve + every
endpoint we have is millisecond-scale I/O. If benchmarks ever show thread
contention dominating (Decision 1, Q1), we swap in aiohttp here without
touching endpoints.
"""
from __future__ import annotations

import hmac
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qs, urlsplit

from . import __version__
from . import lifecycle
from . import stats as _stats
from .agent_paths import AgentPathResolver, AgentPaths
from .endpoints import load_all


def _log_internal_error(method: str, path: str) -> None:
    """Log the FULL traceback of the current exception server-side ().

    Called from the request handler's catch-all immediately before it builds
    the sanitized 500 ``internal_error`` response. The client gets one
    exception line and, until this landed, NOTHING was recorded anywhere
    server-side — a live scoring TypeError on a peer deployment left no trace
    in any daemon log, turning a one-look diagnosis into archaeology. stderr
    is the daemon's fd-attached spawn.log, so this lands there. Must never
    raise (best-effort logging inside an error path).
    """
    try:
        import traceback
        sys.stderr.write("[server] internal_error on %s %s\n%s"
                         % (method, path, traceback.format_exc()))
        sys.stderr.flush()
    except Exception:
        pass


# --- Request body normalization --------------------------------------------

def _normalize_request_body(raw: bytes) -> bytes:
    """Normalize a POST body to valid UTF-8 bytes at the single door.

    Some clients (Windows shells using the cp1252 codepage) encode the body
    in CP1252 rather than UTF-8 — an em-dash arrives as the lone byte 0x97
    instead of the UTF-8 sequence 0xE2 0x80 0x94. Every endpoint then does a
    strict ``body.decode("utf-8")``; that raises UnicodeDecodeError and
    surfaces as a 500, silently dropping the agent's write (board posts,
    reasoning-bank lessons, working-memory, experience — learning/coordination
    DATA LOSS). Normalizing once HERE means all ~20 endpoint decode sites see
    clean UTF-8 with zero per-endpoint changes (single source of truth).

    We re-decode invalid bytes as cp1252 (which maps 0x97 -> U+2014 em-dash)
    then re-encode UTF-8, RECOVERING the intended character rather than
    blanking it to U+FFFD. cp1252 has 5 undefined byte positions; errors=
    "replace" covers only those rare cases. The response side answers in valid
    UTF-8 too (Response.text/json). (Lodestar B5; reinforced by rb-739:
    the cp1252<->utf-8 transform is the canonical mojibake recovery.)
    """
    if not raw:
        return raw
    try:
        raw.decode("utf-8")
        return raw  # already valid UTF-8 — the overwhelmingly common case
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace").encode("utf-8")


# --- Response shape --------------------------------------------------------

class Response:
    """Endpoint return value.

    Body is bytes on the wire. `text()` and `json()` encode for you; the
    raw `__init__` form is for endpoints that need exact byte control.
    """

    __slots__ = ("status", "body", "content_type")

    def __init__(self, status: int, body: bytes, content_type: str = "application/octet-stream"):
        self.status = status
        self.body = body
        self.content_type = content_type

    @classmethod
    def text(cls, s: str, status: int = 200, content_type: str = "text/plain") -> "Response":
        #  FIX A: a lone surrogate (persisted U+DC9D) must not nuke the
        # whole response with a UnicodeEncodeError. backslashreplace answers with
        # its escape, \udc9d: valid UTF-8, and in JSON, which most callers send
        # through here, the same value. surrogatepass sent bytes that are not
        # UTF-8, and a script that decodes strictly died on them.
        return cls(status, s.encode("utf-8", "backslashreplace"), content_type)

    @classmethod
    def json(cls, obj: Any, status: int = 200) -> "Response":
        return cls(
            status,
            json.dumps(obj, ensure_ascii=False).encode("utf-8", "backslashreplace"),
            "application/json",
        )

    @classmethod
    def error(cls, status: int, code: str, detail: str = "") -> "Response":
        return cls.json({"error": code, "detail": detail}, status=status)


# --- Request context --------------------------------------------------------

class RequestContext:
    """Per-request bag passed to every handler.

    Holds the parsed query, the resolved agent paths, the daemon's own PID
    and port, and the request body bytes for POST endpoints.
    """

    __slots__ = ("method", "path", "query", "body", "_paths", "_paths_factory",
                 "pid", "port", "headers", "tenant")

    def __init__(
        self,
        method: str,
        path: str,
        query: Dict[str, str],
        body: bytes,
        paths: Optional[AgentPaths],
        pid: int,
        port: int,
        headers: Dict[str, str],
        tenant: str = "default",
        paths_factory: Optional[Callable[[], AgentPaths]] = None,
    ):
        self.method = method
        self.path = path
        self.query = query
        self.body = body
        self._paths = paths
        self._paths_factory = paths_factory
        self.pid = pid
        self.port = port
        self.headers = headers
        self.tenant = tenant

    @property
    def paths(self) -> AgentPaths:
        """Resolved agent paths — resolved LAZILY on first access ().

        On a pre-init deployment (no world configured yet, no local-paths.conf,
        no .mind-data/) AgentPathResolver.resolve() raises RuntimeError. Eager
        per-request resolution 500'd EVERY route including /v1/admin/health,
        whose contract is "always succeeds when the daemon is up" — breaking
        the spawn-confirmation probe in mind-api-start.sh. Deferring to
        first ACCESS lets path-free admin endpoints serve pre-init while
        endpoints that touch paths keep the identical loud RuntimeError
        (mapped to 500 by _serve's generic handler). Loud-at-use preserved.
        """
        if self._paths is None and self._paths_factory is not None:
            self._paths = self._paths_factory()
        return self._paths


# --- access-log self-rotation ----------------------------------------------
#
# The access log had NO size bound: one JSONL line per request, appended
# forever (measured 2026-08-21: 100 MB on one dev box vs 4.8 MB on prod —
# same writer, different traffic; user-reported). Self-rotation in the writer
# rather than logrotate/cron so the fix travels with the promotion cycle and
# needs no per-box setup. ONE previous generation (`access.log.1`) is kept,
# not zero: the log is a documented forensic source — rb-3277 diagnoses
# cross-box write-vs-pull-lag by grepping recent team-state PUT statuses —
# so rotation must preserve a recent-history window (~2x cap ≈ days at
# observed traffic), and a rename keeps the old generation grep-able JSONL.

ACCESS_LOG_MAX_BYTES = 10 * 1024 * 1024

_ACCESS_LOG_LOCK = threading.Lock()


def _rotate_access_log_if_oversize(path: Path, max_bytes: int = ACCESS_LOG_MAX_BYTES) -> bool:
    """Rotate `path` to `<name>.1` (clobbering any prior generation) when it
    has reached max_bytes. Returns True when a rotation happened.

    Caller must hold _ACCESS_LOG_LOCK. Fail-quiet toward NOT rotating: on any
    OSError (file missing on first request; a concurrently-open handle on
    Windows making os.replace refuse) the append simply continues against the
    current file — an oversized log for one more request beats a lost line.
    """
    try:
        if path.stat().st_size < max_bytes:
            return False
        os.replace(path, path.with_name(path.name + ".1"))
        return True
    except OSError:
        return False


# --- HTTP handler -----------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    """Dispatches HTTP requests to registered endpoints.

    The handler is intentionally thin: parse method + path + query + body,
    look up the route, call the endpoint, write the Response. Endpoints
    should hold no daemon-wide state — they reach into shared caches via
    module singletons (e.g. jsonl_cache.cache()) so concurrency is local
    to the cache, not the handler.
    """

    # Owned by Server (set after construction).
    routes: Dict
    resolver: AgentPathResolver
    pid: int
    port: int
    access_log_path: Path

    # Quiet the default per-request stderr log. We write our own JSON
    # access log instead.
    def log_message(self, format, *args):  # noqa: A003 - stdlib API
        return

    def do_GET(self):  # noqa: N802 - stdlib API
        self._serve("GET")

    def do_POST(self):  # noqa: N802 - stdlib API
        self._serve("POST")

    def _serve(self, method: str) -> None:
        started = time.monotonic()
        self._client_gone = False
        # Pre-bind so the access_log in the finally clause has something to
        # read even if an exception fires before they're set in the try.
        resp: Optional[Response] = None
        agent_header = ""
        try:
            parts = urlsplit(self.path)
            path = parts.path
            query = self._flatten_qs(parse_qs(parts.query, keep_blank_values=True))

            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b""
            # B5: recover a cp1252-encoded body (Windows em-dash 0x97 etc.) to
            # valid UTF-8 once, so every endpoint's strict body.decode("utf-8")
            # sees clean bytes instead of 500-ing and dropping the write.
            body = _normalize_request_body(body)

            agent_header = self.headers.get("X-Mind-Agent", "")
            # : do NOT resolve here. Resolution happens lazily at the
            # first ctx.paths access (see RequestContext.paths) so a pre-init
            # deployment can still serve /v1/admin/health and the other
            # path-free admin routes.

            # X-Mind-Tenant: H9-light tenant seam (Phase 5). Today the
            # value is propagated through ctx for future use but does NOT
            # select a non-default (world, meta) pair — the default tenant
            # is `paths.tenant` (Tenant(world=paths.world, meta=paths.meta)
            # from agent_paths.py). H5 (multi-tenant runtime, post-stop)
            # will extend AgentPathResolver to map the header value to a
            # non-default Tenant. HTTP headers are case-insensitive
            # (RFC 7230); .get() on http.client.HTTPMessage is already
            # case-insensitive.
            tenant_header = self.headers.get("X-Mind-Tenant", "") or "default"

            ctx = RequestContext(
                method=method,
                path=path,
                query=query,
                body=body,
                paths=None,
                pid=self.pid,
                port=self.port,
                headers={k.lower(): v for k, v in self.headers.items()},
                tenant=tenant_header,
                paths_factory=lambda: self.resolver.resolve(agent_header),
            )

            # FR-4 (daemon auth, BRD Shared-State-API): bearer-token
            # AUTHENTICATION for remote fleet clients, GATED behind MIND_API_TOKEN
            # (unset = today's localhost-only no-auth default → byte-identical
            # legacy behavior, NFR-1 back-compat). When set, EVERY request MUST
            # present a matching `Authorization: Bearer <token>`; a missing or
            # wrong token is refused 401 BEFORE any handler, tenant check, or
            # backend call. This is authentication (401 — who are you), distinct
            # from the tenant authz below (403 — you may not touch this customer).
            # Constant-time compare (hmac.compare_digest) so a wrong token cannot
            # be timing-probed. Paired with the FR-5 fail-closed bind guard in
            # start(): a non-loopback bind REQUIRES this token to be set, so the
            # daemon can never expose a routable interface without authentication.
            _api_token = os.environ.get("MIND_API_TOKEN", "").strip()
            if _api_token:
                _auth = ctx.headers.get("authorization", "")
                _presented = (_auth[7:].strip()
                              if _auth[:7].lower() == "bearer " else "")
                if not _presented or not hmac.compare_digest(_presented, _api_token):
                    resp = Response.error(
                        401, "unauthorized",
                        "missing or invalid bearer token")
                    self._write_response(resp)
                    return

            # Not this daemon's home: it was renamed or replaced, or the caller runs in a copy of
            # it. Refuse everything, health too, before a store is read as empty, a write makes a
            # folder at the old path, or a copy's lesson lands in the original. "no route for" is
            # what the shell client reads as a daemon to replace: it starts one in the home it
            # runs in, and sends the request to that one. After the token check, because this
            # looks at a path that the caller names.
            caller_home = self.headers.get("X-Mind-Home", "")
            wrong_home = None
            if lifecycle.home_moved():
                wrong_home = ("home_moved", "this daemon's home is no longer at the path it was started with")
            elif caller_home and lifecycle.home_copied(caller_home, self.resolver.project_root):
                wrong_home = ("home_copied", "this daemon serves the home that the caller's was copied from")
            if wrong_home:
                resp = Response.error(421, wrong_home[0], f"no route for {method} {path}: {wrong_home[1]}. "
                                                          "Nothing was read or written")
                self._write_response(resp)
                return

            # T-c (): multi-tenant customer activation + app-authz,
            # GATED behind MIND_MULTI_TENANT (default OFF = today's single-tenant
            # deployment). OFF: the tenant header is still propagated through
            # ctx.tenant (the R4 seam, unchanged) but does NOT scope storage keys
            # and is NOT authz-checked — byte-identical legacy behavior. ON: the
            # daemon is authenticated for exactly one customer (MIND_CUSTOMER,
            # default "default"); a mismatched X-Mind-Tenant is rejected 403
            # BEFORE any handler/backend call (defense in depth behind the IAM
            # prefix-conditions), and the matching customer is activated so the
            # OwnCloudBackend key builders carry the <customer>/ prefix. The
            # set/reset live in storage_backend (the cloud-SDK-free seam) so this
            # path never imports the cloud backend (LocalBackend hosts stay clean).
            _cust_token = None
            if os.environ.get("MIND_MULTI_TENANT", "").strip().lower() in (
                    "1", "true", "yes"):
                from storage_backend import set_customer, reset_customer
                authed_customer = (os.environ.get("MIND_CUSTOMER", "")
                                   or "default").strip().strip("/") or "default"
                if ctx.tenant != authed_customer:
                    resp = Response.error(
                        403, "tenant_forbidden",
                        f"X-Mind-Tenant {ctx.tenant!r} not authorized for this "
                        f"daemon (serves {authed_customer!r})")
                    self._write_response(resp)
                    return
                _cust_token = set_customer(ctx.tenant)

            _sid_token = _agent_token = _meta_token = None
            try:
                # Name the calling session and agent for what the daemon does in-process:
                # gate firings, and changelog and history attribution. Without this each
                # carries the session and agent that spawned this daemon, whose env we
                # inherited (guard-2480; the session , the agent ). The meta
                # dir is named as a callable because ctx.paths resolves lazily, and a route
                # that needs no paths must not resolve them. Inside the try, so a failure
                # here still resets the customer.
                from _gate_log import (set_request_session, reset_request_session,
                                       set_request_meta_dir, reset_request_meta_dir)
                from _fileops import set_request_agent, reset_request_agent
                _sid_token = set_request_session(ctx.headers.get("x-mind-sid"))
                _agent_token = set_request_agent(ctx.headers.get("x-mind-agent"))
                _meta_token = set_request_meta_dir(lambda: ctx.paths.meta)
                handler = self.routes.get((method, path))
                if handler is None:
                    resp = Response.error(404, "not_found", f"no route for {method} {path}")
                else:
                    resp = handler(ctx)
            finally:
                # Reset within the request so the customer never leaks to the next
                # request on a reused thread (defensive — ThreadingHTTPServer
                # spawns per-request threads today, but a future pool must be safe).
                # The session, agent and meta dir reset for the same reason.
                if _meta_token is not None:
                    reset_request_meta_dir(_meta_token)
                if _agent_token is not None:
                    reset_request_agent(_agent_token)
                if _sid_token is not None:
                    reset_request_session(_sid_token)
                if _cust_token is not None:
                    reset_customer(_cust_token)

            self._write_response(resp)
        except Exception as e:  # pragma: no cover — defensive
            # own-cloud RMW conflict (#38): an If-Match stale-lock-break
            # ConflictError — the remote object moved between a handler's
            # in-lock fresh read and its PUT (the DDB lock was force-broken by
            # a crashed/reclaimed holder on another machine) — is a TRANSIENT
            # optimistic-concurrency conflict, not an internal fault. Map it to
            # a 409 the caller can safely retry, distinct from a 500. The
            # high-value shared-store handlers retry in-process
            # (file_locks.locked_rmw) so most conflicts never reach here; this
            # is the universal floor for every other handler. isinstance against
            # the backend's conflict_error is () on LocalBackend (matches
            # nothing — zero behavior change off own-cloud) and ConflictError on
            # OwnCloudBackend. Lazy import keeps server.py importable on a
            # LocalBackend-only host without the cloud-backend dependencies.
            _is_conflict = False
            try:
                from storage_backend import get_backend
                _is_conflict = isinstance(e, get_backend().conflict_error)
            except Exception:
                _is_conflict = False
            # : per-path FIFO backpressure (queue full / wait
            # timeout) is orderly load-shedding, not an internal fault —
            # map to 429 with the distinct error code the BRD requires
            # (callers must never see a raw "Could not acquire lock" for
            # daemon-queued paths). Lazy import, same pattern as above.
            _is_backpressure = False
            try:
                from _write_queue import WriteQueueBackpressure
                _is_backpressure = isinstance(e, WriteQueueBackpressure)
            except Exception:
                _is_backpressure = False
            # : the STRUCTURAL non-ownership case, classified by TYPE
            # (same lazy-import shape as _is_conflict below — zero behaviour
            # change off own-cloud, where no_claim_error is the empty tuple).
            # Tested BEFORE _is_conflict: NoClaimError is the more specific
            # verdict, and a box that cannot ever land this write must not be
            # told to "discriminate before retrying".
            _is_no_claim = False
            try:
                from storage_backend import get_backend
                _nce = getattr(get_backend(), "no_claim_error", ())
                _is_no_claim = bool(_nce) and isinstance(e, _nce)
            except Exception:
                _is_no_claim = False
            # : the owner-address store gate refused the write. The caller fixes it
            # (write the shape form the message names), so it is a 400 that carries the fix,
            # not a 500 that reads as a daemon fault and sends the agent to file an
            # infrastructure blocker. Lazy import, the same shape as the checks above.
            _is_owner_pii = False
            try:
                from owner_pii_store_gate import OwnerPiiRefused
                _is_owner_pii = isinstance(e, OwnerPiiRefused)
            except Exception:
                _is_owner_pii = False
            if _is_owner_pii:
                resp = Response.error(400, "owner_address_refused", str(e)[:900])
            elif _is_no_claim:
                resp = Response.error(409, "no_claim", str(e)[:600])
            elif _is_backpressure:
                resp = Response.error(
                    429, "write_queue_backpressure",
                    type(e).__name__ + ": " + str(e)[:300])
            elif _is_conflict:
                # . Report only what the exception LICENSES. The
                # previous text asserted "remote changed ... safe to retry" —
                # both derived from the exception TYPE, neither observed. This
                # handler never reads remote state, so "remote changed" is a
                # claim about something it did not look at, and "safe to retry"
                # is advice built on that claim.
                #
                # Measured counter-case (, 2026-07-29): the remote was
                # STATIC — double-HEAD returned the same version 15s apart —
                # while the local mirror sat 11,057 bytes behind. 8 attempts over
                # ~2.5min of escalating backoff all conflicted identically,
                # because retrying cannot fix a stale local read. Worse, the
                # message asserted the OPPOSITE of persistence, so guard-908's
                # retry-playbook trigger could not fire. A self-declared-retryable
                # error that is not retryable is worse than no advice: it is
                # confident, specific, and wrong, so nothing prompts a re-look.
                #
                # What IS known here: the write was rejected on a version
                # precondition and did not land. The CAUSE is not measured, and
                # the two candidates need OPPOSITE responses — so name both and
                # hand over the discriminator instead of picking one.
                resp = Response.error(
                    409, "write_conflict",
                    "optimistic-concurrency conflict: the write was rejected on "
                    "a version precondition and did NOT land. WHY it failed is "
                    "NOT measured here — a live remote change and a STALE LOCAL "
                    "MIRROR raise this same error and need opposite responses "
                    "(retry vs. refresh first). Discriminate before retrying: "
                    "HEAD the remote twice; an UNCHANGED version means local is "
                    "behind and every retry will conflict identically (g-115-3782). "
                    "THIRD CASE, STRUCTURAL (g-115-8028): if the target is an agent "
                    "dir this box does not own, NEITHER retry NOR refresh can ever "
                    "succeed from here — the box is permanently behind the "
                    "claim-holder's advancing version. See the no_claim error")
            else:
                # : no repr(e) — repr of a UnicodeError embeds the
                # whole failed payload and re-triggers the surrogate cascade
                # (empty body).
                _log_internal_error(method, getattr(self, "path", "?"))
                detail = type(e).__name__ + ": " + str(e)[:200]
                resp = Response.error(500, "internal_error", detail)
            try:
                self._write_response(resp)
            except Exception:
                pass
        finally:
            dur_ms = (time.monotonic() - started) * 1000.0
            self._access_log(method, dur_ms, resp, agent_header)

    @staticmethod
    def _flatten_qs(qs: Dict[str, list]) -> Dict[str, str]:
        # parse_qs gives lists per key; flatten to last-value for caller ergonomics.
        return {k: v[-1] for k, v in qs.items() if v}

    def _write_response(self, resp: Response) -> None:
        # : a client that gave up (a hook client's curl --max-time) closes the socket before the reply is
        # written. That is the CLIENT's timeout, not a server fault: it must not reach the handler's
        # `except Exception` and be logged as a 500 internal_error. Only the WRITE is guarded; a handler that
        # raises BrokenPipeError itself is still a 500.
        try:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            self.send_header("X-Runtime-Version", __version__)
            self.end_headers()
            if resp.body:
                self.wfile.write(resp.body)
        except (BrokenPipeError, ConnectionResetError):
            self._client_gone = True
            self.close_connection = True

    def _access_log(self, method: str, dur_ms: float, resp: Optional[Response], agent: Optional[str]) -> None:
        # Record into reservoir-sampled stats (for /v1/admin/stats). Key by
        # method + path-WITHOUT-query so /v1/aspirations/read?summary=1 and
        # /v1/aspirations/read?active=1 group as one endpoint.
        try:
            path_only = urlsplit(self.path).path
            _stats.collector().record(f"{method} {path_only}", dur_ms)
        except Exception:
            pass

        # Extract error code + detail from the JSON body for non-2xx
        # responses. Cheap (response body is already JSON-encoded), and the
        # whole point of access-log is post-hoc diagnosis — bare status code
        # is useless for distinguishing "lock timeout" from "validation
        # failed" from "internal error". Body parse failure → skip silently.
        err_code = None
        err_detail = None
        client_gone = bool(getattr(self, "_client_gone", False))
        if client_gone:
            # 499: the client closed the connection before the reply was written. Still a visible non-2xx failure
            # (the caller saw none of it), but not a server fault. Duration is kept.
            err_code = "client_gone"
            err_detail = f"client closed the connection before the {resp.status if resp else 0} reply was written"
        elif resp is not None and resp.status >= 400 and resp.body:
            try:
                err = json.loads(resp.body.decode("utf-8"))
                if isinstance(err, dict):
                    err_code = err.get("error")
                    err_detail = err.get("detail")
                    if isinstance(err_detail, str) and len(err_detail) > 200:
                        err_detail = err_detail[:200]
            except Exception:
                pass

        try:
            record = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
                "method": method,
                "path": self.path,
                "agent": agent or "",
                "status": 499 if client_gone else (resp.status if resp else 0),
                "duration_ms": round(dur_ms, 3),
            }
            if client_gone:
                record["client_gone"] = True
            if err_code is not None:
                record["error"] = err_code
            if err_detail is not None:
                record["detail"] = err_detail
            line = json.dumps(record, ensure_ascii=False)
            # Lock serializes the rotate-check with concurrent appends (the
            # threaded server runs one handler per request); a per-request
            # stat is microseconds against a multi-ms request.
            with _ACCESS_LOG_LOCK:
                # Module global read at CALL time (not the def-time default) so
                # tests can monkeypatch the cap through the writer path.
                _rotate_access_log_if_oversize(
                    self.access_log_path, ACCESS_LOG_MAX_BYTES)
                with self.access_log_path.open("a", encoding="utf-8") as f:  # raw-append-guard-exempt: the daemon's runtime dir
                    f.write(line + "\n")
        except Exception:
            pass


# --- Server -----------------------------------------------------------------

# : a stopping daemon lets the requests it is already serving finish
# before the process exits. Until this, SIGTERM stopped the accept loop and the
# interpreter exit killed every handler thread (daemon threads) mid-call, so any
# write in flight at a recycle came back to its caller as a connection reset
# (curl 56, WRITE OUTCOME UNKNOWN; rb-12219). Writes here take SECONDS, not
# milliseconds: on one worker box (access.log, 91,230 requests, 2026-10-09 to
# 2026-10-31) the median was 7.7 s for wm/append, 4.0 s for update-goal, 5.1 s for
# claim and 9.1 s for add-goal; a 10 s bound covers about 92% of the in-flight
# write time there and a 3 s bound about 45%.
DEFAULT_DRAIN_SECONDS = 10
# The restart holds the wrapper-side spawn lock (45 s stale TTL) through the drain,
# and the callers waiting on that lock give up well before then.
MAX_DRAIN_SECONDS = 30


def drain_seconds() -> int:
    """Seconds a stopping daemon waits for requests it is already serving.

    MIND_API_DRAIN_SECONDS in whole ASCII digits; 0 turns the drain off. Unset,
    empty, signed, fractional or any other text reads as DEFAULT_DRAIN_SECONDS, and
    a larger value is capped at MAX_DRAIN_SECONDS. The shell restarters read the
    SAME variable the SAME way (core/scripts/_daemon_drain_wait.sh) and a test pins
    the pair: they wait for this process to exit, so a bound that differed would
    force-kill a drain still in progress.
    """
    raw = "".join(os.environ.get("MIND_API_DRAIN_SECONDS", "").split())
    if not (raw.isascii() and raw.isdigit()):
        return DEFAULT_DRAIN_SECONDS
    return min(int(raw), MAX_DRAIN_SECONDS)


# : the longest a stop waits for the accept loop to leave serve_forever().
SHUTDOWN_LIMIT_SECONDS = 10.0


def shutdown_bounded(httpd: Any, limit: Optional[float] = None) -> bool:
    """Call httpd.shutdown() for at most `limit` seconds.

    BaseServer.shutdown() waits for serve_forever() to return and takes no limit, so a
    loop that never returns stops the caller for good (a full-suite run stood 15 minutes
    in it, g-378-19904). Returns True when the loop stopped inside the limit. On False the
    caller goes on to server_close(), which frees the socket; the loop thread is a daemon.
    """
    if limit is None:
        limit = SHUTDOWN_LIMIT_SECONDS
    stopper = threading.Thread(target=httpd.shutdown, daemon=True)
    stopper.start()
    stopper.join(max(0.0, limit))
    return not stopper.is_alive()


class _BackloggedHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with a listen backlog sized for a shared daemon.

    request_queue_size (the socket listen backlog passed to socket.listen())
    defaults to 5 in the stdlib. When many agents share one daemon, a burst
    of >5 simultaneous wrapper connects overflows the backlog and the kernel
    refuses the excess connects. A refused connect surfaces to the wrapper as
    connection-refused (rc=3), which spuriously respawns a busy-but-alive
    daemon and orphans it — the orphan-accumulation source observed under a
    multi-agent fleet (~1 orphan every ~90s under a 6-agent fleet). 128 covers
    the fleet's burst with wide margin; the OS clamps the value to the
    platform backlog ceiling, so a too-large value is harmless.

    It also counts the connections being served (g-115-11246) so a stopping
    daemon can wait for them: see drain_seconds().
    """

    request_queue_size = 128

    def get_request(self) -> Any:
        # : a listening socket is blocking, so when the connection that made it
        # readable is reset before accept() runs, accept() waits for the next one, and the
        # loop never reaches its stop check again. A non-blocking accept raises
        # BlockingIOError (an OSError), which _handle_request_noblock drops, and the loop
        # polls again.
        self.socket.setblocking(False)
        conn, addr = self.socket.accept()
        conn.setblocking(True)
        return conn, addr

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Before super().__init__: the constructor binds and listens, and the
        # counter must exist for the first connection it accepts.
        self._in_flight = 0
        self._in_flight_cv = threading.Condition()
        super().__init__(*args, **kwargs)

    def process_request(self, request: Any, client_address: Any) -> None:
        # Count the connection HERE, on the accept loop's own thread, before its
        # handler thread exists. Counting inside the handler thread leaves a window
        # where an accepted connection is invisible to drain(): the loop exits, the
        # socket closes and drain() reads zero while that thread is still starting,
        # and that is exactly the request the drain exists to save.
        with self._in_flight_cv:
            self._in_flight += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_done()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_done()

    def _request_done(self) -> None:
        with self._in_flight_cv:
            self._in_flight -= 1
            if self._in_flight <= 0:
                self._in_flight_cv.notify_all()

    def in_flight(self) -> int:
        with self._in_flight_cv:
            return self._in_flight

    def drain(self, timeout: float) -> int:
        """Wait up to `timeout` seconds for the connections being served to finish.

        Returns how many are STILL running (0 = drained). Call it after the accept
        loop has stopped and the listening socket is closed: from then on the count
        only falls.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        with self._in_flight_cv:
            while self._in_flight > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._in_flight_cv.wait(left)
            return self._in_flight


class Server:
    """The daemon. Holds state, starts the HTTP listener, manages PID/port files."""

    def __init__(self, project_root: Path, port: int = 0):
        self.project_root = project_root
        self.requested_port = port
        self.actual_port: Optional[int] = None
        self.resolver = AgentPathResolver(project_root)
        self.routes = load_all()
        self._http: Optional[ThreadingHTTPServer] = None

    # --- lifecycle ---

    def start(self) -> int:
        """Bind to 127.0.0.1:<port>, write PID/port files, start serving.

        Returns the bound port. Blocks the caller — Server.serve_forever()
        runs until SIGTERM or Server.stop().
        """
        access_log_path = lifecycle.access_log(self.project_root)

        # Capture closure state for the handler subclass.
        handler_cls = type(
            "_BoundHandler", (_Handler,), {
                "routes": self.routes,
                "resolver": self.resolver,
                "access_log_path": access_log_path,
            },
        )

        port = self.requested_port if self.requested_port > 0 else 0

        # AF_INET ipv4 only. FR-5 (guarded remote bind, BRD
        # Shared-State-API): the daemon binds 127.0.0.1 by DEFAULT
        # (Decision 6 — unchanged, back-compat). A non-loopback bind (e.g. a
        # Tailscale IP so remote fleet clients can reach ONE canonical daemon,
        # fleet-BRD §10a / Option B) is opt-in via MIND_API_BIND and is
        # FAIL-CLOSED: refused unless FR-4 auth (MIND_API_TOKEN) is enabled, so
        # the daemon can never expose a routable interface without authentication.
        bind_addr = os.environ.get("MIND_API_BIND", "").strip() or "127.0.0.1"
        if bind_addr not in {"127.0.0.1", "::1", "localhost"} and not \
                os.environ.get("MIND_API_TOKEN", "").strip():
            raise RuntimeError(
                f"FATAL: MIND_API_BIND={bind_addr!r} is a non-loopback interface "
                "but MIND_API_TOKEN is not set — refusing to bind a routable "
                "interface without authentication (FR-5 fail-closed).")
        try:
            self._http = _BackloggedHTTPServer((bind_addr, port), handler_cls)
        except OSError as e:
            self._log_lifecycle("bind_failed", port=port, error=repr(e))
            raise

        self.actual_port = self._http.server_address[1]
        # Finalise handler globals once we know our own port/pid.
        handler_cls.pid = os.getpid()
        handler_cls.port = self.actual_port

        #  v3 fix: capture the launcher (py.exe on Windows, shell on
        # POSIX) parent PID at spawn time. The kill path reads this file so
        # it can force-kill the parent WITHOUT a Win32 .ParentProcessId
        # lookup that silently no-ops once the child has gracefully exited
        # from SIGTERM. Behavior when getppid() returns the test harness or
        # debugger PID (not a launcher) is safe: the kill path does a
        # CommandLine sanity check before Stop-Process, so a non-py.exe parent
        # never gets killed by accident.
        parent_pid = os.getppid()
        try:
            lifecycle.write_pid_and_port_atomic(
                self.project_root, os.getpid(), self.actual_port,
                parent_pid=parent_pid,
            )
            self._log_lifecycle("started", port=self.actual_port, pid=os.getpid(),
                                parent_pid=parent_pid)
        except BaseException:
            # : the publish or the started log raised, so serve_forever()
            # never runs on this path: the finally below never closes the socket
            # bound above, and stop() would wait for ever on the event only
            # serve_forever() sets (BaseServer.shutdown()). Release the socket and
            # drop the server, so stop() has nothing to wait for. The runtime files
            # are left alone: the next start clears them before it builds its
            # server (main(), under the spawn lock).
            try:
                self._http.server_close()
            except Exception as e:  # noqa: BLE001 — must never mask the original error
                self._log_lifecycle("socket_close_failed", error=repr(e))
            self._http = None
            raise

        # A local, not self._http: stop() nulls the attribute while this thread's
        # finally is still running, and the drain below needs the server object.
        httpd = self._http
        try:
            self._http.serve_forever()
        finally:
            # : release the LISTENING SOCKET before the discovery
            # files, never after. serve_forever() returning does NOT mean this
            # process is dying — it runs in a background thread (__main__.py
            # "CRITICAL: serve_forever runs in a background thread"), and on
            # the catastrophic-exit path this finally is reached while the main
            # thread is still alive and server.stop() has NOT run yet — the
            # supervisor loop's own comment says so ("serve_forever() died ...
            # its finally already cleared our files"). Clearing pid/port first
            # therefore produced exactly the guard-5681 shape: a live process
            # still holding its port with every file that made it findable
            # deleted. Measured guard-6154 (echo, 2026-09-06): five
            # alive listeners, daemon.pid/parent.pid/port all missing, then
            # seven consecutive bind_failed on the pinned port.
            #
            # The socket release is the ARBITER, not an exit code (guard-5681
            # template). If it cannot be confirmed, KEEP the files: an
            # unreachable-but-FINDABLE daemon is recoverable — daemon-orphan-
            # sweep.sh builds its keep-set from exactly these files — whereas
            # an unfindable one can only be resolved by hand.
            released = True
            try:
                self._http.server_close()
            except Exception as e:  # noqa: BLE001 — must never mask the exit
                released = False
                self._log_lifecycle("socket_close_failed", error=repr(e))
            # : after the socket (a new caller is refused outright, a
            # definite answer) and before the files (a draining daemon stays
            # findable to daemon-orphan-sweep.sh, which keeps what they name).
            self._drain_in_flight(httpd)
            if released:
                lifecycle.clear_runtime_files(self.project_root)
            else:
                self._log_lifecycle(
                    "runtime_files_retained",
                    reason="listening socket not confirmed released; files kept "
                           "so the process stays findable (guard-5681)")
            self._log_lifecycle("stopped")
        return self.actual_port

    def stop(self) -> None:
        if self._http is not None:
            if not shutdown_bounded(self._http):
                self._log_lifecycle("shutdown_timeout", bound_s=SHUTDOWN_LIMIT_SECONDS)
            self._http.server_close()
            self._http = None

    def _drain_in_flight(self, httpd: Optional[ThreadingHTTPServer]) -> None:
        """Let the requests already being served finish before this process exits.

        Bounded by drain_seconds(); logs only when there was something to wait for.
        Never raises: the exit this runs on the way to must not be masked.
        """
        try:
            bound = drain_seconds()
            running = httpd.in_flight() if httpd is not None else 0
            if bound <= 0 or running <= 0:
                return
            started = time.monotonic()
            self._log_lifecycle("drain_started", in_flight=running, bound_s=bound)
            left = httpd.drain(bound)
            self._log_lifecycle(
                "drain_finished" if left == 0 else "drain_timeout",
                in_flight_at_start=running, still_running=left,
                waited_s=round(time.monotonic() - started, 2), bound_s=bound)
        except Exception as e:  # noqa: BLE001 — must never mask the exit
            self._log_lifecycle("drain_failed", error=repr(e))

    # --- logging ---

    def _log_lifecycle(self, event: str, **extra: Any) -> None:
        # Delegates the record SHAPE + the append to lifecycle.log_event so this
        # file and __main__.py's spawn-refusal records cannot drift apart
        # ( added the second writer; one shape, one function).
        line = lifecycle.log_event(self.project_root, event, __version__, **extra)
        # Echo to stderr so a foreground `python -m mind_api.src` shows progress.
        print(f"[runtime] {line}", file=sys.stderr)
