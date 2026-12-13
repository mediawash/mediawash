"""Limits and settings. Everything comes from environment variables with safe defaults and hard bounds.

A value outside its bounds is an error at startup (fail closed), never silently clamped.
"""
import os
import re

_INT = re.compile(r"^[0-9]{1,12}$")


def _int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    if not _INT.match(raw):
        raise SystemExit(f"{name} must be a whole number")
    value = int(raw)
    if not lo <= value <= hi:
        raise SystemExit(f"{name} must be between {lo} and {hi}")
    return value


MiB = 1024 * 1024

# Upload and image limits
MAX_BYTES = _int("MEDIAWASH_MAX_BYTES", 20 * MiB, 1024, 200 * MiB)
# Largest clean copy. A bigger upload is shrunk inside the decode cage (Image.reduce, a whole-number factor) until it
# fits, so the rest of the chain only ever holds a frame of this size.
# Defaults = the 1 GB profile, measured in a gVisor VM (05-dec-2026); what fits in its cage: see docker/compose.yaml.
MAX_PIXELS = _int("MEDIAWASH_MAX_PIXELS", 24_000_000, 1, 200_000_000)
# Largest upload the decode cage will open at all (its full frame has to fit in the cage once). 50 MP covers the
# 48-50 MP photos of today's phones; their 200 MP mode is rejected as too_large.
MAX_SOURCE_PIXELS = _int("MEDIAWASH_MAX_SOURCE_PIXELS", 50_000_000, 1, 200_000_000)
# Most a picture is shrunk on each side; past this it is rejected as too_large
MAX_REDUCE = 8
MAX_SIDE = _int("MEDIAWASH_MAX_SIDE", 20_000, 1, 100_000)

# Time limits (seconds)
JOB_SECONDS = _int("MEDIAWASH_JOB_SECONDS", 60, 5, 600)
STAGE_SECONDS = _int("MEDIAWASH_STAGE_SECONDS", 30, 2, 600)

# Each cage (a subprocess) gets its own address-space cap (RLIMIT_AS). It MUST stay below the worker's memory limit:
# otherwise the container's OOM killer fires first, with SIGKILL, and under gVisor it can take down the whole worker
# instead of the one cage. The worker sets the real value at startup with stage_memory_for(); this is only what the
# operator asked for (None = derive it from the worker limit).
_STAGE_MB = _int("MEDIAWASH_STAGE_MEMORY_MB", 0, 0, 16384)
STAGE_MEMORY = _STAGE_MB * MiB if _STAGE_MB else 0
STAGE_MEMORY_MIN = 128 * MiB
STAGE_MEMORY_NO_LIMIT = 1536 * MiB          # only when no worker limit can be found at all (a bare dev run)
_SIZE = re.compile(r"\A([0-9]{1,9})([kKmMgG])\Z")


def parse_size(raw: str):
    """Docker's mem_limit form (640m, 1g, 524288k) in bytes; None if it is not one."""
    m = _SIZE.match(raw or "")
    if not m:
        return None
    return int(m.group(1)) * {"k": 1024, "m": MiB, "g": 1024 * MiB}[m.group(2).lower()]

# Retention: the job directory goes away after a full download or after this many seconds
TTL_SECONDS = _int("MEDIAWASH_TTL_SECONDS", 3600, 1, 7 * 24 * 3600)
# After a download that looked complete, the job stays this many seconds more: a proxy in the middle (docker-proxy,
# nginx) reads the whole body and closes cleanly even when the app's own download was cut, so a quick retry must work.
DELIVERED_GRACE = _int("MEDIAWASH_DELIVERED_GRACE_SECONDS", 60, 0, 3600)
# Forensics: keep rejected originals this many hours. Off (0) by default.
FORENSIC_HOURS = _int("MEDIAWASH_FORENSIC_HOURS", 0, 0, 168)

# Queue
MAX_QUEUED = _int("MEDIAWASH_MAX_QUEUED", 100, 1, 10_000)
JOBS_DIR = os.environ.get("MEDIAWASH_JOBS_DIR", "/jobs")

def cage_env() -> dict:
    """The image limits a cage must apply, as already validated here. Cages start with an empty environment, so
    without this they would silently fall back to the defaults whatever the operator configured."""
    return {"MEDIAWASH_MAX_BYTES": str(MAX_BYTES), "MEDIAWASH_MAX_PIXELS": str(MAX_PIXELS),
            "MEDIAWASH_MAX_SOURCE_PIXELS": str(MAX_SOURCE_PIXELS), "MEDIAWASH_MAX_SIDE": str(MAX_SIDE)}


# Largest raw frame the decoder may hand over: RGBA at the pixel cap, plus a small header
MAX_RAW = MAX_PIXELS * 4 + 256
# Largest encoded output we accept back from the encoder (PNG of noise can exceed the raw size slightly)
MAX_OUT = MAX_RAW + MAX_RAW // 8 + 4096

# What the worker itself holds while a cage runs: its own interpreter, the upload twice (in its memory and as the
# cage's stdin file on the /tmp tmpfs, which counts against the same limit) and the frame it is reading back
WORKER_RESERVE = 64 * MiB + 2 * MAX_BYTES + MAX_OUT


def stage_memory_for(worker_limit, configured: int) -> int:
    """The cage cap for a worker whose memory limit is worker_limit bytes (None = unknown). Fails closed (SystemExit)
    when the operator's value would not fit under the limit, or when the limit leaves no room for a cage.

    Valid because the worker runs ONE cage at a time (no threads, no pool). If jobs ever run concurrently, the ceiling
    must be divided by the number of cages, and WORKER_RESERVE multiplied by the jobs in flight (security review, 05-dec-2026).
    Pending, not in v1: a progressive JPEG that runs out of memory inside libjpeg ends «decode_failed», not «memory»
    (libjpeg reports it as a plain OSError); it fails closed either way."""
    if worker_limit is None:
        return configured or STAGE_MEMORY_NO_LIMIT
    ceiling = worker_limit - WORKER_RESERVE
    if ceiling < STAGE_MEMORY_MIN:
        raise SystemExit(f"the worker memory limit ({worker_limit // MiB} MiB) leaves no room for a cage: "
                         f"it needs at least {(WORKER_RESERVE + STAGE_MEMORY_MIN) // MiB} MiB with these image limits")
    if configured and configured > ceiling:
        raise SystemExit(f"MEDIAWASH_STAGE_MEMORY_MB ({configured // MiB}) must stay below the worker memory limit "
                         f"minus what the worker holds itself: at most {ceiling // MiB}")
    return configured or ceiling
