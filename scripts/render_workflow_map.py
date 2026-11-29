"""Render monochrome light/dark E0-E6 Epistemic Investigation Graph PNG and GIF."""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH = 1720
HEIGHT = 680
SCALE = 2
CANVAS_W = WIDTH * SCALE
CANVAS_H = HEIGHT * SCALE

Y_MID = 226
Y_TOP = 136
Y_BOT = 316
Y_ABSTAIN = 454
Y_LOOP = 598

X_ABSTAIN_GATE = 236
X_ABSTAIN_END = 298
X_FORK = 456
X_JOIN_E4 = 712
X_PROMOTE = 646
X_G1 = 788
X_G2 = 1336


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
    rail_idle=205,
    muted=115,
    secondary=82,
    ink=10,
)

DARK = Theme(
    name="dark",
    bg=10,
    surface=23,
    border=42,
    rail_idle=68,
    muted=135,
    secondary=168,
    ink=255,
)


@dataclass(frozen=True)
class CardSpec:
    key: str
    badge: str
    tag: str
    title: str
    sub: str
    micro: str
    cx: int
    cy: int
    w: int
    h: int


CARDS: tuple[CardSpec, ...] = (
    CardSpec(
        "E0",
        "E0",
        "ANSWERABILITY",
        "Scope",
        "Aim, units & rank",
        "check_answerability",
        132,
        Y_MID,
        164,
        88,
    ),
    CardSpec(
        "E1",
        "E1",
        "CUSTODY",
        "Custody & Vault",
        "COUNT-1 · forensics",
        "R0–R6 multi-rep vault",
        344,
        Y_MID,
        172,
        88,
    ),
    CardSpec(
        "E2",
        "E2",
        "TIER 2",
        "Exploratory",
        "Sandboxed discovery",
        "L1 only · no confirmatory p/q",
        589,
        Y_TOP,
        214,
        84,
    ),
    CardSpec(
        "E4",
        "E4",
        "L2 GATE",
        "Benchmark",
        "Frozen criteria & null",
        "PartitionVault · baselines",
        589,
        Y_BOT,
        214,
        84,
    ),
    CardSpec(
        "E5",
        "E5",
        "TIER 1",
        "Confirmatory",
        "Frozen plan_sha256",
        "Calibrated Tier 1 kernels",
        950,
        Y_MID,
        184,
        88,
    ),
    CardSpec(
        "E3",
        "E3",
        "POST-FIT",
        "Falsification",
        "FP-LODO · DEPTH · NULL",
        "AMBIENT · COMP probes",
        1172,
        Y_MID,
        184,
        88,
    ),
    CardSpec(
        "E6",
        "E6",
        "SYNTHESIS",
        "Multi-Aim Synthesis",
        "Joint BH · BY · Holm · stageR",
        "Retraction check · SHA-256 pkg",
        1538,
        Y_MID,
        236,
        88,
    ),
)

SPINE_PTS: list[tuple[float, float]] = [
    (214.0, float(Y_MID)),
    (258.0, float(Y_MID)),
]

FORK_TOP_PTS: list[tuple[float, float]] = [
    (430.0, float(Y_MID)),
    (float(X_FORK), float(Y_MID)),
    (float(X_FORK), float(Y_TOP)),
    (482.0, float(Y_TOP)),
]

FORK_BOT_PTS: list[tuple[float, float]] = [
    (float(X_FORK), float(Y_MID)),
    (float(X_FORK), float(Y_BOT)),
    (482.0, float(Y_BOT)),
]

E4_JOIN_PTS: list[tuple[float, float]] = [
    (696.0, float(Y_BOT)),
    (float(X_JOIN_E4), float(Y_BOT)),
    (float(X_JOIN_E4), float(Y_MID)),
    (float(X_G1 - 26), float(Y_MID)),
]

ABSTAIN_PTS: list[tuple[float, float]] = [
    (float(X_ABSTAIN_GATE), float(Y_MID + 8)),
    (float(X_ABSTAIN_GATE), float(Y_ABSTAIN)),
    (float(X_ABSTAIN_END), float(Y_ABSTAIN)),
]

