"""Pillow-based zero-cost image validation, EXIF stripping, and PR customization."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

ALLOWED_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
ASPECT_RATIOS = {
    "1:1": (1, 1),
    "4:5": (4, 5),
    "16:9": (16, 9),
}


def validate_and_strip_image(raw_bytes: bytes, dest_path: Path) -> Tuple[int, int, str, int]:
    """Verify image magic/integrity via Pillow, strip EXIF, and write clean file."""
    if len(raw_bytes) > 20 * 1024 * 1024:
        raise ValueError("Image exceeds 20 MB limit")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_FORMATS:
                raise ValueError(f"Unsupported image format: {fmt or 'unknown'}")
            img.load()
            clean = ImageOps.exif_transpose(img)
            if fmt == "JPEG" and clean.mode not in ("RGB", "L"):
                clean = clean.convert("RGB")
            elif clean.mode not in ("RGB", "RGBA", "L"):
                clean = clean.convert("RGBA")
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            clean.save(dest_path, format=fmt)
            return clean.width, clean.height, ALLOWED_FORMATS[fmt], dest_path.stat().st_size
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Invalid or corrupted image file: {exc}") from exc


def apply_image_recipe(
    original_path: Path,
    edited_path: Path,
    recipe: Dict[str, Any],
) -> Tuple[int, int, int]:
    """Apply crop, aspect ratio preset, brightness/contrast, and PR watermark."""
    with Image.open(original_path) as src:
        img = ImageOps.exif_transpose(src).convert("RGBA")

        # 1. Explicit crop (normalized 0..1 or pixel box)
        crop = recipe.get("crop")
        if isinstance(crop, dict):
            w, h = img.size
            if crop.get("unit") == "ratio":
                x1 = max(0, min(w - 1, int(float(crop.get("x", 0)) * w)))
                y1 = max(0, min(h - 1, int(float(crop.get("y", 0)) * h)))
                cw = max(16, int(float(crop.get("w", 1)) * w))
                ch = max(16, int(float(crop.get("h", 1)) * h))
                x2 = min(w, x1 + cw)
                y2 = min(h, y1 + ch)
            else:
                x1 = max(0, int(crop.get("x", 0)))
                y1 = max(0, int(crop.get("y", 0)))
                x2 = min(w, x1 + max(16, int(crop.get("w", w))))
                y2 = min(h, y1 + max(16, int(crop.get("h", h))))
            if x2 > x1 + 8 and y2 > y1 + 8:
                img = img.crop((x1, y1, x2, y2))

        # 2. Aspect-ratio center-fit preset
        ratio_key = recipe.get("aspect_ratio")
        if ratio_key in ASPECT_RATIOS:
            rw, rh = ASPECT_RATIOS[ratio_key]
            w, h = img.size
            target_ratio = rw / rh
            cur_ratio = w / h
            if abs(cur_ratio - target_ratio) > 0.01:
                if cur_ratio > target_ratio:
                    new_w = max(16, int(h * target_ratio))
                    left = (w - new_w) // 2
                    img = img.crop((left, 0, left + new_w, h))
                else:
                    new_h = max(16, int(w / target_ratio))
                    top = (h - new_h) // 2
                    img = img.crop((0, top, w, top + new_h))

        # 3. Brightness & Contrast adjustments
        brightness = float(recipe.get("brightness", 1.0))
        contrast = float(recipe.get("contrast", 1.0))
        brightness = max(0.2, min(2.0, brightness))
        contrast = max(0.2, min(2.0, contrast))

        rgb = img.convert("RGB")
        if abs(brightness - 1.0) > 0.01:
            rgb = ImageEnhance.Brightness(rgb).enhance(brightness)
        if abs(contrast - 1.0) > 0.01:
            rgb = ImageEnhance.Contrast(rgb).enhance(contrast)
        img = rgb.convert("RGBA")

        # 4. Watermark overlay
        if recipe.get("watermark_enabled"):
            wm_text = str(recipe.get("watermark_text") or "AEGIS-PR // OFFICIAL")[:60]
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            font = ImageFont.load_default()
            bbox = draw.textbbox((0, 0), wm_text, font=font)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            pad_x, pad_y = 14, 8
            margin = max(12, img.width // 40)
            x2 = img.width - margin
            y2 = img.height - margin
            x1 = max(margin, x2 - tw - pad_x * 2)
            y1 = max(margin, y2 - th - pad_y * 2)
            draw.rounded_rectangle([x1, y1, x2, y2], radius=6, fill=(15, 23, 42, 185))
            draw.text((x1 + pad_x, y1 + pad_y), wm_text, fill=(248, 250, 252, 235), font=font)
            img = Image.alpha_composite(img, overlay)

        edited_path.parent.mkdir(parents=True, exist_ok=True)
        out_img = img.convert("RGB") if edited_path.suffix.lower() in (".jpg", ".jpeg") else img
        out_img.save(edited_path, format="PNG" if edited_path.suffix.lower() == ".png" else "JPEG")
        return out_img.width, out_img.height, edited_path.stat().st_size
