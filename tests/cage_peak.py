"""How much memory the decode cage really needs for one file, under gVisor (05-dec-2026, to size STAGE_MEMORY).

    python3 -I -B /out/cage_peak.py <file>            one decode, no RLIMIT_AS: prints VmHWM (resident) and how it ended
    python3 -I -B /out/cage_peak.py <file> <MiB>      the same under RLIMIT_AS = MiB
    python3 -I -B /out/cage_peak.py <file> search     smallest RLIMIT_AS (16 MiB steps) the decode still ends the same way

Run INSIDE the mediawash image, with the profile's MEDIAWASH_MAX_* variables, as in a real cage. The frame goes to
/dev/null, like a cage writing to its pipe: nothing extra is kept. Each try is a fresh process.
"""
import io
import os
import resource
import subprocess
import sys

MiB = 1024 * 1024


def hwm():
    with open("/proc/self/status", encoding="ascii") as f:
        for line in f:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) // 1024
    return None


def once(path, cap_mib):
    if cap_mib:
        resource.setrlimit(resource.RLIMIT_AS, (cap_mib * MiB, cap_mib * MiB))
    from mediawash import wash_image
    with open(path, "rb") as f:
        data = f.read()
    sys.stdin = io.TextIOWrapper(io.BytesIO(data))
    real_out = sys.stdout
    sys.stdout = open(os.devnull, "w")
    end = "ok"
    try:
        wash_image.decode()
    except SystemExit as e:
        end = f"exit{e.code}"
    except BaseException as e:                     # noqa: BLE001 - we want to see whatever ends it
        end = type(e).__name__
    sys.stdout = real_out
    print(f"{end} {hwm()}", flush=True)


def run(path, cap):
    r = subprocess.run([sys.executable, "-I", "-B", __file__, path, str(cap)], capture_output=True, text=True)
    out = (r.stdout.strip().split() or ["crash"])
    return out[0]


def search(path):
    free = subprocess.run([sys.executable, "-I", "-B", __file__, path], capture_output=True, text=True).stdout.split()
    want, resident = (free + ["?", "?"])[:2]
    lo, hi = 128, 1280                             # hi must end like the free run
    if run(path, hi) != want:
        print(f"{os.path.basename(path)} end={want} vmhwm={resident} min_as=>{hi}", flush=True)
        return
    while hi - lo > 16:
        mid = (lo + hi) // 2
        if run(path, mid) == want:
            hi = mid
        else:
            lo = mid
    print(f"{os.path.basename(path)} end={want} vmhwm={resident} min_as={hi} (con {lo}: {run(path, lo)})", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2] == "search":
        search(sys.argv[1])
    else:
        once(sys.argv[1], int(sys.argv[2]) if len(sys.argv) == 3 else 0)
