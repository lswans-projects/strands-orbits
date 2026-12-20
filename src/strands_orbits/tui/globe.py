"""The splash: a simple globe with one satellite on its orbit, drawn in braille dots.

Pure math, no dependencies. ``render(angle)`` returns text rows. The globe is drawn once; only the satellite
moves, so an animation is just ``render`` at a few angles.
"""

from __future__ import annotations

import math
from collections.abc import Iterator

from .brand import Theme

# A braille cell is 2 dots wide and 4 dots tall. Dot bit values by (column, row).
_BIT = {(0, 0): 0x01, (0, 1): 0x02, (0, 2): 0x04, (1, 0): 0x08, (1, 1): 0x10, (1, 2): 0x20, (0, 3): 0x40, (1, 3): 0x80}

COLS, ROWS = 31, 14  # characters
RADIUS = 20.0  # globe radius in dots
ORBIT = 1.5  # orbit semi-major axis, in globe radii
MINOR = 0.34  # how open the orbit ellipse looks (0 = edge on, 1 = a circle)
LEAN = math.radians(20)  # the orbit leans this far from level
TILT = math.radians(24)  # how far the globe's north pole leans toward the viewer

SATELLITE = "◆"


def _rotate_x(p: tuple[float, float, float], a: float) -> tuple[float, float, float]:
    x, y, z = p
    return x, y * math.cos(a) - z * math.sin(a), y * math.sin(a) + z * math.cos(a)


def _sphere(lat: float, lon: float) -> tuple[float, float, float]:
    la, lo = math.radians(lat), math.radians(lon)
    point = (math.cos(la) * math.sin(lo), math.sin(la), math.cos(la) * math.cos(lo))
    return _rotate_x(point, TILT)


def _orbit(theta: float) -> tuple[float, float, float]:
    """A point on the orbit, in globe radii. z > 0 faces the viewer; the lower half of the ellipse is near."""
    along, across = ORBIT * math.cos(theta), ORBIT * MINOR * math.sin(theta)
    x = along * math.cos(LEAN) - across * math.sin(LEAN)
    y = along * math.sin(LEAN) + across * math.cos(LEAN)
    return x, y, -math.sin(theta)


def _globe_points() -> Iterator[tuple[float, float]]:
    for step in range(0, 360, 2):  # the outline
        a = math.radians(step)
        yield math.cos(a), math.sin(a)
    for lon in (-55, 0, 55):  # three meridians on the side facing us
        for lat10 in range(-900, 901, 15):
            x, y, z = _sphere(lat10 / 10, lon)
            if z > 0:
                yield x, y
    for lat in (-38, 0, 38):  # three parallels
        for lon10 in range(0, 3600, 15):
            x, y, z = _sphere(lat, lon10 / 10)
            if z > 0:
                yield x, y


def _position(x: float, y: float) -> tuple[int, int]:
    """Dot position for globe coordinates, where one unit is the globe radius."""
    return round(COLS + x * RADIUS), round(ROWS * 2 - y * RADIUS)


def _dot(dots: set[tuple[int, int]], x: float, y: float) -> None:
    px, py = _position(x, y)
    if 0 <= px < COLS * 2 and 0 <= py < ROWS * 4:
        dots.add((px, py))


def _behind(x: float, y: float, z: float) -> bool:
    """True when an orbit point is on the far side of the globe and so hidden by it."""
    return z < 0 and x * x + y * y < 1.0


def dots(angle: float = 0.9) -> tuple[set[tuple[int, int]], set[tuple[int, int]], tuple[int, int], bool]:
    """The globe dots, the orbit dots, the satellite's dot, and whether the satellite is visible."""
    globe: set[tuple[int, int]] = set()
    ring: set[tuple[int, int]] = set()
    for x, y in _globe_points():
        _dot(globe, x, y)
    for step in range(1440):  # the orbit, every quarter degree
        x, y, z = _orbit(math.radians(step / 4))
        if _behind(x, y, z):
            continue
        _dot(ring, x, y)
        if z >= 0 and x * x + y * y < 1.0:  # in front of the globe: leave a gap so the ring reads as in front
            px, py = _position(x, y)
            globe -= {(px + dx, py + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
    sx, sy, sz = _orbit(angle)
    return globe, ring, _position(sx, sy), not _behind(sx, sy, sz)


def _cells(points: set[tuple[int, int]]) -> dict[tuple[int, int], int]:
    cells: dict[tuple[int, int], int] = {}
    for px, py in points:
        cell = (px // 2, py // 4)
        cells[cell] = cells.get(cell, 0) | _BIT[(px % 2, py % 4)]
    return cells


def render(angle: float = 0.9, theme: Theme | None = None) -> list[str]:
    """The globe with the satellite at ``angle`` radians along its orbit."""
    theme = theme or Theme()
    globe, ring, (sat_x, sat_y), show_satellite = dots(angle)
    cells = _cells(globe | ring)
    sat_cell = (sat_x // 2, sat_y // 4)
    rows = []
    for row in range(ROWS):
        out = []
        for col in range(COLS):
            here = (col, row)
            if here == sat_cell and show_satellite:
                out.append(theme.bright(SATELLITE))
            elif here in cells:
                out.append(theme.green(chr(0x2800 + cells[here])))
            else:
                out.append(" ")
        rows.append("".join(out).rstrip())
    while rows and not rows[0]:
        rows.pop(0)
    while rows and not rows[-1]:
        rows.pop()
    return rows
