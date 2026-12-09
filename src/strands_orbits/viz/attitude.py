"""Nadir-pointing attitude frames for the visual: demo attitude model, not a flight model.

Basilisk (optional, ``ORBITS_ENABLE_BASILISK=true``) runs a rigid hub with point-mass Earth gravity,
``hillPoint`` guidance, ``attTrackingError`` and ``mrpFeedback`` torque control. Without it, frames
use kinematic nadir pointing labelled ``kinematic (not Basilisk)``. Simulation only: no command path.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from strands_orbits.config import OrbitsConfig
from strands_orbits.errors import BackendUnavailable, PropagationError
from strands_orbits.models import StateVector

DEMO_NOTE = "demo attitude model, not a flight model"
KINEMATIC_MODEL = "kinematic (not Basilisk)"
BASILISK_MODEL = "Basilisk (hillPoint + mrpFeedback demo)"
MAX_SAMPLES = 5000
MAX_SPAN_SECONDS = 6 * 3600.0
# Basilisk flies its own point-mass orbit; past ~2 h it drifts toward 1 deg from the sample nadir.
BASILISK_MAX_SPAN_SECONDS = 2 * 3600.0
BASILISK_STEP_SECONDS = 0.5
# Hub start attitude and rate, taken from Basilisk's scenarioAttitudeGuidance example.
_INITIAL_SIGMA_BN = (0.1, 0.2, -0.3)
_INITIAL_OMEGA_BN_B = (0.001, -0.01, 0.03)
_INERTIA = (900.0, 0.0, 0.0, 0.0, 800.0, 0.0, 0.0, 0.0, 600.0)

Quaternion = tuple[float, float, float, float]
Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class AttitudeFrame:
    """Body attitude at one sample. Demo attitude model, not a flight model.

    ``quaternion_bn`` is scalar-first, body relative to the sample's inertial ``frame``. Body +X
    is the nadir boresight, +Z the orbit normal. ``pointing_error_deg`` is None for kinematic frames.
    """

    t_seconds: float
    quaternion_bn: Quaternion
    frame: str
    model: str
    pointing_error_deg: float | None
    note: str = DEMO_NOTE


def _unit(v: Sequence[float]) -> Vec3:
    norm = math.sqrt(sum(c * c for c in v))
    if not math.isfinite(norm) or norm == 0.0:
        raise ValueError("state vector must be finite and non-zero")
    return (v[0] / norm, v[1] / norm, v[2] / norm)


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _canonical(q: Sequence[float]) -> Quaternion:
    norm = math.sqrt(sum(c * c for c in q))
    sign = -1.0 if q[0] < 0 else 1.0
    return (sign * q[0] / norm, sign * q[1] / norm, sign * q[2] / norm, sign * q[3] / norm)


def _nadir_dcm(state: StateVector) -> tuple[Vec3, Vec3, Vec3]:
    """Rows of [BN]: body axes in inertial components (+X nadir, +Y anti-velocity side, +Z orbit normal)."""

    r_hat = _unit(state.position_km)
    h_hat = _unit(_cross(r_hat, _unit(state.velocity_km_s)))
    theta_hat = _cross(h_hat, r_hat)
    return (
        (-r_hat[0], -r_hat[1], -r_hat[2]),
        (-theta_hat[0], -theta_hat[1], -theta_hat[2]),
        h_hat,
    )


def _dcm_to_quaternion(c: tuple[Vec3, Vec3, Vec3]) -> Quaternion:
    """Shepperd's method; returns a unit, scalar-first quaternion with q0 >= 0."""

    trace = c[0][0] + c[1][1] + c[2][2]
    squares = (
        (1.0 + trace) / 4.0,
        (1.0 + 2.0 * c[0][0] - trace) / 4.0,
        (1.0 + 2.0 * c[1][1] - trace) / 4.0,
        (1.0 + 2.0 * c[2][2] - trace) / 4.0,
    )
    i = max(range(4), key=squares.__getitem__)
    q = [0.0] * 4
    q[i] = math.sqrt(squares[i])
    products = {
        (0, 1): (c[1][2] - c[2][1]) / 4.0,
        (0, 2): (c[2][0] - c[0][2]) / 4.0,
        (0, 3): (c[0][1] - c[1][0]) / 4.0,
        (1, 2): (c[0][1] + c[1][0]) / 4.0,
        (1, 3): (c[2][0] + c[0][2]) / 4.0,
        (2, 3): (c[1][2] + c[2][1]) / 4.0,
    }
    for (a, b), value in products.items():
        if a == i:
            q[b] = value / q[i]
        elif b == i:
            q[a] = value / q[i]
    return _canonical(q)


