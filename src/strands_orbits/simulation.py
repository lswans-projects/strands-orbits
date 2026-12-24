"""One simulated constellation: time, satellites, policies, and checks."""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, ClassVar, Protocol

from .backend import OrbitBackend, load_backend
from .beacon import BeaconDecision, BeaconFrequencyGuard, BeaconReferenceDatabase
from .communication import CommunicationModel
from .config import OrbitsConfig
from .errors import AnomalyDetected, PropagationError, TLEAgeExceeded
from .geometry import as_utc, state_in_frame
from .models import (
    Action,
    AnomalyFlag,
    GroundStation,
    Observation,
    PassSearchResult,
    PositionEstimate,
    RunResult,
    StateVector,
)
from .passes import find_passes
from .policy import CallablePolicy, Policy, PolicyCallable
from .safety import (
    EmergencyStop,
    PayloadModel,
    PayloadPowerModel,
    PowerModel,
    PowerStatus,
    StaticPowerModel,
    sanitize_log_text,
)
from .tle import TLE

_ERROR_BASIS = "demo planning envelope, not a covariance or guaranteed bound"


def _error_range_km(age_hours: float) -> tuple[float, float]:
    age_days = abs(age_hours) / 24.0
    return (0.0, max(1.0, 1.0 + age_days))


def _state_is_finite(state: StateVector) -> bool:
    return all(math.isfinite(value) for value in (*state.position_km, *state.velocity_km_s))


class QueueProcessor(Protocol):
    def process_queue(self, now: datetime) -> object:
        """Deliver commands that are due at the current simulation time."""


