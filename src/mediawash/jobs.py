"""On-disk queue. One directory per job under JOBS_DIR, every write atomic (temp file + fsync + rename).

    <jobs>/<id>/original      the upload; deleted as soon as the job ends (clean or rejected)
    <jobs>/<id>/status.json   queued | clean | rejected
    <jobs>/<id>/clean         the rebuilt copy, until it is fully downloaded or the TTL expires

The worker opens hostile files and writes status.json, so the API treats status.json as untrusted too:
read_status() validates every field and returns None on anything unexpected.
"""
import json
import os
import re
import secrets
import shutil
import stat
import time

ID_RX = re.compile(r"\A[0-9a-f]{32}\Z")
REASONS = ("unsupported_format", "too_large", "multi_frame", "decode_failed", "timeout", "memory", "invalid_output", "internal")
TYPES = {"image/jpeg", "image/png"}
_TMP = ".tmp"
_SHA_RX = re.compile(r"\A[0-9a-f]{64}\Z")


def valid_id(job_id: str) -> bool:
    return isinstance(job_id, str) and ID_RX.match(job_id) is not None


def open_in_job(root: str, job_id: str, name: str):
    """Open <root>/<id>/<name> for reading without following symlinks at any step, and only if it is a regular
    file. The worker shares this volume and is the side that touches hostile files: if it were ever taken over,
    it must not be able to point the API at another file (for example /proc/self/environ, which holds the token)."""
    if not valid_id(job_id) or name not in ("status.json", "clean", "original", "delivered"):
        raise ValueError("name")
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    rfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
    try:
        dfd = os.open(job_id, flags | os.O_DIRECTORY, dir_fd=rfd)
    finally:
        os.close(rfd)
    try:
        fd = os.open(name, flags | getattr(os, "O_NONBLOCK", 0), dir_fd=dfd)
    finally:
        os.close(dfd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("not a regular file")
    return os.fdopen(fd, "rb")


def job_dir(root: str, job_id: str) -> str:
    if not valid_id(job_id):
        raise ValueError("id")
    return os.path.join(root, job_id)


def _fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path: str, data: bytes) -> None:
    tmp = path + ".tmp-" + secrets.token_hex(4)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def write_status(root: str, job_id: str, status: dict) -> None:
    write_atomic(os.path.join(job_dir(root, job_id), "status.json"), json.dumps(status, separators=(",", ":")).encode())


def count_queued(root: str) -> int:
    n = 0
    for name in os.listdir(root):
        if valid_id(name):
            st = read_status(root, name)
            if st is not None and st["status"] == "queued":
                n += 1
    return n


def create(root: str, read_chunk, length: int) -> str:
    """Store an upload of exactly `length` bytes, read through read_chunk(n). The job appears atomically."""
    tmp_root = os.path.join(root, _TMP)
    os.makedirs(tmp_root, mode=0o700, exist_ok=True)
    job_id = secrets.token_hex(16)
    tmp = os.path.join(tmp_root, job_id)
    os.mkdir(tmp, 0o700)
    try:
        fd = os.open(os.path.join(tmp, "original"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            left = length
            while left:
                chunk = read_chunk(min(left, 65536))
                if not chunk:
                    raise EOFError("short body")
                os.write(fd, chunk)
                left -= len(chunk)
            os.fsync(fd)
        finally:
            os.close(fd)
        status = {"status": "queued", "created": int(time.time())}
        write_atomic(os.path.join(tmp, "status.json"), json.dumps(status).encode())
        os.rename(tmp, os.path.join(root, job_id))
        _fsync_dir(root)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return job_id


def read_status(root: str, job_id: str):
    try:
        with open_in_job(root, job_id, "status.json") as f:
            raw = f.read(4097)
    except (OSError, ValueError):
        return None
    if len(raw) > 4096:
        return None
    try:
        st = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(st, dict) or not isinstance(st.get("created"), int):
        return None
    kind = st.get("status")
    if kind == "queued":
        return {"status": "queued", "created": st["created"]}
    if kind == "rejected" and st.get("reason") in REASONS:
        return {"status": "rejected", "created": st["created"], "reason": st["reason"]}
    if kind == "clean":
        t, w, h, sha, size = st.get("type"), st.get("width"), st.get("height"), st.get("sha256"), st.get("size")
        if (t in TYPES and isinstance(w, int) and isinstance(h, int) and 0 < w and 0 < h
                and isinstance(sha, str) and _SHA_RX.match(sha) and isinstance(size, int) and size > 0):
            return {"status": "clean", "created": st["created"], "type": t, "width": w, "height": h,
                    "sha256": sha, "size": size}
    return None


def queued(root: str):
    """Ids waiting to be washed, oldest first."""
    out = []
    for name in os.listdir(root):
        if valid_id(name):
            st = read_status(root, name)
            if st is not None and st["status"] == "queued":
                out.append((st["created"], name))
    return [name for _, name in sorted(out)]


def mark_delivered(root: str, job_id: str, now=None) -> None:
    """The clean copy went out whole (as far as this side can tell). The sweep removes the job after the grace."""
    write_atomic(os.path.join(job_dir(root, job_id), "delivered"), b"%d" % (int(time.time()) if now is None else now))


def delivered_at(root: str, job_id: str):
    try:
        with open_in_job(root, job_id, "delivered") as f:
            raw = f.read(16)
    except (OSError, ValueError):
        return None
    return int(raw) if raw.isdigit() else None


def remove(root: str, job_id: str) -> None:
    shutil.rmtree(job_dir(root, job_id), ignore_errors=True)


def sweep(root: str, ttl: int, forensic_hours: int, now=None, grace: int = 60) -> int:
    """Delete expired jobs, delivered jobs past their grace, and stale temp uploads. Returns how many were removed."""
    now = int(time.time()) if now is None else now
    removed = 0
    for name in os.listdir(root):
        if not valid_id(name):
            continue
        st = read_status(root, name)
        path = os.path.join(root, name)
        if st is None:
            created = int(os.stat(path).st_mtime)
            keep = ttl
        else:
            created = st["created"]
            keep = ttl
            if st["status"] == "rejected" and forensic_hours:
                keep = max(ttl, forensic_hours * 3600)
        delivered = delivered_at(root, name)
        if now - created >= keep or (delivered is not None and now - delivered >= grace):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    tmp_root = os.path.join(root, _TMP)
    if os.path.isdir(tmp_root):
        for name in os.listdir(tmp_root):
            path = os.path.join(tmp_root, name)
            try:
                if now - int(os.stat(path).st_mtime) >= 3600:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass
    return removed
