"""Request checks for the loopback dashboard: Host, Origin, and CSRF token."""

from __future__ import annotations

import hmac
import secrets
from typing import Final

CSRF_HEADER: Final = "X-CSRF-Token"
WRITE_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SECURITY_HEADERS: Final[tuple[tuple[str, str], ...]] = (
    ("Content-Security-Policy", "default-src 'self'"),
    ("X-Content-Type-Options", "nosniff"),
)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_matches(expected: str, supplied: list[str]) -> bool:
    """Exactly one token header, compared in constant time."""
    return len(supplied) == 1 and hmac.compare_digest(expected.encode("utf-8"), supplied[0].encode("utf-8"))


def host_header(host: str, port: int) -> str:
    """The only ``Host`` value accepted for a server bound to ``host:port``."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def host_matches(supplied: list[str], expected: str) -> bool:
    """Exactly one ``Host`` header equal to ``expected``. Blocks DNS rebinding."""
    return len(supplied) == 1 and supplied[0] == expected


def origin_allowed(supplied: list[str], expected_host: str) -> bool:
    """No ``Origin`` (non-browser client) or exactly our own origin."""
    if not supplied:
        return True
    return len(supplied) == 1 and supplied[0] == f"http://{expected_host}"
