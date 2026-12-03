"""Zero-dependency procedural 3x3 Pillow JPEG decoy tile generator & challenge engine."""

from __future__ import annotations

import base64
import io
import json
import random
import secrets
import sqlite3
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFilter

from app.config import PROJECT_ROOT
from app.services.security import now_ts

PUZZLE_IMAGES_DIR = PROJECT_ROOT / "images" / "puzzle"

CHALLENGE_TTL_SECONDS = 180

GRID_SIZE = 6
TOTAL_SLOTS = 36
OBJECTS = ["Horse", "Owl", "Bridge", "Grass", "Pathway"]

TARGET_CATEGORIES: Dict[str, str] = {
    "fire_hydrants": "fire hydrants",
    "buses": "buses",
    "crosswalks": "crosswalks",
    "bridges": "bridges",
    "traffic_lights": "traffic lights",
    "stairs": "stairs",
}

DISTRACTOR_TYPES: List[str] = [
    "tree",
    "bicycle",
    "mailbox",
    "cone",
    "streetlamp",
]

PALETTES = [
    ((220, 231, 243), (159, 180, 199)),
    ((230, 236, 232), (168, 184, 175)),
    ((234, 228, 220), (189, 179, 167)),
    ((223, 227, 234), (157, 168, 184)),
]


def _list_puzzle_images() -> List[str]:
    """List real photo filenames available in the puzzle images directory."""
    if not PUZZLE_IMAGES_DIR.is_dir():
        return []
    exts = {".jpg", ".jpeg", ".png"}
    return sorted(p.name for p in PUZZLE_IMAGES_DIR.iterdir() if p.is_file() and p.suffix.lower() in exts)


