"""Loopback-only dashboard server with a static, no-build UI."""

from .routes import DashboardView, RouteError, TaskRow, TwinRow, route_table
from .security import CSRF_HEADER
from .server import DashboardServer
from .settings import ALLOWED_HOSTS, MAX_BODY_BYTES, DashboardSettings
from .static_files import STATIC_ROUTES, Handler, static_routes

__all__ = [
    "ALLOWED_HOSTS",
    "CSRF_HEADER",
    "MAX_BODY_BYTES",
    "STATIC_ROUTES",
    "DashboardServer",
    "DashboardSettings",
    "DashboardView",
    "Handler",
    "RouteError",
    "TaskRow",
    "TwinRow",
    "route_table",
    "static_routes",
]
