from __future__ import annotations

import io
import math
import random
import re
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

from models import CompletedBook

DEFAULT_PALETTES: dict[str, list[str]] = {
    "kids": ["#1E4D7B", "#3A86B8", "#FFD166"],
    "teen": ["#1B1429", "#3B1F47", "#F28482"],
    "adult": ["#102027", "#263238", "#D4AF37"],
    "default": ["#141E30", "#243B55", "#E2B04A"],
}

FONT_CANDIDATES = {
    "bold": [
        "C:/Windows/Fonts/georgiab.ttf",
        "C:/Windows/Fonts/timesbd.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    ],
    "regular": [
        "C:/Windows/Fonts/georgia.ttf",
        "C:/Windows/Fonts/times.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    ],
    "italic": [
        "C:/Windows/Fonts/georgiai.ttf",
        "C:/Windows/Fonts/timesi.ttf",
        "C:/Windows/Fonts/ariali.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
    ],
}


def _load_font(style: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path_str in FONT_CANDIDATES.get(style, FONT_CANDIDATES["regular"]):
        path = Path(path_str)
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _parse_hex_color(value: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    cleaned = (value or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    return fallback


def _blend(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _luminance(rgb: tuple[int, int, int]) -> float:
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255.0


def _resolve_palette(book: CompletedBook) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    palette = book.blueprint.cover_palette or []
    reader_lower = book.target_reader.lower()
    if "kid" in reader_lower or "middle" in reader_lower:
        fb = DEFAULT_PALETTES["kids"]
    elif "teen" in reader_lower or "young" in reader_lower:
        fb = DEFAULT_PALETTES["teen"]
    else:
        fb = DEFAULT_PALETTES["adult"]

    c1 = _parse_hex_color(palette[0] if len(palette) > 0 else fb[0], _parse_hex_color(fb[0], (20, 30, 48)))
    c2 = _parse_hex_color(palette[1] if len(palette) > 1 else fb[1], _parse_hex_color(fb[1], (36, 59, 85)))
    accent = _parse_hex_color(palette[2] if len(palette) > 2 else fb[2], _parse_hex_color(fb[2], (226, 176, 74)))
    return c1, c2, accent


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _fit_title_layout(
    draw: ImageDraw.ImageDraw,
    title: str,
    max_width: int,
    max_height: int,
) -> tuple[ImageFont.ImageFont, list[str], int]:
    for size in range(132, 54, -6):
        font = _load_font("bold", size)
        lines = _wrap_text(draw, title, font, max_width)
        line_h = int(size * 1.22)
        total_h = len(lines) * line_h
        widest = max(
            (draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0])
            for ln in lines
        ) if lines else 0
        if total_h <= max_height and widest <= max_width and len(lines) <= 5:
            return font, lines, line_h
    font = _load_font("bold", 54)
    return font, _wrap_text(draw, title, font, max_width), int(54 * 1.22)


def _draw_motif(
    img: Image.Image,
    motif: str,
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    accent: tuple[int, int, int],
    seed_text: str,
) -> None:
    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    rng = random.Random(seed_text)
    m = (motif or "celestial").strip().lower()

    cx, cy = w // 2, int(h * 0.28)
    ar, ag, ab = accent

    if m == "storybook":
        # Soft atmospheric hills and playful glow
        sun_r = int(w * 0.14)
        od.ellipse((cx - sun_r, cy - sun_r, cx + sun_r, cy + sun_r), fill=(ar, ag, ab, 55))
        od.ellipse((cx - int(sun_r * 0.72), cy - int(sun_r * 0.72), cx + int(sun_r * 0.72), cy + int(sun_r * 0.72)), fill=(ar, ag, ab, 95))
        for i in range(28):
            sx = rng.randint(int(w * 0.1), int(w * 0.9))
            sy = rng.randint(int(h * 0.08), int(h * 0.42))
            sr = rng.randint(3, 8)
            od.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(255, 255, 255, 110))
        # Rolling hills at lower third
        hill_y = int(h * 0.78)
        od.ellipse((-int(w * 0.2), hill_y, int(w * 0.85), int(h * 1.15)), fill=(ar, ag, ab, 32))
        od.ellipse((int(w * 0.2), hill_y + 40, int(w * 1.25), int(h * 1.2)), fill=(255, 255, 255, 22))
    elif m == "botanical":
        # Symmetrical botanical emblem rings and leaves
        for rad in (220, 175, 130):
            od.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=(ar, ag, ab, 90), width=3)
        for angle_deg in range(0, 360, 30):
            ang = math.radians(angle_deg)
            lx = cx + int(math.cos(ang) * 155)
            ly = cy + int(math.sin(ang) * 155)
            od.ellipse((lx - 26, ly - 14, lx + 26, ly + 14), fill=(ar, ag, ab, 65))
        od.ellipse((cx - 48, cy - 48, cx + 48, cy + 48), fill=(ar, ag, ab, 110))
    elif m == "geometric":
        # Art-deco concentric diamonds & diagonal rays
        for scale in (240, 185, 130, 75):
            pts = [(cx, cy - scale), (cx + scale, cy), (cx, cy + scale), (cx - scale, cy)]
            od.polygon(pts, outline=(ar, ag, ab, 125), width=3)
        for dx in range(-400, 401, 80):
            od.line([(cx + dx, int(h * 0.06)), (cx, int(h * 0.45))], fill=(ar, ag, ab, 32), width=2)
    elif m == "horizon":
        # Sun disc + layered atmospheric horizon bands
        sun_r = int(w * 0.13)
        od.ellipse((cx - sun_r, cy - sun_r, cx + sun_r, cy + sun_r), fill=(ar, ag, ab, 95))
        for idx in range(5):
            y_band = int(cy + sun_r * 0.35 + idx * 36)
            band_c = _blend(c2, accent, 0.15 * idx)
            od.rectangle((int(w * 0.14), y_band, int(w * 0.86), y_band + 14), fill=(*band_c, 130))
    elif m == "minimalist":
        # Clean editorial crest
        od.ellipse((cx - 115, cy - 115, cx + 115, cy + 115), outline=(ar, ag, ab, 140), width=4)
        od.ellipse((cx - 88, cy - 88, cx + 88, cy + 88), outline=(ar, ag, ab, 75), width=2)
        od.line([(cx - 180, cy), (cx - 125, cy)], fill=(ar, ag, ab, 140), width=3)
        od.line([(cx + 125, cy), (cx + 180, cy)], fill=(ar, ag, ab, 140), width=3)
    else:
        # Celestial default: orbital rings, crescent/disc, and subtle starfield
        for i in range(65):
            sx = rng.randint(int(w * 0.08), int(w * 0.92))
            sy = rng.randint(int(h * 0.07), int(h * 0.88))
            sr = rng.randint(2, 6)
            alpha = rng.randint(65, 175)
            od.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(255, 255, 255, alpha))
        for rad in (235, 185, 135):
            od.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=(ar, ag, ab, 100), width=3)
        od.ellipse((cx - 72, cy - 72, cx + 72, cy + 72), fill=(ar, ag, ab, 145))
        od.ellipse((cx - 32, cy - 84, cx + 88, cy + 56), fill=(c1[0], c1[1], c1[2], 235))

    composited = Image.alpha_composite(img.convert("RGBA"), overlay)
    img.paste(composited.convert("RGB"))


def generate_cover_png(book: CompletedBook, width: int = 1600, height: int = 2560) -> bytes:
    """Render a high-resolution, publish-ready front book cover as PNG bytes."""
    bp = book.blueprint
    c1, c2, accent = _resolve_palette(book)

    img = Image.new("RGB", (width, height), c1)
    draw = ImageDraw.Draw(img)

    # Smooth vertical atmospheric gradient
    for y in range(height):
        t = y / max(1, height - 1)
        row_color = _blend(c1, c2, t)
        draw.line([(0, y), (width, y)], fill=row_color)

    # Artwork motif
    _draw_motif(img, bp.cover_motif, c1, c2, accent, bp.title)
    draw = ImageDraw.Draw(img)

    # Contrast-safe text colors
    avg_lum = (_luminance(c1) + _luminance(c2)) / 2.0
    text_primary = (22, 26, 34) if avg_lum > 0.62 else (250, 248, 242)
    text_muted = (60, 68, 82) if avg_lum > 0.62 else (218, 222, 232)

    # Outer & inner decorative publishing frame
    pad_outer = int(width * 0.055)
    pad_inner = int(width * 0.072)
    draw.rectangle(
        (pad_outer, pad_outer, width - pad_outer, height - pad_outer),
        outline=accent,
        width=5,
    )
    draw.rectangle(
        (pad_inner, pad_inner, width - pad_inner, height - pad_inner),
        outline=accent,
        width=2,
    )

    content_max_w = int(width * 0.78)
    cx = width // 2

    # Top tagline / genre banner
    tagline = (bp.cover_tagline or f"{bp.genre} • {book.target_reader}").strip().upper()
    tagline_font = _load_font("regular", 34)
    tagline_lines = _wrap_text(draw, tagline, tagline_font, content_max_w)[:2]
    y_cursor = int(height * 0.095)
    for ln in tagline_lines:
        draw.text((cx, y_cursor), ln, font=tagline_font, fill=accent, anchor="mm")
        y_cursor += 46

    # Main Title block (centered in middle band)
    title_font, title_lines, title_line_h = _fit_title_layout(
        draw, bp.title, content_max_w, int(height * 0.28)
    )
    title_block_h = len(title_lines) * title_line_h
    y_title = int(height * 0.52) - (title_block_h // 2)
    for ln in title_lines:
        draw.text((cx, y_title), ln, font=title_font, fill=text_primary, anchor="mm")
        y_title += title_line_h

    # Decorative accent rule
    rule_y = y_title + 26
    draw.line([(cx - 170, rule_y), (cx + 170, rule_y)], fill=accent, width=5)

    # Subtitle
    if bp.subtitle:
        sub_font = _load_font("italic", 46)
        sub_lines = _wrap_text(draw, bp.subtitle, sub_font, content_max_w)[:3]
        y_sub = rule_y + 68
        for ln in sub_lines:
            draw.text((cx, y_sub), ln, font=sub_font, fill=text_muted, anchor="mm")
            y_sub += 60

    # Author & Brand Imprint footer
    author_font = _load_font("bold", 50)
    author_text = book.author_name.upper()
    author_lines = _wrap_text(draw, author_text, author_font, content_max_w)[:2]
    y_author = int(height * 0.855)
    for ln in author_lines:
        draw.text((cx, y_author), ln, font=author_font, fill=text_primary, anchor="mm")
        y_author += 60

    imprint_font = _load_font("regular", 32)
    draw.text(
        (cx, int(height * 0.915)),
        book.brand_name.upper(),
        font=imprint_font,
        fill=accent,
        anchor="mm",
    )

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()
