"""The orchestration MCP server: manage the data and the schedule around a contact, outside tasking and geo work.

Tasking books the pass. Geoprocessing works on pixels and talks to GeoNeMo. This server moves the data between them,
one stage per tool, so a person, an agent or a policy (AWS Greenlight) can step in at each hand-off:

    check_contact_complete -> start_processing -> check_processing -> list_products
    (then the geoprocessing server's export_stac_item)

It also watches the downlink itself: schedule_monitor installs cron entries timed to the contact window, and
monitor_check is what each wake-up runs. See skills/monitor_downlink/SKILL.md.

Run it:  strands-orbits mcp orchestration
"""

from __future__ import annotations

from typing import Any

from ..ledger import Ledger
from ..monitor import (
    CronTab,
    MonitorPlan,
    PlanStore,
    approve_unattended_processing,
    install,
    run_check,
    uninstall,
)
from ..pipeline import Pipeline, PipelineSettings, aws_pipeline_clients
from .base import READ, SPENDS, WRITE, make_server, safe, unavailable

INSTRUCTIONS = """Orchestration: follow a contact's data from the antenna to GeoNeMo, and watch the downlink.
Each stage is its own tool. start_processing costs real money: it needs a person's approval on the server's terminal
(or an approval they gave for that one contact when the monitor was installed). Never start processing for a contact
that has not completed or has no captured data. If a result says denied or unavailable, report it and stop."""


def build_orchestration_server(
    *,
    pipeline: Pipeline | None = None,
    store: PlanStore | None = None,
    crontab: CronTab | None = None,
    approver: Any = None,
    ledger: Ledger | None = None,
) -> Any:
    server = make_server("strands-orbits-orchestration", INSTRUCTIONS)
    plans = store or PlanStore()
    cron = crontab or CronTab()
    book = ledger or Ledger()
    cache: dict[str, Any] = {}

    def flow() -> Pipeline:
        if pipeline is not None:
            return pipeline
        if "pipeline" not in cache:
            settings = PipelineSettings.from_env()
            cache["pipeline"] = Pipeline(settings, aws_pipeline_clients(settings.region), ledger=book)
        return cache["pipeline"]  # type: ignore[no-any-return]

    def person() -> Any:
        if approver is not None:
            return approver
        from ..groundstation import TerminalApprover

        return TerminalApprover()

    @server.tool(annotations=READ)
    @safe
    def orchestration_describe() -> dict[str, Any]:
        """What this server is set up to watch: bucket, folders, pipeline, and which settings are still missing."""
        s = PipelineSettings.from_env() if pipeline is None else pipeline.settings
        wanted = {
            "ORBITS_PIPELINE_BUCKET": s.data_bucket,
            "ORBITS_PIPELINE_CAPTURE_PREFIX": s.capture_prefix,
            "ORBITS_PIPELINE_OUTPUT_PREFIX": s.output_prefix,
            "ORBITS_GS_PIPELINE_STATE_MACHINE_ARN": s.state_machine_arn,
        }
        return {
            "status": "ok",
            "region": s.region,
            "phase3": s.phase3,
            "receiver_managed": bool(s.receiver_instance_id),
            "missing_settings": sorted(name for name, value in wanted.items() if not value),
            "monitors": [p.contact_id for p in plans.all()],
        }

    @server.tool(annotations=READ)
    @safe
    def check_contact_complete(contact_id: str) -> dict[str, Any]:
        """Did the contact finish, and did data land in the capture folder? Reads only."""
        return flow().check_contact_complete(contact_id)

    @server.tool(annotations=SPENDS)
    @safe
    def start_processing(contact_id: str) -> dict[str, Any]:
        """Start the processing run for one finished contact. Costs money. Once per contact. Needs approval."""
        pre = ""
        try:
            plan = plans.load(contact_id)
            pre = plan.approved_by if plan.auto_process else ""
        except Exception:  # noqa: BLE001 - no monitor for this contact: ask a person on the terminal
            pre = ""
        return flow().start_processing(contact_id, person(), pre_approved_by=pre)

    @server.tool(annotations=READ)
    @safe
    def check_processing(contact_id: str) -> dict[str, Any]:
        """Where is the processing run for this contact: running, succeeded, failed, or not started."""
        return flow().check_processing(contact_id)

    @server.tool(annotations=READ)
    @safe
    def list_products(contact_id: str) -> dict[str, Any]:
        """What each processing run wrote for this contact: file counts, the STAC item, and the science GeoTIFFs."""
        return flow().list_products(contact_id)

    @server.tool(annotations=READ)
    @safe
    def run_ledger(contact_id: str = "", limit: int = 50) -> dict[str, Any]:
        """What the servers did, newest last. Filter by contact."""
        return {"status": "ok", "events": book.read(contact_id=contact_id, limit=max(1, min(limit, 200)))}

    # --------------------------------------------------------------------------------------- the monitor
    @server.tool(annotations=WRITE)
    @safe
    def schedule_monitor(
        contact_id: str, auto_process: bool = False, agent: bool = True, margin_minutes: int = 5
    ) -> dict[str, Any]:
        """Install cron entries that wake up around a contact (before, after, and a last look) and check the data.

        auto_process=true lets the monitor start processing by itself for this one contact. That costs money, so a
        person must approve it on the server's terminal first."""
        info = flow().contact(contact_id)
        approved_by = approve_unattended_processing(person(), contact_id) if auto_process else ""
        plan = MonitorPlan(
            contact_id, info["start"], info["end"], margin_minutes, bool(auto_process), approved_by, bool(agent)
        )
        return install(plan, plans, cron)

    @server.tool(annotations=READ)
    @safe
    def list_monitors() -> dict[str, Any]:
        """Monitors installed on this computer and their cron entries."""
        return {
            "status": "ok",
            "monitors": [
                {"contact_id": p.contact_id, "start": p.start, "end": p.end, "auto_process": p.auto_process}
                for p in plans.all()
            ],
            "cron": cron.entries(),
        }

    @server.tool(annotations=WRITE)
    @safe
    def cancel_monitor(contact_id: str) -> dict[str, Any]:
        """Remove a monitor's cron entries and plan."""
        return uninstall(contact_id, plans, cron)

    @server.tool(annotations=WRITE)
    @safe
    def monitor_check(contact_id: str, phase: str) -> dict[str, Any]:
        """Run one monitor check now: preflight, capture or settle. It starts a stopped receiver, and starts
        processing only if a person allowed that for this contact. Everything else is a read."""
        try:
            plan = plans.load(contact_id)
        except Exception as exc:  # noqa: BLE001
            return unavailable(str(exc))
        return run_check(plan, phase, flow(), force=True)

    return server
