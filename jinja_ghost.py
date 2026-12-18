"""Jinja's terminal mascot. Orthographic surfaces, two samples per text cell."""

from functools import lru_cache
from math import atan2, cos, pi, sin, sqrt

from rich.style import Style
from rich.text import Text

WORD = (
    "    ▄█████ ▄██ ▄██▄  ██  ▄█████ ▄████▄",
    "       ██  ██  ████  ██     ██ ██  ██",
    "      ██  ██  ██ ▀█▄██     ██ ██████",
    " ██  ██  ██  ██  ████ ██  ██ ██  ██",
    " ▀███▀  ▀▀  ▀▀   ▀██  ▀███▀ ▀▀  ▀▀",
)
ICE = ("#f4ffff", "#bbfaff", "#78e2ff", "#969aff", "#bc83ff")
FIRE = ("#fff1a0", "#ffb044", "#ff663b", "#fe336a", "#bd45a5")


def ember(c):
    l = (0.5 * c[0] + 0.35 * c[1] + 0.15 * c[2]) / 255
    if l < 0.18:
        return (32, 4, 30)
    if l < 0.5:
        return mix((55, 9, 58), (233, 21, 75), (l - 0.18) / 0.32)
    return mix((239, 31, 59), (255, 219, 107), (l - 0.5) * 2.25)


def clamp(x):
    return max(0.0, min(1.0, x))


def mix(a, b, w):
    w = clamp(w)
    return tuple(round(x + (y - x) * w) for x, y in zip(a, b))


def silk(nx, ny, nz, fold):
    light = clamp(-0.60 * nx - 0.64 * ny + 0.46 * nz + fold)
    base = mix((54, 31, 141), (103, 128, 254), light * 1.85)
    base = mix(base, (218, 255, 255), (light - 0.40) * 1.8)
    base = mix(base, (96, 255, 235), clamp(-nx + 0.15) * (1 - nz) ** 1.8)
    base = mix(base, (245, 121, 255), clamp(nx + 0.25) * (1 - nz) ** 2)
    return mix(
        base, (255, 255, 255), clamp(-0.36 * nx - 0.38 * ny + 0.85 * nz) ** 23 * 0.95
    )


def pixel(x, y, t, blink, devil):
    # A rotating scalloped skirt meets the hemispherical crown at y=0.
    yaw = 0.19 * sin(t) - 0.14
    dy = min(0.0, y + 0.05)
    skirt = clamp(y + 0.05)
    radius = 0.80 + 0.075 * skirt
    angle = atan2(x, sqrt(max(0.0, radius * radius - x * x)))
    phase = 9 * angle - 1.6 * sin(t) - 0.45
    radius += 0.07 * skirt * sin(phase)
    depth = radius * radius - x * x - dy * dy
    z = -10.0
    color = None
    if depth > 0 and y < 0.89 + 0.13 * sin(phase):
        z = sqrt(depth)
        color = silk(x / radius, dy / radius, z / radius, 0.21 * skirt * cos(phase))
        color = mix(
            color, (129, 243, 255), clamp((y - 0.53) * 1.45) * (0.6 + 0.4 * sin(phase))
        )
        # Features are drawn in local surface coordinates as the head turns.
        u = abs(x * cos(yaw) - z * sin(yaw))
        v = y + 0.075 - 0.07 * u
        if devil:
            v += 0.42 * (u - 0.31)
        eye = ((u - 0.317) / 0.158) ** 2 + (v / (0.216 * blink)) ** 2
        if eye < 1:
            color = mix((6, 5, 34), (55, 26, 118), clamp(v * 4))
            if (
                blink > 0.6
                and ((u - 0.342) / 0.053) ** 2 + ((v + 0.081) / 0.063) ** 2 < 1
            ):
                color = (241, 255, 255)
            elif v > 0.097 and eye < 0.78:
                color = (42, 234, 255)
        elif ((u - 0.48) / 0.116) ** 2 + ((v - 0.22) / 0.056) ** 2 < 1:
            color = mix(color, (255, 124, 199), 0.85)
        elif u < 0.14 and 0.18 - 3 * u * u < y < 0.304 - 9 * u * u:
            color = (21, 9, 63) if y < 0.257 else (251, 107, 171)
    # Little hands pass in front of the cloak.
    side = 1 if x > 0 else -1
    ax = (abs(x) - 0.833) / 0.223
    ay = (y - 0.33 + 0.095 * sin(t + side * 1.7) + 0.085 * ax) / 0.285
    d = 1 - ax * ax - ay * ay
    if d > 0 and 0.27 + sqrt(d) * 0.32 > z:
        color = silk(ax * side, ay, sqrt(d), 0.06)
    if devil:
        # Crescent horns taper away from the head.
        h = clamp((-y - 0.44) / 0.76)
        taper = 0.225 * (1 - h) ** 0.69
        offset = abs(x) - (0.515 + 0.44 * h - 0.135 * h * h)
        if -0.44 > y > -1.20 and abs(offset) < taper and (color is None or h > 0.19):
            return mix((117, 18, 68), (255, 222, 122), 1 - abs(offset / taper + 0.25))
        if color and 0.18 < abs(x) < 0.47 and -0.18 < y < 0.13 and max(color) < 130:
            return (255, 225, 106)
        return ember(color) if color else None
    # Tilted emissive halo with a moving highlight.
    ring = sqrt(x * x + ((y + 1.105 + 0.145 * x) / 0.245) ** 2)
    if abs(ring - 0.59) < 0.145:
        color = mix((255, 142, 57), (255, 245, 162), 0.65 + 0.4 * cos(5 * x - t))
    return color


