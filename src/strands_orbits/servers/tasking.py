"""The tasking MCP server: ask for data from a satellite.

Native: AWS Ground Station. Plan real passes, get a person's approval on the terminal, reserve a downlink contact,
follow it, cancel it. Downlink only. With the optional Greenlight guard on, a reservation goes through an AgentCore
Gateway instead (see docs/greenlight-setup.md) and two more tools appear: authorize_pass and check_authorization.

Third party: vendors that sell new pictures of a chosen place (Planet, Vantor, SkyFi and others) plug in through
``strands_orbits.imagery``. Nothing is installed or ordered unless you set ORBITS_IMAGERY_PROVIDERS and a spending cap.

Run it:  strands-orbits mcp tasking
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from ..imagery import ImageryDesk, ImageryRequest, load_providers
from .base import READ, SPENDS, WRITE, make_server, safe, unavailable

INSTRUCTIONS = """Tasking: plan, approve, reserve and follow satellite data collection.
Ground Station tools are downlink only: they receive data and can never command a satellite.
plan_passes is read only. reserve_pass and order_imagery cost real money and wait for a person to type a code on
the server's terminal; you cannot answer it. Never claim a booking happened unless the result status says
"reserved" or "ordered". If a result says denied or unavailable, report it and stop."""


def _live() -> bool:
    return os.environ.get("ORBITS_GS_LIVE", "").strip().lower() in {"1", "true", "yes"}


def _guard_requested() -> bool:
    return os.environ.get("ORBITS_GREENLIGHT", "").strip().lower() in {"1", "true", "yes"}


def build_tasking_server(
    *,
    tool: Callable[..., Any] | None = None,
    guarded: bool | None = None,
    desk: ImageryDesk | None = None,
) -> Any:
    """Build the server. ``tool`` is the Strands Ground Station tool; by default it is built on first use."""

    server = make_server("strands-orbits-tasking", INSTRUCTIONS)
    guarded = _guard_requested() if guarded is None else guarded
    cache: dict[str, Any] = {}

    def ground_station() -> Callable[..., Any]:
        if tool is not None:
            return tool
        if "tool" not in cache:
            from ..gateway_client import select_tool
            from ..groundstation import GroundStationSettings, build_tasker

            tasker = build_tasker(GroundStationSettings.from_env())
            cache["tool"] = select_tool(tasker)[0]
        return cache["tool"]  # type: ignore[no-any-return]

    def run(action: str, **arguments: Any) -> dict[str, Any]:
        if tool is None and not _live():
            return unavailable(
                "live Ground Station tasking is off. Turn it on with: strands-orbits setup --enable ground_station"
            )
        return ground_station()(action=action, **arguments)  # type: ignore[no-any-return]

    @server.tool(annotations=READ)
    @safe
    def tasking_describe() -> dict[str, Any]:
        """What this tasking server can do and its limits: stations, caps, whether a reservation needs approval."""
        return run("describe")

    @server.tool(annotations=READ)
    @safe
    def plan_passes(
        west: float, south: float, east: float, north: float, hours_ahead: float = 24.0, min_coverage: float = 0.5
    ) -> dict[str, Any]:
        """List real Ground Station windows whose satellite track should cover a box (degrees). Books nothing."""
        return run(
            "plan",
            region_json=json.dumps([west, south, east, north]),
            hours_ahead=hours_ahead,
            min_coverage=min_coverage,
        )

    @server.tool(annotations=SPENDS)
    @safe
    def reserve_pass(candidate_id: str) -> dict[str, Any]:
        """Reserve one planned pass. Costs money. A person must type a code on the server's terminal first."""
        return run("reserve", candidate_id=candidate_id)

    @server.tool(annotations=READ)
    @safe
    def pass_status(contact_id: str) -> dict[str, Any]:
        """Follow a reserved contact: its state, the pipeline run and the GeoNeMo record."""
        return run("status", contact_id=contact_id)

    @server.tool(annotations=WRITE)
    @safe
    def cancel_pass(contact_id: str) -> dict[str, Any]:
        """Cancel a contact this system reserved. It refuses any other contact."""
        return run("cancel", contact_id=contact_id)

    if guarded:  # the Greenlight guard is on: approval and booking are separate steps

        @server.tool(annotations=WRITE)
        @safe
        def authorize_pass(candidate_id: str) -> dict[str, Any]:
            """Ask a person to approve one planned pass on the terminal. Books nothing."""
            return run("authorize", candidate_id=candidate_id)

        @server.tool(annotations=READ)
        @safe
        def check_authorization(candidate_id: str) -> dict[str, Any]:
            """Say whether a person has approved this planned pass and the approval is still valid."""
            return run("check", candidate_id=candidate_id)

    # ----------------------------------------------------------------------------------- third-party imagery
    def imagery() -> ImageryDesk:
        if desk is not None:
            return desk
        if "desk" not in cache:
            from ..groundstation import TerminalApprover
            from ..skyfi import configured

            providers = load_providers()
            providers.update(configured())
            cache["desk"] = ImageryDesk(providers, TerminalApprover())
        return cache["desk"]  # type: ignore[no-any-return]

    def request(**fields: Any) -> ImageryRequest:
        return ImageryRequest(**fields)

    @server.tool(annotations=READ)
    @safe
    def list_imagery_providers() -> dict[str, Any]:
        """Third-party imagery vendors. SkyFi is added when ORBITS_SKYFI_TOKEN and ORBITS_SKYFI_BUCKET are set."""
        names = imagery().names()
        return {"providers": names, "orders_enabled": imagery().max_usd > 0, "max_usd_per_order": imagery().max_usd}

    @server.tool(annotations=READ)
    @safe
    def quote_imagery(
        provider: str,
        west: float,
        south: float,
        east: float,
        north: float,
        start: str,
        end: str,
        sensor: str = "optical",
        resolution_m: float | None = None,
        max_cloud_percent: int | None = None,
    ) -> dict[str, Any]:
        """Ask a vendor what new imagery of a box would cost. Orders nothing. Times are UTC, like ...07:37:00Z."""
        return imagery().quote(
            provider,
            request(
                west=west,
                south=south,
                east=east,
                north=north,
                start=start,
                end=end,
                sensor=sensor,
                resolution_m=resolution_m,
                max_cloud_percent=max_cloud_percent,
            ),
        )

    @server.tool(annotations=SPENDS)
    @safe
    def order_imagery(
        provider: str,
        west: float,
        south: float,
        east: float,
        north: float,
        start: str,
        end: str,
        sensor: str = "optical",
        resolution_m: float | None = None,
        max_cloud_percent: int | None = None,
    ) -> dict[str, Any]:
        """Order new imagery from a vendor. Costs money. Off unless a spending cap is set. Needs a typed code."""
        return imagery().order(
            provider,
            request(
                west=west,
                south=south,
                east=east,
                north=north,
                start=start,
                end=end,
                sensor=sensor,
                resolution_m=resolution_m,
                max_cloud_percent=max_cloud_percent,
            ),
        )

    @server.tool(annotations=READ)
    @safe
    def imagery_order_status(provider: str, order_id: str) -> dict[str, Any]:
        """Follow an imagery order: queued, tasked, collected, delivered. Delivery shows where the files landed."""
        return imagery().status(provider, order_id)

    @server.tool(annotations=WRITE)
    @safe
    def cancel_imagery_order(provider: str, order_id: str) -> dict[str, Any]:
        """Ask a vendor to cancel an order. Refund terms are the vendor's."""
        return imagery().cancel(provider, order_id)

    return server
