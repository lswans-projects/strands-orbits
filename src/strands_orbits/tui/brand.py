"""Strands brand tokens for the terminal.

Taken from the Strands Agents design system (DESIGN.md in the HyperFrames project): one green accent on a
near-black or white surface, grays for everything else, no gradients on text, no other accent colors.

- Strands Green #00CC5F is the brand color: the wordmark, prompts, links, success marks.
- Green Bright #00FF77 is used only on the logo mark (the satellite), as in the Strands logo.
- Text is white on dark terminals. Gray 3 #a0a8b0 for secondary text, Gray 4 #777777 for muted text.
- Headings are bold. The only italics are quotes.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import IO

GREEN = (0x00, 0xCC, 0x5F)
GREEN_BRIGHT = (0x00, 0xFF, 0x77)
GRAY_3 = (0xA0, 0xA8, 0xB0)
GRAY_4 = (0x77, 0x77, 0x77)
WHITE = (0xFF, 0xFF, 0xFF)

RESET = "\x1b[0m"


def color_enabled(stream: IO[str] | None = None, env: dict[str, str] | None = None) -> bool:
    """Color only in a real terminal, and never when NO_COLOR is set (https://no-color.org)."""
    env = dict(os.environ) if env is None else env
    stream = stream or sys.stdout
    if env.get("NO_COLOR", "") != "" or env.get("TERM", "") == "dumb":
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def unicode_enabled(stream: IO[str] | None = None) -> bool:
    encoding = (getattr(stream or sys.stdout, "encoding", "") or "").lower().replace("-", "")
    return encoding in {"utf8", "utf"}


def truecolor(env: dict[str, str] | None = None) -> bool:
    env = dict(os.environ) if env is None else env
    return env.get("COLORTERM", "").lower() in {"truecolor", "24bit"}


def _ansi(rgb: tuple[int, int, int], true: bool) -> str:
    r, g, b = rgb
    if true:
        return f"\x1b[38;2;{r};{g};{b}m"
    # 256-color fallback: the nearest cube color for each brand color.
    index = 16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)
    return f"\x1b[38;5;{index}m"


@dataclass(frozen=True)
class Theme:
    """Paints text, or returns it unchanged when color is off."""

    color: bool = False
    true: bool = True

    def paint(self, text: str, rgb: tuple[int, int, int], *, bold: bool = False) -> str:
        if not self.color or not text:
            return text
        return f"{'\x1b[1m' if bold else ''}{_ansi(rgb, self.true)}{text}{RESET}"

    def green(self, text: str, *, bold: bool = False) -> str:
        return self.paint(text, GREEN, bold=bold)

    def bright(self, text: str) -> str:
        return self.paint(text, GREEN_BRIGHT, bold=True)

    def text(self, text: str, *, bold: bool = False) -> str:
        return self.paint(text, WHITE, bold=bold)

    def muted(self, text: str) -> str:
        return self.paint(text, GRAY_3)

    def dim(self, text: str) -> str:
        return self.paint(text, GRAY_4)

    def error(self, text: str) -> str:
        # No new accent colors: an error is bold white and carries a ✗ mark, never red.
        return self.paint(text, WHITE, bold=True)


def theme_for(stream: IO[str] | None = None, env: dict[str, str] | None = None) -> Theme:
    return Theme(color=color_enabled(stream, env), true=truecolor(env))
