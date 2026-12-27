"""/review-hypotheses --learn micro-direct: one flag write, no reflected_by write (item 540).

The micro-direct path used to run `pipeline-update-field.sh <id> reflected true`
and then `pipeline-update-field.sh <id> reflected_by <agent>`. The writer
(`mind_api/src/world/pipeline_write.py` update_field) already stamps
`reflected_by` from the request's X-Mind-Agent header when `reflected` becomes
true, and `rt_call` sends that header whenever MIND_AGENT is set (the
bash-agent-inject hook sets it for every bound session). The stub call below
runs the real `_rt_curl_capture` with curl replaced by a recorder, so it shows
the header on the exact request the wrapper makes; no daemon is involved.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
LEARN_MD = REPO / "core" / "config" / "review-hypotheses-modes" / "learn.md"
WRAPPER = SCRIPTS / "pipeline-update-field.sh"
WRITER = REPO / "mind_api" / "src" / "world" / "pipeline_write.py"
BASH = shutil.which("bash") or "bash"


def _micro_direct_block():
    text = LEARN_MD.read_text(encoding="utf-8")
    start = text.index('FOR EACH entry WHERE path == "micro-direct"')
    return text[start:text.index('Entries with path == "reflect" go to Step 2.', start)]


def test_micro_direct_writes_only_the_flag():
    block = _micro_direct_block()
    assert "pipeline-update-field.sh <id> reflected true" in block
    assert "reflected_by <agent>" not in block
    assert "NOT via /reflect --on-hypothesis" in block


def test_writer_stamps_reflected_by_from_the_agent_header():
    src = WRITER.read_text(encoding="utf-8")
    assert 'return (ctx.headers.get("x-mind-agent") or "").strip() or "system"' in src
    assert 'if field == "reflected" and value is True:' in src
    assert 'rec["reflected_by"] = agent' in src


def test_wrapper_relies_on_the_ambient_agent():
    # No --agent override: the header comes from MIND_AGENT through rt_call.
    src = WRAPPER.read_text(encoding="utf-8")
    assert "rt_call POST /v1/pipeline/update-field" in src
    assert "--agent" not in src


def _stub_call(tmp_path, agent):
    out = tmp_path / "curl-args.txt"
    script = f"""
set -euo pipefail
agent_dir() {{ printf '%s\\n' "$PROJECT_ROOT/agents/$1"; }}
export PROJECT_ROOT='{tmp_path}' RT_DIR='{tmp_path}/state'
source '{(SCRIPTS / "_runtime.sh").as_posix()}'
rt_base_url() {{ echo "http://127.0.0.1:9"; }}
_rt_token_into() {{ printf -v "$1" '%s' ""; }}
curl() {{ printf '%s\\n' "$@" > '{out}'; cat >/dev/null; printf '{{"ok":true}}\\n\\x1f__RT_STATUS__:200'; }}
_rt_curl_capture POST /v1/pipeline/update-field --query "id=h-1&field=reflected" --body-string true
echo "status=$_RT_STATUS"
"""
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path)}
    if agent:
        env["MIND_AGENT"] = agent
    r = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60,
                       env=env, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert "status=200" in r.stdout
    return out.read_text(encoding="utf-8").splitlines()


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_rt_call_sends_the_agent_header_on_the_flag_write(tmp_path):
    args = _stub_call(tmp_path, "alpha")
    assert "X-Mind-Agent: alpha" in args
    assert any(a.endswith("/v1/pipeline/update-field?id=h-1&field=reflected") for a in args)


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_without_an_agent_no_header_is_sent(tmp_path):
    # The case the hand write covered: the writer would stamp "system". The
    # --learn loop runs bound, so MIND_AGENT is set there.
    args = _stub_call(tmp_path, None)
    assert not any(a.startswith("X-Mind-Agent") for a in args)