LOOP_E6_PTS: list[tuple[float, float]] = [
    (1538.0, float(Y_MID + 44)),
    (1538.0, float(Y_LOOP)),
    (132.0, float(Y_LOOP)),
    (132.0, float(Y_MID + 44)),
]

LOOP_E3_PTS: list[tuple[float, float]] = [
    (1172.0, float(Y_MID + 44)),
    (1172.0, float(Y_LOOP)),
]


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
        "card_title": _find_font_face(sans_bold, 18 * SCALE),
        "card_sub": _find_font_face(sans_regular, 12 * SCALE),
        "card_micro": _find_font_face(mono, 10 * SCALE),
        "badge": _find_font_face(mono_bold, 10 * SCALE),
        "eyebrow": _find_font_face(mono_bold, 11 * SCALE),
        "micro": _find_font_face(mono, 10.5 * SCALE),
        "gate_title": _find_font_face(sans_bold, 13 * SCALE),
        "gate_sub": _find_font_face(sans_regular, 11 * SCALE),
        "branch_title": _find_font_face(sans_bold, 17 * SCALE),
        "branch_sub": _find_font_face(sans_regular, 13 * SCALE),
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


def _draw_polyline(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    fill: int,
    width: float,
    frac: float = 1.0,
) -> None:
    total = _polyline_length(points)
    target = max(0.0, min(1.0, frac)) * total
    acc = 0.0
    for (x1, y1), (x2, y2) in pairwise(points):
        seg = math.hypot(x2 - x1, y2 - y1)
        if acc >= target:
            break
        if acc + seg <= target:
            draw.line(
                [(x1 * SCALE, y1 * SCALE), (x2 * SCALE, y2 * SCALE)],
                fill=fill,
                width=round(width * SCALE),
            )
        else:
            local = (target - acc) / seg
            ex = x1 + (x2 - x1) * local
            ey = y1 + (y2 - y1) * local
            draw.line(
                [(x1 * SCALE, y1 * SCALE), (ex * SCALE, ey * SCALE)],
                fill=fill,
                width=round(width * SCALE),
            )
            break
        acc += seg


