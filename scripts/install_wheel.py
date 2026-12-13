"""Install ONE pinned wheel without pip: verify its sha256, inspect it without running anything, then unpack it.

Usage: python3 -I install_wheel.py <wheel> <sha256> <site-packages dir> <allowed top-level entries, comma separated>

Refuses (exit 1, nothing written) if: the hash differs; any entry is absolute, has '..', is a symlink or a device;
any top-level entry is not in the allow-list; there is a .pth file, a *.data directory, an entry_points.txt or a
console script. Files are written 0644 (0755 for directories), owned by whoever runs this (root at image build).
"""
import hashlib
import os
import stat
import sys
import zipfile


def die(msg: str) -> None:
    sys.stderr.write("install_wheel: %s\n" % msg)
    raise SystemExit(1)


def main(argv) -> None:
    if len(argv) != 4:
        die("usage: <wheel> <sha256> <site-packages> <allowed,top,level>")
    wheel, want, target, allowed = argv[0], argv[1].lower(), argv[2], set(argv[3].split(","))
    h = hashlib.sha256()
    with open(wheel, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != want:
        die("sha256 mismatch")
    with zipfile.ZipFile(wheel) as z:
        infos = z.infolist()
        for info in infos:
            name = info.filename
            parts = name.split("/")
            mode = info.external_attr >> 16
            if name.startswith("/") or "\\" in name or any(p in ("..", "") for p in parts[:-1]):
                die("unsafe path: %r" % name)
            # Many wheels store permission bits only (no file-type bits): that counts as a regular file. Anything that
            # declares a type other than file or directory (symlink, device, fifo, socket) is refused.
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                die("not a regular file: %r" % name)
            if parts[0] not in allowed:
                die("unexpected top-level entry: %r" % parts[0])
            if name.endswith(".pth") or parts[0].endswith(".data") or parts[-1] in ("entry_points.txt",):
                die("refused entry: %r" % name)
        for info in infos:
            dest = os.path.join(target, info.filename)
            if not os.path.realpath(dest).startswith(os.path.realpath(target) + os.sep):
                die("escapes target: %r" % info.filename)
            if info.is_dir():
                os.makedirs(dest, mode=0o755, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(dest), mode=0o755, exist_ok=True)
            with z.open(info) as src, open(dest, "xb") as out:
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    out.write(chunk)
            os.chmod(dest, 0o644)
    print("installed %s (%d entries)" % (os.path.basename(wheel), len(infos)))


if __name__ == "__main__":
    main(sys.argv[1:])
