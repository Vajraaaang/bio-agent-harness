"""Render crisp monochrome light and dark workflow-map PNG and GIF assets."""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH = 1720
HEIGHT = 480
SCALE = 2
CANVAS_W = WIDTH * SCALE
CANVAS_H = HEIGHT * SCALE

Y_RAIL = 178
Y_BRANCH = 278
Y_LOOP = 414
X_REJOIN = 434
BRANCH_END_X = 596

STATIONS = (
    ("01", "Inspect inputs", "Counts, units & metadata", 178, "circle"),
    ("02", "Check design", "Rank, units & contrast", 519, "diamond"),
    ("03", "Freeze plan", "Inputs, route & digest", 860, "circle"),
    ("04", "Review & run", "Exact plan & runtime", 1201, "circle"),
    ("05", "Review findings", "Readback · verified receipt", 1542, "square"),
)

BRANCH_PTS: list[tuple[float, float]] = [
    (519.0, float(Y_RAIL + 17)),
    (519.0, float(Y_BRANCH)),
    (float(BRANCH_END_X), float(Y_BRANCH)),
]

LOOP_PTS: list[tuple[float, float]] = [
    (1542.0, float(Y_RAIL + 12)),
    (1542.0, float(Y_LOOP)),
    (float(X_REJOIN), float(Y_LOOP)),
    (float(X_REJOIN), float(Y_RAIL + 4)),
]


@dataclass(frozen=True)
class Theme:
    name: str
    bg: int
    surface: int
    border: int
    rail_idle: int
    muted: int
    secondary: int
    ink: int


LIGHT = Theme(
    name="light",
    bg=255,
    surface=245,
    border=212,
    rail_idle=212,
    muted=115,
    secondary=82,
    ink=10,
)

DARK = Theme(
    name="dark",
    bg=10,
    surface=23,
    border=42,
    rail_idle=64,
    muted=135,
    secondary=168,
    ink=255,
)


def _find_font_face(
    candidates: tuple[tuple[str, tuple[str, ...]], ...],
    size: int,
) -> ImageFont.FreeTypeFont:
    for path_str, style_prefs in candidates:
        path = Path(path_str)
        if not path.exists():
            continue
        if path.suffix.lower() == ".ttc":
            for style_pref in style_prefs:
                for idx in range(16):
                    try:
                        font = ImageFont.truetype(str(path), size, index=idx)
                    except OSError:
                        break
                    _, style = font.getname()
                    if style.lower() == style_pref.lower():
                        return font
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    return ImageFont.load_default()


def _load_fonts() -> dict[str, ImageFont.FreeTypeFont]:
    sans_bold = (
        ("/System/Library/Fonts/HelveticaNeue.ttc", ("Bold", "Medium", "Regular")),
        ("/System/Library/Fonts/SFNS.ttf", ("Regular",)),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", ("Bold",)),
    )
    sans_regular = (
        ("/System/Library/Fonts/HelveticaNeue.ttc", ("Regular",)),
        ("/System/Library/Fonts/SFNS.ttf", ("Regular",)),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", ("Book", "Regular")),
    )
    mono = (
        ("/System/Library/Fonts/Menlo.ttc", ("Regular",)),
        ("/System/Library/Fonts/SFNSMono.ttf", ("Light", "Regular")),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", ("Book", "Regular")),
    )
    mono_bold = (
        ("/System/Library/Fonts/Menlo.ttc", ("Bold", "Regular")),
        ("/System/Library/Fonts/SFNSMono.ttf", ("Light", "Regular")),
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            ("Bold", "Regular"),
        ),
    )
    return {
        "title": _find_font_face(sans_bold, 24 * SCALE),
        "subtitle": _find_font_face(sans_regular, 14 * SCALE),
        "branch_title": _find_font_face(sans_bold, 19 * SCALE),
        "branch_subtitle": _find_font_face(sans_regular, 14 * SCALE),
        "eyebrow": _find_font_face(mono_bold, 11 * SCALE),
        "badge": _find_font_face(mono_bold, 11 * SCALE),
        "micro": _find_font_face(mono, 11 * SCALE),
    }


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * max(0.0, min(1.0, t))


