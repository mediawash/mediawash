"""Build the hostile test set. Nothing is downloaded: every file is made here, with Pillow and by hand.

Run it INSIDE the mediawash image with no network (scripts/vm_inside.sh does):
    docker run --rm --network none -v <dir>:/out mediawash:local python3 -I -B /out/generate.py /out
Writes the files plus manifest.json: {name: {"expect": "clean"|"rejected", "reason"?, "type"?, "size"?}}
"""
import io
import json
import os
import struct
import sys
import zlib

from PIL import Image

out_dir = sys.argv[1]
manifest = {}
FAKE_ICC = b"\x00\x00\x02\x0cappl" + b"\x00" * 120 + b"ICC-SHOULD-NOT-SURVIVE" + b"\x00" * 64
SECRET = b"SECRET-METADATA-MUST-NOT-SURVIVE"


def put(name, data, **expect):
    with open(os.path.join(out_dir, name), "wb") as f:
        f.write(data)
    manifest[name] = expect


def gradient(w, h, mode="RGB"):
    im = Image.new(mode, (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            v = (x * 255 // max(1, w - 1), y * 255 // max(1, h - 1), (x + y) % 256)
            px[x, y] = v + ((x * 7 + y) % 256,) if mode == "RGBA" else v
    return im


def save(im, fmt, **kw):
    b = io.BytesIO()
    im.save(b, fmt, **kw)
    return b.getvalue()


def exif_bytes(orientation=1):
    ex = Image.Exif()
    ex[0x0112] = orientation
    ex[0x010F] = "EvilCam " + SECRET.decode()
    ex[0x8825] = {1: "N", 2: (33.0, 26.0, 0.0), 3: "W", 4: (70.0, 39.0, 0.0)}   # GPS
    return ex.tobytes()


# ---- should come out clean ---------------------------------------------------------------
base = gradient(320, 200)
jpeg_meta = save(base, "JPEG", quality=92, exif=exif_bytes(), icc_profile=FAKE_ICC, comment=SECRET)
put("ok_jpeg_meta_polyglot.jpg", jpeg_meta + b"<?php system($_GET['c']); ?>PK\x03\x04" + SECRET,
    expect="clean", type="image/jpeg", size=[320, 200])
put("ok_jpeg_orientation.jpg", save(gradient(200, 100), "JPEG", exif=exif_bytes(6)),
    expect="clean", type="image/jpeg", size=[100, 200])
info = __import__("PIL.PngImagePlugin", fromlist=["PngInfo"]).PngInfo()
info.add_text("Comment", "<script>alert(1)</script>" + SECRET.decode())
info.add_text("XML:com.adobe.xmp", SECRET.decode(), zip=True)
put("ok_png_alpha_text.png", save(gradient(160, 120, "RGBA"), "PNG", pnginfo=info, icc_profile=FAKE_ICC),
    expect="clean", type="image/png", size=[160, 120])
put("ok_png_opaque_rgba.png", save(gradient(64, 64).convert("RGBA"), "PNG"),
    expect="clean", type="image/jpeg", size=[64, 64])
put("ok_webp_exif.webp", save(gradient(128, 96), "WEBP", quality=80, exif=exif_bytes(), icc_profile=FAKE_ICC),
    expect="clean", type="image/jpeg", size=[128, 96])
put("ok_palette.png", save(gradient(50, 40).convert("P"), "PNG"), expect="clean", type="image/jpeg", size=[50, 40])
# 06-dec-2026: AVIF (Pillow's own plugin). Orientation travels in EXIF, as with JPEG (measured): 6 turns 200x100 into 100x200
put("ok_avif.avif", save(gradient(160, 120), "AVIF", quality=70, exif=exif_bytes(), icc_profile=FAKE_ICC),
    expect="clean", type="image/jpeg", size=[160, 120])
put("ok_avif_orientation.avif", save(gradient(200, 100), "AVIF", quality=70, exif=exif_bytes(6)),
    expect="clean", type="image/jpeg", size=[100, 200])
put("ok_avif_alpha.avif", save(gradient(64, 48, "RGBA"), "AVIF", quality=70), expect="clean", type="image/png", size=[64, 48])

# ---- should be rejected, with this reason ---------------------------------------------------
frames = [gradient(64, 64), gradient(64, 64).transpose(Image.Transpose.ROTATE_90)]
put("rej_apng.png", save(frames[0], "PNG", save_all=True, append_images=frames[1:]), expect="rejected", reason="multi_frame")
put("rej_mpo.jpg", save(frames[0], "MPO", save_all=True, append_images=frames[1:]), expect="rejected", reason="multi_frame")
put("rej_webp_animated.webp", save(frames[0], "WEBP", save_all=True, append_images=frames[1:]),
    expect="rejected", reason="multi_frame")
put("rej_avif_sequence.avif", save(frames[0], "AVIF", save_all=True, append_images=frames[1:]),
    expect="rejected", reason="multi_frame")
# HEIC is not in 0.1.0 (decision B): refused as unsupported_format before any decoder sees it
put("rej_heic_stub.heic", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64,
    expect="rejected", reason="unsupported_format")
put("rej_heic_sequence.heic", b"\x00\x00\x00\x18ftypmsf1\x00\x00\x00\x00mif1heic" + b"\x00" * 64,
    expect="rejected", reason="multi_frame")


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 30000, 30000, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" * 1000)) + chunk(b"IEND", b""))
put("rej_png_bomb.png", bomb, expect="rejected", reason="too_large")

small = save(gradient(16, 16), "JPEG")
sof = small.index(b"\xff\xc0")
jpeg_bomb = small[:sof + 5] + struct.pack(">HH", 30000, 30000) + small[sof + 9:]
put("rej_jpeg_bomb.jpg", jpeg_bomb, expect="rejected", reason="too_large")
put("rej_truncated.jpg", jpeg_meta[:len(jpeg_meta) // 2], expect="rejected", reason="decode_failed")
put("rej_gif.gif", save(gradient(20, 20).convert("P"), "GIF"), expect="rejected", reason="unsupported_format")
put("rej_svg.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(2)</script></svg>',
    expect="rejected", reason="unsupported_format")
put("rej_html_as_jpeg.jpg", b"\xff\xd8\xff\xe0<html><script>alert(1)</script></html>",
    expect="rejected", reason="decode_failed")
put("rej_pdf.pdf", b"%PDF-1.7\n1 0 obj<</Type/Catalog/OpenAction<</S/JavaScript/JS(app.alert(1))>>>>endobj\n%%EOF",
    expect="rejected", reason="unsupported_format")

with open(os.path.join(out_dir, "manifest.json"), "w") as f:
    json.dump(manifest, f, indent=1, sort_keys=True)
print("generated %d files" % len(manifest))
