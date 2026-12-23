"""strategy-apply tokenizes the goal record itself (LLM-reduction item 361).

Before: execute-protocol-digest Step 4b had the model pick "significant tokens"
from the goal's title and description by eye and paste them as --goal-keywords,
and aspirations-select Phase 2.05 read the whole goal-selection-strategy.yaml.
Now `--goal <id> --source <world|agent>` reads the record and tokenizes it with
core/scripts/_strategy_tokens.py, the ONE tokenizer and stopword list that both
matchers import: the CLI twin core/scripts/strategy-apply.py and the daemon's
mind_api/src/meta/strategy_apply.py. `--phase selection` also returns the
selection strategy's custom_criteria, so Phase 2.05 is one call.

The parity tests run the real CLI (subprocess) and the real daemon handler
(in process) on the same fixture and compare bytes. No daemon is started.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
CLI = SCRIPTS / "strategy-apply.py"
WRAPPER = SCRIPTS / "strategy-apply.sh"
DAEMON_SRC = REPO_ROOT / "mind_api" / "src" / "meta" / "strategy_apply.py"
DIGEST = REPO_ROOT / "core" / "config" / "execute-protocol-digest.md"
SELECT = REPO_ROOT / ".claude" / "skills" / "aspirations-select" / "SKILL.md"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import _strategy_tokens as st  # noqa: E402

_GOAL_SEL = {
    "custom_criteria": [{"name": "prefer-short", "weight": 0.5}],
    "selection_heuristics": [
        {"id": "sh-1", "description": "prefer goals about caching and retrieval performance",
         "times_applied": 4},
        {"id": "sh-2", "description": "deprioritize the speculative exploration paths"},
    ],
}
_ASP_GEN = {
    "generation_heuristics": [
        {"id": "gh-1", "description": "generate aspirations around observability and metrics"},
    ],
}
# Same id in both queues, as on a real box (agent and world numbering collide).
_WORLD_GOAL = {"id": "g-001-01", "title": "Speed up the retrieval cache for the tree",
               "description": "Measure caching wins. " + "x" * 600 + " observability",
               "category": "performance", "status": "pending"}
_AGENT_GOAL = {"id": "g-001-01", "title": "Add observability metrics to the board",
               "description": "Track the exploration rate.", "category": "telemetry",
               "status": "pending"}


def _seed(base: Path) -> Path:
    meta, world, agent = base / "meta", base / "world", base / "agents" / "alpha"
    for d in (meta, world, agent):
        d.mkdir(parents=True, exist_ok=True)
    (meta / "goal-selection-strategy.yaml").write_text(
        yaml.safe_dump(_GOAL_SEL, sort_keys=False), encoding="utf-8")
    (meta / "aspiration-generation-strategy.yaml").write_text(
        yaml.safe_dump(_ASP_GEN, sort_keys=False), encoding="utf-8")
    for d, goal in ((world, _WORLD_GOAL), (agent, _AGENT_GOAL)):
        other = {"id": "asp-002", "title": "other", "status": "active",
                 "goals": [{"id": "g-002-01", "title": "unrelated", "status": "pending"}]}
        asp = {"id": "asp-001", "title": "a", "status": "active", "goals": [goal]}
        (d / "aspirations.jsonl").write_text(
            json.dumps(other) + "\n" + json.dumps(asp) + "\n", encoding="utf-8")
    return base


def _cli(base: Path, *args):
    env = dict(os.environ)
    env.update({"MIND_META": str(base / "meta"), "MIND_WORLD": str(base / "world"),
                "MIND_AGENT": "alpha", "MIND_AGENT_DIR": str(base / "agents" / "alpha")})
    return subprocess.run([sys.executable, str(CLI), *args], text=True, encoding="utf-8",
                          env=env, cwd=str(REPO_ROOT), capture_output=True, timeout=60)


class _Paths:
    def __init__(self, base):
        self.meta = base / "meta"
        self.world = base / "world"
        self.agent = base / "agents" / "alpha"
        self.project_root = REPO_ROOT


class _Ctx:
    def __init__(self, base, body, headers=None):
        self.paths = _Paths(base)
        self.query = {}
        self.body = json.dumps(body).encode("utf-8")
        self.headers = {"x-mind-agent": "alpha"} if headers is None else headers


def _daemon():
    root = str(REPO_ROOT)
    if sys.path[:1] != [root]:
        sys.path.insert(0, root)
    try:
        from mind_api.src.meta import strategy_apply
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"daemon module not importable here: {type(exc).__name__}: {exc}")
    return strategy_apply


def _both(tmp_path, cli_args, body, name):
    """Run the CLI and the daemon on two identical fixtures; return (cli proc, resp, bases)."""
    cb = _seed(tmp_path / f"c-{name}")
    db = _seed(tmp_path / f"d-{name}")
    proc = _cli(cb, *cli_args)
    resp = _daemon().match(_Ctx(db, body))
    return proc, resp, cb, db


# -- one tokenizer -----------------------------------------------------------

def test_both_matchers_import_the_one_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("strategy_apply_cli", CLI)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    daemon = _daemon()
    assert cli._strategy_tokens is st
    assert daemon._strategy_tokens is st
    assert cli.tokenize is st.tokenize and cli.keyword_match is st.keyword_match
    # Neither copy carries its own token pattern or stopword list any more.
    for path in (CLI, DAEMON_SRC):
        src = path.read_text(encoding="utf-8")
        assert "[a-z][a-z0-9-]" not in src, path
        assert "STOPWORDS" not in src and "re.findall" not in src, path


def test_stopwords_dropped_from_goal_tokens_only():
    goal = {"title": "The goal is about caching for the tree", "description": "", "category": ""}
    assert st.goal_tokens(goal) == ["caching", "tree"]
    # The --goal-keywords contract is unchanged: no stopword filter there.
    assert st.keyword_tokens("the,caching", "goal") == ["the", "caching", "goal"]


def test_goal_tokens_use_title_description_head_and_category():
    tokens = st.goal_tokens(_WORLD_GOAL)
    assert tokens[:4] == ["speed", "retrieval", "cache", "tree"]
    assert "caching" in tokens and "performance" in tokens
    # "observability" sits past the 500-character description cut.
    assert "observability" not in tokens
    assert st.find_goal([{"goals": [_WORLD_GOAL]}], "g-001-01") is _WORLD_GOAL
    assert st.find_goal([{"goals": "bad"}, "junk"], "g-001-01") is None


# -- CLI and daemon agree ----------------------------------------------------

@pytest.mark.parametrize("source", ["world", "agent"])
def test_goal_mode_parity_cli_vs_daemon(tmp_path, source):
    proc, resp, cb, db = _both(
        tmp_path, ["--goal", "g-001-01", "--source", source, "--increment"],
        {"goal_id": "g-001-01", "source": source, "increment": True}, source)
    assert proc.returncode == 0, proc.stderr
    assert resp.status == 200
    assert resp.body.decode("utf-8") == proc.stdout
    out = json.loads(proc.stdout)
    expected = st.goal_tokens(_WORLD_GOAL if source == "world" else _AGENT_GOAL)
    assert out["keyword_tokens"] == expected
    ids = sorted(m["id"] for m in out["matched"])
    assert ids == (["sh-1"] if source == "world" else ["gh-1", "sh-2"])
    for name in ("goal-selection-strategy.yaml", "aspiration-generation-strategy.yaml"):
        assert (db / "meta" / name).read_text("utf-8") == (cb / "meta" / name).read_text("utf-8")


def test_keyword_mode_parity_and_unchanged(tmp_path):
    proc, resp, _cb, _db = _both(
        tmp_path, ["--goal-category", "the", "--goal-keywords", "caching, The"],
        {"goal_category": "the", "goal_keywords": "caching, The"}, "kw")
    assert proc.returncode == 0, proc.stderr
    assert resp.body.decode("utf-8") == proc.stdout
    out = json.loads(proc.stdout)
    assert out["keyword_tokens"] == ["caching", "the"]
    assert "custom_criteria" not in out
    assert sorted(m["id"] for m in out["matched"]) == ["sh-1", "sh-2"]


def test_selection_phase_returns_custom_criteria_and_does_not_bump(tmp_path):
    proc, resp, cb, db = _both(
        tmp_path, ["--phase", "selection", "--goal", "g-001-01"],
        {"phase": "selection", "goal_id": "g-001-01"}, "sel")
    assert proc.returncode == 0, proc.stderr
    assert resp.body.decode("utf-8") == proc.stdout
    out = json.loads(proc.stdout)
    assert out["custom_criteria"] == _GOAL_SEL["custom_criteria"]
    assert [m["id"] for m in out["matched"]] == ["sh-1"]
    assert out["matched"][0]["times_applied"] == 4
    for base in (cb, db):
        sel = yaml.safe_load((base / "meta" / "goal-selection-strategy.yaml").read_text("utf-8"))
        assert sel["selection_heuristics"][0]["times_applied"] == 4
        assert "times_applied" not in sel["selection_heuristics"][1]
        # The selection phase never touches the generation file.
        assert (base / "meta" / "aspiration-generation-strategy.yaml").read_text("utf-8") == \
            yaml.safe_dump(_ASP_GEN, sort_keys=False)


def test_unreadable_goal_exits_1_on_both(tmp_path, monkeypatch):
    # Opt the gate log back in so "no record on a refusal" is a real check.
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    proc, resp, cb, _db = _both(tmp_path, ["--goal", "g-999-99"], {"goal_id": "g-999-99"}, "nf")
    assert proc.returncode == 1 and proc.stdout == ""
    assert json.loads(proc.stderr.strip().splitlines()[-1])["error"] == "goal_not_found"
    assert resp.status == 404  # the wrapper maps a 4xx to exit 1
    assert json.loads(resp.body)["error"] == "goal_not_found"
    assert not (cb / "meta" / "gate-firings.jsonl").exists()
    # Positive control: a readable goal on the same fixture does log.
    assert _cli(cb, "--goal", "g-001-01").returncode == 0
    rec = json.loads((cb / "meta" / "gate-firings.jsonl").read_text("utf-8").strip())
    assert rec["gate_id"] == "strategy-apply" and rec["extra"]["category"] == "performance"


def test_daemon_refuses_bad_goal_params(tmp_path):
    sa = _daemon()
    base = _seed(tmp_path / "bad")
    assert sa.match(_Ctx(base, {"goal_id": "g-001-01", "source": "agent"}, headers={})).status == 400
    assert sa.match(_Ctx(base, {"goal_id": "g-001-01", "source": "box"})).status == 400
    assert sa.match(_Ctx(base, {"goal_id": 7})).status == 400


# -- every heuristic, whole -------------------------------------------------

def test_all_returns_every_heuristic_whole_on_both_and_only_reads(tmp_path, monkeypatch):
    """Phase 2.05 judges the selection heuristics itself. Matched to the top goal's words it saw
    only some of them, and cut at 180 characters it lost what they say to do."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    rule = "prefer " + "code-producing goals over observation-only goals " * 6 + "END"
    sel = {"custom_criteria": _GOAL_SEL["custom_criteria"],
           "selection_heuristics": [{"id": "sh-long", "description": rule}, "junk",
                                    {"id": "sh-2", "description": "short", "times_applied": 7}]}
    bases = [_seed(tmp_path / n) for n in ("cli", "daemon")]
    for b in bases:
        (b / "meta" / "goal-selection-strategy.yaml").write_text(yaml.safe_dump(sel), encoding="utf-8")
    before = [{p.name: p.read_bytes() for p in (b / "meta").iterdir()} for b in bases]
    proc = _cli(bases[0], "--phase", "selection", "--all")
    assert proc.returncode == 0, proc.stderr
    resp = _daemon().match(_Ctx(bases[1], {"phase": "selection", "all": True}))
    assert resp.status == 200 and resp.body.decode("utf-8") == proc.stdout
    out = json.loads(proc.stdout)
    assert [(m["id"], m["times_applied"]) for m in out["matched"]] == [("sh-long", 0), ("sh-2", 7)]
    assert out["matched"][0]["description"] == rule and len(rule) > 180
    assert out["count"] == 2 and out["custom_criteria"] == _GOAL_SEL["custom_criteria"]
    assert [{p.name: p.read_bytes() for p in (b / "meta").iterdir()} for b in bases] == before, \
        "no counter, no backfill, no gate record"
    both = json.loads(_cli(bases[0], "--all").stdout)
    assert [m["id"] for m in both["matched"]] == ["sh-long", "sh-2", "gh-1"]
    assert "custom_criteria" not in both