def _lerp_int(a: int, b: int, t: float) -> int:
    return round(_lerp(float(a), float(b), t))


def _ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _polyline_length(points: list[tuple[float, float]]) -> float:
    return sum(math.hypot(x2 - x1, y2 - y1) for (x1, y1), (x2, y2) in pairwise(points))


def _point_along_polyline(
    points: list[tuple[float, float]], frac: float
) -> tuple[float, float]:
    total = _polyline_length(points)
    if total <= 0:
        return points[0]
    target = max(0.0, min(1.0, frac)) * total
    acc = 0.0
    for (x1, y1), (x2, y2) in pairwise(points):
        seg = math.hypot(x2 - x1, y2 - y1)
        if acc + seg >= target or seg == 0:
            local = 0.0 if seg == 0 else (target - acc) / seg
            return (x1 + (x2 - x1) * local, y1 + (y2 - y1) * local)
        acc += seg
    return points[-1]


def _draw_polyline_segment(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    frac: float,
    fill: int,
    width: int,
) -> tuple[float, float]:
    total = _polyline_length(points)
    target = max(0.0, min(1.0, frac)) * total
    acc = 0.0
    end_pt = points[0]
    for (x1, y1), (x2, y2) in pairwise(points):
        seg = math.hypot(x2 - x1, y2 - y1)
        if acc >= target:
            break
        if acc + seg <= target:
            draw.line(
                [(x1 * SCALE, y1 * SCALE), (x2 * SCALE, y2 * SCALE)],
                fill=fill,
                width=width * SCALE,
            )
            end_pt = (x2, y2)
        else:
            local = (target - acc) / seg
            ex = x1 + (x2 - x1) * local
            ey = y1 + (y2 - y1) * local
            draw.line(
                [(x1 * SCALE, y1 * SCALE), (ex * SCALE, ey * SCALE)],
                fill=fill,
                width=width * SCALE,
            )
            end_pt = (ex, ey)
            break
        acc += seg
    return end_pt


def _draw_arrow_head(
    draw: ImageDraw.ImageDraw,
    tip_x: float,
    tip_y: float,
    direction: str,
    size: float,
    fill: int,
) -> None:
    tx, ty = tip_x * SCALE, tip_y * SCALE
    s = size * SCALE
    if direction == "right":
        pts = [(tx, ty), (tx - s * 1.3, ty - s * 0.72), (tx - s * 1.3, ty + s * 0.72)]
    elif direction == "left":
        pts = [(tx, ty), (tx + s * 1.3, ty - s * 0.72), (tx + s * 1.3, ty + s * 0.72)]
    elif direction == "up":
        pts = [(tx, ty), (tx - s * 0.72, ty + s * 1.3), (tx + s * 0.72, ty + s * 1.3)]
    else:
        pts = [(tx, ty), (tx - s * 0.72, ty - s * 1.3), (tx + s * 0.72, ty - s * 1.3)]
    draw.polygon(pts, fill=fill)


def _draw_node(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    shape: str,
    theme: Theme,
    active: float,
) -> None:
    cx, cy = x * SCALE, y * SCALE
    stroke_col = _lerp_int(theme.muted, theme.ink, active)
    inner_bg = _lerp_int(theme.bg, theme.ink, active)
    center_col = _lerp_int(theme.muted, theme.bg, active)
    border_w = 2 * SCALE

    if shape == "circle":
        r = 13 * SCALE
        draw.ellipse(
            [cx - r, cy - r, cx + r, cy + r],
            fill=inner_bg,
            outline=stroke_col,
            width=border_w,
        )
        ir = 4 * SCALE
        draw.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], fill=center_col)
    elif shape == "diamond":
        d = 17 * SCALE
        pts = [(cx, cy - d), (cx + d, cy), (cx, cy + d), (cx - d, cy)]
        draw.polygon(pts, fill=inner_bg, outline=stroke_col, width=border_w)
        id_ = 5.5 * SCALE
        ipts = [(cx, cy - id_), (cx + id_, cy), (cx, cy + id_), (cx - id_, cy)]
        draw.polygon(ipts, fill=center_col)
    elif shape == "square":
        h = 12 * SCALE
        draw.rounded_rectangle(
            [cx - h, cy - h, cx + h, cy + h],
            radius=3 * SCALE,
            fill=inner_bg,
            outline=stroke_col,
            width=border_w,
        )
        ih = 4 * SCALE
        draw.rectangle([cx - ih, cy - ih, cx + ih, cy + ih], fill=center_col)


