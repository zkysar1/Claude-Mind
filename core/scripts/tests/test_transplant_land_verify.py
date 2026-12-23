"""/transplant land (own-cloud) and verify: the checks the skill names are the ones the engine runs."""
import os
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent / "_transplant_pack.py"
SKILL = (HERE.parents[2] / ".claude" / "skills" / "transplant" / "SKILL.md").read_text(encoding="utf-8")


def _run(*args, dest):
    env = {k: v for k, v in os.environ.items() if k != "STORAGE_BACKEND"}
    p = subprocess.run([sys.executable, str(ENGINE), *args, "--project-root", str(dest),
                        "--dest", str(dest)], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def _dest(tmp_path, prereq_rc=0, agents=("a",)):
    for a in agents:
        d = tmp_path / "agents" / a
        d.mkdir(parents=True)
        (d / ".initialized").write_text("")
        for f in ("self.md", "aspirations.jsonl", "curriculum.yaml"):
            (d / f).write_text("x")
    if prereq_rc is not None:
        s = tmp_path / "core" / "scripts"
        s.mkdir(parents=True)
        (s / "check-prerequisites.sh").write_text("echo prereq-line\nexit %d\n" % prereq_rc)
    return tmp_path


def test_land_own_cloud_refuses_without_env_local(tmp_path):
    rc, out = _run("land", dest=tmp_path)
    assert rc != 0 and ".env.local missing" in out


def test_land_own_cloud_refuses_a_cloned_machine_id(tmp_path):
    (tmp_path / ".env.local").write_text("MACHINE_ID=some-other-box\n")
    rc, out = _run("land", dest=tmp_path)
    if socket.gethostname().strip():
        assert rc != 0 and "clone signature" in out
        rc, out = _run("land", "--allow-machine-id-mismatch", dest=tmp_path)
    assert rc == 0 and "/start <agent>" in out


def test_land_own_cloud_accepts_this_hostname(tmp_path):
    (tmp_path / ".env.local").write_text("MACHINE_ID=%s\n" % socket.gethostname().strip())
    rc, out = _run("land", dest=tmp_path)
    assert rc == 0 and "matches this box's hostname" in out


def test_verify_runs_the_destination_prereq_check(tmp_path):
    rc, out = _run("verify", dest=_dest(tmp_path))
    assert rc == 0 and "PASS  prereqs: check-prerequisites.sh passed" in out


def test_verify_fails_when_prereqs_fail_or_are_missing(tmp_path):
    rc, out = _run("verify", dest=_dest(tmp_path / "x", prereq_rc=2))
    assert rc == 1 and "FAIL  prereqs: check-prerequisites.sh rc=2" in out and "prereq-line" in out
    rc, out = _run("verify", dest=_dest(tmp_path / "y", prereq_rc=None))
    assert rc == 1 and "check-prerequisites.sh missing" in out


def test_verify_checks_every_agents_world_path(tmp_path):
    dest = _dest(tmp_path, agents=("a", "b"))
    full = tmp_path / "wa"
    full.mkdir()
    (full / "f").write_text("x")
    (dest / "agents" / "a" / "local-paths.conf").write_text("WORLD_PATH=%s\n" % full)
    (dest / "agents" / "b" / "local-paths.conf").write_text("WORLD_PATH=%s\n" % (tmp_path / "gone"))
    rc, out = _run("verify", dest=dest)
    assert "a: world path reachable" in out and "b: WORLD_PATH" in out


def test_skill_names_the_land_call_and_the_engine_checks():
    land = SKILL[SKILL.index("### `/transplant land"):SKILL.index("### `/transplant verify")]
    assert "transplant-pack.sh land --dest <repo>" in land
    assert "--allow-machine-id-mismatch" in land and "matches the source" not in land
    verify = SKILL[SKILL.index("### `/transplant verify"):SKILL.index("## Constraints")]
    assert "check-prerequisites.sh" in verify
    # The engine does not read local-paths.conf as leakage (land writes it) or probe S3.
    assert "self-corrects from" not in verify and "local-paths.conf` was carried" not in verify
