"""Strict raw-frame format between the cages: binary PPM (P6) for RGB and PAM (P7) for RGBA.

Only the exact headers that our own decoder writes are accepted. No comments, no other max values,
no extra whitespace. The byte count must match width x height x channels exactly.
"""
import re

_P6 = re.compile(rb"\AP6\n([1-9][0-9]{0,5}) ([1-9][0-9]{0,5})\n255\n")
_P7 = re.compile(rb"\AP7\nWIDTH ([1-9][0-9]{0,5})\nHEIGHT ([1-9][0-9]{0,5})\nDEPTH 4\nMAXVAL 255\nTUPLTYPE RGB_ALPHA\nENDHDR\n")


class FrameError(ValueError):
    """The frame is malformed or outside the limits."""


def header(width: int, height: int, mode: str) -> bytes:
    if mode == "RGB":
        return b"P6\n%d %d\n255\n" % (width, height)
    if mode == "RGBA":
        return b"P7\nWIDTH %d\nHEIGHT %d\nDEPTH 4\nMAXVAL 255\nTUPLTYPE RGB_ALPHA\nENDHDR\n" % (width, height)
    raise FrameError("mode")


def parse(buf: bytes, max_pixels: int, max_side: int):
    """Return (width, height, mode, offset of the pixels). Raises FrameError."""
    m = _P6.match(buf)
    mode, channels = "RGB", 3
    if m is None:
        m = _P7.match(buf)
        mode, channels = "RGBA", 4
    if m is None:
        raise FrameError("header")
    width, height = int(m.group(1)), int(m.group(2))
    if width > max_side or height > max_side or width * height > max_pixels:
        raise FrameError("too_large")
    if len(buf) - m.end() != width * height * channels:
        raise FrameError("length")
    return width, height, mode, m.end()
