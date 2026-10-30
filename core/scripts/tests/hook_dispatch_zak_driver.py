#!/usr/bin/env python3
"""Run hook scenarios through the real Zak-Code HookManager. Executed by test_hook_dispatcher.py
with the Zak-Code checkout's own interpreter, never imported by the Mind's tests.

    <zakcode python> hook_dispatch_zak_driver.py <scenarios.json>

scenarios.json is a list of {workspace, event, tool, arguments, aliases, registry, semantics}. For
each one the workspace's .claude/settings.json is read by Zak-Code's own settings loader, the
HookManager it builds runs one payload, and the folded HookResult is printed as one JSON list:
[{blocked, decision, message, mutated, additional, errors}]. HOOK_DISPATCHER_REGISTRY and
HOOK_DISPATCHER_SEMANTICS are set in this process's environment per scenario because a hook
inherits it.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from zakcode.hooks import HookEvent, HookManager, HookPayload
from zakcode.hooks.settings_loader import load_settings_hooks


async def run_one(sc):
    workspace = Path(sc["workspace"])
    specs, errors = load_settings_hooks(workspace)
    manager = HookManager(shell_hooks=specs)
    payload = HookPayload(
        event=HookEvent(sc["event"]),
        tool_name=sc["tool"],
        tool_aliases=tuple(sc.get("aliases") or ()),
        arguments=sc["arguments"],
        cwd=str(workspace),
        session_id="s-differential",
        output=sc.get("output"),
        is_error=sc.get("is_error"),
    )
    result = await manager.run(payload)
    return {
        "blocked": result.blocked,
        "decision": result.decision.value,
        "message": result.message,
        "mutated": result.mutated_arguments,
        "additional": result.additional_context,
        "errors": errors,
    }


def main():
    scenarios = json.load(open(sys.argv[1], encoding="utf-8"))
    out = []
    for sc in scenarios:
        if sc.get("registry"):
            os.environ["HOOK_DISPATCHER_REGISTRY"] = sc["registry"]
        else:
            os.environ.pop("HOOK_DISPATCHER_REGISTRY", None)
        os.environ["HOOK_DISPATCHER_SEMANTICS"] = sc.get("semantics", "sequential")
        out.append(asyncio.run(run_one(sc)))
    print(json.dumps(out))


if __name__ == "__main__":
    main()
