""": the session-end hook's experience record must carry the add-path
required fields (category, content_path to an existing file) and `created`."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import experience  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

STORE = "experience" + ".jsonl"


def _run_hook(tmp_path):
    root = tmp_path / "proj"
    (root / "core" / "scripts").mkdir(parents=True)
    for name in ("zakcode-session-end-hook.sh", "_python_launcher.sh", "_hook_stdin.sh"):
        shutil.copy(SCRIPTS / name, root / "core" / "scripts" / name)
    (root / "agents" / "tagent").mkdir(parents=True)
    payload = {"event": "SessionEnd", "session_id": "abcdef1234567890", "cwd": "/w",
               "data": {"session_summary": {"message_count": 3,
                        "total_usage": {"input_tokens": 5, "output_tokens": 7},
                        "created_at": "2026-11-20T10:00:00"}}}
    env = dict(os.environ, MIND_AGENT="tagent")
    r = subprocess.run([BASH, (root / "core/scripts/zakcode-session-end-hook.sh").as_posix()],
                       input=json.dumps(payload), text=True, env=env,
                       capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr
    lines = (root / "agents/tagent" / STORE).read_text().splitlines()
    return root, json.loads(lines[-1])


def test_hook_record_has_add_path_required_fields(tmp_path):
    root, rec = _run_hook(tmp_path)
    assert experience.REQUIRED_FIELDS <= set(rec)
    assert rec["category"] and rec["content_path"] and rec["created"]
    assert (root / rec["content_path"]).is_file()
    assert rec["type"] in experience.VALID_TYPES
    assert experience.ID_RE.match(rec["id"])