def _mrp_to_quaternion(sigma: Sequence[float]) -> Quaternion:
    """MRP set to a unit, scalar-first quaternion with q0 >= 0."""

    s2 = sum(c * c for c in sigma)
    return _canonical(((1.0 - s2) / (1.0 + s2), *(2.0 * c / (1.0 + s2) for c in sigma)))


def _boresight(q: Quaternion) -> Vec3:
    """Body +X axis in inertial components (first row of [BN])."""

    q0, q1, q2, q3 = q
    return (q0 * q0 + q1 * q1 - q2 * q2 - q3 * q3, 2.0 * (q1 * q2 + q0 * q3), 2.0 * (q1 * q3 - q0 * q2))


def _pointing_error_deg(q: Quaternion, position_km: Sequence[float]) -> float:
    axis, nadir = _unit(_boresight(q)), _unit([-c for c in position_km])
    cosine = sum(a * b for a, b in zip(axis, nadir, strict=True))
    return math.degrees(math.atan2(math.sqrt(sum(c * c for c in _cross(axis, nadir))), cosine))


def _validate(samples: Sequence[tuple[float, StateVector]]) -> None:
    if not samples or len(samples) > MAX_SAMPLES:
        raise ValueError(f"need 1 to {MAX_SAMPLES} samples")
    times = [t for t, _ in samples]
    if times[0] != 0.0 or any(not math.isfinite(t) for t in times):
        raise ValueError("sample times must be finite seconds starting at 0")
    if any(b <= a for a, b in zip(times, times[1:], strict=False)):
        raise ValueError("sample times must strictly increase")
    if times[-1] > MAX_SPAN_SECONDS:
        raise ValueError(f"samples may span at most {MAX_SPAN_SECONDS:.0f} s")
    if {state.frame.upper() for _, state in samples} not in ({"TEME"}, {"GCRS"}):
        raise ValueError("all samples must share one inertial frame (TEME or GCRS)")


def kinematic_nadir_frames(samples: Sequence[tuple[float, StateVector]]) -> list[AttitudeFrame]:
    """Exact nadir pointing from each sample's own state. Labelled ``kinematic (not Basilisk)``."""

    _validate(samples)
    return [
        AttitudeFrame(t, _dcm_to_quaternion(_nadir_dcm(state)), state.frame, KINEMATIC_MODEL, None)
        for t, state in samples
    ]


