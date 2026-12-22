"""What the person sees: the splash, the session header, and one line per thing the agent does.

Nothing here talks to a model or to AWS. It prints. Color follows the Strands brand (see ``brand.py``) and turns
off for pipes, ``NO_COLOR`` and dumb terminals. The splash animates only in a real terminal and never when
``ORBITS_NO_ANIMATION`` is set, which honors reduced-motion preferences.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import IO, Any

from . import globe
from .brand import Theme, theme_for, unicode_enabled

REST_ANGLE_DEGREES = 35
REST_ANGLE = math.radians(REST_ANGLE_DEGREES)  # where the satellite sits when the splash comes to rest
WORDMARK = "STRANDS ORBITS"


@dataclass(frozen=True)
class Glyphs:
    dot: str = "●"
    ok: str = "✓"
    fail: str = "✗"
    prompt: str = "❯"
    wait: str = "◆"
    rule: str = "─"

    @classmethod
    def ascii(cls) -> Glyphs:
        return cls(dot="*", ok="v", fail="x", prompt=">", wait="+", rule="-")


@dataclass
class SessionInfo:
    """The facts shown under the splash, so a person always knows what this session can do."""

    version: str
    mode: str  # "simulation" or "live Ground Station"
    stations: Sequence[str] = ()
    region: str = ""
    guard: bool = False
    model: str = "Strands default"
    features: Sequence[str] = field(default_factory=tuple)

    def lines(self) -> list[tuple[str, str]]:
        rows = [("mode", self.mode)]
        if self.stations:
            rows.append(("stations", ", ".join(self.stations)))
        if self.region:
            rows.append(("region", self.region))
        rows.append(("guard", "Greenlight on" if self.guard else "off (terminal code only)"))
        rows.append(("model", self.model))
        return rows


class Console:
    def __init__(
        self,
        out: IO[str] | None = None,
        *,
        theme: Theme | None = None,
        utf8: bool | None = None,
        width: int | None = None,
        verbose: bool = False,
    ) -> None:
        self.out = out or sys.stdout
        self.theme = theme or theme_for(self.out)
        self.utf8 = unicode_enabled(self.out) if utf8 is None else utf8
        self.glyphs = Glyphs() if self.utf8 else Glyphs.ascii()
        self.width = width or min(shutil.get_terminal_size((80, 24)).columns, 100)
        self.verbose = verbose
        self._in_text = False

    # ---------------------------------------------------------------------------------------- basics
    def write(self, text: str = "") -> None:
        self.out.write(text + "\n")
        self.out.flush()

    def rule(self) -> None:
        self.write(self.theme.dim(self.glyphs.rule * self.width))

    def note(self, text: str) -> None:
        self._end_text()
        self.write(self.theme.muted(text))

    def error(self, text: str) -> None:
        self._end_text()
        self.write(f"{self.theme.error(self.glyphs.fail)} {self.theme.error(text)}")

    def prompt_text(self) -> str:
        """The input prompt. Escape codes are wrapped so readline counts the width correctly."""
        mark = self.theme.green(self.glyphs.prompt, bold=True)
        return re.sub(r"(\x1b\[[0-9;]*m)", "\x01\\1\x02", f"{mark} ")

    # ---------------------------------------------------------------------------------------- splash
    def splash(self, info: SessionInfo, *, animate: bool | None = None) -> None:
        """The globe, the wordmark and the session facts. Falls back to text on a non-UTF-8 terminal."""
        text = self._header_lines(info)
        if not self.utf8:
            self.write(self.theme.green(WORDMARK, bold=True) + self.theme.dim(f"  v{info.version}"))
            for line in text[1:]:
                self.write(line)
            self.write()
            return
        if animate is None:
            animate = bool(getattr(self.out, "isatty", lambda: False)()) and not os.environ.get("ORBITS_NO_ANIMATION")
        art = globe.render(REST_ANGLE, self.theme)
        height = len(art)
        if animate:
            for frame in range(14):  # about one second: the satellite sweeps in front of the globe, then rests
                angle = math.radians(180 + frame * (REST_ANGLE_DEGREES + 360 - 180) / 13)
                self._draw(globe.render(angle, self.theme), text)
                self.out.write(f"\x1b[{height}A")
                time.sleep(0.07)
        self._draw(art, text)
        self.write()

    def _draw(self, art: list[str], text: list[str]) -> None:
        pad = max((globe.COLS) + 2, max((len(_plain(row)) for row in art), default=0) + 2)
        offset = max(0, (len(art) - len(text)) // 2)
        for index, row in enumerate(art):
            beside = text[index - offset] if 0 <= index - offset < len(text) else ""
            visible = len(_plain(row))
            self.out.write(row + " " * max(0, pad - visible) + beside + ("\x1b[K" if self.theme.color else "") + "\n")
        self.out.flush()

    def _header_lines(self, info: SessionInfo) -> list[str]:
        t = self.theme
        lines = [
            t.green(WORDMARK, bold=True) + t.dim(f"  v{info.version}"),
            t.muted("Satellite tasking for Strands agents"),
            "",
        ]
        for label, value in info.lines():
            lines.append(t.dim(f"{label:<9}") + t.text(value))
        lines += ["", t.muted("A reservation needs a code you type here."), t.muted("The agent cannot approve it.")]
        return lines

    def welcome(self) -> None:
        self.write(self.theme.muted("Ask in plain words, or type ") + self.theme.green("/help") + self.theme.muted("."))
        self.write()

    # ---------------------------------------------------------------------------------------- the agent's work
    def user_turn(self) -> None:
        self._end_text()

    def assistant_chunk(self, text: str) -> None:
        if not text:
            return
        if not self._in_text:
            self.out.write(self.theme.green(self.glyphs.dot) + " ")
            self._in_text = True
        self.out.write(text)
        self.out.flush()

    def _end_text(self) -> None:
        if self._in_text:
            self.out.write("\n")
            self._in_text = False

    def tool_start(self, name: str, args: str) -> None:
        self._end_text()
        self.write(f"{self.theme.green(self.glyphs.dot)} {self.theme.text(name, bold=True)} {self.theme.muted(args)}")

    def tool_end(self, summary: str, ok: bool, seconds: float | None) -> None:
        mark = self.theme.green(self.glyphs.ok) if ok else self.theme.error(self.glyphs.fail)
        took = self.theme.dim(f" ({seconds:.1f}s)") if seconds is not None else ""
        self.write(f"  {mark} {self.theme.text(summary) if ok else self.theme.error(summary)}{took}")

    def waiting_for_person(self) -> None:
        self._end_text()
        self.write(
            f"  {self.theme.green(self.glyphs.wait)} "
            + self.theme.text("Waiting for you.", bold=True)
            + self.theme.muted(" Type the code shown on this terminal to approve. Anything else denies.")
        )

    def detail(self, text: str) -> None:
        """Full tool output, shown only in /verbose."""
        for line in text.splitlines():
            self.write(self.theme.dim("    " + line))

    def end_turn(self) -> None:
        self._end_text()
        self.write()


def _plain(text: str) -> str:
    """Text without color codes, to measure how wide it prints."""
    out, skip = [], False
    for char in text:
        if char == "\x1b":
            skip = True
        elif skip:
            skip = char != "m"
        else:
            out.append(char)
    return "".join(out)


def make_console(out: IO[str] | None = None, **kwargs: Any) -> Console:
    return Console(out, **kwargs)
