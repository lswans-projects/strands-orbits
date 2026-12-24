"""Live AWS Ground Station tasking for a public-broadcast downlink. Opt-in, human-approved, downlink-only.

This module is separate from the simulation. It plans real AWS Ground Station contact windows over a region,
and reserves one only after a human approves it on the local terminal. It never sends a command to a satellite:
it refuses any mission profile that has an uplink path, and it only accepts allow-listed public-broadcast
satellites (default: JPSS-1 / NOAA-20, NORAD 43013).

Flow: ``plan`` (read-only) -> ``reserve`` (human approval, then ``ReserveContact``) -> receiver start/stop schedules
-> the contact completes -> an EventBridge rule starts the processing pipeline -> ``status`` follows the result.

Contact windows come from AWS (``ListContacts``, status AVAILABLE), so they are verified by an external source.
Coverage of a region is a model estimate from the SGP4 backend and a nominal swath; it names the model, the TLE
age and the error range, as every other position output of this package does.
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import json
import math
import os
import re
import select
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

from strands import tool

from .config import _boolean, _number
from .destination import DestinationStatus, verify_data_destination
from .errors import ConfigError, OrbitsError
from .fetcher import TRANSIENT_FEED_REASONS, FeedFetcher, fetch_with_retry
from .identity import IdentityError, IdentityService
from .parser import FeedRejected
from .purchasing import LocalSwitch, PurchasingError, money, require_on, require_price, require_rate, warning
from .simulation import Simulation
from .tle import TLE
from .viz.geodetic import ecef_to_geodetic

PUBLIC_BROADCAST_NORAD_IDS = (43013,)
_MISSION_PROFILE_ARN = re.compile(r"^arn:aws[a-z-]*:groundstation:[a-z0-9-]+:\d{12}:mission-profile/[0-9a-f-]{36}$")
_INSTANCE_ID = re.compile(r"^i-[0-9a-f]{8,17}$")
_ROLE_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+$")
_STATE_MACHINE_ARN = re.compile(r"^arn:aws[a-z-]*:states:[a-z0-9-]+:\d{12}:stateMachine:[\w-]+$")
_RULE_NAME = re.compile(r"^[\w.-]{1,64}$")
_STATION = re.compile(r"^[A-Za-z0-9 ._-]{1,64}$")
_CONTACT_ID = re.compile(r"^[0-9a-f-]{36}$")
_ALLOWED_CONFIG_TYPES = {"antenna-downlink", "antenna-downlink-demod-decode", "dataflow-endpoint", "s3-recording"}
EARTH_RADIUS_KM = 6371.0088
MAX_STATIONS = 6


class GroundStationError(OrbitsError):
    """A Ground Station request was refused or failed."""


# --------------------------------------------------------------------------------------------- settings
@dataclass(frozen=True)
class GroundStationSettings:
    """Demo limits and the resources this module may touch. Not mission limits."""

    mission_profile_arn: str
    region: str = "us-east-2"
    ground_station: str = "Ohio 1"
    extra_stations: tuple[str, ...] = ()  # more stations to plan across; same mission profile and satellite
    norad_id: int = 43013
    allowed_norad_ids: tuple[int, ...] = PUBLIC_BROADCAST_NORAD_IDS
    receiver_instance_id: str = ""
    scheduler_role_arn: str = ""
    scheduler_group: str = "strands-orbits"
    pipeline_rule_name: str = ""
    pipeline_state_machine_arn: str = ""
    geonemo_url: str = ""
    geonemo_token: str = "local"  # noqa: S105 - the development stack accepts any token; not a secret
    geonemo_collection: str = "groundstation-viirs"
    swath_half_width_km: float = 1500.0
    max_hours_ahead: float = 72.0
    # Age of the orbit record at the predicted time, not at fetch time: a record fetched within a day
    # and used to look at most 72 hours ahead is at most about 96 hours old at the far end.
    max_tle_age_hours: float = 96.0
    max_pending_contacts: int = 3
    max_contact_seconds: int = 900
    receiver_lead_minutes: int = 15
    receiver_stop_minutes: int = 25
    approval_ttl_seconds: int = 300
    # What AWS Ground Station charges per contact minute, in US dollars. You set it from your own pricing.
    # Zero means the price is unknown, and a contact with no known price is never reserved.
    contact_rate_usd_per_minute: float = 0.0
    live: bool = False

    def __post_init__(self) -> None:
        try:
            require_rate(self.contact_rate_usd_per_minute)
        except PurchasingError as exc:
            raise ConfigError(str(exc)) from exc
        if not _MISSION_PROFILE_ARN.match(self.mission_profile_arn):
            raise ConfigError("mission_profile_arn must be an AWS Ground Station mission profile ARN")
        if not _STATION.match(self.ground_station):
            raise ConfigError("ground_station has unexpected characters")
        for extra in self.extra_stations:
            if not _STATION.match(extra):
                raise ConfigError("an extra ground station name has unexpected characters")
        if len(self.stations) > MAX_STATIONS:
            raise ConfigError(f"at most {MAX_STATIONS} ground stations")
        if self.norad_id not in self.allowed_norad_ids:
            raise ConfigError(f"NORAD {self.norad_id} is not an allowed public-broadcast satellite")
        if not set(self.allowed_norad_ids) <= set(PUBLIC_BROADCAST_NORAD_IDS):
            raise ConfigError("allowed_norad_ids may only name reviewed public-broadcast satellites")
        for name, value, pattern in (
            ("receiver_instance_id", self.receiver_instance_id, _INSTANCE_ID),
            ("scheduler_role_arn", self.scheduler_role_arn, _ROLE_ARN),
            ("pipeline_rule_name", self.pipeline_rule_name, _RULE_NAME),
            ("pipeline_state_machine_arn", self.pipeline_state_machine_arn, _STATE_MACHINE_ARN),
        ):
            if value and not pattern.match(value):
                raise ConfigError(f"{name} is malformed")
        if bool(self.receiver_instance_id) != bool(self.scheduler_role_arn):
            raise ConfigError("receiver_instance_id and scheduler_role_arn must be set together")
        if self.geonemo_url:
            host = urlsplit(self.geonemo_url).hostname or ""
            if host not in {"127.0.0.1", "localhost", "::1"}:
                raise ConfigError("geonemo_url must be a loopback address (use an SSM port forward)")
        for label, number in (
            ("swath_half_width_km", self.swath_half_width_km),
            ("max_hours_ahead", self.max_hours_ahead),
            ("max_tle_age_hours", self.max_tle_age_hours),
        ):
            if not math.isfinite(number) or number <= 0:
                raise ConfigError(f"{label} must be finite and greater than zero")
        if not 60 <= self.max_contact_seconds <= 1800:
            raise ConfigError("max_contact_seconds must be between 60 and 1800")
        if not 1 <= self.max_pending_contacts <= 20:
            raise ConfigError("max_pending_contacts must be between 1 and 20")

    @property
    def stations(self) -> tuple[str, ...]:
        """The primary station first, then the extras, without repeats."""
        seen: dict[str, None] = {self.ground_station: None}
        for extra in self.extra_stations:
            seen.setdefault(extra, None)
        return tuple(seen)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GroundStationSettings:
        source = os.environ if env is None else env

        def text(name: str, default: str = "") -> str:
            return source.get(name, default).strip()

        return cls(
            mission_profile_arn=text("ORBITS_GS_MISSION_PROFILE_ARN"),
            region=text("ORBITS_GS_REGION", "us-east-2"),
            ground_station=text("ORBITS_GS_STATION", "Ohio 1"),
            extra_stations=tuple(n.strip() for n in text("ORBITS_GS_EXTRA_STATIONS").split(",") if n.strip()),
            norad_id=int(_number(source, "ORBITS_GS_NORAD_ID", 43013)),
            receiver_instance_id=text("ORBITS_GS_RECEIVER_INSTANCE_ID"),
            scheduler_role_arn=text("ORBITS_GS_SCHEDULER_ROLE_ARN"),
            scheduler_group=text("ORBITS_GS_SCHEDULER_GROUP", "strands-orbits"),
            pipeline_rule_name=text("ORBITS_GS_PIPELINE_RULE"),
            pipeline_state_machine_arn=text("ORBITS_GS_PIPELINE_STATE_MACHINE_ARN"),
            geonemo_url=text("ORBITS_GS_GEONEMO_URL"),
            geonemo_token=text("ORBITS_GS_GEONEMO_TOKEN", "local"),
            geonemo_collection=text("ORBITS_GS_GEONEMO_COLLECTION", "groundstation-viirs"),
            max_contact_seconds=int(_number(source, "ORBITS_GS_MAX_CONTACT_SECONDS", 900)),
            max_pending_contacts=int(_number(source, "ORBITS_GS_MAX_PENDING", 3)),
            contact_rate_usd_per_minute=float(source.get("ORBITS_GS_RATE_USD_PER_MIN", "0") or 0),
            live=_boolean(source, "ORBITS_GS_LIVE", False),
        )


@dataclass
class AwsClients:
    """The boto3 clients this module uses. Tests pass fakes."""

    groundstation: Any
    scheduler: Any
    ec2: Any
    events: Any
    stepfunctions: Any
    s3: Any = None
    ssm: Any = None


def aws_clients(region: str) -> AwsClients:
    from .awssetup import require_profile

    require_profile(verify=False)  # build_tasker already checked that the profile works when it needs AWS
    import boto3  # lazy: the aws extra is optional

    session = boto3.session.Session(region_name=region)
    return AwsClients(
        groundstation=session.client("groundstation"),
        scheduler=session.client("scheduler"),
        ec2=session.client("ec2"),
        events=session.client("events"),
        stepfunctions=session.client("stepfunctions"),
        s3=session.client("s3"),
        ssm=session.client("ssm"),
    )


# --------------------------------------------------------------------------------------------- geometry
@dataclass(frozen=True)
class Region:
    """A west-south-east-north box in degrees. No antimeridian crossing."""

    west: float
    south: float
    east: float
    north: float

    def __post_init__(self) -> None:
        values = (self.west, self.south, self.east, self.north)
        if not all(math.isfinite(v) for v in values):
            raise ValueError("region values must be finite")
        if not (-180 <= self.west < self.east <= 180 and -90 <= self.south < self.north <= 90):
            raise ValueError("region must be [west, south, east, north] in degrees, with west < east and south < north")
        if self.east - self.west > 40 or self.north - self.south > 25:
            raise ValueError("region is larger than 40 x 25 degrees; ask for a smaller area")

    @classmethod
    def from_json(cls, text: str) -> Region:
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("region_json must be a JSON list [west, south, east, north]") from exc
        if not isinstance(raw, list) or len(raw) != 4 or not all(isinstance(v, int | float) for v in raw):
            raise ValueError("region_json must be a JSON list of four numbers [west, south, east, north]")
        return cls(*(float(v) for v in raw))

    def sample_points(self, per_side: int = 5) -> list[tuple[float, float]]:
        """(latitude, longitude) points on a grid that includes the corners and the centre."""

        lats = [self.south + (self.north - self.south) * i / (per_side - 1) for i in range(per_side)]
        lons = [self.west + (self.east - self.west) * i / (per_side - 1) for i in range(per_side)]
        return [(lat, lon) for lat in lats for lon in lons]

    def as_list(self) -> list[float]:
        return [self.west, self.south, self.east, self.north]


def great_circle_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)


def trim_window(start: datetime, end: datetime, max_seconds: int, minimum_seconds: int) -> tuple[datetime, datetime]:
    """Shrink a window to at most max_seconds around its middle, never below the profile's minimum."""

    seconds = (end - start).total_seconds()
    if seconds < minimum_seconds:
        raise GroundStationError("window is shorter than the mission profile's minimum viable contact")
    keep = min(seconds, max(max_seconds, minimum_seconds))
    middle = start + (end - start) / 2
    return middle - timedelta(seconds=keep / 2), middle + timedelta(seconds=keep / 2)


