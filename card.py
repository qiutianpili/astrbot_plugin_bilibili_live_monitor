"""Render a Bilibili live notification as one eye-catching image.

Pure Pillow, no network: the caller passes the cover / avatar bytes.
Themes only use shapes drawn here (no third-party artwork).
"""

from __future__ import annotations

import io
import math
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

W = 1080
PAD = 48
BAND = 130
BAND_THEMES = {"xiyangyang", "meiyangyang", "huitailang", "xiaoxin"}

FONT_DIRS: list[Path] = []
SYSTEM_FONTS = {
    "black": [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    ],
    "bold": [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    ],
    "medium": [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    ],
}
FONT_FILES = {"black": "NotoSansSC-Black.otf", "bold": "NotoSansSC-Bold.otf", "medium": "NotoSansSC-Medium.otf"}
_font_cache: dict[tuple[str, int], Any] = {}


def _font(weight: str, size: int) -> Any:
    key = (weight, size)
    if key in _font_cache:
        return _font_cache[key]
    candidates = [str(d / FONT_FILES[weight]) for d in FONT_DIRS] + SYSTEM_FONTS[weight]
    font = None
    fake_bold = False
    for path in candidates:
        if Path(path).exists():
            try:
                font = ImageFont.truetype(path, size)
                fake_bold = "Noto" not in path and weight != "medium"
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default(size)
    _font_cache[key] = (font, fake_bold)
    return _font_cache[key]


def has_good_font() -> bool:
    return any((d / FONT_FILES["black"]).exists() for d in FONT_DIRS) or Path(SYSTEM_FONTS["black"][0]).exists()


def _hex(c: str, a: int = 255) -> tuple[int, int, int, int]:
    c = c.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), a)


# ---------------------------------------------------------------- themes
THEMES: dict[str, dict[str, Any]] = {
    "folia": {
        "label": "Folia 深色",
        "bg": ("#1b1b1f", "#2a2a30"), "panel": "#26262b", "text": "#f4f4f5", "sub": "#a1a1aa",
        "accent": "#fb7299", "accent_text": "#ffffff", "off": "#52525b", "line": "#3a3a41", "chip": "#33333a",
    },
    "miku": {
        "label": "初音未来",
        "bg": ("#eafcfa", "#c9f2ec"), "panel": "#ffffff", "text": "#123c3a", "sub": "#4b7a76",
        "accent": "#39c5bb", "accent_text": "#ffffff", "accent2": "#e12885", "off": "#7f9c99", "line": "#b5e7e1", "chip": "#dff7f4",
    },
    "bilibili": {
        "label": "B站粉",
        "bg": ("#ffffff", "#ffeef4"), "panel": "#ffffff", "text": "#18191c", "sub": "#61666d",
        "accent": "#fb7299", "accent_text": "#ffffff", "accent2": "#00aeec", "off": "#9499a0", "line": "#f1d3de", "chip": "#fff1f5",
    },
    "neon": {
        "label": "霓虹夜",
        "bg": ("#0a0e27", "#2b0a3d"), "panel": "#141a3a", "text": "#ffffff", "sub": "#b9c1ff",
        "accent": "#ff3fd1", "accent_text": "#ffffff", "accent2": "#33f0ff", "off": "#5b5f8a", "line": "#2d3366", "chip": "#1d2450",
    },
    "sakura": {
        "label": "樱花",
        "bg": ("#fff7f9", "#ffe1ea"), "panel": "#ffffff", "text": "#4a2530", "sub": "#9a6b78",
        "accent": "#ff7aa2", "accent_text": "#ffffff", "accent2": "#ffc2d4", "off": "#b59aa3", "line": "#ffd3df", "chip": "#fff0f4",
    },
    "xiyangyang": {
        "label": "喜羊羊",
        "bg": ("#bfe8ff", "#e9fbd9"), "panel": "#ffffff", "text": "#173a5e", "sub": "#4f7192",
        "accent": "#2f9be6", "accent_text": "#ffffff", "accent2": "#f6c23e", "off": "#8aa3b8", "line": "#b7dcf2", "chip": "#e8f6ff",
        "tag": "羊羊快乐的一天",
    },
    "meiyangyang": {
        "label": "美羊羊",
        "bg": ("#fff2f8", "#ffd6e8"), "panel": "#ffffff", "text": "#5a2240", "sub": "#a05a7e",
        "accent": "#ff6fae", "accent_text": "#ffffff", "accent2": "#ffb3d4", "off": "#c39aae", "line": "#ffc9df", "chip": "#fff0f7",
        "tag": "美美地开播啦",
    },
    "huitailang": {
        "label": "灰太狼",
        "bg": ("#3b4250", "#1f232b"), "panel": "#2b313c", "text": "#f3f4f6", "sub": "#b3bac6",
        "accent": "#f39a2b", "accent_text": "#1f232b", "accent2": "#ffd36b", "off": "#6b7280", "line": "#4a5263", "chip": "#353c48",
        "tag": "我一定会回来的！",
    },
    "xiaoxin": {
        "label": "蜡笔小新",
        "bg": ("#fff3a8", "#ffe066"), "panel": "#ffffff", "text": "#2b1d12", "sub": "#6e5636",
        "accent": "#e8382f", "accent_text": "#ffffff", "accent2": "#2f6fe0", "off": "#a89870", "line": "#f2cf4a", "chip": "#fff8cc",
        "tag": "动感光波，哔哔！",
    },
}
DEFAULT_THEME = "folia"
STICKER_DIRS: list[Path] = []