def _draw_chrome_and_base_rails(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    static_mode: bool,
) -> None:
    pad = 16 * SCALE
    draw.rounded_rectangle(
        [pad, pad, CANVAS_W - pad, CANVAS_H - pad],
        radius=10 * SCALE,
        fill=theme.bg,
        outline=theme.border,
        width=SCALE,
    )
    header_y = 40 * SCALE
    draw.text(
        (48 * SCALE, header_y),
        "REVIEWED WORKFLOW // E0–E6",
        font=fonts["eyebrow"],
        fill=theme.secondary,
        anchor="lm",
    )
    draw.text(
        ((WIDTH - 48) * SCALE, header_y),
        "SHA-256 RECEIPTS  ·  LOCAL CUSTODY",
        font=fonts["micro"],
        fill=theme.secondary,
        anchor="rm",
    )
    draw.line(
        [(pad, 64 * SCALE), (CANVAS_W - pad, 64 * SCALE)],
        fill=theme.border,
        width=SCALE,
    )

    rail_x0, rail_x1 = STATIONS[0][3], STATIONS[-1][3]
    draw.line(
        [(rail_x0 * SCALE, Y_RAIL * SCALE), (rail_x1 * SCALE, Y_RAIL * SCALE)],
        fill=theme.rail_idle,
        width=2 * SCALE,
    )
    for pts in (BRANCH_PTS, LOOP_PTS):
        for (x1, y1), (x2, y2) in pairwise(pts):
            draw.line(
                [(x1 * SCALE, y1 * SCALE), (x2 * SCALE, y2 * SCALE)],
                fill=theme.rail_idle,
                width=2 * SCALE,
            )

    arrow_base = theme.secondary if static_mode else theme.muted
    for idx in range(4):
        mid_x = (STATIONS[idx][3] + STATIONS[idx + 1][3]) * 0.5
        _draw_arrow_head(draw, mid_x + 4, Y_RAIL, "right", 4.5, arrow_base)
    _draw_arrow_head(draw, 988 - 4, Y_LOOP, "left", 4.5, arrow_base)
    _draw_arrow_head(draw, X_REJOIN, Y_RAIL + 7, "up", 4.5, arrow_base)


def _draw_active_rails(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    *,
    primary_prog: float,
    primary_alpha: float,
    branch_prog: float,
    branch_alpha: float,
    loop_prog: float,
    loop_alpha: float,
) -> None:
    rail_x0, rail_x1 = float(STATIONS[0][3]), float(STATIONS[-1][3])
    if primary_prog > 0 and primary_alpha > 0:
        col = _lerp_int(theme.rail_idle, theme.ink, primary_alpha)
        end_x = _lerp(rail_x0, rail_x1, primary_prog)
        draw.line(
            [(rail_x0 * SCALE, Y_RAIL * SCALE), (end_x * SCALE, Y_RAIL * SCALE)],
            fill=col,
            width=3 * SCALE,
        )
        for idx in range(4):
            mid_x = (STATIONS[idx][3] + STATIONS[idx + 1][3]) * 0.5
            if end_x >= mid_x + 4:
                _draw_arrow_head(draw, mid_x + 4, Y_RAIL, "right", 5.0, col)

    if branch_prog > 0 and branch_alpha > 0:
        col = _lerp_int(theme.rail_idle, theme.ink, branch_alpha)
        _draw_polyline_segment(draw, BRANCH_PTS, branch_prog, col, 3)

    if loop_prog > 0 and loop_alpha > 0:
        col = _lerp_int(theme.rail_idle, theme.ink, loop_alpha)
        _draw_polyline_segment(draw, LOOP_PTS, loop_prog, col, 3)
        if loop_prog > 0.45:
            _draw_arrow_head(draw, 988 - 4, Y_LOOP, "left", 5.0, col)
        if loop_prog > 0.96:
            _draw_arrow_head(draw, X_REJOIN, Y_RAIL + 7, "up", 5.0, col)

    rejoin_col = _lerp_int(
        theme.secondary, theme.ink, loop_alpha if loop_prog > 0.96 else 0.0
    )
    rj_r = 4 * SCALE
    draw.ellipse(
        [
            X_REJOIN * SCALE - rj_r,
            Y_RAIL * SCALE - rj_r,
            X_REJOIN * SCALE + rj_r,
            Y_RAIL * SCALE + rj_r,
        ],
        fill=theme.bg,
        outline=rejoin_col,
        width=2 * SCALE,
    )


