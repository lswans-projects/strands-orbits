"""Strands tool surfaces for simulation, satellites, and the command gate."""

from __future__ import annotations

import asyncio
import json
import unittest
from datetime import timedelta
from typing import Any

from strands import Agent
from strands.models.model import Model

from strands_orbits import (
    TLE,
    Command,
    CommandGate,
    HumanApproval,
    ManifestRegistry,
    Simulation,
)
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


class _DummyModel(Model):
    def __init__(self) -> None:
        self.config = {"model_id": "dummy"}

    def update_config(self, **model_config: Any) -> None:
        self.config.update(model_config)

    def get_config(self) -> Any:
        return self.config

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        if False:
            yield {}

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        if False:
            yield {}


class AgentToolTest(unittest.TestCase):
    def make_sim(self) -> Simulation:
        sim = Simulation(start_time=FAKE_EPOCH)
        sim.add_satellite("FAKE-1", TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))
        return sim

    def test_simulation_tool_observes_and_plans(self) -> None:
        sim = self.make_sim()
        tool = sim.tool
        self.assertEqual(tool.tool_name, "orbits_sim")
        self.assertIn("simulation", tool.tool_spec["description"].lower())
        when = (FAKE_EPOCH + timedelta(hours=2)).isoformat()

        observed = tool(action="observe", satellite="FAKE-1", when=when)
        planned = tool(action="plan", satellite="FAKE-1", when=when)

        self.assertEqual(observed["model"], "SGP4")
        self.assertEqual(observed["tle_age_hours"], 2.0)
        self.assertEqual(planned["position_km"], observed["position_km"])
        with self.assertRaises(ValueError):
            tool(action="act", satellite="FAKE-1")

    def test_tool_stream_returns_agent_result(self) -> None:
        sim = self.make_sim()
        tool = sim.tool

        async def invoke() -> list[object]:
            return [
                event
                async for event in tool.stream(
                    {
                        "toolUseId": "tool-1",
                        "name": tool.tool_name,
                        "input": {"action": "observe", "satellite": "FAKE-1"},
                    },
                    {},
                )
            ]

        events = asyncio.run(invoke())
        result = events[-1]["tool_result"]  # type: ignore[index]
        self.assertEqual(result["status"], "success")
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["satellite"], "FAKE-1")

    def test_satellite_tool_is_scoped_to_one_satellite(self) -> None:
        sim = self.make_sim()
        sat = sim.satellites["FAKE-1"]
        tool = sat.tool
        self.assertTrue(tool.tool_name.startswith("orbits_sat_"))

        described = tool(action="describe")
        passes = tool(
            action="find_passes",
            latitude_deg=0.0,
            longitude_deg=0.0,
            start=(FAKE_EPOCH + timedelta(hours=5, minutes=50)).isoformat(),
            end=(FAKE_EPOCH + timedelta(hours=6, minutes=5)).isoformat(),
            step_seconds=300,
        )

        self.assertEqual(described["satellite"], "FAKE-1")
        self.assertTrue(described["simulation_only"])
        self.assertGreaterEqual(len(passes["passes"]), 1)
        with self.assertRaises(ValueError):
            tool(action="act")

    def test_gate_tool_denies_unapproved_maneuver(self) -> None:
        sim = self.make_sim()
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        tool = gate.tool
        self.assertEqual(tool.tool_name, "orbits_command_gate")

        result = tool(
            action="submit",
            command_id="tool-maneuver",
            satellite_id="FAKE-1",
            kind="maneuver",
            parameters_json=json.dumps({"target_position_km": [7000.0, 0.0, 0.0], "delta_v_m_s": 1.0}),
        )

        self.assertEqual(result["status"], "denied")
        self.assertIn("approval", result["reason"])
        self.assertEqual(gate.service.execution_count, 0)

    def test_gate_tool_accepts_human_signed_approval(self) -> None:
        sim = self.make_sim()
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        command = Command(
            command_id="tool-approved",
            satellite_id="FAKE-1",
            kind="maneuver",
            parameters={"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0},
            issued_at=FAKE_EPOCH,
            expires_at=FAKE_EPOCH + timedelta(minutes=10),
        )
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        payload = approval.as_dict()
        self.assertEqual(HumanApproval.from_mapping(payload), approval)

        result = gate.tool(
            action="submit",
            command_id=command.command_id,
            satellite_id=command.satellite_id,
            kind=command.kind,
            parameters_json=json.dumps(command.parameters),
            issued_at=command.issued_at.isoformat(),
            expires_at=command.expires_at.isoformat(),
            approval_json=json.dumps(payload),
        )

        self.assertEqual(result["status"], "executed")
        self.assertEqual(gate.service.execution_count, 1)

    def test_gate_tool_does_not_expose_human_actions(self) -> None:
        sim = self.make_sim()
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        tool = gate.tool
        with self.assertRaises(ValueError):
            tool(action="approve", command_id="x")
        with self.assertRaises((TypeError, ValueError)):
            tool(action="clear_estop", human_name="alice")
        with self.assertRaises(ValueError):
            tool(action="direct_send", command_id="x")
        properties = tool.tool_spec["inputSchema"]["json"]["properties"]
        self.assertNotIn("approve", tool.tool_spec["description"])
        self.assertNotIn("clear_estop", tool.tool_spec["description"])
        self.assertFalse({"human_name", "approved_by", "act_as", "requested_by"} & set(properties))

    def test_gate_tool_schema_has_no_live_argument(self) -> None:
        sim = self.make_sim()
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        tool = gate.tool

        self.assertNotIn("live", tool.tool_spec["inputSchema"]["json"]["properties"])
        with self.assertRaises(TypeError):
            tool(action="submit", command_id="x", satellite_id="FAKE-1", kind="maneuver", live=True)

    def test_gate_tool_describe_reflects_sim_estop(self) -> None:
        sim = self.make_sim()
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        sim.estop("fault", actor="agent")

        described = gate.tool(action="describe")

        self.assertTrue(described["estop_active"])

    def test_gate_tool_defaults_to_simulation_time(self) -> None:
        sim = self.make_sim()
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        command = Command(
            command_id="tool-sim-time",
            satellite_id="FAKE-1",
            kind="maneuver",
            parameters={"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0},
            issued_at=FAKE_EPOCH,
            expires_at=FAKE_EPOCH + timedelta(minutes=5),
        )
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)

        result = gate.tool(
            action="submit",
            command_id=command.command_id,
            satellite_id=command.satellite_id,
            kind=command.kind,
            parameters_json=json.dumps(command.parameters),
            approval_json=json.dumps(approval.as_dict()),
        )

        self.assertEqual(result["status"], "executed")

    def test_agent_registers_all_tools_without_network(self) -> None:
        sim = self.make_sim()
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        agent = Agent(model=_DummyModel(), tools=[sim.tool, sim.satellites["FAKE-1"].tool, gate.tool])
        self.assertEqual(
            set(agent.tool_names),
            {"orbits_sim", "orbits_sat_FAKE-1", "orbits_command_gate"},
        )

    def test_sanitizing_names_get_unique_tool_names(self) -> None:
        sim = self.make_sim()
        first = "FAKE 1"
        second = "FAKE_1"
        sim.add_satellite(first, TLE(name="FAKE-SPACE", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))
        sim.add_satellite(second, TLE(name="FAKE-UNDERSCORE", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))

        names = {sim.satellites[first].tool.tool_name, sim.satellites[second].tool.tool_name}

        self.assertEqual(len(names), 2)

    def test_long_satellite_names_get_unique_tool_names(self) -> None:
        sim = self.make_sim()
        first = "SAT-" + "A" * 70
        second = "SAT-" + "A" * 69 + "B"
        sim.add_satellite(first, TLE(name="FAKE-LONG-ONE", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))
        sim.add_satellite(second, TLE(name="FAKE-LONG-TWO", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))

        names = {sim.satellites[first].tool.tool_name, sim.satellites[second].tool.tool_name}

        self.assertEqual(len(names), 2)
        self.assertTrue(all(len(name) <= 64 for name in names))


if __name__ == "__main__":
    unittest.main()