def raster(w, h, step, devil=False):
    step %= 16
    t = step * pi / 8
    size = min(w / 2.66, h / 2.90)
    blink = 0.19 if step == 10 else 0.62 if step in (9, 11) else 1
    rows = []
    for j in range(h):
        row = []
        for i in range(w):
            x = (i + 0.5 - w / 2) / size
            y = (j + 0.5 - h / 2) / size - 0.015 + 0.075 * cos(t)
            c = pixel(x, y, t, blink, devil)
            if c is None:
                shadow = (x / 0.82) ** 2 + (
                    ((j + 0.5 - h / 2) / size - 1.19) / 0.118
                ) ** 2
                if shadow < 1:
                    c = mix(
                        (34, 22, 79),
                        (117, 88, 242),
                        (1 - shadow) * (0.74 + 0.16 * cos(t)),
                    )
                for sx, sy, ph in (
                    (-0.99, -0.77, 0),
                    (1.04, -0.51, 2),
                    (-1.12, 0.87, 4),
                    (0.97, -1.12, 1),
                ):
                    dx = abs(x - sx) * size
                    dy = abs(y - sy) * size
                    if min(dx, dy) < 0.54 and max(dx, dy) < 1.3 + 0.95 * cos(t + ph):
                        c = (255, 224, 151) if ph % 2 else (101, 246, 246)
                if devil and c:
                    c = ember(c)
            row.append(c)
        rows.append(row)
    return rows


@lru_cache(maxsize=4096)
def ink(rgb):
    return "#" + bytes(rgb).hex() if rgb else None


@lru_cache(maxsize=64)
def flag(frame, width, height=26, mono=False, devil=False):
    lines = min(18, max(8, height - 9), max(8, (width - 2) // 2))
    w = max(2, min(width - 1, 2 * lines))
    rows = raster(w, 2 * lines, frame, devil)
    text = Text(no_wrap=True, overflow="crop")
    wide = width >= w + 42
    for j in range(lines):
        if j:
            text.append("\n")
        for top, bot in zip(rows[j * 2], rows[j * 2 + 1]):
            if mono and (top or bot):
                lum = sum(sum(c) for c in (top, bot) if c) / (
                    3 * sum(bool(c) for c in (top, bot))
                )
                text.append("·░░▒▒▓▓██"[min(8, int(lum / 28))])
            elif top or bot:
                text.append(
                    "▀" if top else "▄",
                    Style(color=ink(top or bot), bgcolor=ink(bot) if top else None),
                )
            else:
                text.append(" ")
        k = j - (lines - 7) // 2
        if wide and 0 <= k < 5:
            text.append("  " + WORD[k], style=(FIRE if devil else ICE)[k])
        elif wide and k == 6:
            text.append(
                "   ♦   H E L L F I R E" if devil else "   ✦   G H O S T    S H I P",
                style="#ff885b" if devil else "#a5a1d9",
            )
        elif not wide and width >= w + 9 and j == lines // 2:
            text.append("  JINJA", style="bold #ff9955" if devil else "bold #8fffee")
    if not wide and width < w + 9:
        text.append(
            "\n" + "J I N J A".center(w),
            style="bold #ff9955" if devil else "bold #8fffee",
        )
    return text
