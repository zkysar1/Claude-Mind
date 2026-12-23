"""Contract pin: /fresh-eyes-close's delivery probe does what its text says.

g-375-107. The skill's traceability check had no delivery step, so a reviewer
that followed the skill alone approved a closure whose commit sat on a worker
ref and never reached origin/main (g-375-20 occurrence 74, measured 2026-10-01).
The step now lives in SKILL.md as a fenced bash block, and a command written in
prose is an untested claim about an interface (rb-7236).

Design notes:

* The commands are read out of the SKILL.md block itself, not from a copy in
  this file (guard-2224). Edit the block and this test runs the edited lines.
* The fixture is a real bare origin with three clones: a seed that owns main,
  a worker that pushes only to refs/workers/**, and the reviewer's clone.
  Nothing is stubbed below git, so the fetch refspecs, the goal-id grep and the
  probe's ref classification all run for real.
* Each guard in the block has a control that shows the pin can fail. A
  carried commit is still no ancestor of main, so only `cherry` shows it landed.
* The fetch, the goal-id search (its digit guard and stash exclusion) and the
  content and closer-HEAD tests now run inside close-review-inputs.py, whose
  COMMIT lines the skill reads; test_close_review_inputs.py pins those with
  the same controls. The block keeps the two lines a reviewer runs for a
  commit the closure names that the search missed.
"""
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "fresh-eyes-close" / "SKILL.md"

GOAL = "g-9-10"
SID = "9c5cc235-0000-4000-8000-000000000001"