class Simulation:
    """A world of simulated satellites. No real-satellite send path exists."""

    _default: ClassVar[Simulation | None] = None
    _lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        backend: str | OrbitBackend = "sgp4",
        *,
        start_time: datetime | None = None,
        config: OrbitsConfig | None = None,
        max_tle_age_hours: float | None = None,
        anomaly_threshold_km: float | None = None,
        enable_basilisk: bool | None = None,
        power_model: PowerModel | None = None,
        payload_model: PayloadModel | None = None,
        payload_power_watts: float = 20.0,
        communication: CommunicationModel | None = None,
        beacon_reference: BeaconReferenceDatabase | None = None,
        beacon_frequencies: Mapping[str, int] | None = None,
    ) -> None:
        settings = config or OrbitsConfig.from_env()
        if enable_basilisk is not None:
            settings = replace(settings, enable_basilisk=enable_basilisk)
        self.config = settings
        self.backend = backend if isinstance(backend, OrbitBackend) else load_backend(backend, config=settings)
        self.max_tle_age_hours = settings.max_tle_age_hours if max_tle_age_hours is None else max_tle_age_hours
        self.anomaly_threshold_km = (
            settings.anomaly_threshold_km if anomaly_threshold_km is None else anomaly_threshold_km
        )
        if not math.isfinite(self.max_tle_age_hours) or self.max_tle_age_hours <= 0:
            raise ValueError("max_tle_age_hours must be finite and greater than zero")
        if not math.isfinite(self.anomaly_threshold_km) or self.anomaly_threshold_km <= 0:
            raise ValueError("anomaly_threshold_km must be finite and greater than zero")
        self._satellites: dict[str, Satellite] = {}
        self._time = as_utc(start_time) if start_time is not None else None
        self._action_log: list[Action] = []
        self._gate: Callable[[Action], object] | None = None
        self._closed = False
        self.power_model: PowerModel = power_model or StaticPowerModel(100.0)
        self.payload_model: PayloadModel = payload_model or PayloadPowerModel(payload_power_watts)
        self.emergency_stop = EmergencyStop()
        self.link_available = True
        self.safe_mode = False
        self.link_generation = 0
        self.safety_log: list[dict[str, object]] = []
        self.communication = communication or CommunicationModel()
        self._command_services: list[QueueProcessor] = []
        self._safe_mode_before_estop: bool | None = None
        self._link_available_before_estop: bool | None = None
        self.beacon_reference = beacon_reference or BeaconReferenceDatabase()
        self.beacon_guard = BeaconFrequencyGuard(self.beacon_reference)
        self._beacon_frequencies: dict[str, int] = {}
        for satellite, frequency_hz in (beacon_frequencies or {}).items():
            if isinstance(frequency_hz, bool) or not isinstance(frequency_hz, int) or frequency_hz <= 0:
                raise ValueError("beacon frequency must be a positive integer number of Hz")
            self._beacon_frequencies[str(satellite)] = frequency_hz

    @classmethod
    def default(cls) -> Simulation:
        with cls._lock:
            if cls._default is None or cls._default._closed:
                cls._default = cls()
            return cls._default

    @property
    def is_default(self) -> bool:
        return Simulation._default is self

    @property
    def backend_name(self) -> str:
        return self.backend.name

    @property
    def tool(self) -> Any:
        """This simulation as a Strands tool (imports strands on first use)."""

        from .tools import simulation_tool

        return simulation_tool(self)

    @property
    def satellites(self) -> Mapping[str, Satellite]:
        return dict(self._satellites)

    @property
    def beacon_frequencies(self) -> Mapping[str, int]:
        return dict(self._beacon_frequencies)

    def set_beacon_frequency(
        self,
        satellite: str | Satellite,
        frequency_hz: int,
        *,
        reference_records: int | None = None,
    ) -> BeaconDecision:
        """Assign a beacon frequency and optionally its reference-database count."""
        sat = self._resolve(satellite)
        if isinstance(frequency_hz, bool) or not isinstance(frequency_hz, int) or frequency_hz <= 0:
            raise ValueError("beacon frequency must be a positive integer number of Hz")
        self._beacon_frequencies[sat.name] = frequency_hz
        sat.beacon_frequency_hz = frequency_hz
        if reference_records is not None:
            self.beacon_reference.set_count(frequency_hz, reference_records)
        return self.beacon_decision(sat)

    def set_beacon_reference_count(self, frequency_hz: int, count: int) -> None:
        self.beacon_reference.set_count(frequency_hz, count)

    def beacon_decision(self, satellite: str | Satellite) -> BeaconDecision:
        sat = self._resolve(satellite)
        return self.beacon_guard.check(sat.name, self._beacon_frequencies.get(sat.name), self._beacon_frequencies)

    def _check_beacon(self, satellite: Satellite, action: Action) -> None:
        if action.kind.strip().lower() in {"hold", "noop"}:
            return
        decision = self.beacon_decision(satellite)
        if decision.allowed:
            return
        self.safety_log.append(
            {
                "event": "beacon_frequency_denied",
                "satellite": satellite.name,
                "code": decision.code,
                "reason": decision.reason,
            }
        )
        raise PermissionError(f"Greenlight denied {action.kind!r}: {decision.reason}")

    @property
    def time(self) -> datetime:
        if self._time is None:
            raise RuntimeError("simulation time is not set; add a satellite or pass start_time")
        return self._time

    @property
    def action_log(self) -> tuple[Action, ...]:
        return tuple(self._action_log)

    def power_status(self, satellite: str | Satellite) -> PowerStatus:
        sat = self._resolve(satellite)
        return self.power_model.status(sat, self)

    def set_link_available(self, available: bool) -> None:
        if not isinstance(available, bool):
            raise ValueError("link availability must be boolean")
        if self.emergency_stop.active:
            self._link_available_before_estop = available
            self._safe_mode_before_estop = not available
        if available == self.link_available:
            return
        self.link_available = available
        if not available:
            self.safe_mode = True
            self.link_generation += 1
        else:
            self.safe_mode = False
        self.safety_log.append(
            {
                "event": "link",
                "available": available,
                "generation": self.link_generation,
            }
        )

    def estop(self, reason: str, *, actor: str = "agent") -> None:
        safe_reason = sanitize_log_text(reason, default="stop")
        safe_actor = sanitize_log_text(actor, default="agent")
        if not self.emergency_stop.active:
            self._safe_mode_before_estop = self.safe_mode
            self._link_available_before_estop = self.link_available
        self.emergency_stop.raise_stop(safe_reason, actor=safe_actor)
        self.safe_mode = True
        self.link_available = False
        self.link_generation += 1
        self.safety_log.append({"event": "estop", "reason": safe_reason, "actor": safe_actor})

    def clear_estop(self, human_name: str) -> None:
        was_active = self.emergency_stop.active
        self.emergency_stop.clear(human_name)
        if not was_active:
            return
        if self._safe_mode_before_estop is not None:
            self.safe_mode = self._safe_mode_before_estop
        if self._link_available_before_estop is not None:
            self.link_available = self._link_available_before_estop
        self._safe_mode_before_estop = None
        self._link_available_before_estop = None
        self.safety_log.append(
            {
                "event": "clear_estop",
                "human": sanitize_log_text(human_name, default="human"),
            }
        )

    def set_time(self, when: datetime) -> None:
        self._time = as_utc(when)

    def step(self, seconds: float = 1.0) -> None:
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("step seconds must be finite and non-negative")
        self._time = self.time + timedelta(seconds=seconds)
        for service in self._command_services:
            service.process_queue(self._time)

    def register_command_service(self, service: QueueProcessor) -> None:
        if service not in self._command_services:
            self._command_services.append(service)

    def _attach(self, satellite: Satellite) -> None:
        if satellite.name in self._satellites:
            raise ValueError(f"a satellite named {satellite.name!r} is already in this simulation")
        self._satellites[satellite.name] = satellite
        if self._time is None:
            self._time = satellite.tle.epoch

    def add_satellite(
        self,
        name: str,
        tle: TLE | str,
        line2: str | None = None,
        *,
        beacon_frequency_hz: int | None = None,
        reference_records: int | None = None,
    ) -> Satellite:
        if isinstance(tle, str):
            if line2 is None:
                raise ValueError("line2 is required when line1 is passed as a string")
            tle = TLE(name=name, line1=tle, line2=line2)
        sat = Satellite(name, tle, sim=self)
        if beacon_frequency_hz is not None:
            self.set_beacon_frequency(sat, beacon_frequency_hz, reference_records=reference_records)
        elif reference_records is not None:
            raise ValueError("reference_records needs a beacon frequency")
        return sat

    def _resolve(self, satellite: str | Satellite) -> Satellite:
        if isinstance(satellite, Satellite):
            if self._satellites.get(satellite.name) is not satellite:
                raise ValueError(f"satellite {satellite.name!r} belongs to another simulation")
            return satellite
        try:
            return self._satellites[satellite]
        except KeyError as exc:
            raise KeyError(f"no satellite {satellite!r} in this simulation") from exc

    def _check_tle_age(self, sat: Satellite, when: datetime) -> float:
        age_hours = (when - sat.tle.epoch).total_seconds() / 3600.0
        if abs(age_hours) > self.max_tle_age_hours:
            raise TLEAgeExceeded(abs(age_hours), self.max_tle_age_hours)
        return age_hours

    def _observe(self, satellite: str | Satellite, when: datetime | None = None) -> PositionEstimate:
        sat = self._resolve(satellite)
        instant = as_utc(when) if when is not None else self.time
        age_hours = self._check_tle_age(sat, instant)
        state = self.backend.propagate(sat.tle, instant)
        if not _state_is_finite(state):
            raise PropagationError(f"{self.backend.model} returned a non-finite state")
        return PositionEstimate(
            satellite=sat.name,
            model=self.backend.model,
            frame=state.frame,
            time=instant,
            position_km=state.position_km,
            velocity_km_s=state.velocity_km_s,
            tle_epoch=sat.tle.epoch,
            tle_age_hours=age_hours,
            error_range_km=_error_range_km(age_hours),
            error_basis=_ERROR_BASIS,
        )

    def observe(
        self,
        satellite: str | Satellite,
        when: datetime | None = None,
        *,
        cross_check: str | OrbitBackend | None = None,
    ) -> PositionEstimate:
        estimate = self._observe(satellite, when)
        if cross_check is None:
            return estimate
        report = self.cross_check(satellite, estimate.time, other_backend=cross_check)
        return replace(estimate, anomaly=report)

    def plan(self, satellite: str | Satellite, when: datetime | None = None) -> PositionEstimate:
        """Return a plannable position or raise a fail-closed refusal."""

        return self._observe(satellite, when)

    def _make_backend(self, backend: str | OrbitBackend) -> OrbitBackend:
        return backend if isinstance(backend, OrbitBackend) else load_backend(backend, config=self.config)

    def cross_check(
        self,
        satellite: str | Satellite,
        when: datetime | None = None,
        *,
        other_backend: str | OrbitBackend = "basilisk",
        threshold_km: float | None = None,
    ) -> AnomalyFlag:
        sat = self._resolve(satellite)
        instant = as_utc(when) if when is not None else self.time
        limit = self.anomaly_threshold_km if threshold_km is None else threshold_km
        if not math.isfinite(limit) or limit <= 0:
            raise ValueError("anomaly threshold must be finite and greater than zero")
        self._check_tle_age(sat, instant)
        first = self.backend.propagate(sat.tle, instant)
        other = self._make_backend(other_backend)
        second = other.propagate(sat.tle, instant)
        if not _state_is_finite(first) or not _state_is_finite(second):
            raise PropagationError("backend returned a non-finite state")
        first_gcrs = state_in_frame(first, "GCRS", instant)
        second_gcrs = state_in_frame(second, "GCRS", instant)
        difference = math.sqrt(
            sum((a - b) ** 2 for a, b in zip(first_gcrs.position_km, second_gcrs.position_km, strict=True))
        )
        flagged = difference > limit
        if flagged:
            message = (
                f"ANOMALY: {self.backend.model} and {other.model} differ by {difference:.2f} km, "
                f"over the {limit:.2f} km limit. Do not plan until the models are reconciled."
            )
        else:
            message = (
                f"OK: {self.backend.model} and {other.model} differ by {difference:.2f} km, "
                f"within the {limit:.2f} km limit."
            )
        return AnomalyFlag(
            flagged=flagged,
            difference_km=difference,
            threshold_km=limit,
            model_a=self.backend.model,
            model_b=other.model,
            message=message,
        )

    compare = cross_check

    def require_agreement(
        self,
        satellite: str | Satellite,
        when: datetime | None = None,
        *,
        other_backend: str | OrbitBackend = "basilisk",
        threshold_km: float | None = None,
    ) -> AnomalyFlag:
        report = self.cross_check(
            satellite,
            when,
            other_backend=other_backend,
            threshold_km=threshold_km,
        )
        if report.flagged:
            raise AnomalyDetected(report.message)
        return report

    def find_passes(
        self,
        satellite: str | Satellite,
        station: GroundStation,
        start: datetime,
        end: datetime,
        *,
        step_seconds: float = 60.0,
        elevation_mask_deg: float = 10.0,
        max_samples: int = 100_000,
    ) -> PassSearchResult:
        sat = self._resolve(satellite)
        start_utc = as_utc(start)
        end_utc = as_utc(end)
        self._check_tle_age(sat, start_utc)
        self._check_tle_age(sat, end_utc)
        return find_passes(
            self.backend,
            sat.tle,
            satellite=sat.name,
            station=station,
            start=start_utc,
            end=end_utc,
            step_seconds=step_seconds,
            elevation_mask_deg=elevation_mask_deg,
            max_samples=max_samples,
        )

    def act(self, satellite: str | Satellite, action: Action | Mapping[str, object] | str) -> Action:
        sat = self._resolve(satellite)
        if self.emergency_stop.active:
            raise PermissionError("emergency stop active")
        if isinstance(action, str):
            action = Action(kind=action)
        elif isinstance(action, Mapping):
            action = Action(kind=str(action.get("kind", "action")), parameters=action)
        if not isinstance(action, Action):
            raise TypeError("action must be an Action, mapping, or command kind string")
        action.simulated = True
        action.sent = False
        self._check_beacon(sat, action)
        if self._gate is not None:
            decision = self._gate(action)
            if decision is False or getattr(decision, "allowed", True) is False:
                raise PermissionError(f"command gate denied {action.kind!r}")
        self._action_log.append(action)
        return action

    def run(
        self,
        policies: Mapping[str | Satellite, Policy | PolicyCallable],
        *,
        seconds: float | None = None,
        steps: int | None = None,
        step_seconds: float = 1.0,
        instruction: str | None = None,
    ) -> dict[str, RunResult]:
        if (seconds is None) == (steps is None):
            raise ValueError("pass exactly one of seconds or steps")
        if not math.isfinite(step_seconds) or step_seconds <= 0:
            raise ValueError("step_seconds must be finite and greater than zero")
        if steps is None:
            if seconds is None or not math.isfinite(seconds) or seconds < 0:
                raise ValueError("seconds must be finite and non-negative")
            steps = math.ceil(seconds / step_seconds)
        if steps < 0:
            raise ValueError("steps must be non-negative")

        resolved: list[tuple[Satellite, Policy]] = []
        for key, policy in policies.items():
            sat = self._resolve(key)
            if not isinstance(policy, Policy):
                policy = CallablePolicy(policy)
            policy.reset()
            resolved.append((sat, policy))

        observations: dict[str, list[Observation]] = {sat.name: [] for sat, _ in resolved}
        actions: dict[str, list[Action]] = {sat.name: [] for sat, _ in resolved}
        for _ in range(steps):
            for sat, policy in resolved:
                estimate = self._observe(sat)
                observation = Observation(satellite=sat.name, time=estimate.time, position=estimate)
                action = policy.act(observation, instruction=instruction) or Action("hold")
                self.act(sat, action)
                observations[sat.name].append(observation)
                actions[sat.name].append(action)
            self.step(step_seconds)

        return {
            sat.name: RunResult(
                satellite=sat.name,
                observations=tuple(observations[sat.name]),
                actions=tuple(actions[sat.name]),
            )
            for sat, _ in resolved
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.backend.close()
        self._satellites.clear()
        self._beacon_frequencies.clear()
        if Simulation._default is self:
            Simulation._default = None

    def __enter__(self) -> Simulation:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class Satellite:
    """One simulated satellite attached to a Simulation."""

    def __init__(
        self,
        name: str,
        tle: TLE,
        *,
        sim: Simulation | None = None,
        beacon_frequency_hz: int | None = None,
    ) -> None:
        self.name = name
        self.tle = tle
        self.beacon_frequency_hz: int | None = None
        self.sim = sim or Simulation.default()
        self.sim._attach(self)
        if beacon_frequency_hz is not None:
            self.sim.set_beacon_frequency(self, beacon_frequency_hz)

    def observe(
        self,
        when: datetime | None = None,
        *,
        cross_check: str | OrbitBackend | None = None,
    ) -> PositionEstimate:
        return self.sim.observe(self, when, cross_check=cross_check)

    @property
    def tool(self) -> Any:
        """This satellite as a Strands tool (imports strands on first use)."""

        from .tools import satellite_tool

        return satellite_tool(self)

    def act(self, action: Action | Mapping[str, object] | str, **parameters: object) -> Action:
        if isinstance(action, str):
            action = Action(kind=action, parameters=parameters)
        elif parameters:
            if not isinstance(action, Action):
                raise TypeError("parameters require an Action or a command kind string")
            action = Action(kind=action.kind, parameters={**action.parameters, **parameters})
        return self.sim.act(self, action)

    def find_passes(
        self,
        station: GroundStation,
        start: datetime,
        end: datetime,
        *,
        step_seconds: float = 60.0,
        elevation_mask_deg: float = 10.0,
        max_samples: int = 100_000,
    ) -> PassSearchResult:
        return self.sim.find_passes(
            self,
            station,
            start,
            end,
            step_seconds=step_seconds,
            elevation_mask_deg=elevation_mask_deg,
            max_samples=max_samples,
        )

    def run(
        self,
        policy: Policy | PolicyCallable,
        *,
        seconds: float | None = None,
        steps: int | None = None,
        step_seconds: float = 1.0,
        instruction: str | None = None,
    ) -> RunResult:
        return self.sim.run(
            {self: policy},
            seconds=seconds,
            steps=steps,
            step_seconds=step_seconds,
            instruction=instruction,
        )[self.name]


Constellation = Simulation
