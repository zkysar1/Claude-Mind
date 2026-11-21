""": a meta-yaml dotpath holding a bracket the digit rewrite cannot consume is refused.

`[N]` is rewritten to `.N` and a list is indexed. Anything else in brackets (an empty `gaps[]` from a
shell variable that expanded to nothing, an unsubstituted `gaps[<len>]` written verbatim in skill pseudocode,
a negative `roi_history[-1]`) survived into the split as an ordinary segment, and the setter minted a
LITERAL key on the root dict beside the real list: silently, rc 0. Three governed stores carried such an
orphan, one for six days.

The tests drive the refusal through the endpoint handlers (set and append) and the CLI twin, not through
`_navigate` directly, and assert the target file is byte-identical and nothing was logged.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
MY_PY = REPO_ROOT / "core" / "scripts" / "meta-yaml.py"

_SEED = "name: test\ngaps:\n- id: gap-001\n- id: gap-002\nroi_history:\n- 1\n- 2\n"
BAD = ["gaps[]", "gaps[<len>]", "roi_history[-1]", "gaps[0].encounter_log[]", "gaps[x]", "gaps]"]


class _FakePaths:
    def __init__(self, meta):
        self.meta = meta
        self.world = meta.parent / "world"
        self.agent = meta.parent / "agents" / "alpha"
        self.project_root = REPO_ROOT


class _FakeCtx:
    def __init__(self, meta, body=None):
        self.paths = _FakePaths(meta)
        self.query = {}
        self.body = body
        self.headers = {"x-mind-agent": "alpha"}


@pytest.fixture()
def meta(tmp_path):
    m = tmp_path / "meta"
    m.mkdir(parents=True)
    (m.parent / "agents" / "alpha").mkdir(parents=True)
    (m / "skill-gaps.yaml").write_text(_SEED, encoding="utf-8")
    return m


def _body(**kw):
    return json.dumps(kw).encode("utf-8")


@pytest.mark.parametrize("dotpath", BAD)
def test_set_refuses_an_unconsumed_bracket_and_writes_nothing(meta, dotpath):
    from mind_api.src.meta import meta_yaml
    before = (meta / "skill-gaps.yaml").read_bytes()
    resp = meta_yaml.set_field(_FakeCtx(meta, _body(file="skill-gaps.yaml", dotpath=dotpath, value="x")))
    assert resp.status == 400, resp.body
    assert json.loads(resp.body.decode("utf-8"))["error"] == "bad_dotpath_bracket"
    assert (meta / "skill-gaps.yaml").read_bytes() == before, "the target file must be byte-identical"
    assert not (meta / "meta-log.jsonl").exists(), "a refused write must not be logged as a change"


@pytest.mark.parametrize("dotpath", BAD)
def test_append_refuses_the_same_dotpaths(meta, dotpath):
    from mind_api.src.meta import meta_yaml
    before = (meta / "skill-gaps.yaml").read_bytes()
    resp = meta_yaml.append_item(_FakeCtx(meta, _body(file="skill-gaps.yaml", dotpath=dotpath, item={"k": 1})))
    assert resp.status == 400, resp.body
    assert json.loads(resp.body.decode("utf-8"))["error"] == "bad_dotpath_bracket"
    assert (meta / "skill-gaps.yaml").read_bytes() == before


def test_a_digit_indexed_dotpath_still_resolves_to_the_list_element(meta):
    """Regression control: the refusal must not catch the form it exists to protect."""
    from mind_api.src.meta import meta_yaml
    resp = meta_yaml.set_field(_FakeCtx(meta, _body(file="skill-gaps.yaml", dotpath="gaps[1].id", value="gap-9")))
    assert resp.status == 200, resp.body
    data = yaml.safe_load((meta / "skill-gaps.yaml").read_text("utf-8"))
    assert data["gaps"][1]["id"] == "gap-9" and set(data) == {"name", "gaps", "roi_history"}


def test_the_cli_twin_refuses_the_same_dotpaths(meta):
    env = dict(os.environ, MIND_META=str(meta), MIND_AGENT="alpha",
               MIND_AGENT_DIR=str(meta.parent / "agents" / "alpha"))
    before = (meta / "skill-gaps.yaml").read_bytes()
    for dotpath in ("gaps[]", "roi_history[-1]"):
        p = subprocess.run([sys.executable, str(MY_PY), "set", "skill-gaps.yaml", dotpath, "x"],
                           capture_output=True, text=True, env=env, cwd=str(REPO_ROOT), timeout=60)
        assert p.returncode != 0 and "bad_dotpath_bracket" in p.stderr, (dotpath, p.returncode, p.stderr[-300:])
        assert (meta / "skill-gaps.yaml").read_bytes() == before
