"""Worker: takes queued jobs, runs the three cages, writes the clean copy and deletes the original.

It refuses to start if it can see any network interface besides loopback (fail closed: compose runs it with
network_mode: none under runsc). The original is deleted as soon as a job ends, clean or rejected, unless the
forensic retention is explicitly turned on for rejected files.
"""
import hashlib
import os
import sys
import time

from . import jail, jobs, limits, ppm

_STAGE = "mediawash.wash_image"


def _interfaces():
    try:
        with open("/proc/net/dev", encoding="ascii", errors="replace") as f:
            lines = f.read().splitlines()[2:]
    except OSError:
        return []
    return [line.split(":", 1)[0].strip() for line in lines if ":" in line]


def network_isolated() -> bool:
    return all(name == "lo" for name in _interfaces())


class Rejected(Exception):
    pass


def _stage(args, data, max_out, deadline, mem):
    left = int(deadline - time.monotonic())
    if left < 1:
        raise Rejected("timeout")
    res = jail.run([_STAGE] + args, data, max_out=max_out, timeout=min(limits.STAGE_SECONDS, left), mem=mem)
    if not res.ok:
        raise Rejected(res.reason)
    return res.out


def wash_bytes(data: bytes, seconds=None, stage_memory=None):
    """The three cages over bytes in memory: (clean bytes, "JPEG"|"PNG", width, height), or Rejected(reason).

    The worker calls it for each job. Another program can call it too (06-dec-2026: a photo washer in production runs it inside its own
    decoder jail, with no key and no network, and falls back to its own washer on any Rejected): `seconds` caps the whole job and
    `stage_memory` the address space of each cage (bytes; None = limits.STAGE_MEMORY)."""
    if len(data) > limits.MAX_BYTES:
        raise Rejected("too_large")
    mem = limits.STAGE_MEMORY if stage_memory is None else stage_memory
    deadline = time.monotonic() + (limits.JOB_SECONDS if seconds is None else min(seconds, limits.JOB_SECONDS))
    raw = _stage(["decode"], data, limits.MAX_RAW, deadline, mem)
    try:
        width, height, mode, _ = ppm.parse(raw, limits.MAX_PIXELS, limits.MAX_SIDE)
    except ppm.FrameError as e:
        raise Rejected("too_large" if str(e) == "too_large" else "invalid_output")
    encoded = _stage(["encode"], raw, limits.MAX_OUT, deadline, mem)
    del raw
    fmt = "JPEG" if mode == "RGB" else "PNG"
    if _stage(["check", fmt, str(width), str(height)], encoded, 16, deadline, mem) != b"ok":
        raise Rejected("invalid_output")
    return encoded, fmt, width, height


def wash(root: str, job_id: str) -> dict:
    d = jobs.job_dir(root, job_id)
    with open(os.path.join(d, "original"), "rb") as f:
        data = f.read(limits.MAX_BYTES + 1)
    encoded, fmt, width, height = wash_bytes(data)
    del data
    jobs.write_atomic(os.path.join(d, "clean"), encoded)
    return {"type": "image/jpeg" if fmt == "JPEG" else "image/png", "width": width, "height": height,
            "sha256": hashlib.sha256(encoded).hexdigest(), "size": len(encoded)}


def _drop_original(root: str, job_id: str) -> None:
    try:
        os.unlink(os.path.join(jobs.job_dir(root, job_id), "original"))
    except FileNotFoundError:
        pass


def process(root: str, job_id: str) -> str:
    d = jobs.job_dir(root, job_id)
    st = jobs.read_status(root, job_id)
    created = st["created"] if st else int(time.time())
    marker = os.path.join(d, "attempt")
    if os.path.exists(marker):            # we died on this one before: never loop on a poison file
        result = {"status": "rejected", "reason": "internal"}
    else:
        jobs.write_atomic(marker, b"1")
        try:
            result = dict(status="clean", **wash(root, job_id))
        except Rejected as r:
            result = {"status": "rejected", "reason": str(r) if str(r) in jobs.REASONS else "internal"}
        except MemoryError:
            result = {"status": "rejected", "reason": "memory"}
        except Exception:
            result = {"status": "rejected", "reason": "internal"}
    result["created"] = created
    jobs.write_status(root, job_id, result)
    if result["status"] == "clean" or not limits.FORENSIC_HOURS:
        _drop_original(root, job_id)
    try:
        os.unlink(marker)
    except FileNotFoundError:
        pass
    return result["status"]


def drop_leftover_originals(root: str) -> None:
    """After a crash between 'status written' and 'original deleted', finish the deletion."""
    for name in os.listdir(root):
        if not jobs.valid_id(name):
            continue
        st = jobs.read_status(root, name)
        if st is None or st["status"] == "queued":
            continue
        if st["status"] == "rejected" and limits.FORENSIC_HOURS:
            continue
        _drop_original(root, name)


def _worker_limit():
    """This container's memory limit in bytes: the cgroup's memory.max when it can be read, else MEDIAWASH_WORKER_MEMORY
    (the same variable compose uses for mem_limit); the smaller if both. None when neither says anything."""
    found = []
    try:
        with open("/sys/fs/cgroup/memory.max", encoding="ascii") as f:
            raw = f.read(32).strip()
        if raw.isdigit():
            found.append(int(raw))
    except OSError:
        pass
    env = limits.parse_size(os.environ.get("MEDIAWASH_WORKER_MEMORY", ""))
    if env:
        found.append(env)
    return min(found) if found else None


def cage_memory() -> int:
    """The address-space cap for each cage in this container: always below its memory limit (limits.stage_memory_for).
    SystemExit when a configured value does not fit. For callers of wash_bytes outside the worker (06-dec-2026)."""
    return limits.stage_memory_for(_worker_limit(), limits.STAGE_MEMORY)


def main() -> None:
    limits.STAGE_MEMORY = limits.stage_memory_for(_worker_limit(), limits.STAGE_MEMORY)
    print(f"worker: cage memory cap {limits.STAGE_MEMORY // limits.MiB} MiB", flush=True)
    root = limits.JOBS_DIR
    if not network_isolated() and os.environ.get("MEDIAWASH_ALLOW_NETWORK") != "1":
        raise SystemExit("worker refuses to start: it can see a network interface (run it with network_mode: none)")
    if not os.path.isdir(root) or not os.access(root, os.W_OK):
        raise SystemExit("jobs directory missing or not writable")
    sys.stderr.write("mediawash worker ready\n")
    last_sweep = 0.0
    while True:
        now = time.monotonic()
        if now - last_sweep >= min(10, limits.TTL_SECONDS, max(1, limits.DELIVERED_GRACE)):
            jobs.sweep(root, limits.TTL_SECONDS, limits.FORENSIC_HOURS, grace=limits.DELIVERED_GRACE)
            drop_leftover_originals(root)
            last_sweep = now
        pending = jobs.queued(root)
        if not pending:
            time.sleep(0.2)
            continue
        for job_id in pending:
            status = process(root, job_id)
            sys.stderr.write("job %s… %s\n" % (job_id[:8], status))


if __name__ == "__main__":
    main()
