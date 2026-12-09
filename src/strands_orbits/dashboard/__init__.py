"""Loopback-only dashboard server core. No UI yet."""

from .security import CSRF_HEADER
from .server import DashboardServer, Handler
from .settings import ALLOWED_HOSTS, MAX_BODY_BYTES, DashboardSettings

__all__ = ["ALLOWED_HOSTS", "CSRF_HEADER", "MAX_BODY_BYTES", "DashboardServer", "DashboardSettings", "Handler"]
