"""Fixed static allowlist for the dashboard UI: the only dashboard module that reads files."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any

Handler = Callable[[Any], tuple[int, Any]]
"""Route handler: takes the decoded JSON body (``None`` if empty), returns ``(status, json_value)``."""

STATIC_ROUTES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
}


@dataclass(frozen=True)
class StaticFile:
    body: bytes
    content_type: str


def static_routes(directory: Path) -> dict[tuple[str, str], Handler]:
    """GET handlers for exactly the ``STATIC_ROUTES`` paths, reading fixed file names under ``directory``."""

    def handler(name: str, content_type: str) -> Handler:
        def serve(_: Any) -> tuple[int, Any]:
            root = directory.resolve()
            target = (root / name).resolve()
            if not target.is_relative_to(root):
                return HTTPStatus.FORBIDDEN, {"error": HTTPStatus.FORBIDDEN.phrase}
            try:
                return HTTPStatus.OK, StaticFile(target.read_bytes(), content_type)
            except OSError:
                return HTTPStatus.NOT_FOUND, {"error": HTTPStatus.NOT_FOUND.phrase}

        return serve

    return {("GET", path): handler(name, content_type) for path, (name, content_type) in STATIC_ROUTES.items()}