def create_decoy_challenge(
    conn: sqlite3.Connection,
    actor_ip_hash: str = "",
    ua_hash: str = "",
) -> Tuple[str, str]:
    """Create and persist a fresh image-grid decoy challenge bound to client fingerprint."""
    challenge_id = secrets.token_urlsafe(18)
    object_name = secrets.choice(OBJECTS)
    image_files = _list_puzzle_images()
    image_name = ""
    for candidate in image_files:
        if object_name.lower() in Path(candidate).stem.lower():
            image_name = candidate
            break
    if not image_name and image_files:
        image_name = secrets.choice(image_files)
    instructed_slot = secrets.randbelow(TOTAL_SLOTS)

    tile_map: Dict[str, Dict] = {}
    for slot in range(TOTAL_SLOTS):
        tile_map[str(slot)] = {
            "object": object_name if slot == instructed_slot else "",
            "image": image_name,
            "slot": slot,
            "grid": GRID_SIZE,
        }

    expires_at = now_ts() + CHALLENGE_TTL_SECONDS
    conn.execute(
        """
        INSERT INTO decoy_challenges (
            id, category, prompt_label, tile_map_json, target_slots_json,
            actor_ip_hash, ua_hash, expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            challenge_id,
            object_name,
            f"Select the grid that contains the {object_name}",
            json.dumps(tile_map),
            json.dumps([instructed_slot]),
            actor_ip_hash,
            ua_hash,
            expires_at,
        ),
    )
    conn.execute("DELETE FROM decoy_challenges WHERE expires_at < ?", (now_ts() - 600,))
    return challenge_id, f"Select the grid that contains the {object_name}"


def _draw_scene(draw: ImageDraw.ImageDraw, kind: str, dx: int, dy: int) -> None:
    """Draw distinct urban/roadway shapes onto Pillow canvas."""
    if kind == "fire_hydrants":
        draw.rounded_rectangle([64 + dx, 54 + dy, 96 + dx, 122 + dy], radius=6, fill=(201, 48, 44), outline=(110, 22, 20), width=2)
        draw.chord([60 + dx, 38 + dy, 100 + dx, 70 + dy], 180, 360, fill=(217, 83, 79), outline=(110, 22, 20), width=2)
        draw.ellipse([74 + dx, 31 + dy, 86 + dx, 43 + dy], fill=(158, 30, 27))
        draw.rounded_rectangle([46 + dx, 68 + dy, 64 + dx, 82 + dy], radius=3, fill=(181, 43, 39), outline=(110, 22, 20), width=2)
        draw.rounded_rectangle([96 + dx, 68 + dy, 114 + dx, 82 + dy], radius=3, fill=(181, 43, 39), outline=(110, 22, 20), width=2)
        draw.rectangle([54 + dx, 120 + dy, 106 + dx, 130 + dy], fill=(139, 32, 29))
        draw.ellipse([73 + dx, 68 + dy, 87 + dx, 82 + dy], fill=(230, 230, 230), outline=(110, 22, 20), width=2)
    elif kind == "buses":
        draw.rounded_rectangle([22 + dx, 48 + dy, 138 + dx, 106 + dy], radius=8, fill=(229, 169, 60), outline=(112, 78, 16), width=2)
        for x in (30, 57, 84):
            draw.rounded_rectangle([x + dx, 56 + dy, x + 22 + dx, 78 + dy], radius=3, fill=(58, 95, 125))
        draw.rounded_rectangle([111 + dx, 56 + dy, 130 + dx, 82 + dy], radius=3, fill=(44, 74, 99))
        draw.rectangle([22 + dx, 84 + dy, 138 + dx, 92 + dy], fill=(196, 125, 25))
        for cx in (46, 112):
            draw.ellipse([cx - 11 + dx, 98 + dy, cx + 11 + dx, 120 + dy], fill=(34, 34, 34), outline=(85, 85, 85), width=3)
            draw.ellipse([cx - 4 + dx, 105 + dy, cx + 4 + dx, 113 + dy], fill=(170, 170, 170))
    elif kind == "crosswalks":
        draw.polygon([(10 + dx, 145 + dy), (50 + dx, 70 + dy), (110 + dx, 70 + dy), (150 + dx, 145 + dy)], fill=(79, 86, 97))
        for x1, x2, x3, x4 in ((28, 42, 54, 44), (54, 62, 74, 70), (82, 82, 94, 98), (108, 102, 114, 126)):
            draw.polygon([(x1 + dx, 136 + dy), (x2 + dx, 84 + dy), (x3 + dx, 84 + dy), (x4 + dx, 136 + dy)], fill=(243, 244, 246))
        draw.rectangle([128 + dx, 34 + dy, 134 + dx, 100 + dy], fill=(55, 65, 81))
        draw.polygon([(122 + dx, 34 + dy), (140 + dx, 34 + dy), (131 + dx, 18 + dy)], fill=(37, 99, 235))
    elif kind == "bridges":
        draw.rectangle([0, 106 + dy, 160, 160], fill=(91, 143, 185))
        draw.arc([12 + dx, 42 + dy, 148 + dx, 148 + dy], 180, 360, fill=(75, 85, 99), width=6)
        draw.rectangle([8 + dx, 92 + dy, 152 + dx, 102 + dy], fill=(55, 65, 81))
        for vx in (40, 80, 120):
            draw.line([vx + dx, 58 + dy, vx + dx, 92 + dy], fill=(75, 85, 99), width=3)
        draw.rectangle([24 + dx, 102 + dy, 38 + dx, 134 + dy], fill=(55, 65, 81))
        draw.rectangle([122 + dx, 102 + dy, 136 + dx, 134 + dy], fill=(55, 65, 81))
    elif kind == "traffic_lights":
        draw.rectangle([76 + dx, 94 + dy, 84 + dx, 138 + dy], fill=(55, 65, 81))
        draw.rounded_rectangle([62 + dx, 24 + dy, 98 + dx, 96 + dy], radius=6, fill=(31, 41, 55), outline=(17, 24, 39), width=2)
        draw.ellipse([71 + dx, 31 + dy, 89 + dx, 49 + dy], fill=(239, 68, 68))
        draw.ellipse([71 + dx, 51 + dy, 89 + dx, 69 + dy], fill=(250, 204, 21))
        draw.ellipse([71 + dx, 71 + dy, 89 + dx, 89 + dy], fill=(34, 197, 94))
    elif kind == "stairs":
        for step in range(5):
            y1 = 124 - step * 16 + dy
            x1 = 24 + step * 18 + dx
            draw.rectangle([x1, y1, 140 + dx, y1 + 14], fill=(100 + step * 12, 110 + step * 10, 125 + step * 8), outline=(55, 65, 81), width=2)
        draw.line([24 + dx, 118 + dy, 126 + dx, 46 + dy], fill=(31, 41, 55), width=4)
    elif kind == "tree":
        draw.rectangle([72 + dx, 84 + dy, 88 + dx, 130 + dy], fill=(107, 68, 35))
        draw.ellipse([50 + dx, 34 + dy, 110 + dx, 94 + dy], fill=(63, 125, 76))
        draw.ellipse([42 + dx, 52 + dy, 82 + dx, 92 + dy], fill=(75, 146, 90))
        draw.ellipse([78 + dx, 52 + dy, 118 + dx, 92 + dy], fill=(53, 107, 64))
    elif kind == "bicycle":
        draw.ellipse([26 + dx, 82 + dy, 66 + dx, 122 + dy], outline=(31, 41, 55), width=4)
        draw.ellipse([94 + dx, 82 + dy, 134 + dx, 122 + dy], outline=(31, 41, 55), width=4)
        draw.line([46 + dx, 102 + dy, 74 + dx, 72 + dy, 104 + dx, 72 + dy, 114 + dx, 102 + dy, 74 + dx, 102 + dy, 46 + dx, 102 + dy], fill=(37, 99, 235), width=4)
    elif kind == "mailbox":
        draw.rectangle([74 + dx, 82 + dy, 86 + dx, 132 + dy], fill=(75, 85, 99))
        draw.rounded_rectangle([50 + dx, 44 + dy, 110 + dx, 86 + dy], radius=12, fill=(29, 78, 216), outline=(30, 58, 138), width=2)
        draw.rectangle([58 + dx, 60 + dy, 102 + dx, 68 + dy], fill=(147, 197, 253))
    elif kind == "cone":
        draw.polygon([(80 + dx, 34 + dy), (52 + dx, 120 + dy), (108 + dx, 120 + dy)], fill=(234, 88, 12), outline=(154, 52, 18), width=2)
        draw.polygon([(71 + dx, 62 + dy), (89 + dx, 62 + dy), (94 + dx, 76 + dy), (66 + dx, 76 + dy)], fill=(248, 250, 252))
        draw.rectangle([42 + dx, 118 + dy, 118 + dx, 128 + dy], fill=(194, 65, 12))
    else:  # streetlamp
        draw.rectangle([76 + dx, 42 + dy, 84 + dx, 132 + dy], fill=(55, 65, 81))
        draw.arc([78 + dx, 36 + dy, 120 + dx, 68 + dy], 180, 360, fill=(55, 65, 81), width=4)
        draw.ellipse([102 + dx, 48 + dy, 122 + dx, 60 + dy], fill=(253, 224, 71), outline=(202, 138, 4), width=2)
        draw.rectangle([66 + dx, 128 + dy, 94 + dx, 136 + dy], fill=(31, 41, 55))




def _svg_data_uri_image(path: Path, w: int = 160, h: int = 160) -> str:
    """Encode a real puzzle photo as an SVG-embedded base64 image data URI."""
    with Image.open(path) as im:
        im = im.convert("RGB").resize((w, h))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=86)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _tile_image_data_uri(tile_meta: Dict, slot: int) -> str:
    """Render the grid-cell image data URI for a decoy tile."""
    image_name = str(tile_meta.get("image") or "")
    if not image_name:
        return ""
    path = PUZZLE_IMAGES_DIR / image_name
    if not path.is_file():
        return ""
    with Image.open(path) as im:
        im = im.convert("RGB")
        w, h = im.size
        grid = int(tile_meta.get("grid") or GRID_SIZE) or GRID_SIZE
        s = int(tile_meta.get("slot") or slot)
        row, col = divmod(int(s), grid)
        cell_w, cell_h = w / grid, h / grid
        tile = im.crop((int(col * cell_w), int(row * cell_h), int((col + 1) * cell_w), int((row + 1) * cell_h)))
        tile = tile.resize((160, 160))
        buf = io.BytesIO()
        tile.save(buf, format="JPEG", quality=86)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def render_tile_svg(tile_meta: Dict) -> str:
    """Render a real-photo SVG decoy tile for the grid overlay."""
    image_name = str(tile_meta.get("image") or "")
    if image_name:
        path = PUZZLE_IMAGES_DIR / image_name
        if path.is_file():
            uri = _tile_image_data_uri(tile_meta, int(tile_meta.get("slot") or 0))
            if uri:
                return (
                    f'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="160" viewBox="0 0 160 160">'
                    f'<image href="{uri}" width="160" height="160" preserveAspectRatio="xMidYMid slice" />'
                    f'</svg>'
                )
    # Simple SVG with a rectangle; color based on sky/ground for visual variety.
    sky = tile_meta.get("sky", [220, 231, 243])
    ground = tile_meta.get("ground", [159, 180, 199])
    sky_color = f"rgb({sky[0]},{sky[1]},{sky[2]})"
    ground_color = f"rgb({ground[0]},{ground[1]},{ground[2]})"
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="160" height="160" viewBox="0 0 160 160">
        <rect width="160" height="105" fill="{sky_color}" />
        <rect y="105" width="160" height="55" fill="{ground_color}" />
        <!-- placeholder shape -->
        <text x="80" y="80" font-size="20" text-anchor="middle" fill="black">Tile</text>
    </svg>'''
    return svg
def render_tile_jpeg(tile_meta: Dict) -> bytes:
    """Render anti-fingerprinted 160x160 raster JPEG decoy tile."""
    sky = tuple(tile_meta.get("sky", [220, 231, 243]))
    ground = tuple(tile_meta.get("ground", [159, 180, 199]))
    seed = int(tile_meta.get("seed", 12345))
    dx = int(tile_meta.get("dx", 0))
    dy = int(tile_meta.get("dy", 0))
    kind = str(tile_meta.get("kind", "tree"))
    quality = int(tile_meta.get("quality", 86))

    img = Image.new("RGB", (160, 160), sky)
    draw = ImageDraw.Draw(img)
    # Subtle sky gradient
    for y in range(105):
        tint = int((y / 105.0) * 14)
        draw.line([(0, y), (160, y)], fill=(max(0, sky[0] - tint), max(0, sky[1] - tint), max(0, sky[2] - tint // 2)))
    draw.rectangle([0, 105, 160, 160], fill=ground)
    draw.line([(0, 105), (160, 105)], fill=(max(0, ground[0] - 25), max(0, ground[1] - 25), max(0, ground[2] - 25)))

    _draw_scene(draw, kind, dx, dy)

    # Anti-hash film grain
    rng = random.Random(seed)
    px = img.load()
    for _ in range(180):
        nx = rng.randint(0, 159)
        ny = rng.randint(0, 159)
        delta = rng.randint(-12, 12)
        r, g, b = px[nx, ny]
        px[nx, ny] = (
            max(0, min(255, r + delta)),
            max(0, min(255, g + delta)),
            max(0, min(255, b + delta)),
        )
    if seed % 2 == 0:
        img = img.filter(ImageFilter.GaussianBlur(radius=0.35))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()
    """Render anti-fingerprinted 160x160 raster JPEG decoy tile."""
    sky = tuple(tile_meta.get("sky", [220, 231, 243]))
    ground = tuple(tile_meta.get("ground", [159, 180, 199]))
    seed = int(tile_meta.get("seed", 12345))
    dx = int(tile_meta.get("dx", 0))
    dy = int(tile_meta.get("dy", 0))
    kind = str(tile_meta.get("kind", "tree"))
    quality = int(tile_meta.get("quality", 86))

    img = Image.new("RGB", (160, 160), sky)
    draw = ImageDraw.Draw(img)
    # Subtle sky gradient
    for y in range(105):
        tint = int((y / 105.0) * 14)
        draw.line([(0, y), (160, y)], fill=(max(0, sky[0] - tint), max(0, sky[1] - tint), max(0, sky[2] - tint // 2)))
    draw.rectangle([0, 105, 160, 160], fill=ground)
    draw.line([(0, 105), (160, 105)], fill=(max(0, ground[0] - 25), max(0, ground[1] - 25), max(0, ground[2] - 25)))

    _draw_scene(draw, kind, dx, dy)

    # Anti-hash film grain
    rng = random.Random(seed)
    px = img.load()
    for _ in range(180):
        nx = rng.randint(0, 159)
        ny = rng.randint(0, 159)
        delta = rng.randint(-12, 12)
        r, g, b = px[nx, ny]
        px[nx, ny] = (
            max(0, min(255, r + delta)),
            max(0, min(255, g + delta)),
            max(0, min(255, b + delta)),
        )
    if seed % 2 == 0:
        img = img.filter(ImageFilter.GaussianBlur(radius=0.35))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()
