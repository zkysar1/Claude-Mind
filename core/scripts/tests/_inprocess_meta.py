"""In-process stand-in for the meta daemon plus the wrapper scripts the
backpressure applier shells out to (g-115-11564).

WHY IT EXISTS. The defects this goal pins live at the SEAMS between four pieces:
the registrar (meta_yaml.set_field), the sweep (meta_backpressure.check), the
applier (state-update-audit.cmd_backpressure) and the strategy files they write.
A test that drives one piece with a hand-built payload for the next agrees with
itself by construction (guard-4323: validate through the production function).
This harness runs the REAL handlers and the REAL applier against a temp meta dir:
`InProcessMeta.run` is a drop-in for state-update-audit._run, and answers
`meta-backpressure.sh check`, `meta-set.sh` and `meta-read.sh` from the daemon
handlers in this process. Every other wrapper the applier calls is recorded in
`calls` and answered with an empty success.

`_set_body` mirrors the argument parsing of core/scripts/meta-set.sh. If that
wrapper gains a flag, add it here and in the wrapper-drift test that pins the pair
(test_meta_set_flag_parity.py), so the two cannot part silently.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "core" / "scripts"


class _Paths:
    def __init__(self, meta, world, agent):
        self.meta = meta
        self.world = world
        self.agent = agent
        self.project_root = REPO_ROOT


class _Ctx:
    def __init__(self, paths, query=None, body=None):
        self.paths = paths
        self.query = query or {}
        self.body = body
        self.headers = {"x-mind-agent": "alpha"}


def _daemon_modules():
    """The three daemon modules of THIS checkout, or a skip when the package cannot load here."""
    root = str(REPO_ROOT)
    if sys.path[:1] != [root]:
        # Front of the path even when a parent conftest already added it further back: an export
        # nested under another checkout would otherwise import THAT checkout's daemon, and every
        # red/green comparison against HEAD would be measured on the wrong code ().
        sys.path.insert(0, root)
    try:
        from mind_api.src.meta import meta_backpressure, meta_yaml, strategy_apply
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"daemon modules not importable here: {type(exc).__name__}: {exc}")
    return meta_backpressure, meta_yaml, strategy_apply


def load_applier():
    """core/scripts/state-update-audit.py, loaded the way the sibling tests load it."""
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    name = "state_update_audit_inprocess_meta"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / "state-update-audit.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class InProcessMeta:
    def __init__(self, tmp_path):
        base = Path(tmp_path) / "inproc"
        self.meta = base / "meta"
        self.world = base / "world"
        self.agent = base / "agents" / "alpha"
        for d in (self.meta, self.world, self.agent):
            d.mkdir(parents=True, exist_ok=True)
        self.paths = _Paths(self.meta, self.world, self.agent)
        self.bp, self.my, self.sa = _daemon_modules()
        self.applier = load_applier()
        self.calls = []

    # -- state ---------------------------------------------------------------
    def seed(self, name, data):
        (self.meta / name).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    def seed_velocity(self, learning_value=0.5, n=10):
        """Baseline for every monitor registered afterwards (mean of the last 10)."""
        self.seed("improvement-velocity.yaml",
                  {"entries": [{"learning_value": learning_value} for _ in range(n)]})

    def load(self, name):
        return yaml.safe_load((self.meta / name).read_text(encoding="utf-8"))

    def backpressure(self):
        return self.load("backpressure.yaml")

    # -- the daemon, in process ---------------------------------------------
    def _call(self, handler, body=None, query=None):
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        resp = handler(_Ctx(self.paths, query=query, body=raw))
        text = resp.body.decode("utf-8") if resp.body else ""
        return resp.status, text

    def set_field(self, file, dotpath, value, reason="", **extra):
        body = {"file": file, "dotpath": dotpath, "value": value, "reason": reason}
        body.update(extra)
        return self._call(self.my.set_field, body=body)

    def remove(self, file, dotpath, expect, reason=""):
        """meta-set --remove --expect: take the tail element out of a list ()."""
        return self._call(self.my.set_field, body={
            "file": file, "dotpath": dotpath, "remove": True, "expect": expect,
            "reason": reason})

    def strategy_match(self, **body):
        return self._call(self.sa.match, body=body)

    def strategy_migrate(self):
        return self._call(self.sa.migrate, body={})

    def meta_log(self):
        path = self.meta / "meta-log.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def check(self, learning_value):
        return self._call(self.bp.check, body={"learning_value": learning_value})

    def monitor(self, change_id, file, field, old, new, baseline):
        return self._call(self.bp.monitor, body={
            "change_id": change_id, "file": file, "field": field,
            "old": old, "new": new, "baseline": baseline})

    # -- state-update-audit._run replacement ----------------------------------
    @staticmethod
    def _set_body(rest):
        body, positional, i = {}, [], 0
        while i < len(rest):
            tok = rest[i]
            if tok == "--string":
                body["string"] = True
                i += 1
            elif tok == "--reason":
                if i + 1 < len(rest) and rest[i + 1]:  # the wrapper omits an empty reason
                    body["reason"] = rest[i + 1]
                i += 2
            elif tok == "--remove":
                body["remove"] = True
                i += 1
            elif tok == "--repair":
                body["repair"] = True
                i += 1
            elif tok == "--expect":
                body["expect"] = json.loads(rest[i + 1])  # typed JSON, as the wrapper sends it
                i += 2
            else:
                positional.append(tok)
                i += 1
        body["file"], body["dotpath"] = positional[0], positional[1]
        if not body.get("remove"):
            body["value"] = positional[2]
        return body

    def run(self, argv, input_text=None, timeout=None):
        self.calls.append(list(argv))
        name, rest = argv[0], list(argv[1:])
        if name == "meta-backpressure.sh" and rest[:1] == ["check"]:
            status, text = self.check(rest[rest.index("--learning-value") + 1])
        elif name == "meta-set.sh":
            status, text = self._call(self.my.set_field, body=self._set_body(rest))
        elif name == "meta-read.sh":
            query = {"file": rest[0]}
            if "--field" in rest:
                query["field"] = rest[rest.index("--field") + 1]
            if "--json" in rest:
                query["json"] = "1"
            status, text = self._call(self.my.read, query=query)
        else:
            return "", "", 0
        return (text, "", 0) if status == 200 else ("", text, 1)

    def sweep(self, monkeypatch, n=1, learning_value=0.0):
        """Run the REAL applier n times against this daemon-in-process.

        Returns the applier result of the LAST sweep and the list of all of them.
        """
        monkeypatch.setattr(self.applier, "_run", self.run)
        results = [self.applier.cmd_backpressure(argparse.Namespace(learning_value=learning_value))
                   for _ in range(n)]
        return results[-1], results

    def meta_set_calls(self):
        return [c for c in self.calls if c[0] == "meta-set.sh"]
