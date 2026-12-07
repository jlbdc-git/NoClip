#!/usr/bin/env python3
"""Generate NoClip's production brand assets from one deterministic drawing.

Outputs:
  assets/branding/noclip_icon.png            1024px app icon (transparent corners)
  assets/branding/noclip_icon_{16..256}.png  rendered from a small-size variant
  assets/branding/noclip_logo_dark.png       horizontal lockup for dark surfaces
  assets/branding/noclip_logo_light.png      horizontal lockup for light surfaces
  assets/branding/noclip_splash.png          1280x720 startup artwork
  windows/runner/resources/app_icon.ico      multi-resolution Windows icon

Run from the project root: python tools/generate_brand_assets.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
BRAND = ROOT / "assets" / "branding"
ICO = ROOT / "windows" / "runner" / "resources" / "app_icon.ico"

NAVY = (7, 12, 26, 255)
NAVY_2 = (11, 20, 39, 255)
CYAN = (31, 228, 255)
BLUE = (48, 119, 255)
PURPLE = (155, 77, 255)
WHITE = (247, 251, 255, 255)
MUTED = (169, 199, 232, 255)


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    candidates = [
        Path(r"C:\Windows\Fonts\segoeuib.ttf") if bold else Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\arialbd.ttf") if bold else Path(r"C:\Windows\Fonts\arial.ttf"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return ImageFont.truetype(str(candidate), size)
    return ImageFont.load_default()


def _gradient(size: int) -> Image.Image:
    """Diagonal cyan -> electric blue -> purple gradient with a navy vignette."""
    image = Image.new("RGB", (size, size))
    pixels = image.load()
    for y in range(size):
        for x in range(size):
            t = max(0.0, min(1.0, (x * 0.52 + y * 0.48) / size))
            if t < 0.5:
                k = t / 0.5
                color = tuple(round(CYAN[i] + (BLUE[i] - CYAN[i]) * k) for i in range(3))
            else:
                k = (t - 0.5) / 0.5
                color = tuple(round(BLUE[i] + (PURPLE[i] - BLUE[i]) * k) for i in range(3))
            pixels[x, y] = color
    glow = image.filter(ImageFilter.GaussianBlur(size // 24))
    image = Image.blend(image, glow, 0.28)
    # Deepen the lower-right corner so the white play mark keeps contrast.
    vignette = Image.new("L", (size, size), 0)
    vdraw = ImageDraw.Draw(vignette)
    vdraw.ellipse((-size * 0.55, -size * 0.65, size * 1.45, size * 1.35), fill=255)
    vignette = vignette.filter(ImageFilter.GaussianBlur(size // 8))
    navy = Image.new("RGB", (size, size), NAVY_2[:3])
    return Image.composite(image, navy, vignette)


def _rounded_mask(size: int, radius_ratio: float = 0.215) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=int(size * radius_ratio), fill=255
    )
    return mask


def _play(draw: ImageDraw.ImageDraw, size: int, scale: float, colour) -> None:
    """Play triangle sized to sit inside the film frame at every scale."""
    cx, cy = size / 2, size / 2
    left = cx - 0.112 * size * scale
    tip = cx + 0.160 * size * scale
    half_h = 0.143 * size * scale
    draw.polygon(
        [(round(left), round(cy - half_h)),
         (round(left), round(cy + half_h)),
         (round(tip), round(cy))],
        fill=colour,
    )


def make_icon(size: int = 1024) -> Image.Image:
    """Full mark: gradient tile, film frame with perforations, play, scissor cut."""
    scale = size / 1024.0
    icon = _gradient(size).convert("RGBA")
    icon.putalpha(_rounded_mask(size))
    draw = ImageDraw.Draw(icon)

    # Dark film-frame inset, leaving a clean gradient rim.
    inset = int(150 * scale)
    frame = (inset, int(176 * scale), size - inset, size - int(176 * scale))
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ldraw = ImageDraw.Draw(layer)
    ldraw.rounded_rectangle(
        frame, radius=int(92 * scale), fill=NAVY,
        outline=WHITE, width=max(2, int(26 * scale)),
    )
    # Film perforations on both vertical edges.
    hole_w = int(28 * scale)
    hole_h = int(44 * scale)
    gap = int(38 * scale)
    count = 4
    total = count * hole_h + (count - 1) * gap
    start_y = (size - total) // 2
    for index in range(count):
        y = start_y + index * (hole_h + gap)
        for x in (inset + int(44 * scale), size - inset - int(44 * scale) - hole_w):
            ldraw.rounded_rectangle(
                (x, y, x + hole_w, y + hole_h), radius=max(2, int(9 * scale)),
                fill=(206, 234, 255, 175),
            )

    icon.alpha_composite(layer)

    _play(draw, size, 1.0, WHITE)
    return icon


def make_icon_small(size: int) -> Image.Image:
    """Small-size variant: no frame or perforations, one bold play mark.

    At 16-32 px the detailed mark turns into mush, so the tile and the play
    triangle carry the identity instead of the ornament.
    """
    icon = _gradient(size * 4).resize((size, size), Image.LANCZOS).convert("RGBA")
    icon.putalpha(_rounded_mask(size, 0.24))
    draw = ImageDraw.Draw(icon)
    _play(draw, size, 1.22, WHITE)
    return icon


def make_lockup(dark: bool, height: int = 320) -> Image.Image:
    """Horizontal lockup: mark plus wordmark, no stray rules or underlines."""
    icon_size = int(height * 0.86)
    icon = make_icon(icon_size)
    font = _font(int(height * 0.62), bold=True)
    gap = int(height * 0.17)

    probe = Image.new("RGBA", (10, 10))
    measure = ImageDraw.Draw(probe)
    no_w = measure.textlength("No", font=font)
    clip_w = measure.textlength("Clip", font=font)
    total_w = icon_size + gap + int(no_w + clip_w) + 4

    image = Image.new("RGBA", (total_w, height), (0, 0, 0, 0))
    image.alpha_composite(icon, (0, (height - icon_size) // 2))
    draw = ImageDraw.Draw(image)

    x = icon_size + gap
    no_color = WHITE if dark else (10, 21, 40, 255)
    # Anchor both runs on the same baseline, centred against the mark.
    ascent, descent = font.getmetrics()
    baseline = (height - (ascent + descent)) // 2 + ascent
    draw.text((x, baseline), "No", font=font, fill=no_color, anchor="ls")
    draw.text((x + no_w, baseline), "Clip", font=font, fill=(41, 160, 255, 255),
              anchor="ls")
    return image.crop(image.getbbox())


def make_splash(width: int = 1280, height: int = 720) -> Image.Image:
    """Startup artwork: one lockup, generous margins, no second mark."""
    image = Image.new("RGBA", (width, height), NAVY)
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((width * 0.18, height * 0.10, width * 0.82, height * 0.78),
                  fill=(20, 82, 205, 54))
    gdraw.ellipse((width * 0.46, height * 0.24, width * 0.94, height * 0.90),
                  fill=(96, 48, 210, 42))
    image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(130)))

    logo = make_lockup(True, height=200)
    target_w = int(width * 0.40)
    logo = logo.resize((target_w, int(logo.height * target_w / logo.width)), Image.LANCZOS)
    left = (width - logo.width) // 2
    top = int(height * 0.36) - logo.height // 2
    image.alpha_composite(logo, (left, top))

    tagline = "FIND  •  CLIP  •  SHARE"
    font = _font(26, bold=True)
    tracking = 9
    draw = ImageDraw.Draw(image)
    widths = [draw.textlength(ch, font=font) + tracking for ch in tagline]
    tx = (width - sum(widths) + tracking) // 2
    ty = top + logo.height + 42
    for char, advance in zip(tagline, widths):
        draw.text((tx, ty), char, font=font, fill=MUTED)
        tx += advance
    return image


def _write_ico(path: Path, frames: dict[int, Image.Image]) -> None:
    """Write an ICO whose frames are PNG payloads.

    Pillow's ICO writer resizes one image for every entry, which would defeat
    the point of a simplified small-size mark, so the container is assembled
    here with one PNG per frame.
    """
    import io
    import struct

    payloads = []
    for size in sorted(frames):
        buffer = io.BytesIO()
        frames[size].save(buffer, format="PNG")
        payloads.append((size, buffer.getvalue()))

    header = struct.pack("<HHH", 0, 1, len(payloads))
    directory = b""
    offset = 6 + 16 * len(payloads)
    for size, payload in payloads:
        directory += struct.pack(
            "<BBBBHHII",
            size if size < 256 else 0,
            size if size < 256 else 0,
            0, 0, 1, 32, len(payload), offset,
        )
        offset += len(payload)
    with path.open("wb") as handle:
        handle.write(header + directory + b"".join(p for _, p in payloads))


def main() -> None:
    BRAND.mkdir(parents=True, exist_ok=True)
    ICO.parent.mkdir(parents=True, exist_ok=True)
    master = make_icon(1024)
    master.save(BRAND / "noclip_icon.png")
    for size in (16, 24, 32):
        make_icon_small(size).save(BRAND / f"noclip_icon_{size}.png")
    for size in (48, 64, 128, 256):
        master.resize((size, size), Image.LANCZOS).save(BRAND / f"noclip_icon_{size}.png")
    make_lockup(True).save(BRAND / "noclip_logo_dark.png")
    make_lockup(False).save(BRAND / "noclip_logo_light.png")
    make_splash().save(BRAND / "noclip_splash.png")
    # Multi-resolution ICO; tiny frames use the simplified tile so Explorer and
    # the taskbar show a readable play mark instead of a grey smudge.
    sizes = (16, 24, 32, 48, 64, 128, 256)
    frames = {s: (make_icon_small(s) if s <= 32 else master.resize((s, s), Image.LANCZOS))
              for s in sizes}
    _write_ico(ICO, frames)
    print("wrote brand assets to", BRAND)
    print("wrote Windows icon to", ICO)


if __name__ == "__main__":
    main()
