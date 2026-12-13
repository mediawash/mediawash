"""The three image stages. Each one runs alone inside a cage (see jail.py), reading stdin and writing stdout.

    decode          hostile bytes -> raw frame (P6 RGB or P7 RGBA). The ONLY stage that sees the upload.
    encode          raw frame -> JPEG (opaque) or PNG (with transparency), built with Image.frombytes:
                    no EXIF, ICC, XMP, comments or text chunks can survive, they never reach this stage.
    check FMT W H   our own output -> verify format, size, single frame and no metadata blocks.

Pillow rules from the dependency audit (Pillow 13.0.0): only JPEG/PNG/WEBP plugins; refuse anything with more
than one frame before decoding (APNG CVE-2026-112399, MPO CVE-2026-96639/96636); never seek(), draft() or
thumbnail() (CVE-2026-112403); read only the EXIF orientation and drop the rest (CVE-2026-96643); save from
frombytes with icc_profile=None and an empty comment (CVE-2026-96778).
"""
import io
import struct
import sys
import warnings

from . import jail, limits, ppm, sniff

_ORIENT = {2: "FLIP_LEFT_RIGHT", 3: "ROTATE_180", 4: "FLIP_TOP_BOTTOM", 5: "TRANSPOSE", 6: "ROTATE_270",
           7: "TRANSVERSE", 8: "ROTATE_90"}


def _out(data: bytes) -> None:
    out = sys.stdout.buffer
    view = memoryview(data)
    while view:
        n = out.write(view)
        view = view[n:]
    out.flush()


def _reject(reason: str):
    sys.stdout.flush()
    raise SystemExit(jail.exit_code(reason))


