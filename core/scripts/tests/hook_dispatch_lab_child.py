#!/usr/bin/env python3
"""A scripted hook child for the Claude Code lab (hook_dispatch_cc_lab.py).

    hook_dispatch_lab_child.py <behavior-name> <spec-file>

Behaves exactly like hook_dispatch_child.py (same spec file, same behaviors, same calls.jsonl), and
first records, in labcalls.jsonl beside the spec file, what a hook sees under the harness that
launched it: the whole payload, the time it started, and the environment facts the dispatcher keys
on. Values are written for CLAUDECODE, CLAUDE_CODE_ENTRYPOINT and CLAUDE_PROJECT_DIR only; every
other CLAUDE*/ZAKCODE*/HOOK_DISPATCHER*/ANTHROPIC* variable is recorded by NAME alone, so no
credential reaches the log.
"""

import io
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hook_dispatch_child  # noqa: E402

VALUE_KEYS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PROJECT_DIR")
NAME_PREFIXES = ("CLAUDE", "ZAKCODE", "HOOK_DISPATCHER", "ANTHROPIC")


def main():
    name, spec_path = sys.argv[1], sys.argv[2]
    raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = None
    row = {
        "name": name,
        "t": time.time(),
        "pid": os.getpid(),
        "payload": payload,
        "payload_bytes": len(raw),
        "env_values": {key: os.environ.get(key) for key in VALUE_KEYS},
        "env_names": sorted(key for key in os.environ if key.startswith(NAME_PREFIXES)),
    }
    fd = os.open(os.path.join(os.path.dirname(spec_path), "labcalls.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, (json.dumps(row) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
    hook_dispatch_child.main()


if __name__ == "__main__":
    main()