def _draw_stations_and_branches(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    *,
    node_states: list[float],
    branch_active: float,
    loop_active: float,
) -> None:
    for (num, title, subtitle, x, shape), active in zip(
        STATIONS, node_states, strict=True
    ):
        pill_w, pill_h, pill_cy = 18 * SCALE, 11 * SCALE, 96 * SCALE
        pill_on = active >= 0.5
        draw.rounded_rectangle(
            [
                x * SCALE - pill_w,
                pill_cy - pill_h,
                x * SCALE + pill_w,
                pill_cy + pill_h,
            ],
            radius=4 * SCALE,
            fill=theme.ink if pill_on else theme.surface,
            outline=theme.ink if pill_on else theme.border,
            width=SCALE,
        )
        draw.text(
            (x * SCALE, pill_cy),
            num,
            font=fonts["badge"],
            fill=theme.bg if pill_on else theme.ink,
            anchor="mm",
        )
        draw.text(
            (x * SCALE, 124 * SCALE),
            title,
            font=fonts["title"],
            fill=theme.ink if pill_on else theme.secondary,
            anchor="mm",
        )
        draw.text(
            (x * SCALE, 149 * SCALE),
            subtitle,
            font=fonts["subtitle"],
            fill=theme.secondary,
            anchor="mm",
        )
        _draw_node(draw, x, Y_RAIL, shape, theme, active)

    br_on = branch_active >= 0.5
    br_r = 6 * SCALE
    draw.ellipse(
        [
            BRANCH_END_X * SCALE - br_r,
            Y_BRANCH * SCALE - br_r,
            BRANCH_END_X * SCALE + br_r,
            Y_BRANCH * SCALE + br_r,
        ],
        fill=_lerp_int(theme.bg, theme.ink, branch_active),
        outline=_lerp_int(theme.muted, theme.ink, branch_active),
        width=2 * SCALE,
    )
    draw.text(
        (618 * SCALE, 255 * SCALE),
        "E_ABSTAIN // HOLD",
        font=fonts["badge"],
        fill=theme.secondary if br_on else theme.muted,
        anchor="lm",
    )
    draw.text(
        (618 * SCALE, 278 * SCALE),
        "Request evidence or refuse fit",
        font=fonts["branch_title"],
        fill=theme.ink if br_on else theme.secondary,
        anchor="lm",
    )
    draw.text(
        (618 * SCALE, 302 * SCALE),
        "Missing evidence, donor replication, or non-estimable contrast",
        font=fonts["branch_subtitle"],
        fill=theme.secondary,
        anchor="lm",
    )

    lp_on = loop_active >= 0.5
    draw.text(
        (988 * SCALE, 344 * SCALE),
        "LOOP // REVISION",
        font=fonts["badge"],
        fill=theme.secondary if lp_on else theme.muted,
        anchor="mm",
    )
    draw.text(
        (988 * SCALE, 367 * SCALE),
        "Revise aim or plan",
        font=fonts["branch_title"],
        fill=theme.ink if lp_on else theme.secondary,
        anchor="mm",
    )
    draw.text(
        (988 * SCALE, 391 * SCALE),
        "Recheck design, freeze a new plan, and review it",
        font=fonts["branch_subtitle"],
        fill=theme.secondary,
        anchor="mm",
    )


