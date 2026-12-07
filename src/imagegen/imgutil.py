"""Small image helpers that work in both VClipMk environments: Pillow in the
image worker (environments/comfyui), Qt (PySide6) in the GUI (.venv310 has
no Pillow and is not modified in P4)."""
from pathlib import Path

try:
    from PIL import Image, ImageOps
    HAVE_PIL = True
except ImportError:  # GUI environment
    HAVE_PIL = False


def _qimage(path):
    from PySide6.QtGui import QImage, QImageReader
    r = QImageReader(str(path))
    r.setAutoTransform(True)
    im = r.read()
    if im.isNull():
        raise IOError(f"Nie można wczytać obrazu: {path} ({r.errorString()})")
    return im.convertToFormat(QImage.Format.Format_RGB888)


def size(path):
    if HAVE_PIL:
        with Image.open(path) as im:
            return im.size
    im = _qimage(path)
    return im.width(), im.height()


def save_png(src, dest):
    if HAVE_PIL:
        with Image.open(src) as im:
            ImageOps.exif_transpose(im).convert("RGB").save(dest, "PNG")
        return
    if not _qimage(src).save(str(dest), "PNG"):
        raise IOError(f"Nie można zapisać {dest}")


def thumbnail(src, dest, max_side=320):
    if HAVE_PIL:
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((max_side, max_side))
            im.save(dest, "JPEG", quality=85)
        return
    from PySide6.QtCore import Qt
    im = _qimage(src).scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    im.save(str(dest), "JPEG", 85)


def cover_crop(src, dest, W, H):
    """Scale to cover W×H, then centre crop (never stretched)."""
    if HAVE_PIL:
        with Image.open(src) as im:
            im = im.convert("RGB")
            k = max(W / im.width, H / im.height)
            nw, nh = max(W, round(im.width * k)), max(H, round(im.height * k))
            if (nw, nh) != im.size:
                im = im.resize((nw, nh), Image.LANCZOS)
            l, t = (nw - W) // 2, (nh - H) // 2
            im.crop((l, t, l + W, t + H)).save(dest, "PNG")
        return
    from PySide6.QtCore import Qt
    im = _qimage(src)
    k = max(W / im.width(), H / im.height())
    nw, nh = max(W, round(im.width() * k)), max(H, round(im.height() * k))
    im = im.scaled(nw, nh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    im.copy((nw - W) // 2, (nh - H) // 2, W, H).save(str(dest), "PNG")


def solid(dest, W, H, color="#000000", text=None):
    """Procedural frame (black screen / solid colour / simple title card)."""
    rgb = tuple(int(color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    if HAVE_PIL:
        from PIL import ImageDraw, ImageFont
        im = Image.new("RGB", (W, H), rgb)
        if text:
            d = ImageDraw.Draw(im)
            try:
                font = ImageFont.truetype("arial.ttf", max(18, H // 14))
            except OSError:
                font = ImageFont.load_default()
            fg = (0, 0, 0) if sum(rgb) > 382 else (235, 235, 235)
            box = d.textbbox((0, 0), text, font=font)
            d.text(((W - box[2]) // 2, (H - box[3]) // 2), text, fill=fg, font=font)
        im.save(dest, "PNG")
        return
    from PySide6.QtGui import QColor, QImage
    im = QImage(W, H, QImage.Format.Format_RGB888)
    im.fill(QColor(*rgb))
    im.save(str(dest), "PNG")


def stats(path):
    """Mean luminance, std (blank detection) — Pillow only."""
    import numpy as np
    with Image.open(path) as im:
        a = np.asarray(im.convert("RGB"), dtype=np.float32) / 255.0
    lum = a @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    return {"mean": float(lum.mean()), "std": float(lum.std()), "p01": float(np.percentile(lum, 1)),
            "p99": float(np.percentile(lum, 99))}


def exists(p):
    return Path(p).exists()