def _probe_lines():
    """The delivery probe's commands, straight out of the SKILL.md block."""
    text = SKILL.read_text(encoding="utf-8")
    blocks = re.findall(r"```bash\n(# Delivery probe\..*?)```", text, re.S)
    assert len(blocks) == 1, (
        f"expected one '# Delivery probe.' bash block in {SKILL.name}, found "
        f"{len(blocks)}; re-point this pin at the new block rather than deleting it"
    )
    joined = blocks[0].replace("\\\n", " ")
    return [ln.strip() for ln in joined.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def _documented():
    """{reach, cherry} -> the documented command for each step."""
    lines = _probe_lines()
    heads = {"reach": "py -3 core/scripts/commit-reachability.py ",
             "cherry": "git -C <repo> cherry "}
    assert len(lines) == len(heads), lines
    found = {}
    for name, head in heads.items():
        hits = [ln for ln in lines if ln.startswith(head)]
        assert len(hits) == 1, (name, lines)
        found[name] = hits[0]
    return found


def _fetch(repo):
    """The refresh close-review-inputs.py runs before its verdicts (target + worker refs)."""
    _git(repo, "fetch", "--prune", "origin", "+refs/heads/*:refs/remotes/origin/*",
         "+refs/workers/*:refs/remotes/_reach_workers/*")


def _render(cmd, repo, sha=""):
    # POSIX paths: bash strips the backslashes of a str(WindowsPath) (guard-581).
    out = (cmd.replace("<repo>", shlex.quote(Path(repo).as_posix()))
              .replace("<goal-id>", GOAL)
              .replace("<sha>", sha))
    if out.startswith("py -3 "):
        out = shlex.quote(Path(sys.executable).as_posix()) + out[len("py -3"):]
    assert not re.search(r"<(repo|goal-id|sha)>", out), out
    return out


def _sh(cmd, check=True):
    # cwd is the framework checkout, so the probe's relative script path resolves.
    p = subprocess.run([BASH, "-c", cmd], cwd=REPO, capture_output=True,
                       text=True, timeout=120)
    if check:
        assert p.returncode == 0, (cmd, p.returncode, p.stderr)
    return p


def _git(repo, *args):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 0, (args, p.stderr)
    return p.stdout.strip()


def _clone(origin, path):
    subprocess.run(["git", "clone", "-q", str(origin), str(path)], check=True)
    _git(path, "config", "user.email", "fixture@example.invalid")
    _git(path, "config", "user.name", "fixture")
    return path


def _commit(repo, name, body, message):
    (Path(repo) / name).write_text(body)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def box(tmp_path):
    """A fresh origin per test: some tests move main, and none may see another's."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)],
                   check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    _git(seed, "config", "user.email", "fixture@example.invalid")
    _git(seed, "config", "user.name", "fixture")
    _git(seed, "remote", "add", "origin", str(origin))
    shas = {"base": _commit(seed, "app.txt", "one\n", "base")}
    _git(seed, "push", "-q", "origin", "main")

    # The worker's only push goes to its carrier ref, never to main.
    worker = _clone(origin, tmp_path / "worker")
    shas["worker"] = _commit(worker, "app.txt", "one\ntwo\n", f"fix({GOAL}): the change")
    _git(worker, "push", "-q", "origin", f"HEAD:refs/workers/alpha/{SID}")

    reviewer = _clone(origin, tmp_path / "reviewer")
    return {"seed": seed, "worker": worker, "reviewer": reviewer, "shas": shas}


def _reach(box, sha):
    return json.loads(_sh(_render(_documented()["reach"], box["reviewer"], sha)).stdout)


def test_the_block_holds_the_two_documented_steps():
    found = _documented()
    assert "--target-ref origin/main" in found["reach"]
    assert found["cherry"].endswith("<sha> <sha>^")


def test_the_skill_reads_the_search_and_its_checks_from_close_review_inputs():
    text = SKILL.read_text(encoding="utf-8")
    for needle in ("close-review-inputs.py above already probes", "FETCH line",
                   "content-on-target", "on-closer-head=yes", "patch-equivalent-on-target=yes"):
        assert needle in text, needle


def test_a_commit_only_on_a_worker_ref_is_stranded(box):
    _fetch(box["reviewer"])
    got = _reach(box, box["shas"]["worker"])
    assert got["verdict"] == "STRANDED_WORKER_REF", got
    assert any(f"alpha/{SID}" in ref for ref in got["containing_refs"]["worker"]), got
    assert _reach(box, box["shas"]["base"])["verdict"] == "LANDED"


def test_the_same_commit_on_main_is_landed(box):
    _git(box["worker"], "push", "-q", "origin", "HEAD:main")
    _fetch(box["reviewer"])
    got = _reach(box, box["shas"]["worker"])
    assert got["verdict"] == "LANDED", got


def test_cherry_shows_a_carried_commit_landed_by_content(box):
    d = _documented()
    _fetch(box["reviewer"])
    cherry = _render(d["cherry"], box["reviewer"], box["shas"]["worker"])
    # Control: before any carry, the change is on main by neither ancestry nor content.
    assert _sh(cherry).stdout.startswith("+ ")

    # A reducer-style carry: the same hunk re-applied on main under a new sha.
    (box["seed"] / "app.txt").write_text("one\ntwo\n")
    _git(box["seed"], "commit", "-q", "-am", "carry the worker hunk")
    _git(box["seed"], "push", "-q", "origin", "main")
    _fetch(box["reviewer"])
    assert _reach(box, box["shas"]["worker"])["verdict"] == "STRANDED_WORKER_REF"
    assert _sh(cherry).stdout.startswith(f"- {box['shas']['worker']}")


def test_the_head_test_parts_a_local_commit_on_head_from_one_on_a_side_branch(box):
    """The skill reads on-closer-head from close-review-inputs.py, which asks
    `git merge-base --is-ancestor <sha> HEAD` in the clone it probes."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("cri_head", REPO / "core" / "scripts" / "close-review-inputs.py")
    cri = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cri)
    reviewer = box["reviewer"]
    on_head = _commit(reviewer, "local.txt", "a\n", f"fix({GOAL}): local on HEAD")
    _git(reviewer, "checkout", "-q", "-b", "side", "HEAD~1")
    on_side = _commit(reviewer, "side.txt", "b\n", f"fix({GOAL}): local on a side branch")
    _git(reviewer, "checkout", "-q", "main")
    for sha in (on_head, on_side):
        assert _reach(box, sha)["verdict"] == "STRANDED_LOCAL_ONLY"
    assert cri.on_closer_head(str(reviewer), on_head) == "yes"
    assert cri.on_closer_head(str(reviewer), on_side) == "no"
