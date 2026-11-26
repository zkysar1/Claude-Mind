# allow-bare-bash-file: Linux/POSIX-only (skipif win32); bare bash is the real bash here, no WSL stub (guard-580)
""": pending-questions-add.sh refuses a question naming a dead link.

A local stub server answers 404, 200 and 307; the script runs hermetically from
a tmp copy with stubbed goal-store wrappers, so nothing is filed anywhere.
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash")
sys.path.insert(0, str(SCRIPTS))
import pending_question_link_probe as probe  # noqa: E402


class _H(http.server.BaseHTTPRequestHandler):
    def _go(self):
        if self.path.startswith("/dead"):
            self.send_response(404)
        elif self.path.startswith("/signin"):
            self.send_response(307)
            self.send_header("Location", "/login")
        else:
            self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET = _go

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()


@pytest.fixture
def kit(tmp_path):
    for n in ("pending-questions-add.sh", "pending_question_link_probe.py"):
        shutil.copy(SCRIPTS / n, tmp_path / n)
    cap = tmp_path / "captured.json"
    (tmp_path / "aspirations-query.sh").write_text("#!/usr/bin/env bash\necho '[]'\n")
    (tmp_path / "aspirations-add-goal.sh").write_text(
        "#!/usr/bin/env bash\ncat > '%s'\necho '{\"goal_id\":\"g-9-1\"}'\n" % cap)
    return tmp_path, cap


def _run(kit, question, *extra):
    d, _ = kit
    env = dict(os.environ, MIND_AGENT="t", PY_CMD=sys.executable)
    env.pop("PENDING_QUESTIONS_ADD_MIGRATION", None)
    return subprocess.run(
        ["bash", str(d / "pending-questions-add.sh"), "--id", "q1", "--question", question,
         "--default-action", "Leave it", "--aspiration", "asp-9", *extra],
        capture_output=True, text=True, env=env, timeout=60)


def test_404_refused_naming_link_and_status(kit, base):
    r = _run(kit, "Open %s/dead/page please" % base)
    assert r.returncode == 5, r.stderr
    assert "%s/dead/page 404" % base in r.stderr
    assert not kit[1].exists()


def test_200_and_redirect_to_signin_accepted(kit, base):
    r = _run(kit, "See %s/ok and %s/signin." % (base, base))
    assert r.returncode == 0, r.stderr
    assert json.loads(kit[1].read_text())["title"].startswith("Question: See ")


def test_no_link_unaffected(kit):
    r = _run(kit, "Which option do you prefer, a or b?")
    assert r.returncode == 0, r.stderr


def test_override_records_reason_and_link(kit, base):
    r = _run(kit, "Open %s/dead" % base, "--allow-dead-link", "page ships tomorrow")
    assert r.returncode == 0, r.stderr
    desc = json.loads(kit[1].read_text())["description"]
    assert "LINK CHECK OVERRIDE" in desc and "page ships tomorrow" in desc and "/dead 404" in desc


def test_find_links_bare_host_and_email_exclusion():
    # The address-shaped fixture is assembled from adjacent fragments: the plant's confidentiality scan
    # reads shipped text, and the joined constant is unchanged (confidentiality-scan convention, Shipped files).
    got = probe.find_links("see vinheim.com/admin/stats, mail a" "@" "b.com or https://x.io/p.")
    assert "https://vinheim.com/admin/stats" in got
    assert "https://x.io/p" in got
    assert not any("b.com" in g for g in got)
