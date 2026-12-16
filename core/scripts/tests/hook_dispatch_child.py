#!/usr/bin/env python3
"""A scripted hook child for test_hook_dispatcher.py.

    hook_dispatch_child.py <behavior-name> <spec-file>

The spec file is a JSON object {behavior-name: behavior}. A behavior may set:

    code            exit code (default 0)
    stdout          text, or an object printed as JSON
    stderr          text written to stderr
    sleep           seconds to wait before answering
    context_of_input  true: answer with additionalContext "saw:" + the tool_input it was handed,
                      so a later child can show whether a rewrite reached it
    prepend_command true/text: rewrite tool_input.command by prepending that text (an injector)
    set_input       object merged into tool_input and answered as updatedInput
    drain           false: exit without reading stdin (a hook that ignores its payload)
    grandchild      true: start a long sleep in the background and write its pid to grandchild.pid
                    beside the spec file, then keep going (a hook whose own child must die with it)
    env_of          a variable name: answer with additionalContext "env:" + its value in the child's
                    environment, so a test can read what the dispatcher handed its children

Every call appends {name, stdin_md5, tool_input} to calls.jsonl beside the spec file, so a test
can read the order the children ran in and what each was handed (append_record: each record whole,
also when the children of a parallel batch write at the same moment).
"""

import hashlib
import json
import os
import subprocess
import sys
import time


LOCK_AT = 0x7FFF0000  # Windows: the byte the writers lock. Far past any record, so the lock never stands in a reader's way.


def append_record(path, doc):
    """Append ``doc`` to ``path`` as one JSON line, whole. The children of a parallel batch write this file at the same
    moment. On POSIX one write to a file opened for appending lands whole at the end. On Windows the C runtime seeks to the
    end and then writes, so two children could land on one offset: a record lost, or cut down to a blank line. There the
    write is made under a byte-range lock, which the system drops if the child dies."""
    data = (json.dumps(doc) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        if os.name == "nt":
            import msvcrt
            give_up = time.time() + 60
            os.lseek(fd, LOCK_AT, os.SEEK_SET)
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.time() > give_up:
                        raise
                    time.sleep(0.001)
            try:
                os.write(fd, data)  # opened for appending: the runtime seeks to the end of the file first
            finally:
                os.lseek(fd, LOCK_AT, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            os.write(fd, data)
    finally:
        os.close(fd)


def main():
    name, spec_path = sys.argv[1], sys.argv[2]
    behavior = json.load(open(spec_path, encoding="utf-8")).get(name, {})
    raw = b""
    if behavior.get("drain", True):
        raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        payload = {}
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    append_record(os.path.join(os.path.dirname(spec_path), "calls.jsonl"),
                  {"name": name, "stdin_md5": hashlib.md5(raw).hexdigest(), "tool_input": tool_input})
    if behavior.get("grandchild"):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        with open(os.path.join(os.path.dirname(spec_path), "grandchild.pid"), "w", encoding="utf-8") as fh:
            fh.write(str(sleeper.pid))
    if behavior.get("sleep"):
        time.sleep(float(behavior["sleep"]))
    event = payload.get("hook_event_name", "PreToolUse") if isinstance(payload, dict) else "PreToolUse"
    out = behavior.get("stdout")
    if behavior.get("context_of_input"):
        out = {"hookSpecificOutput": {"hookEventName": event,
                                      "additionalContext": "saw:" + json.dumps(tool_input, sort_keys=True)}}
    if behavior.get("env_of"):
        out = {"hookSpecificOutput": {"hookEventName": event,
                                      "additionalContext": "env:%s" % os.environ.get(behavior["env_of"])}}
    if behavior.get("prepend_command") and isinstance(tool_input, dict):
        prefix = behavior["prepend_command"] if isinstance(behavior["prepend_command"], str) else "export INJECTED=1; "
        out = {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "allow",
                                      "updatedInput": dict(tool_input, command=prefix + str(tool_input.get("command", "")))}}
    if behavior.get("set_input") and isinstance(tool_input, dict):
        out = {"hookSpecificOutput": {"hookEventName": event, "updatedInput": dict(tool_input, **behavior["set_input"])}}
    if out is not None:
        sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
    if behavior.get("stderr"):
        sys.stderr.write(behavior["stderr"])
    sys.exit(int(behavior.get("code", 0)))


if __name__ == "__main__":
    main()
