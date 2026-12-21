"""Watch a downlink while it happens: wake up around the contact window and make sure the data landed.

A monitor is a small plan saved on this computer plus a few cron entries timed to the contact, five minutes either
side. Each wake-up runs ``strands-orbits monitor run``. That runs the same deterministic check every time, then
(optionally) hands the report to an agent that follows the ``monitor_downlink`` skill.

    preflight   5 minutes before the contact starts: is it still scheduled? is the receiver up? (starts it if not)
    capture     5 minutes after it ends: did it complete, and did data land in the capture folder?
    settle      20 minutes after it ends: a second look for late files; start processing if you allowed that

Starting processing costs money, so it only happens unattended when a person approved that for this one contact when
the monitor was installed. Otherwise the report says "ready to process" and waits for a person.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from .errors import OrbitsError
from .ledger import Ledger, state_dir
from .pipeline import Pipeline, valid_contact

PHASES = ("preflight", "capture", "settle")
MARK = "strands-orbits:monitor:"
EARLY, LATE = timedelta(minutes=10), timedelta(minutes=40)  # a run outside this window around its time is refused
_ENV_KEEP = ("ORBITS_", "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION")
_ENV_DROP = ("TOKEN", "SECRET", "PASSWORD", "KEY", "CREDENTIAL")


class MonitorError(OrbitsError):
    """A monitor request was refused."""


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


@dataclass(frozen=True)
class Check:
    phase: str
    at: datetime


def schedule(start: datetime, end: datetime, margin_minutes: int = 5) -> list[Check]:
    """When to wake up: ``margin`` before the start, ``margin`` after the end, and a last look at four margins after."""
    if not 1 <= margin_minutes <= 15:
        raise MonitorError("margin_minutes must be between 1 and 15")
    margin = timedelta(minutes=margin_minutes)
    if end <= start:
        raise MonitorError("the contact must end after it starts")
    return [Check("preflight", start - margin), Check("capture", end + margin), Check("settle", end + 4 * margin)]


@dataclass(frozen=True)
class MonitorPlan:
    contact_id: str
    start: str
    end: str
    margin_minutes: int = 5
    auto_process: bool = False
    approved_by: str = ""  # who allowed unattended processing, if anyone
    agent: bool = True  # hand the report to an agent after the deterministic check

    def checks(self) -> list[Check]:
        return schedule(_parse(self.start), _parse(self.end), self.margin_minutes)

    @classmethod
    def from_json(cls, text: str) -> MonitorPlan:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise MonitorError("a monitor plan must be a JSON object")
        plan = cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})
        valid_contact(plan.contact_id)
        plan.checks()
        if plan.auto_process and not plan.approved_by:
            raise MonitorError("unattended processing needs the name of the person who approved it")
        return plan


class PlanStore:
    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or state_dir() / "monitors"

    def _path(self, contact_id: str) -> Path:
        return self.folder / f"{valid_contact(contact_id)}.json"

    def save(self, plan: MonitorPlan) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._path(plan.contact_id)
        path.write_text(json.dumps(asdict(plan), indent=2), encoding="utf-8")
        return path

    def load(self, contact_id: str) -> MonitorPlan:
        try:
            return MonitorPlan.from_json(self._path(contact_id).read_text(encoding="utf-8"))
        except OSError as exc:
            raise MonitorError(f"no monitor is installed for contact {contact_id}") from exc

    def delete(self, contact_id: str) -> None:
        for suffix in (".json", ".env"):
            self._path(contact_id).with_suffix(suffix).unlink(missing_ok=True)

    def all(self) -> list[MonitorPlan]:
        plans = []
        for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
            try:
                plans.append(MonitorPlan.from_json(path.read_text(encoding="utf-8")))
            except (OSError, ValueError, OrbitsError):
                continue  # a damaged file never hides the others
        return plans


class CronTab:
    """The user's crontab. Only lines carrying this package's marker are ever added or removed."""

    def __init__(self, runner: Callable[..., Any] | None = None) -> None:
        self.runner = runner or subprocess.run

    def read(self) -> str:
        result = self.runner(["crontab", "-l"], capture_output=True, text=True)
        return str(result.stdout) if result.returncode == 0 else ""  # no crontab yet is not an error

    def write(self, text: str) -> None:
        result = self.runner(["crontab", "-"], input=text, capture_output=True, text=True)
        if result.returncode != 0:
            raise MonitorError("could not write the crontab: " + str(result.stderr).strip()[:200])

    def add(self, lines: list[str]) -> None:
        current = self.read().rstrip("\n")
        self.write((current + "\n" if current else "") + "\n".join(lines) + "\n")

    def remove(self, contact_id: str) -> int:
        tag = f"{MARK}{contact_id}:"
        kept = [line for line in self.read().splitlines() if tag not in line]
        removed = len(self.read().splitlines()) - len(kept)
        if removed:
            self.write("\n".join(kept) + ("\n" if kept else ""))
        return removed

    def entries(self) -> list[str]:
        return [line for line in self.read().splitlines() if MARK in line]


def env_snapshot(environ: Mapping[str, str]) -> str:
    """The settings a cron job needs (cron starts with an empty environment). Never tokens, secrets or keys."""
    lines = []
    for name, value in sorted(environ.items()):
        if name.startswith(_ENV_KEEP) and not any(word in name.upper() for word in _ENV_DROP):
            lines.append(f"export {name}={shlex.quote(value)}")
    return "\n".join(lines) + "\n"


def cron_lines(
    plan: MonitorPlan, command: Callable[[str], str], zone: tzinfo | None = None, now: datetime | None = None
) -> list[str]:
    """One crontab line per future check, in the computer's local time, each tagged so it can be removed."""
    now = now or datetime.now(UTC)
    lines = []
    for check in plan.checks():
        if check.at <= now:
            continue
        local = check.at.astimezone(zone) if zone else check.at.astimezone()
        lines.append(
            f"{local.minute} {local.hour} {local.day} {local.month} * {command(check.phase)}"
            f"  # {MARK}{plan.contact_id}:{check.phase}"
        )
    if not lines:
        raise MonitorError("every check for this contact is already in the past")
    return lines


