"""Proof that the designated managed demod receiver can start, come online, and stop.

A person (or an operator script using their own credentials) runs the toggle test. It starts the receiver,
waits for the SSM agent to report Online, checks that the capture service is active, then stops the receiver.
Only a full pass writes a proof record. The Greenlight tool reads the proof and refuses to authorize or reserve
a contact without a fresh one. The agent's credentials cannot write the proof.

This file uses only the standard library, so it also runs inside the gateway Lambda.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

try:  # inside the package
    from .grants import Grant
except ImportError:  # inside the Lambda zip
    from grants import Grant  # type: ignore[import-not-found,no-redef]

PROOF_TTL_SECONDS = 24 * 3600
CAPTURE_SERVICE = "groundstation-frame-capture"


@dataclass(frozen=True)
class ReadinessStatus:
    ready: bool
    detail: str


def proof_key(instance_id: str) -> str:
    return f"receiver-ready-{instance_id}"


def check_proof(store: Any, instance_id: str, now: float) -> ReadinessStatus:
    """Return whether a fresh toggle-test proof exists for this receiver."""
    if not instance_id:
        return ReadinessStatus(False, "no managed demod receiver is designated")
    proof = store.get(proof_key(instance_id))
    if proof is None or proof.expires_at <= now:
        return ReadinessStatus(False, f"receiver {instance_id} has no passing toggle test in the last 24 hours")
    return ReadinessStatus(True, f"receiver {instance_id} passed a toggle test (by {proof.approved_by})")


def live_health(ec2: Any, ssm: Any, instance_id: str) -> ReadinessStatus:
    """Return whether the receiver is running and SSM-online right now."""
    try:
        info = ec2.describe_instances(InstanceIds=[instance_id])
        states = [i["State"]["Name"] for r in info.get("Reservations", []) for i in r.get("Instances", [])]
        if states != ["running"]:
            return ReadinessStatus(False, f"receiver {instance_id} is {states[0] if states else 'missing'}")
        found = ssm.describe_instance_information(Filters=[{"Key": "InstanceIds", "Values": [instance_id]}])
        if not any(i.get("PingStatus") == "Online" for i in found.get("InstanceInformationList", [])):
            return ReadinessStatus(False, f"receiver {instance_id} is running but not SSM-online")
    except Exception as exc:
        return ReadinessStatus(False, f"receiver {instance_id} health is unknown ({type(exc).__name__})")
    return ReadinessStatus(True, f"receiver {instance_id} is running and SSM-online")


def _state(ec2: Any, instance_id: str) -> str:
    info = ec2.describe_instances(InstanceIds=[instance_id])
    return str(info["Reservations"][0]["Instances"][0]["State"]["Name"])


def _wait(check: Callable[[], bool], timeout: float, step: float, sleep: Callable[[float], None]) -> bool:
    waited = 0.0
    while True:
        if check():
            return True
        if waited >= timeout:
            return False
        sleep(step)
        waited += step


def _capture_active(ssm: Any, instance_id: str, timeout: float, sleep: Callable[[float], None]) -> bool:
    sent = ssm.send_command(
        InstanceIds=[instance_id],
        DocumentName="AWS-RunShellScript",
        Parameters={"commands": [f"systemctl is-active {CAPTURE_SERVICE}"]},
    )
    command_id = sent["Command"]["CommandId"]
    result: dict[str, str] = {}

    def done() -> bool:
        try:
            out = ssm.get_command_invocation(CommandId=command_id, InstanceId=instance_id)
        except Exception:
            return False
        if out.get("Status") in {"Success", "Failed", "Cancelled", "TimedOut"}:
            result.update(status=str(out["Status"]), text=str(out.get("StandardOutputContent", "")).strip())
            return True
        return False

    return _wait(done, timeout, 5, sleep) and result.get("status") == "Success" and result.get("text") == "active"


def toggle_test(
    ec2: Any,
    ssm: Any,
    store: Any,
    instance_id: str,
    operator: str,
    *,
    online_timeout: float = 600,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    say: Callable[[str], None] = lambda _m: None,
) -> ReadinessStatus:
    """Start the receiver, confirm it is healthy, stop it, and write a proof only on a full pass."""
    _wait(lambda: _state(ec2, instance_id) != "stopping", 300, 5, sleep)  # a stop in progress is not an error
    state = _state(ec2, instance_id)
    if state != "stopped":
        return ReadinessStatus(False, f"the receiver is {state}; it must be stopped before the toggle test")
    problem = ""
    started = False
    try:
        say("starting receiver")
        ec2.start_instances(InstanceIds=[instance_id])
        started = True
        if not _wait(lambda: _state(ec2, instance_id) == "running", 300, 5, sleep):
            problem = "the receiver did not reach running"
        elif not _wait(lambda: live_health(ec2, ssm, instance_id).ready, online_timeout, 10, sleep):
            problem = "the receiver never became SSM-online"
        elif not _capture_active(ssm, instance_id, 120, sleep):
            problem = f"the {CAPTURE_SERVICE} service is not active"
    finally:
        if started:
            say("stopping receiver")
            ec2.stop_instances(InstanceIds=[instance_id])
    if problem:
        return ReadinessStatus(False, problem)
    if not _wait(lambda: _state(ec2, instance_id) == "stopped", 300, 5, sleep):
        return ReadinessStatus(False, "the receiver did not stop")
    store.put(Grant(proof_key(instance_id), operator[:64], int(clock()) + PROOF_TTL_SECONDS, "toggle-test-passed"))
    return ReadinessStatus(True, f"toggle test passed for {instance_id}")
