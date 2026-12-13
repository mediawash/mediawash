"""A cage: one fresh subprocess per stage, with an empty environment, its own session and temp directory,
and hard limits on memory, CPU, time, open files, file size, processes and output bytes.

The worker container already runs under gVisor (runsc) with no network and a read-only root; this is the
per-file layer inside it. Stage exit codes: 0 = done, 20+i = rejected with jobs.REASONS[i].
"""
import os
import resource
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from . import jobs, limits

REJECT_BASE = 20


def exit_code(reason: str) -> int:
    return REJECT_BASE + jobs.REASONS.index(reason)


def _limits(mem: int, cpu: int):
    def apply():
        os.setsid()
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))      # stages never write files: output goes to stdout
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        try:
            resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))  # no fork from inside the cage
        except (ValueError, OSError):
            pass
    return apply


class StageResult:
    def __init__(self, ok: bool, out: bytes = b"", reason: str = ""):
        self.ok, self.out, self.reason = ok, out, reason


def run(stage_args, stdin_bytes: bytes, *, max_out: int, timeout: int, mem: int) -> StageResult:
    """Run `python3 -I -B -m mediawash.<stage_args...>` in a cage, feeding stdin_bytes, collecting at most max_out bytes."""
    work = tempfile.mkdtemp(prefix="cage-")    # empty working directory: stages never write files (RLIMIT_FSIZE 0)
    try:
        # 06-dec-2026: the input goes through a pipe fed by a thread, not through a file in /tmp. A raw frame of a 24 MP photo is
        # ~72 MB: on a small tmpfs (a production decoder jail we measured has 64 MB) it did not fit, and on any tmpfs it was a second copy charged
        # to the container's memory. The thread ends when everything is written or the cage is gone (EPIPE).
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-m"] + list(stage_args),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=work, env={"LANG": "C.UTF-8", **limits.cage_env()}, close_fds=True,
            preexec_fn=_limits(mem, timeout),
        )
        feeder = threading.Thread(target=_feed, args=(proc.stdin, stdin_bytes), daemon=True)
        feeder.start()
        out = bytearray()
        deadline = time.monotonic() + timeout
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ)
        reason = ""
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    reason = "timeout"
                    break
                if not sel.select(min(left, 1.0)):
                    continue
                chunk = os.read(proc.stdout.fileno(), 1 << 20)
                if not chunk:
                    break
                out += chunk
                if len(out) > max_out:
                    reason = "invalid_output"
                    break
        finally:
            sel.close()
            if reason:
                _kill(proc)
            try:
                rc = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _kill(proc)
                rc = proc.wait()
                reason = reason or "timeout"
            proc.stdout.close()
            feeder.join(timeout=5)              # the cage has exited: its end of the pipe is closed, the writer cannot block
        if reason:
            return StageResult(False, reason=reason)
        if rc == 0:
            return StageResult(True, bytes(out))
        return StageResult(False, reason=reason_for(rc))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _feed(pipe, data: bytes) -> None:
    """Write `data` to the cage's stdin in 1 MiB pieces and close it. A cage that stops reading or dies ends it (EPIPE)."""
    view = memoryview(data)
    try:
        for i in range(0, len(view), 1 << 20):
            pipe.write(view[i:i + (1 << 20)])
    except (OSError, ValueError):
        pass
    finally:
        try:
            pipe.close()
        except (OSError, ValueError):
            pass


def reason_for(rc: int) -> str:
    """Why a cage ended badly, from its exit status, when we did not stop it ourselves (our own kills for time and
    output size set their reason before the kill, so they never reach here)."""
    if REJECT_BASE <= rc < REJECT_BASE + len(jobs.REASONS):
        return jobs.REASONS[rc - REJECT_BASE]
    if rc == -signal.SIGXCPU:
        return "timeout"                # RLIMIT_CPU
    if rc == -signal.SIGKILL:
        return "memory"                 # nobody here sent it: the kernel's OOM killer (or RLIMIT_CPU's hard cap)
    return "decode_failed"


def _kill(proc) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