def _draw_arrow(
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
        pts = [(tx, ty), (tx - s * 1.35, ty - s * 0.72), (tx - s * 1.35, ty + s * 0.72)]
    elif direction == "left":
        pts = [(tx, ty), (tx + s * 1.35, ty - s * 0.72), (tx + s * 1.35, ty + s * 0.72)]
    elif direction == "up":
        pts = [(tx, ty), (tx - s * 0.72, ty + s * 1.35), (tx + s * 0.72, ty + s * 1.35)]
    else:
        pts = [(tx, ty), (tx - s * 0.72, ty - s * 1.35), (tx + s * 0.72, ty - s * 1.35)]
    draw.polygon(pts, fill=fill)


def _draw_header_and_frame(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
) -> None:
    pad = 16 * SCALE
    draw.rounded_rectangle(
        [pad, pad, CANVAS_W - pad, CANVAS_H - pad],
        radius=10 * SCALE,
        fill=theme.bg,
        outline=theme.border,
        width=SCALE,
    )
    draw.text(
        (42 * SCALE, 39 * SCALE),
        "EPISTEMIC INVESTIGATION GRAPH // E0–E6",
        font=fonts["eyebrow"],
        fill=theme.secondary,
        anchor="lm",
    )
    draw.text(
        ((WIDTH - 42) * SCALE, 39 * SCALE),
        "SQLITE WAL LEDGER  ·  3-LAYER CRITIC  ·  SHA-256 RECEIPTS",
        font=fonts["micro"],
        fill=theme.secondary,
        anchor="rm",
    )
    draw.line(
        [(pad, 62 * SCALE), (CANVAS_W - pad, 62 * SCALE)],
        fill=theme.border,
        width=SCALE,
    )


def _draw_base_connectors(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
) -> None:
    c = theme.rail_idle
    # Main horizontal segments
    _draw_polyline(draw, [(214.0, float(Y_MID)), (258.0, float(Y_MID))], c, 1.8)
    _draw_polyline(
        draw, [(430.0, float(Y_MID)), (float(X_G1 - 26), float(Y_MID))], c, 1.8
    )
    _draw_polyline(
        draw, [(float(X_G1 + 26), float(Y_MID)), (858.0, float(Y_MID))], c, 1.8
    )
    _draw_polyline(draw, [(1042.0, float(Y_MID)), (1080.0, float(Y_MID))], c, 1.8)
    _draw_polyline(
        draw, [(1264.0, float(Y_MID)), (float(X_G2 - 26), float(Y_MID))], c, 1.8
    )
    _draw_polyline(
        draw, [(float(X_G2 + 26), float(Y_MID)), (1420.0, float(Y_MID))], c, 1.8
    )

    # E1 -> E2, E1 -> E4, E4 -> G1, E2 -> E4 promote
    _draw_polyline(draw, FORK_TOP_PTS, c, 1.6)
    _draw_polyline(draw, FORK_BOT_PTS, c, 1.6)
    _draw_polyline(draw, E4_JOIN_PTS, c, 1.6)
    _draw_polyline(
        draw,
        [(float(X_PROMOTE), float(Y_TOP + 42)), (float(X_PROMOTE), float(Y_MID - 8))],
        c,
        1.4,
    )
    _draw_polyline(
        draw,
        [(float(X_PROMOTE), float(Y_MID + 8)), (float(X_PROMOTE), float(Y_BOT - 42))],
        c,
        1.4,
    )
    draw.text(
        (float(X_PROMOTE + 8) * SCALE, float(Y_MID - 24) * SCALE),
        "PROMOTE",
        font=fonts["micro"],
        fill=theme.muted,
        anchor="lm",
    )

    # E_ABSTAIN & SQLite WAL invalidation tracks
    _draw_polyline(draw, ABSTAIN_PTS, c, 1.6)
    _draw_polyline(draw, LOOP_E6_PTS, c, 1.6)
    _draw_polyline(draw, LOOP_E3_PTS, c, 1.6)

    # Static directional arrowheads
    for ax, ay, d in (
        (257, Y_MID, "right"),
        (481, Y_TOP, "right"),
        (481, Y_BOT, "right"),
        (X_PROMOTE, Y_BOT - 43, "down"),
        (X_G1 - 27, Y_MID, "right"),
        (857, Y_MID, "right"),
        (1079, Y_MID, "right"),
        (X_G2 - 27, Y_MID, "right"),
        (1419, Y_MID, "right"),
        (X_ABSTAIN_END, Y_ABSTAIN, "right"),
        (760, Y_LOOP, "left"),
        (132, Y_MID + 45, "up"),
    ):
        _draw_arrow(draw, float(ax), float(ay), d, 4.2, theme.muted)


def _draw_active_spine(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    spine_prog: float,
    spine_alpha: float,
) -> None:
    if spine_prog <= 0 or spine_alpha <= 0:
        return
    col = _lerp_int(theme.rail_idle, theme.ink, spine_alpha)
    segs: list[
        tuple[float, float, list[tuple[float, float]], tuple[float, float, str] | None]
    ] = [
        (
            0.0,
            0.08,
            [(214.0, float(Y_MID)), (258.0, float(Y_MID))],
            (257, Y_MID, "right"),
        ),
        (
            0.14,
            0.34,
            [(430.0, float(Y_MID)), (float(X_G1 - 26), float(Y_MID))],
            (X_G1 - 27, Y_MID, "right"),
        ),
        (
            0.36,
            0.44,
            [(float(X_G1 + 26), float(Y_MID)), (858.0, float(Y_MID))],
            (857, Y_MID, "right"),
        ),
        (
            0.54,
            0.62,
            [(1042.0, float(Y_MID)), (1080.0, float(Y_MID))],
            (1079, Y_MID, "right"),
        ),
        (
            0.70,
            0.78,
            [(1264.0, float(Y_MID)), (float(X_G2 - 26), float(Y_MID))],
            (X_G2 - 27, Y_MID, "right"),
        ),
        (
            0.82,
            0.90,
            [(float(X_G2 + 26), float(Y_MID)), (1420.0, float(Y_MID))],
            (1419, Y_MID, "right"),
        ),
    ]
    for s0, s1, pts, arrow in segs:
        if spine_prog > s0:
            local = min(1.0, (spine_prog - s0) / (s1 - s0))
            _draw_polyline(draw, pts, col, 2.8, local)
            if local > 0.95 and arrow is not None:
                _draw_arrow(draw, float(arrow[0]), float(arrow[1]), arrow[2], 4.8, col)
    if spine_prog > 0.14:
        sub = min(1.0, (spine_prog - 0.14) / 0.18)
        _draw_polyline(draw, FORK_TOP_PTS, col, 2.2, sub)
        _draw_polyline(draw, FORK_BOT_PTS, col, 2.2, sub)
        if sub > 0.95:
            _draw_arrow(draw, 481, float(Y_TOP), "right", 4.4, col)
            _draw_arrow(draw, 481, float(Y_BOT), "right", 4.4, col)
    if spine_prog > 0.25:
        _draw_polyline(
            draw, E4_JOIN_PTS, col, 2.2, min(1.0, (spine_prog - 0.25) / 0.12)
        )


def _draw_active_paths(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    *,
    spine_prog: float,
    spine_alpha: float,
    abstain_prog: float,
    abstain_alpha: float,
    loop_prog: float,
    loop_alpha: float,
) -> None:
    _draw_active_spine(draw, theme, spine_prog, spine_alpha)

    if abstain_prog > 0 and abstain_alpha > 0:
        col = _lerp_int(theme.rail_idle, theme.ink, abstain_alpha)
        _draw_polyline(draw, ABSTAIN_PTS, col, 2.8, abstain_prog)
        if abstain_prog > 0.95:
            _draw_arrow(draw, float(X_ABSTAIN_END), float(Y_ABSTAIN), "right", 4.8, col)

    if loop_prog > 0 and loop_alpha > 0:
        col = _lerp_int(theme.rail_idle, theme.ink, loop_alpha)
        _draw_polyline(draw, LOOP_E6_PTS, col, 2.8, loop_prog)
        _draw_polyline(draw, LOOP_E3_PTS, col, 2.4, min(1.0, loop_prog * 3.0))
        if loop_prog > 0.55:
            _draw_arrow(draw, 760, float(Y_LOOP), "left", 4.8, col)
        if loop_prog > 0.96:
            _draw_arrow(draw, 132, float(Y_MID + 45), "up", 4.8, col)


def _draw_card(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    card: CardSpec,
    active: float,
) -> None:
    x0 = (card.cx - card.w * 0.5) * SCALE
    y0 = (card.cy - card.h * 0.5) * SCALE
    x1 = (card.cx + card.w * 0.5) * SCALE
    y1 = (card.cy + card.h * 0.5) * SCALE
    on = active >= 0.5

    draw.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=7 * SCALE,
        fill=theme.surface if on else theme.bg,
        outline=theme.ink if on else theme.border,
        width=round((2.0 if on else 1.2) * SCALE),
    )

    # Top row inside card: code pill left, micro tag right
    bx0 = x0 + 12 * SCALE
    by0 = y0 + 11 * SCALE
    pw, ph = 28 * SCALE, 17 * SCALE
    draw.rounded_rectangle(
        [bx0, by0, bx0 + pw, by0 + ph],
        radius=3.5 * SCALE,
        fill=theme.ink if on else theme.surface,
        outline=theme.ink if on else theme.border,
        width=SCALE,
    )
    draw.text(
        (bx0 + pw * 0.5, by0 + ph * 0.5),
        card.badge,
        font=fonts["badge"],
        fill=theme.bg if on else theme.ink,
        anchor="mm",
    )
    draw.text(
        (x1 - 12 * SCALE, by0 + ph * 0.5),
        card.tag,
        font=fonts["micro"],
        fill=theme.secondary,
        anchor="rm",
    )

    # Title, subtitle, and bottom micro-caption
    draw.text(
        (bx0, y0 + 44 * SCALE),
        card.title,
        font=fonts["card_title"],
        fill=theme.ink if on else theme.secondary,
        anchor="lm",
    )
    draw.text(
        (bx0, y0 + 62 * SCALE),
        card.sub,
        font=fonts["card_sub"],
        fill=theme.secondary,
        anchor="lm",
    )
    draw.text(
        (bx0, y0 + 76 * SCALE),
        card.micro,
        font=fonts["card_micro"],
        fill=theme.muted,
        anchor="lm",
    )