def shrink_factor(w: int, h: int, max_pixels: int) -> int:
    """Smallest whole factor f so that the picture reduced by f on each side fits in max_pixels (1 = keep as is)."""
    f = 1
    while -(-w // f) * -(-h // f) > max_pixels:
        f += 1
    return f


def decode() -> None:
    from PIL import Image
    src_cap = max(limits.MAX_SOURCE_PIXELS, limits.MAX_PIXELS)
    Image.MAX_IMAGE_PIXELS = src_cap
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    data = sys.stdin.buffer.read(limits.MAX_BYTES + 1)
    if len(data) > limits.MAX_BYTES:
        _reject("too_large")
    try:
        fmt = sniff.sniff(data)
        if fmt == sniff.PNG:
            sniff.png_precheck(data, src_cap, limits.MAX_SIDE)
    except sniff.Reject as r:
        _reject(str(r))
    # The cage has RLIMIT_NPROC 0 (no new processes or threads): the AV1/HEVC decoders must run on this one thread. With their
    # default (a thread per core) AVIF fails «Decoding of color planes failed» (measured in gVisor, 06-dec-2026); with 1, it opens.
    if fmt == sniff.AVIF:
        from PIL import AvifImagePlugin
        AvifImagePlugin.DEFAULT_MAX_THREADS = 1
    if fmt == sniff.HEIF:
        # Not in 0.1.0 (06-dec-2026, decision B): libde265 needs 2 new threads and the cage allows none (RLIMIT_NPROC 0;
        # measured: it decodes only with 2 more tasks). Opening that is a security call for 0.2, after security review.
        # Until then HEIC is refused before any decoder sees it.
        _reject("unsupported_format")
    try:
        im = Image.open(io.BytesIO(data), formats=[fmt])
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        _reject("too_large")
    except Exception:
        _reject("decode_failed")
    if im.format == "MPO" or getattr(im, "n_frames", 1) != 1 or getattr(im, "is_animated", False):
        _reject("multi_frame")                     # the JPEG plugin returns MPO for multi-picture files: never seek into them
    if im.format != fmt:
        _reject("unsupported_format")
    w, h = im.size
    if w < 1 or h < 1 or w > limits.MAX_SIDE or h > limits.MAX_SIDE or w * h > src_cap:
        _reject("too_large")
    factor = shrink_factor(w, h, limits.MAX_PIXELS)
    if factor > limits.MAX_REDUCE:
        _reject("too_large")
    orientation = 1
    try:
        # the only EXIF field we read; the rest is dropped. Not for HEIF: libheif already applies the container's rotation
        # (irot/imir), so the EXIF tag would turn it twice. AVIF keeps it in EXIF like JPEG (measured, Pillow 13, 06-dec).
        if fmt != sniff.HEIF:
            orientation = int(im.getexif().get(0x0112, 1))
    except Exception:
        orientation = 1
    try:
        im.load()
        has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        target = "RGBA" if has_alpha else "RGB"
        if im.mode != target:                      # convert() to the same mode would copy the whole frame for nothing
            im = im.convert(target)
        if factor > 1:                             # a big upload is shrunk here, before anything else holds it
            im = im.reduce(factor)
        if has_alpha and im.getchannel("A").getextrema() == (255, 255):
            im = im.convert("RGB")
        if orientation in _ORIENT:
            im = im.transpose(getattr(Image.Transpose, _ORIENT[orientation]))
    except MemoryError:
        _reject("memory")
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        _reject("too_large")
    except Exception:
        _reject("decode_failed")
    w, h = im.size
    _out(ppm.header(w, h, im.mode))
    _out(im.tobytes())


def encode() -> None:
    from PIL import Image
    buf = sys.stdin.buffer.read(limits.MAX_RAW + 1)
    try:
        w, h, mode, off = ppm.parse(buf, limits.MAX_PIXELS, limits.MAX_SIDE)
    except ppm.FrameError:
        _reject("invalid_output")
    im = Image.frombytes(mode, (w, h), bytes(memoryview(buf)[off:]))
    out = io.BytesIO()
    if mode == "RGB":
        im.save(out, "JPEG", quality=90, subsampling=0, optimize=False, progressive=False,
                icc_profile=None, comment=b"", exif=b"")
    else:
        im.save(out, "PNG", optimize=False, icc_profile=None, exif=b"", pnginfo=None)
    _out(out.getvalue())


def _jpeg_segments_ok(data: bytes) -> bool:
    """Only SOI, APP0 (JFIF), DQT, SOF0, DHT, SOS ... EOI. No APP1-15 (EXIF, XMP, ICC), no COM. Nothing after EOI."""
    allowed = {0xE0, 0xDB, 0xC0, 0xC4, 0xDD}
    if data[:2] != b"\xff\xd8":
        return False
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            return False
        marker = data[pos + 1]
        if marker == 0xDA:                          # start of scan: entropy data runs until EOI
            return data.endswith(b"\xff\xd9") and data.count(b"\xff\xd9", pos) == 1
        if marker not in allowed:
            return False
        (seg_len,) = struct.unpack(">H", data[pos + 2:pos + 4])
        pos += 2 + seg_len
    return False


def _png_chunks_ok(data: bytes) -> bool:
    """Only IHDR, IDAT and IEND, ending exactly at IEND."""
    if data[:8] != sniff.PNG_MAGIC:
        return False
    pos = 8
    while pos + 12 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        if ctype not in (b"IHDR", b"IDAT", b"IEND"):
            return False
        pos += 12 + length
        if ctype == b"IEND":
            return pos == len(data)
    return False


def check(fmt: str, width: int, height: int) -> None:
    from PIL import Image
    data = sys.stdin.buffer.read(limits.MAX_OUT + 1)
    if len(data) > limits.MAX_OUT or fmt not in ("JPEG", "PNG"):
        _reject("invalid_output")
    ok = _jpeg_segments_ok(data) if fmt == "JPEG" else _png_chunks_ok(data)
    if not ok:
        _reject("invalid_output")
    try:
        im = Image.open(io.BytesIO(data), formats=[fmt])
        if im.format != fmt or im.size != (width, height) or getattr(im, "n_frames", 1) != 1:
            _reject("invalid_output")
        if fmt == "JPEG" and im.mode != "RGB" or fmt == "PNG" and im.mode != "RGBA":
            _reject("invalid_output")
        im.load()
    except SystemExit:
        raise
    except Exception:
        _reject("invalid_output")
    _out(b"ok")


def main(argv) -> None:
    try:
        if argv == ["decode"]:
            decode()
        elif argv == ["encode"]:
            encode()
        elif len(argv) == 4 and argv[0] == "check" and argv[2].isdigit() and argv[3].isdigit():
            check(argv[1], int(argv[2]), int(argv[3]))
        else:
            raise SystemExit(2)
    except MemoryError:
        raise SystemExit(jail.exit_code("memory"))


if __name__ == "__main__":
    main(sys.argv[1:])