def basilisk_nadir_frames(samples: Sequence[tuple[float, StateVector]]) -> list[AttitudeFrame]:
    """Run the Basilisk hub seeded from ``samples[0]`` and report its attitude at each sample time.

    Basilisk integrates its own point-mass orbit from the first state; pointing error is measured
    against each sample's nadir. Frames report the last 0.5 s step at or before each sample time.
    Raises BackendUnavailable when ``bsk`` is not installed.
    """

    _validate(samples)
    if samples[-1][0] > BASILISK_MAX_SPAN_SECONDS:
        raise ValueError(f"Basilisk attitude runs may span at most {BASILISK_MAX_SPAN_SECONDS:.0f} s")
    try:
        from Basilisk.architecture import messaging
        from Basilisk.fswAlgorithms import attTrackingError, hillPoint, mrpFeedback
        from Basilisk.simulation import extForceTorque, simpleNav, spacecraft
        from Basilisk.utilities import SimulationBaseClass, macros, simIncludeGravBody
    except ImportError as exc:
        raise BackendUnavailable("Basilisk is not installed; install the 'basilisk' extra") from exc

    initial = samples[0][1]
    try:
        sim: Any = SimulationBaseClass.SimBaseClass()
        sim.CreateNewProcess("attitude").addTask(sim.CreateNewTask("dyn", macros.sec2nano(BASILISK_STEP_SECONDS)))
        hub = spacecraft.Spacecraft()
        hub.ModelTag = "demoHub"
        hub.hub.mHub = 750.0
        hub.hub.r_BcB_B = [[0.0], [0.0], [0.0]]
        hub.hub.IHubPntBc_B = [list(_INERTIA[0:3]), list(_INERTIA[3:6]), list(_INERTIA[6:9])]
        hub.hub.r_CN_NInit = [c * 1000.0 for c in initial.position_km]
        hub.hub.v_CN_NInit = [c * 1000.0 for c in initial.velocity_km_s]
        hub.hub.sigma_BNInit = [[c] for c in _INITIAL_SIGMA_BN]
        hub.hub.omega_BN_BInit = [[c] for c in _INITIAL_OMEGA_BN_B]
        gravity = simIncludeGravBody.gravBodyFactory()
        gravity.createEarth().isCentralBody = True
        gravity.addBodiesTo(hub)
        torquer = extForceTorque.ExtForceTorque()
        hub.addDynamicEffector(torquer)
        nav = simpleNav.SimpleNav()
        nav.scStateInMsg.subscribeTo(hub.scStateOutMsg)
        guidance = hillPoint.hillPoint()
        guidance.transNavInMsg.subscribeTo(nav.transOutMsg)
        earth_msg = messaging.EphemerisMsg().write(messaging.EphemerisMsgPayload())
        guidance.celBodyInMsg.subscribeTo(earth_msg)
        error = attTrackingError.attTrackingError()
        error.sigma_R0R = [0.0, 0.0, 1.0]  # 180 deg about orbit normal: body +X to nadir
        error.attRefInMsg.subscribeTo(guidance.attRefOutMsg)
        error.attNavInMsg.subscribeTo(nav.attOutMsg)
        control = mrpFeedback.mrpFeedback()
        control.guidInMsg.subscribeTo(error.attGuidOutMsg)
        control.K, control.Ki, control.P = 3.5, -1.0, 30.0
        vehicle_msg = messaging.VehicleConfigMsg().write(messaging.VehicleConfigMsgPayload(ISCPntB_B=list(_INERTIA)))
        control.vehConfigInMsg.subscribeTo(vehicle_msg)
        torquer.cmdTorqueInMsg.subscribeTo(control.cmdTorqueOutMsg)
        for model in (hub, torquer, nav, guidance, error, control):
            sim.AddModelToTask("dyn", model)
        sim.InitializeSimulation()
        frames = []
        for t, sample in samples:
            sim.ConfigureStopTime(macros.sec2nano(t))
            sim.ExecuteSimulation()
            state = hub.scStateOutMsg.read()
            q = _mrp_to_quaternion([float(c) for c in state.sigma_BN])
            error_deg = _pointing_error_deg(q, sample.position_km)
            frames.append(AttitudeFrame(t, q, initial.frame, BASILISK_MODEL, error_deg))
    except Exception as exc:
        raise PropagationError(f"Basilisk attitude run failed: {exc}") from exc
    return frames


def nadir_attitude_frames(
    samples: Sequence[tuple[float, StateVector]], *, config: OrbitsConfig | None = None
) -> list[AttitudeFrame]:
    """Basilisk frames when enabled and installed, otherwise kinematic frames. Demo, not a flight model."""

    if (config or OrbitsConfig.from_env()).enable_basilisk:
        try:
            return basilisk_nadir_frames(samples)
        except BackendUnavailable:
            pass
    return kinematic_nadir_frames(samples)
