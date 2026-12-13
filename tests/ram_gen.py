"""Make the RAM test set: smooth photos of 12, 24 and 40 megapixels, as JPEG (RGB) and PNG (RGBA).

The memory a job needs depends on its pixels, not on how the file compresses, so smooth gradients are enough and keep
the files under the 20 MB upload cap. Nothing is downloaded. Run it INSIDE the mediawash image with no network:
    docker run --rm --network none -v <dir>:/out mediawash:local python3 -I -B /out/ram_gen.py /out
"""
import os
import sys

from PIL import Image

out_dir = sys.argv[1]
SIZES = {"12mp": (4000, 3000), "24mp": (6000, 4000), "40mp": (8000, 5000), "48mp": (8000, 6000),
         "50mp": (8660, 5773), "64mp": (9600, 6666), "100mp": (12000, 8400)}
WORST = len(sys.argv) > 2 and sys.argv[2] == "peor"
wanted = sys.argv[3:] if WORST else sys.argv[2:]
if wanted:                                              # only some sizes: ram_gen.py /out 48mp 64mp
    SIZES = {k: v for k, v in SIZES.items() if k in wanted}


def worst(name, w, h):
    """The decodes that cost the most per pixel (security review, 05-dec-2026): what load() keeps depends on the MODE and the kind
    of JPEG, not on the content. Progressive 4:4:4 JPEG (libjpeg keeps every coefficient), CMYK JPEG (4 bytes a pixel,
    then converted to RGB) and a palette PNG with transparency (converted to RGBA, 4 bytes a pixel)."""
    r = Image.linear_gradient("L").resize((w, h))
    g = Image.radial_gradient("L").resize((w, h))
    b = r.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    Image.merge("RGB", (r, g, b)).save(os.path.join(out_dir, f"{name}-prog444.jpg"), "JPEG", quality=90,
                                       progressive=True, subsampling=0)
    rgb = Image.merge("RGB", (r, g, b))
    rgb.save(os.path.join(out_dir, f"{name}-444.jpg"), "JPEG", quality=90, subsampling=0)   # baseline, full chroma
    exif = Image.Exif()
    exif[0x0112] = 6                                     # rotate 90: transpose() copies the whole frame
    rgb.save(os.path.join(out_dir, f"{name}-rot6.jpg"), "JPEG", quality=90, exif=exif.tobytes())
    Image.merge("CMYK", (r, g, b, g)).save(os.path.join(out_dir, f"{name}-cmyk.jpg"), "JPEG", quality=90)
    p = Image.frombytes("P", (w, h), g.tobytes())
    p.putpalette([v for i in range(256) for v in (i, 255 - i, i // 2)])
    p.save(os.path.join(out_dir, f"{name}-p.png"), "PNG", transparency=0, compress_level=6)
    for f in (f"{name}-prog444.jpg", f"{name}-444.jpg", f"{name}-rot6.jpg", f"{name}-cmyk.jpg", f"{name}-p.png"):
        print(f"{f} {os.path.getsize(os.path.join(out_dir, f)) // 1024} KiB")


for name, (w, h) in SIZES.items():
    if WORST:
        worst(name, w, h)
        continue
    r = Image.linear_gradient("L").resize((w, h))
    g = Image.radial_gradient("L").resize((w, h))
    b = r.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    rgb = Image.merge("RGB", (r, g, b))
    rgb.save(os.path.join(out_dir, f"{name}.jpg"), "JPEG", quality=90)
    rgba = rgb.copy()
    rgba.putalpha(g)
    rgba.save(os.path.join(out_dir, f"{name}.png"), "PNG", compress_level=6)
    for ext in ("jpg", "png"):
        p = os.path.join(out_dir, f"{name}.{ext}")
        print(f"{name}.{ext} {os.path.getsize(p) // 1024} KiB")