def theme_options() -> list[dict[str, str]]:
    return [{"id": k, "label": v["label"]} for k, v in THEMES.items()]


# ---------------------------------------------------------------- helpers
def _gradient(size: tuple[int, int], top: str, bottom: str) -> Image.Image:
    w, h = size
    a, b = _hex(top), _hex(bottom)
    grad = Image.new("RGBA", (1, 256))
    for y in range(256):
        t = y / 255
        grad.putpixel((0, y), tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(4)))
    return grad.resize((w, h), Image.BILINEAR)


def _rounded(im: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, im.size[0] - 1, im.size[1] - 1), radius, fill=255)
    out = im.convert("RGBA")
    out.putalpha(mask)
    return out


def _shadow(canvas: Image.Image, box: tuple[int, int, int, int], radius: int, blur: int = 24, alpha: int = 70) -> None:
    x0, y0, x1, y1 = box
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x0, y0 + blur // 2, x1, y1 + blur // 2), radius, fill=(0, 0, 0, alpha))
    canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(blur)))


def _text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, weight: str, size: int, fill: Any, anchor: str = "la") -> None:
    font, fake = _font(weight, size)
    kw = {"stroke_width": max(1, size // 28), "stroke_fill": fill} if fake else {}
    draw.text(xy, text, font=font, fill=fill, anchor=anchor, **kw)


def _width(text: str, weight: str, size: int) -> float:
    font, _ = _font(weight, size)
    return font.getlength(text)


def _wrap(text: str, weight: str, size: int, max_w: int, max_lines: int) -> list[str]:
    font, _ = _font(weight, size)
    lines: list[str] = []
    cur = ""
    for ch in text:
        if font.getlength(cur + ch) <= max_w:
            cur += ch
            continue
        lines.append(cur)
        cur = ch
        if len(lines) == max_lines:
            break
    else:
        if cur:
            lines.append(cur)
        return lines
    last = lines[-1]
    while last and font.getlength(last + "…") > max_w:
        last = last[:-1]
    lines[-1] = last + "…"
    return lines


def _fit(text: str, weight: str, size: int, max_w: int, min_size: int) -> int:
    while size > min_size and _width(text, weight, size) > max_w:
        size -= 2
    return size


def _load(data: bytes | None) -> Image.Image | None:
    if not data:
        return None
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        return ImageOps.exif_transpose(im).convert("RGBA")
    except Exception:
        return None


def _cover_fit(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    return ImageOps.fit(im, size, Image.LANCZOS, centering=(0.5, 0.4))


def _note(draw: ImageDraw.ImageDraw, x: int, y: int, s: int, fill: Any) -> None:
    """A simple eighth note drawn from shapes."""
    draw.ellipse((x, y + s * 2, x + s * 1.3, y + s * 2.9), fill=fill)
    draw.rectangle((x + s * 1.1, y, x + s * 1.3, y + s * 2.5), fill=fill)
    draw.polygon([(x + s * 1.3, y), (x + s * 2.1, y + s * 0.7), (x + s * 2.1, y + s * 1.2), (x + s * 1.3, y + s * 0.55)], fill=fill)


# ---------------------------------------------------------------- decorations
def _decorate(canvas: Image.Image, theme_id: str, t: dict[str, Any]) -> None:
    w, h = canvas.size
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    if theme_id == "miku":
        # 双马尾配色的斜纹 + 音符 + 01
        for i in range(-4, 14):
            x = w - 420 + i * 46
            d.polygon([(x, 0), (x + 22, 0), (x - 180, 260), (x - 202, 260)], fill=_hex(t["accent"], 40))
        d.rectangle((0, 0, 14, h), fill=_hex(t["accent"]))
        d.rectangle((14, 0, 22, h), fill=_hex(t["accent2"], 200))
        d.rectangle((w - 22, 0, w - 14, h), fill=_hex(t["accent2"], 200))
        d.rectangle((w - 14, 0, w, h), fill=_hex(t["accent"]))
        for (x, y, s, a) in ((w - 150, h - 190, 22, 90), (w - 96, h - 250, 15, 70)):
            _note(d, x, y, s, _hex(t["accent"], a))
    elif theme_id == "bilibili":
        for i in range(7):
            r = 60 + i * 70
            d.ellipse((w - 140 - r, -140 - r, w - 140 + r, -140 + r), outline=_hex(t["accent"], 26), width=3)
        d.rectangle((0, h - 12, w // 2, h), fill=_hex(t["accent"]))
        d.rectangle((w // 2, h - 12, w, h), fill=_hex(t["accent2"]))
    elif theme_id == "neon":
        for x in range(0, w, 60):
            d.line((x, 0, x, h), fill=_hex(t["accent2"], 14), width=1)
        for y in range(0, h, 60):
            d.line((0, y, w, y), fill=_hex(t["accent2"], 14), width=1)
        glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse((-200, h - 420, 400, h + 180), fill=_hex(t["accent"], 70))
        gd.ellipse((w - 380, -220, w + 220, 360), fill=_hex(t["accent2"], 60))
        layer.alpha_composite(glow.filter(ImageFilter.GaussianBlur(120)))
    elif theme_id == "sakura":
        def petal(cx: float, cy: float, r: float, ang: float, a: int) -> None:
            pts = []
            for k in range(40):
                th = k / 40 * 2 * math.pi
                rr = r * (0.55 + 0.45 * abs(math.cos(th))) * (0.82 if 0.9 < th < 2.2 else 1)
                pts.append((cx + rr * math.cos(th + ang) * 0.7, cy + rr * math.sin(th + ang)))
            d.polygon(pts, fill=_hex(t["accent"], a))
        for (cx, cy, r, ang, a) in ((w - 120, 110, 34, .6, 70), (w - 220, 60, 22, 1.4, 55), (90, h - 140, 28, 2.2, 55), (w - 70, h - 220, 18, .2, 45), (180, 70, 16, 1.0, 40)):
            petal(cx, cy, r, ang, a)
    elif theme_id == "xiyangyang":
        # 底部：青草坡 + 白云 + 金铃铛
        band = h - BAND
        for (cx, cy, r) in ((140, band + 30, 34), (190, band + 22, 44), (240, band + 32, 30), (w - 330, band + 26, 30), (w - 290, band + 18, 38)):
            d.ellipse((cx - r, cy - r * .7, cx + r, cy + r * .7), fill=(255, 255, 255, 230))
        d.ellipse((-200, h - 70, w * .7, h + 260), fill=_hex("#7ccf5a", 220))
        d.ellipse((w * .35, h - 52, w + 240, h + 260), fill=_hex("#5dbb45", 230))
        bx, by = w - 110, band + 14
        d.line((bx, by - 10, bx, by + 6), fill=_hex("#c0392b"), width=6)
        d.ellipse((bx - 34, by + 2, bx + 34, by + 70), fill=_hex(t["accent2"]), outline=_hex("#c98a12"), width=4)
        d.line((bx - 24, by + 38, bx + 24, by + 38), fill=_hex("#c98a12"), width=4)
        d.ellipse((bx - 6, by + 46, bx + 6, by + 58), fill=_hex("#8a5a00"))
        d.rectangle((0, 0, w, 10), fill=_hex(t["accent"]))
    elif theme_id == "meiyangyang":
        def bow(cx: float, cy: float, s: float, a: int) -> None:
            d.polygon([(cx, cy), (cx - s, cy - s * .7), (cx - s, cy + s * .7)], fill=_hex(t["accent"], a))
            d.polygon([(cx, cy), (cx + s, cy - s * .7), (cx + s, cy + s * .7)], fill=_hex(t["accent"], a))
            d.ellipse((cx - s * .28, cy - s * .28, cx + s * .28, cy + s * .28), fill=_hex("#e2448d", a))
        def heart(cx: float, cy: float, s: float, a: int) -> None:
            d.ellipse((cx - s, cy - s * .6, cx, cy + s * .4), fill=_hex(t["accent2"], a))
            d.ellipse((cx, cy - s * .6, cx + s, cy + s * .4), fill=_hex(t["accent2"], a))
            d.polygon([(cx - s * .97, cy), (cx + s * .97, cy), (cx, cy + s * 1.1)], fill=_hex(t["accent2"], a))
        band = h - BAND
        bow(w / 2, band + 58, 50, 235)
        for k, x in enumerate(range(90, w - 60, 120)):
            if abs(x - w / 2) < 110:
                continue
            heart(x, band + 52 + (k % 2) * 14, 16 + (k % 3) * 4, 170)
        d.rectangle((0, 0, w, 10), fill=_hex(t["accent"]))
    elif theme_id == "huitailang":
        # 底部：月亮 + 星星 + 平底锅
        band = h - BAND
        d.rectangle((0, band, w, h), fill=_hex("#151920", 160))
        d.ellipse((70, band + 18, 160, band + 108), fill=_hex("#fff1b8", 235))
        d.ellipse((96, band + 10, 184, band + 98), fill=_hex("#151920"))
        for (x, y, r) in ((260, band + 40, 4), (330, band + 80, 3), (430, band + 30, 3), (w - 380, band + 70, 4), (w - 300, band + 30, 3)):
            d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, 210))
        px, py = w - 190, band + 62
        d.ellipse((px - 46, py - 46, px + 46, py + 46), fill=_hex("#0d1015"), outline=_hex("#8a93a3"), width=5)
        d.rounded_rectangle((px + 38, py - 8, px + 130, py + 8), 7, fill=_hex("#8a5a2b"))
        d.rectangle((0, 0, w, 10), fill=_hex(t["accent"]))
    elif theme_id == "xiaoxin":
        # 底部蜡笔涂鸦 + 星星
        import random
        rnd = random.Random(7)
        band = h - BAND
        colors = [t["accent"], t["accent2"], "#33a852", "#ff9f1c"]
        for i, col in enumerate(colors):
            y0 = band + 34 + i * 18
            pts = [(x, y0 + rnd.randint(-6, 6)) for x in range(20, w - 20, 28)]
            d.line(pts, fill=_hex(col, 200), width=10, joint="curve")
        for (cx, cy, r) in ((w - 90, band + 30, 22), (90, band + 104, 16)):
            pts = [(cx + (r if k % 2 == 0 else r * .45) * math.cos(k * math.pi / 5 - math.pi / 2), cy + (r if k % 2 == 0 else r * .45) * math.sin(k * math.pi / 5 - math.pi / 2)) for k in range(10)]
            d.polygon(pts, fill=_hex(t["accent"], 230))
        d.rectangle((0, 0, w, 10), fill=_hex(t["accent"]))
    else:  # folia
        d.rounded_rectangle((PAD, 30, PAD + 64, 36), 3, fill=_hex(t["accent"]))
    canvas.alpha_composite(layer)


def _sticker(theme_id: str) -> Image.Image | None:
    for d in STICKER_DIRS:
        path = d / f"{theme_id}.png"
        if path.exists():
            try:
                im = Image.open(path)
                im.load()
                return im.convert("RGBA")
            except Exception:
                return None
    return None


def sticker_path(theme_id: str) -> Path | None:
    for d in STICKER_DIRS:
        path = d / f"{theme_id}.png"
        if path.exists():
            return path
    return None


# ---------------------------------------------------------------- main render
KIND_LABEL = {"live": "开播啦", "offline": "下播了", "test": "测试推送"}


def render_card(room: dict[str, Any], kind: str, theme_id: str = DEFAULT_THEME, cover: bytes | None = None,
                avatar: bytes | None = None, at_all: bool = False) -> bytes:
    """Return JPEG bytes of the notification card."""
    t = THEMES.get(theme_id) or THEMES[DEFAULT_THEME]
    theme_id = theme_id if theme_id in THEMES else DEFAULT_THEME
    is_live = kind == "live" or (kind == "test" and int(room.get("live_status") or 0) == 1)
    inner = W - PAD * 2

    uname = str(room.get("uname") or "主播")
    title = str(room.get("title") or "未命名直播间")
    area = " · ".join(x for x in [room.get("parent_area_name"), room.get("area_name")] if x)
    live_time = str(room.get("live_time") or "")
    if live_time.startswith("0000"):
        live_time = ""
    title_lines = _wrap(title, "black", 64, inner - 8, 3)

    cover_h = int(inner * 9 / 16)
    head_h = 150
    name_h = 120
    title_h = len(title_lines) * 86
    meta_h = 64 if (area or live_time) else 0
    foot_h = 110 + (BAND if theme_id in BAND_THEMES else 0)
    H = head_h + cover_h + 40 + name_h + title_h + 18 + meta_h + foot_h

    canvas = _gradient((W, H), *t["bg"])
    _decorate(canvas, theme_id, t)
    draw = ImageDraw.Draw(canvas)

    # ---- 顶部状态
    label = KIND_LABEL.get(kind, "直播提醒")
    if kind == "test":
        label = "测试 · " + ("直播中" if is_live else "未开播")
    badge_fill = _hex(t["accent"]) if (is_live or kind == "test") else _hex(t["off"])
    bw = int(_width(label, "black", 48)) + (110 if is_live else 64)
    bx, by = PAD, 52
    draw.rounded_rectangle((bx, by, bx + bw, by + 76), 38, fill=badge_fill)
    tx = bx + 32
    if is_live:
        draw.ellipse((bx + 30, by + 26, bx + 54, by + 50), fill=(255, 255, 255, 255))
        tx = bx + 72
    _text(draw, (tx, by + 38), label, "black", 48, _hex(t["accent_text"]), "lm")
    side_x = bx + bw + 22
    if at_all:
        _text(draw, (side_x, by + 38), "@全体成员", "bold", 36, _hex(t["accent"] if is_live else t["sub"]), "lm")
    elif t.get("tag") and kind != "offline":
        _text(draw, (side_x, by + 38), t["tag"], "bold", 34, _hex(t["accent"] if theme_id != "huitailang" else t["accent2"]), "lm")
    stamp = time.strftime("%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600))  # 北京时间
    _text(draw, (W - PAD, by + 38), stamp, "medium", 32, _hex(t["sub"]), "rm")

    # ---- 封面
    cy = head_h
    box = (PAD, cy, PAD + inner, cy + cover_h)
    _shadow(canvas, box, 32, alpha=90 if theme_id in ("folia", "neon") else 45)
    cov = _load(cover)
    if cov is not None:
        img = _cover_fit(cov, (inner, cover_h))
        if not is_live and kind != "test":
            img = ImageOps.grayscale(img.convert("RGB")).convert("RGBA")
            img.alpha_composite(Image.new("RGBA", img.size, (0, 0, 0, 70)))
    else:
        img = _gradient((inner, cover_h), t["accent"], t.get("accent2", t["off"]))
        ph = ImageDraw.Draw(img)
        f_s = _fit(uname, "black", 120, inner - 120, 60)
        _text(ph, (inner / 2, cover_h / 2), uname, "black", f_s, (255, 255, 255, 235), "mm")
    canvas.alpha_composite(_rounded(img, 32), (PAD, cy))
    if theme_id == "neon":
        draw.rounded_rectangle(box, 32, outline=_hex(t["accent2"], 200), width=4)
    if area:
        aw = int(_width(area, "bold", 30)) + 44
        ax, ay = PAD + 24, cy + cover_h - 24 - 56
        chip = Image.new("RGBA", (aw, 56), (0, 0, 0, 0))
        ImageDraw.Draw(chip).rounded_rectangle((0, 0, aw - 1, 55), 28, fill=(0, 0, 0, 150))
        canvas.alpha_composite(chip, (ax, ay))
        _text(draw, (ax + aw / 2, ay + 28), area, "bold", 30, (255, 255, 255, 255), "mm")

    # ---- 贴图（用户自己放的主题贴图，压在封面右下角）
    sticker = _sticker(theme_id)
    if sticker is not None:
        sw = 260
        st = sticker.copy()
        st.thumbnail((sw, sw), Image.LANCZOS)
        canvas.alpha_composite(st, (W - PAD - st.size[0] + 10, cy + cover_h + 40 - int(st.size[1] * .62)))

    # ---- 主播
    y = cy + cover_h + 40
    av = _load(avatar)
    name_x = PAD
    if av is not None:
        size = 104
        a = _cover_fit(av, (size, size)).convert("RGBA")
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        a.putalpha(mask)
        draw.ellipse((PAD - 5, y - 5, PAD + size + 5, y + size + 5), fill=_hex(t["accent"]))
        canvas.alpha_composite(a, (PAD, y))
        name_x = PAD + size + 26
    n_size = _fit(uname, "black", 64, W - PAD - name_x - 10, 40)
    _text(draw, (name_x, y + 52), uname, "black", n_size, _hex(t["text"]), "lm")
    y += name_h

    # ---- 标题
    for line in title_lines:
        _text(draw, (PAD, y), line, "black", 64, _hex(t["text"]))
        y += 86
    y += 18

    # ---- 分区 / 时间
    if meta_h:
        bits = []
        if live_time and (is_live or kind == "test"):
            bits.append(f"开播 {live_time[5:16]}")
        if area:
            bits.append(area)
        _text(draw, (PAD, y), "  ·  ".join(bits), "medium", 34, _hex(t["sub"]))
        y += meta_h

    # ---- 底部
    draw.line((PAD, y + 10, W - PAD, y + 10), fill=_hex(t["line"]), width=2)
    url = str(room.get("url") or f"https://live.bilibili.com/{room.get('room_id')}")
    _text(draw, (PAD, y + 58), url.replace("https://", ""), "bold", 32, _hex(t["accent"] if theme_id != "folia" else t["text"]), "lm")
    _text(draw, (W - PAD, y + 58), f"房间 {room.get('room_id')}", "medium", 30, _hex(t["sub"]), "rm")

    out = io.BytesIO()
    canvas.convert("RGB").save(out, "JPEG", quality=88, optimize=True, progressive=True)
    return out.getvalue()