def _render_frame(
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    *,
    primary_prog: float,
    primary_alpha: float,
    branch_prog: float,
    branch_alpha: float,
    loop_prog: float,
    loop_alpha: float,
    node_states: list[float],
    bead_pos: tuple[float, float] | None,
    static_mode: bool = False,
) -> Image.Image:
    img = Image.new("L", (CANVAS_W, CANVAS_H), theme.bg)
    draw = ImageDraw.Draw(img)

    _draw_chrome_and_base_rails(draw, theme, fonts, static_mode)
    _draw_active_rails(
        draw,
        theme,
        primary_prog=primary_prog,
        primary_alpha=primary_alpha,
        branch_prog=branch_prog,
        branch_alpha=branch_alpha,
        loop_prog=loop_prog,
        loop_alpha=loop_alpha,
    )
    branch_active = (
        0.65 if static_mode else (branch_alpha if branch_prog > 0.9 else 0.0)
    )
    loop_active = 0.65 if static_mode else (loop_alpha if loop_prog > 0.25 else 0.0)
    _draw_stations_and_branches(
        draw,
        theme,
        fonts,
        node_states=node_states,
        branch_active=branch_active,
        loop_active=loop_active,
    )

    if bead_pos is not None:
        bx, by = bead_pos
        outer_r, inner_r = 7 * SCALE, 3.5 * SCALE
        draw.ellipse(
            [
                bx * SCALE - outer_r,
                by * SCALE - outer_r,
                bx * SCALE + outer_r,
                by * SCALE + outer_r,
            ],
            fill=theme.bg,
            outline=theme.ink,
            width=2 * SCALE,
        )
        draw.ellipse(
            [
                bx * SCALE - inner_r,
                by * SCALE - inner_r,
                bx * SCALE + inner_r,
                by * SCALE + inner_r,
            ],
            fill=theme.ink,
        )

    return img.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def _grayscale_palette_image(gray_img: Image.Image) -> Image.Image:
    """Quantize a grayscale image to a strict 32-level R=G=B palette (no chroma)."""
    levels = 32
    palette: list[int] = []
    for i in range(levels):
        v = round(i * 255 / (levels - 1))
        palette.extend((v, v, v))
    palette.extend([0] * (768 - len(palette)))

    lut = [round(px * (levels - 1) / 255) for px in range(256)]
    indexed = gray_img.point(lut, mode="L")
    out = Image.frombytes("P", indexed.size, indexed.tobytes())
    out.putpalette(palette)
    return out


