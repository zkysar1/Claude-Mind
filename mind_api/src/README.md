# mind_api/src: the framework daemon

A localhost HTTP daemon that imports the framework once and answers script calls over HTTP, so a
call costs one round trip instead of a Python start. One daemon per checkout serves every agent on
the box. It is domain-agnostic.

For the wrappers that use it the daemon is the only path. The direct-Python fallback was removed on
2026-05-14 (`.claude/rules/no-python-cli-fallback.md`).

## Where to look

| For | Open |
|---|---|
| Which modules serve routes | `load_all()` in `endpoints/__init__.py`: the only place routes are registered |
| An endpoint over the shared world store | `world/` |
| An endpoint over the meta store | `meta/` |
| Agent-scoped, mixed and infrastructure endpoints | `endpoints/` |
| Which layer may import which | `INTERFACE.md` |
| Request handling, `RequestContext`, `Response`, access checks | `server.py` |
| Start-up, single-owner checks, background work | `__main__.py` |
| PID and port files, orphan and stale daemons | `lifecycle.py` |
| Which folders a request's agent resolves to | `agent_paths.py` |
| Read caches | `jsonl_cache.py`, `yaml_cache.py` |
| Write path: locks, `.history/` snapshots, changelog lines | `file_locks.py`, `history.py`, `changelog.py` |
| Stores served by the generic writer (`endpoints/store.py`) | `store_registry.py` |
| The client half | `core/scripts/_runtime.sh`; launcher `core/scripts/mind-api-start.sh` |
| How it got here | `mind_api/docs/development-history/` (not shipped to downstream copies) |

Print every route with the module that serves it:

```bash
python3 -c 'from mind_api.src.endpoints import load_all
for (method, path), handler in sorted(load_all().items()): print(method, path, handler.__module__)'
```

## How a call travels

1. A wrapper in `core/scripts/` checks its flags, then runs `rt_call <METHOD> <path>` from
   `_runtime.sh`. `tree-find-node.sh` is a short example.
2. `_runtime.sh` finds the port in the runtime folder, sends the caller's agent name in the
   `X-Mind-Agent` header and the checkout's path in `X-Mind-Home`, starts a daemon when none
   answers, and restarts one whose code is older than the checkout's (`mind-api-code-changed.sh`
   decides what counts as the daemon's code).
3. The server matches the method and exact path in the route table and calls the handler with a
   `RequestContext`. `ctx.paths` resolves that agent's world, meta and agent folders per request.
   Before that it answers 421 when its checkout was renamed (`home_moved`), or when the caller runs
   in a copy that brought `daemon.port` along (`home_copied`). To the wrapper that is no reply: it
   starts a daemon in its own checkout and sends the call to that one.
4. `rt_call` returns 0 (answered), 2 (an error reply, or a write that may already have landed and so
   is not sent again) or 3 (no reply). On 3 the wrapper tries `rt_try_autospawn` once, then ends
   with `rt_no_daemon_error`: a message on stderr and exit 1.

## Add an endpoint

1. Put the module in the folder of the store it serves. `meta/` never imports `world/`
   (`core/scripts/meta-imports-world-gate.py`).
2. Define `register(routes)` with one line per route, `routes[("GET", "/v1/<name>/<verb>")] = handler`.
   A handler takes `ctx` and returns a `Response`.
3. Import and register it in `load_all()`.
4. Take every path from `ctx.paths`, never from the working directory or a module constant
   (`core/config/conventions/external-paths.md`).
5. Write its wrapper daemon-only. A GET that writes needs `rt_call ... --mutates`, or a retry may
   send it twice.
6. Add tests in `mind_api/tests/`.

## Start and test

```bash
bash core/scripts/mind-api-start.sh
```

It does nothing when a healthy daemon already answers. The port is assigned by the operating system
unless `MIND_API_PORT` names one (`--port` is a flag of `python -m mind_api.src`, not of this script).

```bash
STORAGE_BACKEND=local python3 -m pytest mind_api/tests -m "not daemon_integration"
```

A test that starts its own daemon process sets `RUNTIME_DIR` to a temporary folder, so it never
takes over the live one. The wrappers do not read it: a test that calls one also sets `RT_DIR` to
the same folder.

## Files it writes

In `mind_api/state/` (gitignored; `RUNTIME_DIR` moves it for the daemon and the launcher, `RT_DIR`
for the wrappers): `daemon.pid`, `daemon.port`,
`daemon.parent.pid`, `daemon.log` (start, stop and refusals), `access.log` (one JSON line per
request), `spawn.log` (the launcher's side).