def verify_downlink_only(profile: Mapping[str, Any]) -> None:
    """Refuse any mission profile whose data flow is not a plain downlink. Fails closed on unknown config types."""

    edges = profile.get("dataflowEdges") or []
    if not edges:
        raise GroundStationError("mission profile has no dataflow edges")
    downlink = False
    for edge in edges:
        for arn in edge:
            match = re.match(r"^arn:aws[a-z-]*:groundstation:[a-z0-9-]+:\d{12}:config/([a-z0-9-]+)/", str(arn))
            if match is None:
                raise GroundStationError("mission profile has an unrecognised config ARN")
            kind = match.group(1)
            if "uplink" in kind:
                raise GroundStationError("mission profile has an uplink path; this tool is downlink-only")
            if kind not in _ALLOWED_CONFIG_TYPES:
                raise GroundStationError(f"mission profile config type {kind!r} is not reviewed")
            downlink = downlink or kind.startswith("antenna-downlink")
    if not downlink:
        raise GroundStationError("mission profile has no antenna downlink")


# --------------------------------------------------------------------------------------------- planning
@dataclass(frozen=True)
class ContactCandidate:
    candidate_id: str
    ground_station: str
    start: datetime
    end: datetime
    max_elevation_deg: float
    coverage_fraction: float
    closest_approach_km: float
    swath_half_width_km: float
    model: str
    tle_age_hours: float
    error_range_km: tuple[float, float]
    window_source: str = "aws-groundstation:ListContacts(AVAILABLE)"

    def as_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "ground_station": self.ground_station,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "duration_seconds": int((self.end - self.start).total_seconds()),
            "max_elevation_deg": round(self.max_elevation_deg, 1),
            "estimated_region_coverage": round(self.coverage_fraction, 2),
            "closest_approach_km": round(self.closest_approach_km, 0),
            "assumed_swath_half_width_km": self.swath_half_width_km,
            "model": self.model,
            "tle_age_hours": round(self.tle_age_hours, 2),
            "error_range_km": self.error_range_km,
            "window_source": self.window_source,
            "note": "Coverage is a model estimate from SGP4 and a nominal swath, not a guarantee.",
        }


