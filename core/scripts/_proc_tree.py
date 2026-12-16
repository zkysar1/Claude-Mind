"""subprocess.run whose timeout holds on Windows (, guard-4375, rb-101179).

On Windows, subprocess.run's timeout path kills the DIRECT child and then reads its
pipes with no limit, and a pipe reaches EOF only when every process holding its
write end has exited. A Git Bash child's descendants hold them, and they are not
linked to it by parent PID (taskkill /T misses them), so a timed-out call waited
for them instead. A Job Object holds them whatever the parent links say.

    from _proc_tree import run_with_tree_kill
    run_with_tree_kill(subprocess.run, argv, capture_output=True, timeout=30)
"""
from __future__ import annotations

import ctypes
import subprocess
import sys

_REAP_GRACE_S = 5.0


def run_with_tree_kill(run, *popenargs, **kwargs):
    """``run(*popenargs, **kwargs)``, with a Windows timeout that ends the whole tree.

    ``run`` is the ``subprocess.run`` the caller would have called. Only the stdlib
    one, on Windows, with a timeout, takes the path below: a stub a test installed
    is called as it is, and POSIX behaves exactly as before. On timeout the child
    and its descendants are killed and TimeoutExpired is raised; if a process
    outside the job still holds a pipe after _REAP_GRACE_S, that output is given
    up rather than waited for.
    """
    if (sys.platform != "win32" or kwargs.get("timeout") is None
            or not _is_stdlib(run, "run") or not _is_stdlib(subprocess.Popen, "Popen")):
        return run(*popenargs, **kwargs)
    return _run_bounded(*popenargs, **kwargs)


def _is_stdlib(obj, name: str) -> bool:
    return getattr(obj, "__module__", None) == "subprocess" and getattr(obj, "__name__", None) == name


def _run_bounded(*popenargs, input=None, capture_output=False, timeout=None, check=False, **kwargs):
    """subprocess.run, same argument rules, with a timeout path that cannot block."""
    if input is not None:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used.")
        kwargs["stdin"] = subprocess.PIPE
    if capture_output:
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE

    process = subprocess.Popen(*popenargs, **kwargs)
    job = _job_holding(process)
    try:
        try:
            stdout, stderr = process.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _end_tree(process, job)
            try:
                exc.stdout, exc.stderr = process.communicate(timeout=_REAP_GRACE_S)
            except subprocess.TimeoutExpired:
                pass  # something outside the job holds a pipe: leave it open, never wait on it
            raise
        except BaseException:
            _end_tree(process, job)
            raise
        retcode = process.poll()
        if check and retcode:
            raise subprocess.CalledProcessError(retcode, process.args, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(process.args, retcode, stdout, stderr)
    finally:
        if job:
            job[0].CloseHandle(job[1])  # no kill-on-close limit: what still runs is left running


def _job_holding(process):
    """(kernel32, handle) of a Job Object holding ``process`` and what it starts, or None.

    Assigned right after Popen, with no suspended start: a descendant started in
    that gap stays outside the job, and the bounded reap still returns.
    """
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            raise OSError("CreateJobObjectW returned no handle")
        if not k32.AssignProcessToJobObject(job, int(process._handle)):
            k32.CloseHandle(job)
            raise OSError("AssignProcessToJobObject failed (winerror %s)" % ctypes.get_last_error())
        return k32, job
    except Exception as exc:  # noqa: BLE001 - never fail the call over its safety net
        if sys.platform == "win32":
            print("run_with_tree_kill: no job object (%s); a timed-out child's descendants "
                  "will outlive it" % exc, file=sys.stderr)
        return None


def _end_tree(process, job) -> None:
    if job:
        job[0].TerminateJobObject(job[1], 1)
    process.kill()