def _draw_gates_and_branches(
    draw: ImageDraw.ImageDraw,
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    *,
    abstain_active: float,
    g1_active: float,
    g2_active: float,
    loop_active: float,
) -> None:
    # Answerability junction dot at (X_ABSTAIN_GATE, Y_MID)
    ab_on = abstain_active >= 0.5
    jr = 7 * SCALE
    jx, jy = X_ABSTAIN_GATE * SCALE, Y_MID * SCALE
    draw.ellipse(
        [jx - jr, jy - jr, jx + jr, jy + jr],
        fill=theme.ink if ab_on else theme.bg,
        outline=theme.ink if ab_on else theme.secondary,
        width=2 * SCALE,
    )

    # Critic Gate diamonds (G1, G2)
    gates = (
        (X_G1, "GATE 1", "Design Critic", "Outcome-blind", g1_active),
        (X_G2, "GATE 2", "Claim Critic", "3-layer release check", g2_active),
    )
    for gx, top_lbl, title_lbl, sub_lbl, act in gates:
        on = act >= 0.5
        cx, cy = gx * SCALE, Y_MID * SCALE
        d = 24 * SCALE
        pts = [(cx, cy - d), (cx + d, cy), (cx, cy + d), (cx - d, cy)]
        draw.polygon(
            pts,
            fill=theme.ink if on else theme.bg,
            outline=theme.ink if on else theme.secondary,
            width=2 * SCALE,
        )
        id_ = 7 * SCALE
        ipts = [(cx, cy - id_), (cx + id_, cy), (cx, cy + id_), (cx - id_, cy)]
        draw.polygon(ipts, fill=theme.bg if on else theme.muted)

        draw.text(
            (cx, (Y_MID - 38) * SCALE),
            top_lbl,
            font=fonts["badge"],
            fill=theme.ink if on else theme.secondary,
            anchor="mm",
        )
        draw.text(
            (cx, (Y_MID + 42) * SCALE),
            title_lbl,
            font=fonts["gate_title"],
            fill=theme.ink if on else theme.secondary,
            anchor="mm",
        )
        draw.text(
            (cx, (Y_MID + 58) * SCALE),
            sub_lbl,
            font=fonts["gate_sub"],
            fill=theme.secondary,
            anchor="mm",
        )

    # E_ABSTAIN terminal & copy
    br_r = 6 * SCALE
    draw.ellipse(
        [
            X_ABSTAIN_END * SCALE - br_r,
            Y_ABSTAIN * SCALE - br_r,
            X_ABSTAIN_END * SCALE + br_r,
            Y_ABSTAIN * SCALE + br_r,
        ],
        fill=theme.ink if ab_on else theme.bg,
        outline=theme.ink if ab_on else theme.muted,
        width=2 * SCALE,
    )
    draw.text(
        (318 * SCALE, (Y_ABSTAIN - 22) * SCALE),
        "E_ABSTAIN // HOLD",
        font=fonts["badge"],
        fill=theme.secondary if ab_on else theme.muted,
        anchor="lm",
    )
    draw.text(
        (318 * SCALE, Y_ABSTAIN * SCALE),
        "Scientific refusal or awaiting info",
        font=fonts["branch_title"],
        fill=theme.ink if ab_on else theme.secondary,
        anchor="lm",
    )
    draw.text(
        (318 * SCALE, (Y_ABSTAIN + 23) * SCALE),
        "Rank-deficient confounding, missing donor replication, or failed COUNT-1",
        font=fonts["branch_sub"],
        fill=theme.secondary,
        anchor="lm",
    )

    # Transitive invalidation feedback copy (centered above Y_LOOP)
    lp_on = loop_active >= 0.5
    draw.text(
        (940 * SCALE, (Y_LOOP - 66) * SCALE),
        "SQLITE WAL // ATOMIC TRANSITIVE INVALIDATION",
        font=fonts["badge"],
        fill=theme.secondary if lp_on else theme.muted,
        anchor="mm",
    )
    draw.text(
        (940 * SCALE, (Y_LOOP - 43) * SCALE),
        "Revise aim (E0) or upstream custody (E1)",
        font=fonts["branch_title"],
        fill=theme.ink if lp_on else theme.secondary,
        anchor="mm",
    )
    draw.text(
        (940 * SCALE, (Y_LOOP - 20) * SCALE),
        "Dependent branches, plans, and downstream claims invalidate atomically",
        font=fonts["branch_sub"],
        fill=theme.secondary,
        anchor="mm",
    )