class ContactPlanner:
    """Find real, available Ground Station windows whose satellite track should cover a region."""

    SAMPLE_SECONDS = 30

    def __init__(
        self,
        settings: GroundStationSettings,
        clients: AwsClients,
        sim: Simulation,
        satellite: str,
        *,
        satellite_arn: str,
        minimum_seconds: int,
    ) -> None:
        self.settings, self.clients, self.sim = settings, clients, sim
        self.satellite, self.satellite_arn, self.minimum_seconds = satellite, satellite_arn, minimum_seconds
        self.skipped: dict[str, str] = {}  # station -> why it was left out of the last plan

    def available_windows(self, start: datetime, end: datetime, station: str | None = None) -> list[dict[str, Any]]:
        station = station or self.settings.ground_station
        windows: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            args: dict[str, Any] = {
                "statusList": ["AVAILABLE"],
                "missionProfileArn": self.settings.mission_profile_arn,
                "satelliteArn": self.satellite_arn,
                "groundStation": station,
                "startTime": start,
                "endTime": end,
                "maxResults": 100,
            }
            if token:
                args["nextToken"] = token
            page = self.clients.groundstation.list_contacts(**args)
            windows.extend(page.get("contactList", []))
            token = page.get("nextToken")
            if not token or len(windows) >= 500:
                return windows

    def plan(
        self,
        region: Region,
        *,
        start: datetime | None = None,
        hours: float = 24.0,
        min_coverage: float = 0.5,
        limit: int = 5,
    ) -> list[ContactCandidate]:
        if not math.isfinite(hours) or not 0 < hours <= self.settings.max_hours_ahead:
            raise GroundStationError(f"hours_ahead must be between 0 and {self.settings.max_hours_ahead:g}")
        begin = _utc(start) if start else datetime.now(UTC)
        points = region.sample_points()
        found: list[ContactCandidate] = []
        self.skipped = {}
        stations = self.settings.stations
        for station in stations:
            try:
                windows = self.available_windows(begin, begin + timedelta(hours=hours), station)
            except Exception as exc:
                if len(stations) == 1:
                    raise
                self.skipped[station] = type(exc).__name__  # one unreachable station must not hide the others
                continue
            for item in windows:
                window_start, window_end = _utc(item["startTime"]), _utc(item["endTime"])
                try:
                    trimmed = trim_window(
                        window_start, window_end, self.settings.max_contact_seconds, self.minimum_seconds
                    )
                except GroundStationError:
                    continue
                candidate = self._score(item, trimmed, points, station)
                if candidate.coverage_fraction >= min_coverage:
                    found.append(candidate)
        if len(self.skipped) == len(stations):
            raise GroundStationError("no ground station could be queried: " + ", ".join(sorted(self.skipped.values())))
        found.sort(key=lambda c: (-c.coverage_fraction, c.closest_approach_km, c.start))
        return found[:limit]

    def _score(
        self,
        item: Mapping[str, Any],
        window: tuple[datetime, datetime],
        points: Sequence[tuple[float, float]],
        station: str,
    ) -> ContactCandidate:
        start, end = window
        covered = [False] * len(points)
        closest = math.inf
        model, age, error = "", 0.0, (0.0, 0.0)
        steps = max(1, int((end - start).total_seconds() // self.SAMPLE_SECONDS))
        for index in range(steps + 1):
            instant = start + timedelta(seconds=min((end - start).total_seconds(), index * self.SAMPLE_SECONDS))
            estimate = self.sim.observe(self.satellite, instant)
            model, age, error = estimate.model, estimate.tle_age_hours, estimate.error_range_km
            itrs = _itrs(estimate)
            sub = ecef_to_geodetic(itrs)
            for number, (lat, lon) in enumerate(points):
                distance = great_circle_km(sub.latitude_deg, sub.longitude_deg, lat, lon)
                closest = min(closest, distance)
                if distance <= self.settings.swath_half_width_km:
                    covered[number] = True
        key = f"{station}|{start.isoformat()}|{end.isoformat()}|{self.satellite_arn}"
        elevation = item.get("maximumElevation") or {}
        return ContactCandidate(
            candidate_id="cand-" + hashlib.sha256(key.encode()).hexdigest()[:12],
            ground_station=station,
            start=start,
            end=end,
            max_elevation_deg=float(elevation.get("value", 0.0)),
            coverage_fraction=sum(covered) / len(covered),
            closest_approach_km=closest,
            swath_half_width_km=self.settings.swath_half_width_km,
            model=model,
            tle_age_hours=age,
            error_range_km=error,
        )


def _itrs(estimate: Any) -> tuple[float, float, float]:
    from .geometry import state_in_frame
    from .models import StateVector

    state = StateVector(estimate.position_km, estimate.velocity_km_s, estimate.frame)
    return state_in_frame(state, "ITRS", estimate.time).position_km


# --------------------------------------------------------------------------------------------- approval
class Approver(Protocol):
    """A human decision. It must not be reachable from model output."""

    def approve(self, summary: str, code: str, ttl_seconds: int) -> str | None:
        """Return the approver's name, or None to deny."""


class TerminalApprover:
    """Ask the person at the local terminal. Reads /dev/tty, so the model's tool input cannot answer it."""

    def approve(self, summary: str, code: str, ttl_seconds: int) -> str | None:
        with contextlib.ExitStack() as stack:
            try:
                tty_in = stack.enter_context(open("/dev/tty"))  # noqa: SIM115
                tty_out = stack.enter_context(open("/dev/tty", "w"))  # noqa: SIM115
            except OSError:
                return None
            tty_out.write(f"\n=== Approval needed ===\n{summary}\n")
            tty_out.write(f"Type {code} within {ttl_seconds} s to approve; anything else denies: ")
            tty_out.flush()
            ready, _, _ = select.select([tty_in], [], [], ttl_seconds)
            if not ready:
                tty_out.write("\nTimed out: denied.\n")
                return None
            answer = tty_in.readline().strip()
        return getpass.getuser() if answer == code else None


# --------------------------------------------------------------------------------------------- tasking
@dataclass
class _Held:
    candidate: ContactCandidate
    created: datetime


@dataclass(frozen=True)
class _Review:
    """Everything a person is shown before deciding, and what booking needs afterwards."""

    candidate: ContactCandidate
    profile: Mapping[str, Any]
    digest: str
    code: str
    summary: str
    start_receiver: datetime
    stop_receiver: datetime


@dataclass
class ContactTasker:
    settings: GroundStationSettings
    clients: AwsClients
    planner: ContactPlanner
    approver: Approver
    now: Any = field(default=lambda: datetime.now(UTC))
    audit_log: list[dict[str, Any]] = field(default_factory=list)
    purchasing: Any = field(default_factory=LocalSwitch)
    _candidates: dict[str, _Held] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    CANDIDATE_TTL = timedelta(minutes=30)

    def _audit(self, event: str, **detail: Any) -> None:
        self.audit_log.append({"time": self.now().isoformat(), "event": event, **detail})

    def _require_live(self) -> None:
        if not self.settings.live:
            raise GroundStationError("live Ground Station tasking is off; set ORBITS_GS_LIVE=true to use it")

    def _purchase_gate(self, minutes: float) -> float:
        """Refuse unless the purchasing switch is on and the price is known. Returns the price in USD."""
        try:
            require_on(self.purchasing.status(), "a Ground Station contact")
            # AWS meters whole minutes and rounds each contact up.
            return require_price(self.settings.contact_rate_usd_per_minute * math.ceil(minutes - 1e-9), "this contact")
        except PurchasingError as exc:
            self._audit("purchase_refused", reason=str(exc))
            raise GroundStationError(str(exc)) from exc

    def _profile(self) -> Mapping[str, Any]:
        profile = self.clients.groundstation.get_mission_profile(
            missionProfileId=self.settings.mission_profile_arn.rsplit("/", 1)[1]
        )
        verify_downlink_only(profile)
        return profile  # type: ignore[no-any-return]

    def _destination(self, profile: Mapping[str, Any] | None = None) -> DestinationStatus:
        return verify_data_destination(
            self.clients.groundstation,
            profile or self._profile(),
            ec2=self.clients.ec2,
            s3=getattr(self.clients, "s3", None),
            ssm=getattr(self.clients, "ssm", None),
            receiver_instance_id=self.settings.receiver_instance_id,
        )

    def preflight(self) -> DestinationStatus:
        """Check that a reservation has a confirmed data destination."""
        return self._destination()

    def describe(self) -> dict[str, Any]:
        return {
            "live_aws_ground_station": self.settings.live,
            "satellite_command_paths": [],
            "uplink": False,
            "satellite_norad_id": self.settings.norad_id,
            "ground_station": self.settings.ground_station,
            "ground_stations": list(self.settings.stations),
            "max_contact_seconds": self.settings.max_contact_seconds,
            "max_pending_contacts": self.settings.max_pending_contacts,
            "approval": "a person at the local terminal must type a one-time code; the model cannot answer it",
            "receiver_managed": bool(self.settings.receiver_instance_id),
            "pipeline_rule": self.settings.pipeline_rule_name or None,
        }

    def plan(self, region: Region, *, hours: float = 24.0, min_coverage: float = 0.5) -> list[ContactCandidate]:
        self._require_live()
        self._profile()
        found = self.planner.plan(region, start=self.now(), hours=hours, min_coverage=min_coverage)
        with self._lock:
            now = self.now()
            self._candidates = {c.candidate_id: _Held(c, now) for c in found}
        self._audit("plan", region=region.as_list(), candidates=[c.candidate_id for c in found])
        return found

    def _pending(self) -> int:
        """Pending contacts across every allowed station, so the cap cannot be dodged by switching station."""
        now = self.now()
        total = 0
        for station in self.settings.stations:
            page = self.clients.groundstation.list_contacts(
                statusList=["SCHEDULING", "SCHEDULED", "PASS", "PREPASS"],
                missionProfileArn=self.settings.mission_profile_arn,
                satelliteArn=self.planner.satellite_arn,
                groundStation=station,
                startTime=now - timedelta(hours=1),
                endTime=now + timedelta(days=14),
                maxResults=100,
            )
            total += len(page.get("contactList", []))
        return total

    def _schedule_times(self, candidate: ContactCandidate, profile: Mapping[str, Any]) -> tuple[datetime, datetime]:
        pre = int(profile.get("contactPrePassDurationSeconds", 240))
        post = int(profile.get("contactPostPassDurationSeconds", 180))
        start = candidate.start - timedelta(seconds=pre, minutes=self.settings.receiver_lead_minutes)
        stop = candidate.end + timedelta(seconds=post, minutes=self.settings.receiver_stop_minutes)
        return start, stop

    def _receiver_summary(self) -> str:
        if not self.settings.receiver_instance_id:
            return "Receiver: not managed here (it must already be running for the contact)."
        info = self.clients.ec2.describe_instances(InstanceIds=[self.settings.receiver_instance_id])
        instance = info["Reservations"][0]["Instances"][0]
        return (
            f"Receiver {self.settings.receiver_instance_id} ({instance['InstanceType']}, now "
            f"{instance['State']['Name']}) will be started before and stopped after the contact."
        )

    def candidate(self, candidate_id: str) -> ContactCandidate:
        """A candidate from the last plan. Raises if it is unknown or too old."""
        with self._lock:
            held = self._candidates.get(candidate_id)
        if held is None or self.now() - held.created > self.CANDIDATE_TTL:
            raise GroundStationError("unknown or expired candidate_id; run plan again")
        return held.candidate

    def reserve(
        self, candidate_id: str, *, requested_by: str = "agent", enable_pipeline_rule: bool = False
    ) -> dict[str, Any]:
        self._require_live()
        review = self._review(candidate_id, requested_by, enable_pipeline_rule)
        approved_by = self.approver.approve(review.summary, review.code, self.settings.approval_ttl_seconds)
        if approved_by is None:
            self._audit("reserve_denied", candidate=candidate_id, digest=review.digest[:16])
            return {"status": "denied", "reason": "no human approval", "candidate_id": candidate_id}
        return self._book(
            review, approved_by, requested_by, enable_pipeline_rule, review.start_receiver, review.stop_receiver
        )

    def authorize(self, candidate_id: str, *, requested_by: str = "agent") -> dict[str, Any]:
        """Ask the person, and return the facts of an approved window. Books nothing.

        The caller turns an approval into a grant that a gateway tool can use once. Receiver and pipeline-rule
        choices are not part of a grant: the gateway tool decides those from its own settings.
        """
        self._require_live()
        review = self._review(candidate_id, requested_by, False)
        approved_by = self.approver.approve(review.summary, review.code, self.settings.approval_ttl_seconds)
        if approved_by is None:
            self._audit("authorize_denied", candidate=candidate_id, digest=review.digest[:16])
            return {"status": "denied", "reason": "no human approval", "candidate_id": candidate_id}
        self._audit("authorized", candidate=candidate_id, approved_by=approved_by, digest=review.digest[:16])
        return {
            "status": "approved",
            "approved_by": approved_by,
            "digest": review.digest,
            "ground_station": review.candidate.ground_station,
            "start": review.candidate.start,
            "end": review.candidate.end,
        }

    def _review(self, candidate_id: str, requested_by: str, enable_pipeline_rule: bool) -> _Review:
        with self._lock:
            held = self._candidates.get(candidate_id)
        if held is None or self.now() - held.created > self.CANDIDATE_TTL:
            raise GroundStationError("unknown or expired candidate_id; run plan again")
        candidate = held.candidate
        if candidate.start <= self.now() + timedelta(minutes=2):
            raise GroundStationError("contact starts too soon to reserve")
        price = self._purchase_gate((candidate.end - candidate.start).total_seconds() / 60)
        profile = self._profile()
        destination = self._destination(profile)
        if not destination.confirmed:
            raise GroundStationError(f"no confirmed data destination: {destination.detail}")
        still = [
            w
            for w in self.planner.available_windows(
                candidate.start - timedelta(minutes=1), candidate.end + timedelta(minutes=1), candidate.ground_station
            )
            if _utc(w["startTime"]) <= candidate.start and _utc(w["endTime"]) >= candidate.end
        ]
        if not still:
            raise GroundStationError("that window is no longer available; run plan again")
        if self._pending() >= self.settings.max_pending_contacts:
            raise GroundStationError(f"already {self.settings.max_pending_contacts} pending contacts; cancel one first")
        rule_note = ""
        if enable_pipeline_rule:
            if not self.settings.pipeline_rule_name:
                raise GroundStationError("no pipeline rule is configured")
            rule_note = (
                f"\nWill ENABLE EventBridge rule {self.settings.pipeline_rule_name} (starts the processing pipeline)."
            )
        start_receiver, stop_receiver = self._schedule_times(candidate, profile)
        request = {
            "mission_profile_arn": self.settings.mission_profile_arn,
            "satellite_norad": self.settings.norad_id,
            "ground_station": candidate.ground_station,
            "start": candidate.start.isoformat(),
            "end": candidate.end.isoformat(),
            "receiver": self.settings.receiver_instance_id,
            "enable_pipeline_rule": enable_pipeline_rule,
            "requested_by": requested_by,
        }
        digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        code = digest[:6]
        minutes = (candidate.end - candidate.start).total_seconds() / 60
        elsewhere = (
            f"\nNOT the primary station ({self.settings.ground_station}). Data is delivered by the same mission "
            f"profile; make sure it can deliver from {candidate.ground_station}."
            if candidate.ground_station != self.settings.ground_station
            else ""
        )
        basis = (
            f"{math.ceil(minutes - 1e-9)} billed min at {money(self.settings.contact_rate_usd_per_minute)} per minute"
        )
        cost_line = warning("This contact", price, basis)
        summary = (
            f"Reserve a real AWS Ground Station contact (downlink only, NOAA-20 / JPSS-1).\n"
            f"Station {candidate.ground_station}, {candidate.start:%Y-%m-%d %H:%M}Z to {candidate.end:%H:%M}Z "
            f"({minutes:.1f} min), max elevation {candidate.max_elevation_deg:.0f} deg.\n"
            f"Estimated region coverage {candidate.coverage_fraction:.0%} (model estimate).\n"
            f"{cost_line}{elsewhere}\n"
            f"Data destination: {destination.detail}\n"
            f"{self._receiver_summary()}{rule_note}\nRequested by: {requested_by}. Request digest {digest[:16]}."
        )
        return _Review(candidate, profile, digest, code, summary, start_receiver, stop_receiver)

    def _book(
        self,
        review: _Review,
        approved_by: str,
        requested_by: str,
        enable_pipeline_rule: bool,
        start_receiver: datetime,
        stop_receiver: datetime,
    ) -> dict[str, Any]:
        candidate, digest = review.candidate, review.digest
        self._purchase_gate((candidate.end - candidate.start).total_seconds() / 60)  # it may have been turned off
        destination = self._destination()
        if not destination.confirmed:
            raise GroundStationError(f"data destination is no longer confirmed: {destination.detail}")
        reserved = self.clients.groundstation.reserve_contact(
            missionProfileArn=self.settings.mission_profile_arn,
            satelliteArn=self.planner.satellite_arn,
            groundStation=candidate.ground_station,
            startTime=candidate.start,
            endTime=candidate.end,
            tags={"orbits-request": digest[:32], "orbits-approved-by": approved_by[:64]},
        )
        contact_id = str(reserved["contactId"])
        self._audit("reserved", contact_id=contact_id, approved_by=approved_by, digest=digest[:16])
        result: dict[str, Any] = {
            "status": "reserved",
            "contact_id": contact_id,
            "start": candidate.start.isoformat(),
            "end": candidate.end.isoformat(),
            "approved_by": approved_by,
            "request_digest": digest[:16],
        }
        try:
            result["receiver"] = self._schedule_receiver(contact_id, start_receiver, stop_receiver)
            if enable_pipeline_rule:
                self.clients.events.enable_rule(Name=self.settings.pipeline_rule_name)
                result["pipeline_rule"] = "ENABLED"
        except Exception as exc:
            # Do not leave a paid contact behind a broken setup.
            self.clients.groundstation.cancel_contact(contactId=contact_id)
            self._delete_schedules(contact_id)
            self._audit("reservation_rolled_back", contact_id=contact_id, error=type(exc).__name__)
            raise GroundStationError(f"reservation cancelled because setup failed: {type(exc).__name__}") from exc
        result["next"] = "After the contact completes the pipeline runs if its rule is enabled; use status."
        return result

    def _schedule_names(self, contact_id: str) -> tuple[str, str]:
        short = contact_id.replace("-", "")[:12]
        return f"orbits-gs-start-{short}", f"orbits-gs-stop-{short}"

    def _schedule_receiver(self, contact_id: str, start: datetime, stop: datetime) -> dict[str, str]:
        if not self.settings.receiver_instance_id:
            return {"managed": "no"}
        out: dict[str, str] = {}
        start_name, stop_name = self._schedule_names(contact_id)
        payload = json.dumps({"InstanceIds": [self.settings.receiver_instance_id]})
        if start <= self.now() + timedelta(minutes=1):
            self.clients.ec2.start_instances(InstanceIds=[self.settings.receiver_instance_id])
            out["start"] = "started now (contact is soon)"
        else:
            self._create_schedule(start_name, start, "startInstances", payload)
            out["start"] = f"{start_name} at {start.isoformat()}"
        self._create_schedule(stop_name, stop, "stopInstances", payload)
        out["stop"] = f"{stop_name} at {stop.isoformat()}"
        return out

    def _create_schedule(self, name: str, when: datetime, action: str, payload: str) -> None:
        self.clients.scheduler.create_schedule(
            Name=name,
            GroupName=self.settings.scheduler_group,
            ScheduleExpression=f"at({when:%Y-%m-%dT%H:%M:%S})",
            ScheduleExpressionTimezone="UTC",
            FlexibleTimeWindow={"Mode": "OFF"},
            ActionAfterCompletion="DELETE",
            Target={
                "Arn": f"arn:aws:scheduler:::aws-sdk:ec2:{action}",
                "RoleArn": self.settings.scheduler_role_arn,
                "Input": payload,
            },
        )

    def _delete_schedules(self, contact_id: str) -> None:
        for name in self._schedule_names(contact_id):
            with contextlib.suppress(Exception):  # already gone or never created
                self.clients.scheduler.delete_schedule(Name=name, GroupName=self.settings.scheduler_group)

    def cancel(self, contact_id: str) -> dict[str, Any]:
        self._require_live()
        if not _CONTACT_ID.match(contact_id):
            raise GroundStationError("contact_id is malformed")
        contact = self.clients.groundstation.describe_contact(contactId=contact_id)
        if "orbits-request" not in (contact.get("tags") or {}):
            raise GroundStationError("this contact was not reserved by Strands Orbits; refusing to cancel it")
        self.clients.groundstation.cancel_contact(contactId=contact_id)
        self._delete_schedules(contact_id)
        self._audit("cancelled", contact_id=contact_id)
        return {"status": "cancelled", "contact_id": contact_id}

    def status(self, contact_id: str) -> dict[str, Any]:
        self._require_live()
        if not _CONTACT_ID.match(contact_id):
            raise GroundStationError("contact_id is malformed")
        contact = self.clients.groundstation.describe_contact(contactId=contact_id)
        out: dict[str, Any] = {
            "contact_id": contact_id,
            "contact_status": contact.get("contactStatus"),
            "start": str(contact.get("startTime")),
            "end": str(contact.get("endTime")),
        }
        if self.settings.receiver_instance_id:
            out["receiver"] = self._safely(self._receiver_state)
        if self.settings.pipeline_state_machine_arn:
            out["pipeline"] = self._safely(lambda: self._pipeline_run(contact_id))
        if self.settings.geonemo_url:
            out["geonemo"] = self._safely(lambda: self._geonemo(_utc(contact["startTime"]), _utc(contact["endTime"])))
        return out

    @staticmethod
    def _safely(call: Any) -> Any:
        try:
            return call()
        except Exception as exc:  # noqa: BLE001 - one failing lookup must not hide the others
            return {"error": type(exc).__name__}

    def _receiver_state(self) -> str:
        info = self.clients.ec2.describe_instances(InstanceIds=[self.settings.receiver_instance_id])
        return str(info["Reservations"][0]["Instances"][0]["State"]["Name"])

    def _pipeline_run(self, contact_id: str) -> dict[str, Any]:
        runs = self.clients.stepfunctions.list_executions(
            stateMachineArn=self.settings.pipeline_state_machine_arn, maxResults=25
        )
        for run in runs.get("executions", []):
            detail = self.clients.stepfunctions.describe_execution(executionArn=run["executionArn"])
            try:
                started_for = json.loads(detail.get("input", "{}")).get("contactId")
            except json.JSONDecodeError:
                continue
            if started_for == contact_id:
                result = {"execution": run["name"], "status": run["status"], "started": str(run["startDate"])}
                try:
                    output = json.loads(detail.get("output", "{}"))
                except json.JSONDecodeError:
                    output = {}
                geonemo = output.get("geonemo") if isinstance(output, dict) else None
                if not isinstance(geonemo, dict) and isinstance(output, dict):
                    detail = output.get("detail")
                    geonemo = detail.get("geonemo") if isinstance(detail, dict) else None
                if isinstance(geonemo, dict):
                    result["geonemo"] = geonemo
                    gkb_value = geonemo.get("gkb")
                    gkb: dict[str, Any] = gkb_value if isinstance(gkb_value, dict) else {}
                    try:
                        published = json.loads(gkb.get("response", ""))
                    except (json.JSONDecodeError, TypeError):
                        published = {}
                    if isinstance(published, dict) and published.get("console"):
                        result["gkb_console"] = published["console"]
                return result
        return {"status": "no run yet"}

    def _geonemo(self, start: datetime, end: datetime) -> dict[str, Any]:
        base = self.settings.geonemo_url.rstrip("/")
        body = json.dumps(
            {
                "collection": self.settings.geonemo_collection,
                "when_from": (start - timedelta(hours=1)).isoformat(),
                "when_to": (end + timedelta(hours=2)).isoformat(),
                "limit": 5,
            }
        ).encode()
        request = urllib.request.Request(  # noqa: S310 - loopback only, checked in settings
            base + "/v1/catalog/search",
            body,
            {"Authorization": "Bearer " + self.settings.geonemo_token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
            found = json.loads(response.read())
        records = [
            {"id": r.get("id"), "acquired": (r.get("metadata") or {}).get("acquired_start")}
            for r in found.get("items", [])
        ]
        return {"records": records}


# --------------------------------------------------------------------------------------------- assembly
def build_tasker(
    settings: GroundStationSettings,
    *,
    approver: Approver | None = None,
    clients: AwsClients | None = None,
    tle: TLE | None = None,
    fetcher: FeedFetcher | None = None,
    now: Any = None,
    status: Callable[[str], None] | None = None,
) -> ContactTasker:
    """Wire the planner and tasker. Needs AWS credentials (read for planning) and a fresh public TLE."""

    aws = clients
    if aws is None:
        from .awssetup import require_ready

        require_ready()  # live tasking only starts with a complete setup and a working AWS profile
        aws = aws_clients(settings.region)
    if tle is None:
        url = f"https://celestrak.org/NORAD/elements/gp.php?CATNR={settings.norad_id}&FORMAT=2le"
        notify = status or (lambda _message: None)

        def retrying(attempt: int, total: int, delay: float, exc: Exception) -> None:
            reason = getattr(exc, "reason", None) or str(exc)
            notify(f"Orbit feed request failed ({reason}); retrying in {delay:g}s (attempt {attempt + 1}/{total})...")

        try:
            records = fetch_with_retry(
                fetcher or FeedFetcher(timeout_seconds=15.0),
                url,
                attempts=3,
                on_retry=retrying,
            ).records
        except Exception as exc:
            reason = getattr(exc, "reason", None) or str(exc)
            if isinstance(exc, FeedRejected) and exc.reason not in TRANSIENT_FEED_REASONS:
                raise GroundStationError(f"could not fetch NOAA-20 orbit data ({reason})") from exc
            raise GroundStationError(
                f"could not fetch NOAA-20 orbit data after 3 attempts ({reason}); "
                "check the network or celestrak.org and try again"
            ) from exc
        tle = next(iter(records), None)
        if tle is None:
            raise GroundStationError("no orbit record was returned for the satellite")
    if int(tle.line1[2:7]) != settings.norad_id:
        raise GroundStationError("the orbit record is for a different satellite")
    match = _find_satellite(aws.groundstation, settings.norad_id)
    if match is None:
        raise GroundStationError("the satellite is not onboarded to this AWS account")
    profile = aws.groundstation.get_mission_profile(missionProfileId=settings.mission_profile_arn.rsplit("/", 1)[1])
    verify_downlink_only(profile)
    sim = Simulation("sgp4", max_tle_age_hours=settings.max_tle_age_hours)
    name = f"NORAD-{settings.norad_id}"
    sim.add_satellite(name, replace_name(tle, name))
    planner = ContactPlanner(
        settings,
        aws,
        sim,
        name,
        satellite_arn=match["satelliteArn"],
        minimum_seconds=int(profile.get("minimumViableContactDurationSeconds", 180)),
    )
    extra: dict[str, Any] = {} if now is None else {"now": now}
    return ContactTasker(settings, aws, planner, approver or TerminalApprover(), **extra)


def _find_satellite(groundstation: Any, norad_id: int) -> Mapping[str, Any] | None:
    token: str | None = None
    while True:
        page = groundstation.list_satellites(**({"nextToken": token} if token else {}))
        for item in page.get("satellites", []):
            if item.get("noradSatelliteID") == norad_id:
                return item  # type: ignore[no-any-return]
        token = page.get("nextToken")
        if not token:
            return None


def replace_name(tle: TLE, name: str) -> TLE:
    return TLE(tle.line1, tle.line2, name)


def _boolean_arg(value: Any) -> bool:
    return value is True or str(value).strip().lower() in {"1", "true", "yes"}


def ground_station_tool(tasker: ContactTasker, identity: IdentityService | None = None) -> Any:
    """A Strands tool for live, human-approved, downlink-only contact tasking."""

    @tool(
        name="orbits_ground_station",
        description=(
            "Plan and reserve REAL AWS Ground Station downlink contacts for NOAA-20 / JPSS-1 (VIIRS). "
            "Actions: describe, plan, reserve, status, cancel. 'plan' needs region_json [west,south,east,north] "
            "and hours_ahead; it returns candidates with estimated coverage. 'reserve' needs a candidate_id from "
            "'plan' and always waits for a person to approve on the local terminal; never claim a reservation "
            "happened unless the result says status 'reserved'. Downlink only: no command path to any satellite."
        ),
    )
    def ground_station(
        action: str,
        region_json: str = "",
        hours_ahead: float = 24.0,
        min_coverage: float = 0.5,
        candidate_id: str = "",
        contact_id: str = "",
        enable_pipeline_rule: bool = False,
        token: str = "",
    ) -> dict[str, Any]:
        """Run one Ground Station action.

        Args:
            token: The caller's signed identity token. Required for reserve when an identity service is set.
        """
        if action == "describe":
            return tasker.describe()
        if action == "plan":
            found = tasker.plan(
                Region.from_json(region_json), hours=float(hours_ahead), min_coverage=float(min_coverage)
            )
            result: dict[str, Any] = {"candidates": [c.as_dict() for c in found], "count": len(found)}
            if tasker.planner.skipped:
                result["stations_not_queried"] = dict(tasker.planner.skipped)
            return result
        if action == "reserve":
            requested_by = "agent"
            if identity is not None:
                try:
                    requested_by = identity.authorize(token).subject
                except IdentityError as exc:
                    return {"status": "denied", "reason": f"identity denied: {exc}"}
            elif _boolean(os.environ, "ORBITS_REQUIRE_IDENTITY", False):
                return {"status": "denied", "reason": "identity service required"}
            if not candidate_id:
                raise ValueError("candidate_id is required")
            return tasker.reserve(
                candidate_id, requested_by=requested_by, enable_pipeline_rule=_boolean_arg(enable_pipeline_rule)
            )
        if action == "status":
            return tasker.status(contact_id)
        if action == "cancel":
            return tasker.cancel(contact_id)
        raise ValueError(f"unsupported action {action!r}")

    return ground_station