@pytest.mark.parametrize("args, body", [
    (["--goal", "g-001-01"], {"goal_id": "g-001-01"}),
    (["--goal-keywords", "caching"], {"goal_keywords": "caching"}),
    (["--goal-category", "performance"], {"goal_category": "performance"}),
    (["--increment"], {"increment": True}),
])
def test_all_refuses_a_match_or_a_count(tmp_path, args, body):
    proc, resp, _cb, _db = _both(tmp_path, ["--all", *args], {"all": True, **body}, "x")
    assert (proc.returncode, proc.stdout) == (2, "") and "--all takes only --phase" in proc.stderr
    assert resp.status == 400


# -- callers ----------------------------------------------------------------

def test_wrapper_forwards_goal_and_source():
    src = WRAPPER.read_text(encoding="utf-8")
    assert re.search(r'--goal\)\s+GOAL_ID="\$\{2-\}"', src)
    assert re.search(r'--source\)\s+SOURCE="\$\{2-\}"', src)
    assert "body['goal_id'] = gid" in src and "body['source'] = src" in src
    assert '"$GOAL_ID" "$SOURCE" "$ALL"' in src
    assert re.search(r'--all\)\s+ALL=1; shift;;', src) and "body['all'] = True" in src


def test_prose_call_sites():
    digest = DIGEST.read_text(encoding="utf-8")
    step = digest.split("# Step 4b:", 1)[1].split("# Step 5:", 1)[0]
    assert "strategy-apply.sh --goal {goal.id} --source {source} --increment" in step
    assert "significant tokens" not in step
    select = SELECT.read_text(encoding="utf-8")
    phase = select.split("### Phase 2.05:", 1)[1].split("### Phase 2.07", 1)[0]
    assert "strategy-apply.sh --phase selection --all" in phase
    assert "--increment" not in phase and "meta-read.sh" not in phase