def _render_frame(
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    *,
    card_states: dict[str, float],
    g1_active: float,
    g2_active: float,
    abstain_active: float,
    spine_prog: float,
    spine_alpha: float,
    abstain_prog: float,
    abstain_alpha: float,
    loop_prog: float,
    loop_alpha: float,
    bead_pos: tuple[float, float] | None,
) -> Image.Image:
    img = Image.new("L", (CANVAS_W, CANVAS_H), theme.bg)
    draw = ImageDraw.Draw(img)

    _draw_header_and_frame(draw, theme, fonts)
    _draw_base_connectors(draw, theme, fonts)
    _draw_active_paths(
        draw,
        theme,
        spine_prog=spine_prog,
        spine_alpha=spine_alpha,
        abstain_prog=abstain_prog,
        abstain_alpha=abstain_alpha,
        loop_prog=loop_prog,
        loop_alpha=loop_alpha,
    )
    for card in CARDS:
        _draw_card(draw, theme, fonts, card, card_states.get(card.key, 0.0))

    _draw_gates_and_branches(
        draw,
        theme,
        fonts,
        abstain_active=abstain_active,
        g1_active=g1_active,
        g2_active=g2_active,
        loop_active=loop_alpha if loop_prog > 0.25 else 0.0,
    )

    if bead_pos is not None:
        bx, by = bead_pos
        ro, ri = 6.5 * SCALE, 3 * SCALE
        draw.ellipse(
            [bx * SCALE - ro, by * SCALE - ro, bx * SCALE + ro, by * SCALE + ro],
            fill=theme.bg,
            outline=theme.ink,
            width=2 * SCALE,
        )
        draw.ellipse(
            [bx * SCALE - ri, by * SCALE - ri, bx * SCALE + ri, by * SCALE + ri],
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


def _spine_card_states(p: float) -> tuple[dict[str, float], float, float]:
    states = {
        "E0": 1.0 if p >= 0.0 else 0.0,
        "E1": 1.0 if p >= 0.08 else 0.0,
        "E2": 1.0 if p >= 0.22 else 0.0,
        "E4": 1.0 if p >= 0.22 else 0.0,
        "E5": 1.0 if p >= 0.44 else 0.0,
        "E3": 1.0 if p >= 0.62 else 0.0,
        "E6": 1.0 if p >= 0.90 else 0.0,
    }
    g1 = 1.0 if p >= 0.34 else 0.0
    g2 = 1.0 if p >= 0.78 else 0.0
    return states, g1, g2


def _append_spine_phase(
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    frames: list[Image.Image],
    durations: list[int],
) -> None:
    for i in range(44):
        p = _ease_in_out(i / 35.0) if i < 36 else 1.0
        bead: tuple[float, float] | None = None
        if i < 36:
            bx = _lerp(132.0, 1538.0, p)
            if not any(abs(bx - c.cx) < c.w * 0.45 for c in CARDS if c.cy == Y_MID):
                bead = (bx, float(Y_MID))
        states, g1, g2 = _spine_card_states(p)
        alpha = 1.0 if i < 39 else _lerp(1.0, 0.35, (i - 38) / 5.0)
        if i >= 39:
            states = {k: 0.0 for k in states}
            g1 = g2 = 0.0
        gray = _render_frame(
            theme,
            fonts,
            card_states=states,
            g1_active=g1,
            g2_active=g2,
            abstain_active=0.0,
            spine_prog=p,
            spine_alpha=alpha,
            abstain_prog=0.0,
            abstain_alpha=0.0,
            loop_prog=0.0,
            loop_alpha=0.0,
            bead_pos=bead,
        )
        frames.append(_grayscale_palette_image(gray))
        durations.append(90 if i == 36 else 55)


def _append_abstain_phase(
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    frames: list[Image.Image],
    durations: list[int],
) -> None:
    for i in range(22):
        ap = _ease_in_out(i / 13.0) if i < 14 else 1.0
        a_alpha = 1.0 if i < 18 else _lerp(1.0, 0.0, (i - 17) / 4.0)
        bead = _point_along_polyline(ABSTAIN_PTS, ap) if i < 14 else None
        active = 1.0 if i < 18 else 0.0
        gray = _render_frame(
            theme,
            fonts,
            card_states={"E0": active},
            g1_active=0.0,
            g2_active=0.0,
            abstain_active=active,
            spine_prog=1.0,
            spine_alpha=0.25,
            abstain_prog=ap,
            abstain_alpha=a_alpha,
            loop_prog=0.0,
            loop_alpha=0.0,
            bead_pos=bead,
        )
        frames.append(_grayscale_palette_image(gray))
        durations.append(90 if i == 14 else 55)


def _append_loop_phase(
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
    frames: list[Image.Image],
    durations: list[int],
) -> None:
    for i in range(26):
        lp = _ease_in_out(i / 15.0) if i < 16 else 1.0
        tail = 0.0 if i < 21 else (i - 20) / 5.0
        l_alpha = 1.0 if i < 21 else _lerp(1.0, 0.0, tail)
        bead = _point_along_polyline(LOOP_E6_PTS, lp) if i < 16 else None
        states = {
            "E0": 1.0 if lp > 0.92 and tail < 0.7 else 0.0,
            "E3": 1.0 if i < 18 else 0.0,
            "E6": 1.0 if i < 18 else 0.0,
        }
        gray = _render_frame(
            theme,
            fonts,
            card_states=states,
            g1_active=0.0,
            g2_active=0.0,
            abstain_active=0.0,
            spine_prog=1.0,
            spine_alpha=_lerp(0.25, 0.0, tail),
            abstain_prog=0.0,
            abstain_alpha=0.0,
            loop_prog=lp,
            loop_alpha=l_alpha,
            bead_pos=bead,
        )
        frames.append(_grayscale_palette_image(gray))
        durations.append(90 if i == 16 else 55)


def _generate_animation_frames(
    theme: Theme,
    fonts: dict[str, ImageFont.FreeTypeFont],
) -> tuple[list[Image.Image], list[int]]:
    """Build 92 seamless frames for E0->E6 spine, E_ABSTAIN, and invalidation loop."""
    frames: list[Image.Image] = []
    durations: list[int] = []
    _append_spine_phase(theme, fonts, frames, durations)
    _append_abstain_phase(theme, fonts, frames, durations)
    _append_loop_phase(theme, fonts, frames, durations)
    return frames, durations


def render_all(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    fonts = _load_fonts()

    variants = (
        (LIGHT, out_dir / "workflow-map.png", out_dir / "workflow-map.gif"),
        (DARK, out_dir / "workflow-map-dark.png", out_dir / "workflow-map-dark.gif"),
    )
    all_on = {c.key: 1.0 for c in CARDS}
    for theme, png_path, gif_path in variants:
        static_gray = _render_frame(
            theme,
            fonts,
            card_states=all_on,
            g1_active=1.0,
            g2_active=1.0,
            abstain_active=1.0,
            spine_prog=1.0,
            spine_alpha=1.0,
            abstain_prog=1.0,
            abstain_alpha=0.75,
            loop_prog=1.0,
            loop_alpha=0.75,
            bead_pos=None,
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
