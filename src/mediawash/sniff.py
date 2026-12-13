"""Format checks that need no image library: magic bytes and the PNG chunk walk that runs before Pillow sees a byte.

Pure standard library, so it runs (and is tested) anywhere. It is still only ever handed hostile bytes inside the cage.
"""
import struct

JPEG, PNG, WEBP, AVIF, HEIF = "JPEG", "PNG", "WEBP", "AVIF", "HEIF"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# 06-dec-2026: AVIF (Pillow's own plugin, libavif in the pinned wheel) and HEIF/HEIC (pillow-heif, only once it is installed:
# without it a HEIF is unsupported_format). The same brand list a photo washer already uses in production.
HEIF_BRANDS = frozenset({b"heic", b"heix", b"heim", b"heis", b"mif1"})
# Image SEQUENCES (security review, 06-dec-2026): never opened, like AVIF's «avis». Stopping them after opening
# (n_frames) is too late; here they are refused before any decoder sees a byte.
SEQUENCE_BRANDS = frozenset({b"avis", b"msf1", b"hevc", b"hevx", b"hevs"})


class Reject(Exception):
    """A closed-list reason the file is refused. The reason is the message."""


def sniff(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return JPEG
    if data[:8] == PNG_MAGIC:
        return PNG
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return WEBP
    if len(data) >= 12 and data[4:8] == b"ftyp":         # ISO-BMFF: the major brand says what is inside
        brand = data[8:12]
        if brand == b"avif":
            return AVIF
        if brand in SEQUENCE_BRANDS:                      # an image sequence (AVIF or HEIF): never opened
            raise Reject("multi_frame")
        if brand in HEIF_BRANDS:
            return HEIF
    raise Reject("unsupported_format")


def png_precheck(data: bytes, max_pixels: int, max_side: int) -> None:
    """Walk the PNG chunks up to the first IDAT. Refuse animation (acTL, CVE-2026-112399) and oversized IHDR
    before any decoder allocates a canvas."""
    pos = len(PNG_MAGIC)
    first = True
    while True:
        if pos + 8 > len(data):
            raise Reject("decode_failed")
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        if length > len(data) - pos - 12:
            raise Reject("decode_failed")
        body = data[pos + 8:pos + 8 + length]
        if first:
            if ctype != b"IHDR" or length != 13:
                raise Reject("decode_failed")
            width, height = struct.unpack(">II", body[:8])
            if width == 0 or height == 0:
                raise Reject("decode_failed")
            if width > max_side or height > max_side or width * height > max_pixels:
                raise Reject("too_large")
            first = False
        elif ctype in (b"acTL", b"fcTL", b"fdAT"):
            raise Reject("multi_frame")
        elif ctype in (b"IDAT", b"IEND"):
            return
        pos += 12 + length
