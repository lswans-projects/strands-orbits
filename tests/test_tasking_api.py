import ast
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from strands_orbits import (
    Command,
    CommandResult,
    SimulatedCommandService,
    SimulatedTaskingAPI,
    TaskingAPI,
    TaskResult,
    UnmappedGateResult,
)

API_PATH = Path(__file__).resolve().parents[1] / "src" / "strands_orbits" / "tasking" / "api.py"


def _service() -> Mock:
    service = Mock(spec=SimulatedCommandService)
    service.execute.side_effect = AssertionError("execute must not be called")
    service.issue_receipt.side_effect = AssertionError("issue_receipt must not be called")
    return service


def _command() -> Command:
    return Command(command_id="cmd-1", satellite_id="sat-1", kind="charge_sat")


def _result(status: str) -> CommandResult:
    return CommandResult(command_id="cmd-1", status=status, reason="test")


def _task_result(**overrides: object) -> TaskResult:
    fields: dict[str, object] = {
        "command_id": "cmd-1",
        "task_kind": "charge_sat",
        "satellite_id": "sat-1",
        "status": "executed",
    }
    fields.update(overrides)
    return TaskResult(**fields)  # type: ignore[arg-type]


class TaskingAPITests(unittest.TestCase):
    def test_tasking_api_has_no_send_method(self) -> None:
        api = SimulatedTaskingAPI(_service())
        self.assertIsInstance(api, TaskingAPI)
        for name in ("submit", "execute", "issue_receipt"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(api, name))
                self.assertFalse(hasattr(TaskingAPI, name))

    def test_adapter_maps_executed_without_service_call(self) -> None:
        service = _service()
        result = SimulatedTaskingAPI(service).adapt(_command(), _result("executed"))
        self.assertIsInstance(result, TaskResult)
        self.assertEqual(result.status, "executed")
        self.assertEqual(result.command_id, "cmd-1")
        self.assertEqual(result.task_kind, "charge_sat")
        self.assertEqual(result.satellite_id, "sat-1")
        service.execute.assert_not_called()
        service.issue_receipt.assert_not_called()
        self.assertEqual(service.mock_calls, [])

    def test_adapter_maps_queued_held_denied(self) -> None:
        for status in ("queued", "held", "denied"):
            with self.subTest(status=status):
                service = _service()
                result = SimulatedTaskingAPI(service).adapt(_command(), _result(status))
                self.assertEqual(result.status, status)
                self.assertEqual(result.command_id, "cmd-1")
                self.assertEqual(service.mock_calls, [])

    def test_adapter_rejects_unmapped_gate_status(self) -> None:
        api = SimulatedTaskingAPI(_service())
        for status in ("stale", "dropped", "no_contact", "duplicate", "something_else"):
            with self.subTest(status=status), self.assertRaises(UnmappedGateResult):
                api.adapt(_command(), _result(status))

    def test_adapter_does_not_mutate_gate_result(self) -> None:
        gate_result = _result("executed")
        before = replace(gate_result)
        SimulatedTaskingAPI(_service()).adapt(_command(), gate_result)
        self.assertEqual(gate_result, before)

    def test_task_result_rejects_unknown_status(self) -> None:
        with self.assertRaises(ValueError):
            _task_result(status="success")

    def test_task_result_validates_version_and_trace_fields(self) -> None:
        bad = {
            "bool version": {"version": True},
            "negative version": {"version": -1},
            "short ist_key": {"ist_key": ("a",)},
            "empty ist_key part": {"ist_key": ("a", "")},
            "list ist_key": {"ist_key": ["a", "b"]},
            "empty simulation_id": {"simulation_id": ""},
            "non-bool stale_plan": {"stale_plan": 1},
            "empty command_id": {"command_id": " "},
        }
        for label, overrides in bad.items():
            with self.subTest(label), self.assertRaises(ValueError):
                _task_result(**overrides)
        ok = _task_result(version=0, ist_key=("a", "b"), simulation_id="sim-1", stale_plan=True)
        self.assertEqual(ok.version, 0)

    def test_tasking_api_imports_no_aws_or_network_clients(self) -> None:
        banned = {"boto3", "botocore", "socket", "requests", "subprocess"}
        tree = ast.parse(API_PATH.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
        self.assertEqual(imported & banned, set())


if __name__ == "__main__":
    unittest.main()