def _generate_animation_frames(
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
) -> tuple[list[Image.Image], list[int]]:
    """Build 96 seamless frames for primary run, refusal branch, and loop."""
    frames: list[Image.Image] = []
    durations: list[int] = []

    rail_x0 = float(STATIONS[0][3])
    rail_x1 = float(STATIONS[-1][3])

    # Phase 1: 0..43 (44 frames) — primary path 01 -> 05 + hold
    for i in range(44):
        if i < 34:
            p = _ease_in_out(i / 33.0)
            bead_x = _lerp(rail_x0, rail_x1, p)
            bead = (bead_x, float(Y_RAIL))
        else:
            p = 1.0
            bead = None
        cur_x = _lerp(rail_x0, rail_x1, p)
        nodes = [
            1.0
            if cur_x >= sx - 6
            else max(0.0, 1.0 - (sx - cur_x) / 90.0)
            if cur_x >= sx - 90
            else 0.0
            for _, _, _, sx, _ in STATIONS
        ]
        if i >= 38:
            fade = (i - 37) / 6.0
            alpha = _lerp(1.0, 0.35, fade)
            nodes = [_lerp(n, 0.25, fade) for n in nodes]
        else:
            alpha = 1.0
        gray = _render_frame(
            theme,
            fonts,
            primary_prog=p,
            primary_alpha=alpha,
            branch_prog=0.0,
            branch_alpha=0.0,
            loop_prog=0.0,
            loop_alpha=0.0,
            node_states=nodes,
            bead_pos=bead,
        )
        frames.append(_grayscale_palette_image(gray))
        durations.append(75 if i == 34 else 55)

    # Phase 2: 44..67 (24 frames) — refusal branch from 02 Check design
    for i in range(24):
        if i < 15:
            bp = _ease_in_out(i / 14.0)
            b_alpha = 1.0
            bead = _point_along_polyline(BRANCH_PTS, bp)
        elif i < 19:
            bp = 1.0
            b_alpha = 1.0
            bead = None
        else:
            bp = 1.0
            b_alpha = _lerp(1.0, 0.0, (i - 18) / 5.0)
            bead = None
        diamond_active = 1.0 if i < 19 else _lerp(1.0, 0.15, (i - 18) / 5.0)
        nodes = [0.2, diamond_active, 0.2, 0.2, 0.2]
        gray = _render_frame(
            theme,
            fonts,
            primary_prog=1.0,
            primary_alpha=0.35,
            branch_prog=bp,
            branch_alpha=b_alpha,
            loop_prog=0.0,
            loop_alpha=0.0,
            node_states=nodes,
            bead_pos=bead,
        )
        frames.append(_grayscale_palette_image(gray))
        durations.append(80 if i == 15 else 55)

    # Phase 3: 68..95 (28 frames) — revision loop 05 -> 02 and clean reset
    for i in range(28):
        if i < 18:
            lp = _ease_in_out(i / 17.0)
            l_alpha = 1.0
            bead = _point_along_polyline(LOOP_PTS, lp)
            fade_tail = 0.0
        elif i < 22:
            lp = 1.0
            l_alpha = 1.0
            bead = None
            fade_tail = 0.0
        else:
            lp = 1.0
            fade_tail = (i - 21) / 6.0
            l_alpha = _lerp(1.0, 0.0, fade_tail)
            bead = None
        n2 = 1.0 if lp > 0.92 else 0.15
        n5 = 0.85 if i < 18 else _lerp(0.85, 0.0, fade_tail)
        nodes = [
            _lerp(0.2, 0.8 if fade_tail > 0.4 else 0.0, fade_tail),
            _lerp(n2, 0.0, fade_tail),
            _lerp(0.2, 0.0, fade_tail),
            _lerp(0.2, 0.0, fade_tail),
            n5,
        ]
        p_alpha = _lerp(0.35, 0.0, fade_tail)
        gray = _render_frame(
            theme,
            fonts,
            primary_prog=1.0,
            primary_alpha=p_alpha,
            branch_prog=0.0,
            branch_alpha=0.0,
            loop_prog=lp,
            loop_alpha=l_alpha,
            node_states=nodes,
            bead_pos=bead,
        )
        frames.append(_grayscale_palette_image(gray))
        durations.append(75 if i == 18 else 55)

    return frames, durations


def render_all(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    fonts = _load_fonts()

    variants = (
        (LIGHT, out_dir / "workflow-map.png", out_dir / "workflow-map.gif"),
        (DARK, out_dir / "workflow-map-dark.png", out_dir / "workflow-map-dark.gif"),
    )
    for theme, png_path, gif_path in variants:
        static_gray = _render_frame(
            theme,
            fonts,
            primary_prog=1.0,
            primary_alpha=1.0,
            branch_prog=1.0,
            branch_alpha=0.55,
            loop_prog=1.0,
            loop_alpha=0.55,
            node_states=[1.0, 1.0, 1.0, 1.0, 1.0],
            bead_pos=None,
            static_mode=True,
        )
        static_gray.convert("RGB").save(png_path, format="PNG", optimize=True)

        gif_frames, durations = _generate_animation_frames(theme, fonts)
        gif_frames[0].save(
            gif_path,
            format="GIF",
            save_all=True,
            append_images=gif_frames[1:],
            duration=durations,
            loop=0,
            optimize=True,
        )


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    out_dir = repo_root / "docs" / "assets"
    render_all(out_dir)
    for name in (
        "workflow-map.png",
        "workflow-map.gif",
        "workflow-map-dark.png",
        "workflow-map-dark.gif",
    ):
        path = out_dir / name
        print(f"Wrote {path.relative_to(repo_root)} ({path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