def install(
    plan: MonitorPlan,
    store: PlanStore,
    crontab: CronTab,
    *,
    python: str | None = None,
    environ: Mapping[str, str] | None = None,
    zone: tzinfo | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    interpreter = python or sys.executable
    env_path = store.folder / f"{plan.contact_id}.env"

    def command(phase: str) -> str:
        agent = "" if plan.agent else " --no-agent"
        return (
            f". {shlex.quote(str(env_path))} 2>/dev/null; "
            f"{shlex.quote(interpreter)} -m strands_orbits.cli monitor run "
            f"--contact {plan.contact_id} --phase {phase}{agent}"
        )

    lines = cron_lines(plan, command, zone, now)  # build first: nothing is written if it fails
    path = store.save(plan)
    env_path.write_text(env_snapshot(os.environ if environ is None else environ), encoding="utf-8")
    env_path.chmod(0o600)
    crontab.remove(plan.contact_id)  # installing twice replaces, never doubles
    crontab.add(lines)
    Ledger().append("monitor_installed", contact_id=plan.contact_id, checks=len(lines), auto_process=plan.auto_process)
    return {"status": "installed", "contact_id": plan.contact_id, "plan": str(path), "cron": lines}


def uninstall(contact_id: str, store: PlanStore, crontab: CronTab) -> dict[str, Any]:
    removed = crontab.remove(valid_contact(contact_id))
    store.delete(contact_id)
    Ledger().append("monitor_removed", contact_id=contact_id)
    return {"status": "removed", "contact_id": contact_id, "cron_lines_removed": removed}


def approve_unattended_processing(approver: Any, contact_id: str) -> str:
    """Ask a person, on the terminal, to allow processing to start by itself for this one contact."""
    summary = (
        f"Allow the monitor to START PROCESSING for contact {contact_id} without asking again.\n"
        "If data lands, it will start SageMaker Processing jobs in your account, which costs money.\n"
        "It applies to this contact only."
    )
    code = valid_contact(contact_id).replace("-", "")[:6]
    who = approver.approve(summary, code, 300)
    if not who:
        raise MonitorError("no human approval for unattended processing")
    return str(who)


# ------------------------------------------------------------------------------------------- the check
def due(plan: MonitorPlan, phase: str, now: datetime) -> bool:
    """A cron line fires on its date every year, so each run checks that it is really that time."""
    at = next((c.at for c in plan.checks() if c.phase == phase), None)
    if at is None:
        raise MonitorError(f"unknown phase {phase!r}; use one of {', '.join(PHASES)}")
    return at - EARLY <= now <= at + LATE


def run_check(
    plan: MonitorPlan,
    phase: str,
    pipeline: Pipeline,
    *,
    now: datetime | None = None,
    force: bool = False,
    ledger: Ledger | None = None,
) -> dict[str, Any]:
    """The deterministic check for one wake-up. Never asks anyone anything; never fails the whole run on one lookup."""
    now = now or datetime.now(UTC)
    book = ledger or pipeline.ledger
    if not force and not due(plan, phase, now):
        return {"status": "skipped", "phase": phase, "reason": "this is not the time for that check"}
    report: dict[str, Any] = {"phase": phase, "contact_id": plan.contact_id, "checked_at": _stamp(now), "findings": []}
    findings: list[str] = report["findings"]
    verdict = "ok"

    def note(text: str) -> None:
        findings.append(text)

    try:
        if phase == "preflight":
            info = pipeline.contact(plan.contact_id)
            report["contact"] = info
            note(f"contact is {info['status']}")
            if info["status"] in {"FAILED", "FAILED_TO_SCHEDULE", "AWS_FAILED", "AWS_CANCELLED", "CANCELLED"}:
                verdict = "failed"
            report.update(pipeline.ensure_receiver())
            note(str(report.get("receiver", "")))
            if "started it now" in str(report.get("receiver", "")):
                verdict = "attention"
        else:
            result = pipeline.check_contact_complete(plan.contact_id)
            report.update(result)
            note(f"contact is {result['status']}")
            if result["failed"]:
                verdict = "failed"
            elif phase == "capture" and not result["complete"]:
                verdict = "attention"
                note("the contact has not completed yet; the settle check looks again")
            if result.get("captured") is True:
                note(f"{result['capture_bytes']} bytes captured")
            elif result.get("captured") is False:
                verdict = "failed" if phase == "settle" else "attention"
                note(f"only {result['capture_bytes']} bytes captured")
            if phase == "settle" and result["complete"] and result.get("captured") is not False:
                run = pipeline.find_run(plan.contact_id) if pipeline.settings.state_machine_arn else None
                report["run"] = run
                if run and run["status"] in {"RUNNING", "SUCCEEDED"}:
                    note(f"processing run is {run['status']}")
                elif run:
                    verdict = "failed"
                    note(f"the last processing run is {run['status']}")
                elif not pipeline.settings.state_machine_arn:
                    note("no pipeline is configured, so nothing was started")
                elif plan.auto_process:
                    outcome = pipeline.start_processing(
                        plan.contact_id, approver=None, pre_approved_by=plan.approved_by
                    )
                    report["processing"] = outcome
                    note(f"processing: {outcome['status']}")
                    if outcome["status"] == "denied":
                        verdict = "attention"
                else:
                    verdict = "attention"
                    report["next"] = "ready to process: a person must approve start_processing"
                    note(report["next"])
    except Exception as exc:  # noqa: BLE001 - report the lookup that broke; the monitor itself must not crash
        verdict = "attention"
        note(f"check could not finish: {type(exc).__name__}: {str(exc)[:160]}")
    report["verdict"] = verdict
    book.append("monitor_check", contact_id=plan.contact_id, phase=phase, verdict=verdict, findings=findings)
    return report


def finished(plan: MonitorPlan, phase: str, now: datetime) -> bool:
    """True when no later wake-up is useful, so the cron lines can be removed."""
    last = plan.checks()[-1].at
    return phase == "settle" or now > last + LATE
